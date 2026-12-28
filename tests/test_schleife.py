"""Werkzeug-Schleife und Ausweichen zwischen Modellen – ohne Internet."""
import asyncio
import os
import tempfile
import time

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import modelle, providers, schleife  # noqa: E402
from flexano.providers import FAST_FAIL, Pause, ProviderError, Reply  # noqa: E402
from flexano.schleife import Anzeige, ein_befehl, kurz_gesagt, tool_loop  # noqa: E402
from flexano.tools import Ctx, Tool  # noqa: E402

A, B, C = "groq:schnell", "gemini:auch-schnell", "nvidia:langsam"


@pytest.fixture
def netz(monkeypatch):
    """`tut[modell]`: Liste von Antworten, Fehlern oder Funktionen. `warten`: wie lange geschlafen wurde (ohne wirklich zu warten)."""
    class Netz:
        tut, gefragt, warten = {}, [], []
    n = Netz()
    n.tut, n.gefragt, n.warten = {}, [], []
    for d in (providers.PAUSEN, providers.STAND, modelle.NO_NATIVE_TOOLS):
        d.clear()
    monkeypatch.setattr(providers, "_stand_da", True)

    async def chat(ref, messages, tools=None, temperature=None, max_tokens=None, **kw):
        n.gefragt.append((ref, list(messages), [t["name"] for t in tools or []], kw))
        liste = n.tut.get(ref) or ["ok von " + ref]
        a = liste.pop(0) if len(liste) > 1 else liste[0]
        a = a(messages, tools or []) if callable(a) else a
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, Reply) else Reply(text=a, model=ref)

    async def sleep(s, *a):
        n.warten.append(round(s, 1))
        for r in [r for r, p in providers.PAUSEN.items() if p.until <= time.time() + s]:
            providers.PAUSEN.pop(r)
    monkeypatch.setattr(providers, "chat", chat)
    monkeypatch.setattr(modelle.asyncio, "sleep", sleep)
    return n


def pausiert(ref, sekunden, genau=True, kind="limit"):
    providers.PAUSEN[ref] = Pause(time.time() + sekunden, kind, genau, 1, "Limit erreicht")


def fragen(models, **kw):
    evs = []

    async def los():
        async def emit(ev):
            evs.append(ev)
        return await modelle.llm(models, [{"role": "system", "content": "s"}, {"role": "user", "content": "Hallo"}], kw.pop("tools", None), emit, "test", **kw)
    try:
        return asyncio.run(los()), evs
    except ProviderError as e:
        return e, evs


# ------------------------------------------------------------------ Ausweichen
def test_bei_fehler_kommt_das_naechste_modell(netz):
    netz.tut[A] = [ProviderError("500 kaputt", kind="fehler")]
    rep, evs = fragen([A, B])
    assert rep.text == "ok von " + B and [e["type"] for e in evs] == ["model", "warn", "model"] and "schnell" in evs[1]["text"]


def test_wer_sicher_pausiert_wird_nicht_gefragt(netz):
    pausiert(A, 3000)
    rep, evs = fragen([A, B])
    assert rep.text == "ok von " + B and [r for r, *_ in netz.gefragt] == [B] and not [e for e in evs if e["type"] == "warn"]


def test_vermutete_pause_kommt_nur_zuletzt(netz):
    pausiert(A, 3000, genau=False)
    netz.tut[B] = [ProviderError("weg", kind="fehler")]
    rep, _ = fragen([A, B])
    assert rep.text == "ok von " + A and [r for r, *_ in netz.gefragt] == [B, A]


def test_kurz_warten_ist_besser_als_ein_langsames_modell(netz):
    pausiert(A, 5)
    rep, evs = fragen([A, C])
    assert rep.text == "ok von " + A and netz.warten and "ich warte kurz" in evs[0]["text"]
    pausiert(A, 40)
    assert fragen([A, C])[0].text == "ok von " + C  # so lange warten lohnt nicht


def test_beim_sprechen_wird_nie_gewartet(netz):
    pausiert(A, 5)

    async def los():
        FAST_FAIL.set(True)

        async def emit(ev):
            pass
        return await modelle.llm([A, C], [{"role": "user", "content": "x"}], None, emit)
    assert asyncio.run(los()).text == "ok von " + C and not netz.warten


def test_alle_am_limit_kurz_warten_dann_weiter(netz):
    pausiert(A, 20)
    pausiert(B, 30)
    rep, evs = fragen([A, B])
    assert rep.text == "ok von " + A and "in 21 Sekunden" in evs[0]["text"]


def test_alle_am_tageslimit_nennt_die_uhrzeit(netz):
    pausiert(A, 3600, kind="tag")
    e, _ = fragen([A])
    assert isinstance(e, ProviderError) and "am Limit" in str(e) and time.strftime("%H:%M", time.localtime(time.time() + 3630)) in str(e) and not netz.gefragt


@pytest.mark.parametrize("kind, satz", [("verbindung", "ist das Internet da"), ("key", "API-Key wird abgelehnt"), ("zu_gross", "zu lang")])
def test_klare_meldungen(netz, kind, satz):
    netz.tut[A] = netz.tut[B] = [ProviderError("roh", kind=kind)]
    e, _ = fragen([A, B])
    assert satz in str(e) and e.kind == kind


