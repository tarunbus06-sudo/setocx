import json, time
from datetime import datetime, timezone
import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_core import mk, up, news, NOW, BAR, fresh
from tradebot import api, backtest as bt, config, db, diagnostics, ingest


# ---------- symbol normalisation (BTCUSD vs BTC-USD bug) ----------
def test_normalize_symbol():
    for raw in ("BTCUSD", "BTC/USD", "btc-usd", "BTCUSDT", "BTC-USDT", "BTC/USDT"):
        assert config.normalize_symbol(raw) == "BTC-USD"
    assert config.normalize_symbol("ETHUSD") == "ETH-USD" and config.normalize_symbol("SOL/USD") == "SOL-USD"
    assert config.normalize_symbol("AAPL") == "AAPL" and config.normalize_symbol("BRK.B") == "BRK.B"
    assert config.normalize_symbol("USD") == "USD"  # not a crypto pair


def test_retag_fixes_stored_news_and_news_reaches_crypto(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    r = ingest.make_news("alpaca-benzinga", 1, "Bitcoin surges", "", "http://x/1", NOW - 3600, ["BTCUSD", "AAPL"])
    ingest._store_news(conn, [r])
    conn.commit()
    from tradebot import ranker

    assert ranker.rank(conn, min_score=0, asof=NOW) == []  # before: crypto got zero news
    assert db.retag_news_symbols(conn) == 1
    assert json.loads(conn.execute("SELECT symbols FROM news").fetchone()[0]) == ["AAPL", "BTC-USD"]
    assert db.retag_news_symbols(conn) == 0  # idempotent
    assert [i["symbol"] for i in ranker.rank(conn, min_score=0, asof=NOW)] == ["BTC-USD"]


# ---------- news history fetch: limit must be None, chunked, crypto format fallback, failures not silent ----------
class FakeItem:
    def __init__(s, i, sym, ts):
        s.id, s.headline, s.summary, s.url, s.created_at, s.symbols = (
            i,
            f"headline {i} {sym}",
            "",
            f"http://f/{i}",
            ts,
            [sym],
        )


class FakeClient:
    def __init__(s, fail_chunk=None):
        s.reqs, s.fail_chunk, s.n = [], fail_chunk, 0

    def get_news(s, req):
        s.reqs.append(req)
        if s.fail_chunk is not None and len(s.reqs) == s.fail_chunk:
            raise RuntimeError("503 partial page")

        class R:
            pass

        r = R()
        r.data = {"news": []}
        sym = req.symbols
        if sym == "BTC/USD":
            return r  # this format returns nothing -> must retry as BTCUSD
        s.n += 1
        r.data = {"news": [FakeItem(s.n, "BTCUSD" if sym == "BTCUSD" else sym, req.start + (req.end - req.start) / 2)]}
        return r


def test_fetch_news_history_limit_none_chunks_and_crypto_format(tmp_path):
    conn = fresh(tmp_path)
    c = FakeClient()
    t0, t1 = datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2024, 10, 1, tzinfo=timezone.utc)
    log = bt.fetch_news_history(conn, c, ["AAPL", "BTC-USD"], t0, t1, chunk_days=90)
    assert all(r.limit is None for r in c.reqs), "limit must be None: alpaca-py's limit is a TOTAL cap across pages"
    assert len([r for r in c.reqs if r.symbols == "AAPL"]) >= 3  # chunked over the range
    assert {r.symbols for r in c.reqs} == {"AAPL", "BTC/USD", "BTCUSD", "BTC"}  # every alias is queried
    assert log["AAPL"]["items"] >= 3 and log["BTC-USD"]["items"] >= 3
    syms = {s for (x,) in conn.execute("SELECT symbols FROM news") for s in json.loads(x)}
    assert "BTC-USD" in syms and "BTCUSD" not in syms  # normalised on storage


