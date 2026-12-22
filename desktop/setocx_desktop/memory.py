"""Trade memory, part 1: rules learned from finished trades (memory-v1). The rules of this file are registered in
docs/CHAMPION_CHALLENGER.md, Amendment 6.

The first finished trade with a given sign only DRAFTS a rule. Evidence for it is every comparable trade OPENED AFTER
the draft, with the sign against without it, looked at only
at 30, 60, 100 and 200 trades. Everything is replayed from the stored trades each time, so a rule's status can always be
explained and nobody can nudge it.
An active "avoid" rule marks ideas on Today and steers the "Bot + memory" account. It never changes the engine's own
paper test.
"""

import json, math
from datetime import datetime, timezone
from tradebot import learn

TAGS = {  # key: (short name, what it means)
    "crypto": ("Crypto", "The asset is a coin, not a stock"),
    "sell": ("Sell ideas", "The trade wins when the price falls"),
    "chasing": ("Chasing", "RSI was above 70 on a buy, or below 30 on a sell: the move had already run hot"),
    "quiet": ("Quiet volume", "Less than 0.7 times the usual volume"),
    "busy": ("Busy volume", "More than 1.5 times the usual volume"),
    "moved": ("Late entry", "The price had already moved more than 5% this way in the last 24 hourly bars"),
    "strong_news": ("Strong news", "The news score agreed strongly (0.5 or more)"),
    "mixed_news": ("Mixed news", "Some headlines pointed the other way"),
    "weekend": ("Weekend entry", "Opened on a Saturday or Sunday (UTC)"),
    "high_score": ("High score", "The idea's signal strength was 60 or more"),
}
CHECKS = (30, 60, 100, 200)
MIN_PLAIN = 30  # trades without the sign needed for a comparison
MIN_DAYS = (
    20  # different days on each side: the test resamples whole days, and with only a few days luck looks like proof
)
MIN_DIFF = 0.05  # R per trade
P_MAX = 0.05 / (len(TAGS) * 2 * len(CHECKS))  # every look at every possible rule is paid for
BOOT = 20000
WATCH = 30  # an active rule is re-checked on its latest 30 trades


def tags(i):
    """{tag: True | False | None}. None = not known for this trade (a hand-logged trade has no volume or news record)."""
    f = i.get("features") or {}
    n = lambda k: f.get(k) if isinstance(f.get(k), (int, float)) and math.isfinite(f[k]) else None
    s = 1 if i["direction"] == "long" else -1
    rsi, vr, mv = n("rsi"), n("vol_ratio"), n("ret_24")
    has = bool(f)
    news = [
        abs(e["value"])
        for e in i.get("evidence_for") or []
        if e.get("kind") == "news" and isinstance(e.get("value"), (int, float))
    ]
    return {
        "crypto": i["asset_class"] == "crypto",
        "sell": s < 0,
        "chasing": None if rsi is None else rsi > 70 if s > 0 else rsi < 30,
        "quiet": None if vr is None else vr < 0.7,
        "busy": None if vr is None else vr > 1.5,
        "moved": None if mv is None else mv * s > 0.05,
        "strong_news": (max(news) >= 0.5 if news else False) if has else None,
        "mixed_news": any(e.get("kind") == "news" for e in i.get("evidence_against") or []) if has else None,
        "weekend": datetime.fromtimestamp(i["t"], timezone.utc).weekday() >= 5,
        "high_score": None if i.get("score") is None else i["score"] >= 60,
    }


def title(tag, side):
    return ("Avoid: " if side == "avoid" else "Prefer: ") + TAGS[tag][0].lower()


def _cmp(side, a, b, seed):
    """How much better the rule's side did, in R per trade, and its p-value. a = with the sign, b = without."""
    good, bad = (b, a) if side == "avoid" else (a, b)
    return learn.paired_bootstrap(good, bad, seed, BOOT)


