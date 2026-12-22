import json, pathlib, time
import pytest
from fastapi.testclient import TestClient
from test_core import mk, up, down, news, NOW, BAR, fresh
from tradebot import api, backtest as bt, config, db, ranker, paper


@pytest.fixture
def app_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "app.db"))
    conn = db.connect()
    for sym in ("SPY", "QQQ", "BTC-USD", "ETH-USD", "AAPL", "MSFT", "NVDA", "AMZN"):
        mk(conn, sym, up())
    news(conn, "SPY", 0.8)
    news(conn, "AMZN", 0.8)
    news(conn, "BTC-USD", 0.8)
    news(conn, "AAPL", -0.8)  # news disagrees with price: exactly one gate fails -> watch
    # MSFT: price up, no news -> one gate fails -> watch.  NVDA: price up + agreeing news but we make it a buy
    news(conn, "NVDA", 0.7, n=2, i0=50)
    ideas, watch = ranker.rank_all(conn, min_score=0, asof=NOW)
    ranker.save(conn, ideas)
    ranker.save_watch(conn, watch)
    db.ok(conn, "coinbase")
    conn.commit()
    return conn


def test_gates_buy_watch_none(app_db):
    ideas, watch = ranker.rank_all(app_db, min_score=0, asof=NOW)
    assert {i["symbol"] for i in ideas} >= {"AMZN", "BTC-USD", "NVDA"} and all(
        i["signal"] in ("buy", "sell") for i in ideas
    )
    w = {i["symbol"]: i for i in watch}
    assert {"AAPL", "MSFT"} <= set(w) and all(i["signal"] == "watch" for i in watch)
    assert not ({i["symbol"] for i in ideas} & set(w))
    assert not ({"SPY", "QQQ"} & ({i["symbol"] for i in ideas} | set(w)))  # benchmarks only: they never get ideas
    # two gates failing (flat price AND no news) -> nothing at all
    flat = [100 + (i % 2) * 0.01 for i in range(400)]
    mk(app_db, "FLAT", flat)
    assert all(i["symbol"] != "FLAT" for i in sum(ranker.rank_all(app_db, min_score=0, asof=NOW), []))
    assert ranker.save(app_db, watch) == []  # watch ideas are never paper-tracked


IDEA_KEYS = {
    "id",
    "ticker",
    "assetClass",
    "direction",
    "signal",
    "confidence",
    "calibrated",
    "entry",
    "stop",
    "target",
    "riskReward",
    "createdAt",
    "expiresAt",
    "horizon",
    "hypothesis",
    "reasons",
    "newsIds",
    "evidenceFor",
    "evidenceAgainst",
    "dataAsOf",
    "validation",
    "risk",
    "priceHistory",
    "status",
    "modelVersion",
}


def check_idea(i, signal=None):
    assert IDEA_KEYS <= set(i)
    assert i["signal"] in ("buy", "sell", "watch") and (signal is None or i["signal"] == signal)
    assert i["validation"] == "unvalidated" and i["calibrated"] is False
    assert isinstance(i["hypothesis"], str) and i["hypothesis"]
    assert i["evidenceAgainst"], "evidenceAgainst is required"
    for e in i["evidenceFor"] + i["evidenceAgainst"]:
        assert e["kind"] in ("news", "technical", "volume", "risk") and e["text"]
    assert set(i["risk"]) == {"stopPct", "costR", "earningsInWindow", "liquidityOk"}
    assert i["risk"]["earningsInWindow"] is None and isinstance(i["risk"]["liquidityOk"], bool)
    assert len(i["priceHistory"]) <= 60


