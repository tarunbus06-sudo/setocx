"""The Vault: saved assets, notes, collections, alerts, and honest price states. No test uses the network."""

import calendar, sqlite3, time
import pytest
from test_desktop import env  # noqa: F401  (fixture)

H = 3600
SUN = calendar.timegm((2026, 12, 20, 11, 20, 0))  # Sunday: US market closed
FRI = calendar.timegm((2026, 12, 18, 16, 10, 0))  # Friday 11:10 New York: open


@pytest.fixture
def v(env, monkeypatch):
    c, _, tmp = env
    from setocx_desktop import vault
    from tradebot import ingest

    def no_net(*a, **k):
        raise AssertionError("network used in a test")

    for n in ("coinbase_candles", "kraken_candles", "alpaca_candles", "yahoo_candles", "_get"):
        monkeypatch.setattr(ingest, n, no_net)
    monkeypatch.setattr(vault, "start_backfill", lambda: None)
    return c, vault, tmp


def eng():
    from tradebot import db

    return db.connect()


def bars(sym, end, n, price=lambda i: 100 + i, src="coinbase", vol=5.0):
    """n hourly bars; the last one starts at end."""
    return [
        (sym, "1h", end - (n - 1 - i) * H, price(i), price(i) + 1, price(i) - 1, price(i), vol, src) for i in range(n)
    ]


def put(rows, ok_at, name):
    from tradebot import db

    c = eng()
    c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)
    db.ok(c, name, ok_at)
    c.commit()


def one(vault, sym, now):
    return next(a for a in vault.overview(now)["assets"] if a["symbol"] == sym)


def test_add_list_remove_and_bad_tickers(v):
    c, vault, _ = v
    assert c.get("/api/vault").json()["assets"] == []
    assert c.post("/api/vault/assets", json={"symbol": " aapl ", "assetClass": "stock"}).json() == {"symbol": "AAPL"}
    assert c.post("/api/vault/assets", json={"symbol": "btc", "assetClass": "crypto"}).json() == {"symbol": "BTC-USD"}
    assert c.post("/api/vault/assets", json={"symbol": "BTC/USD", "assetClass": "crypto"}).status_code == 409
    for bad in ("../x", "A B;C", "TOOLONG", "'--"):
        assert c.post("/api/vault/assets", json={"symbol": bad, "assetClass": "stock"}).status_code == 400
    a = {x["symbol"]: x for x in c.get("/api/vault").json()["assets"]}
    assert set(a) == {"AAPL", "BTC-USD"} and a["BTC-USD"]["display"] == "BTC"
    assert (
        a["AAPL"]["price"] is None
        and a["AAPL"]["changePct"] is None
        and a["AAPL"]["state"] == "nodata"
        and a["AAPL"]["sparkline"] == []
    )  # nothing invented
    assert (
        c.delete("/api/vault/assets/AAPL").status_code == 200 and c.delete("/api/vault/assets/AAPL").status_code == 404
    )
    assert [x["symbol"] for x in c.get("/api/vault").json()["assets"]] == ["BTC-USD"]


