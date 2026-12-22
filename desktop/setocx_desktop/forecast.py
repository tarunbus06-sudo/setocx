"""The up/down forecast (forecast-v1). Rules, test and results: docs/FORECAST.md, written before the first result.
Change them only with a new version and a new test.

Two models: 'A' is how often this asset rose before, 'B' is a logistic regression on recent price moves. Which one is
shown is decided only by the walk-forward test on days
the model had never seen. Every forecast is saved before its outcome is known and scored afterwards. Forecasts never
touch the engine's ideas and never place a trade.
"""

import json, math, threading, time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from tradebot import config, dq, market
from . import bookdb, odds, vault

VERSION = "forecast-v1"
BAR, DAY = config.BAR_SECONDS, 86400
H = {"1d": {"stock": 1, "crypto": 1}, "1w": {"stock": 5, "crypto": 7}}
NEED = 61  # closes needed for the inputs
PRIOR = 250  # days of weight on the class average (model A)
L2 = 10.0
BAND = 0.015  # 'unclear' inside 0.5 +/- BAND
OOS_FROM = "2022-01-01"
P_MAX = 0.05 / 4
LEADER = {"stock": "SPY", "crypto": "BTC-USD"}
MIN_LIVE = 30
NAMES = {"A": "Past rate", "B": "Price pattern"}


# ---------- inputs ----------
def unsplit(c):
    """A stock that "moves" more than 45% in a day was split: earlier prices are rescaled so that day's move is 0."""
    c = np.array(c, dtype=float)
    for i in range(1, len(c)):
        if abs(c[i] / c[i - 1] - 1) > odds.SPLIT:
            c[:i] *= c[i] / c[i - 1]
    return c


def _move(lr, k):
    """k-day log move divided by the asset's own 20-day volatility."""
    vol = pd.Series(lr).rolling(20).std()
    return pd.Series(lr).rolling(k).sum() / (vol * math.sqrt(k))


def inputs(c):
    """Own inputs for every day (row i uses closes up to i only)."""
    s = pd.Series(np.asarray(c, dtype=float))
    lr = np.log(s).diff()
    vol = lr.rolling(20).std()
    up, dn = lr.clip(lower=0).rolling(14).mean(), (-lr.clip(upper=0)).rolling(14).mean()
    x = pd.DataFrame(
        {
            "m1": _move(lr, 1),
            "m5": _move(lr, 5),
            "m20": _move(lr, 20),
            "d50": np.log(s / s.rolling(50).mean()) / (vol * math.sqrt(50)),
            "rsi": (up - dn) / (up + dn),
            "vol": np.log(vol / lr.rolling(60).std()),
        }
    )
    return x.replace([np.inf, -np.inf], np.nan).clip(-5, 5)


def leader_move(c):
    return _move(np.log(pd.Series(np.asarray(c, dtype=float))).diff(), 5).replace([np.inf, -np.inf], np.nan).clip(-5, 5)


def table(daily, cls):
    """One row per asset and day: inputs, and per horizon whether the price was higher afterwards and when that was
    known."""
    lead = daily.get(LEADER[cls]) or []
    L = (
        pd.Series(leader_move(unsplit([x for _, x in lead])).values, index=[d for d, _ in lead])
        if lead
        else pd.Series(dtype=float)
    )
    out = []
    for sym, rows in daily.items():
        if config.asset_class(sym) != cls or len(rows) < NEED + 10:
            continue
        raw = np.array([x for _, x in rows], dtype=float)
        c = unsplit(raw) if cls == "stock" else raw
        days = [d for d, _ in rows]
        x = inputs(c)
        x["lead"] = [L.get(d, np.nan) for d in days]
        x["symbol"] = sym
        x["day"] = pd.to_datetime(days)
        for h in H:
            k = H[h][cls]
            fut = np.full(len(c), np.nan)
            fut[:-k] = c[k:]
            known = pd.Series(pd.to_datetime(days)).shift(-k)
            gap = (known - x["day"]).dt.days
            ok = (
                (fut != c) & ~np.isnan(fut) & (gap <= (k if cls == "crypto" else k + 5))
            )  # no gaps in the price history inside the horizon
            x["y_" + h] = np.where(ok, (fut > c).astype(float), np.nan)
            x["known_" + h] = known
        out.append(x)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


