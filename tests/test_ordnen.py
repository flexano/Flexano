"""Dateien aufräumen: der gezeigte Plan ist der ausgeführte, nichts wird überschrieben, alles lässt sich zurücknehmen."""
import asyncio
import os
import time
from pathlib import Path

import pytest

from flexano import ordnen, papierkorb, tools
from flexano.config import DATA, WORKSPACE, settings
from flexano.dateien import GehtNicht


@pytest.fixture
def h(tmp_path, monkeypatch):
    """Ein eigener kleiner „persönlicher Ordner“."""
    heim = tmp_path / "heim"
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    for p, inhalt in {"Downloads/a.pdf": "A", "Downloads/b.PDF": "B", "Downloads/foto.jpg": "F", "Downloads/lied.mp3": "M", "Downloads/ohne": "O", "Downloads/.geheim": "x",
                      "Downloads/film.mkv.part": "P", "Downloads/Alt/tief/c.pdf": "C", "Dokumente/a.pdf": "schon da", ".config/app/x.conf": "1", ".ssh/id_rsa": "KEY"}.items():
        (heim / p).parent.mkdir(parents=True, exist_ok=True)
        (heim / p).write_text(inhalt)
    return heim


def baum(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): p.read_text() for p in sorted(d.rglob("*")) if p.is_file()}


def mach(*ops) -> str:
    return ordnen.ausfuehren(ordnen.planen(list(ops)))


def kid(text: str) -> str:
    return text.split("undo mit id=")[1].split(" ")[0]


def test_verschieben_mit_muster_ueberschreibt_nichts_und_geht_zurueck(h):
    vorher = baum(h)
    r = mach({"do": "move", "from": "~/Downloads/*.pdf", "to": "~/Dokumente/"})
    assert "2 verschoben" in r and "a.pdf → a (2).pdf" in r
    assert (h / "Dokumente/a.pdf").read_text() == "schon da" and (h / "Dokumente/a (2).pdf").read_text() == "A" and (h / "Dokumente/b.PDF").exists()
    assert (h / "Downloads/Alt/tief/c.pdf").exists()  # * geht nicht in Unterordner
    assert "2 Dateien" in ordnen.zurueck(kid(r)) and baum(h) == vorher
    assert "schon" in ordnen.zurueck(kid(r))


def test_nach_art_sortieren(h):
    vorher = baum(h)
    r = mach({"do": "move", "from": "~/Downloads/*", "to": "~/Downloads/{typ}/"})
    da = baum(h / "Downloads")
    assert {"Dokumente/a.pdf", "Dokumente/b.PDF", "Bilder/foto.jpg", "Musik/lied.mp3", "Sonstiges/ohne", ".geheim", "film.mkv.part", "Alt/tief/c.pdf"} == set(da)
    assert "4 Ordner angelegt" in r
    ordnen.zurueck(kid(r))
    assert baum(h) == vorher and not (h / "Downloads/Musik").exists()


def test_nach_datum_sortieren_und_fotos_nach_aufnahmetag(h):
    from PIL import Image
    alt = time.mktime((2023, 5, 7, 12, 0, 0, 0, 0, -1))
    os.utime(h / "Downloads/a.pdf", (alt, alt))
    ex = Image.Exif()
    ex[306] = "2021:12:24 18:00:00"
    Image.new("RGB", (4, 4)).save(h / "Downloads/foto.jpg", exif=ex)
    mach({"do": "move", "from": ["~/Downloads/a.pdf", "~/Downloads/foto.jpg"], "to": "~/Archiv/{jahr}/{monat}/"})
    assert (h / "Archiv/2023/05/a.pdf").exists() and (h / "Archiv/2021/12/foto.jpg").exists()


def test_umbenennen_einzeln_und_durchnummeriert(h):
    mach({"do": "rename", "from": "~/Downloads/a.pdf", "to": "Rechnung Mai"})
    assert (h / "Downloads/Rechnung Mai.pdf").read_text() == "A"
    for i in (10, 9, 1):
        (h / f"Dokumente/IMG{i}.jpg").write_text(str(i))
    mach({"do": "rename", "from": "~/Dokumente/IMG*.jpg", "to": "Urlaub {nr}"})
    assert [(h / f"Dokumente/Urlaub 0{i}.jpg").read_text() for i in (1, 2, 3)] == ["1", "9", "10"]
    with pytest.raises(GehtNicht, match="verschiedene Namen"):
        ordnen.planen([{"do": "rename", "from": "~/Dokumente/Urlaub*.jpg", "to": "gleich"}])


