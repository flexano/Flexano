// Flexano Dashboard – Teil: Live-Steuerung (Bildschirm sehen und bedienen, live.py)
// ================================================================ LIVE-STEUERUNG
let LV = { state: "aus", mode: "machen", log: [], question: null }, LVMODE = "machen", LVSPOKEN = 0, LVMICS = null, LVMODELS = [], LVPROBLEM = "";
let LVASKED = "";  // schon ins Bild geholte Rückfrage
let LVHEAD = [];  // Gratis-Modelle, die mitdenken (live_kopf.py) – leer, wenn das aus ist
let LVTEXT = [];  // Textmodelle für die Knopfliste (Stufe 2)
let LVBLOCKED = [];  // selbst gesperrte Programme (live_privat.py)
let LVPEND = null;  // Gesprochenes, bevor es losgeht: { text, timer } – kurz sichtbar, damit man abbrechen kann
let LVOPTS = { brain: "lokal", assistant: true, mouse: true, mic_after: "an", voice_wait: 1, mic_off_minutes: 10 }, LVLOCAL = true, LVEAR = true, LVBRAIN = false, LVVOICE = false;
let LVWAIT = 1000;  // so lange steht Gesprochenes da, bevor es losgeht
try { LVMODE = localStorage.getItem("flexano-live-mode") === "zeigen" ? "zeigen" : "machen"; } catch (e) {}
const LVSTATE = { laeuft: t("Flexano arbeitet …"), pause: t("Pause"), frage: t("Flexano wartet auf dich") };
function lvSpeakOn() { try { return localStorage.getItem("flexano-live-speak") === "1"; } catch (e) { return false; } }
function lvSpeakSet(on) { try { localStorage.setItem("flexano-live-speak", on ? "1" : "0"); } catch (e) {} }
async function loadLive() {
  $("lvSpeak").checked = lvSpeakOn(); lvDraw();
  const r = await api("GET", "/api/live"); LVMODELS = r.models || []; LVTEXT = r.text_models || []; LVPROBLEM = r.problem || ""; LVSPOKEN = r.log?.at(-1)?.ts || 0; LVBLOCKED = r.blocked || []; lvBlockDraw(); lvOptsTake(r); lvEvent(r);
}
function lvOptsTake(r) { LVOPTS = r.opts || LVOPTS; LVHEAD = r.head || []; LVLOCAL = !!r.local; LVEAR = !!r.ear; LVBRAIN = !!r.brain; LVVOICE = !!r.voice; LVMODELS = r.models || []; LVTEXT = r.text_models || []; LVPROBLEM = r.problem || ""; LVWAIT = (LVOPTS.voice_wait ?? 1) * 1000; lvOptsDraw(); }
function lvOptsDraw() {
  const rows = [
    ["brain", t("Wer denkt mit?"), LVOPTS.brain === "gratis" ? (LVHEAD.length ? t("Ein großes Gratis-Modell versteht dich viel besser. Ton und Bilder bleiben hier. Am Tageslimit übernimmt dieser PC.") : t("Dafür fehlt ein Key von Groq oder NVIDIA (Einstellungen → Modelle & API-Keys). Solange denkt nur dieser PC."))
      : LVLOCAL ? t("Alles bleibt auf diesem PC: Sprache, Knopfnamen, Bilder. Kein Limit.") : t("Was Flexano selbst nicht versteht, geht an deine KI-Anbieter. Das kann am Limit hängen."), [["lokal", t("Nur dieser PC")], ["gratis", t("Gratis-KI, nur Text")], ["cloud", t("KI im Internet, auch Bilder")]]],
    ...(LVHEAD.length ? [["assistant", t("Assistent hilft mit"), LVOPTS.assistant ? t("Wetter, Erinnerungen, Listen, Notizen und Nachschlagen erledigt er wie im Chat, mit den Modellen und dem Gedächtnis von dort.") : t("Flexano bedient nur den Bildschirm und sucht im Browser."), [[true, t("An")], [false, t("Aus")]]]] : []),
    ["mouse", t("Maus benutzen"), LVOPTS.mouse ? t("Du siehst, wie der Zeiger hinfährt und klickt.") : t("Der Zeiger bleibt stehen, Knöpfe werden direkt ausgelöst. Manche Programme können das nicht."), [[true, t("An")], [false, t("Aus")]]],
    ["mic_after", t("Mikrofon nach einem Auftrag"), "", [["an", t("Bleibt an")], ["aus", t("Geht aus")]]],
    ["mic_off_minutes", t("Mikrofon aus, wenn niemand spricht"), "", [[10, t("Nach 10 Min.")], [60, t("Nach 1 Stunde")], [0, t("Nie")]]],
    ["voice_wait", t("Zeit zum Abbrechen nach dem Sprechen"), "", [[0, t("Keine")], [1, t("1 Sekunde")], [3, t("3 Sekunden")]]]];
  $("lvOpts").innerHTML = rows.map(([k, name, help, vals]) => `<div class="lvopt"><div><span>${name}</span>${help ? `<small class="muted">${help}</small>` : ""}</div><div class="seg" role="group" aria-label="${esc(name)}">${vals.map(([v, l]) => `<button class="${LVOPTS[k] === v ? "on" : ""}" aria-pressed="${LVOPTS[k] === v}" onclick='lvOpt("${k}", ${JSON.stringify(v)})'>${l}</button>`).join("")}</div></div>`).join("");
  const ideen = [[t("Programme und Fenster"), [t("Öffne den Taschenrechner"), t("Leg Firefox nach links"), t("Zeig den Schreibtisch"), t("Schließ das Fenster")]],
    [t("Im Fenster"), [t("Klick auf Speichern"), t("Zeig Nummern"), t("Scroll nach unten"), t("Such nach Rezepten")]],
    [t("Schreiben"), [t("Schreib mit"), t("Schreib: Ich komme später"), t("Mach das rückgängig")]],
    [t("Ton und Licht"), [t("Lautstärke auf 40 Prozent"), t("Mach den Bildschirm heller"), t("Nächstes Lied")]],
    ...(LVHEAD.length && LVOPTS.assistant ? [[t("Ohne Bildschirm"), [t("Wie wird morgen das Wetter?"), t("Erinner mich morgen um acht an den Müll"), t("Setz Milch auf die Einkaufsliste")]]] : [])];
  lvSetz("lvIdeas", ideen.map(([name, saetze]) => `<div class="lvidea"><span class="muted">${name}</span>${saetze.map((s) => `<button class="lvchip" onclick="lvIdea(${js(s)})">${esc(s)}</button>`).join("")}</div>`).join(""));
  $("lvOptMsg").textContent = LVLOCAL && !LVEAR ? t("Für Sprache ohne Internet fehlt faster-whisper mit einem Modell auf diesem PC. Schreiben geht trotzdem.") : "";
}
function lvIdea(s) { const i = $("lvInput"); i.value = s; i.focus(); }
async function lvOpt(k, v) {
  if (k === "brain" && v === "cloud" && !await fxConfirm(t("Dann dürfen Aufnahmen vom Mikrofon, Knopfnamen und Bilder vom Bildschirm an deine KI-Anbieter gehen."), { ok: t("Erlauben") })) return;
  if (k === "brain" && v === "gratis" && LVOPTS.brain !== "gratis" && !await fxConfirm(t("Dann gehen an ein Gratis-Modell im Internet: was du sagst, das Gespräch und die Namen deiner Programme. Muss Flexano für deinen Auftrag nachsehen, auch der Text des vorderen Fensters oder was auf dem PC läuft (Docker, Akku, Speicher). Ton, Bilder, Passwörter und gesperrte Programme bleiben hier.") + "\n\n" + t("Wetter, Erinnerungen, Listen, Notizen und Nachschlagen erledigt der Assistent wie im Chat. Das lässt sich danach ausschalten."), { ok: t("Erlauben") })) return;
  const r = await api("POST", "/api/live/opts", { [k]: v }); if (k === "mic_off_minutes" && S.settings?.voice) S.settings.voice.mic_off_minutes = v; lvOptsTake(r); lvDraw(); micUi();
}
function lvBlockDraw() {
  $("lvBlocked").innerHTML = `<span class="lvchip" title="${t("Fest eingestellt")}">${ic("lock-keyhole", "ic sm")} ${t("Passwort-Manager (immer)")}</span>`
    + LVBLOCKED.map((n, i) => `<span class="lvchip">${esc(n)}<button onclick="lvBlockDel(${i})" aria-label="${esc(t("{name} freigeben", { name: n }))}">${ic("x", "ic sm")}</button></span>`).join("");
}
async function lvBlockAdd() {
  const i = $("lvBlockIn"), v = i.value.trim(); if (!v) return i.focus();
  const r = await api("POST", "/api/live/blocked", { add: v }); LVBLOCKED = r.blocked; i.value = ""; lvBlockDraw();
  $("lvBlockMsg").textContent = r.known ? "" : t("„{name}“ steht nicht im Startmenü. Gesperrt ist jetzt jedes Fenster, das so heißt.", { name: v });
}
async function lvBlockDel(i) {
  const n = LVBLOCKED[i]; if (!await fxConfirm(t("„{name}“ freigeben? Bilder und Knopfnamen daraus dürfen dann wieder an den KI-Anbieter.", { name: n }), { ok: t("Freigeben") })) return;
  LVBLOCKED = (await api("POST", "/api/live/blocked", { remove: n })).blocked; $("lvBlockMsg").textContent = ""; lvBlockDraw();
}
function lvEvent(ev) {
  if (ev.state === "aus" && LV.state !== "aus" && LVMICS && LVOPTS.mic_after === "aus") lvMicOff();  // selbst so eingestellt; sonst bleibt es an
  const img = ev.img; LV = { ...LV, ...ev, img: undefined };
  if (img !== undefined) { if (img) $("lvImg").src = "data:image/jpeg;base64," + img; else $("lvImg").removeAttribute("src"); $("lvImg").classList.toggle("hide", !img); }
  lvBadge();
  const da = $("p-live").classList.contains("on"), neu = LV.log.filter((m) => (m.who === "flexano" || m.who === "frage") && !m.small && m.ts > LVSPOKEN);
  if (neu.length) { LVSPOKEN = neu.at(-1).ts; if (lvSpeakOn() && da) lvReden(neu.map((m) => m.text).join("\n")); }
  const q = LV.question?.kind === "diktat" ? "" : LV.question?.text || "";
  if (q && !da && q !== LVGERUFEN) toast(t("Die Live-Steuerung fragt:") + " " + q, 12000, () => show("live"), t("Ansehen"));
  LVGERUFEN = q;
  lvDraw();
}
let LVREDE = null, LVGERUFEN = "";
/** Meldungen nacheinander vorlesen: Kommt eine dazu, während die davor noch läuft, wird sie angehängt statt dazwischenzufunken. */
async function lvReden(text) {
  if (!VOPT) VOPT = await api("GET", "/api/voice/options");
  const v = LVREDE;
  if (v && v === VORLESER && !v.aus) {
    if (v.text.length - v.pos > 300) v.text = v.text.slice(0, v.pos);  // sonst hinkt die Stimme immer weiter hinterher
    v.text += "\n" + text; return v.wach();
  }
  say(text, { here: LVVOICE }); LVREDE = VORLESER;
}
/** Nur ersetzen, was sich geändert hat: Sonst geht ein Klick verloren, wenn genau dabei neu gezeichnet wird, und Animationen fangen von vorn an. */
function lvSetz(id, html) { const el = $(id); if (el.lvHtml === html) return false; el.lvHtml = html; el.innerHTML = html; return true; }
function lvDraw() {
  if (!$("p-live").classList.contains("on")) return;
  const on = LV.state !== "aus", mode = on ? LV.mode : LVMODE;
  $("lvMode").querySelectorAll("button").forEach((b) => { b.classList.toggle("on", b.dataset.v === mode); b.disabled = on; });
  const diktat = LV.question?.kind === "diktat";
  $("lvScreen").classList.toggle("on", LV.state === "laeuft"); $("lvState").textContent = diktat ? t("Flexano schreibt mit") : LVSTATE[LV.state] || "";
  $("lvStage").textContent = on ? LV.stage_name || "" : ""; $("lvStage").className = "lvstage s" + (on && LV.stage_name ? LV.stage : 0);
  $("lvStop").classList.toggle("hide", !on); $("lvPause").classList.toggle("hide", !on || LV.state === "frage");
  lvSetz("lvPause", LV.state === "pause" ? ic("play", "ic sm") + " " + t("Weiter") : ic("pause", "ic sm") + " " + t("Pause"));
  $("lvGo").textContent = on ? t("Sagen") : t("Los");
  $("lvInput").placeholder = diktat ? t("Was hier steht, wird auch eingetippt …") : on ? t("Dazwischenreden: „Nein, das andere“ …") : mode === "zeigen" ? t("Zum Beispiel: Wo stelle ich die Schriftgröße um?") : t("Zum Beispiel: Mach den Dunkelmodus an");
  $("lvEmpty").classList.toggle("hide", !$("lvImg").classList.contains("hide"));
  lvSetz("lvEmpty", LVPROBLEM && !on ? `<b>${t("Noch nicht bereit")}</b>${esc(LVPROBLEM)}<div class="row"><button class="btn pri" onclick="show('${LVMODELS.length ? "access" : "models"}')">${t("Dorthin")}</button></div>`
    : `<b>${mode === "zeigen" ? t("Flexano zeigt dir den Weg") : t("Flexano übernimmt Maus und Tastatur")}</b>${mode === "zeigen" ? t("Es markiert auf dem Bildschirm, wo du klicken musst, und wartet auf dich.") : t("Du siehst hier live, was passiert. Mit Esc stoppst du sofort. Bewegst du die Maus, macht Flexano Pause.")}`);
  const log = $("lvLog"), unten = log.scrollHeight - log.scrollTop - log.clientHeight < 60;  // wer nach oben geblättert hat, liest gerade
  if (lvSetz("lvLog", LV.log.map((m) => m.who === "verbrauch" ? lvUsed(m) : `<div class="${m.who === "du" ? "du" : m.who === "frage" ? "frage" : ""}">${esc(m.text)}</div>`).join("") || `<p>${t("Hier steht gleich, was Flexano macht.")}</p>`) && unten) log.scrollTop = 1e9;
  const q = LV.question;
  lvSetz("lvAsk", LVPEND && !on ? `<div class="lvask lvpend"><b>${t("Gehört:")}</b> „${esc(LVPEND.text)}“<div class="lvcount" style="animation-duration:${LVWAIT}ms"></div>`
    + `<div class="row"><button class="btn pri sm" onclick="lvPendGo()">${t("Jetzt starten")}</button><button class="btn sm" onclick="lvPendCancel()">${t("Abbrechen")}</button></div></div>`
    : !q ? "" : q.kind === "erlauben" ? `<div class="lvask"><b>${t("Darf ich das?")}</b><br>${esc(q.text)}${q.img ? `<img class="lvspot" src="data:image/jpeg;base64,${q.img}" alt="${esc(t("Ausschnitt vom Bildschirm, die Stelle ist rot eingekreist"))}">` : ""}<div class="row"><button class="btn pri sm" onclick="lvAnswer(true)">${t("Erlauben")}</button><button class="btn sm" onclick="lvAnswer(false)">${t("Nein")}</button></div>${q.voice ? `<p class="small muted" style="margin:8px 0 0">${t("Oder sag einfach „Ja“ oder „Nein“.")}</p>` : LVMICS ? `<p class="small muted" style="margin:8px 0 0">${t("Hier zählt nur der Knopf. „Nein“ geht auch gesprochen.")}</p>` : ""}</div>`
    : diktat ? `<div class="lvask lvpend"><b>${ic("pencil", "ic sm")} ${esc(q.text)}</b><br><span class="muted">${t("Zwischendurch geht: „Neue Zeile“, „Neuer Absatz“, „Streich das“ und „Pause“.")}</span><div class="row"><button class="btn sm" onclick="lvTell(${js("Diktat Ende")})">${t("Diktat beenden")}</button></div></div>`
    : `<div class="lvask"><b>${t("Flexano fragt:")}</b><br>${esc(q.text)}<br><span class="muted">${t("Antworte unten oder sprich einfach.")}</span></div>`);
  if (q && q.text !== LVASKED) setTimeout(() => $("lvAsk").scrollIntoView({ block: "center", behavior: "smooth" }), 80);  // auf dem Handy liegt die Frage sonst außerhalb
  LVASKED = q ? q.text : "";
  const u = LV.used || {}, sum = (u.in || 0) + (u.out || 0);
  $("lvInfo").textContent = [u.calls ? t("Dieser Auftrag: {a} Anfragen, {n} Tokens.", { a: u.calls, n: sum.toLocaleString(LOC) }) : "",
    LVHEAD.length ? t("Mitdenken tut: {modell}. Dorthin geht nur Text.", { modell: prettyModel(LVHEAD[0]) }) : LVLOCAL ? t("Nichts davon verlässt diesen PC.") : "",
    LVHEAD.length && LVOPTS.assistant ? t("Was keinen Bildschirm braucht, erledigt der Assistent wie im Chat.") : "",
    LVBRAIN && !LVHEAD.length ? t("Fragen beantwortet ein kleines Sprachmodell auf diesem PC. Bei Fakten irrt es sich öfter.") : "",
    LVTEXT.length ? t("Namen sichtbarer Knöpfe gehen an: {modell}.", { modell: prettyModel(LVTEXT[0]) }) : "",
    LVMODELS.length ? t("Nur wenn das nicht reicht, geht ein Bild an: {modell}. Flexano speichert es nicht.", { modell: prettyModel(LVMODELS[0]) }) : "",
    t("Vor Senden, Kaufen und Löschen wirst du gefragt.")].filter(Boolean).join(" ");
}
function lvUsed(m) {  // Verbrauch pro Anfrage; der Anbieter meldet ihn, manche tun das nicht
  const n = (m.in || 0) + (m.out || 0);
  return `<small class="lvuse s${m.stage}">${t("Stufe")} ${m.stage}${m.what ? " · " + esc(t(m.what)) : ""} · ${esc(m.model)} · ${n ? t("{n} Tokens", { n: n.toLocaleString(LOC) }) : t("Verbrauch unbekannt")}</small>`;
}
function lvMode(v) { LVMODE = v; try { localStorage.setItem("flexano-live-mode", v); } catch (e) {} loadLive(); }
async function lvConsent() {
  let ok = false; try { ok = localStorage.getItem("flexano-live-ok2") === "1"; } catch (e) {}
  if (ok || (LVLOCAL && !LVTEXT.length && !LVMODELS.length)) return true;  // bleibt alles auf dem PC
  if (!await fxConfirm((LVTEXT.length ? t("Flexano schickt dafür die Namen sichtbarer Knöpfe, Links und Felder an {modell}.", { modell: prettyModel(LVTEXT[0]) }) + " " : "")
    + (LVMODELS.length ? t("Reicht das nicht, gehen Bilder deines ganzen Bildschirms an {modell}; gesperrte Programme sind darauf schwarz.", { modell: prettyModel(LVMODELS[0]) }) + " " : "")
    + t("Schließ vorher alles, was niemand sehen soll. Stoppen kannst du jederzeit mit Esc."), { ok: t("Verstanden, los") })) return false;
  try { localStorage.setItem("flexano-live-ok2", "1"); } catch (e) {} return true;
}
async function lvTell(text, voice, ago = 0, over = "") {
  text = (text || "").trim(); if (!text) return;
  if (LV.state !== "aus" || voice) {
    const r = await api("POST", voice ? "/api/live/voice" : "/api/live/say", voice ? { text, ago, over } : { text });
    if (r.quiet) stopSpeaking();
    if (r.button) toast(t("Zum Erlauben bitte den Knopf drücken.")); if (r.early) toast(t("Das war nicht klar. Sag bitte nochmal „Ja“ oder „Nein“."));
    if (r.cancel) lvPendCancel();  // „Stopp“ oder „Nein“, solange der Auftrag noch angezeigt wird
    if (r.confirm) lvPend(r.confirm);  // gesprochen, während nichts läuft: erst zeigen, dann starten
    return;
  }
  lvPendCancel();
  return lvBegin(text);
}
function lvPend(text) {
  if (LVPEND) { clearTimeout(LVPEND.timer); text = LVPEND.text + " " + text; }  // weitergesprochen: anhängen, neu zählen
  LVPEND = { text: text.slice(0, 2000), timer: setTimeout(lvPendDue, LVWAIT) };
  if (!$("p-live").classList.contains("on")) show("live");  // nie unsichtbar loslegen
  lvDraw();
  $("lvAsk").scrollIntoView({ block: "center", behavior: "smooth" });  // auf dem Handy liegt es sonst unter der Leiste
}
function lvPendDue() {  // Zeit um – aber nicht, solange du noch redest oder das Fenster gar nicht zu sehen ist
  if (!LVPEND) return;
  if (document.hidden || LVMICS?.ear.talking || LVMICS?.busy) { LVPEND.timer = setTimeout(lvPendDue, 400); return; }
  lvPendGo();
}
function lvPendCancel() { if (!LVPEND) return; clearTimeout(LVPEND.timer); LVPEND = null; lvDraw(); }
async function lvPendGo() { const p = LVPEND; if (!p) return; clearTimeout(p.timer); LVPEND = null; lvDraw(); if (LV.state === "aus") await lvBegin(p.text); else await lvTell(p.text, true); }
async function lvBegin(text) {
  if (!LVLOCAL && !LVMODELS.length && LVMODE === "zeigen") return lvDraw();  // feste Befehle gehen auch ohne Modell, den Rest lehnt der Server mit Grund ab
  if (!await lvConsent()) return;
  await api("POST", "/api/live/start", { text, mode: LVMODE });
}
async function lvSend() { const i = $("lvInput"), v = i.value; if (!v.trim()) return i.focus(); i.value = ""; try { await lvTell(v); } catch (e) { if (!i.value) i.value = v; } }
async function lvStop() { await api("POST", "/api/live/stop"); }
async function lvPause() { await api("POST", LV.state === "pause" ? "/api/live/resume" : "/api/live/pause"); }
async function lvAnswer(ok) { await api("POST", "/api/live/answer", { ok }); }
// Mikrofon: einmal drücken, dann hört es durchgehend zu – auch nach einem fertigen Auftrag –, bis du nochmal drückst. Jeder Satz geht
// sofort los, sobald du kurz Luft holst; so fängt Flexano an, während du noch erklärst.
async function lvMic() {
  if (LVMICS) return lvMicOff();
  try {
    const stream = await getMic({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    chatMicOff(); if (VTALK) voiceEnd();  // immer nur ein Mikrofon-Gespräch gleichzeitig
    const m = LVMICS = { queue: Promise.resolve(), busy: 0, fails: 0 };
    m.ear = listenOn(stream, { onBarge: () => stopSpeaking(), isVoice: async (wav) => { const f = new FormData(); f.append("file", wav, "probe.wav"); return (await api("POST", "/api/live/stimme", f)).voice; }, shortest: () => LV.question ? 0.12 : 0.2, onLevel: (r, loud) => $("lvMic").classList.toggle("hear", loud), onChunk: (wav, over) => {
      const fd = new FormData(); fd.append("file", wav, "live.wav"); m.busy++; const spoken = performance.now();
      m.queue = m.queue.then(async () => {
        if (LVMICS !== m) return;
        let r; try { r = await api("POST", "/api/transcribe?live_only=1", fd); m.fails = 0; }
        catch (e) { if (++m.fails % 3 === 1 && LVMICS === m) toast(t("Das habe ich nicht verstanden, sag es bitte nochmal.") + " " + e.message, 6000); return; }  // das Mikrofon bleibt an
        if (LVMICS === m && r.text?.trim()) { micHeard(); await lvTell(r.text, true, (performance.now() - spoken) / 1000, over); }
      }).catch(() => {}).finally(() => m.busy--);
    } });
    stream.getAudioTracks()[0].onended = () => { if (LVMICS === m) { lvMicOff(); toast(t("Das Mikrofon ist weg – abgesteckt?")); } };
    api("POST", "/api/live/warm").catch((e) => toast(e.message, 8000));
    $("lvMic").classList.add("on"); $("lvMic").title = t("Mikrofon ist an – klicken schaltet es aus"); lvBadge(); micUi();
  } catch (e) { toast(t("Kein Mikrofon-Zugriff:") + " " + e.message); }
}
function lvMicOff() {
  const m = LVMICS; LVMICS = null; if (!m) return; if (VSPEAKING) stopSpeaking();
  m.ear.stop(false); $("lvMic").classList.remove("on", "hear"); $("lvMic").title = t("Mikrofon an/aus"); lvBadge(); micUi();
}
function lvBadge() { $("cntLive")?.classList.toggle("hide", LV.state === "aus" && !LVMICS); }
