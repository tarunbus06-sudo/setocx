"""SETOCX API v2 (SPEC 4b). Read-only except localhost-only admin refresh and virtual simulator positions.
Nothing here talks to a broker."""

import json, math, time, uuid
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from . import config, db, dq, ranker, paper, ingest, market, news_tags, learn, learn_ml

app = FastAPI(title="setocx")
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
RANGES = {"1d": 86400, "1w": 7 * 86400, "1m": 30 * 86400, "3m": 90 * 86400, "1y": 365 * 86400}
PAPER_TARGET = 200  # trades needed per strategy before any conclusion
MARKETS = [
    ("SPY", "SPY · S&P 500 ETF"),
    ("QQQ", "QQQ · Nasdaq-100 ETF"),
    ("BTC-USD", "BTC · Bitcoin"),
    ("ETH-USD", "ETH · Ethereum"),
]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


def local_only(request: Request):
    if (request.client.host if request.client else None) not in LOCAL_HOSTS:
        raise HTTPException(403, "localhost only")


# ---------- helpers ----------
BACKUP_OF = {
    "kraken": "coinbase",
    "yahoo-bars": "alpaca-bars",
    "yahoo-rss": "alpaca-news",
}  # only used while the main source fails


def sources(conn, now=None):
    now = now or time.time()
    out = []
    for r in conn.execute("SELECT * FROM source_health ORDER BY name"):
        stale = not r["last_ok_at"] or now - r["last_ok_at"] > 3 * config.POLL_SECONDS
        s = {"name": r["name"], "lastOkAt": iso(r["last_ok_at"]), "stale": stale}
        if r["last_error"] and (not r["last_ok_at"] or (r["last_error_at"] or 0) >= r["last_ok_at"]):
            s["error"] = r["last_error"]
        if r["name"] == "refresh":  # the app's own update loop: shown only while its last run failed
            if not s.get("error"):
                continue
            s.update(stale=True, name="SETOCX update")
        out.append(s)
    fresh = {s["name"] for s in out if not s["stale"]}
    for s in out:  # an idle backup is not a fault
        if s["stale"] and BACKUP_OF.get(s["name"]) in fresh:
            s["stale"] = False
            s["standby"] = True
    for sym, d in dq.current(conn).items():  # rule DQ-1: the source is up, but its prices have stopped or are wrong
        for s in out:
            if s["name"] == dq.SOURCE_NAME.get(d["source"], d["source"]):
                s.update(
                    stale=True,
                    fault=True,
                    error="; ".join(
                        x
                        for x in (
                            s.get("error") if s.get("fault") else None,
                            f"{sym}: {d['reason']}, new ideas are paused",
                        )
                        if x
                    ),
                )
    return out


def last_close(conn, symbol):
    r = conn.execute(
        "SELECT close FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts DESC LIMIT 1", (symbol, config.TIMEFRAME)
    ).fetchone()
    return r["close"] if r else None


def history(conn, symbol, n=60):
    rows = conn.execute(
        "SELECT ts,close FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts DESC LIMIT ?",
        (symbol, config.TIMEFRAME, n),
    ).fetchall()[::-1]
    return [{"t": iso(h["ts"]), "c": h["close"]} for h in rows]


def idea_from_row(conn, r):
    d = {
        "id": r["id"],
        "ticker": r["symbol"],
        "assetClass": r["asset_class"],
        "direction": r["direction"],
        "signal": r["signal"] or ("buy" if r["direction"] == "long" else "sell"),
        "confidence": r["score"],
        "calibrated": False,
        "entry": r["entry"],
        "stop": r["stop"],
        "target": r["target"],
        "riskReward": r["risk_reward"],
        "createdAt": iso(r["created_at"]),
        "expiresAt": iso(r["expires_at"]),
        "horizon": r["horizon"],
        "hypothesis": r["hypothesis"],
        "reasons": json.loads(r["reasons"]),
        "newsIds": json.loads(r["news_ids"]),
        "evidenceFor": json.loads(r["evidence_for"] or "[]"),
        "evidenceAgainst": json.loads(r["evidence_against"] or "[]"),
        "dataAsOf": iso(r["data_as_of"]),
        "validation": r["validation"] or config.VALIDATION,
        "risk": json.loads(r["risk"] or "{}"),
        "priceHistory": history(conn, r["symbol"]),
        "status": r["status"],
        "modelVersion": r["model_version"],
        "strategy": r["strategy"] or "champion",
    }
    if r["data_fault"]:
        d["dataFault"] = True
        d["evidenceAgainst"].insert(
            0, {"kind": "risk", "text": "Made while the exchange's prices were frozen. Not counted in any result."}
        )
    if r["status"] != "open":
        d.update(
            exitPrice=r["exit_price"],
            returnPct=r["return_pct"],
            rMultiple=r["r_multiple"],
            closedAt=iso(r["closed_at"]),
        )
    return d


