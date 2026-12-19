# M4 backtest report

**SYNTHETIC DATA (informative news). isSynthetic=true. Harness check only, not evidence about real markets.**

Primary setup: **1h signals, daily-ATR stops**. Symbols: AAPL, BTC-USD, ETH-USD, SPY. Months: 2024-01 to 2025-07. Walk-forward: tune 12m / test 1m; holdout last 3m evaluated once. All results net of costs (5 bps/side stocks, 15 bps/side crypto, +5 bps stop slippage). Ideas with round-trip cost above 0.15R are skipped (1h setup). Fill at next bar open, gaps exit at open, stop wins ties.

## all (primary setup)

| mode | sample | trades | hit rate | avg R | avg ret % | profit factor | max DD (R) |
|---|---|---|---|---|---|---|---|
| news+price | walk-forward OOS | 107 | 0.449 | -0.07 | -0.343 | 0.78 | 10.82 |
| news+price | holdout | 71 | 0.493 | 0.027 | 0.14 | 1.09 | 2.87 |
| price-only | walk-forward OOS | 109 | 0.468 | -0.063 | -0.321 | 0.79 | 12.53 |
| price-only | holdout | 74 | 0.446 | -0.069 | -0.313 | 0.83 | 6.55 |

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
| news+price | walk-forward OOS | 107 | 0.449 | -0.07 | -0.343 | 0.78 | 10.82 |
| news+price | holdout | 71 | 0.493 | 0.027 | 0.14 | 1.09 | 2.87 |
| price-only | walk-forward OOS | 109 | 0.468 | -0.063 | -0.321 | 0.79 | 12.53 |
| price-only | holdout | 74 | 0.446 | -0.069 | -0.313 | 0.83 | 6.55 |

- **news+price baselines (OOS)**: random entries {'random_avg_R': -0.084, 'random_p95': 0.026, 'p_value': 0.418}; buy-and-hold {'symbol': 'BTC-USD', 'total_return_pct': -5.67, 'max_dd_pct': -22.15}
- **price-only baselines (OOS)**: random entries {'random_avg_R': -0.062, 'random_p95': 0.054, 'p_value': 0.486}; buy-and-hold {'symbol': 'BTC-USD', 'total_return_pct': -5.52, 'max_dd_pct': -22.28}

## Calibration (news+price, walk-forward OOS, all classes)

| score bucket | trades | win rate | avg R |
|---|---|---|---|
| 20-40 | 13 | 0.538 | 0.175 |
| 40-60 | 61 | 0.459 | -0.07 |
| 60-80 | 29 | 0.379 | -0.167 |
| 80-100 | 4 | 0.5 | -0.156 |

## Ablation (primary setup, OOS, all classes)

- news+price: {'trades': 107, 'hit_rate': 0.449, 'avg_R': -0.07, 'avg_ret_pct': -0.343, 'profit_factor': 0.78, 'max_dd_R': 10.82}
- price-only: {'trades': 109, 'hit_rate': 0.468, 'avg_R': -0.063, 'avg_ret_pct': -0.321, 'profit_factor': 0.79, 'max_dd_R': 12.53}

## Setup comparison (OOS, all classes)

| setup | mode | trades | hit rate | avg R | profit factor |
|---|---|---|---|---|---|
| 1h signals, daily-ATR stops | news+price | 107 | 0.449 | -0.07 | 0.78 |
| 1h signals, daily-ATR stops | price-only | 109 | 0.468 | -0.063 | 0.79 |
| 15m intraday (comparison only) | news+price | 941 | 0.425 | -0.528 | 0.49 |
| 15m intraday (comparison only) | price-only | 38 | 0.368 | -0.754 | 0.36 |

## Caveats
- Trades under 200 per slice are not conclusive (SPEC §3).
- Universe chosen today: survivorship bias.
- News `published_at` is provider timestamp; real-world latency is not modelled.
- Dedupe/overlap is applied per parameter set over the full history, then sliced by month.
- Max drawdown is in cumulative R (1R = stop distance), not account equity.
- Buy-and-hold is a different exposure profile; compare avg R and hit rate to the random baseline first.
