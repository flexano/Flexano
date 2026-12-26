"""Sicheres Speichern: nichts Halbes, nichts Verlorenes, Geheimes nur für dich."""
import json
import os
import sys
import tempfile
import threading

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import ablage as A  # noqa: E402

posix = pytest.mark.skipif(sys.platform == "win32", reason="Dateirechte gibt es so nur unter Linux/macOS")


def test_speichern_und_lesen(tmp_path):
    f = tmp_path / "a" / "x.json"
    A.write_json(f, {"ä": 1})
    assert A.read_json(f, {}) == {"ä": 1} and [p.name for p in f.parent.iterdir()] == ["x.json"]  # keine Zwischendateien übrig
    assert A.read_json(tmp_path / "fehlt.json", []) == []


def test_beschaedigt_wird_beiseitegelegt_und_wiederhergestellt(tmp_path):
    f = tmp_path / "x.json"
    A.write_json(f, {"wichtig": 1}, backup=True)
    f.write_text('{"wich')
    assert A.read_json(f, {}) == {"wichtig": 1}  # aus der Sicherungskopie
    kaputt = list(tmp_path.glob("x.json.kaputt-*"))
    assert len(kaputt) == 1 and kaputt[0].read_text() == '{"wich'
    assert any("x.json" in r for r in A.REPAIRS)


def test_falsche_art_zaehlt_als_beschaedigt(tmp_path):
    f = tmp_path / "liste.json"
    f.write_text('{"a": 1}')
    assert A.read_json(f, []) == [] and not f.exists() and list(tmp_path.glob("liste.json.kaputt-*"))


@posix
def test_rechte(tmp_path):
    f = tmp_path / "geheim.json"
    A.write_json(f, {}, private=True, backup=True)
    assert f.stat().st_mode & 0o777 == 0o600 and (tmp_path / "geheim.json.bak").stat().st_mode & 0o777 == 0o600
    g = tmp_path / "skript.sh"
    g.write_text("a")
    g.chmod(0o755)
    A.write_text(g, "b")
    assert g.stat().st_mode & 0o777 == 0o755


@posix
def test_verknuepfung_bleibt(tmp_path):
    (tmp_path / "ziel.txt").write_text("alt")
    (tmp_path / "link.txt").symlink_to(tmp_path / "ziel.txt")
    A.write_text(tmp_path / "link.txt", "neu")
    assert (tmp_path / "link.txt").is_symlink() and (tmp_path / "ziel.txt").read_text() == "neu"


def test_viele_gleichzeitig(tmp_path):
    f = tmp_path / "zahl.json"
    A.write_json(f, {"n": 0})

    def plus():
        for _ in range(25):
            with A.lock(f):
                d = A.read_json(f, {})
                d["n"] += 1
                A.write_json(f, d)
    ts = [threading.Thread(target=plus) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert json.loads(f.read_text())["n"] == 200


def test_fehler_beim_schreiben_laesst_die_alte_datei(tmp_path, monkeypatch):
    f = tmp_path / "x.txt"
    f.write_text("alt")
    monkeypatch.setattr(A.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("voll")))
    with pytest.raises(OSError):
        A.write_text(f, "neu")
    assert f.read_text() == "alt" and [p.name for p in tmp_path.iterdir()] == ["x.txt"]
