// Flexano Dashboard – Teil: Laufende Aufträge im Chat (senden, mitlesen, nach einer Unterbrechung nachholen, mehrere Gespräche gleichzeitig)
// Alle Teile werden in Reihenfolge (app.js, dann js/*.js nach Namen) zu EINEM Skript zusammengesetzt –
// gemeinsame Namen (S, $, t, api …) kommen aus app.js.

/** Alle Aufträge, die diese Seite gerade mitliest: { sid, lauf, el, frage, queue, incog, mit, body }. LAUF gehört zum offenen Gespräch. */
const LAEUFE = new Set();
const ARBEITET = new Set();   // Gespräche, in denen Flexano gerade arbeitet – egal, von welchem Gerät aus
const GELESEN = new Set();    // Nummern der Aufträge, die diese Seite schon mitliest oder mitgelesen hat
let LAUF = null;
const schlaf = (ms) => new Promise((r) => setTimeout(r, ms));
const zufallsId = () => [...crypto.getRandomValues(new Uint8Array(8))].map((x) => x.toString(16).padStart(2, "0")).join("");

// ---------------------------------------------------------------- Mitlesen
const LESER = new Set();
/** Kam lange nichts (der Server meldet sich alle 15 Sekunden), ist die Verbindung tot, auch wenn der Browser es nicht merkt: neu verbinden. */
function leserPruefen(sek = 40) { for (const x of LESER) if (Date.now() - x.zuletzt > sek * 1000) x.neu(); }
setInterval(leserPruefen, 5000);
addEventListener("online", () => leserPruefen(1));
document.addEventListener("visibilitychange", () => { if (!document.hidden) leserPruefen(17); });

/** Eine Nachricht schicken (body) oder sich an einen laufenden Auftrag hängen (body = null) und jede Meldung an onEv geben.
 *  Bricht die Verbindung ab, arbeitet Flexano weiter. Hier geht es dann ab genau der Stelle weiter.
 *  Gibt „fertig“ zurück oder „weg“ (den Auftrag gibt es dort nicht mehr, z. B. nach einem Neustart). */
