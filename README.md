# SETOCX

A local research dashboard that ranks trading ideas for US stocks and crypto, and tracks them on paper.

**Paper-only, not financial advice.** SETOCX has no broker connection and no order code, so it cannot place trades. Its rules are unvalidated: the backtests so far found no edge after costs. Treat every idea as research.

## Folders
- `tradebot/`: the rules engine, backtests and paper tracking (Python). Start with `tradebot/README.md`.
- `desktop/`: the Windows app that serves the dashboard at http://127.0.0.1:8765. See `desktop/README.md`.
- `setocx/`: the dashboard pages (plain HTML, CSS and JavaScript).
- `tools/`: scripts for long downloads and one-time studies.

## Run it on Windows
1. Install Python 3.11 or newer.
2. Double-click `desktop/start-setocx.bat`. The first start installs what it needs.
3. Paste your own free market-data key in Settings.

## Keys and data
Keys are entered in Settings and kept in Windows Credential Manager. Never put them in a file here. Databases, logs and reports live in `%APPDATA%\SETOCX`, outside this folder, and `.gitignore` blocks them as well.

## Tests
```
cd tradebot && python -m pytest -q
cd desktop && PYTHONPATH=.:../tradebot python -m pytest -q tests     # use ; instead of : on Windows
```

## Third-party files
`setocx/vendor/` holds Inter and TradingView Lightweight Charts, each with its own licence file.
