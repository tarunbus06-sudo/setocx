# The up/down forecast (pre-registration, forecast-v1)

Written on 2026-12-20, before any result below was computed. The user asked SETOCX for a real forecast instead of "SETOCX gives no forecasts". Known beforehand: an earlier
check (see `odds.py`) found that three very simple models did not beat the plain past count on days since 2024, so a small or zero advantage is the likely result.

## What is forecast
- Whether the price will be higher or lower than now after **1 day** (crypto: 24 hours; stocks: the close of the next US session that has not started yet) and after
  **1 week** (crypto: 7 days; stocks: the close of the 5th such session).
- Every forecast has a direction (up, down or unclear), a probability, a time it ends, and the model's measured hit rate on days it had never seen.
- **Unclear** means the probability of rising is between 48.5% and 51.5%. No direction is claimed then.

## The two models
- **A, past rate:** how often this asset rose over that horizon before, pulled towards the average of its class (stocks or crypto) with a weight of 250 days.
- **B, price pattern:** one logistic regression per class and horizon, over all followed assets of that class. Inputs: the last 1, 5 and 20 day moves and the distance from the
  50 day average (all divided by the asset's own volatility), RSI 14, the change in volatility, and the 5 day move of the class leader (SPY or BTC). L2 penalty 10 on
  standardised inputs, intercept not penalised. No other settings are tried.

## The test
- Daily closes from the long history file plus the live database. Walk-forward: refitted on the 1st of every month, only on days whose outcome was already known by then.
  Unseen days from 2022-01-01 to 2026-12-18.
- Measures on the same days for both models: hit rate of the calls (unclear days left out), share of days with a call, Brier score, and the hit rate of always saying "up".
- **Which model is shown:** B only where its Brier score beats A with p < 0.0125 (one-sided, resampling whole days, or whole weeks for the 1 week horizon because those outcomes overlap, 0.05 / 4 for two classes and two horizons). Otherwise A.
- The other model keeps running as the challenger. Every month both are refitted and the same test is repeated on all unseen days so far. Nobody picks the winner by hand.

## The live record
- Every day one forecast per asset, horizon and model is saved **before** the outcome is known, plus each forecast the user asks for. It is never edited. When the time is up it is
  scored against the stored price: right, wrong, or void when there is no real price near the end time.
- The live hit rate counts only the automatic daily forecasts, so asking the same question ten times cannot change it.
- The scoreboard shows the live hit rate beside the one measured on past unseen days, and the rate of always saying "up". Below 30 scored forecasts it says it is too early.
- Stock forecasts for the record are made only while the market is closed, from the last close, because the test was close to close. Scoring waits one hour so the last price is complete
  (added 2026-12-20 after a code review, before the first forecast was scored).
- A forecast never creates, blocks or ranks an engine idea, and never places a trade.

## Result
Run on 2026-12-20 (walk-forward, refitted monthly, 2022-01 to 2026-11, 13 followed assets). B did not beat A anywhere, so **A (past rate) is shown everywhere** and B runs as the
challenger. **No edge was found:** no hit rate is clearly better than always saying "up".

| | shown (A): right | calls | always "up" | challenger (B): right | calls | p that B is not better |
|---|---|---|---|---|---|---|
| Stocks, 1 day | 51.9% | 7,764 | 51.9% | 51.9% | 8,364 | 0.88 |
| Stocks, 1 week | 53.7% | 10,735 | 54.2% | 52.6% | 10,356 | 0.99 |
| Crypto, 1 day | 49.0% | 2,457 | 49.5% | 50.1% | 3,611 | 0.90 |
| Crypto, 1 week | 48.8% | 4,336 | 48.6% | 46.7% | 3,797 | 0.99 |

"Always up" is measured on all days, the hit rates only on days with a call. Assets move together, so the true uncertainty is wider than the number of calls suggests.
