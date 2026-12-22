/* SETOCX component library: pure functions returning HTML strings + chart helpers. */
(function (SX) {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const I = {
    // icons (stroke, currentColor)
    vault: '<path d="M6 3h12a1 1 0 0 1 1 1v17l-7-5-7 5V4a1 1 0 0 1 1-1z"/>',
    bell: '<path d="M6 10a6 6 0 0 1 12 0c0 6 2 7 2 7H4s2-1 2-7M10 21h4"/>',
    folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 3h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    note: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h3"/>',
    dots: '<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    down: '<path d="M6 9l6 6 6-6"/>',
    spark: '<path d="M12 3l2 7 7 2-7 2-2 7-2-7-7-2 7-2z"/>',
    home: '<path d="M3 11l9-8 9 8v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
    markets: '<path d="M5 21V10M12 21V4M19 21v-7"/>',
    news: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h6M7 13h10M7 16h10"/>',
    research: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-5-5"/>',
    analytics: '<path d="M3 17l6-6 4 4 8-9"/>',
    sim: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18M7 15h4"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.4 1.4M17.6 17.6L19 19M19 5l-1.4 1.4M6.4 17.6L5 19"/>',
    moon: '<path d="M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10z"/>',
    check: '<path d="M5 12l5 5 9-10"/>',
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
    star: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
    arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    trend: '<path d="M3 17l6-6 4 4 8-9"/><path d="M15 6h6v6"/>',
  };
  SX.icon = (n, w = 20) =>
    `<svg width="${w}" height="${w}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n]}</svg>`;
  SX.esc = esc;
  SX.fmt = (n) => (n >= 1000 ? n.toLocaleString("en-US", { maximumFractionDigits: n >= 10000 ? 0 : 2 }) : n.toFixed(2));
  SX.price = (n) =>
    n == null || !isFinite(n)
      ? "—"
      : n < 0
        ? "-" + SX.price(-n)
        : n > 0 && n < 1
          ? "$" + (+n.toPrecision(4)).toFixed(Math.min(10, Math.max(2, 3 - Math.floor(Math.log10(n)))))
          : "$" + SX.fmt(n);
  SX.pct = (n) => (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  SX.ago = (iso) => {
    const m = Math.max(1, Math.round((Date.now() - Date.parse(iso)) / 6e4));
    return m < 60 ? m + "m ago" : m < 1440 ? Math.round(m / 60) + "h ago" : Math.round(m / 1440) + "d ago";
  };
  SX.time = (iso) =>
    new Date(iso).toLocaleString("en-GB", {
      timeZone: "Europe/London",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  SX.left = (iso) => {
    const m = Math.round((Date.parse(iso) - Date.now()) / 6e4);
    return m <= 0 ? "expired" : m < 60 ? m + "m" : m < 2880 ? Math.round(m / 60) + "h" : Math.round(m / 1440) + "d";
  };
  const chg = (n) =>
    n == null || !isFinite(n)
      ? '<span class="chg mut" title="Not enough price data">—</span>'
      : `<span class="chg num ${n >= 0 ? "up" : "down"}">${n >= 0 ? "▲" : "▼"} ${SX.pct(n)}</span>`;
  SX.chg = chg;
  SX.mono = (sym, lg) => {
    const a = SX.asset(sym);
    return `<span class="logo${lg ? " lg" : ""}" style="background:${a ? a.color : "#747987"}" aria-hidden="true">${esc(sym.replace(/-USD$/, "").slice(0, 4))}</span>`;
  };
  SX.asset_ = (sym, sub) =>
    `<span class="asset">${SX.mono(sym)}<span><b>${esc(sym)}</b><small>${esc(sub ?? (SX.asset(sym) || {}).name ?? "")}</small></span></span>`;
  const SIG = { buy: "BUY", sell: "SELL", watch: "WATCH" };
  SX.sigTag = (i) => `<span class="tag ${SIG[i.signal]}">${SIG[i.signal]}</span>`;
  SX.unvalidated = (i) =>
    i.validation === "unvalidated"
      ? '<span class="tag" title="No backtest or paper-tracked result supports this yet">UNVALIDATED</span>'
      : `<span class="tag">${esc(i.validation.replace("_", " ").toUpperCase())}</span>`;
  SX.strength = (i) => `<span class="small mut">Signal strength <b class="num" style="color:var(--text)">${i.confidence}/100</b></span>`;
  SX.spark = (pts, w = 120, h = 52) => {
    if (!pts || pts.length < 2) return '<span class="spark"></span>';
    const v = pts.map((p) => p.c),
      lo = Math.min(...v),
      hi = Math.max(...v),
      up = v[v.length - 1] >= v[0],
      c = up ? "var(--pos)" : "var(--neg)",
      id = "g" + Math.random().toString(36).slice(2, 8);
    const X = (i) => (i / (v.length - 1)) * w,
      Y = (x) => h - 2 - ((x - lo) / (hi - lo || 1)) * (h - 6),
      d = v.map((x, i) => (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(x).toFixed(1)).join("");
    return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="Price trend"><defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${c}" stop-opacity=".22"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></linearGradient></defs><path d="${d}L${w} ${h}L0 ${h}Z" fill="url(#${id})"/><path d="${d}" fill="none" stroke="${c}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
  };
  SX.marketCard = (m) => {
    const [s, n] = m.label.split(" · ");
    return `<button class="card click mcard" data-act="asset" data-sym="${esc(m.symbol)}"><div class="mtop">${SX.mono(m.symbol)}<span><b>${esc(s)}</b><small class="mut">${esc(n || "")}</small></span>${m.isDemo ? '<span class="tag demo">DEMO</span>' : ""}</div><div class="mbot"><div><div class="val num">${SX.price(m.last)}</div>${chg(m.changePct)}</div>${SX.spark(m.sparkline, 100, 48)}</div></button>`;
  };
  SX.seg = (items, cur, act) =>
    `<div class="seg" role="tablist">${items.map((x) => `<button role="tab" aria-selected="${x == cur}" class="${x == cur ? "on" : ""}" data-act="${act}" data-v="${esc(x)}">${esc(x)}</button>`).join("")}</div>`;
  SX.checks = (list, cls) =>
    `<ul class="checks ${cls}">${list.map((e) => `<li>${SX.icon(cls === "neg" ? "x" : "check", 18)}<span>${esc(e.text)}</span></li>`).join("")}</ul>`;
  SX.newsRow = (n, sel) =>
    `<button class="news${sel ? " sel" : ""}" data-act="news" data-id="${n.id}"><span class="th">${esc(n.tickers[0])}</span><span><b>${esc(n.headline)}</b><span class="small mut">${esc(n.source)} · ${SX.ago(n.publishedAt)} · <span class="${n.sentiment >= 0 ? "up" : "down"}">${n.sentiment > 0 ? "+" : ""}${n.sentiment}</span></span></span></button>`;
  SX.empty = (t) => `<div class="empty">${t}</div>`;
  SX.card = (title, body, extra = "") => `<section class="card"><div class="cardhead"><h2>${title}</h2>${extra}</div>${body}</section>`;
  /* charts: TradingView lightweight-charts when available, SVG fallback */
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  SX.charts = [];
  SX.mountChart = (el, series, opts = {}) => {
    if (!el) return;
    if (series.some((s) => !s.data || s.data.length < 2)) {
      el.innerHTML =
        '<div class="empty">' +
        (series.some((s) => s.data && s.data.length === 2 && s.data[0].c === s.data[1].c) ? "Loading prices…" : "No price data yet.") +
        "</div>";
      return;
    }
    if (!window.LightweightCharts) {
      el.innerHTML = SX.spark(series[0].data, 600, el.clientHeight || 200).replace('class="spark"', 'style="width:100%;height:100%"');
      return;
    }
    const c = LightweightCharts.createChart(el, {
      autoSize: true,
      layout: { attributionLogo: false, background: { color: "transparent" }, textColor: css("--text-2"), fontFamily: css("--font") },
      grid: { vertLines: { visible: false }, horzLines: { color: css("--border") } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.12, bottom: 0.08 } },
      timeScale: { borderVisible: false, timeVisible: true },
      crosshair: { mode: 1 },
      handleScroll: false,
      handleScale: false,
    });
    series.forEach((s) => {
      const col = s.color || (s.data[s.data.length - 1].c >= s.data[0].c ? css("--pos") : css("--neg"));
      const l =
        s.area === false
          ? c.addLineSeries({ color: col, lineWidth: 2, title: s.title || "" })
          : c.addAreaSeries({
              lineColor: col,
              topColor: col + "33",
              bottomColor: col + "00",
              lineWidth: 2,
              title: s.title || "",
              lastValueVisible: !s.lines,
              priceLineVisible: !s.lines,
              autoscaleInfoProvider: s.range
                ? (o) => {
                    const r = o();
                    const mn = Math.min(s.range[0], r ? r.priceRange.minValue : s.range[0]),
                      mx = Math.max(s.range[1], r ? r.priceRange.maxValue : s.range[1]);
                    return { priceRange: { minValue: mn, maxValue: mx }, margins: { above: 8, below: 8 } };
                  }
                : undefined,
            });
      l.setData(s.data.map((p) => ({ time: p.t, value: p.c })));
      (s.lines || []).forEach(([price, color, title]) =>
        l.createPriceLine({ price, color, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title }),
      );
    });
    c.timeScale().fitContent();
    SX.charts.push(c);
  };
  SX.clearCharts = () => {
    SX.charts.forEach((c) => {
      try {
        c.remove();
      } catch (e) {}
    });
    SX.charts = [];
  };
  SX.css = css;
})(window.SX);