def test_kaputter_anbieter_wird_nur_einmal_gefragt(netz):
    netz.tut["groq:eins"] = [ProviderError("401", kind="key")]
    rep, _ = fragen(["groq:eins", "groq:zwei", B])
    assert rep.text == "ok von " + B and [r for r, *_ in netz.gefragt] == ["groq:eins", B]


def test_zu_lange_anfrage_wird_gekuerzt_und_nochmal_versucht(netz):
    def erst_zu_lang(messages, tools):
        if sum(len(m["content"]) for m in messages) > 9000:
            return ProviderError("413 zu lang", kind="zu_gross")
        return "passt"
    netz.tut[A] = [erst_zu_lang]
    msgs = [{"role": "system", "content": "s"}, *({"role": "user", "content": "alt " + "x" * 2000, "alt": True} for _ in range(8)), {"role": "user", "content": "Frage"}]

    async def los():
        async def emit(ev):
            pass
        return await modelle.llm([A], msgs, None, emit)
    assert asyncio.run(los()).text == "passt" and len(netz.gefragt) in (2, 3) and netz.gefragt[-1][1][-1]["content"] == "Frage"


def _tool(name="t", fn=None, **kw):
    async def nix(a, ctx):
        return "ok"
    return Tool(name, kw.pop("group", "x"), "Beschreibung", {"type": "object", "properties": {"x": {"type": "string"}}}, fn or nix, **kw)


def test_modell_ohne_werkzeuge_bekommt_sie_als_text(netz):
    def antwort(messages, tools):
        if tools:
            return ProviderError("tools werden nicht unterstützt", kind="fehler", tools_unsupported=True)
        assert '"tool"' in messages[0]["content"]
        return '```json\n{"tool": "t", "args": {"x": "1"}}\n```'
    netz.tut[A] = [antwort]
    rep, _ = fragen([A], tools=[_tool()])
    assert rep.tool_calls[0]["name"] == "t" and rep.tool_calls[0]["arguments"] == {"x": "1"}


def test_werkzeug_als_text_geschrieben_wird_erkannt(netz):
    netz.tut[A] = ['<function=t>{"x": "2"}</function>']
    assert fragen([A], tools=[_tool()])[0].tool_calls[0]["arguments"] == {"x": "2"}
    netz.tut[A] = ['<function=t><parameter=x>drei</parameter></function>']
    assert fragen([A], tools=[_tool()])[0].tool_calls[0]["arguments"] == {"x": "drei"}


# ------------------------------------------------------------------ Schleife
def laufen(netz, antworten, tools, runden=8, rest=None, stats=None, **kw):
    evs = []
    netz.tut[A] = antworten

    async def los():
        async def emit(ev):
            evs.append(ev)

        async def ja(*a, **k):
            return True
        ctx = Ctx(emit=emit, approve=ja)
        ctx.stats.update(stats or {})
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "Tu etwas"}]
        return (*await tool_loop([A], msgs, tools, ctx, runden, rest=rest, **kw), ctx)
    ans, msgs, ctx = asyncio.run(los())
    return ans, msgs, evs, ctx


def ruf(*namen, **args):
    return Reply(tool_calls=[{"id": f"c{i}", "name": n, "arguments": dict(args)} for i, n in enumerate(namen)])


@pytest.fixture
def frei(monkeypatch):
    """Werkzeuge direkt ausführen, ohne Rechte-Prüfung (die hat eigene Tests)."""
    async def run_tool(name, args, ctx):
        ctx.stats["tool_calls"] += 1
        ctx.stats["tools"].append(name)
        try:
            return str(await FN[name](args, ctx)), False
        except Exception as e:
            ctx.stats["errors"] += 1
            return f"Fehler: {e}", True
    FN = {}
    monkeypatch.setattr(schleife, "run_tool", run_tool)
    return FN


def test_nachsehen_laeuft_gleichzeitig_aendern_der_reihe_nach(netz, frei, monkeypatch):
    gleichzeitig, hoechstens, folge = [0], [0], []

    async def arbeit(name):
        gleichzeitig[0] += 1
        hoechstens[0] = max(hoechstens[0], gleichzeitig[0])
        await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, time.sleep, .02), 1)
        gleichzeitig[0] -= 1
        folge.append(name)
        return "ok"
    for n in ("read_file", "list_dir", "write_file", "edit_file"):
        frei[n] = lambda a, c, n=n: arbeit(n)
    tools = [_tool(n) for n in frei]
    laufen(netz, [ruf("read_file", "list_dir"), "fertig"], tools)
    assert hoechstens[0] == 2
    hoechstens[0] = 0
    folge.clear()
    laufen(netz, [ruf("write_file", "edit_file"), "fertig"], tools)
    assert hoechstens[0] == 1 and folge == ["write_file", "edit_file"]


