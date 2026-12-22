"""Rule-based scoring. Requires news AND price to agree; zero ideas is a valid result.
Point-in-time: only COMPLETED bars (ts + bar <= asof) and news published <= asof are used."""

import json, math, time, uuid
from dataclasses import replace
from . import config, db, dq, features

# bars loaded per symbol: the daily ATR(14) is Wilder-smoothed, so live needs ~1 year of history to equal the backtest
# value
MAX_BARS = 10000
W = {"trend": 0.30, "momentum": 0.20, "news": 0.35, "volume": 0.15}
NEWS_HALF_LIFE_H = 2
MIN_NEWS_SENT = 0.05


def news_score(rows, now):
    num = den = 0.0
    for r in rows:
        w = 0.5 ** (max(0, now - r["published_at"]) / 3600 / NEWS_HALF_LIFE_H)
        num += w * r["sentiment"]
        den += w
    return (num / den if den else 0.0), len(rows)


def news_stat(rows, now):
    ns, n = news_score(rows, now)
    recent = sorted(rows, key=lambda r: r["published_at"], reverse=True)[:5]
    return (
        ns,
        n,
        [r["id"] for r in recent],
        (sum(1 for r in rows if r["sentiment"] > 0.05), sum(1 for r in rows if r["sentiment"] < -0.05)),
    )


def price_components(f, w=None):
    w = w or W
    trend = max(-1, min(1, f["sma_ratio"] * 25))
    mom = max(-1, min(1, f["ret_24"] * 10))
    rsi = f["rsi"] if f.get("rsi") is not None and f["rsi"] == f["rsi"] else 50
    if rsi > 75:
        mom -= 0.5
    elif rsi < 25:
        mom += 0.5
    mom = max(-1, min(1, mom))
    return trend, mom, rsi, w["trend"] * trend + w["momentum"] * mom


def spike_idea(symbol, f, direction, z, now, setup=None):
    """Pre-registered news-spike variant (backtest only): same stop/target/cost rules as the main model."""
    setup = setup or config.DEFAULT_SETUP
    if f.get("stale"):  # rule DQ-1 (backtest rows)
        return None
    atr = f.get("stop_atr")
    if f.get("price") is None or atr is None or atr != atr or atr <= 0:
        return None
    cls = config.asset_class(symbol)
    p = f["price"]
    stop_d, tgt_d, _ = config.target_distance(setup, symbol, atr)
    risk_pct = stop_d / p * 100
    if setup.max_cost_r is not None and (2 * config.COST_BPS[cls] / 100) / risk_pct > setup.max_cost_r:
        return None
    return {
        "symbol": symbol,
        "asset_class": cls,
        "direction": "long" if direction > 0 else "short",
        "score": min(100.0, round(z * 25, 1)),
        "entry": p,
        "stop": p - direction * stop_d,
        "target": p + direction * tgt_d,
        "risk_reward": round(tgt_d / stop_d, 3),
        "created_at": int(now),
        "expires_at": int(now + setup.ttl_h[cls] * 3600),
    }


GATE_TEXT = {
    "price": "Price trend is not clear enough to confirm the news",
    "news": "No recent headline agrees with the price direction",
    "cost": "Round-trip cost is too large relative to the stop distance",
    "reach": "Target is further away than the typical move over the horizon",
}