def test_feed_shape_matches_spec_4b(app_db):
    c = TestClient(api.app)
    j = c.get("/api/feed").json()
    assert set(j) == {
        "generatedAt",
        "disclaimer",
        "banner",
        "ideas",
        "watchlist",
        "champion",
        "markets",
        "marketStatus",
        "news",
        "trackRecord",
        "sources",
    }
    assert j["ideas"] and len(j["ideas"]) <= 5 and len(j["watchlist"]) <= 10
    for i in j["ideas"]:
        check_idea(i)
    for i in j["watchlist"]:
        check_idea(i, "watch")
    assert all(i["signal"] in ("buy", "sell") for i in j["ideas"])
    ms = j["marketStatus"]
    assert ms["us"] in ("open", "closed", "pre", "post") and ms["crypto"] == "24/7" and ms["nextChangeAt"].endswith("Z")
    assert {m["symbol"] for m in j["markets"]} == {"SPY", "QQQ", "BTC-USD", "ETH-USD"}
    for m in j["markets"]:
        assert {"symbol", "label", "assetClass", "last", "changePct", "sparkline", "asOf", "isDemo"} <= set(m)
    assert next(m for m in j["markets"] if m["symbol"] == "SPY")["label"] == "SPY · S&P 500 ETF"
    for n in j["news"]:
        assert n["category"] in ("earnings", "macro", "regulation", "deal", "product", "crypto", "other")
        assert {"id", "headline", "source", "url", "publishedAt", "tickers", "sentiment"} <= set(n)
    assert any("moveSincePct" in n for n in j["news"])
    assert c.get(f"/api/ideas/{j['ideas'][0]['id']}").status_code == 200
    assert c.get(f"/api/ideas/{j['watchlist'][0]['id']}").status_code == 200


def test_endpoints_symbols_prices_news_settings(app_db):
    c = TestClient(api.app)
    assert {"symbol": "SPY", "name": "S&P 500 ETF", "assetClass": "stock"} in c.get("/api/symbols").json()
    p = c.get("/api/prices/SPY?tf=1h&range=1m").json()
    assert p and set(p[0]) == {"t", "o", "h", "l", "c", "v"}
    d = c.get("/api/prices/SPY?tf=1d&range=1m").json()
    assert 0 < len(d) < len(p) and set(d[0]) == {"t", "o", "h", "l", "c", "v"}
    assert c.get("/api/prices/SPY?tf=5m").status_code == 400
    assert all("AAPL" in n["tickers"] for n in c.get("/api/news?symbol=AAPL").json())
    cats = {n["category"] for n in c.get("/api/news").json()}
    assert c.get(f"/api/news?category={next(iter(cats))}&limit=3").json()
    s = c.get("/api/settings").json()
    assert (
        set(s) == {"sources", "universe", "modelVersion", "appVersion", "costsBps"} and s["costsBps"]["crypto"] == 15.0
    )


def test_news_categories():
    from tradebot.news_tags import category

    assert category("Apple beats Q4 earnings estimates") == "earnings"
    assert category("Fed signals rate cuts as inflation cools") == "macro"
    assert category("SEC sues exchange over listing") == "regulation"
    assert category("Chipmaker to acquire rival in $5B deal") == "deal"
    assert category("Solana network upgrade goes live", ["SOL-USD"]) in ("product", "crypto")
    assert category("Quiet day", ["BTC-USD"]) == "crypto" and category("Quiet day", ["AAPL"]) == "other"


def test_analytics_null_then_paper_then_flagged_synthetic_backtest(app_db):
    c = TestClient(api.app)
    a = c.get("/api/analytics").json()
    assert (
        a["paper"] is None
        and a["backtest"] is None
        and set(a["benchmarks"]) == {"SPY", "BTC"}
        and a["benchmarks"]["SPY"]
    )
    # closed paper trades -> equity and drawdown in R
    for k, (r, status) in enumerate([(2.0, "hit_target"), (-1.0, "hit_stop"), (-1.0, "hit_stop")]):
        app_db.execute(
            "INSERT INTO"
            " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,status,exit_price,closed_at,return_pct,r_multiple)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"c{k}",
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
                "m",
                1000 + k,
                9999,
                status,
                100,
                2000 + k,
                r,
                r,
            ),
        )
    app_db.commit()
    p = c.get("/api/analytics").json()["paper"]
    assert [x["cumR"] for x in p["equityR"]] == [2.0, 1.0, 0.0] and [x["dd"] for x in p["drawdownR"]] == [
        0.0,
        -1.0,
        -2.0,
    ]
    assert p["trackRecord"]["paperTrades"] == 3
    # a synthetic backtest is stored and ALWAYS flagged
    sconn = bt.synthetic(seed=5, months=9)
    res = bt.evaluate_all(sconn, tune_m=3, holdout_m=1, setups=(config.SETUP_1H,))
    bt.save_run(app_db, res, is_synthetic=True)
    b = c.get("/api/analytics").json()["backtest"]
    assert b["isSynthetic"] is True and {
        "runId",
        "modelVersion",
        "period",
        "metrics",
        "calibration",
        "baselines",
        "isSynthetic",
    } <= set(b)
    assert all({"bucket", "n", "winRate"} == set(x) for x in b["calibration"])
    # nothing in the feed ever claims validation from a synthetic run
    assert all(i["validation"] == "unvalidated" for i in c.get("/api/feed").json()["ideas"])


