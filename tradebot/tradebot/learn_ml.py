"""ML meta-label challenger `challenger_ml` (Amendment 2 of CHAMPION_CHALLENGER.md). PAPER ONLY. One LightGBM model, one
fixed feature list.

The model answers a single question about a candidate from the v1.3 PRICE-ONLY stream (price gate + cost gate, no news
gate):
"take it or skip it?". It cannot create trades, change a stop or target, or override guardrails.py. News features are
NOT allowed here
until a later amendment. Validation is an expanding walk-forward from 2020 with purge + embargo; nothing at or after the
cutoff is read.

Interpretation choices (flagged to the Opus lead):
  * Features are direction-adjusted (trend, mom, MA distances, returns and the regime flag are multiplied by +1 long /
  -1 short, regime flipped for shorts).
  * Min 12 months of training data before the first test month. Inside a training window the rows are split in time
  order 60/20/20 into
    fit / early-stopping validation / calibration, each purged and embargoed against the next block. The margin m is
    picked on the calibration block.
  * Months where the model could not be trained (too few rows) are excluded from the OOS record and the base, like
  fallback months in Amendment 1.
  * Rule (c) uses the cumulative forward record of ALL weekly ml-challenger models (process level), versus the
  unfiltered price-only base on the same window.
"""

import hashlib, json, os, time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from . import backtest as bt, config, db, dq, guardrails, learn, ranker, features

FEATURES = [
    "score",
    "trend",
    "mom",
    "atr_pct",
    "cost_r",
    "dist_ma20",
    "dist_ma50",
    "ret_5d",
    "ret_20d",
    "vol_z",
    "hour",
    "dow",
    "is_crypto",
    "regime",
]
FEATURES_HASH = hashlib.sha256("|".join(FEATURES).encode()).hexdigest()
MONOTONE = [-1 if f == "cost_r" else 0 for f in FEATURES]  # cost/R up => p(take) down
LGB_PARAMS = dict(
    objective="binary",
    metric="binary_logloss",
    num_leaves=15,
    min_data_in_leaf=50,
    max_depth=4,
    feature_fraction=0.7,
    learning_rate=0.05,
    seed=7,
    deterministic=True,
    force_row_wise=True,
    num_threads=1,
    verbose=-1,
    monotone_constraints=MONOTONE,
    feature_pre_filter=False,
)
MAX_TREES, EARLY_STOP = 300, 30
MARGINS = [
    0.0,
    0.05,
    0.10,
]  # Amendment 3: take a candidate if p > (1 + costR + m) / (1 + RR); m chosen in the tune window only
EMBARGO_S = 7 * 86400  # 5 trading days
MIN_TRAIN_MONTHS = 12
MIN_FIT, MIN_VAL, MIN_CAL, MIN_KEPT_CAL, ISO_MIN = 200, 30, 60, 30, 500
MIN_SCORE = 20.0  # same as rules-v1.3
ML_START = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
CAND_VERSION = "rules-v1.3-pricebase"  # model-independent version tag of the unfiltered price-only base stream
ML_VERSION_PREFIX = "rules-v1.3-ml-"
CHAMPION_ML_VERSION = "rules-v1.4-ml"


def take_mask(p, cost_r, rr, m):
    """Amendment 3 decision rule, per candidate: p*RR - (1-p) - costR > m  <=>  p > (1 + costR + m) / (1 + RR)."""
    p, cost_r, rr = (np.asarray(x, dtype=float) for x in (p, cost_r, rr))
    return p > (1 + cost_r + m) / (1 + rr)


RULES_ML = {"min_oos_trades": 200, "min_diff_r": 0.05, "max_p": 0.025, "min_shadow_trades": 30}


def feature_hash_ok():
    return FEATURES_HASH == hashlib.sha256("|".join(FEATURES).encode()).hexdigest()