def evaluate(symbol, f, nstat, now, w=None, use_news=True, setup=None, allow_watch=False, earnings=None):
    """Returns a full idea dict, or None. Gates: price (clear trend), news (present and agreeing), cost (<= max_cost_r).
    All pass -> signal buy/sell. Exactly one fails and allow_watch -> signal 'watch'. Otherwise None."""
    w = w or W
    setup = setup or config.DEFAULT_SETUP
    if not f or f.get("stale") or any(f.get(k) is None or f[k] != f[k] for k in ("sma_ratio", "ret_24", "price")):
        return None
    ns, n, ids = nstat[:3]
    npos, nneg = nstat[3] if len(nstat) > 3 else (0, 0)
    cls = config.asset_class(symbol)
    trend, mom, rsi, price_base = price_components(f, w)
    price_ok = abs(price_base) >= 0.02
    if price_ok:
        sgn = 1 if price_base > 0 else -1
    elif use_news and abs(ns) >= MIN_NEWS_SENT and n > 0:
        sgn = 1 if ns > 0 else -1
    else:
        return None
    news_ok = (not use_news) or (n > 0 and ns * sgn >= MIN_NEWS_SENT)
    atr = f.get("stop_atr")
    if atr is None or atr != atr or atr <= 0:  # need a valid stop ATR (daily ATR needs ~15 days of history)
        return None
    p = f["price"]
    cost_pct = 2 * config.COST_BPS[cls] / 100
    stop_d, tgt_d, reachable = config.target_distance(setup, symbol, atr)
    risk_pct = stop_d / p * 100
    cost_r = cost_pct / risk_pct
    rr = round(tgt_d / stop_d, 3)
    cost_ok = setup.max_cost_r is None or cost_r <= setup.max_cost_r
    reach_ok = reachable or not setup.reach_guard
    failed = [g for g, ok in (("price", price_ok), ("news", news_ok), ("cost", cost_ok), ("reach", reach_ok)) if not ok]
    if failed and not (allow_watch and len(failed) == 1):
        return None
    base = price_base + (w["news"] * ns if use_news else 0.0)
    vr = f.get("vol_ratio") or 1.0
    vol = max(-1, min(1, math.log(max(vr, 1e-6), 2) / 2))
    total = base + w["volume"] * vol * sgn
    signs = (trend, mom, ns) if use_news else (trend, mom)
    agree = sum(1 for x in signs if x * sgn > 0.05) / len(signs)
    score = round(min(1.0, abs(total) * 2) * (0.5 + 0.5 * agree) * 100, 1)
    long = sgn > 0
    tone = "positive" if ns > 0 else "negative"
    ev_for, ev_against = [], []
    if trend * sgn > 0:
        ev_for.append(
            {
                "kind": "technical",
                "text": f"SMA10 {'above' if trend > 0 else 'below'} SMA30 ({f['sma_ratio']*100:+.2f}%)",
                "value": round(f["sma_ratio"], 5),
            }
        )
    if f["ret_24"] * sgn > 0:
        ev_for.append(
            {
                "kind": "technical",
                "text": f"{f['ret_24']*100:+.2f}% over the last 24 bars",
                "value": round(f["ret_24"], 5),
            }
        )
    if use_news and n and ns * sgn > 0:
        e = {
            "kind": "news",
            "text": f"{n} {tone} headline(s) in 48h, decayed avg sentiment {ns:+.2f}",
            "value": round(ns, 3),
        }
        if ids:
            e["newsId"] = ids[0]
        ev_for.append(e)
    if vr > 1.5 and total * sgn > 0:
        ev_for.append({"kind": "volume", "text": f"Volume {vr:.1f}x the 20-bar average", "value": round(vr, 2)})
    if long and rsi > 70 or (not long) and rsi < 30:
        ev_against.append(
            {
                "kind": "technical",
                "text": f"RSI {rsi:.0f}: {'overbought' if long else 'oversold'}, chasing risk",
                "value": round(rsi, 1),
            }
        )
    if vr < 0.7:
        ev_against.append(
            {"kind": "volume", "text": f"Low relative volume ({vr:.1f}x the 20-bar average)", "value": round(vr, 2)}
        )
    if use_news and (nneg if long else npos):
        ev_against.append(
            {
                "kind": "news",
                "text": (
                    f"{nneg if long else npos} {'negative' if long else 'positive'} headline(s) in 48h point the other way"
                ),
            }
        )
    if trend * sgn < 0:
        ev_against.append({"kind": "technical", "text": "SMA trend points the other way"})
    if cost_r > 0.1:
        ev_against.append({"kind": "risk", "text": f"Round-trip cost is {cost_r:.2f}R", "value": round(cost_r, 3)})
    for g in failed:
        ev_against.insert(0, {"kind": "risk", "text": GATE_TEXT[g]})
    if config.VALIDATION == "unvalidated":
        ev_against.append(
            {
                "kind": "risk",
                "text": (
                    "Model not yet validated on real data"
                    + ("" if earnings is not None else "; earnings dates not checked")
                ),
            }
        )
    if earnings and earnings[0]:
        ev_against.insert(
            0, {"kind": "risk", "text": f"Earnings release on {earnings[1]} falls inside the idea's horizon"}
        )
    horizon = setup.horizon[cls]
    if failed:
        hyp = f"{symbol} is on the watchlist: {GATE_TEXT[failed[0]].lower()}."
    else:
        hyp = (
            f"{symbol} may {'rise' if long else 'fall'} over {horizon}: price trend is {'up' if long else 'down'}"
            + (f" and {n} recent headline(s) lean {tone}" if use_news and n else "")
            + f"; stop {risk_pct:.1f}% away, target {rr:g}R."
        )
    bar_ts = f.get("bar_ts")
    return {
        "symbol": symbol,
        "asset_class": cls,
        "direction": "long" if long else "short",
        "signal": "watch" if failed else ("buy" if long else "sell"),
        "score": score,
        "entry": p,
        "stop": round(p - sgn * stop_d, 6),
        "target": round(p + sgn * tgt_d, 6),
        "risk_reward": rr,
        "horizon": horizon,
        "reasons": (
            [e["text"] for e in ev_for]
            + [
                f"stop {risk_pct:.2f}% away ({setup.stop_mult:g} x {'daily ' if setup.atr_mode == 'daily' else ''}ATR),"
                f" target {rr:g}R, round-trip cost {cost_r:.2f}R"
            ]
        ),
        "news_ids": ids if use_news else [],
        "hypothesis": hyp,
        "evidence_for": ev_for,
        "evidence_against": ev_against,
        "data_as_of": int(bar_ts + setup.bar_seconds) if bar_ts else int(now),
        "validation": config.VALIDATION,
        "risk": {
            "stopPct": round(risk_pct, 3),
            "costR": round(cost_r, 3),
            "earningsInWindow": earnings[0] if earnings is not None else None,
            "liquidityOk": bool(vr >= 0.3),
        },
        "features": dict(f),
        "model_version": setup.model_version,
        "created_at": int(now),
        "expires_at": int(now + setup.ttl_h[cls] * 3600),
    }


