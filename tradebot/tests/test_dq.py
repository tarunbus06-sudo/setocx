"""Rule DQ-1: stale feed guard."""

import json
from datetime import datetime, timezone
from tradebot import api, backtest as bt, config, db, dq, ingest, learn, paper, ranker
from test_core import BAR, NOW, fresh, mk, news, up


def ts(y, m, d, h, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp())


def bar(t, c=100.0, vol=5.0, o=None, h=None, l=None):
    return {
        "ts": t,
        "open": c if o is None else o,
        "high": c * 1.001 if h is None else h,
        "low": c * 0.999 if l is None else l,
        "close": c,
        "volume": vol,
    }


def flat(t, c=100.0, vol=0.0):
    return {"ts": t, "open": c, "high": c, "low": c, "close": c, "volume": vol}


def freeze(conn, sym, n, end=NOW):
    """The last n completed bars get no trades at the last price."""
    c = conn.execute("SELECT close FROM candles WHERE symbol=? AND ts=?", (sym, end - (n + 1) * BAR)).fetchone()[0]
    conn.execute(
        "UPDATE candles SET open=?, high=?, low=?, close=?, volume=0 WHERE symbol=? AND ts>=? AND ts<?",
        (c, c, c, c, sym, end - n * BAR, end),
    )
    conn.commit()


def mask(sym, bars, **k):
    return [
        bool(x)
        for x in dq.frozen_mask(
            sym, *([b[c] for b in bars] for c in ("ts", "open", "high", "low", "close", "volume")), BAR, **k
        )
    ]


# ---------- frozen detection ----------
def test_frozen_needs_two_quiet_bars_in_a_row():
    one = [bar(0), flat(BAR), bar(2 * BAR)]
    two = [bar(0), flat(BAR), flat(2 * BAR), bar(3 * BAR)]
    assert mask("BTC-USD", one) == [False] * 3
    assert mask("BTC-USD", two) == [False, False, True, False]  # causal: known from the second quiet bar
    assert mask("BTC-USD", two, whole_run=True) == [False, True, True, False]
    assert mask("BTC-USD", [flat(0, vol=0.0002), flat(BAR)]) == [False, True]  # 19 Dec 2026: one tiny trade, then none
    assert mask("BTC-USD", [bar(0, vol=0), bar(BAR, vol=0)]) == [False, True]  # no volume is enough
    assert mask("BTC-USD", [flat(0, vol=3), flat(BAR, vol=3)]) == [False, True]  # one price all hour is enough
    assert mask("BTC-USD", [flat(0), flat(5 * BAR)]) == [False, False]  # not consecutive hours
    assert mask("AAPL", two) == [False] * 4  # crypto only


def test_stale_reasons_for_crypto():
    good = [bar(i * BAR) for i in range(5)]
    asof = 5 * BAR
    assert dq.stale_reason("BTC-USD", good, asof, BAR) is None
    assert dq.stale_reason("BTC-USD", good[:3] + [flat(3 * BAR), flat(4 * BAR)], asof, BAR) == "frozen prices"
    assert dq.stale_reason("BTC-USD", good, asof + 2 * BAR, BAR) is None and "no trade" in dq.stale_reason(
        "BTC-USD", good, asof + 2 * BAR + 1, BAR
    )
    assert dq.stale_reason("BTC-USD", good, asof, BAR, alt_close=100.4) is None and "Kraken" in dq.stale_reason(
        "BTC-USD", good, asof, BAR, alt_close=101.0
    )


def test_stocks_are_checked_only_in_session():
    fri = [bar(ts(2026, 12, 18, h)) for h in (18, 19, 20)]
    assert dq.stale_reason("AAPL", fri, ts(2026, 12, 19, 18), BAR) is None  # Saturday
    assert dq.stale_reason("AAPL", fri, ts(2026, 12, 21, 13), BAR) is None  # Monday before the open
    assert dq.stale_reason("AAPL", fri, ts(2026, 12, 21, 15), BAR) is None  # first 2 hours: 2 bars cannot exist yet
    assert "no trade" in dq.stale_reason("AAPL", fri, ts(2026, 12, 21, 18), BAR)  # in session and silent
    assert dq.stale_reason("AAPL", [bar(ts(2026, 12, 21, 17))], ts(2026, 12, 21, 18), BAR) is None
    assert dq.stale_reason("AAPL", fri, ts(2026, 12, 25, 18), BAR) is None  # holiday


