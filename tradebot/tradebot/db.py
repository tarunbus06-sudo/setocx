import sqlite3, time
from . import config

# The one test for "this idea may count": not made from frozen prices (rule DQ-1) and not from before the live/backtest parity fix.
# Used by every count, result and limit, and by the duplicate check, so an idea that never counts can never block one that does.
COUNTABLE = "COALESCE(pre_parity,0)=0 AND COALESCE(data_fault,0)=0"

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
  strategy TEXT DEFAULT 'champion', signal TEXT, hypothesis TEXT, evidence_for TEXT, evidence_against TEXT, data_as_of INTEGER, validation TEXT, risk TEXT, p_take REAL, ml_kept INTEGER,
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
  id INTEGER PRIMARY KEY AUTOINCREMENT, cutoff INTEGER, data_hash TEXT, params TEXT, metrics TEXT, created_at INTEGER,
  kind TEXT NOT NULL DEFAULT 'param', UNIQUE(cutoff, kind));
CREATE TABLE IF NOT EXISTS promotions(
  cutoff INTEGER, kind TEXT NOT NULL DEFAULT 'param', run_id INTEGER, promoted INTEGER, decision TEXT, created_at INTEGER, PRIMARY KEY(cutoff, kind));
CREATE TABLE IF NOT EXISTS ml_models(
  cutoff INTEGER PRIMARY KEY, version TEXT, features_hash TEXT, data_hash TEXT, threshold REAL, model TEXT, calibrator TEXT, meta TEXT, created_at INTEGER);
"""

def _cols(conn, table):
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]

def _needs_migration(conn):
    ideas = _cols(conn, "ideas")
    return any(c not in ideas for c in ("strategy", "p_take", "ml_kept", "pre_parity", "data_fault")) or "kind" not in _cols(conn, "challenger_runs") or "kind" not in _cols(conn, "promotions") \
        or conn.execute("SELECT 1 FROM ideas WHERE strategy='news+price' LIMIT 1").fetchone() is not None

def _migrate(conn):
    """Idempotent upgrades for databases created by earlier versions. One locked transaction: several connections may open an old database at
    once, and a crash half way must not lose rows. Nothing is written when there is nothing to upgrade."""
    if not _needs_migration(conn):
        return
    conn.commit(); conn.execute("BEGIN IMMEDIATE")
    try:
        for col, typ in (("strategy", "TEXT DEFAULT 'champion'"), ("p_take", "REAL"), ("ml_kept", "INTEGER")):      # no strategy column before v1.3
            if col not in _cols(conn, "ideas"):
                conn.execute(f"ALTER TABLE ideas ADD COLUMN {col} {typ}")
        if "pre_parity" not in _cols(conn, "ideas"):           # ideas that exist when this column is first added were stopped with a short-history daily ATR: not evidence
            conn.execute("ALTER TABLE ideas ADD COLUMN pre_parity INTEGER DEFAULT 0")
            conn.execute("UPDATE ideas SET pre_parity=1")
        if "data_fault" not in _cols(conn, "ideas"):           # rule DQ-1: ideas made from frozen exchange prices never count
            conn.execute("ALTER TABLE ideas ADD COLUMN data_fault INTEGER DEFAULT 0")
            from . import dq; dq.tag_faults(conn)
        if "kind" not in _cols(conn, "challenger_runs"):       # (cutoff) was unique; now (cutoff, kind) so two challengers can run each Sunday
            conn.execute("ALTER TABLE challenger_runs RENAME TO challenger_runs_old")
            conn.execute("CREATE TABLE challenger_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, cutoff INTEGER, data_hash TEXT, params TEXT, metrics TEXT, created_at INTEGER, "
                         "kind TEXT NOT NULL DEFAULT 'param', UNIQUE(cutoff, kind))")
            conn.execute("INSERT INTO challenger_runs(id,cutoff,data_hash,params,metrics,created_at) SELECT id,cutoff,data_hash,params,metrics,created_at FROM challenger_runs_old")
            conn.execute("DROP TABLE challenger_runs_old")
        if "kind" not in _cols(conn, "promotions"):
            conn.execute("ALTER TABLE promotions RENAME TO promotions_old")
            conn.execute("CREATE TABLE promotions(cutoff INTEGER, kind TEXT NOT NULL DEFAULT 'param', run_id INTEGER, promoted INTEGER, decision TEXT, created_at INTEGER, "
                         "PRIMARY KEY(cutoff, kind))")
            conn.execute("INSERT INTO promotions(cutoff,run_id,promoted,decision,created_at) SELECT cutoff,run_id,promoted,decision,created_at FROM promotions_old")
            conn.execute("DROP TABLE promotions_old")
        conn.execute("UPDATE ideas SET strategy='champion' WHERE strategy='news+price'")                             # legacy name of the live strategy
        conn.commit()
    except BaseException:
        conn.rollback(); raise

def connect(path=None):
    conn = sqlite3.connect(path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    from . import dq
    conn.executescript(SCHEMA + dq.DDL)
    _migrate(conn)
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
