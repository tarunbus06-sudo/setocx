"""Phase 1: paper account, Today, forecasts, trade memory, Obsidian notes, real-trade log. Prices here are made up for
the tests. No test uses the network."""

import json, os, re, time
import numpy as np, pandas as pd
import pytest
from test_desktop import env  # noqa: F401
from test_vault import v, eng, bars, put, SUN, FRI, H  # noqa: F401

DAY = 86400
BTC = "BTC-USD"


@pytest.fixture
def m(v, monkeypatch):
    from setocx_desktop import bookdb, commands, forecast, memory, paperbook, paths, today, tradenotes, trust

    class M:
        pass

    M.c, M.vault, M.tmp = v
    M.bookdb, M.commands, M.forecast, M.memory, M.pb, M.paths, M.today, M.notes, M.trust = (
        bookdb,
        commands,
        forecast,
        memory,
        paperbook,
        paths,
        today,
        tradenotes,
        trust,
    )
    monkeypatch.setattr(M.paths, "memory_dir", lambda: M.tmp / "Trade-Memory")
    paperbook._rules.update(key=None, rules=[])
    today._why.update(key=None, data=None)
    from setocx_desktop import paper_routes

    monkeypatch.setattr(paper_routes, "notes", lambda: None)
    return M


def idea(
    i,
    sym=BTC,
    strategy="champion",
    d="long",
    entry=100.0,
    stop=95.0,
    target=110.0,
    at=0,
    exp=None,
    filled=None,
    closed=None,
    status="open",
    r=None,
    ret=None,
    score=50,
    feats=None,
    xp=None,
):
    cls = "crypto" if sym.endswith("-USD") else "stock"
    c = eng()
    row = {
        "id": i,
        "symbol": sym,
        "asset_class": cls,
        "direction": d,
        "entry": entry,
        "stop": stop,
        "target": target,
        "created_at": at,
        "expires_at": exp or at + 5 * DAY,
        "strategy": strategy,
        "status": status,
        "filled_at": filled,
        "closed_at": closed,
        "r_multiple": r,
        "return_pct": ret,
        "exit_price": xp,
        "score": score,
        "hypothesis": "Test idea",
        "horizon": "1-3 days",
        "signal": "buy",
        "evidence_for": json.dumps([{"kind": "trend", "text": "SMA10 above SMA30 by 1.2%", "value": 0.5}]),
        "evidence_against": json.dumps([]),
        "reasons": "[]",
        "news_ids": "[]",
        "risk": "{}",
        "risk_reward": 2.0,
        "data_as_of": at,
        "features": json.dumps(feats or {"rsi": 55.0, "vol_ratio": 1.0, "ret_24": 0.01}),
    }
    have = {x[1] for x in c.execute("PRAGMA table_info(ideas)")}
    row = {k: x for k, x in row.items() if k in have}
    c.execute(f"INSERT INTO ideas({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
    c.commit()


T = lambda i, f, c, ret, **k: {
    "id": i,
    "who": "bot",
    "symbol": BTC,
    "asset_class": "crypto",
    "direction": "long",
    "fill": 100.0,
    "stop": 95.0,
    "target": 110.0,
    "filled_at": f,
    "closed_at": c,
    "ret": ret,
    "r": ret and ret / 5,
    "status": "hit_stop" if ret and ret < 0 else "hit_target",
    "mark": None,
    "tags": {},
    **k,
}


# ---------- money ----------
def test_stake_risks_a_quarter_percent_and_never_more_than_a_tenth(m):
    s = m.pb.risk_share(100, 95, "crypto")
    assert s == pytest.approx(0.05 + 0.003 + 0.0005)
    assert m.pb.stake(10000, 10000, s) * s == pytest.approx(25, abs=0.01)
    assert (
        m.pb.stake(10000, 10000, 0.001) == 1000
        and m.pb.stake(10000, 300, 0.001) == 300
        and m.pb.stake(10000, -5, 0.01) == 0
    )


def test_account_replays_in_order_and_adds_up(m):
    a = m.pb.account([T("b", 200, 300, -5.35), T("a", 100, 250, 9.7)], 50, 400)
    assert (
        [t["id"] for t in a["closed"]] == ["a", "b"]
        and a["equity"] == pytest.approx(10000 + sum(t["pnl"] for t in a["closed"]), abs=0.01)
        and a["closed"][1]["pnl"] == pytest.approx(-25, abs=0.3)
    )
    assert a["winRate"] == 0.5 and a["best"]["id"] == "a" and a["worst"]["id"] == "b" and a["drawdownPct"] < 0
    ts = [x["t"] for x in a["line"]]
    assert ts == sorted(set(ts))  # the chart needs rising, unique times
    o = m.pb.account([T("x", 100, None, None, mark=2.0)], 50, 400)
    assert o["open"][0]["pnl"] > 0 and o["equity"] > 10000 and o["cash"] < 10000


def test_no_free_cash_means_left_out_not_borrowed(m):
    a = m.pb.account([T(str(i), 100 + i, None, None, stop=99.9, mark=0.0) for i in range(14)], 50, 400)
    assert len(a["open"]) == 10 and len(a["leftOut"]) == 4 and a["cash"] >= 0


# ---------- a paper trade from click to result ----------
def flow(m, monkeypatch, path, now=SUN):
    put(bars(BTC, now - H - 1200, 40, price=lambda i: 100.0), now, "coinbase")
    idea("i1", at=now - 3 * H)
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: now)
    m.bookdb.start(now)
    i = m.today.decide("i1", "paper", now=now)
    t0 = now - now % H + H
    assert m.pb.overview(now)["open"][0]["filled_at"] is None
    rows = [(BTC, "1h", t0 + k * H, *x, 5.0, "coinbase") for k, x in enumerate(path)]
    put(rows, now + len(path) * H, "coinbase")
    return i, t0


def test_paper_trade_uses_the_next_real_price_and_stops_by_itself(m, monkeypatch):
    i, t0 = flow(m, monkeypatch, [(102, 103, 101, 102), (102, 102.5, 96, 97), (97, 98, 96, 97)])
    o = m.pb.overview(t0 + 4 * H)
    t = o["closed"][0]
    assert (
        t["fill"] == 102
        and t["filled_at"] == t0
        and t["stop"] == 97
        and t["target"] == 112
        and t["status"] == "hit_stop"
        and t["ret"] < -100 * 5 / 102
    )  # worse than the plain 5 points: costs and slippage
    assert (
        o["books"][0]["trades"] == 1
        and o["books"][0]["profit"] == pytest.approx(-25, abs=0.8)
        and "hit the stop" in t["lesson"].lower()
    )
    with pytest.raises(m.pb.BookError):
        m.pb.undo(i)  # a result can't be taken back
    put([(BTC, "1h", t0 + H, 500, 500, 500, 500, 5.0, "coinbase")], t0, "coinbase")
    assert m.pb.overview(t0 + 9 * H)["closed"][0]["ret"] == t["ret"]  # frozen


