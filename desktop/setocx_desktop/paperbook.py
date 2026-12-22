"""The £10,000 paper account and its scoreboard (paper-v2). today.py builds the Today screen on top of it.

- Every trade uses the engine's own simulator (tradebot.paper): filled at the next hourly open, stop and target keep
their distance from the fill, gaps and ties count against the
  trade, and costs and slippage are charged.
- Every account gets the same £10,000, the same start and the same sizing rule, replayed in time order, so the
comparison is fair.
- Money in pounds is stake x percentage result. Currency moves and a broker's exchange fee are not included (the page
says so).
Virtual money only: no broker, no orders."""

import json, threading, time, uuid
import numpy as np, pandas as pd
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from tradebot import api, config, db as edb, learn, market, paper
from . import bookdb, council, explorer, forecast, health, memory, review, trust, vault

VERSION = bookdb.SIZING
START, RISK, MAX_SHARE, MIN_STAKE = (
    10000.0,
    0.0025,
    0.10,
    50.0,
)  # £; 0.25% of the account at risk per trade; at most a tenth of the account in one trade
GOAL = 50  # finished paper trades before the person should think about real money
UK = ZoneInfo("Europe/London")
BOOKS = (
    ("you", "You"),
    ("bot", "Bot"),
    ("opus", "Opus-confirmed"),
    ("council", "Council agreed"),
    ("memory", "Bot + memory"),
)


class BookError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message, self.code = message, code


def _js(x):
    return json.loads(x) if x else None


def last(e, sym):
    return api.last_close(e, sym)


def costs(cls):
    return 2 * config.COST_BPS[cls] / 1e4


def risk_share(fill, stop, cls):
    return (
        abs(fill - stop) / fill + costs(cls) + config.STOP_SLIPPAGE_BPS / 1e4
    )  # what the stop really costs, as a share of the stake


def stake(equity, cash, share, risk=RISK, most=MAX_SHARE):
    return round(max(0.0, min(risk * equity / share, most * equity, cash)), 2)


def known(t):
    """When the result could be known: a stop or target is seen when its hourly bar ends, a time limit at the limit
    itself."""
    return t["closed_at"] + (0 if t["status"] in ("expired", "closed") else config.BAR_SECONDS)


