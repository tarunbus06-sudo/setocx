"""The Vault: the user's own saved stocks and coins, with notes, collections and price alerts.

Kept apart from the engine on purpose:
- Everything lives in its own SQLite file (vault.db). The engine's database is only ever opened READ-ONLY here, so the
Vault cannot give the
  engine new symbols, change ideas, the research watchlist or the paper test, or block the engine's writes.
- Prices of symbols the engine already follows are read from its candles. Other symbols use the same providers
(ingest.py) and are stored in vault.db.
- A price is never filled in or guessed: a symbol is 'ok', 'closed' (US market closed, last session's price), 'stale'
(with a reason) or 'nodata'.
Nothing here can place an order."""

import contextlib, json, pathlib, re, sqlite3, threading, time, uuid
import requests
from tradebot import config, dq, ingest, market
from . import keystore, paths

BAR = config.BAR_SECONDS
STALE_S = 20 * 60  # a live price older than this is shown as stale
FETCH_EVERY_S = 110  # symbols outside the engine's list, per round
LOOP_S = 60
FIRST_DAYS, DEEP_DAYS = 10, 400
TICK_BUDGET_S = 60
MAX_ASSETS, MAX_ALERTS, MAX_GROUPS = 100, 200, 50
NOTE_MAX, NAME_MAX = 5000, 60

DDL = """
CREATE TABLE IF NOT EXISTS assets(symbol TEXT PRIMARY KEY, name TEXT, asset_class TEXT, starred INTEGER DEFAULT 0, note TEXT DEFAULT '', note_at INTEGER, added_at INTEGER);
CREATE TABLE IF NOT EXISTS folders(id TEXT PRIMARY KEY, name TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS collections(id TEXT PRIMARY KEY, name TEXT, folder_id TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS members(collection_id TEXT, symbol TEXT, PRIMARY KEY(collection_id, symbol));
CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, symbol TEXT, op TEXT, price REAL, enabled INTEGER DEFAULT 1, created_at INTEGER, armed_at INTEGER,
  triggered_at INTEGER, triggered_price REAL, seen INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS candles(symbol TEXT, timeframe TEXT, ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL, source TEXT, PRIMARY KEY(symbol, timeframe, ts));
CREATE TABLE IF NOT EXISTS fetches(symbol TEXT PRIMARY KEY, ok_at INTEGER, error TEXT, error_at INTEGER, deep INTEGER DEFAULT 0, deep_try INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class VaultError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message, self.code = message, code


class NotFound(Exception):
    pass


class Unavailable(Exception):
    pass


# ---------- databases ----------
@contextlib.contextmanager
def db(write=False):
    """vault.db. write=True is one short locked transaction: never call a provider inside it."""
    c = sqlite3.connect(str(paths.data_dir() / "vault.db"), timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.executescript(DDL)
        if write:
            c.execute("BEGIN IMMEDIATE")
        yield c
        if write:
            c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()


@contextlib.contextmanager
def engine():
    """The engine's database, read-only."""
    c = sqlite3.connect(pathlib.Path(config.DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


# ---------- symbols ----------
def _kept(c, sym):
    """Bars are stored only for saved symbols and for the metals shown in Markets."""
    from . import metals

    return sym in metals.METALS or c.execute("SELECT 1 FROM assets WHERE symbol=?", (sym,)).fetchone()


def in_engine(sym):
    return sym in config.STOCKS or sym in config.CRYPTO


def display(sym):
    return sym[:-4] if sym.endswith("-USD") else sym


def clean_symbol(text, asset_class):
    s = re.sub(r"\s", "", str(text or "")).upper().lstrip("$")
    if asset_class == "crypto":
        s = re.sub(r"[-/](USD|USDT|USDC)$", "", s)
        if re.fullmatch(r"[A-Z0-9]{1,12}", s):
            return s + "-USD"
    elif asset_class == "stock":
        s = s.replace("-", ".")
        if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", s):
            return s
    raise VaultError("Enter a ticker such as " + ("BTC" if asset_class == "crypto" else "AAPL"))


# ---------- providers (the engine's own market-data functions) ----------
def _crypto_rows(sym, days):
    import ccxt

    missing = 0
    for fn in (ingest.coinbase_candles, ingest.kraken_candles):
        try:
            rows = fn(sym, days=days)
            if rows:
                return rows
            missing += 1
        except ccxt.BadSymbol:
            missing += 1
        except Exception:
            pass
    raise NotFound() if missing == 2 else Unavailable()


def _yahoo_rows(sym):
    try:
        return [(sym,) + tuple(r[1:]) for r in ingest.yahoo_candles(sym.replace(".", "-"))]
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (400, 404):
            raise NotFound()
        raise Unavailable()
    except requests.RequestException:
        raise Unavailable()
    except Exception:
        raise NotFound()


def _alpaca_rows(syms, days):
    """{symbol: rows}, or None when Alpaca cannot be used now."""
    if not (config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY):
        return None
    try:
        rows = ingest.alpaca_candles(syms, days=days)
    except Exception:
        return None
    out = {s: [] for s in syms}
    for r in rows:
        out.setdefault(r[0], []).append(r)
    return out


def fetch(sym, days):
    if sym.endswith("-USD"):
        return _crypto_rows(sym, days)
    a = _alpaca_rows([sym], days)
    return (a or {}).get(sym) or _yahoo_rows(sym)


def stock_info(sym):
    """Company name from Yahoo. Raises NotFound for anything that is not a US-dollar stock or fund; returns the ticker
    itself if Yahoo is down."""
    try:
        j = ingest._get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym.replace('.', '-')}",
            params={"interval": "1d", "range": "1d"},
        ).json()
        m = j["chart"]["result"][0]["meta"]
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            raise NotFound()
        return sym
    except Exception:
        return sym
    if m.get("currency") not in (None, "USD") or m.get("instrumentType") not in (None, "EQUITY", "ETF"):
        raise NotFound()
    return str(m.get("longName") or m.get("shortName") or sym)[:80]


