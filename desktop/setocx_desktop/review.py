"""Claude Opus is the decision-maker. This module runs its review automatically on candidates that passed the engine
gates,
and applies its verdict to what the dashboard shows. Opus can only confirm, downgrade or reject the engine's ideas: it
cannot
create trades or change prices. Ideas without a review show 'Awaiting Opus review'; if Claude Code is unavailable they
show 'No Opus review'.
"""

import json, time
from tradebot import db
from . import analysis, deep, store

DEFAULTS = {"opus_auto": True, "opus_every_hours": 4, "opus_daily_max": 20}
RETRY_AFTER_FAIL_S = 3600
QUEUE_FILTER = None  # set by council.py: may only REMOVE ideas from Opus's new-idea queue
STATUS_HOOK = None  # set by council.py: label for ideas the council skipped (Opus not asked)


def settings(c):
    return {k: store.get_setting(c, k, v) for k, v in DEFAULTS.items()}


def set_settings(c, auto=None, every_hours=None, daily_max=None):
    if auto is not None:
        store.set_setting(c, "opus_auto", bool(auto))
    if every_hours is not None:
        store.set_setting(c, "opus_every_hours", max(1, min(48, int(every_hours))))
    if daily_max is not None:
        store.set_setting(c, "opus_daily_max", max(1, min(100, int(daily_max))))


