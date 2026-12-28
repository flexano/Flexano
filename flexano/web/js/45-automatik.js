// ================================================================ AUTOMATIK: Zeitplan, Erinnerungen, Auslöser
let JOBS = [], TRIGS = [], JOBEDIT = "", TRIGEDIT = "", JPT = 0;
const delLabel = (v) => (DELIVER.find((d) => d[0] === (v || "dashboard")) || [v, v])[1];

async function loadAuto() {
  await refresh();
  loadHelper().catch(() => {});
  await Promise.all([loadJobs(), loadTriggers()]);
  $("nightForm").innerHTML = fields("nightshift.") + `<p class="small muted">${t("Zuletzt:")} ${esc(get("nightshift.last_run") || t("noch nie"))}</p>`;
  loadSleepDiary();
}

// Was unter dem Namen steht: läuft gerade, wird nachgeholt, hat nicht geklappt, letztes Ergebnis
function autoState(x, when) {
  const chat = x.last_sid ? ` <a href="#chat" onclick="event.preventDefault();show('chat');openSession(${js(x.last_sid)})">${t("Gespräch öffnen")}</a>` : "";
  let out = "";
  if (x.laeuft) out += `<div class="small" style="margin-top:4px"><span class="spin"></span> ${t("läuft gerade …")}</div>`;
  if (x.nachholen) out += `<div class="small" style="margin-top:4px;color:var(--warn)">⏳ ${t("Ging gerade nicht, neuer Versuch um {zeit}", { zeit: fmtTime(x.nachholen) })}: ${esc(x.last_error || "")}</div>`;
  else if (x.last_error) out += `<div class="small" style="margin-top:4px;color:var(--bad)">⚠️ ${esc(x.last_error)}${chat}</div>`;
  if (when && !x.last_error && x.last_result) out += `<div class="small muted res">${t("Zuletzt {wann}:", { wann: fmtTime(when) })} ${esc(x.last_result.slice(0, 400))}</div>${chat ? `<div class="small">${chat}</div>` : ""}`;
  return out;
}

