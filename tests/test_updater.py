"""Tests für Updates: Flexano muss Updates auch finden, wenn Git nicht installiert ist (Installation als ZIP).

Start:  python -m pytest tests -q
Läuft mit einem leeren, eigenen Datenordner (FLEXANO_HOME) – deine echten Daten werden nicht angefasst. Kein Internet nötig.
"""
from __future__ import annotations

import asyncio
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

# ein gemeinsamer, leerer Test-Datenordner für alle Testdateien (nie dein echter Flexano-Ordner)
HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano.config import settings  # noqa: E402
from flexano import ablage, updater  # noqa: E402


def _ohne_git(monkeypatch):
    def kein_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(updater.subprocess, "run", kein_git)
    monkeypatch.setattr(updater.shutil, "which", lambda name: None)
    settings.set("update.repo", "")
    updater.CACHE.clear()


def test_repo_ohne_git(monkeypatch):
    _ohne_git(monkeypatch)
    assert updater.repo() == updater.DEFAULT_REPO


def test_update_pruefen_ohne_git_stuerzt_nicht_ab(monkeypatch):
    _ohne_git(monkeypatch)
    monkeypatch.setattr(updater, "_http_json", lambda url: [{"tag_name": "v99.0.0", "body": "neu", "prerelease": False, "draft": False,
                                                              "tarball_url": "https://example.invalid/x.tar.gz", "zipball_url": ""}])
    info = updater.check(force=True)
    assert info["mode"] == "download"
    assert info["repo"] == updater.DEFAULT_REPO


def test_repository_nicht_erreichbar_klare_meldung(monkeypatch):
    _ohne_git(monkeypatch)

    def nicht_da(url):
        raise FileNotFoundError(url)
    monkeypatch.setattr(updater, "_http_json", nicht_da)
    info = updater.check(force=True)
    assert "nicht erreichbar" in info["error"] and "api.github.com" not in info["error"]


def test_git_befehl_ohne_git(monkeypatch):
    _ohne_git(monkeypatch)
    assert updater._git("status", check=False) == ""
    try:
        updater._git("status")
    except RuntimeError as e:
        assert "nicht installiert" in str(e)
    else:
        raise AssertionError("hätte einen Fehler melden müssen")



def test_update_trotz_umgeschriebener_historie(tmp_path, monkeypatch):
    """„Diverging branches“: alter Stand wird als Zweig aufgehoben, dann wird gewechselt – nichts geht verloren."""
    import shutil as _sh
    import subprocess as _sp

    import pytest
    if not _sh.which("git"):
        pytest.skip("kein git")

    def g(cwd, *a):
        return _sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
    origin, local = tmp_path / "origin", tmp_path / "local"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("alt", "utf-8")
    g(origin, "add", "-A")
    g(origin, "commit", "-q", "-m", "alt")
    g(tmp_path, "clone", "-q", str(origin), str(local))
    g(origin, "checkout", "-q", "--orphan", "neu")  # Historie neu geschrieben
    (origin / "a.txt").write_text("neu", "utf-8")
    g(origin, "add", "-A")
    g(origin, "commit", "-q", "-m", "neu")
    g(origin, "branch", "-M", "main")
    g(origin, "tag", "v9.0.0")
    g(local, "fetch", "-q", "--tags", "origin")
    old = g(local, "rev-parse", "HEAD")
    monkeypatch.setattr(updater, "ROOT", local)
    kept = updater.git_switch("v9.0.0", old)
    assert kept.startswith("flexano-vorher-") and (local / "a.txt").read_text("utf-8") == "neu"
    assert g(local, "rev-parse", kept) == old  # alter Stand ist noch da