COLS = ["m1", "m5", "m20", "d50", "rsi", "vol", "lead"]


# ---------- models ----------
def fit_rate(d, h):
    y = d["y_" + h]
    cls = float(y.mean())
    g = y.groupby(d["symbol"]).agg(["sum", "count"])
    return {"class": cls, "sym": {s: float((r["sum"] + PRIOR * cls) / (r["count"] + PRIOR)) for s, r in g.iterrows()}}


def rate(m, sym):
    return m["sym"].get(sym, m["class"])


def fit_logit(d, h):
    X = d[COLS].values
    y = d["y_" + h].values
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = np.column_stack([np.ones(len(X)), (X - mu) / sd])
    w = np.zeros(Z.shape[1])
    R = np.diag([0.0] + [L2] * len(COLS))
    for _ in range(25):
        p = 1 / (1 + np.exp(-Z @ w))
        g = Z.T @ (p - y) + R @ w
        step = np.linalg.solve((Z * (p * (1 - p))[:, None]).T @ Z + R, g)
        w -= step
        if np.abs(step).max() < 1e-8:
            break
    return {"w": w.tolist(), "mu": mu.tolist(), "sd": sd.tolist()}


def logit(m, X):
    z = m["w"][0] + ((np.asarray(X, dtype=float) - m["mu"]) / m["sd"]) @ np.array(m["w"][1:])
    return 1 / (1 + np.exp(-z))


def call_of(p):
    return "up" if p >= 0.5 + BAND - 1e-12 else "down" if p <= 0.5 - BAND + 1e-12 else "unclear"


def measure(p, y):
    """Hit rate of the calls, share of days with a call, Brier score and the rate of always saying 'up'."""
    p, y = np.asarray(p, dtype=float), np.asarray(y, dtype=float)
    up, dn = p >= 0.5 + BAND - 1e-12, p <= 0.5 - BAND + 1e-12
    n = int((up | dn).sum())
    hits = int((up & (y == 1)).sum() + (dn & (y == 0)).sum())
    lo, hi = odds.wilson(hits, n) if n else (None, None)
    return {
        "days": len(y),
        "calls": n,
        "hits": hits,
        "hitRate": round(hits / n, 4) if n else None,
        "low": lo and round(lo, 4),
        "high": hi and round(hi, 4),
        "brier": round(float(((p - y) ** 2).mean()), 5) if len(y) else None,
        "alwaysUp": round(float(y.mean()), 4) if len(y) else None,
        "upCalls": int(up.sum()),
        "downCalls": int(dn.sum()),
    }


def better(d, h, boot=4000, seed=1):
    """One-sided p that B's Brier score is NOT better than A's, resampling whole days (whole weeks for the 1 week
    horizon)."""
    y = d["y_" + h].values
    diff = (d["A"].values - y) ** 2 - (d["B"].values - y) ** 2
    day = d["day"].values.astype("datetime64[D]").astype(int) // (7 if h == "1w" else 1)
    _, i = np.unique(day, return_inverse=True)
    s, n = np.bincount(i, diff), np.bincount(i)
    r = np.random.default_rng(seed)
    m = []
    for _ in range(boot):
        k = r.integers(0, len(s), len(s))
        m.append(s[k].sum() / n[k].sum())
    return float(diff.mean()), float((np.array(m) <= 0).mean())


