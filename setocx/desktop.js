/* SETOCX desktop extras: key entry, connection tests, Run backtest, optional Deep analysis. Active only when served by the local launcher. */
(function (SX) {
  if (!window.SX_DESKTOP || !SX.hook) return;
  const { S, V, render, toast, allIdeas } = SX.hook,
    { esc, card } = SX;
  const D = { app: null, ai: null, models: null, bt: null, an: {}, draft: {} };
  const $ = (s) => document.querySelector(s);
  const api = async (p, o = {}) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...o });
    let j = {};
    try {
      j = await r.json();
    } catch (e) {}
    if (!r.ok) throw new Error(j.detail || "Error " + r.status);
    return j;
  };
  const val = (id) => D.draft[id] ?? "";
  document.addEventListener("input", (e) => {
    if (e.target.id && e.target.id.startsWith("k_")) D.draft[e.target.id] = e.target.value;
  });
  const msg = (id, ok, t) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = t ? `<span class="${ok ? "up" : "down"}">${esc(t)}</span>` : "";
  };
  async function load() {
    try {
      D.app = await api("/api/app");
      D.ai = await api("/api/ai/status");
      D.bt = await api("/api/backtest/status");
      D.st = await api("/api/storage");
    } catch (e) {}
    try {
      D.as = await api("/api/autostart");
    } catch (e) {}
  }
  /* ---- self-check: one line above every page while something has stopped ---- */
  async function check() {
    let p;
    try {
      const r = await api("/api/selfcheck");
      D.up = r.uptime;
      p = r.problems;
      if ($("#sxup")) $("#sxup").innerHTML = upLine(); // only this line: a redraw would clear a key being typed
    } catch (e) {
      p = [{ text: "SETOCX is not answering. If this stays, close it and open it again." }];
    }
    let b = $("#sxhealth");
    const v = $("#view");
    if (!v) return setTimeout(check, 1000);
    if (!b) {
      b = document.createElement("div");
      b.id = "sxhealth";
      b.setAttribute("role", "status");
      v.before(b);
    }
    b.innerHTML = p.map((x) => `<div class="note" style="margin:16px 28px 0">${esc(x.text)}</div>`).join("");
  }
  setTimeout(check, 3000);
  setInterval(check, 60000);
  /* ---- key rows ---- */
  const keyRow = (
    p,
    label,
    fields,
    help,
  ) => `<div class="field" style="border-top:1px solid var(--border);padding-top:12px;margin-top:12px"><label><b>${label}</b> ${D.app && D.app.keys[p] ? '<span class="tag">SAVED</span>' : '<span class="tag">NOT SET</span>'}</label>
 ${fields.map(([f, ph, type]) => `<input id="k_${p}_${f}" type="${type || "password"}" placeholder="${ph}" autocomplete="off" spellcheck="false" value="${esc(val("k_" + p + "_" + f))}" style="margin-bottom:8px">`).join("")}
 <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm" data-act="savekey" data-p="${p}">Save</button><button class="btn sec sm" data-act="testkey" data-p="${p}">Test connection</button>${D.app && D.app.keys[p] ? `<button class="btn sec sm" data-act="delkey" data-p="${p}">Remove</button>` : ""}</div>
 <p class="small mut" style="margin:6px 0 0">${help}</p><p class="small" id="m_${p}" style="margin:4px 0 0"></p></div>`;
  const keysCard = () =>
    card(
      "Data keys",
      `<p class="small mut">Keys are stored in Windows Credential Manager on this PC. They are never saved in files, never shown again and never sent anywhere except the data provider. Use <b>market data</b> keys only.</p>
 ${keyRow(
   "alpaca",
   "Alpaca (prices and news)",
   [
     ["key", "Key ID"],
     ["secret", "Secret key"],
   ],
   'Free account: <a href="https://app.alpaca.markets/signup" target="_blank" rel="noopener">sign up at Alpaca</a>. Choose the Paper account, then create API keys on its home page. SETOCX only reads market data.',
 )}
 ${keyRow("nvidia", "NVIDIA (voice assistant, AI council, backup for news)", [["key", "NVIDIA API key (nvapi-…)"]], 'Free key: <a href="https://build.nvidia.com/settings/api-keys" target="_blank" rel="noopener">create it at NVIDIA</a>. After saving it, choose a model under AI team. It is a free trial for testing (about 40 requests a minute) and its terms are not checked for ongoing use. Idea data and headlines are sent to NVIDIA.')}
 ${keyRow("finnhub", "Finnhub (optional, backup news and earnings dates)", [["key", "API key"]], 'Free key: <a href="https://finnhub.io/register" target="_blank" rel="noopener">sign up at Finnhub</a>.')}`,
    );
  const btCard = () => {
    const b = D.bt || { state: "idle" };
    return card(
      "Backtest",
      `<p class="small mut">Tests the rules on about 20 months of real history. It needs your Alpaca keys and can take several minutes. Result shows in Analytics.</p>
 <button class="btn" data-act="btstart" ${b.state === "running" ? "disabled" : ""}>Run backtest</button><p class="small" id="btmsg" style="margin-top:8px">${btText(b)}</p>`,
    );
  };
  const btText = (b) =>
    b.state === "running"
      ? "Running: " + esc(b.step || "")
      : b.state === "done"
        ? '<span class="up">Finished. Open Analytics to see the result.</span>'
        : b.state === "error"
          ? '<span class="down">Failed: ' + esc(b.error || "") + "</span>"
          : "";
  const aiCard = () => {
    const a = D.ai || { nvidia: {}, claude: {}, opusSettings: {} },
      n = a.nvidia,
      c = a.claude,
      o = a.opusSettings || {};
    return card(
      "AI team",
      `<p class="small mut">Claude Opus is the decision-maker. NVIDIA does basic jobs and gives a second opinion that is only recorded. Both are optional and give analysis only, never advice. With neither, you see the engine's ideas labelled "No Opus review".</p>
 <h3>Claude Opus (the boss)</h3><p class="small mut">Reviews every idea that passed the engine checks and decides: confirm, watch only, or reject. It runs through Claude Code on this PC with your Claude plan, so it uses your plan's usage limits (no API key, no extra bill). ${c.installed ? "Claude Code found." : '<span class="down">Claude Code not found.</span> Install it from <a href="https://claude.com/claude-code" target="_blank" rel="noopener">claude.com/claude-code</a> and sign in once, or leave it: SETOCX works without it.'}</p>
 <div class="field"><label><input type="checkbox" id="opauto" ${o.opus_auto ? "checked" : ""}> Review new ideas automatically</label></div>
 <div class="field"><label for="ophrs">At most once every (hours)</label><input id="ophrs" type="number" min="1" max="48" value="${o.opus_every_hours || 4}"></div>
 <div class="field"><label for="opmax">Most ideas per day</label><input id="opmax" type="number" min="1" max="100" value="${o.opus_daily_max || 20}"></div>
 <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm" data-act="opsave">Save</button><button class="btn sec sm" data-act="deepcheck" ${c.installed ? "" : "disabled"}>Test connection</button></div><p class="small" id="m_deep" style="margin-top:6px"></p><p class="small mut">Reviewed today: ${c.reviewedToday || 0}. Waiting: ${c.pending || 0}.</p>
 <h3 style="margin-top:16px">NVIDIA (basic helper)</h3><p class="small mut">Answers your questions in Ask SETOCX (voice assistant) and takes part in the AI council. It writes the news summaries only when Google has no key or is not working. It also gives its own verdict on each idea Opus reviews, so Analytics can compare the two. That never changes your list. Free.</p>
 ${n.configured ? `<div class="field"><label for="nimmodel">Model</label><select id="nimmodel"><option value="">Choose…</option>${(D.models || (n.model ? [n.model] : [])).map((m) => `<option ${m === n.model ? "selected" : ""}>${esc(m)}</option>`).join("")}</select></div><button class="btn sec sm" data-act="loadmodels">${D.models ? "Refresh list" : "Load model list"}</button><p class="small" id="m_models"></p>` : '<p class="small mut">Add your NVIDIA key above first.</p>'}`,
    );
  };
  const mbT = (n) => (n >= 1000 ? (n / 1024).toFixed(1) + " GB" : n + " MB");
  const stCard = () => {
    const s = D.st;
    if (!s) return "";
    const p = s.parts,
      l = s.lastClean;
    return card(
      "Storage",
      `<dl class="kv"><dt>SETOCX data</dt><dd>${mbT(s.totalMB)}</dd><dt>Price and news history</dt><dd>${mbT(p.history)}</dd><dt>Temporary and old files</dt><dd>${mbT(Math.round((p.temporary + p.reports + p.backups) * 10) / 10)}</dd><dt>Free on this drive</dt><dd>${s.freeGB} GB</dd></dl>
 <label style="display:flex;gap:8px;align-items:center;margin-top:12px"><input type="checkbox" id="stauto" ${s.settings.auto ? "checked" : ""}> Clean up automatically</label>
 <div class="field" style="margin-top:12px"><label for="stcap">Storage limit (GB)</label><input id="stcap" type="number" min="0.2" max="100" step="0.1" value="${+(s.settings.capMB / 1000).toFixed(1)}"></div>
 <div class="field"><label for="stcopy">Second backup folder (another drive or USB stick)</label><input id="stcopy" placeholder="E:\\Backup" spellcheck="false" value="${esc(s.backup.folder)}"></div>
 <p class="small">${s.backup.last ? "Last backup: " + SX.time(s.backup.last * 1000) + ". " : "No backup yet. "}${s.backup.restoreTest ? (s.backup.restoreTest.ok ? "Restore test passed " + SX.time(s.backup.restoreTest.at * 1000) + ". " : '<span class="down">Restore test failed.</span> ') : ""}${s.backup.copyError ? '<span class="down">Second copy failed: ' + esc(s.backup.copyError) + "</span>" : s.backup.folder ? "Second copy is on." : "<b>Backups are only on this PC.</b>"}</p>
 <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm" data-act="stsave">Save</button><button class="btn sec sm" data-act="stclean" ${s.busy ? "disabled" : ""}>Clean now</button></div><p class="small" id="m_st"></p>
 <p class="small mut">Files SETOCX has finished with go to the Recycle Bin. Space is only freed when you empty the bin. Above the limit, the downloaded history goes too, and the next long test has to download it again (hours). Your keys, ideas and paper results are never removed.${s.busy ? " A download or test is running, so cleaning is paused." : ""}${l ? " Last clean-up: " + mbT(l.movedMB) + " moved." : ""}</p>`,
    );
  };
  const upLine = () => {
    const u = D.up;
    return !u || u.pct == null
      ? ""
      : `<p class="small">Updated on time: <b class="num ${u.pct >= u.goal ? "up" : "down"}">${u.pct}%</b> of the time this PC was on, measured for ${Math.min(u.days, u.goalDays)} of ${u.goalDays} days. The goal is ${u.goal}%.</p>`;
  };
  const bgCard = () => {
    const a = D.as;
    if (!a) return "";
    return card(
      "Run in the background",
      `<p class="small mut" style="margin-top:0">SETOCX keeps working when you close its window. It stops when the PC is off or asleep.</p><p>${a.on ? '<span class="tag">ON</span> Starts by itself with Windows, without a window.' : '<span class="tag">OFF</span> Does not start with Windows.'}</p><div id="sxup">${upLine()}</div><div style="display:flex;gap:8px;flex-wrap:wrap">${a.supported ? `<button class="btn sm" data-act="bgset" data-v="${a.on ? "" : "1"}">${a.on ? "Turn off" : "Start with Windows"}</button>` : ""}<button class="btn sec sm" data-act="quitapp">Stop SETOCX</button></div><p class="small" id="m_as"></p>`,
    );
  };
  const startCard = () =>
    !(D.app && D.app.firstRun)
      ? ""
      : `<section class="card" style="margin-bottom:16px"><h2>Welcome to SETOCX</h2><p>SETOCX already works with public prices and news. For better stock prices and more news, add your own free keys. It takes about 5 minutes.</p><ol style="padding-left:20px;line-height:1.7"><li><b>Alpaca (recommended).</b> <a href="https://app.alpaca.markets/signup" target="_blank" rel="noopener">Make a free account</a>, choose the Paper account, create API keys, and paste the Key ID and Secret key under <b>Data keys</b> below. Press <b>Save</b>, then <b>Test connection</b>.</li><li><b>NVIDIA (optional).</b> <a href="https://build.nvidia.com/settings/api-keys" target="_blank" rel="noopener">Get a free key</a> for short news summaries.</li><li><b>Finnhub (optional).</b> <a href="https://finnhub.io/register" target="_blank" rel="noopener">Get a free key</a> for backup news and earnings dates.</li><li><b>Claude Opus reviews (optional).</b> These need <a href="https://claude.com/claude-code" target="_blank" rel="noopener">Claude Code</a> installed and signed in with your own Claude plan. SETOCX works without it.</li></ol><p class="small mut">Your keys stay in Windows Credential Manager on this PC. Nobody else can see them, including the person who sent you SETOCX. Paper-only, not financial advice.</p></section>`;
  const wrapS = V.settings;
  V.settings = () => {
    const g = `<div class="grid g11" style="margin-top:16px"><div class="stack">${keysCard()}</div><div class="stack">${bgCard()}${btCard()}${stCard()}${aiCard()}</div></div>`;
    return D.app && D.app.firstRun ? startCard() + g + '<div style="height:16px"></div>' + wrapS() : wrapS() + g;
  };
  /* ---- research: deep analysis block ---- */
  const pts = (l, cls) =>
    l.length
      ? SX.checks(
          l.map((x) => ({ text: x.point + " (" + x.strength + ")" })),
          cls,
        )
      : '<p class="small mut">None listed.</p>';
  const one = (a) => {
    const x = a.analysis;
    return `<div style="border-top:1px solid var(--border);padding-top:12px;margin-top:12px"><span class="tag">Claude Opus</span> <span class="tag ${x.verdict === "confirm" ? "BUY" : x.verdict === "reject" ? "SELL" : ""}">${x.verdict === "confirm" ? "CONFIRMED" : x.verdict === "reject" ? "REJECTED" : "WATCH ONLY"}</span><p><b>${esc(x.verdict_reason)}</b></p>${x.news_summary ? `<p class="small">${esc(x.news_summary)}</p>` : ""}<p>${esc(x.plain_hypothesis)}</p><p class="small mut">Opus sees direction: ${esc(x.direction_view)}. Agrees with the engine: ${esc(x.engine_agreement)}. Already priced in? ${esc(x.priced_in_risk)}. ${esc(x.priced_in_reason)}</p><h3>For</h3>${pts(x.evidence_for, "pos")}<h3>Against</h3>${pts(x.evidence_against, "neg")}<h3>Risks</h3><ul class="small">${x.risks.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>${x.missing_information.length ? `<h3>Missing information</h3><ul class="small">${x.missing_information.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}<p class="small"><b>What would change this view:</b> ${esc(x.what_would_change_the_view)}</p><p class="small mut">${esc(a.label)} · ${SX.ago(new Date(a.createdAt * 1000).toISOString())}</p></div>`;
  };
  const aiBlock = (i) => {
    const a = D.ai || { claude: {} },
      job = a.job || {},
      run = job.state === "running",
      items = D.an[i.id] || [],
      o = i.opus || {};
    let b;
    if (i.signal === "watch" && !items.length)
      b = '<p class="small mut">Opus reviews ideas that passed every engine check. This one is on the watchlist.</p>';
    else
      b = `<p class="small"><b>${esc(o.label || "")}</b>${o.reason ? ": " + esc(o.reason) : ""}</p><button class="btn sec sm" data-act="airun" data-id="${i.id}" ${a.claude.installed && !run ? "" : "disabled"}>Review now with Claude Opus</button><p class="small mut" id="aijob">${run ? "Working… " + job.done + " of " + job.total + " (can take a few minutes)" : a.claude.installed ? "" : "Claude Code is needed. See Settings."}</p>${items
        .filter((x) => x.provider.startsWith("claude"))
        .map(one)
        .join("")}`;
    return `<section class="card" style="margin-top:16px"><div class="cardhead"><h2>Opus review</h2><span class="tag">UNVALIDATED</span></div>${b}</section>`;
  };
  const cur = () => {
    const l = allIdeas();
    return l.find((x) => x.id === S.rSel) || l[0];
  };
  const wrapR = V.research;
  V.research = () => {
    const h = emptyMsg(wrapR()),
      i = cur();
    if (!i) return h;
    if (!(i.id in D.an)) {
      D.an[i.id] = [];
      api("/api/ai/analysis?ideaId=" + encodeURIComponent(i.id))
        .then((r) => {
          D.an[i.id] = r.items;
          if (S.route === "research") render();
        })
        .catch(() => {});
    }
    return h.replace(/<p class="small mut" style="margin-top:24px">/, aiBlock(i) + "$&");
  };
  /* ---- Opus badge on signal tags, banner, NVIDIA news notes ---- */
  const st0 = SX.sigTag;
  SX.sigTag = (i) => {
    const o = i.opus;
    return (
      st0(i) +
      (o && o.label && o.status !== "watch" ? ` <span class="tag" title="${esc(o.reason || "")}">${esc(o.label.toUpperCase())}</span>` : "")
    );
  };
  const nr0 = SX.newsRow;
  SX.newsRow = (n, sel) =>
    nr0(n, sel) +
    (n.aiSummary
      ? `<div class="small mut" style="margin:-4px 0 8px 52px">${esc(n.aiSummary)}${n.aiTag ? " · " + esc(n.aiTag) : ""} <span title="Written by a helper AI. Unvalidated.">(AI note)</span></div>`
      : "");
  const wrapO0 = () =>
    S.feed && S.feed.opus && !S.feed.opus.available
      ? `<section class="card" style="margin-bottom:16px"><b>No Opus review.</b> ${esc(S.feed.opus.message)}</section>`
      : "";
  const emptyMsg = (h) => {
    const n = S.feed && S.feed.opus && S.feed.opus.rejectedCount;
    return n ? h.replace(/No setups meet the bar right now\./g, `No setups passed today. Opus rejected ${n} (see watchlist).`) : h;
  };
  const noEdge = () =>
    S.feed && S.feed.banner ? `<section class="card" style="margin-bottom:16px"><b>${esc(S.feed.banner)}</b></section>` : "";
  const rv = (v) => (v == null ? "-" : (v > 0 ? "+" : "") + v + "R");
  const runRow = (b) => {
    const m = b.metrics || {},
      x = m.walkForward || m.spike || m.fixedParams || {};
    return `<tr><td>${esc(b.label || b.mode || "")}${b.exploratory ? ' <span class="tag">EXPLORATORY</span>' : ""}${b.verdict ? `<div class="small mut">${esc(b.verdict.split(":")[0])}</div>` : ""}</td><td class="r num">${x.trades ?? 0}</td><td class="r num">${rv(x.avg_R)}</td></tr>`;
  };
  const runsCard = () => {
    const a = D.eng;
    if (!a) return "";
    const rs = (a.backtests || []).filter((b) => !b.isSynthetic);
    return `<section class="card" style="margin-top:16px"><h2 style="margin-bottom:12px">Backtests</h2>${rs.length ? `<table><thead><tr><th>Test</th><th class="r">Trades</th><th class="r">Avg R</th></tr></thead><tbody>${rs.map(runRow).join("")}</tbody></table><p class="small mut">After costs. Exploratory means the data was seen before the test, so it is not evidence.</p>` : '<p class="small mut">No valid backtest yet.</p>'}</section>
 <section class="card" style="margin-top:16px"><h2 style="margin-bottom:12px">Live paper tracking</h2><table><thead><tr><th>Rules</th><th class="r">Finished trades</th><th class="r">Open</th><th class="r">Avg R</th></tr></thead><tbody>${Object.entries(
   a.paperProgress || {},
 )
   .filter(([q]) => q !== "news+price" || !a.paperProgress.champion)
   .map(
     ([q, p]) =>
       `<tr><td>${esc({ champion: "Live rules", opusConfirmed: "Live rules, confirmed by Opus", spike: "News spike (hidden test)" }[q] || q)}</td><td class="r num">${p.paperTrades} of ${p.target}</td><td class="r num">${p.open ?? "-"}</td><td class="r num">${rv(p.avgR)}</td></tr>`,
   )
   .join("")}</tbody></table><p class="small mut">No conclusion before 200 finished trades and 8 weeks.</p></section>`;
  };
  const champLine = (c) =>
    c
      ? `<b>Live rules: ${esc(c.kind === "ml" ? "Price rules + ML filter" : c.label)}</b> <span class="small mut">${esc(c.description)}</span>`
      : "";
  const mlRow = (t, x) =>
    `<tr><td>${t}</td><td class="r num">${(x && x.trades) || 0}</td><td class="r num">${rv(x ? (x.avgR !== undefined ? x.avgR : x.avg_R) : null)}</td></tr>`;
  const ruleTxt = {
    a: "Enough trades and better than now",
    b: "Beats random",
    c: "Good on live paper trades",
    d: "Really different",
    e: "Makes money after costs",
  };
  const champCard = () => {
    const a = D.eng;
    if (!a || !a.challengerMl) return "";
    const m = a.challengerMl,
      o = m.oos || {},
      mo = m.model,
      p = a.promotions || [];
    const st = !mo
      ? "Not trained yet. Training runs on this PC every Sunday."
      : mo.status !== "ok"
        ? "Last training: not enough price history."
        : mo.usable === false
          ? "Last training: the model found no ideas worth keeping."
          : "Trained " + (mo.cutoff || "").slice(0, 10) + (mo.active ? " and now being tested on paper." : ".");
    return `<section class="card" style="margin-top:16px"><h2 style="margin-bottom:12px">Live rules and challengers</h2><p>${champLine(a.championInfo)}</p>
 <h3>Machine-learning challenger</h3><p class="small">${esc(st)} It may only skip ideas. It cannot create trades or change prices.</p>${mo && mo.dataNote ? `<p class="small"><b>${esc(mo.dataNote.label)}</b>: ${esc(mo.dataNote.text)}</p>` : ""}
 <table><thead><tr><th>Ideas</th><th class="r">Trades</th><th class="r">Avg R</th></tr></thead><tbody>${mlRow("History: kept by the model", o.kept)}${mlRow("History: all ideas", o.base)}${mlRow("Live paper: kept by the model", m.forward && m.forward.kept)}${mlRow("Live paper: all ideas", m.forward && m.forward.base)}</tbody></table>
 <p class="small mut">${esc(m.evidence ? m.evidence.label : "")}${o.lift ? ". " + (o.lift.rankingSkill ? "It ranks better ideas higher in past data." : "It could not tell better ideas from worse ones in past data.") : ""}${m.killSwitch ? '. <span class="down">Stopped by the safety switch after losses.</span>' : ""}</p>
 <h3>Settings challenger</h3><p class="small mut">${esc(a.challenger && a.challenger.evidence ? a.challenger.evidence.label : "")}</p>
 ${
   p.length
     ? `<h3>Weekly decisions</h3><table><thead><tr><th>Week</th><th>Challenger</th><th>Result</th></tr></thead><tbody>${p
         .slice(0, 8)
         .map(
           (x) =>
             `<tr><td>${esc((x.cutoff || "").slice(0, 10))}${x.dataNote ? `<div class="small mut">${esc(x.dataNote.label)}</div>` : ""}</td><td>${x.kind === "ml" ? "Machine learning" : "Settings"}</td><td>${
               x.promoted
                 ? '<span class="up">Became the live rules</span>'
                 : esc(
                     x.reason ||
                       "Not promoted. Missed: " +
                         Object.entries(x.checks || {})
                           .filter(([, v]) => !v.pass)
                           .map(([k]) => ruleTxt[k] || k)
                           .join(", "),
                   )
             }</td></tr>`,
         )
         .join("")}</tbody></table>`
     : ""
 }</section>`;
  };
  const vsCard = () => {
    const v = D.vs;
    if (!v) return "";
    const pc = (x) => (x == null ? "-" : Math.round(x * 100) + "%"),
      row = (t, k, g) =>
        `<tr><td>${t}</td><td class="r num">${v[k][g].trades}</td><td class="r num">${pc(v[k][g].hitRate)}</td><td class="r num">${rv(v[k][g].avgR)}</td></tr>`;
    return `<section class="card" style="margin-top:16px"><div class="cardhead"><h2>Opus vs NVIDIA</h2><span class="tag">${v.resolved} OF ${v.target}</span></div><p><b>${esc(v.headline)}</b></p><p class="small">Same verdict: ${v.judgedByBoth ? pc(v.agreementRate) + " of " + v.judgedByBoth + " ideas" : "no shared ideas yet"}.</p>
 <table><thead><tr><th>Verdict</th><th class="r">Trades</th><th class="r">Hit rate</th><th class="r">Avg R</th></tr></thead><tbody>${row("Opus confirmed", "opus", "confirmed")}${row("Opus did not confirm", "opus", "notConfirmed")}${row("NVIDIA confirmed", "nvidia", "confirmed")}${row("NVIDIA did not confirm", "nvidia", "notConfirmed")}</tbody></table><p class="small mut">${esc(v.note)}</p></section>`;
  };
  const wrapA = V.analytics;
  V.analytics = () => {
    if (!D.engAt || Date.now() - D.engAt > 60000) {
      D.engAt = Date.now();
      api("/api/analytics")
        .then((r) => {
          D.eng = r;
          if (S.route === "analytics") render();
        })
        .catch(() => {});
      api("/api/opus/versus")
        .then((r) => {
          D.vs = r;
          if (S.route === "analytics") render();
        })
        .catch(() => {});
    }
    if (!D.sc) {
      D.sc = { groups: [] };
      api("/api/opus/scorecard")
        .then((r) => {
          D.sc = r;
          if (S.route === "analytics") render();
        })
        .catch(() => {});
    }
    const f = (v) => (v == null ? "—" : v);
    return (
      noEdge() +
      wrapA() +
      runsCard() +
      champCard() +
      vsCard() +
      `<section class="card" style="margin-top:16px"><div class="cardhead"><h2>Does Opus help?</h2></div><table><thead><tr><th>Opus verdict</th><th class="r">Trades</th><th class="r">Hit rate</th><th class="r">Avg R</th></tr></thead><tbody>${(D.sc.groups || []).map((g) => `<tr><td>${esc(g.group)}</td><td class="r num">${g.trades}</td><td class="r num">${g.hitRate == null ? "—" : Math.round(g.hitRate * 100) + "%"}</td><td class="r num">${f(g.avgR)}</td></tr>`).join("")}</tbody></table><p class="small mut">${esc(D.sc.note || "")} Opus is not backtested on purpose: it has seen past market outcomes, so a replay would be contaminated. Only forward paper results count.</p></section>`
    );
  };
  /* ---- first-run hint ---- */
  const wrapO = V.overview;
  V.overview = () => {
    const h =
      noEdge() +
      (S.feed && S.feed.champion ? `<p style="margin:0 0 16px">${champLine(S.feed.champion)}</p>` : "") +
      wrapO0() +
      emptyMsg(wrapO());
    return D.app && D.app.firstRun
      ? `<section class="card" style="margin-bottom:16px"><b>Welcome.</b> Add your own free keys in <a href="#/settings">Settings</a> for better stock prices and more news.</section>` +
          h
      : h;
  };
  /* ---- actions ---- */
  const T = (SX.actions = {
    savekey: async (t) => {
      const p = t.dataset.p,
        k = val("k_" + p + "_key").trim(),
        s = val("k_" + p + "_secret").trim();
      try {
        D.app.keys = (await api("/api/keys", { method: "POST", body: JSON.stringify({ provider: p, key: k, secret: s || null }) })).keys;
        D.app.firstRun = !D.app.keys.alpaca;
        D.ai = await api("/api/ai/status");
        delete D.draft["k_" + p + "_key"];
        delete D.draft["k_" + p + "_secret"];
        toast("Saved");
        render();
        setTimeout(() => SX.hook.boot().catch(() => {}), 4000);
      } catch (e) {
        msg("m_" + p, false, e.message);
      }
    },
    testkey: async (t) => {
      const p = t.dataset.p;
      msg("m_" + p, true, "Testing…");
      try {
        const r = await api("/api/keys/test", {
          method: "POST",
          body: JSON.stringify({
            provider: p,
            key: val("k_" + p + "_key").trim() || null,
            secret: val("k_" + p + "_secret").trim() || null,
          }),
        });
        msg("m_" + p, r.ok, r.message);
      } catch (e) {
        msg("m_" + p, false, e.message);
      }
    },
    delkey: async (t) => {
      if (!confirm("Remove this saved key?")) return;
      const p = t.dataset.p;
      try {
        D.app.keys = (await api("/api/keys/" + p, { method: "DELETE" })).keys;
        D.ai = await api("/api/ai/status");
        render();
      } catch (e) {
        msg("m_" + p, false, e.message);
      }
    },
    btstart: async () => {
      try {
        D.bt = await api("/api/backtest/start", { method: "POST", body: JSON.stringify({ months: 20 }) });
        render();
        poll();
      } catch (e) {
        msg("btmsg", false, e.message);
      }
    },
    deepcheck: async () => {
      msg("m_deep", true, "Testing… (up to a minute)");
      try {
        const r = await api("/api/ai/check-claude", { method: "POST" });
        msg("m_deep", r.ok, r.message);
      } catch (e) {
        msg("m_deep", false, e.message);
      }
    },
    opsave: async () => {
      try {
        await api("/api/ai/opus-settings", {
          method: "POST",
          body: JSON.stringify({ auto: $("#opauto").checked, everyHours: +$("#ophrs").value, dailyMax: +$("#opmax").value }),
        });
        D.ai = await api("/api/ai/status");
        toast("Saved");
        render();
      } catch (e) {
        toast(e.message);
      }
    },
    stsave: async () => {
      try {
        D.st = await api("/api/storage/settings", {
          method: "POST",
          body: JSON.stringify({ auto: $("#stauto").checked, capMB: Math.round(+$("#stcap").value * 1000), copyTo: $("#stcopy").value }),
        });
        toast("Saved");
        render();
      } catch (e) {
        msg("m_st", false, e.message);
      }
    },
    bgset: async (t) => {
      try {
        D.as = await api("/api/autostart", { method: "POST", body: JSON.stringify({ on: !!t.dataset.v }) });
        render();
      } catch (e) {
        msg("m_as", false, e.message);
      }
    },
    quitapp: async () => {
      if (!confirm("Stop SETOCX? Virtual trading and learning pause until you open it again.")) return;
      try {
        await api("/api/quit", { method: "POST", body: "{}" });
        msg("m_as", true, "SETOCX has stopped. You can close this window.");
      } catch (e) {
        msg("m_as", false, e.message);
      }
    },
    stclean: async () => {
      msg("m_st", true, "Cleaning…");
      try {
        const r = await api("/api/storage/clean", { method: "POST", body: "{}" });
        D.st = r.usage;
        render();
        toast(r.result.files.length ? mbT(r.result.movedMB) + " moved to the Recycle Bin" : "Nothing to clean");
      } catch (e) {
        msg("m_st", false, e.message);
      }
    },
    loadmodels: async () => {
      msg("m_models", true, "Loading…");
      try {
        const r = await api("/api/ai/models");
        D.models = r.models;
        D.ai.nvidia.model = r.selected || "";
        render();
      } catch (e) {
        msg("m_models", false, e.message);
      }
    },
    airun: async (t) => {
      const id = t.dataset.id;
      try {
        D.ai.job = await api("/api/ai/analyse", { method: "POST", body: JSON.stringify({ ideaIds: [id] }) });
        render();
        aipoll(id);
      } catch (e) {
        toast(e.message);
      }
    },
  });
  document.addEventListener("change", async (e) => {
    if (e.target.id === "nimmodel" && e.target.value) {
      try {
        await api("/api/ai/model", { method: "POST", body: JSON.stringify({ model: e.target.value }) });
        D.ai.nvidia.model = e.target.value;
        toast("Model saved");
      } catch (x) {
        toast(x.message);
      }
    }
  });
  function aipoll(id) {
    const t = setInterval(async () => {
      try {
        D.ai = await api("/api/ai/status");
        const j = D.ai.job,
          el = $("#aijob");
        if (el && j.state === "running") el.textContent = "Working… " + j.done + " of " + j.total + " (queued, can take a few minutes)";
        if (j.state !== "running") {
          clearInterval(t);
          const r = await api("/api/ai/analysis?ideaId=" + encodeURIComponent(id));
          D.an[id] = r.items;
          if (j.skipped && j.skipped.length) toast(j.skipped[0].reason);
          render();
        }
      } catch (e) {
        clearInterval(t);
      }
    }, 3000);
  }
  function poll() {
    const t = setInterval(async () => {
      try {
        D.bt = await api("/api/backtest/status");
        const el = $("#btmsg");
        if (el) el.innerHTML = btText(D.bt);
        if (D.bt.state !== "running") {
          clearInterval(t);
          if (D.bt.state === "done") {
            S.feed = await SX.loadFeed();
          }
          render();
        }
      } catch (e) {
        clearInterval(t);
      }
    }, 3000);
  }
  load().then(() => {
    if (D.app && D.app.firstRun && !sessionStorage.getItem("sx.welcome")) {
      sessionStorage.setItem("sx.welcome", "1");
      location.hash = "#/settings";
    }
    if (S.feed) render();
    if (D.bt && D.bt.state === "running") poll();
  });
})(window.SX);
