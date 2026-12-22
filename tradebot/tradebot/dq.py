"""Data-quality rule DQ-1: stale feed guard (docs/CHAMPION_CHALLENGER.md). The same functions are used live and in the
backtest.
Everything is causal: a bar counts as frozen from the SECOND quiet bar in a row, because at the first one nobody can
know the feed has stopped.
"""

import json, time
import numpy as np
from . import config

MAX_DIFF = 0.005  # last close vs the second source (Kraken)
MAX_AGE_BARS = 2  # last real trade

DATA_CHANGES = [
    (
        1797724800,
        "data changed (DQ-1)",
        "Frozen exchange prices are now left out, so a shift from the week before is not learning.",
    )
]  # after the 2026-12-20 00:00 UTC run


def data_note(cutoff):
    """Label for the first weekly training after a data fix: its numbers move because the data changed."""
    return next(({"label": l, "text": t} for ts, l, t in DATA_CHANGES if ts < cutoff <= ts + 7 * 86400), None)


DDL = """
CREATE TABLE IF NOT EXISTS second_source(symbol TEXT, ts INTEGER, close REAL, source TEXT, PRIMARY KEY(symbol, ts));
CREATE TABLE IF NOT EXISTS dq_log(symbol TEXT, bar_ts INTEGER, reason TEXT, message TEXT, created_at INTEGER, PRIMARY KEY(symbol, bar_ts));
"""


def frozen_mask(symbol, ts, o, h, l, c, v, bar, whole_run=False):
    """True where a crypto bar is frozen: volume 0 or open = high = low = close, in 2 or more consecutive bars.
    whole_run=True also marks the first bar of each run (hindsight: only for tagging ideas afterwards)."""
    ts = np.asarray(ts)
    n = len(ts)
    if n == 0 or config.asset_class(symbol) != "crypto":
        return np.zeros(n, dtype=bool)
    o, h, l, c, v = (np.asarray(x, dtype=float) for x in (o, h, l, c, v))
    quiet = (v == 0) | ((o == h) & (h == l) & (l == c))
    out = np.zeros(n, dtype=bool)
    out[1:] = quiet[1:] & quiet[:-1] & (ts[1:] - ts[:-1] == bar)
    if whole_run:
        out[:-1] |= out[1:]
    return out


def frame_mask(symbol, df, bar):
    return frozen_mask(
        symbol,
        df["ts"].values,
        df["open"].values,
        df["high"].values,
        df["low"].values,
        df["close"].values,
        df["volume"].values,
        bar,
    )


def mark(symbol, bars, bar):
    """bars: ascending candle dicts. Sets b['frozen'] = True on the frozen ones and returns bars."""
    if bars:
        m = frozen_mask(symbol, *([b[k] for b in bars] for k in ("ts", "open", "high", "low", "close", "volume")), bar)
        for i in np.nonzero(m)[0]:
            bars[i]["frozen"] = True
    return bars


