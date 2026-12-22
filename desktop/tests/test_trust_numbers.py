"""Real costs, the second calculation and the list of tests (Amendment 11). Prices are made up. No test uses the
network."""

import random, re
import numpy as np
import pytest
from test_desktop import env  # noqa: F401
from test_vault import v, eng, SUN, H  # noqa: F401
from test_paper_account import m, idea, BTC, DAY  # noqa: F401
from tradebot import config, dq, paper
from setocx_desktop import recheck, trials, truecost


# ---------- second calculation ----------
def market(rg, n, crypto):
    out, p = [], 100.0
    for i in range(n):
        o = (
            p * (1 + rg.gauss(0, 0.004)) if rg.random() < 0.8 else p * (1 + rg.gauss(0, 0.03))
        )  # some hours open far away
        c = o * (1 + rg.gauss(0, 0.012))
        h, l = max(o, c) * (1 + abs(rg.gauss(0, 0.006))), min(o, c) * (1 - abs(rg.gauss(0, 0.006)))
        vol = 5.0
        if crypto and rg.random() < 0.15:
            o = h = l = c = p
            vol = rg.choice([0.0, 3.0])  # the exchange stands still
        out.append((i * H, o, h, l, c, vol))
        p = c
    return [b for b in out if rg.random() > 0.05]  # and some hours are missing


def test_two_separate_calculations_agree_on_thousands_of_trades():
    rg = random.Random(7)
    ends = {}
    for _ in range(6000):
        crypto = rg.random() < 0.6
        bars = market(rg, 60, crypto)
        made = 2 * H + rg.randrange(0, 5 * H)
        long = rg.random() < 0.5
        s = 1 if long else -1
        e = 100 * (1 + rg.gauss(0, 0.01))
        d = e * rg.uniform(0.005, 0.05)
        now = rg.randrange(10, 70) * H
        i = {
            "asset_class": "crypto" if crypto else "stock",
            "direction": "long" if long else "short",
            "entry": e,
            "stop": e - s * d,
            "target": e + s * d * rg.uniform(1, 2),
            "created_at": made,
            "expires_at": made + rg.randrange(1, 50) * H,
        }
        l = [
            dict(zip(("ts", "open", "high", "low", "close", "volume"), b))
            for b in bars
            if made - 2 * H <= b[0] <= now - H
        ]
        l = [b for b in dq.mark("BTC-USD" if crypto else "AAPL", l, H) if b["ts"] >= made]
        x = paper.simulate(
            i["direction"], i["asset_class"], i["entry"], i["stop"], i["target"], made, i["expires_at"], l, now
        )
        a = recheck.work_out(i, [b for b in bars if b[0] >= made - 2 * H], now)
        if not x or not x["status"] or x["status"] == "unfilled":
            assert a is None, (i, a, x)
            continue
        b = {
            "start": x["filled_at"],
            "fill": x["entry"],
            "exit": x["exit_price"],
            "how": x["status"],
            "ret": x["return_pct"],
            "r": x["r_multiple"],
        }
        assert recheck.same(a, b), (i, a, b)
        ends[a["how"]] = ends.get(a["how"], 0) + 1
    assert min(ends[k] for k in ("hit_stop", "hit_target", "expired")) > 300


def test_it_shares_no_code_or_costs_with_the_engine():
    src = open(recheck.__file__, encoding="utf-8").read()
    body = src[src.index("def dead_hours") : src.index("def same")]
    assert not re.search(r"paper|config|dq\b|simulate", body)
    assert {k: x * 1e4 for k, x in recheck.SIDE_COST.items()} == pytest.approx(
        config.COST_BPS
    ) and recheck.STOP_SLIP * 1e4 == config.STOP_SLIPPAGE_BPS  # equal today: a change on one side must be a decision


def settled(m):
    e = eng()
    s = SUN - 20 * H
    for i, p in enumerate([100, 101, 103, 106, 112, 111, 111, 111]):
        e.execute(
            "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            (BTC, "1h", s + i * H, p, p + 0.5, p - 0.5, p + 0.2, 9, "coinbase"),
        )
    e.commit()
    idea("a", at=s - 60)
    paper.settle(e, SUN)
    assert e.execute("SELECT status FROM ideas").fetchone()[0] == "hit_target"
    return e, s


def test_a_wrong_stored_result_is_found_and_reported(m):
    e, s = settled(m)
    assert recheck.compare(e, SUN)["ok"] == 1 and recheck.tick(SUN)["wrongCount"] == 0 and recheck.problem() is None
    e.execute("UPDATE ideas SET r_multiple=r_multiple+0.5")
    e.commit()
    r = recheck.compare(e, SUN)
    assert r["ok"] == 0 and r["changed"] == 1  # both calculations say the stored number is off


def test_a_mistake_in_the_engine_is_a_problem_on_every_page(m, monkeypatch):
    e, s = settled(m)
    monkeypatch.setitem(config.COST_BPS, "crypto", 1.0)
    e.execute("UPDATE ideas SET status='open', closed_at=NULL")
    e.commit()
    paper.settle(e, SUN)
    assert recheck.tick(SUN + 2 * DAY)["wrongCount"] == 1 and "second time" in recheck.problem()


# ---------- real costs ----------
FX = lambda a, b: (np.array([0.0, 50.0 * H]), np.array([a, b]))


def trade(d="long", cls="crypto", ret=1.0):
    return {
        "id": "x",
        "asset_class": cls,
        "direction": d,
        "ret": ret,
        "fill": 100.0,
        "stop": 95.0 if d == "long" else 105.0,
        "filled_at": H,
        "closed_at": 49 * H,
    }


