"""ML meta-label challenger (Amendment 2). Synthetic data only: these test the machinery (no leakage, purge/embargo,
calibration on unseen rows,
guardrails, determinism, promotion boundaries), not any edge."""

import json, os, sqlite3, time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from tradebot import api, backtest as bt, config, db, guardrails, learn, learn_ml, ranker


def ts(y, m, d, h=0):
    return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp())


START = ts(2024, 1, 1)
CUT = ts(2025, 12, 28)  # a Sunday
DAY = 86400


def synth(seed=31, months=26):
    return bt.synthetic(
        seed=seed, months=months, informative=True, stocks=("SPY", "AAPL", "NVDA"), crypto=("BTC-USD", "ETH-USD")
    )


def signal_ds(n=2400, seed=0, hold=2 * DAY, step=3 * 3600):
    """Hand-made candidate table where the outcome really depends on `score` (so the model has something to find)."""
    rng = np.random.default_rng(seed)
    d = pd.DataFrame({f: rng.normal(0, 1, n) for f in learn_ml.FEATURES})
    d["score"] = rng.uniform(20, 100, n)
    d["cost_r"] = rng.uniform(0.01, 0.15, n)
    d["t"] = START + np.arange(n) * step
    d["closed_ts"] = d["t"] + hold
    p = 0.30 + 0.45 * (d["score"] > 60) - 1.0 * d["cost_r"]
    d["y"] = (rng.uniform(size=n) < p).astype(int)
    d["r"] = np.where(d["y"] == 1, 1.0, -1.0) + rng.normal(0, 0.1, n)
    d["ret"] = d["r"]
    d["symbol"] = "AAPL"
    d["direction"] = "long"
    d["asset_class"] = "stock"
    d["stop_pct"] = 0.01
    d["tgt_pct"] = 0.02
    d["has_stop"] = True
    d["rr"] = 2.0
    d["month"] = pd.to_datetime(d["t"], unit="s", utc=True).dt.strftime("%Y-%m")
    return d


def fake_idea(sym="AAPL", direction="long", score=60.0, cost_r=0.05, now=1_700_000_000, stop=98.0):
    return {
        "symbol": sym,
        "asset_class": config.asset_class(sym),
        "direction": direction,
        "signal": "buy" if direction == "long" else "sell",
        "score": score,
        "entry": 100.0,
        "stop": stop,
        "target": 104.0,
        "risk_reward": 2.0,
        "horizon": "1-5 days",
        "reasons": ["r"],
        "news_ids": [],
        "features": {"bar_ts": now - 3600, "price": 100.0},
        "hypothesis": "h",
        "evidence_for": [],
        "evidence_against": [],
        "data_as_of": now,
        "validation": "unvalidated",
        "risk": {"costR": cost_r},
        "model_version": config.SETUP_1H.model_version,
        "created_at": now,
        "expires_at": now + 7 * DAY,
    }


def add_idea(
    conn,
    i,
    strategy,
    version,
    r=1.0,
    created=1000,
    closed=2000,
    status="hit_target",
    symbol="AAPL",
    p_take=None,
    ml_kept=None,
):
    conn.execute(
        "INSERT INTO"
        " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,filled_at,status,exit_price,closed_at,return_pct,r_multiple,strategy,p_take,ml_kept)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            i,
            symbol,
            "stock",
            "long",
            50,
            100,
            98,
            104,
            2,
            "h",
            "[]",
            "[]",
            "{}",
            version,
            created,
            9999999999,
            created + 1,
            status,
            100,
            closed,
            r,
            r,
            strategy,
            p_take,
            ml_kept,
        ),
    )


MODEL = {"model": "x", "calibrator": {"type": "const", "p": 0.5}, "margin": 0.0, "version": "rules-v1.3-ml-20240101"}


