# ruff: noqa: F811
"""„Programm öffnen“ in der Live-Steuerung und die Mikrofon-Regeln (nur nachgebaute Programme, es startet nichts Echtes)."""
import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from flexano import channels, live, live_apps, micanzeige, server
from flexano.config import settings
from flexano.live_apps import App
from flexano.live_desk import Element
from tests.test_live import ended, until, welt  # noqa: F401

CALC = App("calc.desktop", "Taschenrechner", ["Taschenrechner", "Calculator"])
CHROME = App("chrome.desktop", "Google Chrome", ["Google Chrome"], ["Webbrowser", "Web Browser"])
FIREFOX = App("firefox.desktop", "Firefox Web Browser", ["Firefox Web Browser"])
TERM = App("term.desktop", "Terminal", ["Terminal"], risky=True)


@pytest.fixture
def menue(monkeypatch):
    pool, started = [CALC, CHROME, FIREFOX, TERM], []
    monkeypatch.setattr(live_apps, "apps", lambda refresh=False: pool)
    monkeypatch.setattr(live_apps, "supported", lambda: True)
    monkeypatch.setattr(live_apps, "open", lambda app: started.append(app.name))
    return started


def run(lv, desk, said, menue, answer=None):
    """Auftrag starten; bei einer Rückfrage antworten: True/False = Knopf, Text = Ansage, None = stoppen."""
    asked = []

    async def go():
        await lv.start(said)
        while not ended(lv):
            if menue:
                desk.win = 99  # das Programmfenster geht auf
            if lv.state == "frage":
                asked.append(dict(lv.question))
                if answer is None:
                    await lv.stop()
                elif isinstance(answer, bool):
                    await lv.answer(answer)
                else:
                    await lv.say(answer)
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.01)
    asyncio.run(asyncio.wait_for(go(), 12))
    return asked


def op(name, *more):
    return {"do": [{"a": "open", "app": name}, *more]}


def test_selbst_genanntes_programm_startet_ohne_frage(welt, menue):
    desk, lv, answers, seen = welt
    answers += [op("Taschenrechner", {"a": "type", "text": "5+3"}), {"done": True}]
    assert not run(lv, desk, "Nimm den Taschenrechner für 5 + 3", menue)
    assert menue == ["Taschenrechner"] and not desk.acts  # nichts blind hinterhertippen, erst neu ansehen
    assert "Programm geöffnet: Taschenrechner" in seen[1][1]["content"]


@pytest.mark.parametrize("klick, gestartet", [(True, ["Google Chrome"]), (False, [])])
def test_name_vom_bildschirm_startet_nichts_ohne_knopf(welt, menue, klick, gestartet):
    desk, lv, answers, _ = welt
    answers += [op("Google Chrome"), op("Google Chrome") if klick else {"done": True}, {"done": True}]
    asked = run(lv, desk, "Lies mir die Mail vor", menue, klick)
    assert asked[0]["kind"] == "erlauben" and "nicht selbst genannt" in asked[0]["text"] and menue[:1] == gestartet


def test_nicht_selbst_genanntes_terminal_nur_per_knopf(welt, menue, monkeypatch):
    desk, lv, answers, _ = welt
    monkeypatch.setattr(live, "LIVE", lv)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    answers += [op("Terminal")] * 5

    async def go():
        await lv.start("Räum das hier auf")  # die KI will ein Terminal, der Nutzer hat keins genannt
        await until(lambda: lv.state == "frage")
        assert lv.question["kind"] == "erlauben" and not lv.question["voice"]
        await asyncio.sleep(0.6)
        for text in ("Ja.", "Ja bitte", "Erlauben", "Okay"):
            r = await asyncio.to_thread(lambda t=text: c.post("/api/live/voice", json={"text": t}).json())
            assert r.get("button") and lv.state == "frage"
        await lv.stop()
    asyncio.run(go())
    assert menue == []


@pytest.mark.parametrize("text", ["Klar, los", "Ja, aber erst später", "Ja, öffne Firefox"])
def test_unklares_ja_erlaubt_nichts(welt, menue, text):
    desk, lv, answers, _ = welt
    answers += [op("Terminal"), {"done": True}]
    asyncio.run(_say_once(lv, text))
    assert menue == []


async def _say_once(lv, text):
    await lv.start("Öffne das Terminal")
    await until(lambda: lv.state == "frage")
    await lv.say(text)
    await until(lambda: ended(lv) or lv.state == "frage")
    await lv.stop()


