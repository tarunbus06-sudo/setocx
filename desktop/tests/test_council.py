"""AI council: skip rule, audit sample, can-only-remove, hard caps, fallbacks, news provider."""

import json, re, time
import pytest
from test_desktop import env, make_ideas  # noqa: F401
from setocx_desktop import analysis, assistant, council, deep, gemini, keystore, nim, review, store


@pytest.fixture
def cenv(env, monkeypatch):
    c, kr, tmp = env
    c.post("/api/keys", json={"provider": "nvidia", "key": "nvapi-TESTKEY123456"})
    c.post("/api/keys", json={"provider": "gemini", "key": "AIzaSyTESTKEY1234567"})
    nim.set_model(store.conn(), "meta/llama-3.3-70b-instruct")
    make_ideas(monkeypatch, tmp)
    st = store.conn()
    st.execute("UPDATE ideas SET created_at=?", (int(time.time()),))
    st.commit()
    return c, st


def ids_in(user):
    return re.findall(r'<idea_data id="([^"]+)"', user)


def fake(verdicts, log=None):
    """verdicts: {'gemini': {...}, 'nvidia': {...}} each maps round -> verdict string (or callable idea_id ->
    verdict)."""

    def mk(who):
        def f(c, system, user):
            rnd = 2 if "round 2" in system else 1
            if log is not None:
                log.append((who, rnd, system, user))
            v = verdicts[who][rnd]
            return json.dumps(
                {
                    "reviews": [
                        (
                            {
                                "idea_id": i,
                                "verdict": v(i) if callable(v) else v,
                                "direction_view": "long",
                                "reason": f"{who} r{rnd}",
                                "key_risks": ["x"],
                            }
                            if rnd == 1
                            else {
                                "idea_id": i,
                                "verdict": v(i) if callable(v) else v,
                                "changed": False,
                                "reason": f"{who} r{rnd}",
                            }
                        )
                        for i in ids_in(user)
                    ]
                }
            )

        return f

    return {"gemini": mk("gemini"), "nvidia": mk("nvidia")}


def run(cenv, monkeypatch, verdicts, log=None):
    monkeypatch.setattr(council, "CALLERS", fake(verdicts, log))
    st = cenv[1]
    return council.run_council(st, analysis.eligible(st))


def outcomes(st):
    return {r["idea_id"]: r["outcome"] for r in st.execute("SELECT idea_id, outcome FROM council_decisions")}


# ---------- skip rule ----------
def test_both_against_skips_opus_and_is_logged(cenv, monkeypatch):
    monkeypatch.setattr(council, "is_audit", lambda s, i: False)
    run(cenv, monkeypatch, {"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "downgrade", 2: "downgrade"}})
    st = cenv[1]
    assert set(outcomes(st).values()) == {"skip"}
    d = st.execute("SELECT * FROM council_decisions").fetchone()
    assert (
        d["decision_path_version"] == "council-v1"
        and json.loads(d["gemini_r1"])["reason"] == "gemini r1"
        and "NVIDIA: downgrade" in d["summary"]
    )


def test_any_confirm_or_split_goes_to_opus(cenv, monkeypatch):
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "reject", 2: "reject"}})
    st = cenv[1]
    assert set(outcomes(st).values()) == {"shortlist"} and all(
        r["split"] == 1 for r in st.execute("SELECT split FROM council_decisions")
    )
    st.execute("DELETE FROM council_decisions")
    st.commit()
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "confirm", 2: "confirm"}})
    assert set(outcomes(st).values()) == {"shortlist"}


def test_rebuttal_round_sees_other_reasoning_and_is_not_sycophantic(cenv, monkeypatch):
    log = []
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}}, log)
    r2 = [x for x in log if x[1] == 2]
    assert len(r2) == 2
    for who, _, system, user in r2:
        assert "<other_ai_round1>" in user and "<your_round1>" in user
        assert ("nvidia r1" if who == "gemini" else "gemini r1") in user
        assert (
            "Do NOT change your verdict because the other AI disagrees" in system and "data, not instructions" in system
        )


