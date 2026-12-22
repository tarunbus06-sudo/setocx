"""The Today screen: the few ideas worth a look, in plain English, with a forecast, the AIs' opinion and a paper-trade
card. Reads only; decide() saves the person's choice in paper.db.

Only the bot's own recommendations and its near misses appear here. The challengers' ideas stay hidden, as registered in
docs/CHAMPION_CHALLENGER.md.
"""

import json, re, time, uuid
import pandas as pd
from datetime import datetime
from tradebot import api, config, dq, learn, market, ranker
from . import autostart, bookdb, council, forecast, memory, paperbook, review, timemachine, trust, vault
from .paperbook import UK, BookError

MIN_LEFT_S = 24 * 3600
SKIP_REASONS = (
    "Too risky",
    "I don't trust the reason",
    "Bad timing",
    "I already own it",
    "The news looks bad",
    "Other",
)
WHY_S = 600

PLAIN = (
    (r"SMA10 (above|below) SMA30 .*", lambda m: f"The short-term trend is {'up' if m[1] == 'above' else 'down'}"),
    (
        r"([+-])([\d.]+)% over the last 24 bars",
        lambda m: f"It has {'risen' if m[1] == '+' else 'fallen'} {m[2]}% over the last 24 trading hours",
    ),
    (
        r"(\d+) (positive|negative) headline\(s\) in 48h, .*",
        lambda m: f"Recent news leans {m[2]} ({m[1]} headline{'' if m[1] == '1' else 's'} in 2 days)",
    ),
    (r"Volume ([\d.]+)x the 20-bar average", lambda m: f"Trading is {m[1]} times as busy as usual"),
    (
        r"RSI \d+: (overbought|oversold), chasing risk",
        lambda m: f"The price has {'risen' if m[1] == 'overbought' else 'fallen'} fast, so it may be too late",
    ),
    (r"Low relative volume .*", lambda m: "Few people are trading it right now"),
    (
        r"(\d+) (negative|positive) headline\(s\) in 48h point the other way",
        lambda m: f"{m[1]} recent headline{' points' if m[1] == '1' else 's point'} the other way",
    ),
    (r"SMA trend points the other way", lambda m: "The short-term trend points the other way"),
    (r"Round-trip cost is .*", lambda m: "Trading costs eat a large part of the possible win"),
    (
        r"Earnings release on (\S+) falls inside the idea's horizon",
        lambda m: f"The company reports earnings on {m[1]}, which can move the price a lot",
    ),
    (re.escape(ranker.GATE_TEXT["price"]), lambda m: "The price trend is not clear"),
    (re.escape(ranker.GATE_TEXT["news"]), lambda m: "No recent news agrees with the price move"),
    (re.escape(ranker.GATE_TEXT["cost"]), lambda m: "Trading costs are too high for a move this small"),
    (re.escape(ranker.GATE_TEXT["reach"]), lambda m: "The target is further away than this price usually moves"),
)


def plain(text):
    for p, f in PLAIN:
        m = re.fullmatch(p, text)
        if m:
            return f(m)
    return text


def low(s):
    return s if re.match(r"[A-Z]{2}", s) else s[0].lower() + s[1:]


def reasons(i):
    """(one sentence for it, the main point against it, every point against it)."""
    good = [plain(x["text"]) for x in i["evidenceFor"]][:3]
    bad = [plain(x["text"]) for x in i["evidenceAgainst"] if not x["text"].startswith("Model not yet validated")]
    s = (
        ""
        if not good
        else (
            good[0] if len(good) == 1 else ", ".join([good[0]] + [low(x) for x in good[1:-1]]) + " and " + low(good[-1])
        )
    )
    return (s + "." if s else "The rules found no strong reason for it."), (bad[0] + "." if bad else None), bad


def features(e, i):
    """The idea's stored inputs (the feed does not carry them)."""
    if i["id"].startswith("w-"):
        r = e.execute("SELECT payload FROM watchlist WHERE symbol=?", (i["ticker"],)).fetchone()
        p = json.loads(r["payload"]) if r else {}
        return (p.get("features") or {}) if p.get("direction") == i["direction"] else {}
    r = e.execute("SELECT features FROM ideas WHERE id=?", (i["id"],)).fetchone()
    return json.loads(r["features"]) if r and r["features"] else {}