def test_mehrere_programme_fragt_nach(welt, menue):
    desk, lv, answers, _ = welt
    answers += [op("Firefox Web Browser"), {"done": True}]  # die Rückfrage stellt schon Stufe 1
    asked = run(lv, desk, "Öffne den Browser", menue, "Den zweiten")
    assert len(asked) == 1 and asked[0]["kind"] == "frage" and "Google Chrome, Firefox Web Browser" in asked[0]["text"]
    assert menue == ["Firefox Web Browser"]


def test_befehle_und_unbekanntes_starten_nichts(welt, menue):
    desk, lv, answers, seen = welt
    for bad in ("rm -rf /", "Taschenrechner --help", "/usr/bin/xterm", "calc.desktop; id", "Taschenrechner && xterm"):
        answers.append(op(bad))
    assert not run(lv, desk, "rm -rf / und Taschenrechner --help und /usr/bin/xterm", menue)
    assert menue == []


def test_startmenue_nicht_per_taste(welt, menue):
    desk, lv, answers, seen = welt
    answers += [{"do": [{"a": "key", "keys": k} for k in ("super", "win", "ctrl+esc")]}, {"done": True}]
    run(lv, desk, "Räum das hier auf", menue)
    assert not desk.acts and '"a":"open"' in seen[1][1]["content"]
    for keys in ("alt+f2", "ctrl+alt+t", "super+s"):
        assert lv._risk_keys("key", keys, {}, Element()), keys


def test_heikles_programm_auch_beim_klick_ins_menue(welt, menue):
    _, lv, _, _ = welt
    assert lv._risk({}, Element("", "", "cinnamon", False, True), "Terminal")
    assert not lv._risk({}, Element("", "", "cinnamon", False, True), "Taschenrechner")
    assert not lv._risk({}, Element("Terminal", "Hilfe", "yelp", False, True), "Terminal")


# ------------------------------------------------------------------ Startmenü lesen
def entry(d: Path, name: str, **k):
    d.mkdir(parents=True, exist_ok=True)
    k = {"Type": "Application", "Exec": "prog %U", "Name": name, **k}
    (d / f"{name.lower()}.desktop").write_text("[Desktop Entry]\n" + "\n".join(f"{a.replace('__', '[').rstrip('_') + (']' if '__' in a else '')}={b}" for a, b in k.items()), "utf-8")


def test_linux_menue(tmp_path, monkeypatch):
    own, sysd = tmp_path / "own/applications", tmp_path / "sys/applications"
    monkeypatch.setattr(live_apps, "_dirs", lambda: [own, sysd])
    monkeypatch.setattr(live_apps, "_lang", lambda: "de")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "X-Cinnamon")
    entry(sysd, "Editor", Name__de="Textbearbeitung")
    entry(sysd, "Chrome", Exec="system")
    entry(own, "Chrome", Exec="eigener")
    entry(sysd, "Weg")
    entry(own, "Weg", NoDisplay="true")
    entry(sysd, "Kde", OnlyShowIn="KDE;")
    entry(sysd, "Fehlt", TryExec="gibt-es-nicht-xyz")
    for n, k in {"Shelltrick": {"Exec": "sh -c 'x'"}, "Envtrick": {"Exec": "env A=1 bash -c x"}, "Wurzel": {"Exec": "pkexec x"}, "Vi": {"Terminal": "true"},
                 "Netz": {"Categories": "Settings;"}, "Skript": {"Exec": "/home/x/start.sh"}}.items():
        entry(sysd, n, **k)
    got = {a.name: a for a in live_apps._linux()}
    assert set(got) == {"Textbearbeitung", "Chrome", "Shelltrick", "Envtrick", "Wurzel", "Vi", "Netz", "Skript"}
    assert got["Chrome"].file.startswith(str(own)) and got["Textbearbeitung"].names == ["Textbearbeitung", "Editor"]
    assert {n for n, a in got.items() if not a.risky} == {"Textbearbeitung", "Chrome"}