def coin_name(sym):
    try:
        import ccxt

        ex = ccxt.coinbaseexchange({"enableRateLimit": True})
        ex.load_markets()
        return str((ex.currencies.get(display(sym)) or {}).get("name") or display(sym))[:80]
    except Exception:
        return display(sym)


def store_rows(sym, rows, deep=False, now=None):
    """Saves bars for a saved symbol outside the engine's list. Yahoo bars (:30) are never mixed into Alpaca's (:00)
    hours."""
    now = int(now or time.time())
    with db(True) as c:
        if not _kept(c, sym):
            return  # removed while the download was running
        if rows and rows[0][8] == "alpaca-iex":
            c.execute("DELETE FROM candles WHERE symbol=? AND source='yahoo'", (sym,))
        elif rows and rows[0][8] == "yahoo":
            last = c.execute("SELECT MAX(ts) FROM candles WHERE symbol=? AND source='alpaca-iex'", (sym,)).fetchone()[0]
            rows = [r for r in rows if last is None or r[2] >= last + BAR]
        c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)
        c.execute(
            "INSERT INTO fetches(symbol,ok_at) VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET ok_at=excluded.ok_at,"
            " error=NULL",
            (sym, now),
        )
        if deep:
            c.execute("UPDATE fetches SET deep=1 WHERE symbol=?", (sym,))


def note_error(sym, text, now=None):
    with db(True) as c:
        if not _kept(c, sym):
            return  # removed meanwhile
        c.execute(
            "INSERT INTO fetches(symbol,error,error_at) VALUES(?,?,?) ON CONFLICT(symbol) DO UPDATE SET"
            " error=excluded.error, error_at=excluded.error_at",
            (sym, text, int(now or time.time())),
        )


# ---------- quotes ----------
def _clock(now):
    """The US session, looked up once per request."""
    import pandas as pd

    o = market.session_open(now)
    return {
        "open": o,
        "prev_close": (
            None if o else int(market._calendar().previous_close(pd.Timestamp(now, unit="s", tz="UTC")).timestamp())
        ),
    }


