"""Trade memory, part 2: the Obsidian folder. Plain Markdown, linked with [[ ]], so the graph view works.

Home.md, Trades/ (one note per trade), Rules/ (one per rule), Journal/ (one per day) and Forecasts.md. Notes are written
from paper.db and the engine's read-only database; the
databases stay the truth. A note is rewritten only when its facts change, and everything under "## My notes" is the
person's and is always kept. Nothing is ever deleted here.
"""

import os, re, threading, time
from datetime import datetime
from . import bookdb, explorer, forecast, memory, paperbook, paths, timemachine, vault
from .paperbook import UK

MINE = "## My notes"
TOP = "> Written by SETOCX. Add your own thoughts under **My notes**: that part is never changed.\n"
WHO = {"you": "paper", "bot": "bot", "real": "real"}
RESULT = {
    "open": "Open",
    "hit_target": "Reached the target",
    "hit_stop": "Hit the stop",
    "expired": "Time ran out",
    "closed": "Closed",
}
_state = {"error": "", "at": None, "notes": 0}
_lock = threading.Lock()


def day(ts):
    return datetime.fromtimestamp(ts, UK).strftime("%Y-%m-%d")


def when(ts):
    return datetime.fromtimestamp(ts, UK).strftime("%d %b %Y, %H:%M")


def one(text):
    """User or feed text on one safe line: no new headings, links or front matter can be made from it."""
    return re.sub(r"\s+", " ", str(text or "")).replace("[[", "[ [").replace("]]", "] ]").strip()


def money(x):
    return "n/a" if x is None else f"{x:,.2f}" if abs(x) >= 1 else f"{x:.4g}"


def gbp(x):
    return f"{'-' if x < 0 else '+'}£{abs(x):,.2f}"


def safe(name):
    return re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', "-", name)[:120].strip(" .")


def trade_name(t):
    return safe(
        f"{day(t['filled_at'])} {vault.display(t['symbol'])} {'buy' if t['direction'] == 'long' else 'sell'}"
        f" {WHO[t['who']]} {t['id'][:6]}"
    )


def rule_name(r):
    return safe(r["title"].replace(": ", " - "))


def link(n, text=None):
    return f"[[{n}|{text}]]" if text else f"[[{n}]]"


