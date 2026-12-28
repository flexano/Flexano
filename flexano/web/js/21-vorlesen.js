// Flexano Dashboard – Teil: Vorlesen (mit der Stimme des Browsers, der Android-App oder einer Stimme vom Server)
// Längeres in Stücken: Das erste ist sofort zu hören, das nächste wird geholt, kurz bevor das davor zu Ende ist.
// Wird die Antwort gerade erst geschrieben, liest der Mitleser schon die fertigen Sätze vor.

const NATIVE_TTS = window.FlexanoTTS || null;  // nur in der Flexano-App (Android-Sprachausgabe)
const stimmwahl = () => VOPT?.settings || get("voice") || {};
const tempo = () => 1 + (parseInt(stimmwahl().rate, 10) || 0) / 100;  // „+15%“ → 1,15
let VSAYING = "", VSPEAKING = false, SAY_DONE = null, VAUDIO = null, VLEISE = false, VORLESER = null, VSTILL = 0, VTONWARN = false;
let VPLAY = null, VPHIST = [], VCOUP = 0.15, VCOUP_NOW = 0, VSAY_T0 = 0;
function playRms() { if (!VPLAY) return 0; const b = new Float32Array(VPLAY.fftSize); VPLAY.getFloatTimeDomainData(b); let r = 0; for (const x of b) r += x * x; return Math.sqrt(r / b.length); }

