"""Routes for the Vault (saved assets, notes, collections, alerts). Localhost only. No broker, no orders."""

import functools
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from . import metals, routes, vault

router = APIRouter(prefix="/api/vault", dependencies=[Depends(routes.guard)])
Name = Annotated[str, Field(min_length=1, max_length=vault.NAME_MAX)]
Note = Annotated[str, Field(max_length=vault.NOTE_MAX)]
Kind = Literal["collections", "folders"]


def friendly(fn):
    @functools.wraps(fn)
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except vault.VaultError as e:
            raise HTTPException(e.code, e.message)

    return wrap


class NewAsset(BaseModel):
    symbol: Annotated[str, Field(min_length=1, max_length=20)]
    assetClass: Literal["stock", "crypto"]
    collectionId: str | None = None


class AssetPatch(BaseModel):
    starred: bool | None = None
    note: Note | None = None
    collections: Annotated[list[str], Field(max_length=vault.MAX_GROUPS)] | None = None


class NewAlert(BaseModel):
    symbol: str
    op: Literal["above", "below"]
    price: float  # limits are checked in vault.add_alert (a NaN cannot be echoed back in a 422)


class Switch(BaseModel):
    enabled: bool


class NoteBody(BaseModel):
    text: Note


class Group(BaseModel):
    name: Name
    folderId: str | None = None


class GroupPatch(BaseModel):
    name: Name | None = None
    folderId: str | None = None


@router.get("")
@friendly
def get_vault():
    return vault.overview()


@router.get("/metals")
@friendly
def get_metals():
    return metals.overview()


@router.get("/prices/{symbol}")
@friendly
def prices(symbol: str, tf: str = "1h", range: str = "1w"):
    return vault.prices(symbol.upper(), tf, range)


@router.post("/assets")
@friendly
def add(b: NewAsset):
    return {"symbol": vault.add(b.symbol, b.assetClass, b.collectionId)}


@router.patch("/assets/{symbol}")
@friendly
def patch(symbol: str, b: AssetPatch):
    vault.update(symbol.upper(), b.starred, b.note, b.collections)
    return {"ok": True}


@router.delete("/assets/{symbol}")
@friendly
def remove(symbol: str):
    vault.remove(symbol.upper())
    return {"ok": True}


@router.put("/note")
@friendly
def note(b: NoteBody):
    vault.set_note(b.text)
    return {"ok": True}


@router.post("/alerts")
@friendly
def add_alert(b: NewAlert):
    return {"id": vault.add_alert(b.symbol.upper(), b.op, b.price)}


@router.post("/alerts/seen")
@friendly
def seen():
    vault.mark_seen()
    return {"ok": True}


@router.patch("/alerts/{aid}")
@friendly
def switch(aid: str, b: Switch):
    vault.switch_alert(aid, b.enabled)
    return {"ok": True}


@router.delete("/alerts/{aid}")
@friendly
def del_alert(aid: str):
    vault.delete_alert(aid)
    return {"ok": True}


@router.post("/{kind}")
@friendly
def new_group(kind: Kind, b: Group):
    return {"id": vault.create_group(kind, b.name, b.folderId)}


@router.patch("/{kind}/{gid}")
@friendly
def edit_group(kind: Kind, gid: str, b: GroupPatch):
    vault.update_group(kind, gid, b.name, b.folderId, "folderId" in b.model_fields_set)
    return {"ok": True}


@router.delete("/{kind}/{gid}")
@friendly
def del_group(kind: Kind, gid: str):
    vault.delete_group(kind, gid)
    return {"ok": True}
