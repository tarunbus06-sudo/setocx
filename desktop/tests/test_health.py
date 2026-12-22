"""The self-check, the second backup copy, the restore test and the paper accounts' new start. No test uses the network
or shows a real Windows message."""

import sqlite3
import pytest
from test_desktop import env  # noqa: F401
from test_storage import st  # noqa: F401
from test_vault import v, eng, SUN, H  # noqa: F401
from test_paper_account import m, idea, BTC, DAY  # noqa: F401


@pytest.fixture
def h(st, monkeypatch):
    from setocx_desktop import health, paperbook

    told = []
    now = 1_800_000_000.0
    monkeypatch.setattr(health, "tell", told.append)
    monkeypatch.setattr(health, "_beat", {})
    monkeypatch.setattr(health, "_told", set())
    monkeypatch.setattr(health, "_state", {"since": now, "problems": [], "checkedAt": None})
    monkeypatch.setitem(paperbook.last_error, "text", "")
    c, home, storage, db, _ = st

    def fresh(t, *names):
        for n in names or ("coinbase", "alpaca-bars"):
            db.execute("INSERT OR REPLACE INTO source_health(name, last_ok_at) VALUES(?,?)", (n, int(t)))
        db.commit()
        health.beat("update", t)
        health.beat("trades", t)
        (home / "snapshots").mkdir(exist_ok=True)
        for f in ("paper", "vault", "setocx"):
            sqlite3.connect(home / "snapshots" / f"{f}-20270115.db").close()

    class X:
        pass

    X.c, X.home, X.storage, X.db, X.health, X.told, X.now, X.fresh = c, home, storage, db, health, told, now, fresh
    monkeypatch.setattr(storage, "backup_state", lambda c, now=None: {"last": now, "copyError": "", "restoreError": ""})
    return X


keys = lambda p: [x["key"] for x in p]


def test_quiet_when_all_is_well_and_while_starting(h):
    assert h.health.check(h.now + 60) == []  # just started, nothing has finished yet
    h.fresh(h.now + 100)
    assert h.health.check(h.now + 200) == [] and h.told == []


@pytest.mark.parametrize("job", ["update", "trades"])
def test_a_stopped_job_is_reported_within_15_minutes_and_once(h, job):
    h.fresh(h.now)
    seen = None
    for i in range(1, 31):
        t = h.now + i * 60
        other = {"update": "trades", "trades": "update"}[job]
        h.health.beat(other, t)
        h.db.execute("UPDATE source_health SET last_ok_at=?", (int(t),))
        h.db.commit()
        if h.health.check(t) and seen is None:
            seen = i
    assert seen <= 15 and len(h.told) == 1 and keys(h.health.status()["problems"]) == [job]
    h.fresh(h.now + 1900)
    assert h.health.check(h.now + 1901) == [] and h.health.status()["ok"]


def test_one_dead_price_group_is_named_and_a_spare_source_counts(h):
    t = h.now + 1200
    h.health._state["checkedAt"] = t - 60
    h.fresh(h.now)
    h.fresh(t, "yahoo-bars")
    assert keys(h.health.check(t)) == ["coin prices"]
    h.fresh(t, "kraken")
    assert h.health.check(t + 1) == []


def test_waking_the_pc_is_not_a_fault(h):
    h.fresh(h.now)
    h.health.check(h.now + 60)
    assert h.health.check(h.now + 8 * 3600) == []


def test_old_backup_failed_copy_and_unreadable_backup(h, monkeypatch):
    t = h.now + 3 * 86400
    h.fresh(t)
    h.health._state["checkedAt"] = t - 60
    monkeypatch.setattr(
        h.storage, "backup_state", lambda c, now=None: {"last": h.now, "copyError": "x", "restoreError": "y"}
    )
    assert keys(h.health.check(t)) == ["backup", "copy", "restore"]


def test_a_broken_database_is_a_problem_not_a_crash(h, monkeypatch):
    def bad(*a):
        raise sqlite3.DatabaseError("malformed")

    monkeypatch.setattr(h.health, "problems", bad)
    assert keys(h.health.check(h.now)) == ["database"]
    assert h.c.get("/api/selfcheck").json()["ok"] is False


# ---------- second copy and restore ----------
def test_second_copy_and_restore_test(st, tmp_path_factory):
    c, home, storage, db, _ = st
    other = tmp_path_factory.mktemp("usb")
    save = lambda p: c.post("/api/storage/settings", json={"copyTo": p})
    for bad in ("relative", str(other / "missing"), str(home)):
        assert save(bad).status_code == 400
    x = sqlite3.connect(home / "paper.db")
    x.execute("CREATE TABLE IF NOT EXISTS probe(v)")
    x.execute("INSERT INTO probe VALUES(7)")
    x.commit()
    x.close()
    b = save(str(other)).json()["backup"]
    t = other / "SETOCX-backup"
    assert b["folder"] == str(other) and b["restoreTest"]["ok"] and b["restoreTest"]["rows"] >= 1 and not b["copyError"]
    x = sqlite3.connect(next(t.glob("paper-*.db")))
    assert x.execute("SELECT v FROM probe").fetchall() == [(7,)]
    x.close()
    next(t.glob("paper-*.db")).write_bytes(b"not a database" * 500)
    r = storage.restore_test(db, force=True)
    assert not r["ok"] and "paper-" in r["error"] and storage.backup_state(db)["restoreError"]
    for f in t.iterdir():
        f.unlink()
    t.rmdir()
    other.rmdir()
    storage.second_copy(db)
    assert "connected" in storage.backup_state(db)["copyError"]
    save("")
    assert storage.second_copy(db) == [] and storage.backup_state(db)["copyError"] == ""


# ---------- new start and hourly drop ----------
def test_new_sizing_starts_again_once_and_keeps_the_old_start(m):
    with m.bookdb.db(True) as c:
        m.bookdb.put(c, "start_at", 1000)
        c.execute("DELETE FROM meta WHERE k='sizing'")
    assert m.bookdb.start(5000) == 5000 and m.bookdb.start(9000) == 5000
    with m.bookdb.db() as c:
        assert m.bookdb.get(c, "past_starts") == [{"start": 1000, "sizing": "paper-v1"}]


def test_a_dip_that_recovers_still_counts(m):
    from setocx_desktop import paperbook as pb

    e = eng()
    s = SUN - 10 * H
    for i, p in enumerate([100, 100, 60, 100, 100]):
        e.execute(
            "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            (BTC, "1h", s + i * H, p, p, p, p, 1, "coinbase"),
        )
    e.commit()
    t = {
        "symbol": BTC,
        "asset_class": "crypto",
        "direction": "long",
        "fill": 100.0,
        "stake": 1000.0,
        "filled_at": s,
        "closed_at": None,
        "pnl": None,
    }
    a = pb.hourly(e, {"closed": [], "open": [t], "drawdownPct": 0.0}, s, SUN)
    assert -4.2 < a["drawdownPct"] <= -4.0 and a["drops"][0][1] == pytest.approx(0, abs=0.1)
    assert (
        pb.hourly(e, {"closed": [], "open": [t], "drawdownPct": 0.0}, s, s + 2 * H)["drawdownPct"] > -0.1
    )  # the dip isn't known before its hour ends