/** So, wie man es vorlesen würde: ohne Zeichen, Bilder, lange Adressen und Emojis, mit einer Pause nach jeder Zeile (wie voice.fuers_ohr auf dem Server). */
function forEar(text) {
  return String(text || "").replace(/```[\s\S]*?(```|$)/g, "\n" + t("Den Code siehst du im Chat.") + "\n")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/(?:www\.)?([\w-]+(?:\.[\w-]+)+)(?:[/?#:]\S*?)?(?=[.,;:!?)\]>"“”]*(?:\s|$))/g, "$1")
    .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}\u{2190}-\u{21FF}\u{2300}-\u{23FF}]/gu, "")
    .split("\n").map((z) => {
      z = z.trim();
      if (/^[|\s:=_*-]*$/.test(z)) return "";  // leer oder nur eine Trennlinie
      if (z.startsWith("|") || z.split("|").length > 2) z = z.split("|").map((c) => c.trim()).filter(Boolean).join(", ");
      z = z.replace(/^(#{1,6}\s+|[-*+•]\s+|>\s?)+/, "").replace(/[*`~#]+/g, "").replace(/_+/g, " ").replace(/\s+/g, " ").replace(/ ([.,!?;:])/g, "$1").trim();
      return z && !/[.!?:;,…]$/.test(z) ? z + "." : z;
    }).filter(Boolean).join(" ");
}
/** Bis wohin lässt sich das schon vorlesen? Nur ganze Sätze und Zeilen, keine halben Code-Blöcke. 0 = noch nichts. */
function satzEnde(s, mindestens = 1) {
  if (s.split("```").length % 2 === 0) s = s.slice(0, s.lastIndexOf("```"));
  let bis = 0;
  for (const m of s.matchAll(/[.!?…:]["“”)*_]*\s+|\n+/g)) {
    if (m[0][0] === "." && /(^|[\s(])(\d{1,3}|[a-zäöü]|ca|bzw|usw|evtl|ggf|inkl|vgl|nr|dr|prof|st|mr|mrs)$/i.test(s.slice(0, m.index))) continue;  // „am 3. Mai“, „z. B.“
    bis = m.index + m[0].length;
  }
  return bis >= mindestens ? bis : 0;
}
/** Wo geht es in `text` weiter, wenn `schon` bereits vorgelesen ist? Zeichensetzung und Formatierung zählen nicht. -1 = das ist ein anderer Text. */
function weiterAb(text, schon) {
  if (text.startsWith(schon)) return schon.length;
  const zeichen = /[\p{L}\p{N}]/u, soll = [...schon].filter((c) => zeichen.test(c)); let i = 0, k = 0;
  for (; i < text.length && k < soll.length; i++) if (zeichen.test(text[i])) { if (text[i] !== soll[k]) return -1; k++; }
  if (k < soll.length) return -1;
  while (i < text.length && !/[\s\p{L}\p{N}]/u.test(text[i])) i++;  // das Satzzeichen gehört noch dazu
  return i;
}

class Vorleser {
  /** here: die Stimme auf diesem PC (Live-Steuerung). Sie läuft durch den Browser, deshalb kann er sie aus dem Mikrofon herausrechnen. */
  constructor({ here = false, beginn = null, warten = null } = {}) {
    Object.assign(this, { here, beginn, warten, text: "", pos: 0, fertig: false, aus: false, naechstes: null, wecker: null, dazwischen: "", stuecke: 0, vorher: "" });
    this.eng = here ? "hier" : stimmwahl().tts || "browser";
    this.zuEnde = this.lauf();
  }
  dazu(stueck) { this.text += stueck; this.wach(); }
  /** Das Bisherige war doch nicht die Antwort. Was gerade gesprochen wird, spricht Flexano noch zu Ende. */
  neu(text = "") { this.pos = Math.max(0, weiterAb(text, this.text.slice(0, this.pos))); this.text = text; this.naechstes = null; this.wach(); }
  /** Mehr kommt nicht: den Rest vorlesen. */
  ende(text) { this.neu(text); this.fertig = true; this.wach(); return this.zuEnde; }
  stopp() { this.aus = true; this.wach(); }
  wach() { const w = this.wecker; this.wecker = null; w?.(); }

  async lauf() {
    await null;
    while (!this.aus) {
      const st = this.naechstes || this.hol(); this.naechstes = null;
      if (!st) {
        if (this.fertig) break;
        if (this.stuecke) this.warten?.();
        await new Promise((r) => { this.wecker = r; }); continue;
      }
      if (this.eng !== "browser") { st.url = await st.ton; if (this.aus) break; }
      this.beginn?.(); VSAYING = (this.vorher + " " + st.text).slice(-1500); this.vorher = st.text;
      await (st.url?.adresse ? this.spiele(st.url.adresse) : this.browser(st));
      this.stuecke++; if (VORLESER === this) VSPEAKING = false;
    }
    if (VORLESER === this) VORLESER = null;
  }
  /** Das nächste Stück herausnehmen und gleich den Ton dafür bestellen */
  hol() {
    if (this.dazwischen) { const text = this.dazwischen; this.dazwischen = ""; return this.bestellt(text); }
    const rest = this.text.slice(this.pos), code = rest.match(/^\s*```[\s\S]*?```/), max = this.pos ? 1200 : 240;
    let n = code ? code[0].length : this.fertig ? rest.length : satzEnde(rest, this.pos ? 40 : 12);
    if (n > max && !code) n = satzEnde(rest.slice(0, max), 12) || rest.lastIndexOf(" ", max) + 1 || max;
    if (!n) return null;
    const text = rest.slice(0, n); this.pos += n;
    return /[\p{L}\p{N}]/u.test(forEar(text)) ? this.bestellt(text) : this.hol();
  }
  bestellt(text) { return { text, ton: this.eng === "browser" ? null : this.ton(text).catch((e) => ({ fehler: e.message })) }; }
  async ton(text) {
    const r = await fetch(this.here ? "/api/live/vorlesen" : "/api/voice/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    return { adresse: URL.createObjectURL(await r.blob()) };
  }
  async browser(st) {
    if (st.url?.fehler) { toast(t("Stimme: {fehler} – nehme Browser-Stimme", { fehler: st.url.fehler })); this.eng = "browser"; }
    const text = forEar(st.text), sprache = get("voice.language") || LANG;
    VSPEAKING = true; VPLAY = null; if (!this.stuecke) { VECHO = 0; VSAY_T0 = performance.now(); }
    if (NATIVE_TTS && await nativeSay(text, sprache)) return;
    await new Promise((res) => {
      const u = new SpeechSynthesisUtterance(text), da = speechSynthesis.getVoices(), wahl = stimmwahl().voice_browser;
      const stimme = da.find((x) => x.name === wahl) || da.find((x) => x.lang?.startsWith(sprache)); if (stimme) u.voice = stimme;
      u.lang = sprache; u.rate = tempo(); SAY_DONE = res; u.onend = u.onerror = () => { if (SAY_DONE === res) SAY_DONE = null; res(); };
      speechSynthesis.cancel(); speechSynthesis.speak(u);
    });
  }
  async spiele(url) {
    const ac = this.here ? LVMICS?.ear?.ac : VCTX, a = VAUDIO = new Audio(url); a.volume = VLEISE ? 0.2 : 1; VPLAY = null;
    a.playbackRate = this.eng === "edge" ? 1 : tempo();  // Edge spricht von sich aus schon in diesem Tempo
    if (!this.stuecke) { VPHIST = []; VCOUP_NOW = 0; VECHO = 0; VSAY_T0 = performance.now(); }
    if (ac && ac.state !== "closed") {  // Wiedergabe durch das Mikro-Audiosystem leiten → Flexano kann mithören
      try { const node = ac.createMediaElementSource(a); VPLAY = ac.createAnalyser(); VPLAY.fftSize = 1024; node.connect(VPLAY); VPLAY.connect(ac.destination); } catch (e) { VPLAY = null; }
    }
    VSPEAKING = true;
    await new Promise((res) => {
      SAY_DONE = res; a.onended = a.onerror = () => { if (SAY_DONE === res) SAY_DONE = null; res(); };
      a.ontimeupdate = () => { if (!this.naechstes && !((a.duration - a.currentTime) / a.playbackRate > 5)) this.naechstes = this.hol(); };
      a.play().catch((e) => {
        if (e.name === "NotAllowedError") { this.stopp(); if (!VTONWARN) { VTONWARN = true; toast(t("Der Browser spielt Ton erst ab, wenn du einmal auf die Seite getippt hast."), 7000); } }
        a.onerror();
      });
    });
    if (VCOUP_NOW) VCOUP = VCOUP * 0.7 + VCOUP_NOW * 0.3;
    URL.revokeObjectURL(url);
  }
}
function nativeSay(text, sprache) {
  return new Promise((res) => {
    let ok = false;
    const fin = () => { if (SAY_DONE === fin) SAY_DONE = null; window.__fpTtsDone = null; res(true); };
    try { ok = NATIVE_TTS.speak(text.slice(0, 3900), sprache); } catch (e) { ok = false; }
    if (!ok) return res(false);
    SAY_DONE = window.__fpTtsDone = fin; setTimeout(fin, 180000);
  });
}
function sayOff() {
  VORLESER?.stopp(); VORLESER = null;
  try { VAUDIO?.pause(); } catch (e) {} try { speechSynthesis.cancel(); NATIVE_TTS?.stop(); } catch (e) {}
  VSPEAKING = false; const f = SAY_DONE; SAY_DONE = null; f?.();
}
/** Sei still! (Du hast unterbrochen oder angehalten – der Rest der Antwort wird dann auch nicht mehr vorgelesen.) */
function stopSpeaking() { VSTILL++; sayOff(); }
function duck(on) { VLEISE = on; try { if (VAUDIO) VAUDIO.volume = on ? 0.2 : 1; } catch (e) {} }
/** Vorlesen und warten, bis es gesagt ist. Von selbst höchstens etwa drei Minuten lang, der Vorlese-Knopf liest alles (ganz). */
async function say(text, { here = false, ganz = false } = {}) {
  sayOff(); text = String(text || ""); if (!text.trim()) return;
  if (!ganz && text.length > 3000) text = text.slice(0, satzEnde(text.slice(0, 3000), 500) || 3000) + "\n\n" + t("Den Rest liest du am besten selbst.");
  return (VORLESER = new Vorleser({ here })).ende(text);
}
function speak(text, opt) { if (!VOPT) api("GET", "/api/voice/options").then((o) => { VOPT = o; say(text, opt); }); else say(text, opt); }

/** Liest eine Antwort vor, während sie noch geschrieben wird. Bekommt alle Ereignisse des Auftrags. */
class Mitleser {
  constructor(opt = {}) { this.opt = opt; this.still = VSTILL; this.v = null; this.lang = 0; }
  ereignis(ev) {
    if (ev.depth) return;
    if (ev.type === "steer" && ev.consumed) { this.still = VSTILL; this.v = null; }  // dein Zuruf ist eingebaut: Ab jetzt ist es eine neue Antwort
    if (ev.type === "check" && ev.ok === false && ev.index === -1 && this.v?.pos) this.v.dazwischen = t("Moment, ich korrigiere mich.");
    if (ev.type !== "delta" || this.still !== VSTILL) return;
    if (!this.v) { if (ev.reset && !ev.text) return; sayOff(); this.v = VORLESER = new Vorleser(this.opt); this.lang = 0; }
    this.lang = ev.reset ? (ev.text || "").length : this.lang + ev.text.length;
    if (ev.reset) this.v.neu(ev.text || ""); else if (this.lang < 3000) this.v.dazu(ev.text);
  }
  /** Die Antwort steht: den Rest vorlesen. Hast du unterbrochen, bleibt es still. */
  async ende(text) {
    if (this.still !== VSTILL) return;
    const v = this.v; this.v = null;
    if (!v) return say(text);
    if (text.length > 3000) text = text.slice(0, satzEnde(text.slice(0, 3000), 500) || 3000) + "\n\n" + t("Den Rest liest du am besten selbst.");
    if (!v.aus) return v.ende(text);
    const ab = weiterAb(text, v.text.slice(0, v.pos));  // zwischendurch kam eine Rückfrage: nur noch vorlesen, was fehlt
    return say(ab > 0 ? text.slice(ab) : text);
  }
  stopp() { if (this.v && this.v === VORLESER) sayOff(); this.v = null; }
}
