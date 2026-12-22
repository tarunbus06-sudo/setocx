"""Champion vs challenger learning loop (CHAMPION_CHALLENGER.md). Synthetic data only: these test the machinery, not any
edge."""

import json, os, time
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient
from tradebot import api, backtest as bt, config, db, learn, ranker


def ts(y, m, d, h=0):
    return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp())


SUN = ts(2024, 6, 30)  # a Sunday, 00:00 UTC
KW = dict(window_months=6, min_tune_months=3, min_trades=5)


def synth(seed=21, months=8):
    return bt.synthetic(seed=seed, months=months, informative=True, stocks=("SPY", "AAPL"), crypto=("BTC-USD",))


def fake_res(**over):
    """A retrain result that passes every rule unless overridden."""
    res = {
        "status": "ok",
        "cutoff": SUN,
        "data_hash": "h",
        "data_asof": {},
        "params": {"news_w": 0.5, "min_score": 35.0, "stop_mult": 1.25},
        "key": "x",
        "differs": True,
        "fallback": False,
        "months": [],
        "oos": {
            "challenger": {"trades": 250, "avg_R": 0.12},
            "champion": {"trades": 240, "avg_R": 0.02},
            "diff": 0.10,
            "p_paired": 0.01,
            "random": {"random_avg_R": -0.01, "random_p95": 0.05, "p_value": 0.01},
        },
    }
    res.update(over)
    return res


def add_idea(conn, i, strategy, version, r=1.0, created=1000, closed=2000, status="hit_target", symbol="AAPL"):
    conn.execute(
        "INSERT INTO"
        " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,filled_at,status,exit_price,closed_at,return_pct,r_multiple,strategy)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
        ),
    )


def shadow_trades(conn, params, n, r, created=1000, closed=2000, prefix="s"):
    for k in range(n):
        add_idea(
            conn,
            f"{prefix}{pkey_id(params)}{k}",
            config.STRAT_CHALLENGER,
            learn.shadow_version(params),
            r=r,
            created=created,
            closed=closed,
        )


def champ_trades(conn, n=40, r=0.0, created=1001, closed=2000, version=None, prefix="cc"):
    for k in range(n):
        add_idea(
            conn,
            f"{prefix}{k}",
            config.STRAT_CHAMPION,
            version or config.SETUP_1H.model_version,
            r=r,
            created=created,
            closed=closed,
        )


def pkey_id(p):
    return f"{p['news_w']}{p['min_score']}{p['stop_mult']}".replace(".", "")


# ---------- no look-ahead ----------
def test_retrain_uses_nothing_at_or_after_the_cutoff():
    clean, dirty = synth(), synth()
    assert any(r[0] for r in dirty.execute("SELECT 1, ts FROM candles WHERE ts>=?", (SUN,)).fetchall())
    # same DB, but everything at/after the cutoff is destroyed in one copy and corrupted in the other
    clean.execute("DELETE FROM candles WHERE ts>=?", (SUN,))
    clean.execute("DELETE FROM news WHERE published_at>=?", (SUN,))
    clean.commit()
    dirty.execute("UPDATE candles SET open=open*7, high=high*7, low=low*7, close=close*7 WHERE ts>=?", (SUN,))
    dirty.execute("UPDATE news SET sentiment=-sentiment WHERE published_at>=?", (SUN,))
    dirty.commit()
    full = synth()
    a, b, c = (learn.retrain(x, SUN, **KW) for x in (clean, dirty, full))
    assert a["status"] == "ok" and a["params"] is not None
    for k in ("data_hash", "params", "oos", "tune_window_trades", "months", "data_asof"):
        assert a[k] == b[k] == c[k], k
    bars, news = learn.load_before(full, SUN, 183)
    assert max(int(d["ts"].iloc[-1]) + 3600 for d in bars.values()) <= SUN
    assert max(x[0] for v in news.values() for x in v) < SUN
    # a bar that straddles the cutoff is not complete yet and must not be used
    assert all(int(d["ts"].iloc[-1]) + 3600 <= SUN for d in bars.values())


def test_retrain_without_enough_history_returns_insufficient_data_and_never_promotes():
    conn = synth(months=2)
    res = learn.retrain(conn, ts(2024, 2, 25), **KW)
    assert res["status"] == "insufficient_data" and res["params"] is None
    d = learn.promote(conn, ts(2024, 2, 25), 1, res, now=ts(2024, 2, 25))
    assert d["promoted"] is False and "insufficient" in d["reason"] and all(not v["pass"] for v in d["checks"].values())


