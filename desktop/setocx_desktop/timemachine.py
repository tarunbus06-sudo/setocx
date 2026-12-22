"""The time machine (replay-v1): the bot's price rules traded again on old dates with virtual money, what each market
situation taught it, and practice on old dates for the person.

Registered in tradebot/docs/CHAMPION_CHALLENGER.md, Amendment 8. Everything lives in training.db. The engine's databases
are opened read-only, and no replayed trade ever counts for the paper
account, the ready check, the switch-off or the trade-memory rules. Old headlines are not stored before 29 April 2026,
so the replay has no news check.
"""

import bisect, contextlib, pathlib, re, sqlite3, threading, time, uuid
import numpy as np, pandas as pd
from datetime import datetime, timezone
from tradebot import backtest as bt, config, learn, learn_ml as ml, ranker
from . import bookdb, paths, trust, vault


def _ts(s):
    return int(datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


DAY = 86400
OLD_RISK, OLD_SHARE = (
    0.005,
    0.25,
)  # sizing registered for the replay (Amendment 8). Amendment 10 changed only the live paper accounts
LOCK, TEST_END = _ts("2024-07-01"), _ts("2026-12-19")
PICK_N, PICK_DAYS, PICK_P, TEST_N, TEST_DAYS, LATE = 100, 40, 0.05, 50, 20, 30
SITUATIONS = {
    "calm-rise": "Calm rise",
    "rough-rise": "Rough rise",
    "calm-fall": "Calm fall",
    "rough-fall": "Rough fall",
}
EVENTS = (
    ("covid", "Covid crash", "2020-02-20", "2020-03-31", "Markets fell very fast as the world went into lockdown."),
    ("vaccine", "Vaccine rally", "2020-11-09", "2021-02-12", "Good vaccine news pushed stocks and coins up."),
    (
        "crypto2021",
        "Crypto crash of May 2021",
        "2021-05-10",
        "2021-07-20",
        "Coins lost about half their value in weeks.",
    ),
    ("peak2021", "Run to the 2021 peak", "2021-10-01", "2021-11-10", "Coins and tech stocks climbed to record highs."),
    (
        "bear2022",
        "Bear market of 2022",
        "2022-01-04",
        "2022-10-12",
        "Interest rates rose quickly and stocks fell for most of the year.",
    ),
    (
        "luna",
        "Terra and Luna collapse",
        "2022-05-05",
        "2022-06-18",
        "A large stablecoin failed and pulled the coin market down.",
    ),
    ("ftx", "FTX collapse", "2022-11-06", "2022-11-30", "One of the biggest coin exchanges went bankrupt."),
    ("banks", "US bank failures", "2023-03-08", "2023-03-31", "Silicon Valley Bank and others failed."),
    ("ai2023", "AI rally of 2023", "2023-05-01", "2023-07-31", "Nvidia and other AI stocks jumped."),
    ("etf", "Bitcoin ETF rally", "2024-01-10", "2024-03-14", "US funds that hold Bitcoin were approved."),
    (
        "yen",
        "Summer shock of 2024",
        "2024-07-17",
        "2024-08-09",
        "Tech stocks slid, then one very bad day hit markets worldwide.",
    ),
    ("election", "US election rally", "2024-11-05", "2024-12-17", "Stocks and coins rose after the US election."),
    ("tariffs", "Tariff crash", "2025-02-19", "2025-04-08", "New US tariffs shook markets."),
    ("rebound", "Tariff rebound", "2025-04-09", "2025-06-30", "Most tariffs were paused and prices recovered."),
    ("coins2025", "Coin drop of autumn 2025", "2025-10-06", "2025-11-21", "Coins fell sharply from record highs."),
)

WORDS = (
    ("rebound", r"tariff.*rebound|rebound.*tariff"),
    ("luna", r"\bluna\b|\bterra\b"),
    ("ftx", r"\bftx\b"),
    ("covid", r"covid|corona|pandemic|2020 crash|crash (of|in) 2020"),
    ("vaccine", r"vaccine"),
    ("peak2021", r"2021 peak|peak (of|in) 2021"),
    ("crypto2021", r"may 2021|crypto crash|2021 crash|crash (of|in) 2021"),
    ("bear2022", r"bear market|2022 crash|crash (of|in) 2022|rate (hikes?|rises?)"),
    ("banks", r"bank (failures?|crisis)|silicon valley bank"),
    ("ai2023", r"\bai (rally|boom)( of 2023)?"),
    ("etf", r"\betf\b"),
    ("yen", r"(summer|august) (shock )?(of )?2024|yen (shock|crash)"),
    ("election", r"election"),
    ("tariffs", r"tariff"),
    ("coins2025", r"(autumn|october|november) (of )?2025"),
)


def find_event(text):
    """The old event named in a question, or None."""
    return next((k for k, p in WORDS if re.search(p, text, re.I)), None)


DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS trades(id TEXT PRIMARY KEY, symbol TEXT, asset_class TEXT, direction TEXT, t INTEGER, filled_at INTEGER, closed_at INTEGER, fill REAL, stop REAL, target REAL, status TEXT, ret REAL, r REAL,
  score REAL, situation TEXT, why TEXT, against TEXT);
CREATE INDEX IF NOT EXISTS trades_t ON trades(t);
CREATE TABLE IF NOT EXISTS practice(id TEXT PRIMARY KEY, trade_id TEXT, event TEXT, asked_at INTEGER, action TEXT, answered_at INTEGER, r REAL);
"""


@contextlib.contextmanager
def db(write=False):
    c = sqlite3.connect(str(paths.data_dir() / "training.db"), timeout=30)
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


class PracticeError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message, self.code = message, code


# ---------- which situation was it? ----------
class Leader:
    """SPY or BTC-USD by day. at(t) uses only days that ended before the day of t."""

    def __init__(self, df):
        _, days, dc = ml._daily(df)
        self.days = np.asarray(days)
        dc = np.asarray(dc, float)
        n = len(dc)
        self.up = np.full(n, np.nan)
        v = np.full(n, np.nan)
        self.rough = np.full(n, np.nan)
        ret = np.diff(np.log(dc))
        for i in range(n):
            if i >= 49:
                self.up[i] = dc[i] > dc[i - 49 : i + 1].mean()
            if i >= 20:
                v[i] = ret[i - 20 : i].std()
        for i in range(n):
            w = v[max(0, i - 250) : i]
            w = w[~np.isnan(w)]
            if len(w) >= 60:
                self.rough[i] = v[i] > np.median(w)

    def at(self, t):
        i = bisect.bisect_left(self.days, t // DAY) - 1
        if i < 0 or np.isnan(self.up[i]) or np.isnan(self.rough[i]):
            return None
        return ("rough" if self.rough[i] else "calm") + ("-rise" if self.up[i] else "-fall")


# ---------- the replay ----------
def replay(bars):
    """Every idea of the price rules on these bars with its result: [dict], oldest first."""
    from . import today

    setup = config.SETUP_1H
    table = bt.decision_table(bars, {}, setup)
    rows, tsl = bt.bar_rows(bars)
    lead = {k: Leader(bars[s]) if s in bars else None for k, s in (("stock", "SPY"), ("crypto", "BTC-USD"))}
    info = {}

    def make(t, group):
        out = []
        for _, sym, f, ns in group:
            i = ranker.evaluate(sym, f, ns, t, None, False, setup)
            if i and i["score"] >= ml.MIN_SCORE:
                info[t, sym, i["direction"]] = i
                out.append(i)
        return out

    out = []
    for x in bt.run_generic(table, rows, tsl, setup, make, top=10**6)[0]:
        i = info[x["t"], x["symbol"], x["direction"]]
        s = 1 if x["direction"] == "long" else -1
        l = rows[x["symbol"]]
        k = bisect.bisect_left(tsl[x["symbol"]], x["t"])
        while l[k].get("frozen"):
            k += 1
        fill = l[k]["open"]
        L = lead[x["asset_class"]]
        why, against, _ = today.reasons({"evidenceFor": i["evidence_for"], "evidenceAgainst": i["evidence_against"]})
        out.append(
            {
                "id": f"{x['symbol']}-{x['direction']}-{x['t']}",
                "symbol": x["symbol"],
                "asset_class": x["asset_class"],
                "direction": x["direction"],
                "t": x["t"],
                "filled_at": l[k]["ts"],
                "closed_at": x["closed_ts"],
                "fill": fill,
                "stop": fill - s * abs(i["entry"] - i["stop"]),
                "target": fill + s * abs(i["target"] - i["entry"]),
                "status": x["status"],
                "ret": x["ret"],
                "r": x["r"],
                "score": i["score"],
                "situation": L.at(x["t"]) if L else None,
                "why": why,
                "against": against,
            }
        )
    return sorted(out, key=lambda x: (x["t"], x["id"]))


# ---------- what it learned ----------
def _known(x):
    return x["closed_at"] + (0 if x["status"] == "expired" else config.BAR_SECONDS)


def _avg(x):
    return sum(y["r"] for y in x) / len(x) if x else None


def _days(x):
    return len({y["t"] // DAY for y in x})


def _r(x):
    return None if x is None else round(x, 3)


def _p(x, side, seed):
    return ml.mean_gt0_p([{"t": y["t"], "r": y["r"] * (1 if side == "prefer" else -1)} for y in x], seed)


def turned(side, late):
    return len(late) >= LATE and (sum(late) > 0 if side == "avoid" else sum(late) < 0)


FREEZE_N = 1000


def once(new, trades, saved):
    """The locked period is judged a single time. Later replays keep that verdict and can only withdraw a lesson, for
    good. Too little history gives no verdict to keep yet."""
    if not saved:
        return new, new if min(new["train"]["n"], new["test"]["n"]) >= FREEZE_N else None
    by = {(c["situation"], c["kind"]): c["new"] for c in new["cells"]}
    for c in saved["cells"]:
        c["new"] = by[c["situation"], c["kind"]]
        late = [
            x["r"]
            for x in trades
            if x["t"] >= TEST_END and x["situation"] == c["situation"] and "-".join(trust.kind(x)) == c["kind"]
        ][-LATE:]
        if c["state"] == "confirmed" and turned(c["side"], late):
            c["state"] = "withdrawn"
    saved["confirmed"] = sum(c["state"] == "confirmed" for c in saved["cells"])
    return saved, saved


def lessons(trades):
    """Amendment 8, steps 1 to 3."""
    tr = [x for x in trades if x["t"] < LOCK and _known(x) <= LOCK and x["situation"]]
    te = [x for x in trades if LOCK <= x["t"] < TEST_END and x["situation"]]
    new = [x for x in trades if x["t"] >= TEST_END and x["situation"]]
    cells = []
    for n, (s, k) in enumerate((s, k) for s in SITUATIONS for k in trust.KINDS):
        f = lambda l: [x for x in l if x["situation"] == s and trust.kind(x) == k]
        a, b, c = f(tr), f(te), f(new)
        m = _avg(a)
        side = None
        if len(a) >= PICK_N and _days(a) >= PICK_DAYS and m:
            w = "avoid" if m < 0 else "prefer"
            p = _p(a, w, 11000 + n)
            if p < PICK_P:
                side = w
        cells.append(
            {
                "situation": s,
                "kind": "-".join(k),
                "name": trust.KINDS[k],
                "side": side,
                "train": {
                    "n": len(a),
                    "avgR": _r(m),
                    "p": _p(a, "avoid" if (m or 0) < 0 else "prefer", 11000 + n) if a else None,
                },
                "test": {"n": len(b), "avgR": _r(_avg(b)), "p": None},
                "new": {"n": len(c), "avgR": _r(_avg(c))},
                "state": "none",
                "_b": b,
                "_c": c,
            }
        )
    picked = [c for c in cells if c["side"]]
    for n, c in enumerate(picked):
        b = c["_b"]
        m = _avg(b)
        c["test"]["p"] = p = _p(b, c["side"], 12000 + n) if b else None
        ok = (
            len(b) >= TEST_N
            and _days(b) >= TEST_DAYS
            and (m < 0) == (c["side"] == "avoid")
            and m != 0
            and p < 0.05 / len(picked)
        )
        c["state"] = "confirmed" if ok else "failed"
        late = [x["r"] for x in c["_c"]][-LATE:]
        if ok and turned(c["side"], late):
            c["state"] = "withdrawn"
    bad = {(c["situation"], c["kind"]) for c in picked if c["side"] == "avoid"}
    kept = [x for x in te if (x["situation"], "-".join(trust.kind(x))) not in bad]
    d, p = learn.paired_bootstrap(kept, te, 13000) if te and kept and bad else (None, None)
    for c in cells:
        del c["_b"], c["_c"]
    return {
        "cells": cells,
        "picked": len(picked),
        "confirmed": sum(c["state"] == "confirmed" for c in cells),
        "train": {"n": len(tr), "avgR": _r(_avg(tr))},
        "test": {"n": len(te), "avgR": _r(_avg(te))},
        "filtered": {"n": len(kept), "avgR": _r(_avg(kept)), "diff": d, "p": p},
    }


def _hold(df, a, b):
    """Percent change of just holding it over the event, after costs."""
    if df is None:
        return None
    x = df[(df["ts"] >= a) & (df["ts"] < b)]
    if len(x) < 2 or x["ts"].iloc[0] - a > 5 * DAY:
        return None
    cls = config.asset_class(x["symbol"].iloc[0]) if "symbol" in x else "stock"
    return round(float((x["close"].iloc[-1] / x["open"].iloc[0] * (1 - 2 * config.COST_BPS[cls] / 1e4) - 1) * 100), 1)


def _book(x):
    return {**x, "who": "bot", "mark": None, "tags": {}}


def events(trades, bars):
    """A fresh £10,000 for every old event. Trades that open inside its dates are followed to their end."""
    from . import paperbook

    out = []
    for k, name, a, b, text in EVENTS:
        t0, t1 = _ts(a), _ts(b) + DAY
        l = [x for x in trades if t0 <= x["t"] < t1]
        r = paperbook.account([_book(x) for x in l], t0, t1, OLD_RISK, OLD_SHARE)
        by = {}
        for x in r["closed"]:
            by.setdefault(trust.KINDS[trust.kind(x)], []).append(x["pnl"])
        best = sorted(((sum(v), n) for n, v in by.items()), reverse=True)
        out.append(
            {
                "key": k,
                "name": name,
                "from": a,
                "to": b,
                "text": text,
                "trades": len(r["closed"]),
                "leftOut": len(r["leftOut"]),
                "profit": r["profit"],
                "profitPct": r["profitPct"],
                "winRate": r["winRate"],
                "drawdownPct": r["drawdownPct"],
                "avgR": _r(_avg(r["closed"])),
                "spy": _hold(bars.get("SPY"), t0, t1),
                "btc": _hold(bars.get("BTC-USD"), t0, t1),
                "coinsOnly": bool(l) and all(x["asset_class"] == "crypto" for x in l),
                "locked": t1 > LOCK,
                "bestKind": {"name": best[0][1], "pnl": round(best[0][0], 2)} if best and best[0][0] > 0 else None,
                "worstKind": {"name": best[-1][1], "pnl": round(best[-1][0], 2)} if best and best[-1][0] < 0 else None,
            }
        )
    return out


def build(now=None):
    """Replays everything up to last Sunday and stores it. Takes about half a minute."""
    now = int(now or time.time())
    cut = learn.last_sunday(now)
    with vault.engine() as e:
        bars, _ = learn.load_before(e, cut, 12 * 365)
    bars = {
        s: d for s, d in bars.items() if s not in config.ADDED
    }  # Amendment 9: the same assets as when the lessons were judged
    for s, d in bars.items():
        d["symbol"] = s
    tr = replay(bars) if bars else []
    with db() as c:
        les, keep = once(lessons(tr), tr, bookdb.get(c, "verdict"))
    res = {
        "builtAt": now,
        "upTo": cut,
        "version": "replay-v1",
        "trades": len(tr),
        "from": tr[0]["t"] if tr else None,
        "to": tr[-1]["t"] if tr else None,
        "avgR": _r(_avg(tr)),
        "winRate": round(sum(x["r"] > 0 for x in tr) / len(tr), 3) if tr else None,
        "events": events(tr, bars),
        "lessons": les,
    }
    with db(True) as c:
        c.execute("DELETE FROM trades")
        c.executemany(
            f"INSERT INTO trades VALUES({','.join('?' * 17)})",
            [
                tuple(
                    x[k]
                    for k in (
                        "id",
                        "symbol",
                        "asset_class",
                        "direction",
                        "t",
                        "filled_at",
                        "closed_at",
                        "fill",
                        "stop",
                        "target",
                        "status",
                        "ret",
                        "r",
                        "score",
                        "situation",
                        "why",
                        "against",
                    )
                )
                for x in tr
            ],
        )
        bookdb.put(c, "result", res)
        if keep:
            bookdb.put(c, "verdict", keep)
    _cache["key"] = None
    return res


_cache = {"key": None, "now": {}}
_busy = threading.Lock()
state = {"error": "", "running": False}


def result():
    with db() as c:
        return bookdb.get(c, "result")


def situation_now(e, now):
    """{"stock": ..., "crypto": ...}: today's situation, by the same rule as in the replay."""
    if _cache["key"] != (config.DB_PATH, now // 1800):
        out = {}
        for k, s in (("stock", "SPY"), ("crypto", "BTC-USD")):
            r = [
                x for x in candles(s, now - 600 * DAY, now) if x["ts"] + config.BAR_SECONDS <= now
            ]  # history and live prices, like the replay
            out[k] = Leader(pd.DataFrame(r)).at(now) if len(r) > 60 else None
        _cache.update(key=(config.DB_PATH, now // 1800), now=out)
    return _cache["now"]


def lesson_for(res, sit, cls, direction):
    """The confirmed lesson for this kind of idea in today's situation, or None."""
    s = sit.get(cls)
    return (
        next(
            (
                c
                for c in res["lessons"]["cells"]
                if c["state"] == "confirmed" and c["situation"] == s and c["kind"] == f"{cls}-{direction}"
            ),
            None,
        )
        if res and s
        else None
    )


# ---------- practice on old dates ----------
BEFORE, AFTER = 120, 24


def candles(sym, a, b):
    """Stored hourly bars from the live and the history database, oldest first."""
    out = {}
    with vault.engine() as e:
        files = learn.history_paths(e)
        q = (
            "SELECT ts,open,high,low,close FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND"
            " ts>=? AND ts<? ORDER BY ts"
        )
        p = (sym, config.TIMEFRAME, a, b)
        for f in files:
            h = sqlite3.connect(pathlib.Path(f).resolve().as_uri() + "?mode=ro", uri=True)
            h.row_factory = sqlite3.Row
            try:
                out.update({r["ts"]: dict(r) for r in h.execute(q, p)})
            finally:
                h.close()
        out.update({r["ts"]: dict(r) for r in e.execute(q, p)})
    return [out[k] for k in sorted(out)]


def _range(event):
    if not event:
        return 0, 2**40
    ev = next((x for x in EVENTS if x[0] == event), None)
    if not ev:
        raise PracticeError("I don't know that event", 404)
    return _ts(ev[2]), _ts(ev[3]) + DAY


def question(event=None, now=None):
    """The next old idea with its asset and date hidden. The open question stays the same until it is answered, so a
    hard one can't be skipped by reloading."""
    a, b = _range(event)
    now = int(now or time.time())
    with db(True) as c:
        p = c.execute(
            "SELECT p.id pid, t.* FROM practice p JOIN trades t ON t.id=p.trade_id WHERE p.action IS NULL AND"
            " COALESCE(p.event,'')=? ORDER BY p.asked_at LIMIT 1",
            (event or "",),
        ).fetchone()
        if not p:
            t = c.execute(
                "SELECT * FROM trades WHERE t>=? AND t<? AND id NOT IN (SELECT trade_id FROM practice) ORDER BY"
                " RANDOM() LIMIT 1",
                (a, b),
            ).fetchone()
            if not t:
                raise PracticeError(
                    (
                        "There are no more old ideas here. Choose another event."
                        if c.execute("SELECT 1 FROM trades LIMIT 1").fetchone()
                        else "The time machine is still preparing the old dates. Try again in a few minutes."
                    ),
                    404,
                )
            i = uuid.uuid4().hex[:12]
            c.execute(
                "INSERT INTO practice(id,trade_id,event,asked_at) VALUES(?,?,?,?)", (i, t["id"], event or "", now)
            )
            p = {**dict(t), "pid": i}
        p = dict(p)
    l = [x for x in candles(p["symbol"], p["t"] - 60 * DAY, p["t"]) if x["ts"] + config.BAR_SECONDS <= p["t"]][-BEFORE:]
    px = l[-1]["close"] if l else p["fill"]
    f = lambda x: round(x / px * 100, 3)
    s = 1 if p["direction"] == "long" else -1
    return {
        "id": p["pid"],
        "assetClass": p["asset_class"],
        "direction": p["direction"],
        "why": p["why"],
        "against": p["against"],
        "situation": SITUATIONS.get(p["situation"]),
        "score": round(p["score"]),
        "line": [f(x["close"]) for x in l],
        "stop": f(px - s * abs(p["fill"] - p["stop"])),
        "target": f(px + s * abs(p["target"] - p["fill"])),
    }


def answer(i, action, now=None):
    """Saves the choice, then shows what really happened."""
    now = int(now or time.time())
    with db(True) as c:
        p = c.execute(
            "SELECT p.action, t.* FROM practice p JOIN trades t ON t.id=p.trade_id WHERE p.id=?", (i,)
        ).fetchone()
        if not p:
            raise PracticeError("This question has ended. Ask for a new one.", 404)
        if p["action"]:
            raise PracticeError("You already answered this one", 409)
        c.execute("UPDATE practice SET action=?, answered_at=?, r=? WHERE id=?", (action, now, p["r"], i))
    l = candles(p["symbol"], p["t"] - 60 * DAY, p["closed_at"] + AFTER * 3600)
    n = sum(x["ts"] + config.BAR_SECONDS <= p["t"] for x in l)
    px = l[n - 1]["close"] if n else p["fill"]
    l, k = l[max(0, n - BEFORE) :], min(n, BEFORE)
    return {
        "symbol": p["symbol"],
        "display": vault.display(p["symbol"]),
        "name": config.NAMES.get(p["symbol"], p["symbol"]),
        "direction": p["direction"],
        "t": p["t"],
        "closedAt": p["closed_at"],
        "status": p["status"],
        "ret": p["ret"],
        "r": p["r"],
        "action": action,
        "good": (p["r"] > 0) == (action == "paper"),
        "line": [round(x["close"] / px * 100, 3) for x in l],
        "shown": k,
        "score": score(),
    }


def score():
    """Ideas the person took against the ideas skipped. If choosing adds nothing, both averages are the same."""
    with db() as c:
        l = c.execute("SELECT action, r FROM practice WHERE action IS NOT NULL").fetchall()
    g = lambda a: [x["r"] for x in l if x["action"] == a]
    t, s = g("paper"), g("skip")
    m = lambda x: {
        "n": len(x),
        "avgR": round(sum(x) / len(x), 3) if x else None,
        "won": round(sum(y > 0 for y in x) / len(x), 3) if x else None,
    }
    return {
        "taken": m(t),
        "skipped": m(s),
        "text": (
            "Answer at least 30 of each kind before this says anything."
            if min(len(t), len(s)) < 30
            else (
                "The ideas you took did better than the ones you skipped."
                if m(t)["avgR"] > m(s)["avgR"]
                else "The ideas you skipped did better than the ones you took."
            )
        ),
    }


def practised(since):
    """How many old ideas the person decided on since then."""
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM practice WHERE answered_at>=?", (int(since),)).fetchone()[0]


# ---------- page, voice, background ----------
def pence(r):
    return f"{'lost' if r < 0 else 'made'} about {abs(r) * 100:.0f}p for every £1 it risked"


def lesson_text(c):
    """One lesson in plain words."""
    what = "Be careful" if c["side"] == "avoid" else "Better than usual"
    return (
        f"{c['name']} in a {SITUATIONS[c['situation']].lower()}: the bot {pence(c['test']['avgR'])}, over"
        f" {c['test']['n']} later trades kept apart from that training. {what}, but it is a lead, not proof."
    )


def event_text(e):
    r = (
        f"{e['name']} ({e['from']} to {e['to']}): the bot made {e['trades']} virtual trades and"
        f" {'made' if e['profit'] >= 0 else 'lost'} £{abs(e['profit']):,.0f} of £10,000 ({e['profitPct']:+.1f}%)."
    )
    h = [f"{n} {e[k]:+.1f}%" for n, k in (("SPY", "spy"), ("Bitcoin", "btc")) if e[k] is not None]
    return r + (f" Just holding: {', '.join(h)}." if h else "")


def headline(res):
    """What the training taught, in plain words."""
    L = res["lessons"]
    n = L["picked"]
    if not res["trades"]:
        return "There are not enough old prices on this PC to train on."
    s = f"The bot made {res['trades']:,} virtual trades on old dates and " + pence(res["avgR"]) + ", after costs."
    if not L["train"]["n"] or not L["test"]["n"]:
        return s + " There is not enough history yet to learn from situations."
    if not n:
        return s + " No market situation stood out clearly enough to learn a rule from."
    return (
        s
        + f" {n} lesson{'s' if n > 1 else ''} looked good in training. "
        + ("None held up" if not L["confirmed"] else f"{L['confirmed']} held up")
        + " on a later period that was kept apart from this training."
    )


def overview(now=None):
    now = int(now or time.time())
    res = result()
    with vault.engine() as e:
        sit = situation_now(e, now)
    with bookdb.db() as c:
        auto = bookdb.autopilot(c)
    return {
        "generatedAt": now,
        "autopilot": auto,
        "next": learn.last_sunday(now) + learn.WEEK,
        "ready": bool(res),
        "running": state["running"],
        "error": state["error"],
        "result": res,
        "headline": headline(res) if res else None,
        "situations": SITUATIONS,
        "now": sit,
        "practice": score(),
        "lockFrom": LOCK,
    }


def due(now):
    r = result()
    return not r or r["upTo"] < learn.last_sunday(now)


def tick(now=None):
    from . import keystore

    now = int(now or time.time())
    if not _busy.acquire(blocking=False):
        return
    try:
        if due(now):
            state["running"] = True
            build(now)
        state["error"] = ""
    except Exception as x:
        state["error"] = keystore.redact(f"{type(x).__name__}: {x}")[:160]
        print("Time machine:", state["error"])
    finally:
        state["running"] = False
        _busy.release()


def loop():
    """Own thread. Waits first, so the start of SETOCX is never slowed down."""
    time.sleep(60)
    while True:
        tick()
        time.sleep(3600)