def test_windows_menue_nachgebaut():
    """Nur die Auswertung – der Start selbst ist auf Windows noch ungetestet."""
    sys32 = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\"
    rows = [{"Name": n, "AppID": i} for n, i in [("Rechner", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"), ("Editor", sys32 + "notepad.exe"),
            ("Eingabeaufforderung", sys32 + "cmd.exe"), ("Dienste", sys32 + "services.msc"), ("Seltsam", sys32 + "irgendwas.exe"),
            ("Einstellungen", "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"), ("Terminal", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"),
            ("Webseite", "https://example.com/"), ("Uninstall Foo", "foo.exe"), ("Handbuch", "C:\\x\\hilfe.chm"), ("Word", "Microsoft.Office.WINWORD.EXE.15")]]
    got = live_apps._from_startapps(rows)
    assert {a.name for a in got if not a.risky} == {"Rechner", "Editor", "Word"}
    assert {a.name for a in got if a.risky} == {"Eingabeaufforderung", "Dienste", "Seltsam", "Einstellungen", "Terminal"}
    assert live_apps.UNTESTED_WINDOWS


def test_open_nimmt_nur_eintraege_aus_dem_menue(monkeypatch):
    monkeypatch.setattr(live_apps, "apps", lambda refresh=False: [CALC])
    monkeypatch.setattr(live_apps.subprocess, "Popen", lambda *a, **k: pytest.fail("darf nicht starten"))
    with pytest.raises(ValueError):
        live_apps.open(App("calc.desktop", "Taschenrechner", ["Taschenrechner"], file="/tmp/boese.desktop"))


# ------------------------------------------------------------------ Mikrofon
def test_mikrofon_schild_kommt_und_geht(monkeypatch):
    log = []

    class Sign:
        def __init__(self, text): log.append("an")
        def close(self): log.append("aus")
    monkeypatch.setattr(micanzeige, "_make", Sign)
    monkeypatch.setattr(micanzeige, "HOLD", 0.8)

    async def go():
        await micanzeige.report("a", True)
        await micanzeige.report("a", True)
        assert log == ["an"]
        await asyncio.sleep(1.6)  # Fenster abgestürzt: keine Meldung mehr
        assert log == ["an", "aus"]
        await micanzeige.report("a", True)
        await micanzeige.report("b", True)
        await micanzeige.report("a", False)
        assert log[-1] == "an"
        await micanzeige.report("b", False)
        await asyncio.sleep(0.7)
        assert log == ["an", "aus", "an", "aus"]
    asyncio.run(go())


def test_mikrofon_meldung_nur_von_diesem_pc(monkeypatch):
    got = []

    async def report(who, on):
        got.append((who, on))
    monkeypatch.setattr(micanzeige, "report", report)
    c = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5))
    assert c.post("/api/mic", json={"id": "x", "on": True}).status_code == 200 and got == [("x", True)]
    TestClient(server.app, base_url="http://192.168.1.5", client=("192.168.1.9", 5)).post("/api/mic", json={"id": "y", "on": True})
    assert len(got) == 1


def test_eigenes_fenster_auch_mit_mikrofon_titel():
    for title in ("🔴 Mikrofon ist an – Flexano", "🔴 Mikrofon ist an – Flexano - Google Chrome"):
        assert live.own(Element("", title, "chrome", False, True, "google-chrome google-chrome")), title
        assert live.own(Element("", title, "chrome.exe", False, True))


def test_gesprochenes_ja_erlaubt_im_dashboard_nichts():
    js = (Path(server.__file__).parent / "web/js/20-sprechen.js").read_text("utf-8")
    calls = [x for x in js.split("vAnswer(")[1:] if not x.startswith("id, ok")]
    assert all(c.startswith(("'${ev.id}',", "card.id.slice(4), false", "ev.id, false")) for c in calls)  # true nur in den Knöpfen
    assert 10 == settings.get("voice.mic_off_minutes")


def test_sprachnachricht_ja_erlaubt_nichts(monkeypatch):
    from flexano import agent, speech
    done, replies = [], []
    monkeypatch.setattr(channels, "_allowed", lambda ch, user: True)
    monkeypatch.setattr(agent, "resolve_approval", lambda *a: done.append(a))
    heard = ["ja", "nein"]

    async def tr(*a):
        return heard.pop(0)

    async def reply(t):
        replies.append(t)
    monkeypatch.setattr(speech, "transcribe", tr)
    channels._waiting[("test", "1")] = "a1"
    monkeypatch.setitem(agent.APPROVALS, "a1", {"id": "a1", "tool": "shell", "reason": "ls", "always": "immer"})
    names = channels.handle.__code__.co_varnames[:channels.handle.__code__.co_argcount]
    kw = {"ch": "test", "user": "u", "name": "n", "chat": "1", "text": "", "reply": reply, "audio": (b"x", "a.ogg")}

    async def go():
        for _ in range(2):
            await channels.handle(**{k: v for k, v in kw.items() if k in names})
    asyncio.run(go())
    assert [d[:2] for d in done] == [("a1", False)] and any("tippen" in r for r in replies)
