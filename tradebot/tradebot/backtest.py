"""M4 backtest harness. Reuses ranker.evaluate (signals) and paper.simulate (fills, gaps, costs) so backtest == live
logic.
Point-in-time: signal at time t uses bars with ts+15m <= t and news published <= t; fill at first bar open >= t.
Walk-forward: tune on trailing N months, test next month, roll; last K months are a holdout evaluated once."""

import argparse, bisect, json, math, sqlite3, time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from . import config, db, dq, features, ingest, paper, ranker

H = 3600
P_THRESHOLD = 0.025  # Bonferroni: two pre-registered tests (news+price walk-forward, news-spike) on the same data
MIN_TRADES = 200


def verdict(m, rb, name):
    """Pre-registered decision. < MIN_TRADES -> INCONCLUSIVE (neither pass nor fail). Otherwise PASS needs avg R above
    the random
    baseline with bootstrap p < P_THRESHOLD; anything else is FAIL (no edge)."""
    n = m.get("trades", 0)
    if n < MIN_TRADES:
        return (
            False,
            (
                f"INCONCLUSIVE ({name}): only {n} trades (need >= {MIN_TRADES}); avg R={m.get('avg_R')}, random"
                f" baseline={rb}. Not a pass and not a fail."
            ),
        )
    ok = bool(rb and m["avg_R"] > rb["random_avg_R"] and rb["p_value"] < P_THRESHOLD)
    if ok:
        return (
            True,
            (
                f"PASS ({name}): trades={n}, avg R={m['avg_R']}, random={rb['random_avg_R']}, p={rb['p_value']} <"
                f" {P_THRESHOLD}. Still needs forward paper tracking."
            ),
        )
    return (
        False,
        (
            f"FAIL ({name}): no demonstrated edge. trades={n}, avg R={m['avg_R']}, random baseline={rb} (need p <"
            f" {P_THRESHOLD})."
        ),
    )


NEWS_W = [0.2, 0.35, 0.5]
MIN_SCORES = [20.0, 35.0, 50.0]


def grid(use_news):
    return [
        {"use_news": use_news, "news_w": nw if use_news else 0.0, "min_score": ms}
        for nw in (NEWS_W if use_news else [0.0])
        for ms in MIN_SCORES
    ]


BASE_NEWS = {
    "use_news": True,
    "news_w": 0.35,
    "min_score": 20.0,
}  # live defaults; used when a tune window has too few trades
BASE_PRICE = {"use_news": False, "news_w": 0.0, "min_score": 20.0}


def pkey(p):
    return f"news={int(p['use_news'])},nw={p['news_w']},min={p['min_score']}"


def month_of(ts):
    return pd.Timestamp(ts, unit="s", tz="UTC").strftime("%Y-%m")


# ---------------- data ----------------
def _with_second_source(conn, sym, df):
    """Adds alt_close (Kraken's close of the same bar) where the live loop stored one, so rule DQ-1 sees the same data
    as live."""
    try:
        alt = dict(conn.execute("SELECT ts, close FROM second_source WHERE symbol=?", (sym,)).fetchall())
    except sqlite3.OperationalError:  # history files have no such table
        return df
    return df.assign(alt_close=df["ts"].map(alt).astype(float)) if alt else df


def load_db(conn, setup=None):
    setup = setup or config.DEFAULT_SETUP
    bars, news = {}, {}
    for (sym,) in conn.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=?", (setup.timeframe,)).fetchall():
        df = pd.read_sql_query(
            "SELECT ts,open,high,low,close,volume FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts",
            conn,
            params=(sym, setup.timeframe),
        )
        if len(df) > 60:
            bars[sym] = _with_second_source(conn, sym, df)
            news[sym] = []
    for r in conn.execute("SELECT id,symbols,sentiment,published_at FROM news ORDER BY published_at"):
        for s in json.loads(r["symbols"]):
            if s in news:
                news[s].append((r["published_at"], r["sentiment"], r["id"]))
    return bars, news


def spike_stats(t_arr, pub, sent, opens, closes, window_h=6, base_days=20):
    """Pre-registered news-volume spike stats at each decision time t (causal: only news with published <= t).
    C = headlines in (t-6h, t]; baseline = counts in the 80 preceding non-overlapping 6h windows (20 days);
    z = (C - mean) / max(std, 1.0). Also avg sentiment of the C items, the bar return, and a warm-up flag
    (>= 20 days since the symbol's first headline)."""
    W6 = window_h * H
    nwin = base_days * 24 // window_h
    m = len(t_arr)
    if len(pub) == 0:
        return {
            "z": np.zeros(m),
            "n": np.zeros(m, dtype=int),
            "avg": np.zeros(m),
            "ret": closes / opens - 1,
            "ok": np.zeros(m, dtype=bool),
        }
    edges = t_arr[:, None] - W6 * np.arange(0, nwin + 2)[None, :]
    pos = np.searchsorted(pub, edges, side="right")
    counts = pos[:, :-1] - pos[:, 1:]
    C = counts[:, 0]
    base = counts[:, 1:]
    z = (C - base.mean(1)) / np.maximum(base.std(1), 1.0)
    cs = np.concatenate([[0.0], np.cumsum(sent)])
    avg = np.where(C > 0, (cs[pos[:, 0]] - cs[pos[:, 1]]) / np.maximum(C, 1), 0.0)
    return {"z": z, "n": C, "avg": avg, "ret": closes / opens - 1, "ok": (t_arr - pub[0]) >= base_days * 86400}


