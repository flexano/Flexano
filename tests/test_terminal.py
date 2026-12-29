"""Tests: Flexano im Terminal (chat und ask) – Anzeige, Rückfragen, Abbrechen, Befehle, Pipes.

Start:  python -m pytest tests -q   (ohne Internet; der Agent wird nachgebaut)
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import agent, cli, extensions, store, terminal  # noqa: E402

TEXT = "# Titel\nEin **fetter** Satz mit `code` und [Link](https://example.org/a), der so lang ist, dass er schon vor dem Zeilenende erscheint.\n- Punkt\n```python\nx = '**'\n```\nEnde"


def schreibe(stuecke, farbig=False):
    aus = io.StringIO()
    s = terminal.Schreiber(aus, farbig)
    for t in stuecke:
        s.dazu(t)
    s.fertig()
    return aus.getvalue()


@pytest.mark.parametrize("n", [1, 3, 7, 1000])
def test_antwort_kommt_vollstaendig_an(n, monkeypatch):
    assert schreibe([TEXT[i:i + n] for i in range(0, len(TEXT), n)]) == TEXT + "\n"  # ohne Farben (Pipe, Datei): unverändert
    for name, w in (("B", "<b>"), ("C", "<c>"), ("D", "<d>"), ("X", "</>")):
        monkeypatch.setattr(terminal, name, w)
    bunt = schreibe([TEXT[i:i + n] for i in range(0, len(TEXT), n)], True)
    assert "<b>Titel</>" in bunt and "Ein <b>fetter</> Satz mit <c>code</> und Link <d>(https://example.org/a)</>" in bunt
    assert "• Punkt" in bunt and "<c>x = '**'</>" in bunt and "##" not in bunt


def test_lange_absaetze_erscheinen_schon_beim_schreiben():
    aus = io.StringIO()
    s = terminal.Schreiber(aus, False)
    s.dazu("Dieser Absatz hat noch kein Ende, aber man will ihn trotzdem schon lesen ")
    assert "man will ihn" in aus.getvalue() and "\n" not in aus.getvalue()


# ------------------------------------------------------------------ Ein Gespräch mit nachgebautem Agenten
@pytest.fixture
def chat(monkeypatch, capsys):
    """Chat, dessen Agent `ablauf` ausführt; `tasten` sind die Eingaben."""
    class Falsch:
        fehler = None

        def __init__(self, emit, **k):
            self.emit, self.run_id, self.k = emit, "lauf1", k
            chaten.append(self)

        async def run(self, text, sid, files=None):
            self.text, self.files = text, files
            r = await ablauf["fn"](self)
            await self.emit({"type": "final", "text": r, "session": sid, "model": "groq:openai/gpt-oss-120b"})
            return r
    chaten, ablauf, tasten = [], {}, []
    monkeypatch.setattr(agent, "Agent", Falsch)
    monkeypatch.setattr("builtins.input", lambda p="": (print(p, end=""), tasten.pop(0))[1])
    c = terminal.Chat()
    c.fragbar = True
    c.ablauf, c.tasten, c.agenten = ablauf, tasten, chaten
    yield c
    c.zu(1)


async def _erlaubnis(a, immer="immer", tool="shell", args=None):
    return await agent.erlaubnis(tool, "Befehl ausführen: sensors", args or {"command": "sensors"}, a.emit, "terminal", "s1", "lauf1", immer)


@pytest.mark.parametrize("taste,ok,gemerkt", [("j", True, False), ("", False, False), ("nein", False, False), ("i", True, True)])
def test_erlaubnis_im_terminal(chat, capsys, monkeypatch, taste, ok, gemerkt):
    gemerktes = []
    monkeypatch.setattr(agent, "remember_allowed", lambda *a: gemerktes.append(a))

    async def fn(a):
        return "ja" if await _erlaubnis(a) else "nein"
    chat.ablauf["fn"] = fn
    chat.tasten.append(taste)
    assert chat.antworten("mach") is True
    aus = capsys.readouterr().out
    assert "sensors" in aus and "immer erlauben" in aus and ("\nja\n" in aus) is ok and bool(gemerktes) is gemerkt


def test_immer_gibt_es_nur_wo_es_geht(chat, capsys, monkeypatch):
    gemerktes = []
    monkeypatch.setattr(agent, "remember_allowed", lambda *a: gemerktes.append(a))

    async def fn(a):
        return "ja" if await _erlaubnis(a, immer="") else "nein"
    chat.ablauf["fn"] = fn
    chat.tasten.append("i")
    chat.antworten("mach")
    aus = capsys.readouterr().out
    assert "immer" not in aus and "\nnein\n" in aus and not gemerktes


def test_frage_mit_nummer_und_ohne_tastatur(chat, capsys):
    async def fn(a):
        x = agent.Agent.__mro__  # noqa: F841
        fut = asyncio.get_running_loop().create_future()
        agent.QUESTIONS["q1"] = {"id": "q1", "options": ["Blau", "Grün"], "future": fut, "source": "terminal", "ts": 0}
        await a.emit({"type": "question", "id": "q1", "question": "Welche Farbe?", "options": ["Blau", "Grün"]})
        return f"[{await fut}]"
    chat.ablauf["fn"] = fn
    chat.tasten.append("2")
    chat.antworten("frag")
    assert "[Grün]" in capsys.readouterr().out
    chat.fragbar = False  # Skript: niemand da, der antworten könnte
    chat.antworten("frag")
    assert "[]" in capsys.readouterr().out


def test_ohne_tastatur_wird_abgelehnt(chat, capsys):
    async def fn(a):
        return "ja" if await _erlaubnis(a) else "nein"
    chat.ablauf["fn"], chat.fragbar = fn, False
    chat.antworten("mach")
    aus = capsys.readouterr().out
    assert "Abgelehnt" in aus and "\nnein\n" in aus


def test_text_erscheint_beim_schreiben_und_nur_einmal(chat, capsys):
    async def fn(a):
        await a.emit({"type": "delta", "text": "Ich schaue "})
        await a.emit({"type": "delta", "reset": True, "text": ""})
        await a.emit({"type": "tool_call", "name": "weather", "args": {"ort": "Köln"}})
        await a.emit({"type": "delta", "text": "Heute wird es "})
        await a.emit({"type": "delta", "text": "schön. "})
        await a.emit({"type": "learned", "what": "nutzer", "text": "mag Sonne"})
        return "Heute wird es schön."
    chat.ablauf["fn"] = fn
    chat.antworten("Wetter?")
    aus = capsys.readouterr().out
    assert aus.count("Heute wird es") == 1 and "🔧 weather ort=Köln" in aus and "gpt-oss-120b" in aus


def test_nachtraeglich_geaenderte_antwort_kommt_ganz(chat, capsys):
    async def fn(a):
        await a.emit({"type": "delta", "text": "Das sind 41."})
        return "Das sind 42."
    chat.ablauf["fn"] = fn
    chat.antworten("rechne")
    assert "Das sind 42." in capsys.readouterr().out


def test_strg_c_stoppt_nur_die_antwort(chat, capsys, monkeypatch):
    gestoppt = []

    async def fn(a):
        await a.emit({"type": "question", "id": "weg", "question": "Moment?"})  # die Eingabe bricht mit Strg+C ab
        while not gestoppt:
            await asyncio.sleep(.01)
        return "⏹ Abgebrochen."
    monkeypatch.setattr(agent, "cancel", lambda run_id=None, session_id=None, hard=True: gestoppt.append(run_id))

    def strg_c(p=""):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", strg_c)
    chat.ablauf["fn"] = fn
    assert chat.antworten("lang") is False and gestoppt == ["lauf1"] and "Abgebrochen" in capsys.readouterr().out


def test_befehle(chat, capsys, tmp_path):
    alt = store.new_session(source="dashboard")
    store.rename_session(alt, "Urlaub planen")
    for rolle, t in (("user", "Wohin?"), ("assistant", "Nach Norden.")):
        store.add_message(alt, {"role": rolle, "content": t})
    assert chat.befehl("/exit") and not chat.befehl("/hilfe")
    chat.befehl("/gespräche")
    nr = next(i for i, x in enumerate(chat.liste, 1) if x["id"] == alt)
    chat.befehl(f"/weiter {nr}")
    assert chat.sid == alt and "Nach Norden." in capsys.readouterr().out
    (tmp_path / "Notiz.txt").write_text("hallo")

    async def fn(a):
        return "ok"
    chat.ablauf["fn"] = fn
    chat.befehl(f"/datei {tmp_path / 'Notiz.txt'}")
    chat.befehl("/datei /gibt/es/nicht.txt")
    chat.befehl("/stärke ultra")
    chat.befehl("/regler 0")
    chat.antworten("schau")
    a = chat.agenten[-1]
    assert [f["name"] for f in a.files] == ["Notiz.txt"] and Path(a.files[0]["path"]).read_text() == "hallo" and a.k["strength"] == "ultra" and a.k["regler"] == 0
    chat.antworten("noch mal")
    assert chat.agenten[-1].files is None  # die Datei geht nur einmal mit
    chat.befehl("/neu")
    assert chat.sid != alt


def test_mehrzeiliges_bleibt_eine_nachricht(chat, monkeypatch):
    chat.tasten += ["erste\\", "zweite", "dritte"]
    noch = [True, False]
    monkeypatch.setattr(terminal, "_wartet_noch", lambda: noch.pop(0))
    assert chat.lesen() == "erste\nzweite\ndritte"


# ------------------------------------------------------------------ flexano ask
def test_ask_gibt_nur_die_antwort_aus(monkeypatch, capsys):
    class Falsch:
        fehler = None

        def __init__(self, emit, **k):
            self.emit, self.run_id = emit, "x"

        async def run(self, text, sid, files=None):
            await self.emit({"type": "tool_call", "name": "shell", "args": {}})
            ok = await agent.erlaubnis("shell", "rm -rf /", {}, self.emit, "terminal")
            await self.emit({"type": "final", "text": f"**{text}** {ok}", "session": sid})
    monkeypatch.setattr(agent, "Agent", Falsch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("aus der Pipe\n"))
    monkeypatch.setattr(terminal, "_aus_pipe", lambda: "aus der Pipe")
    cli.main(["ask", "Was", "ist", "das?"])
    r = capsys.readouterr()
    assert r.out == "**Was ist das?\n\naus der Pipe** False\n" and "Abgelehnt" in r.err and "rm -rf" in r.err


def test_ask_meldet_fehler_mit_rueckgabe_1(monkeypatch, capsys):
    class Falsch:
        fehler = ValueError("weg")

        def __init__(self, emit, **k):
            self.emit, self.run_id = emit, "x"

        async def run(self, text, sid, files=None):
            await self.emit({"type": "final", "text": "⚠️ weg", "session": sid})
    monkeypatch.setattr(agent, "Agent", Falsch)
    monkeypatch.setattr(terminal, "_aus_pipe", lambda: "")
    for argv in (["ask", "x"], ["ask"], ["ask", "x", "-d", "/gibt/es/nicht"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 1


def test_erweiterungen_im_terminal_ohne_hintergrund():
    extensions.save_files("terminalprobe", {"main.py": 'LIEF=[]\nasync def run(f):\n    LIEF.append(1)\ndef on_startup(f):\n    LIEF.append(2)\nTOOLS=[{"name":"tp","run":lambda a: "x"}]\n'})

    async def go():
        await extensions.set_enabled("terminalprobe", True)
        await asyncio.sleep(.02)
        voll = list(extensions.LOADED["terminalprobe"]["module"].LIEF)
        await extensions.load_all(hintergrund=False)
        await asyncio.sleep(.02)
        info = extensions.LOADED["terminalprobe"]
        werkzeuge = [t.name for t in extensions.tools()]
        await extensions.delete("terminalprobe")
        return voll, info["module"].LIEF, werkzeuge
    voll, nur, werkzeuge = asyncio.run(go())
    assert sorted(voll) == [1, 2] and nur == [] and "tp" in werkzeuge


def test_beim_beenden_wartet_niemand_auf_den_aufpasser_und_der_browser_geht_zu(chat, monkeypatch):
    from flexano import browser, fehler
    zu = []

    async def close():
        zu.append(1)
        browser.B.ctx = None

    async def start():
        fehler.nebenbei(asyncio.sleep(60), dauernd=True)
        fehler.nebenbei(asyncio.sleep(.3))
    monkeypatch.setattr(browser.B, "ctx", object())
    monkeypatch.setattr(browser, "close", close)
    asyncio.run_coroutine_threadsafe(start(), chat.loop).result(5)
    t = time.time()
    assert fehler.offen()
    chat.zu()
    assert .2 < time.time() - t < 5 and zu == [1] and not fehler.offen()