def starts(created, cls):
    """The first hourly open after the decision. From then on the choice can't be taken back, even before the bar is
    stored."""
    b = config.BAR_SECONDS
    up = -(-created // b) * b
    if cls == "crypto" or market.us_status(created)["status"] == "open":
        return up
    return int(market._calendar().next_open(pd.Timestamp(created, unit="s", tz="UTC")).timestamp()) // b * b


def can_undo(t, now):
    return t["status"] == "open" and not t["filled_at"] and now < starts(t["created_at"], t["asset_class"])


def mark(t, px):
    return (px / t["fill"] - 1) * (1 if t["direction"] == "long" else -1) * 100 - 100 * costs(t["asset_class"])


# ---------- one account ----------
def account(trades, start, now, risk=RISK, most=MAX_SHARE):
    """Replays the trades in time order. A trade there is no free virtual cash for is left out, for every account
    alike."""
    ev = [(t["filled_at"], 1, t["id"], t) for t in trades] + [
        (known(t), 0 if known(t) > t["filled_at"] else 2, t["id"], t) for t in trades if t["closed_at"]
    ]
    cash, held, done, left_out, line, peak, dd = START, {}, [], [], [{"t": start, "c": START}], START, 0.0
    for t, kind, i, x in sorted(ev, key=lambda x: x[:3]):
        if kind == 1:
            s = stake(cash + sum(held.values()), cash, risk_share(x["fill"], x["stop"], x["asset_class"]), risk, most)
            if s < MIN_STAKE:
                left_out.append(i)
                continue
            held[i] = s
            cash -= s
        elif i in held:
            s = held.pop(i)
            pnl = round(s * x["ret"] / 100, 2)
            cash += s + pnl
            done.append({**x, "stake": s, "pnl": pnl})
            eq = cash + sum(held.values())
            peak = max(peak, eq)
            dd = min(dd, eq / peak - 1)
            line.append({"t": max(t, line[-1]["t"] + 1), "c": round(eq, 2)})
    op = [
        {
            **x,
            "stake": held[x["id"]],
            "pnl": round(held[x["id"]] * x["mark"] / 100, 2) if x["mark"] is not None else None,
        }
        for x in trades
        if x["id"] in held
    ]
    eq = cash + sum(held.values()) + sum(x["pnl"] or 0 for x in op)
    dd = min(dd, eq / max(peak, eq) - 1)
    line.append({"t": max(now, line[-1]["t"] + 1), "c": round(eq, 2)})
    w = [x for x in done if x["pnl"] > 0]
    by = sorted(done, key=lambda x: x["pnl"])
    return {
        "equity": round(eq, 2),
        "cash": round(cash, 2),
        "profit": round(eq - START, 2),
        "profitPct": round((eq / START - 1) * 100, 2),
        "open": op,
        "closed": done,
        "leftOut": left_out,
        "winRate": round(len(w) / len(done), 3) if done else None,
        "best": by[-1] if done else None,
        "worst": by[0] if done else None,
        "drawdownPct": round(dd * 100, 2),
        "line": line,
    }


def hourly(e, a, start, now):
    """Adds the account's biggest drop measured at every hourly close, open trades included. Measured only when trades
    close, a deep dip that recovers would never show.
    "drops" = [(time, biggest drop so far in %)], for the money check's looks."""
    trades = a["closed"] + a["open"]
    if not trades:
        return {**a, "drops": []}
    b = config.BAR_SECONDS
    px = {}
    for s in {t["symbol"] for t in trades}:
        r = e.execute(
            "SELECT ts, close FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND ts>=? AND ts+?<=?"
            " ORDER BY ts",
            (s, config.TIMEFRAME, start - 7 * 86400, b, now),
        ).fetchall()
        px[s] = (np.array([x["ts"] + b for x in r], dtype=float), np.array([x["close"] for x in r], dtype=float))
    ends = np.unique(np.concatenate([p[0] for p in px.values()]))
    ends = ends[ends >= start]
    if not len(ends):
        return {**a, "drops": []}
    eq = np.full(len(ends), START)
    for t in trades:
        done = known(t) if t["closed_at"] else np.inf
        run = (ends > t["filled_at"]) & (ends < done)
        at, close = px[t["symbol"]]
        if t["closed_at"]:
            eq[ends >= done] += t["pnl"]
        i = np.searchsorted(at, ends[run], side="right") - 1
        ok = i >= 0
        p = (
            np.where(ok, close[np.maximum(i, 0)], t["fill"]) if len(at) else np.full(int(run.sum()), t["fill"])
        )  # no price yet: worth what it cost
        eq[run] += t["stake"] * mark(t, p) / 100
    low = np.minimum.accumulate(eq / np.maximum.accumulate(np.maximum(eq, START)) - 1) * 100
    return {
        **a,
        "drawdownPct": round(min(a["drawdownPct"], float(low[-1])), 2),
        "drops": list(zip(ends.tolist(), low.tolist())),
    }


def spy(e, start, now):
    """Buy and hold: £10,000 of SPY at the first hourly open after the start, shown as if sold now (costs on both sides,
    no dividends)."""
    q = "FROM candles WHERE symbol='SPY' AND timeframe=? AND source!='synthetic' AND ts>=? AND ts<=? ORDER BY ts"
    r = e.execute("SELECT ts,open " + q + " LIMIT 1", (config.TIMEFRAME, start, now)).fetchone()
    if not r:
        return {
            "equity": START,
            "profit": 0.0,
            "profitPct": 0.0,
            "since": None,
            "line": [{"t": start, "c": START}, {"t": max(now, start + 1), "c": START}],
            "drawdownPct": 0.0,
        }
    days = {}
    for b in e.execute("SELECT ts,close " + q, (config.TIMEFRAME, r["ts"], now)):
        days[b["ts"] // 86400] = (b["ts"], round(START * b["close"] / r["open"] * (1 - costs("stock")), 2))
    line = [{"t": min(start, r["ts"] - 1), "c": START}] + [{"t": t, "c": v} for t, v in days.values()]
    peak, dd = START, 0.0
    for x in line:
        peak = max(peak, x["c"])
        dd = min(dd, x["c"] / peak - 1)
    eq = line[-1]["c"]
    return {
        "equity": eq,
        "profit": round(eq - START, 2),
        "profitPct": round((eq / START - 1) * 100, 2),
        "since": r["ts"],
        "line": line,
        "drawdownPct": round(dd * 100, 2),
    }


# ---------- the trades of each account ----------
def bot_trades(e, start, strategy=config.STRAT_CHAMPION):
    """Ideas the bot recommended since the start, filled, and allowed to count."""
    out = []
    for r in e.execute(
        "SELECT * FROM ideas WHERE strategy=? AND created_at>=? AND filled_at IS NOT NULL AND (status='open' OR"
        " r_multiple IS NOT NULL) AND " + edb.COUNTABLE + " ORDER BY filled_at",
        (strategy, start),
    ).fetchall():
        ef, ea = _js(r["evidence_for"]) or [], _js(r["evidence_against"]) or []
        done = r["status"] != "open"
        t = {
            "id": r["id"],
            "who": "bot",
            "symbol": r["symbol"],
            "asset_class": r["asset_class"],
            "direction": r["direction"],
            "fill": r["entry"],
            "stop": r["stop"],
            "target": r["target"],
            "filled_at": r["filled_at"],
            "closed_at": r["closed_at"] if done else None,
            "ret": r["return_pct"],
            "r": r["r_multiple"],
            "status": r["status"],
            "exit": r["exit_price"],
            "created_at": r["created_at"],
            "expires_at": r["expires_at"],
            "hypothesis": r["hypothesis"],
            "evidence_for": ef,
            "evidence_against": ea,
            "mark": None,
            "checks": (_js(r["risk"]) or {}).get("checks") or {},
            "tags": memory.tags(
                {
                    "direction": r["direction"],
                    "asset_class": r["asset_class"],
                    "features": _js(r["features"]),
                    "evidence_for": ef,
                    "evidence_against": ea,
                    "score": r["score"],
                    "t": r["created_at"],
                }
            ),
        }
        px = None if done else last(e, r["symbol"])
        if px:
            t["mark"] = mark(t, px)
        out.append(t)
    return out


def council_agreed(e, trades):
    """Ideas both council AIs confirmed before the fill."""
    out = set()
    for t in trades:
        d = council.decision(e, t["id"])
        if d and d["gemini_final"] == d["nvidia_final"] == "confirm" and d["created_at"] <= t["filled_at"]:
            out.add(t["id"])
    return out


def user_trades(e, c):
    """(started trades, waiting or never started, skipped ideas) of the person."""
    got, wait, skips = [], [], []
    for r in c.execute("SELECT * FROM decisions ORDER BY created_at").fetchall():
        i = _js(r["idea"])
        t = {
            "id": r["id"],
            "who": "you",
            "symbol": r["symbol"],
            "asset_class": r["asset_class"],
            "direction": r["direction"],
            "fill": r["fill"],
            "stop": r["fill_stop"],
            "target": r["fill_target"],
            "filled_at": r["filled_at"],
            "closed_at": r["closed_at"] if r["status"] not in ("open", "unfilled") else None,
            "ret": r["return_pct"],
            "r": r["r_multiple"],
            "status": r["status"],
            "exit": r["exit_price"],
            "created_at": r["created_at"],
            "expires_at": r["expires_at"],
            "kind": r["kind"],
            "idea_id": r["idea_id"],
            "reason": r["reason"],
            "action": r["action"],
            "hypothesis": i.get("hypothesis"),
            "evidence_for": i.get("evidence_for") or [],
            "evidence_against": i.get("evidence_against") or [],
            "opinions": _js(r["opinions"]) or {},
            "mark": None,
            "canUndo": can_undo(r, time.time()),
            "tags": memory.tags({**i, "t": r["created_at"]}),
        }
        if r["status"] == "open" and t["filled_at"]:
            px = last(e, r["symbol"])
            if px:
                t["mark"] = mark(t, px)
        if r["action"] == "skip":
            skips.append(t)
        elif t["filled_at"]:
            got.append(t)
        else:
            wait.append({**t, "never": r["status"] != "open"})  # never: time ran out before a price came
    return got, wait, skips


def settle(now=None):
    """Moves the person's open trades (and the ideas they skipped, to learn from them) forward on the engine's stored
    prices. A finished result is frozen."""
    now = int(now or time.time())
    n = 0
    with bookdb.db() as c:
        rows = c.execute("SELECT * FROM decisions WHERE status='open'").fetchall()
    if not rows:
        return 0
    with vault.engine() as e:
        res = [(r["id"], paper.outcome(e, r, now)) for r in rows]
    with bookdb.db(True) as c:
        for i, x in res:
            if x is None:
                continue
            if x["status"] == "unfilled":
                n += c.execute(
                    "UPDATE decisions SET status='unfilled', closed_at=? WHERE id=? AND status='open'", (now, i)
                ).rowcount
                continue
            c.execute(
                "UPDATE decisions SET filled_at=?, fill=?, fill_stop=?, fill_target=? WHERE id=? AND status='open'",
                (x["filled_at"], x["entry"], x["stop"], x["target"], i),
            )
            if x["status"]:
                n += c.execute(
                    "UPDATE decisions SET status=?, exit_price=?, closed_at=?, return_pct=?, r_multiple=? WHERE id=?"
                    " AND status='open'",
                    (x["status"], x["exit_price"], x["closed_ts"], x["return_pct"], x["r_multiple"], i),
                ).rowcount
    return n


def undo(i, now=None):
    """Takes back a paper trade or a skip before its first hourly open. After that it stays: results can't be edited, so
    the record is honest."""
    now = int(now or time.time())
    settle(now)
    with bookdb.db(True) as c:
        r = c.execute("SELECT * FROM decisions WHERE id=?", (i,)).fetchone()
        if not r:
            raise BookError("Not found", 404)
        if not can_undo(r, now):
            raise BookError(
                (
                    "This trade has already started. It ends at its stop, target or time limit."
                    if r["action"] == "paper"
                    else "This idea has already started, so the skip stays in your record."
                ),
                409,
            )
        c.execute("DELETE FROM decisions WHERE id=?", (i,))


# ---------- real trades, logged by hand ----------
def real_trades(c):
    out = []
    for r in c.execute("SELECT * FROM real_trades ORDER BY opened_at, logged_at").fetchall():
        s = 1 if r["direction"] == "long" else -1
        fees = r["fees"] or 0
        t = {
            "id": r["id"],
            "who": "real",
            "symbol": r["symbol"],
            "asset_class": r["asset_class"],
            "direction": r["direction"],
            "fill": r["entry"],
            "exit": r["exit_price"],
            "stop": r["stop"],
            "target": None,
            "filled_at": r["opened_at"],
            "created_at": r["opened_at"],
            "closed_at": r["closed_at"],
            "amount": r["amount"],
            "fees": fees,
            "reason": r["reason"],
            "own_lesson": r["lesson"],
            "done": r["done_at"],
            "ret": None,
            "r": None,
            "pnl": None,
            "status": "open",
            "mark": None,
            "tags": memory.tags({"direction": r["direction"], "asset_class": r["asset_class"], "t": r["opened_at"]}),
        }
        if r["exit_price"]:
            pnl = r["amount"] * (r["exit_price"] / r["entry"] - 1) * s - fees
            ret = pnl / r["amount"] * 100
            t.update(
                pnl=round(pnl, 2),
                ret=round(ret, 3),
                status="closed",
                r=round(ret / (abs(r["entry"] - r["stop"]) / r["entry"] * 100), 3) if r["stop"] else None,
            )
        out.append(t)
    return out


def _day(s, what):
    try:
        d = datetime.strptime(s or "", "%Y-%m-%d").replace(hour=12, tzinfo=UK)
    except ValueError:
        raise BookError(f"Enter the day you {what} it")
    if d.date() > datetime.now(UK).date():
        raise BookError("A date can't be in the future")
    if d.year < 2000:
        raise BookError("That date is too far back")
    return int(d.timestamp())


def _pos(x, what):
    if not 0 < x < 1e12:
        raise BookError(f"Enter {what} above 0")  # also refuses NaN and infinity


def _fees(x):
    if not 0 <= x < 1e9:
        raise BookError("Fees can't be negative")


def _closing(price, day, opened):
    _pos(price, "a closing price")
    t = _day(day, "closed")
    if t < opened:
        raise BookError("The closing day is before the opening day")
    return t


def add_real(
    symbol,
    asset_class,
    direction,
    opened_on,
    entry,
    amount,
    stop=None,
    exit_price=None,
    closed_on=None,
    fees=0.0,
    reason="",
    lesson="",
):
    try:
        sym = vault.clean_symbol(symbol, asset_class)
    except vault.VaultError as x:
        raise BookError(x.message, x.code)
    opened = _day(opened_on, "opened")
    _pos(entry, "an entry price")
    _pos(amount, "the amount you put in")
    _fees(fees)
    closed = None
    if stop is not None:
        _pos(stop, "a stop price")
        if (stop >= entry) if direction == "long" else (stop <= entry):
            raise BookError(f"The stop must be {'below' if direction == 'long' else 'above'} the entry price")
    if exit_price is not None:
        closed = _closing(exit_price, closed_on, opened)
    i, now = uuid.uuid4().hex[:12], int(time.time())
    with bookdb.db(True) as c:
        if c.execute("SELECT COUNT(*) FROM real_trades").fetchone()[0] >= 5000:
            raise BookError("The log is full")
        c.execute(
            "INSERT INTO real_trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                i,
                sym,
                asset_class,
                direction,
                opened,
                closed,
                entry,
                exit_price,
                stop,
                amount,
                fees,
                reason.strip(),
                lesson.strip(),
                now,
                now if closed else None,
            ),
        )
    return i


def close_real(i, exit_price, closed_on, fees=0.0, lesson=""):
    _fees(fees)
    with bookdb.db(True) as c:
        r = c.execute("SELECT * FROM real_trades WHERE id=?", (i,)).fetchone()
        if not r:
            raise BookError("Trade not found", 404)
        if r["exit_price"]:
            raise BookError("This trade is already closed", 409)
        c.execute(
            "UPDATE real_trades SET exit_price=?, closed_at=?, fees=?, lesson=?, done_at=? WHERE id=?",
            (
                exit_price,
                _closing(exit_price, closed_on, r["opened_at"]),
                (r["fees"] or 0) + fees,
                lesson.strip() or r["lesson"],
                int(time.time()),
                i,
            ),
        )


def delete_real(i):
    with bookdb.db(True) as c:
        if not c.execute("DELETE FROM real_trades WHERE id=?", (i,)).rowcount:
            raise BookError("Trade not found", 404)


# ---------- memory ----------
_rules = {"key": None, "rules": []}


def rules(e, c, start):
    """Every rule with its evidence. Evidence = every idea the bot's rules passed (all of them, not only the ones
    shown), the person's near-miss picks and real trades with a stop.
    A paper trade on one of the bot's own ideas may draft a rule, but it is the same trade again, so it is not counted
    twice.
    """
    real = [{**t, "closed_at": max(t["done"], t["closed_at"])} for t in real_trades(c) if t["r"] is not None]
    src = [
        (bot_trades(e, start, config.STRAT_ALL), lambda t: True),
        (bot_trades(e, start), lambda t: False),
        (user_trades(e, c)[0], lambda t: t["kind"] == "near"),
        (real, lambda t: True),
    ]
    pool = [
        {"id": t["id"], "t": t["created_at"], "done": known(t), "r": t["r"], "tags": t["tags"], "evidence": ok(t)}
        for l, ok in src
        for t in l
        if t["closed_at"] and t["r"] is not None
    ]
    key = json.dumps(pool, sort_keys=True)
    if _rules["key"] != key:
        _rules.update(rules=memory.replay(pool), key=key)
    return _rules["rules"]


# ---------- the My trades screen ----------
def signals(e, start):
    """Which kinds of ideas are switched off. Evidence = every idea that passed the bot's rules, shown or not (Amendment
    7)."""
    return trust.kinds(
        [
            {"t": t["filled_at"], "done": known(t), "r": t["r"], "kind": trust.kind(t)}
            for t in bot_trades(e, start, config.STRAT_ALL)
            if t["closed_at"] and t["r"] is not None
        ]
    )


def week_start(now):
    d = datetime.fromtimestamp(now, UK)
    return int((d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def kinds(closed):
    """Which kinds of trades made or lost money, biggest effect first."""
    out = {}
    for t in closed:
        for name in [
            "Stocks" if t["asset_class"] == "stock" else "Crypto",
            "Buy ideas" if t["direction"] == "long" else "Sell ideas",
        ] + [memory.TAGS[k][0] for k, v in t["tags"].items() if v and k not in ("crypto", "sell")]:
            x = out.setdefault(name, {"name": name, "trades": 0, "wins": 0, "pnl": 0.0})
            x["trades"] += 1
            x["wins"] += t["pnl"] > 0
            x["pnl"] = round(x["pnl"] + t["pnl"], 2)
    return sorted(out.values(), key=lambda x: -abs(x["pnl"]))


def weekly(books, skips, a, b):
    res = {k: [t for t in v["closed"] if a <= t["closed_at"] < b] for k, v in books.items()}
    sk = [t for t in skips if t["closed_at"] and t["ret"] is not None and a <= t["closed_at"] < b]
    mine = res["you"] + res["bot"]
    k = kinds(mine)
    up, dn = [x for x in k if x["pnl"] > 0], [x for x in k if x["pnl"] < 0]
    s = f"{len(mine)} trade{'' if len(mine) == 1 else 's'} finished (yours and the bot's)."
    if up:
        s += f" Best kind: {up[0]['name'].lower()} (+£{up[0]['pnl']:.2f})."
    if dn:
        s += f" Worst kind: {dn[0]['name'].lower()} (-£{-dn[0]['pnl']:.2f})."
    if sk:
        s += (
            f" You skipped {len(sk)} idea{'s' if len(sk) > 1 else ''} that finished: {sum(t['ret'] < 0 for t in sk)}"
            " would have lost money."
        )
    if mine and len(mine) < 30:
        s += " Too few trades to draw a conclusion."
    return {
        "from": a,
        "to": b,
        "text": s if mine or sk else "No trades finished.",
        "books": {x: {"trades": len(v), "pnl": round(sum(t["pnl"] for t in v), 2)} for x, v in res.items()},
        "kinds": k,
        "skipped": len(sk),
    }


def row(t):
    """One trade as the page shows it."""
    keep = (
        "id",
        "who",
        "symbol",
        "direction",
        "fill",
        "stop",
        "target",
        "exit",
        "status",
        "ret",
        "r",
        "stake",
        "pnl",
        "kind",
        "reason",
        "filled_at",
        "closed_at",
        "created_at",
        "expires_at",
        "amount",
        "own_lesson",
        "never",
        "canUndo",
    )
    return {
        **{k: t.get(k) for k in keep},
        "display": vault.display(t["symbol"]),
        "mark": round(t["mark"], 2) if t.get("mark") is not None else None,
        "lesson": lesson(t),
    }


def lesson(t):
    if not t.get("closed_at") or t.get("ret") is None:
        return None
    h = (t["closed_at"] - t["filled_at"]) / 3600
    return memory.lesson(
        t["status"], t["ret"], t["r"], t["tags"], None if t["who"] == "real" and h < 24 else h
    )  # a hand-logged trade has days, not hours


def edge(e, now):
    s = learn.system_record(e, now)
    n = s["metrics"]["trades"]
    won = bool(s["checkpointReached"] and s["beatsRandom"])
    return {
        "proven": won,
        "trades": n,
        "target": s["target"],
        "weeks": s["weeksElapsed"],
        "minWeeks": s["minWeeks"],
        "avgR": s["metrics"]["avgR"],
        "text": (
            "The bot's record has beaten random picks so far. That can still change."
            if won
            else (
                f"No proven edge yet. The bot has finished {n} of the {s['target']} test trades needed before anyone"
                " can say if it works. Treat every idea as practice."
            )
        ),
    }


def learning(e, now):
    """The bot's own virtual trades and what the last trainings did with them."""
    q = lambda w: e.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT symbol,direction,created_at FROM ideas WHERE strategy!='explorer' AND"
        " filled_at IS NOT NULL AND " + edb.COUNTABLE + " AND " + w + ")"
    ).fetchone()[0]
    out = {
        "open": q("status='open'"),
        "closed": q("status!='open' AND r_multiple IS NOT NULL"),
        "next": learn.last_sunday(now) + learn.WEEK,
        "runs": [],
    }
    for k, name, new, old in (
        ("param", "Rule settings", "challenger", "champion"),
        ("ml", "Machine learning filter", "kept", "base"),
    ):
        r = e.execute("SELECT * FROM challenger_runs WHERE kind=? ORDER BY cutoff DESC LIMIT 1", (k,)).fetchone()
        if not r:
            continue
        o = json.loads(r["metrics"]).get("oos") or {}
        a, b = o.get(new) or {}, o.get(old) or {}
        p = e.execute("SELECT promoted FROM promotions WHERE cutoff=? AND kind=?", (r["cutoff"], k)).fetchone()
        out["runs"].append(
            {
                "name": name,
                "at": r["cutoff"],
                "trades": a.get("trades"),
                "new": a.get("avg_R"),
                "old": b.get("avg_R"),
                "promoted": bool(p and p["promoted"]),
            }
        )
    return out


def collect(e, c, now):
    """Everything both screens and the notes are built from."""
    start = bookdb.start(now)
    got, wait, skips = user_trades(e, c)
    got, wait = ([t for t in l if t["created_at"] >= start] for l in (got, wait))
    bot = bot_trades(e, start)
    rl = rules(e, c, start)
    sg = signals(e, start)
    op = review.opus_confirmed_ids(e)
    ag = council_agreed(e, bot)
    avoid = lambda t: any(
        r["side"] == "avoid" for r in memory.matching(memory.active_at(rl, t["created_at"]), t["tags"])
    )
    sel = {
        "you": got,
        "bot": bot,
        "opus": [t for t in bot if t["id"] in op],
        "council": [t for t in bot if t["id"] in ag],
        "memory": [t for t in bot if not avoid(t) and not trust.is_off(sg, trust.kind(t), t["created_at"])],
    }
    return {
        "start": start,
        "books": {k: hourly(e, account(v, start, now), start, now) for k, v in sel.items()},
        "waiting": [t for t in wait if not t["never"]],
        "missed": [t for t in wait if t["never"]],
        "skips": skips,
        "rules": rl,
        "signals": sg,
        "real": real_trades(c),
        "explorer": explorer.book(e, now),
    }


def pilot(e, d, now):
    """What the bot's account did by itself: running and waiting trades, and the last 24 hours."""
    b = d["books"]["bot"]
    a = now - 86400
    wait = [
        dict(r)
        for r in e.execute(
            "SELECT id, symbol, direction, created_at FROM ideas WHERE strategy=? AND created_at>=? AND filled_at IS"
            " NULL AND status='open' AND expires_at>? AND " + edb.COUNTABLE + " ORDER BY created_at",
            (config.STRAT_CHAMPION, d["start"], now),
        ).fetchall()
    ]
    done = [t for t in b["closed"] if known(t) > a]
    with bookdb.db() as c:
        f = c.execute(
            "SELECT COUNT(correct) n, COALESCE(SUM(correct),0) k FROM forecasts WHERE shown=1 AND scored_at>?", (a,)
        ).fetchone()
    return {
        "open": [
            {
                "id": t["id"],
                "symbol": t["symbol"],
                "display": vault.display(t["symbol"]),
                "direction": t["direction"],
                "mark": None if t["mark"] is None else round(t["mark"], 2),
                "pnl": t["pnl"],
                "filled_at": t["filled_at"],
            }
            for t in b["open"]
        ],
        "waiting": [{**t, "display": vault.display(t["symbol"])} for t in wait],
        "leftOut": b["leftOut"],
        "day": {
            "opened": sum(t["filled_at"] > a for t in b["open"] + b["closed"]),
            "finished": len(done),
            "pnl": round(sum(t["pnl"] for t in done), 2),
            "forecasts": f["n"],
            "right": f["k"],
        },
    }


def readiness(c, d, s, now):
    from . import truecost

    real = truecost.results(c)
    return [trust.ready(k, d["books"][k], d["start"], now, s, known, real) for k in ("you", "bot")]


def overview(now=None):
    from . import tradenotes, trials, truecost

    now = int(now or time.time())
    settle(now)
    bookdb.start(now)
    with vault.engine() as e, bookdb.db() as c:
        d = collect(e, c, now)
        b, w = d["books"], week_start(now)
        pw = week_start(w - 86400)
        s = spy(e, d["start"], now)
        rc = [t for t in d["real"] if t["ret"] is not None]
        slim = lambda x: x and {"display": vault.display(x["symbol"]), "pnl": x["pnl"]}
        out = {
            "generatedAt": now,
            "autopilot": bookdb.autopilot(c),
            "startAt": d["start"],
            "startCash": START,
            "goal": GOAL,
            "edge": edge(e, now),
            "cash": b["you"]["cash"],
            "ready": readiness(c, d, s, now),
            "signals": d["signals"],
            "trueCost": truecost.report(e, c, d["start"], now),
            "recheck": bookdb.get(c, "recheck"),
            "trials": trials.summary(e),
            "books": (
                [
                    {
                        "key": k,
                        "name": n,
                        **{x: b[k][x] for x in ("equity", "profit", "profitPct", "winRate", "drawdownPct", "line")},
                        "trades": len(b[k]["closed"]),
                        "open": len(b[k]["open"]),
                        "best": slim(b[k]["best"]),
                        "worst": slim(b[k]["worst"]),
                        "leftOut": len(b[k]["leftOut"]),
                    }
                    for k, n in BOOKS
                ]
                + [
                    {
                        "key": "spy",
                        "name": "Just holding SPY",
                        **s,
                        "trades": None,
                        "open": None,
                        "winRate": None,
                        "best": None,
                        "worst": None,
                        "leftOut": 0,
                    }
                ]
            ),
            "open": [row(t) for t in b["you"]["open"] + d["waiting"]],
            "closed": [row(t) for t in b["you"]["closed"][::-1][:100]],
            "missed": [row(t) for t in d["missed"][-10:]],
            "botOpen": [row(t) for t in b["bot"]["open"]],
            "botClosed": [row(t) for t in b["bot"]["closed"][::-1][:50]],
            "explorer": explorer.page(d["explorer"]),
            "skips": [row(t) for t in d["skips"][::-1][:30]],
            "weeks": [weekly(b, d["skips"], w, w + 8 * 86400), weekly(b, d["skips"], pw, w)],
            "learning": learning(e, now),
            "real": {
                "trades": [row(t) for t in d["real"][::-1][:200]],
                "closed": len(rc),
                "pnl": round(sum(t["pnl"] for t in rc), 2),
                "winRate": round(sum(t["pnl"] > 0 for t in rc) / len(rc), 3) if rc else None,
            },
            "rules": [
                {
                    k: r[k]
                    for k in (
                        "id",
                        "title",
                        "meaning",
                        "status",
                        "because",
                        "trades",
                        "winRate",
                        "avgR",
                        "avgRPlain",
                        "next",
                    )
                }
                for r in d["rules"]
            ],
        }
    return {**out, "memory": tradenotes.status(), "forecast": forecast.board(now), "error": last_error["text"]}


def summary(now=None):
    """Short facts for Ask SETOCX."""
    o = overview(now)
    return {
        "virtual_money": True,
        "currency": "GBP",
        "accounts": [{k: b[k] for k in ("name", "equity", "profit", "trades", "open", "winRate")} for b in o["books"]],
        "your_open_trades": [{k: t[k] for k in ("display", "direction", "mark", "filled_at")} for t in o["open"]][:10],
        "explorer_practice_account": {
            **{k: o["explorer"][k] for k in ("equity", "profit", "open", "closed", "winRate")},
            "checks": [{k: x[k] for k in ("name", "text")} for x in o["explorer"]["checks"]],
            "note": "Separate free practice. It never counts for the bot's record or the real-money check.",
        },
        "this_week": o["weeks"][0]["text"],
        "ready_for_real_money": {r["who"]: r["text"] for r in o["ready"]},
        "kinds_of_ideas": [{k: s[k] for k in ("name", "off", "trades", "avgR", "past")} for s in o["signals"]],
        "rules_learned": [{k: r[k] for k in ("title", "status", "because")} for r in o["rules"]][:10],
        "proven_edge": o["edge"]["proven"],
        "forecast_record": [
            {
                "assets": g["assetClass"],
                "horizon": g["horizon"],
                "past_unseen_hit_rate": g["test"]["hitRate"],
                "always_up": g["test"]["alwaysUp"],
                "live_scored": g["live"]["calls"],
                "live_hit_rate": g["live"]["hitRate"],
            }
            for g in o["forecast"]["groups"]
        ],
    }


# ---------- background ----------
_tick = threading.Lock()
last_error = {"text": ""}


def tick(now=None):
    """Moves paper trades forward, scores and makes forecasts, and writes the notes. One failing step never stops the
    others."""
    from . import keystore, recheck, tradenotes, truecost

    if not _tick.acquire(blocking=False):
        return
    try:
        bookdb.start(now)
        err = []
        for name, f in (
            ("paper trades", settle),
            ("forecasts", forecast.tick),
            ("notes", tradenotes.sync),
            ("second check", recheck.tick),
            ("real costs", truecost.tick),
        ):
            try:
                f(now)
            except Exception as x:
                err.append(f"{name}: " + keystore.redact(f"{type(x).__name__}: {x}")[:160])
        last_error["text"] = "; ".join(err)
        health.beat("trades")
        if err:
            print("Paper account:", last_error["text"])
    finally:
        _tick.release()


def loop():
    """Own thread, like the Vault's: a problem here never stops the engine, and the engine's long jobs never delay
    this."""
    while True:
        try:
            tick()
        except Exception as x:
            print("Paper account:", type(x).__name__)
        time.sleep(60)
