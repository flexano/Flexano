# ruff: noqa: F811
"""Live-Steuerung: aus mehreren Stellen auswählen, Nummern auf dem Bildschirm, was der Nutzer liest – und die Schicht darunter (X-Server, Hilfsprozess, Bildschirme)."""
import time

import pytest
from test_live_kopf import gesagt, kopf, rede  # noqa: F401 – kopf ist eine Fixture
from test_live_lokal import Fenster, el, go, lokal  # noqa: F401

from flexano import i18n, live, live_desk, live_linux, live_lokal, live_plan, live_worte
from flexano.live_desk import Desk, Element
from flexano.live_linux import Win

DREI = [("Öffnen", 1), ("Speichern", 2), ("Löschen", 3)]


# ------------------------------------------------------------------ auswählen
@pytest.mark.parametrize("satz, nr", [("7", 7), ("Klick auf die sieben", 7), ("Nummer siebenunddreißig", 37), ("nimm die zwo", 2), ("die 12", 12), ("Klick auf eine", None), ("Klick auf Speichern", None)])
def test_nummern_auch_ueber_zwanzig(satz, nr):
    assert live_lokal.number(satz) == nr


@pytest.mark.parametrize("satz, soll", [
    ("Rechtsklick auf die 3", (3, {"do": "right"})), ("Doppelklick auf Nummer zwei", (2, {"do": "double"})), ("Klick doppelt auf die 4", (4, {"do": "double"})),
    ("Schreib Hallo Welt in die Vier", (4, {"do": "field", "text": "Hallo Welt"})), ("Gib 5 bei 3 ein", (3, {"do": "field", "text": "5"})),
    ("Schreib Anna in das Feld Name", None), ("Klick rechts unten", None), ("Öffne Firefox", None)])
def test_mehr_als_ein_klick_auf_eine_nummer(satz, soll):
    assert live_lokal.aimed(satz) == soll


@pytest.mark.parametrize("satz, name", [("das letzte", "C"), ("das obere", "A"), ("nimm das ganz unten", "C"), ("links", "B"), ("den rechten bitte", "C"), ("das sechste", None), ("den Link", None)])
def test_antwort_nach_der_lage(satz, name):
    orte = {"A": (200, 10), "B": (20, 50), "C": (300, 90)}
    wahl = [{**el(n, k), "rect": (*xy, 8, 8)} for n, (k, xy) in enumerate(orte.items(), 1)]
    assert [o["name"] for o in live_lokal.pick(satz, wahl)] == ([name] if name else [])


def test_falsche_nummer_die_auswahl_bleibt_und_der_rest_kommt_danach(kopf):
    desk, answers, seen, _ = kopf
    desk.items = [el(1, "Datei öffnen"), el(2, "Datei speichern"), el(3, "Hilfe")]
    answers += [{"tun": [{"do": "klicken", "name": "Datei"}, {"do": "taste", "name": "enter"}]}]
    lv, fragen = rede(desk, "Klick doch mal bitte auf diese Datei da und dann Enter", "Nummer 9", "Datei", "das zweite")
    assert "Nummer 9 gibt es hier nicht" in fragen[1] and "None" not in " ".join(fragen) and "Was davon meinst du" in fragen[2]
    assert desk.done == [("click", "Datei speichern"), ("key", "enter")] and len(seen) == 1  # der unklare Schritt lief nicht noch einmal
    assert [[m["n"] for m in s[1]] for s in desk.shown if s and s[1]] == [[1, 2]] * 3  # die Nummern standen jedes Mal auf dem Bildschirm
    assert any(s and s[0].startswith("Was davon meinst du") for s in desk.shown)


def test_auswahl_behaelt_was_geschehen_soll(kopf):
    """Zwei Felder heißen gleich: Nach der Antwort wird dort geschrieben, nicht nur geklickt."""
    desk, answers, seen, _ = kopf
    desk.items = [el(1, "Name", "entry"), el(2, "Name", "entry")]
    answers += [{"tun": [{"do": "feld", "name": "Name", "text": "Anna"}]}]
    lv, fragen = rede(desk, "Trag beim Namen doch bitte mal Anna ein", "das zweite")
    assert "2 Mal" in fragen[0] and ("type", "Anna") in desk.done and desk.done[0] == ("click", "Name") and len(seen) == 1


def test_auch_ohne_ki_wird_nochmal_gefragt(lokal):
    desk = Fenster([el(1, "Design hell"), el(2, "Design dunkel"), el(3, "Öffnen")])
    lv, asked = go(desk, "Klick auf Design", ["Nummer sieben", "die zwei"])
    assert len(asked) == 2 and "Nummer 7" in asked[1] and desk.acts == [("click", "Design dunkel")]


