import json, pathlib, time
from fastapi.testclient import TestClient
from tradebot import api, config, db, features, ingest, paper, ranker, sentiment

BAR = config.BAR_SECONDS
NOW = (int(time.time()) // BAR) * BAR


def up(n=400):
    return [100 * 1.002**i for i in range(n)]


def down(n=400):
    return [200 * 0.998**i for i in range(n)]


def mk(conn, sym, closes, end=None, vol=100, wick=0.01):
    end = end or NOW
    t0 = end - len(closes) * BAR
    for i, c in enumerate(closes):
        conn.execute(
            "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            (sym, config.TIMEFRAME, t0 + i * BAR, c, c * (1 + wick), c * (1 - wick), c, vol, "t"),
        )
    conn.commit()


def news(conn, sym, sent, age=60, n=1, i0=0):
    for i in range(n):
        r = ingest.make_news("t", i0 + i, f"headline {sym} {i0+i}", "", f"http://x/{sym}/{i0+i}", NOW - age, [sym])
        r["sentiment"] = sent
        ingest._store_news(conn, [r])
    conn.commit()


def fresh(tmp_path):
    return db.connect(str(tmp_path / "t.db"))


def test_sentiment_sign():
    assert sentiment.score("Stock surges after record earnings beat") > 0.3
    assert sentiment.score("Company plunges amid lawsuit and hack") < -0.3


def test_keyword_word_boundary():
    assert ingest.tag_crypto("Bitcoin rallies") == ["BTC-USD"]
    assert ingest.tag_crypto("A new solution method for the problem") == []
    assert ingest.tag_crypto("SOL jumps 10%") == ["SOL-USD"]


def test_rss_drops_undated():
    xml = (
        "<rss><channel><item><title>A</title><link>http://x</link></item><item><title>B</title><link>http://y</link><pubDate>Mon,"
        " 01 Jan 2024 10:00:00 GMT</pubDate></item></channel></rss>"
    )
    assert [t for t, *_ in ingest.parse_rss(xml)] == ["B"]


def test_no_idea_without_news(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "AAPL", up())
    assert ranker.rank(conn, min_score=0, asof=NOW) == []


def test_news_must_agree_with_price(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "UP-USD", up())
    news(conn, "UP-USD", -0.8)  # conflicting news
    mk(conn, "MSFT", up())
    news(conn, "MSFT", 0.8)
    mk(conn, "DOWN-USD", down())
    news(conn, "DOWN-USD", -0.8)
    ideas = {i["symbol"]: i for i in ranker.rank(conn, min_score=0, asof=NOW)}
    assert "UP-USD" not in ideas
    assert ideas["MSFT"]["direction"] == "long" and ideas["DOWN-USD"]["direction"] == "short"
    assert ideas["MSFT"]["stop"] < ideas["MSFT"]["entry"] < ideas["MSFT"]["target"]
    assert ideas["DOWN-USD"]["target"] < ideas["DOWN-USD"]["entry"] < ideas["DOWN-USD"]["stop"]
    assert ideas["MSFT"]["news_ids"]


def test_stale_symbol_skipped(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "AAPL", up(), end=NOW - 10 * BAR)
    news(conn, "AAPL", 0.8)
    assert ranker.rank(conn, min_score=0, asof=NOW) == []


def test_point_in_time(tmp_path):
    """Features at asof use only completed bars (ts + bar <= asof) and news published <= asof."""
    conn = fresh(tmp_path)
    mk(conn, "AAPL", up())
    news(conn, "AAPL", 0.8)
    before = ranker.rank(conn, min_score=0, asof=NOW)[0]
    # still-forming bar (ts = NOW) and a future bar, both crashed
    for ts in (NOW, NOW + BAR):
        conn.execute(
            "INSERT OR REPLACE INTO candles VALUES('AAPL',?,?,?,?,?,?,?,?)", (config.TIMEFRAME, ts, 1, 1, 1, 1, 1, "t")
        )
    conn.commit()
    after = ranker.rank(conn, min_score=0, asof=NOW)[0]
    assert before["entry"] == after["entry"] and before["features"] == after["features"]
    # news published after asof is ignored
    news(conn, "AAPL", -0.9, age=-3600, n=5, i0=100)
    assert ranker.rank(conn, min_score=0, asof=NOW)[0]["reasons"] == before["reasons"]


def test_dedupe_open_idea(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "AAPL", up())
    news(conn, "AAPL", 0.8)
    ideas = ranker.rank(conn, min_score=0, asof=NOW)
    assert len(ranker.save(conn, ideas)) == 1
    assert len(ranker.save(conn, ideas)) == 0  # same symbol+direction already open
    conn.execute("UPDATE ideas SET status='hit_stop'")
    conn.commit()
    assert len(ranker.save(conn, ideas)) == 1  # allowed again once closed


def test_paper_settle_costs_and_r(tmp_path):
    conn = fresh(tmp_path)
    created = NOW - 2 * BAR
    conn.execute(
        "INSERT INTO"
        " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at)"
        " VALUES('a','AAPL','stock','long',70,100,98,106,2,'intraday','[]','[]','{}','m',?,?)",
        (created, created + 8 * 3600),
    )
    conn.execute(
        "INSERT INTO candles VALUES('AAPL',?,?,?,?,?,?,?,?)",
        (config.TIMEFRAME, created + BAR, 100, 107, 99, 106, 1, "t"),
    )
    conn.commit()
    assert paper.settle(conn, NOW) == 1
    r = conn.execute("SELECT * FROM ideas").fetchone()
    assert r["status"] == "hit_target" and abs(r["return_pct"] - (6 - 0.10)) < 1e-6  # 5bps x2 sides
    assert abs(r["r_multiple"] - (5.9 / 2)) < 1e-6
    tr = paper.track_record(conn)
    assert tr["paperTrades"] == 1 and tr["avgR"] == r["r_multiple"]


def test_stop_wins_when_both_hit(tmp_path):
    conn = fresh(tmp_path)
    created = NOW - 2 * BAR
    conn.execute(
        "INSERT INTO"
        " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at)"
        " VALUES('a','BTC-USD','crypto','long',70,100,98,106,2,'intraday','[]','[]','{}','m',?,?)",
        (created, created + 8 * 3600),
    )
    conn.execute(
        "INSERT INTO candles VALUES('BTC-USD',?,?,?,?,?,?,?,?)",
        (config.TIMEFRAME, created + BAR, 100, 107, 97, 100, 1, "t"),
    )
    conn.commit()
    paper.settle(conn, NOW)
    assert conn.execute("SELECT status FROM ideas").fetchone()[0] == "hit_stop"


def _idea(conn, direction="long", entry=100, stop=98, target=106, cls="stock", created=None):
    created = created or NOW - 6 * BAR
    conn.execute(
        "INSERT INTO"
        " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at)"
        " VALUES('g','AAPL',?,?,70,?,?,?,2,'intraday','[]','[]','{}','m',?,?)",
        (cls, direction, entry, stop, target, created, created + 8 * 3600),
    )
    return created


def _bar(conn, ts, o, h, l, c):
    conn.execute("INSERT INTO candles VALUES('AAPL',?,?,?,?,?,?,?,?)", (config.TIMEFRAME, ts, o, h, l, c, 1, "t"))


def test_gap_through_stop_exits_at_open(tmp_path):
    conn = fresh(tmp_path)
    c = _idea(conn)
    _bar(conn, c + BAR, 100, 100.5, 99.5, 100)
    _bar(conn, c + 2 * BAR, 95, 96, 94, 95)  # overnight gap far below the 98 stop
    conn.commit()
    paper.settle(conn, NOW)
    r = conn.execute("SELECT * FROM ideas").fetchone()
    assert r["status"] == "hit_stop" and r["exit_price"] == 95  # open, not 98
    assert r["return_pct"] < -5 and r["r_multiple"] < -2  # worse than a clean -1R stop


def test_entry_fills_at_next_bar_open_and_levels_shift(tmp_path):
    conn = fresh(tmp_path)
    c = _idea(conn)  # signal at close 100, stop 98, target 106
    _bar(conn, c + BAR, 101, 101.5, 100.5, 101)  # next bar opens at 101
    _bar(conn, c + 2 * BAR, 101, 108, 100, 107)
    conn.commit()
    paper.settle(conn, NOW)
    r = conn.execute("SELECT * FROM ideas").fetchone()
    assert r["entry"] == 101 and r["stop"] == 99 and r["target"] == 107  # same $ distances from the fill
    assert r["status"] == "hit_target" and r["filled_at"] == c + BAR
    assert abs(r["return_pct"] - ((107 / 101 - 1) * 100 - 0.10)) < 1e-3


def test_unfilled_idea_stays_open(tmp_path):
    conn = fresh(tmp_path)
    c = _idea(conn, created=NOW - BAR // 2)
    conn.commit()
    assert paper.settle(conn, NOW) == 0
    assert conn.execute("SELECT status FROM ideas").fetchone()[0] == "open"


def test_default_setup_sizing_v13(tmp_path):
    import math

    conn = fresh(tmp_path)
    mk(conn, "MSFT", up())
    news(conn, "MSFT", 0.8)
    mk(conn, "BTC-USD", up())
    news(conn, "BTC-USD", 0.8)
    ideas = {i["symbol"]: i for i in ranker.rank(conn, min_score=0, asof=NOW)}
    assert (
        config.TIMEFRAME == "1h"
        and config.DEFAULT_SETUP.atr_mode == "daily"
        and config.DEFAULT_SETUP.model_version == "rules-v1.3-1h-datr"
    )
    for sym, ttl, hz, days in (("MSFT", 168, "1-5 days", 5), ("BTC-USD", 72, "1-3 days", 3)):
        i = ideas[sym]
        d = i["features"]["daily_atr"]
        R = i["entry"] - i["stop"]
        assert abs(R - 1.0 * d) < 1e-3  # stop = 1.0 x DAILY ATR
        tgt = i["target"] - i["entry"]
        assert abs(tgt - d * min(2.0, math.sqrt(days))) < 1e-3  # target = min(2R, 1 x dATR x sqrt(days))
        assert abs(i["risk_reward"] - min(2.0, math.sqrt(days))) < 1e-3  # actual R:R stored
        assert tgt <= d * math.sqrt(days) + 1e-6  # never beyond the typical move (prices are stored with 6 decimals)
        assert (
            i["horizon"] == hz
            and i["expires_at"] - i["created_at"] == ttl * 3600
            and i["model_version"] == "rules-v1.3-1h-datr"
        )
    assert abs(ideas["BTC-USD"]["risk_reward"] - 1.732) < 1e-3 and ideas["MSFT"]["risk_reward"] == 2.0


def test_target_distance_caps_at_typical_move():
    s = config.SETUP_1H
    R, tgt, ok = config.target_distance(s, "BTC-USD", 100.0)
    assert R == 100.0 and abs(tgt - 173.205) < 1e-2 and ok
    R, tgt, ok = config.target_distance(s, "AAPL", 100.0)
    assert tgt == 200.0 and ok
    R, tgt, ok = config.target_distance(config.SETUP_15M, "BTC-USD", 10.0)
    assert R == 15.0 and tgt == 30.0


def test_daily_atr_matches_independent_wilder_calc(tmp_path):
    """Cross-check `ta` against a plain-numpy Wilder ATR on daily bars built from the same hourly data."""
    import numpy as np, pandas as pd
    from tradebot import features

    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up(500), wick=0.01)
    df = pd.DataFrame([dict(r) for r in conn.execute("SELECT * FROM candles ORDER BY ts")])
    g = df.assign(day=df.ts // 86400).groupby("day")
    d = pd.DataFrame({"h": g.high.max(), "l": g.low.min(), "c": g.close.last()})
    tr = np.maximum.reduce([d.h - d.l, (d.h - d.c.shift()).abs().fillna(0), (d.l - d.c.shift()).abs().fillna(0)])
    tr[0] = (d.h - d.l).iloc[0]
    atr = np.full(len(d), np.nan)
    atr[13] = tr[:14].mean()
    for i in range(14, len(d)):
        atr[i] = (atr[i - 1] * 13 + tr[i]) / 14
    mine = features.daily_atr_series(df)
    last_day = df.ts.iloc[-1] // 86400
    assert abs(mine.iloc[-1] - atr[list(d.index).index(last_day) - 1]) / mine.iloc[-1] < 1e-6  # previous completed day
    seen = df.ts // 86400 - df.ts.iloc[0] // 86400
    assert (
        mine[seen < 14].isna().all() and mine[seen >= 14].notna().all()
    )  # NaN (not a number) until 14 completed days exist


def test_daily_atr_ignores_current_day(tmp_path):
    from tradebot import features
    import pandas as pd

    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    df = pd.DataFrame([dict(r) for r in conn.execute("SELECT * FROM candles ORDER BY ts")])
    base = features.daily_atr_series(df)
    d2 = df.copy()
    last_day = d2["ts"].iloc[-1] // 86400
    d2.loc[d2["ts"] // 86400 == last_day, "high"] *= 3  # blow up today's range
    assert features.daily_atr_series(d2).iloc[-1] == base.iloc[-1]


def test_cost_to_risk_filter(tmp_path, monkeypatch):
    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    news(conn, "BTC-USD", 0.8)
    ok = ranker.rank(conn, min_score=0, asof=NOW)
    assert len(ok) == 1 and any("round-trip cost" in r for r in ok[0]["reasons"])
    risk_pct = abs(ok[0]["entry"] - ok[0]["stop"]) / ok[0]["entry"] * 100
    assert 2 * config.COST_BPS["crypto"] / 100 / risk_pct <= 0.15
    # same data, costs raised so round-trip cost > 0.15R -> idea is skipped
    monkeypatch.setitem(config.COST_BPS, "crypto", 0.15 * risk_pct * 100 / 2 * 1.5)
    assert ranker.rank(conn, min_score=0, asof=NOW) == []
    # comparison setup has the filter disabled
    assert (
        len(
            ranker.rank(
                conn, min_score=0, asof=NOW, setup=config.Setup(**{**config.SETUP_1H.__dict__, "max_cost_r": None})
            )
        )
        == 1
    )


def test_cost_filter_can_be_disabled_for_comparison_setup():
    assert config.SETUP_15M.max_cost_r is None and config.SETUP_1H.max_cost_r == 0.15


def test_finnhub_rate_limit_backoff_and_parse(monkeypatch):
    from datetime import datetime, timezone

    calls = {"n": 0}

    class R:
        def __init__(s, code, js, h=None):
            s.status_code, s._j, s.headers = code, js, h or {}

        def json(s):
            return s._j

        def raise_for_status(s):
            assert s.status_code < 400

    def fake_get(url, params=None, headers=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return R(429, None, {"Retry-After": "0"})
        return R(
            200,
            [
                {
                    "id": 1,
                    "datetime": 1700000000,
                    "headline": "AAPL beats estimates",
                    "summary": "",
                    "url": "http://f/1",
                    "source": "x",
                },
                {"id": 2, "datetime": 0, "headline": "undated", "url": "http://f/2"},
            ],
        )

    monkeypatch.setattr(ingest.requests, "get", fake_get)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "FINNHUB_API_KEY", "k")
    out = ingest.finnhub_company_news(
        "AAPL", datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2024, 1, 5, tzinfo=timezone.utc)
    )
    assert calls["n"] == 2 and len(out) == 1 and out[0]["symbols"] == ["AAPL"] and out[0]["published_at"] == 1700000000


def test_backup_stock_bars_never_interleave_with_the_main_source(monkeypatch):
    """Yahoo hours start at :30, Alpaca hours at :00. Side by side they would make two bars per hour and break every
    moving average."""
    conn = db.connect(":memory:")
    t0 = 1_766_000_400 // 3600 * 3600
    bar = lambda ts, src: ingest._row("AAPL", ts, 10, 11, 9, 10, 100, src)
    get = lambda: [
        (r["ts"], r["source"]) for r in conn.execute("SELECT ts, source FROM candles WHERE symbol='AAPL' ORDER BY ts")
    ]
    monkeypatch.setattr(config, "STOCKS", ["AAPL"])
    monkeypatch.setattr(config, "CRYPTO", [])
    monkeypatch.setattr(config, "GENERAL_RSS", [])
    for n in ("alpaca_news", "yahoo_rss_news"):
        monkeypatch.setattr(ingest, n, lambda *a: [])
    monkeypatch.setattr(ingest, "refresh_earnings", lambda *a: None)
    monkeypatch.setattr(config, "FINNHUB_API_KEY", "")
    yahoo = [bar(t0 + 1800 + i * 3600, "yahoo") for i in range(6)]
    monkeypatch.setattr(ingest, "yahoo_candles", lambda s: yahoo)
    monkeypatch.setattr(ingest, "ensure_depth", lambda *a: 0)
    monkeypatch.setattr(config, "ALPACA_KEY_ID", "")
    ingest.run_ingest(conn)
    assert len(get()) == 6  # no Alpaca key yet: Yahoo only
    monkeypatch.setattr(config, "ALPACA_KEY_ID", "k")
    monkeypatch.setattr(config, "ALPACA_SECRET_KEY", "s")
    monkeypatch.setattr(ingest, "alpaca_candles", lambda s, **k: [bar(t0 + i * 3600, "alpaca-iex") for i in range(3)])
    ingest.run_ingest(conn)
    assert get() == [(t0 + i * 3600, "alpaca-iex") for i in range(3)]  # Alpaca works: one clean series
    monkeypatch.setattr(ingest, "alpaca_candles", lambda s, **k: 1 / 0)
    ingest.run_ingest(conn)
    assert get()[3:] == [
        (t0 + 1800 + i * 3600, "yahoo") for i in range(3, 6)
    ]  # outage: Yahoo continues after the last Alpaca bar


def test_live_features_match_the_backtest_features(monkeypatch):
    """Parity: the live path (the bars kept in the database) and the backtest path (the whole history) must agree at the
    same bar."""
    import numpy as np, pandas as pd
    from tradebot import backtest as bt, learn_ml

    n = 24 * 500
    t0 = 1_700_000_000 // 86400 * 86400
    rng = np.random.default_rng(5)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    o = np.r_[c[0], c[:-1]]
    ts = t0 + np.arange(n) * 3600
    df = pd.DataFrame(
        {
            "ts": ts,
            "open": o,
            "high": np.maximum(o, c) * 1.002,
            "low": np.minimum(o, c) * 0.998,
            "close": c,
            "volume": rng.uniform(1, 9, n),
        }
    )
    conn = db.connect(":memory:")
    live = df.iloc[-ingest.DEPTH_DAYS * 24 :]  # what a warmed-up live database holds
    conn.executemany(
        "INSERT INTO candles VALUES('BTC-USD','1h',?,?,?,?,?,?,'coinbase')", live.itertuples(index=False, name=None)
    )
    conn.commit()
    back = {f["bar_ts"]: f for _, _, f, _ in bt.decision_table({"BTC-USD": df}, {}, config.SETUP_1H)}
    ml = learn_ml.ml_frame(df, df)
    seen = {}
    monkeypatch.setattr(
        ranker, "score_symbol", lambda s, candles, *a, **k: seen.update(f=features.compute(candles, config.SETUP_1H))
    )
    for i in range(n - 48, n, 5):
        asof = int(ts[i]) + 3600
        ranker.rank_all(conn, asof=asof, use_news=False)
        f = seen["f"]
        g = back[float(ts[i])]
        assert set(f) == set(g) and all(abs(f[k] - g[k]) <= 1e-6 * max(1e-9, abs(g[k])) for k in f), {
            k: (f[k], g[k]) for k in f
        }
        d = learn_ml._bars_df(conn, "BTC-USD", asof)
        a, b = learn_ml.ml_frame(d, d).iloc[-1], ml.loc[ts[i]]
        assert a.notna().all() and np.allclose(a, b, rtol=1e-6, atol=1e-9)


def test_bars_missed_while_the_pc_was_off_are_downloaded(monkeypatch):
    conn = db.connect(":memory:")
    now = int(time.time())
    asked = []
    monkeypatch.setattr(config, "STOCKS", [])
    monkeypatch.setattr(config, "CRYPTO", ["BTC-USD"])
    monkeypatch.setattr(config, "GENERAL_RSS", [])
    monkeypatch.setattr(ingest, "refresh_earnings", lambda *a: None)
    monkeypatch.setattr(ingest, "ensure_depth", lambda *a: 0)
    for n in ("alpaca_news", "finnhub_company_news"):
        monkeypatch.setattr(ingest, n, lambda *a: [])

    def fake(sym, days):
        asked.append(days)
        return [ingest._row(sym, now - 3600, 1, 1, 1, 1, 1, "coinbase")]

    monkeypatch.setattr(ingest, "CRYPTO_PROVIDERS", [("coinbase", fake)])
    ingest.run_ingest(conn)
    ingest.run_ingest(conn)
    assert asked == [35, 35]
    conn.execute("UPDATE candles SET ts=ts-60*86400")
    ingest.run_ingest(conn)
    assert asked[-1] >= 60


def test_a_finnhub_key_never_reaches_the_stored_error(monkeypatch, tmp_path):
    """requests quotes the full address in its errors, and stored errors are shown on screen and copied every week."""
    import requests, sqlite3

    key = "SECRETKEY1234567890"
    seen = {}
    monkeypatch.setattr(config, "FINNHUB_API_KEY", key)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)

    def get(url, params=None, headers=None, timeout=None):
        r = requests.Response()
        r.status_code = 401
        r.reason = "Unauthorized"
        r.url = requests.Request("GET", url, params=params).prepare().url
        seen.update(url=r.url, headers=headers)
        return r

    monkeypatch.setattr(ingest.requests, "get", get)
    conn = db.connect(":memory:")
    ingest.refresh_earnings(conn, ["AAPL"])
    e = conn.execute("SELECT last_error FROM source_health WHERE name='finnhub-earnings'").fetchone()[0]
    assert "401" in e and key not in e and key not in seen["url"] and seen["headers"]["X-Finnhub-Token"] == key
    db.err(conn, "x", f"bad url https://a.b/c?token=other1&q=1 and {key}")
    assert (
        conn.execute("SELECT last_error FROM source_health WHERE name='x'").fetchone()[0]
        == "bad url https://a.b/c?token=***&q=1 and ***"
    )
    # an error stored by an earlier version is cleaned once, in the database and in its weekly copies
    (tmp_path / "snapshots").mkdir()
    files = [tmp_path / "setocx.db", tmp_path / "snapshots" / "tradebot-20261220.db"]
    for f in files:
        c = db.connect(f)
        c.execute(
            "INSERT INTO source_health VALUES('finnhub-news',1,'for url:"
            " https://finnhub.io/x?symbol=A&token=OLDKEY99',2)"
        )
        c.commit()
        c.close()
    c = db.connect(files[0])
    assert db.scrub_errors(c) == 2 and db.scrub_errors(c) == 0
    c.close()
    for f in files:
        assert (
            "token=***" in sqlite3.connect(f).execute("SELECT last_error FROM source_health").fetchone()[0]
            and b"OLDKEY99" not in f.read_bytes()
        )


def test_nothing_waits_for_a_download(monkeypatch, tmp_path):
    """The update may not hold the database while it waits for a website: the paper account, settings and learning write
    to the same file."""
    import sqlite3

    p = tmp_path / "t.db"
    conn = db.connect(p)
    other = sqlite3.connect(p, timeout=0.05)
    calls = []

    def slow(name, out=(), fail=False):
        def f(*a, **k):
            other.execute("INSERT OR REPLACE INTO meta VALUES('other', ?)", (name,))
            other.commit()
            calls.append(name)  # raises "database is locked" if the update holds it
            if fail:
                raise RuntimeError("down")
            return list(out)

        return f

    monkeypatch.setattr(config, "STOCKS", ["AAPL", "MSFT"])
    monkeypatch.setattr(config, "CRYPTO", ["BTC-USD", "ETH-USD"])
    monkeypatch.setattr(config, "GENERAL_RSS", ["https://a.b/1", "https://c.d/2"])
    t = int(time.time()) // 3600 * 3600
    bar = lambda s, src: ingest._row(s, t - 7200, 1, 1, 1, 1, 1, src)
    locked = lambda: [r[0] for r in conn.execute("SELECT name FROM source_health WHERE last_error LIKE '%locked%'")]
    for down in (False, True):
        calls.clear()
        conn.execute("DELETE FROM meta")
        conn.commit()
        monkeypatch.setattr(
            ingest,
            "_ccxt_candles",
            lambda ex, s, label, **k: slow("depth " + label, [bar(s, label)], down and label == "coinbase")(),
        )
        monkeypatch.setattr(
            ingest,
            "CRYPTO_PROVIDERS",
            [
                ("coinbase", lambda s, days: slow("coinbase", [bar(s, "coinbase")], down)()),
                ("kraken", lambda s, days: slow("kraken", [bar(s, "kraken")])()),
            ],
        )
        monkeypatch.setattr(ingest, "kraken_candles", lambda s, days: slow("second", [bar(s, "kraken")])())
        monkeypatch.setattr(
            ingest, "alpaca_candles", lambda s, **k: slow("alpaca", [bar(x, "alpaca-iex") for x in s], down)()
        )
        monkeypatch.setattr(ingest, "yahoo_candles", lambda s: slow("yahoo", [bar(s, "yahoo")])())
        for n in ("alpaca_news", "finnhub_company_news", "yahoo_rss_news"):
            monkeypatch.setattr(ingest, n, slow(n, fail=down))
        monkeypatch.setattr(ingest, "crypto_rss_news", slow("rss", fail=down))
        monkeypatch.setattr(ingest, "finnhub_earnings_dates", slow("earnings", fail=down))
        for k in ("ALPACA_KEY_ID", "ALPACA_SECRET_KEY", "FINNHUB_API_KEY"):
            monkeypatch.setattr(config, k, "k")
        conn.execute("DELETE FROM earnings_cache")
        conn.commit()
        ingest.run_ingest(conn)
        assert (
            not locked() and not conn.in_transaction and calls.count("earnings") == 2 and calls.count("rss") == 2
        ), locked()
    assert {"depth kraken", "kraken", "yahoo", "finnhub_company_news", "yahoo_rss_news"} <= set(calls)


def test_a_short_coinbase_outage_keeps_the_coinbase_bars(monkeypatch):
    conn = db.connect(":memory:")
    t = int(time.time()) // 3600 * 3600
    bars = lambda src, a, b: [ingest._row("BTC-USD", t - i * 3600, 1, 1, 1, 1, 1, src) for i in range(a, b)]
    monkeypatch.setattr(config, "STOCKS", [])
    monkeypatch.setattr(config, "CRYPTO", ["BTC-USD"])
    monkeypatch.setattr(config, "GENERAL_RSS", [])
    for n in ("ensure_depth", "second_source", "refresh_earnings"):
        monkeypatch.setattr(ingest, n, lambda *a: 0)
    ingest._store_candles(conn, bars("coinbase", 3, 50))
    get = lambda: [r[0] for r in conn.execute("SELECT source FROM candles ORDER BY ts DESC")]
    monkeypatch.setattr(
        ingest,
        "CRYPTO_PROVIDERS",
        [("coinbase", lambda s, days: 1 / 0), ("kraken", lambda s, days: bars("kraken", 0, 50))],
    )
    ingest.run_ingest(conn)
    assert get() == ["kraken"] * 4 + ["coinbase"] * 46  # 3 new bars and the last, maybe unfinished one
    monkeypatch.setattr(ingest, "CRYPTO_PROVIDERS", [("coinbase", lambda s, days: bars("coinbase", 0, 50))])
    ingest.run_ingest(conn)
    assert set(get()) == {"coinbase"}
