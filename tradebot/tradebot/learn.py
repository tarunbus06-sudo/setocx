"""Champion vs challenger learning loop (pre-registration: trade-bot/CHAMPION_CHALLENGER.md). PAPER ONLY: no orders,
ever.

Every Sunday 00:00 UTC (the cutoff C) a challenger is re-learned from data BEFORE C, runs in shadow paper for the week,
and is
promoted only if all four pre-registered rules (a-d) hold. The search space below is FIXED; do not widen it during weeks
1-3.

Amendment 1 (news history starts 29 Apr 2026): the walk-forward uses an EXPANDING tune window that starts at the first
headline
(min 3 months of tune data) and tests one month at a time; a 12-month tune window would never have any out-of-sample
news data.
  * Rule (a)/(b) evidence counts ONLY months where a grid point was actually picked (>= 100 trades in the tune window);
  fallback months are excluded.
  * The challenger's params at C = the grid point with the best average R on ALL data from news start to C (min 100
  trades).
    The expanding walk-forward gives the honest OOS record of that procedure; rules (a) and (b) use it. A tune window
    where no grid
    point reaches 100 trades falls back to the champion's params (flagged), so early OOS months are the champion's own
    trades.
  * The challenger evaluated at cutoff C is the one retrained AT C. Rule (c) uses its cumulative forward shadow record
  from earlier
    weeks (same params key), so a challenger needs params that persist for weeks before it can be promoted. This is the
    guard.
"""

import dataclasses, hashlib, json, os, threading, time
from datetime import datetime, timedelta, timezone
import numpy as np
import pandas as pd
from . import backtest as bt, config, db, dq, paper, ranker

NEWS_W = [0.2, 0.35, 0.5]
MIN_SCORES = [20.0, 35.0, 50.0]
STOPS = [1.0, 1.25]
WINDOW_MONTHS, MIN_TUNE_MONTHS, MIN_TUNE_TRADES = (
    24,
    3,
    100,
)  # cap on history used, min expanding tune window, min trades to pick a grid point
RULES = {
    "min_oos_trades": 200,
    "min_diff_r": 0.05,
    "max_p": 0.05,
    "max_p_a": 0.025,
    "min_shadow_trades": 30,
}  # Amendment 2: rule (a) p < 0.025 (Bonferroni, two challengers)
FAMILY = [
    config.CHAMPION_BASE_VERSION + "%",
    "rules-v1.4-ml%",
]  # every champion version counts toward the system record
WEEK = 7 * 86400
ROLLBACK_SHADOW_DAYS = 14
SNAPSHOTS_KEPT = 8
STOP_P = 0.025  # stop rule threshold (Bonferroni, as in the spike study)


# ---------------- params, versions ----------------
def grid():
    return [{"news_w": nw, "min_score": ms, "stop_mult": st} for nw in NEWS_W for ms in MIN_SCORES for st in STOPS]


def pkey(p):
    return f"nw={p['news_w']:g},min={p['min_score']:g},stop={p['stop_mult']:g}"


def shadow_version(p):
    return f"{config.CHAMPION_BASE_VERSION}-ch-nw{p['news_w']:g}-m{p['min_score']:g}-s{p['stop_mult']:g}"


def setup_for(params, version=None):
    return dataclasses.replace(
        config.SETUP_1H, stop_mult=params["stop_mult"], model_version=version or config.SETUP_1H.model_version
    )


# ---------------- meta helpers ----------------
def _meta_get(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def _meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )


def champion_history(conn):
    return _meta_get(conn, "champion_history") or [
        {"version": config.SETUP_1H.model_version, "params": dict(config.CHAMPION_V13), "from_ts": 0}
    ]


def champion_at(conn, ts):
    cur = champion_history(conn)[0]
    for h in champion_history(conn):
        if h["from_ts"] <= ts:
            cur = h
    return cur


def get_challenger(conn):
    return _meta_get(conn, "challenger")


def active_shadows(conn, now):
    """Params sets to paper-track in shadow right now: the challenger + rolled-back (former) champions for 2 weeks.
    Never the live champion."""
    champ_key = pkey(champion_at(conn, now)["params"])
    out, seen = [], {champ_key}
    ch = get_challenger(conn)
    cands = ([{"params": ch["params"], "role": "challenger"}] if ch else []) + [
        {"params": s["params"], "role": "rollback"} for s in (_meta_get(conn, "shadows") or []) if s["until"] > now
    ]
    for c in cands:
        if pkey(c["params"]) not in seen:
            seen.add(pkey(c["params"]))
            out.append(c)
    return out


