"""Ask SETOCX commands: turns a spoken or typed sentence into ONE action from a fixed list, with plain code (no AI picks
an action).

- 'go' and 'theme' happen at once. Reading (prices, alerts, Vault, simulator, news) answers from SETOCX's own data.
- 'confirm' never changes anything here: it only describes the change. The page shows it, waits for Yes, and then uses
the Vault's own routes.
- The list has no trading, simulator, key, engine-rule or paper-test action, so none can be asked for.
This module only reads, except that a forecast the user asks for is saved in paper.db so it can be scored later
(docs/FORECAST.md).
"""

import re, time
from tradebot import config, ingest
from . import forecast, metals, odds, vault

ROUTES = {
    "today": ("today", "today's ideas", "recommendations", "recommended"),
    "time": ("time machine", "the time machine", "old dates", "past training", "replay", "practice on old dates"),
    "paper": (
        "my trades",
        "trades",
        "paper account",
        "paper trades",
        "paper trading",
        "scoreboard",
        "forecast scoreboard",
        "weekly summary",
        "lessons",
    ),
    "overview": ("overview", "home", "dashboard", "main screen", "start"),
    "markets": ("markets", "market", "charts"),
    "vault": ("vault", "saved assets"),
    "intelligence": ("intelligence", "news"),
    "research": ("research", "ideas", "hypotheses"),
    "analytics": ("analytics", "statistics", "stats", "performance"),
    "simulator": ("simulator", "simulation"),
    "settings": ("settings", "preferences", "options"),
}
COMMON = {
    "google": ("GOOGL", "stock", "Alphabet (Google)"),
    "facebook": ("META", "stock", "Meta Platforms"),
    "netflix": ("NFLX", "stock", "Netflix"),
    "disney": ("DIS", "stock", "Disney"),
    "s&p 500": ("SPY", "stock", "S&P 500 ETF"),
    "s&p": ("SPY", "stock", "S&P 500 ETF"),
    "nasdaq": ("QQQ", "stock", "Nasdaq-100 ETF"),
    "dogecoin": ("DOGE-USD", "crypto", "Dogecoin"),
    "doge": ("DOGE-USD", "crypto", "Dogecoin"),
    "ripple": ("XRP-USD", "crypto", "XRP"),
    "xrp": ("XRP-USD", "crypto", "XRP"),
    "cardano": ("ADA-USD", "crypto", "Cardano"),
    "litecoin": ("LTC-USD", "crypto", "Litecoin"),
    "chainlink": ("LINK-USD", "crypto", "Chainlink"),
    "avalanche": ("AVAX-USD", "crypto", "Avalanche"),
    "polkadot": ("DOT-USD", "crypto", "Polkadot"),
}
HELP = (
    'You can say: "open Vault", "show me Tesla", "dark mode", "what\'s Bitcoin at?", "will Bitcoin go up tomorrow?",'
    ' "which stock will go up?", "how is my paper account?", "read my alerts", "what\'s in my Vault?", "any news on'
    ' Nvidia?", "add Netflix to my Vault", "tell me when Bitcoin goes above 70,000", "remove Tesla from my Vault" or'
    ' "note on Apple: check earnings". I ask yes or no before I change anything. I never trade.'
)
NO_TRADE = "SETOCX never trades. I can show you the price or set an alert."

# ---------- names ----------
_FILL = re.compile(
    r"^(the|my|a|an|some)\s+|\s+(stocks?|shares?|coins?|crypto|etf|fund|metal|please|chart|price|page|screen)$", re.I
)


def _clean(t):
    t = re.sub(r"[?!,;]+|\.+$", "", str(t)).strip().strip("\"'").strip()
    prev = None
    while t != prev:
        prev, t = t, _FILL.sub("", t).strip()
    return t


def saved():
    with vault.db() as c:
        return {r["symbol"]: r["name"] or "" for r in c.execute("SELECT symbol,name FROM assets")}


def _local(t, mine):
    k = t.lower()
    m = metals.by_word(k)
    if m:
        return m, "stock", metals.METALS[m][0]
    for s in config.STOCKS + config.CRYPTO:
        n = config.NAMES.get(s, s)
        if (
            k in (s.lower(), vault.display(s).lower(), n.lower())
            or len(n.split()[0]) > 3
            and k == n.lower().split()[0]
            or k in config.CRYPTO_KEYWORDS.get(s, [])
        ):
            return s, config.asset_class(s), n
    for s, n in mine.items():
        if (
            k in (s.lower(), vault.display(s).lower(), n.lower())
            or len(k) > 3
            and re.match(re.escape(k) + r"\b", n, re.I)
        ):
            return s, config.asset_class(s), n or s
    if k in COMMON:
        return COMMON[k]
    m = next((s for s in metals.METALS if k == s.lower()), None)
    return (m, "stock", metals.METALS[m][0]) if m else None


