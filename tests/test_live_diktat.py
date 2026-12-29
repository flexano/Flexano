# ruff: noqa: F811
"""Live-Steuerung: Diktat („Schreib mit“) und Fenster auf eine Bildschirmhälfte legen."""
import asyncio

import pytest
from test_live_kopf import Blatt, gesagt, kopf, rede  # noqa: F401 – kopf ist eine Fixture
from test_live_lokal import lokal  # noqa: F401
from test_live_plan import Fensterplatz

from flexano import live, live_diktat, live_linux, live_plan
from flexano.live_linux import Win


class Heft(Blatt):
    """Wie Blatt, dazu Enter und Rückgängig"""
    def __init__(self, *w):
        super().__init__(*w)
        self.alt = []

    def type(self, text):
        self.alt.append(self.blatt)
        super().type(text)

    def key(self, combo):
        if combo in ("enter", "shift+enter"):
            self.blatt += "\n"
        elif combo == "ctrl+z" and self.alt:
            self.blatt = self.alt.pop()
        elif combo == "backspace" and self.sel:  # nur die Markierung weg
            self.done.append(("key", combo))
            self.blatt, self.sel = self.blatt[:self.sel[0]] + self.blatt[self.sel[1]:], None
            return
        super().key(combo)


@pytest.fixture
def heft(kopf):
    _, answers, seen, _ = kopf
    return Heft(Win(1, "Brief", "xed", "xed", 5)), answers, seen


@pytest.mark.parametrize("satz, soll", [
    ("Hallo Anna, Komma, neue Zeile, wie geht es dir, Fragezeichen.", ("text", "Hallo Anna,\nWie geht es dir?")), ("Punkt.", ("text", ".")), ("Der Punkt ist wichtig.", ("text", "Der Punkt ist wichtig.")),
    ("Neuer Absatz.", ("text", "\n\n")), ("Im nächsten Absatz steht mehr.", ("text", "Im nächsten Absatz steht mehr.")),
    ("Viele Grüße, Fabian. Diktat Ende.", ("ende", "Viele Grüße, Fabian.")), ("Bis bald. Fertig mit dem Diktat.", ("ende", "Bis bald.")), ("Diktatende.", ("ende", "")), ("Hör auf mitzuschreiben", ("ende", "")),
    ("Er hat das Diktat fertig.", ("text", "Er hat das Diktat fertig.")), ("Das Diktat ist aus dem Buch", ("text", "Das Diktat ist aus dem Buch")),
    ("Streich das.", ("weg", "")), ("Lösch das bitte wieder.", ("weg", "")), ("Streich das nächste Treffen aus dem Kalender", ("text", "Streich das nächste Treffen aus dem Kalender")),
    ("Pause", ("pause", "")), ("Weiter", ("weiter", "")),
    ("Dear Anna, comma, new line, how are you, question mark.", ("text", "Dear Anna,\nHow are you?")), ("Full stop.", ("text", ".")), ("It was a long period of time.", ("text", "It was a long period of time.")),
    ("We have a new line of shoes.", ("text", "We have a new line of shoes.")), ("Best wishes, Fabian. End dictation.", ("ende", "Best wishes, Fabian.")), ("Stop dictation", ("ende", "")),
    ("The end of the dictation was hard.", ("text", "The end of the dictation was hard.")), ("Delete that.", ("weg", "")), ("Delete that file tomorrow", ("text", "Delete that file tomorrow"))])
def test_was_beim_diktat_gemeint_ist(satz, soll):
    assert live_diktat.verstehen(satz) == soll


@pytest.mark.parametrize("satz, do", [
    ("Schreib mit", "dictate"), ("Schreib bitte alles mit, was ich sage", "dictate"), ("Diktat starten", "dictate"), ("Take dictation", "dictate"), ("I want to dictate something", "dictate"), ("Stop dictation", None), ("Move the window to the left", "half_left"), ("Close the left window", None), ("Ich möchte was diktieren", "dictate"), ("Leg das Fenster nach links", "half_left"),
    ("Schieb das Fenster auf die rechte Seite", "half_right"), ("Leg Firefox nach rechts", None), ("Mach Firefox links zu", None), ("Schreib mit freundlichen Grüßen", None), ("Schreib mir einen Brief", None), ("Mach das Fenster links zu", None), ("Klick links", None), ("Rechtsklick auf das Fenster", None)])
def test_befehle_ohne_ki(satz, do):
    assert (live_plan.quick(satz) or {}).get("do") == do


