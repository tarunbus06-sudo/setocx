# Every test tried so far

One list of everything SETOCX has tested to find a profit, good or bad. The more things are tried, the more of them look good by luck alone: about 1 in 20 at the usual 5% limit. So a good result means little
without knowing how many tests were made. **A new test is added here before it is run, and its result afterwards. Nothing is ever taken out.**

"Tries" counts the separate questions a test asked of the data, including settings that were compared. "Passed" counts those that met the limit written down beforehand.

## Finished, on old prices

| Date | Test | Tries | Passed | Result |
|---|---|---|---|---|
| 2026-12-19 | First backtest: news and price, price only | 2 | 0 | Thrown away, because old headlines were missing. |
| 2026-12-19 | News and price, 9 settings, on old prices | 9 | 0 | +0.14R over 181 trades, then -0.27R over the last 84. Chance of luck 13%. |
| 2026-12-19 | Price only, 9 settings, stocks and coins | 18 | 0 | -0.02R over 4,408 trades. Coins beat random entries but only broke even (+0.01R). |
| 2026-12-19 | Short-term version on 15 minute prices | 2 | 0 | -0.13R. Dropped. |
| 2026-12-19 | News and price, fixed settings | 1 | 0 | -0.01R over 337 trades. Failed. |
| 2026-12-19 | Sudden jump in news | 1 | 0 | -0.14R over 151 trades. Too few to judge. |
| 2026-12-19 | Machine-learning filter, 3 fixed limits | 3 | 0 | Kept 136 trades at -0.03R, the same as without it. |
| 2026-12-19 | Machine-learning filter, 3 margins | 3 | 0 | -0.01R over 5,583 trades. It can't tell good ideas from bad ones. |
| 2026-12-20 | Up or down tomorrow, 3 simple methods | 3 | 0 | None beat a plain count of past days. |
| 2026-12-20 | Up or down, price pattern, 1 day and 1 week | 4 | 0 | No better than the past rate. |
| 2026-12-20 | Buying and selling, stocks and coins apart | 4 | 0 | From -0.11R to +0.02R. None clearly loses in both halves. |
| 2026-12-20 | Time machine: 16 market situations, avoid or prefer | 32 | 1 | One situation to avoid: buying coins in a rough fall. Without it and the other weak ones, about break-even. |

## Running now, on new prices

Each has its limits and its number of looks fixed in `CHAMPION_CHALLENGER.md` or `docs/FORECAST.md`.

| Started | Test | Tries | Limit for each |
|---|---|---|---|
| 2026-12-19 | The bot, and the ideas Opus confirmed, at 200 trades | 2 | 2.5% |
| 2026-12-19 | Sudden jump in news, on new trades | 1 | 2.5% |
| 2026-12-20 | Ready for real money: you 4 looks, the bot 2 | 6 | 1.25% you, 2.5% the bot |
| 2026-12-20 | Switching off losing kinds: 4 kinds, 4 looks | 16 | 1.25% |
| 2026-12-20 | Rules from trades: 10 signs, 2 sides, 4 looks | 80 | 0.06% |
| 2026-12-21 | Explorer: 3 checks, 2 sides, 4 looks | 24 | 0.21% |

The weekly training is counted by SETOCX itself: 18 settings for the rules and 3 margins for the machine-learning filter, every Sunday.