def test_same_simulator_as_the_engine(m, monkeypatch):
    _, t0 = flow(m, monkeypatch, [(102, 103, 101, 102), (102, 114, 101, 113)])
    from tradebot import paper

    c = eng()
    c.execute("UPDATE ideas SET created_at=? WHERE id='i1'", (SUN,))
    c.commit()
    paper.settle(c, t0 + 4 * H)
    c.commit()
    r = c.execute("SELECT * FROM ideas WHERE id='i1'").fetchone()
    t = m.pb.overview(t0 + 4 * H)["closed"][0]
    assert (t["status"], t["ret"], t["r"]) == (r["status"], r["return_pct"], r["r_multiple"]) and t[
        "status"
    ] == "hit_target"


def test_skip_is_followed_but_costs_nothing(m, monkeypatch):
    put(bars(BTC, SUN - H - 1200, 40, price=lambda i: 100.0), SUN, "coinbase")
    idea("i1", at=SUN - 3 * H)
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: SUN)
    i = m.today.decide("i1", "skip", "Too risky", SUN)
    with pytest.raises(m.pb.BookError) as e:
        m.today.decide("i1", "paper", now=SUN)
    assert e.value.code == 409
    t0 = SUN - SUN % H + H
    put(
        [(BTC, "1h", t0, 100, 101, 90, 91, 5.0, "coinbase"), (BTC, "1h", t0 + H, 91, 92, 90, 91, 5.0, "coinbase")],
        SUN,
        "coinbase",
    )
    o = m.pb.overview(t0 + 3 * H)
    assert (
        o["skips"][0]["ret"] < 0
        and o["skips"][0]["reason"] == "Too risky"
        and o["books"][0]["equity"] == 10000
        and "would have lost" in o["weeks"][0]["text"]
        or o["weeks"][1]["text"]
    )


def test_bad_ideas_cannot_be_traded(m, monkeypatch):
    put(bars(BTC, SUN - H - 1200, 40, price=lambda i: 100.0), SUN, "coinbase")
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: SUN)
    idea("late", at=SUN - 3 * H, exp=SUN + 5 * H)
    idea("chal", strategy="challenger", at=SUN - 3 * H)
    for i in ("late", "chal", "nope", "w-BTC-USD-long-1"):
        with pytest.raises(m.pb.BookError):
            m.today.decide(i, "paper", now=SUN)
    ids = {x["id"] for x in m.today.overview(SUN)["ideas"]}
    assert "chal" not in ids  # a challenger's idea is never shown


def test_engine_database_is_never_written(m, monkeypatch):
    flow(m, monkeypatch, [(102, 103, 101, 102)])
    snap = lambda: [tuple(r) for t in ("ideas", "candles", "watchlist") for r in eng().execute(f"SELECT * FROM {t}")]
    a = snap()
    m.today.overview(SUN + 2 * H)
    m.pb.overview(SUN + 2 * H)
    m.notes.sync(SUN + 2 * H)
    assert snap() == a
    import pathlib, setocx_desktop

    for n in ("paperbook", "today", "forecast", "memory", "bookdb", "tradenotes", "paper_routes"):
        s = (pathlib.Path(setocx_desktop.__file__).parent / (n + ".py")).read_text(encoding="utf-8")
        assert "db.connect" not in s and "edb.connect" not in s and "place_order" not in s and "requests" not in s


def test_spy_line_and_bot_accounts(m):
    put(bars("SPY", FRI - 600, 60, price=lambda i: 500 + i, src="alpaca-iex"), FRI, "alpaca-bars")
    st = FRI - 40 * H
    idea("b1", at=st + H, filled=st + 2 * H, closed=st + 9 * H, status="hit_target", r=1.9, ret=9.7, xp=110)
    idea("b0", at=st - 9 * H, filled=st - 8 * H, closed=st + H, status="hit_target", r=1.9, ret=9.7)
    m.bookdb.start(st)
    b = {x["key"]: x for x in m.pb.overview(FRI)["books"]}
    assert (
        b["bot"]["trades"] == 1
        and b["bot"]["profit"] > 0
        and b["opus"]["trades"] == 0
        and b["council"]["trades"] == 0
        and b["memory"]["trades"] == 1
    )  # an idea from before the start does not count
    assert b["spy"]["profit"] > 0 and [k for k in b] == ["you", "bot", "opus", "council", "memory", "spy"]


def test_a_started_trade_cannot_be_cancelled_before_its_price_arrives(m, monkeypatch):
    i, t0 = flow(m, monkeypatch, [])
    m.pb.settle(t0 + 2400)
    with pytest.raises(m.pb.BookError) as e:
        m.pb.undo(i, t0 + 2400)  # the hour has begun, its bar is not stored yet
    assert e.value.code == 409
    m.pb.undo(i, SUN + 60)
    assert m.pb.overview(SUN + 60)["open"] == []
    assert (
        m.pb.starts(SUN, "crypto") == t0
        and time.gmtime(m.pb.starts(SUN, "stock"))[:5] == (2026, 12, 21, 14, 0)
        and m.pb.starts(FRI, "stock") == FRI - FRI % H + H
    )


def test_money_from_a_trade_is_free_only_when_its_hour_is_over(m):
    a = m.pb.account(
        [
            T("a", 0, 5 * H, 9.7, stop=99.99),
            T("b", 5 * H, None, None, stop=99.99, mark=0.0),
            T("c", 6 * H, None, None, stop=99.99, mark=0.0),
        ],
        0,
        9 * H,
    )
    s = {t["id"]: t["stake"] for t in a["open"]}
    assert s["b"] == 1000 and s["c"] > 1000


# ---------- Today ----------
def test_empty_list_says_why(m, monkeypatch):
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: SUN)
    put(bars("AAPL", SUN - 40 * H, 200, src="alpaca-iex"), SUN, "alpaca-bars")
    put(bars(BTC, SUN - H - 1200, 200, price=lambda i: 100 + (i % 2)), SUN, "coinbase")
    d = m.today.overview(SUN)
    assert (
        d["ideas"] == []
        and "The US market is closed" in d["empty"]
        and "Monday at 14:30 UK time" in d["empty"]
        and "BTC:" in d["empty"]
    )
    assert not d["edge"]["proven"] and "No proven edge yet" in d["edge"]["text"]


def test_today_card_numbers(m, monkeypatch):
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: SUN)
    put(bars(BTC, SUN - H - 1200, 60, price=lambda i: 200.0), SUN, "coinbase")
    idea("i1", at=SUN - 3 * H)
    x = m.today.overview(SUN)["ideas"][0]
    c = x["card"]
    assert (
        (c["entry"], c["stop"], c["target"]) == (200, 195, 210)
        and c["risk"] == pytest.approx(25, abs=0.01)
        and x["why"] == "The short-term trend is up."
    )
    assert x["opinions"]["council"] == "Not asked yet" and x["opinions"]["agree"] is None and x["canTrade"]


def test_plain_english(m):
    p = m.today.plain
    assert (
        p("+2.1% over the last 24 bars") == "It has risen 2.1% over the last 24 trading hours"
        and p("3 negative headline(s) in 48h point the other way") == "3 recent headlines point the other way"
        and p("something new") == "something new"
    )


# ---------- forecasts ----------
def history(sym, n=900, seed=0, end=SUN, up=0.5):
    r = np.random.default_rng(seed)
    d0 = end // DAY * DAY - 9 * H
    p = 100.0
    rows = []
    for i in range(n, 0, -1):
        p *= 1 + (0.01 if r.random() < up else -0.01)
        rows.append((sym, "1h", d0 - i * DAY, p, p, p, p, 5.0, "coinbase"))
    return rows


