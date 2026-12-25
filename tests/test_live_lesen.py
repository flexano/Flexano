"""Texterkennung (live_lesen.py): liest nur das vordere Fenster, nur auf diesem PC, und nie, was gesperrt ist oder darüber liegt."""
import subprocess

import pytest
from PIL import Image, ImageDraw, ImageFont

from flexano import live_lesen, live_privat
from flexano.config import settings
from flexano.live_linux import Win

VORNE, HINTEN = Win(1, "Seite", "chrome", "google-chrome", 5), Win(2, "Notizen", "xed", "xed", 6)


class Platz:
    """Vorne ein weißes Fenster (100,100,400,300), dahinter ein graues über den ganzen Bildschirm."""
    area = (0, 0, 1000, 600)

    def __init__(self):
        self.wins, self.pop, self.items, self.front, self.shots = [(VORNE, (100, 100, 400, 300)), (HINTEN, (0, 0, 1000, 600))], [], [], 1, 0

    def window(self): return self.front
    def windows(self): return list(self.wins)
    def popups(self): return self.pop
    def bars(self): return []
    def controls(self): return {"items": self.items}

    def capture(self):
        self.shots += 1
        im = Image.new("RGB", (1000, 600), (120, 120, 120))
        for w, (x, y, b, h) in reversed(self.wins):
            ImageDraw.Draw(im).rectangle([x, y, x + b - 1, y + h - 1], fill=(255, 255, 255) if w.id == 1 else (120, 120, 120))
        return im


@pytest.fixture
def platz(monkeypatch):
    monkeypatch.setitem(settings.data["live"], "blocked", ["Tresor"])
    monkeypatch.setattr(live_lesen, "tool", lambda: ("tesseract", "deu", {}))
    return Platz()


def test_nur_das_vordere_fenster(platz):
    im = live_lesen.picture(platz)
    assert im.size == (400, 300) and im.getextrema() == (255, 255)


def test_was_darueber_liegt_und_passwoerter_sind_schwarz(platz):
    platz.wins.insert(0, (Win(3, "Hinweis", "x", "x", 9), (100, 100, 50, 50)))
    platz.pop = [(Win(4, "", "y", "y", 9), (450, 100, 50, 50)), (Win(5, "", "chrome", "google-chrome", 5), (200, 200, 50, 50))]
    platz.items = [{"rect": (100, 350, 60, 50), "password": True}, {"rect": (300, 350, 60, 50), "password": False}]
    im = live_lesen.picture(platz)
    assert [im.getpixel(p) for p in ((10, 10), (390, 10), (10, 290))] == [0, 0, 0]
    assert [im.getpixel(p) for p in ((120, 120), (220, 270), (200, 20))] == [255, 255, 255]  # eigenes Menü und normale Felder bleiben lesbar


def test_gesperrtes_wird_nie_gelesen(platz):
    platz.wins[0] = (Win(1, "Tresor", "tresor", "tresor", 5), (100, 100, 400, 300))
    assert live_lesen.picture(platz) is None and not platz.shots


def test_unklar_wo_gesperrte_fenster_liegen(platz, monkeypatch):
    def unklar(desk): raise live_privat.Unknown
    monkeypatch.setattr(live_privat, "capture", unklar)
    monkeypatch.setattr(live_lesen, "recognize", lambda im: pytest.fail("darf nichts lesen"))
    assert live_lesen.read(platz, "kurz") == "kurz"


def test_fenster_wechselt_waehrend_des_bildes(platz, monkeypatch):
    def wechsel(desk):
        im = Platz.capture(desk)
        desk.front = 2
        return im
    monkeypatch.setattr(live_privat, "capture", wechsel)
    assert live_lesen.picture(platz) is None

    def schiebt_sich_davor(desk):
        im = Platz.capture(desk)
        desk.wins.insert(0, (HINTEN, (0, 0, 9, 9)))
        return im
    platz.front = 1
    monkeypatch.setattr(live_privat, "capture", schiebt_sich_davor)
    assert live_lesen.picture(platz) is None


def test_genug_text_heisst_kein_bild(platz):
    assert live_lesen.read(platz, "a" * 300) == "a" * 300 and not platz.shots


def test_ohne_programm_bleibt_alles_wie_es_war(platz, monkeypatch):
    monkeypatch.setattr(live_lesen, "tool", lambda: None)
    assert live_lesen.read(platz, "") == "" and not platz.shots


def test_gelesenes_ist_gekennzeichnet_und_ergaenzt(platz, monkeypatch):
    monkeypatch.setattr(live_lesen, "recognize", lambda im: "Zugausfall")
    assert live_lesen.read(platz, "Datei") == f"Datei\n{live_lesen.NOTE}\nZugausfall"
    monkeypatch.setattr(live_lesen, "recognize", lambda im: "")
    assert live_lesen.read(platz, "Datei") == "Datei"


def test_das_bild_beruehrt_die_festplatte_nicht(platz, monkeypatch):
    calls = []

    def run(cmd, **k):
        calls.append((cmd, k))
        return subprocess.CompletedProcess(cmd, 0, "Hallo Köln\n".encode(), b"")
    monkeypatch.setattr(live_lesen.subprocess, "run", run)
    assert live_lesen.recognize(Image.new("L", (400, 300), 255)) == "Hallo Köln"
    cmd, k = calls[0]
    assert cmd[1:3] == ["stdin", "stdout"] and k["input"].startswith(b"P5") and k["timeout"] <= 15


def test_haengt_das_programm_kommt_nichts(platz, monkeypatch):
    def run(cmd, **k): raise subprocess.TimeoutExpired(cmd, 10)
    monkeypatch.setattr(live_lesen.subprocess, "run", run)
    assert live_lesen.recognize(Image.new("L", (400, 300), 255)) == ""


def test_tidy():
    schluessel = "gsk" + "_a1B2c3D4e5F6g7H8i9J0k1L2m3"
    assert live_lesen.tidy(f"  © |\n\nZug   nach Köln\n=\n7\nKey: {schluessel}\nDonaudampfschifffahrtsgesellschaft") == "Zug nach Köln\n7\nKey: (ausgelassen)\nDonaudampfschifffahrtsgesellschaft"


def test_sucht_erst_im_eigenen_ordner(monkeypatch, tmp_path):
    exe = tmp_path / "usr" / "bin" / "tesseract"
    daten = tmp_path / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"
    exe.parent.mkdir(parents=True)
    daten.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr(live_lesen, "DIR", tmp_path)
    langs = ["deu"]
    monkeypatch.setattr(live_lesen.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "List\n" + "\n".join(langs), ""))
    live_lesen.tool.cache_clear()
    try:
        got = live_lesen.tool()
        assert got[0] == str(exe) and got[1] == "deu" and got[2]["TESSDATA_PREFIX"] == str(daten)
        langs[:] = ["eng"]
        live_lesen.tool.cache_clear()
        assert live_lesen.tool() is None  # ohne Deutsch lieber gar nicht
    finally:
        live_lesen.tool.cache_clear()


@pytest.mark.parametrize("hell", [True, False])
def test_echt_wenn_vorhanden(hell):
    live_lesen.tool.cache_clear()
    if not live_lesen.tool():
        pytest.skip("Tesseract mit Deutsch ist hier nicht da")
    im = Image.new("L", (900, 200), 255 if hell else 25)
    ImageDraw.Draw(im).text((40, 60), "Der Zug nach Köln fällt am Montag aus", fill=20 if hell else 230, font=ImageFont.load_default(28))
    assert "Zug nach" in live_lesen.recognize(im)
