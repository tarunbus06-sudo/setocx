"""Google AI Studio (Gemini) REST client. Optional provider: the user may add a key in Settings (stored in Windows
Credential Manager).
Free-tier note: Google may use prompts and answers sent on the free tier to improve its products, so only send what you
are happy to share.
Shared by the Ask SETOCX assistant (and later the news helper). Plain text in, plain text out: no tools, no function
calling.
"""

import threading, time
import requests
from . import keystore

BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.5-flash-lite"  # Google's named replacement for gemini-2.5-flash (retired December 2026)
MIN_GAP = 4.5  # free tier is roughly 15 requests/minute for Flash models; stay under it
MAX_TRIES = 3
_lock = threading.Lock()
_last = [0.0]


class GeminiError(Exception):
    def __init__(self, friendly):
        super().__init__(friendly)
        self.friendly = friendly


class GeminiAuthError(GeminiError):
    pass


def _wait():
    with _lock:
        d = _last[0] + MIN_GAP - time.monotonic()
        if d > 0:
            time.sleep(d)
        _last[0] = time.monotonic()


def test(key):
    """Used by the Test button: lists models with the given key. Uses no tokens."""
    try:
        r = requests.get(BASE + "/models", headers={"x-goog-api-key": key}, params={"pageSize": 1}, timeout=20)
    except requests.RequestException:
        return {"ok": False, "message": "Could not reach Google. Check your internet."}
    if r.status_code in (400, 401, 403):
        return {"ok": False, "message": "Google rejected this key. Make a new one at aistudio.google.com."}
    if r.status_code != 200:
        return {"ok": False, "message": f"Google answered with an error ({r.status_code})."}
    return {
        "ok": True,
        "message": (
            "Gemini key works. Note: on Google's free tier, what you send may be used to improve Google's products."
        ),
    }


def generate(system, messages, model=None, max_tokens=900, temperature=0.2, timeout=60, json_mode=False):
    """messages: [{"role": "user"|"assistant", "content": str}]. Returns the reply text."""
    key = keystore.get("gemini", "key")
    if not key:
        raise GeminiAuthError("Add your Google AI Studio key in Settings first")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in messages
        ],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            **({"responseMimeType": "application/json"} if json_mode else {}),
        },
    }
    url = f"{BASE}/models/{model or DEFAULT_MODEL}:generateContent"
    delay = 3.0
    for attempt in range(MAX_TRIES):
        _wait()
        try:
            r = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
        except requests.RequestException:
            if attempt == MAX_TRIES - 1:
                raise GeminiError("Could not reach Google. Check your internet.")
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code in (401, 403) or (r.status_code == 400 and "API key" in r.text[:400]):
            raise GeminiAuthError("Google rejected your key. Check it in Settings.")
        if r.status_code == 429 or r.status_code >= 500:
            if attempt == MAX_TRIES - 1:
                raise GeminiError("Google is busy or the free limit was reached. Try again in a minute.")
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 404:
            raise GeminiError("That Gemini model is not available. Pick another in Settings.")
        if r.status_code != 200:
            raise GeminiError(f"Google returned an error ({r.status_code}).")
        data = r.json()
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise GeminiError("Gemini gave an empty answer. Try again.")
        return text
