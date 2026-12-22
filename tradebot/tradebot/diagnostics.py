"""Step-1 diagnostics + data-coverage guards. Writes reports/news_funnel.md.
Usage: python -m tradebot.diagnostics --db backtest.db [--retag] [--invalidate "invalid: news truncated"] [--quick]"""

import argparse, json, math
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from . import config, db

LIQUID = {"SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "GOOGL", "META", "AMD", "BTC-USD", "ETH-USD"}
MIN_MONTHLY = 20


def _ym(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def _months(a, b):
    out, y, m = [], int(a[:4]), int(a[5:])
    while f"{y:04d}-{m:02d}" <= b:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def news_counts(conn):
    """{symbol: {month: {source: n}}} from stored news (symbols already normalised)."""
    out = {}
    for r in conn.execute(
        "SELECT j.value s, strftime('%Y-%m', n.published_at, 'unixepoch') m, n.source src, COUNT(*) c "
        "FROM news n, json_each(n.symbols) j GROUP BY 1,2,3"
    ):
        out.setdefault(r["s"], {}).setdefault(r["m"], {})[r["src"]] = r["c"]
    return out


def price_ranges(conn, timeframe=None):
    tf = timeframe or config.TIMEFRAME
    return {
        r["symbol"]: (r["a"], r["b"])
        for r in conn.execute(
            "SELECT symbol, MIN(ts) a, MAX(ts) b FROM candles WHERE timeframe=? GROUP BY symbol", (tf,)
        )
    }


def coverage_warnings(conn, timeframe=None, since=None, classes=None):
    """Guard run after every fetch. Any symbol-month with 0 items, or < MIN_MONTHLY for liquid names, is a warning.
    The still-running current month only counts for the zero rule once 7 days have passed."""
    counts, ranges, w = news_counts(conn), price_ranges(conn, timeframe), []
    now = datetime.now(timezone.utc)
    for sym, (a, b) in sorted(ranges.items()):
        if sym in config.BENCHMARKS or (classes and config.asset_class(sym) not in classes):
            continue  # benchmarks get no ideas; study may be limited to one class
        if since:
            a = max(a, since)
        ms = _months(_ym(a), _ym(b))
        cur = now.strftime("%Y-%m")
        zero, low = [], []
        for m in ms:
            n = sum(counts.get(sym, {}).get(m, {}).values())
            partial = m == cur
            if n == 0 and not (partial and now.day < 7):
                zero.append(m)
            elif n < MIN_MONTHLY and sym in LIQUID and not partial:
                low.append(f"{m}={n}")
        if zero:
            w.append(
                f"{sym}: 0 news items in {len(zero)} month(s): {', '.join(zero[:6])}{' ...' if len(zero) > 6 else ''}"
            )
        if low:
            w.append(
                f"{sym}: fewer than {MIN_MONTHLY} items in {len(low)} month(s):"
                f" {', '.join(low[:6])}{' ...' if len(low) > 6 else ''}"
            )
    fs = conn.execute("SELECT value FROM meta WHERE key='fetch_start'").fetchone()
    if fs:
        req = int(fs["value"])
        for sym, (a, b) in sorted(ranges.items()):
            if (a - req) > 14 * 86400 and not (classes and config.asset_class(sym) not in classes):
                w.append(
                    f"{sym}: no price data before {datetime.fromtimestamp(a, timezone.utc).date()} (requested from"
                    f" {datetime.fromtimestamp(req, timezone.utc).date()})"
                )
    if not ranges:
        w.append("no price data stored")
    return w


def header_md(conn, timeframe=None):
    """Per symbol: sources, item count, date range of news and of prices. Always included in report headers."""
    counts, ranges = news_counts(conn), price_ranges(conn, timeframe)
    L = ["| symbol | news items | sources | first news | last news | price range |", "|---|---|---|---|---|---|"]
    for sym in sorted(set(ranges) | set(counts)):
        src = {}
        for m in counts.get(sym, {}).values():
            for s, c in m.items():
                src[s] = src.get(s, 0) + c
        r = conn.execute(
            "SELECT MIN(n.published_at) a, MAX(n.published_at) b FROM news n, json_each(n.symbols) j WHERE j.value=?",
            (sym,),
        ).fetchone()
        pr = ranges.get(sym)
        L.append(
            f"| {sym} | {sum(src.values())} | {', '.join(f'{k}:{v}' for k, v in sorted(src.items())) or '-'} |"
            f" {datetime.fromtimestamp(r['a'], timezone.utc).date() if r['a'] else '-'} |"
            f" {datetime.fromtimestamp(r['b'], timezone.utc).date() if r['b'] else '-'} |"
            f" {datetime.fromtimestamp(pr[0], timezone.utc).date()} to"
            f" {datetime.fromtimestamp(pr[1], timezone.utc).date()} |"
            if pr
            else f"| {sym} | - | - | - | - | no prices |"
        )
    return "\n".join(L)


def coverage_md(conn, timeframe=None):
    counts, ranges = news_counts(conn), price_ranges(conn, timeframe)
    L = [
        "| symbol | months with price data | months with 0 news | median items/month | last 3 months |",
        "|---|---|---|---|---|",
    ]
    for sym, (a, b) in sorted(ranges.items()):
        ms = _months(_ym(a), _ym(b))
        per = [sum(counts.get(sym, {}).get(m, {}).values()) for m in ms]
        L.append(
            f"| {sym} | {len(ms)} | {sum(1 for x in per if x == 0)} | {int(np.median(per)) if per else 0} |"
            f" {', '.join(str(x) for x in per[-3:])} |"
        )
    srcs = conn.execute(
        "SELECT source, COUNT(*) c, MIN(published_at) a, MAX(published_at) b FROM news GROUP BY source ORDER BY c DESC"
    ).fetchall()
    L += [
        "",
        "News sources that actually ran (stored items):",
        "",
        "| source | items | first | last |",
        "|---|---|---|---|",
    ]
    L += [
        f"| {s['source']} | {s['c']} | {datetime.fromtimestamp(s['a'], timezone.utc).date()} |"
        f" {datetime.fromtimestamp(s['b'], timezone.utc).date()} |"
        for s in srcs
    ]
    if not srcs:
        L.append("| (none) | 0 | - | - |")
    return "\n".join(L)


def sentiment_md(conn):
    rows = conn.execute("SELECT source, sentiment FROM news").fetchall()
    if not rows:
        return "No news stored."
    s = np.array([r["sentiment"] for r in rows])
    L = []
    L.append(
        f"- Headlines: {len(s)}. Exactly 0: {np.mean(s == 0)*100:.1f}%. |s| < 0.05:"
        f" {np.mean(np.abs(s) < 0.05)*100:.1f}%. Mean |s|: {np.abs(s).mean():.3f}."
    )
    h, _ = np.histogram(s, bins=np.linspace(-1, 1, 11))
    L.append("- Histogram (-1..1, 10 bins): " + ", ".join(str(int(x)) for x in h))
    by = {}
    for r in rows:
        by.setdefault(r["source"], []).append(r["sentiment"])
    L += ["", "| source | n | share exactly 0 | share abs<0.05 |", "|---|---|---|---|"]
    L += [
        f"| {k} | {len(v)} | {np.mean(np.array(v) == 0)*100:.1f}% | {np.mean(np.abs(v) < 0.05)*100:.1f}% |"
        for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))
    ]
    return "\n".join(L)


