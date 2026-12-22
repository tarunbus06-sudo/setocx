import pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in (ROOT / "tradebot", ROOT / "desktop", ROOT / "tradebot" / "tests"):
    sys.path.insert(0, str(p))

import pytest


@pytest.fixture(autouse=True)
def no_price_websites(monkeypatch):
    """The paper account's own thread reads price gaps and the pound rate. Never in a test."""
    from setocx_desktop import truecost

    monkeypatch.setattr(truecost, "coin_quote", lambda s: (100.0, 100.1, "test"))
    monkeypatch.setattr(truecost, "stock_quotes", lambda s: {})
    monkeypatch.setattr(truecost, "fx_bars", lambda: [])
