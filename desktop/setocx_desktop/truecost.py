"""What the virtual trades would have made with real-life costs (Amendment 11). No idea, account or test uses these
numbers. The "Ready for real money?" check does: it needs a profit with them too (Amendment 12).

Three things the virtual trades leave out or only assume:
- the gap between the buying and the selling price, measured once when a trade starts and once when it ends,
- what a broker charges a small private customer in the UK, and borrowing for trades on a falling price,
- the pound/dollar rate between the start and the end, because every asset here is priced in dollars."""

import functools, statistics, time
import numpy as np
from tradebot import config, ingest, market
from . import bookdb, vault

WINDOW = 15 * 60  # a gap counts only if it was read within 15 minutes of the start or the end
MAX_GAP = 5.0  # % between buy and sell price: more is a broken quote, not a market
CHECKED = "2026-12-22"
FEE = {
    "stock": 0.15,
    "crypto": 0.80,
    # % for each side. Stocks: Trading 212 currency fee (trading212.com/multi-currency). Coins: Kraken Pro taker, lowest
    # tier (kraken.com/en-us/pro/fees)
}
BORROW = {
    "stock": 1.0,
    "crypto": 0.02 * 6 * 365,
    # % a year for a trade on a falling price. Stocks: a cautious guess. Coins: Kraken margin, from 0.02% for every 4 hours
}
KINDS = {"champion": "bot", "explorer": "explorer"}
DDL = """
CREATE TABLE IF NOT EXISTS quotes(idea_id TEXT, side TEXT, symbol TEXT, asset_class TEXT, at INTEGER, bid REAL, ask REAL, source TEXT, PRIMARY KEY(idea_id, side));
CREATE TABLE IF NOT EXISTS fx(ts INTEGER PRIMARY KEY, rate REAL);
"""


# ---------- reading prices ----------
def coin_quote(sym):
    j = ingest._get(f"https://api.exchange.coinbase.com/products/{sym}/ticker").json()
    return float(j["bid"]), float(j["ask"]), "coinbase"


def stock_quotes(syms):
    """Free Alpaca data shows one exchange (IEX) only, so the gap is usually wider than the best one in the whole
    market."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockLatestQuoteRequest

    q = StockHistoricalDataClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY).get_stock_latest_quote(
        StockLatestQuoteRequest(symbol_or_symbols=list(syms), feed=DataFeed.IEX)
    )
    return {
        s: (float(x.bid_price or 0), float(x.ask_price or 0), "alpaca-iex")
        for s, x in q.items()
        if time.time() - x.timestamp.timestamp() < WINDOW
    }


def fx_bars():
    """Dollars for one pound, hourly, from Yahoo."""
    r = ingest._get(
        "https://query1.finance.yahoo.com/v8/finance/chart/GBPUSD=X", params={"interval": "60m", "range": "3mo"}
    ).json()["chart"]["result"][0]
    return [(int(t), float(p)) for t, p in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if p]


def gap(bid, ask):
    """% between the selling and the buying price, or None for a quote that can't be real."""
    if not bid or not ask or ask < bid:
        return None
    g = (ask / bid - 1) * 100
    return g if g <= MAX_GAP else None


@functools.lru_cache(4096)
def begins(created, cls):
    from . import paperbook

    return paperbook.starts(created, cls)


def due(e, c, now):
    """[(idea id, "in" or "out", symbol, class)] that start or end right now and have no reading yet."""
    from . import paperbook as pb

    have = {
        (r["idea_id"], r["side"]) for r in c.execute("SELECT idea_id, side FROM quotes WHERE at>?", (now - 20 * 86400,))
    }
    out = []
    for r in e.execute(
        "SELECT id, symbol, asset_class, status, created_at, filled_at, closed_at FROM ideas WHERE strategy IN"
        f" ({','.join('?' * len(KINDS))}) AND created_at>?",
        (*KINDS, now - 15 * 86400),
    ):
        if (
            (r["id"], "in") not in have
            and r["status"] == "open"
            and 0 <= now - begins(r["created_at"], r["asset_class"]) <= WINDOW
        ):
            out.append((r["id"], "in", r["symbol"], r["asset_class"]))
        if (r["id"], "out") not in have and r["closed_at"] and r["filled_at"] and 0 <= now - pb.known(r) <= WINDOW:
            out.append((r["id"], "out", r["symbol"], r["asset_class"]))
    return [x for x in out if x[3] == "crypto" or market.us_status(now)["status"] == "open"]


def tick(now=None):
    """Called every minute. The websites are asked only when a trade starts or ends, and the pound rate every 6 hours.
    Nothing is downloaded while a database is locked."""
    now = int(now or time.time())
    err = []
    with vault.engine() as e, bookdb.db() as c:
        c.executescript(DDL)
        todo = due(e, c, now)
        last = bookdb.get(c, "fx_at", 0)
        q = {}
    for s in sorted({x[2] for x in todo if x[3] == "crypto"}):
        try:
            q[s] = coin_quote(s)
        except Exception as x:
            err.append(x)
    stocks = sorted({x[2] for x in todo if x[3] == "stock"})
    if stocks and config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY:
        try:
            q.update(stock_quotes(stocks))
        except Exception as x:
            err.append(x)
    rows = [(i, side, s, cls, now, *q[s]) for i, side, s, cls in todo if s in q and gap(*q[s][:2]) is not None]
    fx = []
    if now - last > 6 * 3600:
        try:
            fx = fx_bars()
        except Exception as x:
            err.append(x)
    if rows or fx or now - last > 6 * 3600:
        with bookdb.db(True) as c:
            c.executemany("INSERT OR IGNORE INTO quotes VALUES(?,?,?,?,?,?,?,?)", rows)
            c.executemany("INSERT OR REPLACE INTO fx VALUES(?,?)", fx)
            if now - last > 6 * 3600:
                bookdb.put(c, "fx_at", now if fx else now - 5 * 3600)  # a failed try is repeated after an hour
    return {"readings": len(rows), "errors": len(err)}


