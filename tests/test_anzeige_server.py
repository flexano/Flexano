"""Tests: Anzeige, Fernzugriff und Server-Grundlagen – fremde Seiten kommen nie ans Dashboard, der Tunnel heilt sich selbst,
hochgeladene Dateien überschreiben nichts, nichts bleibt hängen.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from flexano import ablage, features, osapi, prozesse, remote, server, viewer  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.fehler import Eingabefehler  # noqa: E402

LOCAL = ("127.0.0.1", 50000)


def pc(**kopf) -> TestClient:
    return TestClient(server.app, base_url="http://localhost:8765", client=LOCAL, headers=kopf, raise_server_exceptions=False)


@pytest.fixture
def arbeit(tmp_path):
    vorher = settings.get("tools.workdir")
    settings.set("tools.workdir", str(tmp_path))
    yield tmp_path
    settings.set("tools.workdir", vorher)
    viewer.leeren()


# ------------------------------------------------------------------ Anzeige
def test_adressen_nur_http():
    for boese in ("javascript:alert(1)", "data:text/html,<script>1</script>", "file:///etc/passwd", " JavaScript:alert(1)", "http://", "https:// x"):
        with pytest.raises(Eingabefehler):
            viewer.register(url=boese)
    assert pc().post("/api/show", json={"url": "javascript:alert(1)"}).status_code == 400
    assert viewer.register(url="https://example.org/a")["kind"] == "url"
    viewer.leeren()


def test_webseiten_laufen_eingesperrt(arbeit):
    (arbeit / "seite.html").write_text("<h1>Hallo</h1><script>parent.fetch('/api/settings')</script>")
    (arbeit / "bild.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>")
    (arbeit / "notiz.txt").write_text("Text")
    i = pc().post("/api/show", json={"path": str(arbeit / "seite.html")}).json()["id"]
    for adresse in (f"/api/show/{i}/file", f"/api/show/{i}/seite", f"/api/show/{i}/bild.svg", f"/api/file?path={arbeit}/seite.html", f"/api/file?path={arbeit}/bild.svg"):
        r = pc().get(adresse)
        assert r.status_code == 200 and r.headers["content-security-policy"].startswith("sandbox ") and "allow-same-origin" not in r.headers["content-security-policy"], adresse
    r = pc().get(f"/api/file?path={arbeit}/notiz.txt")
    assert "sandbox" not in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff"


def test_seite_bringt_ihr_zubehoer_mit(arbeit):
    d = arbeit / "web"
    (d / "css").mkdir(parents=True)
    (d / "css/stil.css").write_text("body{background:url(../bild.png)} p{color:url(https://fremd.example/x.png)}")
    (d / "app.js").write_text("console.log('</script>');")
    (d / "bild.png").write_bytes(b"\x89PNG123")
    (arbeit / "geheim.txt").write_text("nicht mitnehmen")
    (d / "index.html").write_text('<head><link rel="stylesheet" href="css/stil.css?v=2"><link rel=icon href=bild.png></head><img alt="a" src="bild.png"><img src="../geheim.txt">'
                                  '<script defer src="app.js"></script><script src="https://cdn.example/x.js"></script><style>h1{background:url("/bild.png")}</style>')
    html = viewer.seite({"path": str(d / "index.html")})
    assert html.count("data:image/png;base64,iVBORw==") == 0 and html.count("data:image/png;base64,") == 3
    assert "<style>\nbody{background" in html and "console.log('<\\/script>');" in html and 'src="https://cdn.example/x.js"' in html and "https://fremd.example/x.png" in html
    assert "nicht mitnehmen" not in html and 'src="../geheim.txt"' in html and "bmljaHQ" not in html
    assert viewer.seite({"html": "<b>direkt</b>"}) == "<b>direkt</b>"
    with pytest.raises(Eingabefehler):
        viewer.seite({"path": str(arbeit / "geheim.txt")})


def test_grosse_dateien_nur_der_anfang(arbeit, monkeypatch):
    f = arbeit / "protokoll"
    f.write_bytes(("ä" * 5000).encode() + b"x" * 3_000_000)
    assert viewer.kind_of(str(f)) == "text"
    text = viewer.text_of({"path": str(f)}, 1000)
    assert text.startswith("ä" * 1000) and "gekürzt" in text and len(text) < 1100
    (arbeit / "alt.txt").write_bytes("Größe".encode("cp1252"))
    assert viewer.text_of({"path": str(arbeit / "alt.txt")}) == "Größe"
    (arbeit / "b.bin").write_bytes(b"\0\1\2")
    assert viewer.kind_of(str(arbeit / "b.bin")) == "other"


def test_ordner_verlauf_und_geloeschte_dateien(arbeit):
    (arbeit / "z").mkdir()
    (arbeit / "a.txt").write_text("1")
    o = viewer.register(path=str(arbeit))
    assert [x["name"] for x in o["files"]] == ["z", "a.txt"] and o["mehr"] == 0
    a, b = viewer.register(path=str(arbeit / "a.txt")), viewer.register(path=str(arbeit / "a.txt"))
    assert a["id"] == b["id"] and len(viewer.all_items()) == 2
    (arbeit / "a.txt").unlink()
    assert pc().get(f"/api/show/{a['id']}/text").status_code == 404 and pc().get(f"/api/show/{a['id']}/file").status_code == 404
    pc().delete(f"/api/show/{a['id']}")
    assert [x["id"] for x in viewer.all_items()] == [o["id"]]


def test_kaputter_verlauf_wird_nicht_ueberschrieben(arbeit):
    ablage.write_text(viewer.FILE, "{kaputt")
    viewer.register(html="<b>neu</b>")
    assert len(viewer.all_items()) == 1 and list(viewer.FILE.parent.glob("shown.json.kaputt-*"))


def test_office_vorschau_mit_eigenem_profil(arbeit, monkeypatch):
    f = arbeit / "brief.docx"
    f.write_bytes(b"PK")
    rufe = []

    async def run(cmd, **k):
        cmd = [str(c) for c in cmd]
        rufe.append(cmd)
        (Path(cmd[cmd.index("--outdir") + 1]) / "brief.pdf").write_bytes(b"%PDF-1")
        return prozesse.Result(0, b"")
    monkeypatch.setattr(prozesse, "run", run)
    monkeypatch.setattr(osapi, "libreoffice", lambda: "soffice")
    pdf = asyncio.run(viewer.office_pdf({"path": str(f)}))
    assert pdf.read_bytes() == b"%PDF-1" and any(x.startswith("-env:UserInstallation=file://") for x in rufe[0]) and not list(viewer.CACHE.glob("umwandeln-*"))
    asyncio.run(viewer.office_pdf({"path": str(f)}))
    assert len(rufe) == 1  # beim zweiten Mal aus dem Speicher

    async def haengt(cmd, **k):
        return prozesse.Result(None, b"", timed_out=True)
    monkeypatch.setattr(prozesse, "run", haengt)
    (arbeit / "zwei.docx").write_bytes(b"PK2")
    with pytest.raises(RuntimeError, match="zu lange"):
        asyncio.run(viewer.office_pdf({"path": str(arbeit / "zwei.docx")}))
    assert not list(viewer.CACHE.glob("umwandeln-*"))
    monkeypatch.setattr(osapi, "libreoffice", lambda: "")
    with pytest.raises(Eingabefehler, match="LibreOffice"):
        asyncio.run(viewer.office_pdf({"path": str(arbeit / "zwei.docx")}))


# ------------------------------------------------------------------ Tunnel
class Tunnel:
    """Nachbau des Tunnel-Programms: meldet eine Adresse und läuft, bis man es beendet."""

    def __init__(self, nr: int, adresse: bool = True):
        self.returncode, self._zeilen, self._ende = None, [b"INF Requesting new quick Tunnel on trycloudflare.com...\n", b"INF GET https://api.trycloudflare.com/tunnel\n"], asyncio.Event()
        if adresse:
            self._zeilen.append(f"INF |  https://tunnel-nummer-{nr}.trycloudflare.com  |\n".encode())
        else:
            self.aus(1)
        self.stdout = self

    async def readline(self):
        if self._zeilen:
            return self._zeilen.pop(0)
        await self._ende.wait()
        return b""

    def aus(self, code=0):
        self.returncode = code
        self._ende.set()

    terminate = kill = aus

    async def wait(self):
        await self._ende.wait()
        return self.returncode


@pytest.fixture
def tunnel(monkeypatch):
    gestartet, plan = [], []

    async def starten(*cmd, **k):
        p = Tunnel(len(gestartet) + 1, plan.pop(0) if plan else True)
        gestartet.append(p)
        return p

    async def nichts():
        pass
    programm = Path(tempfile.mkdtemp(prefix="flexano-test-")) / "cloudflared"
    programm.write_text("")
    monkeypatch.setattr(remote.asyncio, "create_subprocess_exec", starten)
    monkeypatch.setattr(remote, "_cf", lambda: programm)
    monkeypatch.setattr(remote, "_tunnel_changed", nichts)
    monkeypatch.setattr(remote, "PAUSEN", (0.01, 0.02))
    monkeypatch.setattr(remote, "_SPERRE", asyncio.Lock())
    remote.STATE.update(proc=None, url="", error="", gewollt=False)
    settings.set("server.password", "ein-sehr-langes-test-passwort")
    yield gestartet, plan
    remote.STATE.update(proc=None, url="", error="", gewollt=False)
    settings.set("server.password", "")
    settings.set("remote.tunnel_auto", False)


async def bis(bedingung, sekunden=3.0):
    ende = asyncio.get_running_loop().time() + sekunden
    while not bedingung():
        assert asyncio.get_running_loop().time() < ende, "nicht rechtzeitig"
        await asyncio.sleep(0.005)


def test_tunnel_heilt_sich_selbst(tunnel):
    gestartet, plan = tunnel

    async def go():
        st = await remote.start_tunnel()
        assert st["tunnel"] and st["tunnel_url"] == "https://tunnel-nummer-1.trycloudflare.com" and settings.get("remote.tunnel_auto")
        plan.extend([False, False])  # zwei Versuche schlagen fehl, der dritte klappt
        gestartet[0].aus(1)
        await bis(lambda: remote.STATE["url"] == "https://tunnel-nummer-4.trycloudflare.com")
        assert settings.get("remote.tunnel_auto") and remote.status()["tunnel"] and len(gestartet) == 4
        st = await remote.stop_tunnel()
        assert not st["tunnel"] and not st["tunnel_wartet"] and not settings.get("remote.tunnel_auto") and gestartet[3].returncode is not None
        await asyncio.sleep(0.06)
        assert len(gestartet) == 4  # bewusst aus bleibt aus
    asyncio.run(go())


def test_tunnel_startet_nicht_dann_bleibt_die_vorliebe(tunnel):
    gestartet, plan = tunnel
    settings.set("remote.tunnel_auto", True)

    async def go():
        plan.append(False)
        st = await remote.start_tunnel()
        assert not st["tunnel"] and "Internet" in st["error"] and settings.get("remote.tunnel_auto")  # früher schaltete ein Fehlversuch ihn für immer ab
        plan.extend([False, False])
        await remote.autostart_tunnel()  # beim Hochfahren ist das WLAN oft noch nicht da
        assert remote.status()["tunnel"] and len(gestartet) == 4
        remote.zumachen()
        assert gestartet[3].returncode is not None and settings.get("remote.tunnel_auto")
        await asyncio.sleep(0.05)
        assert len(gestartet) == 4
    asyncio.run(go())


def test_zertifikat_wird_vor_ablauf_erneuert(monkeypatch):
    monkeypatch.setattr(remote, "vpn_ip", lambda: "")
    monkeypatch.setattr(remote, "lan_ip", lambda: "192.168.7.7")
    crt, key = remote.tls_files()
    erst = Path(crt).read_bytes()
    assert remote.tls_files() == (crt, key) and Path(crt).read_bytes() == erst and (osapi.IS_WIN or Path(key).stat().st_mode & 0o077 == 0)
    Path(crt).write_text("kaputt")
    remote.tls_files()
    assert b"BEGIN CERTIFICATE" in Path(crt).read_bytes()
    Path(crt).unlink()
    monkeypatch.setattr(remote, "GUELTIG", 20)
    remote.tls_files()
    kurz = Path(crt).read_bytes()
    monkeypatch.setattr(remote, "GUELTIG", 825)
    remote.tls_files()
    lang = Path(crt).read_bytes()
    assert lang != kurz and remote.tls_files() and Path(crt).read_bytes() == lang


# ------------------------------------------------------------------ Server
def test_passwort_im_klartext_nur_am_pc():
    settings.set("server.password", "ein-sehr-langes-test-passwort")
    try:
        assert pc().get("/api/remote").json()["password"] == "ein-sehr-langes-test-passwort"
        tok = server._new_session(None, "device")
        r = pc(**{"cf-connecting-ip": "203.0.113.7", "x-flexano-token": tok}).get("/api/remote")
        assert r.status_code == 200 and r.json()["password"] == "" and r.json()["password_set"]
        r = TestClient(server.app, base_url="http://192.168.1.5:8765", client=("192.168.1.9", 5), headers={"x-flexano-token": tok}).get("/api/remote")
        assert r.status_code == 200 and r.json()["password"] == ""
    finally:
        settings.set("server.password", "")


def test_fremde_seiten_duerfen_das_dashboard_nicht_einbetten():
    regel = pc().get("/").headers["content-security-policy"]
    assert regel.startswith("frame-ancestors 'self'") and "telegram.org" in regel and "*;" not in regel and " * " not in regel
    settings.set("server.allowed_hosts", "flexano.meinpc, böse;script-src *")
    try:
        regel = pc().get("/").headers["content-security-policy"]
        assert "https://flexano.meinpc:*" in regel and "script-src" not in regel
    finally:
        settings.set("server.allowed_hosts", "")


def test_aussehen_kann_kein_skript_einschleusen():
    vorher = settings.get("appearance.place")
    settings.set("appearance.place", "</script><script>alert(1)</script>")
    try:
        assert "</script><script>alert(1)" not in pc().get("/").text
    finally:
        settings.set("appearance.place", vorher or "")


def test_ereignisse_ohne_leiche_und_mit_neustart_der_verbindung():
    async def go():
        vorher = len(server._listeners)
        antwort = await server.events()
        assert len(server._listeners) == vorher  # wer sofort wieder weg ist, hinterlässt nichts
        strom = antwort.body_iterator
        assert (await strom.__anext__()).startswith(":") and len(server._listeners) == vorher + 1
        await server.broadcast({"type": "x", "text": "ä"})
        assert json.loads((await strom.__anext__())[6:]) == {"type": "x", "text": "ä"}
        for i in range(501):  # liest nicht mehr mit
            await server.broadcast({"n": i})
        assert len(server._listeners) == vorher
        rest = [x async for x in strom]
        assert len(rest) == 499  # alles Wartende kommt noch an, dann endet die Verbindung
    asyncio.run(go())


def test_eigener_anbieter_nimmt_seinen_schluessel_mit():
    c = pc()
    assert c.post("/api/providers/custom", json={"name": "Mein Server", "base_url": "meinserver"}).status_code == 400
    assert c.post("/api/providers/custom", json={"name": "Mein Server", "base_url": "https://ki.example/v1/"}).status_code == 200
    assert settings.get("custom_providers")["meinserver"]["base_url"] == "https://ki.example/v1"
    settings.add_api_key("meinserver", "schluessel-eins")
    settings.add_api_key("meinserver", "schluessel-zwei")
    assert len(settings.api_keys("meinserver")) == 2
    c.delete("/api/providers/custom/meinserver")
    assert settings.api_keys("meinserver") == [] and "meinserver" not in settings.get("custom_providers")


def test_teilen_ueberschreibt_nichts(arbeit):
    c = pc()
    for inhalt in (b"eins", b"zwei"):
        r = c.post("/api/share", data={"text": "Hallo"}, files={"files": ("foto.jpg", inhalt, "image/jpeg")}, follow_redirects=False)
        assert r.status_code == 303
    assert sorted(p.read_bytes() for p in (arbeit / "uploads").iterdir()) == [b"eins", b"zwei"]


def test_verstaendliche_fehler_statt_absturz(arbeit):
    c = pc()
    assert c.post("/api/todos", json={"text": "  "}).status_code == 400
    r = c.post("/api/apps/eigene", json={"title": "Test", "command": "python 'offen"})
    assert r.status_code == 400 and "Anführungszeichen" in r.json()["detail"]
    with pytest.raises(Eingabefehler):
        features.todo_add("")


def test_gespraech_umbenennen_und_nichts_anderes():
    from flexano import store
    sid = store.new_session(title="Alt")
    r = pc().patch(f"/api/sessions/{sid}", json={"title": "Neu", "summary": "untergeschoben", "sid": "x"})
    assert r.status_code == 200 and r.json()["title"] == "Neu" and not r.json()["summary"]


def test_anmeldungen_ueberleben_eine_kaputte_datei():
    settings.set("server.password", "ein-sehr-langes-test-passwort")
    try:
        ablage.write_text(server.SESSIONS_FILE, "{halb")
        assert server._load_sessions() == {}
        tok = server._new_session(None)
        assert server._session_ok(tok) and (osapi.IS_WIN or server.SESSIONS_FILE.stat().st_mode & 0o077 == 0)
        server._LOGIN_FAILS.clear()
        server._LOGIN_FAILS["alt"] = [1.0]
        server._fehlversuch("neu")
        assert list(server._LOGIN_FAILS) == ["neu"]
    finally:
        settings.set("server.password", "")
        server._LOGIN_FAILS.clear()


def test_kodierung_einer_probe():
    from flexano.dateien import _encoding
    assert _encoding("Größe".encode("cp1252"), whole=False) == "cp1252" and _encoding("Straß".encode("cp1252")) == "cp1252"
    assert _encoding("Größe".encode()[:3], whole=False) == "utf-8" and _encoding("Größe".encode()) == "utf-8"
