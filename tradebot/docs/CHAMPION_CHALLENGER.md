# SETOCX learning loop: champion vs challenger (pre-registration v1)
Written 2026-12-19 18:35 UTC by Opus lead, before any challenger run. Paper only. No real-money trading. The bot never places orders.

## Roles
- **Champion**: the live rules shown on the dashboard. Starts as frozen `rules-v1.3`.
- **Challenger**: re-learned every week from data before the week's cutoff. It runs in shadow (paper-tracked, shown only in Analytics > Challenger) and is never on the top list unless promoted.
- **Opus**: writes a weekly review note. It cannot change rules mid-week. It may propose new feature ideas, but they only enter a *future* pre-registration.

## Weekly cycle (runs Sunday 00:00 UTC; markets closed except crypto)
1. **Cutoff** C = Sunday 00:00 UTC. Snapshot the DB, and store the data hash plus the latest timestamp used per source.
2. **Retrain challenger** on data with timestamp < C only. Search space, fixed now and not to be widened during weeks 1–3:
   - news weight {0.2, 0.35, 0.5} × min score {20, 35, 50} × stop {1.0, 1.25} × daily ATR. Target rule unchanged: min(2R, dATR·√days).
   - Selection: walk-forward over the last 24 months before C (tune 12m, test 1m, roll). Pick by OOS avgR net of costs, minimum 100 OOS trades.
3. **Shadow week W+1**: champion and challenger both generate and paper-track ideas with the same costs, fills (next bar open), gap rules and dedupe.
4. **Scorecard** (Analytics, every Sunday): week and cumulative: trades, hit rate, avgR, PF, max DD, vs random baseline. Champion and challenger are shown side by side, on the same symbols and time window.

## Promotion rule (all must hold; at most one promotion per week)
a) Challenger walk-forward OOS (12 months before C): ≥ 200 trades, avgR ≥ champion's + 0.05R on the same period, paired bootstrap p < 0.05.
b) Challenger beats the random baseline on that OOS period (p < 0.05).
c) Challenger's cumulative forward shadow record has ≥ 30 trades and its avgR is not below the champion's on the same window.
d) The challenger differs from the champion (no re-promotion of identical params).
If promoted, the new champion is `rules-v1.3.wN` and goes live Monday. The old champion becomes a shadow for 2 weeks, so a rollback is possible under the same rule.

## Stop rule (unchanged, evaluated on the SYSTEM)
The forward record that counts is "whatever the champion was each day". That is valid because the promotion process is pre-registered. At ≥ 200 forward trades AND ≥ 8 weeks: if neither the system record nor the Opus-confirmed subset beats random at p < 0.025, signal development stops and SETOCX stays a research and journaling tool.