def test_real_life_replaces_the_assumed_costs():
    t = trade()
    x = truecost.real_life(t, {("x", "in"): 0.1, ("x", "out"): 0.3}, {}, FX(1.25, 1.25))
    assert (
        x["spread"] == pytest.approx(-0.2)
        and x["fees"] == -1.6
        and x["borrow"] == 0
        and x["currency"] == 0
        and x["ret"] == pytest.approx(1 + 0.3 - 0.2 - 1.6)
        and x["r"] == pytest.approx(x["ret"] / 5)
    )


def test_pound_and_borrowing():
    late = lambda t: truecost.real_life({**t, "closed_at": 51 * H}, {}, {"crypto": 0.1, "stock": 0.1}, FX(1.25, 1.30))
    a = late(trade())
    assert a["currency"] == pytest.approx(101.3 * (1.25 / 1.30 - 1))  # a stronger pound makes dollars worth less
    s = late(trade("short"))
    assert s["currency"] == pytest.approx(1.3 * (1.25 / 1.30 - 1)) and s["borrow"] == pytest.approx(-0.02 * 6 * 50 / 24)
    assert truecost.real_life(trade(), {}, {}, (np.array([]), np.array([])))["currency"] is None


def test_bad_quotes_are_left_out():
    g = truecost.gap
    assert (
        g(100, 100.1) == pytest.approx(0.1)
        and [g(*x) for x in ((0, 5), (5, 0), (101, 100), (100, 120), (None, 1))] == [None] * 5
    )


HOUR = SUN // H * H


def test_gap_is_read_once_at_the_start_and_once_at_the_end(m, monkeypatch):
    asked = []
    monkeypatch.setattr(truecost, "coin_quote", lambda s: asked.append(s) or (100.0, 100.2, "test"))
    at = HOUR - 5 * H + 60
    idea("a", at=at)
    idea("b", strategy="all_candidates", at=at)
    begin = HOUR - 4 * H
    assert (
        truecost.tick(begin - 60)["readings"] == 0
        and truecost.tick(begin + 60)["readings"] == 1
        and truecost.tick(begin + 120)["readings"] == 0
        and asked == [BTC]
    )
    e = eng()
    e.execute(
        "UPDATE ideas SET status='hit_stop', filled_at=?, closed_at=?, return_pct=-5.3, r_multiple=-1.06 WHERE id='a'",
        (begin, HOUR - H),
    )
    e.commit()
    assert truecost.tick(HOUR + 60)["readings"] == 1 and truecost.tick(HOUR + 120)["readings"] == 0
    with m.bookdb.db() as c:
        r = truecost.report(e, c, at - 9, HOUR + H)
    x = next(g for g in r["groups"] if g["who"] == "bot" and g["assetClass"] == "crypto")
    assert x["trades"] == 1 and x["spread"] == pytest.approx(-0.2) and x["avgRReal"] < x["avgR"] == -1.06
    assert next(c for c in r["costs"] if c["assetClass"] == "crypto")["real"] == pytest.approx(1.8)


def test_the_money_check_uses_only_readings_made_by_then(m):
    t = {**trade(), "id": "a"}
    with m.bookdb.db(True) as c:
        real = truecost.results(c)
        assert real([t], SUN) == [None]  # no price gap and no pound rate
        c.executemany("INSERT INTO fx VALUES(?,?)", [(0, 1.25)])
        put = "INSERT INTO quotes VALUES(?,?,?,?,?,?,?,?)"
        c.execute(put, ("a", "in", BTC, "crypto", 100, 100.0, 100.2, "test"))
        c.execute(put, ("z", "in", BTC, "crypto", 900, 100.0, 102.0, "test"))
        real = truecost.results(c)
        assert real([t], 99) == [None]
        early, later = real([t], 500)[0], real([t], 1000)[0]
        fx = truecost.rates(c)
    assert early == pytest.approx(truecost.real_life(t, {}, {"crypto": 0.2}, fx)["r"]) and later < early


def test_a_late_start_is_not_measured(m):
    idea("a", at=HOUR - 5 * H + 60)
    assert truecost.tick(HOUR - 4 * H + 16 * 60)["readings"] == 0


# ---------- list of tests ----------
def test_the_list_is_complete_and_adds_up(m):
    e = eng()
    s = trials.summary(e)
    assert (
        s["tries"] == sum(x["tries"] for x in s["done"]) >= 82
        and s["passed"] == 1
        and len(s["done"]) == 12
        and len(s["running"]) == 6
    )
    e.execute("INSERT INTO challenger_runs(cutoff,kind) VALUES(1,'param')")
    e.execute("INSERT INTO challenger_runs(cutoff,kind) VALUES(1,'ml')")
    assert trials.summary(e)["tries"] == s["tries"] + 21


def test_weekly_settings_are_counted_right():
    from tradebot import learn, learn_ml

    assert trials.WEEKLY["param"] == len(learn.NEWS_W) * len(learn.MIN_SCORES) * len(learn.STOPS)


def test_page_data_and_stop_button(m, monkeypatch):
    from setocx_desktop import paper_routes, paths

    d = m.c.get("/api/paper").json()
    assert d["trueCost"]["costs"][1]["fees"] == 1.6 and d["trials"]["tries"] > 80
    monkeypatch.setattr(paper_routes, "_exit", lambda: None)
    assert m.c.post("/api/quit", json={}).status_code == 200 and (paths.data_dir() / "closed-on-purpose").exists()
