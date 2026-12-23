# ruff: noqa: F811
"""Gesperrte Programme: weder Bild noch Liste noch Eingaben der KI – mit nachgebauten Fenstern."""
import asyncio
import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from flexano import extras, live_privat as lp, server
from flexano.config import settings
from flexano.live_desk import Element
from flexano.live_linux import Win
from tests.test_live import click, ended, until, welt  # noqa: F401
from tests.test_live_apps import menue  # noqa: F401

KEE = Win(1, "Bank – KeePassXC", "keepassxc", "keepassxc keepassxc", 5)
EDIT = Win(2, "Notizen", "xed", "xed xed", 6)
TERM = Win(3, "Terminal", "gnome-terminal-server", "gnome-terminal-server gnome-terminal", 7)


@pytest.fixture(autouse=True)
def leer():
    old = settings.get("live.blocked")
    settings.set("live.blocked", [])
    lp.aliases.cache_clear()
    yield
    settings.set("live.blocked", old or [])
    lp.aliases.cache_clear()


@pytest.mark.parametrize("w", [
    ("keepassxc", "", ""), ("KeePass.exe", "", ""), ("bitwarden", "", ""), ("1Password.exe", "", ""), ("seahorse", "", ""),
    ("chrome", "google-chrome", "Bitwarden Web vault - Google Chrome"), ("proton-pass", "", ""), ("gcr-prompter", "", ""), ("x", "", "Passwörter und Schlüssel"),
    ("pinentry-gnome3", "", ""), ("", "org.gnome.World.Secrets", "")])
def test_passwort_manager_sind_von_anfang_an_gesperrt(w):
    assert lp.why(*w)


@pytest.mark.parametrize("w", [("xed", "xed", "Notizen"), ("chrome", "google-chrome", "Wetter - Google Chrome"), ("gnome-calculator", "", "Taschenrechner"),
                               ("nemo", "nemo", "Downloads"), ("", "", "")])
def test_normales_ist_frei(w):
    assert not lp.why(*w)


def test_eigene_sperre_kennt_den_prozessnamen(menue, monkeypatch, tmp_path):
    f = tmp_path / "org.gnome.Calculator.desktop"
    f.write_text("[Desktop Entry]\nName=Calculator\nExec=gnome-calculator %U\nStartupWMClass=gnome-calculator\n")
    from tests.test_live_apps import CALC
    monkeypatch.setattr(CALC, "file", str(f))
    settings.set("live.blocked", ["Taschenrechner"])
    assert lp.why("gnome-calculator") == "Taschenrechner" and lp.why("", "gnome-calculator") and not lp.why("xed")


def _cap(desk, wins, popups=(), bars=()):
    desk.capture = lambda: Image.new("RGB", (400, 200), (200, 0, 0))  # Bildschirm 2000×1000
    desk.windows = lambda: wins
    desk.popups, desk.bars = lambda: list(popups), lambda: list(bars)
    return lp.capture(desk)


def test_gesperrtes_fenster_ist_schwarz(welt):
    desk = welt[0]
    img = _cap(desk, [(KEE, (500, 250, 500, 250))])
    assert img.getpixel((150, 75)) == (0, 0, 0) and img.getpixel((50, 20)) == (200, 0, 0)
    # ein normales Fenster darüber bleibt zu sehen, ein (durchsichtiges) Terminal nicht
    assert _cap(desk, [(EDIT, (500, 250, 500, 250)), (KEE, (400, 200, 700, 400))]).getpixel((150, 75)) == (200, 0, 0)
    assert _cap(desk, [(TERM, (500, 250, 500, 250)), (KEE, (400, 200, 700, 400))]).getpixel((150, 75)) == (0, 0, 0)
    # Menü eines gesperrten Programms und die Leiste mit Fenstertiteln
    img = _cap(desk, [(EDIT, (0, 0, 2000, 960))], [(KEE, (1000, 500, 200, 100))], [(0, 960, 2000, 40)])
    assert img.getpixel((220, 110)) == img.getpixel((10, 196)) == (0, 0, 0) and img.getpixel((10, 10)) == (200, 0, 0)