def test_schreibt_mit_bis_diktat_ende(heft):
    desk, _, seen = heft
    lv, fragen = rede(desk, "Schreib mit", "Liebe Oma, Komma, neue Zeile", "danke für das Paket.", "Es war toll.", "Streich das.", "Ich freue mich sehr. Diktat Ende.")
    assert desk.blatt == "Liebe Oma,\ndanke für das Paket. Ich freue mich sehr."
    assert not seen and lv.dictating is None and "nicht mehr mit" in lv.info and lv.state == "aus"  # keine KI war beteiligt
    assert all("Ich schreibe mit" in f for f in fragen[:-1])


def test_schnell_hintereinander_geht_nichts_verloren(heft):
    desk, *_ = heft
    lv = live.Live(None, desk)

    async def los():
        await lv.start("Diktat an")
        while lv.dictating is None:
            await asyncio.sleep(0.01)
        for s in ("Eins.", "Zwei.", "Drei.", "Diktat Ende"):  # ohne zu warten
            await lv.say(s)
        while lv.state != "aus":
            await asyncio.sleep(0.01)
    asyncio.run(asyncio.wait_for(los(), 10))
    assert desk.blatt == "Eins. Zwei. Drei."


def test_befehle_werden_beim_diktat_geschrieben_statt_ausgefuehrt(heft):
    desk, _, seen = heft
    lv, _ = rede(desk, "Schreib mit", "Öffne Firefox.", "Ja, ja.", "Pause", "Das hört keiner.", "Weiter", "Nein.", "Stopp")
    assert desk.blatt == "Öffne Firefox. Ja, ja. Nein." and lv.state == "aus" and lv.info == "Gestoppt." and not seen


def test_im_chat_schickt_neue_zeile_nichts_ab(heft):
    desk, *_ = heft
    desk.wins[0] = Win(1, "WhatsApp", "firefox", "firefox", 5)
    rede(desk, "Schreib mit", "Hallo neue Zeile bis gleich", "Diktat Ende")
    assert ("key", "shift+enter") in desk.done and ("key", "enter") not in desk.done and desk.blatt == "Hallo\nBis gleich"


def test_ins_terminal_nur_mit_knopf(heft):
    desk, *_ = heft
    desk.wins[0] = Win(1, "Terminal", "gnome-terminal-server", "gnome-terminal-server", 5)
    lv, fragen = rede(desk, "Schreib mit", "rm minus rf", "!nein", "ls", "!ja", "Diktat Ende")
    assert "rm minus rf" in fragen[1] and desk.blatt == "ls" and lv.dictating is None


def test_streichen_ohne_auskunft_ueber_rueckgaengig(heft):
    desk, *_ = heft
    desk.stumm = True
    rede(desk, "Schreib mit", "Eins.", "Zwei.", "Das letzte weg", "Diktat Ende")
    assert desk.blatt == "Eins." and ("key", "ctrl+z") in desk.done and ("key", "backspace") not in desk.done


def test_eigenes_fenster_vorne_nichts_geht_verloren(heft):
    desk, *_ = heft
    lv = live.Live(None, desk)

    async def los():
        await lv.start("Schreib mit")

        async def warte():
            await asyncio.sleep(0.03)
            while not (lv.state == "frage" and not lv.dictating):
                await asyncio.sleep(0.01)
        await warte()
        desk.wins.insert(0, Win(9, "Flexano", "chrome", "flexano", 7))
        await lv.say("Erster Satz.")
        await warte()
        assert desk.blatt == "" and "eigenes Fenster" in lv.log[-1]["text"]
        desk.wins.pop(0)
        await lv.say("Zweiter Satz.")
        await warte()
        await lv.stop("Test-Ende")
    asyncio.run(asyncio.wait_for(los(), 10))
    assert desk.blatt == "Erster Satz. Zweiter Satz."


def test_kopf_startet_das_diktat(heft):
    desk, answers, seen = heft
    answers.append({"tun": [{"do": "diktat"}]})
    rede(desk, "Ich erzähl dir jetzt was und du bringst das alles aufs Papier", "Hallo.", "Diktat Ende")
    assert desk.blatt == "Hallo." and len(seen) == 1


def test_geraeusche_zaehlen_nicht():
    assert not live_diktat.zaehlt("…") and not live_diktat.zaehlt("") and live_diktat.zaehlt("ja")


# ------------------------------------------------------------------ Fenster nebeneinander
def test_fenster_nebeneinander(kopf, monkeypatch):
    desk, answers, _, _ = kopf
    desk.wins = [Win(1, "Brief", "xed", "xed", 5), Win(2, "Firefox", "firefox", "firefox", 6)]
    desk.half = lambda h, side: desk.taten.append((side, h))
    answers.append({"tun": [{"do": "fenster", "wie": "links", "name": "Firefox"}, {"do": "fenster", "wie": "rechts"}]})
    lv, _ = rede(desk, "Pack doch mal Firefox auf die eine und den Brief auf die andere Seite")
    assert desk.taten[0] == ("left", 2) and desk.taten[1][0] == "right" and "Fenster nach links gelegt: Firefox" in gesagt(lv)