def test_cli_synthetic_runs_are_flagged_in_report(tmp_path):
    sconn = bt.synthetic(seed=6, months=9)
    res = bt.evaluate_all(sconn, tune_m=3, holdout_m=1, setups=(config.SETUP_1H,))
    note = (
        "**SYNTHETIC DATA (informative news). isSynthetic=true. Harness check only, not evidence about real markets.**"
    )
    bt.write_report(str(tmp_path / "r.md"), res, note)
    assert "SYNTHETIC" in (tmp_path / "r.md").read_text()


def test_sim_post_refused_from_non_localhost_and_works_locally(app_db, monkeypatch):
    c = TestClient(api.app)
    body = {"symbol": "SPY", "side": "long", "qty": 2}
    assert c.post("/api/sim/positions", json=body).status_code == 403
    assert c.post("/api/sim/positions/abc/close").status_code == 403
    assert c.post("/api/admin/refresh").status_code == 403
    assert c.get("/api/sim/positions").json() == []
    monkeypatch.setattr(api, "LOCAL_HOSTS", {"testclient"})
    last = api.last_close(app_db, "SPY")
    pos = c.post("/api/sim/positions", json={**body, "entryPrice": last * 0.9}).json()
    assert pos["symbol"] == "SPY" and pos["markPrice"] == last and pos["pnl"] > 0
    acct = c.get("/api/sim/account").json()
    assert acct["startingBalance"] == config.SIM_START_BALANCE
    cost = last * 0.9 * 2 * 2 * config.COST_BPS["stock"] / 1e4  # same per-side costs as paper
    assert abs(pos["costs"] - cost) < 1e-3 and abs(pos["pnl"] - ((last - last * 0.9) * 2 - cost)) < 1e-3
    assert abs(acct["cash"] - (acct["startingBalance"] - last * 0.9 * 2 - cost)) < 0.02
    assert abs(acct["equity"] - (acct["startingBalance"] + pos["pnl"])) < 0.02
    closed = c.post(f"/api/sim/positions/{pos['id']}/close", json={"exitPrice": last}).json()
    assert closed["exitPrice"] == last and "closedAt" in closed
    acct = c.get("/api/sim/account").json()
    assert acct["unrealisedPnl"] == 0 and acct["realisedPnl"] > 0 and abs(acct["cash"] - acct["equity"]) < 0.02
    assert c.post("/api/sim/positions", json={**body, "side": "flat"}).status_code == 400


def test_sim_refuses_impossible_positions(app_db, monkeypatch):
    c = TestClient(api.app)
    monkeypatch.setattr(api, "LOCAL_HOSTS", {"testclient"})
    H = {"content-type": "application/json"}
    url = "/api/sim/positions"
    for qty, px in (
        ("1000000", "null"),
        ("Infinity", "null"),
        ("NaN", "null"),
        ("0", "null"),
        ("-1", "null"),
        ("1", "-5"),
        ("1", "0"),
        ("1", "Infinity"),
        ("1", "NaN"),
    ):
        r = c.post(url, content=f'{{"symbol":"SPY","side":"long","qty":{qty},"entryPrice":{px}}}', headers=H)
        assert r.status_code == 400, (qty, px)
    assert c.get(url).json() == []
    half = config.SIM_START_BALANCE * 0.5 / 100
    pid = c.post(url, json={"symbol": "SPY", "side": "short", "qty": half, "entryPrice": 100}).json()["id"]
    assert (
        "Too large"
        in c.post(url, json={"symbol": "SPY", "side": "long", "qty": half * 1.5, "entryPrice": 100}).json()["detail"]
    )  # shorts use up room too
    assert c.post(f"{url}/{pid}/close", json={"exitPrice": -1}).status_code == 400


