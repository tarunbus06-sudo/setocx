"""Data providers. Market-data endpoints only: nothing here can place an order."""

import hashlib, json, re, time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import requests
from . import config, db
from .sentiment import score


def _get(url, **kw):
    r = requests.get(url, headers={**config.UA, **kw.pop("headers", {})}, timeout=15, **kw)
    r.raise_for_status()
    return r


def _row(sym, ts, o, h, l, c, v, src):
    return (sym, config.DEFAULT_SETUP.timeframe, int(ts), float(o), float(h), float(l), float(c), float(v or 0), src)


# ---------- crypto candles (ccxt public OHLCV, no keys) ----------
def _ccxt_candles(ex_id, sym, label, days=35, since_ms=None, until_ms=None, pages=12, ex=None):
    """Paged public OHLCV (daily ATR(14) needs ~15+ completed days of hourly bars; matching the backtest needs ~400, see
    ensure_depth).
    since_ms/until_ms select an explicit window (used by the parity check); the live default is the last `days`. Bar
    timestamps are bar STARTS (ccxt convention).
    """
    import ccxt

    ex = ex or getattr(ccxt, ex_id)({"enableRateLimit": True})
    tf = config.DEFAULT_SETUP.ccxt_tf
    since = since_ms if since_ms is not None else int((time.time() - days * 86400) * 1000)
    out = []
    for _ in range(pages):
        rows = ex.fetch_ohlcv(sym.replace("-", "/"), timeframe=tf, since=since, limit=300)
        if not rows:
            break
        out += rows
        nxt = rows[-1][0] + 1
        if (
            nxt <= since
            or rows[-1][0] / 1000 > time.time() - 3600
            or (until_ms is not None and rows[-1][0] >= until_ms)
        ):
            break
        since = nxt
    return [
        _row(sym, t // 1000, o, h, l, c, v, label)
        for t, o, h, l, c, v in {r[0]: r for r in out if until_ms is None or r[0] < until_ms}.values()
    ]


def coinbase_candles(sym, days=35):
    return _ccxt_candles("coinbaseexchange", sym, "coinbase", days=days, pages=12 + days // 10)


def kraken_candles(sym, days=35):
    return _ccxt_candles("kraken", sym, "kraken", days=days, pages=12 + days // 10)


CRYPTO_PROVIDERS = [("coinbase", coinbase_candles), ("kraken", kraken_candles)]


# ---------- stock candles ----------
def alpaca_candles(symbols, days=40, start=None, end=None, client=None):
    """Market-data client only (alpaca.data). The trading client is never imported. start/end select an explicit window
    (parity check); the live default is the last `days`."""
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    from alpaca.data.enums import DataFeed

    client = client or StockHistoricalDataClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY)
    req = StockBarsRequest(
        symbol_or_symbols=list(symbols),
        timeframe=TimeFrame(config.DEFAULT_SETUP.alpaca_minutes // 60, TimeFrameUnit.Hour),
        start=start or datetime.now(timezone.utc) - timedelta(days=days),
        end=end,
        feed=DataFeed.IEX,
    )
    data = client.get_stock_bars(req).data
    return [
        _row(sym, b.timestamp.timestamp(), b.open, b.high, b.low, b.close, b.volume, "alpaca-iex")
        for sym, bars in data.items()
        for b in bars
    ]


def yahoo_candles(sym):
    j = _get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", params={"interval": "60m", "range": "3mo"}
    ).json()
    res = j["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        if None in (q["open"][i], q["high"][i], q["low"][i], q["close"][i]):
            continue
        out.append(_row(sym, ts, q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i], "yahoo"))
    return out


# ---------- news ----------
def norm_headline(t):
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()


def make_news(source, provider_id, headline, summary, url, published_at, symbols, now=None):
    """Return a news row dict, or None when it has no usable timestamp/headline."""
    if not headline or not url or not published_at:
        return None
    text = headline + (". " + summary if summary else "")
    return {
        "id": hashlib.sha1(norm_headline(headline).encode()).hexdigest()[:16],
        "source": source,
        "provider_id": str(provider_id or ""),
        "headline": headline,
        "summary": summary or "",
        "url": url,
        "published_at": int(published_at),
        "ingested_at": int(now or time.time()),
        "symbols": sorted(set(symbols)),
        "sentiment": score(text),
        "sentiment_model": config.SENTIMENT_MODEL,
        "url_hash": hashlib.sha1(url.encode()).hexdigest(),
    }


def parse_rss(xml_text):
    """[(title, url, published_ts)]. Items with no parseable date are dropped (no fake freshness)."""
    items = []
    for it in ET.fromstring(xml_text).iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        try:
            ts = int(parsedate_to_datetime(it.findtext("pubDate")).timestamp())
        except Exception:
            continue
        if title and link:
            items.append((title, link, ts))
    return items


def tag_crypto(text):
    """Whole-word keyword tagging: 'sol' must not match 'solution'."""
    low = text.lower()
    return [
        sym for sym, kws in config.CRYPTO_KEYWORDS.items() if any(re.search(rf"\b{re.escape(k)}\b", low) for k in kws)
    ]


def alpaca_news(symbols, limit=50):
    from alpaca.data.historical.news import NewsClient
    from alpaca.data.requests import NewsRequest

    client = NewsClient(config.ALPACA_KEY_ID, config.ALPACA_SECRET_KEY)
    res = client.get_news(
        NewsRequest(
            symbols=",".join(dict.fromkeys(a for s in symbols for a in config.query_symbols(s))),
            limit=limit,
            sort="desc",
        )
    )
    out = []
    for n in res.data.get("news", []):
        if not n.created_at:
            continue
        syms = [config.normalize_symbol(s) for s in (n.symbols or [])]
        r = make_news("alpaca-benzinga", n.id, n.headline, n.summary, n.url, n.created_at.timestamp(), syms)
        if r:
            out.append(r)
    return out


_last_call = [0.0]


def finnhub_get(path, params, min_gap=1.1, retries=4):
    """Finnhub free tier is about 60 calls/min: space calls, back off on 429."""
    for attempt in range(retries):
        wait = min_gap - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        r = requests.get(
            "https://finnhub.io/api/v1" + path,
            params=params,
            headers={**config.UA, "X-Finnhub-Token": config.FINNHUB_API_KEY},
            timeout=15,
        )  # in a header: error messages quote the address
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 2**attempt * 2)))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("finnhub rate limit: gave up after retries")


