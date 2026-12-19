# tradebot backend (advisory only, no order execution)

Ingests free news + price data, scores sentiment, computes technicals, ranks trade ideas
(ticker, direction, confidence, entry/stop/target, reasons, timestamp) and logs them for paper-trade accuracy tracking.
**It never places orders.** You trade manually.

## Run
    python -m venv .venv && . .venv/bin/activate   # needed: `ta` fails to build outside a venv on py3.13
    pip install -r requirements.txt
    python -m tradebot.cli run          # one ingest+rank+settle cycle
    python -m tradebot.cli loop --every 900
    python -m tradebot.cli stats        # paper-trade accuracy
    uvicorn tradebot.api:app --reload   # API for the dashboard
    pytest

> **Run the API on localhost only. Never put it behind a public reverse proxy or tunnel.** The localhost lock on POST endpoints relies on `request.client.host`, which a proxy would make look local.

## API v2 (SETOCX, SPEC 4b). Dashboard uses /api/feed
- GET /api/feed (ideas buy/sell, watchlist, markets, marketStatus, news, trackRecord, sources)
- GET /api/health, /api/ideas/{id}, /api/symbols, /api/prices/{symbol}?tf=&range=, /api/news?symbol=&category=&limit=, /api/analytics, /api/settings
- GET /api/sim/positions, /api/sim/account. POST /api/sim/positions and /api/sim/positions/{id}/close: virtual money, localhost only.
- POST /api/admin/refresh: localhost only. CORS allows localhost origins only.
- Nothing talks to a broker. US market status is computed locally (exchange_calendars).

## Sources
Crypto candles: ccxt public OHLCV, Coinbase then Kraken (no keys). Stocks: alpaca-py data clients only (ALPACA_KEY_ID/ALPACA_SECRET_KEY, market data), Yahoo fallback.
News: Alpaca/Benzinga with key, else Yahoo RSS; plus CoinDesk/Cointelegraph RSS (whole-word tagging, undated items dropped).
Alpaca free-plan news access is UNVERIFIED until tested with a real key.

## Rules
News must exist and agree with price direction; stale symbols (last bar > 3 bars old) are skipped; one open idea per symbol+direction.
Setup: 1h signals, stop 1.5 x daily ATR, 2R target, horizon 1-5 days stocks / 1-3 days crypto; ideas with round-trip cost above 0.15R are skipped. A fill happens at the next bar open; gaps exit at the open.
Signals: buy/sell = all gates pass (clear price trend, agreeing news, cost ok); watch = exactly one gate fails (not paper-tracked). validation stays `unvalidated` until a real M4 run passes.
Paper P&L is net of costs (5 bps/side stocks, 15 bps/side crypto, +5 bps stop slippage); avgR reported.

## Notes
- Weights in ranker.py are untuned guesses. Use /stats after a few weeks of paper trades before trusting confidence numbers.
- Headline sentiment (VADER + finance lexicon) is crude; upgrade path: FinBERT.

- Earnings: with FINNHUB_API_KEY, stock ideas get `risk.earningsInWindow` true/false from Finnhub's earnings calendar (cached 12h); crypto stays null. Simulator P&L uses the same per-side costs as paper.

## Backtest and diagnostics (see reports/RUNBOOK_m5.md and reports/preregistration_m5.md)
- Sizing (rules-v1.3): stop 1.0 x daily ATR, target min(2R, 1 x daily ATR x sqrt(horizon days)); actual R:R is stored per idea.
- Data guards: alpaca-py `limit` is a TOTAL cap, so history is fetched per symbol/chunk with limit=None; crypto symbols are normalised (BTCUSD -> BTC-USD); every fetch ends with a coverage check (0 items in a symbol-month, or under 20/month for liquid names, prints a WARNING and shows in the report header and /api/analytics `dataWarnings`).
- Invalidate a bad run: `python -m tradebot.diagnostics --db X --invalidate "reason"`; Analytics ignores invalid runs.

