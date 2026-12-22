"""Explorer (explorer-v1, Amendment 9): free practice with its own £10,000 of virtual money.

It takes every asset with a clear price direction, also without news, with a weak signal or with high costs, and puts
little money in each trade. It is kept apart from the bot's
account, the "Ready for real money?" check, the rules from trades and the weekly training. Its use: each trade notes
which of the bot's checks it would have passed, so finished
trades can show which checks really help. A finding is information. It never changes the bot by itself."""

from tradebot import config, learn

RISK, SHARE = 0.001, 0.02  # 0.1% of the account at risk and at most 2% of it in one trade
CHECKS = (
    ("news", "News agrees", "Recent headlines pointed the same way"),
    ("strength", "Strong signal", "The price signal scored 20 or more out of 100"),
    ("cost", "Low costs", "Costs were at most 0.15 of the amount at risk"),
)
LOOKS, MIN_SIDE, MIN_DAYS = (
    (100, 200, 400, 800),
    30,
    20,
)  # finished trades at which a check is judged; trades and different days needed on each side
P_MAX = 0.05 / (len(CHECKS) * 2 * len(LOOKS))  # every look, in both directions, is paid for
BOOT = 20000


def judge(trades):
    """trades: [{"t","done","r","checks"}]. For each check: the results with and without it, and a verdict once there is
    enough evidence. A verdict is final."""
    trades = sorted(trades, key=lambda x: x["done"])
    out = []
    avg = lambda x: round(sum(t["r"] for t in x) / len(x), 3) if x else None
    days = lambda x: len({t["t"] // 86400 for t in x})
    for n, (key, name, meaning) in enumerate(CHECKS):
        a, b, todo, state, at = [], [], list(LOOKS), "open", None
        for x in trades:
            if key not in x["checks"]:
                continue
            (a if x["checks"][key] else b).append(x)
            if (
                state != "open"
                or not todo
                or len(a) + len(b) < todo[0]
                or min(len(a), len(b)) < MIN_SIDE
                or min(days(a), days(b)) < MIN_DAYS
            ):
                continue
            while todo and todo[0] <= len(a) + len(b):
                look = todo.pop(0)
            up = learn.paired_bootstrap(a, b, n * 1000 + look, BOOT)
            down = learn.paired_bootstrap(b, a, n * 1000 + look, BOOT)
            state = "helps" if up[1] < P_MAX else "hurts" if down[1] < P_MAX else "open" if todo else "none"
            at = x["done"] if state != "open" else None
        k = len(a) + len(b)
        text = {
            "helps": "This check really helps",
            "hurts": "This check makes results worse",
            "none": f"No clear difference after {LOOKS[-1]} trades",
        }.get(state) or (
            f"Too early: {k} of {todo[0]} trades"
            if todo and k < todo[0]
            else "Too early: it needs more trades and days on both sides"
        )
        out.append(
            {
                "key": key,
                "name": name,
                "meaning": meaning,
                "state": state,
                "at": at,
                "text": text,
                "with": {"trades": len(a), "avgR": avg(a)},
                "without": {"trades": len(b), "avgR": avg(b)},
            }
        )
    return out


def book(e, now):
    from . import paperbook as pb

    first = e.execute("SELECT MIN(created_at) FROM ideas WHERE strategy=?", (config.STRAT_EXPLORER,)).fetchone()[0]
    start = first or now
    tr = [{**t, "who": "explorer"} for t in pb.bot_trades(e, start, config.STRAT_EXPLORER)]
    a = pb.hourly(e, pb.account(tr, start, now, RISK, SHARE), start, now)
    done = [
        {"t": t["created_at"], "done": pb.known(t), "r": t["r"], "checks": t["checks"]}
        for t in tr
        if t["closed_at"] and t["r"] is not None
    ]
    wait = e.execute(
        "SELECT COUNT(*) FROM ideas WHERE strategy=? AND status='open' AND filled_at IS NULL AND expires_at>?",
        (config.STRAT_EXPLORER, now),
    ).fetchone()[0]
    return {
        "start": first,
        "account": a,
        "equity": a["equity"],
        "profit": a["profit"],
        "winRate": a["winRate"],
        "drawdownPct": a["drawdownPct"],
        "open": len(a["open"]),
        "closed": len(a["closed"]),
        "waiting": wait,
        "checks": judge(done),
    }


def page(b):
    from . import paperbook as pb

    return {
        **{k: v for k, v in b.items() if k != "account"},
        "openTrades": [pb.row(t) for t in b["account"]["open"]],
        "closedTrades": [pb.row(t) for t in b["account"]["closed"][::-1][:100]],
    }