// ---------------- Zeitplan
async function loadJobs() {
  JOBS = await api("GET", "/api/jobs");
  const done = JOBS.filter((j) => !j.enabled && !j.nachholen && !j.laeuft && /^(at|am|um) /i.test(j.schedule) && j.last_run), now = JOBS.filter((j) => !done.includes(j));
  now.sort((a, b) => (b.enabled - a.enabled) || (a.next_run || 9e12) - (b.next_run || 9e12));
  $("jobList").innerHTML = (now.map(jobRow).join("") || `<p class="muted small" style="margin:12px 0">${t("Noch nichts geplant.")}</p>`)
    + (done.length ? `<details class="arow"><summary class="small muted" style="cursor:pointer">${t("Erledigt ({n})", { n: done.length })}</summary>${done.map(jobRow).join("")}<button class="btn sm" style="margin-top:8px" onclick="jobsClear()">${t("Erledigte entfernen")}</button></details>` : "");
}
function jobRow(j) {
  const once = /^(at|am|um) /i.test(j.schedule);
  return `<div class="arow ${j.enabled ? "" : "off"}"><div class="arow-h"><label class="switch" title="${j.enabled ? t("Ausschalten") : t("Einschalten")}"><input type="checkbox" ${j.enabled ? "checked" : ""} onchange="jobOn(${js(j.id)},this)"><i></i></label>
    <div class="arow-t"><b>${j.remind ? "⏰ " : ""}${esc(j.name)}</b>
      <div class="small muted">${esc(j.plan)}${j.enabled && !once ? ` · ${t("nächster Lauf")}: ${fmtTime(j.next_run)}` : ""} · → ${esc(delLabel(j.deliver))}${j.agent ? ` · 🤖 ${esc(j.agent)}` : ""}${j.only_changes ? ` · 🔔 ${t("nur bei Änderungen")}` : ""}</div>
      ${j.prompt !== j.name ? `<div class="small" style="margin-top:4px">${esc(j.prompt.slice(0, 220))}${j.prompt.length > 220 ? " …" : ""}</div>` : ""}${j.remind ? "" : autoState(j, j.last_run)}</div>
    <div class="arow-b"><button class="btn sm" onclick="runJob(${js(j.id)})">▶ ${t("Jetzt")}</button><button class="btn sm" onclick="jobForm(${js(j.id)})">${t("Ändern")}</button><button class="btn sm bad" title="${t("Löschen")}" onclick="delJob(${js(j.id)})">✕</button></div></div></div>`;
}
async function jobOn(id, box) { try { await api("POST", "/api/jobs", { id, enabled: box.checked }); } catch (e) { box.checked = !box.checked; } loadJobs(); }
async function jobsClear() {
  const done = JOBS.filter((j) => !j.enabled && !j.nachholen && !j.laeuft && /^(at|am|um) /i.test(j.schedule) && j.last_run);
  if (!await fxConfirm(t("{n} erledigte Aufgaben entfernen?", { n: done.length }), { ok: t("Entfernen") })) return;
  for (const j of done) await api("DELETE", "/api/jobs/" + j.id);
  loadJobs();
}
// Formular: ohne Angabe = neu, mit ID = ändern, null = schließen
function jobForm(id = "") {
  const j = id ? JOBS.find((x) => x.id === id) : null, open = id !== null;
  JOBEDIT = j ? j.id : "";
  $("jobForm").classList.toggle("hide", !open); $("jobNew").classList.toggle("hide", open);
  if (!open) return;
  $("jobFormTitle").textContent = j ? t("Aufgabe ändern") : t("Neue Aufgabe"); $("jobSave").textContent = j ? t("Speichern") : t("Anlegen"); $("jobPresetBtn").classList.toggle("hide", !!j);
  $("jName").value = j?.name || ""; $("jSched").value = j ? (/^(at|am|um) /i.test(j.schedule) ? j.schedule.replace(/^(at|am|um) /i, "") : j.plan) : ""; $("jSched").dataset.was = $("jSched").value;
  $("jPrompt").value = j?.prompt || ""; $("jDeliver").value = j?.deliver || "dashboard"; $("jAgent").value = j?.agent || ""; $("jOnly").checked = !!j?.only_changes; $("jRemind").checked = !!j?.remind;
  jobUi(); jobPreview(); $("jobForm").scrollIntoView({ block: "nearest", behavior: "smooth" }); $("jPrompt").focus();
}
function jobUi() {
  const r = $("jRemind").checked;
  document.querySelectorAll("#jobForm .jki").forEach((e) => e.classList.toggle("hide", r || (e.id === "jobPresetBtn" && !!JOBEDIT)));
  $("jPromptLabel").textContent = r ? t("Text der Erinnerung") : t("Was soll Flexano tun?");
  $("jPrompt").placeholder = r ? t("Zeit für deine Tabletten! 💊") : t("Wetter für heute, meine offenen Aufgaben und die 3 wichtigsten Nachrichten – kurz zusammengefasst.");
}
// Beim Tippen zeigen, was Flexano versteht
const jobPreview = () => planPreview("jSched", "jPlan");
function planPreview(inp, msg) {
  clearTimeout(JPT);
  const v = $(inp).value.trim(), out = $(msg); out.style.color = "";
  if (!v) { out.textContent = t("Zum Beispiel: „jeden Montag 18:30“, „werktags um 7“, „alle 30 Minuten“, „morgen um 9“"); return; }
  JPT = setTimeout(async () => {
    const r = await api("GET", "/api/jobs/plan?text=" + encodeURIComponent(v)).catch(() => null);
    if (!r || $(inp).value.trim() !== v) return;
    out.textContent = r.ok ? `✓ ${r.plan} · ${t("nächster Lauf")}: ${fmtTime(r.next_run)}` : r.plan ? t("Dieser Zeitpunkt ist schon vorbei.") : t("Das verstehe ich noch nicht. Zum Beispiel: „täglich um 8“ oder „morgen um 9“");
    out.style.color = r.ok ? "var(--ok)" : "var(--warn)";
  }, 300);
}
function jobPreset() { $("jRemind").checked = false; jobUi(); $("jName").value = t("Morgen-Briefing"); $("jSched").value = t("täglich um 7"); $("jPrompt").value = t("Erstelle mein Morgen-Briefing: Wetter heute für meinen Ort, meine offenen Aufgaben von der Aufgabenliste, und die 3 wichtigsten Nachrichten des Tages (Deutschland/Technik). Kurz und freundlich."); jobPreview(); }
async function saveJob() {
  const prompt = $("jPrompt").value.trim(), remind = $("jRemind").checked;
  const body = { name: $("jName").value.trim() || prompt.split("\n")[0].slice(0, 60) || t("Aufgabe"), prompt, deliver: $("jDeliver").value, remind, agent: remind ? "" : $("jAgent").value, only_changes: !remind && $("jOnly").checked };
  if (JOBEDIT) body.id = JOBEDIT;
  if (!JOBEDIT || $("jSched").value !== $("jSched").dataset.was) body.schedule = $("jSched").value;
  await api("POST", "/api/jobs", body);
  toast(JOBEDIT ? t("Gespeichert") : t("Aufgabe angelegt")); jobForm(null); loadJobs();
}
async function runJob(id) { await api("POST", `/api/jobs/${id}/run`); toast(t("Läuft im Hintergrund – Ergebnis kommt als Meldung")); if ($("p-auto").classList.contains("on")) setTimeout(loadJobs, 600); }
async function delJob(id) { if (await fxConfirm(t("Löschen?"), { danger: true, ok: t("Ja") })) { await api("DELETE", "/api/jobs/" + id); if (JOBEDIT === id) jobForm(null); loadJobs(); } }

