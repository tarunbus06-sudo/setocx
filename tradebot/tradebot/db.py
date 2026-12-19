import sqlite3, time
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS news(
  id TEXT PRIMARY KEY, source TEXT, provider_id TEXT, headline TEXT, summary TEXT, url TEXT,
  published_at INTEGER, ingested_at INTEGER, symbols TEXT, sentiment REAL, sentiment_model TEXT,
  event_type TEXT, url_hash TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS news_pub ON news(published_at);
CREATE TABLE IF NOT EXISTS candles(
  symbol TEXT, timeframe TEXT, ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL, source TEXT,
  PRIMARY KEY(symbol, timeframe, ts));
CREATE TABLE IF NOT EXISTS ideas(
  id TEXT PRIMARY KEY, symbol TEXT, asset_class TEXT, direction TEXT, score REAL,
  entry REAL, stop REAL, target REAL, risk_reward REAL, horizon TEXT,
  reasons TEXT, news_ids TEXT, features TEXT, model_version TEXT,
  created_at INTEGER, expires_at INTEGER, filled_at INTEGER,
  strategy TEXT DEFAULT 'champion', signal TEXT, hypothesis TEXT, evidence_for TEXT, evidence_against TEXT, data_as_of INTEGER, validation TEXT, risk TEXT,
  status TEXT DEFAULT 'open', exit_price REAL, closed_at INTEGER, return_pct REAL, r_multiple REAL);
CREATE INDEX IF NOT EXISTS ideas_open ON ideas(status, symbol, direction);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS earnings_cache(
  symbol TEXT PRIMARY KEY, dates TEXT, checked_at INTEGER);
CREATE TABLE IF NOT EXISTS watchlist(
  symbol TEXT PRIMARY KEY, payload TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS sim_positions(
  id TEXT PRIMARY KEY, symbol TEXT, side TEXT, qty REAL, entry_price REAL, opened_at INTEGER,
  idea_id TEXT, note TEXT, exit_price REAL, closed_at INTEGER);
CREATE TABLE IF NOT EXISTS source_health(
  name TEXT PRIMARY KEY, last_ok_at INTEGER, last_error TEXT, last_error_at INTEGER);
CREATE TABLE IF NOT EXISTS backtest_runs(
  run_id TEXT PRIMARY KEY, model_version TEXT, params TEXT, period_start INTEGER, period_end INTEGER,
  metrics TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS challenger_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, cutoff INTEGER UNIQUE, data_hash TEXT, params TEXT, metrics TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS promotions(
  cutoff INTEGER PRIMARY KEY, run_id INTEGER, promoted INTEGER, decision TEXT, created_at INTEGER);
"""

def connect(path=None):
    conn = sqlite3.connect(path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "strategy" not in {r[1] for r in conn.execute("PRAGMA table_info(ideas)")}:       # databases made before v1.3
        try:
            conn.execute("ALTER TABLE ideas ADD COLUMN strategy TEXT DEFAULT 'champion'"); conn.commit()
        except sqlite3.OperationalError:
            pass                                                                      # another connection added it first
    if conn.execute("SELECT 1 FROM ideas WHERE strategy='news+price' LIMIT 1").fetchone():   # legacy name of the live strategy; only write when needed
        conn.execute("UPDATE ideas SET strategy='champion' WHERE strategy='news+price'"); conn.commit()
    return conn

def retag_news_symbols(conn):
    """Fix stored news whose symbols used another crypto format (e.g. 'BTCUSD' -> 'BTC-USD'). Returns rows changed."""
    import json
    n = 0
    for r in conn.execute("SELECT id, symbols FROM news").fetchall():
        old = json.loads(r["symbols"])
        new = sorted({config.normalize_symbol(s) for s in old})
        if new != sorted(old):
            conn.execute("UPDATE news SET symbols=? WHERE id=?", (json.dumps(new), r["id"])); n += 1
    conn.commit()
    return n

def ok(conn, name, now=None):
    conn.execute("INSERT INTO source_health(name,last_ok_at) VALUES(?,?) "
                 "ON CONFLICT(name) DO UPDATE SET last_ok_at=excluded.last_ok_at", (name, int(now or time.time())))

def err(conn, name, e, now=None):
    msg = str(e)[:200]
    conn.execute("INSERT INTO source_health(name,last_error,last_error_at) VALUES(?,?,?) "
                 "ON CONFLICT(name) DO UPDATE SET last_error=excluded.last_error, last_error_at=excluded.last_error_at",
                 (name, msg, int(now or time.time())))