# ---------- the sums ----------
def rate_at(ts, fx):
    """Last known dollars for one pound at that time, at most 4 days old (weekends and holidays)."""
    i = int(np.searchsorted(fx[0], ts, side="right")) - 1
    return float(fx[1][i]) if i >= 0 and ts - fx[0][i] <= 4 * 86400 else None


def real_life(t, gaps, typical, fx):
    """One finished trade: {"spread","fees","borrow","currency"} in % of the money in it, and the result in % and R with
    them instead of the assumed costs. Costs are below zero."""
    cls, long = t["asset_class"], t["direction"] == "long"
    before = t["ret"] + 2 * config.COST_BPS[cls] / 100
    half = [gaps.get((t["id"], side), typical.get(cls)) for side in ("in", "out")]
    days = (t["closed_at"] - t["filled_at"]) / 86400
    a, b = rate_at(t["filled_at"], fx), rate_at(t["closed_at"], fx)
    out = {
        "spread": None if None in half else -sum(half) / 2,
        "fees": -2 * FEE[cls],
        "borrow": 0.0 if long else -BORROW[cls] * days / 365,
        "currency": None if not a or not b else ((100 + before if long else before) * (a / b - 1)),
    }  # a long holds dollars all the way, a short only brings its result home
    ret = before + sum(x or 0.0 for x in out.values())
    risk = abs(t["fill"] - t["stop"]) / t["fill"] * 100
    return {**out, "ret": ret, "r": ret / risk if risk else None}


def rates(c):
    f = c.execute("SELECT ts, rate FROM fx ORDER BY ts").fetchall()
    return (np.array([x["ts"] for x in f], dtype=float), np.array([x["rate"] for x in f], dtype=float))


def results(c):
    """For the money check: a function (trades, time) that gives each finished trade's result in R with real-life costs,
    from the price gaps read by that time, so a later reading can't change an old check. None = a cost is not known."""
    c.executescript(DDL)
    q = [
        (r["at"], r["idea_id"], r["side"], r["asset_class"], gap(r["bid"], r["ask"]))
        for r in c.execute("SELECT * FROM quotes")
    ]
    q = [x for x in q if x[4] is not None]
    fx = rates(c)

    def real(trades, at):
        seen = [x for x in q if x[0] <= at]
        g = {(i, side): x for _, i, side, _, x in seen}
        per = {k: [x[4] for x in seen if x[3] == k] for k in FEE}
        typical = {k: statistics.median(v) for k, v in per.items() if v}
        out = [real_life(t, g, typical, fx) for t in trades]
        return [None if x["spread"] is None or x["currency"] is None else x["r"] for x in out]

    return real


def report(e, c, start, now):
    """For the bot and Explorer, stocks and coins apart: the average finished trade as SETOCX counts it, and with
    real-life costs."""
    from . import paperbook as pb

    c.executescript(DDL)
    g = {}
    per = {"stock": [], "crypto": []}
    for r in c.execute("SELECT * FROM quotes"):
        x = gap(r["bid"], r["ask"])
        if x is not None:
            g[r["idea_id"], r["side"]] = x
            per[r["asset_class"]].append(x)
    typical = {k: statistics.median(v) for k, v in per.items() if v}
    fx = rates(c)
    mean = lambda v: round(sum(v) / len(v), 3) if v else None
    groups = []
    for strategy, who in KINDS.items():
        l = [
            t for t in pb.bot_trades(e, start if who == "bot" else 0, strategy) if t["closed_at"] and t["r"] is not None
        ]
        for cls in ("stock", "crypto"):
            done = [t for t in l if t["asset_class"] == cls]
            x = [real_life(t, g, typical, fx) for t in done]
            groups.append(
                {
                    "who": who,
                    "assetClass": cls,
                    "trades": len(done),
                    "shorts": sum(t["direction"] == "short" for t in done),
                    "avgR": mean([t["r"] for t in done]),
                    "avgRReal": mean([y["r"] for y in x if y["r"] is not None]),
                    **{
                        k: mean([y[k] for y in x if y[k] is not None]) for k in ("spread", "fees", "borrow", "currency")
                    },
                }
            )
    return {
        "checked": CHECKED,
        "costs": [
            {
                "assetClass": k,
                "assumed": 2 * config.COST_BPS[k] / 100,
                "gap": None if k not in typical else round(typical[k], 3),
                "readings": len(per[k]),
                "fees": 2 * FEE[k],
                "real": round(2 * FEE[k] + typical.get(k, 0.0), 3),
            }
            for k in ("stock", "crypto")
        ],
        "groups": groups,
    }
