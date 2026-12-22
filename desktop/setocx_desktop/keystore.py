"""API keys live in the OS credential store (Windows Credential Manager) via `keyring`.
Never written to files, never logged, never returned by the API (only 'is set' flags)."""

import re
import keyring
from keyring.errors import KeyringError

SERVICE = "SETOCX"
FIELDS = {"alpaca": ("key", "secret"), "finnhub": ("key",), "nvidia": ("key",), "gemini": ("key",)}


class KeystoreError(Exception):
    pass


def _name(provider, field):
    return f"{provider}.{field}"


def _check(provider):
    if provider not in FIELDS:
        raise KeystoreError("unknown provider")


def get(provider, field="key"):
    _check(provider)
    try:
        return keyring.get_password(SERVICE, _name(provider, field)) or ""
    except KeyringError as e:
        raise KeystoreError("Secure key storage is not available on this PC") from e


def set_(provider, values: dict):
    _check(provider)
    for f in FIELDS[provider]:
        v = (values.get(f) or "").strip()
        if not v:
            raise KeystoreError(f"Missing {f}")
        if len(v) > 300 or re.search(r"\s", v):
            raise KeystoreError(f"The {f} does not look right (no spaces allowed)")
    try:
        for f in FIELDS[provider]:
            keyring.set_password(SERVICE, _name(provider, f), values[f].strip())
    except KeyringError as e:
        raise KeystoreError("Secure key storage is not available on this PC") from e


def delete(provider):
    _check(provider)
    for f in FIELDS[provider]:
        try:
            keyring.delete_password(SERVICE, _name(provider, f))
        except KeyringError:
            pass


def is_set(provider):
    try:
        return all(get(provider, f) for f in FIELDS[provider])
    except KeystoreError:
        return False


def status():
    return {p: is_set(p) for p in FIELDS}


def all_secrets():
    out = []
    for p, fs in FIELDS.items():
        for f in fs:
            try:
                v = get(p, f)
            except KeystoreError:
                v = ""
            if v:
                out.append(v)
    return out


def redact(text, extra=()):
    """Remove any stored secret from text before it is shown or logged."""
    s = str(text)
    for v in list(all_secrets()) + list(extra):
        if v and len(v) >= 6:
            s = s.replace(v, "***")
    return s


def apply_to_engine():
    """Load stored keys into the engine's config (in memory only; nothing is put in env vars or files)."""
    from tradebot import config

    config.ALPACA_KEY_ID = get("alpaca", "key")
    config.ALPACA_SECRET_KEY = get("alpaca", "secret")
    config.FINNHUB_API_KEY = get("finnhub", "key")
