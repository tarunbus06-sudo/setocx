# M4 backtest report

**SYNTHETIC DATA (uninformative news). isSynthetic=true. Harness check only, not evidence about real markets.**

Primary setup: **1h signals, daily-ATR stops**. Symbols: AAPL, BTC-USD, ETH-USD, SPY. Months: 2024-01 to 2025-07. Walk-forward: tune 12m / test 1m; holdout last 3m evaluated once. All results net of costs (5 bps/side stocks, 15 bps/side crypto, +5 bps stop slippage). Ideas with round-trip cost above 0.15R are skipped (1h setup). Fill at next bar open, gaps exit at open, stop wins ties.

## all (primary setup)

| mode | sample | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) |
|---|---|---|---|---|---|---|---|
| news+price | walk-forward OOS | 87 | 0.368 | -0.126 | -0.458 | 0.66 | 12.76 |
| news+price | holdout | 57 | 0.579 | 0.026 | 0.093 | 1.09 | 4.13 |
| price-only | walk-forward OOS | 83 | 0.446 | -0.108 | -0.403 | 0.68 | 11.92 |
| price-only | holdout | 61 | 0.492 | -0.108 | -0.367 | 0.69 | 7.43 |

## stock (primary setup)

| mode | sample | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) |
|---|---|---|---|---|---|---|---|
| news+price | walk-forward OOS | 0 | - | - | - | - | - |
| news+price | holdout | 0 | - | - | - | - | - |
| price-only | walk-forward OOS | 0 | - | - | - | - | - |
| price-only | holdout | 0 | - | - | - | - | - |

- **news+price baselines (OOS)**: random entries None; buy-and-hold None
- **price-only baselines (OOS)**: random entries None; buy-and-hold None

## crypto (primary setup)

| mode | sample | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) |
|---|---|---|---|---|---|---|---|
| news+price | walk-forward OOS | 87 | 0.368 | -0.126 | -0.458 | 0.66 | 12.76 |
| news+price | holdout | 57 | 0.579 | 0.026 | 0.093 | 1.09 | 4.13 |
| price-only | walk-forward OOS | 83 | 0.446 | -0.108 | -0.403 | 0.68 | 11.92 |
| price-only | holdout | 61 | 0.492 | -0.108 | -0.367 | 0.69 | 7.43 |

- **news+price baselines (OOS)**: random entries {'random_avg_R': -0.05, 'random_p95': 0.068, 'p_value': 0.834}; buy-and-hold {'symbol': 'BTC-USD', 'total_return_pct': -16.94, 'max_dd_pct': -20.08}
- **price-only baselines (OOS)**: random entries {'random_avg_R': -0.088, 'random_p95': 0.047, 'p_value': 0.614}; buy-and-hold {'symbol': 'BTC-USD', 'total_return_pct': -17.47, 'max_dd_pct': -19.22}

## Calibration (news+price, walk-forward OOS, all classes)

| score bucket | trades | win rate | avg R |
|---|---|---|---|
| 20-40 | 23 | 0.391 | -0.19 |
| 40-60 | 36 | 0.278 | -0.174 |
| 60-80 | 20 | 0.55 | 0.078 |
| 80-100 | 8 | 0.25 | -0.243 |

## Ablation (primary setup, OOS, all classes)

- news+price: {'trades': 87, 'hit_rate': 0.368, 'avg_R': -0.126, 'avg_ret_pct': -0.458, 'profit_factor': 0.66, 'max_dd_R': 12.76}
- price-only: {'trades': 83, 'hit_rate': 0.446, 'avg_R': -0.108, 'avg_ret_pct': -0.403, 'profit_factor': 0.68, 'max_dd_R': 11.92}

## Setup comparison (OOS, all classes)

| setup | mode | trades | hit rate | avg R | profit factor |
|---|---|---|---|---|---|
| 1h signals, daily-ATR stops | news+price | 87 | 0.368 | -0.126 | 0.66 |
| 1h signals, daily-ATR stops | price-only | 83 | 0.446 | -0.108 | 0.68 |
| 15m intraday (comparison only) | news+price | 426 | 0.319 | -0.917 | 0.28 |
| 15m intraday (comparison only) | price-only | 228 | 0.346 | -0.819 | 0.32 |

## Caveats
- Trades under 200 per slice are not conclusive (SPEC §3).
- Universe chosen today: survivorship bias.
- News `published_at` is provider timestamp; real-world latency is not modelled.
- Dedupe/overlap is applied per parameter set over the full history, then sliced by month.
- Max drawdown is in cumulative R (1R = stop distance), not account equity.
- Buy-and-hold is a different exposure profile; compare avg R and hit rate to the random baseline first.
