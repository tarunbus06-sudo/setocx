"""Desktop-only API routes, added on top of the engine's FastAPI app. Localhost only. No broker or order endpoints."""

import json, re, threading, time, traceback
from datetime import datetime, timedelta, timezone
import requests
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from . import analysis, deep, keystore, nim, paths, review, store, versus

router = APIRouter()
LOCAL = {"127.0.0.1", "::1", "localhost"}
ORIGIN_OK = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")
TEST_HOSTS = set()  # tests add "testclient"


def guard(request: Request):
    """Localhost client + same-machine Origin only (blocks other web pages from calling the key endpoints)."""
    h = request.client.host if request.client else None
    if h not in LOCAL and h not in TEST_HOSTS:
        raise HTTPException(403, "localhost only")
    o = request.headers.get("origin")
    if o and not ORIGIN_OK.match(o):
        raise HTTPException(403, "bad origin")


# ---------- app + keys ----------
@router.get("/api/app")
def app_info():
    st = keystore.status()
    return {
        "desktop": True,
        "version": "1.0.0",
        "keys": st,
        "ai": {"nvidia": st["nvidia"], "claude": deep.claude_path() is not None},
        "firstRun": not (st["alpaca"]),
        "paperOnly": True,
    }


class KeyBody(BaseModel):
    provider: str
    key: str | None = None
    secret: str | None = None


@router.post("/api/keys")
def save_key(b: KeyBody, request: Request):
    guard(request)
    try:
        keystore.set_(b.provider, {"key": b.key, "secret": b.secret})
        keystore.apply_to_engine()
    except keystore.KeystoreError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "keys": keystore.status()}


@router.delete("/api/keys/{provider}")
def del_key(provider: str, request: Request):
    guard(request)
    try:
        keystore.delete(provider)
        keystore.apply_to_engine()
    except keystore.KeystoreError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "keys": keystore.status()}


def _alpaca(key, secret):
    h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}  # market-data host only; no trading endpoints
    r = requests.get(
        "https://data.alpaca.markets/v2/stocks/SPY/bars",
        params={"timeframe": "1Day", "limit": 1, "feed": "iex"},
        headers=h,
        timeout=15,
    )
    if r.status_code in (401, 403):
        return {"ok": False, "message": "Alpaca rejected these keys. Check the key and secret."}
    if r.status_code != 200:
        return {"ok": False, "message": f"Alpaca answered with an error ({r.status_code}). Try again later."}
    n = requests.get("https://data.alpaca.markets/v1beta1/news", params={"limit": 1}, headers=h, timeout=15)
    return {
        "ok": True,
        "message": (
            "Alpaca market data works."
            + ("" if n.status_code == 200 else " News is not available on this plan, so Finnhub will be used for news.")
        ),
        "details": {"newsAccess": n.status_code == 200},
    }


def _finnhub(key):
    r = requests.get(
        "https://finnhub.io/api/v1/quote", params={"symbol": "AAPL"}, headers={"X-Finnhub-Token": key}, timeout=15
    )
    if r.status_code in (401, 403):
        return {"ok": False, "message": "Finnhub rejected this key."}
    if r.status_code != 200:
        return {"ok": False, "message": f"Finnhub answered with an error ({r.status_code})."}
    return {"ok": True, "message": "Finnhub works."}


@router.post("/api/keys/test")
def test_key(b: KeyBody, request: Request):
    """Tests the values typed in the form, or the saved ones if the form is empty. Never echoes a key back."""
    guard(request)
    try:
        key = (b.key or "").strip() or keystore.get(b.provider, "key")
        secret = (b.secret or "").strip() or (keystore.get(b.provider, "secret") if b.provider == "alpaca" else "")
        if not key or (b.provider == "alpaca" and not secret):
            return {"ok": False, "message": "Enter the key first."}
        if b.provider == "alpaca":
            return _alpaca(key, secret)
        if b.provider == "finnhub":
            return _finnhub(key)
        if b.provider == "nvidia":
            return nim.test(key)
    except keystore.KeystoreError as e:
        return {"ok": False, "message": str(e)}
    except requests.RequestException:
        return {"ok": False, "message": "Could not connect. Check your internet."}
    raise HTTPException(400, "unknown provider")


