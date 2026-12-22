"""Live/backtest parity: fixtures through the REAL loaders (ingest._ccxt_candles, ingest.alpaca_candles,
backtest.fetch_crypto_history,
backtest.fetch_stock_bars) with a fake ccxt exchange and a fake Alpaca client. No network."""

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import numpy as np
import pytest
from tradebot import backtest as bt, cli, config, db, ingest, parity

START, END = "2025-06-02", "2025-06-27"
T = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def _walk(n, seed):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, 0.004, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(r.normal(0, 0.002, n)))
    l = np.minimum(o, c) * (1 - np.abs(r.normal(0, 0.002, n)))
    return o, h, l, c, r.uniform(100, 1000, n)


def crypto_bars(days=520, seed=1, first="2024-03-01"):
    t0 = int(T(first).timestamp())
    n = days * 24
    o, h, l, c, v = _walk(n, seed)
    return [(1000 * (t0 + 3600 * i), o[i], h[i], l[i], c[i], v[i]) for i in range(n)]


def stock_bars(days=520, seed=2, first="2024-03-01"):
    """Weekday bars on the clock hour, as Alpaca sends them: 14:00..20:00 UTC, 7 per day."""
    out = []
    d = T(first)
    for _ in range(days):
        if d.weekday() < 5:
            for h in range(14, 21):
                out.append(int(d.replace(hour=h, minute=0).timestamp()))
        d += timedelta(days=1)
    o, h, l, c, v = _walk(len(out), seed)
    return [(t, o[i], h[i], l[i], c[i], v[i]) for i, t in enumerate(out)]


class FakeEx:
    def __init__(self, bars, fn=None):
        self.bars, self.fn = bars, fn

    def fetch_ohlcv(self, sym, timeframe="1h", since=0, limit=300):
        rows = [list(b) for b in self.bars if b[0] >= since][:limit]
        return self.fn(rows) if self.fn else rows


class FakeAlpaca:
    """Mimics alpaca-py: get_stock_bars(req).data -> {symbol: [bar]} with bar-START timestamps; honours start/end."""

    def __init__(self, bars, shift=0):
        self.bars, self.shift = bars, shift

    def get_stock_bars(self, req):
        sym = list(req.symbol_or_symbols)[0]
        lo = req.start.timestamp()
        hi = req.end.timestamp() if req.end else 1e12
        bs = [
            SimpleNamespace(
                timestamp=datetime.fromtimestamp(t + self.shift, timezone.utc), open=o, high=h, low=l, close=c, volume=v
            )
            for t, o, h, l, c, v in self.bars
            if lo <= t < hi
        ]
        return SimpleNamespace(data={sym: bs})


def test_crypto_parity_passes():
    rep = parity.run("BTC-USD", START, END, ex=FakeEx(crypto_bars()))
    assert rep["ok"], rep["problems"]
    assert rep["offsetsLive"] == [0] and rep["offsetsBacktest"] == [0]
    assert rep["nCompared"] > 500 and rep["onlyLive"] == 0 and rep["onlyBacktest"] == 0
    assert max(rep["featureMaxRelDiff"].values()) < 1e-9 and max(rep["liveStyleMaxRelDiff"].values()) < 1e-9


def test_stock_parity_passes_on_the_clock_hour():
    rep = parity.run("AAPL", START, END, client=FakeAlpaca(stock_bars()))
    assert rep["ok"], rep["problems"]
    assert rep["offsetsLive"] == [0] and rep["offsetsBacktest"] == [0]
    assert rep["nCompared"] > 100 and max(rep["liveStyleMaxRelDiff"].values()) < 1e-9