def test_fetch_failure_is_recorded_not_silent(tmp_path):
    conn = fresh(tmp_path)
    c = FakeClient(fail_chunk=2)
    log = bt.fetch_news_history(
        conn, c, ["AAPL"], datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2024, 10, 1, tzinfo=timezone.utc)
    )
    assert log["AAPL"]["errors"] and "503" in log["AAPL"]["errors"][0]
    assert conn.execute("SELECT last_error FROM source_health WHERE name='alpaca-news-history'").fetchone()[0]


# ---------- coverage guards ----------
def test_coverage_warnings_flag_gaps_and_low_counts(tmp_path):
    conn = fresh(tmp_path)
    start = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
    for sym in ("AAPL", "ZZZ"):
        for h in range(0, 24 * 100, 1):
            conn.execute(
                "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
                (sym, config.TIMEFRAME, start + h * 3600, 1, 1, 1, 1, 1, "t"),
            )
    # AAPL: plenty in Jan, only 3 in Feb, none in Mar/Apr ; ZZZ (illiquid): none at all
    rows = [ingest.make_news("t", i, f"spy {i}", "", f"http://s/{i}", start + i * 3600, ["AAPL"]) for i in range(30)]
    rows += [
        ingest.make_news("t", 100 + i, f"spy feb {i}", "", f"http://s/f{i}", start + 35 * 86400 + i * 3600, ["AAPL"])
        for i in range(3)
    ]
    ingest._store_news(conn, rows)
    conn.commit()
    w = diagnostics.coverage_warnings(conn)
    text = " | ".join(w)
    assert "AAPL: fewer than 20 items" in text and "2024-02=3" in text
    assert "AAPL: 0 news items" in text and "ZZZ: 0 news items" in text
    assert "fewer than 20" not in " ".join(
        x for x in w if x.startswith("ZZZ")
    )  # low-count rule is for liquid names only
    h = diagnostics.header_md(conn)
    assert "| AAPL | 33 |" in h and "t:33" in h


def test_report_has_warning_header_funnel_and_sections(tmp_path):
    conn = bt.synthetic(seed=2, months=4, stocks=("AAPL",), crypto=("BTC-USD",))
    conn.execute("DELETE FROM news")
    conn.commit()  # no news at all -> must warn loudly
    rep = diagnostics.report(conn, quick=True)
    for s in (
        "## Data used",
        "## a) News coverage",
        "## d) Sentiment distribution",
        "## c) Gate funnel",
        "decision points (valid features + ATR)",
        "trades (top-5 cap, dedupe, fill)",
        "Daily-ATR audit",
    ):
        assert s in rep
    assert "## WARNING: news coverage gaps" in rep  # synthetic 4-month data is below 20/month somewhere or flagged


def test_funnel_is_monotone_and_ends_in_trades(tmp_path):
    conn = bt.synthetic(seed=4, months=6)
    bars, news_ = bt.load_db(conn)
    table = bt.decision_table(bars, news_)
    rows, tsl = bt.bar_rows(bars)
    out, any_n, stages = diagnostics.funnel(table, rows, tsl, config.DEFAULT_SETUP)
    for cls, c in out.items():
        v = [c[s] for s in stages[:7]]
        assert v == sorted(v, reverse=True) and v[0] > 0
        assert c[stages[7]] <= c[stages[6]]


def test_walk_forward_counts_fallback_months():
    # one param set with plenty of trades only late in time -> early windows have < 30 tune trades -> base params +
    # flagged
    months = [f"2024-{m:02d}" for m in range(1, 13)] + [f"2025-{m:02d}" for m in range(1, 5)]
    mk_t = lambda m, r: {"month": m, "r": r, "closed_ts": 0, "t": 0}
    tb = {
        "a": [mk_t(m, 0.1) for m in months[8:] for _ in range(40)],
        "base": [mk_t(m, 0.0) for m in months[:3] for _ in range(2)],
    }
    oos, log, hold, hk, hfb = bt.walk_forward(tb, months, tune_m=4, holdout_m=2, base_key="base")
    assert any(x["fallback"] for x in log) and all(x["params"] == "base" for x in log if x["fallback"])
    assert any(not x["fallback"] and x["params"] == "a" for x in log)


