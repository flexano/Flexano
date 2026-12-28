"""Vorlesen im Browser (web/js/21-vorlesen.js): Stücke, Mitlesen beim Schreiben, Unterbrechen, Rückfragen. Läuft mit Node, wenn es da ist."""
import json
import shutil
import subprocess

import pytest

from flexano.oberflaeche import WEB
from test_sprache import BEISPIELE

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node ist nicht da")

VORSPANN = r"""
let VOPT = { settings: { tts: "browser" } }, LANG = "de", VCTX = null, LVMICS = null, VECHO = 0, DAUER = 4, SEKUNDEN = 20, KAPUTT = false, VERBOTEN = false;
const window = globalThis, GESAGT = [], TOASTS = [], GEHOLT = [], get = () => undefined, toast = (x) => TOASTS.push(x), api = async () => VOPT;
const t = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v?.[k] ?? "");
const warte = (ms) => new Promise((r) => setTimeout(r, ms));
class SpeechSynthesisUtterance { constructor(x) { this.text = x; } }
const speechSynthesis = { getVoices: () => [], cancel() { clearTimeout(this.z); const u = this.u; this.u = null; u?.onerror?.(); },
  speak(u) { this.u = u; GESAGT.push(u.text); this.z = setTimeout(() => { if (this.u === u) { this.u = null; u.onend(); } }, DAUER); } };
globalThis.fetch = async (adresse, o) => { const { text } = JSON.parse(o.body); GEHOLT.push(text); await warte(2); return KAPUTT ? { ok: false, status: 400, json: async () => ({ detail: "Limit" }) } : { ok: true, blob: async () => text }; };
URL.createObjectURL = (b) => "ton:" + b; URL.revokeObjectURL = () => {};
class Audio {  // spielt in Zeitraffer: 1 Sekunde Ton = 1 ms
  constructor(u) { this.u = u; this.currentTime = 0; this.duration = SEKUNDEN; }
  async play() { if (VERBOTEN) throw Object.assign(new Error("nein"), { name: "NotAllowedError" }); GESAGT.push("♪ " + this.u.slice(4)); this.z = setInterval(() => { this.currentTime++; this.ontimeupdate?.(); if (this.currentTime >= this.duration) { this.pause(); this.onended?.(); } }, 1); }
  pause() { clearInterval(this.z); }
}
const delta = (text, reset) => ({ type: "delta", text, ...(reset ? { reset: true } : {}) });
"""