def finnhub_company_news(sym, start, end, chunk_days=7):
    """Historical company news for a stock. start/end: datetime. Items with no timestamp are dropped."""
    out, cur = [], start
    while cur < end:
        nxt = min(cur + timedelta(days=chunk_days), end)
        for n in finnhub_get(
            "/company-news", {"symbol": sym, "from": cur.strftime("%Y-%m-%d"), "to": nxt.strftime("%Y-%m-%d")}
        ):
            if n.get("datetime") and (
                r := make_news(
                    "finnhub-" + str(n.get("source", "")),
                    n.get("id"),
                    n.get("headline"),
                    n.get("summary"),
                    n.get("url"),
                    n["datetime"],
                    [sym],
                )
            ):
                out.append(r)
        cur = nxt
    return out


def finnhub_earnings_dates(sym, start, end):
    """Upcoming earnings dates (YYYY-MM-DD strings) for a stock between start and end datetimes."""
    j = finnhub_get(
        "/calendar/earnings", {"symbol": sym, "from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d")}
    )
    return sorted({e["date"] for e in (j or {}).get("earningsCalendar", []) if e.get("date")})


def refresh_earnings(conn, symbols, now=None, ttl_h=12, horizon_days=10):
    """Cache earnings dates (free Finnhub key). Crypto is skipped. Failures are recorded in source_health, not
    raised."""
    if not config.FINNHUB_API_KEY:
        return 0
    now = now or time.time()
    n = 0
    start = datetime.fromtimestamp(now, timezone.utc)
    for sym in symbols:
        if config.asset_class(sym) != "stock":
            continue
        row = conn.execute("SELECT checked_at FROM earnings_cache WHERE symbol=?", (sym,)).fetchone()
        if row and now - row["checked_at"] < ttl_h * 3600:
            continue
        try:
            dates = finnhub_earnings_dates(sym, start, start + timedelta(days=horizon_days))
            conn.execute("INSERT OR REPLACE INTO earnings_cache VALUES(?,?,?)", (sym, json.dumps(dates), int(now)))
            db.ok(conn, "finnhub-earnings")
            n += 1
        except Exception as e:
            db.err(conn, "finnhub-earnings", e)
        conn.commit()  # before the next download, so nobody waits for this one
    return n


def earnings_in_window(conn, symbol, now, expires_at):
    """True/False for stocks with a cached lookup, else None (crypto, no key, or never fetched). -> (flag, date|None)"""
    if config.asset_class(symbol) != "stock":
        return None
    row = conn.execute("SELECT dates FROM earnings_cache WHERE symbol=?", (symbol,)).fetchone()
    if not row:
        return None
    day0 = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    day1 = datetime.fromtimestamp(expires_at, timezone.utc).strftime("%Y-%m-%d")
    hits = [d for d in json.loads(row["dates"]) if day0 <= d <= day1]
    return (True, hits[0]) if hits else (False, None)


def yahoo_rss_news(sym):
    return [
        r
        for t, u, ts in parse_rss(_get(config.STOCK_RSS.format(sym=sym)).text)
        if (r := make_news("yahoo-rss", u, t, "", u, ts, [sym]))
    ]