def stale_mask(symbol, df, bar):
    """Backtest: True where the symbol is stale at the close of each bar (frozen, no real trade for 2 bars, or off the
    second source where one is stored)."""
    m = frame_mask(symbol, df, bar)
    if config.asset_class(symbol) != "crypto" or not len(df):
        return m
    ts = df["ts"].values.astype(float)
    last = np.maximum.accumulate(np.where(df["volume"].values > 0, ts, -np.inf))
    m = m | (ts - last > MAX_AGE_BARS * bar)
    if "alt_close" in df:
        alt = df["alt_close"].values.astype(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            m = m | (np.abs(df["close"].values / alt - 1) > MAX_DIFF)
    return m


def second_close(conn, symbol, ts):
    r = conn.execute("SELECT close FROM second_source WHERE symbol=? AND ts=?", (symbol, int(ts))).fetchone()
    return r["close"] if r else None


def stale_reason(symbol, candles, asof, bar, alt_close=None):
    """Live: why this symbol is stale right now, or None. candles: completed bars, ascending (the last few are
    enough)."""
    if config.asset_class(symbol) != "crypto":
        from . import market

        opened = market.session_open(asof)  # stocks are checked only in the regular session, once 2 bars could exist
        if opened is None or asof - opened < MAX_AGE_BARS * bar:
            return None
        if not candles or asof - (candles[-1]["ts"] + bar) > MAX_AGE_BARS * bar:
            return "no trade for more than 2 hours"
        return None
    if not candles:
        return "no prices"
    tail = candles[-(MAX_AGE_BARS + 2) :]
    if frozen_mask(symbol, *([b[k] for b in tail] for k in ("ts", "open", "high", "low", "close", "volume")), bar)[-1]:
        return "frozen prices"
    traded = [b["ts"] for b in tail if b["volume"] > 0]
    if not traded or asof - (traded[-1] + bar) > MAX_AGE_BARS * bar:
        return "no trade for more than 2 hours"
    if alt_close and abs(candles[-1]["close"] / alt_close - 1) > MAX_DIFF:
        return f"price is {abs(candles[-1]['close'] / alt_close - 1) * 100:.1f}% away from Kraken"
    return None


def check(conn, now=None, setup=None):
    """Once per cycle: logs every stale symbol ('skipped: stale feed', one row per bar) and stores the current state for
    the source dots."""
    setup = setup or config.DEFAULT_SETUP
    now = int(now or time.time())
    bar = setup.bar_seconds
    state = {}
    for (s,) in conn.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=?", (setup.timeframe,)).fetchall():
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=? ORDER BY ts DESC LIMIT"
                " 6) ORDER BY ts",
                (s, setup.timeframe, bar, now),
            )
        ]
        why = stale_reason(s, rows, now, bar, second_close(conn, s, rows[-1]["ts"]) if rows else None)
        if why:
            state[s] = {"reason": why, "source": rows[-1]["source"] if rows else None}
            conn.execute(
                "INSERT OR IGNORE INTO dq_log VALUES(?,?,?,?,?)",
                (s, rows[-1]["ts"] if rows else 0, why, "skipped: stale feed", now),
            )
    conn.execute("INSERT OR REPLACE INTO meta VALUES('dq_state', ?)", (json.dumps(state),))
    conn.commit()
    return state


SOURCE_NAME = {"alpaca-iex": "alpaca-bars", "yahoo": "yahoo-bars"}  # candle source -> name in source_health


def current(conn):
    r = conn.execute("SELECT value FROM meta WHERE key='dq_state'").fetchone()
    return json.loads(r["value"]) if r else {}


def tag_faults(conn, setup=None):
    """Marks ideas whose signal bar was frozen: they are left out of every count. Runs once, when the column is added
    (the guard stops new ones)."""
    setup = setup or config.DEFAULT_SETUP
    bar = setup.bar_seconds
    n = 0
    for r in conn.execute("SELECT id, symbol, features, created_at FROM ideas WHERE asset_class='crypto'").fetchall():
        bts = (json.loads(r["features"] or "{}") or {}).get("bar_ts")
        bts = int(bts) if bts else int(r["created_at"] or 0) // bar * bar - bar
        rows = conn.execute(
            "SELECT ts,open,high,low,close,volume FROM candles WHERE symbol=? AND timeframe=? AND ts BETWEEN ? AND ?"
            " ORDER BY ts",
            (r["symbol"], setup.timeframe, bts - bar, bts + bar),
        ).fetchall()
        if not rows:
            continue
        m = frozen_mask(
            r["symbol"],
            *([x[k] for x in rows] for k in ("ts", "open", "high", "low", "close", "volume")),
            bar,
            whole_run=True,
        )
        if any(f and x["ts"] == bts for f, x in zip(m, rows)):
            conn.execute("UPDATE ideas SET data_fault=1 WHERE id=?", (r["id"],))
            n += 1
    return n
