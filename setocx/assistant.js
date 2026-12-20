/* Ask SETOCX: chat panel with browser voice (Web Speech API: speech-to-text + read-aloud) and the Settings card for the optional Gemini key.
   Read-only: it only calls /api/assistant/*. Answers are plain text (escaped), never HTML. Active only in the local desktop launcher. */
(function(SX){
if(!window.SX_DESKTOP||!SX.hook)return;
const {V,render,toast}=SX.hook,{esc,card}=SX;
const A={open:false,busy:false,msgs:[],st:null,listening:false,speak:localStorage.getItem('sx.ax.speak')==='1',autosend:localStorage.getItem('sx.ax.auto')!=='0',draft:{}};
const api=async(p,o={})=>{const r=await fetch(p,{headers:{'Content-Type':'application/json'},...o});let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw new Error(j.detail||('Error '+r.status));return j};
const $=s=>document.querySelector(s);
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
const CHIPS=['What are the top ideas right now?','Should I take the top trade?','How is the paper test going?','What does Opus think of the watchlist?'];
let rec=null;
async function loadStatus(){try{A.st=await api('/api/assistant/status')}catch(e){}}
/* ---- panel ---- */
function mount(){
 const css=document.createElement('link');css.rel='stylesheet';css.href='assistant.css';document.head.appendChild(css);
 const fab=document.createElement('button');fab.className='ax-fab';fab.type='button';fab.id='ax-fab';fab.textContent='Ask SETOCX';fab.setAttribute('aria-label','Ask SETOCX');
 const p=document.createElement('section');p.className='ax-panel';p.id='ax-panel';p.setAttribute('aria-label','Ask SETOCX');
 p.innerHTML=`<div class="ax-head"><div><b>Ask SETOCX</b><small id="ax-sub">Answers only from SETOCX data. Read-only.</small></div><button class="ax-x" id="ax-close" type="button" aria-label="Close">×</button></div>
 <div class="ax-log" id="ax-log" aria-live="polite"></div>
 <div class="ax-foot"><div class="ax-row"><button class="ax-mic" id="ax-mic" type="button" title="Speak" aria-label="Speak your question">🎤</button><input id="ax-in" type="text" maxlength="800" placeholder="Ask about ideas, prices, the paper test…" autocomplete="off"><button class="btn sm" id="ax-send" type="button">Send</button></div>
 <div class="ax-opts"><label><input type="checkbox" id="ax-speak"> Read answers aloud</label><label><input type="checkbox" id="ax-auto"> Send when I stop talking</label></div>
 <p class="ax-note">Not financial advice. Paper only. I can't place orders or change anything.</p></div>`;
 document.body.append(fab,p);
 $('#ax-speak').checked=A.speak;$('#ax-auto').checked=A.autosend;
 if(!SR){$('#ax-mic').disabled=true;$('#ax-mic').title='Voice input needs Microsoft Edge or Chrome'}
 fab.addEventListener('click',()=>toggle());
 $('#ax-close').addEventListener('click',()=>toggle(false));
 $('#ax-send').addEventListener('click',()=>send());
 $('#ax-in').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();send()}});
 $('#ax-mic').addEventListener('click',listen);
 $('#ax-speak').addEventListener('change',e=>{A.speak=e.target.checked;localStorage.setItem('sx.ax.speak',A.speak?'1':'0');if(!A.speak)speechSynthesis.cancel()});
 $('#ax-auto').addEventListener('change',e=>{A.autosend=e.target.checked;localStorage.setItem('sx.ax.auto',A.autosend?'1':'0')});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&A.open)toggle(false)});
 draw();
}
function toggle(v){A.open=v===undefined?!A.open:v;$('#ax-panel').classList.toggle('open',A.open);if(A.open){loadStatus().then(sub);setTimeout(()=>$('#ax-in').focus(),50)}else{stopListen();window.speechSynthesis&&speechSynthesis.cancel()}}
function sub(){const s=A.st,el=$('#ax-sub');if(!el||!s)return;el.textContent=s.ready?('Using '+(s.provider==='gemini'?'Google Gemini':'NVIDIA')+'. Answers only from SETOCX data. Read-only.'):'No AI key yet: I can summarise data and answer trade questions. Add a key in Settings for more.'}
function draw(){const log=$('#ax-log');if(!log)return;log.textContent='';
 if(!A.msgs.length){const m=document.createElement('div');m.className='ax-m a';m.textContent='Hi. Ask me about SETOCX\'s ideas, prices, Opus verdicts or the paper test. I only use SETOCX\'s own data, and I never say buy or sell.';log.appendChild(m);
  const c=document.createElement('div');c.className='ax-chips';CHIPS.forEach(t=>{const b=document.createElement('button');b.type='button';b.className='ax-chip';b.textContent=t;b.addEventListener('click',()=>send(t));c.appendChild(b)});log.appendChild(c)}
 A.msgs.forEach(x=>{const m=document.createElement('div');m.className='ax-m '+(x.role==='user'?'u':'a')+(x.warn?' warn':'');m.textContent=x.content;
  if(x.note){const s=document.createElement('span');s.className='ax-src';s.textContent=x.note;m.appendChild(s)}log.appendChild(m)});
 if(A.busy){const m=document.createElement('div');m.className='ax-m a';m.textContent='Reading SETOCX data…';log.appendChild(m)}
 log.scrollTop=log.scrollHeight}