def crypto_rss_news(feed):
    out = []
    for t, u, ts in parse_rss(_get(feed).text):
        syms = tag_crypto(t)
        if syms and (r := make_news(feed.split("/")[2], u, t, "", u, ts, syms)):
            out.append(r)
    return out


# ---------- orchestration ----------
def _store_candles(conn, rows):
    conn.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)


def _store_news(conn, rows):
    n = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO"
            " news(id,source,provider_id,headline,summary,url,published_at,ingested_at,symbols,sentiment,sentiment_model,url_hash)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                r["id"],
                r["source"],
                r["provider_id"],
                r["headline"],
                r["summary"],
                r["url"],
                r["published_at"],
                r["ingested_at"],
                __import__("json").dumps(r["symbols"]),
                r["sentiment"],
                r["sentiment_model"],
                r["url_hash"],
            ),
        )
        n += cur.rowcount
    return n


# Yahoo bars start at :30 and Alpaca bars at :00, with very different volumes. Kept side by side they make one wrong
# series
# (two bars per hour), so a symbol may have Yahoo bars only where Alpaca has none.
def drop_backup_bars(conn, rows):
    for sym in {r[0] for r in rows}:
        conn.execute("DELETE FROM candles WHERE symbol=? AND timeframe=? AND source='yahoo'", (sym, config.TIMEFRAME))


def after_main_source(conn, sym, rows):
    last = conn.execute(
        "SELECT MAX(ts) FROM candles WHERE symbol=? AND timeframe=? AND source='alpaca-iex'", (sym, config.TIMEFRAME)
    ).fetchone()[0]
    return rows if last is None else [r for r in rows if r[2] >= last + 3600]


def after_coinbase(conn, sym, rows):
    """Kraken steps in only where Coinbase has nothing yet (and for its last, maybe unfinished bar), so a short outage
    does not rewrite weeks of Coinbase bars."""
    last = conn.execute(
        "SELECT MAX(ts) FROM candles WHERE symbol=? AND timeframe=? AND source='coinbase'", (sym, config.TIMEFRAME)
    ).fetchone()[0]
    return rows if last is None else [r for r in rows if r[2] >= last]


# the daily ATR(14) uses Wilder smoothing: it needs ~1 year of history to equal the backtest's value (factor (13/14)^n)
DEPTH_DAYS = 420
DEPTH_MIN_SPAN = 380 * 86400


def ensure_depth(conn, now=None):
    """One-time backfill so live features equal the backtest's. A symbol whose stored bars start later than
    DEPTH_MIN_SPAN ago gets DEPTH_DAYS of
    history (at most one attempt a day; a symbol that cannot supply it, e.g. listed later, just keeps what exists).
    Returns rows stored.
    """
    now = int(now or time.time())
    n = 0
    last = conn.execute("SELECT value FROM meta WHERE key='depth_try'").fetchone()
    new = {
        s
        for s in config.CRYPTO + config.STOCKS
        if not conn.execute("SELECT 1 FROM candles WHERE symbol=? LIMIT 1", (s,)).fetchone()
    }
    if last and now - int(last["value"]) < 86400 and not new:
        return 0
    short = (
        new
        if last and now - int(last["value"]) < 86400
        else new
        | {
            r["symbol"]
            for r in conn.execute(
                "SELECT symbol, MIN(ts) lo FROM candles WHERE timeframe=? GROUP BY symbol",
                (config.DEFAULT_SETUP.timeframe,),
            )
            if r["lo"] > now - DEPTH_MIN_SPAN
        }
    )
    if not short:
        return 0
    conn.execute("INSERT OR REPLACE INTO meta VALUES('depth_try', ?)", (str(now),))
    conn.commit()
    pages = DEPTH_DAYS * 24 // 300 + 4
    for sym in [s for s in config.CRYPTO if s in short]:
        for name, fn in (("coinbaseexchange", "coinbase"), ("kraken", "kraken")):
            try:
                rows = _ccxt_candles(name, sym, fn, days=DEPTH_DAYS, pages=pages)
                rows = after_coinbase(conn, sym, rows) if fn == "kraken" else rows
                _store_candles(conn, rows)
                conn.commit()
                n += len(rows)
                break
            except Exception as e:
                db.err(conn, fn, e)
                conn.commit()
    st = [s for s in config.STOCKS if s in short]
    if st and config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY:
        try:
            rows = alpaca_candles(st, days=DEPTH_DAYS)
            _store_candles(conn, rows)
            n += len(rows)
        except Exception as e:
            db.err(conn, "alpaca-bars", e)
    conn.commit()
    return n


