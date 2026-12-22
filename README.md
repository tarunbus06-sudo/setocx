# SETOCX

A free dashboard for Windows that ranks research ideas for US stocks and crypto, and tracks them on paper.

> **Paper-only, not financial advice.** SETOCX has no broker connection and cannot place trades. Its backtests so far found no edge after costs, so treat every idea as research.

![The SETOCX overview page](docs/overview.png)

## Install it (about 10 minutes)

You need a Windows 10 or 11 PC, an internet connection and about 2 GB of free space.

1. **Download.** At the top of this page, press the green **Code** button, then **Download ZIP**.
2. **Unpack.** Open your Downloads folder, right-click the ZIP file and choose **Extract All**. Move the new folder somewhere it can stay, such as Documents.
3. **Set up.** Open the folder until you see `setup.bat`, then double-click it. If Windows shows a blue "Windows protected your PC" box, press **More info**, then **Run anyway**. Windows shows this for downloaded files it does not recognise.
4. **Wait.** A black window installs everything. If Python is missing, it installs that too. This can take several minutes.
5. **Open it.** SETOCX opens in its own window. Next time, use the **SETOCX** shortcut on your desktop.

Keep the folder where it is, because the shortcut points to it. To stop SETOCX, close the small black window called SETOCX in the taskbar.

## Add your own free keys

SETOCX already works without keys, using public prices and news. The first time it opens, it shows you where to add your own keys:

![The first-time screen](docs/first-run.png)