# ---------- frozen design ----------
def test_pre_registered_model_features_and_grid_are_frozen():
    assert learn_ml.FEATURES == [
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
    assert (
        learn_ml.FEATURES_HASH == "4f93b43e8b4ccd70b300a9b0e9705809bc7b8b2bc9f6f8d2d50f879eafe3a4a7"
        and learn_ml.feature_hash_ok()
    )
    assert not any(
        "news" in f or "headline" in f or "sentiment" in f for f in learn_ml.FEATURES
    )  # no news features until a later amendment
    P = learn_ml.LGB_PARAMS
    assert (
        P["num_leaves"] <= 15
        and P["min_data_in_leaf"] >= 50
        and P["max_depth"] == 4
        and P["feature_fraction"] == 0.7
        and P["seed"] == 7
        and P["num_threads"] == 1
    )
    assert learn_ml.MAX_TREES <= 300 and learn_ml.MARGINS == [0.0, 0.05, 0.10] and learn_ml.EMBARGO_S == 7 * DAY
    assert [f for f, m in zip(learn_ml.FEATURES, P["monotone_constraints"]) if m] == ["cost_r"] and P[
        "monotone_constraints"
    ][learn_ml.FEATURES.index("cost_r")] == -1
    assert learn_ml.RULES_ML == {"min_oos_trades": 200, "min_diff_r": 0.05, "max_p": 0.025, "min_shadow_trades": 30}
    assert learn.RULES["max_p_a"] == 0.025  # param challenger rule (a) also uses the Bonferroni p


def test_ml_frame_features_are_causal():
    conn = synth()
    df = pd.read_sql_query(
        "SELECT ts,open,high,low,close,volume FROM candles WHERE symbol='AAPL' AND timeframe='1h' ORDER BY ts", conn
    )
    ref = pd.read_sql_query(
        "SELECT ts,open,high,low,close,volume FROM candles WHERE symbol='SPY' AND timeframe='1h' ORDER BY ts", conn
    )
    full = learn_ml.ml_frame(df, ref)
    k = len(df) - 400
    cut_ts = int(df["ts"].iloc[k])
    short = learn_ml.ml_frame(df.iloc[: k + 1], ref[ref["ts"] <= cut_ts])
    pd.testing.assert_frame_equal(full.iloc[: k + 1], short)  # rows up to k never see anything after k
    bent = df.copy()
    bent.loc[k + 1 :, ["open", "high", "low", "close"]] *= 9
    pd.testing.assert_frame_equal(full.iloc[: k + 1], learn_ml.ml_frame(bent, ref).iloc[: k + 1])
    assert full["regime"].dropna().isin([0.0, 1.0]).all()


# ---------- purge + embargo ----------
def test_purged_split_removes_overlapping_and_embargoed_rows():
    E = learn_ml.EMBARGO_S
    fs, fe = 100 * DAY, 130 * DAY
    d = pd.DataFrame(
        {
            "t": [10 * DAY, 80 * DAY, 92 * DAY, 99 * DAY, 120 * DAY, 131 * DAY, 136 * DAY, 140 * DAY],
            "closed_ts": [12 * DAY, 83 * DAY, fs - E - 1, fs - E, fs + 5 * DAY, 133 * DAY, 138 * DAY, 142 * DAY],
            "symbol": "A",
        }
    )
    tr = learn_ml.purged_split(d, fs, fe, E, forward_only=True)
    assert tr["t"].tolist() == [
        10 * DAY,
        80 * DAY,
        92 * DAY,
    ]  # closed_ts == fold_start - embargo is already too close; nothing after the fold
    assert (tr["closed_ts"] < fs - E).all()
    both = learn_ml.purged_split(d, fs, fe, E, forward_only=False)
    assert both["t"].tolist() == [
        10 * DAY,
        80 * DAY,
        92 * DAY,
        140 * DAY,
    ]  # 131d and 136d fall inside the embargo after the fold end (130d + 7d)
    assert not ((both["t"] >= fs - E) & (both["t"] < fe + E)).any() or (both["closed_ts"] < fs - E).all()


def test_walk_forward_never_trains_on_a_row_whose_outcome_is_known_after_the_test_month_opens():
    ds = signal_ds(1500)
    ms, me = learn_ml._month_bounds("2024-04")
    tr = learn_ml.purged_split(ds, ms, me)
    assert len(tr) and tr["closed_ts"].max() < ms - learn_ml.EMBARGO_S and tr["t"].max() < ms


# ---------- model fitting, calibration on unseen rows ----------
def test_calibration_and_threshold_use_only_rows_the_trees_never_saw():
    ds = signal_ds(3000, hold=3 * DAY)
    m = learn_ml.fit_model(ds)
    sp = {k: ds.loc[v] for k, v in m["_split"].items()}
    ids = {k: set(v) for k, v in m["_split"].items()}
    assert ids["fit"].isdisjoint(ids["val"]) and ids["fit"].isdisjoint(ids["cal"]) and ids["val"].isdisjoint(ids["cal"])
    assert (
        sp["fit"]["t"].max() < sp["val"]["t"].min() <= sp["val"]["t"].max() < sp["cal"]["t"].min()
    )  # chronological blocks
    assert (
        sp["fit"]["closed_ts"].max() < sp["val"]["t"].min() - learn_ml.EMBARGO_S
    )  # purged + embargoed against the next block
    assert sp["val"]["closed_ts"].max() < sp["cal"]["t"].min() - learn_ml.EMBARGO_S
    assert m["n_cal"] == len(sp["cal"]) and m["calibration"] == "isotonic" and m["cal_kept"] >= learn_ml.MIN_KEPT_CAL
    raw = learn_ml.raw_predict(m, sp["cal"])  # the stored calibrator is exactly the fit on the calibration block
    assert m["calibrator"] == learn_ml.fit_calibrator(raw, sp["cal"]["y"].values)
    assert m["margin"] in learn_ml.MARGINS


def test_platt_is_used_below_500_calibration_rows_and_model_learns_the_signal_monotonically():
    ds = signal_ds(1500, seed=1)
    m = learn_ml.fit_model(ds)
    assert m["calibration"] == "platt" and m["n_cal"] < learn_ml.ISO_MIN
    hi, lo = ds.iloc[:300].copy(), ds.iloc[:300].copy()
    hi["score"], lo["score"] = 90.0, 30.0
    assert learn_ml.predict(m, hi).mean() > learn_ml.predict(m, lo).mean() + 0.1
    g = ds.iloc[:1].copy()
    g = pd.concat([g] * 15, ignore_index=True)
    g["cost_r"] = np.linspace(0.01, 0.15, 15)
    p = learn_ml.predict(m, g)
    assert (np.diff(p) <= 1e-9).all()  # monotone: cost/R up => p(take) down
    assert ((p >= 0) & (p <= 1)).all()


def test_too_little_data_trains_nothing():
    assert learn_ml.fit_model(signal_ds(200)) is None


def test_fit_is_deterministic():
    ds = signal_ds(2000, seed=3)
    a, b = learn_ml.fit_model(ds), learn_ml.fit_model(ds)
    assert (
        a["model"] == b["model"]
        and a["calibrator"] == b["calibrator"]
        and a["margin"] == b["margin"]
        and a["importances"] == b["importances"]
    )


# ---------- retrain: leakage, determinism ----------
def test_retrain_reads_nothing_at_or_after_the_cutoff_and_is_deterministic():
    clean, dirty, full = synth(), synth(), synth()
    clean.execute("DELETE FROM candles WHERE ts>=?", (CUT,))
    clean.commit()
    dirty.execute(
        "UPDATE candles SET open=open*9, high=high*9, low=low*9, close=close*9, volume=volume*9 WHERE ts>=?", (CUT,)
    )
    dirty.commit()
    a, b, c, d = (learn_ml.retrain(x, CUT, start_ts=START) for x in (clean, dirty, full, full))
    assert a["status"] == "ok" and a["candidates"] > 200
    for k in ("data_hash", "candidates", "months", "oos", "model", "log"):
        assert a[k] == b[k] == c[k] == d[k], k
    assert (
        a["_final"]["model"] == b["_final"]["model"] == c["_final"]["model"] == d["_final"]["model"]
    )  # the stored model text is byte-identical
    bars, _ = learn.load_before(full, CUT, 800)
    assert max(int(df["ts"].iloc[-1]) + 3600 for df in bars.values()) <= CUT
    ds = learn_ml.build_dataset(bars)
    assert ds["closed_ts"].max() <= CUT and ds["t"].max() < CUT  # every label resolved inside the data


def test_retrain_needs_more_than_12_months_and_marks_untrained_months():
    conn = bt.synthetic(seed=2, months=8, informative=True, stocks=("AAPL",), crypto=("BTC-USD",))
    assert learn_ml.retrain(conn, ts(2024, 8, 25), start_ts=START)["status"] == "insufficient_data"


# ---------- guardrails override the model ----------
@pytest.mark.parametrize(
    "kw,why",
    [
        ({"cost_r": 0.16, "has_stop": True, "kept_today": 0, "recent_r": []}, "cost gate"),
        ({"cost_r": 0.05, "has_stop": False, "kept_today": 0, "recent_r": []}, "no stop"),
        ({"cost_r": 0.05, "has_stop": True, "kept_today": 5, "recent_r": []}, "daily cap"),
        ({"cost_r": 0.05, "has_stop": True, "kept_today": 0, "recent_r": [-0.6] * 20}, "kill switch"),
        ({"cost_r": None, "has_stop": True, "kept_today": 0, "recent_r": []}, "cost gate"),
    ],
)
def test_guardrails_block_even_when_the_model_is_certain(kw, why):
    assert guardrails.allow(p_take=1.0, **kw) == (False, why)
    assert (
        guardrails.allow(cost_r=0.15, has_stop=True, kept_today=4, recent_r=[-0.5] * 20 + [0.4], p_take=0.0)[0] is True
    )  # edges: 0.15 ok, 4 today ok, rolling avg exactly -0.5 ok


def test_kill_switch_window_and_threshold():
    assert not guardrails.kill_switch_tripped([-1.0] * 19)  # needs a full window
    assert guardrails.kill_switch_tripped([-1.0] * 20) and not guardrails.kill_switch_tripped([-0.5] * 20)
    assert not guardrails.kill_switch_tripped([-9.0] * 10 + [1.0] * 20)  # only the last 20 count


def test_apply_stream_caps_the_day_and_blocks_costly_candidates():
    d0 = ts(2025, 3, 3, 14)
    rows = [{"t": d0 + k * 600, "closed_ts": d0 + DAY, "r": 1.0, "cost_r": 0.05, "symbol": f"S{k}"} for k in range(8)]
    rows.append({"t": d0 + 90, "closed_ts": d0 + DAY, "r": 1.0, "cost_r": 0.30, "symbol": "COSTLY"})
    acc, blocked = guardrails.apply_stream(rows)
    assert len(acc) == 5 and blocked == {"daily cap": 3, "cost gate": 1} and all(x["symbol"] != "COSTLY" for x in acc)
    later = [{**rows[0], "t": d0 + DAY + 10, "symbol": "NEXTDAY"}]
    assert len(guardrails.apply_stream(rows + later)[0]) == 6  # the cap resets on the next UTC day


def test_shadow_cycle_applies_guardrails_after_the_model(tmp_path):
    conn = db.connect(":memory:")
    now = ts(2025, 5, 5, 15)
    syms = ["AAPL", "NVDA", "MSFT", "TSLA", "AMZN", "META", "AMD", "GOOGL"]
    scored = [(fake_idea(s, "long", 90 - k, 0.05, now), 0.99) for k, s in enumerate(syms)] + [
        (fake_idea("QQQQ", "long", 5, 0.30, now), 0.99),
        (fake_idea("LOWP", "long", 1, 0.05, now), 0.1),
    ]
    n = learn_ml.shadow_cycle(conn, now, {**MODEL, "margin": 0.0}, config.STRAT_ML, "rules-v1.3-ml-x", scored=scored)
    assert n["candidates"] == 10 and n["kept"] == 5 and n["blocked"] == {"daily cap": 3, "cost gate": 1}
    rows = {
        r["symbol"]: r
        for r in conn.execute(
            "SELECT symbol, strategy, p_take, ml_kept FROM ideas WHERE strategy=?", (config.STRAT_ML_ALL,)
        )
    }
    assert (
        rows["AAPL"]["ml_kept"] == 1
        and rows["GOOGL"]["ml_kept"] == 0
        and rows["LOWP"]["ml_kept"] == 0
        and rows["QQQQ"]["ml_kept"] == 0
        and rows["AAPL"]["p_take"] == 0.99
    )
    assert conn.execute("SELECT COUNT(*) c FROM ideas WHERE strategy=?", (config.STRAT_ML,)).fetchone()["c"] == 5
    again = learn_ml.shadow_cycle(
        conn, now + 60, {**MODEL, "margin": 0.0}, config.STRAT_ML, "rules-v1.3-ml-x", scored=scored
    )
    assert again["kept"] == 0  # deduped, and the day is already full


def test_shadow_kill_switch_stops_the_model_and_is_logged():
    conn = db.connect(":memory:")
    now = ts(2025, 5, 5, 15)
    for k in range(20):
        add_idea(
            conn,
            f"k{k}",
            config.STRAT_ML,
            "rules-v1.3-ml-x",
            r=-1.0,
            created=now - 20 * DAY + k,
            closed=now - 10 * DAY + k,
        )
    n = learn_ml.shadow_cycle(
        conn,
        now,
        {**MODEL, "margin": 0.0},
        config.STRAT_ML,
        "rules-v1.3-ml-x",
        scored=[(fake_idea("NVDA", "long", 90, 0.05, now), 0.99)],
    )
    assert n["kept"] == 0 and n["blocked"] == {"kill switch": 1}
    assert learn._meta_get(conn, "ml_kill")["avgR"] == -1.0 and any(
        "kill switch" in e["event"] for e in learn._meta_get(conn, "ml_events")
    )
    assert learn_ml.run_strategies_ml(conn, now) == {
        "candidates": 0,
        "kept": 0,
        "blocked": {},
    }  # no active challenger_ml
    # a new model resets the kill switch
    learn_ml.run_cutoff(
        conn,
        CUT,
        now=now,
        retrain_fn=lambda c, cut, **k: {
            "status": "insufficient_data",
            "cutoff": cut,
            "data_hash": "h",
            "params": None,
            "oos": {},
            "model": None,
        },
    )
    assert learn._meta_get(conn, "ml_kill") is None


# ---------- rules a', b, c, d, e ----------
BASE = dict(
    oos_trades=200,
    oos_diff=0.05,
    p_paired=0.0249,
    avg_r_kept=0.1,
    random_avg_r=0.0,
    p_random=0.0249,
    p_abs=0.0249,
    shadow_trades=30,
    shadow_avg_r_kept=0.1,
    shadow_avg_r_base=0.1,
    differs=True,
)


def test_ml_rules_pass_exactly_at_the_thresholds():
    ok, checks = learn_ml.evaluate_rules_ml(BASE)
    assert ok and set(checks) == {"a", "b", "c", "d", "e"} and all(v["pass"] for v in checks.values())


@pytest.mark.parametrize(
    "change,rule",
    [
        ({"oos_trades": 199}, "a"),
        ({"oos_diff": 0.049}, "a"),
        ({"p_paired": 0.025}, "a"),
        ({"p_paired": None}, "a"),
        ({"p_random": 0.025}, "b"),
        ({"avg_r_kept": 0.0, "p_abs": 0.01}, "b"),
        ({"random_avg_r": None}, "b"),
        ({"shadow_trades": 29}, "c"),
        ({"shadow_avg_r_kept": 0.09}, "c"),
        ({"shadow_avg_r_base": None}, "c"),
        ({"differs": False}, "d"),
        ({"avg_r_kept": 0.0, "random_avg_r": -0.1}, "e"),
        ({"avg_r_kept": -0.05, "random_avg_r": -0.1}, "e"),
        ({"p_abs": 0.025}, "e"),
        ({"p_abs": None}, "e"),
    ],
)
def test_each_ml_rule_blocks_on_its_own(change, rule):
    ok, checks = learn_ml.evaluate_rules_ml({**BASE, **change})
    assert not ok and not checks[rule]["pass"]
    assert [k for k, v in checks.items() if not v["pass"]] == [rule] or rule in (
        "b",
        "e",
    )  # b and e share avg_r_kept, so one change can fail both


def test_a_filter_that_only_loses_less_is_not_promoted():
    ok, checks = learn_ml.evaluate_rules_ml({**BASE, "avg_r_kept": -0.02, "oos_diff": 0.08, "random_avg_r": -0.2})
    assert (
        checks["a"]["pass"] and checks["b"]["pass"] and not checks["e"]["pass"] and not ok
    )  # beats the base and random, still loses money net


def fake_res(**over):
    res = {
        "status": "ok",
        "kind": "ml",
        "cutoff": CUT,
        "data_hash": "h",
        "data_asof": {},
        "params": {"kind": "ml", "version": "rules-v1.3-ml-20251228", "margin": 0.10},
        "model": {"version": "rules-v1.3-ml-20251228", "margin": 0.10, "usable": True},
        "oos": {
            "kept": {"trades": 260, "avg_R": 0.12},
            "base": {"trades": 900, "avg_R": 0.0},
            "skipped": {"trades": 640},
            "diff": 0.12,
            "p_paired": 0.01,
            "p_abs": 0.01,
            "random": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": 0.01},
        },
    }
    res.update(over)
    return res


def forward(conn, n_kept=30, r_kept=0.2, n_base=60, r_base=0.0, created=1000, closed=2000):
    for k in range(n_kept):
        add_idea(
            conn,
            f"fk{k}",
            config.STRAT_ML,
            "rules-v1.3-ml-x",
            r=r_kept,
            created=created,
            closed=closed,
            p_take=0.7,
            ml_kept=1,
        )
    for k in range(n_base):
        add_idea(
            conn,
            f"fb{k}",
            config.STRAT_ML_ALL,
            config_base(),
            r=r_base,
            created=created + 1,
            closed=closed,
            p_take=0.4 if k >= n_kept else 0.7,
            ml_kept=int(k < n_kept),
        )


def config_base():
    return learn_ml.CAND_VERSION


def test_ml_promotion_needs_the_forward_record_and_logs_every_number():
    conn = db.connect(":memory:")
    d = learn_ml.promote(conn, CUT, 1, fake_res(), now=CUT)
    assert (
        d["promoted"] is False
        and d["checks"]["c"]["shadowTrades"] == 0
        and d["checks"]["a"]["pass"]
        and d["checks"]["e"]["pass"]
    )
    row = conn.execute("SELECT * FROM promotions WHERE cutoff=? AND kind='ml'", (CUT,)).fetchone()
    logged = json.loads(row["decision"])
    assert (
        row["promoted"] == 0
        and logged["checks"]["a"]["oosTrades"] == 260
        and logged["checks"]["e"]["pAbs"] == 0.01
        and logged["checks"]["b"]["randomAvgR"] == 0.0
    )


def test_promotion_makes_the_ml_filter_champion_and_the_dashboard_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    forward(conn)
    assert learn.champion_info(conn)["label"] == "Price + news rules"
    d = learn_ml.promote(conn, CUT, 4, fake_res(), now=CUT)
    assert (
        d["promoted"]
        and d["championAfter"]["version"] == "rules-v1.4-ml"
        and d["championAfter"]["description"] == "Price rules + ML filter"
    )
    assert (
        learn.champion_at(conn, CUT + 86399)["version"] == config.SETUP_1H.model_version
    )  # live Monday 00:00 UTC, not before
    new = learn.champion_at(conn, CUT + 86400)
    assert (
        new["kind"] == "ml"
        and new["margin"] == 0.10
        and new["model_version"] == "rules-v1.3-ml-20251228"
        and new["params"]["use_news"] is False
    )
    info = learn.champion_info(conn, CUT + 2 * 86400)
    assert (
        info["kind"] == "ml"
        and info["label"] == "Price rules + ML filter"
        and "News is not used" in info["description"]
    )
    sh = json.loads(conn.execute("SELECT value FROM meta WHERE key='shadows'").fetchone()["value"])
    assert (
        sh[0]["params"] == config.CHAMPION_V13 and sh[0]["until"] == CUT + 86400 + 14 * 86400
    )  # old rules champion shadows for 2 weeks
    monkeypatch.setattr(time, "time", lambda: CUT + 2 * 86400)
    c = TestClient(api.app)
    assert c.get("/api/feed").json()["champion"]["label"] == "Price rules + ML filter"
    assert c.get("/api/analytics").json()["championInfo"]["kind"] == "ml"
    # the system record keeps counting across the switch
    add_idea(conn, "m1", config.STRAT_CHAMPION, "rules-v1.4-ml", r=0.5)
    add_idea(conn, "m2", config.STRAT_CHAMPION, config.SETUP_1H.model_version, r=0.5)
    conn.commit()
    assert learn.system_record(conn, CUT)["metrics"]["trades"] == 2


def test_only_one_promotion_per_week_across_both_challengers():
    conn = db.connect(":memory:")
    forward(conn)
    p = {"news_w": 0.5, "min_score": 35.0, "stop_mult": 1.25}
    for k in range(40):
        add_idea(conn, f"c{k}", config.STRAT_CHAMPION, config.SETUP_1H.model_version, r=0.0, created=1001, closed=2000)
    for k in range(30):
        add_idea(conn, f"p{k}", config.STRAT_CHALLENGER, learn.shadow_version(p), r=0.3, created=1000, closed=2000)
    param = {
        "status": "ok",
        "cutoff": CUT,
        "data_hash": "h",
        "params": p,
        "key": "x",
        "differs": True,
        "oos": {
            "challenger": {"trades": 250, "avg_R": 0.12},
            "champion": {"trades": 240, "avg_R": 0.02},
            "diff": 0.1,
            "p_paired": 0.01,
            "random": {"random_avg_R": -0.01, "random_p95": 0.05, "p_value": 0.01},
        },
    }
    assert learn.promote(conn, CUT, 1, param, now=CUT)["promoted"]
    d = learn_ml.promote(conn, CUT, 2, fake_res(), now=CUT)
    assert not d["promoted"] and d["reason"] == "blocked: one promotion per week"


def test_unusable_or_missing_model_never_promotes():
    conn = db.connect(":memory:")
    assert not learn_ml.promote(conn, CUT, 1, fake_res(status="insufficient_data", model=None, params=None), now=CUT)[
        "promoted"
    ]
    assert (
        "keeps no candidate"
        in learn_ml.promote(
            conn, CUT + 7 * DAY, 2, fake_res(model={"version": "v", "usable": False}, params=None), now=CUT
        )["reason"]
    )


# ---------- weekly cycle ----------
def test_weekly_job_runs_the_param_and_the_ml_challenger_and_is_idempotent():
    conn = db.connect(":memory:")
    calls = []

    def p_retrain(c, cutoff, **k):
        calls.append(("param", cutoff))
        return {"status": "insufficient_data", "cutoff": cutoff, "data_hash": "h", "params": None, "data_asof": {}}

    def m_retrain(c, cutoff, **k):
        calls.append(("ml", cutoff))
        return {
            "status": "insufficient_data",
            "kind": "ml",
            "cutoff": cutoff,
            "data_hash": "h",
            "params": None,
            "oos": {},
            "model": None,
        }

    wed = ts(2025, 12, 31, 12)
    out = learn.weekly_job(conn, wed, ml=True, ml_kw={"retrain_fn": m_retrain}, retrain_fn=p_retrain)
    assert [(e.get("kind", "param"), e["cutoff"]) for e in out] == [("param", CUT), ("ml", CUT)] and calls == [
        ("param", CUT),
        ("ml", CUT),
    ]
    assert learn.weekly_job(conn, wed + 60, ml=True, ml_kw={"retrain_fn": m_retrain}, retrain_fn=p_retrain) == []
    kinds = {r["kind"] for r in conn.execute("SELECT kind FROM challenger_runs")}
    assert kinds == {"param", "ml"} and conn.execute("SELECT COUNT(*) c FROM promotions").fetchone()["c"] == 2


def test_run_cutoff_stores_the_model_and_activates_the_shadow():
    conn = synth()
    res = learn_ml.run_cutoff(conn, CUT, now=CUT + 5, start_ts=START)
    row = conn.execute("SELECT * FROM challenger_runs WHERE cutoff=? AND kind='ml'", (CUT,)).fetchone()
    m = json.loads(row["metrics"])
    assert (
        res["status"] == "ok"
        and len(row["data_hash"]) == 64
        and m["features_hash"] == learn_ml.FEATURES_HASH
        and m["oos"]["calibration"]["brier"] is not None
    )
    assert learn_ml.run_cutoff(conn, CUT, now=CUT + 9, start_ts=START) is None
    stored = learn_ml.load_model(conn, cutoff=CUT)
    assert (
        stored and stored["features_hash"] == learn_ml.FEATURES_HASH and stored["version"] == "rules-v1.3-ml-20251228"
    )
    assert "_final" not in m and "model" not in json.dumps(m.get("model", {})).replace(
        '"model"', ""
    )  # model text lives in ml_models, not in the run metrics
    ch = learn._meta_get(conn, "challenger_ml")
    assert (ch is None) == (stored["margin"] is None)


# ---------- ML champion in the live cycle ----------
def _champion_ml(conn):
    conn.execute(
        "INSERT INTO ml_models(cutoff,version,features_hash,data_hash,threshold,model,calibrator,meta,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (
            CUT,
            "rules-v1.3-ml-20251228",
            learn_ml.FEATURES_HASH,
            "h",
            0.10,
            "m",
            json.dumps({"type": "const", "p": 0.5}),
            "{}",
            CUT,
        ),
    )
    h = learn.champion_history(conn)
    h.append(
        {
            "version": "rules-v1.4-ml",
            "kind": "ml",
            "params": {**config.CHAMPION_V13, "news_w": 0.0, "use_news": False},
            "model_version": "rules-v1.3-ml-20251228",
            "model_cutoff": CUT,
            "margin": 0.10,
            "from_ts": CUT + 86400,
        }
    )
    learn._meta_set(conn, "champion_history", h)
    conn.commit()