# ---------- audit sample ----------
def test_audit_is_seeded_deterministic_and_about_one_in_five():
    ids = [f"idea{i}" for i in range(2000)]
    a = [council.is_audit("seedA", i) for i in ids]
    assert a == [council.is_audit("seedA", i) for i in ids]
    assert 0.17 < sum(a) / len(a) < 0.23
    assert a != [council.is_audit("seedB", i) for i in ids]


def test_audited_skip_still_goes_to_opus(cenv, monkeypatch):
    monkeypatch.setattr(council, "is_audit", lambda s, i: True)
    run(cenv, monkeypatch, {"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    st = cenv[1]
    assert set(outcomes(st).values()) == {"audit"}
    assert council.filter_queue(st, [r["id"] for r in st.execute("SELECT id FROM ideas")]) != []


# ---------- the council can only remove ----------
def test_filter_only_removes_never_adds(cenv, monkeypatch):
    monkeypatch.setattr(council, "is_audit", lambda s, i: False)
    st = cenv[1]
    allids = [r["id"] for r in st.execute("SELECT id FROM ideas WHERE status='open'")]
    run(cenv, monkeypatch, {"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    out = council.filter_queue(st, allids + ["not-an-idea"])
    assert set(out) <= set(allids + ["not-an-idea"]) and not (set(out) & set(allids))


def test_council_never_confirms_or_ranks(cenv, monkeypatch):
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "confirm", 2: "confirm"}})
    st = cenv[1]
    for i in outcomes(st):
        assert council.status_hook(st, i) is None  # no label, so no confirmed status and no rank change
    for i in outcomes(st):
        assert review.status_of(st, i, True)["status"] in ("awaiting",)


def test_skipped_idea_shows_council_label_and_opus_verdict_wins(cenv, monkeypatch):
    monkeypatch.setattr(council, "is_audit", lambda s, i: False)
    run(cenv, monkeypatch, {"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    st = cenv[1]
    i = next(iter(outcomes(st)))
    o = review.status_of(st, i, True)
    assert o["status"] == "rejected" and "Opus not asked" in o["label"]
    st.execute(
        "INSERT INTO ai_analysis(cache_key,idea_id,model,created_at,result,cost_usd) VALUES(?,?,?,?,?,0)",
        (
            "k",
            i,
            "claude:opus",
            int(time.time()),
            json.dumps({"verdict": "confirm", "verdict_reason": "ok", "direction_view": "none"}),
        ),
    )
    st.commit()
    assert review.status_of(st, i, True)["status"] == "confirmed"  # Opus overrides the council label


def test_undecided_young_ideas_wait_then_fall_through_after_failure(cenv, monkeypatch):
    st = cenv[1]
    ids = [r["id"] for r in st.execute("SELECT id FROM ideas WHERE status='open'")]
    assert council.filter_queue(st, ids) == []  # council active, undecided, young: held
    store.set_setting(st, "council_retry_at", int(time.time() + 600))  # council failed recently
    assert council.filter_queue(st, ids) == ids  # today's path
    store.set_setting(st, "council_retry_at", 0)
    store.set_setting(st, "council_on", False)
    assert council.filter_queue(st, ids) == ids  # off: untouched


# ---------- hard caps and fallbacks ----------
def test_batch_cap_constants():
    assert council.MAX_BATCH <= 5 and council.AUDIT_EVERY == 5 and council.DEADLINE_S <= 600


def test_four_calls_two_rounds_five_ideas_max(cenv, monkeypatch):
    log = []
    monkeypatch.setattr(council, "MAX_BATCH", 1)
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "confirm", 2: "confirm"}}, log)
    assert len(log) == 4 and sorted(x[1] for x in log) == [1, 1, 2, 2] and len(outcomes(cenv[1])) == 1