def test_search_space_is_the_frozen_pre_registered_grid():
    g = learn.grid()
    assert (
        len(g) == 18
        and {p["news_w"] for p in g} == {0.2, 0.35, 0.5}
        and {p["min_score"] for p in g} == {20.0, 35.0, 50.0}
        and {p["stop_mult"] for p in g} == {1.0, 1.25}
    )
    assert (learn.WINDOW_MONTHS, learn.MIN_TUNE_MONTHS, learn.MIN_TUNE_TRADES) == (24, 3, 100)
    assert learn.RULES == {
        "min_oos_trades": 200,
        "min_diff_r": 0.05,
        "max_p": 0.05,
        "max_p_a": 0.025,
        "min_shadow_trades": 30,
    }
    assert config.CHAMPION_V13 in g  # the live champion is inside the grid


# ---------- rules a-d, edge cases ----------
BASE_EV = dict(
    oos_trades=200,
    oos_diff=0.05,
    p_paired=0.0249,
    avg_r_challenger=0.1,
    random_avg_r=0.0,
    p_random=0.049,
    shadow_trades=30,
    shadow_avg_r_challenger=0.1,
    shadow_avg_r_champion=0.1,
    differs=True,
)


def test_rules_pass_exactly_at_the_thresholds():
    ok, checks = learn.evaluate_rules(BASE_EV)
    assert ok and all(v["pass"] for v in checks.values())


@pytest.mark.parametrize(
    "change,rule",
    [
        ({"oos_trades": 199}, "a"),
        ({"oos_diff": 0.049}, "a"),
        ({"p_paired": 0.025}, "a"),
        ({"p_paired": None}, "a"),
        ({"oos_diff": None}, "a"),
        ({"p_random": 0.05}, "b"),
        ({"avg_r_challenger": 0.0}, "b"),
        ({"random_avg_r": None}, "b"),
        ({"shadow_trades": 29}, "c"),
        ({"shadow_avg_r_challenger": 0.09}, "c"),
        ({"shadow_avg_r_champion": None}, "c"),
        ({"differs": False}, "d"),
    ],
)
def test_each_rule_blocks_promotion_on_its_own(change, rule):
    ok, checks = learn.evaluate_rules({**BASE_EV, **change})
    assert not ok and not checks[rule]["pass"] and all(v["pass"] for k, v in checks.items() if k != rule)


def test_challenger_equal_to_champion_on_the_shadow_window_passes_c():
    assert learn.evaluate_rules({**BASE_EV, "shadow_avg_r_challenger": 0.1, "shadow_avg_r_champion": 0.1})[
        0
    ]  # 'not below'


# ---------- promote() ----------
def test_promotion_requires_a_forward_shadow_record_and_logs_every_number():
    conn = db.connect(":memory:")
    p = fake_res()["params"]
    d = learn.promote(conn, SUN, 1, fake_res(), now=SUN)  # no shadow record yet: rule (c) cannot hold in week 1
    assert (
        d["promoted"] is False
        and d["checks"]["c"]["shadowTrades"] == 0
        and d["checks"]["a"]["pass"]
        and d["checks"]["b"]["pass"]
    )
    row = conn.execute("SELECT * FROM promotions WHERE cutoff=?", (SUN,)).fetchone()
    logged = json.loads(row["decision"])
    assert (
        row["promoted"] == 0
        and logged["checks"]["a"]["oosTrades"] == 250
        and logged["checks"]["a"]["pPaired"] == 0.01
        and logged["checks"]["b"]["randomAvgR"] == -0.01
    )
    assert learn.champion_at(conn, SUN + 10**7)["version"] == config.SETUP_1H.model_version


