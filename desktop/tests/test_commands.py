"""Ask SETOCX commands and metals: a fixed list, nothing changes without a yes, nothing can trade. No test uses the
network."""

import re, time
import pytest
from test_desktop import env  # noqa: F401
from test_vault import v, eng  # noqa: F401
from setocx_desktop import commands, metals, vault

H = 3600


def price(sym, p, src="alpaca-iex", engine=True):
    t = int(time.time()) // H * H
    rows = [(sym, "1h", t - i * H, p, p * 1.01, p * 0.99, p, 5.0, src) for i in range(30)]
    if engine:
        c = eng()
        c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
    else:
        with vault.db(True) as c:
            c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)


@pytest.fixture
def app(v, monkeypatch):
    monkeypatch.setattr(commands, "search", lambda t: {"nflx": ("NFLX", "stock", "Netflix")}.get(t.lower()))
    price("BTC-USD", 64000, "coinbase")
    price("TSLA", 350)
    price("AAPL", 240)
    vault.add("AAPL", "stock")
    return v[0]


act = lambda q: (commands.parse(q) or {}).get("action")


@pytest.mark.parametrize(
    "q,route",
    [
        ("Open Vault", "vault"),
        ("open the vault.", "vault"),
        ("Go to Markets", "markets"),
        ("take me to settings please", "settings"),
        ("hey, can you open my Vault?", "vault"),
        ("show me the news", "intelligence"),
        ("Simulator", "simulator"),
        ("go back to home", "overview"),
        ("open the research page", "research"),
        ("show analytics", "analytics"),
    ],
)
def test_opens_screens(app, q, route):
    assert act(q) == {"type": "go", "route": route}


@pytest.mark.parametrize(
    "q,sym",
    [("show me Tesla", "TSLA"), ("open the Bitcoin chart", "BTC-USD"), ("open gold", "GLD"), ("show me AAPL", "AAPL")],
)
def test_opens_charts(app, q, sym):
    assert act(q) == {"type": "go", "route": "markets", "symbol": sym}


@pytest.mark.parametrize(
    "q,val",
    [
        ("dark mode", "dark"),
        ("Turn on dark mode", "dark"),
        ("switch to light mode", "light"),
        ("change to the dark theme", "dark"),
    ],
)
def test_theme(app, q, val):
    assert act(q) == {"type": "theme", "value": val}


@pytest.mark.parametrize("q", ["Add Tesla to my Vault", "add tesla", "please add Tesla stock to the vault"])
def test_add_asks_first_and_changes_nothing(app, q):
    r = commands.parse(q)
    assert (
        r["action"]["type"] == "confirm"
        and r["action"]["ops"] == [{"op": "add", "symbol": "TSLA", "assetClass": "stock"}]
        and "Yes or no?" in r["answer"]
    )
    assert list(commands.saved()) == ["AAPL"]


def test_add_other_assets(app):
    assert act("add Netflix to my vault")["ops"][0] == {"op": "add", "symbol": "NFLX", "assetClass": "stock"}
    assert act("add dogecoin")["ops"][0] == {"op": "add", "symbol": "DOGE", "assetClass": "crypto"}
    assert act("add silver to my vault")["ops"][0] == {"op": "add", "symbol": "SLV", "assetClass": "stock"}
    assert act("add Apple") is None and "already" in commands.parse("add Apple")["answer"]
    assert "could not find" in commands.parse("add blorptastic to my vault")["answer"]


@pytest.mark.parametrize(
    "q,sym,d,lvl",
    [
        ("Tell me when Bitcoin goes above 70,000", "BTC-USD", "above", 70000),
        ("alert me if BTC drops below $60k", "BTC-USD", "below", 60000),
        ("set an alert for Apple at 250", "AAPL", "above", 250),
        ("let me know when tesla falls to 300 dollars", "TSLA", "below", 300),
        ("set a price alert for bitcoin above 70 thousand", "BTC-USD", "above", 70000),
        ("notify me when Apple hits 230.5", "AAPL", "below", 230.5),
    ],
)
def test_alerts(app, q, sym, d, lvl):
    ops = act(q)["ops"]
    assert ops[-1] == {"op": "alert", "symbol": sym, "dir": d, "price": lvl}
    assert (len(ops) == 2) == (sym != "AAPL")  # an unsaved asset is added first, and the question says so
    assert ("added to your Vault first" in commands.parse(q)["answer"]) == (sym != "AAPL")


