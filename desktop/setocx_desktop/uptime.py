"""How reliably SETOCX updates: the share of 15 minute blocks with a finished update, while the PC was on and awake. The
plan asks for 99% over 30 days."""

import ctypes, os, time
from . import bookdb

BLOCK, DAYS, GOAL = 900, 30, 99.0
DDL = (
    "CREATE TABLE IF NOT EXISTS updates(block INTEGER PRIMARY KEY, at INTEGER, boot INTEGER, slept INTEGER, away"
    " INTEGER DEFAULT 0)"
)


def pc():
    """(when Windows started, seconds asleep since then), or None where it can't be known. One Windows clock runs on
    during sleep and the other stands still."""
    if os.name != "nt":
        return None
    k = ctypes.WinDLL("kernel32")
    k.GetTickCount64.restype = ctypes.c_ulonglong
    awake = ctypes.c_ulonglong()
    if not k.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
        return None
    up = k.GetTickCount64() / 1000
    return time.time() - up, max(0.0, up - awake.value / 1e7)


def away(last, now, state):
    """Seconds between two updates in which the PC was off or asleep. last: the stored row, state: pc() now."""
    if not state or last["boot"] is None:
        return 0
    boot, slept = state
    gap = now - last["at"]
    if boot > last["at"] + 60:
        return min(gap, boot - last["at"] + slept)  # started again since: off until then, plus any sleep after it
    return min(gap, max(0, slept - last["slept"]))


def mark(now=None, state=None):
    """Called after every finished update."""
    now = now or time.time()
    state = state or pc()
    block = int(now // BLOCK)
    with bookdb.db(True) as c:
        c.execute(DDL)
        last = c.execute("SELECT * FROM updates ORDER BY block DESC LIMIT 1").fetchone()
        gone = away(last, now, state) if last else 0
        c.execute(
            "INSERT INTO updates VALUES(?,?,?,?,?) ON CONFLICT(block) DO UPDATE SET at=excluded.at, boot=excluded.boot,"
            " slept=excluded.slept, away=away+excluded.away",
            (block, int(now), state and int(state[0]), state and int(state[1]), int(gone)),
        )
        c.execute("DELETE FROM updates WHERE block<?", (block - 100 * 86400 // BLOCK,))


def report(now=None):
    now = now or time.time()
    end = int(now // BLOCK)  # the block that is still running is left out
    with bookdb.db() as c:
        c.execute(DDL)
        first = c.execute("SELECT MIN(block) b FROM updates").fetchone()["b"]
        if first is None:
            return None
        start = max(first, end - DAYS * 86400 // BLOCK)
        n, gone = c.execute(
            "SELECT COUNT(*), COALESCE(SUM(away),0) FROM updates WHERE block>=? AND block<?", (start, end)
        ).fetchone()
        late = c.execute("SELECT MAX(at) t FROM updates").fetchone()["t"]
    planned = max(n, (end - start) - int(gone // BLOCK))
    return {
        "pct": round(100 * n / planned, 1) if planned else None,
        "days": round((now - first * BLOCK) / 86400, 1),
        "goalDays": DAYS,
        "goal": GOAL,
        "missedMinutes": (planned - n) * BLOCK // 60,
        "awayHours": round(gone / 3600, 1),
        "last": late,
    }
