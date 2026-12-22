"""Closes ideas made under older rules. They get no result, so they never enter performance or the forward count."""

import pathlib, sqlite3, sys, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "desktop"), str(ROOT / "tradebot")]
from setocx_desktop import paths
from tradebot import config

p = paths.data_dir() / "setocx.db"
log = ROOT / "backup" / "retire.log"
try:
    c = sqlite3.connect(p, timeout=60)
    b = sqlite3.connect(ROOT / "backup" / "setocx-before-retire.db")
    c.backup(b)
    b.close()
    old = c.execute(
        "SELECT id, symbol, model_version FROM ideas WHERE status='open' AND model_version LIKE 'rules-v1.2%'"
    ).fetchall()
    c.executemany(
        "UPDATE ideas SET status='retired (old rules)', closed_at=? WHERE id=?", [(int(time.time()), o[0]) for o in old]
    )
    c.commit()
    log.write_text(
        f"retired {old}\nnow"
        f" {c.execute('SELECT symbol, model_version, status, return_pct, r_multiple FROM ideas').fetchall()}\n"
    )
except Exception as e:
    log.write_text(f"ERROR {e}")