def test_engine_and_research_watchlist_are_untouched(v, monkeypatch):
    c, vault, tmp = v
    put(bars("AAPL", FRI - 600, 30, src="alpaca-iex"), FRI, "alpaca-bars")
    snap = lambda: {
        t: eng().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("candles", "watchlist", "ideas", "sim_positions")
    }
    before, syms = snap(), c.get("/api/symbols").json()
    monkeypatch.setattr(vault, "stock_info", lambda s: "Netflix, Inc.")
    monkeypatch.setattr(vault, "fetch", lambda s, d: bars(s, int(time.time()) // H * H, 60, src="alpaca-iex"))
    assert c.post("/api/vault/assets", json={"symbol": "NFLX", "assetClass": "stock"}).status_code == 200
    vault.add("AAPL", "stock")
    vault.check_alerts()
    assert snap() == before and c.get("/api/symbols").json() == syms
    assert [r[0] for r in eng().execute("SELECT DISTINCT symbol FROM candles")] == ["AAPL"]
    assert (tmp / "vault.db").exists() and "assets" not in [
        r[0] for r in eng().execute("SELECT name FROM sqlite_master")
    ]
    with vault.engine() as e, pytest.raises(sqlite3.OperationalError):
        e.execute("DELETE FROM candles")  # opened read-only
    assert len(c.get("/api/vault/prices/NFLX?tf=1h&range=1w").json()) == 60


def test_unknown_symbol_and_provider_down(v, monkeypatch):
    c, vault, _ = v

    def nf(*a):
        raise vault.NotFound()

    def down(*a):
        raise vault.Unavailable()

    monkeypatch.setattr(vault, "stock_info", nf)
    assert c.post("/api/vault/assets", json={"symbol": "ZZZZQ", "assetClass": "stock"}).status_code == 404
    monkeypatch.setattr(vault, "stock_info", lambda s: s)
    monkeypatch.setattr(vault, "fetch", down)
    assert c.post("/api/vault/assets", json={"symbol": "NFLX", "assetClass": "stock"}).status_code == 503
    assert c.get("/api/vault").json()["assets"] == []


def test_crypto_live_24h_change_and_stale(v):
    _, vault, _ = v
    last = SUN // H * H
    put(bars("BTC-USD", last, 60), SUN - 30, "coinbase")
    vault.add("BTC", "crypto")
    a = one(vault, "BTC-USD", SUN)
    assert (
        a["state"] == "ok" and a["price"] == 159 and a["asOf"] == SUN - 30
    )  # download time, not the end of the unfinished hour
    ref = a["sparkline"][0]
    assert ref["t"] + H <= a["asOf"] - 86400 < ref["t"] + 2 * H
    assert a["changePct"] == round((159 / ref["c"] - 1) * 100, 2)
    late = one(vault, "BTC-USD", SUN + 1800)
    assert late["state"] == "stale" and late["price"] == 159 and late["asOf"] == a["asOf"] and late["reason"]


def test_crypto_frozen_feed_and_missing_reference(v):
    _, vault, _ = v
    last = SUN // H * H
    rows = bars("ETH-USD", last, 60)
    rows[-4:] = [(*r[:3], 150, 150, 150, 150, 0.0, r[8]) for r in rows[-4:]]
    put(rows, SUN - 30, "coinbase")
    vault.add("ETH", "crypto")
    assert one(vault, "ETH-USD", SUN)["state"] == "stale"  # same DQ-1 rule as the engine
    put(bars("SOL-USD", last, 5), SUN - 30, "coinbase")
    vault.add("SOL", "crypto")
    s = one(vault, "SOL-USD", SUN)
    assert s["price"] == 104 and s["changePct"] is None  # 5 hours of data: no 24-hour change is made up


def test_stock_closed_open_and_stale(v):
    _, vault, _ = v
    prev = calendar.timegm((2026, 12, 17, 20, 0, 0))
    day = [calendar.timegm((2026, 12, 18, h, 0, 0)) for h in range(14, 22)]
    row = lambda t, p: ("AAPL", "1h", t, p, p, p, p, 10.0, "alpaca-iex")
    put([row(prev, 200.0)] + [row(t, 200.0 + i) for i, t in enumerate(day)], SUN - 60, "alpaca-bars")
    vault.add("AAPL", "stock")
    a = one(vault, "AAPL", SUN)
    assert a["state"] == "closed" and a["price"] == 207 and a["changePct"] == 3.5 and a["sparkline"][0]["c"] == 200
    put([], FRI - 60, "alpaca-bars")
    a = one(vault, "AAPL", FRI)
    assert a["state"] == "ok" and a["price"] == 202 and a["asOf"] == FRI - 60  # later bars are not used
    assert one(vault, "AAPL", FRI + 1800)["state"] == "stale"  # nothing new for over 20 minutes
    mon = calendar.timegm((2026, 12, 21, 14, 35, 0))
    put([], mon - 60, "alpaca-bars")
    assert one(vault, "AAPL", mon)["state"] == "closed"  # just opened, no print yet
    assert one(vault, "AAPL", mon + 3 * H)["state"] == "stale"
    assert (
        one(vault, "AAPL", calendar.timegm((2026, 12, 27, 12, 0, 0)))["state"] == "stale"
    )  # a week without updates is not "closed"


def test_synthetic_prices_are_never_shown(v):
    _, vault, _ = v
    put(bars("BTC-USD", SUN // H * H, 60, src="synthetic"), SUN, "coinbase")
    vault.add("BTC", "crypto")
    a = one(vault, "BTC-USD", SUN)
    assert a["state"] == "nodata" and a["price"] is None


def test_notes_star_collections_folders(v):
    c, vault, _ = v
    for s in ("AAPL", "MSFT"):
        vault.add(s, "stock")
    f = c.post("/api/vault/folders", json={"name": "Ideas"}).json()["id"]
    k = c.post("/api/vault/collections", json={"name": "Tech Giants", "folderId": f}).json()["id"]
    assert (
        c.post("/api/vault/collections", json={"name": "tech giants"}).status_code == 409
        and c.post("/api/vault/collections", json={"name": "  "}).status_code == 400
    )
    assert (
        c.patch(
            "/api/vault/assets/AAPL", json={"starred": True, "note": " <b>quality</b> ", "collections": [k]}
        ).status_code
        == 200
    )
    assert c.patch("/api/vault/assets/AAPL", json={"collections": ["nope"]}).status_code == 404
    assert c.patch("/api/vault/assets/AAPL", json={"note": "x" * 5001}).status_code == 422
    assert c.put("/api/vault/note", json={"text": "Strong fundamentals"}).status_code == 200
    d = c.get("/api/vault").json()
    a = next(x for x in d["assets"] if x["symbol"] == "AAPL")
    assert (
        a["starred"]
        and a["note"] == "<b>quality</b>"
        and a["collections"] == [k]
        and d["note"]["text"] == "Strong fundamentals"
    )
    assert c.patch(f"/api/vault/collections/{k}", json={"name": "Big tech"}).status_code == 200
    d = c.get("/api/vault").json()
    assert d["collections"] == [{"id": k, "name": "Big tech", "folderId": f}]  # renaming does not move it
    c.delete(f"/api/vault/folders/{f}")
    d = c.get("/api/vault").json()
    assert d["folders"] == [] and d["collections"][0]["folderId"] is None
    c.delete(f"/api/vault/collections/{k}")
    d = c.get("/api/vault").json()
    assert d["collections"] == [] and len(d["assets"]) == 2


def test_alert_fires_once_and_only_on_fresh_prices(v, monkeypatch):
    c, vault, _ = v
    last = SUN // H * H
    clock = [SUN]
    monkeypatch.setattr(vault.time, "time", lambda: clock[0])
    put(bars("BTC-USD", last, 60), SUN - 30, "coinbase")
    vault.add("BTC", "crypto")
    assert (
        c.post("/api/vault/alerts", json={"symbol": "BTC-USD", "op": "above", "price": 150}).status_code == 400
    )  # already met
    for p in (0, -1):
        assert c.post("/api/vault/alerts", json={"symbol": "BTC-USD", "op": "above", "price": p}).status_code == 400
    for p in ("NaN", "Infinity"):  # refused, not a server error
        assert (
            c.post(
                "/api/vault/alerts",
                content='{"symbol":"BTC-USD","op":"above","price":%s}' % p,
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )
    aid = c.post("/api/vault/alerts", json={"symbol": "BTC-USD", "op": "above", "price": 170}).json()["id"]
    up = [("BTC-USD", "1h", last, 159, 176, 158, 175.0, 9.0, "coinbase")]
    put(up, SUN - 30, "coinbase")
    assert vault.check_alerts() == 0  # price is older than the alert
    put(up, SUN + 60, "coinbase")
    clock[0] = SUN + 2000
    assert vault.check_alerts() == 0  # stale
    clock[0] = SUN + 90
    assert vault.check_alerts() == 1 and vault.check_alerts() == 0
    al = vault.overview()["alerts"][0]
    assert al["triggeredPrice"] == 175 and not al["enabled"] and not al["seen"]
    c.post("/api/vault/alerts/seen", json={})
    assert vault.overview()["alerts"][0]["seen"]
    assert (
        c.patch(f"/api/vault/alerts/{aid}", json={"enabled": True}).status_code == 400
    )  # still above the level: would fire at once
    put([(*up[0][:6], 160.0, 9.0, "coinbase")], SUN + 80, "coinbase")
    assert (
        c.patch(f"/api/vault/alerts/{aid}", json={"enabled": True}).status_code == 200
        and vault.overview()["alerts"][0]["triggeredAt"] is None
    )
    c.delete("/api/vault/assets/BTC-USD")
    assert vault.overview()["alerts"] == []


def test_refresh_keeps_old_price_when_the_source_fails(v, monkeypatch):
    _, vault, _ = v
    last = SUN // H * H
    clock = [SUN]
    monkeypatch.setattr(vault.time, "time", lambda: clock[0])
    monkeypatch.setattr(vault, "coin_name", lambda s: "Shiba Inu")
    monkeypatch.setattr(vault, "fetch", lambda s, d: bars(s, last, 60))
    vault.add("SHIB", "crypto")
    assert one(vault, "SHIB-USD", SUN)["state"] == "ok" and one(vault, "SHIB-USD", SUN)["name"] == "Shiba Inu"

    def down(*a):
        raise vault.Unavailable()

    monkeypatch.setattr(vault, "_crypto_rows", down)
    clock[0] = SUN + 1500
    vault.refresh()
    a = one(vault, "SHIB-USD", SUN + 1500)
    assert a["state"] == "stale" and a["price"] == 159 and a["asOf"] == SUN
    monkeypatch.setattr(vault, "_crypto_rows", lambda s, d: bars(s, last, 60, price=lambda i: 200 + i))
    vault.refresh()
    assert one(vault, "SHIB-USD", SUN + 1500)["price"] == 259
    vault.remove("SHIB-USD")
    vault.store_rows("SHIB-USD", bars("SHIB-USD", last, 3))  # a late download never brings a removed asset back
    with vault.db() as c:
        assert c.execute("SELECT COUNT(*) FROM candles").fetchone()[0] == 0


def test_yahoo_and_alpaca_bars_are_not_mixed(v, monkeypatch):
    _, vault, _ = v
    base = FRI // H * H
    monkeypatch.setattr(vault, "stock_info", lambda s: s)
    monkeypatch.setattr(vault, "fetch", lambda s, d: bars(s, base + 1800, 5, src="yahoo"))
    vault.add("NFLX", "stock")
    src = lambda: [r[0] for r in q("SELECT DISTINCT source FROM candles")]

    def q(sql):
        with vault.db() as c:
            return c.execute(sql).fetchall()

    assert src() == ["yahoo"]
    vault.store_rows("NFLX", bars("NFLX", base, 5, src="alpaca-iex"))
    assert src() == ["alpaca-iex"]
    vault.store_rows("NFLX", bars("NFLX", base + 1800, 5, src="yahoo"))
    assert src() == ["alpaca-iex"]


def test_trend_uses_real_weeks_only(v):
    _, vault, _ = v
    last = SUN // H * H
    put(bars("BTC-USD", last, 24 * 9, price=lambda i: 100.0 if i < 24 * 8 else 110.0), SUN, "coinbase")
    vault.add("BTC", "crypto")
    put(bars("SOL-USD", last, 10), SUN, "coinbase")
    vault.add("SOL", "crypto")
    vault.add("AAPL", "stock")
    t = vault.overview(SUN)["trend"]
    assert (
        t["crypto"]["assets"] == 1
        and t["crypto"]["changePct"] == 10.0
        and t["stock"] == {"points": [], "assets": 0, "changePct": None}
    )


def test_vault_routes_are_local_only_and_have_no_orders(v):
    c, vault, _ = v
    from setocx_desktop import routes

    evil = {"Origin": "https://evil.example"}
    assert (
        c.post("/api/vault/assets", json={"symbol": "AAPL", "assetClass": "stock"}, headers=evil).status_code == 403
        and c.get("/api/vault", headers=evil).status_code == 403
    )
    assert c.post("/api/vault/assets", content="symbol=AAPL", headers={"Content-Type": "text/plain"}).status_code == 415
    paths = [p for p in c.app.openapi()["paths"] if p.startswith("/api/vault")]
    assert paths and not [p for p in paths if "order" in p or "trade" in p]
    routes.TEST_HOSTS.clear()
    assert c.get("/api/vault").status_code == 403


def test_rarely_traded_stock_is_explained(v, monkeypatch):
    """No trades on the feed is not the same as a failed download."""
    _, vault, _ = v
    thu = calendar.timegm((2026, 12, 17, 16, 0, 0))
    clock = [SUN]
    monkeypatch.setattr(vault.time, "time", lambda: clock[0])
    monkeypatch.setattr(vault, "stock_info", lambda s: s)
    monkeypatch.setattr(vault, "fetch", lambda s, d: bars(s, thu, 5, src="alpaca-iex"))
    vault.add("THIN", "stock")
    a = one(vault, "THIN", SUN)
    assert a["state"] == "closed" and "rarely" in a["reason"] and a["asOf"] == thu + H
    mon = calendar.timegm((2026, 12, 21, 17, 0, 0))
    a = one(vault, "THIN", mon)
    assert a["state"] == "stale" and a["reason"] == "No new price for a while"
    vault.store_rows("THIN", [], now=mon - 60)
    a = one(vault, "THIN", mon)
    assert a["state"] == "stale" and a["reason"] == "No recent trades on the price feed"


def test_late_error_leaves_nothing_behind(v):
    _, vault, _ = v
    vault.note_error("GONE", "x")
    with vault.db() as c:
        assert c.execute("SELECT COUNT(*) FROM fetches").fetchone()[0] == 0
