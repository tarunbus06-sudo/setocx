/* Today (first screen) and My trades (paper account, forecasts, rules, real-trade log). Virtual money only: no orders, no broker. */
(function (SX) {
  if (!window.SX_DESKTOP || !SX.hook || !SX.dialog) return;
  const { S, V, render, toast, go } = SX.hook,
    { esc, icon, price, card, chg } = SX;
  const T = { today: null, paper: null, err: {}, at: {}, h: "1d", tab: null };
  const api = async (p, method, body) => {
    const r = await fetch("/api" + p, {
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
        r.status === 404 && (!j.detail || j.detail === "Not Found")
          ? "SETOCX was updated. Close it and open it again to finish."
          : typeof j.detail === "string"
            ? j.detail
            : Array.isArray(j.detail)
              ? "Please check what you entered."
              : "Error " + r.status,
      );
    return j;
  };
  async function load(k) {
    if (T.at[k] === "busy") return;
    T.at[k] = "busy";
    try {
      T[k] = await api("/" + k);
      T.err[k] = "";
    } catch (e) {
      T.err[k] = e.message || "No answer";
    }
    T.at[k] = Date.now();
    if (S.route === k) SX.onUpdate();
  }
  const need = (k) => {
    if (T.at[k] !== "busy" && Date.now() - (T.at[k] || 0) > 50000) load(k);
  };
  /* after a change: never keep an answer that was already on its way before it, and draw even if a closing dialog still has the focus */
  const fresh = async (k) => {
    while (T.at[k] === "busy") await new Promise((r) => setTimeout(r, 60));
    await load(k);
  };
  const reload = async () => {
    await Promise.all([fresh("today"), fresh("paper")]);
    setTimeout(() => {
      if (S.route === "today" || S.route === "paper") render();
    }, 60);
  };
  const uk = (t, o) => new Date(t * 1000).toLocaleString("en-GB", { timeZone: "Europe/London", ...o }),
    day = (t) => uk(t, { day: "numeric", month: "short" }),
    when = (t) => uk(t, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const gbp = (x) =>
    x == null
      ? "—"
      : (x < 0 ? "-" : "") + "£" + Math.abs(x).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const gain = (x, f = gbp) =>
    x == null
      ? '<span class="mut">—</span>'
      : `<span class="num ${x > 0 ? "up" : x < 0 ? "down" : "mut"}"><b>${x > 0 ? "▲ +" : x < 0 ? "▼ " : ""}${f(x)}</b></span>`;
  const pc = (x) => (x == null ? "—" : Math.round(x * 100) + "%"),
    p2 = (x) => x.toFixed(2) + "%",
    side = (d) => `<span class="tag ${d === "long" ? "BUY" : "SELL"}">${d === "long" ? "BUY" : "SELL"}</span>`,
    HZ = { "1d": "1 day", "1w": "1 week" },
    CLS = { stock: "Stocks", crypto: "Crypto" };
  const logo = (s, d) =>
    `<span class="logo" style="background:${SX.asset(s).color}" aria-hidden="true">${esc((d || s).replace("-USD", "").slice(0, 4))}</span>`;
  const head = (t, s, x = "") => `<div class="pagehead"><div><h1>${t}</h1><p class="sub">${s}</p></div>${x}</div>`;
  const foot =
    '<p class="small mut" style="margin-top:24px">Virtual money only. Forecasts and ideas can be wrong. Not financial advice.</p>';
  const wait = (k, t, s) =>
    head(t, s) + (T.err[k] ? `<section class="card"><p style="margin:0"><b>${esc(T.err[k])}</b></p></section>` : SX.empty("Loading…"));
  const stale = (k) => (T.err[k] ? `<p class="tnote warn">${esc(T.err[k])} What you see below may be old.</p>` : "");

  /* ---------- forecast ---------- */
  const word = { up: "▲ Up", down: "▼ Down", unclear: "Unclear" };
  const bar = (f) =>
    `<span class="fbar" role="img" aria-label="${f.up}% up, ${f.down}% down"><i class="g" style="width:${f.up}%"></i><i class="r" style="width:${f.down}%"></i></span>`;
  const record = (f) =>
    f.hitRate == null
      ? "No track record yet"
      : `Right ${f.hitRate}% of the time on past days it had not seen. Always saying "up": ${f.alwaysUp}%.`;
  const fline = (f, h) =>
    !f
      ? ""
      : f.why
        ? `<p class="small mut" style="margin:0">${HZ[h]} forecast: ${esc(f.why)}</p>`
        : `<div class="fline"><span class="small mut">${HZ[h]}</span><b class="${f.call === "unclear" ? "mut" : f.call}">${word[f.call]}${f.call === "unclear" ? "" : " " + f.pct + "%"}</b>${bar(f)}<span class="small num">${f.up}% up</span></div>`;
  function forecasts(d) {
    const l = Object.keys(d.forecasts).map((s) => [s, d.forecasts[s][T.h]]),
      ok = l.filter((x) => !x[1].why).sort((a, b) => b[1].pUp - a[1].pUp),
      bad = l.filter((x) => x[1].why);
    const rec = (c) => {
      const f = (ok.find((x) => (x[0].endsWith("-USD") ? "crypto" : "stock") === c) || [])[1];
      return f
        ? `<li><b>${CLS[c]}:</b> ${f.hitRate == null ? "no track record yet." : `right ${f.hitRate}% of ${f.calls.toLocaleString("en-GB")} past calls. Always saying "up" scored ${f.alwaysUp}%.${f.edge ? "" : " No proven edge."}`}</li>`
        : "";
    };
    return card(
      "Forecasts",
      `${
        ok.length
          ? `<div class="tscroll"><table><thead><tr><th>Asset</th><th>Forecast</th><th class="wide">Chance up or down</th><th class="r">Price</th><th class="r">Until</th></tr></thead><tbody>${ok.map(([s, f]) => `<tr class="row" data-act="asset" data-sym="${esc(s)}"><td><span class="asset">${logo(s)}<span><b>${esc(s.replace("-USD", ""))}</b><small>${esc(d.names[s] || "")}</small></span></span></td><td><b class="${f.call === "unclear" ? "mut" : f.call}">${word[f.call]}</b></td><td><div class="fcell"><span class="num small">${f.up}%</span>${bar(f)}<span class="num small">${f.down}%</span></div></td><td class="r num">${price(f.price)}</td><td class="r small">${when(f.endsAt)}</td></tr>`).join("")}</tbody></table></div>
 <div class="frec"><b>How good is it?</b><ul>${rec("stock")}${rec("crypto")}</ul><span class="small mut">50% is a coin flip. Every forecast is saved and scored when its time is up. <button class="tlink" data-act="tgo" data-v="paper">See the scoreboard</button></span></div>`
          : ""
      }
 ${bad.length ? `<p class="small mut" style="margin:12px 0 0">${ok.length ? "No forecast for " + bad.map((x) => esc(x[0].replace("-USD", ""))).join(", ") + ": " : ""}${esc(bad[0][1].why)}</p>` : ""}`,
      SX.seg(Object.values(HZ), HZ[T.h], "thz"),
    );
  }

  /* ---------- Today ---------- */
  const lv = (l, v, s = "") =>
    `<div><span class="small mut">${l}</span><b class="num">${v}</b>${s ? `<span class="small mut num">${s}</span>` : ""}</div>`;
  const AUTO = {
    open: (a) => `<span class="tag RESEARCH">AUTOPILOT: OPEN</span>${gain(a.pct, p2)}`,
    waiting: () => '<span class="tag RESEARCH">AUTOPILOT: TAKEN</span><span class="small mut">Starts at the next hourly price.</span>',
    soon: () => '<span class="small mut">Autopilot takes it by itself.</span>',
    near: () => '<span class="small mut">Autopilot leaves this one: it missed a check.</span>',
    left: () => '<span class="small mut">Not taken: no free virtual cash right now.</span>',
  };
  function idea(x, d) {
    const c = x.card,
      o = x.opinions,
      f = d.forecasts[x.symbol] || {},
      dec = x.decision,
      contra = ["1d", "1w"].some((h) => f[h] && f[h].call === (x.direction === "long" ? "down" : "up")),
      diff = (a, b) => SX.pct((a / b - 1) * 100),
      av = x.memory.filter((m) => m.side === "avoid"),
      al = x.allAgainst.slice(1);
    const st =
      x.auto && !dec
        ? AUTO[x.auto.what](x.auto)
        : !dec
          ? x.canTrade && c.enough
            ? `<button class="btn acc" data-act="tpaper" data-id="${esc(x.id)}">Paper trade</button><button class="btn sec" data-act="tskip" data-id="${esc(x.id)}">Skip</button>`
            : `<p class="small mut" style="margin:0">${c.enough ? "This idea ends in less than a day, so it is too late to start." : "Not enough free virtual cash. Wait for a trade to finish."}</p><button class="btn sec" data-act="tskip" data-id="${esc(x.id)}">Skip</button>`
          : dec.what === "skip"
            ? `<span class="tag">SKIPPED</span><span class="small mut">${esc(dec.reason || "")}</span>${dec.canUndo ? `<button class="btn sec sm" data-act="tundo" data-id="${dec.id}">Undo</button>` : ""}`
            : dec.what === "waiting"
              ? `<span class="tag RESEARCH">PAPER TRADE SET</span><span class="small mut">${dec.canUndo ? "Starts at the next hourly price." : "Started. The first price arrives within the hour."}</span>${dec.canUndo ? `<button class="btn sec sm" data-act="tundo" data-id="${dec.id}">Cancel</button>` : ""}`
              : `<span class="tag RESEARCH">PAPER TRADE OPEN</span>${gain(dec.pct, p2)}<button class="btn sec sm" data-act="tgo" data-v="paper">My trades</button>`;
    return `<section class="card tidea"><div class="cardhead"><span class="asset">${logo(x.symbol, x.display)}<span><b>${esc(x.display)}</b><small>${esc(x.name)}</small></span></span><span class="ttags">${x.group === "near" ? '<span class="tag WATCH">MISSED ONE CHECK</span>' : ""}${side(x.direction)}</span></div>
 <div class="tbody"><div><p class="twhy">${esc(x.why)}</p>${x.against ? `<p class="small"><b>Against it:</b> ${esc(x.against)}</p>` : ""}${al.length ? `<details class="small"><summary>${al.length} more point${al.length > 1 ? "s" : ""} against</summary><ul>${al.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></details>` : ""}
  ${av.map((m) => `<p class="tnote warn">Your trade memory warns: ${esc(m.title)}</p>`).join("")}${x.memory
    .filter((m) => m.side !== "avoid")
    .map((m) => `<p class="tnote">Your trade memory likes this: ${esc(m.title)}</p>`)
    .join("")}
  ${x.lesson ? `<p class="tnote${x.lesson.side === "avoid" ? " warn" : ""}">From old dates: ${esc(x.lesson.text)}</p>` : ""}
  <div class="fbox">${fline(f["1d"], "1d")}${fline(f["1w"], "1w")}${f["1w"] && !f["1w"].why ? `<p class="small mut" style="margin:6px 0 0">1 week: ${esc(record(f["1w"]))}</p>` : ""}${contra ? `<p class="small" style="margin:4px 0 0"><b>Careful:</b> a forecast points the other way to this idea.</p>` : ""}</div>
  <p class="small" style="margin:10px 0 0"><b>Opus:</b> ${esc(o.opus)}${o.opusReason ? ". " + esc(o.opusReason) : ""}<br><b>AI council:</b> ${esc(o.council)}</p></div>
 <div class="tcard"><div class="tlv">${lv("Entry now", price(c.entry))}${lv("Stop", price(c.stop), diff(c.stop, c.entry))}${lv("Target", price(c.target), diff(c.target, c.entry))}${lv("Virtual stake", gbp(c.stake))}${lv("If it hits the stop", '<span class="down">-' + gbp(c.risk) + "</span>")}${lv("If it hits the target", '<span class="up">+' + gbp(c.win) + "</span>")}</div>
  <p class="small mut" style="margin:10px 0">Costs included. Closes by itself at the stop, the target or after ${esc(x.horizon)}.</p><div class="tbtn">${st}</div></div></div></section>`;
  }
  function acct(a, name = "Paper account") {
    const done = a.closed;
    return `<button class="card click tacct" data-act="tgo" data-v="paper"><span><span class="small mut">${name}</span><b class="num">${gbp(a.equity)}</b></span><span><span class="small mut">Profit</span>${gain(a.profit)}</span><span><span class="small mut">Practice trades</span><b class="num">${done} of ${a.goal}</b></span></button>`;
  }
  function pilot(a) {
    const s = a.autostart;
    return card(
      "Autopilot is on",
      `<p style="margin:0 0 10px">You don't have to do anything. SETOCX trades the best ideas that pass its rules, up to 5 in each round, with virtual money only.</p><ul class="ttodo">${a.report.map((t) => `<li><b class="up" aria-hidden="true">✓</b><span>${esc(t)}.</span></li>`).join("")}${s.supported ? `<li><b class="${s.on ? "up" : "mut"}" aria-hidden="true">${s.on ? "✓" : "○"}</b><span>${s.on ? "Starts by itself with Windows and runs in the background." : 'It does not start with Windows yet. <button class="tlink" data-act="tauto" data-v="1">Turn it on</button>'}</span></li>` : ""}</ul>
 ${a.open.length + a.waiting.length ? `<div class="tscroll" style="margin-top:12px"><table><tbody>${a.open.map((t) => `<tr><td><b>${esc(t.display)}</b></td><td>${side(t.direction)}</td><td class="small mut">since ${when(t.filled_at)}</td><td class="r">${gain(t.pnl)}</td></tr>`).join("")}${a.waiting.map((t) => `<tr><td><b>${esc(t.display)}</b></td><td>${side(t.direction)}</td><td class="small mut" colspan="2">starts at the next hourly price</td></tr>`).join("")}</tbody></table></div>` : ""}`,
      '<button class="btn sec sm" data-act="tgo" data-v="paper">My trades</button>',
    );
  }
  V.today = () => {
    need("today");
    const d = T.today,
      sub = new Date().toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", timeZone: "Europe/London" });
    if (!d) return wait("today", "Today", sub);
    const v = d.vault;
    return (
      head("Today", sub, d.autopilot ? acct(d.autopilot.account, "Autopilot account") : acct(d.account)) +
      stale("today") +
      `<p class="tnote${d.edge.proven ? "" : " warn"}">${esc(d.edge.text)} ${
        d.ready
          ? d.ready
              .filter((r) => !d.autopilot || r.who === "bot")
              .map(
                (r) =>
                  (r.who === "you" ? "Your choices: " : "The bot: ") +
                  (r.ready ? "passed the practice test." : "not ready for real money yet."),
              )
              .join(" ")
          : ""
      } <button class="tlink" data-act="tgo" data-v="paper">See the check</button></p>
 ${d.autopilot ? pilot(d.autopilot) : ""}${d.todo ? card("What to do now", `<ul class="ttodo">${d.todo.map((x) => `<li class="${x.done ? "done" : ""}"><b class="${x.done ? "up" : "mut"}" aria-label="${x.done ? "Done" : "To do"}">${x.done ? "✓" : "○"}</b><span>${esc(x.text)}.${x.go ? ` <button class="tlink" data-act="tgo" data-v="${x.go}">Open</button>` : ""}</span></li>`).join("")}</ul>`) : ""}
 <div class="stack" style="margin-top:16px"><h2 class="th">Ideas worth a look</h2>${d.ideas.length ? d.ideas.map((x) => idea(x, d)).join("") : `<section class="card surface"><h3>No ideas right now</h3><p style="margin:6px 0 0">${esc(d.empty)}</p></section>`}
 ${d.near.length ? `<h2 class="th">Close, but missed one check</h2><p class="small mut" style="margin:4px 0 0">The bot does not recommend these.${d.autopilot ? "" : " You can still practise with them."}</p>${d.near.map((x) => idea(x, d)).join("")}` : ""}
 ${(d.off || []).length ? `<h2 class="th">Switched off: this kind keeps losing</h2><p class="small mut" style="margin:4px 0 0">Still tracked, so it can come back.</p>${d.off.map((x) => idea(x, d)).join("")}` : ""}
 ${forecasts(d)}
 <div class="grid g11">${card("Vault movers today", v.movers.length ? `<table><tbody>${v.movers.map((m) => `<tr class="row" data-act="asset" data-sym="${esc(m.symbol)}"><td><span class="asset">${logo(m.symbol, m.display)}<span><b>${esc(m.display)}</b><small>${esc(m.name)}</small></span></span></td><td class="r num">${price(m.price)}</td><td class="r">${chg(m.changePct)}</td></tr>`).join("")}</tbody></table>` : SX.empty(v.saved ? "Nothing in your Vault moved 1% or more." : "Your Vault is empty. Add assets to see them here."), '<button class="btn sec sm" data-act="tgo" data-v="vault">Open Vault</button>')}
 ${card("Alerts reached today", v.alerts.length ? `<table><tbody>${v.alerts.map((a) => `<tr><td><b>${esc(a.symbol.replace("-USD", ""))}</b> went ${a.op} ${price(a.price)}</td><td class="r small">${when(a.triggeredAt)}</td></tr>`).join("")}</tbody></table>` : SX.empty("No alerts reached today."))}</div></div>${foot}`
    );
  };

  /* ---------- My trades ---------- */
  const COL = { you: () => SX.css("--accent"), bot: () => "#E0851B", spy: () => SX.css("--text-2") };
  const END = {
    hit_target: "Reached the target",
    hit_stop: "Hit the stop",
    expired: "Time ran out",
    closed: "Closed",
    unfilled: "Never started",
    open: "Open",
  };
  const trs = (l, open) =>
    `<div class="tscroll"><table><thead><tr><th>Asset</th><th>Side</th><th class="r">Entry</th>${open ? '<th class="r">Stop</th><th class="r">Target</th><th class="r">Now</th><th></th>' : '<th>How it ended</th><th class="r">Result</th><th>Lesson</th>'}</tr></thead><tbody>${l
      .map(
        (t) =>
          `<tr><td><b>${esc(t.display)}</b><br><span class="small mut">${day(t.filled_at || t.created_at)}</span></td><td>${side(t.direction)}</td><td class="r num">${t.fill ? price(t.fill) : "—"}</td>${
            open
              ? `<td class="r num">${t.stop ? price(t.stop) : "—"}</td><td class="r num">${t.target ? price(t.target) : "—"}</td><td class="r">${t.filled_at ? gain(t.mark, p2) + (t.pnl != null ? `<br><span class="small mut num">${gbp(t.pnl)}</span>` : "") : `<span class="small mut">${t.canUndo ? "Waiting for the next hourly price" : "Started, first price on its way"}</span>`}</td><td class="r">${t.canUndo && !t.filled_at ? `<button class="btn sec sm" data-act="tundo" data-id="${t.id}">Cancel</button>` : ""}</td>`
              : `<td class="small">${END[t.status] || t.status}<br><span class="mut">${t.closed_at ? day(t.closed_at) : ""}</span></td><td class="r">${gain(t.ret, p2)}${t.pnl != null ? `<br><span class="small mut num">${gbp(t.pnl)}</span>` : ""}</td><td class="small tles">${esc(t.lesson || "")}</td>`
          }</tr>`,
      )
      .join("")}</tbody></table></div>`;
  function board(p) {
    const l = p.books;
    return card(
      "Who is doing better?",
      `<div class="legend"><span><i style="background:${COL.you()}"></i>You</span><span><i style="background:${COL.bot()}"></i>Bot</span><span><i style="background:${COL.spy()}"></i>Just holding SPY</span></div><div id="tpch" style="height:240px"></div>
 <div class="tscroll"><table><thead><tr><th>Account</th><th class="r">Value</th><th class="r">Profit</th><th class="r">Finished</th><th class="r">Won</th><th class="r">Biggest drop</th></tr></thead><tbody>${l.map((b) => `<tr><td><b>${esc(b.name)}</b></td><td class="r num">${gbp(b.equity)}</td><td class="r">${gain(b.profit)}</td><td class="r num">${b.trades == null ? "—" : b.trades + (b.open ? ` <span class="mut small">(${b.open} open)</span>` : "")}</td><td class="r num">${pc(b.winRate)}</td><td class="r num">${b.drawdownPct.toFixed(1)}%</td></tr>`).join("")}</tbody></table></div>
 <p class="small mut" style="margin:12px 0 0">Everyone started with £10,000 of virtual money on ${day(p.startAt)} and risks 0.25% per trade, with at most 10% of the account in one trade. "Opus-confirmed", "Council agreed" and "Bot + memory" are the bot's trades after each filter. Costs are included. Currency moves and broker exchange fees are not.</p>`,
    );
  }
  function explorer(x) {
    return card(
      "Explorer: free practice",
      `<p style="margin:0 0 10px">A second bot with its own £10,000 of virtual money. It trades much more often, with small amounts, even when a check fails. That shows which checks really help. It never counts for the main bot or the real-money check.</p>
 <div class="tlv">${lv("Value", gbp(x.equity))}${lv("Profit", gain(x.profit))}${lv("Running", x.open + (x.waiting ? ` <span class="mut small">+${x.waiting} waiting</span>` : ""))}${lv("Finished", x.closed)}${lv("Won", pc(x.winRate))}</div>
 <div class="tscroll" style="margin-top:12px"><table><thead><tr><th>Does this check help?</th><th class="r">Passed</th><th class="r">Failed</th></tr></thead><tbody>${x.checks
   .map((c) => {
     const v = (s) =>
       s.trades
         ? gain(s.avgR, (r) => r.toFixed(2) + "R") + `<br><span class="small mut num">${s.trades} trades</span>`
         : '<span class="small mut">None yet</span>';
     return `<tr><td><b>${esc(c.name)}</b><br><span class="small mut">${esc(c.text)}</span></td><td class="r">${v(c.with)}</td><td class="r">${v(c.without)}</td></tr>`;
   })
   .join("")}</tbody></table></div>
 <p class="small mut" style="margin:10px 0 0">Average result per finished trade, after costs. 1R is the amount at risk.</p>`,
      '<button class="btn sec sm" data-act="texp">See its trades</button>',
    );
  }
  const tabs = { mine: "Yours", bot: "Bot", exp: "Explorer", skip: "Skipped" };
  function trades(p) {
    const k = T.tab || (p.autopilot ? "bot" : "mine"),
      x = p.explorer || { openTrades: [], closedTrades: [] },
      o = k === "mine" ? p.open : k === "exp" ? x.openTrades : p.botOpen,
      c = k === "mine" ? p.closed.concat(p.missed) : k === "exp" ? x.closedTrades : p.botClosed;
    const body =
      k === "skip"
        ? p.skips.length
          ? `<div class="tscroll"><table><thead><tr><th>Asset</th><th>Side</th><th>Your reason</th><th class="r">What happened</th></tr></thead><tbody>${p.skips.map((t) => `<tr><td><b>${esc(t.display)}</b><br><span class="small mut">${day(t.created_at)}</span></td><td>${side(t.direction)}</td><td class="small">${esc(t.reason || "—")}</td><td class="r">${t.closed_at && t.ret != null ? gain(t.ret, p2) : '<span class="small mut">Still running</span>'}</td></tr>`).join("")}</tbody></table></div>`
          : SX.empty("Ideas you skip are followed too, so you can see if skipping was right.")
        : `<h3>Open</h3>${o.length ? trs(o, 1) : SX.empty(k === "mine" ? "No open trades. Pick an idea on Today and press Paper trade." : k === "exp" ? "Explorer has no open trades yet." : "The bot has no open trades since the account started.")}<h3 style="margin-top:16px">Finished</h3>${c.length ? trs(c) : SX.empty("None yet.")}`;
    return `<div id="ttrades">` + card("Trades", body, SX.seg(Object.values(tabs), tabs[k], "ttab")) + "</div>";
  }
  function week(p) {
    const w = p.weeks,
      one = (t, x) =>
        `<h3>${t}</h3><p style="margin:4px 0 8px">${esc(x.text)}</p>${
          x.kinds.length
            ? `<table><tbody>${x.kinds
                .slice(0, 6)
                .map(
                  (k) =>
                    `<tr><td>${esc(k.name)}</td><td class="r small mut num">${k.wins} of ${k.trades} won</td><td class="r">${gain(k.pnl)}</td></tr>`,
                )
                .join("")}</tbody></table>`
            : ""
        }`;
    return card("Weekly summary", one("This week", w[0]) + '<div style="height:12px"></div>' + one("Last week", w[1]));
  }
  function fboard(b) {
    if (!b.ready)
      return card("Forecast scoreboard", SX.empty("The forecast model is training. This takes about a minute after the first start."));
    return card(
      "Forecast scoreboard",
      `<div class="tscroll"><table><thead><tr><th>What</th><th class="r">Past test</th><th class="r">Always "up"</th><th class="r">Live so far</th></tr></thead><tbody>${b.groups.map((g) => `<tr><td><b>${CLS[g.assetClass]}</b>, ${HZ[g.horizon]}</td><td class="r num">${pc(g.test.hitRate)}</td><td class="r num">${pc(g.test.alwaysUp)}</td><td class="r num">${g.live.calls ? `${pc(g.live.hitRate)} <span class="small mut">of ${g.live.calls}</span>` : '<span class="small mut">None scored yet</span>'}</td></tr>`).join("")}</tbody></table></div>
 <p class="small mut" style="margin:10px 0">How often the forecast was right. 50% is a coin flip. ${b.waiting} forecast${b.waiting === 1 ? "" : "s"} waiting for their result. The model retrains every month, and a new one takes over only if it beats the old one on days neither has seen.</p>
 ${
   b.recent.length
     ? `<details><summary>Latest forecasts</summary><div class="tscroll"><table><tbody>${b.recent
         .slice(0, 20)
         .map(
           (r) =>
             `<tr><td><b>${esc(r.display)}</b> <span class="small mut">${HZ[r.horizon]}</span></td><td class="small">${word[r.call]}${r.call === "unclear" ? "" : " " + r.pct + "%"}</td><td class="r small">${r.outcome === "void" ? "No price, not counted" : r.outcome ? `Went ${r.outcome}${r.correct == null ? "" : r.correct ? ' <b class="up">✓ Right</b>' : ' <b class="down">✗ Wrong</b>'}` : "Result " + when(r.endsAt)}</td></tr>`,
         )
         .join("")}</tbody></table></div></details>`
     : ""
 }`,
    );
  }
  const MK = {
    ok: '<b class="up" aria-label="Done">✓</b>',
    no: '<b class="down" aria-label="Failed">✗</b>',
    wait: '<b class="mut" aria-label="Too early">○</b>',
  };
  function ready(p) {
    if (!p.ready) return '<p class="tnote">SETOCX was updated. Close it and open it again to see what is new.</p>';
    return card(
      "Ready for real money?",
      `<div class="tready">${p.ready
        .filter((r) => !p.autopilot || r.who === "bot")
        .map(
          (r) =>
            `<div><p style="margin:0 0 10px"><span class="tag ${r.ready ? "BUY" : "WATCH"}">${r.ready ? "PASSED" : "NOT YET"}</span> <b>${r.who === "you" ? "Your choices" : "The bot"}</b></p>${r.points.map((x) => `<div class="tpt">${MK[x.state]}<span><b>${esc(x.name)}</b><br><span class="small mut">${esc(x.text)}</span></span></div>`).join("")}</div>`,
        )
        .join("")}</div>
 <p class="small mut" style="margin:14px 0 0">○ means too early to judge. The rules were fixed before any trade of the bot finished, and the check runs only at set numbers of trades, so a lucky week can't turn it green. At a check, the drop and the comparison with SPY use finished trades. Open trades count from then on. Passing is a test of practice results, not a promise. Never use money you can't afford to lose.</p>`,
    );
  }
  function kindsOff(p) {
    if (!p.signals) return "";
    return card(
      "Which kinds of ideas work?",
      `<div class="tscroll"><table><thead><tr><th>Kind</th><th class="r">Live so far</th><th class="r">Past prices</th></tr></thead><tbody>${p.signals.map((x) => `<tr><td><b>${esc(x.name)}</b> <span class="tag ${x.off ? "SELL" : ""}">${x.off ? "OFF" : "ON"}</span><br><span class="small mut">${esc(x.text)}</span></td><td class="r">${x.trades ? gain(x.avgR, (r) => r.toFixed(2) + "R") + `<br><span class="small mut num">${x.trades} trades</span>` : `<span class="small mut">${x.off ? "None since" : "None yet"}</span>`}</td><td class="r">${gain(x.past.avgR, (r) => r.toFixed(2) + "R")}<br><span class="small mut num">${x.past.trades.toLocaleString("en-GB")} trades</span></td></tr>`).join("")}</tbody></table></div>
 <p class="small mut" style="margin:10px 0 0">Average result per trade, after costs. 1R is the amount at risk. A kind that keeps losing in live practice is switched off, and comes back if it recovers. Past prices: the price rules since ${p.signals[0].past.from}, without news. Shown for information only.</p>`,
    );
  }
  function learn(p) {
    const L = p.learning,
      m = p.memory,
      ST = { active: "BUY", candidate: "WATCH", retired: "" };
    return card(
      "What SETOCX is learning",
      `<p style="margin:0 0 8px"><b>${L.open}</b> virtual trades running, <b>${L.closed}</b> finished. It follows every idea that passes its rules and retrains every Sunday. Next: ${when(L.next)}.</p>
 ${L.runs.map((r) => `<p class="small" style="margin:4px 0"><b>${r.name}, ${day(r.at)}:</b> ${r.new == null ? "not enough data." : r.promoted ? "the new version won on unseen data and is now used." : "the new version did not clearly beat the old one on unseen data, so nothing changed."}</p>`).join("")}
 <h3 style="margin-top:16px">Rules from trades</h3>${p.rules.length ? p.rules.map((r) => `<div class="trule"><span class="tag ${ST[r.status]}">${r.status.toUpperCase()}</span><div><b>${esc(r.title)}</b><br><span class="small mut">${esc(r.because)}</span></div></div>`).join("") : '<p class="small mut" style="margin:4px 0 0">None yet. A finished trade can suggest a rule. It is used only after at least 30 later trades prove it.</p>'}
 <h3 style="margin-top:16px">Notes in Obsidian</h3>${m.error ? `<p class="small down">${esc(m.error)}</p>` : `<p class="small mut" style="margin:4px 0 8px;overflow-wrap:anywhere">One note per trade, rule and day, in ${esc(m.path)}. In Obsidian choose "Open folder as vault".</p>`}<button class="btn sec sm" data-act="tnotes">Open the folder</button>`,
    );
  }
  function real(p) {
    const r = p.real;
    return card(
      "My real trades",
      `<p class="small mut" style="margin:0 0 10px">Type in trades you made yourself. SETOCX never connects to a broker.</p>${r.trades.length ? `<div class="tscroll"><table><thead><tr><th>Asset</th><th>Side</th><th class="r">Entry</th><th class="r">Amount</th><th class="r">Result</th><th></th></tr></thead><tbody>${r.trades.map((t) => `<tr><td><b>${esc(t.display)}</b><br><span class="small mut">${day(t.filled_at)}</span></td><td>${side(t.direction)}</td><td class="r num">${price(t.fill)}</td><td class="r num">${gbp(t.amount)}</td><td class="r">${t.ret == null ? '<span class="small mut">Open</span>' : gain(t.pnl) + `<br><span class="small mut num">${SX.pct(t.ret)}</span>`}</td><td class="r">${t.ret == null ? `<button class="btn sec sm" data-act="trclose" data-id="${t.id}">Close</button> ` : ""}<button class="ibtn" style="display:inline-grid" data-act="trdel" data-id="${t.id}" aria-label="Delete this trade" title="Delete">${icon("x", 16)}</button></td></tr>`).join("")}</tbody></table></div>${r.closed ? `<p style="margin:10px 0 0">Total: ${gain(r.pnl)} from ${r.closed} finished trade${r.closed > 1 ? "s" : ""}, ${pc(r.winRate)} won.</p>` : ""}` : SX.empty("No real trades logged.")}`,
      '<button class="btn sm" data-act="tradd">Log a trade</button>',
    );
  }
  V.paper = () => {
    need("paper");
    const p = T.paper,
      s = "Your £10,000 practice account";
    if (!p) return wait("paper", "My trades", s);
    setTimeout(() => {
      const el = document.getElementById("tpch");
      if (!el || S.route !== "paper" || el.childElementCount) return;
      const b = (k) => p.books.find((x) => x.key === k).line;
      SX.mountChart(
        el,
        ["spy", "bot", "you"].map((k) => ({ data: b(k), color: COL[k](), area: false, title: { you: "You", bot: "Bot", spy: "SPY" }[k] })),
      );
    }, 0);
    return (
      head(
        "My trades",
        p.autopilot ? "Autopilot trades with £10,000 of virtual money" : s,
        p.autopilot == null
          ? ""
          : `<button class="btn sec sm" data-act="tpilot" data-v="${p.autopilot ? "" : "1"}">${p.autopilot ? "Choose trades myself" : "Turn Autopilot on"}</button>`,
      ) +
      stale("paper") +
      (p.error ? `<p class="tnote warn">Problem: ${esc(p.error)}</p>` : "") +
      `<p class="tnote${p.edge.proven ? "" : " warn"}">${esc(p.edge.text)}</p>${ready(p)}<div class="grid g2" style="margin-top:16px"><div class="stack">${board(p)}${trades(p)}${real(p)}</div><div class="stack">${p.explorer ? explorer(p.explorer) : ""}${costs(p)}${trust(p)}${week(p)}${kindsOff(p)}${fboard(p.forecast)}${learn(p)}</div></div>${foot}`
    );
  };

  /* ---------- how far can these numbers be trusted? ---------- */
  const WHO = { bot: "Bot", explorer: "Explorer" },
    pct = (x, d = 2) => (x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(d) + "%"),
    R2 = (r) => r.toFixed(2) + "R";
  function costs(p) {
    const t = p.trueCost;
    if (!t) return "";
    const g = t.groups.filter((x) => x.trades);
    return card(
      "What real trading would cost",
      `<p style="margin:0 0 10px">The practice trades assume low costs. A small private customer in the UK pays more.</p>
 <div class="tscroll"><table><thead><tr><th>To buy and sell once</th><th class="r">Assumed here</th><th class="r">Real life</th></tr></thead><tbody>${t.costs.map((c) => `<tr><td><b>${CLS[c.assetClass]}</b><br><span class="small mut">Broker ${c.fees.toFixed(2)}%, price gap ${c.gap == null ? "not measured yet" : c.gap.toFixed(2) + "% (" + c.readings + " readings)"}</span></td><td class="r num">${c.assumed.toFixed(2)}%</td><td class="r num">${c.gap == null ? "at least " : ""}${c.real.toFixed(2)}%</td></tr>`).join("")}</tbody></table></div>
 ${g.length ? `<div class="tscroll" style="margin-top:12px"><table><thead><tr><th>Average finished trade</th><th class="r">As counted</th><th class="r">Real costs</th></tr></thead><tbody>${g.map((x) => `<tr><td><b>${WHO[x.who]}, ${CLS[x.assetClass].toLowerCase()}</b> <span class="small mut num">${x.trades}</span><br><span class="small mut">Borrowing ${pct(x.borrow)}, pound/dollar ${pct(x.currency)}</span></td><td class="r">${gain(x.avgR, R2)}</td><td class="r">${gain(x.avgRReal, R2)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="small mut" style="margin:10px 0 0">The effect on results appears when the first trade has finished.</p>'}
 <p class="small mut" style="margin:10px 0 0">The practice results don't include it, but the check for real money does: it must also show a profit at real costs. Broker prices were looked up on ${day(Date.parse(t.checked) / 1000)}: Trading 212 for stocks, Kraken Pro for coins. The stock price gap comes from one exchange, so it can look wider than it is. Borrowing costs for stocks are a guess. In the UK, products that bet on falling coins are not allowed for private customers.</p>`,
    );
  }
  function trust(p) {
    const c = p.recheck,
      t = p.trials;
    if (!c && !t) return "";
    return card(
      "Can you trust these results?",
      `${c ? `<p style="margin:0 0 8px"><b>Worked out twice:</b> ${c.trades ? `${c.ok} of ${c.trades} finished trades came out the same with separate code.${c.changed ? ` ${c.changed} differ only because an exchange corrected its prices later.` : ""}${c.wrongCount ? ` <span class="down">${c.wrongCount} came out differently.</span>` : ""}${c.trades < c.goal ? ` The goal is ${c.goal} trades.` : ""}` : "no finished trades yet."}</p>` : ""}
 ${t ? `<p style="margin:0 0 8px"><b>Tests tried:</b> ${t.tries} so far, ${t.passed} passed. With that many tries, about ${t.byLuck} would look good by luck alone.</p><details><summary>All finished tests</summary><div class="tscroll"><table><tbody>${t.done.map((x) => `<tr><td><b>${esc(x.name)}</b><br><span class="small mut">${esc(x.text)}</span></td><td class="r small num">${x.passed} of ${x.tries}</td></tr>`).join("")}${t.weekly.runs ? `<tr><td><b>Weekly training</b><br><span class="small mut">${t.weekly.runs} runs</span></td><td class="r small num">${t.weekly.passed} of ${t.weekly.tries}</td></tr>` : ""}</tbody></table></div></details>` : ""}`,
    );
  }

  /* ---------- actions ---------- */
  const today = () => new Date().toLocaleDateString("en-CA", { timeZone: "Europe/London" }),
    fld = (id, l, x, t = "number") =>
      `<div class="field"><label for="${id}">${l}</label><input id="${id}" type="${t}" ${t === "number" ? 'step="any" min="0"' : ""} ${x || ""}></div>`;
  const v = (e, id) => e.querySelector("#" + id).value.trim(),
    n = (e, id) => (v(e, id) === "" ? null : +v(e, id));
  const act = async (f, m) => {
    try {
      await f();
      if (m) toast(m);
    } catch (x) {
      toast(x.message);
    }
    await reload();
  };
  const note =
    '<p class="small mut" style="margin:0">Use the price and the amount in the same way your broker shows them. The result is the amount times the price change, minus fees.</p>';
  Object.assign((SX.actions = SX.actions || {}), {
    tgo: (t) => go(t.dataset.v),
    thz: (t) => {
      T.h = t.dataset.v === "1 week" ? "1w" : "1d";
      render();
    },
    ttab: (t) => {
      T.tab = Object.keys(tabs).find((k) => tabs[k] === t.dataset.v);
      render();
    },
    tpaper: (t) => {
      t.disabled = true;
      act(
        () => api("/paper/decisions", "POST", { ideaId: t.dataset.id, action: "paper" }),
        "Paper trade set. It starts at the next hourly price.",
      );
    },
    tskip: (t) => {
      const id = t.dataset.id;
      SX.dialog(
        "Why skip it?",
        T.today.skipReasons
          .map((r, i) => `<label class="line"><input type="radio" name="tsr" value="${esc(r)}"${i ? "" : " checked"}> ${esc(r)}</label>`)
          .join("") +
          `<div class="field" style="margin-top:12px"><label for="tsn">Note (optional)</label><input id="tsn" maxlength="200" autocomplete="off"></div>`,
        async (e) => {
          const r = e.querySelector("[name=tsr]:checked").value,
            x = v(e, "tsn");
          await api("/paper/decisions", "POST", { ideaId: id, action: "skip", reason: x ? r + ": " + x : r });
          await reload();
          return "Skipped. SETOCX follows it, so you can see if you were right.";
        },
        "Skip",
      );
    },
    texp: () => {
      T.tab = "exp";
      render();
      setTimeout(() => {
        const e = document.getElementById("ttrades");
        if (e) e.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      }, 50);
    },
    tpilot: (t) =>
      act(
        () => api("/paper/autopilot", "POST", { on: !!t.dataset.v }),
        t.dataset.v ? "Autopilot is on" : "Autopilot is off. You choose now",
      ),
    tauto: (t) =>
      act(
        () => api("/autostart", "POST", { on: !!t.dataset.v }),
        t.dataset.v ? "SETOCX now starts with Windows" : "SETOCX no longer starts with Windows",
      ),
    tundo: (t) => act(() => api("/paper/decisions/" + encodeURIComponent(t.dataset.id), "DELETE"), "Undone"),
    tnotes: () => act(() => api("/paper/open-notes", "POST", {})),
    tradd: () =>
      SX.dialog(
        "Log a real trade",
        `<div class="tform"><div class="field"><label for="rt1">Type</label><select id="rt1"><option value="stock">Stock or fund</option><option value="crypto">Coin</option></select></div>${fld("rt2", "Ticker, for example AAPL or BTC", 'required maxlength="20" autocomplete="off"', "text")}<div class="field"><label for="rt3">Side</label><select id="rt3"><option value="long">Buy</option><option value="short">Sell (short)</option></select></div>${fld("rt4", "Day opened", `required max="${today()}" value="${today()}"`, "date")}${fld("rt5", "Entry price", "required")}${fld("rt6", "Amount put in (£)", "required")}${fld("rt7", "Stop price (optional)")}${fld("rt8", "Fees (£, optional)")}${fld("rt9", "Closing price (if finished)")}${fld("rt10", "Day closed (if finished)", `max="${today()}"`, "date")}</div>${fld("rt11", "Why did you take it?", 'maxlength="500" autocomplete="off"', "text")}${note}`,
        async (e) => {
          await api("/paper/real", "POST", {
            assetClass: v(e, "rt1"),
            symbol: v(e, "rt2"),
            direction: v(e, "rt3"),
            openedOn: v(e, "rt4"),
            entry: n(e, "rt5"),
            amount: n(e, "rt6"),
            stop: n(e, "rt7"),
            fees: n(e, "rt8") || 0,
            exit: n(e, "rt9"),
            closedOn: v(e, "rt10") || null,
            reason: v(e, "rt11"),
          });
          await reload();
          return "Trade logged";
        },
      ),
    trclose: (t) => {
      const id = t.dataset.id;
      SX.dialog(
        "Close this trade",
        `<div class="tform">${fld("rc1", "Closing price", "required")}${fld("rc2", "Day closed", `required max="${today()}" value="${today()}"`, "date")}${fld("rc3", "Closing fees (£, optional)")}</div>${fld("rc4", "What did you learn? (optional)", 'maxlength="500" autocomplete="off"', "text")}`,
        async (e) => {
          await api("/paper/real/" + id + "/close", "POST", {
            exit: n(e, "rc1"),
            closedOn: v(e, "rc2"),
            fees: n(e, "rc3") || 0,
            lesson: v(e, "rc4"),
          });
          await reload();
          return "Trade closed";
        },
        "Close trade",
      );
    },
    trdel: (t) => {
      if (confirm("Delete this trade from your log? This cannot be undone. Its note stays in the notes folder."))
        act(() => api("/paper/real/" + t.dataset.id, "DELETE"), "Deleted");
    },
  });
  SX.desk = {
    api,
    gain,
    gbp,
    side,
    head,
    foot,
    day: (t, y) => uk(t, { day: "numeric", month: "short", ...(y ? { year: "numeric" } : {}) }),
  };
  setInterval(() => {
    if (S.route === "today" || S.route === "paper") need(S.route);
  }, 15000);
})(window.SX);