def funnel(table, rows, tsl, setup, params=None):
    """Gate funnel per asset class at the base params: where do decision points drop out?"""
    from . import backtest as bt, ranker

    params = params or bt.BASE_NEWS
    w = dict(ranker.W)
    w["news"] = params["news_w"]
    stages = [
        "decision points (valid features + ATR)",
        "price trend gate passes",
        "any headline in 48h",
        "|sentiment| >= 0.05",
        "news sign agrees with price",
        "cost gate passes",
        "score >= min",
        "trades (top-5 cap, dedupe, fill)",
    ]
    out = {c: dict.fromkeys(stages, 0) for c in ("stock", "crypto")}
    out_any = {c: 0 for c in out}  # decision points with n>0 regardless of price gate
    for t, sym, f, ns in table:
        cls = config.asset_class(sym)
        c = out[cls]
        if any(f.get(k) is None or f[k] != f[k] for k in ("sma_ratio", "ret_24", "price")) or not (
            f.get("stop_atr") and f["stop_atr"] == f["stop_atr"] and f["stop_atr"] > 0
        ):
            continue
        c[stages[0]] += 1
        if ns[1] > 0:
            out_any[cls] += 1
        _, _, _, pb = ranker.price_components(f, w)
        if abs(pb) < 0.02:
            continue
        c[stages[1]] += 1
        sgn = 1 if pb > 0 else -1
        if ns[1] == 0:
            continue
        c[stages[2]] += 1
        if abs(ns[0]) < ranker.MIN_NEWS_SENT:
            continue
        c[stages[3]] += 1
        if ns[0] * sgn <= 0:
            continue
        c[stages[4]] += 1
        stop_d, _, _ = config.target_distance(setup, sym, f["stop_atr"])
        cost_r = 2 * config.COST_BPS[cls] / 100 / (stop_d / f["price"] * 100)
        if setup.max_cost_r is not None and cost_r > setup.max_cost_r:
            continue
        c[stages[5]] += 1
        idea = ranker.evaluate(sym, f, ns, t, w, True, setup)
        if idea and idea["score"] >= params["min_score"]:
            c[stages[6]] += 1
    trades, _ = bt.run(table, rows, tsl, params, setup)
    for x in trades:
        out[x["asset_class"]][stages[7]] += 1
    return out, out_any, stages