def search(t):
    """Finds a US stock, fund or coin by name (Yahoo's free search, the same provider as the prices). Only the name is
    sent."""
    try:
        q = (
            ingest._get(
                "https://query1.finance.yahoo.com/v1/finance/search", params={"q": t, "quotesCount": 6, "newsCount": 0}
            )
            .json()
            .get("quotes")
            or []
        )
    except Exception:
        return None
    for x in q:
        s, n = str(x.get("symbol") or ""), str(x.get("longname") or x.get("shortname") or "")[:60]
        if (
            x.get("quoteType") in ("EQUITY", "ETF")
            and x.get("exchange") in ("NMS", "NYQ", "NGM", "NCM", "PCX", "ASE", "BTS")
            and re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", s)
        ):
            return s.replace("-", "."), "stock", n or s
        if x.get("quoteType") == "CRYPTOCURRENCY" and re.fullmatch(r"[A-Z0-9]{1,12}-USD", s):
            return s, "crypto", re.sub(r"\s+USD$", "", n) or s[:-4]
    return None


def resolve(text, mine, look=True):
    t = _clean(text)
    if not t or len(t) > 40:
        return None
    return _local(t, mine) or (search(t) if look else None)


def _label(sym, name):
    return f"{name} ({vault.display(sym)})" if name and name != vault.display(sym) else vault.display(sym)


# ---------- numbers ----------
_NUM = r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|m|million)?\b\s*(?:dollars|usd|bucks)?"


def _value(m, g=1):
    return float(m.group(g).replace(",", "")) * {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6}.get(
        (m.group(g + 1) or "").lower(), 1
    )


def money(x):
    if x is None:
        return "n/a"
    return f"${x:,.2f}" if x >= 1 else f"${x:.4g}"


# ---------- prices ----------
def quote(sym):
    now = int(time.time())
    with vault.db() as v, vault.engine() as e:
        return vault.quote(v, e, sym, now, vault._clock(now), vault._sources(e))


def _uk(ts):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    d = datetime.fromtimestamp(ts, ZoneInfo("Europe/London"))
    today = datetime.now(ZoneInfo("Europe/London")).date()
    return d.strftime("%H:%M") + (
        " UK time" if d.date() == today else d.strftime(" UK time on %a ") + str(d.day) + d.strftime(" %b")
    )


def _change(sym, q):
    if q["changePct"] is None:
        return ""
    x = abs(q["changePct"])
    w = "over 24 hours" if sym.endswith("-USD") else "today" if q["state"] == "ok" else "on the last trading day"
    return f"{'up' if q['changePct'] > 0 else 'down'} {x:.2f}% {w}" if x >= 0.005 else f"flat {w}"


def price_answer(sym, name):
    """Number first. The time and the source go in the small print under the answer, unless the price is old: then the
    answer says so."""
    q = quote(sym)
    m = metals.METALS.get(sym)
    out, note = [], []
    if m and m[2]:
        with vault.db() as v:
            v.execute(metals.DDL)
            s = metals.spot(v, m[2], int(time.time()))
        if s:
            out.append(
                f"{money(s['price'])} per {m[3]} for {name.lower()}" + (", but that price is old." if s["old"] else ".")
            )
            note.append(f"Metal price: gold-api.com, {_uk(s['updatedAt'])}.")
    if q["price"] is None:
        out.append(f"I have no price for {_label(sym, name)} yet.")
    else:
        ch = _change(sym, q)
        who = f"The {sym} {'share' if sym == 'RIO' else 'fund'}" if m else name
        out.append(
            (
                f"{who} is {money(q['price'])}"
                if out
                else f"{money(q['price'])} for {who[0].lower() + who[1:] if m else who}"
            )
            + (f", {ch}" if ch else "")
            + "."
            + (" This price is old." if q["state"] == "stale" else "")
        )
        note.append(f"Price from {_uk(q['asOf'])}." + (f" {q['reason']}." if q["reason"] else ""))
    return {"answer": " ".join(out), "action": None, "note": " ".join(note), "symbol": sym}


# ---------- "will it go up or down?" ----------
_WORDS = re.compile(r"[a-z0-9&.\-]+")
_WAY = re.compile(
    r"\b(go(es|ing)? (back )?(up|down|higher|lower)|up or down|down or up|higher or lower|(keep|continue|start|stop)s?"
    r" (going|rising|falling|climbing|dropping)|ris(e|ing)|fall(ing)?|climb(ing)?|drop(ping)?|crash(ing)?|(sky)?rocket|pump|dump|moon|bullish|bearish|forecast|prediction|predict|(where|what)"
    r" .*\b(going|heading|headed|do (tomorrow|next)))\b"
)
_AHEAD = re.compile(
    r"\b(will|won't|gonna|going|is|are|could|can|might|does|do you think|chances?|odds|probability|likely|likelihood|up"
    r" or down|higher or lower|predict|prediction|forecast|heading|headed)\b"
)
_PAST = re.compile(
    r"^(why|did|when|if|how (much|many|often|come)|should|shall|has|have|was|were|tell me"
    r" when|alert|notify|set|add|note|remove|delete|explain)\b|\b(buy|sell|short it|alerts?|vault|simulator|paper"
    r" test|ideas?|opus|council|news|headlines?|yesterday)\b"
)
_SKIP = set(
    "will would could can might may does do is are it its it's be the a an of for in on at to and or up down go goes"
    " going gonna rise rising fall falling climb climbing drop dropping crash crashing pump dump moon rocket skyrocket"
    " price prices stock stocks share shares coin crypto chart you think i me my what what's whats where where's which"
    " way that this these chance chances odds probability likely likelihood tomorrow today tonight now next day week"
    " month year hour hours days soon later higher lower bullish bearish heading headed predict prediction forecast"
    " show give tell please likely keep keeps continue start stop back about there any".split()
)


