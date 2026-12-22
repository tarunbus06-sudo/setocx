"""Rule-based news category (v1): first matching rule wins."""

import re

RULES = [
    ("earnings", r"\b(earnings|eps|quarterly|guidance|revenue|profit|q[1-4]|beats?|misses)\b"),
    ("deal", r"\b(acquire[sd]?|acquisition|merger|buyout|takeover|stake|partnership|deal)\b"),
    (
        "regulation",
        r"\b(sec|regulat\w*|lawsuit|sues?|antitrust|probe|ban|ruling|court|fine[sd]?|etf approval|approval)\b",
    ),
    (
        "macro",
        (
            r"\b(fed|fomc|inflation|cpi|rate cuts?|rate hikes?|interest"
            r" rates?|jobs|payrolls|gdp|tariffs?|treasury|recession)\b"
        ),
    ),
    ("product", r"\b(launch\w*|unveil\w*|releases?|new product|chip|iphone|model|upgrade)\b"),
    ("crypto", r"\b(bitcoin|btc|ethereum|ether|crypto\w*|blockchain|token|defi|solana|stablecoin)\b"),
]
_COMPILED = [(c, re.compile(p, re.I)) for c, p in RULES]


def category(headline, tickers=()):
    for cat, rx in _COMPILED:
        if rx.search(headline or ""):
            return cat
    return "crypto" if any(t.endswith("-USD") for t in tickers) else "other"