def fetch_days(conn, sym, source, usual):
    """The usual window, or longer if the PC was off for weeks: a gap in the bars would make live features differ from
    the backtest's."""
    last = conn.execute(
        "SELECT MAX(ts) FROM candles WHERE symbol=? AND timeframe=? AND source=?", (sym, config.TIMEFRAME, source)
    ).fetchone()[0]
    return usual if last is None else max(usual, min(DEPTH_DAYS, int((time.time() - last) // 86400) + 2))


def second_source(conn, now=None, fetch=None):
    """Kraken's close of each coin's last completed bar, once per bar: rule DQ-1 compares it with the main source. Real
    Kraken trades only."""
    now = int(now or time.time())
    bar = config.BAR_SECONDS
    n = 0
    for sym in config.CRYPTO:
        r = conn.execute(
            "SELECT ts, source FROM candles WHERE symbol=? AND timeframe=? AND ts+?<=? ORDER BY ts DESC LIMIT 1",
            (sym, config.TIMEFRAME, bar, now),
        ).fetchone()
        if (
            not r
            or r["source"] != "coinbase"
            or conn.execute("SELECT 1 FROM second_source WHERE symbol=? AND ts=?", (sym, r["ts"])).fetchone()
        ):
            continue
        rows = [
            (x[0], x[2], x[6], "kraken")
            for x in (fetch or kraken_candles)(sym, days=1)
            if x[2] + bar <= now and x[7] and x[7] > 0
        ]
        conn.executemany("INSERT OR REPLACE INTO second_source VALUES(?,?,?,?)", rows)
        db.ok(conn, "kraken")
        conn.commit()
        n += len(rows)
    return n


def run_ingest(conn):
    """Every download happens with no open transaction: commit after each stored item, or the paper account, settings
    and weekly learning wait for a slow website."""
    n_c = n_n = 0
    db.scrub_errors(conn)
    try:
        n_c += ensure_depth(conn)
    except Exception as e:
        db.err(conn, "depth-backfill", e)
    conn.commit()
    for sym in config.CRYPTO:
        for name, fn in CRYPTO_PROVIDERS:
            try:
                rows = fn(sym, days=fetch_days(conn, sym, "coinbase", 35))
                rows = after_coinbase(conn, sym, rows) if name == "kraken" else rows
                _store_candles(conn, rows)
                db.ok(conn, name)
                conn.commit()
                n_c += len(rows)
                break
            except Exception as e:
                db.err(conn, name, e)
                conn.commit()
    try:
        second_source(conn)
    except Exception as e:
        db.err(conn, "kraken", e)
    conn.commit()
    stock_done = False
    if config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY and config.STOCKS:
        try:
            rows = alpaca_candles(config.STOCKS, days=max(fetch_days(conn, s, "alpaca-iex", 40) for s in config.STOCKS))
            _store_candles(conn, rows)
            drop_backup_bars(conn, rows)
            db.ok(conn, "alpaca-bars")
            n_c += len(rows)
            stock_done = True
        except Exception as e:
            db.err(conn, "alpaca-bars", e)
        conn.commit()
    if not stock_done:
        for sym in config.STOCKS:
            try:
                rows = after_main_source(conn, sym, yahoo_candles(sym))
                _store_candles(conn, rows)
                db.ok(conn, "yahoo-bars")
                n_c += len(rows)
            except Exception as e:
                db.err(conn, "yahoo-bars", e)
            conn.commit()
    news_ok = False
    if config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY:
        try:
            for group in (
                config.base(),
                [s for s in config.STOCKS if s in config.ADDED],
            ):  # one call returns the newest 50: a longer list must not push out the first group's news
                if group:
                    n_n += _store_news(conn, alpaca_news(group))
                    conn.commit()
            db.ok(conn, "alpaca-news")
            news_ok = True
        except Exception as e:
            db.err(conn, "alpaca-news", e)
        conn.commit()
    if not news_ok and config.FINNHUB_API_KEY:
        try:
            now = datetime.now(timezone.utc)
            for sym in config.STOCKS:
                n_n += _store_news(conn, finnhub_company_news(sym, now - timedelta(days=2), now))
                conn.commit()
            db.ok(conn, "finnhub-news")
            news_ok = True
        except Exception as e:
            db.err(conn, "finnhub-news", e)
        conn.commit()
    if not news_ok:
        for sym in config.STOCKS:
            try:
                n_n += _store_news(conn, yahoo_rss_news(sym))
                db.ok(conn, "yahoo-rss")
            except Exception as e:
                db.err(conn, "yahoo-rss", e)
            conn.commit()
    for feed in config.GENERAL_RSS:
        try:
            n_n += _store_news(conn, crypto_rss_news(feed))
            db.ok(conn, "rss:" + feed.split("/")[2])
        except Exception as e:
            db.err(conn, "rss:" + feed.split("/")[2], e)
        conn.commit()
    refresh_earnings(conn, config.STOCKS)
    conn.commit()
    return n_c, n_n