def _pick(text, mine):
    """The first known asset named in a sentence (longest name first)."""
    w = [x.strip(".-") for x in _WORDS.findall(text.lower().replace("'s", ""))]
    for size in (3, 2, 1):
        for i in range(len(w) - size + 1):
            g = w[i : i + size]
            if any(x in _SKIP for x in g):
                continue
            r = _local(" ".join(g), mine)
            if r:
                return r, []
    return None, [x for x in w if x and x not in _SKIP]


def odds_answer(text, mine, asset):
    r, rest = _pick(text, mine)
    if not r:
        if rest == ["market"]:
            r = _local("spy", mine)
        elif rest:
            return None  # something SETOCX does not follow, or a different question
        elif asset:
            r = _local(asset.lower(), mine)
        if not r:
            return say('Which one? Say for example "will Bitcoin go up or down?"')
    sym, _, name = r
    now = int(time.time())
    who = f"the {name} fund" if sym in metals.METALS and sym != "RIO" else _label(sym, name) if sym == "RIO" else name
    h = "1w" if re.search(r"\b(week|weeks|7 days|five days|5 days)\b", text) else "1d"
    f = forecast.ask(sym, h, now)
    if "call" in f:
        return forecast_answer(sym, who, f, text)
    if forecast.models(now):
        return {**say(f"I can't forecast {who} right now. {f['why']}"), "symbol": sym}
    o = odds.measure(sym, now)  # no trained model on this PC (it needs the long price history): the plain past count
    if "up" not in o:
        return {
            **say(
                f"I can't give fair odds for {who} yet. I have {o['days']} days of history and need {odds.MIN_DAYS}."
            ),
            "symbol": sym,
        }
    ch = _change(sym, quote(sym))
    near = abs(o["up"] - 50) <= 5
    t = f"{o['up']}% up, {o['down']}% down for the next {'day' if sym.endswith('-USD') else 'trading day'}. " + (
        "That is close to a coin flip, so I can't tell you which way it goes."
        if near
        else "That is only its past record, so it can easily go the other way."
    )
    if ch:
        t += f" {who[0].upper() + who[1:]} is {ch}."
    if re.search(r"\b(week|month|year|hours?|minutes?)\b", text):
        t += " I only measure one day ahead."
    return {
        "answer": t,
        "action": None,
        "symbol": sym,
        "odds": {**o, "name": name, "ticker": vault.display(sym)},
        "note": (
            f"Counted over {o['days']:,} days since {o['since']}. Margin: {o['low']}% to {o['high']}% up. SETOCX has no"
            " reliable edge. Not a forecast, not financial advice."
        ),
    }


HZ = {"1d": "1 day", "1w": "1 week"}


def _until(ts):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    d = datetime.fromtimestamp(ts, ZoneInfo("Europe/London"))
    return d.strftime("%a ") + str(d.day) + d.strftime(" %b, %H:%M UK time")


def record(f):
    """How good this forecast has been, in one sentence. The same numbers as docs/FORECAST.md."""
    r, u = f["hitRate"], f["alwaysUp"]
    if r is None:
        return "This model has made no clear calls on past days, so it has no track record."
    return f"This model was right {r}% of the time on past days it had not seen. " + (
        'That beats always saying "up".' if f["edge"] else f'Always saying "up" scored {u}%, so it has no proven edge.'
    )


def forecast_answer(sym, who, f, text):
    t = (
        (
            f"Unclear for {who}: {f['up']}% up, {f['down']}% down"
            if f["call"] == "unclear"
            else f"{f['call'].capitalize()}, {f['pct']}% for {who}"
        )
        + f" over the next {HZ[f['horizon']][2:]}. "
        + record(f)
    )
    if re.search(r"\b(month|year|hours?|minutes?)\b", text):
        t += " I forecast 1 day or 1 week ahead."
    n = (
        f"From {money(f['price'])} until {_until(f['endsAt'])}. Tested on {f['calls']:,} calls since {f['from']}"
        + ("" if f["inTest"] else ", on other assets of this type")
        + "."
    )
    if f["second"]:
        n += (
            f" Second model: {f['second']['call']}"
            + (f", {f['second']['pct']}%" if f["second"]["call"] != "unclear" else "")
            + "."
        )
    return {
        "answer": t,
        "action": None,
        "symbol": sym,
        "note": n + " Saved, and scored when the time is up. Not financial advice.",
        "odds": {
            "up": f["up"],
            "down": f["down"],
            "name": who,
            "ticker": vault.display(sym),
            "label": f"Forecast for {vault.display(sym)}, {HZ[f['horizon']]} ahead",
        },
    }


