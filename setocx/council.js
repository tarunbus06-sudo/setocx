/* AI council: Settings card (on/off, status) and a read-only detail block on the Research page. The Opus verdict stays the main label. */
(function (SX) {
  if (!window.SX_DESKTOP || !SX.hook) return;
  const { S, V, render, toast, allIdeas } = SX.hook,
    { esc, card } = SX;
  const C = { st: null, det: {} };
  const api = async (p, o = {}) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...o });
    let j = {};
    try {
      j = await r.json();
    } catch (e) {}
    if (!r.ok) throw new Error(j.detail || "Error " + r.status);
    return j;
  };
  async function load() {
    try {
      C.st = await api("/api/council/status");
    } catch (e) {}
  }
  const settingsCard = () => {
    const s = C.st;
    if (!s) return card("AI council", '<p class="small mut">Loading…</p>');
    return card(
      "AI council (optional)",
      `<p class="small mut">Gemini and NVIDIA each judge a new idea on their own, then see each other's reasoning once and give a final verdict. If <b>both</b> say reject or watch-only, Claude Opus is not asked (saves your Claude plan). Anything else goes to Opus, plus a random 1 in ${s.auditEvery} of the rejected ones as a check. The council can only remove ideas from Opus's queue: it never confirms, ranks or changes anything. Every engine idea is still paper-tracked.</p>
 <div class="field"><label><input type="checkbox" id="cn_on" ${s.enabled ? "checked" : ""}> Use the council</label></div>
 <p class="small ${s.active ? "up" : "mut"}">${s.active ? "Active. Decision path: " + esc(s.pathVersion) + ". Decided today: " + s.decidedToday + " of " + s.dailyMax + "." : "Not active. " + esc(s.why)}</p>
 ${s.lastError ? `<p class="small down">Last problem: ${esc(s.lastError)}. Ideas go straight to Opus until it works again.</p>` : ""}
 ${s.geminiKey ? `<div class="field"><label><input type="checkbox" id="cn_news" ${s.newsGemini ? "checked" : ""}> Use Gemini for news summaries (news is public data)</label></div>` : '<p class="small mut">Add a Google AI Studio key above to use Gemini for news summaries and the council.</p>'}
 <p class="small mut">Privacy: idea data and headlines go to NVIDIA and Google. Google's free tier may use them to improve its products.</p>`,
    );
  };
  const wrapS = V.settings;
  V.settings = () => wrapS() + `<div class="grid g11" style="margin-top:16px"><div class="stack">${settingsCard()}</div></div>`;
  document.addEventListener("change", async (e) => {
    const id = e.target.id;
    if (id !== "cn_on" && id !== "cn_news") return;
    try {
      C.st = await api("/api/council/settings", {
        method: "POST",
        body: JSON.stringify(id === "cn_on" ? { on: e.target.checked } : { newsGemini: e.target.checked }),
      });
      toast("Saved");
      render();
    } catch (x) {
      toast(x.message);
    }
  });
  const LBL = {
    skip: "Both AIs rejected. Opus was not asked.",
    audit: "Both AIs rejected. Opus checked it anyway (random audit).",
    shortlist: "Sent to Opus.",
  };
  const row = (n, x) =>
    x
      ? `<tr><td>${n}</td><td>${esc(x.round1.verdict)} → <b>${esc(x.round2.verdict)}</b></td><td class="small">${esc(x.round2.reason)}</td></tr>`
      : "";
  const block = (i) => {
    const d = C.det[i.id];
    if (!d || !d.decision) return "";
    const x = d.decision;
    return `<section class="card" style="margin-top:16px"><div class="cardhead"><h2>AI council (detail)</h2><span class="tag">UNVALIDATED</span></div><p class="small"><b>${esc(LBL[x.outcome] || x.outcome)}</b>${x.split ? " The two AIs disagreed." : ""}</p>
 <table><thead><tr><th>AI</th><th>Round 1 → final</th><th>Why</th></tr></thead><tbody>${row("Gemini", x.gemini)}${row("NVIDIA", x.nvidia)}</tbody></table><p class="small mut">The council only decides whether Opus is asked. The Opus verdict above is the one that counts. Path: ${esc(x.pathVersion)}.</p></section>`;
  };
  const cur = () => {
    const l = allIdeas();
    return l.find((x) => x.id === S.rSel) || l[0];
  };
  const wrapR = V.research;
  V.research = () => {
    const h = wrapR(),
      i = cur();
    if (!i) return h;
    if (!(i.id in C.det)) {
      C.det[i.id] = null;
      api("/api/council/idea?ideaId=" + encodeURIComponent(i.id))
        .then((r) => {
          C.det[i.id] = r;
          if (S.route === "research") render();
        })
        .catch(() => {});
    }
    const b = block(i);
    return b ? h.replace(/<p class="small mut" style="margin-top:24px">/, b + "$&") : h;
  };
  load();
})(window.SX);