def score_symbol(symbol, candles, news_rows, now, setup=None, allow_watch=False, earnings=None, w=None, use_news=True):
    return evaluate(
        symbol,
        features.compute(candles, setup),
        news_stat(news_rows, now),
        now,
        w=w,
        use_news=use_news,
        setup=setup,
        allow_watch=allow_watch,
        earnings=earnings,
    )


def rank_all(conn, top=5, min_score=20.0, asof=None, setup=None, max_watch=10, news_w=None, use_news=True):
    """Returns (buy/sell ideas, watch ideas). Watch = exactly one gate failed.
    news_w / min_score / setup.stop_mult are the three learnable parameters (champion vs challenger)."""
    setup = setup or config.DEFAULT_SETUP
    w = None
    if news_w is not None:
        w = dict(W)
        w["news"] = news_w
    asof = int(asof or time.time())
    bar = setup.bar_seconds
    ideas, watch = [], []
    for (s,) in conn.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=?", (setup.timeframe,)).fetchall():
        if s in config.BENCHMARKS:
            continue  # benchmarks only: no ideas
        candles = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=? ORDER BY ts DESC LIMIT"
                " ?) ORDER BY ts",
                (s, setup.timeframe, bar, asof, MAX_BARS),
            )
        ]
        if not candles or asof - candles[-1]["ts"] > config.STALE_BARS * bar:  # stale data guard
            continue
        if dq.stale_reason(
            s, candles, asof, bar, dq.second_close(conn, s, candles[-1]["ts"])
        ):  # rule DQ-1, logged by dq.check
            continue
        news = [
            dict(r)
            for r in conn.execute(
                "SELECT n.id, n.sentiment, n.published_at FROM news n, json_each(n.symbols) j "
                "WHERE j.value=? AND n.published_at<=? AND n.published_at>?",
                (s, asof, asof - 48 * 3600),
            )
        ]
        cls = config.asset_class(s)
        e = None
        if cls == "stock":
            from .ingest import earnings_in_window

            e = earnings_in_window(conn, s, asof, asof + setup.ttl_h[cls] * 3600)
        idea = score_symbol(s, candles, news, asof, setup, allow_watch=True, earnings=e, w=w, use_news=use_news)
        if idea and idea["score"] >= min_score:
            (watch if idea["signal"] == "watch" else ideas).append(idea)
    ideas.sort(key=lambda i: i["score"], reverse=True)
    watch.sort(key=lambda i: i["score"], reverse=True)
    return ideas[:top], watch[:max_watch]


