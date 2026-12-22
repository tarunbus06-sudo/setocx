"""Runs reports/RUNBOOK_m5.md in the background. API keys are read from Windows Credential Manager into memory only.
Log: %APPDATA%/SETOCX/reports/m5.log. Final state: m5_status.json. The one-time spike study is held back if news
coverage has gaps.
"""

import ctypes, json, os, pathlib, re, sqlite3, sys, time, traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "desktop"), str(ROOT / "tradebot")]
from setocx_desktop import keystore, paths, single, storage

HOME = paths.data_dir()
REP = HOME / "reports"
REP.mkdir(exist_ok=True)
STATUS = REP / "m5_status.json"


class Log:
    def __init__(self, f):
        self.f = f

    def write(self, t):
        self.f.write(keystore.redact(t))
        self.f.flush()
        return len(t)

    def flush(self):
        self.f.flush()


def status(**k):
    STATUS.write_text(json.dumps({"at": int(time.time()), "pid": os.getpid(), **k}), encoding="utf-8")


def call(mod, *args):
    print(f"[{time.strftime('%H:%M:%S')}] {mod.__name__} {' '.join(args)}")
    sys.argv = [mod.__name__, *args]
    mod.main()


NEWS_FROM = "2026-04-29"  # first day of Alpaca news for this account (RUNBOOK_m5.md)
OK_WARNING = re.compile(
    r"no price data before|: fewer than \d+ items in 1 month\(s\): 2026-04=[1-9]\d*$"
)  # known limits: start of prices, 2 news days in April


def main():
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # keep the PC awake only while this runs
    from datetime import datetime, timezone
    from tradebot import backtest, config, db, diagnostics

    app_db, v2 = HOME / "setocx.db", HOME / "backtest_v2.db"
    status(state="running", step="backup")
    bak = ROOT / "backup" / "setocx-before-v13.db"
    if not bak.exists():
        a, b = sqlite3.connect(app_db), sqlite3.connect(bak)
        a.backup(b)
        a.close()
        b.close()
        c = db.connect(str(app_db))
        print("app db retagged:", db.retag_news_symbols(c))
        c.close()
    keystore.apply_to_engine()
    if not (config.ALPACA_KEY_ID and config.ALPACA_SECRET_KEY):
        raise RuntimeError("Alpaca keys are not saved")
    config.DB_PATH = str(app_db)  # --save writes to the app database
    ref, spike, news = REP / "m5_price_ref.md", REP / "m5_spike.md", REP / "m5_news_exploratory.md"
    if not ref.exists():
        status(state="running", step="fetch and price reference")
        call(
            backtest,
            "--db",
            str(v2),
            "--fetch",
            "2020-01-01",
            "2026-12-19",
            "--retag",
            "--out",
            str(ref),
            "--price-ref",
            "--save",
            "--label",
            "price-only reference (v1.3 sizing)",
        )
    c = db.connect(str(v2))
    since = int(datetime.fromisoformat(NEWS_FROM).replace(tzinfo=timezone.utc).timestamp())
    warns = diagnostics.coverage_warnings(c, since=since, classes=("stock",))
    c.close()
    bad = [w for w in warns if not OK_WARNING.search(w)]
    print("coverage warnings:", warns, "| blocking:", bad)
    if bad:
        held = "held: news coverage gaps"
    elif spike.exists():
        held = "already run, not repeated"
    else:
        status(state="running", step="spike study")
        call(
            backtest,
            "--db",
            str(v2),
            "--spike",
            "--news-from",
            NEWS_FROM,
            "--classes",
            "stock",
            "--out",
            str(spike),
            "--save",
        )
        held = "run"
    if not bad and not news.exists():
        status(state="running", step="exploratory news run")
        call(
            backtest,
            "--db",
            str(v2),
            "--news-fixed",
            "--news-from",
            NEWS_FROM,
            "--classes",
            "stock",
            "--out",
            str(news),
            "--save",
            "--label",
            "news+price (exploratory: seen before test, not evidence)",
        )
    status(state="running", step="diagnostics")
    call(diagnostics, "--db", str(v2), "--out", str(REP / "news_funnel.md"))
    status(state="done", spike=held, warnings=warns, blocking=bad)


if __name__ == "__main__":
    if not single.acquire("download") or storage.busy():
        sys.exit(0)  # a download is already running
    with open(REP / "m5.log", "a", encoding="utf-8") as f:
        sys.stdout = sys.stderr = Log(f)
        try:
            main()
            print("finished")
        except BaseException as e:
            traceback.print_exc()
            status(state="error", error=keystore.redact(f"{type(e).__name__}: {e}")[:400])
