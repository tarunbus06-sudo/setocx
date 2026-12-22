"""Live/backtest parity check. For the same symbol and window, the LIVE ingest path (ingest._ccxt_candles /
ingest.alpaca_candles) and the
BACKTEST fetch path (backtest.fetch_crypto_history / backtest.fetch_stock_bars) must store identical bar timestamps
(bar-START convention),
identical OHLCV, and give identical features (the live-style features.compute on the stored bars vs the backtest's
features.compute_frame).
Market data only. Run before trusting any backtest number as evidence about live behaviour:  python -m tradebot.cli
parity SYMBOL START END
"""

import math, sqlite3, sys
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from . import backtest as bt, config, db, features, ingest, ranker

EXPECT_OFFSET = {
    "stock": 0,
    "crypto": 0,
}  # seconds past the hour at which a 1h bar STARTS. Alpaca cuts hourly bars on the clock hour (checked on real
# data: the 14:00 UTC bar holds the 14:30 open, the 21:00 bar only a few after-hours shares). :30 bars come from Yahoo.
FEATS = ["price", "ret_5", "ret_24", "sma_ratio", "rsi", "atr", "daily_atr", "stop_atr", "vol_ratio"]
TOL = 1e-9
SAMPLE = 40


def _mem():
    conn = db.connect(":memory:")
    return conn


def _utc(s):
    return s if isinstance(s, datetime) else datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def _read(conn, sym, st):
    return [
        dict(r)
        for r in conn.execute("SELECT * FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts", (sym, st.timeframe))
    ]


def rows_live(symbol, t0, t1, ex=None, client=None, st=None):
    """Candles as the live loop stores them (same functions, explicit window). t0 includes the warm-up."""
    st = st or config.DEFAULT_SETUP
    conn = _mem()
    if config.asset_class(symbol) == "crypto":
        pages = int((t1 - t0).total_seconds() // 3600 // 300) + 6
        rows = ingest._ccxt_candles(
            "coinbaseexchange",
            symbol,
            "coinbase",
            since_ms=int(t0.timestamp() * 1000),
            until_ms=int(t1.timestamp() * 1000),
            pages=pages,
            ex=ex,
        )
    else:
        rows = ingest.alpaca_candles([symbol], start=t0, end=t1, client=client)
    ingest._store_candles(conn, rows)
    conn.commit()
    return _read(conn, symbol, st)


def rows_backtest(symbol, t0, t1, ex=None, client=None, st=None):
    """Candles as the backtest history loader stores them."""
    st = st or config.DEFAULT_SETUP
    conn = _mem()
    if config.asset_class(symbol) == "crypto":
        if ex is None:
            import ccxt

            ex = ccxt.coinbaseexchange({"enableRateLimit": True})
        bt.fetch_crypto_history(conn, ex, symbol, st, int(t0.timestamp() * 1000), int(t1.timestamp() * 1000))
    else:
        if client is None:
            from alpaca.data.historical import StockHistoricalDataClient

            client = StockHistoricalDataClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY)
        bt.fetch_stock_bars(conn, client, [symbol], st, t0, t1)
    return [r for r in _read(conn, symbol, st) if r["ts"] < int(t1.timestamp())]


def _rel(a, b):
    if a is None or b is None or (isinstance(a, float) and math.isnan(a)) or (isinstance(b, float) and math.isnan(b)):
        return (
            0.0
            if (a is None or (isinstance(a, float) and math.isnan(a)))
            and (b is None or (isinstance(b, float) and math.isnan(b)))
            else float("inf")
        )
    return abs(a - b) / (abs(b) + 1e-9)


def _offsets(rows):
    return sorted({r["ts"] % 3600 for r in rows})