def test_promotion_goes_live_monday_keeps_the_old_champion_as_a_two_week_shadow():
    conn = db.connect(":memory:")
    p = fake_res()["params"]
    now = SUN + 3600
    shadow_trades(conn, p, 30, 0.2, created=SUN - 20 * 86400, closed=SUN - 5 * 86400)
    for k in range(40):  # champion on the same window
        add_idea(
            conn,
            f"c{k}",
            config.STRAT_CHAMPION,
            config.SETUP_1H.model_version,
            r=0.1,
            created=SUN - 20 * 86400 + 5,
            closed=SUN - 5 * 86400,
        )
    d = learn.promote(conn, SUN, 7, fake_res(), now=now)
    assert d["promoted"] and d["championAfter"]["version"] == "rules-v1.3.w7"
    assert (
        learn.champion_at(conn, SUN + 86399)["version"] == config.SETUP_1H.model_version
    )  # still the old one until Monday
    assert (
        learn.champion_at(conn, SUN + 86400)["version"] == "rules-v1.3.w7"
        and learn.champion_at(conn, SUN + 86400)["params"] == p
    )
    sh = json.loads(conn.execute("SELECT value FROM meta WHERE key='shadows'").fetchone()["value"])
    assert sh[0]["params"] == config.CHAMPION_V13 and sh[0]["until"] == SUN + 86400 + 14 * 86400
    keys = lambda t: [learn.pkey(x["params"]) for x in learn.active_shadows(conn, t)]
    assert keys(SUN + 2 * 86400) == [learn.pkey(config.CHAMPION_V13)]  # old champion shadows after Monday
    assert keys(SUN + 86400 + 14 * 86400 + 1) == []  # and stops after 2 weeks


def test_shadow_trades_after_the_cutoff_and_champion_trades_before_the_window_do_not_count():
    conn = db.connect(":memory:")
    p = fake_res()["params"]
    shadow_trades(conn, p, 29, 0.2, created=1000, closed=2000)
    shadow_trades(conn, p, 1, 0.2, created=1000, closed=SUN + 5, prefix="late")  # closed after the cutoff: invisible
    add_idea(
        conn, "old-champ", config.STRAT_CHAMPION, config.SETUP_1H.model_version, r=-5.0, created=10, closed=20
    )  # before the shadow window
    sr = learn.shadow_record(conn, p, SUN)
    assert len(sr["challenger"]) == 29 and sr["champion"] == [] and sr["windowStart"] == 1000
    assert learn.promote(conn, SUN, 1, fake_res(), now=SUN)["checks"]["c"]["shadowTrades"] == 29


def test_challenger_worse_than_the_champion_on_the_shadow_window_is_not_promoted():
    conn = db.connect(":memory:")
    p = fake_res()["params"]
    shadow_trades(conn, p, 30, -0.1)
    for k in range(40):
        add_idea(conn, f"c{k}", config.STRAT_CHAMPION, config.SETUP_1H.model_version, r=0.3, created=1001, closed=2000)
    d = learn.promote(conn, SUN, 1, fake_res(), now=SUN)
    assert (
        not d["promoted"]
        and not d["checks"]["c"]["pass"]
        and d["checks"]["c"]["avgR"] == -0.1
        and d["checks"]["c"]["championAvgR"] == 0.3
    )


def test_at_most_one_promotion_per_week():
    conn = db.connect(":memory:")
    p = fake_res()["params"]
    shadow_trades(conn, p, 30, 0.2)
    champ_trades(conn)
    assert learn.promote(conn, SUN, 1, fake_res(), now=SUN)["promoted"]
    # a second (re-run / catch-up) cycle less than a week later is blocked even if every rule holds
    d = learn.promote(conn, SUN + 3 * 86400, 2, fake_res(cutoff=SUN + 3 * 86400), now=SUN + 3 * 86400)
    assert not d["promoted"] and d["reason"] == "blocked: one promotion per week"


def test_rollback_uses_the_same_rules_and_the_old_champion_shadow_record():
    conn = db.connect(":memory:")
    new = fake_res()["params"]
    old = dict(config.CHAMPION_V13)
    shadow_trades(conn, new, 30, 0.2)
    champ_trades(conn)
    assert learn.promote(conn, SUN, 1, fake_res(), now=SUN)["promoted"]
    # two weeks later the retrain picks the OLD params again; the rollback shadow supplied its forward record
    later = SUN + 14 * 86400
    shadow_trades(conn, old, 35, 0.4, created=SUN + 2 * 86400, closed=SUN + 9 * 86400)
    for k in range(40):
        add_idea(
            conn,
            f"nc{k}",
            config.STRAT_CHAMPION,
            "rules-v1.3.w1",
            r=0.0,
            created=SUN + 2 * 86400 + 5,
            closed=SUN + 9 * 86400,
        )
    back = fake_res(cutoff=later, params=old)
    d = learn.promote(conn, later, 3, back, now=later)
    assert d["promoted"] and d["championAfter"]["params"] == old and d["championAfter"]["version"] == "rules-v1.3.w3"
    assert learn.champion_at(conn, later + 86400)["params"] == old
    # without that shadow record the rollback is refused
    conn2 = db.connect(":memory:")
    shadow_trades(conn2, new, 30, 0.2)
    champ_trades(conn2)
    learn.promote(conn2, SUN, 1, fake_res(), now=SUN)
    assert not learn.promote(conn2, later, 3, back, now=later)["promoted"]