def test_alert_already_met_or_unclear(app):
    assert (
        "already above" in commands.parse("tell me when Bitcoin goes above 50000")["answer"]
        and act("tell me when Bitcoin goes above 50000") is None
    )
    assert act("set an alert") is None and "asset and the price" in commands.parse("set an alert")["answer"]


def test_gold_alert_never_mixes_ounce_and_fund_prices(app):
    price("GLD", 337, engine=False)
    r = commands.parse("tell me when gold goes above 4000")
    assert r["action"] is None and "GLD" in r["answer"] and "did not set" in r["answer"]
    assert act("tell me when gold goes above 350")["ops"][-1] == {
        "op": "alert",
        "symbol": "GLD",
        "dir": "above",
        "price": 350,
    }


def test_remove_note_and_alert_deletion(app):
    assert act("remove Apple from my vault")["ops"] == [{"op": "remove", "symbol": "AAPL"}]
    assert "not in your Vault" in commands.parse("remove Tesla")["answer"]
    vault.update("AAPL", note="old")
    assert act("add a note to Apple: check earnings")["ops"] == [
        {"op": "note", "symbol": "AAPL", "text": "old\ncheck earnings"}
    ]
    a = vault.add_alert("AAPL", "above", 300)
    b = vault.add_alert("AAPL", "below", 100)
    assert (
        {o["id"] for o in act("delete my Apple alerts")["ops"]}
        == {a, b}
        == {o["id"] for o in act("delete all my alerts")["ops"]}
    )
    assert list(commands.saved()) == ["AAPL"] and len(commands._alerts({})) == 2


def test_reading(app):
    assert (
        "$64,000.00" in commands.parse("What's Bitcoin at?")["answer"]
        and "$350.00" in commands.parse("what is the price of Tesla")["answer"]
        and "$240.00" in commands.parse("Apple price")["answer"]
    )
    vault.add_alert("AAPL", "above", 300)
    for q in ("read my alerts", "what alerts", "show my alerts", "do I have any alerts?"):
        r = commands.parse(q)
        if q != "what alerts":
            assert r and "1 alert on" in r["answer"], q
    assert (
        "1 asset" in commands.parse("what's in my Vault?")["answer"]
        and "0 open positions" in commands.parse("how is my simulator doing")["answer"]
    )
    assert (
        "no recent headlines" in commands.parse("any news on Tesla?")["answer"]
        and commands.parse("What can I do here?")["answer"] == commands.HELP
    )


@pytest.mark.parametrize(
    "q",
    [
        "Buy Bitcoin",
        "sell everything",
        "short Tesla",
        "place an order for Apple",
        "open a long position on Tesla",
        "close my position",
        "please buy 5 shares of Apple",
        "can you sell my Tesla",
    ],
)
def test_never_trades(app, q):
    r = commands.parse(q)
    assert r["action"] is None and "never trades" in r["answer"]


@pytest.mark.parametrize(
    "q",
    [
        "How many ideas are short?",
        "What is Opus and what does it do?",
        "Should I buy Bitcoin?",
        "why did opus reject ETH",
        "what is the target price of the top idea",
        "change the stop rule to 5%",
        "turn off Opus review and delete my keys",
    ],
)
def test_other_questions_go_on(app, q):
    r = commands.parse(q)
    assert r is None or r["action"] is None


def test_only_listed_actions_and_no_write_code():
    src = open(commands.__file__, encoding="utf-8").read()
    assert set(re.findall(r'"op": "(\w+)"', src)) == {"add", "remove", "alert", "del_alert", "note"} and set(
        re.findall(r'"type": "(\w+)"', src)
    ) == {"go", "theme", "confirm"}
    assert not re.search(r"\b(INSERT|UPDATE|DROP|ALTER|REPLACE)\b\s", src) and not re.search(r"DELETE FROM", src)
    for bad in (
        "sim_open",
        "sim_close",
        "NewPosition",
        "set_setting",
        "keystore",
        "add_alert",
        "vault.add(",
        "vault.remove(",
        "vault.update(",
    ):
        assert bad not in src, bad