// ---------------- Erinnerung: bleibt stehen, bis du sie wegklickst
function reminderCard(ev) {
  document.getElementById("er-" + ev.ref)?.remove();
  $("qDock").insertAdjacentHTML("beforeend", `<div class="question" id="er-${esc(ev.ref)}"><b>${esc(ev.name)}</b><div style="white-space:pre-wrap;margin:4px 0 10px">${esc(ev.text)}</div>
    <div class="row"><button class="btn sm pri" onclick="this.closest('.question').remove()">${t("Erledigt")}</button><button class="btn sm" onclick="reminderLater(${js(ev.ref)},10,this)">${t("In 10 Minuten nochmal")}</button><button class="btn sm" onclick="reminderLater(${js(ev.ref)},60,this)">${t("In 1 Stunde")}</button></div></div>`);
}
async function reminderLater(id, minuten, btn) {
  const r = await api("POST", `/api/jobs/${id}/spaeter`, { minuten }); btn.closest(".question").remove();
  toast("⏰ " + t("Ich erinnere dich um {zeit} noch einmal", { zeit: new Date(r.ts * 1000).toLocaleTimeString(LOC, { timeStyle: "short" }) }));
  if ($("p-auto").classList.contains("on")) loadJobs();
}
function jobDone(ev) {
  if (ev.art === "erinnerung") reminderCard(ev);
  else toast(`${ev.name}: ${ev.text.slice(0, 300)}`, 20000, ev.session ? () => { show("chat"); openSession(ev.session); } : null);
  loadSessions();
  if ($("p-auto").classList.contains("on")) { loadJobs(); loadTriggers(); }
}