def decision_table(bars, news, setup=None, spike=False):
    """Param-independent: features + decayed news stat at every decision time. Rows: (t, sym, f, (ns, n, ids)).
    1h setup decides at every completed bar; the 15m comparison decides hourly."""
    setup = setup or config.DEFAULT_SETUP
    BAR = setup.bar_seconds
    table = []
    for sym, df in bars.items():
        if sym in config.BENCHMARKS:
            continue  # benchmarks only: no ideas (their bars still feed buy-and-hold)
        F = features.compute_frame(df, setup)
        ts = df["ts"].values
        nws = news.get(sym, [])
        pub = np.array([x[0] for x in nws], dtype=float)
        sent = np.array([x[1] for x in nws], dtype=float)
        ids = [x[2] for x in nws]
        # 1h setup: every completed bar is a decision (stock bars start at :30, so an on-the-hour test would drop ALL
        # stock decisions);
        # 15m comparison: decide on the hour only
        idx = np.arange(len(ts)) if BAR >= H else np.nonzero(((ts + BAR) % H) == 0)[0]
        recs = F.iloc[idx].to_dict("records")
        stale = dq.stale_mask(sym, df, BAR)
        sp = spike_stats(ts[idx] + BAR, pub, sent, df["open"].values[idx], df["close"].values[idx]) if spike else None
        for k_, (i, f) in enumerate(zip(idx, recs)):
            if i < 40:
                continue
            if stale[i]:
                f["stale"] = True  # rule DQ-1: no idea from this bar
            t = int(ts[i]) + BAR
            if not config.trainable(sym, t):
                continue  # Amendment 9: no hindsight from assets added later
            lo = bisect.bisect_right(pub, t - 48 * H)
            hi = bisect.bisect_right(pub, t)  # published <= t only
            n = hi - lo
            if n:
                wts = 0.5 ** ((t - pub[lo:hi]) / H / ranker.NEWS_HALF_LIFE_H)
                ns = float((wts * sent[lo:hi]).sum() / wts.sum())
                nid = ids[max(lo, hi - 5) : hi][::-1]
                cnt = (int((sent[lo:hi] > 0.05).sum()), int((sent[lo:hi] < -0.05).sum()))
            else:
                ns, nid, cnt = 0.0, [], (0, 0)
            table.append((t, sym, f, (ns, n, nid, cnt, {kk: sp[kk][k_] for kk in sp} if sp else None)))
    table.sort(key=lambda r: r[0])
    return table


def bar_rows(bars, bar=H):
    rows = {s: dq.mark(s, df.to_dict("records"), bar) for s, df in bars.items()}
    tsl = {s: df["ts"].tolist() for s, df in bars.items()}
    return rows, tsl


def _until_settled(rows, ts, t, expires_at):
    """The bars an idea can live on: from t to the first bar after expiry, or further if the feed had stopped (rule
    DQ-1)."""
    e = bisect.bisect_left(ts, expires_at) + 1
    while e < len(rows) and rows[e - 1].get("frozen"):
        e += 1
    return rows[bisect.bisect_left(ts, t) : e]


# ---------------- simulation ----------------
def run_generic(table, rows, tsl, setup, make_ideas, top=5):
    """make_ideas(t, group) -> list of ideas (score, symbol, direction, entry, stop, target, expires_at...). Applies the
    top-5 cap,
    one-open-per-symbol+direction dedupe, and paper.simulate. Returns (trades, unfilled)."""
    open_until, trades, unfilled = {}, [], 0
    k = 0
    while k < len(table):
        t = table[k][0]
        j0 = k
        while k < len(table) and table[k][0] == t:
            k += 1
        cands = make_ideas(t, table[j0:k])
        cands.sort(key=lambda i: i["score"], reverse=True)
        for idea in cands[:top]:
            sym, d = idea["symbol"], idea["direction"]
            if open_until.get((sym, d), 0) > t:  # dedupe: one open idea per symbol+direction
                continue
            sl = _until_settled(rows[sym], tsl[sym], t, idea["expires_at"])
            if not sl or sl[-1]["ts"] < idea["expires_at"] - 2 * setup.bar_seconds - 3 * 86400 * (
                idea["asset_class"] == "stock"
            ):
                continue  # data ends before the idea could resolve
            r = paper.simulate(
                d,
                idea["asset_class"],
                idea["entry"],
                idea["stop"],
                idea["target"],
                t,
                idea["expires_at"],
                sl,
                idea["expires_at"],
            )
            if not r or not r.get("status") or r["status"] == "unfilled":
                unfilled += 1
                continue
            open_until[sym, d] = r["closed_ts"]
            trades.append(
                {
                    "symbol": sym,
                    "asset_class": idea["asset_class"],
                    "direction": d,
                    "score": idea["score"],
                    "t": t,
                    "month": month_of(t),
                    "closed_ts": r["closed_ts"],
                    "status": r["status"],
                    "ret": r["return_pct"],
                    "r": r["r_multiple"],
                    "stop_pct": abs(idea["entry"] - idea["stop"]) / idea["entry"],
                    "tgt_pct": abs(idea["target"] - idea["entry"]) / idea["entry"],
                }
            )
    return trades, unfilled


def run(table, rows, tsl, params, setup=None, top=5):
    setup = setup or config.DEFAULT_SETUP
    w = dict(ranker.W)
    w["news"] = params["news_w"]

    def make(t, group):
        out = []
        for _, sym, f, ns in group:
            idea = ranker.evaluate(sym, f, ns, t, w, params["use_news"], setup)
            if idea and idea["score"] >= params["min_score"]:
                out.append(idea)
        return out

    return run_generic(table, rows, tsl, setup, make, top)


def run_spike(table, rows, tsl, setup=None, top=5):
    """Pre-registered event rule, single parameter set, no grid: a news-volume spike (z >= 2, >= 3 headlines in 6h, |avg sentiment| >= 0.05)
    at the previous consecutive bar sets the direction; the NEXT completed bar must close in that direction; then enter
    (fill at the following open).
    """
    setup = setup or config.DEFAULT_SETUP
    prev = {}

    def make(t, group):
        out = []
        for _, sym, f, ns in group:
            sp = ns[4]
            p = prev.get(sym)
            prev[sym] = (t, sp)
            if not sp or not p or p[0] != t - setup.bar_seconds or not p[1]:
                continue
            ps = p[1]
            if not (ps["ok"] and ps["z"] >= 2 and ps["n"] >= 3 and abs(ps["avg"]) >= 0.05):
                continue
            d = 1 if ps["avg"] > 0 else -1
            if sp["ret"] * d <= 0:  # next bar must confirm the direction
                continue
            idea = ranker.spike_idea(sym, f, d, ps["z"], t, setup)
            if idea:
                out.append(idea)
        return out

    return run_generic(table, rows, tsl, setup, make, top)


