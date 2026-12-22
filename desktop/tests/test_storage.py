import json, os, time
import pytest
from test_desktop import env  # noqa: F401


@pytest.fixture
def st(env, monkeypatch, tmp_path):
    from setocx_desktop import routes, storage, store

    monkeypatch.setitem(routes.BT, "state", "idle")
    c, _, home = env
    moved = []
    b = tmp_path / "engine" / "backup"
    b.mkdir(parents=True)
    monkeypatch.setattr(storage, "backup_dir", lambda: b)
    monkeypatch.setattr(storage, "recycle", lambda p: (moved.append(p.name), p.unlink(), True)[2])
    return c, home, storage, store.conn(), moved


def test_clean_keeps_main_db_and_history(st):
    c, home, storage, db, moved = st
    for n in ("backtest.db", "backtest_v2.db"):
        (home / n).write_bytes(b"x" * 1000)
    rep = home / "reports"
    rep.mkdir(exist_ok=True)
    (rep / "new.md").write_text("n")
    (rep / "old.md").write_text("o")
    real = storage._old
    storage._old = lambda p, d, now: p.name == "old.md"
    try:
        r = c.post("/api/storage/clean", json={})
    finally:
        storage._old = real
    assert r.status_code == 200 and sorted(moved) == ["backtest.db", "old.md"]
    assert (home / "setocx.db").exists() and (home / "backtest_v2.db").exists() and (rep / "new.md").exists()


def test_limit_moves_history_but_never_main_db(st, monkeypatch):
    c, home, storage, db, moved = st
    (home / "backtest_v2.db").write_bytes(b"x")
    monkeypatch.setattr(storage, "settings", lambda c: {"auto": True, "capMB": 0})
    storage.clean(db)
    assert moved == ["backtest_v2.db"] and (home / "setocx.db").exists()


def test_busy_blocks_cleaning(st):
    c, home, storage, db, moved = st
    (home / "backtest.db").write_bytes(b"x")
    (home / "reports").mkdir(exist_ok=True)
    (home / "reports" / "m5_status.json").write_text(json.dumps({"state": "running", "pid": os.getpid()}))
    assert c.post("/api/storage/clean", json={}).status_code == 409 and storage.tick() == "busy" and not moved
    (home / "reports" / "m5_status.json").write_text(json.dumps({"state": "done", "pid": os.getpid()}))
    assert c.post("/api/storage/clean", json={}).status_code == 200 and moved == ["backtest.db"]


def test_settings_and_auto_off(st, monkeypatch):
    c, home, storage, db, moved = st
    monkeypatch.setattr(storage, "compress_history", lambda c: None)
    r = c.post("/api/storage/settings", json={"auto": False, "capMB": 5}).json()
    assert r["settings"] == {"auto": False, "capMB": 200}
    (home / "backtest.db").write_bytes(b"x")
    assert storage.tick() == "off" and not moved
    assert c.post("/api/storage/clean", json={}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_the_paper_accounts_and_the_vault_are_copied_every_day(st):
    import sqlite3

    c, home, storage, db, moved = st
    day = 86400
    now = 1_766_300_000
    for n in ("paper.db", "vault.db"):
        x = sqlite3.connect(home / n)
        x.execute("CREATE TABLE IF NOT EXISTS probe(v)")
        x.execute("INSERT INTO probe VALUES(1)")
        x.commit()
        x.close()
    assert len(storage.back_up(now)) == 3 and storage.back_up(now + 60) == []
    s = home / "snapshots"
    (s / "tradebot-20251221.db").write_bytes(b"weekly")
    for i in range(1, 10):
        storage.back_up(now + i * day)
    for n in ("paper", "vault"):
        l = sorted(s.glob(f"{n}-*.db"))
        assert len(l) == 7 and sqlite3.connect(l[-1]).execute("SELECT v FROM probe").fetchall() == [(1,)]
    assert len(list(s.glob("setocx-*.db"))) == 3 and (s / "tradebot-20251221.db").exists() and not list(s.glob("*.tmp"))