def _days(x):
    return len({t["t"] // 86400 for t in x})


def _avg(x):
    return round(sum(t["r"] for t in x) / len(x), 3) if x else None


def replay(trades):
    """trades: [{"id","t" opened,"done" when its result was known,"r","tags","evidence": bool}]. Returns every rule with
    its history.
    "evidence": False = may draft a rule but is not counted (it repeats a trade already in the record)."""
    trades = sorted(trades, key=lambda x: (x["done"], x["id"]))
    out = []
    for n, tag in enumerate(TAGS):
        first = next((x for x in trades if x["tags"].get(tag)), None)
        side = None
        if not first:
            continue
        side, born, why = ("prefer" if first["r"] > 0 else "avoid"), first["done"], first["id"]
        for turn in range(2):
            r = _one(tag, side, born, why, trades, n * 2 + turn + 1)
            out.append(r)
            if r["status"] != "retired" or not r["flipped"]:
                break
            side, born, why = ("avoid" if side == "prefer" else "prefer"), r["endedAt"], None
    return out


def _one(tag, side, born, why, trades, seed):
    r = {
        "id": f"{side}-{tag}",
        "tag": tag,
        "side": side,
        "title": title(tag, side),
        "meaning": TAGS[tag][1],
        "status": "candidate",
        "draftedAt": born,
        "draftedFrom": why,
        "activeFrom": None,
        "endedAt": None,
        "flipped": False,
        "checks": [],
        "because": "Drafted from one trade. One trade proves nothing, so it waits for evidence.",
    }
    w, b, todo, last = [], [], list(CHECKS), 0
    for x in trades:
        if x["t"] <= born or not x["evidence"] or x["tags"].get(tag) is None:
            continue
        (w if x["tags"][tag] else b).append(x)
        if r["status"] == "active":
            if (
                x["tags"][tag]
                and (late := [y for y in w if y["t"] > r["activeFrom"]])
                and len(late) >= WATCH
                and len(late) % 10 == 0
                and len(late) != last
            ):
                last = len(late)
                late = late[-WATCH:]
                t0 = min(y["t"] for y in late)
                plain = [y for y in b if y["t"] >= t0]
                plain = plain if len(plain) >= MIN_PLAIN else b[-MIN_PLAIN:]
                if len(plain) >= MIN_PLAIN:
                    d = (_avg(plain) - _avg(late)) * (1 if side == "avoid" else -1)
                    r["checks"].append(
                        {
                            "at": x["done"],
                            "n": len(late),
                            "diff": round(d, 3),
                            "p": None,
                            "result": "kept" if d > 0 else "retired",
                        }
                    )
                    if d <= 0:
                        r.update(
                            status="retired",
                            endedAt=x["done"],
                            because=f"It stopped working: over its latest {WATCH} trades the advantage was gone.",
                        )
                        break
            continue
        if todo and len(w) >= todo[0] and len(b) >= MIN_PLAIN and _days(w) >= MIN_DAYS and _days(b) >= MIN_DAYS:
            at = todo.pop(0)
            d, p = _cmp(side, w, b, seed * 100 + at)
            res = "waiting"
            if d >= MIN_DIFF and p < P_MAX:
                res = "active"
            elif d < 0 and at >= 60:
                res = "retired"
            elif at == CHECKS[-1]:
                res = "retired"
            r["checks"].append({"at": x["done"], "n": len(w), "diff": d, "p": p, "result": res})
            if res == "active":
                r.update(
                    status="active",
                    activeFrom=x["done"],
                    because=f"{len(w)} later trades support it: {d:+.2f}R per trade, p {p:.4f}.",
                )
            elif res == "retired":
                r.update(
                    status="retired",
                    endedAt=x["done"],
                    flipped=d < 0,
                    because=f"After {len(w)} later trades "
                    + ("the opposite looks true." if d < 0 else "there was still no clear effect."),
                )
                break
    if r["status"] == "candidate" and w:
        r["because"] = (
            f"{len(w)} of {todo[0] if todo else CHECKS[-1]} later trades collected. Not used for decisions yet."
        )
    r.update(
        trades=len(w),
        plain=len(b),
        winRate=round(sum(x["r"] > 0 for x in w) / len(w), 3) if w else None,
        avgR=_avg(w),
        avgRPlain=_avg(b),
        next=todo[0] if todo and r["status"] == "candidate" else None,
        evidenceIds=[x["id"] for x in w[-20:]],
    )
    return r


def active_at(rules, t):
    return [r for r in rules if r["activeFrom"] and r["activeFrom"] <= t and (r["endedAt"] is None or t < r["endedAt"])]


def matching(rules, tg):
    return [r for r in rules if tg.get(r["tag"])]


# ---------- lessons ----------
LEAD = {
    "hit_target": "It reached the target",
    "hit_stop": "It hit the stop",
    "expired": "Time ran out before the stop or the target was reached",
    "closed": "Closed by hand",
}


def lesson(status, ret, r, tg, hours=None):
    """A short plain-English lesson. Fixed wording from the trade's own facts: no AI, no cost, nothing invented."""
    warn = [TAGS[k][0].lower() for k in ("chasing", "quiet", "moved", "mixed_news") if tg.get(k)]
    good = [TAGS[k][0].lower() for k in ("strong_news", "busy", "high_score") if tg.get(k)]
    took = "" if hours is None else f" after {round(hours)} hours" if hours < 48 else f" after {round(hours / 24)} days"
    s = f"{LEAD.get(status, 'Closed')}{took}: {'+' if ret > 0 else ''}{ret:.2f}% after costs" + (
        f" ({r:+.2f}R)." if r is not None else "."
    )
    if all(tg.get(k) is None for k in ("chasing", "quiet", "moved", "mixed_news")):
        return s + " SETOCX has no record of the signs at the start. One trade proves nothing on its own."
    if ret <= 0:
        s += (
            f" Warning signs at the start: {', '.join(warn)}."
            if warn
            else " There was no warning sign at the start, so this is a normal loss."
        )
    else:
        s += (
            f" In its favour at the start: {', '.join(good)}." if good else " Nothing special stood out at the start."
        ) + (f" It won despite: {', '.join(warn)}." if warn else "")
    return s + " One trade proves nothing on its own."