def walk(t, h, oos_from=OOS_FROM):
    """Walk-forward: on the 1st of every month both models are refitted on outcomes known by then, and used for that
    month only."""
    d = t.dropna(subset=COLS + ["y_" + h]).sort_values("day")
    out = []
    if not len(d):
        return d.assign(A=[], B=[])
    for m in pd.date_range(oos_from, d["day"].max(), freq="MS"):
        tr = d[d["known_" + h] < m]
        te = d[(d["day"] >= m) & (d["day"] < m + pd.offsets.MonthBegin(1))]
        if len(tr) < 500 or tr["y_" + h].nunique() < 2 or not len(te):
            continue
        a = fit_rate(tr, h)
        b = fit_logit(tr, h)
        out.append(te.assign(A=[rate(a, s) for s in te["symbol"]], B=logit(b, te[COLS].values)))
    return pd.concat(out) if out else d.head(0).assign(A=[], B=[])


def train(now, syms=None):
    """Both models for each class and horizon, with their unseen-day record. Only finished days whose outcome is known
    before the 1st of this month are used to fit."""
    cut = pd.Timestamp(datetime.fromtimestamp(now, timezone.utc).date().replace(day=1))
    out = {"version": VERSION, "cutoff": str(cut.date()), "trainedAt": int(now), "models": {}}
    daily = {s: odds.daily(s, now) for s in (syms or config.base())}
    for cls in ("stock", "crypto"):
        t = table(daily, cls)
        for h in H:
            d = t.dropna(subset=COLS + ["y_" + h]) if len(t) else t
            tr = d[d["known_" + h] < cut] if len(d) else d
            if len(tr) < 500 or tr["y_" + h].nunique() < 2:
                continue
            o = walk(t[t["known_" + h] < cut], h)
            if not len(o):
                continue
            diff, p = better(o, h)
            y = o["y_" + h]
            champ = "B" if diff > 0 and p < P_MAX else "A"
            out["models"][f"{cls}|{h}"] = {
                "A": fit_rate(tr, h),
                "B": fit_logit(tr, h),
                "champion": champ,
                "brierGain": round(diff, 6),
                "p": round(p, 4),
                "trainDays": len(tr),
                "from": str(o["day"].min().date()),
                "to": str(o["day"].max().date()),
                "test": {m: measure(o[m], y) for m in "AB"},
            }
    return out


# ---------- the current models ----------
_lock = threading.Lock()


def models(now=None, fit=False):
    """The saved models, refitted once a month. fit=False never trains (a page must not wait for it)."""
    now = int(now or time.time())
    with bookdb.db() as c:
        m = bookdb.get(c, "forecast_models")
    cut = str(datetime.fromtimestamp(now, timezone.utc).date().replace(day=1))
    if not fit or (m and m["version"] == VERSION and m["cutoff"] == cut):
        return m
    with _lock:
        with bookdb.db() as c:
            tried = bookdb.get(c, "forecast_tried", 0)
        if now - tried < DAY:
            return m  # too little history: look again tomorrow, not every minute
        new = train(now)
        if not new["models"]:
            with bookdb.db(True) as c:
                bookdb.put(c, "forecast_tried", now)
            return m
        with bookdb.db(True) as c:
            log = bookdb.get(c, "forecast_log", [])
            log.append(
                {
                    "cutoff": new["cutoff"],
                    "at": int(now),
                    "models": {
                        k: {"champion": v["champion"], "p": v["p"], "test": v["test"]} for k, v in new["models"].items()
                    },
                }
            )
            bookdb.put(c, "forecast_models", new)
            bookdb.put(c, "forecast_log", log[-36:])
        return new


# ---------- one live forecast ----------
def sessions_after(now, n):
    """Close time of the n-th US session that has not started yet."""
    cal = market._calendar()
    t = pd.Timestamp(int(now), unit="s", tz="UTC")
    s = cal.minute_to_session(cal.next_open(t), direction="next")
    for _ in range(n - 1):
        s = cal.next_session(s)
    return int(cal.session_close(s).timestamp())


def _last_close(now):
    return int(market._calendar().previous_close(pd.Timestamp(int(now), unit="s", tz="UTC")).timestamp())


def ends(sym, h, now):
    cls = config.asset_class(sym)
    k = H[h][cls]
    return int(now) + k * DAY if cls == "crypto" else sessions_after(now, k)


