"""Explorer, the free practice account, and the assets added by Amendment 9."""

import json, sqlite3, time
import pytest
from setocx_desktop import explorer, paperbook
from tradebot import backtest as bt, config, db, ingest, learn, ranker
import numpy as np, pandas as pd

DAY, H = 86400, 3600


def t(i, r, day, **c):
    return {"t": day * DAY + i, "done": day * DAY + i + H, "r": r, "checks": c}


def test_a_check_is_judged_only_with_enough_trades_and_days():
    few = [t(i, 1.0, 1000 + i % 5, news=True) for i in range(60)] + [
        t(i, -1.0, 1000 + i % 5, news=False) for i in range(60)
    ]
    n = explorer.judge(few)[0]
    assert n["state"] == "open" and "Too early" in n["text"] and n["with"] == {"trades": 60, "avgR": 1.0}  # only 5 days
    many = [t(i, 1.0 + i % 3 / 10, 1000 + i % 30, news=True) for i in range(60)] + [
        t(i, -1.0, 1000 + i % 30, news=False) for i in range(60)
    ]
    assert explorer.judge(many)[0]["state"] == "helps"
    assert explorer.judge([{**x, "checks": {"news": not x["checks"]["news"]}} for x in many])[0]["state"] == "hurts"
    assert explorer.judge([])[0]["text"] == "Too early: 0 of 100 trades"


def test_a_verdict_is_final():
    good = [t(i, 1.0 + i % 3 / 10, 1000 + i % 30, news=True) for i in range(60)] + [
        t(i, -1.0, 1000 + i % 30, news=False) for i in range(60)
    ]
    later = [t(i, -1.0, 1040 + i % 30, news=True) for i in range(300)]
    a, b = explorer.judge(good)[0], explorer.judge(good + later)[0]
    assert b["state"] == a["state"] == "helps" and b["at"] == a["at"]


def test_no_difference_ends_as_none():
    rng = np.random.default_rng(1)
    x = [t(i, float(rng.normal()), 1000 + i % 60, news=bool(i % 2)) for i in range(900)]
    assert explorer.judge(x)[0]["state"] == "none"


def _engine(tmp_path, sym="ORCL"):
    p = tmp_path / "e.db"
    c = db.connect(str(p))
    now = int(time.time()) // H * H + 60
    rng = np.random.default_rng(3)
    px = 100.0
    for i in range(24 * 60, 0, -1):
        px *= 1 + rng.normal(0.0004, 0.004)
        ts = now - 60 - i * H
        c.execute(
            "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            (sym, "1h", ts, px, px * 1.002, px * 0.998, px, 1000, "coinbase"),
        )
    c.commit()
    return c, now


def test_explorer_trades_without_news_and_stays_out_of_the_bots_books(tmp_path):
    c, now = _engine(tmp_path)
    ideas = ranker.explore(c, now)
    assert [i["symbol"] for i in ideas] == ["ORCL"]
    k = ideas[0]["risk"]["checks"]
    assert k["news"] is False and set(k) == {"news", "strength", "cost"} and ideas[0]["model_version"] == "explorer-v1"
    assert ranker.rank_all(c, asof=now)[0] == []  # the bot itself needs news
    assert (
        len(ranker.save(c, ideas, strategy=config.STRAT_EXPLORER)) == 1
        and ranker.save(c, ideas, strategy=config.STRAT_EXPLORER) == []
    )
    c.execute("UPDATE ideas SET filled_at=created_at")
    c.commit()
    assert (
        paperbook.bot_trades(c, 0) == []
        and paperbook.bot_trades(c, 0, config.STRAT_ALL) == []
        and paperbook.learning(c, now)["open"] == 0
    )
    b = explorer.book(c, now)
    s = b["account"]["open"][0]
    assert b["open"] == 1 and 50 <= s["stake"] <= 200 and s["who"] == "explorer" and s["checks"]["news"] is False
    p = explorer.page(b)
    assert p["openTrades"][0]["symbol"] == "ORCL" and "account" not in p and json.dumps(p)


def test_news_that_agrees_is_noted(tmp_path):
    c, now = _engine(tmp_path)
    d = 1 if ranker.explore(c, now)[0]["direction"] == "long" else -1
    r = ingest.make_news("x", "1", "Oracle headline", "", "http://x/1", now - H, ["ORCL"], now)
    r["sentiment"] = 0.6 * d
    ingest._store_news(c, [r])
    assert ranker.explore(c, now)[0]["risk"]["checks"]["news"] is True


def test_run_strategies_saves_explorer_and_survives_its_failure(tmp_path, monkeypatch):
    c, now = _engine(tmp_path)
    assert learn.run_strategies(c, now)["explorer"] == 1
    monkeypatch.setattr(ranker, "explore", lambda *a, **k: 1 / 0)
    assert learn.run_strategies(c, now)["explorer"] == 0


def test_added_assets_give_no_training_rows_from_before_they_were_added(tmp_path):
    n = 24 * 90
    at = config.ADDED_AT
    ts = np.arange(at - (n - 200) * H, at + 200 * H, H)
    px = 100 + np.sin(np.arange(n) / 9)
    df = pd.DataFrame({"ts": ts, "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000.0})
    tb = bt.decision_table({"ORCL": df, "AAPL": df.copy()}, {}, config.SETUP_1H)
    lo = {s: min(r[0] for r in tb if r[1] == s) for s in ("ORCL", "AAPL")}
    assert lo["ORCL"] == at and lo["AAPL"] < at - 70 * DAY


def test_added_assets_are_complete_and_never_mixed_up():
    assert config.ADDED <= set(config.STOCKS + config.CRYPTO) and len(config.base()) == 13
    for s in config.ADDED:
        assert s in config.NAMES
    for s in config.CRYPTO:
        assert config.CRYPTO_KEYWORDS[s] and config.normalize_symbol(s.replace("-", "/")) == s
    assert config.normalize_symbol("LTC") == "LTC" and "LTC" not in config.query_symbols(
        "LTC-USD"
    )  # LTC is also a stock


def test_new_assets_get_their_history_at_once(tmp_path, monkeypatch):
    c, now = _engine(tmp_path)
    c.execute("INSERT OR REPLACE INTO meta VALUES('depth_try',?)", (str(now),))
    c.commit()
    got = []
    monkeypatch.setattr(config, "CRYPTO", ["SUI-USD"])
    monkeypatch.setattr(config, "STOCKS", ["ORCL"])
    monkeypatch.setattr(
        ingest, "_ccxt_candles", lambda name, sym, fn, **k: got.append(sym) or [(sym, "1h", now - H, 1, 1, 1, 1, 1, fn)]
    )
    assert ingest.ensure_depth(c, now) == 1 and got == ["SUI-USD"] and ingest.ensure_depth(c, now) == 0
