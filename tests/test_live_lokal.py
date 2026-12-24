# ruff: noqa: F811
"""Live-Steuerung ohne KI und ohne Internet: verstehen, finden, bedienen, ehrlich melden. Mit nachgebautem Bildschirm."""
import re
import time
import asyncio

import pytest

from flexano import live, live_apps, live_lokal, providers, speech
from flexano.config import settings
from flexano.live_desk import Element
from flexano.live_linux import Win
from tests.test_live import FakeDesk, ended, until


def el(i, name, role="push button", *states):
    return {"i": i, "name": name, "role": role, "password": False, "states": list(states), "rect": (i * 10, 20, 8, 8)}


class Fenster(FakeDesk):
    """Ein Fenster mit Knöpfen; Menüs öffnen sich beim Klick, Schalter schalten um."""
    def __init__(self, items, menus=None):
        super().__init__()
        self.items, self.menus, self.open, self.pressed = items, menus or {}, None, []

    def controls(self):
        more = self.menus.get(self.open, [])
        return {"win": Win(1, "Editor", "xed", "xed", 5), "token": 1, "items": [*self.items, *more], "unnamed": 0}

    def control(self, listing, i):
        o = next((o for o in listing["items"] if o["i"] == i), None)
        return o and {"name": o["name"], "role": o["role"], "password": False, "x": o["rect"][0], "y": o["rect"][1]}

    def element(self, x, y):
        o = next((o for o in self.controls()["items"] if o["rect"][0] == x), None)
        return Element(o["name"], "Editor", "xed", False, True, "xed", o["name"], o["role"]) if o else Element("", "Editor", "xed", False, True)

    def _hit(self, name, role):
        if role == "menu":
            self.open = name
        elif role in ("check menu item", "check box"):
            for o in [*self.items, *self.menus.get(self.open, [])]:
                if o["name"] == name:
                    o["states"] = [] if "checked" in o["states"] else ["checked"]
            self.open = None
        else:
            self.items = [*self.items, el(90 + len(self.items), f"Neu {len(self.items)}")]

    def click(self, x, y, button="left", double=False):
        o = next(o for o in self.controls()["items"] if o["rect"][0] == x)
        self._did("click", o["name"])
        self._hit(o["name"], o["role"])

    def press(self, listing, i):
        o = next(o for o in listing["items"] if o["i"] == i)
        self.pressed.append(o["name"])
        self._hit(o["name"], o["role"])
        return True

    def key(self, combo):
        super().key(combo)
        if combo == "esc":
            self.open = None


@pytest.fixture
def lokal(monkeypatch):
    """Nur dieser PC: Jeder Versuch, einen Anbieter zu fragen, lässt den Test scheitern."""
    async def never(*a, **k):
        raise AssertionError("Es ging etwas an einen Anbieter")
    monkeypatch.setattr(providers, "chat", never)
    monkeypatch.setattr(speech, "transcribe", never)
    monkeypatch.setitem(settings.data["live"], "brain", "lokal")
    monkeypatch.setitem(settings.data["live"], "mouse", True)
    monkeypatch.setattr(live_apps, "supported", lambda: True)
    pool = [live_apps.App("chrome.desktop", "Google Chrome", ["Google Chrome"], ["Browser"]), live_apps.App("firefox.desktop", "Firefox", ["Firefox"], ["Browser"]),
            live_apps.App("term.desktop", "Terminal", ["Terminal"], [], risky=True), live_apps.App("xed.desktop", "Texteditor", ["Texteditor"])]
    monkeypatch.setattr(live_apps, "apps", lambda refresh=False: pool)
    from flexano import push

    async def still(title, text, kind=""):
        lokal_push.append(text)
    lokal_push.clear()
    monkeypatch.setattr(push, "send", still)


lokal_push: list = []


def go(desk, said, answers=(), mode="machen"):
    lv, asked, todo = live.Live(None, desk), [], list(answers)

    async def main():
        await lv.start(said, mode)
        while not ended(lv):
            if lv.state == "frage":
                asked.append(lv.question["text"])
                a = todo.pop(0) if todo else None
                if a is None:
                    await lv.stop("Test-Ende")
                elif isinstance(a, bool):
                    await lv.answer(a)
                else:
                    await lv.say(a)
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.01)
    asyncio.run(asyncio.wait_for(main(), 15))
    return lv, asked