## Champion vs challenger (weekly learning loop)
Spec: `/mnt/project-files/trade-bot/CHAMPION_CHALLENGER.md` (frozen). Code: `tradebot/learn.py`. Paper only.
- `python -m tradebot.cli learn` runs the weekly job by hand (also runs inside `cli loop`; the HTTP refresh starts it in a background thread). Due cutoffs = every Sunday 00:00 UTC not yet run, oldest first (catch-up).
- Tables: `challenger_runs` (cutoff, data hash, params, metrics), `promotions` (every a-d number, promoted or not). Champion history and shadows live in `meta`.
- Ideas carry `strategy` = champion | challenger | spike | all_candidates and a `model_version`. Only `champion` shows on the dashboard and in the track record.
- `/api/analytics` adds `challenger`, `promotions`, `systemRecord`, `allCandidates`; `paperProgress.champion` is the stop-rule progress (`news+price` kept as an alias).
- Amendment 1: the walk-forward uses an expanding tune window from the first headline (min 3 months, min 100 trades per pick, test 1 month at a time). `challenger.evidence.label` shows "Challenger: collecting evidence (N/200 OOS trades)".
- The Opus-confirmed subset is joined in the desktop layer (`review.opus_confirmed_ids`, registered via `learn.set_opus_provider`) and reported in `systemRecord.opusConfirmedSubset` and `paperProgress.opusConfirmed`. The stop rule needs both records to fail.
- DB snapshots go to `snapshots/` beside the DB (last 8 kept).

## ML meta-label challenger (Amendment 2)
`tradebot/learn_ml.py` + `tradebot/guardrails.py`. One LightGBM filter ("take or skip") over the v1.3 PRICE-ONLY candidate stream, 14 frozen price features (`FEATURES_HASH`), no news features. CPU only (`lightgbm`, `scikit-learn`).
- Purged + embargoed (7 days) expanding walk-forward from 2020, test 1 month, min 12 months of training data. Calibration (isotonic, Platt below 500 rows) and the margin m {0, 0.05, 0.10} (Amendment 3: take a candidate if p > (1 + costR + m)/(1 + RR), per candidate) use only a held-out block of the training window.
- Weekly (after the param challenger): `challenger_runs(kind='ml')`, model text in `ml_models`, decision in `promotions(kind='ml')`. Rules a' (vs the unfiltered price-only base), b, c, d, e with p < 0.025.
- Shadow: every price-only candidate is saved as `ml_candidates` (with `p_take` and whether it was kept); kept ones also as `challenger_ml` (paper only). `guardrails.py` (cost gate 0.15R, max 5/day, stop required, kill switch at rolling-20 avgR < -0.5R) overrides any model output.
- If promoted: champion `rules-v1.4-ml` (price rules + ML filter), live Monday. `/api/feed.champion` and `/api/analytics.championInfo` say so. Kill switch on the ML champion falls back to the last rules champion and logs it. The param challenger is paused while the ML filter is champion.
- `/api/analytics.challengerMl`: evidence label, OOS kept/base/skipped, calibration (Brier + bins), forward record, skipped trades and what they did, guardrails, kill-switch state.
- Calibration (isotonic by PAV, Platt) is implemented in numpy; `scikit-learn` is only needed by the cross-check test (skipped if it will not import). The report and card carry an OOS decile lift table and say "model has no ranking skill" when there is no monotone lift.
- History: retraining (param and ML) merges `backtest.db` next to the live DB (or `TRADEBOT_HISTORY_DB`, os.pathsep-separated) with the live DB, deduped (candles by symbol+ts, news by id; live wins).

## Live/backtest parity check
`python -m tradebot.cli parity SYMBOL START END` (e.g. `parity AAPL 2026-01-05 2026-02-05`, `parity BTC-USD 2026-01-05 2026-02-05`) fetches the
same window through the live ingest path and the backtest fetch path and checks: identical bar timestamps (bar-START convention; stocks `:00` from Alpaca,
crypto also `:00`), identical OHLCV, identical features (`compute_frame` on both, and live-style `compute` on the last 10,000 bars vs `compute_frame`).
Prints `PARITY OK` (exit 0) or `PARITY FAILED` with each problem (exit 1); exit 2 on usage/network error. Needs network, and Alpaca data keys for stocks.
Live now keeps ~420 days of hourly bars per symbol (`ingest.ensure_depth`, one backfill, at most one attempt a day) because the daily ATR(14) is
Wilder-smoothed: a 35-day window gave a stop ATR ~5% off the backtested value for crypto.