def fake(p=0.54, hit=0.52, up=0.52, cut=None):
    t = {
        "days": 5000,
        "calls": 4000,
        "hits": int(4000 * hit),
        "hitRate": hit,
        "low": hit - 0.015,
        "high": hit + 0.015,
        "brier": 0.25,
        "alwaysUp": up,
        "upCalls": 4000,
        "downCalls": 0,
    }
    g = {
        "A": {"class": p, "sym": {}},
        "B": {"w": [0.0] * 8, "mu": [0.0] * 7, "sd": [1.0] * 7},
        "champion": "A",
        "brierGain": 0,
        "p": 0.9,
        "trainDays": 5000,
        "from": "2022-01-01",
        "to": "2026-11-30",
        "test": {"A": t, "B": t},
    }
    return {
        "version": "forecast-v1",
        "cutoff": cut or "2026-12-01",
        "trainedAt": 0,
        "models": {f"{c}|{h}": g for c in ("stock", "crypto") for h in ("1d", "1w")},
    }


def use(m, monkeypatch, f):
    monkeypatch.setattr(m.forecast, "models", lambda now=None, fit=False: f)


def test_walk_forward_never_sees_the_future(m):
    F = m.forecast
    days = pd.date_range("2020-01-01", "2023-06-30")
    r = np.random.default_rng(1)
    n = len(days)
    t = pd.DataFrame(
        {
            "day": days,
            "symbol": "X",
            **{k: r.normal(size=n) for k in F.COLS},
            "y_1d": r.integers(0, 2, n).astype(float),
            "known_1d": days + pd.Timedelta(days=1),
        }
    )
    a = F.walk(t, "1d", "2022-01-01")
    cut = pd.Timestamp("2022-09-01")
    b = t.copy()
    b.loc[b["day"] >= cut, "y_1d"] = 1 - b["y_1d"]
    b = F.walk(b, "1d", "2022-01-01")
    x, y = a[a["day"] < cut], b[b["day"] < cut]
    assert (
        len(x) and np.allclose(x["A"], y["A"]) and np.allclose(x["B"], y["B"])
    )  # changing later results changes no earlier forecast
    assert not np.allclose(a[a["day"] >= "2023-01-01"]["A"], b[b["day"] >= "2023-01-01"]["A"])


def test_challenger_wins_only_when_it_is_really_better(m):
    F = m.forecast
    r = np.random.default_rng(2)
    n = 1500
    y = r.integers(0, 2, n).astype(float)
    d = pd.DataFrame({"day": pd.date_range("2020-01-01", periods=n), "y_1d": y, "A": 0.5})
    assert (
        F.better(d.assign(B=0.5 + (y - 0.5) * 0.2), "1d")[1] < 0.01
        and F.better(d.assign(B=0.5 + r.normal(0, 0.05, n)), "1d")[1] > 0.05
    )


def test_training_on_real_shape_and_monthly_log(m):
    put(history(BTC, 1800, 1), SUN, "coinbase")
    put(history("ETH-USD", 1800, 2), SUN, "coinbase")
    x = m.forecast.models(SUN, fit=True)
    assert {"crypto|1d", "crypto|1w"} <= set(x["models"])
    g = x["models"]["crypto|1d"]
    assert g["to"] < "2026-12-01" and g["champion"] in "AB" and 0 < g["test"]["A"]["alwaysUp"] < 1
    with m.bookdb.db() as c:
        assert len(m.bookdb.get(c, "forecast_log")) == 1
    assert m.forecast.models(SUN + 60, fit=True)["trainedAt"] == x["trainedAt"]  # once a month, not every minute


def test_forecast_is_saved_first_and_scored_later(m, monkeypatch):
    use(m, monkeypatch, fake())
    put(bars(BTC, SUN - H - 1200, 60, price=lambda i: 100.0), SUN, "coinbase")
    F = m.forecast
    f = F.ask(BTC, "1d", SUN)
    assert (f["call"], f["pct"], f["hitRate"], f["alwaysUp"], f["edge"]) == ("up", 54, 52, 52, False) and f[
        "endsAt"
    ] == SUN + DAY
    assert F.score(SUN + DAY + 600) == 0  # not before its time
    put(bars(BTC, SUN + DAY - H - 1200, 23, price=lambda i: 90.0), SUN, "coinbase")
    assert F.score(SUN + DAY + 2 * H) == 1
    r = F.board(SUN + DAY + 2 * H)["recent"][0]
    assert r["outcome"] == "down" and r["correct"] == 0 and r["endPrice"] == 90


def test_forecast_without_a_price_is_void_not_guessed(m, monkeypatch):
    use(m, monkeypatch, fake())
    put(bars(BTC, SUN - H - 1200, 60, price=lambda i: 100.0), SUN, "coinbase")
    m.forecast.ask(BTC, "1d", SUN)
    assert m.forecast.score(SUN + DAY + H) == 0 and m.forecast.score(SUN + 5 * DAY) == 1
    r = m.forecast.board(SUN + 5 * DAY)["recent"][0]
    assert r["outcome"] == "void" and r["correct"] is None


def test_automatic_forecasts_once_a_day_and_board(m, monkeypatch):
    use(m, monkeypatch, fake())
    put(bars(BTC, SUN - H - 1200, 60, price=lambda i: 100.0), SUN, "coinbase")
    F = m.forecast
    assert F.issue(SUN) == 2 and F.issue(SUN + 300) == 0
    put(bars(BTC, SUN + DAY - H - 1200, 23, price=lambda i: 110.0), SUN + DAY, "coinbase")
    F.score(SUN + DAY + 2 * H)
    g = next(x for x in F.board(SUN + DAY + 2 * H)["groups"] if x["assetClass"] == "crypto" and x["horizon"] == "1d")
    assert g["live"]["calls"] == 1 and g["live"]["hitRate"] == 1 and not g["live"]["enough"]


def test_end_price_waits_for_the_right_hour(m):
    put(bars(BTC, SUN - 2 * H - 1200, 30, price=lambda i: 100.0 + i), SUN, "coinbase")
    F = m.forecast
    assert F.end_price(BTC, SUN, SUN + H) is None and F.end_price(BTC, SUN, SUN + 4 * H) == 129
    end = FRI - FRI % H + 5 * H
    put([("AAPL", "1h", end - 1800 - k * H, 1, 1, 1, 50.0 + k, 5.0, "yahoo") for k in range(5)], end, "yahoo")
    assert F.end_price("AAPL", end, end + H) == 50


def test_stock_record_starts_from_a_close(m, monkeypatch):
    use(m, monkeypatch, fake())
    put(bars("AAPL", FRI - 600, 60, src="alpaca-iex"), FRI, "alpaca-bars")
    assert m.forecast.issue(FRI) == 0
    sat = FRI - FRI % H + 12 * H
    put(bars("AAPL", FRI - FRI % H + 4 * H, 60, src="alpaca-iex"), sat, "alpaca-bars")
    assert m.forecast.issue(sat) == 2


def test_no_history_is_not_retrained_every_minute(m, monkeypatch):
    n = []
    monkeypatch.setattr(m.forecast, "train", lambda now: n.append(1) or {"models": {}})
    [m.forecast.models(SUN + k * 60, fit=True) for k in range(5)]
    assert len(n) == 1


