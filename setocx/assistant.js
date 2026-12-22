/* Ask SETOCX: chat panel with browser voice (Web Speech API: speech-to-text + read-aloud) and the Settings card for the optional Gemini key.
   Read-only: it only calls /api/assistant/*. Answers are plain text (escaped), never HTML. Active only in the local desktop launcher. */
(function (SX) {
  if (!window.SX_DESKTOP || !SX.hook) return;
  const { V, render, toast } = SX.hook,
    { esc, card } = SX;
  const A = {
    open: false,
    busy: false,
    msgs: [],
    st: null,
    listening: false,
    speak: localStorage.getItem("sx.ax.speak") === "1",
    autosend: localStorage.getItem("sx.ax.auto") !== "0",
    vname: localStorage.getItem("sx.ax.voice") || "",
    rate: Math.min(1.5, Math.max(0.7, +localStorage.getItem("sx.ax.rate") || 1)),
    asset: null,
    draft: {},
  };
  const api = async (p, o = {}) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...o });
    let j = {};
    try {
      j = await r.json();
    } catch (e) {}
    if (!r.ok) throw new Error(j.detail || "Error " + r.status);
    return j;
  };
  const $ = (s) => document.querySelector(s);
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const CHIPS = [
    "Open my Vault",
    "What's Bitcoin at?",
    "Will Bitcoin go up or down?",
    "Read my alerts",
    "Add gold to my Vault",
    "What are the top ideas right now?",
    "What can I say?",
  ];
  let rec = null;
  async function loadStatus() {
    try {
      A.st = await api("/api/assistant/status");
    } catch (e) {}
  }
  /* ---- panel ---- */
  function mount() {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "assistant.css";
    document.head.appendChild(css);
    const fab = document.createElement("button");
    fab.className = "ax-fab";
    fab.type = "button";
    fab.id = "ax-fab";
    fab.textContent = "Ask SETOCX";
    fab.setAttribute("aria-label", "Ask SETOCX");
    const p = document.createElement("section");
    p.className = "ax-panel";
    p.id = "ax-panel";
    p.setAttribute("aria-label", "Ask SETOCX");
    p.innerHTML = `<div class="ax-head"><div><b>Ask SETOCX</b><small id="ax-sub">Say a command or ask a question.</small></div><button class="ax-x" id="ax-close" type="button" aria-label="Close">×</button></div>
 <div class="ax-log" id="ax-log" aria-live="polite"></div>
 <div class="ax-foot"><div class="ax-row"><button class="ax-mic" id="ax-mic" type="button" title="Speak" aria-label="Speak your question">🎤</button><input id="ax-in" type="text" maxlength="800" placeholder="Say or type a command or question" autocomplete="off"><button class="btn sm" id="ax-send" type="button">Send</button></div>
 <div class="ax-opts"><label><input type="checkbox" id="ax-speak"> Read answers aloud</label><label><input type="checkbox" id="ax-auto"> Send when I stop talking</label></div>
 <p class="ax-note">Not financial advice. Paper only. I ask before I change anything, and I can't place orders.</p></div>`;
    fab.title = "Press Ctrl+Space to talk";
    document.body.append(fab, p);
    $("#ax-speak").checked = A.speak;
    $("#ax-auto").checked = A.autosend;
    if (!SR) {
      $("#ax-mic").disabled = true;
      $("#ax-mic").title = "Voice input needs Microsoft Edge or Chrome";
    }
    fab.addEventListener("click", () => toggle());
    $("#ax-close").addEventListener("click", () => toggle(false));
    $("#ax-send").addEventListener("click", () => send());
    $("#ax-in").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        A.voice = false;
        send();
      }
    });
    $("#ax-mic").addEventListener("click", listen);
    $("#ax-speak").addEventListener("change", (e) => {
      A.speak = e.target.checked;
      localStorage.setItem("sx.ax.speak", A.speak ? "1" : "0");
      if (!A.speak) speechSynthesis.cancel();
    });
    $("#ax-auto").addEventListener("change", (e) => {
      A.autosend = e.target.checked;
      localStorage.setItem("sx.ax.auto", A.autosend ? "1" : "0");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && A.open) toggle(false);
      if (e.ctrlKey && e.code === "Space" && !e.repeat) {
        e.preventDefault();
        if (!A.open) toggle(true);
        listen();
      }
    });
    draw();
  }
  function toggle(v) {
    A.open = v === undefined ? !A.open : v;
    $("#ax-panel").classList.toggle("open", A.open);
    if (A.open) {
      loadStatus().then(sub);
      setTimeout(() => $("#ax-in").focus(), 50);
    } else {
      A.pending = null;
      draw();
      stopListen();
      window.speechSynthesis && speechSynthesis.cancel();
    }
  }
  function sub() {
    const s = A.st,
      el = $("#ax-sub");
    if (!el || !s) return;
    el.textContent = s.ready
      ? "Using " + (s.provider === "gemini" ? "Google Gemini" : "NVIDIA") + " for free questions. Commands work without AI."
      : "Commands work. Add an AI key in Settings to ask free questions.";
  }
  function draw() {
    const log = $("#ax-log");
    if (!log) return;
    log.textContent = "";
    if (!A.msgs.length) {
      const m = document.createElement("div");
      m.className = "ax-m a";
      m.textContent = 'Hi. Tell me what to do, for example "open my Vault" or "add Tesla to my Vault". I never trade.';
      log.appendChild(m);
      const c = document.createElement("div");
      c.className = "ax-chips";
      CHIPS.forEach((t) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "ax-chip";
        b.textContent = t;
        b.addEventListener("click", () => send(t));
        c.appendChild(b);
      });
      log.appendChild(c);
    }
    A.msgs.forEach((x) => {
      const m = document.createElement("div");
      m.className = "ax-m " + (x.role === "user" ? "u" : "a") + (x.warn ? " warn" : "");
      m.textContent = x.content;
      if (x.odds) m.appendChild(bar(x.odds));
      if (x.note) {
        const s = document.createElement("span");
        s.className = "ax-src";
        s.textContent = x.note;
        m.appendChild(s);
      }
      if (x.ask && A.pending === x.ask) {
        const r = document.createElement("div");
        r.className = "ax-yn";
        [
          ["Yes", true],
          ["No", false],
        ].forEach(([t, v]) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "btn sm" + (v ? " acc" : " sec");
          b.textContent = t;
          b.addEventListener("click", () => {
            A.voice = false;
            settle(v);
          });
          r.appendChild(b);
        });
        m.appendChild(r);
      }
      log.appendChild(m);
    });
    if (A.busy) {
      const m = document.createElement("div");
      m.className = "ax-m a";
      m.textContent = "Reading SETOCX data…";
      log.appendChild(m);
    }
    log.scrollTop = log.scrollHeight;
  }
  /* red and green bar: how often the price really rose or fell the next day. Widths are the measured shares, nothing is exaggerated */
  function bar(o) {
    const d = document.createElement("div");
    d.className = "ax-odds";
    d.setAttribute("role", "img");
    d.setAttribute("aria-label", `${o.name}: up ${o.up}%, down ${o.down}%${o.label ? "" : " of past days"}`);
    const h = document.createElement("div");
    h.className = "ax-ob-h";
    [
      ["▲ Up " + o.up + "%", "up"],
      ["▼ Down " + o.down + "%", "down"],
    ].forEach(([t, c]) => {
      const s = document.createElement("b");
      s.className = c;
      s.textContent = t;
      h.appendChild(s);
    });
    const b = document.createElement("div");
    b.className = "ax-ob";
    [
      ["g", o.up],
      ["r", o.down],
    ].forEach(([c, w]) => {
      const s = document.createElement("i");
      s.className = c;
      s.style.width = w + "%";
      b.appendChild(s);
    });
    const n = document.createElement("div");
    n.className = "ax-ob-n";
    n.textContent = o.label || "Past record of " + o.ticker + ", one day ahead";
    d.append(h, b, n);
    return d;
  }
  /* ---- actions: a fixed list. A change runs only after Yes, through the Vault's own routes ---- */
  const OPS = {
    add: (o) => ["/api/vault/assets", "POST", { symbol: o.symbol, assetClass: o.assetClass }],
    remove: (o) => ["/api/vault/assets/" + encodeURIComponent(o.symbol), "DELETE"],
    alert: (o) => ["/api/vault/alerts", "POST", { symbol: o.symbol, op: o.dir, price: o.price }],
    del_alert: (o) => ["/api/vault/alerts/" + encodeURIComponent(o.id), "DELETE"],
    note: (o) => ["/api/vault/assets/" + encodeURIComponent(o.symbol), "PATCH", { note: o.text }],
  };
  const YES = /^(yes|yeah|yep|yup|sure|ok|okay|confirm|correct|do it|go ahead|yes please|please do)[.! ]*$/i,
    NO = /^(no|nope|nah|cancel|stop|don'?t|never ?mind|no thanks|no thank you)[.! ]*$/i;
  function act(a) {
    if (a.type === "go") {
      if (a.symbol) SX.hook.openAsset(a.symbol);
      else SX.hook.go(a.route);
    } else if (a.type === "theme") SX.hook.setTheme(a.value);
  }
  async function settle(yes) {
    const p = A.pending;
    if (!p || A.busy) return;
    A.pending = null;
    if (!yes) {
      reply("Okay, I changed nothing.");
      return;
    }
    A.busy = true;
    draw();
    let n = 0,
      t = p.done,
      warn = false;
    try {
      for (const o of p.ops) {
        const [u, m, b] = OPS[o.op](o);
        await api(u, { method: m, ...(b ? { body: JSON.stringify(b) } : {}) });
        n++;
      }
    } catch (e) {
      warn = true;
      t = (n ? "Only part of that worked. " : "That did not work. ") + e.message;
    }
    A.busy = false;
    if (SX.reloadVault) SX.reloadVault().catch(() => {});
    reply(t, warn);
  }
  function reply(t, warn) {
    A.msgs.push({ role: "assistant", content: t, cmd: true, warn });
    draw();
    say(t);
  }
  async function send(text) {
    const inp = $("#ax-in");
    const q = (text || inp.value).trim();
    if (!q || A.busy) return;
    inp.value = "";
    stopListen();
    if (A.pending && (YES.test(q) || NO.test(q))) {
      A.msgs.push({ role: "user", content: q, cmd: true });
      settle(YES.test(q));
      return;
    }
    A.pending = null;
    const hist = A.msgs
      .filter((m) => !m.warn && !m.cmd)
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.content }));
    A.msgs.push({ role: "user", content: q });
    A.busy = true;
    draw();
    try {
      const r = await api("/api/assistant/chat", {
        method: "POST",
        body: JSON.stringify({ message: q, history: hist, asset: A.asset || (SX.hook.S.route === "markets" ? SX.hook.S.asset : null) }),
      });
      if (r.source === "setocx-command") {
        A.msgs[A.msgs.length - 1].cmd = true;
        if (r.symbol) A.asset = r.symbol;
        const a = r.action,
          ask = a && a.type === "confirm" ? a : null;
        A.pending = ask;
        A.msgs.push({ role: "assistant", content: r.answer, cmd: true, ask, note: r.note, odds: r.odds });
        A.busy = false;
        draw();
        if (a && !ask) act(a);
        say(r.answer, !!ask);
        return;
      }
      const note =
        (r.source === "setocx-rules" ? "Built from SETOCX data by fixed rules. " : "AI answer. ") +
        "Data as of " +
        (r.asOf || "unknown") +
        ". Not financial advice.";
      A.msgs.push({ role: "assistant", content: r.answer, note });
      say(r.answer);
    } catch (e) {
      A.msgs.push({ role: "assistant", content: e.message, warn: true });
    }
    A.busy = false;
    draw();
  }
  /* ---- voice ---- */
  /* after a spoken command that needs a yes, the microphone opens again for the answer */
  function say(t, hear) {
    const again = () => {
      if (hear && A.voice && A.pending && A.open && !A.listening) listen();
    };
    if (!A.speak || !window.speechSynthesis) {
      again();
      return;
    }
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(
      String(t)
        .replace(/[*_`#]/g, "")
        .slice(0, 1500),
    );
    const v = voiceNow();
    if (v) {
      u.voice = v;
      u.lang = v.lang;
    } else u.lang = navigator.language || "en-GB";
    u.rate = A.rate;
    u.onend = again;
    A.utt = u;
    speechSynthesis.speak(u);
  }
  /* ---- which voice: the free ones in Windows and in the browser ---- */
  const voices = () => (window.speechSynthesis ? speechSynthesis.getVoices() : []),
    natural = (v) => /natural|online|google/i.test(v.name);
  const voiceNow = () => voices().find((v) => v.voiceURI === A.vname) || null;
  const vlabel = (v) =>
    v.name
      .replace(/^Microsoft\s+/, "")
      .replace(/\s*Online\s*\(Natural\)/i, "")
      .replace(/\s+-\s+.*$/, "") +
    " (" +
    v.lang +
    ")" +
    (v.localService ? "" : ", online");
  function voiceOptions() {
    const l = voices(),
      me = (navigator.language || "en").slice(0, 2).toLowerCase(),
      mine = (v) => [me, "en"].includes(v.lang.slice(0, 2).toLowerCase());
    const opt = (v) => `<option value="${esc(v.voiceURI)}" ${v.voiceURI === A.vname ? "selected" : ""}>${esc(vlabel(v))}</option>`,
      grp = (t, x) => (x.length ? `<optgroup label="${t}">${x.map(opt).join("")}</optgroup>` : ""),
      by = (a, b) => a.lang.localeCompare(b.lang) || a.name.localeCompare(b.name);
    l.sort(by);
    return (
      `<option value="">${l.length ? "Browser default" : "No voices found yet"}</option>` +
      grp(
        "Most natural",
        l.filter((v) => mine(v) && natural(v)),
      ) +
      grp(
        "Standard",
        l.filter((v) => mine(v) && !natural(v)),
      ) +
      grp(
        "Other languages",
        l.filter((v) => !mine(v)),
      )
    );
  }
  const fillVoices = () => {
    const e = $("#ax_voice");
    if (e && document.activeElement !== e) e.innerHTML = voiceOptions();
  };
  if (window.speechSynthesis && speechSynthesis.addEventListener) speechSynthesis.addEventListener("voiceschanged", fillVoices);
  function sample() {
    const was = A.speak;
    A.speak = true;
    say("Hi, this is how I sound. I keep my answers short.");
    A.speak = was;
  }
  function listen() {
    if (!SR) return;
    if (A.listening) {
      stopListen();
      return;
    }
    speechSynthesis.cancel();
    rec = new SR();
    rec.lang = navigator.language || "en-GB";
    rec.interimResults = true;
    rec.continuous = false;
    let final = "";
    rec.onstart = () => {
      A.listening = true;
      $("#ax-mic").classList.add("on");
    };
    rec.onresult = (e) => {
      let t = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        t += e.results[i][0].transcript;
        if (e.results[i].isFinal) final += e.results[i][0].transcript;
      }
      $("#ax-in").value = (final || t).trim();
    };
    rec.onerror = (e) => {
      const m = {
        "not-allowed": "Microphone is blocked. Allow it in the address bar.",
        "service-not-allowed": "Microphone is blocked. Allow it in the address bar.",
        "no-speech": "I did not hear anything.",
        network: "Speech recognition needs an internet connection.",
      }[e.error];
      if (m) toast(m);
    };
    rec.onend = () => {
      A.listening = false;
      $("#ax-mic") && $("#ax-mic").classList.remove("on");
      if (final.trim() && A.autosend) {
        A.voice = true;
        send($("#ax-in").value);
      }
    };
    try {
      rec.start();
    } catch (e) {}
  }
  function stopListen() {
    if (rec && A.listening) {
      try {
        rec.stop();
      } catch (e) {}
    }
  }
  /* ---- Settings card: provider, optional Gemini key, privacy note ---- */
  const val = (id) => A.draft[id] ?? "";
  document.addEventListener("input", (e) => {
    if (e.target.id === "ax_gkey") A.draft.gkey = e.target.value;
  });
  const note = (t, ok) => {
    const el = $("#ax_msg");
    if (el) el.innerHTML = t ? `<span class="${ok ? "up" : "down"}">${esc(t)}</span>` : "";
  };
  const settingsCard = () => {
    const s = A.st || { nvidia: {}, gemini: {}, provider: "nvidia" };
    return card(
      "Ask SETOCX (voice assistant)",
      `<p class="small mut">Press Ctrl+Space to talk. It opens screens, reads prices and alerts, and can add or remove things in your Vault after you say yes. It can't change settings, rules, decisions or the paper test, and there is no order code. Voice uses your browser's built-in speech tools (free).</p>
 <div class="field"><label for="ax_voice">Voice</label><select id="ax_voice">${voiceOptions()}</select></div>
 <div class="field"><label for="ax_rate">Speed</label><select id="ax_rate">${[
   [0.8, "Slow"],
   [1, "Normal"],
   [1.15, "A bit faster"],
   [1.3, "Fast"],
 ]
   .map(([v, t]) => `<option value="${v}" ${v === A.rate ? "selected" : ""}>${t}</option>`)
   .join("")}</select></div>
 <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px"><button class="btn sec sm" data-act="ax_listen">Listen</button><span class="small mut">All voices are free. Open SETOCX in Microsoft Edge for the most natural ones.</span></div>
 <div class="field"><label for="ax_prov">Which AI answers your questions</label><select id="ax_prov"><option value="nvidia" ${s.provider === "nvidia" ? "selected" : ""}>NVIDIA (default${s.nvidia.configured ? "" : ", key not set"})</option><option value="gemini" ${s.provider === "gemini" ? "selected" : ""}>Google Gemini (optional${s.gemini.configured ? "" : ", key not set"})</option></select></div>
 <div class="field" style="border-top:1px solid var(--border);padding-top:12px"><label><b>Google AI Studio key (writes the news summaries, AI council)</b> ${s.gemini.configured ? '<span class="tag">SAVED</span>' : '<span class="tag">NOT SET</span>'}</label>
 <input id="ax_gkey" type="password" placeholder="AIza…" autocomplete="off" spellcheck="false" value="${esc(val("gkey"))}">
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px"><button class="btn sm" data-act="ax_save">Save</button><button class="btn sec sm" data-act="ax_test">Test</button>${s.gemini.configured ? '<button class="btn sec sm" data-act="ax_del">Remove</button>' : ""}</div>
 <p class="small mut" style="margin:6px 0 0">Free key at aistudio.google.com. Stored in Windows Credential Manager like your other keys. <b>Google's free tier may use what you send to improve its products.</b></p><p class="small" id="ax_msg" style="margin:4px 0 0"></p></div>
 <p class="small mut">Privacy: commands, prices and alerts are handled on this PC. Other questions go to the AI you choose (NVIDIA or Google) with SETOCX's data, including the assets and alerts in your Vault, but not your notes. If you add a company SETOCX doesn't know, its name is looked up on Yahoo. Voice: the browser turns speech into text (Edge uses Microsoft's online speech service, Chrome uses Google's) and reads answers aloud with the voice you pick. A voice marked "online" sends the answer text to Microsoft or Google to be spoken. The others work on this PC.</p>`,
    );
  };
  const wrapS = V.settings;
  V.settings = () => wrapS() + `<div class="grid g11" style="margin-top:16px"><div class="stack">${settingsCard()}</div></div>`;
  const T = (SX.actions = SX.actions || {});
  T.ax_listen = () => sample();
  T.ax_save = async () => {
    const k = val("gkey").trim();
    if (!k) {
      note("Enter the key first.", false);
      return;
    }
    try {
      await api("/api/keys", { method: "POST", body: JSON.stringify({ provider: "gemini", key: k }) });
      delete A.draft.gkey;
      await loadStatus();
      toast("Saved");
      render();
    } catch (e) {
      note(e.message, false);
    }
  };
  T.ax_test = async () => {
    note("Testing…", true);
    try {
      const r = await api("/api/assistant/test-gemini", { method: "POST", body: JSON.stringify({ key: val("gkey").trim() || null }) });
      note(r.message, r.ok);
    } catch (e) {
      note(e.message, false);
    }
  };
  T.ax_del = async () => {
    if (!confirm("Remove the saved Google key?")) return;
    try {
      await api("/api/keys/gemini", { method: "DELETE" });
      await loadStatus();
      render();
    } catch (e) {
      note(e.message, false);
    }
  };
  document.addEventListener("change", async (e) => {
    if (e.target.id === "ax_voice" || e.target.id === "ax_rate") {
      if (e.target.id === "ax_voice") {
        A.vname = e.target.value;
        localStorage.setItem("sx.ax.voice", A.vname);
      } else {
        A.rate = +e.target.value;
        localStorage.setItem("sx.ax.rate", A.rate);
      }
      if (!A.speak) {
        A.speak = true;
        localStorage.setItem("sx.ax.speak", "1");
        $("#ax-speak").checked = true;
        toast("Saved. Answers are now read aloud.");
      } else toast("Saved");
      sample();
      return;
    }
    if (e.target.id === "ax_prov") {
      try {
        await api("/api/assistant/provider", { method: "POST", body: JSON.stringify({ provider: e.target.value }) });
        await loadStatus();
        sub();
        toast("Saved");
      } catch (x) {
        toast(x.message);
      }
    }
  });
  mount();
  loadStatus().then(sub);
})(window.SX);