def compare(symbol, live, back, start_ts, end_ts, st=None, sample=SAMPLE):
    """live/back: candle dict lists (warm-up included). Returns a report dict; report['ok'] is the verdict."""
    st = st or config.DEFAULT_SETUP
    cls = config.asset_class(symbol)
    exp = EXPECT_OFFSET[cls]
    rep = {"symbol": symbol, "class": cls, "nLive": len(live), "nBacktest": len(back), "problems": []}
    P = rep["problems"]
    # (b) bar-start convention
    ol, ob = _offsets(live), _offsets(back)
    rep["offsetsLive"], rep["offsetsBacktest"] = ol, ob
    for name, o in (("live", ol), ("backtest", ob)):
        if o and o != [exp]:
            P.append(f"{name} bar-start offsets {o} s past the hour; expected [{exp}] for {cls} (bar-START convention)")
    # (a) timestamps over the evaluated window, completed bars only
    inw = lambda rows: {r["ts"]: r for r in rows if start_ts <= r["ts"] and r["ts"] + st.bar_seconds <= end_ts}
    L, B = inw(live), inw(back)
    rep["nCompared"] = len(set(L) & set(B))
    only_l, only_b = sorted(set(L) - set(B)), sorted(set(B) - set(L))
    rep["onlyLive"], rep["onlyBacktest"] = len(only_l), len(only_b)
    if only_l:
        P.append(f"{len(only_l)} bar timestamps only in LIVE path, first {only_l[0]}")
    if only_b:
        P.append(f"{len(only_b)} bar timestamps only in BACKTEST path, first {only_b[0]}")
    if not L or not B:
        P.append("no bars in the compared window")
    # (c) OHLCV
    bad = [
        t
        for t in set(L) & set(B)
        if any(_rel(L[t][k], B[t][k]) > TOL for k in ("open", "high", "low", "close", "volume"))
    ]
    rep["ohlcvMismatch"] = len(bad)
    if bad:
        P.append(f"{len(bad)} bars differ in OHLCV, first {min(bad)}")
    # (d) features: backtest compute_frame on each path's own stored bars
    if live and back:
        fl = features.compute_frame(pd.DataFrame(live).reset_index(drop=True), st)
        fl["ts"] = [r["ts"] for r in live]
        fb = features.compute_frame(pd.DataFrame(back).reset_index(drop=True), st)
        fb["ts"] = [r["ts"] for r in back]
        fl, fb = fl.set_index("ts"), fb.set_index("ts")
        common = sorted(set(L) & set(B))
        worst = {}
        for k in FEATS:
            d = max((_rel(float(fl.at[t, k]), float(fb.at[t, k])) for t in common), default=0.0)
            worst[k] = d
        rep["featureMaxRelDiff"] = worst
        for k, d in worst.items():
            if d > TOL:
                P.append(f"feature {k} differs between live and backtest bars (max rel diff {d:.3g})")
        # (e) live-style features.compute (last MAX_BARS bars up to bar i) vs backtest compute_frame at the same bar
        idx = sorted(common)
        if idx:
            pick = idx[:: max(1, len(idx) // sample)][:sample] + [idx[-1]]
            by_ts = {r["ts"]: i for i, r in enumerate(live)}
            worst2 = {}
            for t in pick:
                i = by_ts[t]
                win = live[max(0, i + 1 - ranker.MAX_BARS) : i + 1]
                f = features.compute(win, st)
                if f is None:
                    continue
                for k in FEATS:
                    if k in f:
                        d = _rel(None if f[k] is None else float(f[k]), float(fb.at[t, k]) if t in fb.index else None)
                        worst2[k] = max(worst2.get(k, 0.0), d)
            rep["liveStyleMaxRelDiff"] = worst2
            for k, d in worst2.items():
                if d > TOL:
                    P.append(
                        f"live-style compute({k}) differs from backtest compute_frame (max rel diff {d:.3g}): too"
                        " little history behind the bar?"
                    )
    rep["ok"] = not P
    return rep


def run(symbol, start, end, ex=None, client=None, st=None):
    """start/end: ISO dates or datetimes (UTC). Fetches [start - DEPTH_DAYS, end) through BOTH paths and compares
    [start, end)."""
    st = st or config.DEFAULT_SETUP
    symbol = config.normalize_symbol(symbol) if hasattr(config, "normalize_symbol") else symbol
    s, e = _utc(start), _utc(end)
    w0 = datetime.fromtimestamp(s.timestamp() - ingest.DEPTH_DAYS * 86400, timezone.utc)
    live = rows_live(symbol, w0, e, ex=ex, client=client, st=st)
    back = rows_backtest(symbol, w0, e, ex=ex, client=client, st=st)
    return compare(symbol, live, back, int(s.timestamp()), int(e.timestamp()), st)


def format_report(rep):
    out = [
        (
            f"PARITY {'OK' if rep['ok'] else 'FAILED'}: {rep['symbol']} ({rep['class']}) live bars {rep['nLive']},"
            f" backtest bars {rep['nBacktest']}, compared {rep['nCompared']}"
        ),
        f"  bar-start offsets (s past the hour): live {rep['offsetsLive']} backtest {rep['offsetsBacktest']}",
    ]
    if "featureMaxRelDiff" in rep:
        out.append(
            "  max rel diff, stored bars: " + ", ".join(f"{k} {v:.1e}" for k, v in rep["featureMaxRelDiff"].items())
        )
    if "liveStyleMaxRelDiff" in rep:
        out.append(
            "  max rel diff, live-style vs backtest: "
            + ", ".join(f"{k} {v:.1e}" for k, v in rep["liveStyleMaxRelDiff"].items())
        )
    out += ["  PROBLEM: " + p for p in rep["problems"]]
    return "\n".join(out)


def main(args):
    if len(args) != 3:
        print(
            "usage: python -m tradebot.cli parity SYMBOL START END   e.g. parity AAPL 2026-01-05 2026-02-05  /  parity"
            " BTC-USD 2026-01-05 2026-02-05"
        )
        return 2
    try:
        rep = run(*args)
    except Exception as e:
        print(f"PARITY ERROR: {type(e).__name__}: {e}")
        return 2
    print(format_report(rep))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