def test_identical_params_are_never_promoted():
    conn = db.connect(":memory:")
    d = learn.promote(conn, SUN, 1, fake_res(params=dict(config.CHAMPION_V13), differs=False), now=SUN)
    assert not d["promoted"] and not d["checks"]["d"]["pass"]


# ---------- weekly job, catch-up ----------
def test_weekly_job_runs_each_sunday_once_and_catches_up_missed_ones():
    conn = db.connect(":memory:")
    seen = []

    def fake_retrain(c, cutoff, **kw):
        seen.append(cutoff)
        return {
            "status": "insufficient_data",
            "cutoff": cutoff,
            "data_hash": f"h{cutoff}",
            "params": None,
            "data_asof": {},
        }

    wed = ts(2024, 7, 3, 12)  # Wednesday after Sun 30 Jun
    assert (
        learn.last_sunday(wed) == SUN
        and learn.last_sunday(SUN) == SUN
        and learn.last_sunday(SUN - 1) == SUN - 7 * 86400
    )
    r1 = learn.weekly_job(conn, wed, retrain_fn=fake_retrain)
    assert [e["cutoff"] for e in r1] == [SUN]
    assert learn.weekly_job(conn, wed + 3600, retrain_fn=fake_retrain) == []  # idempotent: nothing due again
    later = ts(2024, 7, 24, 9)  # PC was off for 3 Sundays (7, 14, 21 Jul)
    r2 = learn.weekly_job(conn, later, retrain_fn=fake_retrain)
    assert (
        [e["cutoff"] for e in r2] == [SUN + k * 7 * 86400 for k in (1, 2, 3)]
        and seen == sorted(seen)
        and len(seen) == 4
    )
    assert (
        conn.execute("SELECT COUNT(*) c FROM challenger_runs").fetchone()["c"] == 4
        and conn.execute("SELECT COUNT(*) c FROM promotions").fetchone()["c"] == 4
    )


def test_run_cutoff_stores_hash_params_metrics_and_the_challenger_shadow():
    conn = synth()
    calls = []
    res = learn.run_cutoff(conn, SUN, now=SUN + 600, **KW)
    row = conn.execute("SELECT * FROM challenger_runs WHERE cutoff=?", (SUN,)).fetchone()
    m = json.loads(row["metrics"])
    assert (
        res["status"] == "ok"
        and row["data_hash"] == m["data_hash"]
        and len(row["data_hash"]) == 64
        and m["data_asof"]["candles"]
        and m["oos"]["challenger"]["trades"] > 0
    )
    assert json.loads(row["params"]) == m["params"]
    assert learn.run_cutoff(conn, SUN, now=SUN + 700, **KW) is None  # idempotent
    ch = learn.get_challenger(conn)
    assert (
        ch
        and ch["cutoff"] == SUN
        and ch["version"] == learn.shadow_version(ch["params"])
        and ch["key"] != learn.pkey(config.CHAMPION_V13)
    )
    assert not res["promoted"]  # no forward shadow record yet


