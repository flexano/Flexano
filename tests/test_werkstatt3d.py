"""Tests: 3D-Werkstatt (Bauplan → echtes Modell, Ansichten, GLB/STL/OBJ, Versionen), 3D-Anhänge im Chat, Umwandeln.
Der echte Werkbank-Test braucht einen Browser (Playwright) – sonst wird er übersprungen.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import agent, features, modell3d, papierkorb  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.tools import TOOLS  # noqa: E402

BOX = 'H.box(10, 20, 30, "#ff8800", [0, 10, 0]);\nH.cylinder(3, 3, 5, "#3366ff", [0, 22.5, 0]);'


def run(c):
    return asyncio.run(c)


def test_planer_gibt_3d_am_stueck_ab():
    names = {"model3d_create", "project_build"}
    assert agent.whole_job_tool("Erstelle ein 3D-Modell: eine Tasse", names) == "model3d_create"
    assert agent.whole_job_tool("Bau mir einen Handyhalter für den 3D-Druck", names) == "model3d_create"
    assert agent.whole_job_tool("Bau mir ein Snake-Spiel", names) == "project_build"


def test_bauplan_aus_antwort(monkeypatch):
    import flexano.devkit as devkit

    async def ask(system, user):
        assert "MILLIMETER" in system
        return "TITEL: Würfel\n```javascript\n" + BOX + "\n```"
    monkeypatch.setattr(devkit, "_ask", ask)
    title, code = run(modell3d.generate("ein Würfel"))
    assert title == "Würfel" and code.startswith("H.box")


@pytest.fixture
def fake(monkeypatch):
    import flexano.devkit as devkit
    asks, runs = [], []

    async def ask(system, user):
        asks.append(user)
        return "TITEL: Becher\n```javascript\n" + ("kaputt(" if len(asks) == 1 else BOX) + "\n```"

    async def bench(task, files=None):
        runs.append(task)
        if "kaputt" in task.get("code", ""):
            return {"ok": False, "error": "SyntaxError: Unexpected end of input"}
        return {"ok": True, "stats": {"size": [10, 25, 30], "triangles": 140, "meshes": 2}, "preview": "",
                "files": {"glb": base64.b64encode(b"glTF-test").decode(), "stl": base64.b64encode(b"stl").decode(), "obj": "o test"}}

    async def look(preview, request):
        return ""
    monkeypatch.setattr(devkit, "_ask", ask)
    monkeypatch.setattr(modell3d, "bench", bench)
    monkeypatch.setattr(modell3d, "look", look)
    return asks, runs


def test_bauen_nachbessern_aendern_zurueck(fake):
    asks, runs = fake
    res = run(TOOLS["model3d_create"].fn({"request": "ein Becher"}, None))
    assert "Becher" in res and "10 × 25 × 30 mm" in res
    assert "SyntaxError" in asks[1]  # Fehler aus Runde 1 wurde zurückgegeben
    d = modell3d.mdir("becher")
    assert (d / "modell.glb").read_bytes() == b"glTF-test" and (d / "modell.stl").exists() and (d / "bauplan.js").exists()
    run(TOOLS["model3d_create"].fn({"request": "höher", "name": "becher"}, None))
    assert "BISHERIGER BAUPLAN" in asks[-1] and modell3d.versions("becher")
    assert "vorige" in run(TOOLS["model3d_rollback"].fn({"name": "becher"}, None)).lower()
    assert "becher" in run(TOOLS["model3d_list"].fn({}, None))


def test_meshy_nur_mit_schluessel_und_rueckfrage(monkeypatch):
    assert "Meshy" in TOOLS["model3d_create"].needs_approval({"request": "ein Hund", "mode": "meshy"})
    assert TOOLS["model3d_create"].needs_approval({"request": "ein Hund"}) is None
    monkeypatch.setattr(modell3d, "meshy_key", lambda: "")
    assert "secret_request" in run(TOOLS["model3d_create"].fn({"request": "ein Hund", "mode": "meshy"}, None))


def _fertig(**dazu):
    return {"ok": True, "stats": {"size": [10, 25, 30], "triangles": 140, "meshes": 2}, "preview": "data:image/png;base64,", "schwebt": [],
            "files": {"glb": base64.b64encode(b"glTF-test").decode(), "stl": base64.b64encode(b"stl").decode(), "obj": "o test"}, **dazu}


def ersetzen(monkeypatch, codes, baenke, blicke=("",)):
    """KI, Werkbank und Bild-Prüfung der Reihe nach antworten lassen; der letzte Eintrag gilt weiter. → Fragen an die KI, Aufträge an die Werkbank"""
    import flexano.devkit as devkit
    fragen, auftraege, codes, baenke, blicke = [], [], list(codes), list(baenke), list(blicke)

    def naechste(liste):
        x = liste.pop(0) if len(liste) > 1 else liste[0]
        if isinstance(x, Exception):
            raise x
        return x

    async def ask(system, user):
        fragen.append(user)
        return f"TITEL: Teil\n```javascript\n{naechste(codes)}\n```"

    async def bench(task, files=None):
        auftraege.append((task, dict(files or {})))
        return naechste(baenke)

    async def look(preview, request):
        return naechste(blicke)
    monkeypatch.setattr(devkit, "_ask", ask)
    monkeypatch.setattr(modell3d, "bench", bench)
    monkeypatch.setattr(modell3d, "look", look)
    return fragen, auftraege


def test_schwebendes_wird_einmal_gemeldet(monkeypatch):
    fragen, _ = ersetzen(monkeypatch, ["H.a()", "H.b()"], [_fertig(schwebt=["Kugel bei 0 / 80 / 0"])])
    r = run(modell3d.build("Wolke über Haus", "schwebt"))
    assert r["ok"] and "Kugel bei 0 / 80 / 0" in fragen[1] and len(fragen) == 2 and not r["remaining"]  # beim zweiten Mal ist es Absicht


def test_letzter_guter_stand_bleibt(monkeypatch):
    from flexano.providers import ProviderError
    ersetzen(monkeypatch, ["H.gut()", "H.kaputt()"], [_fertig(), {"ok": False, "error": "SyntaxError"}], ["Der Henkel fehlt", ""])
    r = run(modell3d.build("Tasse", "guter stand"))
    assert r["ok"] and (Path(r["path"]) / "bauplan.js").read_text("utf-8") == "H.gut()"
    ersetzen(monkeypatch, ["H.gut()", ProviderError("429: Tageslimit", kind="tag")], [_fertig()], ["Der Henkel fehlt"])
    assert run(modell3d.build("Tasse", "ohne modell"))["ok"]
    fragen, _ = ersetzen(monkeypatch, ["H.gut()"], [{"ok": False, "browser": False, "error": "Hier gibt es keinen Browser."}])
    r = run(modell3d.build("Tasse", "ohne browser"))
    assert not r["ok"] and "keinen Browser" in r["error"] and len(fragen) == 1  # daran ändert Nachbessern nichts


def test_angehaengte_teile_bleiben_beim_aendern(monkeypatch, tmp_path):
    (tmp_path / "farben").mkdir()
    (tmp_path / "farben" / "holz.png").write_bytes(b"png")
    (tmp_path / "Mein Teil.obj").write_text("mtllib teil.mtl\nv 0 0 0\n", "utf-8")
    (tmp_path / "teil.mtl").write_text("newmtl a\nmap_Kd -s 1 1 1 farben/holz.png\nmap_Ks ../../geheim.png\n", "utf-8")
    fragen, auftraege = ersetzen(monkeypatch, ["await H.load('Mein_Teil.obj')"], [_fertig()])
    res = run(TOOLS["model3d_create"].fn({"request": "Halter für mein Teil", "name": "mit teil", "attach": [str(tmp_path / "Mein Teil.obj")]}, None))
    assert "✅" in res and "benutzbar): Mein_Teil.obj\n" in fragen[0] + "\n" and set(auftraege[0][1]) == {"Mein_Teil.obj", "teil.mtl", "farben/holz.png"}
    run(TOOLS["model3d_create"].fn({"request": "höher", "name": "mit teil"}, None))
    assert set(auftraege[1][1]) == set(auftraege[0][1]) and all(p.is_file() for p in auftraege[1][1].values())  # liegt jetzt beim Modell


def test_wirft_beim_zuruecksetzen_nichts_weg(monkeypatch):
    ersetzen(monkeypatch, ["H.eins()", "H.zwei()"], [_fertig()])
    d = Path(run(modell3d.build("Haken", "haken"))["path"])
    (d / "notiz.txt").write_text("meins", "utf-8")
    run(modell3d.build("dicker", "haken"))
    assert "Papierkorb" in modell3d.rollback("haken") and (d / "bauplan.js").read_text("utf-8") == "H.eins()" and (d / "notiz.txt").exists()
    neuere = next(e for e in papierkorb.liste() if "neuere Fassung" in e["titel"])
    papierkorb.zurueck(neuere["id"])
    assert (modell3d.root() / "haken-neuere-fassung" / "bauplan.js").read_text("utf-8") == "H.zwei()"


class Meshy:
    """Meshys Schnittstelle im Kleinen."""

    def __init__(self, **anders):
        self.anfragen, self.anders = [], anders

    def __call__(self, req: httpx.Request):
        self.anfragen.append(req)
        p = req.url.path
        if req.method == "POST":
            return self.anders.get("start") or httpx.Response(202, json={"id": "auftrag1"})
        if p == "/openapi/v2/tasks/auftrag1":
            n = sum(r.url.path == p for r in self.anfragen)
            if n < 3:
                return httpx.Response(500 if n == 2 else 200, json={"status": "IN_PROGRESS", "progress": 40})
            return self.anders.get("ende") or httpx.Response(200, json={"status": "SUCCEEDED", "output": {"model_urls": {"glb": "https://assets.meshy.ai/x.glb?sig=1"}}})
        return httpx.Response(200, content=self.anders.get("datei", b"glTF-von-meshy"))


@pytest.fixture
def mit_meshy(monkeypatch):
    def an(**anders):
        m = Meshy(**anders)
        monkeypatch.setattr(modell3d, "HTTP_TRANSPORT", httpx.MockTransport(m))
        monkeypatch.setattr(modell3d, "meshy_key", lambda: "msy_geheim")
        return m
    return an


def test_meshy_liefert_ein_modell(mit_meshy, monkeypatch):
    m = mit_meshy()
    fragen, auftraege = ersetzen(monkeypatch, ["await H.load('original.glb')"], [_fertig()])
    res = run(TOOLS["model3d_create"].fn({"request": "ein Hund", "mode": "meshy"}, None))
    d = modell3d.mdir("ein-hund")
    assert "✅" in res and (d / "modell.glb").read_bytes() == b"glTF-von-meshy" and (d / "modell.stl").exists() and not (d / "bauplan.js").exists()
    assert json.loads(m.anfragen[0].content)["prompt"] == "ein Hund" and "authorization" in m.anfragen[0].headers
    assert m.anfragen[-1].url.host == "assets.meshy.ai" and "authorization" not in m.anfragen[-1].headers  # fremder Server: Schlüssel bleibt hier
    # Ändern mit der Text-KI baut auf dem Meshy-Modell auf
    run(TOOLS["model3d_create"].fn({"request": "auf einen Sockel stellen", "name": "ein-hund", "mode": "code"}, None))
    assert "original.glb" in fragen[0] and "original.glb" in auftraege[-1][1] and (d / "original.glb").read_bytes() == b"glTF-von-meshy"


@pytest.mark.parametrize("anders, wort", [
    ({"start": httpx.Response(401, json={"code": "api_key_invalid", "message": "bad"})}, "ungültig"), ({"start": httpx.Response(402, json={"code": "insufficient_credits"})}, "Guthaben"),
    ({"start": httpx.Response(402, json={"code": "plan_upgrade_required"})}, "bezahlten"), ({"start": httpx.Response(502, text="<html>")}, "502"),
    ({"ende": httpx.Response(200, json={"status": "FAILED", "task_error": {"code": "moderation_blocked", "message": "nope"}})}, "lehnt"), ({"datei": b"<html>"}, "abholen")])
def test_meshy_fehler_sind_verstaendlich(mit_meshy, monkeypatch, anders, wort):
    mit_meshy(**anders)
    ersetzen(monkeypatch, ["x"], [_fertig()])
    res = run(TOOLS["model3d_create"].fn({"request": "geht schief", "mode": "meshy"}, None))
    assert wort in res and "msy_" not in res and not modell3d.mdir("geht-schief").exists()


def test_meshy_als_vorgabe_fragt_auch(monkeypatch):
    monkeypatch.setattr(modell3d, "meshy_key", lambda: "msy_geheim")
    settings.set("media.model3d", "meshy")
    try:
        assert "Meshy" in TOOLS["model3d_create"].needs_approval({"request": "ein Hund"}) and TOOLS["model3d_create"].needs_approval({"request": "x", "mode": "code"}) is None
        monkeypatch.setattr(modell3d, "meshy_key", lambda: "")
        assert TOOLS["model3d_create"].needs_approval({"request": "ein Hund"}) is None  # ohne Schlüssel baut die Text-KI
    finally:
        settings.set("media.model3d", "code")


def test_modell_loeschen_geht_in_den_papierkorb(monkeypatch):
    from fastapi.testclient import TestClient

    from flexano import server
    ersetzen(monkeypatch, ["H.eins()"], [_fertig()])
    run(modell3d.build("Haken", "wegwerfen"))
    c = TestClient(server.app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))
    assert any(m["name"] == "wegwerfen" for m in c.get("/api/modelle3d").json()["items"])
    r = c.delete("/api/modelle3d/wegwerfen").json()
    assert r["ok"] and not modell3d.mdir("wegwerfen").exists() and c.delete("/api/modelle3d/wegwerfen").status_code == 404
    papierkorb.zurueck(r["papierkorb"])
    assert (modell3d.mdir("wegwerfen") / "modell.glb").exists()


# ------------------------------------------------------------------ echte Werkbank (unsichtbarer Browser)
@functools.lru_cache
def _echte_werkbank():
    try:
        import playwright  # noqa: F401
    except ImportError:
        pytest.skip("kein Playwright")
    res = run(modell3d.bench({"code": BOX, "export": ["glb", "stl", "obj"]}))
    if not res.get("ok") and ("Executable" in str(res.get("error")) or "browser" in str(res.get("error")).lower()):
        pytest.skip(str(res.get("error"))[:120])
    return res


def test_echte_werkbank_baut_und_exportiert():
    res = _echte_werkbank()
    assert res["ok"], res.get("error")
    assert res["stats"]["size"] == [10, 25, 30] and res["stats"]["meshes"] == 2 and res["stats"]["triangles"] > 50
    glb = base64.b64decode(res["files"]["glb"])
    assert glb[:4] == b"glTF"
    stl = base64.b64decode(res["files"]["stl"])
    assert len(stl) == 84 + 50 * struct.unpack("<I", stl[80:84])[0]  # gültige binäre STL
    assert res["files"]["obj"].count("\nv ") > 20
    assert res["preview"].startswith("data:image/png;base64,")


def test_echte_werkbank_meldet_fehler():
    async def alle():
        return await asyncio.gather(*(modell3d.bench({"code": c, "export": []}) for c in ("H.box(1,2", "// nichts", "await fetch('https://example.com')")))
    kaputt, nichts, internet = run(alle())
    if kaputt.get("browser") is False:
        pytest.skip(kaputt["error"])
    assert not kaputt["ok"] and kaputt["error"] and not nichts["ok"] and "leer" in nichts["error"]
    assert not internet["ok"]  # kein Internet in der Werkbank


def test_anhang_und_umwandeln(tmp_path):
    res = _echte_werkbank()
    stl = tmp_path / "teil.stl"
    stl.write_bytes(base64.b64decode(res["files"]["stl"]))
    work = Path(settings.get("tools.workdir"))
    up = work / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    f = up / "teil.stl"
    f.write_bytes(stl.read_bytes())
    notes, images = run(features.prepare_attachments([{"path": str(f), "name": "teil.stl"}], "Was ist das?"))
    assert "3D-Modell angehängt" in notes and "10 × 25 × 30" in notes and images
    ziel = work / "teil.glb"
    ziel.write_bytes(b"gibt es schon")
    out = run(TOOLS["model3d_convert"].fn({"path": str(f), "format": "glb"}, None))
    neu = Path(out.split(": ", 1)[1])
    assert "✅" in out and neu.read_bytes()[:4] == b"glTF" and ziel.read_bytes() == b"gibt es schon"  # nichts überschrieben


def _achsen(stl: bytes):
    """Ausdehnung einer binären STL-Datei je Achse: [(min, max), …]"""
    n = struct.unpack("<I", stl[80:84])[0]
    p = [struct.unpack("<9f", stl[84 + 50 * i + 12:84 + 50 * i + 48]) for i in range(n)]
    return [(round(min(min(t[k::3]) for t in p), 1), round(max(max(t[k::3]) for t in p), 1)) for k in range(3)]


def test_echte_werkbank_schrift_masse_und_nachbarn(tmp_path):
    """Mehrere Werkbänke auf einmal: Schrift mit Umlauten, stehend für den Drucker, Schwebendes, Dateien mit Farben daneben."""
    from PIL import Image
    Image.new("RGB", (4, 4), "red").save(tmp_path / "rot.png")
    (tmp_path / "kasten.mtl").write_text("newmtl r\nmap_Kd rot.png\n", "utf-8")
    (tmp_path / "kasten.obj").write_text("mtllib kasten.mtl\nv 0 0 0\nv 20 0 0\nv 0 30 0\nv 0 0 10\nvt 0 0\nvt 1 0\nvt 0 1\nusemtl r\nf 1/1 2/2 3/3\nf 1/1 2/2 4/3\n", "utf-8")
    punkte = struct.pack("<9f", 0, 0, 0, 0.02, 0, 0, 0, 0.03, 0)
    (tmp_path / "form daten.bin").write_bytes(punkte)
    (tmp_path / "dreieck.gltf").write_text(json.dumps({
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}], "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [0.02, 0.03, 0]}],
        "bufferViews": [{"buffer": 0, "byteLength": 36}], "buffers": [{"uri": "form%20daten.bin", "byteLength": 36}]}), "utf-8")
    schild = """const [b, h] = H.textSize("Größe Ä 8", 10); H.box(b + 10, 30, 3, "#223344", [0, 15, 0]); H.text("Größe Ä 8", 10, 2, "#ffcc33", [0, 15, 2]); H.sphere(4, "#f00", [0, 70, 0]);"""

    async def alle():
        return await asyncio.gather(modell3d.bench({"code": schild, "export": ["stl"]}), modell3d.inspect(tmp_path / "kasten.obj"), modell3d.inspect(tmp_path / "dreieck.gltf"))
    s, obj, gltf = run(alle())
    if s.get("browser") is False:
        pytest.skip(s["error"])
    assert s["ok"], s.get("error")
    x, y, z = _achsen(base64.b64decode(s["files"]["stl"]))
    assert z == (0, 74) and abs(x[1] - x[0] - s["stats"]["size"][0]) < 0.3 and x[1] > 30 and y[1] - y[0] < 10  # für den Drucker zeigt z nach oben
    assert len(s["schwebt"]) == 1 and s["bild"].startswith("data:image/png;base64,") and s["bild"] != s["preview"]
    assert obj["ok"] and obj["stats"]["size"] == [20, 30, 10] and gltf["ok"] and gltf["stats"]["size"][:2] == [20, 30]  # glTF rechnet in Metern