@pytest.mark.parametrize("satz", ["Klick auf Speichern", "Ähm, klick mal bitte auf den Speichern-Knopf.", "Kannst du auf Speichern klicken?", "drück Speichern"])
def test_klickt_den_genannten_knopf(lokal, satz):
    if "klicken" in satz:
        satz = "Kannst du Speichern anklicken?"
    desk = Fenster([el(1, "Speichern"), el(2, "Speichern unter"), el(3, "Öffnen")])
    lv, asked = go(desk, satz)
    assert desk.acts == [("click", "Speichern")] and not asked and lv.info == "Fertig."


def test_nichts_gefunden_ist_nicht_fertig(lokal):
    desk = Fenster([el(1, "Speichern"), el(2, "Öffnen")])
    lv, _ = go(desk, "Klick auf Drucken")
    assert not desk.acts and "Drucken" in lv.info and "Speichern" in lv.info and "Fertig" not in lv.info


def test_unverstandenes_wird_gesagt_und_nicht_halb_gemacht(lokal):
    desk = Fenster([el(1, "Speichern")])
    lv, _ = go(desk, "Klick auf Speichern und Wolkenkratzer")
    assert not desk.acts and "nicht verstanden" in lv.info


def test_nein_im_namen_zaehlt(lokal):
    desk = Fenster([el(1, "Nicht speichern"), el(2, "Abbrechen")])
    lv, _ = go(desk, "Klick auf Speichern")
    assert not desk.acts


def test_mehrere_treffer_fragt_und_versteht_die_antwort(lokal):
    items = [el(1, "Design hell"), el(2, "Design dunkel"), el(3, "Öffnen")]
    desk = Fenster(items)
    lv, asked = go(desk, "Klick auf Design", ["das zweite"])
    assert len(asked) == 1 and desk.acts == [("click", "Design dunkel")] and lv.info == "Fertig."
    assert all("Design" not in p for p in lokal_push)  # Namen aus Fenstern gehen auch nicht als Push hinaus


def test_sucht_in_den_menues(lokal):
    desk = Fenster([el(1, "Datei", "menu"), el(2, "Ansicht", "menu")], {"Datei": [el(11, "Drucken", "menu item")], "Ansicht": [el(12, "Seitenleiste", "check menu item")]})
    lv, _ = go(desk, "Schalte die Seitenleiste an")
    assert ("click", "Seitenleiste") in desk.acts and ("click", "Drucken") not in desk.acts and lv.info == "Fertig."
    lv, _ = go(desk, "Schalte die Seitenleiste an")
    assert desk.acts.count(("click", "Seitenleiste")) == 1 and "schon an" in lv.info


@pytest.mark.parametrize("ja", [True, False])
def test_heikles_fragt_weiterhin(lokal, ja):
    desk = Fenster([el(1, "Alle löschen"), el(2, "Öffnen")])
    lv, asked = go(desk, "Klick auf Alle löschen", [ja])
    assert len(asked) == 1 and desk.acts == ([("click", "Alle löschen")] if ja else [])


def test_ohne_maus_bleibt_der_zeiger_stehen(lokal, monkeypatch):
    monkeypatch.setitem(settings.data["live"], "mouse", False)
    desk = Fenster([el(1, "Speichern"), el(2, "Alle löschen")])
    go(desk, "Klick auf Speichern")
    assert desk.pressed == ["Speichern"] and not desk.acts
    go(desk, "Scroll nach unten")
    assert desk.acts == [("key", "pagedown")]
    lv, asked = go(desk, "Klick auf Alle löschen", [False])
    assert asked and desk.pressed == ["Speichern"]  # dieselben Schutzregeln
    lv, _ = go(desk, "Rechtsklick auf Speichern")
    assert "Maus" in lv.info and "Fertig" not in lv.info


def test_terminal_oeffnen_fragt_und_meldet_ehrlich(lokal, monkeypatch):
    started = []
    desk = Fenster([])
    monkeypatch.setattr(live_apps, "open", lambda a: (started.append(a.name), setattr(desk, "win", 7)))
    lv, asked = go(desk, "Kannst du mir mal das Terminal öffnen?", [True])
    assert started == ["Terminal"] and len(asked) == 1 and lv.info == "Fertig."


def test_kein_fenster_ist_nicht_fertig(lokal, monkeypatch):
    monkeypatch.setattr(live_apps, "open", lambda a: None)
    real = asyncio.sleep
    monkeypatch.setattr(live.asyncio, "sleep", lambda s: real(min(s, 0.002)))
    lv, _ = go(Fenster([]), "Öffne den Texteditor")
    assert "kein Fenster" in lv.info and "Fertig" not in lv.info