def test_snapshot_is_written_for_file_dbs_and_pruned(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    for k in range(10):
        learn.snapshot_db(conn, SUN + k * 7 * 86400)
    files = sorted(os.listdir(tmp_path / "snapshots"))
    assert len(files) == learn.SNAPSHOTS_KEPT and files[-1] == "tradebot-20240901.db"
    assert learn.snapshot_db(db.connect(":memory:"), SUN) is None


# ---------- statistics ----------
def test_paired_bootstrap_detects_a_real_difference_and_is_deterministic():
    a = [{"t": 86400 * (i % 40), "r": 0.5} for i in range(120)]
    b = [{"t": 86400 * (i % 40), "r": 0.0} for i in range(120)]
    d, p = learn.paired_bootstrap(a, b, seed=1)
    assert d == 0.5 and p == 0.0 and learn.paired_bootstrap(a, b, seed=1) == (d, p)
    same = learn.paired_bootstrap(a, a, seed=1)
    assert same[0] == 0.0 and same[1] == 1.0  # diff <= 0 in every resample
    assert learn.paired_bootstrap([], b, seed=1) == (None, None)


# ---------- live strategies ----------
def test_champion_with_v13_params_is_byte_identical_to_the_frozen_ranker():
    assert learn.setup_for(config.CHAMPION_V13) == config.SETUP_1H
    conn = synth()
    asof = (
        conn.execute("SELECT MAX(ts) m FROM candles WHERE symbol='BTC-USD' AND timeframe='1h'").fetchone()["m"] + 3600
    )
    old = ranker.rank_all(conn, min_score=0, asof=asof)
    new = ranker.rank_all(
        conn, min_score=0, asof=asof, setup=learn.setup_for(config.CHAMPION_V13), news_w=config.CHAMPION_V13["news_w"]
    )
    assert [(i["symbol"], i["score"], i["entry"], i["stop"], i["target"]) for i in old[0]] == [
        (i["symbol"], i["score"], i["entry"], i["stop"], i["target"]) for i in new[0]
    ]


def test_run_strategies_tags_champion_all_candidates_and_shadow_separately():
    conn = synth()
    asof = (
        conn.execute("SELECT MAX(ts) m FROM candles WHERE symbol='BTC-USD' AND timeframe='1h'").fetchone()["m"] + 3600
    )
    learn._meta_set(
        conn,
        "challenger",
        {
            "params": {"news_w": 0.5, "min_score": 20.0, "stop_mult": 1.25},
            "key": "k",
            "version": "v",
            "cutoff": asof - 86400,
        },
    )
    n = learn.run_strategies(conn, asof)
    rows = conn.execute(
        "SELECT strategy, model_version, COUNT(*) c FROM ideas GROUP BY strategy, model_version"
    ).fetchall()
    by = {(r["strategy"], r["model_version"]): r["c"] for r in rows}
    assert n["champion"] <= 5 and n["all_candidates"] >= n["champion"]
    assert by.get((config.STRAT_CHAMPION, config.SETUP_1H.model_version), 0) == n["champion"]
    assert by.get((config.STRAT_ALL, config.SETUP_1H.model_version), 0) == n["all_candidates"]
    if n["challenger"]:
        assert (
            config.STRAT_CHALLENGER,
            learn.shadow_version({"news_w": 0.5, "min_score": 20.0, "stop_mult": 1.25}),
        ) in by
    assert not any(s == config.STRAT_CHAMPION and "-ch-" in v for (s, v) in by)  # shadows never carry the champion tag
    again = learn.run_strategies(conn, asof)
    again.pop("ml")
    assert again == {
        "champion": 0,
        "all_candidates": 0,
        "challenger": 0,
        "spike": 0,
        "explorer": 0,
    }  # deduped per strategy + version


def test_all_candidates_never_reach_the_dashboard_feed_or_the_track_record(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    add_idea(conn, "a", config.STRAT_ALL, config.SETUP_1H.model_version)
    add_idea(conn, "c", config.STRAT_CHALLENGER, "rules-v1.3-ch-x")
    add_idea(conn, "m", config.STRAT_CHAMPION, config.SETUP_1H.model_version)
    conn.commit()
    from tradebot import paper

    assert paper.track_record(conn)["paperTrades"] == 1
    conn.execute("UPDATE ideas SET status='open', closed_at=NULL")
    conn.commit()
    ids = [i["id"] for i in TestClient(api.app).get("/api/feed").json()["ideas"]]
    assert ids == ["m"]


# ---------- API ----------
def test_analytics_exposes_challenger_promotions_system_record_and_stop_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    now = int(time.time())
    c = TestClient(api.app)
    a = c.get("/api/analytics").json()
    assert (
        a["challenger"]["champion"]["version"] == config.SETUP_1H.model_version
        and a["challenger"]["challenger"] is None
    )
    assert (
        a["promotions"] == []
        and a["systemRecord"]["metrics"]["trades"] == 0
        and a["systemRecord"]["opusConfirmedSubset"] is None
    )
    assert a["paperProgress"]["champion"]["status"].startswith("collecting: 0/200 trades")
    # shadow vs champion, same window
    p = {"news_w": 0.5, "min_score": 35.0, "stop_mult": 1.25}
    learn._meta_set(
        conn,
        "challenger",
        {"params": p, "key": learn.pkey(p), "version": learn.shadow_version(p), "cutoff": now - 2 * 86400, "runId": 1},
    )
    shadow_trades(conn, p, 4, 0.5, created=now - 10 * 86400, closed=now - 3 * 86400)
    shadow_trades(conn, p, 2, -1.0, created=now - 3 * 86400, closed=now - 86400, prefix="wk")
    for k in range(3):
        add_idea(
            conn,
            f"ch{k}",
            config.STRAT_CHAMPION,
            config.SETUP_1H.model_version,
            r=0.2,
            created=now - 9 * 86400,
            closed=now - 86400,
        )
    add_idea(
        conn,
        "before",
        config.STRAT_CHAMPION,
        config.SETUP_1H.model_version,
        r=9.0,
        created=now - 30 * 86400,
        closed=now - 20 * 86400,
    )
    conn.commit()
    ch = c.get("/api/analytics").json()["challenger"]["challenger"]
    assert (
        ch["cumulative"]["challenger"]["trades"] == 6 and ch["cumulative"]["champion"]["trades"] == 3
    )  # champion limited to the same window
    assert (
        ch["week"]["challenger"]["trades"] == 2
        and ch["week"]["challenger"]["avgR"] == -1.0
        and ch["week"]["champion"]["trades"] == 3
    )
    assert {"hitRate", "avgR", "profitFactor", "maxDrawdownR"} <= set(ch["cumulative"]["challenger"])
    a = c.get("/api/analytics").json()
    assert a["systemRecord"]["metrics"]["trades"] == 4  # system record = every champion trade
    # every promotion decision is listed, with numbers
    learn.promote(conn, SUN, 1, fake_res(), now=SUN)
    pr = c.get("/api/analytics").json()["promotions"]
    assert (
        pr[0]["promoted"] is False
        and pr[0]["checks"]["a"]["oosTrades"] == 250
        and pr[0]["cutoff"] == "2024-06-30T00:00:00Z"
    )


def test_stop_rule_needs_200_trades_and_8_weeks_and_reads_the_random_baseline(tmp_path):
    conn = db.connect(str(tmp_path / "s.db"))
    now = int(time.time())

    def fill(n, weeks, r):
        conn.execute("DELETE FROM ideas")
        for k in range(n):
            add_idea(
                conn,
                f"x{k}",
                config.STRAT_CHAMPION,
                config.SETUP_1H.model_version,
                r=r,
                created=now - int(weeks * 7 * 86400) + k,
                closed=now - 3600,
            )
        conn.commit()

    fill(199, 9, 0.1)
    assert learn.system_record(conn, now)["status"].startswith("collecting: 199/200")
    fill(250, 7, 0.1)
    assert learn.system_record(conn, now)["checkpointReached"] is False  # trades alone are not enough
    fill(250, 9, 0.1)
    assert learn.system_record(conn, now)["status"].startswith(
        "checkpoint reached: random-baseline comparison not computed"
    )
    learn._meta_set(conn, "forward_baseline", {"system": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": 0.04}})
    conn.commit()
    s = learn.system_record(conn, now)
    assert (
        s["checkpointReached"]
        and s["beatsRandom"] is False
        and "does NOT beat random" in s["status"]
        and "Opus-confirmed" in s["status"]
    )  # 0.04 is not < 0.025
    learn._meta_set(conn, "forward_baseline", {"system": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": 0.01}})
    conn.commit()
    s = learn.system_record(conn, now)
    assert s["beatsRandom"] is True and "development may continue" in s["status"]
    fill(250, 9, -0.1)
    assert learn.system_record(conn, now)["beatsRandom"] is False  # negative avgR can never beat random


# ---------- Amendment 1: expanding tune window from news start ----------
def _tr(month, r, n=1):
    return [{"month": month, "r": r, "t": 0} for _ in range(n)]


def test_expanding_window_selects_only_on_earlier_months_and_grows_by_one_each_step():
    months = [f"2026-{m:02d}" for m in range(4, 12)]  # 8 months from news start
    tb = {"A": [], "B": []}
    for m in months:
        tb["B"] += _tr(m, 0.1, 2)
        tb["A"] += _tr(m, 5.0 if m == "2026-09" else -0.5, 2)  # A is only good in Sep, the month being tested at i=5
    oos, log, hk, hfb = learn.expanding_walk_forward(tb, months, 3, 4, "B")
    assert [x["month"] for x in log] == months[3:] and [x["tuneMonths"] for x in log] == [3, 4, 5, 6, 7]
    sep = next(x for x in log if x["month"] == "2026-09")
    assert sep["params"] == "B" and not sep["fallback"]  # the test month is never part of its own tune window
    assert (
        next(x for x in log if x["month"] == "2026-10")["params"] == "A"
    )  # one month later Sep is in the tune window and A has won
    assert hk == "A" and hfb is False  # challenger at C = best on ALL months before C


def test_expanding_window_falls_back_to_the_champion_without_enough_trades():
    months = [f"2026-{m:02d}" for m in range(4, 10)]
    tb = {"A": sum((_tr(m, 1.0, 1) for m in months), []), "B": sum((_tr(m, 0.0, 1) for m in months), [])}
    oos, log, hk, hfb = learn.expanding_walk_forward(tb, months, 3, 100, "B")
    assert (
        hfb and hk == "B" and all(x["fallback"] and x["params"] == "B" for x in log) and len(oos) == 3
    )  # champion's own trades


def test_retrain_window_starts_at_the_first_headline_and_needs_three_months():
    conn = synth(months=8)
    first = ts(2024, 3, 10)
    conn.execute("DELETE FROM news WHERE published_at<?", (first,))
    conn.commit()  # news only exists from 10 Mar
    res = learn.retrain(conn, SUN, window_months=24, min_tune_months=3, min_trades=5)
    assert (
        res["status"] == "ok"
        and res["months"][0] == "2024-03"
        and res["newsStart"] >= first
        and "2024-02" not in res["months"]
    )
    assert [x["tuneMonths"] for x in res["log"]] == list(
        range(3, len(res["months"]))
    )  # 24m cap is only a cap; the window is expanding
    assert res["oos_months"] == res["months"][3:]
    short = learn.retrain(
        conn, ts(2024, 5, 20), window_months=24, min_tune_months=3, min_trades=5
    )  # Mar, Apr, May = 3 months: not enough to test
    assert short["status"] == "insufficient_data" and short["oos"]["challenger"]["trades"] == 0
    nonews = synth(months=8)
    nonews.execute("DELETE FROM news")
    nonews.commit()
    assert learn.retrain(nonews, SUN, **KW)["status"] == "insufficient_data"


def test_analytics_shows_collecting_evidence_label(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    c = TestClient(api.app)
    assert (
        c.get("/api/analytics").json()["challenger"]["evidence"]["label"]
        == "Challenger: collecting evidence (0/200 OOS trades)"
    )
    learn.run_cutoff(
        conn,
        SUN,
        now=SUN + 5,
        retrain_fn=lambda cc, cut, **k: fake_res(
            oos={"challenger": {"trades": 73, "avg_R": 0.1}, "champion": {"trades": 70}}, params=None, differs=False
        ),
    )
    ev = c.get("/api/analytics").json()["challenger"]["evidence"]
    assert (
        ev["label"] == "Challenger: collecting evidence (73/200 OOS trades)"
        and ev["oosTrades"] == 73
        and ev["reached"] is False
    )


# ---------- Opus-confirmed subset (joined by the desktop layer, registered as a provider) ----------
@pytest.fixture
def opus_provider():
    yield learn.set_opus_provider
    learn.set_opus_provider(None)


def test_opus_subset_is_null_without_a_provider_and_reported_beside_the_system_record(
    tmp_path, monkeypatch, opus_provider
):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    c = TestClient(api.app)
    champ_trades(conn, n=6, r=0.5, prefix="a")
    champ_trades(conn, n=4, r=-1.0, prefix="b")
    conn.commit()
    a = c.get("/api/analytics").json()
    assert a["systemRecord"]["opusConfirmedSubset"] is None and "opusConfirmed" not in a["paperProgress"]
    opus_provider(lambda cc: {f"a{k}" for k in range(6)})  # Opus confirmed only the six winners
    a = c.get("/api/analytics").json()
    o = a["systemRecord"]["opusConfirmedSubset"]
    assert (
        a["systemRecord"]["metrics"]["trades"] == 10 and o["trades"] == 6 and o["avgR"] == 0.5 and o["hitRate"] == 1.0
    )
    assert (
        a["paperProgress"]["opusConfirmed"]["paperTrades"] == 6
        and a["paperProgress"]["champion"]["opusConfirmed"]["trades"] == 6
    )
    # ids that are not closed filled champion trades (shadows, open ideas) never enter the subset
    add_idea(conn, "sh", config.STRAT_CHALLENGER, "rules-v1.3-ch-x")
    conn.commit()
    opus_provider(lambda cc: {"sh", "a0"})
    assert c.get("/api/analytics").json()["systemRecord"]["opusConfirmedSubset"]["trades"] == 1


def test_stop_rule_needs_both_the_system_record_and_the_opus_subset_to_fail(tmp_path, opus_provider):
    conn = db.connect(str(tmp_path / "s.db"))
    now = int(time.time())
    for k in range(250):
        add_idea(
            conn,
            f"x{k}",
            config.STRAT_CHAMPION,
            config.SETUP_1H.model_version,
            r=0.1,
            created=now - 9 * 7 * 86400 + k,
            closed=now - 3600,
        )
    conn.commit()
    opus_provider(lambda cc: {f"x{k}" for k in range(60)})
    fb = (
        lambda sys_p, opus_p: learn._meta_set(
            conn,
            "forward_baseline",
            {
                "system": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": sys_p},
                "opus": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": opus_p},
            },
        )
        or conn.commit()
    )
    fb(0.2, 0.3)
    s = learn.system_record(conn, now)
    assert s["status"].startswith("STOP RULE MET") and "Signal development stops" in s["status"]
    fb(0.2, 0.01)
    s = learn.system_record(conn, now)
    assert (
        "Opus-confirmed subset beats random" in s["status"]
        and s["opusConfirmedSubset"]["beatsRandom"] is True
        and s["beatsRandom"] is False
    )
    fb(0.01, 0.3)
    assert "the system record beats random" in learn.system_record(conn, now)["status"]
    learn._meta_set(conn, "forward_baseline", {"system": {"random_avg_R": 0.0, "random_p95": 0.05, "p_value": 0.2}})
    conn.commit()
    assert "not computed yet" in learn.system_record(conn, now)["status"]  # subset baseline missing: do not stop yet


def test_compute_baselines_includes_the_opus_subset(opus_provider):
    conn = synth()
    asof = conn.execute("SELECT MAX(ts) m FROM candles WHERE symbol='BTC-USD' AND timeframe='1h'").fetchone()["m"]
    base = (
        conn.execute("SELECT MIN(ts) m FROM candles WHERE symbol='BTC-USD' AND timeframe='1h'").fetchone()["m"]
        + 20 * 86400
    )
    for k in range(12):
        add_idea(
            conn,
            f"o{k}",
            config.STRAT_CHAMPION,
            config.SETUP_1H.model_version,
            r=0.5,
            created=base + k * 7200,
            closed=base + k * 7200 + 3600,
            symbol="BTC-USD",
        )
    conn.execute("UPDATE ideas SET asset_class='crypto'")
    conn.commit()
    opus_provider(lambda cc: {f"o{k}" for k in range(8)})
    out = learn.compute_baselines(conn, asof)
    assert out["system"] is not None and out["opus"] is not None and "p_value" in out["opus"]


def test_fallback_months_add_no_evidence_to_the_oos_record():
    conn = synth(months=8)
    res = learn.retrain(
        conn, SUN, window_months=6, min_tune_months=3, min_trades=10**6
    )  # impossible: every month falls back
    assert res["status"] == "ok" and res["fallback"] and res["params"] is None
    assert (
        res["fallbackMonths"] == len(res["months"]) - 3
        and res["learnedMonths"] == 0
        and res["oos"]["challenger"]["trades"] == 0
    )
    ok = learn.retrain(conn, SUN, **KW)
    assert ok["fallbackMonths"] + ok["learnedMonths"] == len(ok["months"]) - 3
    nonfb = {x["month"] for x in ok["log"] if not x["fallback"]}
    assert ok["learnedMonths"] == len(nonfb)
    d = learn.promote(db.connect(":memory:"), SUN, 1, res, now=SUN)
    assert not d["promoted"] and "fell back" in d["reason"]