_RANK = re.compile(
    r"\b(which|what|pick|choose|name|find|best|top|any|strongest|everything|all)\b.*\b(stocks?|shares?|coins?|crypto(s|currenc(y|ies))?|assets?|ones?|things?|will|going|forecasts?)\b|^(give"
    r" me |show me |your |the |my |today'?s |make |do )*(forecasts?|predictions?)( for)?( today| tomorrow| this week|"
    r" next week)?$|^(do you )?(forecast|predict)( (things|stocks?|prices?|anything|something|the market))?( for me)?$"
)


def rank_answer(text, mine):
    """ "Which stock will go up tomorrow?": every followed asset's forecast, the highest chance first. None when the
    sentence names an asset or is about something else."""
    if not _RANK.search(text) or _pick(text, mine)[0]:
        return None
    now = int(time.time())
    h = "1w" if re.search(r"\bweek\b", text) else "1d"
    down = bool(re.search(r"\b(down|fall|falling|drop|crash|lower|lose)\b", text)) and not re.search(r"\bup\b", text)
    kind = (
        "crypto"
        if re.search(r"\b(coins?|crypto\w*)\b", text)
        else "stock" if re.search(r"\b(stocks?|shares?)\b", text) else None
    )
    out = []
    leads = {}
    m = forecast.models(now)
    if not m or not m["models"]:
        return say(
            "I can't forecast yet. The model needs the long price history and trains in the background after SETOCX"
            " starts."
        )
    for s in config.base():  # only assets the forecasts were tested on
        if kind in (None, config.asset_class(s)):
            f = forecast.make(s, h, now, m, leads=leads)
            if "why" not in f:
                out.append((s, forecast.view(s, h, f)))
    if not out:
        return say("I have no fresh prices right now, so I can't forecast.")
    out.sort(key=lambda x: x[1]["pUp"] if down else -x[1]["pUp"])
    one = lambda s, f: f"{config.NAMES.get(s, s)} {f['down'] if down else f['up']}%"
    s, f = out[0]
    t = (
        f"{config.NAMES.get(s, s)} has the highest chance of going {'down' if down else 'up'} over the next"
        f" {HZ[h][2:]}: {f['down'] if down else f['up']}%."
    )
    if len(out) > 1:
        t += " Then " + ", ".join(one(*x) for x in out[1:4]) + "."
    if f["call"] == "unclear":
        t += " That is too close to call."
    return {
        "answer": t + " " + record(f),
        "action": None,
        "symbol": s,
        "note": (
            f"Chance of going {'down' if down else 'up'}. Tested on {f['calls']:,} calls since {f['from']}. Differences"
            " of 1% or 2% mean very little. Not financial advice."
        ),
        "odds": {
            "up": f["up"],
            "down": f["down"],
            "name": config.NAMES.get(s, s),
            "ticker": vault.display(s),
            "label": f"Forecast for {vault.display(s)}, {HZ[h]} ahead",
        },
    }


# ---------- answers ----------
def say(text):
    return {"answer": text, "action": None}


def go(route, text, symbol=None):
    return {
        "answer": text,
        "action": {"type": "go", "route": route, **({"symbol": symbol} if symbol else {})},
        **({"symbol": symbol} if symbol else {}),
    }


def confirm(text, ops, done):
    return {"answer": text + " Yes or no?", "action": {"type": "confirm", "ops": ops, "done": done}}


def _alerts(mine, sym=None):
    with vault.db() as c:
        return [
            dict(r) for r in c.execute("SELECT * FROM alerts ORDER BY created_at DESC") if sym in (None, r["symbol"])
        ]


def _alert_text(a, mine):
    return f"{_label(a['symbol'], mine.get(a['symbol'], ''))} {a['op']} {money(a['price'])}"


def read_alerts():
    mine = saved()
    al = _alerts(mine)
    on = [a for a in al if a["enabled"]]
    hit = [a for a in al if a["triggered_at"] and not a["enabled"]]
    t = f"{len(on)} alert{'s' if len(on) != 1 else ''} on" + (
        ": " + "; ".join(_alert_text(a, mine) for a in on[:8]) + "." if on else "."
    )
    if hit:
        t += (
            " Already reached: "
            + "; ".join(
                f"{_alert_text(a, mine)} (at {money(a['triggered_price'])}, {_uk(a['triggered_at'])})" for a in hit[:5]
            )
            + "."
        )
    return say(t)


def read_vault():
    o = vault.overview()
    a = o["assets"]
    if not a:
        return say('Your Vault is empty. Say "add Tesla to my Vault" to start.')
    ln = [
        f"{_label(x['symbol'], x['name'])} {money(x['price'])}"
        + (f" ({x['changePct']:+.2f}%)" if x["changePct"] is not None else "")
        + (" [old price]" if x["state"] == "stale" else "")
        for x in a[:12]
    ]
    return say(
        f"{len(a)} asset{'s' if len(a) != 1 else ''}:\n"
        + "\n".join(ln)
        + (f"\nand {len(a) - 12} more." if len(a) > 12 else "")
    )


def read_sim():
    from tradebot import api

    p = [x for x in api.sim_positions() if "closedAt" not in x]
    a = api.sim_account()
    t = f"{money(a['equity'])} of virtual money, {len(p)} open position{'s' if len(p) != 1 else ''}"
    return say(
        t
        + (
            ": "
            + "; ".join(
                f"{x['side']} {x['qty']:g} {vault.display(x['symbol'])}, {'up' if x['pnl'] >= 0 else 'down'}"
                f" ${abs(x['pnl']):,.2f}"
                for x in p[:8]
            )
            if p
            else ""
        )
        + "."
    )


