/* Time machine: the bot's virtual trades on old dates, what they taught it, and practice on old charts with the asset and date hidden. */
(function (SX) {
  if (!SX.desk) return;
  const { S, V, render, toast } = SX.hook,
    { esc, card } = SX,
    { api, gain, gbp, side, head, foot, day } = SX.desk;
  const M = { d: null, err: "", at: 0, q: null, a: null, ev: "", busy: false, qerr: "" };
  const sx = (x) => (x == null ? '<span class="mut">No prices</span>' : `<span class="num">${x > 0 ? "+" : ""}${x.toFixed(1)}%</span>`),
    p1 = (x) => x.toFixed(1) + "%",
    R = (x) => (x == null ? "—" : gain(x, (r) => r.toFixed(2) + "R"));
  const draw = () => {
    if (S.route === "time") render();
  };
  async function load() {
    if (M.at === "busy") return;
    M.at = "busy";
    try {
      M.d = await api("/training");
      M.err = "";
    } catch (e) {
      M.err = e.message || "No answer";
    }
    M.at = Date.now();
    draw();
    if (M.d && M.d.ready && !M.d.autopilot && !M.q && !M.qerr) next();
  }
  async function next() {
    if (M.busy) return;
    M.busy = true;
    const ev = M.ev;
    let q = null,
      er = "";
    try {
      q = await api("/training/practice" + (ev ? "?event=" + encodeURIComponent(ev) : ""));
    } catch (e) {
      er = e.message;
    }
    M.busy = false;
    if (ev !== M.ev) return next();
    M.q = q;
    M.a = null;
    M.qerr = er;
    draw();
  }
  async function answer(act) {
    if (M.busy || !M.q || M.a) return;
    M.busy = true;
    const ev = M.ev;
    try {
      M.a = await api("/training/practice/" + M.q.id, "POST", { action: act });
      if (M.d) M.d.practice = M.a.score;
      if (ev !== M.ev) {
        M.busy = false;
        return next();
      }
    } catch (e) {
      toast(e.message);
      M.busy = false;
      return next();
    }
    M.busy = false;
    draw();
  }

  /* price as a line: 100 = the price at the decision. No dates or names before the answer. */
  function chart(q, a) {
    const l = a ? a.line : q.line,
      n = a ? a.shown : l.length,
      small = window.innerWidth < 760,
      W = small ? 320 : 640,
      H = small ? 180 : 230,
      pad = 88;
    if (l.length < 2) return SX.empty("No price line for this one.");
    const all = l.concat(q.stop, q.target, 100),
      lo = Math.min(...all),
      hi = Math.max(...all),
      m = (hi - lo) * 0.06 || 1,
      total = a ? l.length : Math.round(l.length * 1.25),
      x = (i) => (i / (total - 1)) * (W - pad),
      y = (v) => 8 + ((hi + m - v) / (hi - lo + 2 * m)) * (H - 16),
      pts = (s, e) =>
        l
          .slice(s, e)
          .map((v, i) => x(i + s).toFixed(1) + "," + y(v).toFixed(1))
          .join(" ");
    const lab = [
      ["Target", q.target, "up"],
      ["Stop", q.stop, "down"],
      ["Now", 100, "mut"],
    ]
      .map(
        ([t, v, c]) =>
          `<line x1="0" x2="${W - pad}" y1="${y(v)}" y2="${y(v)}" class="tl ${c}"/><text x="${W - pad + 6}" y="${y(v) + 4}" class="${c}">${a && t === "Now" ? "Start" : t} ${t === "Now" ? "" : (v > 100 ? "+" : "") + (v - 100).toFixed(1) + "%"}</text>`,
      )
      .join("");
    return `<svg class="tmch" viewBox="0 0 ${W} ${H}" role="img" aria-label="Price over about ${Math.round(n)} trading hours before the decision${a ? " and what happened after it" : ""}">${lab}<polyline class="b" points="${pts(0, n)}"/>${a ? `<polyline class="f" points="${pts(Math.max(0, n - 1), l.length)}"/>` : ""}<line x1="${x(n - 1)}" x2="${x(n - 1)}" y1="4" y2="${H - 4}" class="tl mut"/></svg>`;
  }
  const END = { hit_target: "reached its target", hit_stop: "hit its stop", expired: "ran out of time" };
  function practice(d) {
    const q = M.q,
      a = M.a,
      sc = d.practice,
      evs = d.result ? d.result.events.filter((e) => e.trades) : [];
    const pick = `<label class="small mut tmsel">Event <select id="tmev"><option value="">Any old date</option>${evs.map((e) => `<option value="${e.key}"${M.ev === e.key ? " selected" : ""}>${esc(e.name)}</option>`).join("")}</select></label>`;
    const box = (t, x) =>
      `<div><span class="small mut">${t}</span><b>${x.n ? x.n + (x.n === 1 ? " idea" : " ideas") : "None yet"}</b>${x.n ? `<span class="small">${R(x.avgR)} on average</span>` : ""}</div>`;
    const body = !q
      ? M.qerr
        ? `<p style="margin:0">${esc(M.qerr)}</p>`
        : SX.empty("Loading…")
      : `<div class="tmq"><div>${chart(q, a)}</div><div>
 <p style="margin:0 0 8px">${side(q.direction)} <b>${a ? esc(a.display) + ", " + esc(a.name) : "A hidden " + (q.assetClass === "stock" ? "stock" : "coin")}</b></p>
 ${
   a
     ? `<p class="tnote${a.good ? "" : " warn"}"><b>${a.good ? "Good call." : "Not this time."}</b> You ${a.action === "paper" ? "took" : "skipped"} it. It ${END[a.status] || "ended"}: ${gain(a.ret, (x) => x.toFixed(2) + "%")} after costs.</p><p class="small mut">${day(a.t, 1)} to ${day(a.closedAt, 1)}. One result says little. Look at your score over many.</p><div class="tbtn"><button class="btn acc" data-act="tmnext">Next old idea</button></div>`
     : `<p style="margin:0 0 6px">${esc(q.why)}</p>${q.against ? `<p class="small" style="margin:0 0 6px"><b>Against it:</b> ${esc(q.against)}</p>` : ""}${q.situation ? `<p class="small mut">Market at that moment: ${esc(q.situation.toLowerCase())}. Signal strength ${q.score} of 100.</p>` : ""}<div class="tbtn"><button class="btn acc" data-act="tmans" data-v="paper">Take it</button><button class="btn sec" data-act="tmans" data-v="skip">Skip it</button></div>`
 }</div></div>`;
    return card(
      "Practise on an old chart",
      `<p class="small mut" style="margin:0 0 12px">A real idea from the past. The name and the date stay hidden until you choose.</p>${body}<div class="tmsc">${box("Ideas you took", sc.taken)}${box("Ideas you skipped", sc.skipped)}<p class="small mut">${esc(sc.text)} If choosing helps, the ones you took do better. This never counts for your paper account.</p></div>`,
      pick,
    );
  }
  function events(r) {
    return card(
      "The bot in old events",
      `<p class="small mut" style="margin:0 0 10px">A fresh £10,000 of virtual money for each event. "Just holding" is what SPY or Bitcoin did in the same days.</p><div class="tscroll"><table><thead><tr><th>Event</th><th class="r">Bot</th><th class="r">Holding SPY</th><th class="r">Holding Bitcoin</th><th class="r">Biggest drop</th></tr></thead><tbody>${r.events.map((e) => `<tr><td class="tmev"><b>${esc(e.name)}</b><br><span class="small mut">${day(Date.parse(e.from) / 1000, 1)} to ${day(Date.parse(e.to) / 1000, 1)}. ${esc(e.text)}${e.coinsOnly ? " Coins only." : ""} ${e.trades} trades.</span></td><td class="r">${e.trades ? gain(e.profitPct, p1) + `<br><span class="small mut num">${gbp(e.profit)}</span>` : "—"}</td><td class="r">${sx(e.spy)}</td><td class="r">${sx(e.btc)}</td><td class="r num">${e.drawdownPct.toFixed(1)}%</td></tr>`).join("")}</tbody></table></div>`,
    );
  }
  const ST = { confirmed: ["HELD UP", "BUY"], failed: ["NOT PROVEN", ""], withdrawn: ["WITHDRAWN", "WATCH"] };
  function lessons(d) {
    const L = d.result.lessons,
      st = d.situations,
      ks = [...new Set(L.cells.map((c) => c.kind))],
      ss = Object.keys(st),
      at = (s, k) => L.cells.find((c) => c.situation === s && c.kind === k),
      pk = L.cells.filter((c) => c.side).sort((a, b) => (b.state === "confirmed") - (a.state === "confirmed")),
      now = d.now || {};
    return card(
      "What each market situation taught it",
      `<p class="small" style="margin:0 0 10px"><b>Right now:</b> stocks are in a ${now.stock ? st[now.stock].toLowerCase() : "situation I can't tell yet"}, crypto is in a ${now.crypto ? st[now.crypto].toLowerCase() : "situation I can't tell yet"}.</p>
 ${pk.length ? pk.map((c) => `<div class="trule"><span class="tag ${ST[c.state][1]}">${ST[c.state][0]}</span><div><b>${esc(c.name)} in a ${esc(st[c.situation].toLowerCase())}: ${c.side === "avoid" ? "be careful" : "better than usual"}</b><br><span class="small mut">Training ${c.train.avgR.toFixed(2)}R over ${c.train.n} trades. Test ${c.test.avgR == null ? "had no trades" : c.test.avgR.toFixed(2) + "R over " + c.test.n}.</span></div></div>`).join("") : '<p class="small mut">No lesson yet.</p>'}
 <p class="small mut" style="margin:12px 0">It trained on ideas before July 2024 and was tested once on later ones. Only a lesson that held up is used: Today then shows a warning and puts that kind of idea last. It is a lead, not proof.</p>
 <details><summary>All 16 combinations</summary><div class="tscroll"><table><thead><tr><th>Situation</th>${ks.map((k) => `<th class="r">${esc(at(ss[0], k).name)}</th>`).join("")}</tr></thead><tbody>${ss
   .map(
     (s) =>
       `<tr><td><b>${esc(st[s])}</b></td>${ks
         .map((k) => {
           const c = at(s, k);
           return `<td class="r">${R(c.train.avgR)}<br><span class="small mut num">test ${c.test.avgR == null ? "none" : c.test.avgR.toFixed(2) + "R"}</span></td>`;
         })
         .join("")}</tr>`,
   )
   .join(
     "",
   )}</tbody></table></div><p class="small mut">Average per trade after costs. 1R is the amount at risk. Rise or fall: the market leader is above or below its 50 day average. Rough: daily moves are bigger than usual.</p></details>`,
    );
  }
  V.time = () => {
    if (M.at !== "busy" && Date.now() - (M.at || 0) > (M.d && M.d.ready ? 600000 : 20000)) load();
    const d = M.d,
      t = "Time machine",
      s = "Virtual trades on old dates";
    if (!d)
      return head(t, s) + (M.err ? `<section class="card"><p style="margin:0"><b>${esc(M.err)}</b></p></section>` : SX.empty("Loading…"));
    if (!d.ready)
      return (
        head(t, s) +
        `<section class="card"><h3>${d.error ? "The training stopped" : "SETOCX is trading the old dates now"}</h3><p style="margin:6px 0 0">${d.error ? esc(d.error) : "It starts about a minute after you open SETOCX and takes a few minutes. This page updates by itself."}</p></section>`
      );
    return (
      head(t, s) +
      `<p class="tnote">${esc(d.headline)}${d.next ? ` It replays the old dates by itself every Sunday. Next: ${day(d.next)}.` : ""}</p><div class="stack">${d.autopilot ? "" : practice(d)}<div class="grid g2"><div class="stack">${events(d.result)}</div><div class="stack">${lessons(d)}</div></div></div><p class="small mut" style="margin-top:24px">The replay uses the price rules only, because old news is not stored, so live ideas differ. These trades never count for "Ready for real money?".</p>${foot}`
    );
  };
  Object.assign((SX.actions = SX.actions || {}), { tmnext: () => next(), tmans: (t) => answer(t.dataset.v) });
  document.addEventListener("change", (e) => {
    if (e.target.id === "tmev") {
      M.ev = e.target.value;
      M.q = M.a = null;
      M.qerr = "";
      draw();
      next();
    }
  });
  setInterval(() => {
    if (S.route === "time" && M.d && !M.d.ready) load();
  }, 20000);
})(window.SX);