# ---------- AI analysis (optional; NVIDIA NIM free API and/or Claude Code on the user's subscription) ----------
@router.get("/api/ai/status")
def ai_status():
    c = store.conn()
    return {
        "label": analysis.LABEL,
        "nvidia": {
            "configured": keystore.is_set("nvidia"),
            "model": nim.get_model(c),
            "role": (
                "Basic helper: voice assistant, AI council and backup for news summaries, plus a recorded second"
                " opinion that never changes the list"
            ),
        },
        "claude": {
            "installed": deep.claude_path() is not None,
            "available": review.available(),
            "pending": analysis.pending(c, "claude"),
            "reviewedToday": review.reviewed_today(c),
            "role": "Decision-maker: verdicts, direction and evidence review",
        },
        "opusSettings": review.settings(c),
        "job": JOB,
    }


class OpusSettings(BaseModel):
    auto: bool | None = None
    everyHours: int | None = None
    dailyMax: int | None = None


@router.post("/api/ai/opus-settings")
def opus_settings(b: OpusSettings, request: Request):
    guard(request)
    c = store.conn()
    review.set_settings(c, b.auto, b.everyHours, b.dailyMax)
    return review.settings(c)


@router.get("/api/ai/models")
def ai_models():
    try:
        return {"models": nim.list_models(), "selected": nim.get_model(store.conn())}
    except analysis.AuthError as e:
        raise HTTPException(400, str(e))
    except nim.NimError as e:
        raise HTTPException(502, e.friendly)


class ModelBody(BaseModel):
    model: str


@router.post("/api/ai/model")
def ai_model(b: ModelBody, request: Request):
    guard(request)
    nim.set_model(store.conn(), b.model.strip())
    return {"ok": True}


@router.post("/api/ai/check-claude")
def ai_check_claude(request: Request):
    guard(request)
    return deep.check()


class AnalyseBody(BaseModel):
    ideaIds: list[str] | None = None


JOB = {"state": "idle", "done": 0, "total": 0, "results": [], "skipped": []}
_job_lock = threading.Lock()


def _job_worker(ids):
    c = store.conn()
    try:
        prog = lambda n, t: JOB.update(done=n, total=t)
        out = analysis.run(c, "claude", deep.MODEL, deep.analyse_one, ids, progress=prog, batch_call=deep.analyse_batch)
        store.set_setting(c, "opus_last_error", "" if out["results"] or not out["skipped"] else "error")
        JOB.update(
            state="done",
            results=[{"ideaId": r["ideaId"], "cached": r.get("cached", False)} for r in out["results"]],
            skipped=out["skipped"],
        )
    except Exception:
        JOB.update(state="done", skipped=[{"reason": "The review failed. Try again."}])
    finally:
        _job_lock.release()


@router.post("/api/ai/analyse")
def ai_analyse(b: AnalyseBody, request: Request):
    """'Review now': Opus reviews the gated ideas immediately (background job; poll /api/ai/status)."""
    guard(request)
    if not deep.claude_path():
        raise HTTPException(400, "Claude Code is not installed on this PC")
    if not _job_lock.acquire(blocking=False):
        raise HTTPException(409, "A review is already running")
    JOB.update(state="running", done=0, total=0, results=[], skipped=[])
    threading.Thread(target=_job_worker, args=(b.ideaIds,), daemon=True).start()
    return JOB


@router.get("/api/ai/analysis")
def ai_analysis(ideaId: str):
    return {"ideaId": ideaId, "items": analysis.all_for(store.conn(), ideaId)}