# ---------------- schedule ----------------
def last_sunday(now):
    dt = datetime.fromtimestamp(now, timezone.utc)
    d = (dt - timedelta(days=(dt.weekday() + 1) % 7)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(d.timestamp())


def due_cutoffs(conn, now):
    """Cutoffs still to run, oldest first. First ever run = the latest Sunday; afterwards every missed Sunday (catch-up
    if the PC was off)."""
    latest = last_sunday(now)
    last = conn.execute("SELECT MAX(cutoff) m FROM challenger_runs WHERE kind='param'").fetchone()["m"]
    if last is None:
        return [latest]
    return [c for c in range(last + WEEK, latest + 1, WEEK)]


# ---------------- retrain (data strictly before the cutoff) ----------------
def history_paths(conn):
    """Extra DBs holding backtest history (the live DB only has recent data). TRADEBOT_HISTORY_DB (os.pathsep-separated)
    or, by default,
    backtest.db next to the live DB. The live DB itself is never listed twice."""
    live = next((r["file"] for r in conn.execute("PRAGMA database_list") if r["name"] == "main"), "")
    env = os.getenv("TRADEBOT_HISTORY_DB")
    paths = (
        [x for x in env.split(os.pathsep) if x]
        if env
        else ([os.path.join(os.path.dirname(os.path.abspath(live)), "backtest.db")] if live else [])
    )
    return [x for x in paths if os.path.exists(x) and not (live and os.path.realpath(x) == os.path.realpath(live))]


def merge_history(bars, news, paths, setup):
    """Add candles and news from history DBs, deduped by key: candles by (symbol, ts), news by id. The live DB wins a
    conflict."""
    import pathlib, sqlite3

    for path in paths:
        h = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        h.row_factory = sqlite3.Row
        try:
            hb, hn = bt.load_db(h, setup)
        finally:
            h.close()
        for sym, df in hb.items():
            bars[sym] = (
                df
                if sym not in bars
                else pd.concat([bars[sym], df])
                .drop_duplicates("ts", keep="first")
                .sort_values("ts")
                .reset_index(drop=True)
            )
            byid = {x[2]: x for x in news.get(sym, []) + hn.get(sym, [])}
            news[sym] = sorted(byid.values(), key=lambda x: x[0])
    return bars, news


def load_before(conn, cutoff, window_days, setup=None, history=None):
    """Bars whose candle COMPLETED by the cutoff, news published before it. Nothing at or after C is ever returned.
    History DBs (backtest.db) are merged in first, so retraining sees years of data, not only the live DB's recent
    weeks.
    """
    setup = setup or config.SETUP_1H
    bars, news = bt.load_db(conn, setup)
    bars, news = merge_history(bars, news, history_paths(conn) if history is None else history, setup)
    lo = cutoff - (window_days + 90) * 86400  # +90d warm-up for the daily ATR / SMA features
    out = {}
    for s, df in bars.items():
        d = df[(df["ts"] + setup.bar_seconds <= cutoff) & (df["ts"] >= lo)]
        if len(d) > 60:
            out[s] = d.reset_index(drop=True)
    return out, {s: [x for x in news.get(s, []) if x[0] < cutoff] for s in out}


def data_fingerprint(bars, news):
    h = hashlib.sha256()
    asof = {"candles": {}, "news": None}
    for s in sorted(bars):
        d = bars[s]
        h.update(s.encode())
        h.update(
            pd.util.hash_pandas_object(
                d[["ts", "open", "high", "low", "close", "volume"]], index=False
            ).values.tobytes()
        )
        asof["candles"][s] = int(d["ts"].iloc[-1])
        for x in news.get(s, []):
            h.update(f"{x[2]}:{x[1]:.6f}".encode())
    last_news = [x[0] for v in news.values() for x in v]
    asof["news"] = int(max(last_news)) if last_news else None
    return h.hexdigest(), asof


def paired_bootstrap(a, b, seed, boot=2000):
    """Paired by UTC day of the signal: resample days with replacement, compare avg R. Returns (avgR(a) - avgR(b), p)
    with
    p = share of resamples where the difference is <= 0 (one-sided: is `a` really better?)."""
    days = sorted({x["t"] // 86400 for x in a} | {x["t"] // 86400 for x in b})
    if not a or not b or not days:
        return None, None
    pos = {d: i for i, d in enumerate(days)}
    sa, na, sb, nb = (np.zeros(len(days)) for _ in range(4))
    for x in a:
        sa[pos[x["t"] // 86400]] += x["r"]
        na[pos[x["t"] // 86400]] += 1
    for x in b:
        sb[pos[x["t"] // 86400]] += x["r"]
        nb[pos[x["t"] // 86400]] += 1
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(days), size=(boot, len(days)))
    NA, NB = na[idx].sum(1), nb[idx].sum(1)
    ok = (NA > 0) & (NB > 0)
    if ok.sum() < boot / 2:
        return round(sa.sum() / na.sum() - sb.sum() / nb.sum(), 4), 1.0
    d = sa[idx].sum(1)[ok] / NA[ok] - sb[idx].sum(1)[ok] / NB[ok]
    return round(float(sa.sum() / na.sum() - sb.sum() / nb.sum()), 4), round(float((d <= 0).mean()), 4)


def expanding_walk_forward(tb, months, min_tune_months, min_trades, base_key):
    """Amendment 1. Tune on months[:i] (expanding from news start), test month i, roll. Returns (oos trades, log, params
    key for C, fallback).
    A tune window where no grid point has >= min_trades falls back to base_key (the champion)."""
    keys = list(tb)
    default = base_key if base_key in tb else keys[len(keys) // 2]

    def pick(window):
        ws, best = set(window), None
        for k in keys:
            sel = [x["r"] for x in tb[k] if x["month"] in ws and x["r"] is not None]
            if len(sel) >= min_trades and (best is None or np.mean(sel) > best[0]):
                best = (np.mean(sel), k)
        return (best[1], False) if best else (default, True)

    oos, log = [], []
    for i in range(min_tune_months, len(months)):
        k, fb = pick(months[:i])
        log.append({"month": months[i], "params": k, "fallback": fb, "tuneMonths": i})
        oos += [x for x in tb[k] if x["month"] == months[i]]
    hk, hfb = pick(months)
    return oos, log, hk, hfb


def retrain(
    conn,
    cutoff,
    champion=None,
    window_months=WINDOW_MONTHS,
    min_tune_months=MIN_TUNE_MONTHS,
    min_trades=MIN_TUNE_TRADES,
    seed=None,
    history=None,
):
    """Re-learn the challenger on data < cutoff. Returns a result dict (status 'ok' | 'insufficient_data'); never reads anything >= cutoff."""
    champion = champion or champion_at(conn, cutoff)
    cparams = champion["params"]
    ckey = pkey(cparams)
    if (
        champion.get("kind") == "ml"
    ):  # the param grid is defined on the news+price stream; it is paused while the ML filter is champion
        return {
            "status": "paused",
            "cutoff": cutoff,
            "params": None,
            "data_hash": None,
            "data_asof": {},
            "oos": {"challenger": {"trades": 0}, "champion": {"trades": 0}},
        }
    window_days = int(window_months * 30.4375)
    hist = history_paths(conn) if history is None else history
    bars, news = load_before(conn, cutoff, window_days, history=hist)
    dh, asof = data_fingerprint(bars, news)
    asof["history"] = [os.path.basename(x) for x in hist]
    res = {
        "status": "insufficient_data",
        "cutoff": cutoff,
        "data_hash": dh,
        "data_asof": asof,
        "champion": {"version": champion["version"], "params": cparams},
        "window_months": window_months,
        "min_tune_months": min_tune_months,
        "min_tune_trades": min_trades,
        "grid_size": 0,
        "params": None,
        "oos": {"challenger": {"trades": 0}, "champion": {"trades": 0}},
    }
    first_news = asof["news"] and min((x[0] for v in news.values() for x in v), default=None)
    if not bars or first_news is None:
        return res
    lo = max(cutoff - window_days * 86400, first_news)  # expanding window starts at the first headline
    table = [r for r in bt.decision_table(bars, news, config.SETUP_1H) if lo <= r[0] < cutoff]
    months = sorted({bt.month_of(r[0]) for r in table})
    res["newsStart"] = int(first_news)
    if len(months) <= min_tune_months:
        res["months"] = months
        return res
    rows, tsl = bt.bar_rows(bars)
    combos = grid()
    if ckey not in {pkey(p) for p in combos}:
        combos.append(dict(cparams))  # the live champion is always measured on the same data
    tb = {}
    for p in combos:
        tb[pkey(p)], _ = bt.run(
            table, rows, tsl, {"use_news": True, "news_w": p["news_w"], "min_score": p["min_score"]}, setup_for(p)
        )
    oos, log, hk, hfb = expanding_walk_forward(tb, months, min_tune_months, min_trades, ckey)
    # Only months where the challenger's params were actually LEARNED count as evidence. Fallback months are the
    # champion's own trades:
    # they say nothing about the challenger, so they are excluded from the OOS record, the champion comparison, the
    # bootstrap and the random baseline.
    fb_months = {x["month"] for x in log if x["fallback"]}
    oos = [x for x in oos if x["month"] not in fb_months]
    oos_months = set(months[min_tune_months:]) - fb_months
    champ_oos = [x for x in tb[ckey] if x["month"] in oos_months]
    chal = None if hfb else next(p for p in combos if pkey(p) == hk)
    res.update(
        status="ok",
        grid_size=len(combos),
        months=months,
        oos_months=sorted(oos_months),
        log=log,
        oos={"challenger": bt.metrics(oos) or {"trades": 0}, "champion": bt.metrics(champ_oos) or {"trades": 0}},
        fallbackMonths=len(fb_months),
        learnedMonths=len(oos_months),
        tune_window_trades={k: len(v) for k, v in tb.items()},
        fallback=bool(hfb),
        params=chal,
        key=pkey(chal) if chal else None,
        differs=bool(chal and pkey(chal) != ckey),
    )
    if chal and res["differs"] and oos:
        rng = np.random.default_rng(seed if seed is not None else cutoff % (2**31))
        diff, p = paired_bootstrap(oos, champ_oos, seed=cutoff % (2**31))
        res["oos"].update(diff=diff, p_paired=p, random=bt.random_baseline(oos, rows, tsl, rng, config.SETUP_1H))
    return res


# ---------------- promotion ----------------
def evaluate_rules(ev):
    """Pre-registered rules a-d, exactly. `ev` holds every number; returns (promoted, checks). Missing numbers fail the
    rule."""

    def num(k):
        return ev.get(k)

    def ge(x, y):
        return x is not None and x >= y

    def lt(x, y):
        return x is not None and x < y

    a = (
        ge(num("oos_trades"), RULES["min_oos_trades"])
        and ge(num("oos_diff"), RULES["min_diff_r"] - 1e-12)
        and lt(num("p_paired"), RULES["max_p_a"])
    )
    b = (
        lt(num("p_random"), RULES["max_p"])
        and num("avg_r_challenger") is not None
        and num("random_avg_r") is not None
        and num("avg_r_challenger") > num("random_avg_r")
    )
    c = (
        ge(num("shadow_trades"), RULES["min_shadow_trades"])
        and num("shadow_avg_r_challenger") is not None
        and num("shadow_avg_r_champion") is not None
        and num("shadow_avg_r_challenger") >= num("shadow_avg_r_champion")
    )
    d = bool(num("differs"))
    checks = {
        "a": {
            "pass": bool(a),
            "rule": (
                f"OOS trades >= {RULES['min_oos_trades']}, avgR >= champion + {RULES['min_diff_r']}R, paired p <"
                f" {RULES['max_p_a']}"
            ),
            "oosTrades": num("oos_trades"),
            "diffR": num("oos_diff"),
            "pPaired": num("p_paired"),
        },
        "b": {
            "pass": bool(b),
            "rule": f"beats random baseline, p < {RULES['max_p']}",
            "avgR": num("avg_r_challenger"),
            "randomAvgR": num("random_avg_r"),
            "pRandom": num("p_random"),
        },
        "c": {
            "pass": bool(c),
            "rule": (
                f"forward shadow trades >= {RULES['min_shadow_trades']} and avgR not below champion on the same window"
            ),
            "shadowTrades": num("shadow_trades"),
            "avgR": num("shadow_avg_r_challenger"),
            "championAvgR": num("shadow_avg_r_champion"),
        },
        "d": {"pass": d, "rule": "challenger params differ from the champion"},
    }
    return all(v["pass"] for v in checks.values()), checks


def _closed_rows(conn, strategy, version=None, like=None, since=None, until=None):
    q = (
        "SELECT * FROM ideas WHERE strategy=? AND status!='open' AND filled_at IS NOT NULL AND r_multiple IS NOT NULL"
        " AND " + db.COUNTABLE
    )  # pre-parity ideas (short-history ATR stops) never count as evidence
    args = [strategy]
    if version:
        q += " AND model_version=?"
        args.append(version)
    if like:
        likes = [like] if isinstance(like, str) else list(like)
        q += " AND (" + " OR ".join("model_version LIKE ?" for _ in likes) + ")"
        args += likes
    if since is not None:
        q += " AND created_at>=?"
        args.append(since)
    if until is not None:
        q += " AND closed_at<?"
        args.append(until)
    return conn.execute(q + " ORDER BY closed_at", args).fetchall()


def shadow_record(conn, params, until):
    """Cumulative forward shadow record of this params set (all weeks with the same key) vs the champion on the SAME
    window."""
    ver = shadow_version(params)
    first = conn.execute(
        "SELECT MIN(created_at) m FROM ideas WHERE strategy=? AND model_version=?", (config.STRAT_CHALLENGER, ver)
    ).fetchone()["m"]
    if first is None:
        return {"windowStart": None, "challenger": [], "champion": []}
    return {
        "windowStart": first,
        "challenger": _closed_rows(conn, config.STRAT_CHALLENGER, version=ver, until=until),
        "champion": _closed_rows(conn, config.STRAT_CHAMPION, like=FAMILY, since=first, until=until),
    }


def _avg(rows):
    return round(float(np.mean([r["r_multiple"] for r in rows])), 4) if rows else None


def promote(conn, cutoff, run_id, res, now=None):
    """Apply rules a-d to the challenger retrained at `cutoff`. Logs every number, promoted or not. At most one
    promotion per week."""
    now = int(now or time.time())
    champ = champion_at(conn, cutoff)
    ev, reason = {"differs": bool(res.get("differs"))}, None
    if res["status"] != "ok" or not res.get("params"):
        reason = (
            "paused (ML champion): the param grid is defined on the news+price stream"
            if res["status"] == "paused"
            else "no challenger: "
            + (
                "insufficient data"
                if res["status"] != "ok"
                else "no parameter set reached the minimum trades in the tune window (fell back to the champion)"
            )
        )
        promoted, checks = False, evaluate_rules(ev)[1]
    else:
        o = res["oos"]
        sr = shadow_record(conn, res["params"], cutoff)
        ev.update(
            oos_trades=o["challenger"].get("trades"),
            oos_diff=o.get("diff"),
            p_paired=o.get("p_paired"),
            avg_r_challenger=o["challenger"].get("avg_R"),
            random_avg_r=(o.get("random") or {}).get("random_avg_R"),
            p_random=(o.get("random") or {}).get("p_value"),
            shadow_trades=len(sr["challenger"]),
            shadow_avg_r_challenger=_avg(sr["challenger"]),
            shadow_avg_r_champion=_avg(sr["champion"]),
        )
        promoted, checks = evaluate_rules(ev)
        last = conn.execute("SELECT MAX(cutoff) m FROM promotions WHERE promoted=1 AND cutoff<?", (cutoff,)).fetchone()[
            "m"
        ]
        if promoted and last is not None and cutoff - last < WEEK:
            promoted, reason = False, "blocked: one promotion per week"
    decision = {
        "cutoff": cutoff,
        "runId": run_id,
        "promoted": bool(promoted),
        "reason": reason,
        "checks": checks,
        "championBefore": {"version": champ["version"], "params": champ["params"]},
        "challenger": res.get("params"),
        "championAfter": None,
    }
    if promoted:
        version = f"{config.CHAMPION_BASE_VERSION}.w{run_id}"
        hist = champion_history(conn)
        hist.append(
            {"version": version, "params": res["params"], "from_ts": cutoff + 86400}
        )  # goes live Monday 00:00 UTC
        _meta_set(conn, "champion_history", hist)
        shadows = [s for s in (_meta_get(conn, "shadows") or []) if s["until"] > now]
        shadows.append(
            {"params": champ["params"], "until": cutoff + 86400 + ROLLBACK_SHADOW_DAYS * 86400, "was": champ["version"]}
        )  # rollback shadow
        _meta_set(conn, "shadows", shadows)
        decision["championAfter"] = {"version": version, "params": res["params"], "liveFrom": cutoff + 86400}
    conn.execute(
        "INSERT OR REPLACE INTO promotions(cutoff,kind,run_id,promoted,decision,created_at) VALUES(?,'param',?,?,?,?)",
        (cutoff, run_id, int(promoted), json.dumps(decision), now),
    )
    conn.commit()
    return decision


# ---------------- weekly job ----------------
def snapshot_db(conn, cutoff, keep=SNAPSHOTS_KEPT):
    """Copy of the DB next to the live file (skipped for in-memory DBs). Retrain itself only reads < cutoff; the hash
    identifies the exact data."""
    path = next((r["file"] for r in conn.execute("PRAGMA database_list") if r["name"] == "main"), "")
    if not path:
        return None
    import sqlite3

    d = os.path.join(os.path.dirname(os.path.abspath(path)), "snapshots")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, f"tradebot-{datetime.fromtimestamp(cutoff, timezone.utc):%Y%m%d}.db")
    if not os.path.exists(out):
        dst = sqlite3.connect(out)
        conn.backup(dst)
        dst.close()
    for old in sorted(f for f in os.listdir(d) if f.startswith("tradebot-") and f.endswith(".db"))[:-keep]:
        os.remove(os.path.join(d, old))
    return out


def run_cutoff(conn, cutoff, now=None, retrain_fn=None, **kw):
    """One weekly cycle for one cutoff. Idempotent: a cutoff that already has a run is skipped (returns None)."""
    if conn.execute("SELECT 1 FROM challenger_runs WHERE cutoff=? AND kind='param'", (cutoff,)).fetchone():
        return None
    now = int(now or time.time())
    snap = snapshot_db(conn, cutoff)
    res = (retrain_fn or retrain)(conn, cutoff, **kw)
    res["snapshot"] = snap
    res["dataNote"] = dq.data_note(cutoff)
    cur = conn.execute(
        "INSERT INTO challenger_runs(cutoff,kind,data_hash,params,metrics,created_at) VALUES(?,'param',?,?,?,?)",
        (cutoff, res.get("data_hash"), json.dumps(res.get("params")), json.dumps(res, default=str), now),
    )
    run_id = cur.lastrowid
    conn.commit()
    decision = promote(conn, cutoff, run_id, res, now)
    champ_next = champion_at(conn, cutoff + 86400)  # the champion that will be live in the shadow week
    chal = res.get("params")
    if chal and not decision["promoted"] and pkey(chal) != pkey(champ_next["params"]):
        _meta_set(
            conn,
            "challenger",
            {"params": chal, "key": pkey(chal), "version": shadow_version(chal), "cutoff": cutoff, "runId": run_id},
        )
    else:
        _meta_set(conn, "challenger", None)
    conn.commit()
    return {
        "cutoff": cutoff,
        "runId": run_id,
        "status": res["status"],
        "promoted": decision["promoted"],
        "decision": decision,
    }


def weekly_job(conn, now=None, ml=None, ml_kw=None, **kw):
    """Run every due cutoff (the latest Sunday, plus any missed ones, oldest first). Safe to call on every refresh."""
    now = int(now or time.time())
    out = []
    for c in due_cutoffs(conn, now):
        r = run_cutoff(conn, c, now, **kw)
        if r:
            out.append(r)
        if (
            (not kw) if ml is None else ml
        ):  # the ML challenger runs after the param challenger each Sunday; its failure never blocks the loop
            try:
                from . import learn_ml

                m = learn_ml.run_cutoff(conn, c, now, **(ml_kw or {}))
                if m:
                    out.append(m)
            except Exception as e:
                db.err(conn, "learning-ml", e, now)
    if out:
        try:
            compute_baselines(conn, now)
        except Exception as e:  # baselines are measurement only; never block the loop
            db.err(conn, "learning-baseline", e, now)
        db.ok(conn, "learning", now)
    return out


_bg_lock = threading.Lock()


def weekly_job_background(path=None):
    """For the HTTP refresh: start the weekly job in a thread (it can take minutes on real data) unless one is already
    running or none is due."""
    c0 = db.connect(path)
    if not due_cutoffs(c0, time.time()) or not _bg_lock.acquire(blocking=False):
        return False

    def work():
        try:
            c = db.connect(path)
            weekly_job(c)
        except Exception as e:
            c = db.connect(path)
            db.err(c, "learning", e)
            c.commit()  # without the commit the error would be lost
        finally:
            _bg_lock.release()

    threading.Thread(target=work, daemon=True).start()
    return True


# ---------------- live strategies (champion, all-candidates, shadows, spike) ----------------
def revert_if_killed(conn, champ, now):
    """ML champion kill switch: the rolling-20 average R of the ML champion's closed trades is below -0.5R -> fall back
    to the last rules champion and log it."""
    from . import guardrails

    rs = [
        r["r_multiple"]
        for r in conn.execute(
            "SELECT r_multiple FROM ideas WHERE strategy=? AND model_version LIKE ? AND status!='open' AND filled_at IS"
            " NOT NULL AND r_multiple IS NOT NULL AND " + db.COUNTABLE + " ORDER BY closed_at",
            (config.STRAT_CHAMPION, "rules-v1.4-ml%"),
        )
    ]
    if not guardrails.kill_switch_tripped(rs):
        return champ
    hist = champion_history(conn)
    prev = next(h for h in reversed(hist) if h.get("kind", "rules") == "rules")
    hist.append({**prev, "from_ts": now, "reason": "ML kill switch"})
    _meta_set(conn, "champion_history", hist)
    ev = (_meta_get(conn, "ml_events") or []) + [
        {"ts": now, "event": "ML champion kill switch: reverted to " + prev["version"]}
    ]
    _meta_set(conn, "ml_events", ev[-50:])
    conn.commit()
    return champion_at(conn, now)


def run_strategies(conn, now=None):
    """Generate and save this cycle's ideas. Champion = what the dashboard shows. all_candidates, challenger and
    rollback shadows are
    measurement only: never shown on the top list. Returns counts."""
    from . import learn_ml

    now = int(now or time.time())
    dq.check(conn, now)  # rule DQ-1: log stale feeds; the rankers skip them
    champ = champion_at(conn, now)
    if champ.get("kind") == "ml":
        champ = revert_if_killed(conn, champ, now)
    if champ.get("kind") == "ml":
        model = learn_ml.load_model(conn, version=champ["model_version"])
        model = {**model, "margin": champ["margin"]}  # the champion's margin is frozen with the model
        scored, watch = learn_ml.score_candidates(conn, now, model)
        n = {
            "champion": 0,
            "all_candidates": len(ranker.save(conn, [i for i, _ in scored], strategy=config.STRAT_ALL)),
            "challenger": 0,
        }
        n["champion"] = learn_ml.shadow_cycle(
            conn, now, model, config.STRAT_CHAMPION, champ["version"], scored=scored, like="rules-v1.4-ml%"
        )["kept"]
        ranker.save_watch(conn, watch)
    else:
        cp = champ["params"]
        ideas, watch = ranker.rank_all(
            conn,
            top=10**6,
            min_score=cp["min_score"],
            asof=now,
            setup=setup_for(cp, champ["version"]),
            news_w=cp["news_w"],
        )
        n = {
            "champion": len(ranker.save(conn, ideas[:5], strategy=config.STRAT_CHAMPION)),
            "all_candidates": len(ranker.save(conn, ideas, strategy=config.STRAT_ALL)),
            "challenger": 0,
        }
        ranker.save_watch(conn, watch)
    n["spike"] = len(ranker.save(conn, ranker.rank_spike(conn, asof=now), strategy=config.STRAT_SPIKE))
    for sh in active_shadows(conn, now):
        p = sh["params"]
        top, _ = ranker.rank_all(
            conn, top=5, min_score=p["min_score"], asof=now, setup=setup_for(p, shadow_version(p)), news_w=p["news_w"]
        )
        n["challenger"] += len(ranker.save(conn, top, strategy=config.STRAT_CHALLENGER))
    try:
        n["ml"] = learn_ml.run_strategies_ml(conn, now)
    except Exception as e:  # the ML shadow is measurement only; never break the cycle
        db.err(conn, "learning-ml", e, now)
        n["ml"] = {"error": str(e)[:100]}
    try:
        n["explorer"] = len(ranker.save(conn, ranker.explore(conn, now), strategy=config.STRAT_EXPLORER))
    except Exception as e:  # practice only; never break the cycle
        db.err(conn, "explorer", e, now)
        n["explorer"] = 0
    return n


def champion_info(conn, now=None):
    """What the dashboard must say about the live champion."""
    c = champion_at(conn, int(now or time.time()))
    if c.get("kind") == "ml":
        return {
            "version": c["version"],
            "kind": "ml",
            "label": "Price rules + ML filter",
            "description": f"The champion is now the price rules with an ML filter ({c['version']}). News is not used.",
        }
    return {
        "version": c["version"],
        "kind": "rules",
        "label": "Price + news rules",
        "description": f"The champion is the price + news rules ({c['version']}).",
    }


def run_cycle(conn, now=None, weekly=True):
    """settle -> weekly learning job (sync) -> strategies. Used by the CLI loop; the HTTP refresh starts the weekly job
    in the background."""
    now = int(now or time.time())
    settled = paper.settle(conn, now)
    events = []
    if weekly:
        try:
            events = weekly_job(conn, now)
        except Exception as e:
            db.err(conn, "learning", e, now)
    return {"settled": settled, "weekly": events, "saved": run_strategies(conn, now)}


# ---------------- records, scorecards, stop rule ----------------
def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def row_metrics(rows):
    m = bt.metrics([{"r": r["r_multiple"], "ret": r["return_pct"] or 0.0, "closed_ts": r["closed_at"]} for r in rows])
    return {
        "trades": m.get("trades", 0),
        "hitRate": m.get("hit_rate"),
        "avgR": m.get("avg_R"),
        "profitFactor": m.get("profit_factor"),
        "maxDrawdownR": m.get("max_dd_R"),
    }


def to_trades(rows):
    return [
        {
            "symbol": r["symbol"],
            "asset_class": r["asset_class"],
            "direction": r["direction"],
            "t": r["created_at"],
            "r": r["r_multiple"],
            "stop_pct": abs(r["entry"] - r["stop"]) / r["entry"],
            "tgt_pct": abs(r["target"] - r["entry"]) / r["entry"],
        }
        for r in rows
    ]


# The Opus-confirmed subset is joined in the DESKTOP layer (ai_analysis verdicts x champion ideas) and registered here,
# so the engine stays
# independent of it. fn(conn) -> set of champion idea ids Opus confirmed BEFORE the idea filled. None = no desktop layer
# = subset not tracked.
_OPUS_IDS_FN = None


def set_opus_provider(fn):
    global _OPUS_IDS_FN
    _OPUS_IDS_FN = fn


def opus_rows(conn):
    """Closed, filled rules-v1.3* champion trades that Opus confirmed before the fill. None when no provider is
    registered."""
    if _OPUS_IDS_FN is None:
        return None
    ids = set(_OPUS_IDS_FN(conn))
    return [r for r in _closed_rows(conn, config.STRAT_CHAMPION, like=FAMILY) if r["id"] in ids]


def compute_baselines(conn, now=None):
    """Random-entry baseline for the forward records (system record, current shadow, champion on the shadow's window).
    Stored for the API."""
    now = int(now or time.time())
    bars, _ = bt.load_db(conn, config.SETUP_1H)
    rows, tsl = bt.bar_rows(bars)
    rng = np.random.default_rng(now // WEEK)
    out = {"computedAt": now}
    sets = {"system": _closed_rows(conn, config.STRAT_CHAMPION, like=FAMILY)}
    orows = opus_rows(conn)
    if orows is not None:
        sets["opus"] = orows
    ch = get_challenger(conn)
    if ch:
        sr = shadow_record(conn, ch["params"], None)
        sets.update(challenger=sr["challenger"], champion_window=sr["champion"])
    for name, rr in sets.items():
        tr = [x for x in to_trades(rr) if x["symbol"] in rows]
        out[name] = bt.random_baseline(tr, rows, tsl, rng, config.SETUP_1H, k=20, boot=500) if tr else None
    _meta_set(conn, "forward_baseline", out)
    conn.commit()
    return out


def system_record(conn, now=None):
    """'Whatever the champion was each day': every champion idea of the rules-v1.3 family, across promotions. Counts
    filled trades only."""
    now = int(now or time.time())
    rows = _closed_rows(conn, config.STRAT_CHAMPION, like=FAMILY)
    first = conn.execute(
        "SELECT MIN(created_at) m FROM ideas WHERE strategy=? AND "
        + db.COUNTABLE
        + " AND (model_version LIKE ? OR model_version LIKE ?)",
        (config.STRAT_CHAMPION, *FAMILY),
    ).fetchone()["m"]
    weeks = round((now - first) / WEEK, 1) if first else 0.0
    fb = _meta_get(conn, "forward_baseline") or {}
    base = fb.get("system")
    n = len(rows)
    reached = n >= config.FORWARD_TARGET_TRADES and weeks >= config.FORWARD_MIN_WEEKS
    p = base["p_value"] if base else None
    m = row_metrics(rows)
    beats = bool(base and m["avgR"] is not None and m["avgR"] > base["random_avg_R"] and p is not None and p < STOP_P)
    opus = opus_subset(conn, fb.get("opus"))
    if not reached:
        status = f"collecting: {n}/{config.FORWARD_TARGET_TRADES} trades, {weeks}/{config.FORWARD_MIN_WEEKS} weeks"
    elif p is None or (opus is not None and opus["trades"] and opus["vsRandom"] is None):
        status = "checkpoint reached: random-baseline comparison not computed yet"
    elif beats or (opus and opus["beatsRandom"]):
        who = "the system record" if beats else "the Opus-confirmed subset"
        status = f"checkpoint reached: {who} beats random (p < {STOP_P}); development may continue"
    elif opus is None:
        status = (
            f"checkpoint reached: the system record does NOT beat random (p={p}, need < {STOP_P}). The Opus-confirmed"
            " subset is not tracked in this setup (no desktop layer), so it cannot be checked here"
        )
    else:
        status = (
            f"STOP RULE MET: neither the system record (p={p}) nor the Opus-confirmed subset (n={opus['trades']},"
            f" p={(opus['vsRandom'] or {}).get('p_value')}) beats random at p < {STOP_P}. Signal development stops;"
            " SETOCX stays a research and journaling tool"
        )
    versions = {}
    for r in rows:
        versions.setdefault(r["model_version"], []).append(r)
    return {
        "metrics": m,
        "since": _iso(first),
        "weeksElapsed": weeks,
        "target": config.FORWARD_TARGET_TRADES,
        "minWeeks": config.FORWARD_MIN_WEEKS,
        "progressPct": round(min(n / config.FORWARD_TARGET_TRADES, 1) * 100, 1),
        "checkpointReached": reached,
        "preParityExcluded": (
            conn.execute(
                "SELECT COUNT(*) FROM ideas WHERE strategy=? AND pre_parity=1 AND status!='open' AND filled_at IS NOT"
                " NULL",
                (config.STRAT_CHAMPION,),
            ).fetchone()[0]
        ),
        "dataFaultExcluded": (
            conn.execute(
                "SELECT COUNT(*) FROM ideas WHERE strategy=? AND data_fault=1", (config.STRAT_CHAMPION,)
            ).fetchone()[0]
        ),
        "vsRandom": base,
        "pThreshold": STOP_P,
        "beatsRandom": beats if reached else None,
        "status": status,
        "opusConfirmedSubset": opus,
        "versions": [{"modelVersion": v, "trades": len(x), "avgR": _avg(x)} for v, x in versions.items()],
    }


def opus_subset(conn, base):
    """The Opus-confirmed subset of the system record, reported beside it. None when the desktop layer has not
    registered its join."""
    rows = opus_rows(conn)
    if rows is None:
        return None
    m = row_metrics(rows)
    p = base["p_value"] if base else None
    beats = bool(base and m["avgR"] is not None and m["avgR"] > base["random_avg_R"] and p is not None and p < STOP_P)
    return {
        **m,
        "vsRandom": base,
        "pThreshold": STOP_P,
        "beatsRandom": beats,
        "note": "Champion ideas that Opus confirmed before the fill. Small samples mean nothing: wait for 30+ trades.",
    }


def _window_card(rows):
    return row_metrics(rows)


def scorecard(conn, now=None):
    """Champion and challenger side by side on the same universe and time window: this shadow week and cumulative."""
    now = int(now or time.time())
    champ = champion_at(conn, now)
    ch = get_challenger(conn)
    base = _meta_get(conn, "forward_baseline") or {}
    out = {
        "champion": {
            "version": champ["version"],
            "params": champ["params"],
            "liveFrom": _iso(champ["from_ts"]) if champ["from_ts"] else None,
        },
        "challenger": None,
        "shadows": [],
        "rules": RULES,
    }
    if ch:
        sr = shadow_record(conn, ch["params"], None)
        ws = sr["windowStart"]
        wk = ch["cutoff"]
        champ_rows = sr["champion"]
        wk_ch = [r for r in sr["challenger"] if r["closed_at"] >= wk]
        wk_champ = [r for r in champ_rows if r["closed_at"] >= wk]
        out["challenger"] = {
            "params": ch["params"],
            "key": ch["key"],
            "version": ch["version"],
            "learnedAtCutoff": _iso(ch["cutoff"]),
            "windowStart": _iso(ws),
            "shadowDays": round((now - ws) / 86400, 1) if ws else 0,
            "week": {"challenger": _window_card(wk_ch), "champion": _window_card(wk_champ)},
            "cumulative": {
                "challenger": _window_card(sr["challenger"]),
                "champion": _window_card(champ_rows),
                "challengerVsRandom": base.get("challenger"),
                "championVsRandom": base.get("champion_window"),
            },
        }
    out["shadows"] = [
        {
            "role": s["role"],
            "params": s["params"],
            "version": shadow_version(s["params"]),
            "trades": len(_closed_rows(conn, config.STRAT_CHALLENGER, version=shadow_version(s["params"]))),
        }
        for s in active_shadows(conn, now)
    ]
    last = conn.execute("SELECT * FROM challenger_runs WHERE kind='param' ORDER BY cutoff DESC LIMIT 1").fetchone()
    if last:
        m = json.loads(last["metrics"])
        out["lastRun"] = {
            "cutoff": _iso(last["cutoff"]),
            "dataHash": last["data_hash"],
            "status": m.get("status"),
            "params": m.get("params"),
            "dataNote": m.get("dataNote"),
            "oos": m.get("oos"),
            "dataAsOf": m.get("data_asof"),
            "fallback": m.get("fallback"),
            "snapshot": m.get("snapshot"),
            "fallbackMonths": m.get("fallbackMonths"),
            "newsStart": _iso(m.get("newsStart")),
        }
    out["nextCutoff"] = _iso(last_sunday(now) + WEEK)
    n_oos = ((out.get("lastRun") or {}).get("oos") or {}).get("challenger", {}).get("trades") or 0
    out["evidence"] = {
        "oosTrades": n_oos,
        "target": RULES["min_oos_trades"],
        "reached": n_oos >= RULES["min_oos_trades"],
        "label": (
            f"Challenger: collecting evidence ({n_oos}/{RULES['min_oos_trades']} OOS trades)"
            if n_oos < RULES["min_oos_trades"]
            else f"Challenger: {n_oos} OOS trades, enough for rules a and b"
        ),
        "fallbackMonths": (out.get("lastRun") or {}).get("fallbackMonths"),
    }
    return out


def promotions_log(conn, limit=20):
    out = []
    for r in conn.execute("SELECT * FROM promotions ORDER BY cutoff DESC LIMIT ?", (limit,)):
        d = json.loads(r["decision"])
        d["cutoff"] = _iso(r["cutoff"])
        d["dataNote"] = dq.data_note(r["cutoff"])
        d["kind"] = r["kind"]
        if d.get("championAfter") and d["championAfter"].get("liveFrom"):
            d["championAfter"]["liveFrom"] = _iso(d["championAfter"]["liveFrom"])
        out.append(d)
    return out


def all_candidates_record(conn):
    """Measurement only: every gate-passing idea of the champion rules, not just the top 5."""
    rows = _closed_rows(conn, config.STRAT_ALL)
    return row_metrics(rows) | {
        "open": (
            conn.execute(
                "SELECT COUNT(*) c FROM ideas WHERE strategy=? AND status='open' AND " + db.COUNTABLE,
                (config.STRAT_ALL,),
            ).fetchone()["c"]
        ),
        "note": "Measurement only. Not shown on the top list.",
    }


def analytics_block(conn, now=None):
    now = int(now or time.time())
    return {
        "challenger": scorecard(conn, now),
        "promotions": promotions_log(conn),
        "systemRecord": system_record(conn, now),
        "championInfo": champion_info(conn, now),
        "allCandidates": all_candidates_record(conn),
    }