def _today_start(now):
    return int(now // 86400 * 86400)


def reviewed_today(c, now=None):
    now = now or time.time()
    return c.execute(
        "SELECT COUNT(*) n FROM ai_analysis WHERE model LIKE 'claude:%' AND created_at>=?", (_today_start(now),)
    ).fetchone()["n"]


MIN_GAP_S = 1800  # new ideas are reviewed within ~30 minutes of appearing
STALE_MOVE = 0.5  # re-review once if price moved more than this x the stop distance since the review


def last_error(c):
    return store.get_setting(c, "opus_last_error", "")


def retry_at(c):
    return store.get_setting(c, "opus_retry_at", 0)


def available():
    return deep.claude_path() is not None


def _close_at(c, symbol, ts):
    from tradebot import config

    r = c.execute(
        "SELECT close FROM candles WHERE symbol=? AND timeframe=? AND ts<=? ORDER BY ts DESC LIMIT 1",
        (symbol, config.TIMEFRAME, ts),
    ).fetchone()
    return r["close"] if r else None


def stale_ids(c, rows, now):
    """Ideas whose single review is now out of date: price moved > 0.5x the stop distance, or a new headline arrived.
    Only one re-review per idea."""
    out = []
    for r in rows:
        revs = c.execute(
            "SELECT created_at FROM ai_analysis WHERE idea_id=? AND model LIKE 'claude:%' ORDER BY created_at",
            (r["id"],),
        ).fetchall()
        if len(revs) != 1:
            continue  # none: handled as new; 2 or more: already re-reviewed
        t = revs[0]["created_at"]
        if now - t < settings(c)["opus_every_hours"] * 3600:
            continue  # spacing for re-reviews
        then, last = _close_at(c, r["symbol"], t), _close_at(c, r["symbol"], now)
        risk = abs(r["entry"] - r["stop"])
        moved = then and last and risk and abs(last - then) > STALE_MOVE * risk
        newsy = c.execute(
            "SELECT 1 FROM news WHERE published_at>? AND published_at<=? AND symbols LIKE ? LIMIT 1",
            (t, now, f'%"{r["symbol"]}"%'),
        ).fetchone()
        if moved or newsy:
            out.append(r["id"])
    return out


def tick(now=None, force=False):
    """Called from the refresh loop. Reviews new ideas (and once-only re-reviews of stale ones) in ONE batched call,
    within the daily cap."""
    now = now or time.time()
    c = store.conn()
    s = settings(c)
    if not force and not s["opus_auto"]:
        return "off"
    if not deep.claude_path():
        return "unavailable"
    rows = analysis.eligible(c, now)
    new = [
        r["id"]
        for r in rows
        if not c.execute("SELECT 1 FROM ai_analysis WHERE idea_id=? AND model LIKE 'claude:%'", (r["id"],)).fetchone()
    ]
    stale = stale_ids(c, rows, now)
    if QUEUE_FILTER:
        new = QUEUE_FILTER(c, new)
    if not (new or stale):
        return "nothing"
    if not force and now < retry_at(c):
        return "waiting"
    if not force and now - store.get_setting(c, "opus_last_run", 0) < MIN_GAP_S:
        return "waiting"
    left = s["opus_daily_max"] - reviewed_today(c, now)
    if left <= 0:
        return "daily_cap"
    todo = (new + stale)[:left]
    store.set_setting(c, "opus_last_run", int(now))
    out = analysis.run(
        c,
        "claude",
        deep.MODEL,
        deep.analyse_one,
        todo,
        now,
        once_per_idea=True,
        batch_call=deep.analyse_batch,
        force_ids=set(stale),
    )
    failed = bool(out["skipped"]) and not out["results"]
    store.set_setting(c, "opus_last_error", "error" if failed else "")
    store.set_setting(c, "opus_retry_at", int(now + RETRY_AFTER_FAIL_S) if failed else 0)
    return "failed" if failed else "ok"


def status_of(c, idea_id, claude_ok):
    """Overlay for one idea: confirmed / downgraded / rejected / awaiting / failed / unavailable."""
    a = analysis.latest(c, idea_id, "claude")
    if not a:
        h = STATUS_HOOK(c, idea_id) if STATUS_HOOK else None
        if h:
            return h
        if not claude_ok:
            return {"status": "unavailable", "label": "No Opus review"}
        if last_error(c):
            hhmm = time.strftime("%H:%M", time.localtime(retry_at(c))) if retry_at(c) else "soon"
            return {"status": "awaiting", "label": f"Opus review failed, retrying at {hhmm}"}
        return {"status": "awaiting", "label": "Awaiting Opus review"}
    x = a["analysis"]
    v = x["verdict"]
    return {
        "status": {"confirm": "confirmed", "downgrade": "downgraded", "reject": "rejected"}[v],
        "label": {"confirm": "Opus confirmed", "downgrade": "Opus: watch only", "reject": "Opus rejected"}[v],
        "reason": x["verdict_reason"],
        "directionView": x["direction_view"],
        "reviewedAt": a["createdAt"],
    }


def apply_to_feed(feed, c=None):
    """Re-orders the engine's feed by the Opus verdicts. Rejected ideas leave the top list; downgraded ones move to the
    watchlist."""
    c = c or store.conn()
    ok = available()
    err = last_error(c)
    keep, rejected = [], []
    for i in feed.get("ideas", []):
        o = status_of(c, i["id"], ok)
        i["opus"] = o
        opposite = o.get("directionView") in ("long", "short") and o["directionView"] != i["direction"]
        if o["status"] == "rejected" or i.get("dataFault"):
            if i.get("dataFault"):
                o.update(status="rejected", label="Not counted: frozen prices")
            i["signal"] = "watch"
            rejected.append(i)  # visible at the bottom of the watchlist, not on the top list
        elif o["status"] == "downgraded" or (o["status"] == "confirmed" and opposite):
            if opposite and o["status"] == "confirmed":
                o.update(
                    status="downgraded",
                    label="Opus: watch only",
                    reason=(o.get("reason") or "") + " Opus sees the opposite direction.",
                )
            i["signal"] = "watch"
            feed.setdefault("watchlist", []).insert(0, i)
        else:
            keep.append(i)
    rank = {"confirmed": 0, "awaiting": 1, "unavailable": 1}
    keep.sort(key=lambda i: (rank.get(i["opus"]["status"], 1), -(i.get("confidence") or 0)))
    feed["ideas"] = keep
    # rejected ideas appear once, at the bottom of the watchlist
    ids_rej = {i["id"] for i in rejected}
    feed["watchlist"] = [w for w in feed.get("watchlist", []) if w["id"] not in ids_rej] + rejected
    for w in feed.get("watchlist", []):
        w.setdefault("opus", {"status": "watch", "label": "Watchlist"})
    msg = "" if ok else "No Opus review: Claude Code is not installed. Showing engine ideas only."
    if ok and err and retry_at(c):
        msg = (
            "The last Opus review failed. Retrying at "
            + time.strftime("%H:%M", time.localtime(retry_at(c)))
            + ". Open Claude Code once to check you are signed in."
        )
    feed["opus"] = {"available": ok, "message": msg, "rejectedCount": len(rejected)}
    # NVIDIA news notes
    try:
        notes = {r["news_id"]: r for r in c.execute("SELECT * FROM news_notes")}
        for n in feed.get("news", []):
            if n["id"] in notes:
                n["aiSummary"] = notes[n["id"]]["summary"]
                n["aiTag"] = notes[n["id"]]["tag"]
    except Exception:
        pass
    return feed


def scorecard(c):
    groups = {"confirmed": [], "downgraded": [], "rejected": [], "unreviewed": []}
    rows = c.execute(
        "SELECT id, filled_at, closed_at, r_multiple FROM ideas WHERE status!='open' AND r_multiple IS NOT NULL AND"
        " strategy='champion' AND signal IN ('buy','sell') AND " + db.COUNTABLE
    ).fetchall()
    for r in rows:
        cut = r["filled_at"] or r["closed_at"]
        a = c.execute(
            "SELECT result FROM ai_analysis WHERE idea_id=? AND model LIKE 'claude:%' AND created_at<=? ORDER BY"
            " created_at DESC LIMIT 1",
            (r["id"], cut),
        ).fetchone()
        v = json.loads(a["result"])["verdict"] if a else None
        groups[{"confirm": "confirmed", "downgrade": "downgraded", "reject": "rejected"}.get(v, "unreviewed")].append(
            r["r_multiple"]
        )
    out = []
    for k, v in groups.items():
        out.append(
            {
                "group": k,
                "trades": len(v),
                "hitRate": round(sum(1 for x in v if x > 0) / len(v), 3) if v else None,
                "avgR": round(sum(v) / len(v), 3) if v else None,
            }
        )
    return {
        "groups": out,
        "note": (
            "Forward paper results only. Reviews made after an idea filled are counted as unreviewed. Small samples"
            " mean nothing: wait for 30+ trades per group."
        ),
        "minTrades": 30,
    }


def opus_confirmed_ids(c):
    """The Opus-confirmed subset for the stop rule: champion ideas that FILLED and whose latest Opus review made BEFORE
    the fill was 'confirm'
    (and not pointing the opposite way: the feed treats that as a downgrade). Reviews made after the fill never count.
    Registered with the engine
    (learn.set_opus_provider) so the engine can report the subset beside the system record."""
    out = set()
    for r in c.execute(
        "SELECT id, direction, filled_at FROM ideas WHERE strategy='champion' AND filled_at IS NOT NULL AND "
        + db.COUNTABLE
    ).fetchall():
        a = c.execute(
            "SELECT result FROM ai_analysis WHERE idea_id=? AND model LIKE 'claude:%' AND created_at<=? ORDER BY"
            " created_at DESC LIMIT 1",
            (r["id"], r["filled_at"]),
        ).fetchone()
        if not a:
            continue
        x = json.loads(a["result"])
        if x.get("verdict") == "confirm" and x.get("direction_view") in (None, "none", r["direction"]):
            out.add(r["id"])
    return out