# ---------- spike mode ----------
def spike_row(t, sym, f, z, n, avg, ret, ok=True):
    return (t, sym, f, (0.0, n, [], (0, 0), {"z": z, "n": n, "avg": avg, "ret": ret, "ok": ok}))


def spike_setup():
    conn = bt.synthetic(seed=3, months=3, stocks=(), crypto=("BTC-USD",))
    bars, _ = bt.load_db(conn)
    rows, tsl = bt.bar_rows(bars)
    df = bars["BTC-USD"]
    F = bt.features.compute_frame(df)
    i = len(df) // 2
    f = F.iloc[i].to_dict()
    t = int(df.ts.iloc[i]) + 3600
    return rows, tsl, f, t


def test_spike_rule_requires_spike_then_confirmation_and_consecutive_bars():
    rows, tsl, f, t = spike_setup()
    h = 3600
    run = lambda tab: bt.run_spike(tab, rows, tsl, config.DEFAULT_SETUP)[0]
    good = [spike_row(t - h, "BTC-USD", f, 2.5, 4, 0.5, 0.01), spike_row(t, "BTC-USD", f, 0.0, 0, 0.0, 0.004)]
    tr = run(good)
    assert len(tr) == 1 and tr[0]["direction"] == "long" and tr[0]["t"] == t
    assert (
        run([spike_row(t - h, "BTC-USD", f, 2.5, 4, -0.5, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, -0.004)])[0][
            "direction"
        ]
        == "short"
    )
    assert (
        run([spike_row(t - h, "BTC-USD", f, 2.5, 4, 0.5, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, -0.004)]) == []
    )  # next bar disagrees
    assert (
        run([spike_row(t - h, "BTC-USD", f, 1.9, 4, 0.5, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, 0.004)]) == []
    )  # z below 2
    assert (
        run([spike_row(t - h, "BTC-USD", f, 2.5, 2, 0.5, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, 0.004)]) == []
    )  # fewer than 3 headlines
    assert (
        run([spike_row(t - h, "BTC-USD", f, 2.5, 4, 0.03, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, 0.004)]) == []
    )  # |avg| < 0.05
    assert (
        run([spike_row(t - h, "BTC-USD", f, 2.5, 4, 0.5, 0.0, ok=False), spike_row(t, "BTC-USD", f, 0, 0, 0, 0.004)])
        == []
    )  # warm-up
    assert (
        run([spike_row(t - 2 * h, "BTC-USD", f, 2.5, 4, 0.5, 0.0), spike_row(t, "BTC-USD", f, 0, 0, 0, 0.004)]) == []
    )  # not consecutive


def test_spike_stats_are_causal_and_use_documented_window():
    h = 3600
    t0 = 1_700_000_000 // h * h
    pub = np.array(
        [t0 - 25 * 86400 + k * 13 * h for k in range(46)] + [t0 - 3600 * k for k in range(1, 6)], dtype=float
    )
    pub.sort()
    sent = np.full(len(pub), 0.4)
    t_arr = np.array([t0])
    o = np.array([100.0])
    c = np.array([101.0])
    a = bt.spike_stats(t_arr, pub, sent, o, c)
    assert a["n"][0] == 5 and abs(a["avg"][0] - 0.4) < 1e-9 and a["ok"][0] and a["z"][0] > 2
    more = np.concatenate([pub, [t0 + 10, t0 + 100]])
    s2 = np.concatenate([sent, [-1, -1]])
    b = bt.spike_stats(t_arr, more, s2, o, c)  # headlines AFTER t must not change anything
    assert b["n"][0] == a["n"][0] and b["z"][0] == a["z"][0] and b["avg"][0] == a["avg"][0]
    assert not bt.spike_stats(np.array([t0 - 40 * 86400 + 25 * 3600]), pub, sent, o, c)["ok"][
        0
    ]  # < 20 days after first headline


