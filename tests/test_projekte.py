"""Tests: Projekt-Baukasten – eigene Webseiten, Spiele, Programme bauen, testen, abgeschottet zeigen, Versionen.

Start:  python -m pytest tests -q   (ohne Internet; der Browser-Test läuft nur, wenn ein Browser da ist)
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from flexano import projekte, server  # noqa: E402
from flexano.tools import TOOLS  # noqa: E402

SPIEL = """TITEL: Ballspiel
### index.html
```html
<!doctype html><html><head><title>Ball</title><link rel="stylesheet" href="style.css"></head>
<body><h1>Ballspiel</h1><canvas id="c"></canvas><script src="spiel.js"></script></body></html>
```
### style.css
```css
body{background:#123}
```
### spiel.js
```javascript
localStorage.setItem("highscore", "7");
document.title = "Ball " + localStorage.getItem("highscore");
```
### ../../boese.txt
```
nicht schreiben
```
"""


def run(c):
    return asyncio.run(c)


def test_dateien_aus_antwort():
    title, files = projekte.parse_files(SPIEL)
    assert title == "Ballspiel" and set(files) == {"index.html", "style.css", "spiel.js"}  # ../ wird verworfen


def test_link_nur_mit_richtigem_schluessel(tmp_path):
    (projekte.root() / "abc").mkdir(exist_ok=True)
    assert projekte.resolve(f"abc-{projekte.token('abc')}") is not None
    assert projekte.resolve("abc-" + "0" * 20) is None and projekte.resolve("abc") is None


def test_speicher_wird_eingebaut():
    out = projekte.inject("<html><head><title>x</title></head></html>")
    assert out.index("Flexano: Speicher") < out.index("<title>")


@pytest.fixture
def ki(monkeypatch):
    calls = []

    async def ask(system, user):
        calls.append(user)
        return SPIEL if len(calls) == 1 else SPIEL.replace("#123", "#246")

    async def test_web(d, extra=None):
        return {"errors": [], "shot": "", "note": "kein Browser im Test"}
    import flexano.devkit as devkit
    monkeypatch.setattr(devkit, "_ask", ask)
    monkeypatch.setattr(projekte, "test_web", test_web)
    return calls


def test_bauen_aendern_zurueck(ki):
    res = run(TOOLS["project_build"].fn({"request": "Ein Ballspiel"}, None))
    assert "Ballspiel" in res and "/projekte/ballspiel-" in res
    d = projekte.pdir("ballspiel")
    assert (d / "spiel.js").exists() and not (projekte.root().parent / "boese.txt").exists()
    run(TOOLS["project_build"].fn({"request": "Hintergrund heller", "name": "ballspiel"}, None))
    assert "#246" in (d / "style.css").read_text("utf-8") and "BISHERIGER STAND" in ki[1]
    assert projekte.versions("ballspiel")
    run(TOOLS["project_rollback"].fn({"name": "ballspiel"}, None))
    assert "#123" in (d / "style.css").read_text("utf-8")
    assert "ballspiel" in run(TOOLS["project_list"].fn({}, None))


def client(addr=("127.0.0.1", 50000)):
    return TestClient(server.app, base_url="http://localhost:8765", client=addr)


def test_projekt_laeuft_abgeschottet(ki):
    run(TOOLS["project_build"].fn({"request": "Ein Ballspiel", "name": "abgeschottet"}, None))
    key = projekte.link("abgeschottet").split("/")[2]
    c = client()
    r = c.get(f"/projekte/{key}/")
    assert r.status_code == 200 and "sandbox allow-scripts" in r.headers["content-security-policy"]
    assert "allow-same-origin" not in r.headers["content-security-policy"] and "Flexano: Speicher" in r.text
    assert c.get(f"/projekte/{key}/projekt.json").status_code == 404
    assert c.get(f"/projekte/{key}/..%2F..%2Fsecrets.json").status_code == 404
    assert c.get("/projekte/abgeschottet-00000000000000000000/").status_code == 404
    # Spielstand speichern und wieder holen
    assert c.post(f"/projekte/{key}/_speicher", content=b'{"l:highscore": "9"}').status_code == 204
    assert c.get(f"/projekte/{key}/_speicher").json() == {"l:highscore": "9"}
    # Das Projekt-JavaScript (Ursprung „null“) kann Flexano nicht bedienen
    assert c.post("/api/settings", json={}, headers={"origin": "null"}).status_code == 403


def test_python_projekt_wird_geprueft(tmp_path):
    (tmp_path / "main.py").write_text("def f(:\n", "utf-8")
    rep = run(projekte.test_python(tmp_path))
    assert any("Syntaxfehler" in e for e in rep["errors"])


def test_programm_starten_fragt(ki):
    d = projekte.pdir("rechner")
    d.mkdir(exist_ok=True)
    (d / "projekt.json").write_text('{"kind": "python"}', "utf-8")
    assert "starten" in TOOLS["project_run"].needs_approval({"name": "rechner"})
    assert TOOLS["project_run"].needs_approval({"name": "ballspiel"}) is None


def test_echter_browser_test(tmp_path):
    from flexano.browser import find_browser
    try:
        import playwright  # noqa: F401
    except ImportError:
        pytest.skip("kein Playwright")
    (tmp_path / "index.html").write_text("<html><body><h1>Hallo</h1><script>undefinedFunction()</script></body></html>", "utf-8")
    rep = run(projekte.test_web(tmp_path))
    if rep.get("note") and not rep["shot"]:
        pytest.skip(rep["note"])
    assert any("undefinedFunction" in e for e in rep["errors"]) and Path(rep["shot"]).exists()
    assert find_browser() or True


def test_dateien_in_anderen_formaten():
    txt = """TITEL: **Uhr**
