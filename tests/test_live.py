"""Live-Steuerung: Schleife, Not-Aus, Rückfragen und der Schutz vor Selbst-Freigaben – mit nachgebautem Bildschirm und Modell."""
import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from flexano import extras, live, providers, push, server
from flexano.config import settings
from flexano.live_desk import Element, draw


class FakeDesk:
    def __init__(self):
        self.area, self.expected, self.last_input = (0, 0, 2000, 1000), None, 0.0
        self.done, self.at, self.front, self.shown = [], Element("", "Editor", "notepad.exe", False, True), Element("", "Editor", "notepad.exe", False, True), []
        self.n, self.moved, self.escaped, self.win = 0, False, False, 1

    def capture(self):
        self.n += 1
        return Image.new("RGB", (400, 200), (self.n * 40 % 255, 0, 0))

    def esc(self): return self.escaped
    def cursor(self): return (1234, 567)
    def taken_over(self): return self.moved
    def element(self, x, y): return self.at
    def focus(self): return self.front
    def window(self): return self.win
    def windows(self): return []
    def popups(self): return []
    def controls(self): return None
    def holds(self, *texts): return None
    def mine(self, text): return "", False, False
    def bars(self): return []
    def to_front(self, h): self.win = h
    def minimize(self, h): self.done.append(("min", h))
    def show(self, status="", marks=None): self.shown.append((status, marks or []))
    def hide(self): self.shown.append(None)
    def click(self, x, y, button="left", double=False): self._did("click", x, y, button, double)
    def drag(self, *a): self._did("drag", *a)
    def scroll(self, *a): self._did("scroll", *a)
    def type(self, text): self._did("type", text)
    def key(self, combo): self._did("key", combo)

    def _did(self, *a):
        self.last_input = time.time()
        self.done.append(a)

    @property
    def acts(self): return [a for a in self.done if a[0] != "min"]


@pytest.fixture
def welt(monkeypatch):
    """(Desk, Live, Antworten der KI, was die KI gesehen hat)"""
    desk, answers, seen = FakeDesk(), [], []
    monkeypatch.setattr(live, "models", lambda: ["test:bild"])

    async def chat(ref, msgs, tools=None, temperature=None, max_tokens=None):
        seen.append(msgs)
        a = answers.pop(0) if answers else {"done": True}
        if callable(a):
            a = await a()
        return providers.Reply(text=a if isinstance(a, str) else json.dumps(a), tool_calls=[], thinking="", model=ref, usage={}, stop="")
    monkeypatch.setattr(providers, "chat", chat)
    monkeypatch.setattr(live, "confirmed", lambda el, target: True)  # diese Regel hat eigene Tests (test_live_stufen.py)
    events = []

    async def still(*a, **k):
        events.append({"type": "push"})
        await asyncio.sleep(30)  # eine langsame Push-Nachricht darf nichts aufhalten
    monkeypatch.setattr(push, "send", still)

    async def cast(ev):
        events.append(ev)
    lv = live.Live(cast, desk)
    lv.events = events
    old, refine = settings.get("access.level"), settings.get("live.refine")
    settings.set("live.refine", "aus")  # der zweite Blick hat eigene Tests
    yield desk, lv, answers, seen
    settings.set("access.level", old)
    settings.set("live.refine", refine)


async def until(cond, seconds=6.0):
    end = time.time() + seconds
    while not cond():
        assert time.time() < end, "Zeit abgelaufen"
        await asyncio.sleep(0.01)


def ended(lv):
    return lv.state == "aus" and (lv.task is None or lv.task.done())


def click(target="Datei", x=500, y=250, **k):  # Tausendstel des quadratisch aufgefüllten Bilds: 400×200 → Mitte bei y=250
    return {"a": "click", "x": x, "y": y, "target": target, **k}


