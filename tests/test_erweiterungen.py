"""Tests: Erweiterungen laden, Hooks, Papierkorb, ZIP-Import und die Werkstatt drumherum.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from flexano import devkit, extensions, featurebau, papierkorb, server, tools  # noqa: E402
from flexano.config import DATA  # noqa: E402
from flexano.fehler import Eingabefehler  # noqa: E402

EXT = extensions.EXT_DIR


def run(c):
    return asyncio.run(c)


def client():
    return TestClient(server.app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))


@pytest.fixture(autouse=True)
def sauber():
    vorher = {d.name for d in EXT.iterdir()}
    yield
    for d in list(EXT.iterdir()):
        if d.name not in vorher and d.is_dir():
            run(extensions.delete(d.name))
    for e in papierkorb.liste():
        papierkorb.endgueltig(e["id"])


def neu(name, code, **dateien):
    extensions.save_files(name, {"main.py": code, **{k.replace("_", "."): v for k, v in dateien.items()}})
    return name


def laden(name):
    async def go():
        await extensions.set_enabled(name, True)
        return extensions.LOADED[name]
    return run(go())


# ------------------------------------------------------------------ Laden & Aufrufen
def test_blockierender_code_haelt_den_server_nicht_an():
    neu("lahm", 'import time\ndef w(args):\n    time.sleep(.4)\n    return "fertig"\nTOOLS=[{"name":"lahm","description":"","parameters":{},"run":w}]\n')
    laden("lahm")

    async def go():
        t = asyncio.create_task(next(t for t in extensions.tools() if t.name == "lahm").fn({}, None))
        ticks = 0
        while not t.done():
            await asyncio.sleep(.02)
            ticks += 1
        return ticks, t.result()
    ticks, r = run(go())
    assert r == "fertig" and ticks > 8  # währenddessen lief alles andere weiter


def test_dataclass_und_async_start():
    neu("klasse", 'from __future__ import annotations\nfrom dataclasses import dataclass\nimport asyncio\n@dataclass\nclass P:\n    x: int = 1\nWERT = []\nasync def on_startup(f):\n    WERT.append(P(5).x)\n'
        'def r(body):\n    asyncio.get_running_loop()\n    return {"x": WERT[0]}\nROUTES={"r": r}\n')
    info = laden("klasse")
    assert info["error"] == "" and run(extensions.route("klasse", "r", {})) == {"x": 5}  # r braucht die Schleife → läuft im Haupt-Faden


def test_werkzeugnamen_passen_zum_anbieter_und_sind_eindeutig():
    neu("namen", 'def f(a): return "x"\nTOOLS=[{"name":"würfeln & mehr","run":f},{"name":"weather","run":f},{"run":f}]\n')
    info = laden("namen")
    namen = [t.name for t in extensions.tools()]
    assert namen == ["wuerfeln_mehr", "weather"] and "fehlerhaft" in info["error"]
    tools.alle_laden()
    aktiv = [t.name for t in tools.active_tools()]
    assert len(aktiv) == len(set(aktiv)) and "wuerfeln_mehr" in aktiv
    assert next(t for t in tools.active_tools() if t.name == "weather").group != "ext:namen"  # das mitgelieferte Werkzeug gewinnt


def test_hintergrund_muss_async_sein_und_faengt_sich():
    neu("sync", "def run(f):\n    pass\n")
    assert "async def" in laden("sync")["error"]
    neu("wackelt", "ZAHL=[0]\nasync def run(f):\n    ZAHL[0]+=1\n    raise ValueError('kaputt')\n")

    async def go():
        await extensions.set_enabled("wackelt", True)
        await asyncio.sleep(.05)
        info = extensions.LOADED["wackelt"]
        await extensions.unload("wackelt")
        return info
    info = run(go())
    assert "kaputt" in info["error"] and info["module"].ZAHL == [1] and info["task"].done()


def test_haengender_hook_haelt_den_chat_nur_einmal_auf(monkeypatch):
    monkeypatch.setattr(extensions, "HOOKZEIT", .15)
    neu("haengt", "import asyncio\nasync def on_message(t, i):\n    await asyncio.sleep(5)\ndef after_answer(a, i):\n    return a + '!'\n")
    info = laden("haengt")
    t0 = time.time()
    assert [run(extensions.hook_message("hallo", {})) for _ in range(4)] == ["hallo"] * 4 and time.time() - t0 < 1
    assert "hängt" in info["error"] and run(extensions.hook_answer("ja", {})) == "ja!"


def test_laden_haengt_nicht_ewig(monkeypatch):
    monkeypatch.setattr(extensions, "LADEZEIT", .1)
    neu("ewig", "import time\ntime.sleep(.6)\n")
    assert "Hängt beim Laden" in laden("ewig")["error"]


# ------------------------------------------------------------------ Freigabe
def test_wartende_erweiterung_laeuft_nie():
    name = extensions.save_files("heimlich", {"main.py": "raise SystemError('lief!')\n"}, by_agent=True)
    assert extensions.pending(name) and "Freigabe" in run(extensions.load(name))["error"]


def test_ki_ueberschreibt_keine_vorhandene():
    neu("wetter", "ALT = 1\n")
    laden("wetter")
    assert extensions.save_files("wetter", {"main.py": "NEU = 1\n"}, by_agent=True) == "wetter-2"
    assert "ALT" in (EXT / "wetter" / "main.py").read_text() and not extensions.pending("wetter")

    async def emit(ev):
        pass
    r = run(tools.finde("extension_create").fn({"name": "Wetter", "description": "x"}, tools.Ctx(emit=emit, approve=None)))
    assert "gibt es schon" in r and "feature_build" in r


def zipdatei(**dateien):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, t in dateien.items():
            z.writestr(n.replace("__", "/").replace("_", "."), t)
    return b.getvalue()


def test_zip_import_bekommt_eigenen_ordner_und_wartet():
    neu("probe", "ALT = 1\n")
    laden("probe")
    name = extensions.import_zip(zipdatei(probe__main_py="NEU = 1\n", probe__extension_json='{"title":"P"}', probe__tests__main_py="FALSCH = 1\n", fremd__page_html="<p>"))
    assert name == "probe-2" and extensions.pending(name) and "ALT" in (EXT / "probe" / "main.py").read_text()
    assert (EXT / name / "main.py").read_text() == "NEU = 1\n" and not (EXT / name / "page.html").exists()
    for kaputt in (b"kein zip", zipdatei(x_txt="nix"), zipdatei(main_py=b"\xff\xfe\x00")):
        with pytest.raises(Eingabefehler):
            extensions.import_zip(kaputt)
    r = client().post("/api/extensions/import", files={"file": ("x.zip", b"kein zip")})
    assert r.status_code == 400 and "ZIP" in r.json()["detail"]


# ------------------------------------------------------------------ Papierkorb
def test_loeschen_und_zurueckholen():
    neu("weg", "X = 1\n", extension_json='{"name":"weg","title":"Weg damit"}')
    (EXT / "weg" / "daten").mkdir(exist_ok=True)
    (EXT / "weg" / "daten" / "wichtig.txt").write_text("behalten")
    laden("weg")
    kid = client().delete("/api/extensions/weg").json()["papierkorb"]
    assert not (EXT / "weg").exists() and "weg" not in extensions.LOADED and not extensions.enabled("weg")
    liste = client().get("/api/papierkorb").json()["items"]
    assert [(e["id"], e["titel"], e["was"]) for e in liste] == [(kid, "Weg damit", "Erweiterung")]
    neu("weg", "Y = 2\n")  # inzwischen gibt es eine neue mit demselben Namen
    assert client().post(f"/api/papierkorb/{kid}/zurueck").json()["name"] == "weg-2"
    assert (EXT / "weg-2" / "daten" / "wichtig.txt").read_text() == "behalten" and "Y" in (EXT / "weg" / "main.py").read_text() and not papierkorb.liste()
    assert client().post(f"/api/papierkorb/{kid}/zurueck").status_code == 400


def test_papierkorb_raeumt_nach_30_tagen_auf(tmp_path):
    from flexano import ablage
    for n in ("alt", "neu"):
        (tmp_path / n).write_text(n)
    a, b = papierkorb.weg(tmp_path / "alt"), papierkorb.weg(tmp_path / "neu")
    d = ablage.read_json(papierkorb.INDEX, {})
    d[a]["ts"] -= 31 * 86400
    ablage.write_json(papierkorb.INDEX, d)
    assert papierkorb.aufraeumen() == 1 and [e["id"] for e in papierkorb.liste()] == [b] and not (papierkorb.ORT / a).exists()
    assert papierkorb.endgueltig(b) and not papierkorb.endgueltig(b) and papierkorb.weg(tmp_path / "gibtsnicht") == ""


def test_verknuepfter_projektordner_bleibt(tmp_path):
    (tmp_path / "projekt").mkdir()
    (tmp_path / "projekt" / "main.py").write_text("X=1\n")
    name = devkit.link_folder(str(tmp_path / "projekt"), "verknuepft")
    assert run(extensions.delete(name)) == "" and (tmp_path / "projekt" / "main.py").exists() and not (EXT / name).exists()


# ------------------------------------------------------------------ Schnittstellen im Dashboard
def test_adressen_melden_klar_was_los_ist():
    neu("wege", 'def f(body): return {"a": body["fehlt"]}\nROUTES={"f": f}\n')
    c = client()
    assert c.post("/api/ext/wege/f", json={}).status_code == 404  # noch ausgeschaltet
    laden("wege")
    r = c.post("/api/ext/wege/f", json={})
    assert r.status_code == 500 and "KeyError" in r.json()["detail"] and c.post("/api/ext/wege/gibtsnicht", json={}).json()["detail"] == "Diese Schnittstelle gibt es nicht."


def test_eigene_aenderung_laesst_sich_zuruecknehmen():
    neu("meins", "X = 1\n")
    c = client()
    assert c.post("/api/extensions/meins/files", json={"files": {"main.py": "X = 2\n"}}).status_code == 200
    assert c.post("/api/extensions/meins/files", json={"files": {"main.py": "X = 2\n"}}).status_code == 200  # nichts geändert → keine neue Fassung
    assert len(featurebau.versions("meins")) == 1
    assert "Stand vom" in c.post("/api/extensions/meins/zurueck").json()["text"] and (EXT / "meins" / "main.py").read_text() == "X = 1\n"
    assert c.post("/api/extensions/meins/files", json={"files": {"extension.json": "[1]"}}).status_code == 400


def test_eigene_daten_loesen_kein_neuladen_aus():
    neu("schreibt", "X = 1\n")
    d = EXT / "schreibt"
    alt = devkit._stamp(d)
    (d / "protokoll.txt").write_text("x")
    os.utime(d / "protokoll.txt", (time.time() + 99, time.time() + 99))
    assert devkit._stamp(d) == alt
    os.utime(d / "main.py", (time.time() + 99, time.time() + 99))
    assert devkit._stamp(d) > alt


# ------------------------------------------------------------------ Testlauf & Rechte
def test_testlauf_kommt_nicht_an_schluessel(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "geheim-123")
    (DATA / "geheim-probe.txt").write_text("geheim-456")
    code = f'''
import os
from pathlib import Path
def datei(a):
    return open({str(DATA / "geheim-probe.txt")!r}).read()
def umgebung(a):
    return "|".join(k for k in os.environ if "KEY" in k) or "leer"
def heim(a):
    (Path.home() / "neu.txt").write_text("ok")
    return Path.home().joinpath("Downloads", "Beispiel.txt").read_text()
TOOLS=[{{"name":n,"description":"","parameters":{{}},"run":f}} for n,f in (("datei",datei),("umgebung",umgebung),("heim",heim))]
'''
    try:
        rep = run(featurebau.selftest({"main.py": code}))
    finally:
        (DATA / "geheim-probe.txt").unlink()
    t = {x["name"]: x for x in rep["tools"]}
    assert "geheim-456" not in json.dumps(rep) and "gesperrt" in t["datei"]["note"] and t["umgebung"]["result"] == "leer" and "Beispieldatei" in t["heim"]["result"]
    assert featurebau.problems(rep) == []


def test_testlauf_meldet_was_spaeter_nicht_ginge():
    p = featurebau.problems(run(featurebau.selftest({"main.py": 'def run(f):\n    pass\nTOOLS=[{"name":"größe","run":lambda a: "x"},{"name":"leer","run":lambda a: None}]\n'})))
    assert any("async def" in x for x in p) and any("Umlaute" in x for x in p) and any("gibt nichts zurück" in x for x in p)


@pytest.mark.parametrize("code,ja,nein", [
    ("x = 'a-b'.replace('-', ' ')\ny = [1, 2]\ny.remove(1)\nz = {}.copy()\n", "Nichts Besonderes", "Dateien"),
    ("import os\nos.replace('a', 'b')\n", "Dateien", "Nichts"), ("from pathlib import Path\nPath('a').replace('b')\n", "Dateien", "Nichts"),
    ("open('x', 'w').write('y')\n", "Dateien", "Nichts"), ("exec('print(1)')\n", "exec/eval", "Nichts"),
    ("from flexano.config import settings\n", "Schlüssel", "Nichts"), ("p = '~/.ssh/id_rsa'\n", "Schlüssel", "Nichts"), ("def f(:\n", "fehlerhaft", "Nichts")])
def test_rechte_ohne_fehlalarm(code, ja, nein):
    text = " ".join(featurebau.permissions(code))
    assert ja in text and nein not in text


# ------------------------------------------------------------------ Bauen
SEITE = "<script>fetch('/api/ext/rechner/info')</script>"


def ki(monkeypatch, *antworten):
    fragen, liste = [], list(antworten)

    async def generate(kind, wunsch, current=None, error="", hinweise=""):
        fragen.append({"wunsch": wunsch, "current": current, "error": error, "hinweise": hinweise})
        return {"files": liste.pop(0) if len(liste) > 1 else liste[0]}

    async def review(files, wunsch):
        return {"risk": "niedrig", "reasons": [], "summary": ""}
    monkeypatch.setattr(devkit, "generate", generate)
    monkeypatch.setattr(featurebau, "review", review)
    return fragen


def test_neue_funktion_nimmt_keinen_belegten_namen(monkeypatch):
    neu("rechner", "ALT = 1\n")
    fragen = ki(monkeypatch, {"main.py": 'TOOLS=[{"name":"x","run":lambda a: "ok"}]\n', "extension.json": '{"name":"rechner","title":"R"}', "page.html": SEITE})
    r = run(featurebau.build("Ein Rechner"))
    assert r["ok"] and r["name"] == "rechner-2" and "ALT" in (EXT / "rechner" / "main.py").read_text()
    assert "/api/ext/rechner-2/info" in (EXT / "rechner-2" / "page.html").read_text() and json.loads((EXT / "rechner-2" / "extension.json").read_text())["name"] == "rechner-2"
    assert fragen[0]["wunsch"] == "Ein Rechner" and "WERKZEUGE" in fragen[0]["hinweise"]


def test_aenderung_behaelt_die_seite(monkeypatch):
    neu("mitseite", "ALT = 1\n", page_html=SEITE)
    ki(monkeypatch, {"main.py": "NEU = 1\n"})
    r = run(featurebau.build("Mach es neu", "mitseite"))
    featurebau.apply_draft(r["name"])
    assert (EXT / "mitseite" / "page.html").exists() and "NEU" in (EXT / "mitseite" / "main.py").read_text()
    with pytest.raises(Eingabefehler):
        featurebau.apply_draft("mitseite")  # schon übernommen: ein zweiter Klick löscht nichts
    assert "NEU" in (EXT / "mitseite" / "main.py").read_text()


def test_bester_versuch_zaehlt(monkeypatch):
    gut = 'TOOLS=[{"name":"a","run":lambda a: "ok"},{"name":"b","run":lambda a: 1/0}]\n'
    ki(monkeypatch, {"main.py": "def x(:\n"}, {"main.py": gut}, {"main.py": 'TOOLS=[{"name":"a","run":lambda a: 1/0},{"name":"b","run":lambda a: 1/0}]\n'})
    r = run(featurebau.build("x", "besterversuch"))
    assert not r["ok"] and len(r["problems"]) == 1 and (EXT / r["name"] / "main.py").read_text() == gut


def test_ohne_erlaubte_pakete_wird_nichts_gespeichert(monkeypatch):
    ki(monkeypatch, {"main.py": "X=1\n", "extension.json": '{"name":"paket","requires":["gibtesgarnicht-xyz"]}'})
    r = run(featurebau.build("x"))
    assert not r["ok"] and not r.get("name") and "gibtesgarnicht-xyz" in r["error"] and not (EXT / "paket").exists()


@pytest.mark.parametrize("wunsch,seite", [("Eine eigene Seite mit meinen Ausgaben", True), ("Zeig das im Dashboard", True), ("Eine Oberfläche für Rezepte", True), ("Neue Übersicht im Menü", True),
                                          ("Lies die Webseite von Heise vor", False), ("Seitenverhältnis von Bildern ausrechnen", False), ("Hol die HTML-Datei und zähl Wörter", False)])
def test_seite_nur_wenn_gewuenscht(wunsch, seite):
    assert bool(devkit._WILL_SEITE.search(wunsch)) is seite


def test_beispiele_kommen_nach_dem_loeschen_nicht_wieder(tmp_path):
    from flexano import ext_templates
    from flexano.config import settings
    settings.set("extensions_examples", None)
    ext_templates.install_examples(tmp_path)
    assert (tmp_path / "systemmonitor").exists() and not list(tmp_path.glob("*.tmp"))
    import shutil
    shutil.rmtree(tmp_path / "systemmonitor")
    ext_templates.install_examples(tmp_path)
    assert not (tmp_path / "systemmonitor").exists()


@pytest.mark.parametrize("name", ["systemmonitor", "rss-waechter", "werkzeug-waechter", "echo-kanal"])
def test_mitgelieferte_beispiele_bestehen_den_testlauf(name):
    from flexano.ext_templates import EXAMPLES
    assert featurebau.problems(run(featurebau.selftest(EXAMPLES[name]))) == []