def idea_from_watch(conn, p):
    return {
        "id": p["id"],
        "ticker": p["symbol"],
        "assetClass": p["asset_class"],
        "direction": p["direction"],
        "signal": "watch",
        "confidence": p["score"],
        "calibrated": False,
        "entry": p["entry"],
        "stop": p["stop"],
        "target": p["target"],
        "riskReward": p["risk_reward"],
        "createdAt": iso(p["created_at"]),
        "expiresAt": iso(p["expires_at"]),
        "horizon": p["horizon"],
        "hypothesis": p["hypothesis"],
        "reasons": p["reasons"],
        "newsIds": p["news_ids"],
        "evidenceFor": p["evidence_for"],
        "evidenceAgainst": p["evidence_against"],
        "dataAsOf": iso(p["data_as_of"]),
        "validation": p["validation"],
        "risk": p["risk"],
        "priceHistory": history(conn, p["symbol"]),
        "status": "open",
        "modelVersion": p["model_version"],
    }


def move_since(conn, tickers, published_at):
    for sym in tickers:
        a = conn.execute(
            "SELECT close FROM candles WHERE symbol=? AND timeframe=? AND ts<=? ORDER BY ts DESC LIMIT 1",
            (sym, config.TIMEFRAME, published_at),
        ).fetchone()
        b = last_close(conn, sym)
        if a and b and a["close"]:
            return round((b / a["close"] - 1) * 100, 2)
        break  # first tagged symbol only
    return None


def news_item(conn, r):
    tickers = json.loads(r["symbols"])
    n = {
        "id": r["id"],
        "headline": r["headline"],
        "source": r["source"],
        "url": r["url"],
        "publishedAt": iso(r["published_at"]),
        "tickers": tickers,
        "sentiment": r["sentiment"],
        "category": news_tags.category(r["headline"], tickers),
    }
    if r["summary"]:
        n["summary"] = r["summary"]
    if r["event_type"]:
        n["eventType"] = r["event_type"]
    mv = move_since(conn, tickers, r["published_at"])
    if mv is not None:
        n["moveSincePct"] = mv
    return n


def news_list(conn, symbol=None, category=None, limit=50):
    q, a = "SELECT * FROM news", []
    if symbol:
        q += " WHERE EXISTS (SELECT 1 FROM json_each(news.symbols) j WHERE j.value=?)"
        a.append(symbol.upper())
    q += " ORDER BY published_at DESC LIMIT ?"
    a.append(500 if category else limit)
    items = [news_item(conn, r) for r in conn.execute(q, a)]
    if category:
        items = [i for i in items if i["category"] == category]
    return items[:limit]


def markets(conn):
    out = []
    for sym, label in MARKETS:
        rows = conn.execute(
            "SELECT ts,close,source FROM candles WHERE symbol=? AND timeframe=? ORDER BY ts DESC LIMIT 60",
            (sym, config.TIMEFRAME),
        ).fetchall()[::-1]
        if not rows:
            continue
        last = rows[-1]
        day = last["ts"] // 86400
        prev = conn.execute(
            "SELECT close FROM candles WHERE symbol=? AND timeframe=? AND ts<? ORDER BY ts DESC LIMIT 1",
            (sym, config.TIMEFRAME, day * 86400),
        ).fetchone()
        out.append(
            {
                "symbol": sym,
                "label": label,
                "assetClass": config.asset_class(sym),
                "last": last["close"],
                "changePct": round((last["close"] / prev["close"] - 1) * 100, 2) if prev and prev["close"] else None,
                "sparkline": [{"t": iso(r["ts"]), "c": r["close"]} for r in rows],
                "asOf": iso(min(last["ts"] + config.BAR_SECONDS, int(time.time()))),
                "isDemo": last["source"] == "synthetic",
            }
        )
    return out