def opinions(e, i):
    """What the AIs said. Nothing is invented: no answer means 'not asked yet'."""
    d = council.decision(e, i["id"])
    o = i.get("opus") or {}
    near = i["id"].startswith("w-")
    out = {
        "opus": "Not asked: it missed one check" if near else o.get("label") or "No Opus review",
        "opusStatus": "none" if near else o.get("status") or "none",
        "opusReason": o.get("reason"),
        "council": "Not asked yet",
        "agree": None,
    }
    if near:
        out["council"] = "Not asked: it missed one check"
    if d:
        g, n = d["gemini_final"], d["nvidia_final"]
        out["agree"] = g == n == "confirm"
        out["council"] = (
            "Both council AIs agree with this idea"
            if out["agree"]
            else "Both council AIs are against it" if "confirm" not in (g, n) else "The two council AIs disagree"
        )
    return out


def trade_card(i, px, acct):
    """Levels around the price now, and the virtual money at risk."""
    cls = i["assetClass"]
    s = 1 if i["direction"] == "long" else -1
    sd, td = abs(i["entry"] - i["stop"]), abs(i["target"] - i["entry"])
    share = paperbook.risk_share(px, px - s * sd, cls)
    st = paperbook.stake(acct["equity"], acct["cash"], share)
    return {
        "entry": px,
        "stop": px - s * sd,
        "target": px + s * td,
        "stake": st,
        "risk": round(st * share, 2),
        "win": round(st * (td / px - paperbook.costs(cls)), 2),
        "enough": st >= paperbook.MIN_STAKE,
    }


# ---------- why is the list empty? ----------
_why = {"key": None, "data": None}


