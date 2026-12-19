# Runbook: real-data steps (run on the PC that has network access and the Alpaca key)

Setup: Python 3.11+ in a venv, `pip install -r requirements.txt`, `.env` next to where you run (ALPACA_KEY_ID, ALPACA_SECRET_KEY; TRADEBOT_DB must point to the app database if you use --save). Nothing here can place an order.
Use the CLI for the 2020 start. The dashboard "Run backtest" button clamps runs to 16-36 months and must not be used for this study. Rules are frozen to rules-v1.3 (see reports/preregistration_m5.md, including its addenda).

1. **Update the engine** (copy the new `tradebot/` package, `tests/` and `requirements.txt`), then `pip install -r requirements.txt` and `python -m pytest -q` (all tests must pass).
2. **Repair the old DB:** `python -m tradebot.diagnostics --db <db> --retag --invalidate "invalid: news truncated" --quick --out reports/news_funnel_old.md`
3. **Re-fetch with the fixed loader** (hours; crypto pages now skip empty windows, news is per symbol, per 90-day chunk and per alias; watch the printed WARNING lines):
   `python -m tradebot.backtest --db backtest_v2.db --fetch 2020-01-01 2026-12-19 --retag --out reports/m5_price_ref.md --price-ref --save --label "price-only reference (v1.3 sizing)"`
4. **Pre-registered spike study, run ONCE** (stocks only, Alpaca news window):
   `python -m tradebot.backtest --db backtest_v2.db --spike --news-from 2026-04-29 --classes stock --out reports/m5_spike.md --save`
5. **Exploratory news+price** (window already seen: labelled exploratory, not evidence):
   `python -m tradebot.backtest --db backtest_v2.db --news-fixed --news-from 2026-04-29 --classes stock --out reports/m5_news_exploratory.md --save --label "news+price (exploratory: seen before test, not evidence)"`
6. **Diagnostics:** `python -m tradebot.diagnostics --db backtest_v2.db --out reports/news_funnel.md`
7. Forward paper tracking runs from the live ingest cycle (news+price and spike are tracked separately; checkpoint = 200 trades AND 8 weeks).

Pass/fail is judged at p < 0.025 per test; fewer than 200 trades is INCONCLUSIVE.
