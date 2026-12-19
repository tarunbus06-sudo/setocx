"""Hard guardrails that sit OUTSIDE any model. No model output (p_take, threshold, anything) can override them.
Paper only: there is no order code anywhere in this project. Pre-registered in Amendment 2 of CHAMPION_CHALLENGER.md."""
import numpy as np

MAX_PER_DAY = 5            # at most this many kept ideas per UTC day
MAX_COST_R = 0.15          # round-trip cost / R gate (same as rules-v1.3)
KILL_WINDOW = 20           # rolling window of closed kept trades
KILL_AVG_R = -0.5          # kill switch trips when the rolling average R is below this

def kill_switch_tripped(recent_r):
    """recent_r: R multiples of the most recent closed kept trades (any order of arrival: only the LAST KILL_WINDOW count, caller sorts by close time)."""
    r = [x for x in recent_r if x is not None][-KILL_WINDOW:]
    return len(r) >= KILL_WINDOW and float(np.mean(r)) < KILL_AVG_R

def allow(cost_r, has_stop, kept_today, recent_r, p_take=None):
    """Decide whether the model may take a candidate. Returns (ok, reason). `p_take` is accepted and IGNORED on purpose."""
    if not has_stop:
        return False, "no stop"
    if cost_r is None or cost_r > MAX_COST_R:
        return False, "cost gate"
    if kept_today >= MAX_PER_DAY:
        return False, "daily cap"
    if kill_switch_tripped(recent_r):
        return False, "kill switch"
    return True, None

def apply_stream(rows):
    """Apply every guardrail to a chronological stream of model-kept candidates (OOS evaluation). rows need t, closed_ts, r, cost_r.
    Returns (accepted, blocked_by_reason). The kill switch, once tripped, blocks the rest of the stream (a new model resets it)."""
    accepted, blocked, per_day = [], {}, {}
    for x in sorted(rows, key=lambda y: (y["t"], y.get("symbol", ""))):
        day = x["t"] // 86400
        closed = sorted((a for a in accepted if a["closed_ts"] <= x["t"]), key=lambda a: a["closed_ts"])
        ok, why = allow(x.get("cost_r"), x.get("has_stop", True), per_day.get(day, 0), [a["r"] for a in closed])
        if not ok:
            blocked[why] = blocked.get(why, 0) + 1
            continue
        per_day[day] = per_day.get(day, 0) + 1
        accepted.append(x)
    return accepted, blocked