def _sources(e):
    return {r["name"]: r["last_ok_at"] for r in e.execute("SELECT name,last_ok_at FROM source_health")}


def quote(v, e, sym, now, clock, health):
    """Real stored prices only. Returns price, changePct, sparkline, asOf, state and reason."""
    c = e if in_engine(sym) else v
    out = {
        "price": None,
        "changePct": None,
        "sparkline": [],
        "asOf": None,
        "state": "nodata",
        "reason": "No prices received yet",
        "source": None,
    }
    rows = [
        dict(r)
        for r in c.execute(
            "SELECT * FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts<=?"
            " ORDER BY ts DESC LIMIT 60) ORDER BY ts",
            (sym, config.TIMEFRAME, now),
        )
    ]
    f = None if in_engine(sym) else v.execute("SELECT * FROM fetches WHERE symbol=?", (sym,)).fetchone()
    if not rows:
        if f and f["error"]:
            out["reason"] = f["error"]
        return out
    last = rows[-1]
    end = last["ts"] + BAR
    ok_at = (
        health.get(dq.SOURCE_NAME.get(last["source"], last["source"])) if in_engine(sym) else f and f["ok_at"]
    ) or last["ts"]
    asof = max(
        last["ts"], min(end, int(ok_at), now)
    )  # the bar's end, or the last successful download while the bar is still open
    if sym.endswith("-USD"):
        ref = [r for r in rows if r["ts"] + BAR <= asof - 86400]
        ref = ref[-1] if ref and asof - 86400 - (ref[-1]["ts"] + BAR) < 3 * BAR else None
        pts = [r for r in rows if r["ts"] + BAR > asof - 86400]
        done = [r for r in rows if r["ts"] + BAR <= now]
        alt = dq.second_close(e, sym, done[-1]["ts"]) if done and in_engine(sym) else None
        why = dq.stale_reason(sym, done, now, BAR, alt) if done else None
        state, reason = (
            ("stale", why[0].upper() + why[1:])
            if why
            else ("stale", "No new price for a while") if now - asof > STALE_S else ("ok", None)
        )
    else:
        day = last["ts"] // 86400 * 86400
        ref = c.execute(
            "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts<? ORDER BY ts DESC"
            " LIMIT 1",
            (sym, config.TIMEFRAME, day),
        ).fetchone()
        pts = [r for r in rows if r["ts"] >= day]
        quiet = lambda t: bool(
            f and f["ok_at"] and f["ok_at"] >= t
        )  # this symbol was downloaded after t, so a missing bar means nobody traded
        if clock["open"]:
            if now - clock["open"] < STALE_S and asof < clock["open"]:
                state, reason = "closed", "Waiting for today's first price"
            elif now - asof > STALE_S:
                state, reason = "stale", (
                    "No recent trades on the price feed" if quiet(now - STALE_S) else "No new price for a while"
                )
            else:
                state, reason = "ok", None
        elif asof < clock["prev_close"] - 2 * BAR and quiet(clock["prev_close"]):
            state, reason = "closed", "US market closed. This stock trades rarely, so its last price is older"
        elif asof < clock["prev_close"] - 2 * BAR:
            state, reason = "stale", "Not updated since the last US session"
        else:
            state, reason = "closed", "US market closed, last session's price"
    line = ([ref] if ref else []) + pts
    out.update(
        price=last["close"],
        asOf=asof,
        state=state,
        reason=reason,
        source=last["source"],
        changePct=round((last["close"] / ref["close"] - 1) * 100, 2) if ref and ref["close"] else None,
        sparkline=[{"t": r["ts"], "c": r["close"]} for r in line] if len(line) > 1 else [],
    )
    return out