def read_ready():
    from . import paperbook

    y, b = paperbook.overview()["ready"]
    return say(
        f"{y['text']} The bot: {b['text'][0].lower() + b['text'][1:]} I can't tell you what to do with real money. Not"
        " financial advice."
    )


def read_signals():
    from . import paperbook

    l = paperbook.overview()["signals"]
    off = [x["name"].lower() for x in l if x["off"]]
    w = min(l, key=lambda x: x["past"]["avgR"])
    return say(
        (f"Switched off because they keep losing: {', '.join(off)}." if off else "No kind of idea is switched off yet.")
        + " "
        + " ".join(
            f"{x['name']}: "
            + (
                f"off after {x['offAfter']} trades, {x['trades']} tracked since"
                if x["off"]
                else f"{x['trades']} finished"
            )
            + (f", {x['avgR']:+.2f}R on average." if x["trades"] else ".")
            for x in l
        )
        + f" On past prices since {w['past']['from']}, the weakest kind was {w['name'].lower()},"
        f" {w['past']['avgR']:+.2f}R per trade."
    )


def read_todo():
    from . import today

    o = today.overview()
    l = o["todo"]
    if o["autopilot"]:
        return say(
            "Nothing. Autopilot trades with virtual money, learns and writes the notes by itself. "
            + ". ".join(o["autopilot"]["report"])
            + ". I can't tell you what to buy or sell."
        )
    a = [x["text"] for x in l if not x["done"]] or ["You are done for today"]
    return say(". ".join(a) + ". I can't tell you what to buy or sell.")


def read_training(event=None):
    from . import timemachine as tm

    r = tm.result()
    if not r:
        return say("SETOCX is still making its virtual trades on old dates. Ask again in a few minutes.")
    if event:
        return say(
            tm.event_text(next(e for e in r["events"] if e["key"] == event))
            + " Price rules only, without news. The past does not promise the future."
        )
    l = [tm.lesson_text(c) for c in r["lessons"]["cells"] if c["state"] == "confirmed"]
    won = sum(e["profit"] > 0 for e in r["events"])
    return say(f"{tm.headline(r)} It made money in {won} of {len(r['events'])} old events. " + " ".join(l))


def read_paper():
    from . import paperbook

    o = paperbook.overview()
    b = {x["key"]: x for x in o["books"]}
    y, s = b["you"], b["spy"]
    g = lambda x: f"{'up' if x >= 0 else 'down'} £{abs(x):,.2f}"
    return say(
        f"Your paper account has £{y['equity']:,.2f} of virtual money, {g(y['profit'])}. {y['trades']} finished,"
        f" {y['open']} open. The bot is {g(b['bot']['profit'])} and holding SPY is {g(s['profit'])}. This week:"
        f" {o['weeks'][0]['text']}"
    )


def read_news(sym, name):
    from tradebot import api, db

    n = api.news_list(db.connect(), symbol=sym, limit=3)
    if not n:
        return say(
            f"SETOCX has no recent headlines for {_label(sym, name)}."
            + ("" if vault.in_engine(sym) else " It only follows news for the symbols in Markets.")
        )
    return say(f"Latest on {_label(sym, name)}:\n" + "\n".join(f"- {x['headline']} ({x['source']})" for x in n))


# ---------- changes: described here, done by the page after Yes ----------
def add(text, mine):
    r = resolve(text, mine)
    if not r:
        return say(
            f'I could not find "{_clean(text)[:40]}" as a US stock, fund or coin. Try its ticker, for example "add NFLX'
            ' to my Vault".'
        )
    sym, cls, name = r
    if sym in mine:
        return say(f"{_label(sym, name)} is already in your Vault.")
    what = f", a {'share' if sym == 'RIO' else 'fund'} that follows {name.lower()}" if sym in metals.METALS else ""
    return confirm(
        f"Add {_label(sym, name)}{what} to your Vault?",
        [{"op": "add", "symbol": vault.display(sym), "assetClass": cls}],
        f"{_label(sym, name)} is in your Vault.",
    )


def remove(text, mine):
    r = resolve(text, mine, look=False)
    if not r or r[0] not in mine:
        return say(f'"{_clean(text)[:40]}" is not in your Vault.')
    return confirm(
        f"Remove {_label(r[0], r[2])} from your Vault? Its note and alerts are deleted too, and this can't be undone.",
        [{"op": "remove", "symbol": r[0]}],
        f"{_label(r[0], r[2])} is removed.",
    )