def test_ist_das_programm_zu_wird_es_erst_geoeffnet(kopf, monkeypatch):
    desk, _, seen, opened = kopf
    desk.wins = [Win(1, "Brief", "xed", "xed", 5)]
    desk.half = lambda h, side: desk.taten.append((side, h))
    lv, _ = rede(desk, "Leg Firefox nach links")
    assert opened == ["Firefox"] and desk.taten and desk.taten[-1][0] == "left" and lv.info == "Fertig.", (opened, desk.taten, lv.info, seen)


@pytest.mark.parametrize("satz, soll", [
    ("Leg den Firefox bitte mal nach links", {"do": "half_left", "target": "Firefox"}), ("Firefox nach rechts", {"do": "half_right", "target": "Firefox"}), ("Mach den Firefox groß", {"do": "max", "target": "Firefox"}),
    ("Mach Firefox links zu", None), ("Mach Oma groß", None), ("Rechtsklick auf Speichern", {"do": "right", "target": "Speichern"}), ("Rechts klicken auf Speichern", {"do": "right", "target": "Speichern"}),
    ("Mit rechts auf Speichern klicken", {"do": "right", "target": "Speichern"}), ("Klick mit der rechten Maustaste auf Neu", {"do": "right", "target": "Neu"}), ("Klick doppelt auf Bilder", {"do": "double", "target": "Bilder"}),
    ("Auf Bilder doppelklicken", {"do": "double", "target": "Bilder"}), ("Klick rechts auf Speichern", {"do": "click", "target": "rechts auf Speichern"}), ("Klick auf Rechtschreibung", {"do": "click", "target": "Rechtschreibung"})])
def test_programme_hinlegen_und_andere_maustasten(kopf, satz, soll):
    got = live_plan.patterns(satz, lambda s: None)
    assert (got and got[0]) == soll


def test_haelften_rechnen_rahmen_und_schatten_mit(monkeypatch):
    befehle = []
    monkeypatch.setattr(live_linux, "_befehl", lambda wid, kind, *data: befehle.append((kind, data)))
    monkeypatch.setattr(live_linux, "_frame_rect", lambda d, w, r: (300, 200, 800, 600))
    d = type("D", (), {"create_resource_object": lambda self, *a: None, "screen": lambda self: type("S", (), {"root": type("R", (), {"xrandr_get_monitors": lambda self: type("M", (), {
        "monitors": [type("O", (), {"x": x, "y": 0, "width_in_pixels": 1920, "height_in_pixels": 1080})() for x in (0, 1920)]})()})(), "width_in_pixels": 3840, "height_in_pixels": 1080})()})()
    from contextlib import contextmanager
    monkeypatch.setattr(live_linux, "verbunden", contextmanager(lambda: iter([d])))
    werte = {"_NET_WORKAREA": [0, 0, 3840, 1040], "_NET_FRAME_EXTENTS": [2, 2, 30, 4]}
    monkeypatch.setattr(live_linux, "_prop", lambda d, w, name, *a: werte.get(name))
    live_linux.half(5, "left")
    assert befehle[0][0] == "_NET_WM_STATE" and befehle[0][1][0] == 0  # erst nicht mehr groß
    assert befehle[1][1][1:] == (0, 0, 956, 1006)  # innen bleibt der Platz für den Rahmen
    werte |= {"_GTK_FRAME_EXTENTS": [26, 26, 23, 29]}
    live_linux.half(5, "right")
    assert befehle[3][1][1:] == (960 - 26, -23, 960 + 52, 1040 + 52)


def test_leere_haelfte_auf_dem_zweiten_bildschirm(monkeypatch):
    class R:
        def xrandr_get_monitors(self): return type("M", (), {"monitors": [type("O", (), {"x": x, "y": 0, "width_in_pixels": 1920, "height_in_pixels": 1080})() for x in (0, 1920)]})()
    d = type("D", (), {"screen": lambda self: type("S", (), {"root": R(), "width_in_pixels": 3840, "height_in_pixels": 1080})()})()
    monkeypatch.setattr(live_linux, "_prop", lambda d, w, name, *a: [0, 40, 3840, 1040])
    assert live_linux._platz(d, (2000, 100, 500, 500)) == (1920, 40, 1920, 1040) and live_linux._platz(d, (10, 10, 50, 50)) == (0, 40, 1920, 1040)


def test_fensterplatz_kennt_die_neuen_schritte():
    assert {"half_left", "half_right", "dictate"} <= live_plan.HARMLESS and "right" not in live_plan.HARMLESS and hasattr(live_desk_klasse(), "half") and Fensterplatz


def live_desk_klasse():
    from flexano.live_desk import Desk
    return Desk