def test_mit_nummern_geht_mehr_als_klicken(lokal):
    desk = Fenster([el(1, "Name", "entry"), el(2, "Speichern")])
    go(desk, "Zeig Nummern", ["Schreib Fabian in die 1"])
    assert ("type", "Fabian") in desk.acts
    desk = Fenster([el(1, "Name", "entry"), el(2, "Speichern")])
    lv, _ = go(desk, "Zeig Nummern", ["Schreib Fabian in die 2"])
    assert not desk.acts and "kein Eingabefeld" in lv.info


def test_markierung_verschwindet_nach_der_antwort(lokal):
    desk = Fenster([el(1, "Senden"), el(2, "Öffnen")])
    go(desk, "Klick auf Senden", [True])
    zeigen = [s for s in desk.shown if s]
    mit = next(i for i, s in enumerate(zeigen) if s[1])
    assert not zeigen[mit + 1][1] and desk.acts == [("click", "Senden")]


# ------------------------------------------------------------------ was der Nutzer liest
@pytest.mark.parametrize("zeile, satz", [
    ("- geklickt: Speichern", "geklickt: Speichern"), ("- geklickt: Speichern (dort liegt laut System: Knopf Sichern)", "geklickt: Speichern"), ("- gescrollt (-5)", "nach oben gescrollt"),
    ("- Taste ctrl+s", "Taste ctrl+s"), ("- etwas Neues", "etwas Neues")])
def test_schritte_fuer_den_nutzer(zeile, satz):
    assert live_worte.said(zeile) == satz


@pytest.mark.parametrize("zeile, teil", [
    ("- Ging nicht: {'a': 'click', 'n': 5} (Element 5 ist nicht mehr da oder verdeckt)", "Die Stelle ist nicht mehr da oder verdeckt."),
    ("- NICHT gemacht: Passwörter und Zahlungsdaten gibt der Nutzer selbst ein. Bitte ihn darum (ask).", "gib bitte selbst ein"),
    ("- NICHT gemacht: Im Startmenü gibt es kein Programm „Blub“. Sag es dem Nutzer.", "Im Startmenü gibt es kein Programm „Blub“."),
    ("- Ging nicht: {'a': 'scroll'} (Kein Fenster zum Scrollen)", "kein Fenster"), ("- Ging nicht: {'a': 'x'} (Unbekanntes)", "Unbekanntes")])
def test_gruende_fuer_den_nutzer(zeile, teil):
    satz = live_worte.why(zeile)
    assert teil in satz and "{" not in satz and "ask" not in satz and "dem Nutzer" not in satz


def test_auf_englisch_ist_alles_englisch(kopf, monkeypatch):
    desk, answers, _, _ = kopf
    monkeypatch.delenv("FLEXANO_LANG", raising=False)
    tok = i18n.REQUEST_LANG.set("en")
    try:
        desk.items = [el(1, "Open file"), el(2, "Send")]
        assert live_worte.said("- geklickt: Send") != "geklickt: Send"
        assert live_plan.tell([{"do": "open", "target": "Firefox"}, {"do": "toggle", "target": "Dark", "on": True}], i18n.t) != live_plan.tell([{"do": "open", "target": "Firefox"}, {"do": "toggle", "target": "Dark", "on": True}])
        why = live.Live(None, desk)._risk({"a": "click"}, Element("Send", "Mail", "thunderbird", False, True), "Send")
        assert why.startswith("click") and "anklicken" not in why
    finally:
        i18n.REQUEST_LANG.reset(tok)


# ------------------------------------------------------------------ der X-Server
class Verbindung:
    offen: list = []

    def __init__(self):
        self.display, self.zu, self.events = self, False, 2
        self.socket_error = None
        Verbindung.offen.append(self)

    def pending_events(self): return self.events
    def next_event(self): self.events -= 1
    def close(self): self.zu = True


@pytest.fixture
def x(monkeypatch):
    Verbindung.offen = []
    monkeypatch.setattr(live_linux, "_display", Verbindung)
    monkeypatch.setattr(live_linux, "_FREI", [])
    return Verbindung.offen


def test_verbindung_wird_wieder_benutzt(x):
    for _ in range(30):
        with live_linux.verbunden() as d:
            d.events = 1  # eine Meldung, die niemand bestellt hat
    assert len(x) == 1 and not x[0].zu and x[0].events == 0


