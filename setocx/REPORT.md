# SETOCX UI report (v1.0 design build)
Run: `cd /mnt/project-files/setocx && python3 -m http.server` then open http://localhost:8000. Files: tokens.css (design tokens), styles.css, ui.js (component library), data.js (DEMO data shaped like SPEC 4/4b), app.js (shell + 7 screens). Screenshots in shots/.
## Deviations from the reference image (per SENTINEL rules)
- No confidence %, no logos/photos, no index values: SPY/QQQ ETF cards, ticker monograms, "Signal strength NN/100" + UNVALIDATED.
- Signals are BUY/SELL/WATCH only; Simulator uses "Add hypothetical position".
## Review round 2 (done)
Monogram badges resized (36px, 4-letter tickers fit); research chart now auto-scales to Target/Entry/Stop with last-price tag hidden; TradingView logo removed from charts with "Charts by TradingView" link in page footers and Settings > General; time column nowrap; chart top margin; analytics subtitle reworded; Stocks/Crypto tabs; Inter self-hosted (vendor/InterVariable.woff2, no rsms.me call); hero chart fills card; dark theme checked (shots/overview_dark.png); 1280/1024 checked (shots/*_1280.png, *_1024.png).
## Outstanding issues
1. Licence: lightweight-charts is Apache-2.0, which requires the NOTICE/attribution link; the NOTICE file was not in the npm package, so attribution is the visible TradingView link only. Please confirm that is acceptable.
2. Console-error check: headless Chrome logging showed no errors, but this is not a full browser-devtools audit.
3. Demo prices are static, so simulator P&L is 0 until live data.
4. loadFeed() not yet wired to /api/feed (waiting for engine v2); analytics/sim/settings still local.
5. Not visually checked: Intelligence/Simulator/Settings at 1024px, dark theme beyond Overview, mobile (<700px).