def alert(text, op, level, mine):
    r = resolve(text, mine)
    if not r:
        return say(
            f'I could not tell which asset you mean by "{_clean(text)[:40]}". Say it like "tell me when Bitcoin goes'
            ' above 70,000".'
        )
    sym, cls, name = r
    p = quote(sym)["price"]
    if sym in metals.METALS:
        if p is None:
            return say(
                f"I have no price for the {sym} fund yet, so I can't set that alert. Try again in a few minutes."
            )
        if not 0.5 * p <= level <= 2 * p:
            return say(
                f"{name} alerts use the {sym} {'share' if sym == 'RIO' else 'fund'}, which is at {money(p)} a share."
                f" {money(level)} looks like a different kind of price, so I did not set it. Say it again with a {sym}"
                " price."
            )
    if level <= 0:
        return say("The alert price must be above 0.")
    if op is None:
        if p is None:
            return say('Should it be above or below that price? Say "tell me when it goes above" or "below".')
        op = "above" if level > p else "below"
    if p is not None and (p >= level if op == "above" else p <= level):
        return say(f"{_label(sym, name)} is already {op} {money(level)}. It is at {money(p)}.")
    new = sym not in mine
    who = f"the {name} fund ({sym})" if sym in metals.METALS and sym != "RIO" else _label(sym, name)
    t = f"Set an alert for when {who} {'rises to' if op == 'above' else 'falls to'} {money(level)}?" + (
        f" It is at {money(p)} now." if p else ""
    )
    if new:
        t += " It will be added to your Vault first."
    return confirm(
        t,
        ([{"op": "add", "symbol": vault.display(sym), "assetClass": cls}] if new else [])
        + [{"op": "alert", "symbol": sym, "dir": op, "price": level}],
        f"Alert set: {_label(sym, name)} {op} {money(level)}. It works while SETOCX is running.",
    )


def del_alerts(text, mine):
    everything = re.fullmatch(r"(all|every|all of)?\s*(of\s+)?(my|the)?\s*(price\s+)?alerts", text.strip(), re.I)
    if everything:
        al, who = _alerts(mine), "all"
    else:
        r = resolve(re.sub(r"\b(the|my|price|alerts?|for|on|all)\b", " ", text, flags=re.I), mine, look=False)
        if not r:
            return say('Which alert? Say for example "delete my Bitcoin alert".')
        al, who = _alerts(mine, r[0]), _label(r[0], r[2])
    if not al:
        return say("You have no alerts." if who == "all" else f"You have no alerts for {who}.")
    return confirm(
        f"Delete {len(al)} alert{'s' if len(al) != 1 else ''}: "
        + "; ".join(_alert_text(a, mine) for a in al[:6])
        + (f" and {len(al) - 6} more" if len(al) > 6 else "")
        + "?",
        [{"op": "del_alert", "id": a["id"]} for a in al],
        "Deleted.",
    )


def note(text, body, mine):
    r = resolve(text, mine, look=False)
    body = body.strip()
    if not r or r[0] not in mine:
        return say(f'"{_clean(text)[:40]}" is not in your Vault. Add it first, then I can save a note.')
    with vault.db() as c:
        old = c.execute("SELECT note FROM assets WHERE symbol=?", (r[0],)).fetchone()["note"] or ""
    full = (old + "\n" + body).strip()
    if len(full) > vault.NOTE_MAX:
        return say("That note is full. Shorten it in the Vault first.")
    return confirm(
        f'Add this note to {_label(r[0], r[2])}: "{body}"?',
        [{"op": "note", "symbol": r[0], "text": full}],
        "Note saved.",
    )


# ---------- the sentence ----------
_POLITE = re.compile(
    r"^(hey|hi|ok|okay|please|setocx|can you|could you|would you|will you|i want you to|i want to|i'd like to|i would"
    r" like to|let's|just)[\s,]+",
    re.I,
)
_ABOVE, _BELOW = (
    r"(?:above|over|past|higher than|more than|up to|at or above)",
    r"(?:below|under|lower than|less than|down to|beneath|at or below)",
)
_MOVE = r"(?:\s+(?:goes|gets|is|rises|climbs|jumps|hits|reaches|falls|drops|moves|crosses|trades|dips|sinks))?"


