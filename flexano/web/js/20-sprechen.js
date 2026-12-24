// Flexano Dashboard – Teil: Sprechen (Stimme, Vorlesen, Ja/Nein per Stimme)
// Alle Teile werden in Reihenfolge (app.js, dann js/*.js nach Namen) zu EINEM Skript zusammengesetzt –
// gemeinsame Namen (S, $, t, api …) kommen aus app.js.

// ================================================================ SPRECHEN
const NATIVE_TTS = window.FlexanoTTS || null;  // nur in der Flexano-App (Android-Sprachausgabe)
function nativeSay(text) {
  return new Promise((res) => {
    let ok = false;
    const fin = () => { VSPEAKING = false; SAY_DONE = null; window.__fpTtsDone = null; res(true); };
    try { ok = NATIVE_TTS.speak(plain(text).slice(0, 3900), get("voice.language") || LANG); } catch (e) { ok = false; }
    if (!ok) return res(false);
    VSPEAKING = true; SAY_DONE = fin; window.__fpTtsDone = fin;
    setTimeout(() => { if (SAY_DONE === fin) fin(); }, 180000);
  });
}
let VOPT = null, VSTREAM = null, VCTX = null, VPROC = null, VBUF = [], VREC = false, VSPEECH = 0, VSIL = 0, VNOISE = 0.01, VBUSY = false, WAKE = false, VMODE = "idle", VFOLLOW = 0, VSID = null, VAUDIO = null;
const ORB_HTML = '<div class="og"></div><div class="oa"></div><div class="oc"><div class="ob b1"></div><div class="ob b2"></div><div class="ob b3"></div><div class="os"></div><div class="oi"></div></div><div class="or"></div><div class="or r2"></div><div class="op"><i></i><i></i><i></i></div>';
let ORB_LVL = 0;
function orbLevel(x) {  // Lautstärke → Kugel (weich geglättet)
  ORB_LVL = x > ORB_LVL ? ORB_LVL * 0.5 + x * 0.5 : ORB_LVL * 0.85 + x * 0.15;
  const v = Math.min(1, ORB_LVL).toFixed(3);
  $("orb")?.style.setProperty("--lvl", v); $("callOrb")?.style.setProperty("--lvl", v);
}
function vState(st, txt, hint) {
  if (st === "idle" && !WAKE && VSTREAM && !CALLMODE) setTimeout(() => { if (VMODE === "idle" && !WAKE) micOff(); }, 0);  // Bereit = Mikro aus
  $("voiceEnd")?.classList.toggle("hide", st === "idle" && !WAKE);
  const oc = "orb " + st + (st === "speak" && !VPLAY ? " novol" : ""); if ($("callOrb")) $("callOrb").className = oc + " mini"; if (CALLMODE && $("callState")) $("callState").textContent = st === "speak" ? t("Flexano spricht …") : st === "think" ? t("Denkt nach …") : txt; VMODE = st; $("orb").className = oc + (WAKE ? " wake" : ""); if (st === "idle") orbLevel(0); $("voiceState").textContent = txt; if (hint !== undefined) $("voiceHint").textContent = hint; }