def test_ziel_ordner_oder_name(h):
    mach({"do": "move", "from": "~/Downloads/a.pdf", "to": "~/Dokumente/Rechnungen"})  # ohne Endung und ohne /: gemeint ist ein Ordner
    assert (h / "Dokumente/Rechnungen/a.pdf").exists()
    mach({"do": "copy", "from": "~/Dokumente/Rechnungen/a.pdf", "to": "~/Dokumente/Rechnungen/neu.pdf"})
    assert (h / "Dokumente/Rechnungen/neu.pdf").exists() and (h / "Dokumente/Rechnungen/a.pdf").exists()
    mach({"do": "move", "from": "~/Downloads/Alt", "to": "~/Dokumente/"}, {"do": "rename", "from": "~/Dokumente/Alt", "to": "Früher"})
    assert (h / "Dokumente/Früher/tief/c.pdf").exists()


def test_schritte_bauen_aufeinander_auf(h):
    vorher = baum(h)
    r = mach({"do": "mkdir", "from": "~/Neu"}, {"do": "move", "from": "~/Downloads/a.pdf", "to": "~/Neu"}, {"do": "rename", "from": "~/Neu/a.pdf", "to": "b.pdf"},
             {"do": "trash", "from": "~/Neu/b.pdf"}, {"do": "move", "from": "~/Neu", "to": "~/Dokumente/"})
    assert (h / "Dokumente/Neu").is_dir() and not (h / "Neu").exists() and not list((h / "Dokumente/Neu").iterdir())
    ordnen.zurueck(kid(r))
    assert baum(h) == vorher
    with pytest.raises(GehtNicht, match="nicht mehr dort"):
        ordnen.planen([{"do": "trash", "from": "~/Downloads/a.pdf"}, {"do": "copy", "from": "~/Downloads/a.pdf", "to": "~/x/"}])


def test_papierkorb_viele_auf_einmal(h):
    for i in range(450):
        (h / f"Downloads/{i}.zip").write_text(str(i))
    vorher = baum(h)
    r = mach({"do": "trash", "from": "~/Downloads/*.zip"})
    assert "450 in den Papierkorb" in r and not list((h / "Downloads").glob("*.zip"))
    assert sum(e["titel"].endswith(".zip") for e in papierkorb.liste()) == 450
    assert "450" in ordnen.zurueck(kid(r)) and baum(h) == vorher
    assert not [e for e in papierkorb.liste() if e["titel"].endswith(".zip")]


def test_nur_aelteres(h):
    alt = time.time() - 100 * 86400
    os.utime(h / "Downloads/a.pdf", (alt, alt))
    assert [s.von.name for s in ordnen.planen([{"do": "trash", "from": "~/Downloads/*", "older_days": 90}]).schritte] == ["a.pdf"]
    assert ordnen.planen([{"do": "trash", "from": "~/Downloads/*", "older_days": "200 Tage"}]).schritte == []


@pytest.mark.parametrize("op", [
    {"do": "trash", "from": "~"}, {"do": "trash", "from": "/"}, {"do": "trash", "from": "/usr"}, {"do": "move", "from": "~/Downloads", "to": "~/x/"},
    {"do": "trash", "from": "~/.config"}, {"do": "copy", "from": "~/.ssh/id_rsa", "to": "~/Dokumente/"}, {"do": "copy", "from": "~/.ssh", "to": "~/Dokumente/schluessel"},
    {"do": "move", "from": "~/Dokumente/a.pdf", "to": "~/.ssh/id_rsa"}, {"do": "copy", "from": str(DATA), "to": "~/x/"}, {"do": "trash", "from": str(DATA / "skills")},
    {"do": "copy", "from": "~/Downloads/a.pdf", "to": str(DATA / "extensions") + "/"}, {"do": "copy", "from": str(DATA / "secrets.json"), "to": "~/x.txt"},
    {"do": "trash", "from": str(WORKSPACE)}, {"do": "trash", "from": str(Path(ordnen.__file__).parent)},
    {"do": "move", "from": "~/Downloads/Alt", "to": "~/Downloads/Alt/tief/"}, {"do": "move", "from": "~/Downloads/gibtsnicht.pdf", "to": "~/x/"},
    {"do": "rename", "from": "~/Downloads/a.pdf", "to": "../weg.pdf"}, {"do": "rename", "from": "~/Downloads/a.pdf", "to": ".."}, {"do": "move", "from": "~/Downloads/a.pdf", "to": "~/{quatsch}/"},
    {"do": "sprengen", "from": "~/Downloads/a.pdf"}, {"do": "move", "from": "~/Downloads/a.pdf"}])
def test_was_nicht_geht(h, op):
    DATA.joinpath("skills").mkdir(exist_ok=True)
    WORKSPACE.mkdir(exist_ok=True)
    if not (DATA / "secrets.json").exists():
        (DATA / "secrets.json").write_text("{}")
    vorher = baum(h)
    with pytest.raises(GehtNicht) as e:
        ordnen.planen([op])
    assert str(e.value) and baum(h) == vorher