def test_old_price_gives_a_reason_not_a_number(m, monkeypatch):
    use(m, monkeypatch, fake())
    put(bars(BTC, SUN - 30 * H, 60, price=lambda i: 100.0), SUN, "coinbase")
    f = m.forecast.ask(BTC, "1d", SUN)
    assert "call" not in f and "old" in f["why"]


@pytest.mark.parametrize(
    "q",
    [
        "can you pick a stock that will rise tomorrow",
        "which stock will go up tomorrow?",
        "pick a stock that will rise tomorrow",
        "what will go up tomorrow?",
        "forecast",
        "can you forecast things?",
        "what's the best crypto that will go up next week",
    ],
)
def test_asked_for_a_pick_it_answers(m, monkeypatch, q):
    now = int(time.time())
    use(m, monkeypatch, fake())
    put(bars(BTC, now - H - 600, 60, price=lambda i: 100.0), now, "coinbase")
    monkeypatch.setattr(
        m.commands.forecast,
        "make",
        lambda s, h, n=None, mm=None, q=None, leads=None: {
            "A": 0.54,
            "shown": "A",
            "pUp": 0.54,
            "call": "up",
            "endsAt": n + DAY,
            "price": 100.0,
            "priceAt": n,
            "test": fake()["models"]["stock|1d"]["test"]["A"],
            "from": "2022-01-01",
            "to": "",
            "champion": "A",
            "inTest": True,
        },
    )
    r = m.commands.parse(q)
    assert (
        "highest chance of going up" in r["answer"]
        and "54%" in r["answer"]
        and "right 52% of the time" in r["answer"]
        and "no proven edge" in r["answer"]
        and r["action"] is None
    )


def test_will_it_go_up_gives_call_chance_and_hit_rate(m, monkeypatch):
    now = int(time.time())
    use(m, monkeypatch, fake())
    put(bars(BTC, now - H - 600, 60, price=lambda i: 100.0), now, "coinbase")
    r = m.commands.parse("will bitcoin go up tomorrow?")
    assert (
        r["answer"].startswith("Up, 54% for Bitcoin over the next day.")
        and "right 52% of the time" in r["answer"]
        and r["odds"]["up"] == 54
        and "Forecast for BTC" in r["odds"]["label"]
        and "Not financial advice" in r["note"]
    )
    assert "next week" in m.commands.parse("will bitcoin fall next week?")["answer"]
    use(m, monkeypatch, fake(0.505))
    assert m.commands.parse("will bitcoin go up?")["answer"].startswith("Unclear for Bitcoin")
    with m.bookdb.db() as c:
        assert c.execute("SELECT COUNT(*) FROM forecasts WHERE kind='ask'").fetchone()[0] >= 2


def test_no_wording_left_that_refuses_to_forecast():
    from setocx_desktop import assistant

    assert "SETOCX does forecast" in assistant.SYSTEM and "Never give a chance" not in assistant.SYSTEM


@pytest.mark.parametrize(
    "q,r",
    [
        ("open today", "today"),
        ("open my trades", "paper"),
        ("my trades", "paper"),
        ("show me the scoreboard", "paper"),
        ("go home", "overview"),
    ],
)
def test_new_screens_by_voice(m, q, r):
    assert m.commands.parse(q)["action"]["route"] == r


def test_voice_still_never_trades(m):
    for q in ("paper trade bitcoin", "open a trade on tesla", "buy bitcoin", "place a paper trade"):
        a = m.commands.parse(q)
        assert not a or not a["action"]


# ---------- trade memory ----------
def tr(i, r, sign, ev=True, t=None):
    return {
        "id": f"t{i}",
        "t": (t or i) * 30000,
        "done": (t or i) * 30000 + 500,
        "r": r,
        "tags": {"chasing": sign},
        "evidence": ev,
    }


def test_one_trade_is_only_a_candidate(m):
    r = m.memory.replay([tr(1, -1, True)])
    assert [(x["id"], x["status"], x["trades"]) for x in r] == [
        ("avoid-chasing", "candidate", 0)
    ] and m.memory.active_at(r, 10**9) == []


def test_rule_needs_later_evidence_then_retires(m):
    rg = np.random.default_rng(0)
    l = [tr(0, -1, True, t=1)] + [tr(i, float(rg.normal(-1 if i % 2 else 1, 0.3)), bool(i % 2)) for i in range(2, 140)]
    r = m.memory.replay(l)[0]
    assert (
        r["status"] == "active"
        and r["trades"] >= 30
        and r["activeFrom"] > l[30]["done"]
        and r["checks"][0]["p"] < m.memory.P_MAX
    )
    r2 = m.memory.replay(l + [tr(i, float(rg.normal(1 if i % 2 else -1, 0.3)), bool(i % 2)) for i in range(140, 300)])[
        0
    ]
    assert r2["status"] == "retired" and r2["endedAt"] > r2["activeFrom"]
    assert m.memory.active_at([r2], r2["activeFrom"] + 1) and not m.memory.active_at([r2], r2["endedAt"])


def test_a_few_lucky_days_are_not_enough(m):
    l = [tr(0, -1, True, t=1)] + [
        {**tr(i, -1 if i % 2 else 1, bool(i % 2)), "t": 100000 + i * 600, "done": 100000 + i * 600 + 5}
        for i in range(2, 200)
    ]
    assert m.memory.replay(l)[0]["status"] == "candidate"  # 99 perfect trades, but on 2 days


def test_luck_does_not_make_a_rule(m):
    n = 0
    for s in range(12):
        rg = np.random.default_rng(s)
        n += any(
            x["activeFrom"]
            for x in m.memory.replay([tr(i, float(rg.normal(0, 1)), bool(rg.random() < 0.5)) for i in range(1, 260)])
        )
    assert n == 0


def test_repeat_of_a_bot_trade_is_not_counted_twice(m):
    assert m.memory.replay([tr(1, -1, True)] + [tr(i, -1, True, ev=False) for i in range(2, 50)])[0]["trades"] == 0


# ---------- Obsidian ----------
def test_notes_link_up_and_keep_my_words(m, monkeypatch):
    _, t0 = flow(m, monkeypatch, [(102, 103, 101, 102), (102, 102.5, 96, 97)])
    now = t0 + 4 * H
    m.pb.settle(now)
    assert m.notes.sync(now) > 0 and m.notes.sync(now) == 0  # nothing is rewritten without a change
    d = m.tmp / "Trade-Memory"
    f = next((d / "Trades").glob("*.md"))
    s = f.read_text(encoding="utf-8")
    assert "Hit the stop" in s and "## Lesson" in s
    f.write_text(s + "I sold too early.\n", encoding="utf-8")
    m.notes.write("Trades", f.stem, "# new text")
    s = f.read_text(encoding="utf-8")
    assert s.startswith("# new text") and s.endswith("I sold too early.\n")
    m.notes.sync(now)
    names = {p.stem for p in d.rglob("*.md")}
    links = {x for p in d.rglob("*.md") for x in re.findall(r"\[\[([^\]|]+)", p.read_text(encoding="utf-8"))}
    assert links <= names, links - names
    assert {"Home", "Forecasts"} <= names and not list(d.rglob("*.tmp"))


