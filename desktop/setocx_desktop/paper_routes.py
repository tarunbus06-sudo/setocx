"""Routes for Today, the £10,000 paper account, forecasts and the hand-kept log of real trades. Localhost only. No
broker, no orders."""

import functools, os, threading, time
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from . import autostart, bookdb, forecast, paperbook, paths, routes, timemachine, today, tradenotes, vault

router = APIRouter(prefix="/api", dependencies=[Depends(routes.guard)])
Text = Annotated[str, Field(max_length=2000)]


def friendly(fn):
    @functools.wraps(fn)
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except (paperbook.BookError, vault.VaultError, timemachine.PracticeError) as e:
            raise HTTPException(e.code, e.message)

    return wrap


def notes():
    """Writes the Obsidian notes right after a change, without making the page wait. A problem is shown on the My trades
    screen."""

    def run():
        try:
            tradenotes.sync()
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


class Decide(BaseModel):
    ideaId: Annotated[str, Field(min_length=1, max_length=80)]
    action: Literal["paper", "skip"]
    reason: Annotated[str, Field(max_length=300)] = ""


class RealTrade(BaseModel):
    symbol: Annotated[str, Field(min_length=1, max_length=20)]
    assetClass: Literal["stock", "crypto"]
    direction: Literal["long", "short"]
    openedOn: Annotated[str, Field(max_length=10)]
    entry: float
    amount: float
    stop: float | None = None
    exit: float | None = None
    closedOn: Annotated[str, Field(max_length=10)] | None = None
    fees: float = 0.0
    reason: Text = ""
    lesson: Text = ""


class CloseReal(BaseModel):
    exit: float
    closedOn: Annotated[str, Field(max_length=10)]
    fees: float = 0.0
    lesson: Text = ""


@router.get("/today")
@friendly
def get_today():
    return today.overview()


@router.get("/paper")
@friendly
def get_paper():
    return paperbook.overview()


@router.get("/training")
@friendly
def get_training():
    return timemachine.overview()


@router.get("/training/practice")
@friendly
def get_question(event: Annotated[str, Field(max_length=20)] | None = None):
    return timemachine.question(event)


class Answer(BaseModel):
    action: Literal["paper", "skip"]


@router.post("/training/practice/{i}")
@friendly
def post_answer(i: str, b: Answer):
    return timemachine.answer(i, b.action)


class Switch(BaseModel):
    on: bool


@router.post("/paper/autopilot")
@friendly
def set_autopilot(b: Switch):
    with bookdb.db(True) as c:
        bookdb.put(c, "autopilot", b.on)
    return {"on": b.on}


@router.get("/autostart")
def get_autostart():
    return autostart.status()


@router.post("/autostart")
def set_autostart(b: Switch):
    try:
        return autostart.turn(b.on)
    except autostart.AutostartError as e:
        raise HTTPException(400, str(e))


def _exit():
    time.sleep(0.7)
    os._exit(0)


@router.post("/quit")
def quit_app():
    """SETOCX can run without a window, so it needs a way to be stopped."""
    (paths.data_dir() / "closed-on-purpose").write_text(
        "Closed by the person. Opening SETOCX removes this file.", encoding="utf-8"
    )  # or the Windows task would open it again (see watch.pyw)
    threading.Thread(target=_exit, daemon=True).start()
    return {"ok": True}


@router.post("/paper/decisions")
@friendly
def decide(b: Decide):
    i = today.decide(b.ideaId, b.action, b.reason)
    notes()
    return {"id": i}


@router.delete("/paper/decisions/{i}")
@friendly
def undo(i: str):
    paperbook.undo(i)
    notes()
    return {"ok": True}


@router.post("/paper/real")
@friendly
def add_real(b: RealTrade):
    i = paperbook.add_real(
        b.symbol,
        b.assetClass,
        b.direction,
        b.openedOn,
        b.entry,
        b.amount,
        b.stop,
        b.exit,
        b.closedOn,
        b.fees,
        b.reason,
        b.lesson,
    )
    notes()
    return {"id": i}


@router.post("/paper/real/{i}/close")
@friendly
def close_real(i: str, b: CloseReal):
    paperbook.close_real(i, b.exit, b.closedOn, b.fees, b.lesson)
    notes()
    return {"ok": True}


@router.delete("/paper/real/{i}")
@friendly
def delete_real(i: str):
    paperbook.delete_real(i)
    notes()
    return {"ok": True}


@router.post("/paper/open-notes")
@friendly
def open_notes():
    """Opens the notes folder in Windows Explorer. The path is SETOCX's own setting, never taken from the request."""
    p = paths.memory_dir()
    if not p.is_dir():
        raise HTTPException(404, "The notes folder is not there yet. It appears within a minute.")
    if hasattr(os, "startfile"):
        os.startfile(str(p))
    return {"path": str(p)}


@router.get("/forecast/{symbol}")
@friendly
def get_forecast(symbol: str, h: Literal["1d", "1w"] = "1d"):
    s = symbol.upper()
    if not vault.in_engine(s):
        with vault.db() as c:
            if not c.execute("SELECT 1 FROM assets WHERE symbol=?", (s,)).fetchone():
                raise HTTPException(404, "Add this asset to your Vault first")
    return forecast.ask(s, h)