# ---------------- features ----------------
def _daily(df):
    day = (df["ts"] // 86400).astype("int64").values
    g = df.groupby(day)["close"].last()
    return day, g.index.values, g.values.astype(float)


def _ma_before(days, dc, query_days, n):
    """Mean of the n completed daily closes before each query day; NaN if fewer than n exist."""
    cs = np.concatenate([[0.0], np.cumsum(dc)])
    pos = np.searchsorted(days, query_days, side="left")
    out = np.full(len(query_days), np.nan)
    ok = pos >= n
    out[ok] = (cs[pos[ok]] - cs[pos[ok] - n]) / n
    return out, pos


def ml_frame(df, ref_df, bar_seconds=3600):
    """Causal extra features for every bar of one symbol (row i uses bars <= i and COMPLETED days only). ref_df = SPY
    (stocks) / BTC-USD (crypto) bars.
    Returns arrays aligned to df; direction adjustment happens when a candidate row is assembled."""
    price = df["close"].values.astype(float)
    ts = df["ts"].values.astype("int64")
    day, days, dc = _daily(df)
    ma20, pos = _ma_before(days, dc, day, 20)
    ma50, _ = _ma_before(days, dc, day, 50)

    def back(n):
        out = np.full(len(df), np.nan)
        ok = pos >= n
        out[ok] = price[ok] / dc[pos[ok] - n] - 1
        return out

    v = df["volume"].astype(float)
    m, sd = v.shift(1).rolling(20).mean(), v.shift(1).rolling(20).std()
    out = {
        "dist_ma20": price / ma20 - 1,
        "dist_ma50": price / ma50 - 1,
        "ret_5d": back(5),
        "ret_20d": back(20),
        "vol_z": ((v - m) / sd.where(sd > 0)).values,
    }
    t = ts + bar_seconds
    out["hour"] = ((t // 3600) % 24).astype(float)
    out["dow"] = ((t // 86400 + 3) % 7).astype(float)
    reg = np.full(len(df), np.nan)
    if ref_df is not None and len(ref_df) > 60:
        _, rdays, rdc = _daily(ref_df)
        rma, rpos = _ma_before(rdays, rdc, day, 50)
        ok = ~np.isnan(rma)
        reg[ok] = (rdc[rpos[ok] - 1] > rma[ok]).astype(float)
    out["regime"] = reg
    return pd.DataFrame(out, index=ts)


def candidate_row(idea, f, mlrow, is_crypto):
    """Feature vector of one candidate at signal time. Direction-adjusted: x +1 long / -1 short (regime flipped for
    shorts)."""
    sgn = 1.0 if idea["direction"] == "long" else -1.0
    trend, mom, _, _ = ranker.price_components(f)
    reg = mlrow["regime"]
    return {
        "score": idea["score"],
        "trend": trend * sgn,
        "mom": mom * sgn,
        "atr_pct": f["daily_atr"] / f["price"],
        "cost_r": idea["risk"]["costR"],
        "dist_ma20": mlrow["dist_ma20"] * sgn,
        "dist_ma50": mlrow["dist_ma50"] * sgn,
        "ret_5d": mlrow["ret_5d"] * sgn,
        "ret_20d": mlrow["ret_20d"] * sgn,
        "vol_z": mlrow["vol_z"],
        "hour": mlrow["hour"],
        "dow": mlrow["dow"],
        "is_crypto": 1.0 if is_crypto else 0.0,
        "regime": (reg if sgn > 0 else 1 - reg) if reg == reg else np.nan,
    }


def _ref_symbol(sym):
    return "BTC-USD" if config.asset_class(sym) == "crypto" else "SPY"


# ---------------- dataset: the price-only candidate stream with realised net R ----------------
def build_dataset(bars, setup=None):
    """Every gate-passing price-only candidate (score >= 20) with its paper.simulate outcome. One open idea per
    symbol+direction (as live)."""
    setup = setup or config.SETUP_1H
    table = bt.decision_table(bars, {}, setup)
    rows, tsl = bt.bar_rows(bars)
    mlf = {}
    for s, df in bars.items():
        if s in config.BENCHMARKS:
            continue
        a = ml_frame(df, bars.get(_ref_symbol(s)), setup.bar_seconds)
        mlf[s] = {c: a[c].values for c in a.columns}
        mlf[s]["_pos"] = {int(t): i for i, t in enumerate(a.index.values)}
    info = {}

    def make(t, group):
        out = []
        for _, sym, f, ns in group:
            idea = ranker.evaluate(sym, f, ns, t, None, False, setup)
            if idea and idea["score"] >= MIN_SCORE:
                info[t, sym, idea["direction"]] = (idea, f)
                out.append(idea)
        return out

    trades, _ = bt.run_generic(table, rows, tsl, setup, make, top=10**6)
    recs = []
    for x in trades:
        idea, f = info[x["t"], x["symbol"], x["direction"]]
        m = mlf[x["symbol"]]
        i = m["_pos"][int(f["bar_ts"])]
        row = candidate_row(
            idea,
            f,
            {k: m[k][i] for k in ("dist_ma20", "dist_ma50", "ret_5d", "ret_20d", "vol_z", "hour", "dow", "regime")},
            x["asset_class"] == "crypto",
        )
        recs.append(
            {
                **row,
                "t": x["t"],
                "closed_ts": x["closed_ts"],
                "r": x["r"],
                "ret": x["ret"],
                "y": 1 if x["r"] > 0 else 0,
                "month": x["month"],
                "symbol": x["symbol"],
                "asset_class": x["asset_class"],
                "direction": x["direction"],
                "stop_pct": x["stop_pct"],
                "tgt_pct": x["tgt_pct"],
                "has_stop": True,
                "rr": idea["risk_reward"],
            }
        )
    df = pd.DataFrame(recs)
    return df.sort_values(["t", "symbol"]).reset_index(drop=True) if len(df) else df


# ---------------- purged + embargoed splitting ----------------
def purged_split(df, fold_start, fold_end, embargo_s=EMBARGO_S, forward_only=True):
    """Training rows for a held-out fold [fold_start, fold_end).
    PURGE: a row whose label window [t, closed_ts] reaches within `embargo_s` of the fold start (closed_ts >= fold_start
    - embargo_s) is dropped, so no
    outcome known only after the fold opens (or inside the embargo gap) can reach training.
    EMBARGO: rows signalled within `embargo_s` after the fold end are dropped (only relevant when forward_only=False).
    forward_only=True (walk-forward) trains on rows from before the fold only."""
    before = df[df["closed_ts"] < fold_start - embargo_s]
    if forward_only:
        return before
    after = df[df["t"] >= fold_end + embargo_s]
    return pd.concat([before, after]).sort_values(["t", "symbol"])


# ---------------- model ----------------
def _logit(p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def _pav(x, y):
    """Isotonic regression (non-decreasing) by pool-adjacent-violators on points grouped by equal x. Returns (xs, ys)
    for linear interpolation."""
    order = np.argsort(x, kind="stable")
    x = np.asarray(x, float)[order]
    y = np.asarray(y, float)[order]
    ux, inv = np.unique(x, return_inverse=True)
    w = np.bincount(inv).astype(float)
    m = np.bincount(inv, weights=y) / w
    vals, wts, cnt = [], [], []
    for mi, wi in zip(m, w):
        vals.append(mi)
        wts.append(wi)
        cnt.append(1)
        while len(vals) > 1 and vals[-2] > vals[-1]:
            v = (vals[-2] * wts[-2] + vals[-1] * wts[-1]) / (wts[-2] + wts[-1])
            wts[-2] += wts[-1]
            cnt[-2] += cnt[-1]
            vals[-2] = v
            vals.pop()
            wts.pop()
            cnt.pop()
    return ux, np.repeat(vals, cnt)


def _platt(z, y, iters=100):
    """Logistic regression of y on z with an L2 penalty on the slope only (C = 1, intercept free): the same objective as
    scikit-learn's default."""
    z = np.asarray(z, float)
    y = np.asarray(y, float)
    a = b = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-(a * z + b)))
        w = p * (1 - p)
        g = np.array([a + ((p - y) * z).sum(), (p - y).sum()])
        H = np.array([[1 + (w * z * z).sum(), (w * z).sum()], [(w * z).sum(), w.sum()]])
        step = np.linalg.solve(H, g)
        a -= step[0]
        b -= step[1]
        if np.abs(step).max() < 1e-13:
            break
    return float(a), float(b)


def fit_calibrator(raw, y):
    """Own implementation (no scikit-learn at run time); tests cross-check it against scikit-learn's IsotonicRegression
    and LogisticRegression."""
    y = np.asarray(y)
    raw = np.asarray(raw, float)
    if len(set(y.tolist())) < 2:
        return {"type": "const", "p": float(y.mean()) if len(y) else 0.5}
    if len(raw) >= ISO_MIN:
        xs, ys = _pav(raw, y)
        return {"type": "isotonic", "x": xs.tolist(), "y": ys.tolist()}
    a, b = _platt(_logit(raw), y)
    return {"type": "platt", "a": a, "b": b}


def apply_calibrator(cal, raw):
    raw = np.asarray(raw, dtype=float)
    if cal["type"] == "const":
        return np.full(len(raw), cal["p"])
    if cal["type"] == "isotonic":
        return np.interp(raw, cal["x"], cal["y"])
    return 1 / (1 + np.exp(-(cal["a"] * _logit(raw) + cal["b"])))


_BOOSTERS = {}


def _booster(model_str):
    import lightgbm as lgb

    k = hashlib.sha256(model_str.encode()).hexdigest()
    if k not in _BOOSTERS:
        _BOOSTERS[k] = lgb.Booster(model_str=model_str)
    return _BOOSTERS[k]


def raw_predict(model, X):
    return _booster(model["model"]).predict(X[FEATURES].astype(float).values)


def predict(model, X):
    """Calibrated p(take). X: DataFrame with FEATURES."""
    return apply_calibrator(model["calibrator"], raw_predict(model, X))


def fit_model(train, margins=MARGINS):
    """Fit + calibrate + pick the margin m using ONLY `train` (time-ordered 60/20/20 blocks: fit / early-stopping val /
    calibration, purged and
    embargoed against the next block). Returns None when there is not enough data. Row ids of each block are returned
    under '_split' (tests).
    """
    import lightgbm as lgb

    d = train.sort_values(["t", "symbol"])
    n = len(d)
    if n < MIN_FIT + MIN_VAL + MIN_CAL:
        return None
    a, b = int(n * 0.6), int(n * 0.8)
    val_start, cal_start = d["t"].iloc[a], d["t"].iloc[b]
    fit = d.iloc[:a]
    fit = fit[fit["closed_ts"] < val_start - EMBARGO_S]
    val = d.iloc[a:b]
    val = val[val["closed_ts"] < cal_start - EMBARGO_S]
    cal = d.iloc[b:]
    if len(fit) < MIN_FIT or len(val) < MIN_VAL or len(cal) < MIN_CAL or fit["y"].nunique() < 2:
        return None
    dtrain = lgb.Dataset(
        fit[FEATURES].astype(float).values, fit["y"].values, feature_name=FEATURES, params={"feature_pre_filter": False}
    )
    dval = lgb.Dataset(val[FEATURES].astype(float).values, val["y"].values, reference=dtrain)
    booster = lgb.train(
        LGB_PARAMS,
        dtrain,
        num_boost_round=MAX_TREES,
        valid_sets=[dval],
        callbacks=[lgb.early_stopping(EARLY_STOP, verbose=False)],
    )
    ms = booster.model_to_string(num_iteration=booster.best_iteration or -1)
    raw = _booster(ms).predict(cal[FEATURES].astype(float).values)
    calib = fit_calibrator(raw, cal["y"].values)
    p = apply_calibrator(calib, raw)
    best = None
    for m in margins:  # chosen on the calibration block, i.e. inside the tune window only
        sel = cal["r"].values[take_mask(p, cal["cost_r"].values, cal["rr"].values, m)]
        if len(sel) >= MIN_KEPT_CAL and (best is None or sel.mean() > best[0]):
            best = (float(sel.mean()), m, len(sel))
    imp = dict(zip(FEATURES, booster.feature_importance("gain").round(3).tolist()))
    return {
        "model": ms,
        "calibrator": calib,
        "margin": best[1] if best else None,
        "cal_kept": best[2] if best else 0,
        "cal_kept_avg_r": round(best[0], 4) if best else None,
        "n_fit": len(fit),
        "n_val": len(val),
        "n_cal": len(cal),
        "best_iteration": int(booster.best_iteration or 0),
        "importances": imp,
        "calibration": "isotonic" if calib["type"] == "isotonic" else calib["type"],
        "_split": {"fit": fit.index.tolist(), "val": val.index.tolist(), "cal": cal.index.tolist()},
    }


# ---------------- statistics ----------------
def mean_gt0_p(trades, seed, boot=2000):
    """Bootstrap by UTC day: share of resamples whose average R is <= 0 (one-sided test that the kept trades really earn
    > 0)."""
    if not trades:
        return None
    days = sorted({x["t"] // 86400 for x in trades})
    pos = {d: i for i, d in enumerate(days)}
    s, c = np.zeros(len(days)), np.zeros(len(days))
    for x in trades:
        s[pos[x["t"] // 86400]] += x["r"]
        c[pos[x["t"] // 86400]] += 1
    idx = np.random.default_rng(seed).integers(0, len(days), size=(boot, len(days)))
    return round(float((s[idx].sum(1) / c[idx].sum(1) <= 0).mean()), 4)


def calibration_report(p, y, bins=(0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 1.01)):
    p, y = np.asarray(p, float), np.asarray(y, float)
    if not len(p):
        return {"brier": None, "bins": []}
    out = []
    for lo, hi in zip(bins[:-1], bins[1:]):
        m = (p >= lo) & (p < hi)
        out.append(
            {
                "bin": f"{lo:.1f}-{min(hi, 1.0):.1f}",
                "n": int(m.sum()),
                "meanP": round(float(p[m].mean()), 3) if m.any() else None,
                "observed": round(float(y[m].mean()), 3) if m.any() else None,
            }
        )
    return {"brier": round(float(np.mean((p - y) ** 2)), 4), "baseRate": round(float(y.mean()), 3), "bins": out}


LIFT_CRITERION = "ranking skill = Spearman(decile, avg R) >= 0.7 AND top-decile avg R > bottom-decile avg R"


def lift_table(p, r, y):
    """Diagnostic (not used for selection): OOS deciles of calibrated p against realised net R and win rate."""
    p, r, y = (np.asarray(x, dtype=float) for x in (p, r, y))
    if len(p) < 100:
        return {
            "deciles": [],
            "spearman": None,
            "rankingSkill": False,
            "criterion": LIFT_CRITERION,
            "verdict": "too few OOS rows to judge ranking skill (model has no demonstrated ranking skill)",
        }
    dec = pd.qcut(pd.Series(p).rank(method="first"), 10, labels=False).values
    rows = [
        {
            "decile": int(d) + 1,
            "n": int((dec == d).sum()),
            "meanP": round(float(p[dec == d].mean()), 3),
            "winRate": round(float(y[dec == d].mean()), 3),
            "avgR": round(float(r[dec == d].mean()), 3),
        }
        for d in range(10)
    ]
    rho = float(pd.Series([x["avgR"] for x in rows]).rank().corr(pd.Series(range(10)).rank()))
    skill = rho >= 0.7 and rows[-1]["avgR"] > rows[0]["avgR"]
    return {
        "deciles": rows,
        "spearman": round(rho, 3),
        "rankingSkill": bool(skill),
        "criterion": LIFT_CRITERION,
        "verdict": (
            f"ranking skill: higher calibrated p goes with higher realised R (Spearman {rho:.2f})"
            if skill
            else "model has no ranking skill"
        ),
    }


def _recs(df):
    return df.to_dict("records")


def _month_bounds(m):
    s = pd.Timestamp(m + "-01", tz="UTC")
    return int(s.timestamp()), int((s + pd.offsets.MonthBegin(1)).timestamp())


# ---------------- weekly retrain ----------------
def retrain(conn, cutoff, min_train_months=MIN_TRAIN_MONTHS, start_ts=ML_START, seed=None, champion=None, history=None):
    """Train the meta-label model on data < cutoff and score its purged walk-forward OOS record. Saves the final model
    in `ml_models`
    (caller: run_cutoff). Deterministic: same data, same cutoff => identical model string and metrics."""
    window_days = max(1, (cutoff - start_ts) // 86400)
    hist = learn.history_paths(conn) if history is None else history
    bars, _ = learn.load_before(conn, cutoff, window_days, history=hist)
    dh, asof = learn.data_fingerprint(bars, {})
    asof["history"] = [os.path.basename(x) for x in hist]
    res = {
        "status": "insufficient_data",
        "kind": "ml",
        "cutoff": cutoff,
        "data_hash": dh,
        "data_asof": asof,
        "features_hash": FEATURES_HASH,
        "features": FEATURES,
        "params": None,
        "min_train_months": min_train_months,
        "oos": {"kept": {"trades": 0}, "base": {"trades": 0}, "skipped": {"trades": 0}},
        "model": None,
    }
    if not bars:
        return res
    ds = build_dataset(bars)
    if ds.empty:
        return res
    months = sorted(ds["month"].unique())
    res["candidates"] = int(len(ds))
    res["months"] = months
    if len(months) <= min_train_months:
        return res
    base_rows, kept_rows, skipped_rows, calp, caly, calr, month_log, blocked = [], [], [], [], [], [], [], {}
    for m in months[min_train_months:]:
        ms, me = _month_bounds(m)
        test = ds[(ds["t"] >= ms) & (ds["t"] < me)]
        if test.empty:
            continue
        model = fit_model(purged_split(ds, ms, me))
        if model is None:
            month_log.append({"month": m, "trained": False})
            continue
        p = predict(model, test)
        test = test.assign(p=p)
        mg = model["margin"]
        cand = (
            _recs(test[take_mask(test["p"].values, test["cost_r"].values, test["rr"].values, mg)])
            if mg is not None
            else []
        )
        acc, blk = guardrails.apply_stream(cand)
        for k, v in blk.items():
            blocked[k] = blocked.get(k, 0) + v
        acc_ids = {(x["t"], x["symbol"], x["direction"]) for x in acc}
        recs = _recs(test)
        base_rows += recs
        kept_rows += acc
        skipped_rows += [x for x in recs if (x["t"], x["symbol"], x["direction"]) not in acc_ids]
        calp += p.tolist()
        caly += test["y"].tolist()
        calr += test["r"].tolist()
        month_log.append({"month": m, "trained": True, "margin": mg, "candidates": len(recs), "kept": len(acc)})
    final = fit_model(purged_split(ds, cutoff, cutoff + 86400 * 400))
    trained_months = [x for x in month_log if x["trained"]]
    res.update(
        status="ok",
        log=month_log,
        trainedMonths=len(trained_months),
        untrainedMonths=len(month_log) - len(trained_months),
        guardrailBlocks=blocked,
        oos={
            "kept": bt.metrics(kept_rows) or {"trades": 0},
            "base": bt.metrics(base_rows) or {"trades": 0},
            "skipped": bt.metrics(skipped_rows) or {"trades": 0},
            "calibration": calibration_report(calp, caly),
            "lift": lift_table(calp, calr, caly),
        },
    )
    if kept_rows:
        sd = seed if seed is not None else cutoff % (2**31)
        diff, pp = learn.paired_bootstrap(kept_rows, base_rows, seed=sd)
        rows, tsl = bt.bar_rows(bars)
        res["oos"].update(
            diff=diff,
            p_paired=pp,
            p_abs=mean_gt0_p(kept_rows, sd),
            random=bt.random_baseline(kept_rows, rows, tsl, np.random.default_rng(sd), config.SETUP_1H),
        )
    if final:
        meta = {k: v for k, v in final.items() if k not in ("model", "calibrator", "_split")}
        res["model"] = {
            **meta,
            "version": f"{ML_VERSION_PREFIX}{datetime.fromtimestamp(cutoff, timezone.utc):%Y%m%d}",
            "usable": final["margin"] is not None,
        }
        res["params"] = (
            {"kind": "ml", "version": res["model"]["version"], "margin": final["margin"]}
            if final["margin"] is not None
            else None
        )
        res["_final"] = final
    return res


def store_model(conn, res, now=None):
    f = res.pop("_final", None)
    if not f:
        return None
    conn.execute(
        "INSERT OR REPLACE INTO"
        " ml_models(cutoff,version,features_hash,data_hash,threshold,model,calibrator,meta,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (
            res["cutoff"],
            res["model"]["version"],
            FEATURES_HASH,
            res["data_hash"],
            f["margin"],
            f["model"],
            json.dumps(f["calibrator"]),
            json.dumps(res["model"]),
            int(now or time.time()),
        ),
    )
    return res["model"]["version"]


def load_model(conn, cutoff=None, version=None):
    q, a = "SELECT * FROM ml_models", ()
    if version:
        q += " WHERE version=?"
        a = (version,)
    elif cutoff is not None:
        q += " WHERE cutoff=?"
        a = (cutoff,)
    r = conn.execute(q + " ORDER BY cutoff DESC LIMIT 1", a).fetchone()
    if not r:
        return None
    return {
        "cutoff": r["cutoff"],
        "version": r["version"],
        "margin": r["threshold"],
        "model": r["model"],
        "calibrator": json.loads(r["calibrator"]),
        "features_hash": r["features_hash"],
        "data_hash": r["data_hash"],
        "meta": json.loads(r["meta"]),
    }


# ---------------- promotion (rules a', b, c, d, e) ----------------
def evaluate_rules_ml(ev):
    """Amendment 2 rules for challenger_ml, exactly. Missing numbers fail the rule."""
    R = RULES_ML
    ge = lambda x, y: x is not None and x >= y
    lt = lambda x, y: x is not None and x < y
    ap = (
        ge(ev.get("oos_trades"), R["min_oos_trades"])
        and ge(ev.get("oos_diff"), R["min_diff_r"] - 1e-12)
        and lt(ev.get("p_paired"), R["max_p"])
    )
    b = (
        lt(ev.get("p_random"), R["max_p"])
        and ev.get("avg_r_kept") is not None
        and ev.get("random_avg_r") is not None
        and ev["avg_r_kept"] > ev["random_avg_r"]
    )
    c = (
        ge(ev.get("shadow_trades"), R["min_shadow_trades"])
        and ev.get("shadow_avg_r_kept") is not None
        and ev.get("shadow_avg_r_base") is not None
        and ev["shadow_avg_r_kept"] >= ev["shadow_avg_r_base"]
    )
    e = ev.get("avg_r_kept") is not None and ev["avg_r_kept"] > 0 and lt(ev.get("p_abs"), R["max_p"])
    d = bool(ev.get("differs"))
    checks = {
        "a": {
            "pass": bool(ap),
            "rule": (
                f"kept OOS trades >= {R['min_oos_trades']}, avgR >= unfiltered price-only base + {R['min_diff_r']}R,"
                f" paired p < {R['max_p']}"
            ),
            "oosTrades": ev.get("oos_trades"),
            "diffR": ev.get("oos_diff"),
            "pPaired": ev.get("p_paired"),
        },
        "b": {
            "pass": bool(b),
            "rule": f"beats the random baseline, p < {R['max_p']}",
            "avgR": ev.get("avg_r_kept"),
            "randomAvgR": ev.get("random_avg_r"),
            "pRandom": ev.get("p_random"),
        },
        "c": {
            "pass": bool(c),
            "rule": (
                f"forward shadow kept trades >= {R['min_shadow_trades']} and avgR not below the unfiltered base on the"
                " same window"
            ),
            "shadowTrades": ev.get("shadow_trades"),
            "avgR": ev.get("shadow_avg_r_kept"),
            "baseAvgR": ev.get("shadow_avg_r_base"),
        },
        "d": {"pass": d, "rule": "model differs from the current champion"},
        "e": {
            "pass": bool(e),
            "rule": f"absolute edge: kept OOS avgR > 0 net of costs, bootstrap p < {R['max_p']}",
            "avgR": ev.get("avg_r_kept"),
            "pAbs": ev.get("p_abs"),
        },
    }
    return all(v["pass"] for v in checks.values()), checks


def forward_records(conn, until):
    """Kept shadow trades (challenger_ml) vs the unfiltered price-only base on the SAME window; skipped = base
    candidates the model did not keep."""
    kept = learn._closed_rows(conn, config.STRAT_ML, until=until)
    first = conn.execute("SELECT MIN(created_at) m FROM ideas WHERE strategy=?", (config.STRAT_ML,)).fetchone()["m"]
    if first is None:
        return {"windowStart": None, "kept": [], "base": [], "skipped": []}
    base = learn._closed_rows(conn, config.STRAT_ML_ALL, since=first, until=until)
    return {"windowStart": first, "kept": kept, "base": base, "skipped": [r for r in base if not r["ml_kept"]]}


def promote(conn, cutoff, run_id, res, now=None):
    now = int(now or time.time())
    champ = learn.champion_at(conn, cutoff)
    model = res.get("model") or {}
    ev = {
        "differs": (
            bool(model.get("usable"))
            and model.get("version") != champ["version"]
            and not (champ.get("kind") == "ml" and champ.get("model_version") == model.get("version"))
        )
    }
    reason = None
    if res["status"] != "ok" or not model.get("usable"):
        reason = "no ML challenger: " + (
            "insufficient data"
            if res["status"] != "ok"
            else "the model keeps no candidate at any margin on its calibration block"
        )
        promoted, checks = False, evaluate_rules_ml(ev)[1]
    else:
        o = res["oos"]
        fr = forward_records(conn, cutoff)
        ev.update(
            oos_trades=o["kept"].get("trades"),
            oos_diff=o.get("diff"),
            p_paired=o.get("p_paired"),
            avg_r_kept=o["kept"].get("avg_R"),
            random_avg_r=(o.get("random") or {}).get("random_avg_R"),
            p_random=(o.get("random") or {}).get("p_value"),
            p_abs=o.get("p_abs"),
            shadow_trades=len(fr["kept"]),
            shadow_avg_r_kept=learn._avg(fr["kept"]),
            shadow_avg_r_base=learn._avg(fr["base"]),
        )
        promoted, checks = evaluate_rules_ml(ev)
        last = conn.execute(
            "SELECT MAX(cutoff) m FROM promotions WHERE promoted=1 AND cutoff<=?", (cutoff,)
        ).fetchone()["m"]
        if promoted and last is not None and cutoff - last < learn.WEEK:
            promoted, reason = False, "blocked: one promotion per week"
    decision = {
        "cutoff": cutoff,
        "kind": "ml",
        "runId": run_id,
        "promoted": bool(promoted),
        "reason": reason,
        "checks": checks,
        "championBefore": {"version": champ["version"], "params": champ["params"]},
        "challenger": res.get("params"),
        "championAfter": None,
    }
    if promoted:
        hist = learn.champion_history(conn)
        used = sum(1 for h in hist if h["version"].startswith(CHAMPION_ML_VERSION))
        version = CHAMPION_ML_VERSION if not used else f"{CHAMPION_ML_VERSION}.w{run_id}"
        entry = {
            "version": version,
            "kind": "ml",
            "params": {**config.CHAMPION_V13, "news_w": 0.0, "use_news": False},
            "model_version": model["version"],
            "model_cutoff": cutoff,
            "margin": model["margin"],
            "from_ts": cutoff + 86400,
        }
        hist.append(entry)
        learn._meta_set(conn, "champion_history", hist)
        if (
            champ.get("kind", "rules") == "rules"
        ):  # the old rules champion stays in shadow for 2 weeks (rollback under the same rules)
            sh = [s for s in (learn._meta_get(conn, "shadows") or []) if s["until"] > now]
            sh.append(
                {
                    "params": champ["params"],
                    "until": cutoff + 86400 + learn.ROLLBACK_SHADOW_DAYS * 86400,
                    "was": champ["version"],
                }
            )
            learn._meta_set(conn, "shadows", sh)
        decision["championAfter"] = {
            "version": version,
            "kind": "ml",
            "model": model["version"],
            "margin": model["margin"],
            "liveFrom": cutoff + 86400,
            "description": "Price rules + ML filter",
        }
    conn.execute(
        "INSERT OR REPLACE INTO promotions(cutoff,kind,run_id,promoted,decision,created_at) VALUES(?,?,?,?,?,?)",
        (cutoff, "ml", run_id, int(promoted), json.dumps(decision), now),
    )
    conn.commit()
    return decision


def run_cutoff(conn, cutoff, now=None, retrain_fn=None, **kw):
    """Weekly ML cycle for one cutoff. Idempotent per (cutoff, 'ml'). A failure here never blocks the param
    challenger."""
    if conn.execute("SELECT 1 FROM challenger_runs WHERE cutoff=? AND kind='ml'", (cutoff,)).fetchone():
        return None
    now = int(now or time.time())
    res = (retrain_fn or retrain)(conn, cutoff, **kw)
    res["dataNote"] = dq.data_note(cutoff)
    version = store_model(conn, res, now)
    cur = conn.execute(
        "INSERT INTO challenger_runs(cutoff,kind,data_hash,params,metrics,created_at) VALUES(?,?,?,?,?,?)",
        (cutoff, "ml", res.get("data_hash"), json.dumps(res.get("params")), json.dumps(res, default=str), now),
    )
    run_id = cur.lastrowid
    conn.commit()
    decision = promote(conn, cutoff, run_id, res, now)
    champ_next = learn.champion_at(conn, cutoff + 86400)
    if (
        res.get("params")
        and not decision["promoted"]
        and not (champ_next.get("kind") == "ml" and champ_next.get("model_version") == version)
    ):
        learn._meta_set(
            conn,
            "challenger_ml",
            {"version": version, "cutoff": cutoff, "margin": res["params"]["margin"], "runId": run_id},
        )
    else:
        learn._meta_set(conn, "challenger_ml", None)
    learn._meta_set(conn, "ml_kill", None)  # a new model resets the kill switch
    conn.commit()
    return {
        "cutoff": cutoff,
        "kind": "ml",
        "runId": run_id,
        "status": res["status"],
        "promoted": decision["promoted"],
        "decision": decision,
    }


# ---------------- live shadow scoring ----------------
def _bars_df(conn, sym, asof, n=3300):
    rows = conn.execute(
        "SELECT ts,open,high,low,close,volume FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=?"
        " ORDER BY ts DESC LIMIT ?) ORDER BY ts",
        (sym, config.SETUP_1H.timeframe, config.SETUP_1H.bar_seconds, asof, n),
    ).fetchall()
    return pd.DataFrame([dict(r) for r in rows]) if rows else None


def score_candidates(conn, now, model):
    """Unfiltered price-only candidates right now, each with p_take from `model`. Returns ([(idea, p)], watchlist)."""
    ideas, watch = ranker.rank_all(
        conn, top=10**6, min_score=MIN_SCORE, asof=now, setup=config.SETUP_1H, use_news=False
    )
    out, cache = [], {}
    for idea in ideas:
        s = idea["symbol"]
        f = idea["features"]
        for k in {s, _ref_symbol(s)}:
            if k not in cache:
                cache[k] = _bars_df(conn, k, now)
        df = cache[s]
        if df is None or len(df) < 100:
            continue
        a = ml_frame(df, cache.get(_ref_symbol(s)), config.SETUP_1H.bar_seconds)
        i = a.index.get_indexer([int(f["bar_ts"])])[0]
        if i < 0:
            continue
        row = candidate_row(idea, f, a.iloc[i].to_dict(), idea["asset_class"] == "crypto")
        out.append((idea, float(predict(model, pd.DataFrame([row]))[0])))
    return out, watch


def _day_start(now):
    return int(now // 86400 * 86400)


def shadow_cycle(conn, now, model, strategy_kept, version_kept, scored=None, like="%"):
    """Save every candidate (strategy ml_candidates, with p_take and whether it was kept) and, for kept ones, a
    paper-tracked row under strategy_kept.
    Guardrails (guardrails.py) are applied last and override the model. Returns counts."""
    scored = scored if scored is not None else score_candidates(conn, now, model)[0]
    mg = model["margin"]
    recent = [
        r["r_multiple"]
        for r in conn.execute(
            "SELECT r_multiple FROM ideas WHERE strategy=? AND model_version LIKE ? AND status!='open' AND filled_at IS"
            " NOT NULL AND r_multiple IS NOT NULL AND " + db.COUNTABLE + " ORDER BY closed_at",
            (strategy_kept, like),
        )
    ]
    kept_today = conn.execute(
        "SELECT COUNT(*) c FROM ideas WHERE strategy=? AND model_version LIKE ? AND created_at>=?",
        (strategy_kept, like, _day_start(now)),
    ).fetchone()["c"]
    killed = guardrails.kill_switch_tripped(recent)
    if killed and not learn._meta_get(conn, "ml_kill"):
        learn._meta_set(
            conn,
            "ml_kill",
            {
                "since": now,
                "avgR": round(float(np.mean(recent[-guardrails.KILL_WINDOW :])), 3),
                "strategy": strategy_kept,
            },
        )
        ev = (learn._meta_get(conn, "ml_events") or []) + [
            {"ts": now, "event": "kill switch tripped", "strategy": strategy_kept}
        ]
        learn._meta_set(conn, "ml_events", ev[-50:])
    n = {"candidates": 0, "kept": 0, "blocked": {}}
    kept_ideas, cand_ideas = [], []
    for idea, p in sorted(scored, key=lambda x: x[0]["score"], reverse=True):
        take = mg is not None and bool(take_mask(p, idea["risk"]["costR"], idea["risk_reward"], mg))
        ok, why = (
            (False, "below threshold")
            if not take
            else guardrails.allow(
                idea["risk"]["costR"], idea["stop"] is not None, kept_today + len(kept_ideas), recent, p
            )
        )
        if not ok and why != "below threshold":
            n["blocked"][why] = n["blocked"].get(why, 0) + 1
        cand_ideas.append({**idea, "p_take": round(p, 4), "ml_kept": int(ok), "model_version": CAND_VERSION})
        if ok:
            kept_ideas.append({**idea, "p_take": round(p, 4), "ml_kept": 1, "model_version": version_kept})
    n["candidates"] = len(ranker.save(conn, cand_ideas, strategy=config.STRAT_ML_ALL))
    n["kept"] = len(ranker.save(conn, kept_ideas, strategy=strategy_kept))
    return n


def run_strategies_ml(conn, now):
    """Called each cycle: shadow-score the weekly challenger_ml model. (An ML CHAMPION is handled by
    learn.run_strategies.)"""
    ch = learn._meta_get(conn, "challenger_ml")
    if not ch:
        return {"candidates": 0, "kept": 0, "blocked": {}}
    model = load_model(conn, version=ch["version"])
    if not model or learn._meta_get(conn, "ml_kill"):
        return {"candidates": 0, "kept": 0, "blocked": {}, "killed": bool(learn._meta_get(conn, "ml_kill"))}
    return shadow_cycle(conn, now, model, config.STRAT_ML, model["version"])


# ---------------- analytics ----------------
def analytics_block(conn, now=None):
    now = int(now or time.time())
    ch = learn._meta_get(conn, "challenger_ml")
    last = conn.execute("SELECT * FROM challenger_runs WHERE kind='ml' ORDER BY cutoff DESC LIMIT 1").fetchone()
    fr = forward_records(conn, None)
    out = {
        "model": None,
        "oos": None,
        "forward": None,
        "skipped": None,
        "killSwitch": learn._meta_get(conn, "ml_kill"),
        "events": (learn._meta_get(conn, "ml_events") or [])[-10:],
        "featuresHash": FEATURES_HASH,
        "features": FEATURES,
        "guardrails": {
            "maxPerDay": guardrails.MAX_PER_DAY,
            "maxCostR": guardrails.MAX_COST_R,
            "killWindow": guardrails.KILL_WINDOW,
            "killAvgR": guardrails.KILL_AVG_R,
            "note": "Enforced outside the model. The model can never override them.",
        },
        "evidence": {
            "oosTrades": 0,
            "target": RULES_ML["min_oos_trades"],
            "label": f"ML challenger: collecting evidence (0/{RULES_ML['min_oos_trades']} OOS kept trades)",
        },
    }
    if last:
        m = json.loads(last["metrics"])
        o = m.get("oos") or {}
        n_oos = (o.get("kept") or {}).get("trades", 0)
        out["model"] = {
            **(m.get("model") or {}),
            "cutoff": learn._iso(last["cutoff"]),
            "dataHash": last["data_hash"],
            "status": m.get("status"),
            "active": bool(ch),
            "dataNote": m.get("dataNote"),
        }
        out["oos"] = {
            "kept": o.get("kept"),
            "base": o.get("base"),
            "skipped": o.get("skipped"),
            "diffR": o.get("diff"),
            "pPaired": o.get("p_paired"),
            "pAbs": o.get("p_abs"),
            "vsRandom": o.get("random"),
            "calibration": o.get("calibration"),
            "lift": o.get("lift"),
            "trainedMonths": m.get("trainedMonths"),
            "untrainedMonths": m.get("untrainedMonths"),
            "guardrailBlocks": m.get("guardrailBlocks"),
        }
        out["evidence"] = {
            "oosTrades": n_oos,
            "target": RULES_ML["min_oos_trades"],
            "reached": n_oos >= RULES_ML["min_oos_trades"],
            "excludedMonths": m.get("untrainedMonths"),
            "trainedMonths": m.get("trainedMonths"),
            "label": (
                f"ML challenger: collecting evidence ({n_oos}/{RULES_ML['min_oos_trades']} OOS kept trades)"
                if n_oos < RULES_ML["min_oos_trades"]
                else f"ML challenger: {n_oos} OOS kept trades, enough for rule a'"
            ),
        }
    out["forward"] = {
        "kept": learn.row_metrics(fr["kept"]),
        "base": learn.row_metrics(fr["base"]),
        "windowStart": learn._iso(fr["windowStart"]),
    }
    sk = fr["skipped"]
    out["skipped"] = {
        **learn.row_metrics(sk),
        "whatTheyDid": (
            "the model skipped "
            + str(len(sk))
            + " candidate(s); they returned an average of "
            + str(learn._avg(sk))
            + "R"
            if sk
            else "no skipped candidate has closed yet"
        ),
        "note": "Candidates the model did not keep. If they lose more than the kept trades, the filter is working.",
    }
    return out


def learn_ml_lift_criterion():
    return LIFT_CRITERION


def write_report(res, path):
    """Markdown report of one ML retrain (the first real 2020+ run is the first meaningful result)."""
    o = res.get("oos") or {}
    m = res.get("model") or {}
    L = [
        f"# ML meta-label challenger report, cutoff {learn._iso(res['cutoff'])}",
        "",
        *([f"**{note['label']}**: {note['text']}", ""] if (note := dq.data_note(res["cutoff"])) else []),
        (
            f"- status: {res['status']}; candidates: {res.get('candidates')}; months: {len(res.get('months') or [])};"
            f" trained months: {res.get('trainedMonths')}; excluded (untrainable) months: {res.get('untrainedMonths')}"
        ),
        f"- data hash: `{res.get('data_hash')}`; features hash: `{res.get('features_hash')}`",
        "",
        "| record | trades | avg R | hit rate | profit factor | max DD (R) |",
        "|---|---|---|---|---|---|",
    ]
    for k in ("kept", "base", "skipped"):
        x = o.get(k) or {}
        L.append(
            f"| OOS {k} | {x.get('trades', 0)} | {x.get('avg_R')} | {x.get('hit_rate')} | {x.get('profit_factor')} |"
            f" {x.get('max_dd_R')} |"
        )
    L += [
        "",
        (
            f"- kept minus base (paired by day): {o.get('diff')}, p={o.get('p_paired')} (need >= 0.05R and p <"
            f" {RULES_ML['max_p']})"
        ),
        f"- kept avg R > 0 (bootstrap p): {o.get('p_abs')} (need p < {RULES_ML['max_p']})",
        f"- random baseline: {o.get('random')}",
        f"- calibration (OOS, unseen months): {o.get('calibration')}",
        f"- **{(o.get('lift') or {}).get('verdict', 'no lift table')}** (criterion: {learn_ml_lift_criterion()})",
        "",
        "| decile of calibrated p | rows | mean p | win rate | avg net R |",
        "|---|---|---|---|---|",
        *[
            f"| {x['decile']} | {x['n']} | {x['meanP']} | {x['winRate']} | {x['avgR']} |"
            for x in (o.get("lift") or {}).get("deciles", [])
        ],
        "",
        f"- guardrail blocks: {res.get('guardrailBlocks')}",
        f"- final model: {m}",
        "",
        "## Per-month log",
        "",
    ]
    L += [
        f"- {x['month']}: "
        + (
            f"margin {x['margin']}, candidates {x['candidates']}, kept {x['kept']}"
            if x["trained"]
            else "not trained (too few rows)"
        )
        for x in res.get("log", [])
    ]
    L += [
        "",
        (
            "Synthetic or real, the verdict is the promotion rules a', b, c, d, e in CHAMPION_CHALLENGER.md, not this"
            " table."
        ),
    ]
    import os

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    open(path, "w", encoding="utf-8").write("\n".join(L))