def explore(conn, asof=None):
    """Free practice (explorer-v1, Amendment 9): every asset with a clear price direction, whatever the news, the
    strength or the costs say. Stop, target, time limit and the data
    checks stay. Each idea notes which of the bot's checks it would have passed, so results can show which checks
    matter.
    """
    asof = int(asof or time.time())
    live = config.SETUP_1H
    ideas, _ = rank_all(
        conn,
        top=10**6,
        min_score=0,
        asof=asof,
        setup=replace(live, max_cost_r=None, reach_guard=False, model_version=config.EXPLORER_VERSION),
        use_news=False,
    )
    for i in ideas:
        ns, n = news_score(
            conn.execute(
                "SELECT n.sentiment, n.published_at FROM news n, json_each(n.symbols) j WHERE j.value=? AND"
                " n.published_at<=? AND n.published_at>?",
                (i["symbol"], asof, asof - 48 * 3600),
            ).fetchall(),
            asof,
        )
        i["risk"]["checks"] = {
            "news": bool(n and ns * (1 if i["direction"] == "long" else -1) >= MIN_NEWS_SENT),
            "strength": i["score"] >= 20,
            "cost": i["risk"]["costR"] <= live.max_cost_r,
        }
    return ideas


def rank(conn, top=5, min_score=20.0, asof=None, setup=None):
    return rank_all(conn, top, min_score, asof, setup)[0]


def save(conn, ideas, strategy=None):
    """Skip an idea if one is already open for the same strategy + model version + symbol + direction.
    Open ideas that never count (db.COUNTABLE) do not block a new one.
    `strategy` overrides the idea's own tag (champion | challenger | spike | all_candidates)."""
    saved = []
    for i in ideas:
        if i.get("signal") == "watch":
            continue
        strat = strategy or i.get("strategy", config.STRAT_CHAMPION)
        if conn.execute(
            "SELECT 1 FROM ideas WHERE status='open' AND symbol=? AND direction=? AND strategy=? AND model_version=?"
            " AND " + db.COUNTABLE,
            (i["symbol"], i["direction"], strat, i["model_version"]),
        ).fetchone():
            continue  # strategies and model versions are tracked separately
        iid = uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO"
            " ideas(id,symbol,asset_class,direction,score,entry,stop,target,risk_reward,horizon,reasons,news_ids,features,model_version,created_at,expires_at,signal,hypothesis,evidence_for,evidence_against,data_as_of,validation,risk,strategy,p_take,ml_kept)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                iid,
                i["symbol"],
                i["asset_class"],
                i["direction"],
                i["score"],
                i["entry"],
                i["stop"],
                i["target"],
                i["risk_reward"],
                i["horizon"],
                json.dumps(i["reasons"]),
                json.dumps(i["news_ids"]),
                json.dumps(i["features"]),
                i["model_version"],
                i["created_at"],
                i["expires_at"],
                "buy" if i["direction"] == "long" else "sell",
                i["hypothesis"],
                json.dumps(i["evidence_for"]),
                json.dumps(i["evidence_against"]),
                i["data_as_of"],
                i["validation"],
                json.dumps(i["risk"]),
                strat,
                i.get("p_take"),
                i.get("ml_kept"),
            ),
        )
        saved.append(iid)
    conn.commit()
    return saved


def save_watch(conn, watch):
    """Watchlist is replaced each cycle; watch ideas are not paper-tracked."""
    conn.execute("DELETE FROM watchlist")
    for i in watch:
        wid = f"w-{i['symbol']}-{i['direction']}-{i['created_at']}"
        conn.execute(
            "INSERT OR REPLACE INTO watchlist VALUES(?,?,?)",
            (i["symbol"], json.dumps({**i, "id": wid}), i["created_at"]),
        )
    conn.commit()