# ---------- feed ----------
@app.get("/api/feed")
def feed():
    conn = db.connect()
    now = time.time()
    ideas = [
        idea_from_row(conn, r)
        for r in conn.execute(
            "SELECT * FROM ideas WHERE status='open' AND strategy='champion' AND expires_at>? ORDER BY"
            " COALESCE(data_fault,0), score DESC LIMIT 5",
            (now,),
        )
    ]
    watch = [
        idea_from_watch(conn, json.loads(r["payload"]))
        for r in conn.execute("SELECT payload FROM watchlist ORDER BY created_at DESC LIMIT 10")
    ]
    tr = paper.track_record(conn)
    tr["since"] = iso(tr["since"])
    for x in tr["recent"]:
        x["closedAt"] = iso(x["closedAt"])
    ms = market.us_status(now)
    return {
        "generatedAt": iso(now),
        "disclaimer": config.DISCLAIMER,
        "banner": config.banner(),
        "ideas": ideas,
        "watchlist": watch,
        "champion": learn.champion_info(conn, now),
        "markets": markets(conn),
        "marketStatus": {"us": ms["status"], "nextChangeAt": ms["nextChangeAt"], "crypto": "24/7"},
        "news": news_list(conn, limit=50),
        "trackRecord": tr,
        "sources": sources(conn, now),
    }


@app.get("/api/health")
def health():
    return {"sources": sources(db.connect())}


@app.get("/api/ideas/{idea_id}")
def one(idea_id: str):
    conn = db.connect()
    r = conn.execute("SELECT * FROM ideas WHERE id=?", (idea_id,)).fetchone()
    if r:
        return idea_from_row(conn, r)
    for w in conn.execute("SELECT payload FROM watchlist"):
        p = json.loads(w["payload"])
        if p["id"] == idea_id:
            return idea_from_watch(conn, p)
    raise HTTPException(404)


@app.get("/api/symbols")
def symbols():
    return [
        {"symbol": s, "name": config.NAMES.get(s, s), "assetClass": config.asset_class(s)}
        for s in config.STOCKS + config.CRYPTO
    ]


@app.get("/api/prices/{symbol}")
def prices(symbol: str, tf: str = "1h", range: str = "1w"):
    if tf not in ("15m", "1h", "1d") or range not in RANGES:
        raise HTTPException(400, "tf must be 15m|1h|1d, range 1d|1w|1m|3m|1y")
    conn = db.connect()
    since = int(time.time()) - RANGES[range]
    sym = symbol.upper()
    if tf == "1d":
        rows = conn.execute(
            "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts>=? ORDER BY ts", (sym, config.TIMEFRAME, since)
        ).fetchall()
        days = {}
        for r in rows:
            d = days.setdefault(
                r["ts"] // 86400,
                {
                    "t": r["ts"] // 86400 * 86400,
                    "o": r["open"],
                    "h": r["high"],
                    "l": r["low"],
                    "c": r["close"],
                    "v": 0.0,
                },
            )
            d["h"] = max(d["h"], r["high"])
            d["l"] = min(d["l"], r["low"])
            d["c"] = r["close"]
            d["v"] += r["volume"]
        return [{**d, "t": iso(d["t"])} for d in days.values()]
    rows = conn.execute(
        "SELECT * FROM candles WHERE symbol=? AND timeframe=? AND ts>=? ORDER BY ts", (sym, tf, since)
    ).fetchall()
    return [
        {"t": iso(r["ts"]), "o": r["open"], "h": r["high"], "l": r["low"], "c": r["close"], "v": r["volume"]}
        for r in rows[-2000:]
    ]


@app.get("/api/news")
def news(symbol: str | None = None, category: str | None = None, limit: int = 50):
    return news_list(db.connect(), symbol, category, min(limit, 200))