| Key | Needed? | What it adds | Where to get it |
|---|---|---|---|
| Alpaca | Recommended | Better stock prices and more news | [Sign up](https://app.alpaca.markets/signup), choose the **Paper** account, then create API keys |
| NVIDIA | Optional | Voice assistant, AI council, backup for news summaries | [Create a key](https://build.nvidia.com/settings/api-keys), then choose a model in Settings |
| Google AI Studio | Optional | News summaries, AI council | [Create a key](https://aistudio.google.com/apikey) |
| Finnhub | Optional | Backup news and earnings dates | [Sign up](https://finnhub.io/register) |

Paste each key in **Settings**, press **Save**, then **Test connection**. Keys are kept in Windows Credential Manager on your own PC. Never share them or put them in a file.

**Claude Opus reviews are optional.** They need [Claude Code](https://claude.com/claude-code) installed and signed in with your own Claude plan, and they use that plan's limits. You can turn them off in Settings.

## Today and My trades

**Today** is the first page. It shows the few ideas worth a look, each with the reason in plain English, a forecast, what the AIs think, and a card with entry, stop, target and the virtual money at risk. Press **Paper trade** or **Skip**. If there are no ideas, it says why.

**My trades** is a practice account with £10,000 of virtual money. Trades use real prices, close by themselves at the stop, the target or the time limit, and include costs. It compares you with the bot, the AIs and simply holding the S&P 500 (SPY). You can also type in real trades you made yourself. SETOCX never connects to a broker.

**Forecasts** give a direction, a chance and how often the model was right on past days it had not seen. Tested since 2022 it was right about 52% of the time for stocks over one day and 49% for crypto, the same as always saying "up", so **it has no proven edge**. Every forecast is saved and scored. Details: [docs/FORECAST.md](docs/FORECAST.md).

**Trade memory** writes a note for every trade, rule and day into a folder of plain text files that opens as an [Obsidian](https://obsidian.md) vault. A rule from one trade is only a candidate. It is used only after at least 30 later trades prove it.

**Ready for real money?** My trades has a check that stays on "not yet" until the results hold up: at least 50 finished trades over 8 weeks, a profit that is very unlikely to be luck, also with a broker's real costs, more than holding SPY, no drop above 10%, and not just a few lucky trades. Passing is no promise. Kinds of ideas that keep losing are switched off and come back if they recover.

**Autopilot.** On by default, virtual money only. SETOCX trades the best ideas that pass its rules (up to 5 in each round), closes the trades itself, replays old dates every Sunday and writes the notes. It watches 30 stocks and funds and 9 coins. Today shows its report. A second bot, **Explorer**, has its own £10,000 of virtual money and trades much more freely with small amounts, also when a check fails, to find out which checks really help. It is kept apart from the bot's record and the real-money check. You can switch it off on My trades and choose trades yourself. In Settings, **Run in the background** starts SETOCX with Windows, without a window (off until you turn it on), and **Stop SETOCX** stops it.

**Time machine.** The bot trades its price rules again on old dates with virtual money: 15 events from the Covid crash to the coin drop of autumn 2025, next to just holding SPY or Bitcoin. It learns which kinds of ideas lost in which market situation, and uses a lesson only if it also holds on a later period kept apart from the training. You can practise too: take or skip a real old idea with the name and date hidden, then see what happened. None of this counts for the paper account or the "Ready for real money?" check.

## The Vault

The **Vault** page, below Markets, follows the stocks and coins you choose: price, daily change, small chart and last update. You can add notes, group assets in collections and folders, and set price alerts. Click an asset to open it in Markets.

- Most US stocks and funds work, and coins that trade against the US dollar on Coinbase or Kraken. It holds up to 100 assets.
- Old prices are marked **Stale** and missing ones **No data**. SETOCX never fills gaps with made-up numbers.
- Alerts are shown inside SETOCX, only while it is running. They are checked every few minutes, so a very short price spike can be missed.
- Your Vault is stored only on your PC. It never changes the research ideas.

## Does it learn?

Every Sunday SETOCX looks for better settings and trains a small machine-learning filter on your own PC. New versions are tested on paper first and only go live if they pass fixed rules. The filter needs at least a year of price history, which is not included in this download, so until then it only says that it needs more data. The first training on real history since 2020 found no edge.

## If something goes wrong

- **"Some files are missing":** you opened `setup.bat` inside the ZIP. Do step 2 first.
- **The install stopped:** check your internet and run `setup.bat` again. It continues where it stopped.
- **Python could not be installed:** install Python 3.12 from [python.org](https://www.python.org/downloads/), then run `setup.bat` again.
- **The shortcut stopped working:** the folder was moved. Run `setup.bat` again from its new place.

## Remove it

Delete the folder and the desktop shortcut. To remove its data too, delete the `SETOCX` folders in `%APPDATA%` and `%LOCALAPPDATA%`. Remove your keys first with the **Remove** buttons in Settings.

## Licence

Copyright (c) 2026 the repository owner. All rights reserved. You may download and run SETOCX for personal, non-commercial use. You may not modify, redistribute or sell it without written permission. See [LICENSE](LICENSE). To share it, send people the link to this page.

`setocx/vendor/` holds Inter and TradingView Lightweight Charts, which keep their own licences.

## Technical notes

- `tradebot/`: rules engine, backtests, paper tracking and the weekly learning job. See [its README](tradebot/README.md).
- `desktop/`: the local app on http://127.0.0.1:8765. See [its README](desktop/README.md).
- `setocx/`: the dashboard pages. `tools/`: scripts for long studies.
- Tests: run `python -m pytest -q` in `tradebot`, and `python -m pytest -q tests` in `desktop` with `PYTHONPATH=.;../tradebot`.
- Tests also run on Windows at GitHub for every change (`.github/workflows/tests.yml`). The screen tests need `desktop/requirements-dev.txt` and Edge or Chrome, and are skipped without them.
- `requirements-lock.txt` holds the exact package versions SETOCX is tested with. `setup.bat` installs those.
- **Self-check:** SETOCX says so on every page, and in one Windows message, when prices, virtual trades or backups stop. It can't warn you while it is closed.
- **Real costs, a second calculation and all tests tried** are on My trades. See Amendments 11 and 12 in `tradebot/docs/CHAMPION_CHALLENGER.md` and the list in `tradebot/docs/TESTS_TRIED.md`.
- **Stays open:** `desktop/watch.pyw --install` makes a Windows task that opens SETOCX again within 10 minutes if it closes, and a "Stop SETOCX" shortcut to close it on purpose. `--remove` takes both away.
- **Backups:** made every day on this PC. Choose a second folder in Settings under Storage, for example a USB stick. Once a week SETOCX checks that the newest copies can be read back. API keys are never in them.

## Ask SETOCX and the AI council (optional)

- **Ask SETOCX** (button at the bottom right) follows commands and answers questions, by typing or voice (Ctrl+Space to talk). Say "open my Vault", "show me Tesla", "what's gold at?", "read my alerts", "add Netflix to my Vault" or "tell me when Bitcoin goes above 70,000". Commands come from a fixed list and work without AI. Ask "will Bitcoin go up tomorrow?" or "which stock will go up?" for a forecast with its chance and its track record. Choose the voice and its speed in Settings. Anything that changes your Vault waits for your yes. It never trades, and it cannot touch keys, engine rules, the paper test or simulator positions. It uses NVIDIA, or Google Gemini if you add a Google AI Studio key in Settings.
- **AI council**: with both an NVIDIA and a Google key, the two AIs each judge a new idea, then see each other's reasoning once. If both are against it, Claude Opus is not asked, except for a random 1 in 5 as a check. The council can only take ideas off the Opus list. Every idea is still paper-tracked.
- **Privacy**: your questions, idea data and headlines go to the AI you choose. Google's free tier may use them to improve its products. In Edge, voice goes to Microsoft's online speech service.
