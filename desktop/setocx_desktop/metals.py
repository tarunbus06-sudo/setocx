"""Metals for the Markets screen, the Vault, alerts and Ask SETOCX. Not part of the engine: no ideas, no paper test, no
orders.

Two different prices, never mixed:
- FUND price: a US fund or share that follows the metal (GLD for gold). It has history, so charts and alerts use it. It
is a share price, not the price of an ounce.
- SPOT price: dollars per ounce (copper: per pound) from gold-api.com, free and without a key. Shown for information
only: it has no history here and never fires an alert.
"""

import math, time
from datetime import datetime
from tradebot import ingest
from . import vault

# symbol: (name, what the fund is, spot code, spot unit, words people say)
METALS = {
    "GLD": ("Gold", "Fund that holds gold", "XAU", "ounce", ("gold",)),
    "SLV": ("Silver", "Fund that holds silver", "XAG", "ounce", ("silver",)),
    "PPLT": ("Platinum", "Fund that holds platinum", "XPT", "ounce", ("platinum",)),
    "PALL": ("Palladium", "Fund that holds palladium", "XPD", "ounce", ("palladium",)),
    "CPER": ("Copper", "Fund of copper futures. Few trades, so prices can be old", "HG", "pound", ("copper",)),
    "DBB": (
        "Industrial metals",
        "Fund of aluminium, zinc and copper futures. Few trades, so prices can be old",
        None,
        None,
        ("industrial metals", "base metals", "aluminium", "aluminum", "zinc"),
    ),
    "LIT": ("Lithium", "Fund of lithium and battery companies, not the metal itself", None, None, ("lithium",)),
    "URA": ("Uranium", "Fund of uranium companies, not the metal itself", None, None, ("uranium",)),
    "RIO": ("Iron ore", "Rio Tinto, a large iron ore miner, not the metal itself", None, None, ("iron ore", "iron")),
}
COINS = ("PAXG-USD", "XAUT-USD")  # gold-backed coins: they count as metals in the Vault's filter
SPOT_URL = "https://api.gold-api.com/price/"
FUND_EVERY_S, SPOT_EVERY_S, SPOT_OLD_S = 600, 600, 2 * 3600
DDL = "CREATE TABLE IF NOT EXISTS spot(code TEXT PRIMARY KEY, price REAL, updated_at INTEGER, fetched_at INTEGER)"


def by_word(text):
    t = " ".join(str(text).lower().split())
    return next((s for s, m in METALS.items() if t in m[4]), None)


def _spot(code):
    j = ingest._get(SPOT_URL + code).json()
    p = float(j["price"])
    if j.get("symbol") != code or j.get("currency") != "USD" or not (math.isfinite(p) and p > 0):
        raise ValueError("unexpected spot answer")
    return p, int(datetime.fromisoformat(j["updatedAt"].replace("Z", "+00:00")).timestamp())


def refresh_spot(now=None, pause=1.2):
    """One slow request per metal, at most every 10 minutes (the service asks for no bursts)."""
    now = int(now or time.time())
    n = 0
    with vault.db() as c:
        c.execute(DDL)
        have = {r["code"]: r["fetched_at"] for r in c.execute("SELECT * FROM spot")}
    for code in [m[2] for m in METALS.values() if m[2]]:
        if now - have.get(code, 0) < SPOT_EVERY_S:
            continue
        if n:
            time.sleep(pause)
        n += 1
        try:
            p, t = _spot(code)
        except Exception:
            continue  # the last price stays, with its own time
        with vault.db(True) as c:
            c.execute("INSERT OR REPLACE INTO spot VALUES(?,?,?,?)", (code, p, min(t, now), now))
    return n


def refresh_funds(now=None):
    """Bars for the metals that are not saved in the Vault (saved ones are refreshed by the Vault itself)."""
    now = int(now or time.time())
    with vault.db() as c:
        saved = {r["symbol"] for r in c.execute("SELECT symbol FROM assets")}
        at = {r["symbol"]: r["ok_at"] or 0 for r in c.execute("SELECT * FROM fetches")}
        last = {s: c.execute("SELECT MAX(ts) FROM candles WHERE symbol=?", (s,)).fetchone()[0] for s in METALS}
    due = [s for s in METALS if s not in saved and now - at.get(s, 0) >= FUND_EVERY_S]
    if not due:
        return 0
    days = max(
        vault.FIRST_DAYS if not last[s] else max(2, min(vault.DEEP_DAYS, (now - last[s]) // 86400 + 2)) for s in due
    )
    alp = vault._alpaca_rows(due, days)
    n = 0
    for s in due:
        try:
            vault.store_rows(s, alp[s] if alp is not None and (alp.get(s) or last[s]) else vault._yahoo_rows(s))
            n += 1
        except vault.NotFound:
            vault.note_error(s, "The price source no longer lists this symbol")
        except vault.Unavailable:
            vault.note_error(s, "The price sources can't be reached")
    return n


def tick():
    refresh_funds()
    refresh_spot()


def spot(c, code, now):
    r = c.execute("SELECT * FROM spot WHERE code=?", (code,)).fetchone() if code else None
    return (
        {
            "price": r["price"],
            "updatedAt": r["updated_at"],
            "old": now - min(r["updated_at"], r["fetched_at"]) > SPOT_OLD_S,
        }
        if r
        else None
    )


def overview(now=None):
    now = int(now or time.time())
    with vault.db() as v, vault.engine() as e:
        v.execute(DDL)
        clock, health = vault._clock(now), vault._sources(e)
        out = []
        for s, (name, what, code, unit, _) in METALS.items():
            sp = spot(v, code, now)
            out.append(
                {
                    "symbol": s,
                    "name": name,
                    "what": what,
                    "assetClass": "stock",
                    **vault.quote(v, e, s, now, clock, health),
                    "spot": {**sp, "unit": unit} if sp else None,
                }
            )
        return {"metals": out, "coins": list(COINS), "spotSource": "gold-api.com"}