def test_im_kreis_wird_gebremst(netz, frei):
    async def nix(a, c):
        return "immer dasselbe"
    frei["read_file"] = nix
    ans, msgs, _, ctx = laufen(netz, [ruf("read_file", path="a")] * 5 + ["Dann eben so."], [_tool("read_file")])
    erg = [m["content"] for m in msgs if m["role"] == "tool"]
    assert ctx.stats["tool_calls"] == 2 and "zum 3. Mal" in erg[2] and ans == "Dann eben so."


def test_nach_einer_aenderung_darf_wieder_nachgesehen_werden(netz, frei):
    async def nix(a, c):
        return "ok"
    frei["read_file"] = frei["write_file"] = nix
    _, _, _, ctx = laufen(netz, [ruf("read_file"), ruf("read_file"), ruf("write_file"), ruf("read_file"), ruf("read_file"), "fertig"], [_tool("read_file"), _tool("write_file")])
    assert ctx.stats["tool_calls"] == 5


def test_abgeschnittener_aufruf_wird_nicht_ausgefuehrt(netz, frei):
    lief = []

    async def fn(a, c):
        lief.append(a)
        return "ok"
    frei["write_file"] = fn
    r = ruf("write_file", content="halb")
    r.stop = "length"
    _, msgs, _, _ = laufen(netz, [r, "fertig"], [_tool("write_file")])
    assert not lief and "NICHT ausgeführt" in [m for m in msgs if m["role"] == "tool"][0]["content"]


def test_runden_aufgebraucht_dann_ohne_werkzeuge_abschliessen(netz, frei):
    async def nix(a, c):
        return "Zwischenstand 42"
    frei["read_file"] = nix
    n = iter(range(99))
    ans, _, _, _ = laufen(netz, [lambda m, t: ruf("read_file", path=str(next(n))) if not netz.gefragt[-1][3].get("nur_text") else "Zusammenfassung."], [_tool("read_file")], runden=3)
    assert ans == "Zusammenfassung." and netz.gefragt[-1][2] == [] and len(netz.gefragt) == 4


def test_zeit_um(netz, frei):
    ans, _, evs, _ = laufen(netz, ["Bis hierher."], [_tool("read_file")], stats={"deadline": time.time() - 1})
    assert ans == "Bis hierher." and [e for e in evs if e["type"] == "warn"]


def test_leere_antwort_wird_ersetzt(netz, frei):
    ans, _, _, _ = laufen(netz, ['{"query": "x"}', "Richtiger Text."], [_tool("read_file")])
    assert ans == "Richtiger Text."


def test_werkzeug_bringt_die_antwort_mit(netz, frei):
    async def fn(a, ctx):
        ctx.stats["antwort"] = "Schon erledigt."
        return "x"
    ans, _, evs, _ = laufen(netz, [ruf("helfer"), "nie"], [_tool("helfer", fn, group=schleife.INTERN)])
    assert ans == "Schon erledigt." and len(netz.gefragt) == 1 and not [e for e in evs if e["type"] == "tool_call"]


# ------------------------------------------------------------------ Anzeige beim Schreiben
def test_anzeige_nimmt_nur_zurueck_was_nicht_sicher_ist():
    evs = []

    async def los():
        async def emit(ev):
            evs.append(ev)
        a = Anzeige(emit)
        a.TAKT = 0
        await a("Teil eins. ")
        a.behalten()
        await a("Unsinn")
        await a(None)
        await a("Teil zwei.")
        return a.text
    assert asyncio.run(los()) == "Teil eins. Teil zwei."
    gezeigt = ""
    for e in evs:
        gezeigt = e["text"] if e.get("reset") else gezeigt + e["text"]
    assert gezeigt == "Teil eins. Teil zwei."


def test_anzeige_schickt_nicht_zu_oft():
    evs = []

    async def los():
        async def emit(ev):
            evs.append(ev)
        a = Anzeige(emit)
        for _ in range(500):
            await a("x")
        return a.text
    assert asyncio.run(los()) == "x" * 500 and len(evs) < 10


# ------------------------------------------------------------------ kurze Befehle
@pytest.mark.parametrize("text, ja", [("Mach lauter", True), ("Kannst du bitte mal die Lautstärke auf 50 stellen", True), ("Öffne Firefox", True), ("Hey Flexano, mach den Bildschirm heller", True),
                                      ("Mach lauter und öffne Firefox", False), ("Wie laut ist es gerade?", False), ("Mach lauter, dann sag mir die Uhrzeit", False), ("Erklär mir die Lautstärke", False)])
def test_ein_befehl(text, ja):
    assert ein_befehl(text) is ja


def test_kurz_gesagt():
    def sag(name, res, **args):
        return kurz_gesagt({"name": name, "arguments": args}, res)
    assert sag("pc", "Lautstärke jetzt: 40 %", action="volume") == "Die Lautstärke ist jetzt bei 40 %."
    assert sag("pc", "Lautstärke jetzt: 0 % (stumm)", action="volume") == "Der Ton ist jetzt stumm."
    assert sag("open_with", "Geöffnet mit Firefox", action="start") == "Firefox ist offen."
    assert sag("pc", "Etwas Unerwartetes", action="volume") is None and sag("shell", "x") is None  # dann schreibt das Modell die Antwort