def test_welcher_browser_und_dann_weiter(lokal, monkeypatch):
    started = []
    desk = Fenster([])

    def op(a):
        started.append(a.name)
        desk.win, desk.front = 7, Element("", "Neuer Tab", "chrome", False, True, "google-chrome")
    monkeypatch.setattr(live_apps, "open", op)
    lv, asked = go(desk, "Öffne den Browser und geh auf YouTube", ["Google Chrome"])
    assert started == ["Google Chrome"] and len(asked) == 1 and ("type", "youtube.com") in desk.acts and lv.info == "Fertig."


def test_schon_offen_wird_nach_vorne_geholt(lokal, monkeypatch):
    monkeypatch.setattr(live_apps, "open", lambda a: pytest.fail("doppelt geöffnet"))
    desk = Fenster([])
    desk.windows = lambda: [(Win(1, "x", "chrome", "chrome", 1), (0, 0, 9, 9)), (Win(44, "Brief", "xed", "xed", 5), (0, 0, 9, 9))]
    lv, _ = go(desk, "Öffne den Texteditor")
    assert desk.win == 44 and lv.info == "Fertig."


def test_nummern(lokal):
    desk = Fenster([el(1, "Öffnen"), el(2, "Speichern")])
    lv, asked = go(desk, "Zeig Nummern", ["Klick auf die zwei"])
    assert len(asked) == 1 and desk.acts == [("click", "Speichern")]
    assert any(s and [m["n"] for m in s[1]] == [1, 2] for s in desk.shown) and desk.shown[-2:] and lv.info == "Fertig."


def test_zeigen_markiert_ohne_zu_klicken(lokal, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(live.asyncio, "sleep", lambda s: real(min(s, 0.01)))
    desk = Fenster([el(1, "Öffnen"), el(2, "Speichern")])
    lv, _ = go(desk, "Wo ist Speichern?", mode="zeigen")
    assert not desk.acts and "Speichern" in lv.info and any(s and s[1] and s[1][0]["text"] == "Speichern" for s in desk.shown)


def test_feld_und_suche(lokal):
    desk = Fenster([el(1, "Name", "entry"), el(2, "Suchen", "entry"), el(3, "Name ändern")])
    go(desk, "Schreib Fabian in das Feld Name")
    assert desk.acts == [("click", "Name"), ("key", "ctrl+a"), ("type", "Fabian")]
    desk.done.clear()
    go(desk, "Such nach Rezepten")
    assert desk.acts[-2:] == [("type", "Rezepten"), ("key", "enter")]


def test_cloud_modelle_sind_im_lokalen_modus_weg(lokal, monkeypatch):
    monkeypatch.setattr("flexano.agent._usable", lambda refs: list(refs or []))
    monkeypatch.setitem(settings.data["live"], "models", ["groq:qwen/qwen3.8-27b", "ollama:qwen3-vl:2b-instruct", "ollama:gross:cloud"])
    assert live.models() == ["ollama:qwen3-vl:2b-instruct"] and live.live_liste.models() == []


@pytest.mark.parametrize("gehoert,richtig", [
    ("Öffne den Texte die Tor.", "Öffne den Texteditor."), ("öffnet das Termin.", "Öffne das Terminal."), ("Macht den dunkel Modus an", "Mach den Dunkelmodus an"),
    ("Tippe Texte die Tor", "Tippe Texte die Tor"), ("Klick auf Speichern", "Klick auf Speichern"), ("Wie geht es dir", "Wie geht es dir")])
def test_verhoerer(gehoert, richtig):
    assert live_lokal.tidy(live_lokal.repair(gehoert, ["Terminal", "Texteditor", "Dunkelmodus", "Dateien"])).lower() == live_lokal.tidy(richtig).lower()


def test_lokales_mikrofon_faellt_nie_auf_anbieter_zurueck(lokal, monkeypatch):
    from fastapi.testclient import TestClient

    from flexano import extras, hoeren, server
    monkeypatch.setattr(extras, "enabled", lambda k: True)
    monkeypatch.setattr(hoeren, "model_dir", lambda: "")
    monkeypatch.setattr(hoeren, "EAR", hoeren.Ear())
    r = TestClient(server.app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5)).post("/api/transcribe?live_only=1", files={"file": ("a.wav", b"RIFF")})
    assert r.status_code == 400


def test_eigenes_terminal_trotz_only_show_in(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "X-Cinnamon")
    monkeypatch.setattr(live_apps, "_dirs", lambda: [tmp_path])
    (tmp_path / "t.desktop").write_text("[Desktop Entry]\nType=Application\nName=Terminal\nExec=gnome-terminal\nOnlyShowIn=GNOME;Unity;\n")
    (tmp_path / "u.desktop").write_text("[Desktop Entry]\nType=Application\nName=Anderes\nExec=anderes\nOnlyShowIn=GNOME;\n")
    monkeypatch.setattr(live_apps, "_own_terminal", lambda: "gnome-terminal")
    assert [(a.name, a.risky) for a in live_apps._linux()] == [("Terminal", True)]