def test_ml_champion_ideas_are_tagged_and_the_shadow_candidates_logged(monkeypatch):
    conn = db.connect(":memory:")
    _champion_ml(conn)
    now = CUT + 3 * 86400
    scored = [(fake_idea("AAPL", "long", 80, 0.05, now), 0.9), (fake_idea("NVDA", "long", 70, 0.05, now), 0.3)]
    monkeypatch.setattr(learn_ml, "score_candidates", lambda c, n, m: (scored, []))
    n = learn.run_strategies(conn, now)
    assert n["champion"] == 1 and n["all_candidates"] == 2
    ch = conn.execute(
        "SELECT symbol, model_version, strategy FROM ideas WHERE strategy=?", (config.STRAT_CHAMPION,)
    ).fetchall()
    assert [(r["symbol"], r["model_version"]) for r in ch] == [("AAPL", "rules-v1.4-ml")]
    assert (
        conn.execute("SELECT COUNT(*) c FROM ideas WHERE strategy=? AND ml_kept=0", (config.STRAT_ML_ALL,)).fetchone()[
            "c"
        ]
        == 1
    )


def test_ml_champion_falls_back_to_the_rules_champion_when_the_kill_switch_trips(monkeypatch):
    conn = db.connect(":memory:")
    _champion_ml(conn)
    now = CUT + 10 * 86400
    for k in range(20):
        add_idea(
            conn,
            f"x{k}",
            config.STRAT_CHAMPION,
            "rules-v1.4-ml",
            r=-1.0,
            created=CUT + 86400 + k,
            closed=CUT + 2 * 86400 + k,
        )
    monkeypatch.setattr(
        learn_ml,
        "score_candidates",
        lambda c, n, m: pytest.fail("the ML champion must not score after the kill switch"),
    )
    monkeypatch.setattr(ranker, "rank_all", lambda *a, **k: ([], []))
    monkeypatch.setattr(ranker, "rank_spike", lambda *a, **k: [])
    learn.run_strategies(conn, now)
    back = learn.champion_at(conn, now)
    assert (
        back["version"] == config.SETUP_1H.model_version
        and back.get("kind", "rules") == "rules"
        and back["reason"] == "ML kill switch"
    )
    assert any("reverted" in e["event"] for e in learn._meta_get(conn, "ml_events"))
    assert learn.champion_info(conn, now)["kind"] == "rules"


