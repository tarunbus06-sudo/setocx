/* SETOCX demo data layer. Shapes follow SPEC §4/§4b so a live /api adapter can replace loadFeed() without UI changes. ALL VALUES SYNTHETIC. */
window.SX = window.SX || {};
(function (SX) {
  const rng = (s) => () => (s = (s * 1664525 + 1013904223) % 4294967296) / 4294967296;
  const PERIODS = {
    "1D": { n: 78, step: 300 },
    "1W": { n: 84, step: 7200 },
    "1M": { n: 90, step: 28800 },
    "3M": { n: 90, step: 86400 },
    "1Y": { n: 122, step: 259200 },
  };
  const NOW = Math.floor(Date.now() / 1000 / 300) * 300;
  function walk(seed, n, last, vol, drift) {
    const r = rng(seed);
    const a = [1];
    for (let i = 1; i < n; i++) a.push(a[i - 1] * (1 + drift + (r() - 0.5) * vol));
    const k = last / a[n - 1];
    return a.map((x) => x * k);
  }
  function pts(seed, period, last, vol, drift) {
    const { n, step } = PERIODS[period];
    return walk(seed, n, last, vol, drift).map((c, i) => ({ t: NOW - (n - 1 - i) * step, c: +c.toFixed(2) }));
  }
  const U = [
    // universe
    ["SPY", "S&P 500 ETF", "stock", 612.4, 11, 0.004, 0.0004, "#6655E8"],
    ["QQQ", "Nasdaq-100 ETF", "stock", 531.2, 12, 0.005, 0.0005, "#0EA5E9"],
    ["BTC", "Bitcoin", "crypto", 98450, 13, 0.009, 0.0006, "#F59E0B"],
    ["ETH", "Ethereum", "crypto", 3410, 14, 0.011, 0.0006, "#64748B"],
    ["AAPL", "Apple Inc.", "stock", 241.3, 15, 0.006, 0.0005, "#334155"],
    ["NVDA", "NVIDIA Corp.", "stock", 138.6, 16, 0.012, 0.0008, "#16A34A"],
    ["TSLA", "Tesla Inc.", "stock", 352.7, 17, 0.015, -0.0004, "#DC2626"],
    ["MSFT", "Microsoft Corp.", "stock", 438.9, 18, 0.005, 0.0003, "#2563EB"],
    ["AMD", "Advanced Micro Devices", "stock", 124.2, 19, 0.012, 0.0004, "#EA580C"],
    ["SOL", "Solana", "crypto", 188.3, 20, 0.014, 0.0007, "#7C3AED"],
    ["AMZN", "Amazon.com Inc.", "stock", 226.1, 21, 0.007, 0.0004, "#0891B2"],
    ["META", "Meta Platforms", "stock", 601.5, 22, 0.008, -0.0002, "#2563EB"],
  ].map(([symbol, name, assetClass, last, seed, vol, drift, color]) => ({ symbol, name, assetClass, last, seed, vol, drift, color }));
  const bySym = Object.fromEntries(U.map((u) => [u.symbol, u]));
  SX.universe = U;
  const extra = {},
    metal = {};
  SX.asset = (s) =>
    bySym[s] ||
    extra[s] ||
    metal[s] || { symbol: s, name: s, assetClass: /-USD$/.test(s) ? "crypto" : "stock", color: "#747987", last: NaN };
  SX.PERIODS = Object.keys(PERIODS);
  const demoPrices = (sym, period) => {
    const u = bySym[sym];
    return pts(u.seed + Object.keys(PERIODS).indexOf(period) * 100, period, u.last, u.vol, u.drift);
  };
  SX.changePct = (a) => (a && !a.loading && !a.noRef && a.length > 1 && a[0].c ? (a[a.length - 1].c / a[0].c - 1) * 100 : null);
  const ago = (m) => new Date(Date.now() - m * 60000).toISOString();
  const news = [
    ["n1", "earnings", "Sample headline: Large-cap tech earnings beat consensus estimates", ["AAPL"], 0.6, 3, "AAPL"],
    ["n2", "product", "Sample headline: Automaker announces updated vehicle platform", ["TSLA"], 0.2, 8, "TSLA"],
    ["n3", "crypto", "Sample headline: Spot crypto funds record net inflows for the week", ["BTC"], 0.5, 14, "BTC"],
    ["n4", "deal", "Sample headline: Chipmaker signs multi-year data-centre supply agreement", ["NVDA", "AMD"], 0.7, 22, "NVDA"],
    ["n5", "macro", "Sample headline: Central bank minutes signal cautious path on rates", ["SPY"], -0.1, 35, "SPY"],
    ["n6", "regulation", "Sample headline: Regulator opens consultation on digital-asset custody rules", ["ETH"], -0.3, 51, "ETH"],
    ["n7", "earnings", "Sample headline: Cloud revenue growth slows slightly versus prior quarter", ["MSFT"], -0.2, 66, "MSFT"],
    ["n8", "crypto", "Sample headline: Layer-1 network reports record daily transactions", ["SOL"], 0.4, 90, "SOL"],
  ].map(([id, category, headline, tickers, sentiment, m, t0]) => ({
    id,
    category,
    headline,
    source: "DEMO WIRE",
    url: "",
    publishedAt: ago(m),
    tickers,
    sentiment,
    summary: "Synthetic placeholder text for layout purposes. Not a real article and not sourced from any publisher.",
    moveSincePct: +((rng(m)() - 0.4) * 1.6).toFixed(2),
  }));
  const ev = (kind, text, newsId) => ({ kind, text, newsId });
  const mkIdea = (i, sym, signal, dir, hyp, forE, agE, risk, mins) => {
    const a = bySym[sym],
      m = dir === "long" ? 1 : -1;
    return {
      id: "i" + i,
      ticker: sym,
      assetClass: a.assetClass,
      direction: dir,
      signal,
      confidence: [78, 71, 64, 58, 52][i - 1],
      calibrated: false,
      entry: a.last,
      stop: +(a.last * (1 - m * 0.03)).toFixed(2),
      target: +(a.last * (1 + m * 0.06)).toFixed(2),
      riskReward: 2,
      createdAt: ago(mins),
      expiresAt: new Date(Date.now() + 2 * 864e5).toISOString(),
      horizon: "1-3 days",
      hypothesis: hyp,
      evidenceFor: forE,
      evidenceAgainst: agE,
      dataAsOf: ago(mins + 2),
      validation: "unvalidated",
      risk,
      newsIds: [],
      modelVersion: "demo-0",
    };
  };
  const ideas = [
    mkIdea(
      1,
      "AAPL",
      "buy",
      "long",
      "Positive earnings coverage with price holding above its 20-period average on rising volume.",
      [
        ev("news", "3 positive headlines in 4h (avg sentiment +0.62)", "n1"),
        ev("volume", "Volume 1.6x the 20-day average"),
        ev("technical", "Close above 20-period average"),
      ],
      [ev("technical", "RSI 68, approaching overbought"), ev("risk", "Market-wide rates event within 2 days")],
      { stopPct: 3, costR: 0.05, earningsInWindow: false, liquidityOk: true },
      3,
    ),
    mkIdea(
      2,
      "BTC",
      "buy",
      "long",
      "Net inflow headlines coincide with a higher-low structure on the 1-hour chart.",
      [ev("news", "2 positive crypto-fund headlines (avg +0.50)", "n3"), ev("technical", "Higher low held on 1h")],
      [ev("volume", "Weekend volume below average"), ev("risk", "Wide intraday range raises stop risk")],
      { stopPct: 3, costR: 0.08, earningsInWindow: null, liquidityOk: true },
      9,
    ),
    mkIdea(
      3,
      "NVDA",
      "buy",
      "long",
      "Supply-agreement headlines with a breakout above the prior 5-day high.",
      [ev("news", "Deal headline, sentiment +0.70", "n4"), ev("technical", "Breakout above 5-day high")],
      [ev("technical", "Extended 9% above 50-day average"), ev("risk", "Earnings in 11 days")],
      { stopPct: 3, costR: 0.05, earningsInWindow: false, liquidityOk: true },
      14,
    ),
    mkIdea(
      4,
      "TSLA",
      "sell",
      "short",
      "Negative momentum with price rejected at resistance twice this week.",
      [ev("technical", "Two rejections at resistance"), ev("technical", "Below 20-period average")],
      [ev("news", "Product headline is mildly positive (+0.20)", "n2"), ev("risk", "High volatility; short squeezes possible")],
      { stopPct: 3, costR: 0.06, earningsInWindow: false, liquidityOk: true },
      21,
    ),
    mkIdea(
      5,
      "ETH",
      "sell",
      "short",
      "Regulatory headline pressure with weakening relative strength versus BTC.",
      [ev("news", "Negative regulation headline (-0.30)", "n6"), ev("technical", "ETH/BTC ratio at 20-day low")],
      [ev("volume", "Selling volume not elevated")],
      { stopPct: 3.5, costR: 0.08, earningsInWindow: null, liquidityOk: true },
      30,
    ),
  ];
  ideas.forEach((i) => {
    i.newsIds = news.filter((n) => n.tickers.includes(i.ticker)).map((n) => n.id);
  });
  const watch = [
    ["AMD", "Deal headline but price has not confirmed."],
    ["MSFT", "Mixed earnings tone; waiting for price direction."],
    ["SOL", "Positive network headline, volume still low."],
  ].map(([s, h], k) => ({
    ...mkIdea(
      1,
      s,
      "watch",
      "long",
      h,
      [ev("news", "Related headline present")],
      [ev("technical", "No price confirmation yet")],
      { stopPct: 3, costR: 0.06, earningsInWindow: null, liquidityOk: true },
      40 + k * 10,
    ),
    id: "w" + k,
    confidence: 40 - k * 4,
  }));
  const demoFeed = async () => {
    // swap for fetch(API+'/api/feed') when engine is ready
    const mk = (s) => {
      const u = bySym[s],
        p = SX.prices(s, "1D");
      return {
        symbol: s,
        label: `${s} · ${u.name}`,
        assetClass: u.assetClass,
        last: u.last,
        changePct: SX.changePct(p),
        sparkline: p,
        asOf: new Date().toISOString(),
        isDemo: true,
      };
    };
    return {
      generatedAt: new Date().toISOString(),
      isDemo: true,
      disclaimer: "Not financial advice.",
      ideas,
      watchlist: watch,
      news,
      markets: ["SPY", "QQQ", "BTC", "ETH"].map(mk),
      marketStatus: { us: usStatus(), crypto: "24/7" },
      sources: [{ name: "Demo generator", lastOkAt: new Date().toISOString(), stale: false }],
    };
  };
  function usStatus() {
    const p = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      weekday: "short",
      hour: "numeric",
      minute: "numeric",
      hour12: false,
    })
      .formatToParts(new Date())
      .reduce((o, x) => ((o[x.type] = x.value), o), {});
    const m = (+p.hour % 24) * 60 + +p.minute;
    if (["Sat", "Sun"].includes(p.weekday)) return "closed";
    return m >= 570 && m < 960 ? "open" : m >= 240 && m < 570 ? "pre" : m >= 960 && m < 1200 ? "post" : "closed";
  }
  const demoAnalytics = () => ({ paper: null, backtest: null, benchmarks: { SPY: SX.prices("SPY", "1Y"), BTC: SX.prices("BTC", "1Y") } });
  /* simulator: virtual money, localStorage only. Demo prices are static, so P&L stays 0 until live data exists. */
  const KEY = "setocx.sim.v1",
    START = 100000;
  const load = () => {
    try {
      return JSON.parse(localStorage.getItem(KEY)) || { pos: [] };
    } catch (e) {
      return { pos: [] };
    }
  };
  const demoSim = {
    list: () =>
      load().pos.map((p) => {
        const mark = bySym[p.symbol].last,
          m = p.side === "long" ? 1 : -1,
          pnl = p.exitPrice != null ? (p.exitPrice - p.entryPrice) * p.qty * m : (mark - p.entryPrice) * p.qty * m;
        return { ...p, markPrice: mark, pnl: +pnl.toFixed(2), pnlPct: +((pnl / (p.entryPrice * p.qty)) * 100).toFixed(2) };
      }),
    add: (symbol, side, qty, note) => {
      const d = load();
      d.pos.unshift({ id: "p" + Date.now(), symbol, side, qty, entryPrice: bySym[symbol].last, openedAt: new Date().toISOString(), note });
      localStorage.setItem(KEY, JSON.stringify(d));
    },
    close: (id) => {
      const d = load(),
        p = d.pos.find((x) => x.id === id);
      if (p) {
        p.exitPrice = bySym[p.symbol].last;
        p.closedAt = new Date().toISOString();
        localStorage.setItem(KEY, JSON.stringify(d));
      }
    },
    reset: () => localStorage.removeItem(KEY),
    account: () => {
      const l = SX.sim.list(),
        open = l.filter((p) => p.exitPrice == null),
        cl = l.filter((p) => p.exitPrice != null);
      const used = open.reduce((s, p) => s + p.entryPrice * p.qty, 0),
        real = cl.reduce((s, p) => s + p.pnl, 0),
        un = open.reduce((s, p) => s + p.pnl, 0);
      return { startingBalance: START, cash: START + real - used, equity: START + real + un, realisedPnl: real, unrealisedPnl: un };
    },
  };

  /* ---------- live adapter: GET /api/* from the SETOCX engine (localhost). Falls back to demo when unreachable. ---------- */
  SX.live = false;
  SX.onUpdate = () => {};
  SX.apiBase = () => {
    if (window.SX_DESKTOP) return "";
    const s = localStorage.getItem("sx.api");
    return s !== null && s !== "" ? s.replace(/\/$/, "") : location.port === "8000" ? "" : "http://localhost:8000";
  };
  const jf = async (p, o = {}) => {
    const c = new AbortController(),
      t = setTimeout(() => c.abort(), o.timeout || 4000);
    try {
      const r = await fetch(SX.apiBase() + p, { ...o, signal: c.signal, headers: { "Content-Type": "application/json" } });
      if (!r.ok) {
        let d = "";
        try {
          d = (await r.json()).detail;
        } catch (e) {}
        throw new Error(typeof d === "string" && d ? d : r.status);
      }
      return await r.json();
    } finally {
      clearTimeout(t);
    }
  };
  const sec = (t) => (typeof t === "number" ? (t > 1e12 ? Math.floor(t / 1000) : t) : Math.floor(Date.parse(t) / 1000));
  const RNG = { "1D": ["1h", "1w"], "1W": ["1h", "1w"], "1M": ["1h", "1m"], "3M": ["1d", "3m"], "1Y": ["1d", "1y"] };
  const pc = {},
    pend = {},
    pt = {};
  let an = null,
    simPos = [],
    simAcc = null,
    mk = {};
  const hue = (s) => {
    let h = 0;
    for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360;
    return `hsl(${h} 45% 45%)`;
  };
  SX.prices = (sym, period) => {
    if (!SX.live) return demoPrices(sym, period);
    const k = sym + "|" + period;
    if (!pend[k] && (!pc[k] || Date.now() - pt[k] > 120000)) {
      pend[k] = 1;
      const [tf, r] = RNG[period];
      jf(
        `${bySym[sym] || !(extra[sym] || metal[sym]) ? "/api/prices/" : "/api/vault/prices/"}${encodeURIComponent(sym)}?tf=${tf}&range=${r}`,
      )
        .then((a) => {
          a = a.map((p) => ({ t: sec(p.t), c: p.c }));
          pc[k] = period === "1D" ? lastDay(sym, a) : a;
        })
        .catch(() => {
          pc[k] = pc[k] || [];
        })
        .finally(() => {
          pt[k] = Date.now();
          pend[k] = 0;
          SX.onUpdate();
        });
    }
    if (pc[k]) return pc[k];
    const l = SX.asset(sym).last,
      v = isFinite(l) ? l : 0,
      n = Math.floor(Date.now() / 1000);
    return Object.assign(
      [
        { t: n - 60, c: v },
        { t: n, c: v },
      ],
      { loading: true },
    );
  };
  /* '1D' from hourly bars: coins = the last 24 hours (same start as the Vault), stocks = the last trading day, starting at the previous day's last price */
  const lastDay = (sym, a) => {
    if (!a.length) return a;
    const t = a[a.length - 1].t;
    if (SX.asset(sym).assetClass === "crypto") {
      const from = Math.min(t + 3600, Date.now() / 1000) - 86400,
        n = a.findIndex((p) => p.t + 3600 > from);
      return n > 0 && from - a[n - 1].t - 3600 < 10800 ? a.slice(n - 1) : Object.assign(a.slice(Math.max(0, n)), { noRef: true });
    }
    const d = Math.floor(t / 86400) * 86400,
      i = a.findIndex((p) => p.t >= d);
    return a.slice(Math.max(0, i - 1));
  };
  /* saved Vault assets outside the engine's list: they can be opened in Markets and found by search, but never join SX.universe */
  SX.addAssets = (l) => {
    for (const k in extra) delete extra[k];
    l.forEach((a) => {
      extra[a.symbol] = {
        symbol: a.symbol,
        name: a.name,
        assetClass: a.assetClass,
        last: a.last == null ? NaN : a.last,
        color: hue(a.symbol),
        seed: 0,
      };
    });
  };
  SX.extraAssets = () => Object.values({ ...metal, ...extra }).filter((a) => !bySym[a.symbol]);
  /* metals: funds that follow a metal. Shown in Markets without being saved, and never part of the engine's list */
  let metalCoins = [];
  SX.setMetals = (l, coins) => {
    metalCoins = coins || [];
    l.forEach((a) => {
      metal[a.symbol] = {
        ...a,
        last: a.price == null ? NaN : a.price,
        color: { GLD: "#B7860B", SLV: "#7C8794", PPLT: "#5B7C99", PALL: "#8A7F72", CPER: "#B4622D" }[a.symbol] || hue(a.symbol),
        seed: 0,
      };
    });
  };
  SX.metals = () => Object.values(metal);
  SX.metal = (s) => metal[s];
  SX.isMetal = (s) => !!metal[s] || metalCoins.includes(s);
  SX.tabOf = (s) => (metal[s] ? "metal" : SX.asset(s).assetClass);
  SX.pricesReady = (sym, period) => !SX.live || (!!pc[sym + "|" + period] && pc[sym + "|" + period].length > 1);
  SX.analytics = () => {
    if (!SX.live) return demoAnalytics();
    const b = (an && an.benchmarks) || {};
    const n = (a) => (a || []).map((p) => ({ t: sec(p.t), c: p.c }));
    return {
      paper: an ? an.paper : null,
      backtest: an ? an.backtest : null,
      benchmarks: { SPY: n(b.SPY), BTC: n(b["BTC"] || b["BTC-USD"]) },
    };
  };
  SX.sim = new Proxy(
    {},
    {
      get: (_, k) => {
        if (!SX.live) return demoSim[k];
        const L = {
          list: () => simPos.map((p) => ({ ...p, exitPrice: p.exitPrice ?? null })),
          account: () => simAcc || { startingBalance: 0, cash: 0, equity: 0, realisedPnl: 0, unrealisedPnl: 0 },
          add: async (symbol, side, qty, note) => {
            await jf("/api/sim/positions", { method: "POST", body: JSON.stringify({ symbol, side, qty, note }) });
            await refreshSim();
          },
          close: async (id) => {
            await jf(`/api/sim/positions/${id}/close`, { method: "POST", body: "{}" });
            await refreshSim();
          },
          reset: () => {},
        };
        return L[k];
      },
    },
  );
  async function refreshSim() {
    const [p, a] = await Promise.all([jf("/api/sim/positions"), jf("/api/sim/account")]);
    simPos = p;
    simAcc = a;
    SX.onUpdate();
  }
  let good = null;
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  SX.loadFeed = async (tries = window.SX_DESKTOP ? 5 : 1) => {
    try {
      const f = await jf("/api/feed", { timeout: window.SX_DESKTOP ? 20000 : 4000 });
      const sy = await jf("/api/symbols");
      SX.universe.length = 0;
      for (const k in bySym) delete bySym[k];
      sy.forEach((s) => {
        const o = { ...s, color: hue(s.symbol), seed: 0 };
        Object.defineProperty(o, "last", {
          get() {
            const m = mk[s.symbol];
            if (m != null) return m;
            const a = pc[s.symbol + "|1D"];
            return a && a.length ? a[a.length - 1].c : NaN;
          },
        });
        SX.universe.push(o);
        bySym[s.symbol] = o;
      });
      (f.markets || []).forEach((m) => {
        mk[m.symbol] = m.last;
      });
      SX.live = true;
      f.isDemo = false;
      f.ideas = f.ideas || [];
      f.watchlist = f.watchlist || [];
      f.news = f.news || [];
      f.markets = f.markets || [];
      f.sources = f.sources || [];
      jf("/api/analytics")
        .then((a) => {
          an = a;
          SX.onUpdate();
        })
        .catch(() => {});
      refreshSim().catch(() => {});
      // seed last prices for universe from 1D history so levels/sim use real marks
      good = f;
      return f;
    } catch (e) {
      SX.liveError = String(e.message || e);
      if (good) return { ...good, offline: true }; // one slow or missed answer: keep the last real numbers and say so, never swap in demo ones
      if (tries > 1) {
        await wait(2000);
        return SX.loadFeed(tries - 1);
      }
      SX.live = false;
      return demoFeed();
    }
  };
})(window.SX);