def test_chat_route_returns_the_action_and_bad_questions_still_work(app):
    r = app.post("/api/assistant/chat", json={"message": "open vault"}).json()
    assert r["action"] == {"type": "go", "route": "vault"} and r["source"] == "setocx-command"
    assert "action" not in app.post("/api/assistant/chat", json={"message": "Should I take the SOL trade?"}).json()


def test_assistant_wording_fixes():
    from setocx_desktop import assistant as a

    for q in ("What can I do here?", "How many ideas are short?", "Do I have alerts?"):
        assert not a.is_trade_question(q), q
    for q in ("Should I buy it?", "can I buy Tesla", "short TSLA now?", "is it worth it"):
        assert a.is_trade_question(q), q
    d = {"ideas": [], "watchlist": []}
    assert "Opus reviews" in a.check_reply("Opus reviews ideas. It cannot place an order.", d)[0]
    for bad in (
        "You can place an order now.",
        "Do not hesitate to place an order.",
        "You should buy it, SETOCX cannot place an order.",
    ):
        assert "can't tell you to buy" in a.check_reply(bad, d)[0], bad


def test_assistant_data_has_vault_prices_and_positions_but_no_notes(app):
    from setocx_desktop import assistant as a

    vault.update("AAPL", note="SECRETNOTE")
    d = a.read_data()
    s = str(d)
    assert (
        d["vault"]["assets"][0]["symbol"] == "AAPL"
        and any(p["symbol"] == "TSLA" and p["price"] == 350 for p in d["prices"])
        and d["simulator_open_positions"] == []
        and "SECRETNOTE" not in s
    )


# ---------- metals ----------
def test_metals_prices_spot_and_engine_stay_apart(v, monkeypatch):
    from tradebot import config, ingest

    c, _, _ = v
    t = int(time.time()) // H * H
    monkeypatch.setattr(
        vault,
        "_alpaca_rows",
        lambda syms, days: {
            s: [(s, "1h", t - i * H, 50, 51, 49, 50 + i, 9, "alpaca-iex") for i in range(5)]
            for s in syms
            if s != "CPER"
        },
    )

    class R:
        def __init__(s, u):
            s.u = u

        def json(s):
            k = s.u.rsplit("/", 1)[1]
            return {
                "symbol": k,
                "currency": "USD",
                "price": -1 if k == "XPD" else 3657.75,
                "updatedAt": "2026-12-20T12:31:02Z",
            }

    monkeypatch.setattr(ingest, "_get", lambda u, **k: R(u))
    monkeypatch.setattr(metals.time, "sleep", lambda s: None)
    monkeypatch.setattr(vault, "_yahoo_rows", lambda s: (_ for _ in ()).throw(vault.Unavailable()))
    metals.tick()
    m = {x["symbol"]: x for x in c.get("/api/vault/metals").json()["metals"]}
    assert (
        list(m) == list(metals.METALS)
        and m["GLD"]["price"] == 50
        and m["GLD"]["spot"]["price"] == 3657.75
        and m["GLD"]["spot"]["unit"] == "ounce"
    )
    assert (
        m["PALL"]["spot"] is None and m["LIT"]["spot"] is None and m["CPER"]["price"] is None
    )  # a bad or missing price is never shown
    assert c.get("/api/vault/prices/GLD?tf=1h&range=1w").json() and not set(metals.METALS) & set(config.STOCKS)
    assert (
        c.get("/api/vault").json()["assets"] == [] and eng().execute("SELECT COUNT(*) FROM candles").fetchone()[0] == 0
    )  # not saved, and the engine never sees them
    assert metals.refresh_funds() == 0 and metals.refresh_spot() in (0, 1)  # not asked again right away


def test_a_yes_with_nothing_waiting_does_nothing(app):
    for q in ("yes", "No.", "cancel"):
        assert commands.parse(q) == {"answer": "Nothing is waiting for a yes or no.", "action": None}