**spiel.html**
```html
<link href="/style.css" rel="stylesheet"><script src="/app.js"></script>
```
`style.css`:
```css
body{}
```
```javascript
console.log(1)
```
"""
    title, files = projekte.parse_files(txt)
    files = projekte.tidy(files, "web")
    assert title == "Uhr" and set(files) == {"index.html", "style.css", "script.js"}
    assert 'href="style.css"' in files["index.html"]


def test_neue_projekte_nur_ueber_baukasten(ki):
    from flexano.tools import access_check
    msg, _ = access_check("write_file", {"path": str(projekte.root() / "memory" / "memory.html")})
    assert "project_build" in msg
    run(TOOLS["project_build"].fn({"request": "Ein Ballspiel", "name": "erlaubt"}, None))
    assert not access_check("write_file", {"path": str(projekte.pdir("erlaubt") / "extra.js")})[0]  # vorhandenes Projekt: ok


def test_startdatei_ohne_index(tmp_path):
    (tmp_path / "spiel.html").write_text("<p>x</p>", "utf-8")
    assert projekte.start_file(tmp_path) == "spiel.html"


def test_abgeschnittene_dateien_werden_nachgeholt(monkeypatch):
    import flexano.devkit as devkit
    calls = []

    async def ask(system, user):
        calls.append(user)
        if len(calls) == 1:  # Antwort zu lang: style.css und spiel.js abgeschnitten
            return 'TITEL: Quiz\n### index.html\n```html\n<link href="style.css" rel="stylesheet"><script src="spiel.js"></script>\n```\n### style.css\n```css\nbody{'
        name = "style.css" if "Datei style.css" in user else "spiel.js"
        return f"### {name}\n```\n/* {name} */\n```"
    monkeypatch.setattr(devkit, "_ask", ask)
    title, files = run(projekte.generate("web", "Quiz", None, ""))
    assert set(files) == {"index.html", "style.css", "spiel.js"} and "/* spiel.js */" in files["spiel.js"]


# ------------------------------------------------------------------ Ändern, Anhänge, Fassungen
def antworten(monkeypatch, *texte, pruefung=None):
    """KI und Browser ersetzen: texte = Antworten der Reihe nach (eine Ausnahme wird geworfen), pruefung(d, extra) → Fehlerliste."""
    import flexano.devkit as devkit
    fragen, rest = [], list(texte)

    async def ask(system, user):
        fragen.append(user)
        a = rest.pop(0) if len(rest) > 1 else rest[0]
        if isinstance(a, Exception):
            raise a
        return a

    async def test_web(d, extra=None):
        return {"errors": pruefung(d, extra or {}) if pruefung else [], "shot": "", "note": ""}
    monkeypatch.setattr(devkit, "_ask", ask)
    monkeypatch.setattr(projekte, "test_web", test_web)
    return fragen


def bauen(**a):
    return run(TOOLS["project_build"].fn(a, None))


def test_aendern_laesst_den_rest_in_ruhe(monkeypatch):
    fragen = antworten(monkeypatch, SPIEL)
    bauen(request="Ein Ballspiel", name="teilweise")
    d = projekte.pdir("teilweise")
    (d / "alt.js").write_text("weg damit", "utf-8")
    fragen[:] = []
    antworten(monkeypatch, "### style.css\n```css\nbody{background:#fff}\n```\nLÖSCHEN: alt.js")
    bauen(request="heller", name="teilweise")
    assert "#fff" in (d / "style.css").read_text("utf-8") and "highscore" in (d / "spiel.js").read_text("utf-8") and not (d / "alt.js").exists()
    assert "ÄNDERUNG: heller" in projekte.meta(d)["request"] and projekte.meta(d)["title"] == "Ballspiel"
    text = run(TOOLS["project_rollback"].fn({"name": "teilweise"}, None))
    assert "vorige Version" in text and (d / "alt.js").exists() and "#123" in (d / "style.css").read_text("utf-8")
    from flexano import papierkorb
    assert any("neuere Fassung" in e["titel"] for e in papierkorb.liste())  # nichts ist verloren


def test_abgekuerzte_datei_wird_nachgefragt(monkeypatch):
    gross = "\n".join(f"function f{i}() {{ return {i}; }}" for i in range(40))
    halb = "### app.js\n```js\nfunction f0() { return 99; }\n// ... Rest bleibt wie bisher\n```"
    fragen = antworten(monkeypatch, halb, f"### app.js\n```js\n{gross.replace('return 0', 'return 99')}\n```")
    _, files = run(projekte.generate("web", "f0 gibt 99", {"index.html": "<p>x</p>", "app.js": gross}, ""))
    assert "f39" in files["app.js"] and "return 99" in files["app.js"] and "Rest bleibt" not in files["app.js"]
    assert len(fragen) == 2 and "NUR die Datei app.js" in fragen[1]
    # „...“ im Code selbst ist keine Lücke
    assert not projekte._LUECKE.search("const b = [...a, 1];\nlog('Bitte warten ...');\n// ... und jetzt die Punkte zählen")


def test_codeblock_im_codeblock():
    _, files = projekte.parse_files("### hilfe.md\n````md\nSo geht es:\n```sh\nls\n```\nfertig\n````\n### index.html\n```html\n<p>a</p>\n```")
    assert files["hilfe.md"].endswith("fertig") and files["index.html"] == "<p>a</p>"


def test_bester_stand_bleibt(monkeypatch):
    from flexano.providers import ProviderError
    seite = lambda n: f"TITEL: Runden\n### index.html\n```html\n<p>Stand {n}</p>\n```"
    fehler = {1: ["a"], 2: ["a", "b", "c"], 3: ["a", "b"]}
    antworten(monkeypatch, seite(1), seite(2), seite(3), pruefung=lambda d, e: fehler[int((d / "index.html").read_text("utf-8").split()[1][0])])
    assert "Noch offen" in bauen(request="x", name="runden")
    assert "Stand 1" in (projekte.pdir("runden") / "index.html").read_text("utf-8")
    # Mitten beim Nachbessern ist das Tageslimit erreicht → der Stand davor wird trotzdem abgeliefert
    antworten(monkeypatch, seite(1), ProviderError("429: Tageslimit", kind="tag"), pruefung=lambda d, e: ["a"])
    assert "✅" in bauen(request="x", name="abgebrochen")
    with pytest.raises(ProviderError):
        antworten(monkeypatch, ProviderError("429: Tageslimit", kind="tag"))
        bauen(request="x", name="garnicht")
    assert not projekte.pdir("garnicht").exists()


def test_eigene_dateien_im_projekt(monkeypatch, tmp_path):
    from PIL import Image
    foto = tmp_path / "Mein Foto.jpg"
    exif = Image.Exif()
    exif[0x010F] = "Kamera-Hersteller"
    Image.new("RGB", (4000, 1000), "red").save(foto, exif=exif)
    (tmp_path / "preise.csv").write_text("Ware;Preis\nApfel;1,20\n", "utf-8")
    gesehen = {}
    fragen = antworten(monkeypatch, 'TITEL: Laden\n### index.html\n```html\n<img src="dateien/Mein-Foto.jpg">\n```', pruefung=lambda d, e: gesehen.update(e) or [])
    res = bauen(request="Laden mit meinem Foto", name="laden", files=[str(foto), str(tmp_path / "preise.csv")])
    d = projekte.pdir("laden")
    assert "3 Dateien" in res and set(gesehen) == {"dateien/Mein-Foto.jpg", "dateien/preise.csv"}  # der Test sieht sie auch
    assert "dateien/Mein-Foto.jpg (Bild, 2000×500)" in fragen[0] and "Apfel;1,20" in fragen[0]
    with Image.open(d / "dateien" / "Mein-Foto.jpg") as im:
        assert im.size == (2000, 500) and not im.getexif()  # Ort und Kamera gehen niemanden etwas an
    # Beim Ändern bleibt das Bild, die KI erfährt davon; ein zweites gleichnamiges überschreibt es nicht
    bauen(request="noch eins", name="laden", files=[str(foto)])
    assert {p.name for p in (d / "dateien").iterdir()} == {"Mein-Foto.jpg", "Mein-Foto-2.jpg", "preise.csv"} and "Mein-Foto-2.jpg" in fragen[1]
    import zipfile
    out = run(TOOLS["project_export"].fn({"name": "laden"}, None))
    with zipfile.ZipFile(out.split(": ", 1)[1]) as z:
        assert "laden/dateien/Mein-Foto.jpg" in z.namelist() and "laden/projekt.json" not in z.namelist()
    assert "gibt es nicht" in bauen(request="x", files=[str(tmp_path / "weg.png")])


def test_anhaenge_unterliegen_den_leserechten():
    """Was Flexano nicht lesen darf, kommt auch nicht als „Bild fürs Projekt“ ins Internet."""
    from flexano.config import DATA
    from flexano.tools import access_check
    assert access_check("project_build", {"request": "x", "files": [str(DATA / "secrets.json")]})[0]


@pytest.mark.parametrize("wunsch, art", [("Ein Clicker-Spiel", "web"), ("Rechner in JavaScript", "web"), ("Skript, das Fotos sortiert", "python"), ("Python-Quiz mit Fenster", "python"),
                                         ("Programm als .exe für Windows", "python"), ("Eine Beschreibung meiner Katze als Webseite", "web"), ("Snake", "web"), ("ein CLI-Tool", "python")])
def test_art_erraten(wunsch, art):
    assert projekte.guess_kind(wunsch) == art


def test_fehlende_pakete_fallen_auf(tmp_path):
    (tmp_path / "main.py").write_text("import os, helfer\nfrom PIL import Image\nimport yaml\ntry:\n    import numpy\nexcept ImportError:\n    numpy = None\n", "utf-8")
    (tmp_path / "helfer.py").write_text("import json\n", "utf-8")
    fehler = run(projekte.test_python(tmp_path))["errors"]
    assert len(fehler) == 1 and "pillow" in fehler[0] and "pyyaml" in fehler[0] and not any(w in fehler[0] for w in ("numpy", "helfer", "json"))
    (tmp_path / "requirements.txt").write_text("Pillow>=10\nPyYAML  # Einstellungen\n", "utf-8")
    assert not run(projekte.test_python(tmp_path))["errors"]


def test_programm_laeuft_ohne_schluessel(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "geheim-123")
    d = projekte.pdir("ausgabe")
    d.mkdir(exist_ok=True)
    (d / "projekt.json").write_text('{"kind": "python"}', "utf-8")
    (d / "main.py").write_text('import os\nprint("Schlüssel:", os.environ.get("GROQ_API_KEY"))\n', "utf-8")
    res = run(TOOLS["project_run"].fn({"name": "ausgabe"}, None))
    assert "Schlüssel: None" in res and "durchgelaufen" in res


def test_programm_starten_auf_der_projektseite(monkeypatch):
    from flexano import featurebau
    d = projekte.pdir("startknopf")
    d.mkdir(exist_ok=True)
    (d / "projekt.json").write_text('{"kind": "python"}', "utf-8")
    (d / "main.py").write_text('raise SystemExit("so nicht")', "utf-8")
    (d / "requirements.txt").write_text("gibt-es-hier-nicht==1.0\n", "utf-8")
    geladen, c = [], client()

    async def laden(pakete):
        geladen.append(pakete)
        return True, ""
    monkeypatch.setattr(featurebau, "install_packages", laden)
    assert c.post("/api/projekte/startknopf/starten").json() == {"pakete": ["gibt-es-hier-nicht==1.0"]} and not geladen  # erst fragen
    r = c.post("/api/projekte/startknopf/starten?pakete=true").json()
    assert geladen and not r["ok"] and "so nicht" in r["text"]


def test_programm_mit_eingabe_bekommt_ein_terminal(monkeypatch):
    from flexano import osapi
    offen = []
    monkeypatch.setattr(osapi, "open_terminal", lambda cmd, cwd=None, env=None: offen.append((cmd, cwd)))
    d = projekte.pdir("frage")
    d.mkdir(exist_ok=True)
    (d / "projekt.json").write_text('{"kind": "python"}', "utf-8")
    (d / "main.py").write_text('name = input("Wie heißt du? ")\n', "utf-8")
    assert "Terminal" in run(TOOLS["project_run"].fn({"name": "frage"}, None)) and offen[0][1] == str(d)


def test_loeschen_geht_in_den_papierkorb(ki):
    from flexano import papierkorb
    bauen(request="Ein Ballspiel", name="wegwerfen")
    c = client()
    r = c.delete("/api/projekte/wegwerfen").json()
    assert r["ok"] and not projekte.pdir("wegwerfen").exists() and c.delete("/api/projekte/wegwerfen").status_code == 404
    papierkorb.zurueck(r["papierkorb"])
    assert (projekte.pdir("wegwerfen") / "spiel.js").exists()


def test_alte_ordnernamen_bleiben_gueltig():
    """Aus dem Namen entsteht der geheime Link. Ändert sich die Regel, sind alle verschickten Links tot."""
    assert projekte.slug("Mein Spiel für Öä!") == "mein-spiel-fuer-oeae"
    assert projekte.slug("a" * 39 + " b c") == "a" * 39 + "-"


def test_echter_browser_wie_beim_nutzer(tmp_path):
    """Module, Daten und Spielstände müssen im abgeschotteten Fenster gehen – und was dort nicht geht, muss auffallen."""
    seiten = {
        "gut": """<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body><h1 id="t">…</h1><img src="dateien/rot.png">
                  <script type="module">import {x} from "./mod.js"; const d = await (await fetch("daten.json")).json(); localStorage.setItem("a", d.wert + x);
                  document.getElementById("t").textContent = localStorage.getItem("a"); if (document.querySelector("img").naturalWidth !== 9) throw Error("Bild fehlt");</script></body></html>""",
        "breit": """<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body><p>Text</p><div class="kasten" style="width:900px;height:20px;background:red"></div>
                    <img src="fehlt.png"></body></html>""",
        "leer": """<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body></body></html>"""}
    from PIL import Image
    Image.new("RGB", (9, 9), "red").save(tmp_path / "rot.png")
    for name, html in seiten.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "index.html").write_text(html, "utf-8")
    (tmp_path / "gut" / "mod.js").write_text("export const x = 1;", "utf-8")
    (tmp_path / "gut" / "daten.json").write_text('{"wert": 41}', "utf-8")

    async def alle():
        return await asyncio.gather(*(projekte.test_web(tmp_path / n, {"dateien/rot.png": tmp_path / "rot.png"}) for n in seiten))
    gut, breit, leer = run(alle())
    if gut["note"] and not gut["shot"]:
        pytest.skip(gut["note"])
    assert not gut["errors"], gut["errors"]
    assert len(breit["errors"]) == 2 and any("fehlt.png" in e for e in breit["errors"]) and any("zu breit" in e and "div.kasten" in e for e in breit["errors"]), breit["errors"]
    assert any("leer" in e for e in leer["errors"])
    # Und so liefert es Flexano später wirklich aus
    d = projekte.pdir("echt")
    d.mkdir(exist_ok=True)
    (d / "index.html").write_text("<p>x</p>", "utf-8")
    (d / "mod.js").write_text("export const x = 1;", "utf-8")
    key, c = projekte.link("echt").split("/")[2], client()
    assert c.get(f"/projekte/{key}/mod.js").headers["access-control-allow-origin"] == "*"
    assert c.get(f"/projekte/{key}/.versionen/x").status_code == 404 and c.post(f"/projekte/{key}/_speicher", content=b"[1]").status_code == 400


def test_projekt_wird_nicht_zerstueckelt():
    from flexano.agent import whole_job_tool
    names = {"project_build", "feature_build"}
    assert whole_job_tool("Bau mir ein Quiz-Spiel über Flaggen", names) == "project_build"
    assert whole_job_tool("Ändere mein Flaggen-Quiz: grüne Knöpfe", names) == "project_build"
    assert whole_job_tool("Bau Flexano eine neue Funktion für Excel", names) == "feature_build"
    assert whole_job_tool("Vergleiche drei Laptops", names) == ""