# ---------------- metrics ----------------
def metrics(trades):
    tr = [x for x in trades if x["r"] is not None]
    n = len(tr)
    if not n:
        return {"trades": 0}
    R = np.array([x["r"] for x in sorted(tr, key=lambda x: x["closed_ts"])])
    pos, neg = R[R > 0].sum(), -R[R < 0].sum()
    eq = np.cumsum(R)
    return {
        "trades": n,
        "hit_rate": round(float((R > 0).mean()), 3),
        "avg_R": round(float(R.mean()), 3),
        "avg_ret_pct": round(float(np.mean([x["ret"] for x in tr])), 3),
        "profit_factor": round(float(pos / neg), 2) if neg else None,
        "max_dd_R": round(float((np.maximum.accumulate(eq) - eq).max()), 2),
    }


def calibration(trades, edges=(20, 40, 60, 80, 101)):
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        b = [x for x in trades if lo <= x["score"] < hi]
        out.append(
            {
                "bucket": f"{lo}-{min(hi, 100)}",
                "trades": len(b),
                "win_rate": round(float(np.mean([x["r"] > 0 for x in b])), 3) if b else None,
                "avg_R": round(float(np.mean([x["r"] for x in b])), 3) if b else None,
            }
        )
    return out


# ---------------- walk-forward ----------------
def walk_forward(trades_by_p, months, tune_m=12, holdout_m=3, min_trades=30, base_key=None):
    """Returns (oos trades, log, holdout trades, holdout param key, holdout_fallback).
    A tune window where no parameter set reaches min_trades falls back to the BASE params (flagged in the log)."""
    usable = months[: len(months) - holdout_m]
    keys = list(trades_by_p)
    default = base_key if base_key in trades_by_p else keys[len(keys) // 2]

    def pick(window):
        best = None
        ws = set(window)
        for k in keys:
            sel = [x["r"] for x in trades_by_p[k] if x["month"] in ws and x["r"] is not None]
            if len(sel) >= min_trades and (best is None or np.mean(sel) > best[0]):
                best = (np.mean(sel), k)
        return (best[1], False) if best else (default, True)

    oos, log = [], []
    for i in range(tune_m, len(usable)):
        k, fb = pick(usable[i - tune_m : i])
        log.append({"month": usable[i], "params": k, "fallback": fb})
        oos += [x for x in trades_by_p[k] if x["month"] == usable[i]]
    hold_months = set(months[len(months) - holdout_m :])
    hk, hfb = pick(usable[-tune_m:])
    hold = [x for x in trades_by_p[hk] if x["month"] in hold_months]
    return oos, log, hold, hk, hfb


# ---------------- baselines ----------------
def random_baseline(trades, rows, tsl, rng, setup=None, k=20, boot=500):
    """Random entries at random hourly times for the same symbol, same direction, same stop/target % and horizon."""
    setup = setup or config.DEFAULT_SETUP
    BAR = setup.bar_seconds
    pools = []
    for x in trades:
        ts = tsl[x["symbol"]]
        lo, hi = bisect.bisect_left(ts, trades_min_t(trades)), bisect.bisect_right(ts, trades_max_t(trades))
        ttl = setup.ttl_h[x["asset_class"]] * H
        cand = [
            i
            for i in range(lo, hi)
            if (BAR >= H or (ts[i] + BAR) % H == 0) and ts[i] + ttl < ts[-1] and not rows[x["symbol"]][i].get("frozen")
        ]
        if not cand:
            continue
        pool = []
        for i in rng.choice(cand, size=min(k, len(cand)), replace=False):
            t = ts[i] + BAR
            sl = _until_settled(rows[x["symbol"]], ts, t, t + ttl)
            p = rows[x["symbol"]][i]["close"]
            sgn = 1 if x["direction"] == "long" else -1
            r = paper.simulate(
                x["direction"],
                x["asset_class"],
                p,
                p * (1 - sgn * x["stop_pct"]),
                p * (1 + sgn * x["tgt_pct"]),
                t,
                t + ttl,
                sl,
                t + ttl,
            )
            if r and r.get("r_multiple") is not None:
                pool.append(r["r_multiple"])
        if pool:
            pools.append(pool)
    if not pools:
        return None
    means = [float(np.mean([p[rng.integers(len(p))] for p in pools])) for _ in range(boot)]
    model = float(np.mean([x["r"] for x in trades if x["r"] is not None]))
    return {
        "random_avg_R": round(float(np.mean(means)), 3),
        "random_p95": round(float(np.percentile(means, 95)), 3),
        "p_value": round(float(np.mean([m >= model for m in means])), 3),
    }


def trades_min_t(tr):
    return min(x["t"] for x in tr)


def trades_max_t(tr):
    return max(x["t"] for x in tr)


def buy_hold(bars, symbol, t0, t1, cls):
    if symbol not in bars:
        return None
    df = bars[symbol]
    df = df[(df.ts >= t0) & (df.ts <= t1)]
    if len(df) < 10:
        return None
    close = pd.Series(df["close"].values, index=pd.to_datetime(df["ts"].values, unit="s", utc=True))
    fee = config.COST_BPS[cls] / 1e4
    try:
        import vectorbt as vbt

        pf = vbt.Portfolio.from_holding(close, init_cash=10000, fees=fee, freq="15min")
        return {
            "symbol": symbol,
            "total_return_pct": round(float(pf.total_return()) * 100, 2),
            "max_dd_pct": round(float(pf.max_drawdown()) * 100, 2),
        }
    except Exception:
        eq = close / close.iloc[0]
        return {
            "symbol": symbol,
            "total_return_pct": round(float(eq.iloc[-1] - 1 - 2 * fee) * 100, 2),
            "max_dd_pct": round(float((eq / eq.cummax() - 1).min()) * 100, 2),
        }


# ---------------- orchestration ----------------
def evaluate_setup(bars, news, setup, tune_m=12, holdout_m=3, seed=7, modes=("news+price", "price-only")):
    table = decision_table(bars, news, setup)
    rows, tsl = bar_rows(bars)
    months = sorted({month_of(r[0]) for r in table})
    rng = np.random.default_rng(seed)
    out = {
        "setup": setup.name,
        "months": months,
        "tune_m": tune_m,
        "holdout_m": holdout_m,
        "modes": {},
        "symbols": sorted(bars),
    }
    for name, use_news in (("news+price", True), ("price-only", False)):
        if name not in modes:
            continue
        tb, unf = {}, 0
        for p in grid(use_news):
            tb[pkey(p)], u = run(table, rows, tsl, p, setup)
            unf = max(unf, u)
        oos, log, hold, hk, hfb = walk_forward(
            tb, months, tune_m, holdout_m, base_key=pkey(BASE_NEWS if use_news else BASE_PRICE)
        )
        res = {
            "log": log,
            "holdout_params": hk,
            "holdout_fallback": hfb,
            "fallback_months": [x["month"] for x in log if x["fallback"]],
            "unfilled": unf,
            "classes": {},
        }
        for cls in ("all", "stock", "crypto"):
            f = (lambda x: True) if cls == "all" else (lambda x, c=cls: x["asset_class"] == c)
            o = [x for x in oos if f(x)]
            h = [x for x in hold if f(x)]
            c = {"oos": metrics(o), "holdout": metrics(h), "calibration": calibration(o)}
            if o:
                c["random"] = random_baseline(o, rows, tsl, rng, setup)
            if o and cls != "all":
                c["buy_hold"] = buy_hold(
                    bars, "SPY" if cls == "stock" else "BTC-USD", trades_min_t(o), trades_max_t(o), cls
                )
            res["classes"][cls] = c
        out["modes"][name] = res
    return out


def evaluate_all(
    conn, tune_m=12, holdout_m=3, setups=(config.SETUP_1H, config.SETUP_15M), modes=("news+price", "price-only")
):
    """Primary result = first setup; later setups are comparison rows. isSynthetic is set by the caller."""
    res = {"setups": {}}
    for s in setups:
        bars, news = load_db(conn, s)
        if bars:
            res["setups"][s.name] = evaluate_setup(bars, news, s, tune_m, holdout_m, modes=modes)
    res["primary"] = setups[0].name
    return res


def evaluate_fixed(conn, setup=None, start_ts=None, classes=("stock",), seed=7):
    """Pre-registered news study (amended): ONE run, base params only (news weight 0.35, min score 20), no grid, no
    walk-forward,
    on the window where Alpaca news exists. Price-only on the same window is a reference row, not a test."""
    setup = setup or config.DEFAULT_SETUP
    bars, news = load_db(conn, setup)
    table = decision_table(bars, news, setup)
    rows, tsl = bar_rows(bars)
    table = [
        r
        for r in table
        if (start_ts is None or r[0] >= start_ts) and (not classes or config.asset_class(r[1]) in classes)
    ]
    rng = np.random.default_rng(seed)
    out = {"setup": setup.name, "symbols": sorted({r[1] for r in table}), "modes": {}}
    for name, params in (("news+price", BASE_NEWS), ("price-only", BASE_PRICE)):
        trades, unf = run(table, rows, tsl, params, setup)
        c = {"metrics": metrics(trades), "calibration": calibration(trades), "unfilled": unf}
        if trades:
            c["random"] = random_baseline(trades, rows, tsl, rng, setup)
        out["modes"][name] = c
    c = out["modes"]["news+price"]
    ok, out["verdict"] = verdict(c["metrics"], c.get("random"), "news+price, fixed params")
    out["passed"] = ok
    return out


def write_fixed_report(path, res, header=""):
    L = [
        "# M5 step 2: news+price on the Alpaca news window (pre-registered, amended)",
        "",
        header,
        "",
        (
            "One run, base params only (news weight 0.35, min score 20), no grid, no walk-forward. Price-only is a"
            f" reference row, not a test. Pass needs >= {MIN_TRADES} trades and p < {P_THRESHOLD}; fewer trades is"
            " INCONCLUSIVE."
        ),
        "",
        f"**Verdict: {res['verdict']}**",
        "",
        "| mode | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) | random avg R | p-value |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for mode, c in res["modes"].items():
        m = c["metrics"]
        rb = c.get("random") or {}
        L.append(
            f"| {mode} | "
            + " | ".join(
                str(m.get(k, "-")) for k in ("trades", "hit_rate", "avg_R", "avg_ret_pct", "profit_factor", "max_dd_R")
            )
            + f" | {rb.get('random_avg_R', '-')} | {rb.get('p_value', '-')} |"
        )
    L += ["", "## Calibration (news+price)", "", "| score bucket | trades | win rate | avg R |", "|---|---|---|---|"]
    L += [
        f"| {x['bucket']} | {x['trades']} | {x['win_rate']} | {x['avg_R']} |"
        for x in res["modes"]["news+price"]["calibration"]
    ]
    open(path, "w").write("\n".join(L) + "\n")


def evaluate_spike(conn, setup=None, seed=7, start_ts=None, classes=None):
    """Pre-registered news-spike experiment (reports/preregistration_m5.md). Single rule, no grid, no tuning, no
    holdout:
    every trade is evaluated once. Success = >= 200 trades AND avg R above the random-entry baseline with bootstrap p <
    0.05.
    """
    setup = setup or config.DEFAULT_SETUP
    bars, news = load_db(conn, setup)
    table = decision_table(bars, news, setup, spike=True)
    rows, tsl = bar_rows(bars)
    table = [
        r
        for r in table
        if (start_ts is None or r[0] >= start_ts) and (not classes or config.asset_class(r[1]) in classes)
    ]  # spike state is per symbol, so filtering rows is safe
    trades, unfilled = run_spike(table, rows, tsl, setup)
    rng = np.random.default_rng(seed)
    out = {"setup": setup.name, "symbols": sorted(bars), "unfilled": unfilled, "classes": {}, "by_year": {}}
    for cls in ("all", "stock", "crypto"):
        tr = trades if cls == "all" else [x for x in trades if x["asset_class"] == cls]
        c = {"metrics": metrics(tr)}
        if tr:
            c["random"] = random_baseline(tr, rows, tsl, rng, setup)
            if cls != "all":
                c["buy_hold"] = buy_hold(
                    bars, "SPY" if cls == "stock" else "BTC-USD", trades_min_t(tr), trades_max_t(tr), cls
                )
        out["classes"][cls] = c
    for y in sorted({x["month"][:4] for x in trades}):
        out["by_year"][y] = metrics([x for x in trades if x["month"][:4] == y])
    a = out["classes"]["all"]
    ok, out["verdict"] = verdict(a["metrics"], a.get("random"), "news-spike")
    out["passed"] = ok
    return out


def write_spike_report(path, res, header=""):
    L = [
        "# M5 news-spike experiment (pre-registered)",
        "",
        header,
        "",
        (
            "Rule and success criteria: see `preregistration_m5.md` (written before any run). No parameter search, no"
            " holdout (the holdout is forward paper trading). Costs and fills as in the main model."
        ),
        "",
        f"**Verdict: {res['verdict']}**",
        "",
        "| class | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) | random avg R | p-value |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for cls, c in res["classes"].items():
        m = c["metrics"]
        rb = c.get("random") or {}
        L.append(
            f"| {cls} | "
            + " | ".join(
                str(m.get(k, "-")) for k in ("trades", "hit_rate", "avg_R", "avg_ret_pct", "profit_factor", "max_dd_R")
            )
            + f" | {rb.get('random_avg_R', '-')} | {rb.get('p_value', '-')} |"
        )
    L += [
        "",
        "Buy-and-hold over the trade period: "
        + "; ".join(f"{k}: {v.get('buy_hold')}" for k, v in res["classes"].items() if v.get("buy_hold")),
        "",
        "## By year (stability check, not for selection)",
        "",
        "| year | trades | hit rate | avg R |",
        "|---|---|---|---|",
    ]
    L += [
        f"| {y} | {m.get('trades', 0)} | {m.get('hit_rate', '-')} | {m.get('avg_R', '-')} |"
        for y, m in res["by_year"].items()
    ]
    L += [
        "",
        (
            f"Unfilled/unresolved signals skipped: {res['unfilled']}. Caveats: survivorship bias, provider news"
            " timestamps, no news latency modelled."
        ),
    ]
    open(path, "w").write("\n".join(L) + "\n")


def save_run(conn, res, is_synthetic, label=None, exploratory=False):
    """Persist the primary result for /api/analytics. is_synthetic is ALWAYS stored; synthetic runs are never
    performance.
    label: shown in Analytics. exploratory=True marks a run whose data was seen before the test (not evidence)."""
    import uuid, calendar
    from . import diagnostics

    prim = res["setups"][res["primary"]]
    pm = "news+price" if "news+price" in prim["modes"] else "price-only"
    m = prim["modes"][pm]
    cal = [
        {"bucket": b["bucket"], "n": b["trades"], "winRate": b["win_rate"]} for b in m["classes"]["all"]["calibration"]
    ]
    base = {
        c: {"random": m["classes"][c].get("random"), "buyHold": m["classes"][c].get("buy_hold")}
        for c in ("stock", "crypto")
    }
    months = prim["months"]
    payload = {
        "isSynthetic": bool(is_synthetic),
        "setup": prim["setup"],
        "mode": pm,
        "label": label or f"{pm} walk-forward",
        "exploratory": bool(exploratory),
        "dataWarnings": [] if is_synthetic else diagnostics.coverage_warnings(conn),
        "metrics": {
            "walkForward": m["classes"]["all"]["oos"],
            "holdout": m["classes"]["all"]["holdout"],
            **(
                {"priceOnly": prim["modes"]["price-only"]["classes"]["all"]["oos"]}
                if "price-only" in prim["modes"] and pm != "price-only"
                else {}
            ),
        },
        "calibration": cal,
        "baselines": base,
    }
    y, mo = map(int, months[0].split("-"))
    y2, mo2 = map(int, months[-1].split("-"))
    ps = calendar.timegm((y, mo, 1, 0, 0, 0))
    pe = calendar.timegm((y2, mo2, calendar.monthrange(y2, mo2)[1], 23, 59, 59))
    return _insert_run(conn, payload, ps, pe, is_synthetic, exploratory)


def _insert_run(conn, payload, ps, pe, is_synthetic, exploratory):
    import uuid

    rid = uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT INTO backtest_runs VALUES(?,?,?,?,?,?,?)",
        (
            rid,
            config.DEFAULT_SETUP.model_version,
            json.dumps({"isSynthetic": bool(is_synthetic), "exploratory": bool(exploratory)}),
            ps,
            pe,
            json.dumps(payload, default=str),
            int(time.time()),
        ),
    )
    conn.commit()
    return rid


def save_fixed_run(
    conn,
    res,
    is_synthetic,
    label="news+price (exploratory: seen before test, not evidence)",
    exploratory=True,
    start_ts=None,
):
    """Persist an evaluate_fixed result (fixed params, single window). Exploratory by default: its window has already
    been looked at."""
    c = res["modes"]["news+price"]
    payload = {
        "isSynthetic": bool(is_synthetic),
        "setup": res["setup"],
        "mode": "news+price (fixed params)",
        "label": label,
        "exploratory": bool(exploratory),
        "dataWarnings": [],
        "metrics": {"fixedParams": c["metrics"], "priceOnly": res["modes"]["price-only"]["metrics"]},
        "verdict": res["verdict"],
        "calibration": [{"bucket": b["bucket"], "n": b["trades"], "winRate": b["win_rate"]} for b in c["calibration"]],
        "baselines": {"all": {"random": c.get("random")}},
    }
    now = int(time.time())
    return _insert_run(conn, payload, start_ts or now, now, is_synthetic, exploratory)


def save_spike_run(conn, res, is_synthetic, start_ts=None):
    """Persist the (run-once) pre-registered spike study so Analytics can show its verdict. Not exploratory: the rule
    was never seen."""
    m = res["classes"]["all"]
    payload = {
        "isSynthetic": bool(is_synthetic),
        "setup": res["setup"],
        "mode": "news-spike",
        "label": "news-spike (pre-registered, run once)",
        "exploratory": False,
        "dataWarnings": [],
        "metrics": {"spike": m["metrics"], "byYear": res["by_year"]},
        "verdict": res["verdict"],
        "calibration": [],
        "baselines": {c: {"random": v.get("random"), "buyHold": v.get("buy_hold")} for c, v in res["classes"].items()},
    }
    now = int(time.time())
    return _insert_run(conn, payload, start_ts or now, now, is_synthetic, False)


def write_report(path, res, header_note=""):
    prim = res["setups"][res["primary"]]
    L = [
        "# M4 backtest report",
        "",
        header_note,
        "",
        (
            f"Primary setup: **{prim['setup']}**. Symbols: {', '.join(prim['symbols'])}. Months: {prim['months'][0]} to"
            f" {prim['months'][-1]}. Walk-forward: tune {prim['tune_m']}m / test 1m; holdout last {prim['holdout_m']}m"
            " evaluated once. All results net of costs (5 bps/side stocks, 15 bps/side crypto, +5 bps stop slippage)."
            " Ideas with round-trip cost above 0.15R are skipped (1h setup). Fill at next bar open, gaps exit at open,"
            " stop wins ties."
        ),
        "",
    ]
    if "news+price" in prim["modes"]:
        a_ = prim["modes"]["news+price"]["classes"]["all"]
        L += [
            (
                f"**Pre-registered verdict, walk-forward news+price (OOS, p < {P_THRESHOLD}):"
                f" {verdict(a_['oos'], a_.get('random'), 'news+price')[1]}**"
            ),
            "",
        ]
    L += ["Price-only is a reference row, not a test.", ""]
    for cls in ("all", "stock", "crypto"):
        L += [
            f"## {cls} (primary setup)",
            "",
            "| mode | sample | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for mode, r in prim["modes"].items():
            for smp in ("oos", "holdout"):
                m = r["classes"][cls][smp]
                L.append(
                    f"| {mode} | {'walk-forward OOS' if smp == 'oos' else 'holdout'} | "
                    + " | ".join(
                        str(m.get(k, "-"))
                        for k in ("trades", "hit_rate", "avg_R", "avg_ret_pct", "profit_factor", "max_dd_R")
                    )
                    + " |"
                )
        L.append("")
        if cls != "all":
            for mode, r in prim["modes"].items():
                c = r["classes"][cls]
                L.append(
                    f"- **{mode} baselines (OOS)**: random entries {c.get('random')}; buy-and-hold {c.get('buy_hold')}"
                )
            L.append("")
    for mode, r in prim["modes"].items():
        L.append(
            f"- **{mode}**: {len(r['fallback_months'])} of {len(r['log'])} test months had no parameter set with 30"
            f" tune trades and used the base params; holdout fallback: {r['holdout_fallback']}."
        )
    L.append("")
    pm = "news+price" if "news+price" in prim["modes"] else "price-only"
    L += [
        f"## Calibration ({pm}, walk-forward OOS, all classes)",
        "",
        "| score bucket | trades | win rate | avg R |",
        "|---|---|---|---|",
    ]
    for b in prim["modes"][pm]["classes"]["all"]["calibration"]:
        L.append(f"| {b['bucket']} | {b['trades']} | {b['win_rate']} | {b['avg_R']} |")
    L += (
        ["", "## Ablation (primary setup, OOS, all classes)", ""]
        + [f"- {m}: {prim['modes'][m]['classes']['all']['oos']}" for m in prim["modes"]]
        + [""]
    )
    L += [
        "## Setup comparison (OOS, all classes)",
        "",
        "| setup | mode | trades | hit rate | avg R | profit factor |",
        "|---|---|---|---|---|---|",
    ]
    for name, r in res["setups"].items():
        for mode, mr in r["modes"].items():
            m = mr["classes"]["all"]["oos"]
            L.append(
                f"| {name} | {mode} | "
                + " | ".join(str(m.get(k, "-")) for k in ("trades", "hit_rate", "avg_R", "profit_factor"))
                + " |"
            )
    L += [
        "",
        "## Caveats",
        "- Trades under 200 per slice are not conclusive (SPEC §3).",
        "- Universe chosen today: survivorship bias.",
        "- News `published_at` is provider timestamp; real-world latency is not modelled.",
        "- Dedupe/overlap is applied per parameter set over the full history, then sliced by month.",
        "- Max drawdown is in cumulative R (1R = stop distance), not account equity.",
        "- Buy-and-hold is a different exposure profile; compare avg R and hit rate to the random baseline first.",
    ]
    with open(path, "w") as fh:
        fh.write("\n".join(L) + "\n")


# ---------------- synthetic data (harness tests / dry run) ----------------
def synthetic(
    seed=0, months=9, informative=True, stocks=("SPY", "AAPL"), crypto=("BTC-USD", "ETH-USD"), event_drift=0.002
):
    rng = np.random.default_rng(seed)
    conn = db.connect(":memory:")
    start = pd.Timestamp("2024-01-01", tz="UTC")
    end = start + pd.Timedelta(days=30 * months)
    for sym in list(stocks) + list(crypto):
        stock = config.asset_class(sym) == "stock"
        if stock:
            days = pd.bdate_range(start, end, tz="UTC")
            idx = pd.DatetimeIndex(
                [d + pd.Timedelta(hours=14, minutes=30) + pd.Timedelta(minutes=15 * k) for d in days for k in range(26)]
            )
        else:
            idx = pd.date_range(start, end, freq="15min")
        ts = np.asarray((idx - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(seconds=1), dtype=np.int64)
        n = len(ts)
        vol = 0.0008 if stock else 0.0015
        ret = rng.normal(0, vol, n)
        if stock:
            ret[::26] += rng.normal(0, 0.003, len(ret[::26]))  # overnight gaps
        ev = rng.choice(np.arange(10, n - 12), size=n // 40, replace=False)
        nrows = []
        for k, e in enumerate(sorted(ev)):
            s = rng.choice([-1, 1]) * rng.uniform(0.4, 1.0)
            if informative:
                ret[e + 1 : e + 9] += s * event_drift
                sent = float(np.clip(s * 0.9 + rng.normal(0, 0.1), -1, 1))
            else:
                sent = float(rng.uniform(-1, 1))
            r = ingest.make_news("synth", k, f"{sym} event {k}", "", f"http://s/{sym}/{k}", int(ts[e]) + 60, [sym])
            r["sentiment"] = sent
            nrows.append(r)
        ingest._store_news(conn, nrows)
        close = 100 * np.exp(np.cumsum(ret))
        open_ = np.concatenate([[100.0], close[:-1]])
        wick = np.abs(rng.normal(0, vol * 0.5, n)) * close
        hi = np.maximum(open_, close) + wick
        lo = np.minimum(open_, close) - wick
        vol_ = rng.lognormal(5, 0.4, n)
        conn.executemany(
            "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (
                    sym,
                    "15m",
                    int(ts[i]),
                    float(open_[i]),
                    float(hi[i]),
                    float(lo[i]),
                    float(close[i]),
                    float(vol_[i]),
                    "synthetic",
                )
                for i in range(n)
            ],
        )
        # aggregate to 1h bars (stocks align to :30 like the exchange session)
        df = pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close, "volume": vol_}, index=idx)
        h1 = (
            df.resample("1h", offset="30min" if stock else "0min")
            .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
            .dropna()
        )
        hts = ((h1.index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(seconds=1)).astype("int64")
        conn.executemany(
            "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (
                    sym,
                    "1h",
                    int(t),
                    float(r.open),
                    float(r.high),
                    float(r.low),
                    float(r.close),
                    float(r.volume),
                    "synthetic",
                )
                for t, r in zip(hts, h1.itertuples())
            ],
        )
    conn.commit()
    return conn