## Weeks 1–3 ("intensive")
- Weekly cycle as above, plus a written weekly review (Opus) of what failed, which gate dropped ideas, and data issues.
- Data and bug fixes are allowed at any time (logged). Rule changes happen only via promotion.
- Extra measurement only (doesn't change what is shown): paper-track **all** gate-passing candidates, not just the top 5, as a separate "all-candidates" record. More trades means faster evidence.
- After week 3: same cycle continues weekly; a new pre-registration (v2) may add new features proposed during weeks 1–3.

## Honest limits
- 3 weeks gives roughly 50–150 forward trades. That isn't enough to prove an edge. Expect 0 or 1 promotions. That's the guard working, not a failure.
- "Self-improving" here means disciplined re-fitting on growing data with strict promotion. Weekly rule changes on small samples would chase noise.
- An LLM cannot be backtested (it has seen past outcomes). Opus and local-model reviews are judged on forward records only.

## Build checklist (engine)
1. `tradebot/learn.py`: `retrain(cutoff)` → params + walk-forward metrics, stored in `challenger_runs(id, cutoff, data_hash, params, metrics, created_at)`.
2. `strategy` column on ideas: `champion` | `challenger` | `spike` | `all_candidates`; `model_version` per idea.
3. Weekly job in the desktop refresh loop (Sunday 00:00 UTC, idempotent; catch up if the PC was off).
4. `promote()` implementing rules a–d exactly. Log the decision with every number, even when it doesn't promote.
5. `/api/analytics`: `challenger` scorecard, `promotions[]`, `systemRecord`, and `paperProgress` against the stop rule.
6. Tests: no data ≥ cutoff used in retrain; promotion rule edge cases; catch-up after a missed Sunday; rollback; the frozen snapshot test now applies to the *current champion*.

## Amendment 1 (2026-12-19 18:45 UTC, before any real challenger run)
Reason: news history starts 29 Apr 2026, so a 12m tune window gives no OOS news+price trades and the loop could never promote. This is a data-availability fix, not a reaction to results.
- Walk-forward: **expanding** tune window starting at news start (min 3 months), test 1 month, roll. Challenger params at C = best OOS-selection on all data before C (min 100 trades).
- Rule (a) and (b) use this walk-forward OOS record (still ≥ 200 trades, +0.05R, paired p < 0.05). Expect no eligible promotion until the OOS record reaches 200 trades.
- Paired bootstrap: pair by UTC signal day; p = share of resamples with diff ≤ 0; any missing number fails the rule.
- Week 1 cannot promote (rule c needs ≥ 30 earlier shadow trades with the same params).
- Stop-rule counter spans all rules-v1.3* versions; filled trades only.
- Opus-confirmed subset: computed in the desktop layer (ai_analysis verdicts joined to champion ideas) and reported beside systemRecord. Not null.

## Amendment 2: ML meta-label challenger `challenger_ml` (2026-12-19 18:55 UTC, before any ML run)
Source proposal: DECISION_MODEL_PLAN.md (approved with the changes below; where they differ, this amendment wins).
- **Base stream**: the v1.3 *price-only* candidate stream (price gate + cost gate, no news gate). This is the only stream with enough history (2020+). The champion's news+price stream is too thin to train on, and training on one stream then applying to another is a distribution shift.
- **Model**: one LightGBM binary classifier, params exactly as in the proposal (num_leaves ≤ 15, min_data_in_leaf ≥ 50, max_depth 4, feature_fraction 0.7, ≤ 300 trees, early stopping on the purged validation fold, seed fixed, monotone: cost/R ↑ ⇒ p ↓). No other model family.
- **Label**: 1 if net R > 0 under paper.simulate (costs, next-bar-open fill, gap rules), else 0.
- **Features**: the ~12 price features in the proposal, frozen by name and hash. News features are NOT allowed until a later amendment.
- **Calibration**: isotonic on a held-out purged fold (Platt if < 500 rows). Threshold ∈ {0.50, 0.55, 0.60}, chosen inside the tune window only.
- **Validation**: purged + embargoed (5 trading days) expanding walk-forward from 2020, test 1 month.
- **Promotion for challenger_ml**: rules a–d apply, with these changes:
  - (a′) compare against the **unfiltered price-only base on the same candidates**: ≥ 200 OOS kept trades, avgR ≥ base + 0.05R, paired bootstrap p < 0.025 (Bonferroni: two challengers now run each week).
  - (e) **absolute edge**: OOS kept-trade avgR > 0 net of costs, bootstrap p < 0.025. A filter that only loses less is not promoted.
  - (b) beats the random baseline at p < 0.025.
  - (c) ≥ 30 forward shadow kept trades, avgR not below the unfiltered base on the same window.
  - The param challenger's rule (a) now also uses p < 0.025 for the same Bonferroni reason.
- **If promoted**: the champion becomes "price-only + ML filter" (rules-v1.4-ml). That changes what SETOCX shows, so the dashboard must say so. The old champion stays in shadow for 2 weeks for rollback.
- **Guardrails outside the model** (proposal list, unchanged): paper only, cost gate, max 5/day, fixed stop/target, kill switch if the 20-trade rolling avgR < -0.5R.
- **Expectation**: no promotion in weeks 1–3 is the likely and acceptable outcome.

## Amendment 3 (2026-12-19 19:25 UTC) — decision threshold for challenger_ml
Why: the first real run (kept 136 of 8,218 at -0.028R vs base -0.029R) exposed a design error. With a ~43% base rate and R:R about 1.7–2, the fixed probability grid {0.50, 0.55, 0.60} is the wrong decision rule. A trade is worth taking when its expected R is positive, not when p > 0.5. This fix comes from decision maths, not from searching results. Because that OOS period has now been seen, promotion still also needs forward shadow evidence (rule c), and every rule stays at p < 0.025.
- Take a candidate if: p × RR − (1 − p) − costR > m, i.e. p > (1 + costR + m) / (1 + RR), using that candidate's own RR and costR.
- Margin grid m ∈ {0.00, 0.05, 0.10} R, chosen inside the tune window only. This replaces the {0.50, 0.55, 0.60} grid.
- Diagnostic (reported, not used for selection): OOS decile lift table of calibrated p against realised net R and win rate. If the deciles show no monotone lift, the report must say "model has no ranking skill", whatever the threshold.

## Amendment 4: AI council in front of Opus (2026-12-19 23:00 UTC, before the first council run)
Source: Opus lead review of the Ask SETOCX thread; the user asked for it. The council is a cost and queue filter. It does not change the engine, its gates, its prices or what is paper-tracked.
- **Every engine idea stays paper-tracked whatever any AI says.** Council and Opus verdicts only change what the dashboard shows and what Opus is asked to review.
- **Council** (new, desktop layer): for ideas that passed the engine gates and are in Opus's queue, Gemini and NVIDIA each judge independently (round 1), then each sees the other's reasoning and gives one rebuttal and a final verdict (round 2). Hard caps: 5 ideas per batch, 1 call per model per round (4 calls per batch), 2 rounds, an overall time limit; any failure or timeout means no council decision and today's path (Opus sees the idea). It needs both keys; with fewer it is off.
- **Skip rule**: if both final verdicts are reject or downgrade, the idea skips Opus ("council skip", logged with the full transcript). Any confirm, or any split, goes to Opus.
- **Audit sample**: a seeded, deterministic 1 in 5 of council-skipped ideas goes to Opus anyway, logged as `audit`, so false rejects can be measured. The seed is stored with the decisions.
- **The council can only remove ideas from Opus's queue.** It never raises rank, never confirms on its own, never overrides Opus. The UI shows the Opus verdict; a council-skipped idea shows "Council rejected (Opus not asked)" and sits at the bottom of the watchlist like an Opus reject. If Opus reviews it (audit), the Opus verdict wins.
- **decision_path_version**: every council decision row stores `decision_path_version` (`opus-only-v1` before this amendment, `council-v1` after). Opus never sees the council's reasoning (no anchoring).
- **Stop rule**: the Opus-confirmed subset is reported per decision_path_version (`/api/council/summary`), never pooled across versions. The champion record itself is unchanged.
- **Reporting**: `/api/council/summary` lists skipped, shortlisted, audited ideas, and (once trades close) forward results by outcome, with the audit group as the false-reject check.
- **News and voice roles** (no effect on decisions): Gemini writes news notes when its key is set (NVIDIA otherwise); NVIDIA is the default for the Ask SETOCX voice assistant.
- **Clarification (23:01 UTC, Opus lead)**: for the 8-week stop rule, the Opus-confirmed subset evaluated is `council-v1` (`opus-only-v1` holds almost no trades). Audit-sampled ideas that Opus confirms count in it. Council-skipped, non-audited ideas do not.

## Data-quality rule DQ-1: stale feed guard (2026-12-20 00:15 UTC)
A data fix, not a rule change. It applies identically to live and backtest.
- A crypto bar is FROZEN if, in 2 or more consecutive 1h bars, volume = 0 or high = low = open = close.
- A symbol is STALE if its latest bar is frozen, or its last real trade is older than 2 bars, or (when a second source is available, e.g. Kraken) its last close differs from the second source by more than 0.5%.
- Stocks are checked only inside regular US session hours.
- STALE symbol: no new ideas (logged "skipped: stale feed"), the sidebar source dot turns red, and open ideas are not settled on frozen bars (they settle on the next good bar).
- Ideas created from frozen data (e.g. BTC/ETH 19 Dec 2026 16:00–18:00 UTC) are tagged `data-fault` and left out of all forward counts.

## Amendment 5: ideas that never count no longer block new ones (2026-12-20)
A bug fix, not a rule change. Logged with 0 of 200 champion trades finished. Reviewed and approved by Claude Opus with conditions, all met.
- Before: `ranker.save()` skipped a new idea if any open idea had the same symbol, direction, strategy and model version, including ideas tagged `data_fault` or `pre_parity`. The BTC and ETH longs of 19 Dec 2026 would have blocked new ones until 22 Dec 18:17 UTC.
- Now: one shared test, `db.COUNTABLE` (not `data_fault` and not `pre_parity`), is used by the duplicate check, every count and result, the ML kill switch and the queue of ideas sent to the AI reviewers.
- The change is the same for every strategy. Tagged ideas are not edited: they stay open, settle normally and still never count. Both tags are set from creation time or the signal bar, never from an outcome.
- Gates, scores, prices, stops, targets and checkpoints are unchanged.

## Amendment 6: paper account, trade memory and forecasts (2026-12-20, before the first paper trade and before any rule had evidence)

Nothing in the engine changes: the champion, its rules, the weekly challengers, the Opus and council paths and the paper test stay exactly as registered above. The new parts live in
`desktop/setocx_desktop` and open the engine's database read-only.

**Accounts (paper-v1).** Six accounts start with £10,000 at the same second: the person, the bot (champion ideas), Opus-confirmed, council agreed, bot + memory, and SPY bought and held.
Fills, stops, targets, gaps, costs and slippage come from `paper.simulate`. Every trade risks 0.5% of the account, at most 25% of it in one trade, never borrowed cash. Trades are replayed
in time order. A choice can't be undone after its first hourly open. Skipped ideas are followed too. Currency moves are not modelled.

**Trade memory (memory-v1).** Ten fixed signs (`memory.TAGS`). The first finished trade with a sign drafts a *candidate* rule (avoid or prefer). Only trades opened after the draft count.
The rule is looked at after 30, 60, 100 and 200 such trades, with at least 30 trades without the sign and 20 different days on each side. It becomes *active* only if the difference is at
least 0.05R per trade and the day-block bootstrap p is below 0.05/80 (ten signs, two sides, four looks). It is *retired* if the evidence points the other way from 60 trades on, if nothing is
clear after 200, or if an active rule loses its advantage over its latest 30 trades. An active "avoid" rule puts an idea last on Today with a warning and removes it from the
"bot + memory" account only. It never changes the champion.

**Forecasts (forecast-v1).** See `docs/FORECAST.md`. The forecast is shown beside an idea and never used to choose or size one.

**Learning.** Each Sunday's training replays past signals through the same simulator as the live virtual trades, so every trade the bot takes is part of its training data. Promotion rules are
unchanged: better on unseen data after costs, or nothing changes.

Changing a number here needs a new amendment and starts the evidence again.

## Amendment 7: the "Ready for real money?" check and the switch-off for losing kinds of ideas (2026-12-20 19:00 UTC, before any paper trade finished and before the history below was looked at by kind)

Nothing in the engine changes. Both parts live in `desktop/setocx_desktop/trust.py`, read stored trades and are replayed from them every time.

**Ready check (ready-v1).** Judged for two accounts: the person and the bot. An account is looked at only when it has finished 50, 100, 200 or 400 trades (the bot: 200 or 400, as in the stop rule).
A look waits until 56 days have passed since the paper account started and the finished trades opened on at least 20 different days. Between two looks nothing can turn it green. At a look every point must hold:
1. the average result after costs is above zero, with p below 0.0125 (four looks; the bot 0.025, two looks), resampling whole days;
2. the account has made more than SPY bought and held over the same time;
3. the biggest drop of the account so far is at most 10%;
4. the total is still above zero without its best 5% of trades (rounded up), so it does not rest on a few lucky ones.

Green lasts only while points 2 and 3 hold today and the latest 30 trades are above zero on average. Otherwise it goes back to "not yet" until the next look. It is a test of practice results.
It is never a promise, and SETOCX still has no broker connection.

**Switch-off (off-v1).** Four fixed kinds: buy stocks, sell stocks, buy crypto, sell crypto. Evidence is every finished idea that passed the bot's rules since the paper account started (`all_candidates`),
shown or not. A kind is looked at after 30, 60, 100 and 200 trades opened on at least 20 different days. It is switched **off** if its average is below zero with p below 0.0125. This is looser than for a rule,
because a wrong switch-off costs little: the ideas are still tracked, still shown in their own list and can still be practised. It is switched **on** again when its latest 30 trades opened after the
switch-off are above zero on average (looked at every 10 trades). Its evidence then starts again. A kind that is off leaves "Ideas worth a look" and the "bot + memory" account. The champion, its record and the weekly training keep it.

**Past prices, shown but not used.** For each kind, the champion's price rules are replayed on the stored history since 2020 without the news check, because old headlines are not available. This is a
different stream from the live one (see Amendment 2), so it never switches anything off. It is called a losing kind only if its average is below zero with p below 0.0125 in both halves of the time, each with at least 200 trades.

Result of the past-price replay (run once, 2026-12-20; 8,962 trades, 2020-01-15 to 2026-12-16, halves split at 2023-07-01): buy stocks -0.006R, sell stocks -0.108R, buy crypto +0.023R, sell crypto -0.036R. No kind met the test in both halves
(sell stocks: first half p 0.108, second half p 0.0025), so none is called a losing kind. Simulated ready check, one trade a day for 200 days: a trader with no edge passes at some point in 1.7% of 600 runs, +0.2R per trade in 73%, +0.3R in 98%.

## Amendment 8: the time machine, training on past dates (2026-12-20 19:20 UTC, before any result by event or by market situation was looked at)

Virtual trades on old dates (replay-v1), in `desktop/setocx_desktop/timemachine.py` and its own file `training.db`. Nothing in the engine changes, and no replayed trade ever counts for the paper
account, the ready check, the switch-off, the trade-memory rules or the stop rule: those need results from days nobody had seen yet.

**The replay.** The champion's price rules run hour by hour over all stored prices (coins since January 2020, stocks since 27 July 2020), with the same simulator and costs as live. Each decision uses only
completed bars up to that hour. Stored headlines start on 29 April 2026, so the replay runs **without the news check** and differs from live ideas. Old events are fixed date ranges, each with a fresh £10,000 account.

**Situations.** Known at the hour of the idea, from the last completed day of the leader (SPY for stocks, BTC for crypto): *up* = its close is above its 50 day average; *rough* = the volatility of its
last 20 daily moves is above the median of that measure over the 250 days before (at least 60 of them). This gives four situations (calm rise, rough rise, calm fall, rough fall) times four kinds of ideas: 16 cells, no others.

**Training and locked period.** Training: ideas up to 2024-06-30 23:59 UTC whose result was known by then. Locked: ideas from 2024-07-01 to 2026-12-18. The locked period is looked at once, by this procedure.
1. In training, a cell is *picked* as avoid (or prefer) if it has at least 100 trades on at least 40 days and its average is below (above) zero with p below 0.05, resampling whole days.
2. A picked cell is *confirmed* if in the locked period it has at least 50 trades on at least 20 days and the same sign with p below 0.05 / (number of picked cells).
3. Reported in every case: the average of all locked trades, and of the locked trades left after taking out every cell picked as avoid, with a paired bootstrap.

Only confirmed cells are used: a confirmed avoid puts an idea last on Today with a warning, a confirmed prefer adds a note. Neither blocks an idea or changes an account. The replay is repeated every week
with the newest prices. A confirmed cell is withdrawn when its latest 30 trades after 2026-12-18 point the other way on average.

**Not a clean first look.** The same history was used for the ML study (Amendment 2) and for the averages by kind (Amendment 7), so the locked period was already seen in total, though never by situation. A confirmed cell is a lead, not proof.

**Practice on old dates.** The person can decide on replayed ideas with the asset and the date hidden. The result is shown only after the choice. The score compares the ideas taken with the ideas skipped and is kept apart from the paper account.

**Result (looked at once, 2026-12-20).** 8,962 trades, -0.030R on average. Training: 5,305 trades, -0.033R. Locked: 3,358 trades, -0.016R. Five cells were picked in training: sell stocks in a calm rise (avoid), buy crypto in a calm rise and in a rough rise (prefer), sell crypto in a rough rise (avoid), buy crypto in a rough fall (avoid).
Only the last one was confirmed: -0.115R over 275 trades in training (p 0.044), -0.200R over 215 locked trades (p 0.0015, limit 0.01). Without the cells picked as avoid, the 2,691 locked trades left made +0.010R on average, 0.026R more than all locked trades (p 0.02): about break-even, not an edge.

**Clarified after a code review, before installation; the result above did not change.** The verdict on the locked period is stored and never judged again. Later replays only add the trades after 2026-12-18, and a withdrawal is final. The verdict is stored only once training and locked period have at least 1,000 trades each.

## Amendment 9: more assets, and Explorer (2026-12-21, before any paper trade of the bot or of Explorer had finished)

**More assets.** 20 stocks (AVGO, ORCL, CRM, ADBE, INTC, MU, QCOM, PLTR, UBER, DIS, BA, JPM, GS, LLY, UNH, PFE, KO, NKE, CVX, HOOD) and 6 coins (XRP, DOGE, ADA, LTC, AVAX, SUI) join the first 13. They were chosen by trading volume, clean
hourly prices and, for stocks, recent headlines. Every rule stays the same: checks, scores, stops, targets, costs, at most the 5 best ideas per round, and the test of 200 trades. Coin news comes only from two public feeds, so the news check will rarely let these coins through.

**No hindsight.** Some of these assets are big today because they already rose. So no decision on them before 2026-12-21 18:00 UTC is used by the weekly training or a backtest. The forecast models, the automatic forecasts and the time machine keep the first 13.

**Explorer (explorer-v1).** A free practice stream with its own £10,000 account: 0.1% at risk and at most 2% of the account per trade. It takes every asset with a clear price direction, whatever the news, the signal strength or the costs. Stop, target, time limit,
simulator, costs and data checks are those of the bot. One open trade per asset and direction. It never counts for the bot's account, the 200 trades, the ready check, the switch-off, the rules from trades or the weekly training.

**What it tests.** Three checks: news agrees (score 0.05 or more the same way), strong signal (20 or more), low costs (at most 0.15R). Finished trades that passed a check are compared with those that failed it, after 100, 200, 400 and 800 trades with at least 30
trades on 20 different days on each side. A check *helps* or *hurts* if the difference in average R has p below 0.05 / (3 checks x 2 directions x 4 looks) = 0.0021, resampling whole days. The first verdict is final. It is information: changing the bot needs a new amendment and its own test.

## Amendment 10: smaller trades, a new start for the paper accounts, and hourly drops (2026-12-22, written with 0 finished trades of the bot at the last check, 2026-12-21)

Approved by TARUN on 2026-12-22. Nothing in the engine changes: the ideas, the 200-trade test, the stop rule and the weekly training are as registered. The 200-trade test counts ideas in R, not pounds.

**Sizing (paper-v2).** All five accounts (you, the bot and its three variants) now risk 0.25% of the account per trade (was 0.5%), with at most 10% of it in one trade (was 25%). Reason: 9 open trades had used all of the bot's cash, so new ideas were left
out. The open profit and loss was visible when this was chosen, but no trade had finished.

**New start.** These accounts, and the SPY line, start again with £10,000 when this version first runs. The money check's 8 weeks, the switch-off and the rules from trades count from then. Trades from before stay stored but are in no account.
The old start time is kept. Explorer and the time machine keep their own sizing, and Explorer keeps its start.

**Hourly drops.** Point 3 of the ready check (biggest drop at most 10%) is measured at every hourly close, open trades included, and no longer only when a trade closes. This can only make the check stricter.

**A known effect.** With half the risk per trade, the same losing streak costs half as much of the account, so the 10% limit is easier to keep unless more trades are open together. The limit is left as registered.

## Amendment 11: measuring real costs, a second calculation, and one list of tests (2026-12-22, before any paper trade of the bot had finished)

Nothing in the engine or in any account, test, limit or check changes. These parts only measure and show.

**Real costs.** For every idea of the bot and of Explorer, the gap between the buying and the selling price is read once when the trade starts and once when it ends, each within 15 minutes. Coins: Coinbase. Stocks: Alpaca's free feed, which
sees one exchange only. A finished trade is then shown a second time with the measured gap (or the typical one, if it was missed), a broker's fees, borrowing for trades on a falling price, and the pound/dollar rate at both ends.
Fees for a small private customer, looked up on 2026-12-22: 0.15% a side for stocks (Trading 212, currency conversion) and 0.80% a side for coins (Kraken Pro, taker, lowest tier). Borrowing: a guess of 1% a year for stocks, 0.02% every 4 hours for coins.

**What this already shows.** The registered costs are 0.05% a side for stocks and 0.15% for coins. For a small private customer the fees alone are about 3 and 5 times that. The registered costs stay, so that the running test stays comparable. But a pass
of the 200-trade test at the registered costs is not enough to use real money. That needs a new amendment with real costs, written before the test ends.

**Second calculation.** `desktop/setocx_desktop/recheck.py` works out the newest 200 finished trades again every day. It was written from the rules, shares no code or numbers with `paper.py`, and a difference is shown as a problem on every page.

**One list of tests.** `docs/TESTS_TRIED.md` lists every test tried, good or bad. A test is added before it is run.

## Amendment 12: real money needs a profit at real costs (2026-12-22, written with 0 finished trades of the bot and of Explorer at the last check, 12:06 UTC)

Approved by TARUN on 2026-12-22. This is the amendment that Amendment 11 asked for. Nothing in the engine changes: the ideas, the accounts, the 200-trade test, the stop rule and the weekly training stay at the registered costs.

**Ready check (ready-v2).** The check of Amendment 7 gets one more point, for the person and for the bot. At every look, the average result of all finished trades with real-life costs must also be above zero, with the same limit for luck
as point 1 (p below 0.0125, the bot 0.025, resampling whole days). Green also ends as soon as that average is zero or below. All other points stay, so this can only make the check stricter.

**Real-life costs** are the ones of Amendment 11: the measured gap between the buying and the selling price, broker fees of 0.15% a side for stocks and 0.80% for coins, borrowing for trades on a falling price, and the pound/dollar rate at both ends.
A trade without its own gap reading gets the middle value of its asset class. Only readings made by the time of a look count for it, so a later reading can't change an old result. If a cost is not known for any trade, the look is not passed.
Lower fees or a different broker need a new amendment, written before the next look.

**Not covered.** Point 2 (more than SPY) still compares at the registered costs. Betting on falling coins is not open to private customers in the UK, so those trades could not be copied with real money whatever this check says.
