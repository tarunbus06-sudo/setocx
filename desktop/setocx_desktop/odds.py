"""The up/down bar in Ask SETOCX: how often this price really rose or fell from one day to the next. A count of the
past, never a forecast.

Why a plain count: no SETOCX model has shown a real edge, so there is no honest model number to show. On 2026-12-20
three simple "smarter" versions (the last day, the last
5 days and the 20-day average) were fitted on the years before 2024 and tested on 10,679 later days. None beat the plain
count (Brier 0.2497 to 0.2500 against 0.2495; a coin
is 0.2500). Since 2026-12-20 forecast.py (its test: docs/FORECAST.md) gives the answer, and this count is used only on a
PC without a trained model. Change this only with a new out-of-sample test. This module only reads, and nothing in the
engine uses it.
"""

import math, os, pathlib, sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from tradebot import config
from . import vault

MIN_DAYS = 200
SPLIT = 0.45  # a stock that "moves" this much in a day was split, not traded there: the pair is left out
NY = ZoneInfo("America/New_York")


def _history():
    """The long price history (read-only), if this PC has it."""
    for p in (os.getenv("TRADEBOT_HISTORY_DB") or "").split(os.pathsep):
        if p and os.path.isfile(p):
            c = sqlite3.connect(pathlib.Path(p).resolve().as_uri() + "?mode=ro", uri=True)
            yield c
            c.close()


def daily(sym, now):
    """[(day, last price of that day)] for finished days. Crypto days end at 00:00 UTC, stock days with the last bar of
    the US session."""
    q = "SELECT ts, close FROM candles WHERE symbol=? AND timeframe=? AND source!='synthetic' AND close>0 AND ts<=?"
    a = (sym, config.TIMEFRAME, int(now))
    bars = {}
    if vault.in_engine(sym):
        for c in _history():
            try:
                bars.update(c.execute(q, a).fetchall())
            except sqlite3.Error:
                pass
        with vault.engine() as e:
            bars.update((r[0], r[1]) for r in e.execute(q, a))
    else:
        with vault.db() as v:
            bars.update((r[0], r[1]) for r in v.execute(q, a))
    tz = timezone.utc if sym.endswith("-USD") else NY
    out = {}
    for t in sorted(bars):
        out[datetime.fromtimestamp(t, tz).date()] = bars[t]
    out.pop(datetime.fromtimestamp(now, tz).date(), None)
    return sorted(out.items())


def wilson(k, n, z=1.96):
    p = k / n
    d = 1 + z * z / n
    m = (p + z * z / 2 / n) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / 4 / n / n) / d
    return m - h, m + h


def measure(sym, now):
    """{"up", "down" (whole %, sum 100), "days", "since", "low", "high", "lean"} or {"days": n} when there is too little
    history for a fair count."""
    crypto = sym.endswith("-USD")
    d = daily(sym, now)
    up = down = 0
    for (d0, a), (d1, b) in zip(d, d[1:]):
        if (d1 - d0).days > (1 if crypto else 5) or a == b or (not crypto and abs(b / a - 1) > SPLIT):
            continue
        if b > a:
            up += 1
        else:
            down += 1
    n = up + down
    if n < MIN_DAYS:
        return {"days": n}
    lo, hi = wilson(up, n)
    pct = round(100 * up / n)
    return {
        "up": pct,
        "down": 100 - pct,
        "days": n,
        "since": d[0][0].year,
        "low": round(100 * lo),
        "high": round(100 * hi),
        "lean": "up" if lo > 0.5 else "down" if hi < 0.5 else None,
    }
