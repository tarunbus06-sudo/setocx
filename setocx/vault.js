/* SETOCX Vault: the user's own saved assets. Shows only prices the server really received. No orders, no broker. */
(function (SX) {
  if (!SX.hook) return;
  const { S, V, render, toast } = SX.hook,
    { esc, icon, price, chg } = SX;
  const VS = {
    d: null,
    err: "",
    tab: "all",
    q: "",
    sort: localStorage.getItem("sx.vsort") || "added",
    col: null,
    fold: null,
    told: new Set(),
  };
  const $ = (s) => document.querySelector(s);
  const api = async (p, method, body) => {
    const r = await fetch("/api/vault" + p, {
      method: method || "GET",
      headers: { "Content-Type": "application/json" },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    let j = {};
    try {
      j = await r.json();
    } catch (e) {}
    if (!r.ok)
      throw new Error(
        typeof j.detail === "string" ? j.detail : Array.isArray(j.detail) ? "Please check what you entered." : "Error " + r.status,
      );
    return j;
  };
  const find = (s) => VS.d && VS.d.assets.find((a) => a.symbol === s),
    OP = { above: "≥", below: "≤" };
  const uk = (t, o) => new Date(t * 1000).toLocaleString("en-GB", { timeZone: "Europe/London", ...o }),
    dayOf = (t) => uk(t, { day: "numeric", month: "numeric", year: "numeric" }),
    isToday = (t) => dayOf(t) === dayOf(Date.now() / 1000);
  const when = (t) =>
    uk(t, { hour: "2-digit", minute: "2-digit" }) +
    " " +
    (isToday(t) ? "Today" : uk(t, { weekday: "short", day: "2-digit", month: "short" }));
  const mono = (a) =>
    `<span class="logo" style="background:${SX.asset(a.symbol).color}" aria-hidden="true">${esc((a.display || a.symbol).slice(0, 4))}</span>`;

  /* ---------- data ---------- */
  async function load() {
    if (!window.SX_DESKTOP) return;
    try {
      VS.d = await api("");
      VS.err = "";
      SX.addAssets(
        VS.d.assets.filter((a) => !a.inEngine).map((a) => ({ symbol: a.symbol, name: a.name, assetClass: a.assetClass, last: a.price })),
      );
    } catch (e) {
      VS.err = e.message || "No answer";
    }
    if (VS.d) {
      if (!VS.d.collections.some((c) => c.id === VS.col)) VS.col = null;
      if (!VS.d.folders.some((c) => c.id === VS.fold)) VS.fold = null;
    }
    hits();
    badge();
    if (S.route === "vault") SX.onUpdate();
  }
  const unseen = () => (VS.d ? VS.d.alerts.filter((a) => !a.seen) : []);
  /* a stock and a coin can share a ticker (BTC), so the type is added when both are saved */
  const label = (x) =>
    x.display +
    (VS.d.assets.some((a) => a.display === x.display && a.symbol !== x.symbol) ? (/-USD$/.test(x.symbol) ? " coin" : " stock") : "");
  /* a reached alert shows on every screen and stays until it is dismissed */
  function hits() {
    const u = unseen();
    u.filter((a) => !VS.told.has(a.id + a.triggeredAt)).forEach((a) => {
      VS.told.add(a.id + a.triggeredAt);
      let b = $(".vhits");
      if (!b) {
        b = document.createElement("div");
        b.className = "vhits";
        document.body.appendChild(b);
      }
      b.insertAdjacentHTML(
        "beforeend",
        `<div class="vhit" role="alert">${icon("bell")}<span><b>${esc(label(a))} reached ${price(a.triggeredPrice)}</b><br><span class="small mut">Your alert: ${OP[a.op]} ${price(a.price)} · ${when(a.triggeredAt)}</span></span><button class="ibtn" data-act="vhitx" aria-label="Dismiss">${icon("x", 16)}</button></div>`,
      );
    });
    if (u.length && S.route === "vault" && !document.hidden) {
      u.forEach((a) => (a.seen = true));
      api("/alerts/seen", "POST", {}).catch(() => {});
    }
  }
  SX.navBadge = (id) => {
    if (id !== "vault") return "";
    const n = unseen().length;
    let f = +localStorage.getItem("sx.vnew");
    if (!f) {
      f = Date.now();
      localStorage.setItem("sx.vnew", f);
    }
    return n
      ? `<em class="nbadge" aria-label="${n} price alerts reached">${n}</em>`
      : Date.now() - f < 14 * 864e5
        ? '<em class="nbadge">NEW</em>'
        : "";
  };
  function badge() {
    const a = $("[data-nav=vault]");
    if (a) {
      a.querySelector(".nbadge")?.remove();
      a.insertAdjacentHTML("beforeend", SX.navBadge("vault"));
    }
  }

  /* ---------- screen ---------- */
  const inFold = (f) => new Set(VS.d.collections.filter((c) => c.folderId === f).map((c) => c.id));
  const inGroup = (a) => (VS.col ? a.collections.includes(VS.col) : VS.fold ? a.collections.some((c) => inFold(VS.fold).has(c)) : true);
  const num = (v, d) => (v == null ? d : v);
  const SORT = {
    added: ["Recently added", (a, b) => b.addedAt - a.addedAt],
    star: ["Favourites first", (a, b) => b.starred - a.starred || b.addedAt - a.addedAt],
    name: ["Name A to Z", (a, b) => a.display.localeCompare(b.display)],
    up: ["Biggest gain", (a, b) => num(b.changePct, -1e9) - num(a.changePct, -1e9)],
    down: ["Biggest fall", (a, b) => num(a.changePct, 1e9) - num(b.changePct, 1e9)],
    price: ["Highest price", (a, b) => num(b.price, -1) - num(a.price, -1)],
    upd: ["Latest update", (a, b) => (b.asOf || 0) - (a.asOf || 0)],
  };
  if (!SORT[VS.sort]) VS.sort = "added";
  function shown() {
    const q = VS.q.trim().toLowerCase();
    return VS.d.assets
      .filter(
        (a) =>
          (VS.tab === "all" || (SX.isMetal(a.symbol) ? "metal" : a.assetClass) === VS.tab) &&
          inGroup(a) &&
          (a.display + " " + a.name + " " + a.note).toLowerCase().includes(q),
      )
      .sort(SORT[VS.sort][1]);
  }
  const state = (a) =>
    VS.err && a.state !== "nodata" ? { state: "stale", reason: "SETOCX is not answering, so this price may be old" } : a;
  function row(a) {
    const s = state(a),
      old = s.state === "stale",
      al = VS.d.alerts.filter((x) => x.symbol === a.symbol && x.enabled),
      at = `data-sym="${esc(a.symbol)}"`;
    return `<tr class="row" data-act="vopen" ${at}><td><button class="lnk" title="Open in Markets"><span class="asset">${mono(a)}<span><b>${esc(a.display)}</b><small>${esc(a.name)}</small></span></span></button></td>
 <td class="num ${old ? "old" : ""}"><b>${price(a.price)}</b></td><td>${old && a.changePct != null ? `<span class="chg mut num" title="Old price">${SX.pct(a.changePct)}</span>` : chg(a.changePct)}</td><td title="${a.assetClass === "crypto" ? "Last 24 hours" : "Last trading day"}">${a.sparkline.length ? SX.spark(a.sparkline, 120, 40) : '<span class="small mut">No chart data</span>'}</td>
 <td class="small" title="${esc(s.reason || "Live price")}">${a.asOf ? when(a.asOf) : "—"}${s.state === "ok" ? "" : `<br><span class="tag ${s.state === "closed" ? "" : "stale"}">${{ closed: "Market closed", stale: "Stale", nodata: "No data" }[s.state]}</span>`}</td>
 <td><div class="vact">${a.note ? `<button class="ibtn on line" data-act="vnote" ${at} title="${esc(a.note.slice(0, 200))}" aria-label="Note for ${esc(a.display)}">${icon("note", 18)}</button>` : ""}<button class="ibtn${a.starred ? " on" : ""}" data-act="vstar" ${at} aria-pressed="${a.starred}" aria-label="Favourite ${esc(a.display)}" title="${a.starred ? "Remove star" : "Star"}">${icon("star", 18)}</button><button class="ibtn${al.length ? " on" : ""}" data-act="valert" ${at} aria-label="Price alert for ${esc(a.display)}" title="${al.length ? al.map((x) => OP[x.op] + " " + price(x.price)).join(", ") : "Set a price alert"}">${icon("bell", 18)}</button><button class="ibtn" data-act="vmore" ${at} aria-label="More for ${esc(a.display)}" aria-haspopup="menu">${icon("dots", 18)}</button></div></td></tr>`;
  }
  function stat(title, ic, list, t) {
    const n = list.filter((a) => isToday(a.addedAt)).length;
    return `<section class="card vstat"${t.assets ? ` title="Line: average 7-day move of ${t.assets} saved asset${t.assets > 1 ? "s" : ""}"` : ""}><h2>${icon(ic)} ${title}</h2><div class="mbot"><div><div class="val num">${list.length}</div><span class="chg ${n ? "up" : "mut"}">${n ? "▲ " : ""}+${n} today</span></div>${t.points.length ? SX.spark(t.points, 150, 52) : ""}</div>${t.assets ? `<div class="small mut">7-day average ${SX.pct(t.changePct)}</div>` : ""}</section>`;
  }
  const alertRow = (x, full) =>
    `<div class="vrow flat">${mono(x)}<span class="tx"><b>${esc(label(x))}</b> <span class="num">${OP[x.op]} ${price(x.price)}</span>${x.triggeredAt ? `<br><span class="small mut">Reached ${price(x.triggeredPrice)}, ${when(x.triggeredAt)}</span>` : ""}</span><button type="button" class="sw" role="switch" aria-checked="${x.enabled}" data-act="vsw" data-id="${x.id}" aria-label="Alert ${esc(x.display)} ${OP[x.op]} ${x.price}"></button>${full ? `<button type="button" class="ibtn" data-act="vdela" data-id="${x.id}" aria-label="Delete alert">${icon("x", 16)}</button>` : ""}</div>`;
  const colRow = (c, sub) =>
    `<button class="vrow${sub ? " kid" : ""}${VS.col === c.id ? " sel" : ""}" data-act="vcol" data-id="${c.id}" aria-pressed="${VS.col === c.id}">${icon("vault", 18)}<span class="tx">${esc(c.name)}</span><span class="n num">${VS.d.assets.filter((a) => a.collections.includes(c.id)).length}</span></button>`;
  function groups() {
    const d = VS.d;
    if (!d.collections.length && !d.folders.length)
      return `<p class="small mut" style="margin:0 0 12px">Group your assets, for example "Long term". Folders keep collections together.</p><button class="btn sec sm" data-act="vmanage">${icon("plus", 16)} New collection</button>`;
    return (
      d.folders
        .map((f) => {
          const s = inFold(f.id);
          return (
            `<button class="vrow${VS.fold === f.id ? " sel" : ""}" data-act="vfold" data-id="${f.id}" aria-pressed="${VS.fold === f.id}">${icon("folder")}<span class="tx">${esc(f.name)}</span><span class="n num">${d.assets.filter((a) => a.collections.some((c) => s.has(c))).length}</span></button>` +
            d.collections
              .filter((c) => c.folderId === f.id)
              .map((c) => colRow(c, 1))
              .join("")
          );
        })
        .join("") +
      d.collections
        .filter((c) => !c.folderId)
        .map((c) => colRow(c))
        .join("")
    );
  }
  const link = (act, t) => `<button data-act="${act}">${t} →</button>`;
  function side() {
    const d = VS.d,
      notes = d.assets
        .filter((a) => a.note)
        .sort((a, b) => b.noteAt - a.noteAt)
        .slice(0, 2);
    return `<div class="stack vside">
 <section class="card"><div class="cardhead"><h2>${icon("folder")} My Collections</h2>${link("vmanage", "Manage")}</div>${groups()}</section>
 <section class="card lav"><div class="cardhead"><h2>${icon("bell")} Price Alerts</h2>${link("valerts", d.alerts.length ? "View all" : "Add alert")}</div>${
   d.alerts.length
     ? [...d.alerts]
         .sort((a, b) => b.enabled - a.enabled)
         .slice(0, 4)
         .map((x) => alertRow(x))
         .join("")
     : '<p class="small mut" style="margin:0">No alerts yet. Press the bell next to an asset to add one.</p>'
 }</section>
 <section class="card"><div class="cardhead"><h2>${icon("note")} Vault Notes</h2>${link("vgnote", d.note.text ? "Edit note" : "Add note")}</div>${d.note.text ? `<p class="vnote clip">${esc(d.note.text)}</p>` : notes.length ? "" : '<p class="small mut" style="margin:0">Write down what you are looking for.</p>'}${notes.map((a) => `<button class="vrow flat" data-act="vnote" data-sym="${esc(a.symbol)}">${mono(a)}<span class="tx small vnote clip">${esc(a.note)}</span></button>`).join("")}</section>
 <section class="card lav" style="display:flex;gap:12px;align-items:center"><div style="flex:1"><h2 style="display:flex;gap:8px;align-items:center"><span style="color:var(--accent);display:flex">${icon("spark")}</span> Smart Monitoring</h2><p class="small" style="margin:6px 0 0">Prices and alerts are checked every few minutes while SETOCX is running.</p></div><svg width="72" height="60" viewBox="0 0 72 60" fill="none" aria-hidden="true" style="color:var(--accent);flex:none"><g fill="currentColor"><rect x="4" y="42" width="11" height="14" rx="3" opacity=".35"/><rect x="21" y="34" width="11" height="22" rx="3" opacity=".5"/><rect x="38" y="26" width="11" height="30" rx="3" opacity=".7"/><rect x="55" y="16" width="11" height="40" rx="3"/></g><path d="M4 32l17-9 12 5 26-22M50 5h10v10" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg></section></div>`;
  }
  const addBtn = `<button class="btn acc" data-act="vadd" aria-haspopup="menu">${icon("plus", 18)} Add to Vault ${icon("down", 16)}</button>`;
  V.vault = () => {
    const head = (b) =>
      `<div class="pagehead"><div class="vhead">${icon("vault", 44)}<div><h1>Your SETOCX Vault</h1><p class="sub">Track your favourite assets and monitor them with ease.</p></div></div>${b}</div>`;
    if (!window.SX_DESKTOP || !SX.live)
      return head("") + SX.empty("The Vault needs the SETOCX app to be running. No prices are shown until it answers.");
    if (!VS.d)
      return (
        head("") +
        SX.empty(
          VS.err === "Not Found"
            ? "Restart SETOCX once to finish installing the Vault: close its small black window, then open it again from the desktop."
            : VS.err
              ? "SETOCX could not open your Vault: " + esc(VS.err)
              : "Opening your Vault…",
        )
      );
    const d = VS.d,
      A = d.assets,
      st = A.filter((a) => a.assetClass === "stock"),
      cr = A.filter((a) => a.assetClass === "crypto"),
      l = shown(),
      g = VS.col ? d.collections.find((c) => c.id === VS.col) : VS.fold ? d.folders.find((c) => c.id === VS.fold) : null;
    return (
      head(addBtn) +
      (VS.err
        ? `<div class="note" role="status" style="margin-bottom:16px">SETOCX is not answering. These prices are from ${when(d.generatedAt)} and may be old.</div>`
        : "") +
      `<div class="vgrid"><div>
 <div class="vstats">${stat("Total Assets", "star", A, d.trend.all)}${stat("Stocks", "markets", st, d.trend.stock)}${stat("Crypto", "trend", cr, d.trend.crypto)}</div>
 <div class="vbar" role="group" aria-label="Filter assets">${[
   ["all", "All"],
   ["stock", "Stocks"],
   ["crypto", "Crypto"],
   ["metal", "Metals"],
 ]
   .map(
     ([v, t]) =>
       `<button class="chip${VS.tab === v ? " on" : ""}" data-act="vtab" data-v="${v}" aria-pressed="${VS.tab === v}">${t}</button>`,
   )
   .join(
     "",
   )}${g ? `<button class="chip" data-act="vclear" title="Show all assets">${esc(g.name)} ✕</button>` : ""}<span class="spacer"></span>
 <span class="vsearch">${icon("search", 18)}<input id="vq" type="search" placeholder="Search in your vault…" aria-label="Search in your vault" value="${esc(VS.q)}"></span><select id="vsort" aria-label="Sort">${Object.entries(
   SORT,
 )
   .map(([k, [t]]) => `<option value="${k}"${k === VS.sort ? " selected" : ""}>Sort: ${t}</option>`)
   .join("")}</select></div>
 ${A.length ? (l.length ? `<section class="card vtable"><table><thead><tr><th>Asset</th><th>Price</th><th title="Stocks: since the previous trading day's last price. Crypto: last 24 hours.">Daily change</th><th>Chart</th><th>Last updated</th><th class="r">Actions</th></tr></thead><tbody>${l.map(row).join("")}</tbody></table></section>` : SX.empty("No saved assets match.")) : `<div class="empty vlav" style="padding:48px"><h2 style="color:var(--text)">Your Vault is empty</h2><p>Save the stocks and coins you want to follow.</p>${addBtn}</div>`}
 <p class="small mut" style="margin:12px 0 0">Daily change: stocks since the previous trading day's last price, crypto over 24 hours. Times are UK time and show the end of the hour a price belongs to, or the last check. Stock prices come from Alpaca's free IEX feed if you added its keys, otherwise from Yahoo. Crypto comes from Coinbase, with Kraken as backup. Not financial advice.</p></div>${side()}</div>`
    );
  };

  /* ---------- dialogs and menus live on <body>, so a screen refresh never eats typed text ---------- */
  function dialog(title, body, submit, ok = "Save") {
    $(".vdlg")?.remove();
    const e = document.createElement("dialog");
    e.className = "vdlg";
    e.innerHTML = `<form method="dialog"><h2 style="font-size:18px;margin-bottom:16px">${title}</h2>${body}<p class="err" role="alert"></p><div class="foot"><button type="button" class="btn sec sm" data-act="vclose">${submit ? "Cancel" : "Close"}</button>${submit ? `<button class="btn acc sm" type="submit">${ok}</button>` : ""}</div></form>`;
    document.body.appendChild(e);
    e.addEventListener("close", () => e.remove());
    e.querySelector("form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!submit) return;
      const b = e.querySelector("[type=submit]");
      if (b.disabled) return;
      b.disabled = true;
      fail("");
      try {
        const m = await submit(e);
        e.close();
        if (m) toast(m);
        await refresh();
      } catch (x) {
        fail(x.message);
        b.disabled = false;
      }
    });
    e.showModal();
    e.querySelector("input,textarea,select")?.focus();
    return e;
  }
  const fail = (t) => {
    const p = $(".vdlg .err");
    if (p) p.textContent = t;
    else if (t) toast(t);
  };
  SX.dialog = dialog;
  const refresh = async () => {
    await load();
    if (S.route === "vault") render();
  };
  const run = async (f, m) => {
    try {
      await f();
      if (m) toast(m);
    } catch (e) {
      fail(e.message);
    }
    await refresh();
  };
  const closeMenu = () => $(".vmenu")?.remove();
  function menu(t, items) {
    closeMenu();
    const e = document.createElement("div");
    e.className = "vmenu";
    e.setAttribute("role", "menu");
    e.innerHTML = items
      .map(
        ([act, ic, text, cls]) =>
          `<button role="menuitem" class="${cls || ""}" data-act="${act}" data-sym="${esc(t.dataset.sym || "")}">${icon(ic, 18)} ${text}</button>`,
      )
      .join("");
    document.body.appendChild(e);
    const r = t.getBoundingClientRect();
    e.style.left = Math.max(8, r.right - e.offsetWidth) + "px";
    e.style.top = (r.bottom + e.offsetHeight + 8 > innerHeight ? Math.max(8, r.top - e.offsetHeight - 4) : r.bottom + 4) + "px";
    e.querySelector("button").focus();
  }
  const addDialog = (cls) =>
    dialog(
      cls === "stock" ? "Add a stock" : "Add a coin",
      `<div class="field"><label for="vsym">${cls === "stock" ? "US ticker, for example AAPL or NFLX" : "Coin ticker, for example BTC or DOGE"}</label><input id="vsym" maxlength="20" autocomplete="off" spellcheck="false" list="vlist" required><datalist id="vlist">${SX.universe
        .filter((u) => u.assetClass === cls && !find(u.symbol))
        .map((u) => `<option value="${esc(u.symbol.replace(/-USD$/, ""))}">${esc(u.name)}</option>`)
        .join("")}</datalist></div>
 ${VS.d.collections.length ? `<div class="field"><label for="vscol">Collection (optional)</label><select id="vscol"><option value="">None</option>${VS.d.collections.map((c) => `<option value="${c.id}"${c.id === VS.col ? " selected" : ""}>${esc(c.name)}</option>`).join("")}</select></div>` : ""}<p class="small mut" style="margin:0">SETOCX checks that real prices exist before saving it. This can take a few seconds.</p>`,
      async (e) => {
        const r = await api("/assets", "POST", {
          symbol: e.querySelector("#vsym").value,
          assetClass: cls,
          collectionId: e.querySelector("#vscol")?.value || null,
        });
        return r.symbol.replace(/-USD$/, "") + " added to your Vault";
      },
      "Add",
    );
  const metalDialog = () => {
    const l = SX.metals().filter((m) => !find(m.symbol));
    if (!l.length)
      return toast(SX.metals().length ? "All metals are already in your Vault" : "Metals are still loading. Try again in a moment.");
    dialog(
      "Add a metal",
      `<div class="field"><label for="vmet">Metal</label><select id="vmet">${l.map((m) => `<option value="${m.symbol}">${esc(m.name)} (${m.symbol})</option>`).join("")}</select></div><p class="small mut" style="margin:0">Each one is a US fund or share that follows the metal. Prices and alerts are for one share, not one ounce.</p>`,
      async (e) => {
        const r = await api("/assets", "POST", { symbol: e.querySelector("#vmet").value, assetClass: "stock" });
        return SX.asset(r.symbol).name + " added to your Vault";
      },
      "Add",
    );
  };
  const noteDialog = (title, text, save) =>
    dialog(
      title,
      `<textarea id="vtext" maxlength="5000" aria-label="Note">${esc(text)}</textarea><p class="small mut" style="margin:4px 0 0">Saved only on this PC.</p>`,
      async (e) => {
        await save(e.querySelector("#vtext").value);
        return "Note saved";
      },
    );
  function alertDialog(sym) {
    const a = find(sym);
    if (!a) return;
    const mine = VS.d.alerts.filter((x) => x.symbol === sym);
    dialog(
      "Price alert for " + esc(a.display),
      `<p class="small mut" style="margin:0 0 12px">Last price: <b class="num">${price(a.price)}</b>${a.asOf ? " · " + when(a.asOf) : ""}</p>${mine.length ? `<div style="margin-bottom:12px">${mine.map((x) => alertRow(x, 1)).join("")}</div>` : ""}<div class="line last"><select id="vop" class="grow" aria-label="Condition"><option value="above">Rises to or above</option><option value="below">Falls to or below</option></select><input id="vpx" class="grow" type="number" step="any" min="0" required placeholder="Price in $" aria-label="Alert price in dollars"></div>
 <p class="small mut" style="margin:8px 0 0">You get a message in SETOCX, once. Alerts only work while SETOCX is running, and a short spike between two checks can be missed. Nothing is ever bought or sold.</p>`,
      async (e) => {
        await api("/alerts", "POST", { symbol: sym, op: e.querySelector("#vop").value, price: +e.querySelector("#vpx").value });
        return "Alert set";
      },
      "Set alert",
    );
  }
  function allAlerts() {
    const d = VS.d;
    dialog(
      "Price alerts",
      d.alerts.length
        ? d.alerts.map((x) => alertRow(x, 1)).join("")
        : d.assets.length
          ? `<p class="small mut">Choose an asset:</p>${d.assets.map((a) => `<button type="button" class="vrow" data-act="valert" data-sym="${esc(a.symbol)}">${mono(a)}<span class="tx">${esc(a.display)}</span></button>`).join("")}`
          : "<p>Add an asset to your Vault first.</p>",
    );
  }
  function manage() {
    const d = VS.d,
      fsel = (c) =>
        `<select data-cf="${c.id}" aria-label="Folder for ${esc(c.name)}"><option value="">No folder</option>${d.folders.map((f) => `<option value="${f.id}"${f.id === c.folderId ? " selected" : ""}>${esc(f.name)}</option>`).join("")}</select>`;
    const ln = (k, c) =>
        `<div class="line"><input class="grow" maxlength="60" value="${esc(c.name)}" data-ren="${k}" data-id="${c.id}" aria-label="Name">${k === "collections" && d.folders.length ? fsel(c) : ""}<button type="button" class="ibtn" data-act="vdelg" data-k="${k}" data-id="${c.id}" data-n="${esc(c.name)}" aria-label="Delete ${esc(c.name)}">${icon("x", 16)}</button></div>`,
      nw = (k, t) =>
        `<div class="line last"><input class="grow" maxlength="60" id="vn_${k}" placeholder="New ${t} name" aria-label="New ${t} name"><button type="button" class="btn acc sm" data-act="vnewg" data-k="${k}">Add</button></div>`;
    const e = dialog(
      "Collections and folders",
      `<h3>Collections</h3>${d.collections.map((c) => ln("collections", c)).join("")}${nw("collections", "collection")}<h3 style="margin-top:20px">Folders</h3><p class="small mut" style="margin:2px 0 0">A folder keeps several collections together.</p>${d.folders.map((c) => ln("folders", c)).join("")}${nw("folders", "folder")}<p class="small mut" style="margin:12px 0 0">Type over a name to change it. Deleting a collection or folder keeps its assets in your Vault.</p>`,
    );
    $("#vn_collections").focus();
    e.addEventListener("keydown", (x) => {
      if (x.key === "Enter" && x.target.matches("input")) {
        x.preventDefault();
        x.target.id ? x.target.nextElementSibling.click() : x.target.blur();
      }
    });
  }
  const again = async (f) => {
    try {
      await f();
      await refresh();
      manage();
    } catch (e) {
      fail(e.message);
    }
  };
  function members(sym) {
    const a = find(sym);
    if (!a) return;
    if (!VS.d.collections.length) {
      toast("Create a collection first");
      return manage();
    }
    dialog(
      "Collections for " + esc(a.display),
      VS.d.collections
        .map(
          (c) =>
            `<label class="line"><input type="checkbox" value="${c.id}"${a.collections.includes(c.id) ? " checked" : ""}> ${esc(c.name)}</label>`,
        )
        .join(""),
      async (e) => {
        await api("/assets/" + sym, "PATCH", { collections: [...e.querySelectorAll("input:checked")].map((i) => i.value) });
        return "Saved";
      },
    );
  }

  /* ---------- actions ---------- */
  SX.actions = Object.assign(SX.actions || {}, {
    vopen: (t) => {
      const s = t.dataset.sym;
      S.asset = s;
      SX.hook.openAsset(s);
    },
    vtab: (t) => {
      VS.tab = t.dataset.v;
      render();
    },
    vclear: () => {
      VS.col = VS.fold = null;
      render();
    },
    vcol: (t) => {
      VS.col = VS.col === t.dataset.id ? null : t.dataset.id;
      VS.fold = null;
      render();
    },
    vfold: (t) => {
      VS.fold = VS.fold === t.dataset.id ? null : t.dataset.id;
      VS.col = null;
      render();
    },
    vadd: (t) =>
      menu(t, [
        ["vaddst", "markets", "Add a stock"],
        ["vaddcr", "trend", "Add a coin"],
        ["vaddme", "spark", "Add a metal"],
        ["vmanage", "folder", "New collection or folder"],
      ]),
    vaddst: () => addDialog("stock"),
    vaddcr: () => addDialog("crypto"),
    vaddme: metalDialog,
    vmore: (t) =>
      menu(t, [
        ["vopen", "trend", "Open in Markets"],
        ["vnote", "note", "Note"],
        ["vmem", "folder", "Collections"],
        ["valert", "bell", "Price alert"],
        ["vrem", "x", "Remove from Vault", "bad"],
      ]),
    vstar: (t) => {
      const a = find(t.dataset.sym);
      run(() => api("/assets/" + a.symbol, "PATCH", { starred: !a.starred }));
    },
    vnote: (t) => {
      const a = find(t.dataset.sym);
      a && noteDialog("Note for " + esc(a.display), a.note, (x) => api("/assets/" + a.symbol, "PATCH", { note: x }));
    },
    vgnote: () => noteDialog("Vault note", VS.d.note.text, (x) => api("/note", "PUT", { text: x })),
    vmem: (t) => members(t.dataset.sym),
    valert: (t) => alertDialog(t.dataset.sym),
    valerts: allAlerts,
    vmanage: manage,
    vrem: (t) => {
      const a = find(t.dataset.sym);
      a &&
        dialog(
          "Remove " + esc(a.display) + "?",
          '<p style="margin:0">Its note, alerts and place in collections are deleted too. This can\'t be undone.</p>',
          async () => {
            await api("/assets/" + a.symbol, "DELETE");
            return a.display + " removed";
          },
          "Remove",
        );
    },
    vsw: async (t) => {
      const on = t.getAttribute("aria-checked") !== "true";
      try {
        await api("/alerts/" + t.dataset.id, "PATCH", { enabled: on });
        t.setAttribute("aria-checked", on);
      } catch (e) {
        fail(e.message);
      }
      refresh();
    },
    vdela: async (t) => {
      try {
        await api("/alerts/" + t.dataset.id, "DELETE");
        t.closest(".vrow").remove();
      } catch (e) {
        fail(e.message);
      }
      refresh();
    },
    vnewg: (t) => {
      const i = $("#vn_" + t.dataset.k);
      again(() => api("/" + t.dataset.k, "POST", { name: i.value }));
    },
    vdelg: (t) => {
      if (confirm('Delete "' + t.dataset.n + '"? The assets stay in your Vault.'))
        again(() => api("/" + t.dataset.k + "/" + t.dataset.id, "DELETE"));
    },
    vclose: () => $(".vdlg")?.close(),
    vhitx: (t) => t.closest(".vhit").remove(),
  });
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-act]");
    if (!t || !["vmore", "vadd"].includes(t.dataset.act)) closeMenu();
  });
  document.addEventListener("keydown", (e) => {
    const m = $(".vmenu");
    if (!m) return;
    const b = [...m.querySelectorAll("button")],
      i = b.indexOf(document.activeElement);
    if (e.key === "Escape") closeMenu();
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      b[(i + (e.key === "ArrowDown" ? 1 : b.length - 1)) % b.length].focus();
    }
  });
  document.addEventListener("input", (e) => {
    if (e.target.id !== "vq") return;
    VS.q = e.target.value;
    const p = e.target.selectionStart;
    render();
    const i = $("#vq");
    i.focus();
    try {
      i.setSelectionRange(p, p);
    } catch (x) {}
  });
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.id === "vsort") {
      VS.sort = t.value;
      localStorage.setItem("sx.vsort", t.value);
      render();
    } else if (t.dataset.ren) run(() => api(`/${t.dataset.ren}/${t.dataset.id}`, "PATCH", { name: t.value }), "Renamed");
    else if (t.dataset.cf) run(() => api("/collections/" + t.dataset.cf, "PATCH", { folderId: t.value || null }), "Moved");
  });
  window.addEventListener("hashchange", () => {
    closeMenu();
    if (location.hash === "#/vault") load();
  });
  SX.reloadVault = refresh;
  load();
  setInterval(load, 60000);
})(window.SX);