def write(folder, name, body):
    """Keeps the person's part, writes only when something changed, and never leaves half a file."""
    d = paths.memory_dir() / folder if folder else paths.memory_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / (name + ".md")
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    mine = old[old.index("\n" + MINE) + 1 :] if "\n" + MINE in old else MINE + "\n\n"
    new = body.rstrip() + "\n\n" + mine
    if new == old:
        return 0
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(new, encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return 1


def front(**k):
    return "---\n" + "".join(f"{a}: {b}\n" for a, b in k.items()) + "---\n"


def trade_note(t, rules):
    who = {
        "you": "My paper trade (virtual money)",
        "bot": "The bot's virtual trade",
        "real": "My real trade, logged by hand",
    }[t["who"]]
    done = t["status"] != "open"
    side = "Buy" if t["direction"] == "long" else "Sell"
    n = vault.display(t["symbol"])
    L = [
        front(
            type="trade",
            account=WHO[t["who"]],
            asset=n,
            side=side.lower(),
            opened=day(t["filled_at"]),
            closed=day(t["closed_at"]) if t["closed_at"] else "",
            status=t["status"],
            result_pct=t["ret"] if done and t["ret"] is not None else "",
            r=t["r"] if t["r"] is not None else "",
            tags=f"[trade, {WHO[t['who']]}]",
        ),
        f"# {side} {n}: {RESULT.get(t['status'], t['status'])}",
        "",
        TOP,
        f"{who}."
        f" {link(day(t['filled_at']), 'Opened ' + when(t['filled_at'])) if t['who'] != 'real' else link(day(t['filled_at']), 'Opened ' + day(t['filled_at']))}"
        + (f", {link(day(t['closed_at']), 'closed ' + day(t['closed_at']))}." if t["closed_at"] else "."),
        "",
        "## Setup",
        f"- Entry {money(t['fill'])}, stop {money(t['stop'])}"
        + (f", target {money(t['target'])}" if t.get("target") else ""),
    ]
    if t.get("kind") == "near":
        L.append("- A near miss: it had failed one of the bot's checks")
    if t["who"] == "real":
        L.append(f"- Amount £{t['amount']:,.2f}, fees £{t['fees']:,.2f}")
    L += ["", "## Reason", one(t.get("hypothesis")) or one(t.get("reason")) or "No reason was written down."]
    for h, k in (("In favour", "evidence_for"), ("Against", "evidence_against")):
        if t.get(k):
            L += ["", f"**{h}**"] + [f"- {one(x.get('text'))}" for x in t[k][:8]]
    op = t.get("opinions") or {}
    if op:
        L += ["", f"**The AIs:** Opus: {one(op.get('opus'))}. Council: {one(op.get('council'))}."]
    L += ["", "## Result"]
    if done and t["ret"] is not None:
        L += [
            f"{RESULT.get(t['status'])} at {money(t['exit'])}: {t['ret']:+.2f}% after costs"
            + (f", {t['r']:+.2f}R" if t["r"] is not None else "")
            + (f", {gbp(t['pnl'])}" if t.get("pnl") is not None else "")
            + ".",
            "",
            "## Lesson",
            paperbook.lesson(t),
        ]
        if one(t.get("own_lesson")):
            L.append(f"My own lesson: {one(t['own_lesson'])}")
    else:
        L.append("Still open.")
    known = [k for k, v in t["tags"].items() if v]
    L += [
        "",
        "## Signs at the start",
        ", ".join(memory.TAGS[k][0] for k in known) + "." if known else "None of the signs SETOCX tracks.",
    ]
    rs = [r for r in rules if t["tags"].get(r["tag"])]
    if rs and done:
        L += ["", "## Rules this feeds"] + [f"- {link(rule_name(r))} ({r['status']})" for r in rs]
    return "\n".join(L)


def rule_note(r, names):
    pc = lambda x: "n/a" if x is None else f"{x * 100:.0f}%"
    rr = lambda x: "n/a" if x is None else f"{x:+.2f}R"
    L = [
        front(
            type="rule",
            status=r["status"],
            drafted=day(r["draftedAt"]),
            trades=r["trades"],
            win_rate=r["winRate"] if r["winRate"] is not None else "",
            tags=f"[rule, {r['status']}]",
        ),
        f"# {r['title']}",
        "",
        TOP,
        f"**Status: {r['status']}.** {r['because']}",
        "",
        f"**Sign:** {r['meaning']}.",
        "",
        "## Evidence",
        "Only trades opened after the rule was drafted count.",
        "",
        "| | Trades | Won | Average |",
        "|---|---|---|---|",
        f"| With the sign | {r['trades']} | {pc(r['winRate'])} | {rr(r['avgR'])} |",
        f"| Without it | {r['plain']} | | {rr(r['avgRPlain'])} |",
        "",
        "R = profit or loss compared with the amount at risk.",
    ]
    if r["checks"]:
        L += ["", "## Checks"] + [
            f"- {day(c['at'])}: {c['n']} trades, difference {c['diff']:+.3f}R"
            + (f", p {c['p']:.4f}" if c["p"] is not None else "")
            + f" → {c['result']}"
            for c in r["checks"]
        ]
    L += [
        "",
        "## Where it came from",
        (
            link(names[r["draftedFrom"]])
            if r["draftedFrom"] in names
            else "A measured idea of the bot." if r["draftedFrom"] else "The opposite rule was proven wrong."
        ),
    ]
    ev = [names[i] for i in r["evidenceIds"] if i in names]
    if ev:
        L += ["", "## Latest trades"] + [f"- {link(n)}" for n in ev]
    return "\n".join(
        L
        + [
            "",
            "A rule becomes **active** only after enough later trades support it, and is **retired** when they stop"
            " doing so. " + link("Home"),
        ]
    )


def sync(now=None):
    """Writes every note whose facts changed. Returns the number written."""
    now = int(now or time.time())
    with _lock:
        try:
            with vault.engine() as e, bookdb.db() as c:
                d = paperbook.collect(e, c, now)
                d["ready"] = paperbook.readiness(c, d, paperbook.spy(e, d["start"], now), now)
            n = _sync(d, now)
            _state.update(error="", at=now)
            return n
        except OSError as x:
            _state["error"] = f"The notes folder can't be written ({type(x).__name__})."
            raise


def _sync(d, now):
    b, rules = d["books"], d["rules"]
    trades = [t for k in ("you", "bot") for t in b[k]["closed"] + b[k]["open"]] + d["real"]
    trades.sort(key=lambda t: t["filled_at"])
    names = {t["id"]: trade_name(t) for t in trades}
    n = 0
    for t in trades:
        n += write("Trades", names[t["id"]], trade_note(t, rules))
    for r in rules:
        n += write("Rules", rule_name(r), rule_note(r, names))
    # journal: one note per day on which something happened, and today
    days = {day(now): [], day(d["start"]): []}
    put = lambda ts, s: days.setdefault(day(ts), []).append((ts, s))
    put(d["start"], "The paper account started with £10,000 of virtual money.")
    for t in trades:
        w = {"you": "My paper trade", "bot": "The bot", "real": "My real trade"}[t["who"]]
        l = link(names[t["id"]], ("buy " if t["direction"] == "long" else "sell ") + vault.display(t["symbol"]))
        put(t["filled_at"], f"{w} opened: {l}")
        if t["closed_at"] and t["ret"] is not None:
            put(
                t["closed_at"],
                f"{w} finished: {l}, {t['ret']:+.2f}%"
                + (f" ({gbp(t['pnl'])})" if t.get("pnl") is not None else "")
                + f". {RESULT.get(t['status'])}.",
            )
    for t in d["skips"]:
        put(
            t["created_at"],
            f"Skipped {'buy' if t['direction'] == 'long' else 'sell'} {vault.display(t['symbol'])}:"
            f" {one(t['reason']) or 'no reason given'}",
        )
        if t["closed_at"] and t["ret"] is not None:
            put(
                t["closed_at"],
                f"The skipped {vault.display(t['symbol'])} idea finished at {t['ret']:+.2f}%"
                + (": skipping it was right." if t["ret"] < 0 else ": it would have won."),
            )
    for r in rules:
        put(r["draftedAt"], f"Rule drafted: {link(rule_name(r))}")
        if r["activeFrom"]:
            put(r["activeFrom"], f"Rule now **active**: {link(rule_name(r))}")
        if r["endedAt"]:
            put(r["endedAt"], f"Rule **retired**: {link(rule_name(r))}")
    for x in d["signals"]:
        for a, b in x["periods"]:
            put(a, f"**{x['name']}** switched off: this kind of idea keeps losing.")
            if b:
                put(b, f"**{x['name']}** switched on again.")
    fb = forecast.board(now)
    with bookdb.db() as c:
        for r in c.execute("SELECT * FROM forecasts WHERE shown=1 AND correct IS NOT NULL ORDER BY ends_at"):
            put(
                r["ends_at"],
                f"Forecast for {vault.display(r['symbol'])} ({'1 day' if r['horizon'] == '1d' else '1 week'}): said"
                f" {r['call']}, it went {r['outcome']}. {'Right' if r['correct'] else 'Wrong'}.",
            )
    order = sorted(days)
    for i, x in enumerate(order):
        ev = [s for _, s in sorted(days[x], key=lambda y: y[0])]
        right = sum(s.endswith(" Right.") for s in ev)
        fc = [s for s in ev if s.startswith("Forecast for")]
        ev = [s for s in ev if not s.startswith("Forecast for")]
        nav = " · ".join(
            ([link(order[i - 1], "Previous")] if i else [])
            + [link("Home")]
            + ([link(order[i + 1], "Next")] if i + 1 < len(order) else [])
        )
        n += write(
            "Journal",
            x,
            "\n".join(
                [front(type="journal", date=x, tags="[journal]"), f"# {x}", "", TOP, nav, "", "## What happened"]
                + ([f"- {s}" for s in ev] or ["Nothing yet."])
                + (
                    ["", f"## Forecasts scored: {right} of {len(fc)} right", link("Forecasts", "Forecast scoreboard")]
                    + [f"- {s}" for s in fc]
                    if fc
                    else []
                )
            ),
        )
    n += write("", "Forecasts", forecast_note(fb))
    tr = timemachine.result()
    if tr:
        n += write("", "Time machine", training_note(tr)) + sum(
            write("Old events", safe(x["name"]), event_note(x)) for x in tr["events"]
        )
    x = d["explorer"]
    by = {}
    for t in sorted(x["account"]["open"] + x["account"]["closed"], key=lambda t: -t["filled_at"]):
        by.setdefault(month(t["filled_at"]), []).append(t)
    n += write("Explorer", "Explorer", explorer_note(x, list(by))) + sum(
        write("Explorer", "Explorer " + m, explorer_month(m, l)) for m, l in by.items()
    )
    h = [
        front(type="home", tags="[home]"),
        "# SETOCX trade memory",
        "",
        TOP,
        "Open the graph view to see how trades, rules and days connect.",
        "",
        f"{link('Forecasts', 'Forecast scoreboard')} · {link('Explorer')} · "
        + (f"{link('Time machine')} · " if tr else "")
        + f"{link(order[-1], 'Latest day')}",
        "",
        "## Rules",
    ]
    h[-1:] = (
        ["## Ready for real money?"]
        + [f"- {'My choices' if r['who'] == 'you' else 'The bot'}: {r['text']}" for r in d["ready"]]
        + ["", "## Kinds of ideas"]
        + [f"- {x['name']}: **{'off' if x['off'] else 'on'}**. {x['text']}" for x in d["signals"]]
        + ["", "## Rules"]
    )
    for s in ("active", "candidate", "retired"):
        rs = [r for r in rules if r["status"] == s]
        h += [f"**{s.capitalize()}** ({len(rs)})"] + [f"- {link(rule_name(r))}: {r['because']}" for r in rs] + [""]
    h += (
        ["## Latest trades"]
        + (
            [
                f"- {link(names[t['id']])}"
                + (f": {t['ret']:+.2f}%" if t["ret"] is not None and t["status"] != "open" else ": open")
                for t in trades[::-1][:30]
            ]
            or ["No trades yet. The first note appears when a trade starts."]
        )
        + ["", "## Days"]
        + [f"- {link(x)}" for x in order[::-1][:30]]
    )
    n += write("", "Home", "\n".join(h))
    _state["notes"] = len(trades) + len(rules) + len(order) + 2
    return n


def month(ts):
    return datetime.fromtimestamp(ts, UK).strftime("%Y-%m")


def explorer_note(b, months):
    rr = lambda x: "n/a" if x is None else f"{x:+.2f}R"
    L = [
        front(type="explorer", tags="[explorer]"),
        "# Explorer",
        "",
        TOP,
        (
            "Free practice with its own £10,000 of virtual money. It trades far more often than the bot, with small"
            " amounts, also when a check fails. It never counts for the bot's record or the real-money check."
        ),
        "",
        f"- Value £{b['equity']:,.2f} ({gbp(b['profit'])})",
        f"- {b['open']} trades running, {b['closed']} finished"
        + (f", {b['winRate'] * 100:.0f}% won" if b["winRate"] is not None else ""),
        "",
        "## Which checks really help?",
        "",
        "| Check | Passed | Failed | So far |",
        "|---|---|---|---|",
    ]
    L += [
        f"| {x['name']} | {rr(x['with']['avgR'])} ({x['with']['trades']}) | {rr(x['without']['avgR'])}"
        f" ({x['without']['trades']}) | {x['text']} |"
        for x in b["checks"]
    ]
    return "\n".join(
        L
        + [
            "",
            (
                "Average result per finished trade, with the number of trades. R = profit or loss compared with the"
                " amount at risk."
            ),
            "",
            "## Trades and lessons",
        ]
        + ([f"- {link('Explorer ' + m)}" for m in months] or ["No trades yet."])
        + ["", link("Home")]
    )


def explorer_month(m, l):
    L = [front(type="explorer-trades", month=m, tags="[explorer]"), f"# Explorer {m}", "", TOP, link("Explorer"), ""]
    for t in l:
        no = [n.lower() for k, n, _ in explorer.CHECKS if t["checks"].get(k) is False]
        L.append(
            f"- **{'Buy' if t['direction'] == 'long' else 'Sell'} {vault.display(t['symbol'])}**,"
            f" {when(t['filled_at'])}"
            + (f". Failed: {', '.join(no)}" if no else ". Passed every check")
            + ". "
            + (paperbook.lesson(t) or "Still open.")
        )
    return "\n".join(L)


def event_note(x):
    p = lambda v: "no prices stored" if v is None else f"{v:+.1f}%"
    return "\n".join(
        [
            front(type="old-event", start=x["from"], end=x["to"], result_pct=x["profitPct"], tags="[old-event]"),
            f"# {x['name']}",
            "",
            TOP,
            x["text"],
            "",
            "## What the bot did",
            timemachine.event_text(x),
            f"- Won {x['winRate'] * 100:.0f}% of its trades" if x["winRate"] is not None else "- No trades",
            f"- Biggest drop {x['drawdownPct']:.1f}%",
            (
                f"- Best kind: {x['bestKind']['name']}, {gbp(x['bestKind']['pnl'])}"
                if x["bestKind"]
                else "- No kind of idea made money"
            ),
            (
                f"- Worst kind: {x['worstKind']['name']}, {gbp(x['worstKind']['pnl'])}"
                if x["worstKind"]
                else "- No kind of idea lost money"
            ),
            "",
            "## Just holding",
            f"- SPY: {p(x['spy'])}",
            f"- Bitcoin: {p(x['btc'])}",
            "",
            "Virtual trades on old prices, without news. They never count for the paper account. "
            + link("Time machine"),
        ]
    )


def training_note(r):
    L = r["lessons"]
    c = [x for x in L["cells"] if x["side"]]
    S = {"confirmed": "held up, used", "failed": "did not hold up, not used", "withdrawn": "withdrawn, not used"}
    return "\n".join(
        [
            front(type="time-machine", trades=r["trades"], lessons=L["confirmed"], tags="[time-machine]"),
            "# Time machine",
            "",
            TOP,
            timemachine.headline(r),
            "",
            "## Old events",
            "| Event | Trades | Bot | SPY | Bitcoin |",
            "|---|---|---|---|---|",
        ]
        + [
            f"| {link(safe(x['name']))} | {x['trades']} | {x['profitPct']:+.1f}% |"
            f" {'n/a' if x['spy'] is None else format(x['spy'], '+.1f') + '%'} |"
            f" {'n/a' if x['btc'] is None else format(x['btc'], '+.1f') + '%'} |"
            for x in r["events"]
        ]
        + [
            "",
            "## Lessons by market situation",
            (
                f"Trained on ideas before July 2024 ({L['train']['n']:,} trades), then tested once on later ideas"
                f" ({L['test']['n']:,} trades)."
            ),
        ]
        + (
            [
                f"- **{x['name']} in a {timemachine.SITUATIONS[x['situation']].lower()}**:"
                f" {'careful' if x['side'] == 'avoid' else 'better than usual'}, {x['train']['avgR']:+.2f}R in"
                " training, "
                + (f"{x['test']['avgR']:+.2f}R in the test" if x["test"]["avgR"] is not None else "no test trades")
                + f". {S[x['state']].capitalize()}."
                for x in c
            ]
            or ["- None yet."]
        )
        + ["", "R = profit or loss compared with the amount at risk. " + link("Home")]
    )


def forecast_note(b):
    pc = lambda x: "n/a" if x is None else f"{x * 100:.0f}%"
    L = [
        front(type="forecasts", tags="[forecast]"),
        "# Forecast scoreboard",
        "",
        TOP,
        (
            'How often SETOCX\'s forecasts were right. 50% is a coin. If always saying "up" does as well, the model'
            " adds nothing."
        ),
        "",
    ]
    if not b["groups"]:
        return "\n".join(L + ["The model has not been trained yet. " + link("Home")])
    L += [
        '| What | Model | Right on unseen past days | Always "up" | Right since it went live |',
        "|---|---|---|---|---|",
    ]
    for g in b["groups"]:
        L.append(
            f"| {'Stocks' if g['assetClass'] == 'stock' else 'Crypto'}, {'1 day' if g['horizon'] == '1d' else '1 week'}"
            f" | {g['model']} | {pc(g['test']['hitRate'])} of {g['test']['calls']:,} | {pc(g['test']['alwaysUp'])} |"
            f" {pc(g['live']['hitRate'])} of"
            f" {g['live']['calls']}{'' if g['live']['enough'] else ' (too few to judge)'} |"
        )
    return "\n".join(L + ["", link("Home")])


def status():
    return {"path": str(paths.memory_dir()), "error": _state["error"], "at": _state["at"], "notes": _state["notes"]}