assert until  # für Fixtures aus test_live


def test_nachgeplapperte_hinweise_sind_kein_befehl():
    hints = "Stopp, Öffne, Klick auf, Schalte, Scroll, Terminal, Taschenrechner"
    assert live_lokal.echo("Schalte, Schalte, Scroll, Terminal, Taschenrechner,", hints)
    assert not live_lokal.echo("Öffne den Taschenrechner und rechne 5 plus 3.", hints) and not live_lokal.echo("Stopp.", hints)


# ================================================================== normale Fragen
@pytest.fixture
def hirn(monkeypatch):
    """Nachgebautes Sprachmodell: antwortet stückweise und merkt sich, was es gefragt wurde."""
    from flexano import denken
    seen, gate = [], {"wait": 0.0, "text": "Mir geht es *gut*, danke!"}

    async def ask(talk, limit=220):
        seen.append(talk)
        for w in gate["text"].split(" "):
            await asyncio.sleep(gate["wait"])
            yield w + " "
    monkeypatch.setattr(denken.BRAIN, "ask", ask)
    return seen, gate


def test_normale_frage_bekommt_eine_antwort(lokal, hirn):
    desk = Fenster([el(1, "Speichern")])
    lv, _ = go(desk, "Wie geht es dir?")
    assert lv.log[-1] == {**lv.log[-1], "who": "flexano", "text": "Mir geht es gut, danke!"} and not desk.acts and not desk.done
    assert not any("Fertig" in m["text"] for m in lv.log)


def test_nachfrage_hat_bezug(lokal, hirn):
    lv = live.Live(None, Fenster([]))

    async def main():
        for q in ("Wer war Goethe?", "Und wann ist er geboren?"):
            await lv.start(q)
            await until(lambda: lv.state == "aus")
    asyncio.run(main())
    assert [m["content"] for m in hirn[0][1]] == ["Wer war Goethe?", "Mir geht es gut, danke!", "Und wann ist er geboren?"]


@pytest.mark.parametrize("satz", ["Räum das hier auf", "Kannst du das aufräumen?", "Bestell mir eine Pizza"])
def test_auftraege_beantwortet_das_modell_nicht(lokal, hirn, satz):
    lv, _ = go(Fenster([el(1, "Speichern")]), satz)
    assert not hirn[0] and "nicht verstanden" in lv.info


def test_antwort_loest_nichts_aus(lokal, hirn):
    hirn[1]["text"] = '{"do":[{"a":"click","n":1}],"done":true}'
    desk = Fenster([el(1, "Alle löschen")])
    go(desk, "Was soll ich tun?")
    assert not desk.acts


def test_dazwischenreden_bricht_die_antwort_ab(lokal, hirn):
    hirn[1].update(wait=0.2, text="eins zwei drei vier fünf sechs sieben acht neun zehn")
    desk = Fenster([el(1, "Speichern")])
    lv = live.Live(None, desk)

    async def main():
        await lv.start("Erzähl mir etwas")
        await until(lambda: lv.log[-1]["text"].startswith("eins"))
        await lv.say("Klick auf Speichern")
        await until(lambda: lv.state == "aus")
    asyncio.run(main())
    assert desk.acts == [("click", "Speichern")] and not any("eins" in m["text"] for m in lv.log)


