/* SETOCX app shell + screens. Paper-only: no broker connection, no order entry. */
(function (SX) {
  const { esc, icon, card, price, pct, chg } = SX;
  const NAV = [
    ...(window.SX_DESKTOP
      ? [
          ["today", "Today", "star"],
          ["paper", "My trades", "trend"],
          ["time", "Time machine", "clock"],
        ]
      : []),
    ["overview", "Overview", "home"],
    ["markets", "Markets", "markets"],
    ["vault", "Vault", "vault"],
    ["intelligence", "Intelligence", "news"],
    ["research", "Research", "research"],
    ["analytics", "Analytics", "analytics"],
    ["simulator", "Simulator", "sim"],
    ["settings", "Settings", "settings"],
  ];
  const qt = new URLSearchParams(location.search).get("theme");
  if (qt) localStorage.setItem("sx.theme", qt);
  const S = {
    route: "overview",
    feed: null,
    period: "1D",
    asset: "SPY",
    mTab: "stock",
    mQ: "",
    nCat: "all",
    nSel: null,
    rSel: null,
    rTab: "for",
    theme: localStorage.getItem("sx.theme") || "light",
    defPeriod: localStorage.getItem("sx.period") || "1D",
    api: localStorage.getItem("sx.api") || "",
    toast: "",
  };
  const $ = (s) => document.querySelector(s);
  const allIdeas = () => [...S.feed.ideas, ...S.feed.watchlist];
  function applyTheme() {
    const t = S.theme === "system" ? (matchMedia("(prefers-color-scheme:dark)").matches ? "dark" : "light") : S.theme;
    document.documentElement.dataset.theme = t;
  }
  function toast(m) {
    S.toast = m;
    const e = document.createElement("div");
    e.className = "toast";
    e.textContent = m;
    document.body.appendChild(e);
    setTimeout(() => e.remove(), 2200);
  }
  const demoPill = () => (S.feed.isDemo ? '<span class="pill demo" title="All values are synthetic">DEMO DATA</span>' : "");
  const dis = () =>
    '<p class="small mut" style="margin-top:24px">Charts: TradingView Lightweight Charts™ by <a href="https://www.tradingview.com/" target="_blank" rel="noopener">TradingView, Inc.</a> Not financial advice. SETOCX is a paper-only research tool: it has no broker connection and cannot place trades.</p>';

  /* ---------- screens ---------- */
  const V = {};
  V.overview = () => {
    const f = S.feed,
      t = [...f.ideas, ...f.watchlist].find((i) => !i.dataFault && (i.opus || {}).status !== "rejected"),
      last = t ? SX.asset(t.ticker).last : NaN,
      ms = f.marketStatus || { us: "closed", crypto: "24/7" },
      tp = t ? SX.prices(t.ticker, "1D") : [],
      ch = SX.changePct(tp),
      open = ms.us === "open";
    const spy = SX.prices(S.asset, S.period);
    return `<div class="pagehead"><div><h1>Welcome back</h1><p class="sub">Market research and hypotheses, ranked for review.</p></div>
 <div class="card surface" style="padding:12px 16px;display:flex;gap:12px;align-items:center"><span class="dot ${open ? "pos" : "warn"}"></span><div><b>US market ${esc(ms.us)}</b><div class="small mut">Crypto ${esc(ms.crypto)} · ${new Date().toLocaleString("en-GB", { timeZone: "Europe/London", weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })} UK</div></div></div></div>
 <div class="grid g4">${f.markets.length ? f.markets.map(SX.marketCard).join("") : '<div style="grid-column:1/-1">' + SX.empty("No market data yet.") + "</div>"}</div>
 <div class="grid g21" style="margin-top:16px">
 ${
   !t
     ? `<section class="card"><h2>Top research hypothesis</h2>${SX.empty("No setups meet the bar right now.")}</section>`
     : `<section class="card"><div class="grid" style="grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);gap:24px">
  <div><span class="badge">${icon("star", 18)} Top research hypothesis</span>
  <div class="asset" style="margin:16px 0">${SX.mono(t.ticker, 1)}<span><h1 style="font-size:26px">${esc(t.ticker)}</h1><span class="mut">${esc(SX.asset(t.ticker).name)}</span></span><span style="margin-left:auto;text-align:right"><div class="num" style="font-size:26px;font-weight:600">${price(isFinite(last) ? last : null)}</div>${chg(ch)}<div class="small mut">Idea entry ${price(t.entry)}</div></span></div>
  <div>${SX.sigTag(t)} ${SX.unvalidated(t)} ${SX.strength(t)}</div><p>${esc(t.hypothesis)}</p>${SX.spark(tp, 400, 150).replace('class="spark"', 'style="width:100%;height:150px"')}</div>
  <div style="border-left:1px solid var(--border);padding-left:24px"><h3>Why this hypothesis?</h3>${SX.checks(t.evidenceFor, "pos")}<h3>Against</h3>${SX.checks(t.evidenceAgainst, "neg")}<button class="btn full" data-act="research" data-id="${t.id}">${icon("trend")} View details</button></div></div></section>`
 }
 ${card(
   "Live news".replace("Live", "Latest"),
   f.news.length
     ? f.news
         .slice(0, 4)
         .map((n) => SX.newsRow(n))
         .join("")
     : SX.empty("No news yet."),
   '<a href="#/intelligence" class="small">See all →</a>',
 )}</div>
 <div class="grid g2" style="margin-top:16px">
 ${card("Research signals", f.ideas.length + f.watchlist.length ? signalTable(f.ideas.concat(f.watchlist).slice(0, 6)) : SX.empty("No setups meet the bar right now."), '<a href="#/research" class="small">See all →</a>')}
 ${card("Market overview", `<div class="row" style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><div class="num"><b>${esc(S.asset)}</b> ${isFinite(SX.asset(S.asset).last) ? price(SX.asset(S.asset).last) : "—"} ${chg(SX.changePct(spy))}</div>${SX.seg(SX.PERIODS, S.period, "period")}</div><div class="chart" id="ch1" role="img" aria-label="Price chart"></div>`)}</div>${dis()}`;
  };
  function signalTable(l) {
    return `<table><thead><tr><th>Asset</th><th>Signal</th><th class="r">Strength</th><th>Hypothesis</th><th class="r">Time</th></tr></thead><tbody>${l.map((i) => `<tr class="row" data-act="research" data-id="${i.id}"><td>${SX.asset_(i.ticker)}</td><td>${SX.sigTag(i)}</td><td class="r num">${i.confidence}/100</td><td class="small">${esc(i.hypothesis.split(".")[0])}</td><td class="r small mut">${SX.ago(i.createdAt)}</td></tr>`).join("")}</tbody></table><p class="small mut" style="margin:8px 0 0">Strength is an unvalidated demo score, not a probability.</p>`;
  }
  V.markets = () => {
    const ml = document.getElementById("mlist"),
      mtop = ml ? ml.scrollTop : 0;
    if (mtop)
      setTimeout(() => {
        const e = document.getElementById("mlist");
        if (e) e.scrollTop = mtop;
      }, 0);
    const mt = S.mTab === "metal",
      me = SX.metal(S.asset),
      u = (mt ? SX.metals() : SX.universe).filter(
        (a) => (mt || a.assetClass === S.mTab) && (a.symbol + a.name).toLowerCase().includes(S.mQ.toLowerCase()),
      ),
      a = SX.asset(S.asset),
      p = SX.prices(S.asset, S.period),
      hi = Math.max(...p.map((x) => x.c)),
      lo = Math.min(...p.map((x) => x.c));
    return `<div class="pagehead"><div><h1>Markets</h1><p class="sub">Watchlists and price charts.</p></div>${demoPill()}</div>
 <div class="grid g12"><section class="card"><div class="cardhead">${SX.seg(window.SX_DESKTOP ? ["Stocks", "Crypto", "Metals"] : ["Stocks", "Crypto"], { stock: "Stocks", crypto: "Crypto", metal: "Metals" }[S.mTab], "mtab")}<input id="mq" placeholder="Filter assets" value="${esc(S.mQ)}" aria-label="Filter assets" style="height:36px;border:1px solid var(--border);border-radius:10px;padding:0 12px;background:var(--surface);color:var(--text);font:inherit;width:140px"></div>
 ${
   u.length
     ? `<div id="mlist" tabindex="0" role="region" aria-label="Assets" style="max-height:560px;overflow-y:auto"><table><tbody>${u
         .map((x) => {
           const pp = SX.prices(x.symbol, "1D");
           return `<tr class="row${x.symbol === S.asset ? " sel" : ""}" data-act="asset" data-sym="${x.symbol}"><td>${SX.asset_(x.symbol)}</td><td class="r num">${price(x.last)}</td><td class="r">${chg(SX.changePct(pp))}</td></tr>`;
         })
         .join("")}</tbody></table></div>`
     : SX.empty(mt && !S.mQ ? "Loading metals…" : "No assets match your filter.")
 }${mt ? '<p class="small mut" style="margin:12px 0 0">These are US funds and shares that follow a metal. The price is for one share, not one ounce. There is no diamond price, because no free source is reliable.</p>' : ""}</section>
 <section class="card"><div class="cardhead"><div class="asset">${SX.mono(a.symbol, 1)}<span><h2>${esc(a.symbol)}</h2><span class="mut">${esc(a.name)}</span></span></div><div style="text-align:right"><div class="num" style="font-size:24px;font-weight:600">${price(a.last)}</div>${chg(SX.changePct(p))}</div></div>
 <div style="margin-bottom:8px">${SX.seg(SX.PERIODS, S.period, "period")}</div><div class="chart" id="ch1"></div>
 <dl class="kv" style="margin-top:16px">${me ? `<dt>What it is</dt><dd>${esc(me.what)}</dd>${me.spot ? `<dt>${esc(me.name)} spot price</dt><dd class="num"><b>${price(me.spot.price)}</b> per ${esc(me.spot.unit)}${me.spot.old ? ' <span class="tag stale">OLD</span>' : ""}<br><span class="small mut">Indicative, from gold-api.com, ${SX.time(me.spot.updatedAt * 1000)} UK. Not used for charts or alerts.</span></dd>` : ""}<dt>Fund price</dt><dd>${esc(me.reason || "Live")}</dd>` : ""}<dt>Asset class</dt><dd>${esc(me ? "metal" : a.assetClass)}</dd><dt>Range (${S.period})</dt><dd class="num">${price(lo)} – ${price(hi)}</dd><dt>Data</dt><dd>${S.feed.isDemo ? "Synthetic demo" : "Live"}</dd></dl></section></div>${dis()}`;
  };
  V.intelligence = () => {
    if (!S.feed.news.length)
      return `<div class="pagehead"><div><h1>Intelligence</h1></div>${demoPill()}</div>${SX.empty("No news yet.")}${dis()}`;
    const cats = ["all", "earnings", "macro", "regulation", "deal", "product", "crypto"],
      l = S.feed.news.filter((n) => S.nCat === "all" || n.category === S.nCat),
      n = S.feed.news.find((x) => x.id === S.nSel) || l[0];
    return `<div class="pagehead"><div><h1>Intelligence</h1><p class="sub">News, sources and sentiment. Sample headlines only in demo mode.</p></div>${demoPill()}</div>
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px">${cats.map((c) => `<button class="chip${c === S.nCat ? " on" : ""}" data-act="ncat" data-v="${c}">${c[0].toUpperCase() + c.slice(1)}</button>`).join("")}</div>
 <div class="grid g12"><section class="card">${l.length ? l.map((x) => SX.newsRow(x, n && x.id === n.id)).join("") : SX.empty("No news in this category.")}</section>
 ${
   n
     ? `<section class="card"><span class="tag">${esc(n.category.toUpperCase())}</span><h1 style="font-size:22px;margin:12px 0 8px">${esc(n.headline)}</h1><p class="small mut">${esc(n.source)} · ${SX.time(n.publishedAt)} UK · ${SX.ago(n.publishedAt)}</p><p>${esc(n.summary)}</p>
 <dl class="kv"><dt>Sentiment</dt><dd class="${n.sentiment >= 0 ? "up" : "down"}">${n.sentiment > 0 ? "+" : ""}${n.sentiment} (${n.sentiment > 0.15 ? "positive" : n.sentiment < -0.15 ? "negative" : "neutral"})</dd><dt>Tagged</dt><dd>${n.tickers.join(", ")}</dd><dt>Move since publish</dt><dd class="num">${n.moveSincePct != null ? pct(n.moveSincePct) : "n/a"}</dd></dl>
 <p class="small mut">"Move since" is the price change after publication. It does not mean the news caused it.</p>${/^https?:\/\//i.test(n.url || "") ? `<p><a class="btn sm" href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">Read the article</a></p>` : ""}${n.tickers.map((t) => `<button class="btn sec sm" data-act="asset" data-sym="${t}">Open ${t}</button>`).join(" ")}</section>`
     : ""
 }</div>${dis()}`;
  };
  V.research = () => {
    const l = allIdeas();
    if (!l.length)
      return `<div class="pagehead"><div><h1>Research</h1><p class="sub">Hypotheses with evidence for and against.</p></div>${demoPill()}</div>${SX.empty("No setups meet the bar right now.")}${dis()}`;
    const i = l.find((x) => x.id === S.rSel) || l[0],
      stale = (Date.now() - Date.parse(i.dataAsOf)) / 6e4,
      r = i.risk;
    return `<div class="pagehead"><div><h1>Research</h1><p class="sub">Hypotheses with evidence for and against. None are validated.</p></div>${demoPill()}</div>
 <div class="grid g12"><div class="stack">${l.map((x) => `<button class="card click${x.id === i.id ? " sel" : ""}" style="width:100%;text-align:left" data-act="research" data-id="${x.id}"><div class="cardhead" style="margin:0 0 8px">${SX.asset_(x.ticker)}<span>${SX.sigTag(x)}</span></div><p class="small" style="margin:0">${esc(x.hypothesis)}</p></button>`).join("")}</div>
 <section class="card"><div class="cardhead"><div class="asset">${SX.mono(i.ticker, 1)}<span><h1 style="font-size:24px">${esc(i.ticker)}</h1><span class="mut">${esc(SX.asset(i.ticker).name)}</span></span></div><div>${SX.sigTag(i)} ${SX.unvalidated(i)}</div></div>
 <p>${esc(i.hypothesis)}</p><p class="small mut">${SX.strength(i)} · Data as of ${SX.time(i.dataAsOf)} UK (${Math.round(stale)}m old)${S.feed.isDemo ? " · synthetic" : ""}</p>
 <div class="chart sm" id="ch1"></div>
 <div style="margin:16px 0 8px">${SX.seg(["for", "against", "risk"], S.rTab, "rtab").replace(">for<", ">Evidence for<").replace(">against<", ">Evidence against<").replace(">risk<", ">Risk<")}</div>
 ${
   S.rTab === "for"
     ? i.evidenceFor.length
       ? SX.checks(i.evidenceFor, "pos")
       : SX.empty("No supporting evidence.")
     : S.rTab === "against"
       ? i.evidenceAgainst.length
         ? SX.checks(i.evidenceAgainst, "neg")
         : SX.empty("No contradicting evidence found.")
       : `<dl class="kv"><dt>Reference stop</dt><dd class="num">${r.stopPct}% (${price(i.stop)})</dd><dt>Reference target</dt><dd class="num">${price(i.target)}</dd><dt>Reward / risk</dt><dd class="num">${i.riskReward}:1</dd><dt>Est. cost</dt><dd class="num">${r.costR}R</dd><dt>Earnings in window</dt><dd>${r.earningsInWindow == null ? "n/a" : r.earningsInWindow ? "Yes" : "No"}</dd><dt>Liquidity</dt><dd>${r.liquidityOk ? "OK" : "Poor"}</dd><dt>Expires</dt><dd>${SX.left(i.expiresAt)}</dd></dl><p class="small mut">Levels are reference values for study, not instructions.</p>`
 }
 <div style="margin-top:16px"><button class="btn sec" data-act="addsim" data-sym="${i.ticker}" data-side="${i.direction}">Add hypothetical position</button></div></section></div>${dis()}`;
  };
  V.analytics = () => {
    const a = SX.analytics(),
      b = a.benchmarks,
      tr = a.paper && a.paper.trackRecord,
      bt = a.backtest;
    return `<div class="pagehead"><div><h1>Analytics</h1><p class="sub">${SX.live ? "Only tracked results appear here." : "Only tracked results appear here. Benchmarks show demo data until live data is connected."}</p></div>${demoPill()}</div>
 <div class="grid g11"><section class="card"><h2 style="margin-bottom:12px">Paper performance</h2>${a.paper ? (tr.paperTrades < 30 ? SX.empty(`Not enough data yet (${tr.paperTrades}/30 paper trades).`) : `<div class="grid g11"><div><div class="small mut">Hit rate</div><div class="num" style="font-size:28px;font-weight:600">${Math.round(tr.hitRate * 100)}%</div></div><div><div class="small mut">Average R</div><div class="num" style="font-size:28px;font-weight:600">${tr.avgR}</div></div></div>`) : SX.empty("No results yet. The paper track record starts once the engine records ideas.")}</section>
 <section class="card"><h2 style="margin-bottom:12px">Drawdown</h2>${a.paper && a.paper.drawdownR && a.paper.drawdownR.length ? `<div class="num" style="font-size:28px;font-weight:600">${Math.min(...a.paper.drawdownR.map((x) => x.dd)).toFixed(2)}R</div><div class="small mut">Max drawdown (paper)</div>` : SX.empty("No results yet.")}</section></div>
 <div class="grid g11" style="margin-top:16px"><section class="card"><div class="cardhead"><h2>Benchmarks (indexed to 100)</h2>${demoPill()}</div><div class="chart sm" id="ch1"></div><p class="small mut">${SX.live ? "SPY and BTC, daily closes." : "SPY and BTC demo series, 1 year, for layout only."}</p></section>
 <section class="card"><h2 style="margin-bottom:12px">Model evaluation</h2>${bt ? (bt.isSynthetic ? '<div class="note">Synthetic test, not performance. No headline numbers are shown.</div>' : `<dl class="kv"><dt>Model</dt><dd>${esc(bt.modelVersion)}</dd><dt>Period</dt><dd>${SX.time(bt.period.start)} – ${SX.time(bt.period.end)}</dd></dl>`) : SX.empty("No results yet. No backtest has been run, so no win rate or accuracy is shown.")}
 <dl class="kv" style="margin-top:16px"><dt>Validation status</dt><dd>Unvalidated</dd></dl></section></div>${dis()}`;
  };
  V.simulator = () => {
    const ac = SX.sim.account(),
      l = SX.sim.list(),
      open = l.filter((p) => p.exitPrice == null),
      cl = l.filter((p) => p.exitPrice != null);
    return `<div class="pagehead"><div><h1>Simulator</h1><p class="sub">Virtual money only. Hypothetical positions, no orders, no broker.</p></div>${demoPill()}</div>
 <div class="grid g4"><div class="card"><div class="small mut">Virtual balance</div><div class="num" style="font-size:24px;font-weight:600">${price(ac.equity)}</div></div><div class="card"><div class="small mut">Virtual cash</div><div class="num" style="font-size:24px;font-weight:600">${price(ac.cash)}</div></div><div class="card"><div class="small mut">Unrealised P&amp;L</div><div class="num" style="font-size:24px;font-weight:600">${price(ac.unrealisedPnl)}</div></div><div class="card"><div class="small mut">Realised P&amp;L</div><div class="num" style="font-size:24px;font-weight:600">${price(ac.realisedPnl)}</div></div></div>
 <div class="grid g21" style="margin-top:16px"><div class="stack">${card("Open hypothetical positions", open.length ? `<table><thead><tr><th>Asset</th><th>Side</th><th class="r">Qty</th><th class="r">Entry</th><th class="r">Mark</th><th class="r">P&amp;L</th><th></th></tr></thead><tbody>${open.map((p) => `<tr><td>${SX.asset_(p.symbol)}</td><td>${p.side}</td><td class="r num">${p.qty}</td><td class="r num">${price(p.entryPrice)}</td><td class="r num">${price(p.markPrice)}</td><td class="r num">${price(p.pnl)}</td><td class="r"><button class="btn sec sm" data-act="simclose" data-id="${p.id}">Close</button></td></tr>`).join("")}</tbody></table>` : SX.empty("No hypothetical positions yet."))}
 ${card("Experiment history", cl.length ? `<table><thead><tr><th>Asset</th><th>Side</th><th class="r">Entry</th><th class="r">Exit</th><th class="r">P&amp;L</th><th class="r">Closed</th></tr></thead><tbody>${cl.map((p) => `<tr><td>${SX.asset_(p.symbol)}</td><td>${p.side}</td><td class="r num">${price(p.entryPrice)}</td><td class="r num">${price(p.exitPrice)}</td><td class="r num">${price(p.pnl)}</td><td class="r small mut">${SX.ago(p.closedAt)}</td></tr>`).join("")}</tbody></table>` : SX.empty("No closed experiments yet."))}</div>
 <section class="card"><h2 style="margin-bottom:12px">Add hypothetical position</h2><form id="simform"><div class="field"><label for="sf1">Asset</label><select id="sf1">${SX.universe.map((u) => `<option value="${u.symbol}"${u.symbol === S.simSym ? " selected" : ""}>${u.symbol} · ${esc(u.name)}</option>`).join("")}</select></div><div class="field"><label for="sf2">Direction</label><select id="sf2"><option value="long"${S.simSide !== "short" ? " selected" : ""}>Long</option><option value="short"${S.simSide === "short" ? " selected" : ""}>Short</option></select></div><div class="field"><label for="sf3">Quantity</label><input id="sf3" type="number" min="0.0001" step="any" value="${esc(S.simQty ?? 1)}" required></div><button class="btn full" type="submit">Add hypothetical position</button></form>
 <p class="small mut" style="margin-top:12px">Entry uses the latest ${S.feed.isDemo ? "static demo " : ""}price. ${S.feed.isDemo ? "P&amp;L stays at 0 until live data is connected." : ""}</p><button class="btn sec sm" data-act="simreset" style="margin-top:8px">Reset simulator</button></section></div>${dis()}`;
  };
  V.settings = () => `<div class="pagehead"><div><h1>Settings</h1><p class="sub">Appearance, preferences and data sources.</p></div></div>
 <div class="grid g11"><div class="stack">${card("Appearance", `<div class="field"><label>Theme</label>${SX.seg(["light", "dark", "system"], S.theme, "theme")}</div>`)}
 ${card("Preferences", `<div class="field"><label>Default chart period</label>${SX.seg(SX.PERIODS, S.defPeriod, "defperiod")}</div>`)}
 ${card("General", `<dl class="kv">${SX.live ? "" : "<dt>Version</dt><dd>Design build</dd>"}<dt>Mode</dt><dd>Paper only, no execution</dd><dt>Markets</dt><dd>US stocks, crypto</dd><dt>Charts</dt><dd>TradingView Lightweight Charts™ by <a href="https://www.tradingview.com/" target="_blank" rel="noopener">TradingView, Inc.</a></dd></dl>`)}</div>
 <div class="stack">${card("Data sources", `<table><tbody>${S.feed.sources.map((s) => `<tr><td>${esc(s.name)}</td><td class="r small mut">${SX.time(s.lastOkAt)}</td><td class="r" style="white-space:normal;overflow-wrap:anywhere"><span class="dot ${s.fault ? "neg" : s.stale ? "warn" : "pos"}"></span>${s.fault ? esc(s.error) : s.stale ? "Stale" : s.standby ? "Backup, not needed now" : "OK"}</td></tr>`).join("")}</tbody></table>`)}
 ${SX.live ? "" : card("Engine API", `<div class="field"><label for="api">Base URL (optional)</label><input id="api" placeholder="http://localhost:8000" value="${esc(S.api)}"></div><button class="btn sec sm" data-act="apitest">Test connection</button><p class="small mut">${SX.live ? "Connected to the engine." : "Engine not reachable, showing demo data."} Save a URL and reload to switch.</p>`)}</div></div>`;

  /* ---------- shell ---------- */
  function status() {
    const f = S.feed;
    if (f.offline) return ["neg", "Not updating", "Last update " + SX.time(f.generatedAt)];
    if (f.isDemo) return ["warn", "DEMO DATA", "Not live"];
    if (!f.sources.length) return ["warn", "Connected", "No sources reporting yet"];
    const bad = f.sources.find((s) => s.fault);
    if (bad) return ["neg", "Price feed problem", bad.error];
    const st = f.sources.some((s) => s.stale);
    return st ? ["warn", "Degraded", "A source is stale"] : ["pos", "Live Data", "Updated " + SX.time(f.generatedAt)];
  }
  const conn = () => {
    const [d, t1, t2] = status();
    return `<div><b><span class="dot ${d}"></span>${t1}</b>${esc(t2)}</div>`;
  };
  function shell() {
    return `<div class="app"><aside class="sidebar"><div class="brand"><svg width="36" height="36" viewBox="0 0 36 36" aria-hidden="true"><rect width="36" height="36" rx="10" fill="var(--text)"/><path d="M10 24l5-6 4 3 7-9" stroke="var(--bg)" stroke-width="2.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/><circle cx="26" cy="12" r="2.4" fill="#6655E8"/></svg><div><b>SETOCX</b><small>Market intelligence</small></div></div>
 <nav class="nav" aria-label="Main">${NAV.map(([id, l, ic]) => `<a href="#/${id}" data-nav="${id}" title="${l}">${icon(ic)}<span>${l}</span>${SX.navBadge ? SX.navBadge(id) : ""}</a>`).join("")}</nav>
 <div class="conn">${conn()}</div></aside>
 <div class="main"><header class="header"><div class="search">${icon("search")}<input id="gs" type="search" placeholder="Search markets, stocks or news…" autocomplete="off" aria-label="Global search"><div class="results" id="gr"></div></div><span class="spacer"></span><span class="pill hide">Paper only</span>${demoPill()}<button class="iconbtn" data-act="toggletheme" aria-label="Toggle appearance">${icon(document.documentElement.dataset.theme === "dark" ? "sun" : "moon")}</button><span class="avatar" title="Profile">S</span></header>
 <main class="content" id="view"></main></div></div>`;
  }
  function render() {
    const v = $("#view");
    SX.clearCharts();
    v.innerHTML = V[S.route]();
    document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === S.route));
    document.title = "SETOCX · " + NAV.find((n) => n[0] === S.route)[1];
    mountCharts();
  }
  function mountCharts() {
    const el = $("#ch1");
    if (!el) return;
    if (S.route === "analytics") {
      const b = SX.analytics().benchmarks,
        n = (a) => a.map((p) => ({ t: p.t, c: (p.c / a[0].c) * 100 }));
      SX.mountChart(el, [
        { data: n(b.SPY), color: SX.css("--accent"), area: false, title: "SPY" },
        { data: n(b.BTC), color: SX.css("--text-2"), area: false, title: "BTC" },
      ]);
    } else if (S.route === "research") {
      const i = allIdeas().find((x) => x.id === S.rSel) || allIdeas()[0];
      SX.mountChart(el, [
        {
          data: SX.prices(i.ticker, "1W"),
          range: [Math.min(i.stop, i.target, i.entry), Math.max(i.stop, i.target, i.entry)],
          lines: [
            [i.target, SX.css("--pos"), "Target"],
            [i.stop, SX.css("--neg"), "Stop"],
            [i.entry, SX.css("--text-2"), "Entry"],
          ],
        },
      ]);
    } else SX.mountChart(el, [{ data: SX.prices(S.asset, S.period) }]);
  }
  function go(r) {
    if (location.hash !== "#/" + r) location.hash = "#/" + r;
    else {
      S.route = r;
      render();
    }
  }
  function route() {
    const r = location.hash.replace("#/", "");
    const g = $("#gs");
    if (g && r !== S.route) {
      g.value = "";
      $("#gr")?.classList.remove("open");
    }
    S.route = V[r] ? r : V.today ? "today" : "overview";
    if (S.feed) render();
  }
  /* global search */
  function search(q) {
    const R = $("#gr");
    q = q.trim().toLowerCase();
    if (!q) {
      R.classList.remove("open");
      return;
    }
    const a = SX.universe
        .concat(SX.extraAssets())
        .filter((u) => (u.symbol + u.name).toLowerCase().includes(q))
        .slice(0, 5),
      n = S.feed.news.filter((x) => x.headline.toLowerCase().includes(q)).slice(0, 4);
    R.innerHTML =
      (a.length
        ? "<h6>Assets</h6>" +
          a
            .map(
              (u) =>
                `<button data-act="asset" data-sym="${u.symbol}">${SX.mono(u.symbol)}<span><b>${u.symbol}</b> <span class="mut">${esc(u.name)}</span></span></button>`,
            )
            .join("")
        : "") +
        (n.length
          ? "<h6>News</h6>" + n.map((x) => `<button data-act="news" data-id="${x.id}">${esc(x.headline)}</button>`).join("")
          : "") || '<div class="empty">No results</div>';
    R.classList.add("open");
  }
  /* events */
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-act]");
    if (!t) {
      if (!e.target.closest(".search")) $("#gr")?.classList.remove("open");
      return;
    }
    const a = t.dataset.act,
      v = t.dataset.v;
    $("#gr")?.classList.remove("open");
    const A = {
      asset: () => {
        S.asset = t.dataset.sym;
        S.mTab = SX.tabOf(S.asset);
        go("markets");
        if (S.route === "markets") render();
      },
      period: () => {
        S.period = v;
        render();
      },
      mtab: () => {
        S.mTab = { Stocks: "stock", Crypto: "crypto", Metals: "metal" }[v];
        S.mQ = "";
        const x = S.mTab === "metal" ? SX.metals()[0] : SX.universe.find((u) => u.assetClass === S.mTab);
        if (x) S.asset = x.symbol;
        render();
      },
      news: () => {
        S.nSel = t.dataset.id;
        S.nCat = "all";
        go("intelligence");
        render();
      },
      ncat: () => {
        S.nCat = v;
        S.nSel = null;
        render();
      },
      research: () => {
        S.rSel = t.dataset.id;
        S.rTab = "for";
        go("research");
        render();
      },
      rtab: () => {
        S.rTab = { "Evidence for": "for", "Evidence against": "against", Risk: "risk" }[v];
        render();
      },
      addsim: () => {
        S.simSym = t.dataset.sym;
        S.simSide = t.dataset.side;
        go("simulator");
        render();
      },
      simclose: async () => {
        try {
          await SX.sim.close(t.dataset.id);
          toast("Position closed");
        } catch (x) {
          toast("Could not close position");
        }
        render();
      },
      simreset: () => {
        if (SX.live) {
          toast("Reset is available in demo mode only");
          return;
        }
        if (confirm("Reset the virtual simulator? This clears all hypothetical positions.")) {
          SX.sim.reset();
          render();
        }
      },
      theme: () => {
        S.theme = v;
        localStorage.setItem("sx.theme", v);
        applyTheme();
        render();
      },
      defperiod: () => {
        S.defPeriod = v;
        S.period = v;
        localStorage.setItem("sx.period", v);
        render();
      },
      toggletheme: () => {
        S.theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
        localStorage.setItem("sx.theme", S.theme);
        applyTheme();
        boot(true);
      },
      apitest: async () => {
        const b = ($("#api").value || "").replace(/\/$/, "");
        S.api = b;
        localStorage.setItem("sx.api", b);
        try {
          const r = await fetch((b || SX.apiBase()) + "/api/health");
          toast(r.ok ? "Engine reachable. Reload to use it." : "Engine responded with " + r.status);
        } catch (x) {
          toast("Cannot reach engine");
        }
      },
    };
    const fn = A[a] || (SX.actions || {})[a];
    fn && fn(t);
  });
  /* keep what was typed in the simulator form when the screen refreshes */
  document.addEventListener("input", (e) => {
    const k = { sf1: "simSym", sf2: "simSide", sf3: "simQty" }[e.target.id];
    if (k) S[k] = e.target.value;
  });
  document.addEventListener("input", (e) => {
    if (e.target.id === "gs") search(e.target.value);
    if (e.target.id === "mq") {
      S.mQ = e.target.value;
      const p = e.target.selectionStart;
      render();
      const m = $("#mq");
      m.focus();
      m.setSelectionRange(p, p);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.id === "gs") {
      if (e.key === "Enter") $("#gr button")?.click();
      if (e.key === "Escape") {
        e.target.value = "";
        search("");
      }
    }
  });
  document.addEventListener("submit", (e) => {
    if (e.target.id === "simform") {
      e.preventDefault();
      (async () => {
        try {
          await SX.sim.add($("#sf1").value, $("#sf2").value, +$("#sf3").value);
          toast("Hypothetical position added");
          S.simQty = 1;
        } catch (x) {
          toast(
            /[a-z]/i.test(x.message) && !/fetch|abort/i.test(x.message) ? x.message : "Could not add position (SETOCX is not answering)",
          );
        }
        render();
      })();
    }
  });
  window.addEventListener("hashchange", route);
  let rt;
  SX.onUpdate = () => {
    clearTimeout(rt);
    rt = setTimeout(
      () => S.feed && document.getElementById("view") && !document.activeElement.matches("input,select,textarea") && render(),
      150,
    );
  };
  async function boot(keep) {
    if (!keep) {
      S.feed = await SX.loadFeed();
      if (!SX.universe.some((u) => u.symbol === S.asset) && !SX.metal(S.asset)) S.asset = (SX.universe[0] || {}).symbol || "SPY";
    }
    S.period = S.defPeriod;
    document.getElementById("root").innerHTML = shell();
    route();
    render();
  }
  SX.hook = {
    S,
    V,
    render,
    toast,
    go,
    allIdeas,
    boot,
    openAsset: (s) => {
      S.asset = s;
      S.mTab = SX.tabOf(s);
      S.mQ = "";
      go("markets");
      render();
    },
    setTheme: (v) => {
      S.theme = v;
      localStorage.setItem("sx.theme", v);
      applyTheme();
      boot(true);
    },
  };
  applyTheme();
  boot().then(() => {
    setInterval(async () => {
      if (!SX.live && !window.SX_DESKTOP) return;
      try {
        S.feed = await SX.loadFeed();
        $(".conn").innerHTML = conn();
        SX.live && !document.activeElement.matches("input") && render();
      } catch (e) {}
    }, 60000);
  });
})(window.SX);