def test_ohne_gesperrtes_bleibt_das_bild_wie_es_ist(welt):
    assert _cap(welt[0], [(EDIT, (0, 0, 2000, 1000))], [], [(0, 960, 2000, 40)]).getpixel((10, 196)) == (200, 0, 0)


def _sent(seen):
    return Image.open(io.BytesIO(base64.b64decode(seen[0][1]["images"][0]["data"])))


def test_an_die_ki_geht_nur_das_geschwaerzte_bild(welt):
    desk, lv, answers, seen = welt
    desk.capture = lambda: Image.new("RGB", (400, 200), (200, 0, 0))
    desk.windows = lambda: [(EDIT, (0, 0, 100, 100)), (KEE, (500, 250, 1000, 500))]
    asyncio.run(_go(lv, "Räum auf"))
    im = _sent(seen)
    assert max(im.getpixel((200, 100))) < 12 and im.getpixel((20, 150))[0] > 180


async def _go(lv, text):
    await lv.start(text)
    await until(lambda: ended(lv) or lv.state == "frage")
    if not ended(lv):
        await lv.stop()


def test_vorne_gesperrt_geht_nichts_hinaus(welt):
    desk, lv, answers, seen = welt
    desk.front = Element("Suchen", "Bank – KeePassXC", "keepassxc", False, True, "keepassxc")
    asyncio.run(_go(lv, "Räum auf"))
    assert not seen and any("gesperrtes Programm" in m["text"] for m in lv.log)


@pytest.mark.parametrize("schritt", [click(), click(a="right"), click(a="double"), {"a": "type", "text": "x"}, {"a": "key", "keys": "ctrl+c"}, {"a": "scroll", "x": 5, "y": 5}])
def test_ki_bedient_kein_gesperrtes_programm(welt, schritt):
    desk, lv, answers, seen = welt
    kee = Element("Kopieren", "Bank – KeePassXC", "keepassxc", False, True, "keepassxc")

    async def auf():
        desk.at = desk.front = kee  # geht genau zwischen Bild und Klick auf
        return {"do": [schritt]}
    answers += [auf]
    asyncio.run(_go(lv, "Räum auf"))
    assert desk.acts == [] and "gesperrtes Programm" in lv.history[0] and "KeePass" not in lv.history[0]


def test_unbekannte_lage_schickt_kein_bild(welt, monkeypatch):
    desk, lv, answers, seen = welt

    def kaputt():
        raise OSError
    desk.windows = kaputt
    monkeypatch.setattr(lp, "running", lambda: True)
    asyncio.run(_go(lv, "Räum auf"))
    assert not seen and lv.state == "aus" and "schicke ich kein Bild" in lv.info
    monkeypatch.setattr(lp, "running", lambda: False)
    asyncio.run(_go(lv, "Räum auf"))
    assert len(seen) == 1


def test_foto_im_chat_wird_geschwaerzt_oder_geloescht(tmp_path, monkeypatch):
    f = tmp_path / "b.png"
    Image.new("RGB", (400, 200), (200, 0, 0)).save(f)
    monkeypatch.setattr("flexano.pc.screen_size", lambda: (2000, 1000))
    monkeypatch.setattr(lp, "look", lambda desk: {"wins": [(KEE, (500, 250, 500, 250))], "popups": [], "bars": []})
    lp.hide_in_file(f)
    assert Image.open(f).getpixel((150, 75)) == (0, 0, 0)

    def unklar(desk):
        raise lp.Unknown
    monkeypatch.setattr(lp, "look", unklar)
    with pytest.raises(ValueError):
        lp.hide_in_file(f)
    assert not f.exists()


def test_sperren_im_dashboard(menue, monkeypatch):
    monkeypatch.setattr(extras, "enabled", lambda n: True)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    r = c.post("/api/live/blocked", json={"add": "Firefox"}).json()
    assert r == {"blocked": ["Firefox"], "known": True}
    assert not c.post("/api/live/blocked", json={"add": "Gibtsnicht"}).json()["known"]
    assert c.post("/api/live/blocked", json={"add": "x"}).status_code == 400
    assert c.post("/api/live/blocked", json={"remove": "Firefox"}).json()["blocked"] == ["Gibtsnicht"]