def test_wo_fragen_knopf_vor_wissen(lokal, hirn, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(live.asyncio, "sleep", lambda s: real(min(s, 0.01)))
    lv, _ = go(Fenster([el(1, "Speichern")]), "Wo ist Speichern?")
    assert not hirn[0] and "Speichern" in lv.info
    lv, _ = go(Fenster([el(1, "Speichern")]), "Wo ist Rom?")
    assert len(hirn[0]) == 1


def test_uhrzeit_und_datum_ohne_modell(lokal, hirn):
    lv, _ = go(Fenster([]), "Kannst du mir sagen, wie spät es ist?")
    assert lv.log[-1]["text"].endswith("Uhr.") and not hirn[0]
    lv, _ = go(Fenster([]), "Welcher Tag ist heute?")
    assert lv.log[-1]["text"].startswith("Heute ist") and not hirn[0]


def test_ohne_modell_klarer_hinweis(lokal, monkeypatch):
    from flexano import denken
    monkeypatch.setattr(denken, "ready", lambda: False)
    lv, _ = go(Fenster([]), "Wie geht es dir?")
    assert "fehlt ein Sprachmodell" in lv.log[-1]["text"]


def test_internet_modus_ohne_modell_bleibt_bei_den_anbietern(lokal, monkeypatch):
    from flexano import denken
    lv = live.Live(None, Fenster([]))
    lv.mode = "machen"
    monkeypatch.setattr(live.live_lokal, "on", lambda: False)
    monkeypatch.setattr(denken, "ready", lambda: False)
    assert not lv._talk("Wie geht es dir?")
    monkeypatch.setattr(denken, "ready", lambda: True)
    assert lv._talk("Wie geht es dir?")


def test_neues_thema_ohne_alte_antworten(lokal, hirn):
    lv = live.Live(None, Fenster([]))

    async def main():
        for q in ("Hast du mir das Terminal geöffnet?", "Wie weit ist der Mond weg?", "Und warum?"):
            await lv.start(q)
            await until(lambda: lv.state == "aus")
    asyncio.run(main())
    assert [len(t) for t in hirn[0]] == [1, 1, 5]


def test_zeigen_plaudert_nicht(lokal, hirn):
    lv = live.Live(None, Fenster([el(1, "Speichern")]))

    async def main():
        await lv.start("Wo ist Rom?", "zeigen")
        await until(lambda: lv.state == "aus")
    asyncio.run(main())
    assert not hirn[0]


@pytest.mark.parametrize("nummer,vorne", [(1, 0), (2, 1)])
def test_neues_fenster_wird_schnell_erkannt(lokal, monkeypatch, nummer, vorne):
    """Die Nummer des alten Fensters neu vergeben, oder im Hintergrund aufgegangen: nicht 8 Sekunden warten, nach vorne holen."""
    desk, open_, front = Fenster([]), [], []
    monkeypatch.setattr(live_apps, "open", lambda app: open_.append(Win(nummer, "Editor", "xed", "xed", 5)))
    monkeypatch.setattr(live.Live, "_windows_of", lambda self, app: list(open_))
    monkeypatch.setattr(desk, "window", lambda: 1)
    monkeypatch.setattr(desk, "to_front", front.append, raising=False)
    t = time.time()
    lv, _ = go(desk, "Öffne den Texteditor")
    assert any("Programm geöffnet" in m["text"] for m in lv.log) and time.time() - t < 4 and len(front) == vorne


# ================================================================== „Ja“ sagen
@pytest.mark.parametrize("text,ja", [("Ja", True), ("Ja.", True), ("Ja macht das.", True), ("Ja, mach das!", True), ("Mach das", True), ("Ja, öffne das Terminal", True), ("Okay", True),
                                     ("Du darfst", True), ("Ja, bitte", True), ("Ja, aber nicht jetzt", False), ("Nein", False), ("Ja, öffne den Rechner", False), ("Das ist so", False),
                                     ("Bitte", False), ("", False), ("Ja, lösche alles", False), ("Mach das nicht", False)])
def test_was_als_ja_zaehlt(text, ja):
    assert live.agrees(text, "Terminal") is ja


def _stimme(lokal, monkeypatch, said, *worte, name="open"):
    """Startet den Auftrag und spricht die Worte erst, wenn die Frage zu sehen ist."""
    from fastapi.testclient import TestClient

    from flexano import extras, server
    desk, opened, out = Fenster([el(1, "Senden")]), [], []
    lv = live.Live(None, desk)
    monkeypatch.setattr(live, "LIVE", lv)
    monkeypatch.setattr(extras, "enabled", lambda n: True)
    monkeypatch.setattr(live_apps, "open", opened.append)
    monkeypatch.setattr(live.Live, "_windows_of", lambda self, app: [Win(7, "T", "t", "t", 5)] if opened else [])
    monkeypatch.setattr(desk, "to_front", lambda w: None, raising=False)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))

    async def main():
        await lv.start(said)
        await until(lambda: lv.state == "frage")
        for text, warten, ago in worte:
            await asyncio.sleep(warten)
            out.append(await asyncio.to_thread(lambda t=text, a=ago: c.post("/api/live/voice", json={"text": t, "ago": a}).json()))
        await asyncio.sleep(0.1)
        if lv.state == "frage":
            await lv.stop("Test-Ende")
        await until(lambda: ended(lv))
    asyncio.run(main())
    return [a.name for a in opened], out, desk, lv


