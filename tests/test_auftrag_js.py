"""Laufende Aufträge im Browser (web/js/11-auftrag.js): nach einem Abbruch an genau derselben Stelle weiterlesen. Läuft mit Node, wenn es da ist."""
import json
import shutil
import subprocess

import pytest

from flexano.oberflaeche import WEB

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node ist nicht da")

VORSPANN = r"""
const t = (s) => s, RUFE = [], EREIGNISSE = [], WARTEN = []; let ANTWORTEN = [];
globalThis.document = { hidden: false, addEventListener() {} }; globalThis.addEventListener = () => {}; globalThis.setInterval = () => 0;
const echteUhr = setTimeout; globalThis.setTimeout = (f, ms) => echteUhr(f, ms / 100);
const zeile = (nr, ev) => `id: ${nr}\ndata: ${JSON.stringify(ev)}\n\n`;
/** Antwort des Servers: Textstücke, danach Ende („zu“), Abriss („ab“) oder Stille, bis abgebrochen wird („still“). */
const antwort = (stuecke, ende = "zu") => (o) => ({ ok: true, status: 200, body: { getReader() { let i = 0; const e = new TextEncoder(); return { read: () => {
  if (i < stuecke.length) return Promise.resolve({ value: e.encode(stuecke[i++]), done: false });
  if (ende === "ab") return Promise.reject(new TypeError("network error"));
  if (ende === "still") return new Promise((_, nein) => o.signal.addEventListener("abort", () => nein(new Error("abort"))));
  return Promise.resolve({ done: true }); } }; } } });
const fehler = (status, detail) => () => ({ ok: false, status, json: async () => ({ detail }) });
const kaputt = () => { throw new TypeError("Failed to fetch"); };
globalThis.fetch = async (adresse, o = {}) => { RUFE.push([o.method || "GET", adresse, o.body ? JSON.parse(o.body) : null]); return ANTWORTEN.shift()(o); };
const lesen = (l, body) => stromLesen(l, body, (ev) => EREIGNISSE.push(ev.text ?? ev.type), { warten: (x) => WARTEN.push(x) });
"""


def js(code):
    teil = (WEB / "js" / "11-auftrag.js").read_text("utf-8").split("// ---------------------------------------------------------------- Anzeige")[0]
    skript = VORSPANN + teil + "\n(async () => { const aus = await (async () => {" + code + "})(); console.log(JSON.stringify(aus ?? null)); process.exit(0); })();"
    r = subprocess.run(["node", "-"], input=skript, capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_abriss_mitten_in_der_antwort_geht_nahtlos_weiter():
    wie, ereignisse, rufe, warten = js("""
      const alles = [zeile(1, { type: "session", session: "s1", lauf: "L" }), zeile(2, { type: "delta", text: "Hal" }), zeile(3, { type: "delta", text: "lo" }), zeile(4, { type: "final", text: "Hallo" })];
      ANTWORTEN = [antwort([alles[0], alles[1].slice(0, 9), alles[1].slice(9)], "ab"), kaputt, antwort([alles[2] + alles[3]])];
      const wie = await lesen({ sid: "" }, { message: "hi" });
      return [wie, EREIGNISSE, RUFE, WARTEN];""")
    assert wie == "fertig" and ereignisse == ["session", "Hal", "lo", "Hallo"]  # nichts doppelt, nichts verloren
    assert [r[0] for r in rufe] == ["POST", "GET", "GET"] and all("session_id=s1&ab=2&lauf=L" in r[1] for r in rufe[1:])
    assert warten[0] is True and warten[-1] is False


def test_kam_die_nachricht_nicht_an_geht_dieselbe_noch_einmal_raus():
    wie, rufe = js("""
      ANTWORTEN = [kaputt, fehler(502), antwort([zeile(1, { type: "session", session: "s1", lauf: "L" }) + zeile(2, { type: "final", text: "ok" })])];
      return [await lesen({ sid: "s1" }, { message: "hi" }), RUFE];""")
    assert wie == "fertig" and [r[0] for r in rufe] == ["POST"] * 3
    assert len({r[2]["lauf"] for r in rufe}) == 1 and rufe[0][2]["lauf"]  # gleiche Nummer: der Server startet nichts doppelt


def test_auftrag_gibt_es_nicht_mehr():
    assert js("""ANTWORTEN = [antwort([zeile(1, { type: "session", session: "s1", lauf: "L" })], "ab"), fehler(404)]; return lesen({ sid: "s1" }, { message: "hi" });""") == "weg"


def test_fehler_in_flexano_kommt_sofort():
    assert js("""ANTWORTEN = [fehler(500, "Kaputt")]; try { await lesen({ sid: "s1" }, { message: "hi" }); } catch (e) { return [e.message, RUFE.length]; }""") == ["Kaputt", 1]


def test_abgelehnte_nachricht_wird_nicht_wiederholt():
    assert js("""ANTWORTEN = [fehler(400, "Zu lang")]; try { await lesen({ sid: "s1" }, { message: "hi" }); } catch (e) { return [e.message, RUFE.length]; }""") == ["Zu lang", 1]


def test_tote_verbindung_wird_ersetzt_und_unteragenten_beenden_nichts():
    wie, ereignisse = js("""
      ANTWORTEN = [antwort([zeile(1, { type: "session", session: "s1", lauf: "L" }), zeile(2, { type: "final", text: "Teil", depth: 1 })], "still"), antwort([zeile(3, { type: "final", text: "Ganz" })])];
      const p = lesen({ sid: "s1" }, { message: "hi" }); await schlaf(3000); leserPruefen(-1); return [await p, EREIGNISSE];""")
    assert wie == "fertig" and ereignisse == ["session", "Teil", "Ganz"]