# ---------- analytics ----------
def daily_closes(conn, sym, days=120):
    rows = conn.execute(
        "SELECT ts,close FROM candles WHERE symbol=? AND timeframe=? AND ts>=? ORDER BY ts",
        (sym, config.TIMEFRAME, time.time() - days * 86400),
    ).fetchall()
    last = {}
    for r in rows:
        last[r["ts"] // 86400] = r["close"]
    return [{"t": iso(d * 86400), "c": c} for d, c in sorted(last.items())]


@app.get("/api/analytics")
def analytics():
    conn = db.connect()
    closed = conn.execute(
        "SELECT * FROM ideas WHERE status!='open' AND strategy='champion' AND r_multiple IS NOT NULL AND "
        + db.COUNTABLE
        + " ORDER BY closed_at"
    ).fetchall()
    paper_out = None
    if closed:
        cum = peak = 0.0
        eq, dd = [], []
        for r in closed:
            cum += r["r_multiple"]
            peak = max(peak, cum)
            eq.append({"t": iso(r["closed_at"]), "cumR": round(cum, 3)})
            dd.append({"t": iso(r["closed_at"]), "dd": round(cum - peak, 3)})  # dd <= 0
        tr = paper.track_record(conn)
        tr["since"] = iso(tr["since"])
        for x in tr["recent"]:
            x["closedAt"] = iso(x["closedAt"])
        paper_out = {"trackRecord": tr, "equityR": eq, "drawdownR": dd}
    by_strategy = {}
    block = learn.analytics_block(conn)
    sysrec = block["systemRecord"]
    # champion = the SYSTEM record ("whatever the champion was each day"): valid across promotions because the promotion
    # process is pre-registered
    by_strategy["champion"] = {
        "modelVersion": block["challenger"]["champion"]["version"],
        "paperTrades": sysrec["metrics"]["trades"],
        "target": PAPER_TARGET,
        "progressPct": sysrec["progressPct"],
        "since": sysrec["since"],
        "weeksElapsed": sysrec["weeksElapsed"],
        "minWeeks": config.FORWARD_MIN_WEEKS,
        "hitRate": sysrec["metrics"]["hitRate"],
        "avgR": sysrec["metrics"]["avgR"],
        "pValue": (sysrec["vsRandom"] or {}).get("p_value"),
        "pThreshold": sysrec["pThreshold"],
        "open": (
            conn.execute(
                "SELECT COUNT(*) FROM ideas WHERE status='open' AND strategy='champion' AND " + db.COUNTABLE
            ).fetchone()[0]
        ),
        "status": sysrec["status"],
    }
    by_strategy["news+price"] = by_strategy["champion"]  # legacy key for the dashboard
    o = sysrec["opusConfirmedSubset"]
    by_strategy["champion"]["opusConfirmed"] = o
    if o is not None:  # Opus-confirmed subset of the system record (joined in the desktop layer)
        by_strategy["opusConfirmed"] = {
            "paperTrades": o["trades"],
            "target": PAPER_TARGET,
            "hitRate": o["hitRate"],
            "avgR": o["avgR"],
            "pValue": (o["vsRandom"] or {}).get("p_value"),
            "pThreshold": o["pThreshold"],
            "beatsRandom": o["beatsRandom"],
            "status": f"{o['trades']} trades; small samples mean nothing, wait for 30+",
        }
    for strat in ("spike",):
        # the spike forward test stays frozen to its model version
        ver = config.DEFAULT_SETUP.model_version + "-spike"
        rows = conn.execute(
            "SELECT * FROM ideas WHERE status!='open' AND strategy=? AND model_version=? AND filled_at IS NOT NULL AND"
            " r_multiple IS NOT NULL AND " + db.COUNTABLE + " ORDER BY closed_at",
            (strat, ver),
        ).fetchall()
        n = len(rows)
        rs = [r["r_multiple"] for r in rows]
        first = conn.execute(
            "SELECT MIN(created_at) FROM ideas WHERE strategy=? AND model_version=? AND " + db.COUNTABLE, (strat, ver)
        ).fetchone()[0]
        weeks = round((time.time() - first) / (7 * 86400), 1) if first else 0.0
        reached = n >= PAPER_TARGET and weeks >= config.FORWARD_MIN_WEEKS
        by_strategy[strat] = {
            "modelVersion": ver,
            "paperTrades": n,
            "target": PAPER_TARGET,
            "progressPct": round(min(n / PAPER_TARGET, 1) * 100, 1),
            "since": iso(first),
            "weeksElapsed": weeks,
            "minWeeks": config.FORWARD_MIN_WEEKS,
            "hitRate": round(sum(1 for r in rows if r["return_pct"] > 0) / n, 3) if n else None,
            "avgR": round(sum(rs) / n, 3) if n else None,
            "open": (
                conn.execute(
                    "SELECT COUNT(*) FROM ideas WHERE status='open' AND strategy=? AND model_version=? AND "
                    + db.COUNTABLE,
                    (strat, ver),
                ).fetchone()[0]
            ),
            "status": (
                "checkpoint reached: review"
                if reached
                else "collecting (checkpoint = 200 trades AND 8 weeks, whichever is later)"
            ),
        }

    def run_json(bt):
        m = json.loads(bt["metrics"])
        return {
            "runId": bt["run_id"],
            "modelVersion": bt["model_version"],
            "label": m.get("label"),
            "mode": m.get("mode"),
            "exploratory": bool(m.get("exploratory", False)),
            "note": (
                "Exploratory: this data window was seen before the test, so it is not evidence."
                if m.get("exploratory")
                else None
            ),
            "period": {"start": iso(bt["period_start"]), "end": iso(bt["period_end"])},
            "metrics": m.get("metrics"),
            "verdict": m.get("verdict"),
            "calibration": m.get("calibration", []),
            "baselines": m.get("baselines"),
            "isSynthetic": bool(m.get("isSynthetic", True)),
            "dataWarnings": m.get("dataWarnings", []),
        }

    runs = [
        run_json(r)
        for r in conn.execute(
            "SELECT * FROM backtest_runs WHERE json_extract(params, '$.invalid') IS NULL ORDER BY created_at DESC"
            " LIMIT 10"
        )
    ]
    bt_out = next((r for r in runs if not r["exploratory"]), None)  # headline run: latest valid, non-exploratory
    from . import diagnostics

    return {
        "banner": config.banner(),
        "paper": paper_out,
        "paperProgress": by_strategy,
        "challenger": block["challenger"],
        "promotions": block["promotions"],
        "systemRecord": sysrec,
        "allCandidates": block["allCandidates"],
        "championInfo": block["championInfo"],
        "challengerMl": learn_ml.analytics_block(conn),
        "backtest": bt_out,
        "backtests": runs,
        "dataWarnings": diagnostics.coverage_warnings(conn),
        "benchmarks": {"SPY": daily_closes(conn, "SPY"), "BTC": daily_closes(conn, "BTC-USD")},
    }


# ---------- simulator (virtual money only) ----------
class NewPosition(BaseModel):
    symbol: str
    side: str
    qty: float
    entryPrice: float | None = None
    ideaId: str | None = None
    note: str | None = None


class ClosePosition(BaseModel):
    exitPrice: float | None = None


def pos_json(conn, r):
    mark = r["exit_price"] if r["closed_at"] else (last_close(conn, r["symbol"]) or r["entry_price"])
    sgn = 1 if r["side"] == "long" else -1
    costs = (
        r["entry_price"] * r["qty"] * 2 * config.COST_BPS[config.asset_class(r["symbol"])] / 1e4
    )  # same per-side costs as paper
    gross = (mark - r["entry_price"]) * r["qty"] * sgn
    pnl = gross - costs
    d = {
        "id": r["id"],
        "symbol": r["symbol"],
        "side": r["side"],
        "qty": r["qty"],
        "entryPrice": r["entry_price"],
        "openedAt": iso(r["opened_at"]),
        "markPrice": mark,
        "costs": round(costs, 4),
        "pnl": round(pnl, 4),
        "pnlPct": round(pnl / (r["entry_price"] * r["qty"]) * 100, 3),
    }
    if r["idea_id"]:
        d["ideaId"] = r["idea_id"]
    if r["note"]:
        d["note"] = r["note"]
    if r["closed_at"]:
        d.update(exitPrice=r["exit_price"], closedAt=iso(r["closed_at"]))
    return d


def sim_free(conn):
    """Account value minus everything already in open positions (long and short, at entry price)."""
    rows = conn.execute("SELECT * FROM sim_positions").fetchall()
    return (
        config.SIM_START_BALANCE
        + sum(pos_json(conn, r)["pnl"] for r in rows)
        - sum(r["entry_price"] * r["qty"] for r in rows if not r["closed_at"])
    )


@app.get("/api/sim/positions")
def sim_positions():
    conn = db.connect()
    return [pos_json(conn, r) for r in conn.execute("SELECT * FROM sim_positions ORDER BY opened_at DESC")]


@app.post("/api/sim/positions")
def sim_open(body: NewPosition, request: Request):
    local_only(request)
    if body.side not in ("long", "short"):
        raise HTTPException(400, "side must be long|short")
    if not (math.isfinite(body.qty) and body.qty > 0):
        raise HTTPException(400, "Enter a quantity above 0")
    if body.entryPrice is not None and not (math.isfinite(body.entryPrice) and body.entryPrice > 0):
        raise HTTPException(400, "The entry price must be above 0")
    conn = db.connect()
    sym = body.symbol.upper()
    price = body.entryPrice or last_close(conn, sym)
    if not price:
        raise HTTPException(400, "no price available; pass entryPrice")
    free = sim_free(conn)  # no borrowing: all open positions together stay within the account's value
    if body.qty * price > free:
        raise HTTPException(
            400,
            f"Too large: this position is worth ${body.qty * price:,.2f}, and the virtual account has"
            f" ${max(free, 0):,.2f} free",
        )
    pid = uuid.uuid4().hex[:12]
    conn.execute(
        "INSERT INTO sim_positions(id,symbol,side,qty,entry_price,opened_at,idea_id,note) VALUES(?,?,?,?,?,?,?,?)",
        (pid, sym, body.side, body.qty, price, int(time.time()), body.ideaId, body.note),
    )
    conn.commit()
    return pos_json(conn, conn.execute("SELECT * FROM sim_positions WHERE id=?", (pid,)).fetchone())


@app.post("/api/sim/positions/{pid}/close")
def sim_close(pid: str, request: Request, body: ClosePosition | None = None):
    local_only(request)
    conn = db.connect()
    r = conn.execute("SELECT * FROM sim_positions WHERE id=? AND closed_at IS NULL", (pid,)).fetchone()
    if not r:
        raise HTTPException(404, "open position not found")
    if body and body.exitPrice is not None and not (math.isfinite(body.exitPrice) and body.exitPrice > 0):
        raise HTTPException(400, "The exit price must be above 0")
    px = (body.exitPrice if body and body.exitPrice else None) or last_close(conn, r["symbol"]) or r["entry_price"]
    conn.execute("UPDATE sim_positions SET exit_price=?, closed_at=? WHERE id=?", (px, int(time.time()), pid))
    conn.commit()
    return pos_json(conn, conn.execute("SELECT * FROM sim_positions WHERE id=?", (pid,)).fetchone())


@app.get("/api/sim/account")
def sim_account():
    conn = db.connect()
    start = config.SIM_START_BALANCE
    rows = conn.execute("SELECT * FROM sim_positions").fetchall()
    realised = unreal = cash_adj = open_costs = 0.0
    for r in rows:
        p = pos_json(conn, r)
        sgn = 1 if r["side"] == "long" else -1
        if r["closed_at"]:
            realised += p["pnl"]
        else:
            unreal += p["pnl"]
            open_costs += p["costs"]
            cash_adj += -sgn * r["entry_price"] * r["qty"]  # long spends cash, short receives it
    cash = start + realised + cash_adj - open_costs
    return {
        "startingBalance": start,
        "cash": round(cash, 2),
        "equity": round(start + realised + unreal, 2),
        "realisedPnl": round(realised, 2),
        "unrealisedPnl": round(unreal, 2),
    }


@app.get("/api/settings")
def settings():
    return {
        "sources": sources(db.connect()),
        "universe": {"stocks": config.STOCKS, "crypto": config.CRYPTO},
        "modelVersion": config.DEFAULT_SETUP.model_version,
        "appVersion": config.APP_VERSION,
        "costsBps": config.COST_BPS,
    }


@app.post("/api/admin/refresh")
def refresh(request: Request):
    local_only(request)
    conn = db.connect()
    c, n = ingest.run_ingest(conn)
    r = learn.run_cycle(conn, weekly=False)
    started = learn.weekly_job_background(
        config.DB_PATH
    )  # Sunday 00:00 UTC job (and catch-up) runs in a thread: it can take minutes
    return {
        "candles": c,
        "news": n,
        "newIdeas": r["saved"]["champion"],
        "saved": r["saved"],
        "watch": len(conn.execute("SELECT 1 FROM watchlist").fetchall()),
        "settled": r["settled"],
        "weeklyJobStarted": started,
    }