def test_cors_limited_to_localhost(app_db):
    c = TestClient(api.app)
    h = c.options("/api/feed", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in h.headers
    h = c.options("/api/feed", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert h.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_no_trading_code_and_no_broker_clock():
    src = " ".join(p.read_text() for p in pathlib.Path(__file__).parent.parent.glob("tradebot/*.py")).lower()
    for bad in (
        "/v2/orders",
        "/v2/clock",
        "tradingclient",
        "alpaca.trading",
        "place_order",
        "submit_order",
        "orderrequest",
    ):
        assert bad not in src


def test_earnings_in_window_flag(app_db, monkeypatch):
    from datetime import datetime, timezone
    from tradebot import ingest

    monkeypatch.setattr(config, "FINNHUB_API_KEY", "k")
    day = lambda off: datetime.fromtimestamp(NOW + off * 86400, timezone.utc).strftime("%Y-%m-%d")
    monkeypatch.setattr(
        ingest,
        "finnhub_get",
        lambda path, params, **kw: {
            "earningsCalendar": [{"date": day(2), "symbol": params["symbol"]}] if params["symbol"] == "AMZN" else []
        },
    )
    assert ingest.refresh_earnings(app_db, ["AMZN", "NVDA", "BTC-USD"], now=NOW) == 2  # crypto skipped
    assert ingest.refresh_earnings(app_db, ["AMZN"], now=NOW + 60) == 0  # cached
    ideas = {i["symbol"]: i for i in ranker.rank_all(app_db, min_score=0, asof=NOW)[0]}
    assert ideas["AMZN"]["risk"]["earningsInWindow"] is True
    assert any("Earnings release" in e["text"] for e in ideas["AMZN"]["evidence_against"])
    assert ideas["NVDA"]["risk"]["earningsInWindow"] is False
    assert ideas["BTC-USD"]["risk"]["earningsInWindow"] is None
    # earnings outside the 7-day stock horizon do not flag
    app_db.execute("UPDATE earnings_cache SET dates=? WHERE symbol='AMZN'", (json.dumps([day(30)]),))
    app_db.commit()
    assert {i["symbol"]: i for i in ranker.rank_all(app_db, min_score=0, asof=NOW)[0]}["AMZN"]["risk"][
        "earningsInWindow"
    ] is False


def test_paper_progress_is_reported_per_strategy(app_db):
    c = TestClient(api.app)
    pp = c.get("/api/analytics").json()["paperProgress"]
    assert (
        set(pp) == {"champion", "news+price", "spike"}
        and pp["champion"]["target"] == 200
        and pp["champion"]["paperTrades"] == 0
    )
    assert (
        pp["champion"]["open"] >= 1
        and pp["champion"]["status"].startswith("collecting")
        and pp["spike"]["open"] == 0
        and pp["news+price"] == pp["champion"]
    )
    for k, strat in enumerate(("champion", "spike", "spike")):
        ver = config.DEFAULT_SETUP.model_version + ("-spike" if strat == "spike" else "")
        app_db.execute(
            "INSERT INTO"
            " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,status,exit_price,closed_at,return_pct,r_multiple,strategy)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"s{k}",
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
                1000 + k,
                9999,
                "hit_target",
                100,
                2000 + k,
                1.0,
                1.0,
                strat,
            ),
        )
    app_db.execute("UPDATE ideas SET filled_at=created_at+1 WHERE id IN ('s0','s1','s2')")
    app_db.commit()
    pp = c.get("/api/analytics").json()["paperProgress"]
    assert pp["champion"]["paperTrades"] == 1 and pp["spike"]["paperTrades"] == 2 and pp["spike"]["progressPct"] == 1.0
    # the dashboard feed only shows the champion strategy; spike ideas are tracked separately
    app_db.execute("UPDATE ideas SET status='open' WHERE id='s1'")
    app_db.commit()
    assert all(i["id"] != "s1" for i in c.get("/api/feed").json()["ideas"])