def test_kaputte_verbindung_kommt_nicht_zurueck(x):
    with pytest.raises(ValueError), live_linux.verbunden():
        raise ValueError
    with live_linux.verbunden() as d:
        d.socket_error = OSError("abgerissen")
    with live_linux.verbunden():
        pass
    assert [v.zu for v in x] == [True, True, False]


def test_mehrere_gleichzeitig_bekommen_eigene(x):
    with live_linux.verbunden() as a, live_linux.verbunden() as b, live_linux.verbunden() as c, live_linux.verbunden() as d:
        assert len({id(v) for v in (a, b, c, d)}) == 4
    assert len(live_linux._FREI) == 3 and sum(v.zu for v in x) == 1  # mehr als drei liegen nie herum


def test_hilfsprozess_wird_spaeter_wieder_versucht(monkeypatch):
    """War der PC beim ersten Mal überlastet, bleibt die Live-Steuerung nicht für immer ohne Knopfnamen."""
    versuche, uhr = [], [1000.0]
    monkeypatch.setattr(live_linux, "_python_with_gi", lambda: versuche.append(1))
    monkeypatch.setattr(live_linux.time, "monotonic", lambda: uhr[0])
    ax = live_linux.Atspi()
    assert ax.ask(op="ping") is None and ax.broken and ax.ask(op="ping") is None and len(versuche) == 1
    uhr[0] += 601
    assert not ax.broken and ax.ask(op="ping") is None and len(versuche) == 2


def test_wer_steckt_hinter_dem_fenster():
    pytest.importorskip("Xlib", reason="Fenster unter Linux")
    class D:
        def __init__(self, ids): self.ids = ids
        def res_query_client_ids(self, specs):
            if self.ids is None:
                raise AttributeError("gibt es nicht")
            return type("R", (), {"ids": [type("I", (), {"value": v})() for v in self.ids]})()
    win = type("W", (), {"id": 7})()
    import unittest.mock as m
    with m.patch.object(live_linux, "_prop", return_value=[2]):  # so meldet es ein Flatpak-Programm selbst
        assert live_linux._pid(D([[], [4711]]), win) == 4711
        assert live_linux._pid(D([]), win) == 2 and live_linux._pid(D(None), win) == 2


def test_der_bildschirm_mit_dem_vorderen_fenster(monkeypatch):
    links, rechts = {"left": 0, "top": 0, "width": 1920, "height": 1080}, {"left": 1920, "top": 0, "width": 2560, "height": 1440}
    d = Desk()
    monkeypatch.setattr(d, "window", lambda: 5)
    wo = [(1800, 100, 900, 700)]
    monkeypatch.setattr(d, "windows", lambda: [(Win(9), (0, 0, 50, 50)), (Win(5), wo[0])])
    assert d._monitor([rechts, links]) is rechts
    wo[0] = (100, 100, 900, 700)
    assert d._monitor([rechts, links]) is links
    monkeypatch.setattr(d, "window", lambda: None)
    assert d._monitor([rechts, links]) is links and d._monitor([rechts]) is rechts


def test_schilder_passen_immer_auf_den_bildschirm():
    marks = [{"x": 1915, "y": 1075, "n": 12}, {"x": 5, "y": 1070, "text": "Ein sehr langer Hinweis, der am Rand liegt und trotzdem ganz zu sehen sein muss"}]
    for size in ((1920, 1080), (3840, 2160)):
        pics = live_linux.Signs.pictures(marks, size, "Was davon meinst du? " * 30)
        assert len(pics) == 4  # Nummer, Hinweis, Punkt, Frage
        for x, y, im in (pics[0], pics[1], pics[3]):
            assert x >= 0 and y >= 0 and x + im.width <= size[0] and y + im.height <= size[1]
    assert live_linux.Signs.pictures([], (1920, 1080), "nur Status") == []


def test_mikrofon_schild_sitzt_unter_windows_in_der_mitte(monkeypatch):
    from flexano import micanzeige, osapi
    gelegt = []
    monkeypatch.setattr(osapi, "screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(live_desk, "Overlay", type("O", (), {"put": lambda self, *a: gelegt.append(a), "close": lambda self: None}))
    micanzeige.WinSign("Mikrofon ist an")
    x, y, w, h = gelegt[0][0]
    assert y == 0 and abs(x + w / 2 - 960) <= 1 and h > 0


def test_lokale_antworten_kennen_die_uhrzeit():
    from flexano import denken
    assert time.strftime("%Y") in denken.known("Welches Datum haben wir heute?") and "Uhr" in denken.known("Wie viel Uhr ist es?")