def trend(v, e, syms, now, days=7, step=6 * 3600):
    """Average move of the given assets over 7 days (equal weights, first point = 100). Assets without the full week are
    left out."""
    grid = [now - days * 86400 + i * step for i in range(days * 86400 // step + 1)]
    lines = []
    for s in syms:
        rows = (
            (e if in_engine(s) else v)
            .execute(
                "SELECT ts,close FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts>? AND ts<=?"
                " ORDER BY ts",
                (s, config.TIMEFRAME, grid[0] - 5 * 86400, now),
            )
            .fetchall()
        )
        if not rows or rows[0]["ts"] + BAR > grid[0] or rows[-1]["ts"] < now - 5 * 86400:
            continue
        vals, i = [], 0
        for g in grid:
            while i + 1 < len(rows) and rows[i + 1]["ts"] + BAR <= g:
                i += 1
            vals.append(rows[i]["close"])
        vals[-1] = rows[-1]["close"]
        if vals[0]:
            lines.append([x / vals[0] * 100 for x in vals])
    if not lines:
        return {"points": [], "assets": 0, "changePct": None}
    avg = [sum(x) / len(lines) for x in zip(*lines)]
    return {
        "points": [{"t": t, "c": round(x, 4)} for t, x in zip(grid, avg)],
        "assets": len(lines),
        "changePct": round(avg[-1] - 100, 2),
    }


# ---------- reading ----------
def _alert(r):
    return {
        "id": r["id"],
        "symbol": r["symbol"],
        "display": display(r["symbol"]),
        "op": r["op"],
        "price": r["price"],
        "enabled": bool(r["enabled"]),
        "createdAt": r["created_at"],
        "triggeredAt": r["triggered_at"],
        "triggeredPrice": r["triggered_price"],
        "seen": bool(r["seen"]),
    }


def overview(now=None):
    now = int(now or time.time())
    with db() as v, engine() as e:
        clock, health = _clock(now), _sources(e)
        rows = v.execute("SELECT * FROM assets ORDER BY added_at DESC, symbol").fetchall()
        mem = {}
        for m in v.execute("SELECT * FROM members"):
            mem.setdefault(m["symbol"], []).append(m["collection_id"])
        assets = [
            {
                "symbol": r["symbol"],
                "display": display(r["symbol"]),
                "name": r["name"],
                "assetClass": r["asset_class"],
                "starred": bool(r["starred"]),
                "note": r["note"] or "",
                "noteAt": r["note_at"],
                "addedAt": r["added_at"],
                "collections": mem.get(r["symbol"], []),
                "inEngine": in_engine(r["symbol"]),
                **quote(v, e, r["symbol"], now, clock, health),
            }
            for r in rows
        ]
        st = [r["symbol"] for r in rows if r["asset_class"] == "stock"]
        cr = [r["symbol"] for r in rows if r["asset_class"] == "crypto"]
        n = v.execute("SELECT v FROM meta WHERE k='note'").fetchone()
        return {
            "generatedAt": now,
            "usOpen": bool(clock["open"]),
            "assets": assets,
            "maxAssets": MAX_ASSETS,
            "folders": [
                dict(id=r["id"], name=r["name"])
                for r in v.execute("SELECT * FROM folders ORDER BY name COLLATE NOCASE")
            ],
            "collections": [
                dict(id=r["id"], name=r["name"], folderId=r["folder_id"])
                for r in v.execute("SELECT * FROM collections ORDER BY name COLLATE NOCASE")
            ],
            "alerts": [_alert(r) for r in v.execute("SELECT * FROM alerts ORDER BY created_at DESC")],
            "note": json.loads(n["v"]) if n else {"text": "", "at": None},
            "trend": {"all": trend(v, e, st + cr, now), "stock": trend(v, e, st, now), "crypto": trend(v, e, cr, now)},
        }


RANGES = {"1d": 7, "1w": 7, "1m": 30, "3m": 90, "1y": 365}


def prices(sym, tf, rng, now=None):
    """Price history of a saved symbol outside the engine's list, in the shape of the engine's /api/prices."""
    from tradebot import api

    if rng not in RANGES or tf not in ("15m", "1h", "1d"):
        raise VaultError("Unknown range")
    with db() as c:
        rows = c.execute(
            "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts>=? ORDER BY ts",
            (sym, config.TIMEFRAME, int(now or time.time()) - RANGES[rng] * 86400),
        ).fetchall()
    if tf != "1d":
        return [{"t": api.iso(r["ts"]), "c": r["close"]} for r in rows]
    days = {r["ts"] // 86400: r["close"] for r in rows}
    return [{"t": api.iso(d * 86400), "c": x} for d, x in days.items()]


# ---------- changing ----------
def _asset(c, sym):
    r = c.execute("SELECT * FROM assets WHERE symbol=?", (sym,)).fetchone()
    if not r:
        raise VaultError("This asset is not in your Vault", 404)
    return r


def add(text, asset_class, collection=None):
    sym = clean_symbol(text, asset_class)
    rows = None

    def room(c):
        if c.execute("SELECT 1 FROM assets WHERE symbol=?", (sym,)).fetchone():
            raise VaultError(f"{display(sym)} is already in your Vault", 409)
        if c.execute("SELECT COUNT(*) FROM assets").fetchone()[0] >= MAX_ASSETS:
            raise VaultError(f"The Vault holds up to {MAX_ASSETS} assets")
        if collection and not c.execute("SELECT 1 FROM collections WHERE id=?", (collection,)).fetchone():
            raise VaultError("Collection not found", 404)

    with db() as c:
        room(c)
    if in_engine(sym):
        name = config.NAMES.get(sym, display(sym))
    else:  # must really exist: prices are downloaded before it is saved
        try:
            name = stock_info(sym) if asset_class == "stock" else None
            rows = fetch(sym, FIRST_DAYS)
            name = name or coin_name(sym)
        except NotFound:
            raise VaultError(f"No US-dollar prices found for {display(sym)}. Check the ticker.", 404)
        except Unavailable:
            raise VaultError("The price sources can't be reached right now. Try again in a minute.", 503)
    with db(True) as c:
        room(c)
        c.execute(
            "INSERT INTO assets(symbol,name,asset_class,added_at) VALUES(?,?,?,?)",
            (sym, name, asset_class, int(time.time())),
        )
        if collection:
            c.execute("INSERT INTO members VALUES(?,?)", (collection, sym))
    if rows:
        store_rows(sym, rows)
        start_backfill()
    return sym


def remove(sym):
    from . import metals

    with db(True) as c:
        _asset(c, sym)
        for t in ("assets", "members", "alerts") + (() if sym in metals.METALS else ("candles", "fetches")):
            c.execute(f"DELETE FROM {t} WHERE symbol=?", (sym,))


def update(sym, starred=None, note=None, collections=None):
    with db(True) as c:
        _asset(c, sym)
        if starred is not None:
            c.execute("UPDATE assets SET starred=? WHERE symbol=?", (int(starred), sym))
        if note is not None:
            c.execute(
                "UPDATE assets SET note=?, note_at=? WHERE symbol=?",
                (note.strip(), int(time.time()) if note.strip() else None, sym),
            )
        if collections is not None:
            known = {r["id"] for r in c.execute("SELECT id FROM collections")}
            if set(collections) - known:
                raise VaultError("Collection not found", 404)
            c.execute("DELETE FROM members WHERE symbol=?", (sym,))
            c.executemany("INSERT INTO members VALUES(?,?)", [(i, sym) for i in set(collections)])


def set_note(text):
    with db(True) as c:
        c.execute(
            "INSERT OR REPLACE INTO meta VALUES('note',?)",
            (json.dumps({"text": text.strip(), "at": int(time.time()) if text.strip() else None}),),
        )


KINDS = {"collections": "collection", "folders": "folder"}


def _name(c, kind, name, skip=None):
    name = " ".join(name.split())
    if not name:
        raise VaultError("Enter a name")
    if c.execute(f"SELECT 1 FROM {kind} WHERE name=? COLLATE NOCASE AND id IS NOT ?", (name, skip)).fetchone():
        raise VaultError(f"You already have a {KINDS[kind]} called {name}", 409)
    return name


def _folder(c, fid):
    if fid and not c.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
        raise VaultError("Folder not found", 404)
    return fid or None


def create_group(kind, name, folder=None):
    gid = uuid.uuid4().hex[:12]
    with db(True) as c:
        if c.execute(f"SELECT COUNT(*) FROM {kind}").fetchone()[0] >= MAX_GROUPS:
            raise VaultError(f"You can have up to {MAX_GROUPS} {kind}")
        name = _name(c, kind, name)
        if kind == "folders":
            c.execute("INSERT INTO folders VALUES(?,?,?)", (gid, name, int(time.time())))
        else:
            c.execute("INSERT INTO collections VALUES(?,?,?,?)", (gid, name, _folder(c, folder), int(time.time())))
    return gid


def update_group(kind, gid, name=None, folder=None, move=False):
    with db(True) as c:
        if not c.execute(f"SELECT 1 FROM {kind} WHERE id=?", (gid,)).fetchone():
            raise VaultError("Not found", 404)
        if name is not None:
            c.execute(f"UPDATE {kind} SET name=? WHERE id=?", (_name(c, kind, name, gid), gid))
        if move and kind == "collections":
            c.execute("UPDATE collections SET folder_id=? WHERE id=?", (_folder(c, folder), gid))


def delete_group(kind, gid):
    """Deletes only the group. Assets stay in the Vault, and a deleted folder's collections stay too."""
    with db(True) as c:
        if not c.execute(f"DELETE FROM {kind} WHERE id=?", (gid,)).rowcount:
            raise VaultError("Not found", 404)
        if kind == "collections":
            c.execute("DELETE FROM members WHERE collection_id=?", (gid,))
        else:
            c.execute("UPDATE collections SET folder_id=NULL WHERE folder_id=?", (gid,))


# ---------- alerts ----------
def _met(op, level, price):
    return price >= level if op == "above" else price <= level


def _refuse_if_met(sym, op, level):
    now = int(time.time())
    with db() as v, engine() as e:
        q = quote(v, e, sym, now, _clock(now), _sources(e))
    if q["price"] is not None and _met(op, level, q["price"]):
        raise VaultError(f"{display(sym)} is already {'at or above' if op == 'above' else 'at or below'} that price")


def add_alert(sym, op, level):
    if not 0 < level < 1e12:
        raise VaultError("Enter a price above 0")  # also refuses NaN and infinity
    with db() as c:
        _asset(c, sym)
    _refuse_if_met(sym, op, level)
    aid, now = uuid.uuid4().hex[:12], int(time.time())
    with db(True) as c:
        _asset(c, sym)
        if c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] >= MAX_ALERTS:
            raise VaultError(f"You can have up to {MAX_ALERTS} alerts")
        c.execute(
            "INSERT INTO alerts(id,symbol,op,price,created_at,armed_at) VALUES(?,?,?,?,?,?)",
            (aid, sym, op, level, now, now),
        )
    return aid


def switch_alert(aid, on):
    with db() as c:
        r = c.execute("SELECT * FROM alerts WHERE id=?", (aid,)).fetchone()
    if not r:
        raise VaultError("Alert not found", 404)
    if on:
        _refuse_if_met(r["symbol"], r["op"], r["price"])
    with db(True) as c:
        if on:
            c.execute(
                "UPDATE alerts SET enabled=1, armed_at=?, triggered_at=NULL, triggered_price=NULL, seen=1 WHERE id=?",
                (int(time.time()), aid),
            )
        else:
            c.execute("UPDATE alerts SET enabled=0 WHERE id=?", (aid,))


def delete_alert(aid):
    with db(True) as c:
        if not c.execute("DELETE FROM alerts WHERE id=?", (aid,)).rowcount:
            raise VaultError("Alert not found", 404)


def mark_seen():
    with db(True) as c:
        c.execute("UPDATE alerts SET seen=1")


def check_alerts(now=None):
    """Fires each alert once, only on a live price downloaded after the alert was switched on. Stale, frozen and
    closed-market prices never fire."""
    now = int(now or time.time())
    hits = []
    with db() as v, engine() as e:
        al = v.execute("SELECT * FROM alerts WHERE enabled=1").fetchall()
        if not al:
            return 0
        clock, health = _clock(now), _sources(e)
        q = {s: quote(v, e, s, now, clock, health) for s in {a["symbol"] for a in al}}
    for a in al:
        x = q[a["symbol"]]
        if x["state"] == "ok" and x["asOf"] > a["armed_at"] and _met(a["op"], a["price"], x["price"]):
            hits.append((x["asOf"], x["price"], a["id"], a["armed_at"]))
    if not hits:
        return 0
    with db(True) as c:
        return sum(
            c.execute(
                "UPDATE alerts SET enabled=0, triggered_at=?, triggered_price=?, seen=0 WHERE id=? AND enabled=1 AND"
                " armed_at=?",
                h,
            ).rowcount
            for h in hits
        )


# ---------- background work ----------
def refresh(now=None, force=False):
    """Fresh bars for saved symbols outside the engine's list. Oldest first, within a time budget."""
    t0 = now or time.time()
    with db() as c:
        due = c.execute(
            """SELECT a.symbol, f.ok_at, (SELECT MAX(ts) FROM candles WHERE symbol=a.symbol) last FROM assets a LEFT JOIN fetches f ON f.symbol=a.symbol
                           ORDER BY COALESCE(f.ok_at,0)"""
        ).fetchall()
    due = [r for r in due if not in_engine(r["symbol"]) and (force or t0 - (r["ok_at"] or 0) >= FETCH_EVERY_S)]
    if not due:
        return 0
    days = lambda r: FIRST_DAYS if not r["last"] else max(2, min(DEEP_DAYS, int((t0 - r["last"]) // 86400) + 2))
    st = [r for r in due if not r["symbol"].endswith("-USD")]
    n = 0
    started = time.monotonic()
    alp = _alpaca_rows([r["symbol"] for r in st], max(days(r) for r in st)) if st else None
    for r in due:
        s = r["symbol"]
        if time.monotonic() - started > TICK_BUDGET_S:
            break
        try:
            if s.endswith("-USD"):
                rows = _crypto_rows(s, days(r))
            else:
                rows = alp[s] if alp is not None and (alp.get(s) or r["last"]) else _yahoo_rows(s)
            store_rows(s, rows)
            n += 1
        except NotFound:
            note_error(s, "The price source no longer lists this symbol")
        except Unavailable:
            note_error(s, "The price sources can't be reached")
    return n


_backfill = threading.Lock()


def backfill():
    """About 400 days of history, once per symbol, so the Markets charts work for every range."""
    if not _backfill.acquire(blocking=False):
        return 0
    n = 0
    try:
        while True:
            now = int(time.time())
            with db(True) as c:
                r = c.execute(
                    "SELECT symbol FROM fetches WHERE deep=0 AND deep_try<? ORDER BY deep_try LIMIT 1", (now - 86400,)
                ).fetchone()
                if not r:
                    return n
                c.execute("UPDATE fetches SET deep_try=? WHERE symbol=?", (now, r["symbol"]))
            try:
                store_rows(r["symbol"], fetch(r["symbol"], DEEP_DAYS), deep=True)
                n += 1
            except (NotFound, Unavailable):
                pass
    finally:
        _backfill.release()


def start_backfill():
    threading.Thread(target=backfill, daemon=True).start()


def tick():
    refresh()
    n = check_alerts()
    start_backfill()
    from . import metals

    metals.tick()  # after the alerts, so a slow metals source never delays them
    return n


def loop():
    """Own thread, so a long AI review in the engine's loop never delays Vault prices or alerts, and a Vault problem
    never stops the engine."""
    while True:
        try:
            tick()
        except Exception as e:
            print("Vault:", keystore.redact(f"{type(e).__name__}: {e}")[:200])
        time.sleep(LOOP_S)