def test_bar_end_timestamps_on_one_side_fail():
    class Shifted(FakeEx):  # backtest side returns bar-END timestamps (+1h): the classic off-by-one-bar bug
        pass

    bars = crypto_bars()
    live = parity.rows_live("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx(bars))
    back = [
        dict(r, ts=r["ts"] + 3600) for r in parity.rows_backtest("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx(bars))
    ]
    rep = parity.compare("BTC-USD", live, back, int(T(START).timestamp()), int(T(END).timestamp()))
    assert not rep["ok"] and rep["ohlcvMismatch"] > 0


def test_stock_session_offset_convention_is_checked():
    rep = parity.run(
        "AAPL", START, END, client=FakeAlpaca(stock_bars(), shift=1800)
    )  # both paths see :30 starts: Yahoo-style bars, wrong for Alpaca
    assert not rep["ok"] and any("offsets" in p for p in rep["problems"])


def test_one_bar_gap_in_backtest_fails():
    bars = crypto_bars()
    gap = int(T("2025-06-10 12:00".replace(" ", "T")).timestamp()) * 1000
    rep = parity.compare(
        "BTC-USD",
        parity.rows_live("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx(bars)),
        parity.rows_backtest("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx([b for b in bars if b[0] != gap])),
        int(T(START).timestamp()),
        int(T(END).timestamp()),
    )
    assert not rep["ok"] and rep["onlyLive"] == 1 and any("only in LIVE" in p for p in rep["problems"])


def test_ohlcv_mismatch_fails():
    bars = crypto_bars()
    a = parity.rows_live("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx(bars))
    b = parity.rows_backtest("BTC-USD", T("2025-05-01"), T(END), ex=FakeEx(bars))
    b[-50] = dict(b[-50], volume=b[-50]["volume"] * 1.5)
    rep = parity.compare("BTC-USD", a, b, int(T(START).timestamp()), int(T(END).timestamp()))
    assert not rep["ok"] and rep["ohlcvMismatch"] == 1


def test_short_history_shows_the_daily_atr_skew_and_deep_history_removes_it():
    """The real train/serve skew: Wilder-smoothed daily ATR depends on history length. 35 days (old live depth) differs
    from the backtest; 420 days matches."""
    bars = crypto_bars()
    conn = db.connect(":memory:")
    st = config.DEFAULT_SETUP
    full = parity.rows_backtest("BTC-USD", T("2024-04-01"), T(END), ex=FakeEx(bars))
    from tradebot import features
    import pandas as pd

    ref = features.compute_frame(pd.DataFrame(full).reset_index(drop=True), st)["daily_atr"].iloc[-1]
    short = features.compute(full[-35 * 24 :], st)["daily_atr"]
    deep = features.compute(full[-10000:], st)["daily_atr"]
    assert abs(short - ref) / ref > 1e-4
    assert abs(deep - ref) / ref < 1e-9


def test_ensure_depth_backfills_once_a_day_and_skips_deep_symbols(monkeypatch):
    conn = db.connect(":memory:")
    now = int(time.time())
    calls = []
    monkeypatch.setattr(config, "CRYPTO", ["BTC-USD", "ETH-USD"])
    monkeypatch.setattr(config, "STOCKS", [])

    def fake(ex_id, sym, label, days=35, **kw):
        calls.append((sym, days))
        return [ingest._row(sym, now - 3600 * i, 1, 1, 1, 1, 1, label) for i in range(1, 50)]

    monkeypatch.setattr(ingest, "_ccxt_candles", fake)
    # ETH already deep (bars from 400 days ago): only BTC is fetched
    conn.execute("INSERT INTO candles VALUES('ETH-USD','1h',?,1,1,1,1,1,'x')", (now - 400 * 86400,))
    conn.commit()
    assert ingest.ensure_depth(conn, now) > 0
    assert calls == [("BTC-USD", ingest.DEPTH_DAYS)]
    assert ingest.ensure_depth(conn, now + 3600) == 0 and len(calls) == 1  # at most one attempt a day
    assert ingest.ensure_depth(conn, now + 86400 + 5) >= 0


def test_cli_exit_codes(monkeypatch, capsys):
    assert parity.main([]) == 2
    monkeypatch.setattr(
        parity,
        "run",
        lambda *a, **k: {
            "ok": True,
            "symbol": "X",
            "class": "crypto",
            "nLive": 1,
            "nBacktest": 1,
            "nCompared": 1,
            "offsetsLive": [0],
            "offsetsBacktest": [0],
            "problems": [],
        },
    )
    assert parity.main(["BTC-USD", START, END]) == 0 and "PARITY OK" in capsys.readouterr().out
    monkeypatch.setattr(
        parity,
        "run",
        lambda *a, **k: {
            "ok": False,
            "symbol": "X",
            "class": "crypto",
            "nLive": 1,
            "nBacktest": 2,
            "nCompared": 1,
            "offsetsLive": [0],
            "offsetsBacktest": [0],
            "problems": ["boom"],
        },
    )
    assert parity.main(["BTC-USD", START, END]) == 1 and "PROBLEM: boom" in capsys.readouterr().out

    def err(*a, **k):
        raise RuntimeError("no network")

    monkeypatch.setattr(parity, "run", err)
    assert parity.main(["BTC-USD", START, END]) == 2


def test_parity_module_has_no_trading_surface():
    src = open(parity.__file__).read().lower()
    for bad in ("tradingclient", "submit_order", "place_order", "orderrequest", "/v2/orders"):
        assert bad not in src


def test_pre_parity_ideas_are_tagged_and_excluded_from_evidence(tmp_path):
    import sqlite3
    from tradebot import learn

    path = str(tmp_path / "old.db")
    conn = db.connect(path)
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(ideas)")]
    base = {c: None for c in cols}

    def put(i, pre):
        r = dict(
            base,
            id=f"i{i}",
            symbol="AAPL",
            direction="long",
            strategy="champion",
            model_version="rules-v1.3-1h-datr",
            status="target",
            created_at=1000 + i,
            filled_at=2000 + i,
            r_multiple=1.0,
            closed_at=3000 + i,
            pre_parity=pre,
            score=50,
            entry=1,
            stop=1,
            target=1,
        )
        r = {k: v for k, v in r.items() if k in cols}
        conn.execute(f"INSERT INTO ideas({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))

    put(1, 1)
    put(2, 0)
    conn.commit()
    assert len(learn._closed_rows(conn, "champion", like=learn.FAMILY)) == 1
    rec = learn.system_record(conn, now=10**6)
    assert rec["metrics"]["trades"] == 1 and rec["preParityExcluded"] == 1
    # an old database (no column) is migrated once: every existing idea becomes pre-parity; ideas inserted afterwards
    # default to 0
    conn.execute("ALTER TABLE ideas DROP COLUMN pre_parity")
    conn.commit()
    conn.close()
    c2 = db.connect(path)
    assert {r["id"]: r["pre_parity"] for r in c2.execute("SELECT id, pre_parity FROM ideas")} == {"i1": 1, "i2": 1}
    db.connect(path)  # idempotent: a second connect changes nothing
    assert {r["pre_parity"] for r in c2.execute("SELECT pre_parity FROM ideas")} == {1}