@router.get("/api/opus/scorecard")
def opus_scorecard():
    """Does Opus help? Forward paper results of every engine buy/sell idea, grouped by the verdict Opus gave BEFORE the
    idea filled.
    No backtest: a language model has seen historical outcomes, so replaying history would be contaminated."""
    return review.scorecard(store.conn())


@router.get("/api/opus/versus")
def opus_versus():
    """Opus vs NVIDIA on the same ideas. NVIDIA's verdicts are recorded only and never change the list."""
    return versus.scorecard()


# ---------- backtest ----------
BT = {"state": "idle", "step": "", "error": None, "startedAt": None, "finishedAt": None, "runId": None}
_bt_lock = threading.Lock()


def _bt_worker(start, end):
    from tradebot import backtest, config, db

    try:
        keystore.apply_to_engine()
        BT.update(step="Downloading price history and news (this can take several minutes)")
        bconn = db.connect(str(paths.data_dir() / "backtest.db"))
        backtest.fetch_history(bconn, start, end, setups=(config.SETUP_1H,))
        BT.update(step="Testing the rules on the history")
        res = backtest.evaluate_all(bconn, setups=(config.SETUP_1H,))
        res["isSynthetic"] = False
        rd = paths.data_dir() / "reports"
        rd.mkdir(exist_ok=True)
        backtest.write_report(str(rd / "backtest.md"), res, f"Real data {start} to {end}.")
        BT.update(
            runId=backtest.save_run(
                db.connect(), res, False, label="20-month run from the dashboard", exploratory=True
            ),
            state="done",
            step="Finished",
            finishedAt=time.time(),
        )
    except Exception as e:
        BT.update(
            state="error", step="", error=keystore.redact(f"{type(e).__name__}: {e}")[:300], finishedAt=time.time()
        )
    finally:
        _bt_lock.release()


class BtBody(BaseModel):
    months: int = 20


@router.post("/api/backtest/start")
def bt_start(b: BtBody, request: Request):
    guard(request)
    if not keystore.is_set("alpaca"):
        raise HTTPException(400, "Add your Alpaca keys in Settings first")
    from . import storage

    if BT["state"] != "running" and storage.busy():
        raise HTTPException(409, "A history download is already running. Its result will show in Analytics.")
    m = max(16, min(36, b.months))  # the test needs 12 months to tune + 3 to hold out
    if not _bt_lock.acquire(blocking=False):
        raise HTTPException(409, "A backtest is already running")
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=int(m * 30.5))
    BT.update(state="running", step="Starting", error=None, startedAt=time.time(), finishedAt=None, runId=None)
    threading.Thread(target=_bt_worker, args=(start.isoformat(), end.isoformat()), daemon=True).start()
    return BT


@router.get("/api/backtest/status")
def bt_status():
    return BT


# ---------- storage ----------
class StorageBody(BaseModel):
    auto: bool | None = None
    capMB: int | None = None
    copyTo: str | None = Field(None, max_length=300)


@router.get("/api/storage")
def storage_usage():
    from . import storage

    return storage.usage(store.conn())


@router.post("/api/storage/settings")
def storage_settings(b: StorageBody, request: Request):
    guard(request)
    from . import storage

    c = store.conn()
    storage.set_settings(c, b.auto, b.capMB)
    if b.copyTo is not None:
        try:
            storage.set_copy_folder(c, b.copyTo)
        except ValueError as e:
            raise HTTPException(400, str(e))
        storage.back_up()
        storage.second_copy(c)
        storage.restore_test(c, force=True)
    return storage.usage(c)


@router.get("/api/selfcheck")
def selfcheck():
    from . import health, uptime

    return {**health.status(), "uptime": uptime.report()}


@router.post("/api/storage/clean")
def storage_clean(request: Request):
    """'Clean now': moves finished files to the Recycle Bin."""
    guard(request)
    from . import storage

    c = store.conn()
    out = storage.clean(c)
    if out["state"] == "busy":
        raise HTTPException(409, "A history download or backtest is running. Try again when it has finished.")
    return {"result": out, "usage": storage.usage(c)}