def fetch_crypto_history(conn, ex, sym, setup, since_ms, end_ms, page=300):
    """Page ccxt OHLCV from since to end. An EMPTY page does not mean the end: the symbol may simply not exist yet at
    that date
    (e.g. SOL before listing), so skip one page window and continue until end_ms. Returns rows stored."""
    bar_ms = setup.bar_seconds * 1000
    stored = 0
    while since_ms < end_ms:
        rows = ex.fetch_ohlcv(sym.replace("-", "/"), setup.ccxt_tf, since=since_ms, limit=page)
        if not rows:
            since_ms += page * bar_ms
            continue
        conn.executemany(
            "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            [(sym, setup.timeframe, r[0] // 1000, r[1], r[2], r[3], r[4], r[5], "coinbase") for r in rows],
        )
        stored += len(rows)
        nxt = rows[-1][0] + bar_ms
        since_ms = nxt if nxt > since_ms else since_ms + page * bar_ms
    conn.commit()
    return stored


def fetch_news_history(conn, client, symbols, t0, t1, chunk_days=90):
    """Alpaca news history, per symbol and per chunk. NOTE: alpaca-py's `limit` is the TOTAL item cap across pages, so
    we
    pass limit=None and let the client follow next_page_token (limit=50 silently truncated history to 50 items).
    Crypto is requested as 'BTC/USD', falling back to 'BTCUSD' if that returns nothing. Symbols are normalised on
    storage.
    """
    from alpaca.data.requests import NewsRequest
    from datetime import timedelta

    total, errors = {}, {}
    for sym in symbols:
        got = 0
        for fmt in config.query_symbols(sym):  # query EVERY alias; store the canonical symbol
            cur = t0
            while cur < t1:
                nxt = min(cur + timedelta(days=chunk_days), t1)
                try:
                    res = client.get_news(NewsRequest(symbols=fmt, start=cur, end=nxt, sort="asc", limit=None))
                except Exception as e:  # a failed or partial page is a FAILURE, never silently a success
                    errors.setdefault(sym, []).append(f"{fmt} {cur.date()}..{nxt.date()}: {e}")
                    db.err(conn, "alpaca-news-history", e)
                    cur = nxt
                    continue
                items = [
                    ingest.make_news(
                        "alpaca-benzinga",
                        n.id,
                        n.headline,
                        n.summary,
                        n.url,
                        n.created_at.timestamp(),
                        [config.normalize_symbol(s) for s in (n.symbols or [])],
                    )
                    for n in res.data.get("news", [])
                    if n.created_at
                ]
                ingest._store_news(conn, [i for i in items if i])
                conn.commit()
                got += len(items)
                cur = nxt
        total[sym] = got
    return {s: {"items": n, "errors": errors.get(s, [])} for s, n in total.items()}