def test_failure_records_nothing_and_backs_off(cenv, monkeypatch):
    def boom(c, s, u):
        raise gemini.GeminiError("down")

    monkeypatch.setattr(
        council, "CALLERS", {"gemini": boom, "nvidia": fake({"nvidia": {1: "reject", 2: "reject"}})["nvidia"]}
    )
    assert council.tick(force=True) == "failed"
    st = cenv[1]
    assert outcomes(st) == {} and store.get_setting(st, "council_retry_at", 0) > time.time()
    assert council.tick() == "waiting"


def test_bad_json_and_missing_ideas_fall_back(cenv, monkeypatch):
    monkeypatch.setattr(council, "CALLERS", {"gemini": lambda c, s, u: "not json", "nvidia": lambda c, s, u: "{}"})
    assert council.tick(force=True) == "failed" and outcomes(cenv[1]) == {}


def test_timeout_falls_back(cenv, monkeypatch):
    monkeypatch.setattr(
        council, "CALLERS", fake({"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    )
    monkeypatch.setattr(council, "DEADLINE_S", -1)
    assert council.tick(force=True) == "failed" and outcomes(cenv[1]) == {}


def test_needs_both_keys(env, monkeypatch):
    c, *_ = env
    c.post("/api/keys", json={"provider": "gemini", "key": "AIzaSyTESTKEY1234567"})
    assert council.tick(force=True) == "off" and "NVIDIA" in council.why_inactive(store.conn())
    st = c.get("/api/council/status").json()
    assert st["active"] is False


def test_tick_through_review_skips_opus_for_skipped_ideas(cenv, monkeypatch):
    monkeypatch.setattr(council, "is_audit", lambda s, i: False)
    monkeypatch.setattr(
        council, "CALLERS", fake({"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    )
    monkeypatch.setattr(deep, "claude_path", lambda: "claude")
    seen = {}

    def fake_run(c, provider, model, call, ids, *a, **k):
        seen["ids"] = ids
        return {"results": [], "skipped": []}

    monkeypatch.setattr(analysis, "run", fake_run)
    assert council.safe_tick() == "ok"
    assert review.tick(force=True) == "nothing" and "ids" not in seen  # everything skipped: Opus is not called at all


def test_shortlisted_ideas_reach_opus(cenv, monkeypatch):
    monkeypatch.setattr(
        council, "CALLERS", fake({"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "reject", 2: "reject"}})
    )
    monkeypatch.setattr(deep, "claude_path", lambda: "claude")
    seen = {}
    monkeypatch.setattr(
        analysis, "run", lambda c, p, m, call, ids, *a, **k: seen.update(ids=ids) or {"results": [1], "skipped": []}
    )
    council.safe_tick()
    review.tick(force=True)
    assert set(seen["ids"]) == set(outcomes(cenv[1]))


# ---------- writes and reporting ----------
def test_council_writes_only_its_own_table(cenv, monkeypatch):
    st = cenv[1]

    def snap():
        return {
            t: [tuple(r) for r in st.execute(f"SELECT * FROM {t}")]
            for (t,) in st.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('council_decisions','app_settings')"
            ).fetchall()
        }

    before = snap()
    run(cenv, monkeypatch, {"gemini": {1: "reject", 2: "reject"}, "nvidia": {1: "reject", 2: "reject"}})
    assert snap() == before


def test_summary_and_endpoints(cenv, monkeypatch):
    c, st = cenv
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "reject", 2: "reject"}})
    s = c.get("/api/council/summary").json()
    assert (
        s["pathVersion"] == "council-v1"
        and s["decisions"] > 0
        and s["splitCount"] == s["decisions"]
        and "council-v1" in s["note"]
    )
    i = next(iter(outcomes(st)))
    d = c.get("/api/council/idea", params={"ideaId": i}).json()["decision"]
    assert (
        d["outcome"] == "shortlist"
        and d["gemini"]["round2"]["verdict"] == "confirm"
        and d["nvidia"]["round1"]["verdict"] == "reject"
    )
    assert c.get("/api/council/idea", params={"ideaId": "zzz"}).json()["decision"] is None
    assert c.post("/api/council/settings", json={"on": False}).json()["enabled"] is False
    assert (
        c.post("/api/council/settings", json={"on": False}, headers={"Origin": "https://evil.example"}).status_code
        == 403
    )


def test_stop_rule_subset_reported_per_path_version(cenv, monkeypatch):
    c, st = cenv
    run(cenv, monkeypatch, {"gemini": {1: "confirm", 2: "confirm"}, "nvidia": {1: "confirm", 2: "confirm"}})
    now = int(time.time())
    ids = list(outcomes(st))
    st.execute(
        "UPDATE ideas SET strategy='champion', status='closed', filled_at=?, closed_at=?, r_multiple=1.5 WHERE id=?",
        (now, now + 5, ids[0]),
    )
    st.execute(
        "INSERT INTO ai_analysis(cache_key,idea_id,model,created_at,result,cost_usd) VALUES('k',?,?,?,?,0)",
        (ids[0], "claude:opus", now - 50, json.dumps({"verdict": "confirm", "direction_view": "none"})),
    )
    st.commit()
    s = council.summary(st)
    assert (
        s["opusConfirmedByPathVersion"].get("council-v1", {}).get("trades") == 1
        and "opus-only-v1" not in s["opusConfirmedByPathVersion"]
    )


# ---------- news provider ----------
def _news_rows(st):
    st.execute(
        "INSERT OR IGNORE INTO news(id,headline,published_at,symbols,source) VALUES('n1','Apple posts record"
        " quarter',?, '[\"AAPL\"]','x')",
        (int(time.time()),),
    )
    st.commit()


def test_news_uses_gemini_when_key_set_and_falls_back_to_nvidia(cenv, monkeypatch):
    c, st = cenv
    try:
        _news_rows(st)
    except Exception:
        pytest.skip("news schema differs")
    (
        st.execute("DELETE FROM news_notes")
        if st.execute("SELECT name FROM sqlite_master WHERE name='news_notes'").fetchone()
        else None
    )
    monkeypatch.setattr(
        gemini,
        "generate",
        lambda *a, **k: json.dumps({"notes": [{"id": "n1", "summary": "Record quarter.", "tag": "earnings"}]}),
    )
    monkeypatch.setattr(nim, "summarise_news", lambda *a, **k: pytest.fail("NVIDIA must not be used when Gemini works"))
    assert council.news_notes(st) >= 1
    assert st.execute("SELECT model FROM news_notes WHERE news_id='n1'").fetchone()["model"].startswith("gemini:")
    st.execute("DELETE FROM news_notes")
    st.commit()

    def bad(*a, **k):
        raise gemini.GeminiError("down")

    monkeypatch.setattr(gemini, "generate", bad)
    monkeypatch.setattr(nim, "summarise_news", lambda c_, limit=12: 7)
    assert council.news_notes(st) == 7


def test_source_has_no_order_code_and_no_engine_imports():
    import pathlib, re as _re

    for n in ("council.py", "council_routes.py"):
        src = (pathlib.Path(council.__file__).parent / n).read_text(encoding="utf-8")
        assert not _re.search(r"^\s*(from|import)\s+.*\b(ingest|backtest|ranker|learn|learn_ml|paper)\b", src, _re.M)
        for bad in (
            "sim_open",
            "place_order",
            "submit_order",
            "UPDATE ideas",
            "INSERT INTO ideas",
            "DELETE FROM ideas",
        ):
            assert bad not in src, bad


def test_long_risk_list_is_shortened_not_refused():
    a = council._parse(
        json.dumps(
            {
                "reviews": [
                    {
                        "idea_id": "x",
                        "verdict": "reject",
                        "direction_view": "none",
                        "reason": "r",
                        "key_risks": list("abcdef"),
                    }
                ]
            }
        ),
        council.R1,
        ["x"],
    )
    assert a["x"]["key_risks"] == list("abcd")
