"""Earning trust before real money: the "Ready for real money?" check (ready-v2) and the switch-off for kinds of ideas
that keep losing (off-v1).

The numbers are registered in tradebot/docs/CHAMPION_CHALLENGER.md, Amendments 7 and 12. Both are replayed from the stored
trades every time, so a status can always be explained and nobody can nudge it.
Nothing here changes the engine or places an order. Green means "passed this practice test", never "will make money"."""

import bisect, math
from tradebot import config, learn_ml

MIN_DAYS, WEEKS = 20, 8
KINDS = {
    ("stock", "long"): "Buy stocks",
    ("stock", "short"): "Sell stocks",
    ("crypto", "long"): "Buy crypto",
    ("crypto", "short"): "Sell crypto",
}
CHECKS, P_OFF, BACK = (30, 60, 100, 200), 0.0125, 30
LOOKS = {"you": ((50, 100, 200, 400), 0.0125), "bot": ((200, 400), 0.025)}
MAX_DROP, LUCKY, WATCH = -10.0, 0.05, 30
# The champion's price rules replayed on 2020-01-15 to 2026-12-16 without the news check (tools/kinds_study.py): trades,
# average R, losing in both halves. Shown, never used.
PAST = {
    ("stock", "long"): (2418, -0.006, False),
    ("stock", "short"): (2086, -0.108, False),
    ("crypto", "long"): (2294, 0.023, False),
    ("crypto", "short"): (2164, -0.036, False),
}
PAST_FROM = 2020


def kind(t):
    return (t["asset_class"], t["direction"])


def _avg(x):
    return sum(x) / len(x) if x else None