# ---------------- real history loader (needs network + keys; untested in sandbox) ----------------
def fetch_stock_bars(conn, client, symbols, st, t0, t1):
    """Alpaca IEX bars into `candles` (market data only). Shared by fetch_history and the live/backtest parity check.
    Bar timestamps are bar STARTS."""
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    from alpaca.data.enums import DataFeed

    tf = (
        TimeFrame(st.alpaca_minutes // 60, TimeFrameUnit.Hour)
        if st.alpaca_minutes >= 60
        else TimeFrame(st.alpaca_minutes, TimeFrameUnit.Minute)
    )
    data = client.get_stock_bars(
        StockBarsRequest(symbol_or_symbols=list(symbols), timeframe=tf, start=t0, end=t1, feed=DataFeed.IEX)
    ).data
    conn.executemany(
        "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
        [
            (s, st.timeframe, int(b.timestamp.timestamp()), b.open, b.high, b.low, b.close, b.volume, "alpaca-iex")
            for s, bs in data.items()
            for b in bs
        ],
    )
    conn.commit()


def fetch_history(conn, start, end, setups=(config.SETUP_1H, config.SETUP_15M)):
    """Alpaca IEX bars + news for stocks (Finnhub company-news fallback), ccxt coinbaseexchange paged OHLCV for crypto.
    Market data only. Crypto news history needs Alpaca news (Finnhub free has no crypto history)."""
    import ccxt
    from datetime import datetime, timezone

    t0 = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    t1 = datetime.fromisoformat(end).replace(tzinfo=timezone.utc)
    news_done = False
    if config.ALPACA_KEY_ID and config.STOCKS:
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.historical.news import NewsClient
        from alpaca.data.requests import StockBarsRequest, NewsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
        from alpaca.data.enums import DataFeed

        c = StockHistoricalDataClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY)
        for st in setups:
            fetch_stock_bars(conn, c, config.STOCKS, st, t0, t1)
        try:
            log = fetch_news_history(
                conn, NewsClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY), config.STOCKS + config.CRYPTO, t0, t1
            )
            for s, v in log.items():
                print(f"news {s}: {v['items']} items, {len(v['errors'])} failed chunk(s)")
            news_done = all(not v["errors"] for v in log.values())
        except Exception as e:
            print("alpaca news unavailable, falling back to Finnhub:", e)
    # No older/other news source on purpose: news is judged on the same source it trades on live (Alpaca/Benzinga).
    ex = ccxt.coinbaseexchange({"enableRateLimit": True})
    conn.execute("INSERT OR REPLACE INTO meta VALUES('fetch_start', ?)", (str(int(t0.timestamp())),))
    for st in setups:
        for sym in config.CRYPTO:
            fetch_crypto_history(conn, ex, sym, st, int(t0.timestamp() * 1000), int(t1.timestamp() * 1000))
    conn.commit()
    from . import diagnostics

    warns = diagnostics.coverage_warnings(conn)
    for w in warns:
        print("WARNING news coverage:", w)
    return warns