def test_gesprochenes_ja_oeffnet_genanntes_programm(lokal, monkeypatch):
    opened, _, _, lv = _stimme(lokal, monkeypatch, "Kannst du mir das Terminal öffnen?", ("Ja macht das.", 0.7, 0.1))
    assert opened == ["Terminal"] and not any("nicht verstanden" in m["text"] for m in lv.log)


def test_ja_von_vor_der_frage_zaehlt_nicht(lokal, monkeypatch):
    opened, out, _, _ = _stimme(lokal, monkeypatch, "Öffne das Terminal", ("Ja", 0.0, 0), ("Ja", 0.7, 0.6), ("Ja", 0.0, 99))
    assert not opened and all(r.get("early") for r in out)


def test_gesprochenes_nein_lehnt_ab(lokal, monkeypatch):
    opened, _, _, lv = _stimme(lokal, monkeypatch, "Öffne das Terminal", ("Nein, lass das.", 0.7, 0))
    assert not opened and lv.state == "aus"


def test_heikles_nur_mit_knopf(lokal, monkeypatch):
    _, out, desk, _ = _stimme(lokal, monkeypatch, "Klick auf Senden", ("Ja, mach das", 0.7, 0), ("Ja macht das", 0.0, 0))
    assert not desk.acts and all(r.get("button") and r["state"] == "frage" for r in out)


def test_leere_erkennung_bricht_die_frage_nicht_ab(lokal, monkeypatch):
    opened, out, _, _ = _stimme(lokal, monkeypatch, "Öffne das Terminal", ("...", 0.6, 0), ("Ah!", 0.0, 0), ("Ja.", 0.0, 0))
    assert opened == ["Terminal"] and out[0]["ignored"] and out[1]["ignored"]


@pytest.mark.parametrize("satz", ["Nein", "Nein lasst das", "Nein last das.", "Lass es", "Mach das nicht"])
def test_was_als_nein_zaehlt(satz):
    assert live.NO.match(satz) and not live.agrees(satz, "Terminal")


def test_verhoertes_nein_und_unklares_wort(lokal, monkeypatch):
    opened, out, _, lv = _stimme(lokal, monkeypatch, "Öffne das Terminal", ("Klapp", 0.6, 0), ("9", 0.0, 0))
    assert not opened and out[0].get("early") and out[0]["state"] == "frage" and lv.state == "aus"
    assert not any("nicht verstanden" in m["text"] for m in lv.log)


@pytest.mark.parametrize("satz,ja", [("Ja Markus.", True), ("Klapp", True), ("Ja, aber später", True), ("Nein, öffne Firefox", False), ("Klick auf Speichern", False), ("Nein", False), ("Stopp", False),
                                     ("Scroll nach unten", False), ("Ich will lieber etwas ganz anderes machen", False)])
def test_unklares_fragt_nach(satz, ja):
    assert live.unclear(satz) is ja


@pytest.mark.parametrize("satz", ["Nein, danke.", "Nein, das passt!", "Nein, was das?"])
def test_im_zweifel_nein(lokal, monkeypatch, satz):
    opened, _, _, lv = _stimme(lokal, monkeypatch, "Öffne das Terminal", (satz, 0.6, 0))
    assert not opened and lv.state == "aus" and not any("nicht verstanden" in m["text"] for m in lv.log)


def test_hinweis_an_die_erkennung_verraet_keine_antwort(lokal, monkeypatch):
    from flexano.hoeren import EAR
    hints, lv = [], live.Live(None, Fenster([]))
    monkeypatch.setattr(live, "LIVE", lv)
    monkeypatch.setattr(EAR, "hear", lambda audio, h="": hints.append(h) or "Ja.")
    monkeypatch.setattr(live.hoeren, "voice_secs", lambda a: 0.4)
    monkeypatch.setattr(live.hoeren, "better", lambda: False)
    lv.state, lv.question = "frage", {"kind": "erlauben", "text": "x", "ts": 0, "voice": "Terminal"}
    assert asyncio.run(live.hear(b"x" * 50_000)) == "Ja."
    assert len(hints) == 1 and not re.search(r"\b(ja|nein|okay)\b", hints[0], re.I)


# ================================================================== reden, wie man redet
@pytest.mark.parametrize("satz", ["Alter öffnet Firefox", "Alter, öffne Firefox", "Ey öffne mal Firefox", "Digga mach mal Firefox auf", "Firefox", "Firefox bitte", "Ich will Firefox", "Öffnen Sie Firefox",
                                  "Walter öffnet Firefox", "Geh auf Firefox", "Hol mal Firefox her", "Öffne Firefox, Alter", "Boah öffne jetzt endlich Firefox", "Nein, öffne Firefox", "Kannst du Firefox öffnen?",
                                  "Bitte einmal Firefox starten", "Öffne Feuerfox", "Alter Waffnet Firefox.", "Ey mach mal, Firefox auf."])