async function send(text){const inp=$('#ax-in');const q=(text||inp.value).trim();if(!q||A.busy)return;inp.value='';stopListen();
 const hist=A.msgs.filter(m=>!m.warn).slice(-6).map(m=>({role:m.role,content:m.content}));
 A.msgs.push({role:'user',content:q});A.busy=true;draw();
 try{const r=await api('/api/assistant/chat',{method:'POST',body:JSON.stringify({message:q,history:hist})});
  const note=(r.source==='setocx-rules'?'Built from SETOCX data by fixed rules. ':'AI answer. ')+'Data as of '+(r.asOf||'unknown')+'. Not financial advice.';
  A.msgs.push({role:'assistant',content:r.answer,note});say(r.answer)}
 catch(e){A.msgs.push({role:'assistant',content:e.message,warn:true})}
 A.busy=false;draw()}
/* ---- voice ---- */
function say(t){if(!A.speak||!window.speechSynthesis)return;speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(String(t).replace(/[*_`#]/g,'').slice(0,1500));u.lang=navigator.language||'en-GB';speechSynthesis.speak(u)}
function listen(){if(!SR)return;if(A.listening){stopListen();return}
 speechSynthesis.cancel();rec=new SR();rec.lang=navigator.language||'en-GB';rec.interimResults=true;rec.continuous=false;let final='';
 rec.onstart=()=>{A.listening=true;$('#ax-mic').classList.add('on')};
 rec.onresult=e=>{let t='';for(let i=e.resultIndex;i<e.results.length;i++){t+=e.results[i][0].transcript;if(e.results[i].isFinal)final+=e.results[i][0].transcript}$('#ax-in').value=(final||t).trim()};
 rec.onerror=e=>{const m={'not-allowed':'Microphone is blocked. Allow it in the address bar.','service-not-allowed':'Microphone is blocked. Allow it in the address bar.','no-speech':'I did not hear anything.','network':'Speech recognition needs an internet connection.'}[e.error];if(m)toast(m)};
 rec.onend=()=>{A.listening=false;$('#ax-mic')&&$('#ax-mic').classList.remove('on');if(final.trim()&&A.autosend)send($('#ax-in').value)};
 try{rec.start()}catch(e){}}
function stopListen(){if(rec&&A.listening){try{rec.stop()}catch(e){}}}
/* ---- Settings card: provider, optional Gemini key, privacy note ---- */
const val=id=>A.draft[id]??'';
document.addEventListener('input',e=>{if(e.target.id==='ax_gkey')A.draft.gkey=e.target.value});
const note=(t,ok)=>{const el=$('#ax_msg');if(el)el.innerHTML=t?`<span class="${ok?'up':'down'}">${esc(t)}</span>`:''};
const settingsCard=()=>{const s=A.st||{nvidia:{},gemini:{},provider:'nvidia'};
 return card('Ask SETOCX (voice assistant)',`<p class="small mut">Answers only from SETOCX's own data. It is read-only: it can't change settings, rules, decisions or the paper test, and there is no order code. Voice uses your browser's built-in speech tools (free).</p>
 <div class="field"><label for="ax_prov">Which AI answers your questions</label><select id="ax_prov"><option value="nvidia" ${s.provider==='nvidia'?'selected':''}>NVIDIA (default${s.nvidia.configured?'':', key not set'})</option><option value="gemini" ${s.provider==='gemini'?'selected':''}>Google Gemini (optional${s.gemini.configured?'':', key not set'})</option></select></div>
 <div class="field" style="border-top:1px solid var(--border);padding-top:12px"><label><b>Google AI Studio key (writes the news summaries, AI council)</b> ${s.gemini.configured?'<span class="tag">SAVED</span>':'<span class="tag">NOT SET</span>'}</label>
 <input id="ax_gkey" type="password" placeholder="AIza…" autocomplete="off" spellcheck="false" value="${esc(val('gkey'))}">
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px"><button class="btn sm" data-act="ax_save">Save</button><button class="btn sec sm" data-act="ax_test">Test</button>${s.gemini.configured?'<button class="btn sec sm" data-act="ax_del">Remove</button>':''}</div>
 <p class="small mut" style="margin:6px 0 0">Free key at aistudio.google.com. Stored in Windows Credential Manager like your other keys. <b>Google's free tier may use what you send to improve its products.</b></p><p class="small" id="ax_msg" style="margin:4px 0 0"></p></div>
 <p class="small mut">Privacy: your question and SETOCX's data (prices, ideas, headlines) go to the AI you choose (NVIDIA or Google). Voice: the browser turns speech into text (Edge uses Microsoft's online speech service, Chrome uses Google's) and reads answers aloud on this PC.</p>`)};
const wrapS=V.settings;V.settings=()=>wrapS()+`<div class="grid g11" style="margin-top:16px"><div class="stack">${settingsCard()}</div></div>`;
const T=SX.actions=SX.actions||{};
T.ax_save=async()=>{const k=val('gkey').trim();if(!k){note('Enter the key first.',false);return}try{await api('/api/keys',{method:'POST',body:JSON.stringify({provider:'gemini',key:k})});delete A.draft.gkey;await loadStatus();toast('Saved');render()}catch(e){note(e.message,false)}};
T.ax_test=async()=>{note('Testing…',true);try{const r=await api('/api/assistant/test-gemini',{method:'POST',body:JSON.stringify({key:val('gkey').trim()||null})});note(r.message,r.ok)}catch(e){note(e.message,false)}};
T.ax_del=async()=>{if(!confirm('Remove the saved Google key?'))return;try{await api('/api/keys/gemini',{method:'DELETE'});await loadStatus();render()}catch(e){note(e.message,false)}};
document.addEventListener('change',async e=>{if(e.target.id==='ax_prov'){try{await api('/api/assistant/provider',{method:'POST',body:JSON.stringify({provider:e.target.value})});await loadStatus();sub();toast('Saved')}catch(x){toast(x.message)}}});
mount();loadStatus().then(sub);
})(window.SX);
