"""Works out finished trades a second time, with code of its own (Amendment 11).

It was written from the rules in the documents, not from tradebot/paper.py, and shares nothing with it, not even the
cost numbers. So a mistake in one of the two shows up as a difference.
The rules: a trade starts at the open of the first good hourly bar after the idea. Stop and target keep their distance
from that price. A bar that opens past a level ends the trade at its open.
A bar that touches the stop ends it at the stop, less 0.05%, also if it touches the target too. At the time limit it
ends at the last good close. Costs: 0.05% (stocks) or 0.15% (coins) a side.
"""

import time
from tradebot import paper
from . import bookdb, vault

HOUR = 3600
SIDE_COST, STOP_SLIP = {"stock": 0.0005, "crypto": 0.0015}, 0.0005
LATEST, MIN_GOAL = 200, 100  # trades checked every day, and how many the plan asks for
TAGS = "COALESCE(pre_parity,0)=0 AND COALESCE(data_fault,0)=0"


def dead_hours(bars):
    """Hours in which a coin exchange stood still: no volume, or one single price, for the second hour in a row or
    more."""
    dead, before = set(), None
    for t, o, h, l, c, v in bars:
        still = not v or o == h == l == c
        if still and before == t - HOUR:
            dead.add(t)
        before = t if still else None
    return dead


def work_out(idea, bars, now):
    """bars: [(time, open, high, low, close, volume)] from two hours before the idea on. Returns None while the trade
    isn't over, else {start, fill, exit, how, ret, r}."""
    dead = dead_hours(bars) if idea["asset_class"] == "crypto" else set()
    made, limit = idea["created_at"], idea["expires_at"]
    after = [b for b in bars if b[0] >= made and b[0] + HOUR <= now]
    good = [b for b in after if b[0] not in dead]
    inside = [b for b in good if b[0] < limit]
    if not inside:
        return None
    up = 1 if idea["direction"] == "long" else -1
    fill = inside[0][1]
    risk = abs(idea["entry"] - idea["stop"])
    aim = abs(idea["target"] - idea["entry"])
    end = None
    for t, o, h, l, c, v in inside:
        worst, best = (l, h) if up > 0 else (h, l)
        moved = lambda p: (p - fill) * up
        if moved(o) <= -risk:
            end = ("hit_stop", o)
        elif moved(worst) <= -risk:
            end = ("hit_stop", (fill - up * risk) * (1 - up * STOP_SLIP))
        elif moved(o) >= aim:
            end = ("hit_target", o)
        elif moved(best) >= aim:
            end = ("hit_target", fill + up * aim)
        if end:
            break
    if not end:
        if now < limit:
            return None
        if [b for b in after if b[0] < limit][-1][0] in dead:
            later = [b for b in good if b[0] >= limit]
            if not later:
                return None
            end = ("expired", later[0][1])
        else:
            end = ("expired", inside[-1][4])
    ret = up * (end[1] - fill) / fill - 2 * SIDE_COST[idea["asset_class"]]
    return {
        "start": inside[0][0],
        "fill": fill,
        "exit": end[1],
        "how": end[0],
        "ret": ret * 100,
        "r": ret * fill / risk if risk else None,
    }


def same(a, b):
    """a = worked out here, b = {start, fill, exit, how, ret, r} from elsewhere. Only rounding may differ."""
    if not a or not b:
        return a is b
    near = lambda x, y, d: x is None and y is None or None not in (x, y) and abs(x - y) <= d
    return (
        a["start"] == b["start"]
        and a["how"] == b["how"]
        and near(a["fill"], b["fill"], 1e-6 * a["fill"])
        and near(a["exit"], b["exit"], 1e-6 * a["exit"])
        and near(a["ret"], b["ret"], 2e-4)
        and near(a["r"], b["r"], 2e-3)
    )


def compare(e, now, latest=LATEST):
    """The newest finished trades of every kind. "changed" = both ways of working it out agree with each other today but
    not with the stored result, so an exchange corrected its prices later."""
    ok = changed = 0
    wrong = []
    for r in e.execute(
        f"SELECT * FROM ideas WHERE status!='open' AND filled_at IS NOT NULL AND r_multiple IS NOT NULL AND {TAGS}"
        " ORDER BY closed_at DESC LIMIT ?",
        (latest,),
    ).fetchall():
        bars = [
            tuple(b)
            for b in e.execute(
                "SELECT ts, open, high, low, close, volume FROM candles WHERE symbol=? AND timeframe='1h' AND ts>=?"
                " ORDER BY ts",
                (r["symbol"], r["created_at"] - 2 * HOUR),
            )
        ]
        a = work_out(r, bars, now)
        stored = {
            "start": r["filled_at"],
            "fill": r["entry"],
            "exit": r["exit_price"],
            "how": r["status"],
            "ret": r["return_pct"],
            "r": r["r_multiple"],
        }
        if same(a, stored):
            ok += 1
            continue
        x = paper.outcome(e, r, now)
        x = (
            x
            and x.get("status") not in (None, "unfilled")
            and {
                "start": x["filled_at"],
                "fill": x["entry"],
                "exit": x["exit_price"],
                "how": x["status"],
                "ret": x["return_pct"],
                "r": x["r_multiple"],
            }
            or None
        )
        if same(a, x):
            changed += 1
        else:
            wrong.append(r["id"])
    return {
        "at": int(now),
        "trades": ok + changed + len(wrong),
        "ok": ok,
        "changed": changed,
        "wrong": wrong[:20],
        "wrongCount": len(wrong),
        "goal": MIN_GOAL,
    }


def tick(now=None):
    """Once a day."""
    now = int(now or time.time())
    with vault.engine() as e, bookdb.db() as c:
        last = bookdb.get(c, "recheck")
        if last and now - last["at"] < 86400:
            return last
        out = compare(e, now)
    with bookdb.db(True) as c:
        bookdb.put(c, "recheck", out)
    return out


def problem():
    """One line for the self-check, or None."""
    with bookdb.db() as c:
        r = bookdb.get(c, "recheck")
    n = r["wrongCount"] if r else 0
    return (
        f"{n} finished virtual trade{'s' if n != 1 else ''} came out differently when worked out a second time. Don't"
        " trust the results until this is checked."
        if n
        else None
    )