// ---------------- Auslöser
async function loadTriggers() {
  TRIGS = await api("GET", "/api/triggers");
  $("trigList").innerHTML = TRIGS.map(trigRow).join("") || `<p class="muted small" style="margin:12px 0">${t("Noch keine Auslöser.")}</p>`;
  const old = S.secrets.webhook_secret?.set;
  $("whOld").classList.toggle("hide", !old);
  if (old) $("whOld").innerHTML = `🔗 ${t("Es gibt noch ein gemeinsames Webhook-Geheimwort aus einer früheren Version. Adressen damit gehen weiter. Benutzt du keine mehr, kannst du es löschen – jeder Webhook hat inzwischen sein eigenes.")} <button class="btn sm" style="margin-top:8px" onclick="setSecret('webhook_secret','').then(refresh).then(loadTriggers)">${t("Löschen")}</button>`;
}
function trigRow(x) {
  const c = x.config, what = { folder: `📁 ${t("Neue Datei in")} ${esc(c.path)}${c.pattern ? ` (${esc(c.pattern)})` : ""}`, web: `🌐 <a href="${esc(c.url)}" target="_blank" rel="noopener">${esc((c.url || "").replace(/^https?:\/\//, "").slice(0, 80))}</a> ${c.contains ? t("wartet auf „{text}“", { text: esc(c.contains) }) : t("ändert sich")}`, webhook: `🔗 ${t("Aufruf von außen")}` }[x.type] || esc(x.type);
  return `<div class="arow ${x.enabled ? "" : "off"}"><div class="arow-h"><label class="switch" title="${x.enabled ? t("Ausschalten") : t("Einschalten")}"><input type="checkbox" ${x.enabled ? "checked" : ""} onchange="trigOn(${js(x.id)},this)"><i></i></label>
    <div class="arow-t"><b>${esc(x.name)}</b><div class="small muted">${what} · → ${esc(delLabel(x.deliver))}${x.last_fired ? ` · ${t("zuletzt ausgelöst {wann}", { wann: fmtTime(x.last_fired) })}` : ""}</div>
      <div class="small" style="margin-top:4px">${esc(x.prompt.slice(0, 220))}${x.prompt.length > 220 ? " …" : ""}</div>
      ${x.hook ? `<code class="url">${esc(x.hook)}</code><div class="row" style="margin-top:6px"><button class="btn sm" onclick="copyText(${js(x.hook)})">${ic("copy", "ic sm")} ${t("Adresse kopieren")}</button><button class="btn sm ghost" onclick="trigSecret(${js(x.id)})">${t("Neues Geheimwort")}</button></div>${x.nur_hier ? `<div class="small muted" style="margin-top:6px">${t("Geht so nur auf diesem PC. Für andere Geräte im WLAN schalte „Fernzugriff“ ein, dann steht hier die passende Adresse.")} <a href="#remote" onclick="event.preventDefault();show('remote')">${t("Fernzugriff öffnen")}</a></div>` : ""}` : ""}${autoState(x, x.last_fired)}</div>
    <div class="arow-b"><button class="btn sm" onclick="trigCheck(${js(x.id)},this)">${x.type === "webhook" ? t("Testen") : t("Jetzt prüfen")}</button><button class="btn sm" onclick="trigForm(${js(x.id)})">${t("Ändern")}</button><button class="btn sm bad" title="${t("Löschen")}" onclick="delTrigger(${js(x.id)})">✕</button></div></div></div>`;
}
async function trigOn(id, box) { try { await api("POST", "/api/triggers", { id, enabled: box.checked }); } catch (e) { box.checked = !box.checked; } loadTriggers(); }
async function trigCheck(id, btn) { btn.disabled = true; try { toast((await api("POST", `/api/triggers/${id}/pruefen`)).msg, 8000); } finally { btn.disabled = false; loadTriggers(); } }
async function trigSecret(id) {
  if (!await fxConfirm(t("Neues Geheimwort erzeugen? Die alte Adresse geht dann nicht mehr."), { ok: t("Erzeugen") })) return;
  await api("POST", "/api/triggers", { id, config: {}, neues_geheimwort: true }); loadTriggers();
}
function trigForm(id = "") {
  const x = id ? TRIGS.find((y) => y.id === id) : null, open = id !== null, c = x?.config || {};
  TRIGEDIT = x ? x.id : "";
  $("trigForm").classList.toggle("hide", !open); $("trigNew").classList.toggle("hide", open);
  if (!open) return;
  $("trigFormTitle").textContent = x ? t("Auslöser ändern") : t("Neuer Auslöser"); $("trigSave").textContent = x ? t("Speichern") : t("Anlegen");
  $("tType").value = x?.type || "folder"; $("tType").disabled = !!x; $("tName").value = x?.name || ""; $("tPrompt").value = x?.prompt || ""; $("tDeliver").value = x?.deliver || "dashboard";
  $("tPath").value = c.path || "~/Downloads"; $("tPattern").value = c.pattern || ""; $("tUrl").value = c.url || ""; $("tContains").value = c.contains || ""; $("tInterval").value = x?.type === "web" ? Math.round((c.interval || 1800) / 60) : 30;
  tFields(); $("trigForm").scrollIntoView({ block: "nearest", behavior: "smooth" });
}
function tFields() { const v = $("tType").value; document.querySelectorAll(".tf").forEach((e) => e.classList.toggle("hide", !e.classList.contains("tf-" + v))); }
async function saveTrigger() {
  const type = $("tType").value, prompt = $("tPrompt").value.trim(), config = {};
  if (type === "folder") { config.path = $("tPath").value; config.pattern = $("tPattern").value; }
  if (type === "web") { config.url = $("tUrl").value; config.contains = $("tContains").value; config.interval = Math.max(1, +$("tInterval").value || 30) * 60; }
  await api("POST", "/api/triggers", { ...(TRIGEDIT ? { id: TRIGEDIT } : {}), type, name: $("tName").value.trim() || prompt.split("\n")[0].slice(0, 60) || t("Auslöser"), prompt, deliver: $("tDeliver").value, config });
  toast(TRIGEDIT ? t("Gespeichert") : t("Auslöser angelegt")); trigForm(null); loadTriggers();
}
async function delTrigger(id) { if (await fxConfirm(t("Löschen?"), { danger: true, ok: t("Ja") })) { await api("DELETE", "/api/triggers/" + id); if (TRIGEDIT === id) trigForm(null); loadTriggers(); } }