def parse(question, asset=None):
    """asset: the one last talked about or open in Markets, for "is it going up?".
    -> {"answer", "action"} for a command or a question answered by code, or None (then the question goes to the AI)."""
    q = re.sub(r"\s+", " ", str(question or "")).strip().replace("’", "'")
    prev = None
    while q != prev:
        prev, q = q, _POLITE.sub("", q, count=1)
    s = re.sub(r"[.!?\s]+$", "", re.sub(r"[,\s]+please[.!?]*$", "", q, flags=re.I))
    low = s.lower()
    if not s:
        return None
    f = lambda p: re.fullmatch(p, s, re.I)
    if f(
        r"help|what can (i|you) (do|say|ask)( here| for me)?|what (commands|things) (can i|do you).*|how do(es)?"
        r" (you|this) work"
    ):
        return say(HELP)
    if f(r"(?:open|show|show me|go to|see|view)\s+my (?:paper )?trades"):
        return go("paper", "Opening My trades.")
    if re.match(
        r"(buy|sell|short|go (long|short)|trade|invest|(place|submit|put in|make|enter) (a |an |the |my )?([a-z]+"
        r" ){0,2}(orders?|trades?|positions?)|(open|close) (a |an |the |my |all |new )+([a-z]+"
        r" ){0,2}(orders?|trades?|positions?))\b",
        low,
    ):
        return say(NO_TRADE)
    if f(r"yes|yeah|yep|no|nope|cancel|never ?mind"):
        return say("Nothing is waiting for a yes or no.")
    if f(
        r"(?:change|switch|set|pick|choose|use)\s+(?:your|the|my|a)?\s*(?:different |other |new |another |assistant'?s?"
        r" )*voice(?: please)?"
    ):
        return go("settings", "Pick a voice in the Ask SETOCX card.")
    m = f(
        r"how (?:did|would|well did) (?:the bot|you|setocx) (?:have )?(?:do|done|perform|performed|trade|traded)"
        r" (?:in|during|through|on|with) (.+)"
    )
    if m:
        from . import timemachine

        ev = timemachine.find_event(m.group(1))
        if ev:
            return read_training(ev)
    if f(
        r"what (?:did|have) (?:the bot|you|setocx) learn(?:ed|t)? (?:from|on|in) (?:the )?(?:past|old"
        r" (?:dates|events)|past (?:dates|events)|history|time machine)"
    ):
        return read_training()
    if f(
        r"(?:let me |i want to |can i )?(?:practi[cs]e|train)(?: trading)? (?:on|with|in) (?:the )?(?:old|past)(?:"
        r" \w+)?"
    ):
        return go("time", "Opening the Time machine.")
    if f(
        r"(?:so |ok |okay )?(?:what (?:should|do|must) i (?:have to |need to )?do(?: now| next| today)?(?: in setocx|"
        r" here)?|what(?:'s| is) (?:my )?next(?: step)?)(?: now)?"
    ):
        return read_todo()
    # look and feel
    if f(
        r"(?:(?:switch|change|turn|set|go|put)\s*(?:it|on|to|the)?\s*(?:to|on|into|theme"
        r" to)?\s*)?(?:the\s+)?(dark|light|night|day)\s*(?:mode|theme)?(?:\s+on)?"
    ) and re.search(r"mode|theme|switch|change|turn", low):
        v = "dark" if re.search(r"dark|night", low) else "light"
        return {"answer": f"{v.capitalize()} mode is on.", "action": {"type": "theme", "value": v}}
    mine = saved()
    # changes (always confirmed)
    m = f(
        r"(?:add|save|put|track|follow)\s+(.+?)(?:\s+(?:to|in|into|on)\s+(?:my\s+|the\s+)?(?:vault|watch"
        r" ?list|list|saved assets))?"
    )
    if m and not re.match(r"(a |an |my )?(note|alert|price alert|collection|folder)\b", m.group(1), re.I):
        return add(m.group(1), mine)
    m = f(
        r"(?:add|save|put|write|make)?\s*(?:a\s+|this\s+)?note\s+(?:to|on|for|about)\s+(.+?)\s*(?::|,|\bsaying\b|\bthat"
        r" says\b|\bthat\b)\s*(.+)"
    )
    if m:
        return note(m.group(1), m.group(2), mine)
    m = f(r"(?:delete|remove|cancel|clear)\s+(.*\balerts?\b.*)")
    if m:
        return del_alerts(m.group(1), mine)
    m = f(
        r"(?:remove|delete|drop|take out|unsave)\s+(.+?)(?:\s+(?:from|out of)\s+(?:my\s+|the\s+)?(?:vault|watch"
        r" ?list|list|saved assets))?"
    )
    if m:
        return remove(m.group(1), mine)
    # "tell me when X goes above N", "alert me if X drops below N", "set an alert for X at N"
    m = re.match(
        r"(?:(?:tell|alert|notify|warn|message|ping|remind|let)\s+me(?:\s+know)?|(?:set|create|make|add)\s+(?:an?\s+|me"
        r" an?\s+)?(?:price\s+)?alert)\s+(?:when|if|for|on|once)?\s*(?:when\s+|if\s+)?(.+)$",
        s,
        re.I,
    )
    if m and re.search(r"\d", m.group(1)):
        body = m.group(1)
        for op, w in (("above", _ABOVE), ("below", _BELOW)):
            x = re.fullmatch(rf"(.+?){_MOVE}\s+(?:(?:to|is|goes|at)\s+)?{w}\s+{_NUM}", body, re.I)
            if x:
                return alert(x.group(1), op, _value(x, 2), mine)
        x = re.fullmatch(
            rf"(.+?)\s+(?:at|hits|reaches|is at|gets to|goes to|rises to|falls to|drops to|for|to)\s+{_NUM}", body, re.I
        )
        if x:
            return alert(
                x.group(1),
                (
                    "above"
                    if re.search(r"\brises to\b", body, re.I)
                    else "below" if re.search(r"\b(falls|drops) to\b", body, re.I) else None
                ),
                _value(x, 2),
                mine,
            )
    if m or re.match(r"(set|create|make|add) (an? )?(price )?alert", low):
        return say('Tell me the asset and the price, for example "tell me when Bitcoin goes above 70,000".')
    # reading
    if not _PAST.search(low) and (_WAY.search(low) or _RANK.search(low) and re.search(r"forecast|predict", low)):
        r = rank_answer(low, mine)
        if r:
            return r
    if _WAY.search(low) and _AHEAD.search(low) and not _PAST.search(low):
        r = odds_answer(low, mine, asset)
        if r:
            return r
    if asset and f(
        r"(?:and\s+)?(?:what's|what is|how much is|where is|where's)\s+(?:it|that|this|the"
        r" price)(?:\s+(?:at|now|trading at|worth|price|right now))*|(?:the\s+)?price(?:\s+now)?"
    ):
        r = _local(asset.lower(), mine)
        if r:
            return price_answer(r[0], r[2])
    if f(
        r"(?:(?:read|show|list|check|tell me|what are|what's|do i have(?:"
        r" any)?|any)\s*(?:me\s+)?)?(?:out\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+|any\s+)?(?:price\s+)?alerts"
    ):
        return read_alerts()
    if f(
        r"(?:what's|what is|read|list|tell me what's|what do i have|show me"
        r" what's)\s+(?:is\s+)?(?:in\s+)?(?:my\s+|the\s+)(?:vault|saved assets)|how is my vault(?: doing)?|what(?:'s|"
        r" is) saved(?: in my vault)?"
    ):
        return read_vault()
    if f(
        r"(?:how is|how's|what's in|read|check|list)\s+(?:my\s+|the\s+)simulator(?:\s+doing)?|(?:what|which|do i have"
        r" any|any)\s+(?:are my\s+|simulator\s+)?open (?:simulator )?positions(?: do i"
        r" have)?|(?:my\s+)?(?:simulator|open) positions"
    ):
        return read_sim()
    if re.search(r"\breal (money|trad(e|es|ing))\b", low) and re.search(
        r"\b(buy|buying|sell|selling|short|shorting|invest|investing)\b", low
    ):
        return say(NO_TRADE)
    if (
        re.search(r"\breal (money|trad(e|es|ing))\b", low)
        and re.search(r"\b(ready|should i|can i|safe|start|when)\b", low)
        or f(r"(?:am i|is (?:it|the bot|setocx)|are we) ready(?: yet| to trade| for trading)?")
    ):
        return read_ready()
    if f(
        r"(?:which|what) (?:signals?|kinds?(?: of ideas?| of trades?)?|ideas?|types?(?: of ideas?)?)(?: are| is| have|"
        r" keep| keeps)?(?: switched off| turned off| losing(?: money)?| off)(?: right now)?"
    ):
        return read_signals()
    if f(
        r"(?:how is|how's|how are|read|check|what's in|show me how)\s+(?:my\s+|the\s+)?(?:paper"
        r" (?:account|trades?|trading|money)|virtual (?:account|trades?|money)|trades)(?:\s+doing)?|(?:am i|is the"
        r" bot)(?: winning| beating (?:the bot|me|spy|the market))"
    ):
        return read_paper()
    m = f(
        r"(?:(?:is there\s+)?any|what's the|what is the|show me|read me|read|latest|give"
        r" me|get)?\s*(?:the\s+)?(?:latest\s+|new\s+|recent\s+)?(?:news|headlines)\s+(?:on|about|for)\s+(.+)"
    )
    if m:
        r = resolve(m.group(1), mine, look=False)
        return read_news(r[0], r[2]) if r else None
    m = (
        f(
            r"(?:what's|what is|whats|how much is|how much does|check|tell me|give me|get|show"
            r" me)?\s*(?:the\s+)?(?:current\s+|latest\s+|live\s+)?price\s+(?:of|for)\s+(.+?)(?:\s+(?:now|right"
            r" now|today|at|cost))?"
        )
        or f(
            r"(?:what's|what is|whats|where's|where is)\s+(.+?)\s+(?:price|at|trading at|trading|worth|going"
            r" for)(?:\s+(?:now|right now|today|at the moment))?"
        )
        or f(r"how much (?:is|does|are)\s+(.+?)(?:\s+(?:now|right now|today|cost|worth))*")
        or f(r"how(?:'s| is)\s+(.+?)\s+doing(?:\s+(?:now|right now|today))?")
        or f(r"(.+?)\s+price(?:\s+(?:now|right now|today))?")
    )
    if m and not re.search(r"\b(stop|target|entry|idea|opus|alert|vault|simulator)\b", m.group(1), re.I):
        r = resolve(m.group(1), mine, look=False)
        if r:
            return price_answer(r[0], r[2])
    # screens
    m = f(
        r"(?:open|go to|go|show me|show|take me to|switch to|bring up|navigate to|jump to|view|see|back"
        r" to)\s+(?:back\s+)?(?:to\s+)?(.+)"
    )
    t = _clean(m.group(1) if m else s)
    t = re.sub(r"\s+(tab|section|window|view)$", "", t, flags=re.I).lower()
    for r, words in ROUTES.items():
        if t in words:
            return go(
                r,
                (
                    "Opening My trades."
                    if r == "paper"
                    else "Opening the Time machine." if r == "time" else f"Opening {r.capitalize()}."
                ),
            )
    if m and t == "metals":
        return go("markets", "Opening Metals.", "GLD")
    if m:
        r = resolve(t, mine, look=False)
        if r and (vault.in_engine(r[0]) or r[0] in mine or r[0] in metals.METALS):
            return go("markets", f"Opening {_label(r[0], r[2])}.", r[0])
        if r:
            return say(f'{_label(r[0], r[2])} is not saved yet. Say "add {r[2]} to my Vault" and I can open it.')
    return None