def invalidate_runs(conn, reason):
    """Mark every saved run invalid (e.g. 'invalid: news truncated'); /api/analytics ignores invalid runs."""
    n = 0
    for r in conn.execute("SELECT run_id, params FROM backtest_runs").fetchall():
        p = json.loads(r["params"] or "{}")
        if "invalid" not in p:
            p["invalid"] = reason
            conn.execute("UPDATE backtest_runs SET params=? WHERE run_id=?", (json.dumps(p), r["run_id"]))
            n += 1
    conn.commit()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--informative", action="store_true")
    ap.add_argument("--fetch", nargs=2, metavar=("START", "END"))
    ap.add_argument("--db", default="backtest.db")
    ap.add_argument("--out", default="reports/m4.md")
    ap.add_argument("--save", action="store_true", help="store the run in the app DB for /api/analytics")
    ap.add_argument(
        "--spike",
        action="store_true",
        help="run the pre-registered news-spike experiment instead of the main walk-forward",
    )
    ap.add_argument("--retag", action="store_true", help="normalise crypto news symbols in the DB before running")
    ap.add_argument(
        "--price-ref",
        action="store_true",
        help="price-only walk-forward reference (2020+), tests the sizing; not a news test",
    )
    ap.add_argument(
        "--news-fixed",
        action="store_true",
        help="pre-registered news+price run: base params only, on the --news-from window",
    )
    ap.add_argument("--label", default=None, help="label shown in Analytics for a saved run")
    ap.add_argument(
        "--exploratory",
        action="store_true",
        help="mark the saved run exploratory (data seen before the test; not evidence)",
    )
    ap.add_argument(
        "--news-from", default=None, help="start of the news window, e.g. 2026-04-29 (Alpaca news availability)"
    )
    ap.add_argument(
        "--classes",
        default="stock",
        help="comma list for --news-fixed/--spike (default stock; crypto news is forward-tracked only)",
    )
    a = ap.parse_args()
    start_ts, classes = None, ()
    if a.synthetic:
        conn = synthetic(informative=a.informative, months=19)
        note = (
            f"**SYNTHETIC DATA ({'informative' if a.informative else 'uninformative'} news). isSynthetic=true. Harness"
            " check only, not evidence about real markets.**"
        )
    else:
        conn = db.connect(a.db)
        if a.fetch:
            fetch_history(conn, *a.fetch)
        if a.retag:
            print("retagged rows:", db.retag_news_symbols(conn))
        from . import diagnostics

        classes = tuple(x for x in a.classes.split(",") if x)
        start_ts = (
            int(datetime.fromisoformat(a.news_from).replace(tzinfo=timezone.utc).timestamp()) if a.news_from else None
        )
        news_run = a.spike or a.news_fixed
        warns = (
            diagnostics.coverage_warnings(conn, since=start_ts, classes=classes)
            if news_run
            else ([] if a.price_ref else diagnostics.coverage_warnings(conn))
        )
        note = (
            (
                "**WARNING: news coverage gaps. Results that use news are not valid.**\n"
                + "\n".join(f"- {w}" for w in warns)
                + "\n\n"
                if warns
                else ""
            )
            + "Data used:\n\n"
            + diagnostics.header_md(conn)
        )
    if a.news_fixed:
        res = evaluate_fixed(conn, start_ts=start_ts, classes=classes)
        write_fixed_report(a.out, res, note)
        with open(a.out.replace(".md", ".json"), "w") as fh:
            json.dump(res, fh, default=str)
        if a.save:
            save_fixed_run(
                db.connect(),
                res,
                False,
                label=a.label or "news+price (exploratory: seen before test, not evidence)",
                exploratory=True,
                start_ts=start_ts,
            )
        print("wrote", a.out, "|", res["verdict"])
        return
    if a.price_ref:
        res = evaluate_all(conn, setups=(config.SETUP_1H,), modes=("price-only",))
        res["isSynthetic"] = False
        write_report(
            a.out, res, note + "\n\n**Price-only reference run: tests the v1.3 sizing, says nothing about news.**"
        )
        if a.save:
            save_run(
                db.connect(),
                res,
                False,
                label=a.label or "price-only reference (v1.3 sizing)",
                exploratory=a.exploratory,
            )
        with open(a.out.replace(".md", ".json"), "w") as fh:
            json.dump(res, fh, default=str)
        print("wrote", a.out)
        return
    if a.spike:
        res = evaluate_spike(
            conn, start_ts=start_ts if not a.synthetic else None, classes=classes if not a.synthetic else None
        )
        write_spike_report(a.out, res, note)
        with open(a.out.replace(".md", ".json"), "w") as fh:
            json.dump(res, fh, default=str)
        if a.save:
            save_spike_run(db.connect(), res, a.synthetic, start_ts)
        print("wrote", a.out, "|", res["verdict"])
        return
    res = evaluate_all(conn)
    res["isSynthetic"] = bool(a.synthetic)
    with open(a.out.replace(".md", ".json"), "w") as fh:
        json.dump(res, fh, default=str)
    write_report(a.out, res, note)
    if a.save:
        save_run(db.connect(), res, a.synthetic, label=a.label, exploratory=a.exploratory)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