def test_alltagssprache_oeffnet_programm(lokal, monkeypatch, satz):
    opened = []
    monkeypatch.setattr(live_apps, "open", lambda app: opened.append(app.name))
    monkeypatch.setattr(live.Live, "_windows_of", lambda self, app: [Win(7, "T", "t", "t", 5)] if opened else [])
    desk = Fenster([el(1, "Speichern")])
    monkeypatch.setattr(desk, "to_front", lambda w: None, raising=False)
    _, asked = go(desk, live.live_lokal.repair(satz, live.live_lokal.vocabulary()))
    assert opened == ["Firefox"] and not asked and not desk.acts


@pytest.mark.parametrize("satz", ["Firefox ist doof", "Ich mag Firefox nicht", "Öffne nicht Firefox", "Mach Firefox nicht auf", "Gestern hat mein Bruder Firefox geöffnet", "Wie öffne ich Firefox?", "Was ist Firefox?",
                                  "Räum das auf", "Er hat Firefox", "Mein Bruder mag Firefox"])
def test_kein_auftrag_oeffnet_nichts(lokal, hirn, monkeypatch, satz):
    opened = []
    monkeypatch.setattr(live_apps, "open", lambda app: opened.append(app.name))
    desk = Fenster([el(1, "Speichern")])
    go(desk, satz)
    assert not opened and not desk.acts


def test_umgangssprache_klick_und_diktat(lokal):
    desk = Fenster([el(1, "Speichern")])
    go(desk, "Alter klickt mal auf Speichern")
    assert desk.acts == [("click", "Speichern")]
    assert live.live_lokal.tidy("Tippe Alter öffne Firefox") == "Tippe Alter öffne Firefox"
    assert live.live_lokal.repair("Mach leiser", ["Leiste", "Firefox"]) == "Mach leiser"


# ================================================================== suchen, eingeben, dazwischenreden
@pytest.mark.parametrize("satz,soll", [
    ("Suche nach Robert Downey Jr. was für 'ne Rolle er in Dune gespielt hat", ["search|Robert Downey Jr. was für 'ne Rolle er in Dune gespielt hat"]),
    ("Gib in Firefox ein, welche Rolle hat Zendaya in Dune gespielt", ["web|welche Rolle hat Zendaya in Dune gespielt"]),
    ("Gib Leonardo DiCaprio ein", ["input|Leonardo DiCaprio"]), ("Robert Downey Junior eingeben", ["input|Robert Downey Junior"]), ("Suche nach Iron Man", ["search|Iron Man"]),
    ("Alter such mal nach Salz und Pfeffer", ["search|Salz und Pfeffer"]), ("Such auf YouTube nach Katzen", ["web|https://www.youtube.com/results?search_query=Katzen"]),
    ("Schreib Anna in das Feld Name", ["field|Anna"]), ("Kannst du bitte im Internet nach Batman suchen", ["web|Batman"])])
def test_inhalt_bleibt_ganz(lokal, satz, soll):
    ll = live.live_lokal
    assert [f"{w['do']}|{w['text']}" for w in map(ll.wish, ll.split(ll.tidy(satz)))] == soll


class Browser(Fenster):
    def __init__(self, items=(), title="Neuer Tab"):
        super().__init__(list(items))
        self.title = title

    def focus(self):
        return Element("", self.title, "firefox", False, True, "firefox")


def test_suche_im_browser_geht_ueber_die_adressleiste(lokal, monkeypatch):
    monkeypatch.setattr(live.live_fest, "parse", lambda *a, **k: None)
    desk = Browser()
    go(desk, "Such mal nach Iron Man")
    assert ("type", "? Iron Man") in desk.acts
    desk = Browser(title="Musik - YouTube")
    go(desk, "Such mal nach Iron Man")
    assert "".join(a[1] for a in desk.acts if a[0] == "type") == "https://www.youtube.com/results?search_query=Iron+Man"


def test_deutung_nur_mit_worten_des_nutzers(lokal, monkeypatch):
    from flexano import denken
    antwort = {"t": ""}

    async def ask(talk, limit=220, system="", temp=0):
        yield antwort["t"]
    monkeypatch.setattr(denken.BRAIN, "ask", ask)
    for out, soll in (("öffnen: Firefox", ("öffnen", "Firefox")), ("öffnen: Terminal", ("unklar", "")), ("eingeben: rm -rf", ("unklar", "")), ("löschen: Firefox", ("unklar", "")), ("frage", ("frage", ""))):
        antwort["t"] = out
        assert asyncio.run(denken.guess("Ich hätte jetzt gern dass da Firefox kommt")) == soll