def _closes(sym, q, now):
    """Closes one day apart, the last one is the price now. Crypto: the same hour on each earlier day. Stocks: one per
    session."""
    if config.asset_class(sym) == "stock":
        d = odds.daily(sym, now)
        day = datetime.fromtimestamp(q["asOf"] - 1, odds.NY).date()
        d = [x for x in d if x[0] < day] + [(day, q["price"])]
        return unsplit([x for _, x in d[-NEED - 5 :]]) if len(d) >= NEED else None
    with vault.engine() if vault.in_engine(sym) else vault.db() as c:
        b = {
            r["ts"] + BAR: r["close"]
            for r in c.execute(
                "SELECT ts,close FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts>=? AND"
                " ts<=?",
                (sym, config.TIMEFRAME, now - (NEED + 2) * DAY, now),
            )
        }
    out = [q["price"]]
    end = int(now) // BAR * BAR
    for k in range(1, NEED):
        x = next((b[t] for t in range(end - k * DAY, end - k * DAY - 3 * BAR - 1, -BAR) if t in b), None)
        if x is None:
            return None
        out.append(x)
    return np.array(out[::-1])


def make(sym, h, now=None, m=None, q=None, leads=None):
    """{"A": p, "B": p, "shown": "A"|"B", ...} for one asset and horizon, or {"why": reason}. Nothing is saved here."""
    now = int(now or time.time())
    m = m or models(now)
    cls = config.asset_class(sym)
    k = m and m["models"].get(f"{cls}|{h}")
    if not k:
        return {"why": "The forecast model has not been trained yet. It needs the long price history."}
    if q is None:
        with vault.db() as v, vault.engine() as e:
            q = vault.quote(v, e, sym, now, vault._clock(now), vault._sources(e))
    if q["price"] is None:
        return {"why": "There is no price for it yet."}
    if q["state"] not in ("ok", "closed"):
        return {
            "why": (
                "The price is old ("
                + (q["reason"] or "stale").lower()
                + "), so a forecast would be wrong from the start."
            )
        }
    c = _closes(sym, q, now)
    p = {"A": rate(k["A"], sym)}
    if c is not None:
        x = inputs(c).iloc[-1]
        lead = LEADER[cls]
        if lead == sym:
            lc = c
        else:
            if leads is None:
                leads = {}
            if lead not in leads:
                with vault.db() as v, vault.engine() as e:
                    lq = vault.quote(v, e, lead, now, vault._clock(now), vault._sources(e))
                leads[lead] = (
                    _closes(lead, lq, now) if lq["price"] is not None and lq["state"] in ("ok", "closed") else None
                )
            lc = leads[lead]
        x = [*x.values, leader_move(lc).iloc[-1] if lc is not None else np.nan]
        if not np.isnan(x).any():
            p["B"] = float(logit(k["B"], x))
    shown = k["champion"] if k["champion"] in p else "A"
    pu = p[shown]
    return {
        **p,
        "shown": shown,
        "pUp": pu,
        "call": call_of(pu),
        "endsAt": ends(sym, h, now),
        "price": q["price"],
        "priceAt": q["asOf"],
        "test": k["test"][shown],
        "from": k["from"],
        "to": k["to"],
        "champion": k["champion"],
        "inTest": vault.in_engine(sym),
    }


def view(sym, h, f):
    """What the page and the assistant show."""
    if "why" in f:
        return {"symbol": sym, "horizon": h, "why": f["why"]}
    up = f["pUp"]
    t = f["test"]
    pct = round(100 * (up if f["call"] != "down" else 1 - up))
    return {
        "symbol": sym,
        "horizon": h,
        "call": f["call"],
        "pct": pct,
        "pUp": round(up, 4),
        "up": round(100 * up),
        "down": 100 - round(100 * up),
        "endsAt": f["endsAt"],
        "price": f["price"],
        "priceAt": f["priceAt"],
        "model": NAMES[f["shown"]],
        "hitRate": t["hitRate"] and round(100 * t["hitRate"]),
        "calls": t["calls"],
        "alwaysUp": t["alwaysUp"] and round(100 * t["alwaysUp"]),
        "from": f["from"][:4],
        "edge": edge(t),
        "inTest": f["inTest"],
        "second": second(f),
    }


