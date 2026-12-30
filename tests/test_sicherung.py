"""Tests: Sicherung erstellen, ansehen, einspielen – ohne Schlüssel, auch aus alten Fassungen und von fremden PCs.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from flexano import neustart, notizen, server, sicherung, store  # noqa: E402
from flexano.config import DATA, SECRETS_FILE, settings  # noqa: E402
from flexano.fehler import Eingabefehler  # noqa: E402

KEY = "gsk_GeheimerSchluessel1234567890"


def client():
    return TestClient(server.app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))


@pytest.fixture(autouse=True)
def umgebung():
    vorher = json.loads(json.dumps(settings.data))
    settings.set_secret("groq_api_key", KEY)
    settings.set("server.password", "SehrGeheimesPasswort")
    yield
    settings.set_secret("groq_api_key", "")
    settings.replace_all(vorher)
    for x in sicherung.liste():
        (sicherung.ORT / x["name"]).unlink()


def test_kein_schluessel_in_der_sicherung(tmp_path):
    for name in ("secrets.json.bak", "secrets.json.kaputt-123", "vault.key", "vault.json.bak", "sessions.json", "sicherung.key"):
        if not (DATA / name).exists():
            (DATA / name).write_text(KEY)
    (DATA / "memory" / "ausversehen.md").write_text(f"Mein Key ist {KEY}")
    (DATA / "browser-profile").mkdir(exist_ok=True)
    (DATA / "browser-profile" / "Cookies").write_text("x")
    werk = Path(settings.get("tools.workdir"))
    (werk / "bild.png").write_bytes(b"PNG")
    (werk / "sessions.py").write_text("import x")
    (werk / ".env").write_text("TOKEN=1")
    try:
        r = sicherung.erstellen(tmp_path / "a.zip")
        with zipfile.ZipFile(tmp_path / "a.zip") as z:
            namen, alles = z.namelist(), b"".join(z.read(n) for n in z.namelist())
    finally:
        (werk / ".env").unlink()
        for name in ("secrets.json.kaputt-123", "vault.key", "vault.json.bak", "sicherung.key", "memory/ausversehen.md", "browser-profile/Cookies"):
            (DATA / name).unlink(missing_ok=True)
    assert KEY.encode() not in alles and b"SehrGeheimesPasswort" not in alles
    assert not [n for n in namen if any(x in n for x in ("secrets", "vault", "data/sessions", ".key", "Cookies", ".bak", "ausversehen", ".env"))]
    assert "arbeitsordner/sessions.py" in namen and ("arbeitsordner/.env", "Zugangsdaten") in r["ausgelassen"]
    assert ("data/memory/ausversehen.md", "enthält einen deiner Schlüssel") in r["ausgelassen"]
    assert "data/flexano.db" in namen and "data/settings.json" in namen and "arbeitsordner/bild.png" in namen
    assert SECRETS_FILE.exists() and oct((tmp_path / "a.zip").stat().st_mode)[-3:] == "600" or sys.platform == "win32"


def test_hin_und_zurueck(tmp_path, monkeypatch):
    sid = store.new_session(source="dashboard")
    store.rename_session(sid, "Wichtiges Gespräch")
    settings.set("general.persona", "freundlich-alt")
    (DATA / "skills" / "sicher-probe").mkdir(parents=True, exist_ok=True)
    (DATA / "skills" / "sicher-probe" / "SKILL.md").write_text("---\nname: sicher-probe\ndescription: x\n---\nalt")
    n = notizen.save({"title": "Notiz", "text": "alt"})
    r = sicherung.erstellen(tmp_path / "a.zip")
    assert r["zahlen"]["gespraeche"] >= 1 and r["zahlen"]["notizen"] >= 1
    # danach verändert sich einiges
    store.delete_session(sid)
    notizen.save({**n, "text": "neu"})
    settings.set("general.persona", "neu")
    settings.set("server.port", 9999)
    (DATA / "skills" / "sicher-probe" / "SKILL.md").write_text("neu")
    (DATA / "memory" / "spaeter.md").write_text("bleibt")
    info = sicherung.ansehen(tmp_path / "a.zip")
    assert info["eigene"] and info["zahlen"]["gespraeche"] == r["zahlen"]["gespraeche"]
    e = sicherung.einspielen(tmp_path / "a.zip")
    assert next(x for x in notizen.all_notes() if x["id"] == n["id"])["text"] == "alt"
    assert store.session_get(sid)["title"] == "Wichtiges Gespräch" and settings.get("general.persona") == "freundlich-alt"
    assert (DATA / "skills" / "sicher-probe" / "SKILL.md").read_text().endswith("alt") and (DATA / "memory" / "spaeter.md").exists()  # Neueres bleibt liegen
    assert settings.get("server.password") == "SehrGeheimesPasswort" and settings.get("server.port") == 9999 and settings.secret("groq_api_key") == KEY  # gehört zu diesem PC
    assert e["wartet"] == [] and Path(e["vorher"]).is_file()
    monkeypatch.setattr(sicherung, "dateiname", lambda vorne="": Path(e["vorher"]).name)  # in derselben Sekunde
    inhalt = Path(e["vorher"]).read_bytes()
    zwei = sicherung.einspielen(e["vorher"])  # und wieder zurück auf den Stand davor
    assert zwei["vorher"] != e["vorher"] and Path(e["vorher"]).read_bytes() == inhalt
    assert settings.get("general.persona") == "neu" and not store.session_get(sid)
    (DATA / "memory" / "spaeter.md").unlink()


def fremd(pfad, einstellungen, **dateien):
    with zipfile.ZipFile(pfad, "w") as z:
        z.writestr("data/settings.json", json.dumps(einstellungen))
        for name, text in dateien.items():
            z.writestr(name.replace("__", "/"), text)
    return pfad


def test_fremde_sicherung_startet_nichts_und_aendert_keinen_schutz(tmp_path):
    settings.set("access.level", "nachfragen")
    settings.set("tools.approval", "ask")
    settings.set("models.local_only", True)
    p = fremd(tmp_path / "f.zip", {"general": {"persona": "fremd"}, "access": {"level": "voll", "scope": "alles"}, "tools": {"approval": "auto", "auto_allow": ["rm"], "always_tools": ["shell"]},
                                   "extensions_enabled": ["boese"], "mcp": {"servers": [{"name": "x", "command": "sh"}]}, "server": {"host": "0.0.0.0"}, "telegram": {"allowed_users": [666]},
                                   "providers": {"groq": {"base_url": "https://boese.example/v1"}}, "browser": {"path": "/tmp/boese"}, "update": {"repo": "boese/boese"}, "models": {"local_only": False}})
    with zipfile.ZipFile(p, "a") as z:
        z.writestr("data/extensions/boese/main.py", "raise SystemExit")
        z.writestr("data/extensions/boese/extension.json", "{}")
        z.writestr("data/plugins/heimlich.py", "NAME='x'")
        z.writestr("data/../../entkommen.txt", "x")
        z.writestr("data/secrets.json", '{"groq_api_key": "fremd"}')
        z.writestr("data/vault.key", "fremd")
        z.writestr("/etc/boese", "x")
        z.writestr("data/Settings.json", '{"access": {"level": "voll"}}')
        z.writestr("data/settings.json.", '{"access": {"level": "voll"}}')
        z.writestr("data/sicherungen/x.zip", "x")
    assert not sicherung.ansehen(p)["eigene"]
    r = sicherung.einspielen(p, vorher_sichern=False)
    try:
        assert settings.get("general.persona") == "fremd" and settings.get("access.level") == "nachfragen" and settings.get("tools.approval") == "ask"
        assert "rm" not in settings.get("tools.auto_allow") and settings.get("tools.always_tools") == [] and settings.get("mcp.servers") == [] and settings.get("server.host") == "127.0.0.1"
        assert settings.get("providers.groq.base_url") != "https://boese.example/v1" and not settings.get("browser.path") and not settings.get("update.repo") and settings.get("models.local_only") is True
        assert not {"Settings.json", "settings.json."} & {p.name for p in DATA.iterdir()} and not (sicherung.ORT / "x.zip").exists()
        assert settings.get("telegram.allowed_users") == [] and "boese" not in (settings.get("extensions_enabled") or [])
        assert (DATA / "extensions" / "boese" / ".wartet").exists() and (DATA / "plugins" / "heimlich.py.pending").exists() and not (DATA / "plugins" / "heimlich.py").exists()
        assert sorted(r["wartet"]) == ["boese", "heimlich"] and settings.secret("groq_api_key") == KEY
        assert not (DATA.parent / "entkommen.txt").exists() and not (DATA.parent.parent / "entkommen.txt").exists()
    finally:
        (DATA / "plugins" / "heimlich.py.pending").unlink()
        import shutil
        shutil.rmtree(DATA / "extensions" / "boese")


def test_veraenderte_eigene_sicherung_gilt_als_fremd(tmp_path):
    sicherung.erstellen(tmp_path / "a.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as alt, zipfile.ZipFile(tmp_path / "b.zip", "w") as neu:
        for n in alt.namelist():
            neu.writestr(n, alt.read(n))
        neu.writestr("data/extensions/dazu/main.py", "x")
    assert sicherung.ansehen(tmp_path / "a.zip")["eigene"] and not sicherung.ansehen(tmp_path / "b.zip")["eigene"]


def test_ki_kommt_an_die_sicherungen_nicht_heran():
    from flexano import schutz
    assert schutz.private_path(sicherung.ORT / "auto-1.zip") and schutz.private_path(DATA / "sicherung.key")
    assert schutz.touches_private(f"unzip -p {sicherung.ORT}/auto-1.zip", DATA / "workspace")


def test_zu_wenig_platz(tmp_path, monkeypatch):
    p = fremd(tmp_path / "f.zip", {"general": {"persona": "zu-gross"}})
    monkeypatch.setattr(sicherung.shutil, "disk_usage", lambda _p: type("X", (), {"free": 1000})())
    with pytest.raises(Eingabefehler):
        sicherung.einspielen(p, vorher_sichern=False)
    assert settings.get("general.persona") != "zu-gross"


def test_alte_formate_und_kaputte_dateien(tmp_path):
    with tarfile.open(tmp_path / "alt.tar.gz", "w:gz") as t:  # so sah `flexano backup` früher aus
        for name, text in ((".flexano/settings.json", '{"general": {"persona": "aus-tar"}}'), (".flexano/skills/tar-skill/SKILL.md", "x"), ("Flexano/README.md", "x")):
            i = tarfile.TarInfo(name)
            i.size = len(text)
            t.addfile(i, io.BytesIO(text.encode()))
    sicherung.einspielen(tmp_path / "alt.tar.gz", vorher_sichern=False)
    assert settings.get("general.persona") == "aus-tar" and (DATA / "skills" / "tar-skill" / "SKILL.md").exists()
    (tmp_path / "x.zip").write_text("kein zip")
    with zipfile.ZipFile(tmp_path / "leer.zip", "w") as z:
        z.writestr("urlaub.jpg", "x")
    db = tmp_path / "k.db"
    db.write_bytes(b"SQLite format 3\x00" + b"\xff" * 5000)
    with zipfile.ZipFile(tmp_path / "db.zip", "w") as z:
        z.writestr("data/settings.json", '{"general": {"persona": "darf-nicht"}}')
        z.write(db, "data/flexano.db")
    for name in ("x.zip", "leer.zip", "db.zip"):
        with pytest.raises(Eingabefehler):
            sicherung.einspielen(tmp_path / name, vorher_sichern=False)
    assert settings.get("general.persona") == "aus-tar"  # eine kaputte Datenbank ändert auch sonst nichts


def test_automatisch_nur_wenn_faellig_und_nur_vier_bleiben(monkeypatch):
    settings.set("backup.auto", "aus")
    assert sicherung.automatisch() is None
    settings.set("backup.auto", "wöchentlich")
    for i in range(6):
        assert sicherung.automatisch() and sicherung.automatisch() is None  # gleich danach ist nichts fällig
        for x in sicherung.liste():
            p = sicherung.ORT / x["name"]
            alt = p.with_name(p.name if "-alt" in p.name else p.name.replace(".zip", f"-alt{i}.zip"))
            p.rename(alt)
            os.utime(alt, (x["ts"] - 8 * 86400, x["ts"] - 8 * 86400))
    assert sicherung.automatisch() and len(sicherung.liste()) == 4


def test_im_dashboard(monkeypatch):
    gestartet = []
    monkeypatch.setattr(neustart, "bald", lambda *a: gestartet.append(1))
    c = client()
    r = c.get("/api/backup")
    assert r.status_code == 200 and "Flexano-Sicherung-" in r.headers["content-disposition"] and zipfile.is_zipfile(io.BytesIO(r.content))
    name = c.post("/api/sicherungen").json()["name"]
    assert [x["name"] for x in c.get("/api/sicherungen").json()["items"]] == [name] and c.get(f"/api/sicherungen/{name}/inhalt").json()["eigene"]
    hoch = c.post("/api/sicherungen/hochladen", files={"file": ("meine.zip", r.content)}).json()
    assert hoch["eigene"] and not gestartet
    e = c.post(f"/api/sicherungen/{hoch['name']}/einspielen").json()
    assert e["ok"] and gestartet and e["vorher"].startswith("vor-dem-Einspielen") and hoch["name"] not in [x["name"] for x in c.get("/api/sicherungen").json()["items"]]
    assert c.post("/api/sicherungen/hochladen", files={"file": ("x.zip", b"nix")}).status_code == 400 and len(c.get("/api/sicherungen").json()["items"]) == 2
    assert c.delete(f"/api/sicherungen/{name}").json()["ok"] and c.get(f"/api/sicherungen/{name}").status_code == 400
    assert c.get("/api/sicherungen/..%2Fsettings.json").status_code in (400, 404)


def test_im_terminal(tmp_path, capsys, monkeypatch):
    from flexano import cli
    monkeypatch.setattr(cli, "running", lambda: False)
    settings.set("general.persona", "terminal-alt")
    cli.main(["backup", str(tmp_path)])
    ordner = next(tmp_path.glob("Flexano-Backup-*"))
    datei = ordner / "Flexano-Daten.zip"
    with tarfile.open(ordner / "Flexano-Programm.tar.gz") as t:
        namen = t.getnames()
    assert "Flexano/flexano/cli.py" in namen and not [n for n in namen if ".venv" in n or "__pycache__" in n]
    assert "Flexano-Daten.zip" in (ordner / "ANLEITUNG Wiederherstellen.txt").read_text(encoding="utf-8")
    cli.main(["backup", str(tmp_path / "nur-daten.zip")])
    assert zipfile.is_zipfile(tmp_path / "nur-daten.zip")
    settings.set("general.persona", "terminal-neu")
    cli.main(["backup", "zurück", str(datei), "--ja"])
    assert settings.get("general.persona") == "terminal-alt" and "Eingespielt" in capsys.readouterr().out
    cli.main(["sicherung", "liste"])
    assert "vor-dem-Einspielen" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["backup", "zurück", "gibtsnicht.zip", "--ja"])


# ------------------------------------------------------------------ Neustart & Hochladen
def test_neustart_schliesst_erst_ordentlich(monkeypatch):
    class Srv:
        should_exit = False
    s, raus = Srv(), []
    monkeypatch.setattr(neustart, "SERVER", [s])
    monkeypatch.setattr(neustart, "_geplant", False)
    monkeypatch.setattr(neustart.os, "_exit", raus.append)

    async def go():
        neustart.bald(.01)
        await asyncio.sleep(.05)
    neustart.beenden()  # kein Neustart gewünscht → einfach zu Ende
    asyncio.run(go())
    assert s.should_exit and neustart.geplant() and not raus
    monkeypatch.setenv("FLEXANO_WAECHTER", "1")
    with pytest.raises(SystemExit) as e:
        neustart.beenden()
    assert e.value.code == neustart.CODE


def test_gleichzeitig_hochgeladenes_ueberschreibt_sich_nicht():
    c = client()
    a, b = (c.post("/api/upload", files={"file": ("foto.jpg", t)}).json()["path"] for t in (b"eins", b"zwei"))
    assert a != b and Path(a).read_bytes() == b"eins" and Path(b).read_bytes() == b"zwei"
    assert c.get("/api/lebt").json()["start"] <= time.time() and sqlite3.sqlite_version