def test_note_names_and_text_are_safe(m):
    assert (
        m.notes.safe('a/b\\c:*?"<>|#^[x]..') == "a-b-c----------x-"
        and m.notes.one("x\n## My notes\n[[y]]") == "x ## My notes [ [y] ]"
    )


def test_notes_folder_problem_is_shown_not_fatal(m, monkeypatch):
    (m.tmp / "file").write_text("x")
    monkeypatch.setattr(m.paths, "memory_dir", lambda: m.tmp / "file" / "sub")
    m.pb.tick(SUN)
    assert "notes" in m.pb.last_error["text"] and "can't be written" in m.notes.status()["error"]
    monkeypatch.setattr(m.paths, "memory_dir", lambda: m.tmp / "ok")
    m.pb.tick(SUN)
    assert m.pb.last_error["text"] == ""


# ---------- real trades ----------
def test_real_trade_log(m):
    c = m.c
    b = {
        "symbol": "aapl",
        "assetClass": "stock",
        "direction": "long",
        "openedOn": "2026-12-01",
        "entry": 100,
        "amount": 500,
        "stop": 95,
        "fees": 2,
        "reason": "x",
    }
    i = c.post("/api/paper/real", json=b).json()["id"]
    assert (
        c.post(f"/api/paper/real/{i}/close", json={"exit": 110, "closedOn": "2026-12-03", "fees": 1}).status_code == 200
    )
    t = c.get("/api/paper").json()["real"]
    assert t["pnl"] == 47 and t["trades"][0]["ret"] == 9.4 and t["trades"][0]["r"] == 1.88
    for bad in (
        {"entry": 0},
        {"amount": -1},
        {"stop": 101},
        {"openedOn": "2999-01-01"},
        {"openedOn": "x"},
        {"exit": 5},
        {"exit": 5, "closedOn": "2026-11-01"},
        {"symbol": "../x"},
        {"fees": -1},
    ):
        assert c.post("/api/paper/real", json={**b, **bad}).status_code == 400, bad
    assert (
        c.post(f"/api/paper/real/{i}/close", json={"exit": 1, "closedOn": "2026-12-03"}).status_code == 409
        and c.delete(f"/api/paper/real/{i}").status_code == 200
        and c.delete(f"/api/paper/real/{i}").status_code == 404
    )