# ---------- no new ideas, log, red dot ----------
def test_frozen_symbol_gets_no_idea_and_is_logged(tmp_path, monkeypatch):
    conn = fresh(tmp_path)
    for s in ("BTC-USD", "ETH-USD"):
        mk(conn, s, up())
        news(conn, s, 0.8)
    assert {i["symbol"] for i in ranker.rank(conn, min_score=0, asof=NOW)} == {"BTC-USD", "ETH-USD"}
    freeze(conn, "BTC-USD", 2)
    conn.execute("UPDATE candles SET source='coinbase'")
    db.ok(conn, "coinbase")
    conn.commit()
    ideas, watch = ranker.rank_all(conn, min_score=0, asof=NOW)
    assert {i["symbol"] for i in ideas + watch} == {"ETH-USD"}
    learn.run_strategies(conn, NOW)
    learn.run_strategies(conn, NOW)
    assert {r["symbol"] for r in conn.execute("SELECT symbol FROM ideas")} == {"ETH-USD"}
    log = conn.execute("SELECT * FROM dq_log").fetchall()
    assert [(r["symbol"], r["message"], r["reason"]) for r in log] == [
        ("BTC-USD", "skipped: stale feed", "frozen prices")
    ]  # one row per bar
    s = next(x for x in api.sources(conn) if x["name"] == "coinbase")
    assert s["fault"] and s["stale"] and "BTC-USD" in s["error"]
    mk(conn, "BTC-USD", up())
    dq.check(conn, NOW)  # trading again
    conn.execute("UPDATE candles SET source='coinbase'")
    assert not any(x.get("fault") for x in api.sources(conn))


def test_second_source_blocks_a_wrong_price(tmp_path, monkeypatch):
    conn = fresh(tmp_path)
    monkeypatch.setattr(config, "CRYPTO", ["BTC-USD"])
    mk(conn, "BTC-USD", up())
    news(conn, "BTC-USD", 0.8)
    conn.execute("UPDATE candles SET source='coinbase'")
    conn.commit()
    last = conn.execute("SELECT MAX(close) FROM candles").fetchone()[0]
    calls = []

    def kraken(sym, days):
        calls.append(sym)
        return [ingest._row(sym, NOW - BAR, last, last, last, last * 1.01, 3, "kraken")]

    assert (
        ingest.second_source(conn, NOW, kraken) == 1
        and ingest.second_source(conn, NOW, kraken) == 0
        and calls == ["BTC-USD"]
    )  # once per bar
    assert ranker.rank(conn, min_score=0, asof=NOW) == []
    bars, _ = bt.load_db(conn)  # the backtest sees the same second source
    assert dq.stale_mask("BTC-USD", bars["BTC-USD"], BAR).tolist() == [False] * 399 + [True]