def test_update_mit_eigenen_aenderungen_und_ohne_git_weg(tmp_path, monkeypatch):
    """Von Hand geänderte Dateien → beiseitelegen (stash) statt Abbruch; Git kaputt → direkt als Paket laden."""
    calls = []

    def fake_git(*a, check=True):
        calls.append(a)
        if a[0] == "status":
            return " M flexano/agent.py"
        if a[0] == "rev-parse":
            return "abc123"
        if a[0] == "merge":
            raise RuntimeError("fatal: Not possible to fast-forward")
        if a[0] == "reset":
            raise RuntimeError("kaputt")
        return ""
    monkeypatch.setattr(updater, "_git", fake_git)
    got = {}

    def fake_tar(url, log, **k):
        got["url"] = url
        return tmp_path / "alt"
    monkeypatch.setattr(updater, "_replace_from_tarball", fake_tar)
    monkeypatch.setattr(updater, "_backup", lambda: tmp_path / "backup")
    monkeypatch.setattr(updater, "selftest", lambda: (True, ""))
    monkeypatch.setattr(updater.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    monkeypatch.setattr(updater, "LAST", tmp_path / "last.json")
    monkeypatch.setattr(updater, "_check_version", lambda da, soll: None)
    info = {"mode": "git", "target": "v9.9.9", "channel": "stabil", "available": True, "latest": "9.9.9", "current": "1.0.0", "url": ""}
    updater.apply(log=lambda *_: None, info=info)
    assert any(c[0] == "stash" for c in calls)  # eigene Änderungen beiseitegelegt
    assert got.get("url", "").endswith("/tarball/v9.9.9")  # Ersatzweg: als Paket geladen


# ------------------------------------------------------------------ Ein kleines Flexano, an dem wirklich ausgetauscht wird
def _dateien(version: str, **mehr) -> dict:
    return {"flexano/__init__.py": f'__version__ = "{version}"\n', "flexano/server.py": "", "flexano/cli.py": "", "flexano/agent.py": f"STAND = {version!r}\n",
            "flexano/__main__.py": "", "flexano/web/seite.html": f"Seite {version}", "README.md": f"Flexano {version}", **mehr}


def _paket(dateien: dict) -> bytes:
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for name, text in dateien.items():
            i = tarfile.TarInfo(f"Flexano-abc123/{name}")
            i.size = len(text.encode())
            t.addfile(i, io.BytesIO(text.encode()))
    return b.getvalue()


def _stand(ordner: Path) -> dict:
    return {p.relative_to(ordner).as_posix(): p.read_text("utf-8") for p in sorted(ordner.rglob("*"))
            if p.is_file() and not {"__pycache__", ".git"} & set(p.parts)}


@pytest.fixture
def klein(tmp_path, monkeypatch):
    """Programm 1.0.0 mit einer eigenen Datei daneben. `klein.neu(...)` legt fest, was „GitHub“ liefert."""
    prog = tmp_path / "programm"
    for n, text in {**_dateien("1.0.0"), "alt.txt": "nur in 1.0.0", ".venv/lib.txt": "Umgebung"}.items():
        (prog / n).parent.mkdir(parents=True, exist_ok=True)
        (prog / n).write_text(text, "utf-8")
    for name, wert in {"ROOT": prog, "PKG": prog / "flexano", "STATE": tmp_path / "updates", "LAST": tmp_path / "updates" / "letztes-update.json",
                       "SPERRE": tmp_path / "updates" / "laeuft.json"}.items():
        monkeypatch.setattr(updater, name, wert)
    k = SimpleNamespace(prog=prog, pakete=[], log=[], paket=b"", gesichert=tmp_path / "sicherung")
    monkeypatch.setattr(updater, "_backup", lambda: k.gesichert)
    monkeypatch.setattr(updater, "_pakete", lambda: k.pakete.append(1) or "")
    monkeypatch.setattr(updater, "_download", lambda url: k.paket)
    settings.set("_update_kaputt", "")

    def neu(dateien: dict, latest: str = "2.0.0", **mehr):
        k.paket = _paket(dateien)
        return {"mode": "download", "channel": "stabil", "available": True, "latest": latest, "current": "1.0.0", "url": "https://example.invalid/x", "error": "", **mehr}
    k.neu = neu
    k.los = lambda info: updater.apply(k.log.append, info)
    yield k
    updater.CACHE.clear()


def test_update_und_wieder_zurueck(klein):
    vorher = _stand(klein.prog)
    r = klein.los(klein.neu(_dateien("2.0.0", **{"flexano/neu.py": "x = 1\n"})))
    assert (r["from"], r["to"]) == ("1.0.0", "2.0.0") and updater.current_version() == "2.0.0"
    jetzt = _stand(klein.prog)
    assert jetzt["flexano/web/seite.html"] == "Seite 2.0.0" and "flexano/neu.py" in jetzt
    assert jetzt["alt.txt"] and jetzt[".venv/lib.txt"]  # eigene Dateien und die Umgebung bleiben
    assert not [n for n in jetzt if n.endswith((".neu", ".alt"))] and len(klein.pakete) == 1
    assert updater.STAND == {"laeuft": False, "zeilen": [z.strip() for z in klein.log]} and klein.log[0].startswith("1/4")
    updater.rollback(lambda *_: None)
    assert _stand(klein.prog) == vorher and updater.last() is None
    assert settings.get("_update_kaputt") == "2.0.0"  # das automatische Update holt sie nicht gleich wieder
    with pytest.raises(RuntimeError, match="kein Update"):
        updater.rollback()


@pytest.mark.parametrize("kaputt", ["raise RuntimeError('kaputt')\n", "def (\n"])
def test_neue_version_startet_nicht_dann_zurueck(klein, kaputt):
    klein.los(klein.neu(_dateien("1.5.0"), "1.5.0"))
    vorher, merker = _stand(klein.prog), updater.last()
    with pytest.raises(RuntimeError, match="automatisch bei 1.5.0 geblieben"):
        klein.los(klein.neu(_dateien("2.0.0", **{"flexano/server.py": kaputt})))
    assert _stand(klein.prog) == vorher and updater.last() == merker  # „zurück“ gilt weiter für das gute Update davor


def test_neue_version_haengt_beim_start_dann_zurueck(klein, monkeypatch):
    vorher, echt = _stand(klein.prog), subprocess.run

    def run(cmd, **k):
        if "import flexano.server, flexano.cli, flexano.agent" in cmd:
            k["timeout"] = 1.5
        return echt(cmd, **k)
    monkeypatch.setattr(updater.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="nicht fertig"):
        klein.los(klein.neu(_dateien("2.0.0", **{"flexano/server.py": "import time\ntime.sleep(30)\n"})))
    assert _stand(klein.prog) == vorher and not updater.STAND["laeuft"]


def test_nacharbeit_zu_langsam_ist_kein_fehlschlag(klein, monkeypatch):
    echt = subprocess.run

    def run(cmd, **k):
        if "_nach_update" in cmd:
            raise subprocess.TimeoutExpired(cmd, 300)
        return echt(cmd, **k)
    monkeypatch.setattr(updater.subprocess, "run", run)
    assert klein.los(klein.neu(_dateien("2.0.0")))["to"] == "2.0.0"
    assert any("Nach-Update-Schritt" in z for z in klein.log)


def test_falsche_version_oder_kaputter_download_aendert_nichts(klein):
    vorher = _stand(klein.prog)
    with pytest.raises(updater.UpdateRefused, match="Angekündigt war Version 2.0.0"):
        klein.los(klein.neu(_dateien("0.9.0")))  # eine ältere Version untergeschoben
    info = klein.neu({"liesmich.txt": "etwas anderes"})
    with pytest.raises(RuntimeError, match="sieht nicht wie Flexano aus"):
        klein.los(info)
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        i = tarfile.TarInfo("Flexano-x/flexano/rohr")
        i.type = tarfile.FIFOTYPE
        t.addfile(i)
    klein.paket = b.getvalue()
    with pytest.raises(RuntimeError, match="Unsicherer Eintrag"):
        klein.los(info)
    assert _stand(klein.prog) == vorher and updater.last() is None


def test_platte_voll_beim_austauschen(klein, monkeypatch):
    vorher, echt = _stand(klein.prog), shutil.copytree

    def voll(src, dst, *a, **k):
        if str(dst).endswith("flexano.neu") and "flexano-update-" in str(src):
            echt(src, dst, *a, **k)
            raise OSError(28, "No space left on device")
        return echt(src, dst, *a, **k)
    monkeypatch.setattr(updater.shutil, "copytree", voll)
    with pytest.raises(RuntimeError, match="alter Stand wiederhergestellt"):
        klein.los(klein.neu(_dateien("2.0.0")))
    assert _stand(klein.prog) == vorher


def test_nie_zwei_updates_gleichzeitig(klein):
    info = klein.neu(_dateien("2.0.0"))
    with updater._allein():
        assert updater.SPERRE.exists() and updater.STAND["laeuft"]
        for was in (lambda: klein.los(info), updater.rollback):
            with pytest.raises(RuntimeError, match="läuft schon"):
                was()
    assert not updater.SPERRE.exists()
    fremd = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)  # ein Flexano im Terminal aktualisiert gerade
    try:
        ablage.write_json(updater.SPERRE, {"pid": fremd.pid, "ts": time.time()})
        with pytest.raises(RuntimeError, match="läuft schon"):
            klein.los(info)
    finally:
        fremd.communicate(b"\n")
    assert klein.los(info)["to"] == "2.0.0"  # es ist weg (abgestürzt) → die Sperre gilt nicht mehr