# ---------- analytics, migration ----------
def test_analytics_card_shows_evidence_calibration_skipped_trades_and_guardrails(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    c = TestClient(api.app)
    a = c.get("/api/analytics").json()["challengerMl"]
    assert (
        a["evidence"]["label"] == "ML challenger: collecting evidence (0/200 OOS kept trades)"
        and a["model"] is None
        and a["guardrails"]["maxPerDay"] == 5
    )
    learn_ml.run_cutoff(
        conn,
        CUT,
        now=CUT + 1,
        retrain_fn=lambda cc, cut, **k: fake_res(
            oos={
                "kept": {"trades": 41, "avg_R": 0.1},
                "base": {"trades": 300, "avg_R": 0.0},
                "skipped": {"trades": 259, "avg_R": -0.02},
                "calibration": {"brier": 0.24, "bins": []},
            }
        ),
    )
    forward(conn, n_kept=5, r_kept=0.4, n_base=25, r_base=-0.2)
    conn.commit()
    a = c.get("/api/analytics").json()["challengerMl"]
    assert (
        a["evidence"]["label"] == "ML challenger: collecting evidence (41/200 OOS kept trades)"
        and a["oos"]["calibration"]["brier"] == 0.24
        and a["featuresHash"] == learn_ml.FEATURES_HASH
    )
    assert (
        a["forward"]["kept"]["trades"] == 5
        and a["forward"]["kept"]["avgR"] == 0.4
        and a["forward"]["base"]["trades"] == 25
    )
    assert (
        a["skipped"]["trades"] == 20
        and a["skipped"]["avgR"] == -0.2
        and "skipped 20 candidate(s)" in a["skipped"]["whatTheyDid"]
    )


def test_old_databases_are_migrated(tmp_path):
    p = str(tmp_path / "old.db")
    raw = sqlite3.connect(p)
    head = (
        db.SCHEMA[: db.SCHEMA.index("CREATE TABLE IF NOT EXISTS challenger_runs(")]
        .replace(" p_take REAL, ml_kept INTEGER,", "")
        .replace("DEFAULT 'champion'", "DEFAULT 'news+price'")
    )
    raw.executescript(
        head
        + """CREATE TABLE challenger_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, cutoff INTEGER UNIQUE, data_hash TEXT, params TEXT, metrics TEXT, created_at INTEGER);
      CREATE TABLE promotions(cutoff INTEGER PRIMARY KEY, run_id INTEGER, promoted INTEGER, decision TEXT, created_at INTEGER);
      INSERT INTO challenger_runs(cutoff,data_hash,params,metrics,created_at) VALUES(100,'h','null','{}',1);
      INSERT INTO promotions VALUES(100,1,0,'{}',1);
      INSERT INTO ideas(id,symbol,asset_class,direction,strategy) VALUES('a','X','stock','long','news+price');"""
    )
    raw.commit()
    raw.close()
    conn = db.connect(p)
    assert (
        {"p_take", "ml_kept"} <= set(db._cols(conn, "ideas"))
        and "kind" in db._cols(conn, "challenger_runs")
        and "kind" in db._cols(conn, "promotions")
    )
    assert (
        conn.execute("SELECT kind FROM challenger_runs").fetchone()["kind"] == "param"
        and conn.execute("SELECT strategy FROM ideas").fetchone()["strategy"] == "champion"
    )
    conn.execute(
        "INSERT INTO challenger_runs(cutoff,kind,data_hash,params,metrics,created_at)"
        " VALUES(100,'ml','h','null','{}',1)"
    )
    conn.commit()  # same cutoff, other kind: allowed
    assert db.connect(p)  # idempotent


def test_param_challenger_is_logged_as_paused_while_the_ml_filter_is_champion():
    conn = db.connect(":memory:")
    _champion_ml(conn)
    r = learn.run_cutoff(conn, CUT + 7 * DAY)
    assert r["status"] == "paused" and r["decision"]["reason"].startswith("paused (ML champion)") and not r["promoted"]
    assert learn.scorecard(conn, CUT + 8 * DAY)["lastRun"]["status"] == "paused"


def test_card_reports_excluded_months_and_the_report_is_written(tmp_path):
    conn = synth()
    res = learn_ml.retrain(conn, CUT, start_ts=START)
    res.pop("_final", None)
    path = tmp_path / "r" / "ml.md"
    learn_ml.write_report(res, str(path))
    txt = path.read_text()
    assert "excluded (untrainable) months" in txt and "OOS kept" in txt and res["data_hash"] in txt
    learn_ml.run_cutoff(
        conn, CUT, now=CUT + 1, retrain_fn=lambda c, cut, **k: fake_res(untrainedMonths=3, trainedMonths=9)
    )
    a = learn_ml.analytics_block(conn)
    assert a["evidence"]["excludedMonths"] == 3 and a["evidence"]["trainedMonths"] == 9


# ---------- Amendment 3: decision rule, lift table ----------
def test_take_rule_is_expected_r_positive_per_candidate():
    # p * RR - (1 - p) - costR > m  <=>  p > (1 + costR + m) / (1 + RR)
    thr = (1 + 0.05 + 0.10) / (1 + 2.0)
    assert not learn_ml.take_mask(thr, 0.05, 2.0, 0.10) and learn_ml.take_mask(
        thr + 1e-9, 0.05, 2.0, 0.10
    )  # strictly greater
    p = np.array([0.30, 0.50])
    assert learn_ml.take_mask(p, 0.05, 2.0, 0.0).tolist() == [False, True]
    assert learn_ml.take_mask(0.5, [0.05, 0.60], [2.0, 2.0], 0.0).tolist() == [
        True,
        False,
    ]  # a costlier candidate needs a higher p
    assert learn_ml.take_mask(0.5, 0.05, [1.0, 3.0], 0.0).tolist() == [False, True]  # a bigger payoff needs a lower p
    assert not learn_ml.take_mask(0.99, 1.5, 1.0, 0.0)  # threshold >= 1: never take
    for m in learn_ml.MARGINS:  # EV identity
        t = (1 + 0.05 + m) / 3.0
        assert abs((t * 2.0 - (1 - t) - 0.05) - m) < 1e-12


def test_margin_is_chosen_on_the_calibration_block_with_the_per_candidate_rule():
    ds = signal_ds(3000, hold=3 * DAY)
    m = learn_ml.fit_model(ds)
    cal = ds.loc[m["_split"]["cal"]]
    p = learn_ml.predict(m, cal)
    avg = {
        g: cal["r"].values[learn_ml.take_mask(p, cal["cost_r"].values, cal["rr"].values, g)].mean()
        for g in learn_ml.MARGINS
        if learn_ml.take_mask(p, cal["cost_r"].values, cal["rr"].values, g).sum() >= learn_ml.MIN_KEPT_CAL
    }
    assert (
        m["margin"] == max(avg, key=lambda g: (avg[g], -g))
        and abs(m["cal_kept_avg_r"] - round(avg[m["margin"]], 4)) < 1e-9
    )


def test_lift_table_says_when_the_model_has_no_ranking_skill():
    rng = np.random.default_rng(0)
    p = rng.uniform(size=3000)
    skill = learn_ml.lift_table(p, (p - 0.5) * 2 + rng.normal(0, 1, 3000), p > 0.5)
    assert (
        skill["rankingSkill"]
        and skill["spearman"] >= 0.7
        and len(skill["deciles"]) == 10
        and sum(x["n"] for x in skill["deciles"]) == 3000
    )
    assert skill["deciles"][-1]["meanP"] > skill["deciles"][0]["meanP"]
    none = learn_ml.lift_table(p, rng.normal(0, 1, 3000), rng.uniform(size=3000) > 0.5)
    assert not none["rankingSkill"] and none["verdict"] == "model has no ranking skill"
    inverted = learn_ml.lift_table(p, -(p - 0.5) * 2 + rng.normal(0, 1, 3000), p > 0.5)
    assert inverted["verdict"] == "model has no ranking skill"  # anti-lift is not skill either
    assert "too few" in learn_ml.lift_table(p[:50], p[:50], p[:50] > 0.5)["verdict"]


def test_lift_table_is_in_the_report_and_on_the_card(tmp_path):
    conn = db.connect(":memory:")
    lift = learn_ml.lift_table(np.linspace(0, 1, 500), np.zeros(500), np.zeros(500))
    res = fake_res()
    res["oos"]["lift"] = lift
    res.update(cutoff=CUT, status="ok", log=[], data_hash="h", features_hash=learn_ml.FEATURES_HASH)
    learn_ml.write_report(res, str(tmp_path / "ml.md"))
    txt = (tmp_path / "ml.md").read_text()
    assert "model has no ranking skill" in txt and "| decile of calibrated p |" in txt and "Spearman" in txt
    learn_ml.run_cutoff(conn, CUT, now=CUT + 1, retrain_fn=lambda c, cut, **k: res)
    assert learn_ml.analytics_block(conn)["oos"]["lift"]["verdict"] == "model has no ranking skill"
    real = learn_ml.retrain(synth(), CUT, start_ts=START)
    assert real["oos"]["lift"]["verdict"] and "deciles" in real["oos"]["lift"]


# ---------- calibration cross-check against scikit-learn (own implementation is used at run time) ----------
def test_own_isotonic_and_platt_match_scikit_learn():
    sk = pytest.importorskip("sklearn.isotonic", exc_type=ImportError)
    rng = np.random.default_rng(42)
    for n, ties in ((900, True), (700, False), (2500, True)):
        raw = rng.uniform(0.05, 0.95, n)
        raw = np.round(raw, 2) if ties else raw
        y = (rng.uniform(size=n) < 0.2 + 0.6 * raw).astype(int)
        cal = learn_ml.fit_calibrator(raw, y) if n >= learn_ml.ISO_MIN else None
        assert cal["type"] == "isotonic"
        ref = sk.IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(raw, y)
        grid = np.concatenate([np.linspace(0, 1, 2001), raw])
        assert np.abs(learn_ml.apply_calibrator(cal, grid) - ref.predict(grid)).max() < 1e-9
        out = learn_ml.apply_calibrator(cal, grid)
        assert (
            (np.diff(learn_ml.apply_calibrator(cal, np.sort(grid))) >= -1e-12).all()
            and out.min() >= 0
            and out.max() <= 1
        )
    lm = pytest.importorskip(
        "sklearn.linear_model", exc_type=ImportError
    )  # Windows can block one of its files: the isotonic part above still runs
    for n in (150, 400):
        raw = rng.uniform(0.2, 0.8, n)
        y = (rng.uniform(size=n) < 0.1 + 0.8 * raw).astype(int)
        a, b = learn_ml._platt(learn_ml._logit(raw), y)
        cal = {"type": "platt", "a": a, "b": b}
        ref = lm.LogisticRegression(max_iter=1000).fit(learn_ml._logit(raw).reshape(-1, 1), y)
        grid = np.linspace(0.02, 0.98, 500)
        want = ref.predict_proba(learn_ml._logit(grid).reshape(-1, 1))[:, 1]
        assert np.abs(learn_ml.apply_calibrator(cal, grid) - want).max() < 1e-4
        assert learn_ml.fit_calibrator(raw, y)["type"] == "platt"  # < 500 rows: Platt
    assert learn_ml.fit_calibrator(np.array([0.2, 0.4, 0.6]), np.array([1, 1, 1])) == {"type": "const", "p": 1.0}


def test_isotonic_handles_edge_cases_without_scikit_learn():
    xs, ys = learn_ml._pav(np.array([0.1, 0.2, 0.3, 0.4]), np.array([1, 0, 1, 0]))
    assert ys.tolist() == [0.5, 0.5, 0.5, 0.5] and xs.tolist() == [0.1, 0.2, 0.3, 0.4]
    xs, ys = learn_ml._pav(
        np.array([0.3, 0.1, 0.2, 0.2]), np.array([1, 0, 0, 1])
    )  # unsorted input, tied x pooled first
    assert xs.tolist() == [0.1, 0.2, 0.3] and ys.tolist() == [0.0, 0.5, 1.0]


# ---------- history: retrain on backtest.db + live, deduped ----------
def _file_copy(src, path, keep_lo=None, keep_hi=None):
    dst = sqlite3.connect(path)
    src.backup(dst)
    if keep_lo is not None:
        dst.execute("DELETE FROM candles WHERE ts<?", (keep_lo,))
        dst.execute("DELETE FROM news WHERE published_at<?", (keep_lo,))
    if keep_hi is not None:
        dst.execute("DELETE FROM candles WHERE ts>=?", (keep_hi,))
        dst.execute("DELETE FROM news WHERE published_at>=?", (keep_hi,))
    dst.commit()
    dst.close()


def test_retrain_merges_backtest_history_with_live_and_dedupes_by_key(tmp_path, monkeypatch):
    full = synth(months=14)
    t0, t1 = ts(2024, 8, 1), ts(2024, 10, 1)
    live_p, hist_p = str(tmp_path / "setocx.db"), str(tmp_path / "backtest.db")
    _file_copy(full, live_p, keep_lo=t0)  # live DB: recent part only
    _file_copy(full, hist_p, keep_hi=t1)  # backtest.db: older part, overlapping the live one between Aug and Oct
    live = db.connect(live_p)
    cut = ts(2025, 2, 23)
    KWH = dict(window_months=14, min_tune_months=3, min_trades=5)
    assert learn.history_paths(live) == [hist_p]  # sibling backtest.db is picked up by default
    merged = learn.retrain(live, cut, **KWH)
    ref = learn.retrain(full, cut, **KWH)
    alone = learn.retrain(live, cut, history=[], **KWH)
    assert (
        merged["data_hash"] == ref["data_hash"] and merged["params"] == ref["params"] and merged["oos"] == ref["oos"]
    )  # same data as the full DB, overlap deduped
    assert (
        merged["data_asof"]["history"] == ["backtest.db"]
        and alone["data_hash"] != merged["data_hash"]
        and len(alone.get("months", [])) < len(merged["months"])
    )
    bars, news = learn.load_before(live, cut, 600)
    f_bars, f_news = learn.load_before(full, cut, 600)
    for s in f_bars:
        assert bars[s]["ts"].is_unique and bars[s]["ts"].tolist() == f_bars[s]["ts"].tolist()
        assert [x[2] for x in news[s]] == [x[2] for x in f_news[s]] and len({x[2] for x in news[s]}) == len(news[s])
    # the ML challenger reads the same merged history
    assert (
        learn_ml.retrain(live, cut, start_ts=START)["data_hash"]
        == learn_ml.retrain(full, cut, start_ts=START)["data_hash"]
    )
    # explicit env override, and the live DB is never listed as its own history
    monkeypatch.setenv("TRADEBOT_HISTORY_DB", hist_p + os.pathsep + live_p + os.pathsep + str(tmp_path / "missing.db"))
    assert learn.history_paths(live) == [hist_p]
    assert learn.history_paths(db.connect(":memory:")) == [hist_p, live_p]
