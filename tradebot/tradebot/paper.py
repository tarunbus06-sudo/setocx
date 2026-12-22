"""Paper-trade simulation shared by the live tracker and the backtest. Never places orders.
Rules: fill at the OPEN of the first bar at/after the signal; stop/target keep their distance from the fill;
a bar opening beyond a level exits at the OPEN (gap); a bar touching both stop and target counts as a STOP;
costs per side + stop slippage.
Bars marked frozen (rule DQ-1, dq.py) are never traded on: fills, exits and expiry wait for the next good bar."""

import time
from . import config, db, dq


def simulate(direction, asset_class, entry_ref, stop, target, signal_ts, expires_at, bars, asof):
    """bars: ascending dicts (ts, open, high, low, close). Returns None if not yet filled, else a result dict
    {filled_at, entry, stop, target, status|None, exit_price, return_pct, r_multiple, closed_ts}. status None = still open.
    """
    long = direction == "long"
    sgn = 1 if long else -1
    live = [b for b in bars if b["ts"] >= signal_ts and not b.get("frozen")]
    if not live:
        return None
    if live[0]["ts"] >= expires_at:  # first tradable bar is after expiry
        return {"status": "unfilled"} if asof >= expires_at else None
    fill = live[0]["open"]
    stop_d, tgt_d = abs(entry_ref - stop), abs(target - entry_ref)
    st, tg = fill - sgn * stop_d, fill + sgn * tgt_d
    res = {"filled_at": live[0]["ts"], "entry": fill, "stop": st, "target": tg, "status": None}
    exit_price = status = closed_ts = None
    slip = False
    for b in live:
        if b["ts"] >= expires_at:
            break
        if (b["open"] <= st) if long else (b["open"] >= st):  # gap through stop
            status, exit_price, closed_ts = "hit_stop", b["open"], b["ts"]
            break
        if (b["low"] <= st) if long else (b["high"] >= st):
            status, exit_price, closed_ts, slip = "hit_stop", st, b["ts"], True
            break
        if (b["open"] >= tg) if long else (b["open"] <= tg):  # favourable gap
            status, exit_price, closed_ts = "hit_target", b["open"], b["ts"]
            break
        if (b["high"] >= tg) if long else (b["low"] <= tg):
            status, exit_price, closed_ts = "hit_target", tg, b["ts"]
            break
    if status is None and asof >= expires_at:
        if [b for b in bars if b["ts"] < expires_at][-1].get(
            "frozen"
        ):  # the feed had stopped at expiry: settle at the next good open
            nxt = next((b for b in live if b["ts"] >= expires_at), None)
            if nxt is None:
                return res
            status, exit_price, closed_ts = "expired", nxt["open"], nxt["ts"]
        else:
            last = [b for b in live if b["ts"] < expires_at]
            status, exit_price, closed_ts = "expired", last[-1]["close"], expires_at
    if status:
        ex = exit_price * (1 - sgn * config.STOP_SLIPPAGE_BPS / 1e4) if slip else exit_price
        gross = (ex / fill - 1) * sgn * 100
        net = gross - 2 * config.COST_BPS[asset_class] / 100
        risk_pct = stop_d / fill * 100
        res.update(
            status=status,
            exit_price=ex,
            return_pct=round(net, 4),
            r_multiple=round(net / risk_pct, 3) if risk_pct else None,
            closed_ts=closed_ts,
        )
    return res


def outcome(conn, idea, now):
    """simulate() for one idea on the stored candles. Reads only. None = still waiting for a first tradable bar. Used by
    settle() and by the
    user's own paper account in the desktop layer, so every virtual trade is filled, stopped and charged the same way.
    """
    bars = [
        dict(b)
        for b in conn.execute(
            "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts>=? ORDER BY ts",
            (idea["symbol"], config.TIMEFRAME, idea["created_at"] - 2 * config.BAR_SECONDS),
        )
    ]  # 2 earlier bars: needed to see that a feed has stopped
    # a bar is only usable once complete; the forming bar is excluded
    bars = [b for b in bars if b["ts"] + config.BAR_SECONDS <= now]
    bars = [b for b in dq.mark(idea["symbol"], bars, config.BAR_SECONDS) if b["ts"] >= idea["created_at"]]
    r = simulate(
        idea["direction"],
        idea["asset_class"],
        idea["entry"],
        idea["stop"],
        idea["target"],
        idea["created_at"],
        idea["expires_at"],
        bars,
        now,
    )
    return {"status": "unfilled"} if r is None and now >= idea["expires_at"] else r


def settle(conn, now=None):
    now = int(now or time.time())
    n = 0
    for idea in conn.execute("SELECT * FROM ideas WHERE status='open'").fetchall():
        r = outcome(conn, idea, now)
        if r is None:
            continue
        if r["status"] == "unfilled":  # never tradable before expiry: close with no P&L
            conn.execute(
                "UPDATE ideas SET status='expired', closed_at=?, return_pct=0, r_multiple=0 WHERE id=?",
                (now, idea["id"]),
            )
            n += 1
            continue
        conn.execute(
            "UPDATE ideas SET entry=?, stop=?, target=?, filled_at=? WHERE id=?",
            (r["entry"], r["stop"], r["target"], r["filled_at"], idea["id"]),
        )
        if r["status"]:
            conn.execute(
                "UPDATE ideas SET status=?, exit_price=?, closed_at=?, return_pct=?, r_multiple=? WHERE id=?",
                (r["status"], r["exit_price"], r["closed_ts"], r["return_pct"], r["r_multiple"], idea["id"]),
            )
            n += 1
    conn.commit()
    return n


def track_record(conn):
    """Shown ideas only (strategy 'champion'). Shadows and the all-candidates record are measurement and live in their
    own scorecards."""
    rows = conn.execute(
        "SELECT * FROM ideas WHERE status!='open' AND strategy='champion' AND r_multiple IS NOT NULL AND "
        + db.COUNTABLE
        + " ORDER BY closed_at DESC"
    ).fetchall()  # retired ideas have no result
    n = len(rows)
    first = conn.execute("SELECT MIN(created_at) FROM ideas WHERE strategy='champion' AND " + db.COUNTABLE).fetchone()[
        0
    ]
    wins = sum(1 for r in rows if r["return_pct"] > 0)
    rs = [r["r_multiple"] for r in rows if r["r_multiple"] is not None]
    return {
        "paperTrades": n,
        "wins": wins,
        "losses": n - wins,
        "expired": sum(1 for r in rows if r["status"] == "expired"),
        "hitRate": round(wins / n, 3) if n else None,
        "avgReturnPct": round(sum(r["return_pct"] for r in rows) / n, 3) if n else None,
        "avgR": round(sum(rs) / len(rs), 3) if rs else None,
        "since": first,
        "recent": [
            {
                "ticker": r["symbol"],
                "direction": r["direction"],
                "result": r["status"],
                "returnPct": r["return_pct"],
                "rMultiple": r["r_multiple"],
                "closedAt": r["closed_at"],
            }
            for r in rows[:10]
        ],
    }