async function stromLesen(l, body, onEv, { signal, warten } = {}) {
  const nurLaufend = !body && !l.lauf; let n = 0, fertig = false, fehl = 0, kam = !body, seit = Date.now();
  l.lauf = l.lauf || (body ? zufallsId() : "");
  while (true) {
    const x = { zuletzt: Date.now(), neu: () => {} }, ab = new AbortController(), stopp = () => ab.abort();
    signal?.addEventListener("abort", stopp); x.neu = stopp; LESER.add(x);
    try {
      // Dieselbe Nummer noch einmal zu schicken ist harmlos: Kam die Nachricht schon an, liest der Server einfach weiter vor.
      const r = kam ? await fetch(`/api/chat/strom?session_id=${encodeURIComponent(l.sid || "")}&ab=${n}&lauf=${l.lauf}${nurLaufend && !n ? "&laufend=1" : ""}`, { signal: ab.signal })
        : await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, signal: ab.signal, body: JSON.stringify({ ...body, lauf: l.lauf }) });
      if (r.status === 404 && kam) return "weg";
      const tunnel = [502, 503, 504].includes(r.status) || r.status >= 520;  // so antwortet der Fernzugriff, wenn der PC kurz weg ist
      if (!r.ok && (r.status < 500 || (!kam && !tunnel))) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`), { endgueltig: true });
      if (!r.ok) throw new Error(String(r.status));
      const leser = r.body.getReader(), dec = new TextDecoder(); let buf = "";
      while (!fertig) {
        const { value, done } = await leser.read(); if (done) break;
        x.zuletzt = Date.now(); buf += dec.decode(value, { stream: true }); let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const zeilen = buf.slice(0, i).split("\n"), daten = zeilen.find((z) => z.startsWith("data: ")), nr = zeilen.find((z) => z.startsWith("id: ")); buf = buf.slice(i + 2);
          if (fehl) { fehl = 0; warten?.(false); }
          if (!daten) continue;
          const ev = JSON.parse(daten.slice(6)); if (nr) n = +nr.slice(4);
          if (ev.type === "session") { l.sid = ev.session; l.lauf = ev.lauf || l.lauf; kam = true; seit = Date.now(); }
          onEv(ev); if (ev.type === "final" && !ev.depth) fertig = true;
        }
      }
      if (fertig) return "fertig";
    } catch (e) {
      if (signal?.aborted || e.endgueltig) throw e;
      if (!kam && Date.now() - seit > 25000) throw new Error(t("Flexano ist nicht erreichbar. Läuft der PC, und ist das WLAN an?"));
    } finally { LESER.delete(x); signal?.removeEventListener("abort", stopp); ab.abort(); }
    fehl++; warten?.(true);
    await Promise.race([schlaf(Math.min(10000, 400 * 2 ** fehl)), new Promise((r) => { addEventListener("online", r, { once: true }); signal?.addEventListener("abort", r, { once: true }); })]);
  }
}
/** Den Auftrag gibt es nicht mehr: Steht die Antwort inzwischen im Gespräch? */
async function antwortNachsehen(l) {
  const m = l.sid && !l.incog ? await api("GET", "/api/sessions/" + l.sid).catch(() => []) : [], a = m.at(-1), f = m.at(-2);
  if (a?.role === "assistant" && f?.role === "user" && (f.meta?.text ?? f.content).trim() === (l.frage || "").trim()) return { text: a.content, model: a.meta?.model, helpers: a.meta?.helpers };
  return { text: "⚠️ " + t("Flexano wurde zwischendurch beendet. Diese Antwort ist dabei verloren gegangen – frag am besten noch einmal.") };
}

// ---------------------------------------------------------------- Anzeige: Knöpfe, Warteschlange, offene Fragen
function laufKnoepfe() {
  $("stopBtn").style.display = LAUF ? "" : "none";
  $("sendBtn").style.display = !LAUF || $("input").value.trim() ? "" : "none";  // während Flexano arbeitet: erst wenn etwas dasteht
}
function laufUi() {
  laufKnoepfe(); queueDraw();
  if (LAUF) inputHint(t("Noch etwas ergänzen? Einfach schreiben – Flexano baut es ein …"), t("Noch etwas ergänzen …"));
  else inputHint(t("Schreib Flexano eine Nachricht …"), t("Nachricht an Flexano …"));
}
function queueDraw() {
  $("queued").innerHTML = (LAUF?.queue || []).map((q) => `<div class="${q.state === "done" ? "done" : ""}">${ic(q.state === "done" ? "circle-check" : q.state === "wait" ? "clock" : "loader-circle", "ic sm")}<span>${esc(q.text)}</span>
    <small class="muted">${{ sent: t("wird eingebaut …"), done: t("eingebaut"), wait: t("wird danach gesendet") }[q.state]}</small></div>`).join("");
}
const OFFEN = new Map();    // offene Erlaubnis- und Rückfragen: Karte (ap-…/q-…) → Meldung
/** Jede offene Frage muss zu sehen sein: im Gespräch, wenn es offen ist – sonst am Rand, egal auf welcher Seite du bist. */
function fragenZeigen() {
  for (const [id, ev] of OFFEN) {
    const alle = [...document.querySelectorAll(`#${CSS.escape(id)}, #v${CSS.escape(id)}`)], rand = alle.find((e) => e.closest("#qDock")), sonst = alle.some((e) => !e.closest("#qDock") && e.offsetParent);
    if (sonst) rand?.remove(); if (sonst || rand) continue;
    $("qDock").insertAdjacentHTML("beforeend", id.startsWith("ap-") ? approvalHtml(ev) : questionDock(ev));
    const g = SESSIONS.find((s) => s.id === ev.gespraech && s.source !== "subagent");  // zu welchem Gespräch gehört das?
    if (g) $("qDock").lastElementChild.insertAdjacentHTML("beforeend", `<button type="button" class="btn sm ghost zumchat" onclick="show('chat');if(SID!==${js(g.id)})openSession(${js(g.id)})">${ic("message-square", "ic sm")} <span>${esc(g.title)}</span></button>`);
  }
}
function frageOffen(id, ev, hinweis) {
  if (DONE_AP.has(id)) return;
  const neu = !OFFEN.has(id); OFFEN.set(id, ev);
  setTimeout(() => { const vorher = $("qDock").querySelector("#" + CSS.escape(id)); fragenZeigen(); if (hinweis && neu && !vorher && $("qDock").querySelector("#" + CSS.escape(id))) toast(hinweis); }, 400);
}
/** Beantwortet oder abgelaufen: überall wegräumen, auch in Gesprächen, die gerade nicht offen sind. */
function frageWeg(id) {
  DONE_AP.add(id); OFFEN.delete(id);
  for (const wo of [document, ...[...LAEUFE].map((l) => l.el)]) wo.querySelectorAll("#" + CSS.escape(id)).forEach((e) => e.remove());
  if (SECQ && id === "q-" + SECQ.id) secretClose(false);
}