def second(f):
    """The other model's opinion, shown as a second opinion only."""
    o = "B" if f["shown"] == "A" else "A"
    if o not in f:
        return None
    c = call_of(f[o])
    return {"model": NAMES[o], "call": c, "pct": round(100 * (1 - f[o] if c == "down" else f[o]))}


def edge(t):
    """True only when the calls were right clearly more often than both a coin and always saying 'up'."""
    return bool(t["hitRate"] is not None and t["low"] > 0.5 and t["low"] > t["alwaysUp"])


def ask(sym, h="1d", now=None):
    """A forecast for the user, saved with its time before the outcome is known."""
    now = int(now or time.time())
    f = make(sym, h, now)
    if "why" not in f:
        save("ask", sym, h, f, now, now // 3600)
    return view(sym, h, f)


def save(kind, sym, h, f, now, slot, only=None):
    with bookdb.db(True) as c:
        for m in "AB":
            if m in f and (kind == "auto" or m == f["shown"]):
                c.execute(
                    "INSERT OR IGNORE INTO"
                    " forecasts(kind,symbol,asset_class,horizon,model,shown,version,issued_at,slot,price,price_at,ends_at,p_up,call)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        kind,
                        sym,
                        config.asset_class(sym),
                        h,
                        m,
                        int(m == f["shown"]),
                        VERSION,
                        now,
                        slot,
                        f["price"],
                        f["priceAt"],
                        f["endsAt"],
                        round(f[m], 5),
                        call_of(f[m]),
                    ),
                )


def issue(now=None):
    """One automatic forecast per asset, horizon and model: crypto once per UTC day, stocks once per coming session."""
    now = int(now or time.time())
    m = models(now)
    if not m or not m["models"]:
        return 0
    n = 0
    leads = {}
    with bookdb.db() as c:
        done = {
            (r["symbol"], r["horizon"], r["slot"])
            for r in c.execute(
                "SELECT symbol,horizon,slot FROM forecasts WHERE kind='auto' AND issued_at>?", (now - 12 * DAY,)
            )
        }
    clock = None
    for s in config.base():
        for h in H:
            slot = now // DAY if config.asset_class(s) == "crypto" else ends(s, h, now)
            if (s, h, slot) in done:
                continue
            with vault.db() as v, vault.engine() as e:
                clock = clock or vault._clock(now)
                q = vault.quote(v, e, s, now, clock, vault._sources(e))
            f = make(s, h, now, m, q, leads)
            if "why" in f:
                continue
            if config.asset_class(s) == "stock" and (q["state"] != "closed" or q["asOf"] < _last_close(now) - BAR):
                continue  # tested from close to close, so the record starts from a close too
            save("auto", s, h, f, now, slot)
            n += 1
    return n


# ---------- scoring ----------
def end_price(sym, end, now):
    """The stored close at the end time. Only if that hour is still missing 3 hours later, an earlier one (2 hours at
    most). None when there is no real price."""
    stock = config.asset_class(sym) == "stock"
    top = (
        end if stock else end // BAR * BAR
    )  # some sources start stock bars at half past, so the last one runs past the close
    with vault.engine() if vault.in_engine(sym) else vault.db() as c:
        b = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts>? AND ts<=? ORDER"
                " BY ts",
                (sym, config.TIMEFRAME, end - 6 * BAR, top - 1 if stock else top - BAR),
            )
        ]
    b = [
        x
        for x in dq.mark(sym, b, BAR)
        if not x.get("frozen") and x["ts"] + BAR >= top - (2 * BAR if now - end > 3 * BAR else 0)
    ]
    return b[-1]["close"] if b else None