def test_routes_are_local_only(m):
    assert (
        m.c.post(
            "/api/paper/decisions", json={"ideaId": "x", "action": "paper"}, headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert (
        m.c.post("/api/paper/decisions", json={"ideaId": "x", "action": "buy"}).status_code == 422
        and m.c.get("/api/forecast/NOPE").status_code == 404
        and m.c.get("/api/today").status_code == 200
    )


# ---------- learning from the bot's own trades ----------
def test_weekly_training_recreates_a_live_virtual_trade(m):
    """The Sunday training replays past signals through the same simulator as the live virtual trades: same fill, stop,
    costs and result. So every trade the bot takes is
    part of what it learns from."""
    from tradebot import backtest as bt, config, paper

    t0 = SUN - SUN % H
    rows = bars(BTC, t0 - H, 30, price=lambda i: 100.0) + [
        (BTC, "1h", t0 + k * H, *x, 5.0, "coinbase")
        for k, x in enumerate(
            [(101, 102, 100, 101), (101, 101.5, 95, 96)] + [(96 + k % 2, 98, 95, 96 + k % 2) for k in range(150)]
        )
    ]
    put(rows, t0, "coinbase")
    idea("live", at=t0, exp=t0 + 5 * DAY)
    c = eng()
    paper.settle(c, t0 + 5 * H)
    c.commit()
    live = c.execute("SELECT * FROM ideas WHERE id='live'").fetchone()
    assert live["status"] == "hit_stop"
    df = pd.read_sql("SELECT * FROM candles WHERE symbol=? ORDER BY ts", eng(), params=(BTC,))
    r, tsl = bt.bar_rows({BTC: df})
    x = {
        "symbol": BTC,
        "asset_class": "crypto",
        "direction": "long",
        "entry": 100.0,
        "stop": 95.0,
        "target": 110.0,
        "score": 50,
        "expires_at": t0 + 5 * DAY,
    }
    past = bt.run_generic([(t0, BTC, None, None)], r, tsl, config.SETUP_1H, lambda t, g: [x])[0][0]
    assert (past["r"], past["ret"], past["status"], past["closed_ts"]) == (
        live["r_multiple"],
        live["return_pct"],
        live["status"],
        live["closed_at"],
    )


# ---------- earning trust (Amendment 7) ----------
W = 7 * DAY


def k1(i, r, kind=("stock", "short"), per=2):
    t = FRI + (i // per) * DAY + i % per
    return {"t": t, "done": t + H, "r": r, "kind": kind}


def one(m, l):
    return next(x for x in m.trust.kinds(l) if x["key"] == "stock-short")


def test_a_losing_kind_goes_off_and_comes_back(m):
    lose = [k1(i, -1 if i % 4 else 1) for i in range(60)]
    x = one(m, lose)
    assert x["off"] and x["checks"][-1]["n"] in range(30, 61) and "Switched off" in x["text"]
    at = x["periods"][0][0]
    k = ("stock", "short")
    rows = m.trust.kinds(lose)
    assert (
        m.trust.is_off(rows, k, at)
        and not m.trust.is_off(rows, k, at - 1)
        and not m.trust.is_off(rows, ("stock", "long"), at)
    )
    back = one(m, lose + [k1(i, 1) for i in range(60, 130)])
    assert (
        not back["off"]
        and back["periods"][0][1]
        and any(c["result"] == "on" for c in back["checks"])
        and back["trades"] < 70
    )
    assert one(m, lose + [k1(i, -1) for i in range(60, 200)])["off"]


def test_a_bad_week_is_not_enough_to_switch_off(m):
    assert not one(m, [k1(i, -1, per=20) for i in range(100)])["off"]  # 100 losses on 5 days
    assert not one(m, [k1(i, -1) for i in range(29)])["off"] and m.trust.kinds([])[0]["text"].startswith("0 of 30")


def test_luck_rarely_switches_a_kind_off(m):
    g = np.random.default_rng(3)
    assert (
        sum(
            bool(one(m, [k1(i, float(r)) for i, r in enumerate(g.choice([-1.0, 1.0], 200))])["periods"])
            for _ in range(100)
        )
        <= 10
    )


SAME = lambda l, at: [t["r"] for t in l]  # real costs equal to the assumed ones


def rec(m, rs, who="you", spy=0.0, per=1, now=None, real=SAME):
    """A finished account with these R results, one trade per day (per = trades a day)."""
    l = [
        T(str(i), SUN + (i // per) * DAY + i % per * H, SUN + (i // per) * DAY + (i % per + 2) * H, float(r) * 5)
        for i, r in enumerate(rs)
    ]
    now = now or SUN + (len(rs) // per + 1) * DAY
    s = {"equity": 10000 + spy, "profit": spy, "line": [{"t": SUN, "c": 10000.0}, {"t": SUN + 10, "c": 10000.0 + spy}]}
    return m.trust.ready(who, m.pb.account(l, SUN, now), SUN, now, s, m.pb.known, real)


GOOD = [1.5, 1.2, -1, 1.4, -1, 1.6] * 20


def test_ready_only_at_the_fixed_looks(m):
    assert not rec(m, GOOD[:49])["ready"] and "49 of 50" in rec(m, GOOD[:49])["text"]
    x = rec(m, GOOD[:60])
    assert x["ready"] and "no promise" in x["text"] and x["next"] == 100 and {p["state"] for p in x["points"]} == {"ok"}
    f = rec(m, GOOD[:54])
    assert not f["ready"] and "8 weeks" in f["text"]  # 54 trades, but not yet 8 weeks: the look waits
    b = rec(m, GOOD[:60], "bot")
    assert not b["ready"] and "60 of 200" in b["text"]


def test_each_point_can_stop_it(m):
    assert not rec(m, GOOD[:60], spy=5000)["ready"]  # holding SPY did better
    assert not rec(m, GOOD[:60], per=3)["ready"]  # 20 days is not 8 weeks
    assert not rec(m, [-0.2] * 57 + [9, 9, 9], per=1)["ready"]  # three lucky trades
    assert not rec(m, [-1.0] * 50 + [4.0] * 50)["ready"]  # a drop of more than 10%
    assert not rec(m, [1, -1] * 30)["ready"]


def test_real_costs_can_stop_it(m):
    point = lambda x: next(p for p in x["points"] if p["name"] == "Profit at real costs")
    less = lambda c: lambda l, at: [t["r"] - c for t in l]
    assert rec(m, GOOD[:60], real=less(0.1))["ready"]
    for c in (0.5, 1.0):  # a profit that could be luck, and a loss
        x = rec(m, GOOD[:60], real=less(c))
        assert not x["ready"] and point(x)["state"] == "no" and "did not pass" in x["text"]
    x = rec(m, GOOD[:60], real=lambda l, at: [None] + [t["r"] for t in l[1:]])
    assert not x["ready"] and point(x)["state"] == "no" and "not known yet for 1 of 60" in point(x)["text"]
    late = rec(m, GOOD[:62], real=lambda l, at: [t["r"] - (0 if len(l) < 62 else 9) for t in l])
    assert not late["ready"] and "got worse" in late["text"]  # green ends when the real average drops below zero
    assert point(rec(m, []))["state"] == "wait"


def test_green_goes_away_when_results_turn(m):
    x = rec(m, GOOD[:60] + [-1.0] * 25)
    assert not x["ready"] and "got worse" in x["text"] and x["next"] == 100
    y = rec(m, GOOD[:60] + [-1.0] * 20 + [1.0] * 15)
    assert not y["ready"]  # it does not flicker back before the next look


def test_no_skill_rarely_turns_green(m):
    g = np.random.default_rng(5)
    assert (
        sum(
            any(rec(m, r[:n])["ready"] for n in (50, 100, 200))
            for r in (g.choice([-1.0, 1.0], 200) for _ in range(100))
        )
        <= 5
    )


def test_switched_off_ideas_leave_the_list(m, monkeypatch):
    put(bars(BTC, SUN - H - 1200, 40, price=lambda i: 100.0), SUN, "coinbase")
    m.bookdb.start(SUN - 400 * DAY)
    for i in range(60):
        t = SUN - (70 - i) * DAY
        idea(
            f"o{i}",
            strategy="all_candidates",
            at=t,
            filled=t + H,
            closed=t + 5 * H,
            status="hit_stop",
            r=-1.0,
            ret=-5.0,
        )
    idea("i1", at=SUN - 3 * H)
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: SUN)
    d = m.today.overview(SUN)
    assert not d["ideas"] and [x["id"] for x in d["off"]] == ["i1"] and "switched off" in d["empty"]
    assert m.today.decide("i1", "paper", now=SUN)
    assert "switched off" in json.dumps(m.pb.overview(SUN)["signals"]).lower()
    m.notes.sync(SUN)
    h = (m.tmp / "Trade-Memory" / "Home.md").read_text(encoding="utf-8")
    assert "Buy crypto: **off**" in h and "Ready for real money?" in h and "## Rules" in h


@pytest.mark.parametrize(
    "q",
    [
        "am i ready for real money?",
        "should I start trading real money",
        "is the bot ready",
        "is it safe to use real money yet",
    ],
)
def test_asking_about_real_money(m, q):
    a = m.commands.parse(q)
    assert "Not yet" in a["answer"] and "Not financial advice" in a["answer"] and not a["action"]


def test_asking_which_kinds_lose(m):
    a = m.commands.parse("which signals are losing?")["answer"]
    assert "sell stocks" in a and "-0.11R" in a


def test_real_money_question_about_buying_is_never_a_yes(m):
    for q in ("should I buy Tesla with real money?", "can I invest real money in Bitcoin"):
        assert m.commands.parse(q)["answer"] == m.commands.NO_TRADE


def test_no_checks_left_is_said(m):
    x = rec(m, [0.1, -0.1] * 200, "bot")
    assert not x["ready"] and "no checks left" in x["text"] and x["next"] is None


def test_spy_is_compared_only_with_prices_already_known(m):
    l = [T(str(i), SUN + i * DAY, SUN + i * DAY + 2 * H, float(r) * 5) for i, r in enumerate(GOOD[:58])]
    at = m.pb.known(l[-1])
    a = m.pb.account(l, SUN, at)
    go = lambda t: m.trust.ready(
        "you",
        a,
        SUN,
        at,
        {"equity": 10000, "profit": 0, "line": [{"t": SUN, "c": 10000.0}, {"t": t, "c": 99999.0}]},
        m.pb.known,
        SAME,
    )["ready"]
    assert go(at - 60) and not go(at - H)  # a bar that is still running at that moment is not used


# ---------- time machine: virtual trades on old dates (Amendment 8) ----------
@pytest.fixture
def tm(m, monkeypatch):
    from setocx_desktop import timemachine as t

    t._cache.update(key=None, now={})
    t.state.update(error="", running=False)
    return t


def wave(n, seed=1, vol=0.006):
    r = np.random.default_rng(seed)
    return 100 * np.exp(np.cumsum(r.normal(0, vol, n) + 0.004 * np.sin(np.arange(n) / 60)))


def frame(p, t0, sym=BTC):
    o = np.concatenate([[p[0]], p[:-1]])
    return pd.DataFrame(
        {
            "symbol": sym,
            "ts": t0 + np.arange(len(p)) * H,
            "open": o,
            "high": np.maximum(o, p) * 1.002,
            "low": np.minimum(o, p) * 0.998,
            "close": p,
            "volume": 5.0 + np.arange(len(p)) % 7,
        }
    )


def test_replay_never_uses_a_later_price(m, tm):
    t0 = SUN - SUN % DAY
    p = wave(3000)
    a = tm.replay({BTC: frame(p, t0)})
    cut = t0 + 2000 * H
    q = p.copy()
    q[2000:] *= np.linspace(1, 3, 1000)
    b = tm.replay({BTC: frame(q, t0)})
    keep = lambda l: [x for x in l if x["closed_at"] + H <= cut]
    assert (
        len(keep(a)) > 20
        and keep(a) == keep(b)
        and all(x["filled_at"] >= x["t"] for x in a)
        and any(x["situation"] for x in a)
    )


def test_situation_uses_only_finished_days(m, tm):
    t0 = SUN - SUN % DAY
    p = wave(24 * 200)
    at = t0 + 150 * DAY + 5 * H
    q = p.copy()
    q[150 * 24 :] *= 0.2
    s = tm.Leader(frame(p, t0)).at(at)
    assert s in tm.SITUATIONS and tm.Leader(frame(q, t0)).at(at) == s
    assert tm.Leader(frame(p, t0)).at(t0 + 30 * DAY) is None  # too little history: no guess


def old(n, t0, step, r, sit="rough-fall", d="long", every=0):
    rng = np.random.default_rng(int(t0 + every))
    return [
        {
            "id": f"{t0}-{i}",
            "symbol": BTC,
            "asset_class": "crypto",
            "direction": d,
            "t": t0 + i * step,
            "filled_at": t0 + i * step,
            "closed_at": t0 + i * step + H,
            "status": "hit_stop",
            "ret": -1.0,
            "r": float(rng.normal(r, 0.5)),
            "situation": sit,
        }
        for i in range(n)
    ]


def cell(L, s="rough-fall", k="crypto-long"):
    return next(c for c in L["cells"] if (c["situation"], c["kind"]) == (s, k))


def test_a_lesson_needs_training_and_the_locked_period(m, tm):
    a, b = old(200, tm.LOCK - 300 * DAY, DAY, -0.3), lambda r, n=100: old(n, tm.LOCK + DAY, DAY, r)
    assert (
        cell(tm.lessons(a + b(-0.3)))["state"] == "confirmed"
        and cell(tm.lessons(a + b(0.0)))["state"] == "failed"
        and cell(tm.lessons(a + b(-0.3, 30)))["state"] == "failed"
    )
    assert (
        cell(tm.lessons(old(80, tm.LOCK - 300 * DAY, DAY, -0.5) + b(-0.5)))["side"] is None
        and cell(tm.lessons(a))["state"] == "failed"
    )  # too few to train on; nothing to test on
    assert cell(tm.lessons(a + b(-0.3) + old(30, tm.TEST_END + DAY, DAY, 0.4)))["state"] == "withdrawn"


def test_a_result_after_the_lock_is_not_training(m, tm):
    x = old(1, tm.LOCK - H, DAY, -1)[0]
    x["closed_at"] = tm.LOCK + DAY
    assert tm.lessons([x])["train"]["n"] == 0 and tm.lessons([])["picked"] == 0


@pytest.fixture
def built(m, tm, monkeypatch):
    t0 = SUN - SUN % DAY - 125 * DAY
    put(
        [
            (r.symbol, "1h", int(r.ts), r.open, r.high, r.low, r.close, r.volume, "coinbase")
            for r in frame(wave(24 * 125), t0).itertuples()
        ],
        SUN,
        "coinbase",
    )
    res = tm.build(SUN + 8 * DAY)
    assert res["trades"] > 20
    return tm, res


def test_build_fills_only_its_own_file(m, built):
    tm, res = built
    e = eng()
    assert (
        e.execute("SELECT COUNT(*) FROM ideas").fetchone()[0] == 0
        and not tm.due(SUN + 8 * DAY)
        and tm.due(SUN + 15 * DAY)
    )
    o = m.pb.overview(SUN + 8 * DAY)
    assert (
        o["books"][1]["trades"] == 0
        and all(s["trades"] == 0 for s in o["signals"])
        and not any(r["ready"] for r in o["ready"])
    )
    p = tm.overview(SUN + 8 * DAY)
    assert p["ready"] and len(p["result"]["events"]) == 15 and str(res["trades"]) in p["headline"].replace(",", "")


def test_practice_hides_the_answer_until_the_choice(m, built):
    tm, _ = built
    q = tm.question(now=SUN)
    s = json.dumps({k: v for k, v in q.items() if k != "id"})
    assert (
        not re.search(r"BTC|Bitcoin|coinbase|closed|\d{9,}", s)
        and "r" not in q
        and tm.question(now=SUN + 60)["id"] == q["id"]
    )
    a = tm.answer(q["id"], "skip", SUN)
    assert (
        a["symbol"] == BTC
        and a["line"][: a["shown"]] == q["line"]
        and len(a["line"]) > a["shown"]
        and a["score"]["skipped"]["n"] == 1
        and a["good"] == (a["r"] <= 0)
    )
    with pytest.raises(tm.PracticeError):
        tm.answer(q["id"], "paper", SUN)
    assert tm.question(now=SUN)["id"] != q["id"]
    with pytest.raises(tm.PracticeError):
        tm.question("nope")
    with pytest.raises(tm.PracticeError):
        tm.question("covid")  # no prices for it in this test


def test_training_routes_and_voice(m, built):
    tm, _ = built
    h = {"X-SETOCX": "1"}
    r = m.c.get("/api/training")
    assert r.status_code == 200 and r.json()["ready"]
    q = m.c.get("/api/training/practice").json()
    assert m.c.post(f"/api/training/practice/{q['id']}", json={"action": "buy"}, headers=h).status_code == 422
    r = m.c.post(f"/api/training/practice/{q['id']}", json={"action": "paper"}, headers=h)
    assert r.status_code == 200 and r.json()["score"]["taken"]["n"] == 1
    assert m.c.get("/api/training/practice?event=covid").status_code == 404
    say = lambda t: m.commands.parse(t)
    assert (
        "Covid crash" in say("how did the bot do in the covid crash?")["answer"]
        and "virtual trades on old dates" in say("what did you learn from the past?")["answer"]
    )
    assert (
        "Time machine" in say("open time machine")["answer"]
        and "time" in say("practise on old dates")["action"].values()
        and say("trade tesla for me")["answer"] == m.commands.NO_TRADE
    )
    assert (
        tm.find_event("the tariff rebound") == "rebound"
        and tm.find_event("the 2022 bear market") == "bear2022"
        and tm.find_event("will tesla go up") is None
    )


def test_confirmed_lesson_warns_on_today_and_goes_last(m, tm, monkeypatch):
    now = SUN
    put(bars(BTC, now - H - 1200, 40, price=lambda i: 100.0), now, "coinbase")
    put(bars("ETH-USD", now - H - 1200, 40, price=lambda i: 100.0), now, "coinbase")
    idea("i1", at=now - 3 * H, score=90)
    idea("i2", sym="ETH-USD", d="short", stop=105.0, target=90.0, at=now - 3 * H, score=40)
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: now)
    L = tm.lessons(old(200, tm.LOCK - 300 * DAY, DAY, -0.3) + old(100, tm.LOCK + DAY, DAY, -0.3))
    res = {"lessons": L}
    monkeypatch.setattr(tm, "result", lambda: res)
    monkeypatch.setattr(tm, "situation_now", lambda e, n: {"stock": None, "crypto": "rough-fall"})
    o = m.today.overview(now)
    assert (
        [x["symbol"] for x in o["ideas"]] == ["ETH-USD", BTC]
        and o["ideas"][1]["lesson"]["side"] == "avoid"
        and o["ideas"][0]["lesson"] is None
    )
    monkeypatch.setattr(tm, "result", lambda: 1 / 0)
    assert len(m.today.overview(now)["ideas"]) == 2  # Today still works if the training file has a problem


def test_old_events_become_linked_notes(m, built):
    m.bookdb.start(SUN)
    m.notes.sync(SUN + 8 * DAY)
    d = m.tmp / "Trade-Memory"
    t = (d / "Time machine.md").read_text(encoding="utf-8")
    assert (
        "[[Covid crash]]" in t
        and (d / "Old events" / "Covid crash.md").exists()
        and "[[Time machine]]" in (d / "Home.md").read_text(encoding="utf-8")
        and m.notes.sync(SUN + 8 * DAY) == 0
    )


def test_the_locked_period_is_judged_once(m, tm, monkeypatch):
    monkeypatch.setattr(tm, "FREEZE_N", 50)
    a = old(200, tm.LOCK - 300 * DAY, DAY, -0.3)
    t = a + old(100, tm.LOCK + DAY, DAY, -0.3)
    l, keep = tm.once(tm.lessons(t), t, None)
    assert keep and cell(l)["state"] == "confirmed"
    t2 = a + old(100, tm.LOCK + DAY, DAY, 0.3)
    assert (
        cell(tm.once(tm.lessons(t2), t2, json.loads(json.dumps(keep)))[0])["state"] == "confirmed"
    )  # changed old results do not change the verdict
    t3 = t + old(30, tm.TEST_END + DAY, DAY, 0.5)
    l, keep = tm.once(tm.lessons(t3), t3, keep)
    assert cell(l)["state"] == "withdrawn" and l["confirmed"] == 0
    t4 = t3 + old(30, tm.TEST_END + 40 * DAY, DAY, -0.5)
    assert cell(tm.once(tm.lessons(t4), t4, keep)[0])["state"] == "withdrawn"  # for good
    monkeypatch.setattr(tm, "FREEZE_N", 1000)
    assert tm.once(tm.lessons(t), t, None)[1] is None
    assert not tm.turned("prefer", [0.0] * 30) and not tm.turned("avoid", [0.0] * 30)


def test_time_machine_does_not_take_over_other_questions(m, built):
    for q in (
        "how do you think the election will affect stocks?",
        "what would the yen do, do you think?",
        "what did you learn from my past trades?",
        "how should we trade the tariff crash?",
        "how did bitcoin do in 2022?",
        "how did it do in 2023?",
    ):
        assert "virtual trades" not in str((m.commands.parse(q) or {}).get("answer")), q


def test_training_survives_a_broken_file(m, tm, monkeypatch):
    monkeypatch.setattr(tm, "result", lambda: 1 / 0)
    tm.tick(SUN)
    assert "ZeroDivisionError" in tm.state["error"] and not tm.state["running"] and tm._busy.acquire(blocking=False)
    tm._busy.release()


def test_today_says_what_to_do_next(m, built, monkeypatch):
    tm, _ = built
    now = SUN
    idea("i1", at=now - 3 * H)
    with m.bookdb.db(True) as c:
        m.bookdb.put(c, "autopilot", False)
    from tradebot import api

    monkeypatch.setattr(api.time, "time", lambda: now)
    monkeypatch.setattr(m.today.time, "time", lambda: now)
    t = m.today.overview(now)["todo"]
    assert (
        t[0]["text"].startswith("Decide on 1 idea below")
        and "(0 of 5 today)" in t[1]["text"]
        and "Monday at 14:30" in t[-1]["text"]
    )
    for _ in range(5):
        tm.answer(tm.question(now=now)["id"], "skip", now)
    m.today.decide("i1", "paper", now=now)
    t = m.today.overview(now)["todo"]
    assert t[0]["done"] and "5 of 5" in t[0]["text"] and "1 paper trade: it closes" in t[1]["text"]
    for q in ("what should i do now", "so what should I do now?", "what's next?"):
        assert "can't tell you what to buy or sell" in m.commands.parse(q)["answer"]
    monkeypatch.setattr(tm, "result", lambda: 1 / 0)
    assert m.today.overview(now)["todo"]


# ---------- autopilot ----------
def test_autopilot_is_on_by_itself_and_reports(m, monkeypatch):
    from tradebot import api

    now = SUN
    monkeypatch.setattr(api.time, "time", lambda: now)
    monkeypatch.setattr(m.today.time, "time", lambda: now)
    m.pb.bookdb.start(now - 3 * DAY)
    put(bars(BTC, now - H - 1200, 60, price=lambda i: 102.0), now, "coinbase")
    idea("a", at=now - 5 * H, filled=now - 4 * H)
    idea("b", sym="ETH-USD", at=now - 600)
    idea(
        "c",
        at=now - 2 * DAY,
        filled=now - 2 * DAY + H,
        closed=now - 5 * H,
        status="hit_target",
        r=1.8,
        ret=9.7,
        xp=110.0,
    )
    o = m.today.overview(now)
    a = o["autopilot"]
    assert (
        a["on"]
        and o["todo"] is None
        and [t["id"] for t in a["open"]] == ["a"]
        and [t["id"] for t in a["waiting"]] == ["b"]
    )
    assert (
        a["account"]["goal"] == 200
        and a["report"][0] == "1 virtual trade running, 1 starting at the next hourly price"
        and "1 trade opened, 1 finished (+\u00a3" in a["report"][1]
    )
    assert {x["symbol"]: x["auto"]["what"] for x in o["ideas"]}[BTC] == "open"
    assert m.commands.parse("what should i do now")["answer"].startswith("Nothing. Autopilot")
    with m.bookdb.db() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
        )  # never writes into the person's own record
    m.c.post("/api/paper/autopilot", json={"on": False}, headers={"Origin": "http://127.0.0.1"})
    o = m.today.overview(now)
    assert o["autopilot"] is None and o["todo"] and all(x["auto"] is None for x in o["ideas"])


def test_autopilot_shows_an_idea_without_cash_as_left_out(m):
    x = {"id": "z", "symbol": BTC, "direction": "long", "group": "ideas"}
    p = {"open": [], "waiting": [], "leftOut": ["z"]}
    assert (
        m.today.auto_state(x, p) == {"what": "left"}
        and m.today.auto_state({**x, "id": "y"}, p) == {"what": "soon"}
        and m.today.auto_state({**x, "group": "near"}, p) == {"what": "near"}
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows shortcuts")
def test_autostart_is_off_until_asked_and_only_touches_its_own_shortcut(m, monkeypatch, tmp_path):
    from setocx_desktop import autostart

    d = tmp_path / "Startup"
    d.mkdir()
    (d / "other.lnk").write_text("x")
    monkeypatch.setenv("SETOCX_STARTUP_DIR", str(d))
    assert (
        autostart.status() == {"supported": True, "on": False}
        and autostart.turn(True)["on"]
        and (d / "SETOCX.lnk").stat().st_size > 100
    )
    assert not autostart.turn(False)["on"] and (d / "other.lnk").exists() and not autostart.turn(False)["on"]


def test_background_starts_again_after_an_error_but_gives_up(tmp_path):
    import importlib.machinery, importlib.util, pathlib

    f = str(pathlib.Path(__file__).resolve().parent.parent / "background.pyw")
    l = importlib.machinery.SourceFileLoader("sx_bg", f)
    b = importlib.util.module_from_spec(importlib.util.spec_from_loader("sx_bg", l))
    l.exec_module(b)
    seen = []
    codes = iter([1, 1, 0])
    assert (
        b.main(lambda c, **k: seen.append(c) or next(codes), lambda s: None) == 0
        and len(seen) == 3
        and seen[0][-1] == "--background"
    )
    n = []
    assert b.main(lambda c, **k: n.append(1) or 1, lambda s: None) == 1 and len(n) == 5