def funnel_md(table, rows, tsl, setup):
    out, any_n, stages = funnel(table, rows, tsl, setup)
    L = ["| stage | stock | crypto |", "|---|---|---|"]
    L += [f"| {s} | {out['stock'][s]} | {out['crypto'][s]} |" for s in stages]
    L.append(
        f"| (memo) decision points with any headline, before the price gate | {any_n['stock']} | {any_n['crypto']} |"
    )
    return "\n".join(L)


def atr_audit_md(conn, timeframe=None):
    """Live daily-ATR% per symbol plus data-quality checks (gaps, partial first day, bad ticks)."""
    from . import features

    tf = timeframe or config.TIMEFRAME
    L = [
        (
            "| symbol | completed days | daily ATR % | median daily range % (30d) | hourly bars last 30d (expected) |"
            " gaps > 3h | max 1h move % |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for (sym,) in conn.execute(
        "SELECT DISTINCT symbol FROM candles WHERE timeframe=? ORDER BY symbol", (tf,)
    ).fetchall():
        df = pd.DataFrame(
            [
                dict(r)
                for r in conn.execute("SELECT * FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts", (sym, tf))
            ]
        )
        if len(df) < 30:
            continue
        datr = features.daily_atr_series(df).iloc[-1]
        price = df.close.iloc[-1]
        last = df[df.ts >= df.ts.iloc[-1] - 30 * 86400]
        g = last.assign(day=last.ts // 86400).groupby("day")
        rng = ((g.high.max() - g.low.min()) / g.close.last() * 100).iloc[:-1]
        gaps = (
            int((np.diff(last.ts.values) > 3 * 3600).sum())
            if config.asset_class(sym) == "crypto"
            else "n/a (market hours)"
        )
        mv = (last.close / last.open - 1).abs().max() * 100
        exp = 720 if config.asset_class(sym) == "crypto" else 147
        L.append(
            f"| {sym} | {df.ts.floordiv(86400).nunique()} | {'n/a' if pd.isna(datr) else f'{datr / price * 100:.2f}'} |"
            f" {rng.median():.2f} | {len(last)} ({exp}) | {gaps} | {mv:.1f} |"
        )
    return "\n".join(L)


def report(conn, setup=None, quick=False):
    from . import backtest as bt

    setup = setup or config.DEFAULT_SETUP
    warn = coverage_warnings(conn, setup.timeframe)
    L = ["# News funnel diagnostics", ""]
    if warn:
        L += (
            ["## WARNING: news coverage gaps", ""]
            + [f"- {x}" for x in warn]
            + ["", "Results that depend on news are not valid until these are fixed.", ""]
        )
    L += [
        "## Data used (source, count, date range per symbol)",
        "",
        header_md(conn, setup.timeframe),
        "",
        "## a) News coverage per symbol",
        "",
        coverage_md(conn, setup.timeframe),
        "",
        "## d) Sentiment distribution",
        "",
        sentiment_md(conn),
        "",
        "## Daily-ATR audit (sizing sanity)",
        "",
        atr_audit_md(conn, setup.timeframe),
        "",
    ]
    bars, news = bt.load_db(conn, setup)
    if bars:
        table = bt.decision_table(bars, news, setup)
        rows, tsl = bt.bar_rows(bars)
        L += ["## c) Gate funnel at base params (news+price)", "", funnel_md(table, rows, tsl, setup), ""]
        if not quick:
            res = bt.evaluate_setup(bars, news, setup)
            for mode, r in res["modes"].items():
                L.append(
                    f"- **e) {mode}**: {len(r['fallback_months'])} of {len(r['log'])} test months had no parameter set"
                    f" reaching 30 tune trades (base params used): {', '.join(r['fallback_months']) or 'none'}."
                )
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=config.DB_PATH)
    ap.add_argument("--out", default="reports/news_funnel.md")
    ap.add_argument("--retag", action="store_true", help="normalise stored crypto news symbols (BTCUSD -> BTC-USD)")
    ap.add_argument(
        "--invalidate", metavar="REASON", help="mark all saved backtest runs invalid so Analytics ignores them"
    )
    ap.add_argument("--quick", action="store_true", help="skip the walk-forward fallback count")
    a = ap.parse_args()
    conn = db.connect(a.db)
    if a.retag:
        print("retagged rows:", db.retag_news_symbols(conn))
    if a.invalidate:
        from . import backtest as bt

        print("invalidated runs:", bt.invalidate_runs(conn, a.invalidate))
    open(a.out, "w").write(report(conn, quick=a.quick))
    print("wrote", a.out)


if __name__ == "__main__":
    main()
