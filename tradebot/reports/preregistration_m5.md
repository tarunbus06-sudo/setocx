# Pre-registration M5 (written 2026-12-19 14:14 UTC, before any real-data run of the steps below)

Why: the first real backtest (news+price 6 trades, price-only about 0R) used truncated news (alpaca-py `limit=50` is a total cap, so history was 50 items) and untagged crypto news (BTCUSD vs BTC-USD). That result is void. Nothing below was chosen by looking at a valid result.

## Rules of this study
- The last-3-month holdout of the first run has been seen and is burned. The true holdout is forward paper trading from 19 Dec 2026.
- No parameter search beyond what is written here. If the criteria fail, the report says "no edge" and we stop.
- Success (per rule): at least 200 out-of-sample trades, average R above the random-entry baseline with bootstrap p < 0.05, net of costs (5 bps/side stocks, 15 bps/side crypto, +5 bps stop slippage), fills at next bar open, gaps exit at the open.

## Step 2: rerun with fixed data and the new sizing (rules-v1.3)
Structural sizing change, chosen from volatility maths, not from results:
- Stop = 1.0 x daily ATR(14) (completed days only), both classes.
- Target = min(2R, 1.0 x daily ATR x sqrt(horizon_days)); horizon_days = 5 stocks, 3 crypto. So R:R is 2.0 for stocks and about 1.73 for crypto. The actual R:R is stored per idea. A target can never exceed the typical move over the horizon (reachability guard, a gate that is true by construction after the cap).
- Cost gate unchanged: skip if round-trip cost > 0.15R.
- Everything else (grid: news weight {0.2, 0.35, 0.5} x min score {20, 35, 50}; walk-forward tune 12m / test 1m) is as in M4. Months where no parameter set reaches 30 tune trades use the base params (news weight 0.35, min score 20) and are counted in the report.
- Run both news+price and price-only. Data: Alpaca bars and news from 2020-01-01 (or the earliest available) with the fixed loader; the coverage check must pass (no zero-news symbol-months, at least 20 items/month for liquid names) or the news results are marked invalid.

## Step 3: one signal variant, no grid ("news-volume spike")
For each symbol at each completed 1h bar t (causal, news with published_at <= t only):
1. C = headlines in the last 6 hours. Baseline = counts in the 80 preceding non-overlapping 6h windows (20 days). z = (C - mean) / max(std, 1.0). Warm-up: at least 20 days since the symbol's first headline.
2. Spike: z >= 2 AND C >= 3 AND |average sentiment of those C headlines| >= 0.05. Direction = sign of that average.
3. Confirmation: the NEXT completed 1h bar (consecutive in time) must close in the same direction (close vs open).
4. Entry: idea at the end of the confirming bar, filled at the next bar open. Stop/target/horizon/cost gate exactly as the v1.3 sizing above. Top 5 per decision time, one open idea per symbol+direction.
5. No price-trend requirement, no tuning, every trade counted once.
Evaluate overall and per class, with the random-entry baseline (same symbol, direction, stop/target % and horizon; bootstrap p-value), buy-and-hold, and a by-year table for stability (not for selection).

## Out of scope for now
FinBERT, ML models, other news windows or thresholds. They are later A/B tests, each pre-registered, and only after this study.

## Addendum 2026-12-19 14:17 UTC (still before any real-data run)
1. **Multiple tests.** Step 2 (news+price walk-forward) and step 3 (news-spike) are two tests on the same data, so each must pass at **p < 0.025** (Bonferroni) in addition to >= 200 OOS trades and avg R above the random baseline. Price-only is a reference row, not a test.
2. **Bar alignment.** A decision point is every completed bar of that symbol, whatever its minute offset (:00 for crypto, :30 for US stocks). Nothing is hard-coded to :30. (The 15m comparison setup still decides on the hour only.)
3. **Run via the CLI.** The 2020 start must use the CLI commands in `RUNBOOK_m5.md`; the dashboard button clamps runs to 16-36 months and must not be used for this study.

## Addendum 2026-12-19 14:45 UTC (after the price-only M5 result and the news+price window were seen)
1. **Apr-29 news window is burned.** The news+price run on 29 Apr 2026 to now was looked at (181 trades, +0.144R, p = 0.128) before it was a clean test. It is recorded as EXPLORATORY, inconclusive and not evidence. News+price can no longer be a confirmatory test on historical data; its only valid test is forward paper tracking.
2. **Price-only reference result (void for news, valid for sizing):** no tradable edge (stocks -0.031R over 2,781 trades; crypto +0.007R, break-even; last 3 months -0.083R). Recorded as the reference.
3. **The spike rule is unseen and runs once exactly as written above** (stocks only, p < 0.025, fewer than 200 trades = INCONCLUSIVE). It is the only remaining confirmatory historical test.
4. **Forward test is frozen to rules-v1.3.** Any rule change needs a new version and resets the forward counter (Analytics counts only the current model_version). Checkpoint = 200 forward paper trades AND 8 weeks, whichever is later, separately for news+price, spike (own forward record, strategy "spike") and the Opus decision-layer scorecard. Validation stays "unvalidated" until then.
5. **Crypto news** is forward-tracked only (about 3 months of tags exist).