def score(now=None):
    """Scores every forecast whose time is up. One without a real price 3 days later is void, never guessed."""
    now = int(now or time.time())
    n = 0
    with bookdb.db() as c:
        due = c.execute(
            "SELECT * FROM forecasts WHERE outcome IS NULL AND ends_at<=?", (now - BAR,)
        ).fetchall()  # an hour later the last bar is complete and stored
    for r in due:
        p = end_price(r["symbol"], r["ends_at"], now)
        out = None
        if p is None:
            if now - r["ends_at"] > 3 * DAY:
                out = "void"
        elif p == r["price"] or (r["asset_class"] == "stock" and abs(p / r["price"] - 1) > odds.SPLIT):
            out = "void"
        else:
            out = "up" if p > r["price"] else "down"
        if out is None:
            continue
        ok = None if out == "void" or r["call"] == "unclear" else int(out == r["call"])
        with bookdb.db(True) as c:
            c.execute(
                "UPDATE forecasts SET end_price=?, outcome=?, correct=?, scored_at=? WHERE id=? AND outcome IS NULL",
                (p, out, ok, now, r["id"]),
            )
            n += 1
    return n


def _live(rows):
    y = [r["outcome"] == "up" for r in rows]
    m = (
        measure([r["p_up"] for r in rows], y)
        if rows
        else {"days": 0, "calls": 0, "hits": 0, "hitRate": None, "brier": None, "alwaysUp": None}
    )
    return {**m, "enough": m["calls"] >= MIN_LIVE}


def board(now=None):
    """The forecast scoreboard: each class and horizon, the past unseen test beside the live record, for the shown model
    and its challenger."""
    now = int(now or time.time())
    m = models(now)
    out = {
        "version": VERSION,
        "groups": [],
        "ready": bool(m and m["models"]),
        "cutoff": m and m["cutoff"],
        "minLive": MIN_LIVE,
    }
    with bookdb.db() as c:
        rows = c.execute(
            "SELECT * FROM forecasts WHERE kind='auto' AND outcome IN ('up','down') ORDER BY ends_at"
        ).fetchall()
        out["waiting"] = c.execute("SELECT COUNT(*) FROM forecasts WHERE shown=1 AND outcome IS NULL").fetchone()[0]
        out["recent"] = [
            {
                "symbol": r["symbol"],
                "display": vault.display(r["symbol"]),
                "horizon": r["horizon"],
                "call": r["call"],
                "pct": round(100 * (1 - r["p_up"] if r["call"] == "down" else r["p_up"])),
                "kind": r["kind"],
                "issuedAt": r["issued_at"],
                "endsAt": r["ends_at"],
                "price": r["price"],
                "endPrice": r["end_price"],
                "outcome": r["outcome"],
                "correct": r["correct"],
            }
            for r in c.execute(
                "SELECT * FROM forecasts WHERE shown=1 ORDER BY COALESCE(scored_at,0) DESC, issued_at DESC, symbol"
                " LIMIT 40"
            )
        ]
        log = bookdb.get(c, "forecast_log", [])
    for k, v in ((m or {}).get("models") or {}).items():
        cls, h = k.split("|")
        sel = [r for r in rows if r["asset_class"] == cls and r["horizon"] == h]
        ch = v["champion"]
        other = "A" if ch == "B" else "B"
        sh = [r for r in sel if r["shown"]]
        half = len(sh) // 2
        out["groups"].append(
            {
                "assetClass": cls,
                "horizon": h,
                "model": NAMES[ch],
                "challenger": NAMES[other],
                "p": v["p"],
                "from": v["from"],
                "to": v["to"],
                "test": v["test"][ch],
                "challengerTest": v["test"][other],
                "edge": edge(v["test"][ch]),
                "live": _live(sh),
                "challengerLive": _live([r for r in sel if not r["shown"]]),
                "trend": [_live(sh[:half])["hitRate"], _live(sh[half:])["hitRate"]] if half >= MIN_LIVE else None,
            }
        )
    out["trainings"] = len(log)
    return out


def tick(now=None):
    score(now)
    models(now, fit=True)
    return issue(now)
