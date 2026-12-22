"""Routes for Ask SETOCX. Read-only toward trading data: /chat reads and answers, and may return an action from the
fixed list in commands.py.
The page carries it out (a change to the Vault only after the user says Yes). The only writes here are the assistant's
own provider choice
(from Settings). No order, rule, decision or paper-test endpoints exist here."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from . import assistant, commands, gemini, keystore, routes, store

router = APIRouter()


class ChatTurn(BaseModel):
    role: str
    content: str = Field(max_length=1500)


class ChatBody(BaseModel):
    message: str = Field(max_length=assistant.MAX_Q * 2)
    history: list[ChatTurn] = []
    asset: str | None = Field(
        None, max_length=20
    )  # the one last talked about or open in Markets, for "is it going up?"
    provider: str | None = None


class ProviderBody(BaseModel):
    provider: str | None = None
    geminiModel: str | None = None


class TestBody(BaseModel):
    key: str | None = None


@router.get("/api/assistant/status")
def status():
    c = store.conn()
    s = assistant.provider_status(c)
    return {
        **s,
        "ready": assistant.ready(c),
        "label": assistant.LABEL,
        "statusLine": assistant.STATUS,
        "readOnly": True,
        "help": commands.HELP,
        "privacy": (
            "Commands, prices, alerts and the Vault list are handled on this PC. Other questions are sent with SETOCX's"
            " data, including the assets and alerts in your Vault but not your notes, to the AI provider you pick"
            " (NVIDIA or Google). On Google's free tier, prompts may be used to improve Google's products. Voice: the"
            " browser turns speech into text (Edge uses Microsoft's online speech service, Chrome uses Google's), and"
            " reads answers aloud with the voice you pick. A voice marked 'online' sends the answer text to Microsoft"
            " or Google to be spoken."
        ),
    }


@router.post("/api/assistant/provider")
def set_provider(b: ProviderBody, request: Request):
    routes.guard(request)
    c = store.conn()
    if b.provider is not None:
        if b.provider not in assistant.PROVIDERS:
            raise HTTPException(400, "unknown provider")
        store.set_setting(c, "assistant_provider", b.provider)
    if b.geminiModel is not None:
        m = b.geminiModel.strip()[:80]
        if m and not all(ch.isalnum() or ch in "-._" for ch in m):
            raise HTTPException(400, "bad model name")
        store.set_setting(c, "gemini_model", m)
    return assistant.provider_status(c)


@router.post("/api/assistant/test-gemini")
def test_gemini(b: TestBody, request: Request):
    routes.guard(request)
    try:
        key = (b.key or "").strip() or keystore.get("gemini", "key")
    except keystore.KeystoreError as e:
        return {"ok": False, "message": str(e)}
    if not key:
        return {"ok": False, "message": "Enter the key first."}
    return gemini.test(key)


@router.post("/api/assistant/chat")
def chat(b: ChatBody, request: Request):
    routes.guard(request)
    try:
        cmd = commands.parse(b.message[: assistant.MAX_Q], b.asset)
    except Exception:
        cmd = None  # a command problem never blocks a normal answer
    if cmd:
        return {
            "asOf": assistant.now_iso(),
            "label": assistant.LABEL,
            "unverified": [],
            "source": "setocx-command",
            **cmd,
        }
    try:
        return assistant.ask(b.message, [t.model_dump() for t in b.history], b.provider)
    except assistant.AssistantError as e:
        raise HTTPException(400, e.friendly)