def rank_spike(conn, asof=None, setup=None, top=5):
    """Live version of the pre-registered news-spike rule, for FORWARD PAPER TRACKING (strategy 'spike').
    Spike at the previous completed bar, the last completed bar confirms, idea now, fill at the next open. Benchmarks
    excluded.
    """
    import numpy as np
    from . import backtest as bt

    setup = setup or config.DEFAULT_SETUP
    asof = int(asof or time.time())
    bar = setup.bar_seconds
    out = []
    for (s,) in conn.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=?", (setup.timeframe,)).fetchall():
        if s in config.BENCHMARKS:
            continue
        candles = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM (SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=? ORDER BY ts DESC LIMIT"
                " ?) ORDER BY ts",
                (s, setup.timeframe, bar, asof, MAX_BARS),
            )
        ]
        if (
            len(candles) < 40
            or asof - candles[-1]["ts"] > config.STALE_BARS * bar
            or candles[-1]["ts"] - candles[-2]["ts"] != bar
        ):
            continue
        if dq.stale_reason(s, candles, asof, bar, dq.second_close(conn, s, candles[-1]["ts"])):
            continue
        rows = conn.execute(
            "SELECT n.id, n.sentiment, n.published_at FROM news n, json_each(n.symbols) j WHERE j.value=? AND"
            " n.published_at<=? ORDER BY n.published_at",
            (s, asof),
        ).fetchall()
        if not rows:
            continue
        pub = np.array([r["published_at"] for r in rows], dtype=float)
        sent = np.array([r["sentiment"] for r in rows], dtype=float)
        last, prev = candles[-1], candles[-2]
        sp = bt.spike_stats(
            np.array([last["ts"]]), pub, sent, np.array([prev["open"]]), np.array([prev["close"]])
        )  # decision at the end of the previous bar
        z, n, avg, ok = float(sp["z"][0]), int(sp["n"][0]), float(sp["avg"][0]), bool(sp["ok"][0])
        if not (ok and z >= 2 and n >= 3 and abs(avg) >= 0.05):
            continue
        d = 1 if avg > 0 else -1
        if (last["close"] / last["open"] - 1) * d <= 0:  # the last completed bar must confirm
            continue
        f = features.compute(candles, setup)
        idea = f and spike_idea(s, f, d, z, asof, setup)
        if not idea:
            continue
        cls = idea["asset_class"]
        long = d > 0
        risk_pct = abs(idea["entry"] - idea["stop"]) / idea["entry"] * 100
        win = [r for r in rows if r["published_at"] > last["ts"] - 6 * 3600]
        tone = "positive" if long else "negative"
        idea.update(
            {
                "strategy": "spike",
                "signal": "buy" if long else "sell",
                "horizon": setup.horizon[cls],
                "reasons": [
                    f"News spike: {n} headlines in 6h (z {z:.1f}), avg sentiment {avg:+.2f}",
                    "Next bar confirmed the direction",
                ],
                "news_ids": [r["id"] for r in win[-5:]],
                "hypothesis": (
                    f"{s} saw an unusual burst of {tone} headlines and the next hour confirmed; it may continue"
                    f" {'up' if long else 'down'} over {setup.horizon[cls]}."
                ),
                "evidence_for": [
                    {
                        "kind": "news",
                        "text": f"{n} headlines in the last 6h vs a 20-day baseline (z {z:.1f}), avg sentiment {avg:+.2f}",
                        "value": round(z, 2),
                        **({"newsId": win[-1]["id"]} if win else {}),
                    },
                    {
                        "kind": "technical",
                        "text": (
                            f"Last hourly bar closed {'up' if long else 'down'}"
                            f" ({(last['close'] / last['open'] - 1) * 100:+.2f}%), confirming the news direction"
                        ),
                    },
                ],
                "evidence_against": [
                    {
                        "kind": "risk",
                        "text": "Pre-registered experiment: not validated, tracked on forward paper trades only",
                    }
                ],
                "data_as_of": int(last["ts"] + bar),
                "validation": config.VALIDATION,
                "model_version": setup.model_version + "-spike",
                "risk": {
                    "stopPct": round(risk_pct, 3),
                    "costR": round(2 * config.COST_BPS[cls] / 100 / risk_pct, 3),
                    "earningsInWindow": None,
                    "liquidityOk": True,
                },
                "features": dict(f),
                "created_at": asof,
            }
        )
        out.append(idea)
    out.sort(key=lambda i: i["score"], reverse=True)
    return out[:top]