def test_spike_experiment_end_to_end_and_report(tmp_path):
    conn = bt.synthetic(seed=8, months=8, informative=True, stocks=("SPY",), crypto=("BTC-USD", "ETH-USD"))
    res = bt.evaluate_spike(conn)
    assert res["classes"]["all"]["metrics"]["trades"] > 0 and res["verdict"].startswith(
        ("PASS", "FAIL", "INCONCLUSIVE")
    )
    assert res["passed"] == res["verdict"].startswith("PASS")
    bt.write_spike_report(str(tmp_path / "s.md"), res, "SYNTHETIC")
    assert "pre-registered" in (tmp_path / "s.md").read_text() and "By year" in (tmp_path / "s.md").read_text()


def test_spike_fails_when_too_few_trades():
    conn = bt.synthetic(seed=9, months=3, informative=False, stocks=("SPY",), crypto=("BTC-USD",))
    res = bt.evaluate_spike(conn)
    assert not res["passed"] and "need >= 200" in res["verdict"]


# ---------- invalid runs stay out of Analytics ----------
def test_invalidated_runs_are_excluded_from_analytics(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    sconn = bt.synthetic(seed=5, months=9)
    res = bt.evaluate_all(sconn, tune_m=3, holdout_m=1, setups=(config.SETUP_1H,))
    bt.save_run(conn, res, is_synthetic=False)
    c = TestClient(api.app)
    assert c.get("/api/analytics").json()["backtest"] is not None
    assert bt.invalidate_runs(conn, "invalid: news truncated") == 1
    a = c.get("/api/analytics").json()
    assert a["backtest"] is None and "dataWarnings" in a
    assert bt.invalidate_runs(conn, "x") == 0  # already invalid
    bt.save_run(conn, res, is_synthetic=True)
    assert c.get("/api/analytics").json()["backtest"]["isSynthetic"] is True
    assert (
        "invalid: news truncated" in conn.execute("SELECT params FROM backtest_runs ORDER BY created_at").fetchone()[0]
    )


def test_decision_points_are_every_completed_bar_for_both_alignments():
    conn = bt.synthetic(seed=2, months=3, stocks=("AAPL",), crypto=("BTC-USD",))
    bars, news_ = bt.load_db(conn)
    offs = {s: int(df.ts.iloc[0] % 3600) for s, df in bars.items()}
    assert offs["AAPL"] == 1800 and offs["BTC-USD"] == 0  # stocks :30, crypto :00
    table = bt.decision_table(bars, news_)
    for s, df in bars.items():
        ts = sorted(r[0] for r in table if r[1] == s)
        assert ts == [int(x) + 3600 for x in df.ts.values[40:]], s  # one decision per completed bar, no offset assumed


def test_pass_threshold_is_bonferroni_and_needs_200_trades():
    assert bt.P_THRESHOLD == 0.025 and bt.MIN_TRADES == 200
    m = {"trades": 250, "avg_R": 0.2}
    assert bt.verdict(m, {"random_avg_R": 0.0, "p_value": 0.03}, "x")[0] is False
    assert bt.verdict(m, {"random_avg_R": 0.0, "p_value": 0.02}, "x")[0] is True
    assert bt.verdict({"trades": 199, "avg_R": 0.2}, {"random_avg_R": 0.0, "p_value": 0.001}, "x")[0] is False
    assert bt.verdict(m, {"random_avg_R": 0.3, "p_value": 0.001}, "x")[0] is False


# ---------- aliases ----------
def test_alias_map_and_canonical_storage():
    assert config.query_symbols("GOOGL") == ["GOOGL", "GOOG"]
    assert config.query_symbols("BTC-USD") == ["BTC/USD", "BTCUSD", "BTC"]
    assert config.query_symbols("ETH-USD")[1:] == ["ETHUSD", "ETH"] and config.query_symbols("SOL-USD")[1:] == [
        "SOLUSD",
        "SOL",
    ]
    assert config.query_symbols("AAPL") == ["AAPL"]
    for raw, want in (
        ("GOOG", "GOOGL"),
        ("BTC", "BTC-USD"),
        ("ETHUSD", "ETH-USD"),
        ("SOL", "SOL-USD"),
        ("GOOGL", "GOOGL"),
    ):
        assert config.normalize_symbol(raw) == want


def test_every_alias_is_queried_and_canonical_symbol_stored(tmp_path):
    conn = fresh(tmp_path)

    class C:
        def __init__(s):
            s.reqs = []

        def get_news(s, req):
            s.reqs.append(req.symbols)

            class R:
                pass

            r = R()
            k = len(s.reqs)
            r.data = {
                "news": [
                    FakeItem(
                        1000 + k,
                        {"GOOG": "GOOG", "GOOGL": "GOOGL", "BTC": "BTC", "BTCUSD": "BTCUSD"}.get(req.symbols, "ZZ"),
                        req.start + (req.end - req.start) / 2,
                    )
                ]
            }
            return r

    c = C()
    bt.fetch_news_history(
        conn,
        c,
        ["GOOGL", "BTC-USD"],
        datetime(2026, 5, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        chunk_days=90,
    )
    assert {"GOOGL", "GOOG", "BTC/USD", "BTCUSD", "BTC"} <= set(c.reqs)  # no early stop after the first alias with data
    syms = {s for (x,) in conn.execute("SELECT symbols FROM news") for s in json.loads(x)}
    assert {"GOOGL", "BTC-USD"} <= syms and not ({"GOOG", "BTC", "BTCUSD"} & syms)


def test_live_news_request_expands_aliases(monkeypatch):
    seen = {}

    class FC:
        def __init__(s, *a):
            pass

        def get_news(s, req):
            seen["symbols"] = req.symbols

            class R:
                data = {"news": []}

            return R()

    import alpaca.data.historical.news as nm

    monkeypatch.setattr(nm, "NewsClient", FC)
    ingest.alpaca_news(["GOOGL", "BTC-USD", "AAPL"])
    assert set(seen["symbols"].split(",")) == {"GOOGL", "GOOG", "BTC/USD", "BTCUSD", "BTC", "AAPL"}


def test_benchmarks_get_no_ideas_in_backtest_table():
    conn = bt.synthetic(seed=2, months=3, stocks=("SPY", "AAPL"), crypto=("BTC-USD",))
    bars, news_ = bt.load_db(conn)
    assert {"SPY", "AAPL", "BTC-USD"} == set(bars)  # SPY bars are still loaded for buy-and-hold
    assert {r[1] for r in bt.decision_table(bars, news_)} == {"AAPL", "BTC-USD"}


# ---------- amended news study: fixed params, window, inconclusive ----------
def test_verdict_inconclusive_below_200_trades():
    ok, txt = bt.verdict({"trades": 150, "avg_R": 0.5}, {"random_avg_R": 0.0, "p_value": 0.001}, "x")
    assert ok is False and txt.startswith("INCONCLUSIVE") and "150" in txt
    assert bt.verdict({"trades": 250, "avg_R": -0.1}, {"random_avg_R": 0.0, "p_value": 0.9}, "x")[1].startswith("FAIL")
    assert bt.verdict({"trades": 250, "avg_R": 0.3}, {"random_avg_R": 0.0, "p_value": 0.01}, "x")[1].startswith("PASS")


def test_fixed_news_study_uses_base_params_window_and_classes(tmp_path):
    conn = bt.synthetic(seed=3, months=9, informative=True)
    bars, _ = bt.load_db(conn)
    mid = int(bars["BTC-USD"].ts.iloc[len(bars["BTC-USD"]) // 2])
    res = bt.evaluate_fixed(conn, start_ts=mid, classes=("stock",))
    assert set(res["modes"]) == {"news+price", "price-only"} and res["symbols"] == [
        "AAPL"
    ]  # stocks only, SPY is a benchmark
    assert res["verdict"].startswith(("INCONCLUSIVE", "FAIL", "PASS"))
    full = bt.evaluate_fixed(conn, start_ts=None, classes=("stock",))
    assert full["modes"]["news+price"]["metrics"].get("trades", 0) >= res["modes"]["news+price"]["metrics"].get(
        "trades", 0
    )
    bt.write_fixed_report(str(tmp_path / "f.md"), res, "SYNTHETIC")
    txt = (tmp_path / "f.md").read_text()
    assert "base params only" in txt and "Verdict" in txt


def test_price_reference_mode_only_runs_price_only():
    conn = bt.synthetic(seed=3, months=9)
    res = bt.evaluate_all(conn, tune_m=3, holdout_m=1, setups=(config.SETUP_1H,), modes=("price-only",))
    assert list(res["setups"][config.SETUP_1H.name]["modes"]) == ["price-only"]
    import tempfile, os

    bt.write_report(os.path.join(tempfile.mkdtemp(), "r.md"), res, "ref")  # report works without the news mode


# ---------- live spike (forward paper tracking) ----------
def test_live_spike_idea_needs_spike_then_confirming_bar(tmp_path):
    from tradebot import ranker

    conn = fresh(tmp_path)
    mk(conn, "AMZN", up(500))
    last_ts = NOW - BAR  # last completed bar
    old = [
        ingest.make_news("t", f"o{i}", f"old {i}", "", f"http://o/{i}", NOW - 25 * 86400 + i * 36000, ["AMZN"])
        for i in range(40)
    ]
    spike = [
        ingest.make_news("t", f"s{i}", f"spike {i}", "", f"http://s/{i}", last_ts - 3600 * 2 + i * 600, ["AMZN"])
        for i in range(5)
    ]
    for r in spike:
        r["sentiment"] = 0.6
    for r in old:
        r["sentiment"] = 0.1
    ingest._store_news(conn, old + spike)
    conn.execute("UPDATE candles SET open=close*0.99 WHERE ts=?", (last_ts,))
    conn.commit()  # last completed bar closes up: confirms
    ideas = ranker.rank_spike(conn, asof=NOW)
    assert (
        [i["symbol"] for i in ideas] == ["AMZN"] and ideas[0]["strategy"] == "spike" and ideas[0]["direction"] == "long"
    )
    assert ideas[0]["evidence_against"] and ideas[0]["signal"] == "buy"
    ids = ranker.save(conn, ideas)
    assert len(ids) == 1 and ranker.save(conn, ideas) == []  # deduped within the strategy
    nid = ranker.save(conn, [{**ideas[0], "strategy": "champion"}])  # but strategies are tracked independently
    assert len(nid) == 1
    # a down-closing last bar breaks the confirmation
    conn.execute("UPDATE candles SET close=open*0.98 WHERE ts=?", (last_ts,))
    conn.commit()
    assert ranker.rank_spike(conn, asof=NOW) == []


# ---------- Opus M5 follow-ups ----------
def test_crypto_loader_skips_empty_pages_until_end():
    """SOL before listing: empty pages must not stop the loop (it advances one page window and continues)."""
    conn = fresh(None) if False else db.connect(":memory:")
    bar_ms, page = 3600 * 1000, 300
    listing = 1_000_000 * 3600 * 1000 + 5 * page * bar_ms  # data only exists from here
    end = listing + 2 * page * bar_ms

    class Ex:
        calls = []

        def fetch_ohlcv(s, sym, tf, since=None, limit=None):
            s.calls.append(since)
            if since + limit * bar_ms <= listing:
                return []
            start = max(since, listing)
            n = min(limit, (end - start) // bar_ms)
            return [[start + i * bar_ms, 1, 2, 0.5, 1.5, 10] for i in range(n)]

    ex = Ex()
    n = bt.fetch_crypto_history(conn, ex, "SOL-USD", config.SETUP_1H, listing - 20 * page * bar_ms, end)
    assert n == 2 * page and len(ex.calls) > 10  # kept going past the empty pages
    assert conn.execute("SELECT MIN(ts) FROM candles").fetchone()[0] == listing // 1000

    class Dead:
        def fetch_ohlcv(s, *a, **k):
            return []

    assert bt.fetch_crypto_history(conn, Dead(), "X-USD", config.SETUP_1H, 0, 100 * page * bar_ms) == 0  # terminates


def test_coverage_warns_when_symbol_has_no_data_before_requested_start(tmp_path):
    conn = fresh(tmp_path)
    req = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
    conn.execute("INSERT OR REPLACE INTO meta VALUES('fetch_start', ?)", (str(req),))
    first = int(datetime(2021, 9, 1, tzinfo=timezone.utc).timestamp())
    for i in range(100):
        conn.execute("INSERT INTO candles VALUES('SOL-USD',?,?,1,1,1,1,1,'t')", (config.TIMEFRAME, first + i * 3600))
    conn.commit()
    w = diagnostics.coverage_warnings(conn)
    assert any(x.startswith("SOL-USD: no price data before 2021-09-01") and "requested from 2020-01-01" in x for x in w)


def test_banner_and_exploratory_runs_in_analytics(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    c = TestClient(api.app)
    assert c.get("/api/feed").json()["banner"] == "Backtests found no edge after costs. Ideas are research only."
    assert c.get("/api/analytics").json()["banner"] == config.RESEARCH_BANNER
    sconn = bt.synthetic(seed=5, months=9)
    ref = bt.evaluate_all(sconn, tune_m=3, holdout_m=1, setups=(config.SETUP_1H,), modes=("price-only",))
    bt.save_run(conn, ref, is_synthetic=False, label="price-only reference (v1.3 sizing)")
    fixed = bt.evaluate_fixed(sconn, classes=("stock",))
    bt.save_fixed_run(conn, fixed, is_synthetic=False)
    a = c.get("/api/analytics").json()
    labels = {r["label"]: r for r in a["backtests"]}
    assert set(labels) == {
        "price-only reference (v1.3 sizing)",
        "news+price (exploratory: seen before test, not evidence)",
    }
    ex = labels["news+price (exploratory: seen before test, not evidence)"]
    assert ex["exploratory"] is True and "not evidence" in ex["note"] and ex["verdict"]
    assert (
        labels["price-only reference (v1.3 sizing)"]["exploratory"] is False
        and labels["price-only reference (v1.3 sizing)"]["isSynthetic"] is False
    )
    assert a["backtest"]["label"] == "price-only reference (v1.3 sizing)"  # headline run is never an exploratory one
    assert {"stock", "crypto"} <= set(
        labels["price-only reference (v1.3 sizing)"]["baselines"]
    )  # buy-and-hold shown beside it
    monkeypatch.setattr(config, "VALIDATION", "backtested")
    assert c.get("/api/feed").json()["banner"] is None


def test_forward_counter_spans_rules_v13_family_but_not_older_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    c = TestClient(api.app)

    def add(i, ver, strat="champion"):
        conn.execute(
            "INSERT INTO"
            " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,status,exit_price,closed_at,return_pct,r_multiple,strategy)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                i,
                "X",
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
                ver,
                int(time.time()) - 86400,
                9999999999,
                "hit_target",
                100,
                int(time.time()),
                1.0,
                1.0,
                strat,
            ),
        )

    cur = config.DEFAULT_SETUP.model_version
    add("a", cur)
    add("b", cur)
    add("c", "rules-v1.2-old")
    add("e", "rules-v1.3.w2")
    conn.execute("UPDATE ideas SET filled_at=created_at+1")
    conn.commit()
    p = c.get("/api/analytics").json()["paperProgress"]["champion"]
    # the system record counts every rules-v1.3 family champion (promotions are pre-registered); pre-freeze versions
    # never count
    assert (
        p["paperTrades"] == 3
        and p["modelVersion"] == cur
        and p["target"] == 200
        and p["status"].startswith("collecting: 3/200 trades")
    )
    add("d", cur + "-spike", "spike")
    conn.execute("UPDATE ideas SET filled_at=created_at+1")
    conn.commit()
    assert c.get("/api/analytics").json()["paperProgress"]["spike"]["paperTrades"] == 1


def test_rules_v13_are_frozen():
    """Forward test is frozen to rules-v1.3. If this fails you changed a rule: bump model_version (which resets the
    forward counter)."""
    from tradebot import ranker

    s = config.SETUP_1H
    snap = {
        "version": s.model_version,
        "stop_mult": s.stop_mult,
        "max_target_r": s.max_target_r,
        "horizon_days": s.horizon_days,
        "ttl_h": s.ttl_h,
        "max_cost_r": s.max_cost_r,
        "tf": s.timeframe,
        "atr_mode": s.atr_mode,
        "W": ranker.W,
        "half_life": ranker.NEWS_HALF_LIFE_H,
        "min_news": ranker.MIN_NEWS_SENT,
        "cost_bps": config.COST_BPS,
        "slip": config.STOP_SLIPPAGE_BPS,
        "stale": config.STALE_BARS,
    }
    assert snap == {
        "version": "rules-v1.3-1h-datr",
        "stop_mult": 1.0,
        "max_target_r": 2.0,
        "horizon_days": {"stock": 5, "crypto": 3},
        "ttl_h": {"stock": 168, "crypto": 72},
        "max_cost_r": 0.15,
        "tf": "1h",
        "atr_mode": "daily",
        "W": {"trend": 0.30, "momentum": 0.20, "news": 0.35, "volume": 0.15},
        "half_life": 2,
        "min_news": 0.05,
        "cost_bps": {"stock": 5.0, "crypto": 15.0},
        "slip": 5.0,
        "stale": 3,
    }


def test_spike_run_can_be_saved_and_shows_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "a.db"))
    conn = db.connect()
    s = bt.synthetic(seed=8, months=6, informative=True, stocks=("AAPL",), crypto=("BTC-USD",))
    res = bt.evaluate_spike(s, classes=("stock",))
    bt.save_spike_run(conn, res, is_synthetic=True)
    a = TestClient(api.app).get("/api/analytics").json()
    r = a["backtests"][0]
    assert (
        r["label"] == "news-spike (pre-registered, run once)"
        and r["isSynthetic"] is True
        and r["verdict"].startswith(("PASS", "FAIL", "INCONCLUSIVE"))
    )


def test_old_database_gets_the_strategy_column(tmp_path):
    import sqlite3

    p = str(tmp_path / "old.db")
    c = sqlite3.connect(p)
    c.executescript(db.SCHEMA.replace("strategy TEXT DEFAULT 'champion', ", ""))
    c.execute("INSERT INTO ideas(id,symbol,status) VALUES('a','X','open')")
    c.commit()
    c.close()
    assert db.connect(p).execute("SELECT strategy FROM ideas").fetchone()[0] == "champion"


def test_retired_ideas_do_not_enter_the_track_record(tmp_path):
    from tradebot import paper

    conn = db.connect(str(tmp_path / "r.db"))
    conn.execute(
        "INSERT INTO ideas(id,symbol,direction,status,created_at,closed_at,strategy) VALUES('a','X','long','retired"
        " (old rules)',1,2,'news+price')"
    )
    conn.execute(
        "INSERT INTO ideas(id,symbol,direction,status,created_at,closed_at,return_pct,r_multiple)"
        " VALUES('b','X','long','hit_target',1,2,1.0,2.0)"
    )
    conn.commit()
    conn = db.connect(str(tmp_path / "r.db"))  # reopening renames the old strategy
    assert conn.execute("SELECT strategy FROM ideas WHERE id='a'").fetchone()[0] == "champion"
    t = paper.track_record(conn)
    assert t["paperTrades"] == 1 and t["avgR"] == 2.0


def test_an_idle_backup_source_is_standby_but_a_dead_main_source_is_stale(tmp_path):
    from tradebot import api

    c = db.connect(str(tmp_path / "s.db"))
    now = 1_800_000_000

    def put(n, age):
        c.execute("INSERT OR REPLACE INTO source_health(name,last_ok_at) VALUES(?,?)", (n, now - age))

    put("coinbase", 60)
    put("kraken", 99999)
    s = {x["name"]: x for x in api.sources(c, now)}
    assert not s["kraken"]["stale"] and s["kraken"]["standby"] and not s["coinbase"]["stale"]
    put("coinbase", 99999)
    assert all(x["stale"] for x in api.sources(c, now))