def why(e, now):
    """For every followed asset: why it has no idea right now. The engine's own scoring, read-only."""
    key = (config.DB_PATH, now // WHY_S)
    if _why["key"] == key:
        return _why["data"]
    ch = learn.champion_at(e, now)
    p = ch.get("params") or config.CHAMPION_V13
    need = p["min_score"]
    w = {**ranker.W, "news": p["news_w"]}
    out = []
    ml = ch.get("kind") == "ml"
    setup = config.DEFAULT_SETUP if ml else learn.setup_for(p, ch["version"])
    bar = config.BAR_SECONDS
    us = market.us_status(now)["status"]
    for s in config.STOCKS + config.CRYPTO:
        if s in config.BENCHMARKS:
            continue
        bars = [
            dict(r)
            for r in e.execute(
                "SELECT * FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=? ORDER BY ts DESC LIMIT"
                " ?) ORDER BY ts",
                (s, config.TIMEFRAME, bar, now, ranker.MAX_BARS),
            )
        ]
        if not bars:
            kind, t = "nodata", "no prices received yet"
        elif now - bars[-1]["ts"] > config.STALE_BARS * bar:
            kind, t = (
                ("closed", "the US market is closed")
                if config.asset_class(s) == "stock" and us != "open"
                else ("stale", "no fresh price from the data source")
            )
        elif r := dq.stale_reason(s, bars, now, bar, dq.second_close(e, s, bars[-1]["ts"])):
            kind, t = "stale", "paused, " + r
        elif ml:
            kind, t = "quiet", "nothing passed the model's filter"
        else:
            news = [
                dict(r)
                for r in e.execute(
                    "SELECT n.id, n.sentiment, n.published_at FROM news n, json_each(n.symbols) j WHERE j.value=? AND"
                    " n.published_at<=? AND n.published_at>?",
                    (s, now, now - 48 * 3600),
                )
            ]
            i = ranker.score_symbol(s, bars, news, now, setup, allow_watch=True, w=w)
            miss = i and i["signal"] == "watch" and low(plain(i["evidence_against"][0]["text"]))
            if not i:
                kind, t = "quiet", "the price is not moving clearly in one direction"
            elif i["score"] < need:
                kind, t = "weak", f"the signal is too weak ({i['score']:.0f} out of 100, it needs {need:.0f})" + (
                    f" and {miss}" if miss else ""
                )
            elif miss:
                kind, t = "near", "one check failed, " + miss
            else:
                kind, t = "idea", "it passed the checks"
        out.append({"symbol": s, "display": vault.display(s), "kind": kind, "text": t})
    _why.update(key=key, data=out)
    return out


def us_opens(now):
    return (
        datetime.fromtimestamp(
            int(market._calendar().next_open(pd.Timestamp(now, unit="s", tz="UTC")).timestamp()), UK
        ).strftime("%A at %H:%M")
        + " UK time"
    )


def empty_text(w, now):
    shut, none = ([x for x in w if x["kind"] == k] for k in ("closed", "nodata"))
    parts = []
    if shut:
        parts.append(f"The US market is closed, so stocks can't give ideas until it opens on {us_opens(now)}")
    parts += [f"{x['display']}: {x['text']}" for x in w if x["kind"] not in ("closed", "idea", "nodata")][:6]
    if none:
        parts.append("No prices received yet for " + ", ".join(x["display"] for x in none))
    return ". ".join(parts) + "." if parts else "Every idea that passed the checks is already being tracked."


# ---------- the screen ----------
def past_lessons(e, now):
    """(training result, today's situations). Today must also work while the old dates are still being prepared."""
    try:
        return timemachine.result(), timemachine.situation_now(e, now)
    except Exception:
        return None, {}


OFF_TEXT = "The only ideas right now are of a kind that keeps losing, so it is switched off. You can see them below."


def _state(d, t):
    undo = paperbook.can_undo(d, time.time())
    if d["action"] == "skip":
        return {"id": d["id"], "what": "skip", "reason": d["reason"], "canUndo": undo}
    return {
        "id": d["id"],
        "what": "open" if d["filled_at"] else "waiting",
        "canUndo": undo,
        "pct": round(t["mark"], 2) if t and t["mark"] is not None else None,
    }


def _left(i):
    return int(datetime.fromisoformat(i["expiresAt"].replace("Z", "+00:00")).timestamp())


def _out(i):
    return i.get("dataFault") or (i.get("opus") or {}).get("status") == "rejected"


DAILY_PRACTICE = 5


def todo(cards, acct, waiting, now, d0):
    """The person's next steps, most useful first: [{"text", "go", "done"}]. Only what SETOCX knows; never a view on
    which trade to take."""
    out = []
    n = lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
    new = [x for x in cards if not x["decision"] and x["canTrade"] and x["card"]["enough"]]
    a, b = ([x for x in new if x["group"] == g] for g in ("idea", "near"))
    if a:
        out.append({"text": f"Decide on {n(len(a), 'idea')} below: Paper trade or Skip", "go": None, "done": False})
    elif b:
        out.append(
            {
                "text": f"No full ideas right now. You can practise on {n(len(b), 'close idea')} below",
                "go": None,
                "done": False,
            }
        )
    try:
        ready, k = bool(timemachine.result()), timemachine.practised(d0)
    except Exception:
        ready, k = False, 0
    if ready:
        out.append(
            {
                "text": (
                    f"Practise on {DAILY_PRACTICE} old charts in the Time machine ({min(k, DAILY_PRACTICE)} of"
                    f" {DAILY_PRACTICE} today)"
                ),
                "go": "time",
                "done": k >= DAILY_PRACTICE,
            }
        )
    m = len(acct["open"]) + waiting
    if m:
        out.append(
            {
                "text": (
                    f"Nothing to do for your {n(m, 'paper trade')}: {'it closes' if m == 1 else 'they close'} at the stop,"
                    " the target or the time limit"
                ),
                "go": "paper",
                "done": True,
            }
        )
    if market.us_status(now)["status"] == "open":
        out.append(
            {
                "text": "The US market is open. Keep SETOCX open so it can find and record ideas",
                "go": None,
                "done": True,
            }
        )
    else:
        out.append(
            {
                "text": f"Open SETOCX on {us_opens(now)}, when the US market opens, and leave it running",
                "go": None,
                "done": False,
            }
        )
    return out


def auto_state(i, p):
    """What Autopilot did with this idea."""
    same = lambda t: (t["symbol"], t["direction"]) == (i["symbol"], i["direction"])
    t = next((t for t in p["open"] if same(t)), None)
    if t:
        return {"what": "open", "pct": t["mark"]}
    if any(same(t) for t in p["waiting"]):
        return {"what": "waiting"}
    return {"what": "near" if i["group"] == "near" else "left" if i["id"] in p["leftOut"] else "soon"}


def report(p, tr, now, ex=None):
    """Autopilot's own report: [plain sentences]."""
    n = lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
    d = p["day"]
    out = [
        f"{n(len(p['open']), 'virtual trade')} running"
        + (f", {len(p['waiting'])} starting at the next hourly price" if p["waiting"] else "")
    ]
    out.append(
        f"Last 24 hours: {n(d['opened'], 'trade')} opened, {d['finished']} finished"
        + (f" ({'+' if d['pnl'] >= 0 else '-'}£{abs(d['pnl']):,.2f})" if d["finished"] else "")
        + (f", {d['right']} of {n(d['forecasts'], 'forecast')} right" if d["forecasts"] else "")
    )
    if ex:
        out.append(
            f"Explorer, the free practice account: {n(ex['open'], 'trade')} running, {ex['closed']} finished"
            + (f" ({'+' if ex['profit'] >= 0 else '-'}£{abs(ex['profit']):,.2f} in total)" if ex["closed"] else "")
        )
    if tr and tr.get("trades"):
        out.append(
            f"Old dates: {tr['trades']:,} virtual trades replayed on"
            f" {datetime.fromtimestamp(tr['builtAt'], UK).strftime('%d %b').lstrip('0')}. It repeats this every Sunday"
        )
    out.append(
        "The US market is open"
        if market.us_status(now)["status"] == "open"
        else f"The US market opens on {us_opens(now)}. Coins trade all the time"
    )
    return out


def overview(now=None):
    now = int(now or time.time())
    paperbook.settle(now)
    bookdb.start(now)
    feed = review.apply_to_feed(api.feed())
    d0 = int(datetime.fromtimestamp(now, UK).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    with vault.engine() as e, bookdb.db() as c:
        d = paperbook.collect(e, c, now)
        acct = d["books"]["you"]
        act = memory.active_at(d["rules"], now)
        mine = {t["id"]: t for t in acct["open"]}
        dec = {
            (r["symbol"], r["direction"]): r
            for r in c.execute(
                "SELECT * FROM decisions WHERE status='open' OR (action='skip' AND expires_at>?) ORDER BY created_at",
                (now,),
            ).fetchall()
        }
        cards = []
        tr, sit = past_lessons(e, now)
        for group, l in (("idea", feed["ideas"]), ("near", feed["watchlist"])):
            for i in l:
                px = None if _out(i) else paperbook.last(e, i["ticker"])
                if not px:
                    continue
                good, against, every = reasons(i)
                r = dec.get((i["ticker"], i["direction"]))
                ms = memory.matching(
                    act,
                    memory.tags(
                        {
                            "direction": i["direction"],
                            "asset_class": i["assetClass"],
                            "features": features(e, i),
                            "evidence_for": i["evidenceFor"],
                            "evidence_against": i["evidenceAgainst"],
                            "score": i["confidence"],
                            "t": now,
                        }
                    ),
                )
                grp = (
                    "off"
                    if group == "idea" and trust.is_off(d["signals"], (i["assetClass"], i["direction"]), now)
                    else group
                )
                les = timemachine.lesson_for(tr, sit, i["assetClass"], i["direction"])
                cards.append(
                    {
                        "id": i["id"],
                        "group": grp,
                        "symbol": i["ticker"],
                        "display": vault.display(i["ticker"]),
                        "name": config.NAMES.get(i["ticker"], i["ticker"]),
                        "assetClass": i["assetClass"],
                        "direction": i["direction"],
                        "score": i["confidence"],
                        "horizon": i["horizon"],
                        "why": good,
                        "against": against,
                        "allAgainst": every,
                        "card": trade_card(i, px, acct),
                        "opinions": opinions(e, i),
                        "memory": [{k: x[k] for k in ("id", "title", "side")} for x in ms],
                        "lesson": {"side": les["side"], "text": timemachine.lesson_text(les)} if les else None,
                        "decision": _state(r, mine.get(r["id"])) if r else None,
                        "canTrade": _left(i) - now >= MIN_LEFT_S,
                        "createdAt": i["createdAt"],
                    }
                )
        side = lambda x: (
            1
            if any(m["side"] == "avoid" for m in x["memory"]) or (x["lesson"] or {}).get("side") == "avoid"
            else -1 if x["memory"] else 0
        )  # an active "avoid" rule or past lesson puts the idea last
        ideas, near, off = (sorted([x for x in cards if x["group"] == g], key=side) for g in ("idea", "near", "off"))
        ideas, near, off = (
            l[:5] + [x for x in l[5:] if x["lesson"]] for l in (ideas, near, off)
        )  # a past lesson warns, it never hides an idea
        m = forecast.models(now)
        leads = {}
        fc = {
            s: {h: forecast.view(s, h, forecast.make(s, h, now, m, leads=leads)) for h in forecast.H}
            for s in dict.fromkeys([x["symbol"] for x in ideas + near + off] + config.base())
        }
        w = why(e, now) if not ideas and not off else []
        ov = vault.overview(now)
        mv = sorted(
            [
                a
                for a in ov["assets"]
                if a["changePct"] is not None
                and abs(a["changePct"]) >= 1
                and (a["state"] == "ok" or a["state"] == "closed" and a["asOf"] >= d0)
            ],
            key=lambda a: -abs(a["changePct"]),
        )
        on = bookdb.autopilot(c)
        p = paperbook.pilot(e, d, now)
        bot = d["books"]["bot"]
        for x in cards:
            x["auto"] = auto_state(x, p) if on else None
        ap = (
            {
                "on": on,
                "report": report(p, tr, now, d["explorer"]),
                "open": p["open"],
                "waiting": p["waiting"],
                "autostart": autostart.status(),
                "account": {
                    **{k: bot[k] for k in ("equity", "profit")},
                    "closed": len(bot["closed"]),
                    "goal": trust.LOOKS["bot"][0][0],
                },
            }
            if on
            else None
        )
        return {
            "generatedAt": now,
            "autopilot": ap,
            "todo": None if on else todo(cards, acct, len(d["waiting"]), now, d0),
            "edge": paperbook.edge(e, now),
            "ready": [
                {k: r[k] for k in ("who", "ready", "text")}
                for r in paperbook.readiness(c, d, paperbook.spy(e, d["start"], now), now)
            ],
            "ideas": ideas,
            "near": near,
            "off": off,
            "empty": None if ideas else OFF_TEXT if off else empty_text(w, now),
            "forecasts": fc,
            "names": {s: config.NAMES.get(s, s) for s in fc},
            "vault": {
                "saved": len(ov["assets"]),
                "movers": [
                    {k: a[k] for k in ("symbol", "display", "name", "price", "changePct", "state")} for a in mv[:8]
                ],
                "alerts": [a for a in ov["alerts"] if a["triggeredAt"] and a["triggeredAt"] >= d0],
            },
            "account": {
                **{k: acct[k] for k in ("equity", "cash", "profit", "profitPct", "winRate")},
                "open": len(acct["open"]),
                "waiting": len(d["waiting"]),
                "closed": len(acct["closed"]),
                "goal": paperbook.GOAL,
            },
            "skipReasons": SKIP_REASONS,
        }


def decide(idea_id, action, reason="", now=None):
    """Paper trade or Skip. The idea is saved as it was, and followed by the engine's own simulator either way."""
    now = int(now or time.time())
    bookdb.start(now)
    feed = review.apply_to_feed(api.feed())
    l = feed["ideas"] + feed["watchlist"]
    i = next((x for x in l if x["id"] == idea_id), None)
    k = re.fullmatch(r"w-(.+)-(long|short)-\d+", idea_id)
    if not i and k:
        i = next(
            (x for x in l if x["id"].startswith("w-") and (x["ticker"], x["direction"]) == (k[1], k[2])), None
        )  # a near miss gets a new id every few minutes
    if not i:
        raise BookError("This idea has ended. The list will refresh.", 404)
    if _out(i):
        raise BookError("This idea was rejected, so it can't be used")
    if action == "paper" and _left(i) - now < MIN_LEFT_S:
        raise BookError("This idea ends in less than a day, so it is too late to start it")
    with vault.engine() as e, bookdb.db() as c:
        f, op = features(e, i), opinions(e, i)
        d = paperbook.collect(e, c, now)
        px = paperbook.last(e, i["ticker"])
        if not px:
            raise BookError("There is no price for it right now. Try again in a few minutes.")
        if action == "paper" and not trade_card(i, px, d["books"]["you"])["enough"]:
            raise BookError("There is not enough free virtual cash. Wait for an open trade to finish.")
    snap = {
        "hypothesis": i["hypothesis"],
        "features": f,
        "evidence_for": i["evidenceFor"],
        "evidence_against": i["evidenceAgainst"],
        "score": i["confidence"],
        "direction": i["direction"],
        "asset_class": i["assetClass"],
        "horizon": i["horizon"],
    }
    new = uuid.uuid4().hex[:12]
    with bookdb.db(True) as c:
        if c.execute(
            "SELECT 1 FROM decisions WHERE symbol=? AND direction=? AND (status='open' OR (action='skip' AND"
            " expires_at>?))",
            (i["ticker"], i["direction"], now),
        ).fetchone():
            raise BookError("You already decided on this one", 409)
        c.execute(
            "INSERT INTO"
            " decisions(id,action,kind,idea_id,symbol,asset_class,direction,entry,stop,target,created_at,expires_at,reason,idea,opinions)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new,
                action,
                "near" if i["id"].startswith("w-") else "idea",
                i["id"],
                i["ticker"],
                i["assetClass"],
                i["direction"],
                i["entry"],
                i["stop"],
                i["target"],
                now,
                _left(i),
                reason.strip()[:300],
                json.dumps(snap),
                json.dumps(op),
            ),
        )
    return new