def test_macht_mehrere_schritte_auf_einmal(welt):
    desk, lv, answers, seen = welt
    answers += [{"say": "Los", "do": [click(), {"a": "type", "text": "Hallo", "target": "Text"}, {"a": "key", "keys": "ctrl+s"}]}, {"say": "Fertig", "done": True}]

    async def go():
        assert await lv.start("Schreib Hallo in die Datei") == ""
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert desk.acts == [("click", 1000, 500, "left", False), ("type", "Hallo"), ("key", "ctrl+s")]
    assert lv.steps == 3 and len(seen) == 2 and seen[0][1]["images"] and "Schreib Hallo in die Datei" in seen[0][1]["content"]
    assert lv.preview == "" and desk.shown[-1] is None  # kein Bild behalten, Rahmen weg


def test_tausendstel_auf_quadratischem_bild(welt):
    """Breite Bildschirme gehen quadratisch aufgefüllt ans Modell; y=500 wäre dann im schwarzen Rand, also außerhalb."""
    desk, lv, answers, seen = welt
    answers += [{"do": [click(x=500, y=100), click(x=500, y=600)]}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    import base64
    import io
    sent = Image.open(io.BytesIO(base64.b64decode(seen[0][1]["images"][0]["data"])))
    assert sent.width == sent.height == 400 and "quadratisch" in seen[0][0]["content"]
    assert desk.acts == [("click", 1000, 200, "left", False)]  # 100/1000 von 400 = 40 von 200 Bildpunkten → 200 von 1000


def test_bildpunkte_oder_tausendstel(welt, monkeypatch):
    desk, lv, answers, _ = welt
    monkeypatch.setattr(live, "models", lambda: ["anthropic:claude-opus-5-5"])
    answers += [{"do": [click(x=200, y=100), click(x=9999, y=5)]}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert desk.acts == [("click", 1000, 500, "left", False)]  # Bild 400×200 auf 2000×1000; daneben wird nie geklickt


@pytest.mark.parametrize("name,target,extra", [("Senden", "Weiter", {}), ("", "Jetzt kaufen", {}), ("", "Blauer Knopf", {"risk": "schickt die Mail ab"}),
                                               ("Konto löschen", "Konto", {}), ("Allow", "ok", {}), ("Ja", "", {}), ("setup.exe", "Datei", {})])
def test_heikles_fragt_und_nein_gilt(welt, name, target, extra):
    desk, lv, answers, seen = welt
    desk.at = Element(name, "Mail", "mail.exe", False, bool(name))
    answers += [{"do": [click(target, **extra)]}]

    async def go():
        await lv.start("x")
        await until(lambda: lv.state == "frage")
        assert not desk.acts and lv.question["kind"] == "erlauben"
        await lv.answer(False)
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts and "nicht erlaubt" in seen[1][1]["content"]


def test_heikles_mit_erlaubnis(welt):
    desk, lv, answers, _ = welt
    answers += [{"do": [click("Senden")]}]

    async def go():
        await lv.start("x")
        await until(lambda: lv.state == "frage")
        await lv.answer(True)
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert len(desk.acts) == 1


@pytest.mark.parametrize("name", ["Einstellungen", "Speichern", "Datei", "Weiter", "Suche", "Design", "Posteingang", "Dunkel", "Bilder", "Sendung ansehen"])
def test_harmloses_fragt_nicht(welt, name):
    _, lv, _, _ = welt
    assert lv._risk({}, Element(name, "Fenster", "x.exe", False, True), name) == ""


def test_tasten_und_eingaben(welt):
    _, lv, _, _ = welt
    chat, term = Element("Nachricht", "WhatsApp", "whatsapp.exe", False, True), Element("", "Terminal", "windowsterminal.exe", False, True)
    note = Element("Text", "Editor", "notepad.exe", False, True)
    assert lv._risk_keys("key", "enter", {}, chat) and lv._risk_keys("type", "Hi\n", {}, chat) and not lv._risk_keys("type", "Hi", {}, chat)
    assert lv._risk_keys("type", "dir", {}, term) and lv._risk_keys("key", "win+r", {}, note)
    assert lv._risk_keys("key", "delete", {}, Element("Urlaub.jpg", "Bilder", "explorer.exe", False, True))
    assert not lv._risk_keys("key", "ctrl+s", {}, note) and not lv._risk_keys("key", "enter", {}, note)
    claude = Element("", "Flexano Modellwechsel — Claude", "claude-desktop", False, True, "com.anthropic.claude com.anthropic.claude")
    assert lv._risk_keys("key", "enter", {}, claude) and lv._risk_keys("type", "Taschenrechner\n", {}, claude)


def test_passwort_und_eigenes_fenster_sind_tabu(welt):
    desk, lv, answers, seen = welt
    answers += [{"do": [{"a": "type", "text": "geheim", "target": "Feld"}]}, {"do": [{"a": "type", "text": "1234", "target": "PIN"}]}]
    desk.front = Element("Feld", "Login", "x.exe", True, True)

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
        desk.front = Element("", "Editor", "x.exe", False, True)
        desk.at = Element("Erlauben", "Flexano", "msedge.exe", False, True)
        answers[:] = [{"do": [{"a": "type", "text": "1234", "target": "PIN"}]}, {"do": [click("Weiter")]}]
        await lv.start("y")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts and "gibt der Nutzer selbst ein" in seen[1][1]["content"] and "Flexano-Fenster" in seen[-1][1]["content"]


def test_esc_stoppt_mitten_im_stapel(welt):
    desk, lv, answers, _ = welt
    answers += [{"do": [click(), {"a": "wait", "seconds": 5}, click()]}]

    async def go():
        await lv.start("x")
        await until(lambda: desk.acts)
        desk.escaped = True
        t = time.time()
        await until(lambda: ended(lv))
        assert time.time() - t < 0.5
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert len(desk.acts) == 1


def test_maus_bewegt_macht_pause_und_weiter(welt, monkeypatch):
    desk, lv, answers, _ = welt
    answers += [{"do": [click(), {"a": "wait", "seconds": 5}, click()]}]

    async def go():
        await lv.start("x")
        await until(lambda: desk.acts)
        desk.moved = True
        await until(lambda: lv.state == "pause")
        await asyncio.sleep(0.2)
        assert len(desk.acts) == 1
        desk.moved = False
        await lv.say("weiter")
        await until(lambda: ended(lv))
    logged = []
    monkeypatch.setattr(live.store, "log", lambda msg, level="info": logged.append(msg))
    asyncio.run(go())
    assert any(m.startswith("Live: click bei (1000, 500)") for m in logged)
    assert any("Maus-Übernahme erkannt" in m and "stand bei (1234, 567)" in m for m in logged)


def test_neue_ansage_unterbricht_das_denken(welt):
    desk, lv, answers, seen = welt

    async def slow():
        await asyncio.sleep(30)
    answers += [slow, {"do": [click("Rot")]}]

    async def go():
        await lv.start("Mach es blau")
        await until(lambda: seen)
        t = time.time()
        await lv.say("Nein, rot")
        await until(lambda: ended(lv))
        assert time.time() - t < 4
    asyncio.run(go())
    assert "zählt am meisten): Nein, rot" in seen[1][1]["content"] and "Mach es blau" in seen[1][1]["content"] and len(desk.acts) == 1


def test_stopp_gesprochen_und_rueckfrage(welt):
    desk, lv, answers, seen = welt
    answers += [{"ask": "Welche Datei?"}, {"do": [click()]}, {"ask": "Und jetzt?"}]

    async def go():
        await lv.start("Öffne die Datei")
        await until(lambda: lv.state == "frage")
        await lv.say("Die erste")
        await until(lambda: len(seen) == 3 and lv.state == "frage")
        await lv.say("Stopp!")
        assert lv.state == "aus"
    asyncio.run(go())
    assert "Welche Datei?" in seen[1][1]["content"] and "Die erste" in seen[1][1]["content"]


def test_zeigen_klickt_nie_und_wartet(welt):
    desk, lv, answers, seen = welt
    answers += [{"say": "Hier", "show": [{"x": 500, "y": 500, "text": "Hier klicken"}], "do": [click()]}, {"done": True}]

    async def go():
        await lv.start("Wo?", "zeigen")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts and any(s and s[1] and s[1][0]["x"] == 1000 for s in desk.shown)


def test_kaputte_antworten_enden_verstaendlich(welt):
    desk, lv, answers, _ = welt
    answers += ["Ich kann das nicht"] * 3

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts and "Bild-Modell" in lv.log[-1]["text"]


def test_zugriffsstufen(welt):
    desk, lv, answers, _ = welt

    async def go():
        settings.set("access.level", "aus")
        assert await lv.start("x") and lv.state == "aus"
        settings.set("access.level", "nur_lesen")
        assert await lv.start("x", "machen") and lv.state == "aus"
        assert await lv.start("x", "zeigen") == ""
        await lv.stop()
        settings.set("access.level", "ohne_loeschen")
        answers[:] = [{"do": [click("Datei löschen")]}]
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts


def test_kann_sich_nicht_selbst_etwas_erlauben(welt, monkeypatch):
    desk, lv, _, _ = welt
    monkeypatch.setattr(live, "LIVE", lv)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    lv.state, desk.last_input = "laeuft", time.time() + 5
    for path in ("/api/approvals/x", "/api/live/say", "/api/live/answer", "/api/extras"):
        assert c.post(path, json={"ok": True, "text": "x"}).status_code == 409, path
    assert c.get("/api/approvals").status_code == 200
    assert c.post("/api/live/stop").status_code == 200 and lv.state == "aus"
    assert c.post("/api/approvals/x", json={"ok": True}).status_code == 200


def test_gesprochenes_ja_erlaubt_nichts(welt, monkeypatch):
    desk, lv, _, _ = welt
    monkeypatch.setattr(live, "LIVE", lv)
    lv.state, lv.question = "frage", {"kind": "erlauben", "text": "Senden"}
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    r = c.post("/api/live/voice", json={"text": "Ja."}).json()
    assert r["button"] and r["state"] == "frage"


def test_ausgeschaltet_geht_nichts():
    extras.set_enabled("live", False)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    assert c.get("/api/live").status_code == 403 and c.post("/api/live/start", json={"text": "x"}).status_code == 403


def test_zeichnung_ist_durchsichtig():
    im = draw((800, 450), "Flexano steuert", [{"x": 400, "y": 300, "text": "Hier klicken"}])
    assert im.mode == "RGBA" and im.getpixel((200, 200))[3] == 0 and im.getpixel((1, 200))[3] > 100


# ------------------------------------------------------------------ Linux: Fenster vom X-Server, Knopfnamen über AT-SPI
def lx(name="", window="Fenster", program="", password=False, wm_class=""):
    return Element(name, window, program, password, True, wm_class)


def test_linux_terminals_dateimanager_und_passwortprogramme(welt):
    _, lv, _, _ = welt
    for el in (lx(window="fh@laptop: ~", program="gnome-terminal-server", wm_class="gnome-terminal-server gnome-terminal"),
               lx(window="~", program="python3", wm_class="terminator terminator"),  # Programmname verrät nichts, Fensterklasse schon
               lx(window="~", program="kitty", wm_class="kitty kitty")):
        assert lv._risk_keys("type", "ls", {}, el).startswith("In ")
    assert lv._risk_keys("key", "delete", {}, lx("Urlaub.jpg", "Bilder", "nemo", wm_class="nemo nemo"))
    assert not lv._risk_keys("type", "Hallo", {}, lx("Text", "Unbenannt – Texteditor", "xed", wm_class="xed xed"))
    for el in (lx(window="Authentifizierung", program="polkit-gnome-authentication-agent-1"),
               lx(window="Entsperren", program="gcr-prompter", wm_class="gcr-prompter gcr-prompter"),
               lx(window="Anmelden", program="chrome", password=True)):
        assert live.secret(el)
    assert not live.secret(lx(window="Editor", program="xed"))


def test_linux_eigenes_fenster_an_der_fensterklasse(welt):
    """Das Dashboard im eigenen Programm-Fenster hat die Klasse „Flexano“ – auch wenn der Titel gerade anders lautet."""
    desk, lv, answers, seen = welt
    desk.at = lx("Erlauben", "Freigaben", "chrome", wm_class="127.0.0.1__ flexano")
    desk.front = lx("", "Freigaben", "chrome", wm_class="127.0.0.1__ flexano")
    answers += [{"do": [click("Erlauben")]}, {"do": [{"a": "type", "text": "ja", "target": "Feld"}]}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert not desk.acts and seen[2][1]["content"].count("Flexano-Fenster") == 2
    assert live.own(lx(window="Flexano – Google Chrome", program="chrome")) and not live.own(lx(window="Meine Flexano-Notizen", program="xed"))
    assert live.own(lx(window="Flexano - Google Chrome", program="chrome", wm_class="google-chrome google-chrome"))  # als Tab im Browser
    for title in ("Flexano Modellwechsel und Mikrofon-Bestätigung — Claude", "Flexano – Notizen.txt", "Flexano"):
        assert not live.own(lx(window=title, program="claude-desktop", wm_class="com.anthropic.claude com.anthropic.claude")), title
    assert live.own(Element("", "Flexano", "msedge.exe", False, True)) and not live.own(Element("", "Flexano Ideen – Word", "winword.exe", False, True))


def test_linux_hilfsprozess_haengt_nicht_mit(tmp_path, monkeypatch):
    """Antwortet AT-SPI nicht (hängendes Programm), gibt es nach kurzer Zeit „unbekannt“ und beim nächsten Mal einen frischen Hilfsprozess."""
    import sys

    from flexano import live_linux
    slow = tmp_path / "langsam.py"
    slow.write_text("import json, sys, time\nprint(json.dumps({'id': 0, 'ok': True, 'ready': True}), flush=True)\n"
                    "for line in sys.stdin:\n    req = json.loads(line)\n    if req['op'] == 'at': time.sleep(30)\n"
                    "    print(json.dumps({'id': req['id'], 'ok': True, 'name': 'Senden', 'password': False}), flush=True)\n")
    monkeypatch.setattr(live_linux, "HELPER", slow)
    monkeypatch.setattr(live_linux, "_python_with_gi", lambda: sys.executable)
    ax = live_linux.Atspi()
    try:
        t = time.time()
        assert ax.ask(op="at", x=1, y=1) is None and time.time() - t < live_linux.TIMEOUT + 1.5
        assert ax.proc is None
        assert ax.ask(op="focus")["name"] == "Senden"  # neu gestartet
    finally:
        ax.close()


def test_linux_ohne_atspi_bleibt_alles_unbekannt(monkeypatch):
    from flexano import live_linux
    monkeypatch.setattr(live_linux, "_python_with_gi", lambda: None)
    ax = live_linux.Atspi()
    assert ax.ask(op="focus") is None and ax.broken and ax.ask(op="at", x=1, y=1) is None


# ------------------------------------------------------------------ Mikrofon: Füllsel starten nichts, Gesprochenes erst nach kurzer Anzeige
@pytest.mark.parametrize("text", ["Ja, ja, ja.", "Ähm", "hm, okay", "Okay. Gut.", "Mhm", "Untertitel der Amara.org-Community", "Vielen Dank fürs Zuschauen!", ""])
def test_fuellsel_sind_kein_auftrag(text):
    assert live.filler(text)


@pytest.mark.parametrize("text", ["Mach den Dunkelmodus an", "Ja, öffne bitte die Einstellungen", "Stopp", "Nein", "weiter", "Gut, dann speicher die Datei"])
def test_echte_ansagen_bleiben(text):
    assert not live.filler(text)


def test_mikrofon_startet_nie_direkt(welt, monkeypatch):
    desk, lv, answers, _ = welt
    monkeypatch.setattr(live, "LIVE", lv)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    r = c.post("/api/live/voice", json={"text": "Ja, ja, ja."}).json()
    assert r["ignored"] and r["state"] == "aus" and not r.get("confirm")
    r = c.post("/api/live/voice", json={"text": "Mach den Dunkelmodus an"}).json()
    assert r["confirm"] == "Mach den Dunkelmodus an" and r["state"] == "aus" and not lv.log  # nur angezeigt, nicht gestartet


def test_mikrofon_waehrend_der_arbeit(welt, monkeypatch):
    desk, lv, answers, _ = welt
    monkeypatch.setattr(live, "LIVE", lv)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    lv.state = "laeuft"
    said = []

    async def say(text):
        said.append(text)
    monkeypatch.setattr(lv, "say", say)
    assert c.post("/api/live/voice", json={"text": "Ja, ja."}).json()["ignored"] and not said  # unterbricht nicht
    c.post("/api/live/voice", json={"text": "Nein, das andere Fenster"})
    assert said == ["Nein, das andere Fenster"]  # gilt sofort
    lv.state, lv.question = "frage", {"kind": "frage", "text": "Soll ich die Datei überschreiben oder umbenennen?"}
    c.post("/api/live/voice", json={"text": "Ja."})
    assert said[-1] == "Ja."  # Antwort auf eine Rückfrage kommt an


def test_dashboard_zeigt_gesprochenes_vor_dem_start():
    from pathlib import Path
    js = (Path(live.__file__).parent / "web" / "js" / "35-live.js").read_text("utf-8")
    assert "lvPend(r.confirm)" in js and "lvPendCancel" in js and "LVWAIT" in js


# ------------------------------------------------------------------ Zweiter Blick: Ausschnitt vergrößert, Stelle genauer
def test_ausschnitt_bleibt_im_bild():
    im = Image.new("RGB", (400, 200))
    cut, left, top = live.crop_around(im, 390, 5, 120)
    assert cut.size == (120, 120) and (left, top) == (280, 0)
    cut, left, top = live.crop_around(im, 200, 100, 999)
    assert cut.size == (200, 200) and (left, top) == (100, 0)


def test_zweiter_blick_verschiebt_den_klick(welt):
    desk, lv, answers, seen = welt
    settings.set("live.refine", "auto")
    answers += [{"do": [click("Speichern")]}, {"x": 750, "y": 500}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    # erste Stelle (1000, 500) → Ausschnitt 200×200 ab (100, 0) im 400×200-Bild → 750/500 davon = (250, 100) → Bildschirm (1250, 500)
    assert desk.acts == [("click", 1250, 500, "left", False)]
    assert "vergrößerter Ausschnitt" in seen[1][0]["content"] and "Speichern" in seen[1][0]["content"]
    sent = Image.open(__import__("io").BytesIO(__import__("base64").b64decode(seen[1][0]["images"][0]["data"])))
    assert sent.size == (400, 400)


@pytest.mark.parametrize("second", [{"x": None, "y": None}, "kein JSON", {"x": 4000, "y": 10}])
def test_zweiter_blick_ohne_ergebnis_bleibt_bei_der_ersten_stelle(welt, second):
    desk, lv, answers, _ = welt
    settings.set("live.refine", "an")
    answers += [{"do": [click("Speichern")]}, second]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert desk.acts == [("click", 1000, 500, "left", False)]


def test_zweiter_blick_nur_wenn_noetig(welt, monkeypatch):
    _, lv, _, _ = welt
    settings.set("live.refine", "auto")
    assert lv._refine_on("groq:qwen/qwen3.8-27b") and not lv._refine_on("anthropic:claude-opus-5-5")  # Bildpunkt-Modelle treffen selbst
    settings.set("live.precise", ["groq:qwen/qwen3.8-27b"])
    assert not lv._refine_on("groq:qwen/qwen3.8-27b")  # gemessen genau genug
    settings.set("live.precise", [])
    settings.set("live.refine", "aus")
    assert not lv._refine_on("groq:qwen/qwen3.8-27b")


# ------------------------------------------------------------------ Limits beim Anbieter: warten statt aufgeben, kurze Gründe
def test_limit_wartet_und_macht_weiter(welt, monkeypatch):
    desk, lv, answers, seen = welt

    async def limit():
        raise providers.ProviderError("429: Rate limit reached for model `qwen/qwen3.8-27b`. Please try again in 450ms.", retryable=True)
    answers += [limit, limit, limit, limit, {"do": [click()]}, {"done": True}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv), 10)
    asyncio.run(go())
    texts = [m["text"] for m in lv.log]
    assert desk.acts == [("click", 1000, 500, "left", False)] and any(t.startswith("Kurz warten") for t in texts)
    assert not any("429" in t for t in texts)


def test_esc_beim_warten_auf_das_limit(welt):
    desk, lv, answers, _ = welt

    async def limit():
        raise providers.ProviderError("429: rate limit. Please try again in 20s.", retryable=True)
    answers += [limit] * 5

    async def go():
        await lv.start("x")
        await until(lambda: any(m["text"].startswith("Kurz warten") for m in lv.log))
        t = time.time()
        desk.escaped = True
        await until(lambda: lv.state == "aus", 2)
        assert time.time() - t < 0.5
    asyncio.run(go())
    assert not desk.acts


def test_gruende_sind_kurz():
    assert live.reason("groq:qwen/qwen3.8-27b", providers.ProviderError("429: {\"error\":{\"message\":\"Rate limit reached\"}}")) == "qwen3.8-27b: Limit"
    assert live.reason("nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", providers.ProviderError('503: {"error":{"message":"content safety screening is temporarily unavailable"}}')) \
        == "nemotron-3.5-super-vl-120b-a12b: Anbieter gestört (503)"
    assert live.reason("x:y", asyncio.TimeoutError()) == "y: zu langsam"
    assert live.retry_after("Please try again in 1m2.5s") == 30.0 and live.retry_after("try again in 450ms") == 0.75 and live.retry_after("nichts") == 3.0


# ------------------------------------------------------------------ Eigene Bewegung ≠ Übernahme (Linux: jeder Schritt dauert)
class SlowMouse:
    """Echter Desk, nur die Maus ist nachgebaut: jede Bewegung braucht 60 ms, die Maus hängt so lange am alten Punkt."""
    def __init__(self, monkeypatch):
        from flexano.live_desk import Desk
        self.pos, self.done, self.human = (0, 0), [], None
        self.desk = Desk()
        monkeypatch.setattr(self.desk, "cursor", lambda: self.human or self.pos)
        monkeypatch.setattr(self.desk, "_mouse", self.mouse)

    def mouse(self, action, x=None, y=None, button="left", amount=3):
        if action == "move":
            time.sleep(0.06)
            self.pos = (x, y)
            if len([d for d in self.done if d == "move"]) == 2 and self.human_at_third:
                self.human = (5, 900)  # der Mensch greift mitten in der Bewegung zu
        self.done.append(action)

    human_at_third = False


def test_eigene_langsame_bewegung_ist_keine_uebernahme(monkeypatch):
    import threading
    m = SlowMouse(monkeypatch)
    alarms, stop = [], threading.Event()

    def watch():
        while not stop.is_set():
            alarms.append(m.desk.taken_over())
            time.sleep(0.004)
    t = threading.Thread(target=watch)
    t.start()
    try:
        m.desk.click(1000, 600)
    finally:
        stop.set()
        t.join()
    assert len(alarms) > 50 and not any(alarms) and m.done[-1] == "click" and m.desk.expected == (1000, 600)


def test_eingriff_waehrend_der_bewegung_klickt_nicht(monkeypatch):
    from flexano.live_desk import TakenOver
    m = SlowMouse(monkeypatch)
    m.human_at_third = True
    with pytest.raises(TakenOver):
        m.desk.click(1000, 600)
    assert "click" not in m.done and m.desk.taken_over()


def test_eingriff_vor_der_bewegung_klickt_nicht(monkeypatch):
    from flexano.live_desk import TakenOver
    m = SlowMouse(monkeypatch)
    m.desk.click(500, 500)
    m.human = (40, 40)
    with pytest.raises(TakenOver):
        m.desk.click(800, 300)
    assert m.done.count("click") == 1


def test_live_macht_pause_wenn_die_maus_unterwegs_genommen_wird(welt, monkeypatch):
    from flexano.live_desk import TakenOver
    desk, lv, answers, _ = welt

    def grabbed(*a, **k):
        raise TakenOver("erwartet (1000, 500), Maus bei (5, 900)")
    monkeypatch.setattr(desk, "click", grabbed)
    answers += [{"do": [click(), {"a": "type", "text": "Hallo", "target": "Feld"}]}]

    async def go():
        await lv.start("x")
        await until(lambda: lv.state == "pause")
        await asyncio.sleep(0.2)
        await lv.stop()
    asyncio.run(go())
    assert not desk.acts and any("Maus genommen" in m["text"] for m in lv.log)


# ------------------------------------------------------------------ Dauer-Mikrofon
@pytest.mark.parametrize("text", ["Schalte die Untertitel ein", "Mach Untertitel für das Video an", "Untertitel aus", "Lass den Wecker bis zum nächsten Mal aus"])
def test_echte_auftraege_sind_keine_geister(text):
    assert not live.ghost(text) and not live.filler(text)


@pytest.mark.parametrize("text", ["Untertitel im Auftrag des ZDF für funk, 2017", "Untertitelung des ZDF, 2020", "Untertitel von Stephanie Geiges", "Untertitel"])
def test_erfundene_untertitel_bleiben_geister(text):
    assert live.ghost(text)


@pytest.mark.parametrize("text", ["Stopp!", "Abbrechen", "Nein."])
def test_stopp_ohne_laufenden_auftrag_startet_nichts(text):
    from fastapi.testclient import TestClient

    r = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5)).post("/api/live/voice", json={"text": text}).json()
    assert r.get("cancel") and r.get("ignored") and not r.get("confirm")


def test_transcribe_laesst_geister_weg(monkeypatch):
    from fastapi.testclient import TestClient

    from flexano import speech
    said = ["Untertitel der Amara.org-Community", "Schalte die Untertitel ein"]

    async def stt(*a, **k):
        return said.pop(0)
    monkeypatch.setattr(speech, "stt_chain", lambda: ["groq:whisper"])
    monkeypatch.setattr(speech, "_stt_one", stt)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    got = [c.post("/api/transcribe", files={"file": ("a.wav", b"x")}).json()["text"] for _ in range(2)]
    assert got == ["", "Schalte die Untertitel ein"]


def test_fenster_kommt_auch_ohne_klick_zurueck(welt, monkeypatch):
    desk, lv, answers, _ = welt
    front = []
    monkeypatch.setattr(desk, "to_front", front.append)
    answers += [{"done": True}]

    async def go():
        await lv.start("x")
        lv.home = 77  # wie nach dem Minimieren des Dashboards
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert front == [77] and lv.home is None


@pytest.mark.parametrize("was", ["maus", "ansage"])
def test_pause_oder_ansage_beim_warten_auf_das_limit_bricht_nicht_ab(welt, was):
    desk, lv, answers, seen = welt

    async def limit():
        raise providers.ProviderError("429: rate limit. Please try again in 20s.", retryable=True)
    answers += [limit, {"done": True}]

    async def go():
        await lv.start("x")
        await until(lambda: any(m["text"].startswith("Kurz warten") for m in lv.log))
        if was == "maus":
            desk.moved = True
            await until(lambda: lv.state == "pause")
            await asyncio.sleep(0.3)
            assert lv.state == "pause"  # früher: „Es ging nicht weiter:“
            desk.moved = False
            await lv.resume()
        else:
            await lv.say("Nimm das andere")
        await until(lambda: ended(lv), 3)
    asyncio.run(go())
    assert lv.state == "aus" and "nichts gemacht" in lv.log[-1]["text"] and len(seen) == 2  # kein falsches „Fertig“


def test_zweiter_blick_wartet_kurzes_limit_ab(welt):
    desk, lv, answers, _ = welt
    settings.set("live.refine", "an")

    async def limit():
        raise providers.ProviderError("429: rate limit (TPM). Please try again in 300ms.", retryable=True)
    answers += [{"do": [click("Speichern")]}, limit, {"x": 750, "y": 500}, {"done": True}]

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv))
    asyncio.run(go())
    assert desk.acts == [("click", 1250, 500, "left", False)]


def test_tageslimit_wartet_nicht_sinnlos(welt):
    desk, lv, answers, _ = welt

    async def daily():
        raise providers.ProviderError("429: Rate limit reached on tokens per day (TPD): Limit 200000, Used 199373. Please try again in 11m14.2s.", retryable=True)
    answers += [daily] * 5

    async def go():
        await lv.start("x")
        await until(lambda: ended(lv), 5)
    asyncio.run(go())
    texts = [m["text"] for m in lv.log]
    assert "Tageslimit erreicht, etwas frei in 11 Min." in texts[-1] and not any(t.startswith("Kurz warten") for t in texts)
