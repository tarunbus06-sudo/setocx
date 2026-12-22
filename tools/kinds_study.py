"""Amendment 7, "past prices, shown but not used": the champion's price rules replayed since 2020 by kind of idea. Reads
only.
Run: PYTHONPATH=tradebot python tools/kinds_study.py <setocx.db> <backtest_v2.db>"""

import pathlib, sqlite3, sys, time
from tradebot import backtest as bt, learn, learn_ml as ml

live, hist = sys.argv[1:3]
c = sqlite3.connect(pathlib.Path(live).resolve().as_uri() + "?mode=ro", uri=True)
c.row_factory = sqlite3.Row
bars, _ = learn.load_before(c, learn.last_sunday(time.time()), 10 * 365, history=[hist])
d = ml.build_dataset(bars)
d = d[d["t"] >= 1577836800]
mid = int((d["t"].min() + d["t"].max()) // 2)
print(
    "from",
    time.strftime("%Y-%m-%d", time.gmtime(int(d["t"].min()))),
    "split",
    time.strftime("%Y-%m-%d", time.gmtime(mid)),
    "to",
    time.strftime("%Y-%m-%d", time.gmtime(int(d["t"].max()))),
    "trades",
    len(d),
    "avgR",
    round(d["r"].mean(), 4),
)
n = 0
for cls in ("stock", "crypto"):
    for way in ("long", "short"):
        x = d[(d["asset_class"] == cls) & (d["direction"] == way)]
        out, bad = [], True
        n += 1
        for half in (x[x["t"] < mid], x[x["t"] >= mid]):
            p = ml.mean_gt0_p([{"t": t, "r": -r} for t, r in zip(half["t"], half["r"])], seed=700 + n)
            out.append((len(half), round(half["r"].mean(), 4), round((half["r"] > 0).mean(), 3), p))
            bad &= len(half) >= 200 and half["r"].mean() < 0 and p < 0.0125
        print(
            cls,
            way,
            "all",
            len(x),
            round(x["r"].mean(), 4),
            "| halves (n, avgR, won, p of not losing)",
            out,
            "LOSING" if bad else "not shown as losing in both halves",
        )