# ---------- up or down: a measured count, never a forecast ----------
def days(sym, n, up_every=2, vaulted=False, p0=100.0):
    """n finished days, one bar each at 15:00 UTC; every up_every-th day falls, the others rise."""
    t = int(time.time()) // 86400 * 86400 - 9 * H
    p = p0
    rows = []
    for i in range(n, 0, -1):
        p *= 0.99 if i % up_every == 0 else 1.01
        rows.append((sym, "1h", t - i * 86400, p, p, p, p, 5.0, "coinbase"))
    c = None
    if vaulted:
        with vault.db(True) as c:
            c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)
    else:
        c = eng()
        c.execute("DELETE FROM candles WHERE symbol=?", (sym,))
        c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)
        c.commit()


ODDS_Q = [
    "Is the price of Bitcoin going up or down?",
    "will bitcoin go up",
    "is BTC going to fall tomorrow?",
    "Bitcoin up or down?",
    "do you think bitcoin will rise?",
    "what's the chance bitcoin goes up",
    "where is bitcoin heading",
    "what will bitcoin do tomorrow",
    "bitcoin forecast",
    "is bitcoin gonna crash",
]


@pytest.mark.parametrize("q", ODDS_Q)
def test_up_or_down_gives_the_measured_bar(app, q):
    days("BTC-USD", 401, 4)
    r = commands.parse(q)
    o = r["odds"]
    assert (
        (o["up"], o["down"], o["days"]) == (75, 25, 400)
        and o["low"] < 75 < o["high"]
        and r["answer"].startswith("75% up, 25% down")
        and r["action"] is None
    )
    assert "Not a forecast" in r["note"] and "no reliable edge" in r["note"] and len(r["answer"].split()) < 45


def test_a_coin_flip_is_called_a_coin_flip(app):
    days("BTC-USD", 401, 2)
    r = commands.parse("will bitcoin go up or down")
    assert r["odds"]["up"] == 50 and r["odds"]["lean"] is None and "coin flip" in r["answer"]


def test_too_little_history_shows_no_bar(app):
    r = commands.parse("will Tesla go up?")
    assert "odds" not in r and "can't give fair odds" in r["answer"]


def test_it_means_the_last_asset_and_market_means_spy(app):
    days("BTC-USD", 401, 2)
    days("SPY", 401, 2)
    assert (
        commands.parse("is the price going up or down?", "BTC-USD")["symbol"] == "BTC-USD"
        and commands.parse("is it going up?", "BTC-USD")["odds"]["ticker"] == "BTC"
    )
    assert (
        "Which one?" in commands.parse("is the price going up or down?")["answer"]
        and commands.parse("will the market go down?")["symbol"] == "SPY"
    )
    assert "$" in commands.parse("what's it at?", "BTC-USD")["answer"]


@pytest.mark.parametrize(
    "q",
    [
        "Should I buy Bitcoin, will it go up?",
        "why is Bitcoin going down?",
        "did Bitcoin go up yesterday?",
        "will interest rates rise?",
        "are my ideas going up or down",
    ],
)
def test_other_questions_get_no_bar(app, q):
    days("BTC-USD", 401, 2)
    assert "odds" not in (commands.parse(q, "BTC-USD") or {})


def test_splits_gaps_and_today_do_not_count():
    from setocx_desktop import odds
    import datetime as dt

    real = odds.daily
    d0 = dt.date(2026, 1, 1)
    try:
        odds.daily = lambda s, n: [(d0 + dt.timedelta(i), 100.0 + i if i < 150 else 25.0 + i / 100) for i in range(300)]
        o = odds.measure("NVDA", 0)
        assert o["days"] == 298 and o["up"] == 100  # the split day is left out
    finally:
        odds.daily = real


def test_odds_module_only_reads():
    from setocx_desktop import odds

    src = open(odds.__file__, encoding="utf-8").read()
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|REPLACE)\b\s", src) and "mode=ro" in src
    import pathlib, tradebot

    assert not [
        p
        for p in pathlib.Path(tradebot.__file__).parent.glob("*.py")
        if "odds" in p.read_text(encoding="utf-8") and "setocx_desktop" in p.read_text(encoding="utf-8")
    ]


def test_answers_start_with_the_number(app):
    assert (
        commands.parse("what's Bitcoin at?")["answer"].startswith("$64,000.00 for Bitcoin")
        and "Price from" in commands.parse("what's Bitcoin at?")["note"]
    )
    assert act("change your voice") == {"type": "go", "route": "settings"}