// ---------------------------------------------------------------- Senden
async function nebenfrage(frage) {  // schnelle Antwort, wird nicht gespeichert, stört die laufende Arbeit nicht
  const d = document.createElement("div"), kopf = `<b>${t("Nebenfrage:")}</b> ${esc(frage)}`; d.className = "progress-msg say"; d.style.marginLeft = "auto"; d.innerHTML = `${kopf}<div class="small muted"><span class="spin"></span></div>`;
  $("msgs").appendChild(d); scroll();
  try { const r = await api("POST", "/api/chat/btw", { session_id: SID, message: frage }); d.innerHTML = `${kopf}<div class="md" style="margin-top:6px">${md(r.text)}</div><div class="small muted">${t("nicht gespeichert")} · ${esc(prettyModel(r.model))}</div>`; } catch (e) { d.remove(); }
  scroll(d);
}
/** Während Flexano arbeitet: Die Nachricht kommt in den laufenden Auftrag. Ist er schon zu weit, wird sie danach gesendet. */
async function nachreichen(l, text) {
  const q = { text, state: "sent" }; l.queue.push(q); queueDraw();
  for (let i = 0; i < 50 && !l.sid; i++) await schlaf(100);
  const r = await api("POST", "/api/chat/steer", { session_id: l.sid, message: text }).catch(() => ({ ok: false }));
  if (!r.ok && LAEUFE.has(l)) { q.state = "wait"; queueDraw(); }
  else if (!r.ok) send(text);
}
function feldLeeren() { $("input").value = ""; $("input").style.height = "auto"; }
async function send(override) {
  let text = (override ?? $("input").value).trim();
  cmdHide();
  const cm = text.match(/^\/([a-zäöü]+)(?:\s+([\s\S]*))?$/i);
  if (cm && !/^(btw|nebenbei|nf)$/i.test(cm[1]) && await runDashCmd(cm[1].toLowerCase(), (cm[2] || "").trim())) { feldLeeren(); return; }
  const btw = text.match(/^\/(btw|nebenbei|nf)\s+([\s\S]+)/i);
  if (btw) { feldLeeren(); return nebenfrage(btw[2]); }
  if (LAUF && text && (override !== undefined || !ATTACH.length)) { if (override === undefined) feldLeeren(); laufKnoepfe(); return nachreichen(LAUF, text); }
  if (LAUF) return text || ATTACH.length ? toast(t("Mit Anhang geht es erst, wenn Flexano hier fertig ist.")) : undefined;
  if (!text && !ATTACH.length) return;
  if (override === undefined && ATTACH.some((a) => a.uploading)) return toast(t("Moment – Anhang lädt noch hoch …"));
  if (override === undefined && MODE && MODES[MODE] && text) { const ex = modeExtra(); text = t(MODES[MODE][2]).replace(/: $/, ex + ": ") + text; setMode(MODE); }
  const anhang = override === undefined ? ATTACH : [], images = anhang.filter((a) => a.kind === "image"), files = anhang.filter((a) => a.kind !== "image" && a.path).map((a) => ({ path: a.path, name: a.name, kind: a.kind }));
  if (override === undefined) { ATTACH = []; drawAttach(); feldLeeren(); }
  addUser(text, images.map((i) => i.preview), files); const blase = $("msgs").lastElementChild, eintrag = CHATLOG.at(-1);
  if ($("chatTitle").textContent === t("Neues Gespräch") && text) $("chatTitle").textContent = text.split("\n")[0].slice(0, 60);
  const push = PUSHNEXT; if (push) { PUSHNEXT = false; drawPushBtn(); }
  const l = laufNeu(SID, text, { mit: SPEAK });
  LAUF = l; $("msgs").appendChild(l.el); laufUi(); scroll();
  await laufStarten(l, { message: text, session_id: SID, regler: +$("chatRegler").value, agent: $("chatAgent").value, incognito: INCOG, push, strength: curStrength(), files, project: PROJ || "",
    images: images.map((i) => ({ mime: i.mime, data: i.data })) }, () => {  // kam gar nicht an: Nichts soll verloren sein
    blase.remove(); CHATLOG = CHATLOG.filter((m) => m !== eintrag); if (!$("input").value) { $("input").value = text; $("input").dispatchEvent(new Event("input")); } ATTACH = [...anhang, ...ATTACH]; drawAttach();
  });
}
/** Auftrag von einer anderen Seite (Projekt bauen, GitHub, 3D …). Ein angefangener Text im Eingabefeld bleibt stehen; arbeitet Flexano dort gerade, kommt ein neues Gespräch. */
function chatAuftrag(text) { show("chat"); if (LAUF && !INCOG) newChat(); return send(text); }
function laufNeu(sid, frage, { mit = false, start = 0 } = {}) {
  const l = { sid, lauf: "", el: antwortNeu(), frage, queue: [], incog: INCOG, mit: mit ? new Mitleser() : null, body: null };
  workStart(l.el, start); LAEUFE.add(l); return l;
}
/** Auftrag losschicken (oder mit body = null an einen laufenden anhängen) und bis zur Antwort begleiten – auch wenn du inzwischen woanders bist. */
async function laufStarten(l, body, nichtAngekommen) {
  let fin = null; l.body = body;
  const warten = (an) => { l.el.classList.toggle("getrennt", an); if (an) workSet(l.el, t("Verbindung weg – Flexano arbeitet weiter. Ich hole den Rest gleich nach …")); };
  try {
    const wie = await stromLesen(l, body, (ev) => {
      if (ev.type === "session") laufSitzung(l, ev);
      handleEv(l, ev); l.mit?.ereignis(ev);
      if (ev.type === "final" && !ev.depth) fin = ev;
      if (ev.type === "model" && !ev.depth) setModel(l.el, ev.model, [], true);
    }, { warten });
    if (wie === "weg" && !body && !l.da) {  // war gerade eben fertig: Das Gespräch neu laden, dann steht die Antwort da
      ARBEITET.delete(l.sid); LAEUFE.delete(l); workEnd(l.el); l.el.remove();
      if (LAUF === l) { LAUF = null; laufUi(); if (SID === l.sid) openSession(l.sid, true); }
      return;
    }
    if (wie === "weg") fin = await antwortNachsehen(l);
  } catch (e) {
    fin = { text: "⚠️ " + e.message };
    if (!l.sid || !l.da) nichtAngekommen?.();
  }
  laufFertig(l, fin || { text: "" });
}
function laufSitzung(l, ev) {
  l.da = true;
  GELESEN.add(ev.lauf);
  if (LAUF === l && SID !== ev.session) { SID = ev.session; if (!l.incog) setTimeout(() => loadSessions().catch(() => {}), 1200); }  // neues Gespräch: gleich in der Liste zeigen
  if (LAUF === l) chatMerken();
}
/** Dieses Gespräch läuft schon (andere Seite, anderes Gerät oder vor dem Neuladen): mitlesen, von Anfang an. */
async function laufAnhaengen(sid, frageDa) {
  const l = laufNeu(sid, ""); LAUF = l; laufUi();
  if (frageDa) $("msgs").appendChild(l.el);
  l.beginn = (ev) => {
    l.beginn = null; l.frage = ev.frage || ""; if (ev.start) l.el._t0 = Math.min(Date.now(), ev.start * 1000);
    if (!frageDa && LAUF === l) { addUser(l.frage || (ev.bilder ? "📎" : "")); $("msgs").appendChild(l.el); scroll(l.el); }
  };
  await laufStarten(l, null);
}
function laufFertig(l, fin) {
  const el = l.el, offen = LAUF === l, sichtbar = offen && $("p-chat").classList.contains("on");
  LAEUFE.delete(l); if (offen) LAUF = null;
  if (l.weg) return workEnd(el);
  workEnd(el); el.classList.remove("getrennt");
  setAnswer(el, fin.text || ""); if (fin.model) setModel(el, fin.model, fin.helpers); else el.querySelector(".mdl").innerHTML = "";
  const tr = el.querySelector(".trace"); tr.querySelector(".spin")?.remove();
  if (tr.style.display !== "none") tr.querySelector(".sumtxt").textContent = t("Arbeitsschritte anzeigen ({n})", { n: tr.querySelectorAll(".ev").length });
  el.querySelector(".appr").innerHTML = "";
  el.querySelectorAll(".bwmini.live").forEach((x) => { x.classList.remove("live"); x.querySelector("span").textContent = "🌐 " + t("Browser"); });
  el.querySelectorAll(".checklist .it.run").forEach((x) => x.classList.remove("run"));
  // Was während der Arbeit geschrieben, aber nicht mehr eingebaut wurde → jetzt automatisch senden (nach „Stopp“ nur zurück ins Feld)
  const later = [...new Set([...(fin.pending || []), ...l.queue.filter((q) => q.state === "wait").map((q) => q.text)])].join("\n"), auto = later && !l.gestoppt && get("chat.autosend_queued") !== false;
  if (offen) laufUi();
  if (later && offen && auto) setTimeout(() => (SID === l.sid ? send(later) : laufWeiter(l, later)), 600);
  else if (later && offen) { $("input").value = [later, $("input").value].filter(Boolean).join("\n"); $("input").dispatchEvent(new Event("input")); }
  else if (later && l.sid) laufWeiter(l, later);
  if (later) l.mit?.stopp(); else if (l.mit) l.mit.ende(fin.text || ""); else if (SPEAK && sichtbar) speak(fin.text || "");
  if (l.sid) ARBEITET.delete(l.sid);
  scroll(el);
  loadSessions().then(() => {
    if (sichtbar || later || l.gestoppt || l.incog) return;
    const titel = SESSIONS.find((s) => s.id === l.sid)?.title || l.frage;
    toast("✅ " + t("Fertig: {titel}", { titel: titel.slice(0, 80) }), 9000, () => { show("chat"); if (SID !== l.sid) openSession(l.sid); });
  }).catch(() => {});
}
/** Nachgereichtes in einem Gespräch, das du gerade nicht offen hast. */
function laufWeiter(l, text) {
  const n = laufNeu(l.sid, text); n.incog = l.incog;
  laufStarten(n, { ...(l.body || { strength: curStrength() }), message: text, session_id: l.sid, images: [], files: [], push: false });
}
/** Du gehst in ein anderes Gespräch: Hier läuft es weiter, nur das Vorlesen hört auf. */
function laufVerlassen() { if (LAUF?.mit) { LAUF.mit.stopp(); LAUF.mit = null; } LAUF = null; setTimeout(fragenZeigen, 50); }
async function stopRun() {
  const l = LAUF; if (!l) return;
  stopSpeaking(); l.gestoppt = true; workSet(l.el, t("Hält an …"));
  for (let i = 0; i < 50 && !l.sid; i++) await schlaf(100);
  await api("POST", "/api/cancel", { session_id: l.sid }); toast(t("Gestoppt."));
}
/** Meldung an alle Seiten: In diesem Gespräch fängt Flexano an oder ist fertig. */
function arbeitetEv(ev) {
  if (ev.an) ARBEITET.add(ev.session); else ARBEITET.delete(ev.session);
  renderSessions();
  if (ev.an && ev.session === SID && !LAUF && !GELESEN.has(ev.lauf)) laufAnhaengen(SID, false);  // auf einem anderen Gerät hier weitergeschrieben
}
async function laufendeHolen() {
  const l = await api("GET", "/api/chat/laufend").catch(() => []); ARBEITET.clear(); l.forEach((x) => ARBEITET.add(x.session));
}

