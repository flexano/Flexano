// Flexano Dashboard – Teil: Live-Steuerung (Bildschirm sehen und bedienen, live.py)
// ================================================================ LIVE-STEUERUNG
let LV = { state: "aus", mode: "machen", log: [], question: null }, LVMODE = "machen", LVSPOKEN = 0, LVMICS = null, LVMODELS = [], LVPROBLEM = "";
let LVPEND = null;  // Gesprochenes, bevor es losgeht: { text, timer } – kurz sichtbar, damit man abbrechen kann
const LVWAIT = 4000;
try { LVMODE = localStorage.getItem("flexano-live-mode") === "zeigen" ? "zeigen" : "machen"; } catch (e) {}
const LVSTATE = { laeuft: t("Flexano arbeitet …"), pause: t("Pause"), frage: t("Flexano wartet auf dich") };
function lvSpeakOn() { try { return localStorage.getItem("flexano-live-speak") === "1"; } catch (e) { return false; } }
function lvSpeakSet(on) { try { localStorage.setItem("flexano-live-speak", on ? "1" : "0"); } catch (e) {} }
async function loadLive() {
  $("lvSpeak").checked = lvSpeakOn(); lvDraw();
  const r = await api("GET", "/api/live"); LVMODELS = r.models || []; LVPROBLEM = r.problem || ""; LVSPOKEN = Date.now() / 1000; lvEvent(r);
}
function lvEvent(ev) {
  const img = ev.img; LV = { ...LV, ...ev, img: undefined };
  if (img !== undefined) { if (img) $("lvImg").src = "data:image/jpeg;base64," + img; else $("lvImg").removeAttribute("src"); $("lvImg").classList.toggle("hide", !img); }
  $("cntLive")?.classList.toggle("hide", LV.state === "aus");
  if (LV.state === "aus" && LVMICS && !LVMICS.keep) lvMicOff();
  if (LV.state !== "aus" && LVMICS) LVMICS.keep = false;
  if (lvSpeakOn() && $("p-live").classList.contains("on")) for (const m of LV.log) if (m.who !== "du" && m.ts > LVSPOKEN) { LVSPOKEN = m.ts; speak(m.text); }
  lvDraw();
}
function lvDraw() {
  if (!$("p-live").classList.contains("on")) return;
  const on = LV.state !== "aus", mode = on ? LV.mode : LVMODE;
  $("lvMode").querySelectorAll("button").forEach((b) => { b.classList.toggle("on", b.dataset.v === mode); b.disabled = on; });
  $("lvScreen").classList.toggle("on", LV.state === "laeuft"); $("lvState").textContent = LVSTATE[LV.state] || "";
  $("lvStop").classList.toggle("hide", !on); $("lvPause").classList.toggle("hide", !on || LV.state === "frage");
  $("lvPause").innerHTML = LV.state === "pause" ? ic("play", "ic sm") + " " + t("Weiter") : ic("pause", "ic sm") + " " + t("Pause");
  $("lvGo").textContent = on ? t("Sagen") : t("Los");
  $("lvInput").placeholder = on ? t("Dazwischenreden: „Nein, das andere“ …") : mode === "zeigen" ? t("Zum Beispiel: Wo stelle ich die Schriftgröße um?") : t("Zum Beispiel: Mach den Dunkelmodus an");
  $("lvEmpty").classList.toggle("hide", !$("lvImg").classList.contains("hide"));
  $("lvEmpty").innerHTML = LVPROBLEM && !on ? `<b>${t("Noch nicht bereit")}</b>${esc(LVPROBLEM)}<div class="row"><button class="btn pri" onclick="show('${LVMODELS.length ? "access" : "models"}')">${t("Dorthin")}</button></div>`
    : `<b>${mode === "zeigen" ? t("Flexano zeigt dir den Weg") : t("Flexano übernimmt Maus und Tastatur")}</b>${mode === "zeigen" ? t("Es markiert auf dem Bildschirm, wo du klicken musst, und wartet auf dich.") : t("Du siehst hier live, was passiert. Mit Esc stoppst du sofort. Bewegst du die Maus, macht Flexano Pause.")}`;
  $("lvLog").innerHTML = LV.log.map((m) => `<div class="${m.who === "du" ? "du" : m.who === "frage" ? "frage" : ""}">${esc(m.text)}</div>`).join("") || `<p>${t("Hier steht gleich, was Flexano macht.")}</p>`;
  $("lvLog").scrollTop = 1e9;
  const q = LV.question;
  $("lvAsk").innerHTML = LVPEND && !on ? `<div class="lvask lvpend"><b>${t("Gehört:")}</b> „${esc(LVPEND.text)}“<div class="lvcount" style="animation-duration:${LVWAIT}ms"></div>`
    + `<div class="row"><button class="btn pri sm" onclick="lvPendGo()">${t("Jetzt starten")}</button><button class="btn sm" onclick="lvPendCancel()">${t("Abbrechen")}</button></div></div>`
    : !q ? "" : q.kind === "erlauben" ? `<div class="lvask"><b>${t("Darf ich das?")}</b><br>${esc(q.text)}<div class="row"><button class="btn pri sm" onclick="lvAnswer(true)">${t("Erlauben")}</button><button class="btn sm" onclick="lvAnswer(false)">${t("Nein")}</button></div></div>`
    : `<div class="lvask"><b>${t("Flexano fragt:")}</b><br>${esc(q.text)}<br><span class="muted">${t("Antworte unten oder sprich einfach.")}</span></div>`;
  const m = LV.model || LVMODELS[0];
  $("lvInfo").textContent = m ? t("Bilder deines Bildschirms gehen an: {modell}. Flexano speichert sie nicht. Vor Senden, Kaufen und Löschen wirst du gefragt.", { modell: prettyModel(m) }) : "";
}
function lvMode(v) { LVMODE = v; try { localStorage.setItem("flexano-live-mode", v); } catch (e) {} loadLive(); }
async function lvConsent() {
  let ok = false; try { ok = localStorage.getItem("flexano-live-ok") === "1"; } catch (e) {}
  if (ok) return true;
  if (!await fxConfirm(t("Flexano schickt dafür laufend Bilder deines ganzen Bildschirms an dein Bild-Modell ({modell}). Schließ vorher alles, was niemand sehen soll. Stoppen kannst du jederzeit mit Esc.", { modell: prettyModel(LVMODELS[0] || "?") }), { ok: t("Verstanden, los") })) return false;
  try { localStorage.setItem("flexano-live-ok", "1"); } catch (e) {} return true;
}
async function lvTell(text, voice) {
  text = (text || "").trim(); if (!text) return;
  if (LV.state !== "aus" || voice) {
    const r = await api("POST", voice ? "/api/live/voice" : "/api/live/say", { text });
    if (r.button) toast(t("Zum Erlauben bitte den Knopf drücken."));
    if (r.confirm) lvPend(r.confirm);  // gesprochen, während nichts läuft: erst zeigen, dann starten
    return;
  }
  lvPendCancel();
  return lvBegin(text);
}
function lvPend(text) {
  if (LVPEND) { clearTimeout(LVPEND.timer); text = LVPEND.text + " " + text; }  // weitergesprochen: anhängen, neu zählen
  LVPEND = { text: text.slice(0, 2000), timer: setTimeout(lvPendGo, LVWAIT) };
  lvDraw();
  $("lvAsk").scrollIntoView({ block: "center", behavior: "smooth" });  // auf dem Handy liegt es sonst unter der Leiste
}
function lvPendCancel() { if (!LVPEND) return; clearTimeout(LVPEND.timer); LVPEND = null; lvDraw(); }
async function lvPendGo() { const p = LVPEND; if (!p) return; clearTimeout(p.timer); LVPEND = null; lvDraw(); if (LV.state === "aus") await lvBegin(p.text); else await lvTell(p.text, true); }
async function lvBegin(text) {
  if (!LVMODELS.length) return lvDraw();
  if (!await lvConsent()) return;
  LVSPOKEN = Date.now() / 1000;
  await api("POST", "/api/live/start", { text, mode: LVMODE });
}
async function lvSend() { const i = $("lvInput"), v = i.value; if (!v.trim()) return i.focus(); i.value = ""; try { await lvTell(v); } catch (e) { if (!i.value) i.value = v; } }
async function lvStop() { await api("POST", "/api/live/stop"); }
async function lvPause() { await api("POST", LV.state === "pause" ? "/api/live/resume" : "/api/live/pause"); }
async function lvAnswer(ok) { await api("POST", "/api/live/answer", { ok }); }
// Mikrofon: hört durchgehend zu und schickt jeden Satz sofort los, sobald du kurz Luft holst – so fängt Flexano an, während du noch erklärst.
async function lvMic() {
  if (LVMICS) return lvMicOff();
  try {
    const stream = await getMic({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ac = new AudioContext(), an = ac.createAnalyser(), buf = new Float32Array(1024); an.fftSize = 1024; ac.createMediaStreamSource(stream).connect(an);
    const m = LVMICS = { stream, ac, keep: LV.state === "aus", noise: 0.008, queue: Promise.resolve() };
    const begin = () => {
      const chunks = [], rec = new MediaRecorder(stream); m.rec = rec; m.t0 = Date.now(); m.loud = 0; m.last = 0;
      rec.ondataavailable = (e) => chunks.push(e.data);
      rec.onstop = () => {
        if (rec.send) { const fd = new FormData(); fd.append("file", new Blob(chunks, { type: rec.mimeType || "audio/webm" }), "live.webm");
          m.queue = m.queue.then(async () => { const r = await api("POST", "/api/transcribe", fd); if (LVMICS === m) await lvTell(r.text, true); }).catch(() => {}); }
        if (LVMICS === m) begin();
      };
      rec.start();
    };
    begin();
    m.iv = setInterval(() => {
      an.getFloatTimeDomainData(buf); let s = 0; for (const x of buf) s += x * x; const rms = Math.sqrt(s / buf.length), now = Date.now();
      const loud = !VSPEAKING && rms > Math.max(0.012, m.noise * 3);  // was Flexano selbst vorliest, zählt nicht
      if (loud) { m.loud++; m.last = now; } else m.noise = m.noise * 0.97 + Math.min(rms, 0.05) * 0.03;
      $("lvMic").classList.toggle("hear", loud);
      if (m.rec.state !== "recording") return;
      if (m.loud >= 5 && (now - m.last > 550 || now - m.t0 > 15000)) { m.rec.send = true; m.rec.stop(); }
      else if (m.loud < 5 && now - m.t0 > 5000 && now - m.last > 550) m.rec.stop();  // nur Stille: verwerfen
    }, 40);
    $("lvMic").classList.add("on"); $("lvMic").innerHTML = ic("mic");
  } catch (e) { toast(t("Kein Mikrofon-Zugriff:") + " " + e.message); }
}
function lvMicOff() {
  const m = LVMICS; LVMICS = null; if (!m) return;
  clearInterval(m.iv); try { m.rec.stop(); } catch (e) {} m.stream.getTracks().forEach((x) => x.stop()); m.ac.close().catch(() => {});
  $("lvMic").classList.remove("on", "hear");
}
