"""Routes for the AI council. Read-only toward ideas and trading data; the only writes are the council's own on/off and
news-provider switches."""

import json
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from . import council, keystore, routes, store

router = APIRouter()


class CouncilSettings(BaseModel):
    on: bool | None = None
    newsGemini: bool | None = None


def _status(c):
    why = council.why_inactive(c)
    return {
        "active": not why,
        "enabled": council.enabled(c),
        "why": why,
        "newsGemini": council.news_gemini_on(c),
        "geminiKey": keystore.is_set("gemini"),
        "pathVersion": council.PATH_VERSION,
        "auditEvery": council.AUDIT_EVERY,
        "lastError": store.get_setting(c, "council_last_error", ""),
        "decidedToday": council.decided_today(c),
        "dailyMax": council.DAILY_MAX,
    }


@router.get("/api/council/status")
def status():
    c = council._c()
    return _status(c)


@router.post("/api/council/settings")
def settings(b: CouncilSettings, request: Request):
    routes.guard(request)
    c = council._c()
    if b.on is not None:
        store.set_setting(c, "council_on", bool(b.on))
    if b.newsGemini is not None:
        store.set_setting(c, "news_gemini", bool(b.newsGemini))
    return _status(c)


@router.get("/api/council/idea")
def idea(ideaId: str):
    c = council._c()
    d = council.decision(c, ideaId)
    if not d:
        return {"ideaId": ideaId, "decision": None}
    j = lambda k: json.loads(d[k]) if d[k] else None
    return {
        "ideaId": ideaId,
        "decision": {
            "pathVersion": d["decision_path_version"],
            "outcome": d["outcome"],
            "split": bool(d["split"]),
            "createdAt": d["created_at"],
            "gemini": {"round1": j("gemini_r1"), "round2": j("gemini_r2")},
            "nvidia": {"round1": j("nvidia_r1"), "round2": j("nvidia_r2")},
        },
    }


@router.get("/api/council/summary")
def summary():
    return council.summary(council._c())