def _days(ts):
    return len({t // 86400 for t in ts})


# ---------- kinds of ideas ----------
def kinds(trades):
    """trades: [{"t" opened, "done" when its result was known, "r", "kind"}]. One row per kind with its state and every
    period it was off."""
    out = []
    for n, (k, name) in enumerate(KINDS.items()):
        mine = sorted((x for x in trades if x["kind"] == k), key=lambda x: (x["done"], x["t"]))
        born, todo, got, late, off, checks = None, list(CHECKS), [], [], [], []
        for x in mine:
            if off and off[-1][1] is None:
                if x["t"] <= off[-1][0]:
                    continue
                late.append(x["r"])
                if len(late) >= BACK and len(late) % 10 == 0 and _avg(late[-BACK:]) > 0:
                    off[-1][1] = born = x["done"]
                    checks.append(
                        {
                            "at": x["done"],
                            "n": len(late),
                            "avgR": round(_avg(late[-BACK:]), 3),
                            "p": None,
                            "result": "on",
                        }
                    )
                    todo, got, late = list(CHECKS), [], []
                continue
            if born is not None and x["t"] <= born:
                continue
            got.append(x)
            if todo and len(got) >= todo[0] and _days([y["t"] for y in got]) >= MIN_DAYS:
                at = todo.pop(0)
                a = _avg([y["r"] for y in got])
                p = learn_ml.mean_gt0_p(
                    [{"t": y["t"], "r": -y["r"]} for y in got], seed=7000 + 10 * n + CHECKS.index(at)
                )
                bad = a < 0 and p < P_OFF
                checks.append(
                    {"at": x["done"], "n": len(got), "avgR": round(a, 3), "p": p, "result": "off" if bad else "kept"}
                )
                if bad:
                    off.append([x["done"], None])
                    late = []
        isoff = bool(off) and off[-1][1] is None
        cur = late if isoff else [y["r"] for y in got]
        a = _avg(cur)
        last = checks[-1] if checks else None
        text = (
            f"Switched off after {last['n']} trades that lost {-last['avgR']:.2f}R on average. {len(late)} tracked"
            f" since. It comes back when its latest {BACK} trades are above zero."
            if isoff
            else (
                f"{len(cur)} of {todo[0]} trades collected for the next check."
                if todo
                else f"Still on after its last check, at {CHECKS[-1]} trades."
            )
        )
        out.append(
            {
                "key": "-".join(k),
                "name": name,
                "off": isoff,
                "trades": len(cur),
                "offAfter": last["n"] if isoff else None,
                "avgR": None if a is None else round(a, 3),
                "winRate": round(sum(r > 0 for r in cur) / len(cur), 3) if cur else None,
                "text": text,
                "periods": off,
                "checks": checks,
                "past": {"trades": PAST[k][0], "avgR": PAST[k][1], "losing": PAST[k][2], "from": PAST_FROM},
            }
        )
    return out


def is_off(rows, k, t):
    """Was this kind switched off at time t?"""
    r = next(r for r in rows if r["key"] == "-".join(k))
    return any(a <= t and (b is None or t < b) for a, b in r["periods"])


# ---------- ready for real money? ----------
def _without_best(rs):
    return sum(sorted(rs)[: len(rs) - math.ceil(LUCKY * len(rs))])


def ready(who, acct, start, now, spy, known, real):
    """acct = paperbook.account(...), spy = paperbook.spy(...) (its "line" is daily), known(trade) = when its result
    could be known, real(trades, time) = their results in R with real-life costs, None where a cost is not known."""
    looks, pmax = LOOKS[who]
    done = acct["closed"]
    n = len(done)
    rs = [t["r"] for t in done]
    ts = [x["t"] for x in spy["line"]]
    held = lambda t: spy["line"][max(0, bisect.bisect_right(ts, t - config.BAR_SECONDS) - 1)][
        "c"
    ]  # SPY's value at t, in the same pounds: only bars that had already ended
    pays = lambda l, at: None not in (x := real(l, at)) and _avg(x) > 0
    green, passed, why, last, todo, opened = False, None, None, None, list(looks), set()
    eq = peak = acct["line"][0]["c"]
    drop = 0.0
    drops = acct.get("drops") or []
    when = [d[0] for d in drops]
    for m, t in enumerate(done, 1):
        eq += t["pnl"]
        peak = max(peak, eq)
        drop = min(drop, (eq / peak - 1) * 100)
        at = known(t)
        h = bisect.bisect_right(when, at)
        drop = min(drop, drops[h - 1][1] if h else 0.0)
        opened.add(t["filled_at"] // 86400)
        if (
            todo and m >= todo[0] and at - start >= WEEKS * 7 * 86400 and len(opened) >= MIN_DAYS
        ):  # a look waits for 8 weeks and 20 days, then looks at everything so far
            todo = [x for x in todo if x > m]
            p = learn_ml.mean_gt0_p([{"t": x["filled_at"], "r": x["r"]} for x in done[:m]], seed=9000 + m)
            rr = real(done[:m], at)
            pr = None
            if None not in rr:
                pr = learn_ml.mean_gt0_p([{"t": x["filled_at"], "r": r} for x, r in zip(done, rr)], seed=9000 + m)
            green = _avg(rs[:m]) > 0 and p < pmax and eq > held(at) and drop >= MAX_DROP and _without_best(rs[:m]) > 0
            green = green and pr is not None and _avg(rr) > 0 and pr < pmax
            passed, why = (m if green else None), None
            last = {"n": m, "p": p, "real": pr}
        elif green and not (eq > held(at) and drop >= MAX_DROP and _avg(rs[:m][-WATCH:]) > 0 and pays(done[:m], at)):
            green, why = False, "It passed before, but the results got worse since then."
    beats, small, late = (
        acct["equity"] > spy["equity"],
        min(drop, acct["drawdownPct"]) >= MAX_DROP,
        not rs or _avg(rs[-WATCH:]) > 0,
    )
    rr = real(done, now)
    unknown = rr.count(None)
    if green and not (beats and small and late and not unknown and _avg(rr) > 0):
        green, why = False, "It passed before, but the results got worse since then."
    had, nxt = last is not None, todo[0] if todo else None
    days = _days([t["filled_at"] for t in done])
    weeks = int((now - start) // (7 * 86400))
    g = lambda x: f"{'-' if x < 0 else '+'}£{abs(x):,.2f}"
    st = lambda ok, early=False: "wait" if early else "ok" if ok else "no"
    pts = [
        {
            "name": "Enough trades",
            "state": st(True, n < looks[0]),
            "text": f"{n} finished" + (f", next check at {nxt}" if nxt else ""),
        },
        {
            "name": "Enough time",
            "state": st(True, weeks < WEEKS or days < MIN_DAYS),
            "text": f"{weeks} of {WEEKS} weeks, trades on {days} of {MIN_DAYS} days",
        },
        {
            "name": "Profit that isn't luck",
            "state": st(had and _avg(rs) > 0 and last["p"] < pmax, not had),
            "text": (
                (f"{_avg(rs):+.2f}R per trade after costs" if n else "No finished trades")
                + (
                    f". Chance this is luck, at the last check: {last['p'] * 100:.1f}%, it must be below"
                    f" {pmax * 100:g}%"
                    if had
                    else ""
                )
            ),
        },
        {
            "name": "Profit at real costs",
            "state": st(
                had and not unknown and _avg(rr) > 0 and last["real"] is not None and last["real"] < pmax, not had
            ),
            "text": (
                "No finished trades"
                if not n
                else (
                    f"A real cost is not known yet for {unknown} of {n} trades"
                    if unknown
                    else f"{_avg(rr):+.2f}R per trade with a broker's real costs"
                )
            )
            + (
                f". Chance this is luck, at the last check: {last['real'] * 100:.1f}%, it must be below {pmax * 100:g}%"
                if had and last["real"] is not None
                else ""
            ),
        },
        {
            "name": "Better than holding SPY",
            "state": st(beats, not n),
            "text": f"{g(acct['profit'])} against {g(spy['profit'])}",
        },
        {
            "name": "No big drop",
            "state": st(small, not n),
            "text": f"Biggest drop {abs(min(drop, acct['drawdownPct'])):.1f}%, the limit is {-MAX_DROP:.0f}%",
        },
        {
            "name": "Not just a few lucky trades",
            "state": st(_without_best(rs) > 0, not had),
            "text": "Without its best 5% of trades: " + (f"{_without_best(rs):+.1f}R in total" if n else "nothing yet"),
        },
    ]
    text = (
        f"It passed the practice test at {passed} trades. That is no promise: real trades can still lose money."
        if green
        else "Not yet. "
        + (why + " " if why else "")
        + (
            f"{n} of {looks[0]} practice trades finished."
            if n < looks[0]
            else (
                f"{n} practice trades finished, but the check also needs {WEEKS} weeks and trades on {MIN_DAYS}"
                " different days."
                if not had
                else f"It did not pass the check at {last['n']} trades." if not why else ""
            )
        )
        + (
            f" The next check is at {nxt} trades."
            if had and nxt
            else " There are no checks left, so it can't pass this test any more." if had else ""
        )
    )
    return {"who": who, "ready": bool(green), "text": text.strip(), "trades": n, "next": nxt, "points": pts}