def test_warum_nachsehen_nicht_ging(monkeypatch):
    import httpx
    anfrage = httpx.Request("GET", "https://api.github.com/x")

    def status(code):
        return httpx.HTTPStatusError("…", request=anfrage, response=httpx.Response(code, request=anfrage))
    for e, wort in ((status(403), "in einer Stunde"), (status(502), "Störung (Fehler 502)"), (httpx.ConnectError("Name or service not known"), "hast du Internet"),
                    (RuntimeError("fatal: unable to access 'https://github.com/a/b/': Could not resolve host: github.com"), "hast du Internet"),
                    (RuntimeError("fatal: could not read Username for 'https://github.com': terminal prompts disabled"), "nicht öffentlich"), (ValueError("Komisch"), "Komisch")):
        assert wort in updater._woran(e, "a/b")


def _g(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(not shutil.which("git"), reason="kein git")
def test_git_update_nimmt_eigene_aenderungen_wieder_mit_zurueck(klein, tmp_path, monkeypatch):
    for k in ("AUTHOR", "COMMITTER"):  # git stash braucht einen Namen
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@t")
    p = klein.prog
    (p / ".gitignore").write_text("__pycache__\n.venv\n", "utf-8")
    _g(p, "init", "-q", "-b", "main")
    _g(p, "add", "-A")
    _g(p, "commit", "-q", "-m", "eins")
    alt = _g(p, "rev-parse", "HEAD")
    for n, text in _dateien("2.0.0").items():
        (p / n).write_text(text, "utf-8")
    _g(p, "commit", "-q", "-am", "zwei")
    _g(p, "tag", "v2.0.0")
    _g(p, "reset", "-q", "--hard", alt)
    (p / "README.md").write_text("von Hand geändert", "utf-8")
    info = {"mode": "git", "channel": "stabil", "available": True, "latest": "2.0.0", "current": "1.0.0", "target": "v2.0.0", "error": ""}
    with pytest.raises(updater.UpdateRefused):
        klein.los({**info, "latest": "3.0.0"})
    assert (p / "README.md").read_text("utf-8") == "von Hand geändert"  # abgelehnt heißt: gar nichts angefasst
    assert klein.los(info)["to"] == "2.0.0" and (p / "README.md").read_text("utf-8") == "Flexano 2.0.0"
    stand = _g(p, "rev-parse", "HEAD")
    _g(p, "commit", "-q", "--allow-empty", "-m", "danach weitergearbeitet")
    with pytest.raises(RuntimeError, match="noch einmal geändert"):  # sonst wäre die Arbeit von danach weg
        updater.rollback()
    _g(p, "reset", "-q", "--hard", stand)
    updater.rollback(lambda *_: None)
    assert updater.current_version() == "1.0.0" and (p / "README.md").read_text("utf-8") == "von Hand geändert"


def test_automatisch_nur_in_ruhe_und_nicht_immer_wieder(monkeypatch):
    from flexano import agent, live, push
    info = {"available": True, "latest": "9.9.9", "current": "1.0.0", "notes": "", "error": "", "mode": "download"}
    getan, gemeldet = [], []
    monkeypatch.setattr(updater, "check", lambda force=False: info)

    def scheitert(log, i):
        getan.append(i["latest"])
        raise RuntimeError("geht nicht")

    async def send(titel, *a, **k):
        gemeldet.append(titel)
    monkeypatch.setattr(updater, "apply", scheitert)
    monkeypatch.setattr(push, "send", send)
    settings.set("update.auto", True)
    settings.set("_update_told", "9.9.9")
    settings.set("_update_kaputt", "")
    try:
        for _ in range(3):
            asyncio.run(updater.periodic())
        assert getan == ["9.9.9"] and gemeldet == ["⬆️ Update ging nicht"]
        monkeypatch.setattr(live, "LIVE", SimpleNamespace(state="aus"))
        assert asyncio.run(updater._ruhe(0, 2))
        monkeypatch.setattr(live, "LIVE", SimpleNamespace(state="laeuft"))
        assert not asyncio.run(updater._ruhe(0, 2))
        monkeypatch.setattr(live, "LIVE", None)
        monkeypatch.setitem(agent.ACTIVE_RUNS, "x", {"session": "s"})
        assert not asyncio.run(updater._ruhe(0, 2))
    finally:
        for k in ("update.auto", "_update_told", "_update_kaputt"):
            settings.set(k, "" if k.startswith("_") else False)