def test_verknuepfung_bleibt_verknuepfung(h):
    (h / "Downloads/link.pdf").symlink_to(h / "Dokumente/a.pdf")
    mach({"do": "move", "from": "~/Downloads/link.pdf", "to": "~/Neu/"})
    assert (h / "Neu/link.pdf").is_symlink() and (h / "Dokumente/a.pdf").exists()
    mach({"do": "trash", "from": "~/Neu/link.pdf"})
    assert (h / "Dokumente/a.pdf").read_text() == "schon da"


def test_rueckfrage_nennt_jeden_namen_und_genau_das_passiert(h, monkeypatch):
    fragen = []

    async def ja(name, grund, args):
        fragen.append(grund)
        (h / "Downloads/spaeter.pdf").write_text("kam erst nach der Frage")
        return True

    async def nichts(ev):
        pass
    ctx = tools.Ctx(emit=nichts, approve=ja, session_id="t-ordnen")
    ops = {"ops": [{"do": "move", "from": "~/Downloads/*.pdf", "to": "~/Dokumente/Neu/"}, {"do": "trash", "from": "~/Downloads/lied.mp3"}]}
    r, fehler = asyncio.run(tools.run_tool("organize_files", ops, ctx))
    assert not fehler and "2 verschoben" in r
    assert len(fragen) == 1 and all(x in fragen[0] for x in ("a.pdf", "b.PDF", "lied.mp3", "~/Dokumente/Neu", "30 Tage"))
    assert (h / "Downloads/spaeter.pdf").exists()  # stand nicht in der Frage, also bleibt sie

    async def nein(name, grund, args):
        return False
    ctx = tools.Ctx(emit=nichts, approve=nein, session_id="t-ordnen")
    vorher = baum(h)
    r, fehler = asyncio.run(tools.run_tool("organize_files", {"ops": [{"do": "trash", "from": "~/Downloads/*"}]}, ctx))
    assert fehler and "NICHT erlaubt" in r and baum(h) == vorher


def test_stufen_und_immer_erlauben(h, monkeypatch):
    async def nie(*a):
        raise AssertionError("darf nicht fragen")

    async def nichts(ev):
        pass
    ctx = tools.Ctx(emit=nichts, approve=nie, session_id="t-stufen")
    alt = settings.get("access.level")
    try:
        settings.set("access.level", "nur_lesen")
        assert asyncio.run(tools.run_tool("organize_files", {"ops": [{"do": "mkdir", "from": "~/x"}]}, ctx))[1]
        settings.set("access.level", "ohne_loeschen")
        r, fehler = asyncio.run(tools.run_tool("organize_files", {"ops": [{"do": "trash", "from": "~/Downloads/a.pdf"}]}, ctx))
        assert fehler and "Gesperrt" in r and (h / "Downloads/a.pdf").exists()
    finally:
        settings.set("access.level", alt)
    arbeit = Path(settings.get("tools.workdir"))
    arbeit.mkdir(parents=True, exist_ok=True)
    (arbeit / "probe-ordnen.txt").write_text("x")
    r, fehler = asyncio.run(tools.run_tool("organize_files", {"ops": [{"do": "move", "from": "probe-ordnen.txt", "to": "abgelegt/"}]}, ctx))  # im Arbeitsordner ohne Frage
    assert not fehler and (arbeit / "abgelegt/probe-ordnen.txt").exists()
    assert tools.immer_schluessel("organize_files", {"ops": [{"do": "trash", "from": "x"}]}) == "organize_files:trash"
    assert tools.nur_im_gespraech("organize_files", {"ops": [{"do": "trash", "from": "x"}]}) and not tools.nur_im_gespraech("organize_files", {"ops": [{"do": "move", "from": "x", "to": "y"}]})


def test_bericht_findet_doppeltes_grosses_und_leeres(h):
    (h / "Downloads/gross.iso").write_bytes(b"\1" * 300_000)
    (h / "Downloads/Alt/kopie.iso").write_bytes(b"\1" * 300_000)
    (h / "Downloads/anders.iso").write_bytes(b"\1" * 299_999 + b"\2")
    (h / "Downloads/leer").mkdir()
    r = ordnen.bericht(h / "Downloads")
    assert "gross.iso = Alt/kopie.iso" in r or "Alt/kopie.iso = gross.iso" in r
    assert "anders.iso =" not in r and "= anders.iso" not in r and "1 Gruppen" in r and "leer/" in r and "film.mkv.part" in r


def test_ueber_die_seite_zuruecknehmen(h):
    from fastapi.testclient import TestClient

    from flexano.server import app
    r = mach({"do": "trash", "from": "~/Downloads/a.pdf"})
    settings.set("server.password", "")
    c = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    e = next(x for x in c.get("/api/aufgeraeumt").json()["items"] if x["id"] == kid(r))
    assert e["wo"] == ["~/Downloads"] and not e["zurueck"]
    assert "1 Dateien" in c.post(f"/api/aufgeraeumt/{e['id']}/zurueck").json()["msg"] and (h / "Downloads/a.pdf").exists()
    assert "nicht mehr" in c.post("/api/aufgeraeumt/auf-0815/zurueck").json()["msg"]
