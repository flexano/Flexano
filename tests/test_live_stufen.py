# ruff: noqa: F811
"""Live-Steuerung in Stufen: feste Befehle ohne KI, Knopfliste mit Textmodell, Bild-Modell. Alles mit nachgebautem Bildschirm."""
import asyncio

import pytest

from flexano import live, live_fest
from flexano.live_desk import Element
from flexano.live_linux import Win
from tests.test_live import ended, until, welt  # noqa: F401
from tests.test_live_apps import menue, run  # noqa: F401


# ================================================================== Stufe 1: verstehen
@pytest.mark.parametrize("text,steps", [
    ("Öffne den Taschenrechner", [{"a": "open", "app": "Taschenrechner"}]),
    ("Bitte öffne mal den Taschenrechner.", [{"a": "open", "app": "Taschenrechner"}]),
    ("Speichern", [{"a": "key", "keys": "ctrl+s"}]),
    ("Mach das rückgängig", [{"a": "key", "keys": "ctrl+z"}]),
    ("Scroll nach unten", [{"a": "scroll", "amount": 5}]),
    ("Scroll hoch", [{"a": "scroll", "amount": -5}]),
    ("Scroll ganz nach unten", [{"a": "key", "keys": "ctrl+end"}]),
    ("Drück die Eingabetaste", [{"a": "key", "keys": "enter"}]),
    ("Tippe Hallo Welt", [{"a": "type", "text": "Hallo Welt"}]),
    ("Tippe „und dann der Rest“", [{"a": "type", "text": "und dann der Rest"}]),
    ("Tippe Hallo und speichere das", [{"a": "type", "text": "Hallo"}, {"a": "key", "keys": "ctrl+s"}]),
    ("Alles markieren und kopieren", [{"a": "key", "keys": "ctrl+a"}, {"a": "key", "keys": "ctrl+c"}]),
    ("Was ist 12 mal 3,5?", [{"a": "say", "text": "12*3.5 = 42"}]),
])
def test_feste_befehle(menue, text, steps):
    assert live_fest.parse(text) == steps


@pytest.mark.parametrize("text", [
    "Schreib eine Mail an Anna", "Tippe Salz und Pfeffer", "Öffne den Taschenrechner und mach irgendwas damit", "Öffne die letzte Mail",
    "Öffne Terminal -e rm", "Öffne die Dat", "Öffne Chro", "Klick auf Speichern", "Speichere das Bild von der Webseite", "Rechne 2 ** 99", "Rechne __import__('os')", "Was ist das?",
    "Lösche alles", "Drück auf Senden", "Kopiere den Ordner nach Downloads", "Wechsle zu Firefox", "", "Schreib das in das Feld Name"])
def test_unklares_wird_nicht_geraten(menue, text):
    assert live_fest.parse(text) is None


def test_fenster_nur_wenn_eindeutig():
    a, b = Win(1, "Brief – Writer", "soffice.bin", "libreoffice", 5), Win(2, "Notizen", "xed", "xed", 6)
    assert live_fest.parse("Wechsle zu Notizen", [a, b]) == [{"a": "window", "do": "front", "id": 2, "name": "Notizen"}]
    assert live_fest.parse("Wechsle zu Notizen", [b, Win(3, "Notizen 2", "xed", "xed", 6)]) is None


# ================================================================== Stufe 1: ausführen
def test_rechner_ganz_ohne_ki(welt, menue):
    desk, lv, answers, seen = welt
    asked = run(lv, desk, "Öffne den Taschenrechner und rechne 5 + 3", menue)
    assert menue == ["Taschenrechner"] and not seen and not asked
    assert desk.acts == [("key", "esc"), ("type", "5+3"), ("key", "enter")]
    assert any(m["text"] == "5+3 = 8" for m in lv.log)
    stages = {e["stage_name"] for e in lv.events if e.get("stage")}
    assert stages == {"Stufe 1 · ohne KI"} and lv.stage == 0


def test_unklares_geht_an_die_ki(welt, menue):
    desk, lv, answers, seen = welt
    answers += [{"done": True}]
    run(lv, desk, "Räum das hier auf", menue)
    assert len(seen) == 1 and any(e.get("stage") == 3 for e in lv.events)


def test_stufe1_braucht_kein_modell(welt, menue, monkeypatch):
    desk, lv, answers, seen = welt
    monkeypatch.setattr(live, "models", lambda: [])
    run(lv, desk, "Speichern", menue)
    assert desk.acts == [("key", "ctrl+s")]
    assert lv.allowed("Räum auf")


def test_stufe1_terminal_nur_mit_knopf(welt, menue):
    desk, lv, answers, seen = welt
    assert len(run(lv, desk, "Öffne das Terminal", menue, answer=False)) == 1
    assert menue == [] and not seen
    assert len(run(lv, desk, "Öffne das Terminal", menue, answer=True)) == 1
    assert menue == ["Terminal"]


def test_stufe1_tippt_nicht_ungefragt_ins_terminal(welt, menue):
    desk, lv, answers, seen = welt
    desk.front = Element("", "Terminal", "gnome-terminal-server", False, True, "gnome-terminal-server gnome-terminal")
    assert len(run(lv, desk, "Tippe ls", menue, answer=False)) == 1
    assert desk.acts == [] and not seen


def test_stufe1_passwortfeld_bleibt_tabu(welt, menue):
    desk, lv, answers, seen = welt
    desk.front = Element("Passwort", "Anmelden", "firefox", True, True)
    answers += [{"done": True}]
    run(lv, desk, "Tippe geheim123", menue)
    assert desk.acts == []


def test_stufe1_eigenes_fenster_bleibt_tabu(welt, menue):
    desk, lv, answers, seen = welt
    desk.front = Element("", "Flexano", "chrome", False, True, "flexano flexano")
    answers += [{"done": True}]
    run(lv, desk, "Tippe Hallo", menue)
    assert desk.acts == []


def test_stufe1_ansage_zwischendurch_beendet_den_auftrag_nicht(welt, menue):
    desk, lv, answers, seen = welt

    async def slow():
        await asyncio.sleep(5)
    answers += [slow, {"done": True}]

    async def go():
        await lv.start("Räum das hier auf")
        await until(lambda: len(seen) == 1)
        await lv.say("Speichern")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert desk.acts == [("key", "ctrl+s")] and len(seen) == 2


def test_stufe1_esc_und_pause(welt, menue):
    desk, lv, answers, seen = welt
    desk.moved = True

    async def go():
        await lv.start("Öffne den Taschenrechner und rechne 5 + 3")
        await until(lambda: lv.state == "pause")
        desk.escaped = True
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not seen