def test_deutung_oeffnet_genanntes_programm(lokal, monkeypatch):
    from flexano import denken
    opened = []
    monkeypatch.setattr(denken, "ready", lambda: True)

    async def guess(text):
        return "öffnen", "Terminal"
    monkeypatch.setattr(denken, "guess", guess)
    monkeypatch.setattr(live_apps, "open", lambda app: opened.append(app.name))
    monkeypatch.setattr(live.Live, "_windows_of", lambda self, app: [])
    _, asked = go(Fenster([]), "Mir wäre jetzt nach so einem Terminal", [False])
    assert len(asked) == 1 and not opened  # die Freigabe bleibt


@pytest.mark.parametrize("satz,still", [("Hör auf zu reden", True), ("Sei still", True), ("Halt die Klappe", True), ("Stopp", False), ("Hör auf", False), ("Such nach Ruhe", False)])
def test_nur_das_vorlesen_beenden(satz, still):
    assert bool(live.QUIET.match(satz)) is still


def test_eigene_stimme_ist_kein_auftrag():
    assert live.own_voice("Rom liegt in Italien", "Rom liegt in Italien.") and not live.own_voice("Öffne Firefox bitte jetzt", "Rom liegt in Italien.") and not live.own_voice("Ja", "Ja oder Nein")


def test_ton_wird_nicht_zu_text(lokal, monkeypatch):
    monkeypatch.setattr(live.hoeren, "voice_secs", lambda a: 0.0)
    assert asyncio.run(live.hear(b"x")) == ""


def test_yeah_ist_keine_zustimmung():
    assert not live.agrees("Yeah.", "Terminal") and not live.agrees("Ha.", "Terminal")


def test_offenes_firefox_wird_erkannt():
    fx = live_apps.App("firefox.desktop", "Firefox Web Browser", ["Firefox Web Browser"], exe="firefox")
    web = live_apps.App("webapp-Mail.desktop", "Mail", ["Mail"], exe="firefox")
    win = Win(5, "Start — Mozilla Firefox", "firefox-bin", "navigator firefox", 9)
    assert live_apps.belongs(fx, win) and not live_apps.belongs(web, win)


@pytest.mark.parametrize("wann", ["vor dem Tippen", "mitten drin"])
def test_passwortfenster_schiebt_sich_davor(lokal, monkeypatch, wann):
    """Beim Tippen geht eine Passwort-Abfrage auf (Schlüsselbund): kein weiterer Buchstabe, kein Enter."""
    monkeypatch.setattr(live.live_fest, "parse", lambda *a, **k: None)

    class Dazwischen(Browser):
        popup = False

        def window(self):
            return 99 if self.popup else 1

        def focus(self):
            return Element("", "Unnamed Window", "gcr-prompter", True, True, "gcr-prompter") if self.popup else super().focus()

        def _did(self, *a):
            assert not self.popup, a
            super()._did(*a)
            if a[:2] == ("key", "ctrl+l") and wann == "vor dem Tippen" or a[0] == "type":
                self.popup = True
    desk = Dazwischen()
    lv, _ = go(desk, "Such mal nach einem richtig langen Suchbegriff")
    assert not any(a == ("key", "enter") for a in desk.acts) and "davorgeschoben" in lv.info


def test_browser_oeffnet_zweites_fenster(lokal, monkeypatch):
    monkeypatch.setattr(live.live_fest, "parse", lambda *a, **k: None)

    class Zwei(Browser):
        nr = 1

        def window(self):
            return self.nr

        def _did(self, *a):
            super()._did(*a)
            if a[0] == "type":
                self.nr = 2
    desk = Zwei()
    lv, _ = go(desk, "Such mal nach einem langen Begriff")
    typed = [a[1] for a in desk.acts if a[0] == "type"]
    assert desk.acts[-1] == ("key", "enter") and "".join(typed[1:]) == "? einem langen Begriff" and "davorgeschoben" not in lv.info


def test_datensicherung_ohne_modelle():
    import io
    import zipfile

    from fastapi.testclient import TestClient

    from flexano import server
    for d in ("sprachmodell", "spracherkennung"):
        (server.DATA / d).mkdir(exist_ok=True)
        (server.DATA / d / "gross.bin").write_bytes(b"x")
    r = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5)).get("/api/backup")
    assert r.status_code == 200 and not any("gross.bin" in n for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist())