# ---------- live and backtest agree ----------
def test_backtest_skips_exactly_the_bars_live_skips(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    news(conn, "BTC-USD", 0.8, age=30 * BAR)
    freeze(conn, "BTC-USD", 4, end=NOW - 10 * BAR)
    bars, nws = bt.load_db(conn)
    table = {t: ranker.evaluate(s, f, n, t) is not None for t, s, f, n in bt.decision_table(bars, nws)}
    live = {}
    for t in range(NOW - 24 * BAR, NOW + 1, BAR):
        live[t] = any(i["symbol"] == "BTC-USD" for i in ranker.rank(conn, min_score=-1e9, asof=t))
    assert live == {t: table[t] for t in live}
    assert [t for t in live if not live[t]] == [NOW - 12 * BAR, NOW - 11 * BAR, NOW - 10 * BAR]  # quiet bars 2, 3 and 4


# ---------- open ideas wait for a good bar ----------
def test_no_settling_on_frozen_bars():
    # signal at 0: fill at bar 0. Bars 1-3 are quiet at a price below the stop; bar 4 trades again
    bars = dq.mark("BTC-USD", [bar(0), bar(BAR), flat(2 * BAR), flat(3 * BAR, c=90.0), flat(4 * BAR, c=90.0)], BAR)
    r = paper.simulate("long", "crypto", 100, 95, 110, 0, 72 * BAR, bars, 5 * BAR)
    assert r["status"] is None  # 90 is under the stop, but nobody could trade there
    r = paper.simulate("long", "crypto", 100, 95, 110, 0, 72 * BAR, bars + [bar(5 * BAR, c=92.0)], 6 * BAR)
    assert (
        r["status"] == "hit_stop" and r["closed_ts"] == 5 * BAR and r["exit_price"] == 92.0
    )  # the next good bar opens below the stop


def test_expiry_during_a_freeze_settles_on_the_next_good_bar():
    bars = dq.mark("BTC-USD", [bar(0), bar(BAR), flat(2 * BAR), flat(3 * BAR), flat(4 * BAR)], BAR)
    sim = lambda b, asof: paper.simulate("long", "crypto", 100, 90, 120, 0, 4 * BAR, b, asof)
    assert sim(bars, 5 * BAR)["status"] is None
    r = sim(bars + [bar(5 * BAR, c=101.0)], 6 * BAR)
    assert r["status"] == "expired" and r["exit_price"] == 101.0 and r["closed_ts"] == 5 * BAR
    ts_ = [b["ts"] for b in bars] + [5 * BAR]
    assert (
        bt._until_settled(bars + [bar(5 * BAR)], ts_, 0, 4 * BAR)[-1]["ts"] == 5 * BAR
    )  # the backtest looks just as far


def test_live_settle_waits_and_fills_only_on_good_bars(tmp_path):
    conn = fresh(tmp_path)
    t0 = NOW - 10 * BAR
    mk(conn, "BTC-USD", up(60), end=t0)
    g = conn.execute("SELECT close FROM candles WHERE ts=?", (t0 - BAR,)).fetchone()[0]
    conn.execute(
        "INSERT INTO ideas(id,symbol,asset_class,direction,entry,stop,target,created_at,expires_at,status,features)"
        " VALUES('a','BTC-USD','crypto','long',?,?,?,?,?,'open','{}')",
        (g, g * 0.95, g * 1.1, t0, t0 + 72 * BAR),
    )
    c = g * 0.8  # the feed stops at a price below the stop: the signal bar and the next two
    for i in range(3):
        conn.execute(
            "INSERT OR REPLACE INTO candles VALUES('BTC-USD',?,?,?,?,?,?,0,'t')",
            (config.TIMEFRAME, t0 - BAR + i * BAR, c, c, c, c),
        )
    conn.commit()
    paper.settle(conn, t0 + 2 * BAR)
    r = conn.execute("SELECT status, filled_at FROM ideas").fetchone()
    assert r["status"] == "open" and r["filled_at"] is None  # the bars after the signal are frozen: no fill, no stop
    conn.execute(
        "INSERT INTO candles VALUES('BTC-USD',?,?,?,?,?,?,9,'t')",
        (config.TIMEFRAME, t0 + 2 * BAR, g, g * 1.001, g * 0.999, g),
    )
    conn.commit()
    paper.settle(conn, t0 + 3 * BAR)
    r = conn.execute("SELECT status, filled_at, entry FROM ideas").fetchone()
    assert r["filled_at"] == t0 + 2 * BAR and r["entry"] == g


# ---------- ideas already made from frozen prices ----------
def test_old_ideas_from_frozen_prices_are_tagged_and_not_counted(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    freeze(conn, "BTC-USD", 2)

    def idea(i, bar_ts):
        conn.execute(
            "INSERT INTO"
            " ideas(id,symbol,asset_class,direction,strategy,signal,model_version,features,created_at,expires_at,filled_at,closed_at,status,return_pct,r_multiple)"
            " VALUES(?,'BTC-USD','crypto','long','champion','buy','rules-v1.3-1h-datr',?,?,?,?,?,'hit_target',1,2)",
            (i, json.dumps({"bar_ts": bar_ts}), bar_ts + BAR, NOW + 9 * BAR, NOW, NOW),
        )

    idea("good", NOW - 5 * BAR)
    idea("first", NOW - 2 * BAR)
    idea("second", NOW - BAR)
    conn.execute("ALTER TABLE ideas DROP COLUMN data_fault")
    conn.commit()
    conn.close()
    conn = fresh(tmp_path)
    assert {r["id"]: r["data_fault"] for r in conn.execute("SELECT id, data_fault FROM ideas")} == {
        "good": 0,
        "first": 1,
        "second": 1,
    }
    assert (
        paper.track_record(conn)["paperTrades"] == 1
        and learn.system_record(conn)["metrics"]["trades"] == 1
        and learn.system_record(conn)["dataFaultExcluded"] == 2
    )
    conn.execute("UPDATE ideas SET reasons='[]', news_ids='[]'")
    d = api.idea_from_row(conn, conn.execute("SELECT * FROM ideas WHERE id='first'").fetchone())
    assert d["dataFault"] and "frozen" in d["evidenceAgainst"][0]["text"]


# ---------- the first training after the fix is labelled ----------
def test_first_training_after_the_fix_is_labelled(tmp_path):
    from tradebot import learn_ml

    before, first, later = (ts(2026, 12, d, 0) for d in (20, 27, 27))
    later += 7 * 86400
    assert (
        dq.data_note(before) is None
        and dq.data_note(later) is None
        and dq.data_note(first)["label"] == "data changed (DQ-1)"
    )
    res = lambda *a, **k: {"status": "insufficient data", "params": None, "cutoff": a[1]}
    for c in (before, first, later):
        conn = db.connect(str(tmp_path / f"{c}.db"))
        learn.run_cutoff(conn, c, c, retrain_fn=res)
        learn_ml.run_cutoff(conn, c, c, retrain_fn=res)
        a = learn.analytics_block(conn, c)
        got = [
            a["challenger"]["lastRun"]["dataNote"],
            learn_ml.analytics_block(conn, c)["model"]["dataNote"],
            *(p["dataNote"] for p in a["promotions"]),
        ]
        assert len(got) >= 3 and all(bool(x) == (c == first) for x in got)
        learn_ml.write_report(res(conn, c), str(tmp_path / "r.md"))
        assert ("data changed (DQ-1)" in (tmp_path / "r.md").read_text()) == (c == first)


# ---------- ideas that never count do not block new ones (Amendment 5) ----------
def test_uncounted_open_idea_does_not_block_but_a_clean_one_does(tmp_path):
    conn = fresh(tmp_path)
    mk(conn, "BTC-USD", up())
    news(conn, "BTC-USD", 0.6)
    ideas = ranker.rank(conn, asof=NOW)
    assert ideas
    for tag in ("data_fault", "pre_parity"):
        old = ranker.save(conn, ideas)
        assert len(old) == 1
        assert ranker.save(conn, ideas) == []  # a clean open idea still blocks
        conn.execute(f"UPDATE ideas SET {tag}=1 WHERE id=?", old)
        conn.commit()
        new = ranker.save(conn, ideas)
        assert len(new) == 1 and new != old
        r = conn.execute("SELECT COALESCE(data_fault,0)+COALESCE(pre_parity,0) t FROM ideas WHERE id=?", new).fetchone()
        assert r["t"] == 0  # the new one is not tagged itself
        assert conn.execute("SELECT status FROM ideas WHERE id=?", old).fetchone()["status"] == "open"
        conn.execute("UPDATE ideas SET status='expired'")
        conn.commit()