// ---------------------------------------------------------------- Was der Auftrag meldet
function handleEv(l, ev) {
  const el = l.el, pre = ev.depth ? `🤖${"›".repeat(ev.depth)} ` : "";
  const dazu = (wo, html) => { el.querySelector(wo).insertAdjacentHTML("beforeend", html); scroll(el); };
  workEv(el, ev);
  switch (ev.type) {
    case "session": l.beginn?.(ev); break;
    case "start": addEv(el, "", pre + "▶ " + t("Start"), `${t("Regler {n}:", { n: ev.level })} ${ev.level_text}${ev.strength_label ? " · " + t("Stärke {name}", { name: ev.strength_label }) : ""}${ev.worker?.length ? " · " + ev.worker[0] : ""}`); break;
    case "status": addEv(el, "", pre + "•", ev.text); break;
    case "plan": addEv(el, "", pre + "📋 " + t("Plan"), "\n" + ev.steps.map((s, i) => `${i + 1}. ${s.goal}`).join("\n"));
      if (!ev.depth && get("chat.checklist") !== false) {
        el.querySelector(".cl").innerHTML = `<div class="checklist"><div class="ch">${ic("list-checks", "ic sm")} <span class="cnt">${t("{a} von {b} erledigt", { a: 0, b: ev.steps.length })}</span><span class="bar2"><i style="width:0%"></i></span></div>
          ${ev.steps.map((s, i) => `<div class="it" data-i="${i}"><span class="st"></span><span class="tx">${esc(s.goal)}</span></div>`).join("")}</div>`; scroll(el);
      }
      break;
    case "step": if (!ev.depth) {
        const it = el.querySelector(`.checklist .it[data-i="${ev.index}"]`);
        if (it) {
          it.classList.remove("run"); if (ev.state === "start") it.classList.add("run"); else { it.classList.add(ev.ok ? "done" : "fail"); it.querySelector(".st").innerHTML = ic(ev.ok ? "check" : "x"); }
          const all = el.querySelectorAll(".checklist .it").length, dn = el.querySelectorAll(".checklist .it.done,.checklist .it.fail").length;
          el.querySelector(".checklist .cnt").textContent = t("{a} von {b} erledigt", { a: dn, b: all }); el.querySelector(".checklist .bar2 i").style.width = (dn / all) * 100 + "%";
        }
      }
      addEv(el, ev.state === "done" ? (ev.ok ? "ok" : "bad") : "", pre + (ev.state === "start" ? "→ " + t("Schritt {n}", { n: ev.index + 1 }) : (ev.ok ? "✓" : "✗") + " " + t("Schritt {n}", { n: ev.index + 1 })), ev.state === "start" ? ev.goal : (ev.result || "").slice(0, 300)); break;
    case "tool_call": addEv(el, "tool", pre + "🔧 " + ev.name, JSON.stringify(ev.args).slice(0, 400), TOOLTXT[ev.name]?.(ev.args || {}));
      if (ev.name === "browser" && !el.querySelector(".bwmini")) { el.querySelector(".imgs").insertAdjacentHTML("afterbegin", `<div class="bwmini live" onclick="show('browser')" title="${t("Live ansehen & eingreifen")}"><span>🌐 ${t("live")}</span><img alt=""></div>`); scroll(el); }
      break;
    case "tool_result": addEv(el, ev.error ? "bad" : "", pre + "↳", (ev.result || "").slice(0, 600)); break;
    case "delta": if (!ev.depth) liveAnswer(el, ev); break;
    case "thinking": addEv(el, "", pre + "💭", ev.text.slice(0, 600)); break;
    case "text": addEv(el, "", pre + "💬", ev.text.slice(0, 900));
      if (!ev.depth && get("chat.progress") !== "aus" && ev.text.trim().length > 25) dazu(".prog", `<div class="progress-msg say md">${md(ev.text.slice(0, 1200))}</div>`);
      break;
    case "progress": if (!ev.depth) dazu(".prog", `<div class="progress-msg ${ev.ok ? "" : "warn"}">${esc(ev.text)}</div>`); break;
    case "steer":
      if (ev.consumed) {
        (ev.texts || []).forEach((x) => { const q = l.queue.find((q) => q.text === x && q.state !== "done"); if (q) { q.state = "done"; setTimeout(() => { l.queue = l.queue.filter((y) => y !== q); if (LAUF === l) queueDraw(); }, 2500); } });
        dazu(".prog", `<div class="steer-msg">${ic("circle-check", "ic sm")} ${t("Deine Nachricht „{text}“ ist eingebaut.", { text: esc((ev.texts || []).join(" / ").slice(0, 80)) })}</div>`);
      } else (ev.texts || []).forEach((x) => { if (!l.queue.some((q) => q.text === x)) l.queue.push({ text: x, state: "sent" }); });  // auf einem anderen Gerät ergänzt
      if (LAUF === l) queueDraw();
      break;
    case "check": addEv(el, ev.ok ? "ok" : "bad", pre + (ev.ok ? "🔍 " + t("Prüfer: ok") : "🔍 " + t("Prüfer")), ev.ok ? "" : ev.problem); break;
    case "subagent": addEv(el, "", "🤖 " + t("Sub-Agent") + " " + (ev.agent || ""), ev.state === "start" ? ev.task : t("fertig:") + " " + (ev.result || "").slice(0, 200)); break;
    case "learned": addEv(el, "learn", "🧠 " + t("gelernt"), ev.text); break;
    case "warn": addEv(el, "warn", pre + "⚠️", ev.text); break;
    case "error": addEv(el, "bad", pre + "⚠️ " + t("Fehler"), ev.text); break;
    case "image": dazu(".imgs", `<img class="genimg" alt="${t("Bild")}" src="/api/file?path=${encodeURIComponent(ev.path)}">`); break;
    case "question": {
      const id = "q-" + ev.id; if (DONE_AP.has(id)) break;
      frageOffen(id, ev);
      if (!ev.secret) { dazu(".appr", questionHtml(ev)); break; }
      if (el.offsetParent) openSecretBox(ev);
      dazu(".prog", `<div class="steer-msg" id="${id}">${ic("lock-keyhole", "ic sm")} ${t("Flexano braucht „{name}“ – unten sicher eingeben.", { name: esc(ev.secret.name) })}</div>`); break;
    }
    case "approval": if (!DONE_AP.has("ap-" + ev.id)) { frageOffen("ap-" + ev.id, ev); dazu(".appr", approvalHtml(ev)); } break;
    case "approval_done": frageWeg("ap-" + ev.id); break;
    case "question_done": frageWeg("q-" + ev.id); break;
    case "show": if (!el.querySelector(`[onclick="openShow('${ev.item.id}')"]`)) dazu(".imgs", showCardHtml(ev.item)); break;
    case "extras": applyExtras(ev.status); break;
  }
}
