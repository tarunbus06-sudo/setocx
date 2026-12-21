"""paper.db: the user's £10,000 paper account, skipped ideas, real trades logged by hand, and every forecast with its score.

Like the Vault it is a separate file. The engine's database is only ever opened READ-ONLY from these modules, so nothing here can change ideas, the paper test or the
engine's learning. Nothing here can place an order."""
import contextlib, json, sqlite3, time
from . import paths

DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY, action TEXT, kind TEXT, idea_id TEXT, symbol TEXT, asset_class TEXT, direction TEXT, entry REAL, stop REAL, target REAL,
  created_at INTEGER, expires_at INTEGER, reason TEXT, idea TEXT, opinions TEXT, status TEXT DEFAULT 'open', filled_at INTEGER, fill REAL, fill_stop REAL, fill_target REAL,
  exit_price REAL, closed_at INTEGER, return_pct REAL, r_multiple REAL);
CREATE TABLE IF NOT EXISTS real_trades(id TEXT PRIMARY KEY, symbol TEXT, asset_class TEXT, direction TEXT, opened_at INTEGER, closed_at INTEGER, entry REAL, exit_price REAL, stop REAL,
  amount REAL, fees REAL, reason TEXT, lesson TEXT, logged_at INTEGER, done_at INTEGER);
CREATE TABLE IF NOT EXISTS forecasts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, symbol TEXT, asset_class TEXT, horizon TEXT, model TEXT, shown INTEGER, version TEXT, issued_at INTEGER,
  slot INTEGER, price REAL, price_at INTEGER, ends_at INTEGER, p_up REAL, call TEXT, end_price REAL, outcome TEXT, correct INTEGER, scored_at INTEGER,
  UNIQUE(kind, symbol, horizon, model, slot));
CREATE INDEX IF NOT EXISTS forecasts_open ON forecasts(outcome, ends_at);
"""

@contextlib.contextmanager
def db(write=False):
    """write=True is one short locked transaction."""
    c = sqlite3.connect(str(paths.data_dir() / "paper.db"), timeout=30); c.row_factory = sqlite3.Row
    try:
        c.executescript(DDL)
        if write: c.execute("BEGIN IMMEDIATE")
        yield c
        if write: c.commit()
    except BaseException:
        c.rollback(); raise
    finally:
        c.close()

def get(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default

def put(c, k, v): c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v)))

def autopilot(c): return bool(get(c, "autopilot", True))

def start(now=None):
    """When the paper account began: the first time SETOCX ran with it."""
    with db() as c: t = get(c, "start_at")
    if t is None:
        with db(True) as c:
            t = get(c, "start_at") or int(now or time.time()); put(c, "start_at", t)
    return t