function vLog(who, text, model) {
  $("voiceLog").insertAdjacentHTML("beforeend", `<div class="${who}">${who === "u" || who === "x" ? esc(text) : `<div class="md">${md(text)}</div>`}${model && get("chat.show_model") !== false ? `<span class="vmdl">${ic("cpu", "ic sm")} ${esc(prettyModel(model))}</span>` : ""}</div>`);
  $("voiceLog").scrollTop = 1e9;
}
async function loadVoice() {
  VOPT = await api("GET", "/api/voice/options"); const v = VOPT.settings || {};
  $("vTts").innerHTML = VOPT.tts.map((te) => `<option value="${te.id}" ${te.id === (v.tts || "browser") ? "selected" : ""} ${te.ready ? "" : "disabled"}>${esc(te.label)}${te.ready || te.info ? "" : " – " + t("braucht {was}", { was: esc(te.need || t("Einrichtung")) })}</option>`).join("")
    + `<option disabled>── ${t("Weitere Anbieter: Key unter Sprach-Anbieter eintragen")} ──</option>`;
  $("vStt").innerHTML = VOPT.stt.map((te) => `<option value="${te.id}" ${te.id === (v.stt || "cloud") ? "selected" : ""} ${te.ready ? "" : "disabled"}>${te.label}${te.ready ? "" : " – " + t("nicht installiert")}</option>`).join("");
  fillVoices(); $("vRate").value = v.rate || "+0%"; $("vWake").value = (v.wake_words || []).join(", "); $("vSens").value = v.sensitivity ?? 0.5; $("vSensV").textContent = v.sensitivity ?? 0.5;
  $("vFollow").value = v.followup_seconds ?? 8; $("vMicOff").value = v.mic_off_minutes ?? 10; $("vSpeakChat").checked = v.speak_answers !== false; $("vBarge").checked = v.barge_in !== false; drawBargeMode(); drawSpeaker(); drawSpeech();
  $("wakeWords").textContent = t("Weckwörter:") + " " + VOPT.wake_names.slice(0, 4).join(", ");
  drawVoiceAccess();
  const inst = VOPT.installed, st = VOPT.install_state || {};
  $("vInstall").innerHTML = `<div class="muted" style="margin:10px 0 6px;font-weight:700">${t("Lokal & offline (optional)")}</div>
    <div class="row" style="gap:6px">${!inst.faster_whisper ? `<button class="btn sm" onclick="voiceInstall('faster_whisper',this)">${ic("download", "ic sm")} ${t("Lokale Spracherkennung")}</button>` : `<span class="badge ok">${t("Lokale Erkennung bereit")}</span>`}
    ${!inst.edge ? `<button class="btn sm" onclick="fxConfirm(${esc(JSON.stringify(t("Edge-Stimmen sind kein offizieller Dienst: Flexano nutzt dafür die Vorlesefunktion des Edge-Browsers. Microsoft erlaubt das anderen Programmen nicht ausdrücklich und kann es jederzeit abschalten. Nur für private Nutzung, auf eigenes Risiko. Trotzdem installieren?")))}).then((ok) => { if (ok) { voiceInstall('edge',this) } })">${ic("download", "ic sm")} ${t("Edge-Stimmen (inoffiziell)")}</button>` : `<span class="badge ok">${t("Edge-Stimmen bereit")}</span>`}
    ${!(inst.piper && inst.piper_voices.length) ? `<button class="btn sm" onclick="voiceInstall('piper',this)">${ic("download", "ic sm")} ${t("Piper (lokale Stimme, ~60 MB)")}</button>` : `<span class="badge ok">${t("Piper bereit")}</span>`}</div>
    ${Object.entries(st).filter(([, s]) => s === "läuft").map(([k]) => `<div class="small muted" style="margin-top:6px"><span class="spin"></span> ${t("{name} wird installiert …", { name: k })}</div>`).join("")}`;
}
function vKey(eng) { return ((VOPT?.tts || []).find((x) => x.id === eng) || {}).key || "voice_" + eng.replace(/[^a-zA-Z0-9_]/g, "_"); }
async function fillVoices() {
  const eng = $("vTts").value, te = (VOPT?.tts || []).find((x) => x.id === eng) || {}, cur = (VOPT?.settings || {})[vKey(eng)];
  let list = te.voices || [];
  if (eng === "browser") list = speechSynthesis.getVoices().filter((x) => x.lang?.startsWith(get("voice.language") || LANG)).map((x) => x.name);
  if (eng === "elevenlabs" && te.ready) list = await api("GET", "/api/voice/voices?engine=elevenlabs").catch(() => list);
  const items = list.map((n) => typeof n === "string" ? { id: n, label: n } : n);
  if (cur && !items.some((x) => x.id === cur)) items.unshift({ id: cur, label: cur + " (" + t("eigene") + ")" });
  $("vVoice").innerHTML = items.map((x) => `<option value="${esc(x.id)}" ${x.id === cur ? "selected" : ""}>${esc(x.label)}</option>`).join("")
    + (te.free_text || eng === "openai" ? `<option value="__eigen">${t("Andere Stimme eingeben …")}</option>` : "") || `<option value="">${t("Standard")}</option>`;
}
async function voicePick(v) {
  const eng = $("vTts").value;
  if (v === "__eigen") { v = (await fxPrompt(t("Name oder ID der Stimme (steht beim Anbieter):")) || "").trim(); if (!v) return fillVoices(); }
  await voiceSet(vKey(eng), v); fillVoices();
}
function drawBargeMode() {
  const v = VOPT?.settings || {}, m = v.barge_check === "pruefen" ? "pruefen" : "sofort";
  $("vBargeMode").style.display = v.barge_in === false ? "none" : "";
  $("vBargeMode").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === m));
  $("vBargeHelp").textContent = m === "pruefen"
    ? t("Gut, wenn noch jemand im Raum ist: Flexano spricht leiser weiter und prüft in ca. 1 Sekunde, ob du ihn meinst. Redest du mit jemand anderem, macht es einfach weiter. Mit Weckwort oder „Stopp“ reagiert es immer sofort.")
    : t("Flexano verstummt, sobald du redest – am schnellsten, wenn du allein bist.");
}
async function voiceSet(k, v) { await setSetting("voice." + k, v); if (VOPT) VOPT.settings[k] = v; if (k === "tts") { await fillVoices(); voiceSet(vKey(v), $("vVoice").value); } }
async function voiceInstall(what, b) { b.disabled = true; b.innerHTML = `<span class="spin"></span> ${t("installiere …")}`; await api("POST", "/api/voice/install", { what }); toast(t("Wird im Hintergrund installiert (1–5 Min.)")); const iv = setInterval(async () => { await loadVoice(); if (!(VOPT.install_state || {})[what] || VOPT.install_state[what] !== "läuft") clearInterval(iv); }, 5000); }
async function voiceTest() {  // genau die gewählte Stimme ausprobieren (ohne automatischen Ersatz)
  const eng = $("vTts").value, txt = t("Hallo! Ich bin {name}. So klinge ich.", { name: get("general.name") || "Flexano" });
  if (eng === "browser") return say(txt);
  try {
    const r = await fetch("/api/voice/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: txt, engine: eng, voice: $("vVoice").value }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    const a = new Audio(URL.createObjectURL(await r.blob())); a.play();
  } catch (e) { toast(t("Diese Stimme geht gerade nicht:") + " " + e.message, 8000); }
}
let VSAYN = 0;
async function say(text, here = false) {  // here: Stimme auf diesem PC (Live-Steuerung). Sie läuft durch den Browser, deshalb kann er sie aus dem Mikrofon herausrechnen.
  const n = ++VSAYN, v = VOPT?.settings || get("voice") || {}, eng = v.tts || "browser"; VSAYING = text || "";
  try { VAUDIO?.pause(); } catch (e) {}
  if ((eng === "browser" && !here) || !text) {
    if (NATIVE_TTS && text && await nativeSay(text)) return;
    VSPEAKING = true;
    return new Promise((res) => { const fin = () => { VSPEAKING = false; SAY_DONE = null; res(); }; SAY_DONE = fin; speechSynthesis.cancel(); const u = new SpeechSynthesisUtterance(plain(text).slice(0, 3000)); u.lang = get("voice.language") || LANG; const vv = speechSynthesis.getVoices().find((x) => x.name === v.voice_browser) || speechSynthesis.getVoices().find((x) => x.lang?.startsWith(get("voice.language") || LANG)); if (vv) u.voice = vv; u.onend = fin; u.onerror = fin; speechSynthesis.speak(u); });
  }
  try {
    const r = await fetch(here ? "/api/live/vorlesen" : "/api/voice/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: plain(text) }) });
    if (!r.ok) throw new Error((await r.json()).detail);
    const url = URL.createObjectURL(await r.blob()); if (n !== VSAYN) return;  // inzwischen gibt es etwas Neueres zu sagen, oder du hast unterbrochen
    const VX = here ? LVMICS?.ear?.ac : VCTX; VAUDIO = new Audio(url);
    VPLAY = null; VPHIST = []; VCOUP_NOW = 0;
    if (VX && VX.state !== "closed") {  // Wiedergabe durch das Mikro-Audiosystem leiten → Flexano kann mithören
      try { const node = VX.createMediaElementSource(VAUDIO); VPLAY = VX.createAnalyser(); VPLAY.fftSize = 1024; node.connect(VPLAY); VPLAY.connect(VX.destination); } catch (e) { VPLAY = null; }
    }
    VSPEAKING = true; VECHO = 0; VSAY_T0 = performance.now();
    await new Promise((res) => { const fin = () => { if (VCOUP_NOW) VCOUP = VCOUP * 0.7 + VCOUP_NOW * 0.3; VSPEAKING = false; SAY_DONE = null; res(); }; SAY_DONE = fin; VAUDIO.onended = fin; VAUDIO.onerror = fin; VAUDIO.play().catch(fin); });
  } catch (e) { toast(t("Stimme: {fehler} – nehme Browser-Stimme", { fehler: e.message })); const o = v.tts; v.tts = "browser"; await say(text); v.tts = o; }
}
function wavFrom(chunks, rate) {
  const len = chunks.reduce((a, c) => a + c.length, 0), step = rate / 16000, n = Math.floor(len / step), pcm = new Int16Array(n);
  let flat = new Float32Array(len), o = 0; chunks.forEach((c) => { flat.set(c, o); o += c.length; });
  for (let i = 0; i < n; i++) pcm[i] = Math.max(-1, Math.min(1, flat[Math.floor(i * step)])) * 32767;
  const buf = new ArrayBuffer(44 + n * 2), dv = new DataView(buf), w = (p, s) => [...s].forEach((c, i) => dv.setUint8(p + i, c.charCodeAt(0)));
  w(0, "RIFF"); dv.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
  dv.setUint32(24, 16000, true); dv.setUint32(28, 32000, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true); w(36, "data"); dv.setUint32(40, n * 2, true);
  new Int16Array(buf, 44).set(pcm); return new Blob([buf], { type: "audio/wav" });
}
// ---- Mikrofon an? Immer deutlich zeigen: rote Leiste auf jeder Seite, Fenstertitel und (am PC) ein Schild auf dem Bildschirm.
// Getaktet vom Ton selbst: Zeitgeber bremst der Browser, sobald das Fenster minimiert ist.
const MICID = Math.random().toString(36).slice(2);
let MICSEEN = 0, MICTICK = 0, MICBEAT = 0, MICSHOWN = "", MICTITLE = "";
function micWhere() { return LVMICS ? t("Live-Steuerung") : CMIC ? t("Chat") : !VSTREAM ? "" : CALLMODE ? t("Anruf") : VTALK || !WAKE ? t("Sprechen") : t("wartet auf „{name}“", { name: (VOPT?.wake_names || ["Flexano"])[0] }); }
function micLimit() { const n = get("voice.mic_off_minutes"); return n === 0 ? 0 : Math.min(120, Math.max(1, +n || 10)); }  // 0 = nie von selbst aus
function micHeard() { MICSEEN = Date.now(); }  // etwas Gesprochenes erkannt (Geräusche zählen nicht)
function micUi() {
  const w = micWhere(), wake = VSTREAM && WAKE && !VTALK && !CALLMODE && !LVMICS && !CMIC;
  if (w && !MICSHOWN) { MICSEEN = Date.now(); MICTITLE = document.title; }
  if (!!w !== !!MICSHOWN) { MICBEAT = Date.now(); api("POST", "/api/mic", { id: MICID, on: !!w }).catch(() => {}); }
  if (!w && MICSHOWN) document.title = MICTITLE;
  MICSHOWN = w; $("micBar").classList.toggle("on", !!w); if (!w) return;
  document.title = "🔴 " + t("Mikrofon ist an") + " – Flexano";
  const left = Math.max(1, Math.ceil((MICSEEN + micLimit() * 60000 - Date.now()) / 60000));
  $("micBarT").textContent = w + (wake || !micLimit() ? "" : " · " + t("ohne Sprache aus in {n} Min.", { n: left }));
}
function micTick() {
  const now = Date.now(); if (now - MICTICK < 1000) return; MICTICK = now;
  micUi(); if (!MICSHOWN) return;
  if (now - MICBEAT > 4000) { MICBEAT = now; api("POST", "/api/mic", { id: MICID, on: true }).catch(() => {}); }
  if (WAKE && VSTREAM && !VTALK && !CALLMODE && !LVMICS && !CMIC) return;  // Weckwort: soll dauerhaft zuhören
  if (micLimit() && now - MICSEEN > micLimit() * 60000) { const n = micLimit(), wake = WAKE; micAllOff(wake); toast(t("Mikrofon aus: {n} Minuten nichts gehört.", { n }), 8000); }
}
/** Alle Mikrofone aus. keepWake: das Weckwort-Zuhören bleibt an. */
function micAllOff(keepWake) {
  lvMicOff(); chatMicOff();
  if (CALLMODE) hangUp(); else if (keepWake && WAKE) { VTALK = false; voiceBadge(); if (!RUN_ACTIVE && !VSPEAKING) vState("listen", t("Höre zu …"), wakeHint()); } else if (VSTREAM || VTALK) voiceEnd();
  micUi();
}
addEventListener("pagehide", () => { if (MICSHOWN) navigator.sendBeacon("/api/mic", new Blob([JSON.stringify({ id: MICID, on: false })], { type: "application/json" })); });
/** Hört durchgehend zu und gibt jeden gesprochenen Abschnitt als WAV weiter, sobald kurz Ruhe ist (Live-Steuerung und Chat).
 *  Läuft im Takt des Tons, nicht über einen Timer: Der würde bei minimiertem Fenster vom Browser gebremst und Sätze verpassen. */
function listenOn(stream, { pause = 0.55, max = 15, shortest = () => 0.2, onChunk, onLevel, isVoice, onBarge }) {
  // isVoice: Mithören, auch während Flexano vorliest. Wird es laut, prüft der PC, ob das eine Stimme ist – nur dann verstummt Flexano (onBarge).
  const ac = new AudioContext(), src = ac.createMediaStreamSource(stream), proc = ac.createScriptProcessor(2048, 1, 1);
  const L = { talking: false, noise: 0.008, ac };
  let pre = [], buf = [], loudS = 0, still = 0, len = 0, min = 1, refs = [], leak = 0, echo = 0, hot = 0, checking = false, next = 0, over = "";
  const cut = (use) => { const chunks = buf, o = over; buf = []; pre = []; over = ""; L.talking = false; if (use && loudS >= shortest()) onChunk(wavFrom(chunks, ac.sampleRate), o); };
  const begin = (rms, s) => { L.talking = true; buf = [...pre]; loudS = s; still = len = 0; min = rms; };
  proc.onaudioprocess = (e) => {
    micTick();
    const d = new Float32Array(e.inputBuffer.getChannelData(0)), dt = d.length / ac.sampleRate; let s = 0; for (const x of d) s += x * x;
    const rms = Math.sqrt(s / d.length), over1 = VSPEAKING && !!isVoice; let thr = Math.max(0.012, L.noise * 3);
    if (over1) {  // Wie viel von Flexanos eigener Stimme kommt trotz Echo-Unterdrückung im Mikrofon an? Nur was deutlich lauter ist, zählt.
      const el = performance.now() - VSAY_T0; refs.push(playRms()); if (refs.length > 10) refs.shift(); const p = Math.max(...refs);
      if (VPLAY) { if (p > 0.01 && (el < 500 || rms < leak * p * 2.5)) leak = leak ? leak * 0.94 + (rms / p) * 0.06 : rms / p; thr = Math.max(thr, leak * p * 2.5); }
      else { if (el < 700) echo = Math.max(echo * 0.98, rms); thr = Math.max(0.035, echo * 1.8, L.noise * 5); }  // Browser-Stimme: nur schätzen
    }
    const loud = (!VSPEAKING || over1) && rms > thr;
    if (!loud) L.noise = L.noise * 0.97 + Math.min(rms, 0.05) * 0.03;
    onLevel?.(rms, loud);
    if (over1) {
      hot = loud ? hot + dt : Math.max(0, hot - dt / 2);
      if (!L.talking) { pre.push(d); while (pre.length * dt > 1.3) pre.shift(); }
      if (hot >= 0.18 && !checking && performance.now() > next) {
        checking = true; const said = VSAYING;
        isVoice(wavFrom((L.talking ? buf : pre).slice(-Math.ceil(1.2 / dt)), ac.sampleRate)).then((v) => {
          if (!v) { next = performance.now() + 150; hot = 0.1; return; }
          hot = 0; over = said; if (VSPEAKING) onBarge?.(); if (!L.talking) begin(rms, 0.3);
        }).catch(() => { next = performance.now() + 1000; }).finally(() => { checking = false; });
      }
      if (!L.talking) return;
    } else hot = 0;
    if (!L.talking) {
      pre.push(d); while (pre.length > 8 && !checking) pre.shift();  // der Anfang des ersten Wortes soll nicht fehlen
      if (loud) begin(rms, dt);
      return;
    }
    buf.push(d); len += dt; min = Math.min(min, rms);
    if (loud) { loudS += dt; still = 0; } else still += dt;
    if (still > pause) cut(true);
    else if (len > max) { L.noise = Math.max(L.noise, min); cut(true); }  // nie leise geworden: Dauergeräusch, ab jetzt überhören
  };
  src.connect(proc); proc.connect(ac.destination);
  L.stop = (use) => { proc.onaudioprocess = null; if (L.talking) cut(use); stream.getTracks().forEach((x) => x.stop()); ac.close().catch(() => {}); };
  return L;
}
let VSAYING = "", VLASTQ = "", VNOTYOU = false;
let VPLAY = null, VPHIST = [], VCOUP = 0.15, VCOUP_NOW = 0, VSAY_T0 = 0;
function playRms() { if (!VPLAY) return 0; const b = new Float32Array(VPLAY.fftSize); VPLAY.getFloatTimeDomainData(b); let r = 0; for (const x of b) r += x * x; return Math.sqrt(r / b.length); }
let VPEAK = 0, VFORCE = false, VMIN = 1, VFAILS = 0;
let VTALK = false;  // Dauer-Gespräch: einmal antippen, dann hört Flexano zu, bis du nochmal antippst
let VSPEAKING = false, RUN_ACTIVE = false, RUN_ABORT = null, VCANCEL = false, VECHO = 0, VBARGED = false, VPENDING = [], SAY_DONE = null;
const STOPWORDS = /^\s*(stopp|stop|halt|abbrechen|aufhören|hör auf|sei still|ruhe|lass es|vergiss es)\b/i;
async function micOn() {
  if (VSTREAM) return;
  VSTREAM = await getMic({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  VCTX = new AudioContext(); const src = VCTX.createMediaStreamSource(VSTREAM);
  VPROC = VCTX.createScriptProcessor(2048, 1, 1); src.connect(VPROC); VPROC.connect(VCTX.destination);
  let pre = [];
  micUi();
  VPROC.onaudioprocess = (e) => {
    micTick();
    if (VBUSY && VMODE !== "answer") return;  // gerade beim Verstehen
    const barge = (VOPT?.settings || {}).barge_in !== false, check = (VOPT?.settings || {}).barge_check === "pruefen" || !!(VOPT?.settings || {}).speaker_lock;
    const busy = VSPEAKING || RUN_ACTIVE;  // Flexano spricht oder arbeitet
    if (busy && !barge && VMODE !== "answer") return;
    const d = new Float32Array(e.inputBuffer.getChannelData(0)); let rms = 0; for (const x of d) rms += x * x; rms = Math.sqrt(rms / d.length);
    orbLevel(VSPEAKING && VPLAY && !VREC ? playRms() * 6 : VREC || VMODE === "hear" || VMODE === "direct" ? Math.max(0, rms - VNOISE * 2) * 9 : 0);
    // Echo der eigenen Stimme: Flexano hört mit, was es gerade abspielt, und rechnet aus, wie viel davon im Mikrofon landet.
    // Alles, was deutlich lauter ist als dieses erwartete Echo, bist du.
    let thr;
    if (VSPEAKING && VPLAY) {
      const p = playRms(); VPHIST.push(p); if (VPHIST.length > 8) VPHIST.shift();
      const pmax = Math.max(...VPHIST), early = performance.now() - VSAY_T0 < 700;
      if (early && !VREC && p > 0.01) VCOUP_NOW = Math.max(VCOUP_NOW, Math.min(3, rms / pmax));  // am Anfang: wie stark koppelt der Lautsprecher ins Mikro?
      const coup = Math.max(VCOUP, VCOUP_NOW);
      thr = Math.max(0.025, coup * pmax * 2.2 + VNOISE * 4);
    } else if (VSPEAKING) {  // Browser-Stimme: kein Mithören möglich → Echo nur am Anfang messen, dann einfrieren
      if (!VREC && performance.now() - VSAY_T0 < 700) VECHO = Math.max(VECHO, rms);
      thr = Math.max(0.035, VECHO * 1.8, VNOISE * 5);
    } else { VECHO *= 0.9; thr = Math.max(0.012, VNOISE * 3); }
    if (!VREC) {
      if (!busy) VNOISE = VNOISE * 0.98 + rms * 0.02;
      pre.push(d); if (pre.length > 8) pre.shift();
      if (rms > thr) { VREC = true; VBUF = [...pre]; VSPEECH = 0; VSIL = 0; VPEAK = rms; VMIN = 1; VFORCE = false; VBARGED = false; if (!busy && (VMODE === "listen" || VMODE === "follow")) vState("hear", t("Ich höre …")); }
      return;
    }
    VBUF.push(d); const dt = d.length / VCTX.sampleRate;
    VPEAK = Math.max(VPEAK * 0.999, rms); VMIN = Math.min(VMIN, rms);
    // „Still“ = deutlich leiser als deine eigene Stimme eben (nicht nur unter einer festen Schwelle)
    const loud = rms > Math.max(thr, VPEAK * 0.2);
    if (loud) { VSPEECH += dt; VSIL = 0; } else { VSIL += dt; if (!busy) VNOISE = VNOISE * 0.97 + rms * 0.03; }
    // Du redest dazwischen → Flexano verstummt sofort
    if (VSPEAKING && !VBARGED && VSPEECH > 0.35) { VBARGED = true;
      if (check) { duck(true); $("voiceHint").textContent = t("Meinst du mich? Ich spreche leiser weiter …"); }
      else { stopSpeaking(); vState("hear", t("Ich höre …"), t("Du hast unterbrochen – sprich ruhig weiter")); } }
    if (RUN_ACTIVE && !VSPEAKING && VSPEECH > 0.35 && VMODE === "think") vState("hear", t("Ich höre …"), check ? t("Ich prüfe gleich, ob du mich meinst") : t("Ich baue es gleich ein"));
    const total = VBUF.length * dt;
    if (VFORCE || VSIL > 0.8 || total > 30) { VREC = false; VFORCE = false; const chunks = VBUF; VBUF = [];
      if (total > 30 && !busy) VNOISE = Math.max(VNOISE, VMIN);  // nie leise geworden: Dauergeräusch, ab jetzt überhören
      if (VMODE === "answer" && ANSWER_CB) { const cb = ANSWER_CB; ANSWER_CB = null; if (VSPEECH > 0.25) cb(chunks, VCTX.sampleRate); else ANSWER_CB = cb; return; }
      if (VSPEECH > 0.35) { if (check && (VSPEAKING || RUN_ACTIVE || VBARGED)) maybeMeant(chunks, VCTX.sampleRate); else if (RUN_ACTIVE) interject(chunks, VCTX.sampleRate); else utterance(chunks, VCTX.sampleRate, VBARGED || busy); }
      else if (VBARGED) duck(false);
      else if (WAKE && !busy) vState("listen", t("Höre zu …"), wakeHint()); }
  };
}
window.lookState = () => ({ ...LOOK });
window.voiceState = () => ({ running: RUN_ACTIVE, speaking: VSPEAKING, session: VSID, mode: VMODE, coup: VCOUP, coupNow: VCOUP_NOW, play: !!VPLAY });
function stopSpeaking() {
  VSAYN++;
  try { VAUDIO?.pause(); } catch (e) {} try { speechSynthesis.cancel(); NATIVE_TTS?.stop(); } catch (e) {}
  VSPEAKING = false; if (SAY_DONE) { const f = SAY_DONE; SAY_DONE = null; f(); }
}
function duck(on) { try { if (VAUDIO) VAUDIO.volume = on ? 0.2 : 1; } catch (e) {} }
async function hearText(chunks, rate) {
  VBUSY = true; let text = "";
  VNOTYOU = false;
  try { const fd = new FormData(); fd.append("file", wavFrom(chunks, rate), "einwurf.wav"); const r = await api("POST", "/api/voice/hear?mode=direct", fd); VNOTYOU = !!r.not_you; text = (r.text || "").trim(); if (text) micHeard(); } catch (e) {}
  VBUSY = false; return text;
}
function backToWork() { if (RUN_ACTIVE) vState("think", t("Denke nach …"), ""); else if (VSPEAKING) vState("speak", t("Spreche …"), t("Du kannst mich jederzeit unterbrechen")); }
// „Erst prüfen“: Meinst du mich – oder redest du mit jemand anderem? Solange spricht/arbeitet Flexano weiter.
async function maybeMeant(chunks, rate) {
  const text = await hearText(chunks, rate);
  if (VNOTYOU) { duck(false); backToWork(); $("voiceHint").textContent = t("Andere Stimme – ignoriert"); return; }
  if (!text) { duck(false); return backToWork(); }
  const card = document.querySelector('.approval[id^="vap-"]');
  let r = { to_me: true, command: text };
  if ((VOPT?.settings || {}).barge_check === "pruefen" && !(card && (YESONLY.test(text) || NO.test(text)))) {
    try { r = await api("POST", "/api/voice/addressed", { text, said: VSPEAKING ? VSAYING : "", question: VLASTQ, working: RUN_ACTIVE }); } catch (e) {}
  }
  duck(false);
  if (r.to_me === false) {
    if (r.how !== "echo") vLog("x", t("Nicht für mich: „{text}“", { text }) + (r.reason ? " – " + r.reason : ""));
    return backToWork();
  }
  const cmd = (r.command || text).trim();
  if (RUN_ACTIVE) return interjectText(cmd);
  stopSpeaking(); vLog("u", cmd);
  if (STOPWORDS.test(cmd)) return afterTurn();
  try { await ask(cmd); } catch (e) { if (e.name !== "AbortError") toast(t("Sprache:") + " " + e.message); }
  afterTurn();
}
async function interject(chunks, rate) {
  // Während Flexano arbeitet: Ergänzung sofort einbauen – oder bei „Stopp“ abbrechen
  const text = await hearText(chunks, rate);
  if (!text) { if (RUN_ACTIVE) vState("think", t("Denke nach …"), ""); return; }
  return interjectText(text);
}
async function interjectText(text) {
  // Wartet gerade eine Erlaubnis? „Nein“ gilt gesprochen, „Ja“ nie: Sonst könnte ein Video im Hintergrund etwas erlauben.
  const card = document.querySelector('.approval[id^="vap-"]');
  if (card && NO.test(text)) { vLog("u", text); return vAnswer(card.id.slice(4), false, false, text); }
  if (card && YESONLY.test(text)) { vLog("u", text); toast(t("Zum Erlauben bitte den Knopf drücken.")); return say(t("Zum Erlauben bitte den Knopf drücken.")); }
  vLog("u", text);
  if (STOPWORDS.test(text)) return voiceStopRun();
  const r = await api("POST", "/api/chat/steer", { session_id: VSID, message: text }).catch(() => ({ ok: false }));
  if (r.ok) vLog("a", "📝 " + t("Nehme ich mit auf."));
  else VPENDING.push(text);  // war gerade fertig → gleich danach als neue Frage
  if (RUN_ACTIVE) vState("think", t("Denke nach …"), "");
}
async function voiceStopRun() {
  VCANCEL = true; stopSpeaking();
  try { await api("POST", "/api/cancel", { session_id: VSID }); } catch (e) {}
  try { RUN_ABORT?.abort(); } catch (e) {}
  VPENDING = []; vLog("a", t("Okay, abgebrochen.")); await say(t("Okay, abgebrochen."));
}
function micOff() { try { VPROC?.disconnect(); VCTX?.close(); VSTREAM?.getTracks().forEach((t) => t.stop()); } catch (e) {} VSTREAM = null; VCTX = null; VPROC = null; VREC = false; micUi(); }
function wakeHint() { return t("Sag „{name}, …“", { name: (VOPT?.wake_names || ["Flexano"])[0] }); }
async function utterance(chunks, rate, forceDirect = false) {
  const direct = forceDirect || VTALK || VMODE === "direct" || VMODE === "follow" || (VMODE === "hear" && Date.now() < VFOLLOW);
  VBUSY = true; vState("think", t("Verstehe …"), "");
  let r = null;
  try { const fd = new FormData(); fd.append("file", wavFrom(chunks, rate), "sprache.wav"); r = await api("POST", "/api/voice/hear?mode=" + (direct ? "direct" : "wake"), fd); VFAILS = 0; if (r.text?.trim() && !r.not_you) micHeard(); }
  catch (e) { VFAILS++; toast(t("Sprache:") + " " + e.message); }
  VBUSY = false;
  if (VTALK && VFAILS >= 3) { VFAILS = 0; toast(t("Spracherkennung geht gerade nicht – Mikrofon ist aus.")); return voiceEnd(); }
  if ((CALLMODE || VTALK) && (r?.not_you || !r || !r.text?.trim())) return afterTurn();
  if (r?.not_you) { if (WAKE) vState("listen", t("Höre zu …"), t("Andere Stimme – ignoriert")); else vState("idle", t("Bereit"), t("Andere Stimme – ignoriert")); return; }
  if (!r || !r.wake || !r.text.trim()) return WAKE ? vState("listen", t("Höre zu …"), wakeHint()) : vState("idle", t("Bereit"), t("Antippen und sprechen"));
  if (STOPWORDS.test(r.command || r.text)) { stopSpeaking(); vLog("u", r.text); return afterTurn(); }
  if (CALLMODE && HANGUP.test(r.command || r.text)) { vLog("u", r.text); await say(t("Alles klar, tschüss!")); return hangUp(); }
  if (VTALK && TALKEND.test(r.command || r.text)) { vLog("u", r.text); await say(t("Alles klar, tschüss!")); return voiceEnd(); }
  if (!r.command.trim()) { await say(t("Ja?")); VFOLLOW = Date.now() + 8000; return vState("follow", t("Ich höre …"), t("Sag deinen Wunsch")); }
  vLog("u", r.command);
  try { await ask(r.command); } catch (e) { if (e.name !== "AbortError") toast(t("Sprache:") + " " + e.message); }
  afterTurn();
}
function afterTurn() {
  if (RUN_ACTIVE || VSPEAKING) return;  // ein neuer Durchgang läuft schon (z. B. nach Unterbrechung)
  if (CALLMODE) { VFOLLOW = Date.now() + 36e5; return vState("follow", t("Ich höre zu …"), t("Sprich einfach – „Auflegen“ beendet den Anruf")); }
  if (VTALK) { VFOLLOW = Date.now() + 36e5; return vState("follow", t("Ich höre zu …"), t("Rede einfach weiter – nochmal antippen beendet das Gespräch")); }
  const fu = (+(VOPT?.settings?.followup_seconds ?? 8)) * 1000;
  if (fu && (WAKE || VMODE !== "idle")) { VFOLLOW = Date.now() + fu; vState("follow", t("Noch etwas?"), t("Einfach weiterreden – ohne Weckwort")); setTimeout(() => { if (VMODE === "follow" && Date.now() >= VFOLLOW && !RUN_ACTIVE && !VSPEAKING) { if (WAKE) vState("listen", t("Höre zu …"), wakeHint()); else { micOff(); vState("idle", t("Bereit"), t("Antippen und sprechen")); } } }, fu + 200); }
  else if (WAKE) vState("listen", t("Höre zu …"), wakeHint()); else { micOff(); vState("idle", t("Bereit"), t("Antippen und sprechen")); }
}
async function ask(text) {
  vState("think", t("Denke nach …"), "");
  let final = "", pending = [], model = ""; VLASTQ = text;
  const callctx = CALLCTX; CALLCTX = "";  // Hinweis „du hast angerufen“ geht in die Anweisung, nicht in die Nachricht
  RUN_ACTIVE = true; VCANCEL = false; RUN_ABORT = new AbortController();
  try {
    const r = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, signal: RUN_ABORT.signal,
      body: JSON.stringify({ message: text, session_id: VSID, voice: true, context: callctx || undefined, strength: curStrength() === "ultra" ? "stark" : curStrength() }) });
    const rd = r.body.getReader(), dec = new TextDecoder(); let buf = "";
    while (true) { const { value, done } = await rd.read(); if (done) break; buf += dec.decode(value, { stream: true }); let i;
      while ((i = buf.indexOf("\n\n")) >= 0) { const line = buf.slice(0, i).split("\n").find((l) => l.startsWith("data: ")); buf = buf.slice(i + 2); if (!line) continue; const ev = JSON.parse(line.slice(6));
        if (ev.type === "session") VSID = ev.session; if (ev.type === "final" && !ev.depth) { final = ev.text; pending = ev.pending || []; model = ev.model || ""; }
        if (ev.type === "model" && !ev.depth && VMODE === "think" && get("chat.show_model") !== false) $("voiceHint").textContent = t("denkt mit") + " " + prettyModel(ev.model);
        if (ev.type === "status" && VMODE === "think") $("voiceHint").textContent = ev.text.slice(0, 80);
        if (ev.type === "steer" && ev.consumed) vLog("a", "✓ " + t("Eingebaut:") + " " + (ev.texts || []).join(" / ").slice(0, 100));
        if (ev.type === "extras") applyExtras(ev.status); if (ev.type === "approval") voiceApproval(ev); if (ev.type === "question") voiceQuestion(ev); } }
  } catch (e) { if (e.name !== "AbortError") throw e; } finally { RUN_ACTIVE = false; RUN_ABORT = null; }
  if (VCANCEL) return;
  const later = [...pending, ...VPENDING]; VPENDING = [];
  vLog("a", final, model);
  if (VOPT?.settings?.speak_answers !== false && !later.length) { vState("speak", t("Spreche …"), t("Du kannst mich jederzeit unterbrechen")); await say(final); }
  if (later.length && !VCANCEL) { vLog("u", later.join(" ")); return ask(later.join(" ")); }  // was du dazwischen gesagt hast, gleich weiter
}
function drawVoiceAccess() {
  const lv = get("access.level") || "nachfragen";
  $("vAccess").innerHTML = `<div class="seg" style="flex-wrap:wrap">${["nachfragen", "ohne_loeschen", "klug", "voll", "nur_lesen"].map((k) => `<button class="${k === lv ? "on" : ""}" onclick="setSetting('access.level','${k}').then(drawVoiceAccess)">${ic(LEVEL_ACC[k][1], "ic sm")} ${LEVEL_ACC[k][0]}</button>`).join("")}</div>
    <p class="small muted" style="margin:8px 0 0">${LEVEL_ACC[lv][2]}${lv === "nachfragen" || lv === "klug" ? " " + t("Beim Sprechen fragt Flexano per Stimme. Erlauben geht nur mit dem Knopf, „Nein“ auch gesprochen.") : ""}</p>
    ${get("access.scope") === "ganzer_pc" && lv === "voll" ? `<p class="small" style="margin:6px 0 0">${ic("zap", "ic sm")} <b>${t("Volle Kontrolle ist an.")}</b></p>` : `<button class="btn sm" style="margin-top:8px" onclick="accPreset(true)">${ic("zap", "ic sm")} ${t("Volle Kontrolle einschalten")}</button>`}`;
}
// ---- Ja/Nein und Rückfragen per Stimme
let ANSWER_CB = null;
function hearOnce(ms = 12000) {
  return new Promise(async (res) => {
    try { await micOn(); } catch (e) { return res(""); }
    const prev = VMODE; let done = false;
    const finish = (tx) => { if (done) return; done = true; ANSWER_CB = null; vState(prev === "answer" ? "think" : prev, t("Denke nach …"), ""); res(tx); };
    vState("answer", t("Ich höre …"), "");
    ANSWER_CB = async (chunks, rate) => {
      try { const fd = new FormData(); fd.append("file", wavFrom(chunks, rate), "antwort.wav"); const r = await api("POST", "/api/voice/hear?mode=direct", fd); if (r.text?.trim()) micHeard(); finish(r.text || ""); } catch (e) { finish(""); }
    };
    setTimeout(() => finish(""), ms);
  });
}
const YESONLY = /^\W*((ja|jawohl|ok(ay)?|mach( das)?|erlaub(en|t)?|klar|gerne|sicher|los|passt|yes|immer|bitte)\W*)+$/i, NO = /\b(nein|nö|nicht|stopp|abbrechen|lass( es)?|no)\b/i;
async function voiceApproval(ev) {
  const short = String(ev.reason || ev.tool).split("\n")[0].slice(0, 140);
  const box = CALLMODE ? document.querySelector("#callBox .callcard") : $("voiceLog");  // im Anruf liegt das Anruf-Fenster über allem
  box.insertAdjacentHTML("beforeend", `<div class="approval" id="vap-${ev.id}" style="text-align:left"><b>${ic("lock-keyhole", "ic sm")} ${t("Darf ich das?")}</b><div class="small" style="margin:4px 0">${esc(short)}</div>
    <div class="row"><button class="btn pri sm" onclick="vAnswer('${ev.id}',true)">${t("Erlauben")}</button><button class="btn sm" onclick="vAnswer('${ev.id}',true,true)">${t("Immer erlauben")}</button><button class="btn sm bad" onclick="vAnswer('${ev.id}',false)">${t("Ablehnen")}</button></div></div>`);
  $("voiceLog").scrollTop = 1e9; if (CALLMODE || $("p-voice").classList.contains("on")) document.querySelector("#qDock #ap-" + ev.id)?.remove();
  vState("speak", t("Frage …"), t("Erlauben geht nur mit dem Knopf")); await say(t("Darf ich das machen? {text}. Zum Erlauben drück bitte den Knopf. Nein kannst du auch sagen.", { text: plain(short) }));
  if (!$("vap-" + ev.id)) return;  // schon per Knopf beantwortet
  const heard = await hearOnce(15000);
  if (!$("vap-" + ev.id)) return;
  if (NO.test(heard)) return vAnswer(ev.id, false, false, heard);
  if (heard) await say(t("Zum Erlauben bitte den Knopf drücken."));
}
async function vAnswer(id, ok, always = false, heard = "") {
  try { await api("POST", "/api/approvals/" + id, { ok, always }); } catch (e) {}
  const el = $("vap-" + id); if (el) el.outerHTML = `<div class="small muted">${ic(ok ? "circle-check" : "circle-x", "ic sm")} ${ok ? (always ? t("Immer erlaubt") : t("Erlaubt")) : t("Abgelehnt")}${heard ? ` („${esc(heard)}“)` : ""}</div>`;
  document.querySelectorAll("#ap-" + id).forEach((e) => e.remove());
  vState("think", t("Denke nach …"), "");
}
async function voiceQuestion(ev) {
  if (ev.secret) { vLog("a", t("Ich brauche „{name}“ – bitte im Chat sicher eingeben.", { name: ev.secret.name })); await say(t("Dafür brauche ich ein Passwort oder einen Schlüssel. Bitte gib es im Chat sicher ein.")); return; }
  const opts = ev.options || [];
  vLog("a", ev.question + (opts.length ? " – " + opts.map((o, i) => `${i + 1}. ${o}`).join(", ") : ""));
  vState("speak", t("Frage …"), ""); await say(ev.question + (opts.length ? " " + t("Möglichkeiten:") + " " + opts.map((o, i) => `${i + 1}: ${o}`).join(", ") : ""));
  const heard = await hearOnce(20000);
  const nums = { eins: 1, zwei: 2, drei: 3, vier: 4, fünf: 5, erste: 1, zweite: 2, dritte: 3 };
  let ans = heard;
  for (const [w, n] of Object.entries(nums)) if (new RegExp("\\b" + w + "\\b", "i").test(heard)) { ans = String(n); break; }
  const hit = opts.findIndex((o) => heard.toLowerCase().includes(o.toLowerCase())); if (hit >= 0) ans = String(hit + 1);
  if (ans) { vLog("u", heard); await api("POST", "/api/questions/" + ev.id, { answer: ans }).catch(() => {}); document.querySelectorAll("#q-" + ev.id).forEach((e) => e.remove()); }
}
const TALKEND = /^\W*((ok|okay|danke|gut|alles klar)\W+)*(auflegen|leg auf|tschüss|tschau|ciao|bye|bis dann|bis später|gespräch beenden|mikrofon aus)(\W+flexano)?\W*$/i;
function voiceBadge() { $("cntVoice").classList.toggle("hide", !WAKE && !VTALK); }
/** Kugel antippen: Dauer-Gespräch an. Nochmal: Satz fertig bzw. Flexano unterbrechen – und wenn gerade niemand redet, Gespräch aus. */
async function voiceTap() {
  if (!VOPT) await loadVoice();
  if (VSPEAKING) { stopSpeaking(); return; }
  if (RUN_ACTIVE) { return voiceStopRun(); }
  if (VREC && VSPEECH > 0.3) { VFORCE = true; return; }  // nochmal antippen = „ich bin fertig“
  if (VTALK) return voiceEnd();
  lvMicOff(); chatMicOff();  // immer nur ein Mikrofon-Gespräch gleichzeitig
  try { await micOn(); } catch (e) { return toast(t("Kein Mikrofon:") + " " + e.message); }
  VTALK = true; VFAILS = 0; voiceBadge();
  VSTREAM.getAudioTracks()[0].onended = () => { if (VTALK) { toast(t("Das Mikrofon ist weg – abgesteckt?")); voiceEnd(); } };
  vState("direct", t("Ich höre zu …"), t("Rede einfach – ich höre zu, bis du nochmal antippst"));
}
/** Alles beenden: Sprechen, laufende Aufgabe, Zuhören und Mikrofon. */
async function voiceEnd() {
  VTALK = false; stopSpeaking();
  if (RUN_ACTIVE) { try { await voiceStopRun(); } catch (e) {} }
  if (WAKE) { WAKE = false; $("wakeOn").checked = false; try { localStorage.setItem("flexano-wake", "0"); } catch (e) {} }
  voiceBadge(); VREC = false; VBUF = []; VFORCE = false; micOff();
  vState("idle", t("Bereit"), t("Antippen und sprechen"));
}
async function wakeToggle(on) {
  WAKE = on; VTALK = false; voiceBadge(); try { localStorage.setItem("flexano-wake", on ? "1" : "0"); } catch (e) {}
  if (on) { if (!VOPT) await loadVoice(); try { await micOn(); vState("listen", t("Höre zu …"), wakeHint()); toast("👂 " + t("Ich höre auf „{name}“", { name: VOPT.wake_names[0] })); } catch (e) { WAKE = false; $("wakeOn").checked = false; toast(t("Kein Mikrofon:") + " " + e.message); } }
  else { micOff(); vState("idle", t("Bereit"), t("Antippen und sprechen")); }
}