def js(code):
    skript = VORSPANN + (WEB / "js" / "21-vorlesen.js").read_text("utf-8") + "\n(async () => { const aus = await (async () => {" + code + "})(); console.log(JSON.stringify(aus ?? null)); process.exit(0); })();"
    r = subprocess.run(["node", "-"], input=skript, capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_browser_und_server_lesen_gleich_vor():
    assert js(f"return {json.dumps([e for e, _ in BEISPIELE])}.map(forEar);") == [a for _, a in BEISPIELE]


def test_nur_ganze_saetze():
    assert js(r"""return [satzEnde("Hallo du. Wie geht"), satzEnde("Am 3. Mai kommt z. B. Dr. Müller"), satzEnde("Ja. ", 12), satzEnde("Eins\nzwei"), satzEnde("Text. ```\ncode. mehr. "), satzEnde("Er sagt „Halt!“ Dann")];""") == [10, 0, 0, 5, 6, 16]


def test_wo_es_weitergeht():
    assert js(r"""return [weiterAb("Hallo du. Los", "Hallo du. "), weiterAb("Hallo du! Los", "**Hallo** du. "), weiterAb("Etwas anderes", "Hallo du. "), weiterAb("Hal", "Hallo")];""") == [10, 9, -1, -1]


def test_liest_schon_mit_waehrend_geschrieben_wird():
    a = js(r"""const m = new Mitleser(); m.ereignis(delta("Hallo! Ich bin")); await warte(3); const zuerst = [...GESAGT];
      m.ereignis(delta(" gleich da. Morgen reg")); await warte(3); const dann = [...GESAGT];
      m.ereignis(delta("net es. Nimm einen Schirm mit.")); await warte(12); await m.ende("Hallo! Ich bin gleich da. Morgen regnet es. Nimm einen Schirm mit."); return [zuerst, dann, GESAGT, VSPEAKING, VORLESER === null];""")
    assert a[0] == [] and a[1] == ["Hallo! Ich bin gleich da."] and " ".join(a[2]) == "Hallo! Ich bin gleich da. Morgen regnet es. Nimm einen Schirm mit." and a[3:] == [False, True]


def test_war_es_doch_nicht_die_antwort_kommt_die_richtige_ganz():
    assert js(r"""const m = new Mitleser(); m.ereignis(delta("Ich schaue kurz nach. ")); await warte(3); m.ereignis(delta("", true)); m.ereignis({ type: "tool_call" });
      m.ereignis(delta("Es sind 20 Grad draußen. ")); await m.ende("Es sind 20 Grad draußen. Schön!"); return GESAGT.join(" ");""") == "Ich schaue kurz nach. Es sind 20 Grad draußen. Schön!"


def test_nach_einem_einwand_der_endkontrolle_korrigiert_sich_flexano_hoerbar():
    assert js(r"""const m = new Mitleser(); m.ereignis(delta("Berlin hat drei Einwohner. ")); await warte(12); m.ereignis({ type: "check", ok: false, index: -1 }); m.ereignis(delta("", true));
      await m.ende("Berlin hat 3,9 Millionen Einwohner."); return GESAGT.join(" ");""") == "Berlin hat drei Einwohner. Moment, ich korrigiere mich. Berlin hat 3,9 Millionen Einwohner."


def test_wer_unterbricht_hoert_nichts_mehr_bis_etwas_neues_kommt():
    a = js(r"""DAUER = 1000; const m = new Mitleser(); m.ereignis(delta("Das ist eine lange Antwort. ")); await warte(3); stopSpeaking(); const stumm = VSPEAKING;
      m.ereignis(delta("Und hier geht sie weiter. ")); await m.ende("Das ist eine lange Antwort. Und hier geht sie weiter."); const vorher = [...GESAGT]; DAUER = 2;
      m.ereignis({ type: "steer", consumed: true, texts: ["auf Englisch"] }); m.ereignis(delta("Sure, here you go. ")); await m.ende("Sure, here you go. Bye."); return [stumm, vorher, GESAGT.slice(1).join(" ")];""")
    assert a == [False, ["Das ist eine lange Antwort."], "Sure, here you go. Bye."]


def test_nach_einer_rueckfrage_fehlt_nichts_und_doppelt_sich_nichts():
    assert js(r"""const m = new Mitleser(); m.ereignis(delta("Ich lösche jetzt die Datei. ")); await warte(12); await say("Darf ich das?"); m.ereignis(delta("Sie ist jetzt weg. "));
      await m.ende("Ich lösche jetzt die Datei. Sie ist jetzt weg."); return GESAGT.join(" ");""") == "Ich lösche jetzt die Datei. Darf ich das? Sie ist jetzt weg."


def test_neues_vorlesen_beendet_das_alte():
    assert js(r"""DAUER = 30; const eins = say("Das erste."); await warte(3); const zwei = say("Das zweite."); await eins; const da = [...GESAGT]; await zwei; return [da, GESAGT, VSPEAKING];""") == [["Das erste.", "Das zweite."], ["Das erste.", "Das zweite."], False]


def test_langes_kommt_in_stuecken_und_wird_rechtzeitig_geholt():
    a = js(r"""VOPT.settings.tts = "piper"; const satz = "Das ist ein ganz normaler Satz mit Inhalt. "; const fertig = say(satz.repeat(40)); await warte(8); const anfangs = GEHOLT.length;
      await fertig; return [anfangs, GEHOLT, GESAGT, satz.repeat(40).trim()];""")
    anfangs, geholt, gesagt, alles = a
    assert anfangs == 1 and len(geholt) == 3 and len(geholt[0]) <= 240 and all(len(x) <= 1200 and x.rstrip().endswith(".") for x in geholt)
    assert "".join(geholt).strip() == alles and gesagt == ["♪ " + x for x in geholt]


def test_faellt_die_stimme_aus_spricht_der_browser():
    a = js(r"""VOPT.settings.tts = "gemini"; KAPUTT = true; await say("Guten Tag."); return [GESAGT, TOASTS, VOPT.settings.tts];""")
    assert a[0] == ["Guten Tag."] and "Limit" in a[1][0] and a[2] == "gemini"  # die Einstellung bleibt


def test_erlaubt_der_browser_noch_keinen_ton_steht_es_da():
    a = js(r"""VOPT.settings.tts = "piper"; VERBOTEN = true; await say("Eins. ".repeat(200)); await say("Zwei."); return [GESAGT, TOASTS.length, GEHOLT.length];""")
    assert a == [[], 1, 2]


def test_von_selbst_nicht_endlos_auf_knopfdruck_alles():
    a = js(r"""DAUER = 0; const lang = "Das ist ein ganz normaler Satz mit Inhalt. ".repeat(200); await say(lang); const n = GESAGT.join(" ").length, letzter = GESAGT.at(-1).slice(-40); GESAGT.length = 0;
      await say(lang, { ganz: true }); return [n, letzter, GESAGT.join(" ").length, lang.trim().length];""")
    assert a[0] < 3100 and a[1].endswith("am besten selbst.") and a[2] == a[3]


def test_code_wird_nicht_vorgelesen():
    assert js(r"""const m = new Mitleser(); m.ereignis(delta("So geht es:\n```js\nlet a = 1;\n")); await warte(12); m.ereignis(delta("let b = 2;\n```\nFertig.")); await m.ende("So geht es:\n```js\nlet a = 1;\nlet b = 2;\n```\nFertig.");
      return GESAGT.join(" ");""") == "So geht es: Den Code siehst du im Chat. Fertig."
