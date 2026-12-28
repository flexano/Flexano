"""Der Agent von der Nachricht bis zur Antwort – mit einem nachgebauten Modell, ohne Internet."""
import asyncio
import os
import tempfile
import time

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import agent, hintergrund, kontext, lernen, modelle, providers, schleife, store  # noqa: E402
from flexano.agent import Agent  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.providers import ProviderError, Reply  # noqa: E402
from flexano.tools import GESPRAECH_OK, TOOLS, Ctx, immer_schluessel  # noqa: E402

GROQ, ZWEI = "groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b"


class Modell:
    """Antwortet der Reihe nach mit dem, was in `antworten` steht: Text, ("werkzeug", {angaben}), eine Liste davon, ein Fehler oder eine Funktion(messages, tools)."""

    def __init__(self):
        self.antworten, self.anfragen, self.neben = [], [], []
        self.pruefer = {"ok": True}
        self.plan = {"steps": []}

    async def __call__(self, ref, messages, tools=None, temperature=None, max_tokens=None, *, on_text=None, patience=None, nur_text=False):
        kopf = str(messages[0].get("content"))
        if "Antworte NUR mit gültigem JSON" in kopf:  # Planen, Prüfen, Merken …
            self.neben.append(kopf)
            import json
            wert = self.plan if "Du planst Aufgaben" in kopf else self.pruefer if "Prüfer" in kopf or "Prüfe die Antwort" in kopf else {}
            if isinstance(wert, list):
                wert = wert.pop(0) if len(wert) > 1 else wert[0]
            return Reply(text=json.dumps(wert), model=ref)
        self.anfragen.append({"ref": ref, "messages": list(messages), "tools": tools or [], "nur_text": nur_text, "effort": providers.EFFORT.get(), "live": on_text is not None})
        a = self.antworten.pop(0) if self.antworten else "Fertig."
        if callable(a):
            a = a(messages, tools or [])
            if asyncio.iscoroutine(a):
                a = await a
        if isinstance(a, Exception):
            raise a
        if isinstance(a, Reply):
            a.model = ref
        elif isinstance(a, str):
            a = Reply(text=a, model=ref)
        else:
            a = Reply(tool_calls=[{"id": f"c{i}", "name": n, "arguments": x} for i, (n, x) in enumerate(a if isinstance(a, list) else [a])], model=ref)
        if on_text and a.text:
            for stueck in (a.text[:len(a.text) // 2], a.text[len(a.text) // 2:]):
                await on_text(stueck)
        return a


@pytest.fixture
def modell(monkeypatch):
    m = Modell()
    monkeypatch.setattr(providers, "chat", m)
    monkeypatch.setattr(agent, "roles", lambda lv, p=None: {"level": lv, "note": "", "worker": [GROQ, ZWEI], "planner": [GROQ], "checker": [ZWEI], "fast": [ZWEI], "escalate": []})
    monkeypatch.setattr(modelle, "roles", agent.roles)
    monkeypatch.setattr(agent, "_usable", lambda refs: list(refs or []))
    monkeypatch.setattr(schleife.Anzeige, "TAKT", 0)
    for d in (providers.PAUSEN, providers.STAND, modelle.NO_NATIVE_TOOLS):
        d.clear()
    monkeypatch.setattr(providers, "_stand_da", True)
    gelernt = []

    async def lernen_(*a, **k):
        gelernt.append(a)
    monkeypatch.setattr(agent, "lernen", lernen_)
    m.gelernt = gelernt
    alt = {k: settings.get(k) for k in ("regler.level", "boost.strength", "boost.checker", "boost.pick_tools", "tools.always_tools", "tools.auto_allow", "access.level", "general.reply_language")}
    settings.set("regler.level", 0)
    settings.set("boost.strength", "stark")
    settings.set("boost.checker", "normal")
    yield m
    for k, v in alt.items():
        settings.set(k, v)


def frag(text, sid=None, *, erlaubt=True, **kw):
    """Eine Nachricht schicken → (Antwort, Ereignisse, Gespräch)"""
    evs = []
    run_kw = {k: kw.pop(k) for k in ("images", "files") if k in kw}

    async def los():
        async def emit(ev):
            evs.append(ev)
            if ev["type"] == "approval":
                asyncio.get_running_loop().call_soon(agent.resolve_approval, ev["id"], erlaubt)
        s = sid or store.new_session()
        a = Agent(emit, **kw)
        ans = await a.run(text, s, **run_kw)
        await asyncio.sleep(0)
        return ans, evs, s
    return asyncio.run(los())


def gezeigt(evs):
    """Was am Ende auf dem Bildschirm steht, bevor die fertige Antwort kommt"""
    text = ""
    for e in evs:
        if e["type"] == "delta":
            text = e["text"] if e.get("reset") else text + e["text"]
    return text


def namen(anfrage):
    return [t["name"] for t in anfrage["tools"]]


# ------------------------------------------------------------------ eine Nachricht = möglichst eine Anfrage
def test_plaudern_ist_eine_kleine_anfrage(modell):
    modell.antworten = ["Hallo! Mir geht es gut."]
    ans, evs, sid = frag("Hallo, wie geht es dir?")
    assert ans == "Hallo! Mir geht es gut." and len(modell.anfragen) == 1 and not modell.neben
    a = modell.anfragen[0]
    assert a["tools"] == [] and a["effort"] == "low"
    assert sum(kontext.tokens(str(m["content"])) for m in a["messages"]) < 2500  # früher fast 10.000: Groq lehnte jede Frage ab
    assert [m["role"] for m in store.get_messages(sid)] == ["user", "assistant"]
    assert store.session_get(sid)["title"] == "Hallo, wie geht es dir?"


def test_normale_frage_passt_ins_gratis_limit(modell):
    modell.antworten = ["Kurt Gödel war Logiker."]
    frag("Wer war Kurt Gödel und was ist der Unvollständigkeitssatz?")
    a = modell.anfragen[0]
    assert len(modell.anfragen) == 1 and not modell.neben and a["effort"] == "medium"
    assert "web_search" in namen(a) and "wikipedia" in namen(a) and kontext.MEHR in namen(a) and "model3d_create" not in namen(a)
    import json
    assert kontext.tokens(json.dumps(a["tools"], ensure_ascii=False)) + sum(kontext.tokens(str(m["content"])) for m in a["messages"]) < 6500


def test_auswaehlen_laesst_sich_ausschalten(modell):
    settings.set("boost.pick_tools", False)
    frag("Hallo!")
    assert len(modell.anfragen[0]["tools"]) > 40 and kontext.MEHR not in namen(modell.anfragen[0])


def test_premium_bekommt_alle_werkzeuge(modell, monkeypatch):
    monkeypatch.setattr(agent, "roles", lambda lv, p=None: {"level": 3, "note": "", "worker": ["anthropic:x"], "planner": ["anthropic:x"], "checker": ["anthropic:x"], "fast": ["anthropic:x"], "escalate": []})
    frag("Hallo!")
    assert len(modell.anfragen[0]["tools"]) > 40


def test_rechnen_mit_werkzeug(modell):
    modell.antworten = [("calculator", {"expression": "17*23"}), "Das sind 391."]
    ans, evs, sid = frag("Was ist 17 mal 23?")
    assert ans == "Das sind 391." and len(modell.anfragen) == 2 and not modell.neben  # keine Prüfung, wenn nichts auffällt
    letzte = modell.anfragen[1]["messages"]
    assert letzte[-1]["role"] == "tool" and "391" in letzte[-1]["content"]
    assert store.get_messages(sid)[-1]["meta"]["tools"] == ["calculator"]


def test_kurzer_befehl_ohne_zweite_anfrage(modell, monkeypatch):
    async def lauter(args, ctx):
        return "Lautstärke jetzt: 60 %"
    monkeypatch.setattr(TOOLS["pc"], "fn", lauter)
    modell.antworten = [("pc", {"action": "volume", "value": "up"})]
    ans, evs, _ = frag("Mach lauter")
    assert ans == "Die Lautstärke ist jetzt bei 60 %." and len(modell.anfragen) == 1


# ------------------------------------------------------------------ Werkzeuge nachladen
def test_modell_holt_sich_ein_werkzeug_dazu(modell):
    modell.antworten = [(kontext.MEHR, {"names": ["model3d_list"]}), ("model3d_list", {}), "Du hast noch keine Modelle."]
    ans, evs, _ = frag("Wer war Kurt Gödel und was ist der Unvollständigkeitssatz?")
    assert ans == "Du hast noch keine Modelle."
    assert "model3d_list" not in namen(modell.anfragen[0]) and "model3d_list" in namen(modell.anfragen[1])


def test_nicht_beschriebenes_werkzeug_klappt_trotzdem(modell):
    modell.antworten = [("model3d_list", {}), "Fertig."]
    _, evs, _ = frag("Wer war Kurt Gödel und was ist der Unvollständigkeitssatz?")
    assert [e for e in evs if e["type"] == "tool_result" and not e["error"]] and "model3d_list" in namen(modell.anfragen[1])


def test_geht_nicht_gilt_erst_nach_dem_nachsehen(modell):
    modell.antworten = ["Das kann ich leider nicht.", (kontext.MEHR, {"names": ["now"]}), "Es ist zwölf Uhr."]
    ans, evs, _ = frag("Wer war Kurt Gödel und was ist der Unvollständigkeitssatz?")
    assert ans == "Es ist zwölf Uhr." and "mehr Werkzeuge" in modell.anfragen[1]["messages"][-1]["content"]


# ------------------------------------------------------------------ Antwort beim Schreiben zeigen
def test_antwort_erscheint_beim_schreiben(modell):
    modell.antworten = ["Erster Teil, zweiter Teil."]
    _, evs, _ = frag("Erzähl mir etwas über Vulkane auf Island")
    assert "".join(e["text"] for e in evs if e["type"] == "delta") == "Erster Teil, zweiter Teil."


def test_gezeigtes_wird_zurueckgenommen_wenn_ein_werkzeug_kommt(modell):
    modell.antworten = [Reply(text="Moment, ich rechne.", tool_calls=[{"id": "1", "name": "calculator", "arguments": {"expression": "2+3"}}]), "Fünf."]
    _, evs, _ = frag("Was ergibt zwei plus drei?")
    d = [e for e in evs if e["type"] == "delta"]
    zurueck = next(i for i, e in enumerate(d) if e.get("reset"))
    assert d[zurueck]["text"] == "" and "".join(e["text"] for e in d[zurueck + 1:]) == "Fünf."


def test_nur_das_dashboard_zeigt_beim_schreiben(modell):
    _, evs, _ = frag("Erzähl mir etwas über Vulkane auf Island", source="telegram")
    assert not [e for e in evs if e["type"] == "delta"] and not modell.anfragen[0]["live"]


def test_abgeschnittene_antwort_wird_fortgesetzt(modell):
    modell.antworten = [Reply(text="Teil eins ", stop="length"), "Teil zwei."]
    ans, evs, sid = frag("Erzähl mir etwas über Vulkane auf Island")
    assert ans == "Teil eins Teil zwei." and store.get_messages(sid)[-1]["content"] == ans
    assert "".join(e["text"] for e in evs if e["type"] == "delta" and not e.get("reset")) == ans


# ------------------------------------------------------------------ Verlauf
def test_verlauf_kommt_mit_stoerungen_nicht(modell):
    _, _, sid = frag("Wie heißt die Hauptstadt von Peru?")
    store.add_message(sid, {"role": "user", "content": "Und von Chile?"})
    store.add_message(sid, {"role": "assistant", "content": "⚠️ groq: 429 lange Fehlermeldung"})
    store.add_message(sid, {"role": "user", "content": "Lösch bitte alles"})
    store.add_message(sid, {"role": "assistant", "content": "⏹ Abgebrochen."})
    store.add_message(sid, {"role": "user", "content": "nie beantwortet"})
    frag("Und von Bolivien?", sid)
    alt = [m["content"] for m in modell.anfragen[-1]["messages"][1:]]
    assert alt == ["Wie heißt die Hauptstadt von Peru?", "Fertig.", "Und von Chile?", "(Diese Nachricht konnte ich wegen einer Störung nicht beantworten.)", "Und von Bolivien?"]


def test_zuletzt_benutzte_werkzeuge_bleiben_dabei(modell):
    modell.antworten = [("model3d_list", {}), "Keine da.", "Immer noch keine."]
    _, _, sid = frag("Welche 3D-Modelle habe ich?")
    frag("Schau bitte nochmal nach", sid)
    assert "model3d_list" in namen(modell.anfragen[-1])


def test_ohne_modell_steht_der_grund_im_gespraech(modell, monkeypatch):
    def keins(lv, p=None):
        raise ProviderError("Noch kein Modell eingerichtet.")
    monkeypatch.setattr(agent, "roles", keins)
    ans, evs, sid = frag("Hallo")
    assert ans == "⚠️ Noch kein Modell eingerichtet." and evs[-1]["type"] == "final"
    assert [m["content"] for m in store.get_messages(sid)] == ["Hallo", ans]


def test_ausfall_aller_modelle_wird_erklaert(modell):
    modell.antworten = [ProviderError("401 invalid key", kind="key"), ProviderError("401 invalid key", kind="key")]
    ans, _, _ = frag("Wer war Kurt Gödel?")
    assert ans.startswith("⚠️ Der API-Key wird abgelehnt") and not modell.gelernt


# ------------------------------------------------------------------ Erlaubnis, Rückfragen, Zeit
def test_nein_stoppt_was_danach_kommt(modell, monkeypatch):
    lief = []

    async def fn(args, ctx):
        lief.append(args["path"])
        return "ok"
    monkeypatch.setattr(TOOLS["write_file"], "fn", fn)
    monkeypatch.setattr(TOOLS["write_file"], "needs_approval", lambda a: "schreiben")
    modell.antworten = [[("write_file", {"path": "/tmp/a.txt", "content": "1"}), ("write_file", {"path": "/tmp/b.txt", "content": "2"})], "Okay, dann nicht."]
    ans, evs, _ = frag("Schreib zwei Dateien a.txt und b.txt", erlaubt=False)
    assert ans == "Okay, dann nicht." and not lief and len([e for e in evs if e["type"] == "approval"]) == 1


def test_wartezeit_zaehlt_nicht_auch_nicht_beim_auftraggeber():
    async def los():
        async def emit(ev):
            if ev["type"] == "approval":
                asyncio.get_running_loop().call_later(.15, agent.resolve_approval, ev["id"], True)
        chef = Agent(emit)
        kind = Agent(emit, eltern=chef, depth=1)
        for a in (chef, kind):
            a.ctx = Ctx(emit=emit, approve=None)
            a.ctx.stats.update(deadline=100.0, step_deadline=50.0)
        assert await kind.approve("shell", "ls", {"command": "ls"})
        return chef.ctx.stats, kind.ctx.stats
    chef, kind = asyncio.run(los())
    for st in (chef, kind):
        assert 100.1 < st["deadline"] < 101 and 50.1 < st["step_deadline"] < 51
    assert not agent.APPROVALS


def test_beantwortete_rueckfrage_verschwindet_ueberall(monkeypatch):
    raus = []

    async def rundruf(ev):
        raus.append((ev["type"], ev.get("id")))
    monkeypatch.setattr(agent, "_rundruf", rundruf)

    async def los():
        async def emit(ev):
            asyncio.get_running_loop().call_soon(agent.resolve_approval, ev["id"], True)
        await Agent(emit).approve("shell", "ls", {"command": "ls"})
        await asyncio.sleep(0.01)
    asyncio.run(los())
    assert raus and raus[-1][0] == "approval_done"


def test_immer_erlauben_nur_fuer_diese_aktion(modell):
    settings.set("tools.always_tools", [])
    agent.remember_allowed("pc", {"action": "wifi"})
    agent.remember_allowed("browser", {"action": "click"})
    agent.remember_allowed("http_request", {"url": "http://192.168.1.20/on", "method": "POST"})
    assert settings.get("tools.always_tools") == ["pc:wifi", "browser", "http_request:192.168.1.20"]
    assert immer_schluessel("write_file", {"path": "x"}) == "write_file"


def test_sehr_maechtiges_gilt_nur_im_gespraech(modell):
    settings.set("tools.always_tools", [])
    GESPRAECH_OK.clear()
    assert agent.merkbar("python", {"code": "1"}) == "gespraech" and agent.merkbar("pc", {"action": "admin"}) == "gespraech"
    assert agent.merkbar("shell", {"command": "sudo rm -rf /"}) == "" and agent.merkbar("shell", {"command": "ls"}) == "immer" and agent.merkbar("pc", {"action": "wifi"}) == "immer"
    agent.remember_allowed("python", {"code": "1"}, "g1")
    assert settings.get("tools.always_tools") == [] and ("g1", "python") in GESPRAECH_OK
    GESPRAECH_OK.clear()


# ------------------------------------------------------------------ Abbrechen
def _abbrechen(modell, text, bis, **kw):
    """Eine Aufgabe starten und abbrechen, sobald `bis(ereignis)` stimmt."""
    evs, erg = [], {}

    async def los():
        sid = store.new_session()

        async def emit(ev):
            evs.append(ev)
            if bis(ev):
                asyncio.get_running_loop().call_soon(lambda: agent.cancel(session_id=sid))
        a = Agent(emit, **kw)
        t = asyncio.create_task(a.run(text, sid))
        try:
            erg["antwort"] = await asyncio.wait_for(t, 5)
        except asyncio.CancelledError:
            erg["antwort"] = a.abbruch_text
        await asyncio.sleep(.01)
        return sid
    return asyncio.run(los()), erg["antwort"], evs


def test_abbruch_behaelt_was_schon_da_war(modell):
    lang = "Vulkane entstehen dort, wo Magma aus dem Erdinneren an die Oberfläche steigt. "

    async def ewig(messages, tools):
        await asyncio.sleep(10)
        return "nie"

    async def erst_schreiben(ref, messages, tools=None, *a, on_text=None, **k):
        await on_text(lang)
        await asyncio.sleep(10)
    import unittest.mock as um
    with um.patch.object(providers, "chat", erst_schreiben):
        sid, ans, evs = _abbrechen(modell, "Erzähl mir etwas über Vulkane", lambda e: e["type"] == "delta")
    assert ans == lang.strip() + "\n\n⏹ Abgebrochen."
    msgs = store.get_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[-1]["content"] == ans and msgs[-1]["meta"]["cancelled"]
    assert not agent.ACTIVE_RUNS


def test_abbruch_waehrend_einer_rueckfrage(modell):
    modell.antworten = [("shell", {"command": "touch neu.txt"})]
    sid, ans, _ = _abbrechen(modell, "Leg eine leere Datei an", lambda e: e["type"] == "approval", source="telegram")
    assert ans == "⏹ Abgebrochen." and not agent.APPROVALS and store.get_messages(sid)[-1]["content"] == ans


def test_abbruch_nimmt_sub_agenten_mit():
    async def los():
        async def emit(ev):
            pass
        ctxs = [Ctx(emit=emit, approve=None) for _ in range(3)]
        agent.ACTIVE_RUNS.update({"a": {"session": "s1", "ctx": ctxs[0], "eltern": ""}, "b": {"session": "s2", "ctx": ctxs[1], "eltern": "a"}, "c": {"session": "s3", "ctx": ctxs[2], "eltern": "b"}})
        try:
            agent.cancel(session_id="s1")
        finally:
            for k in "abc":
                agent.ACTIVE_RUNS.pop(k)
        return [bool(c.stats.get("cancel")) for c in ctxs]
    assert asyncio.run(los()) == [True, True, True]


def test_inkognito_hinterlaesst_nichts(modell):
    modell.antworten = [("delegate", {"task": "Finde etwas heraus"}), "Teilergebnis", "Fertig."]
    vorher = {s["id"] for s in store.list_sessions(500)}
    ans, evs, sid = frag("Lass einen Agenten etwas herausfinden", incognito=True)
    assert ans == "Fertig." and {s["id"] for s in store.list_sessions(500)} <= vorher and not store.get_messages(sid) and not modell.gelernt


# ------------------------------------------------------------------ große Aufgaben
GROSS = "Recherchiere gründlich drei Anbieter, vergleiche sie ausführlich und schreibe danach einen Bericht als Datei"


def test_plan_ohne_unnoetige_pruefungen(modell):
    assert modelle and agent.umfang(GROSS) == "gross"
    modell.plan = {"steps": [{"goal": "Suche Anbieter", "done_when": "Liste"}, {"goal": "Schreibe die Datei bericht.md"}]}
    modell.antworten = [("calculator", {"expression": "1+1"}), "Drei Anbieter: A, B, C.", ("calculator", {"expression": "2+2"}), "Datei geschrieben.", "Hier ist der Bericht."]
    ans, evs, sid = frag(GROSS)
    assert ans == "Hier ist der Bericht." and len(modell.neben) == 1  # nur der Plan, keine Prüfung
    assert [e["ok"] for e in evs if e["type"] == "step" and e["state"] == "done"] == [True, True]
    assert [s["ok"] for s in store.get_messages(sid)[-1]["meta"]["steps"]] == [True, True]
    assert "Drei Anbieter: A, B, C." in modell.anfragen[2]["messages"][1]["content"]  # der zweite Schritt kennt das Ergebnis des ersten
    assert not [a for a in modell.anfragen[:4] if a["live"]] and modell.anfragen[4]["live"]  # nur die Antwort selbst erscheint beim Schreiben


def test_verdaechtiger_schritt_wird_geprueft_und_wiederholt(modell):
    modell.plan = {"steps": [{"goal": "Öffne die Datei liste.txt"}, {"goal": "Schreibe die Datei bericht.md"}]}
    modell.pruefer = [{"ok": False, "problem": "Nichts getan", "hint": "Nimm read_file"}, {"ok": True}]
    modell.antworten = ["Das habe ich erledigt.", ("calculator", {"expression": "1+1"}), "Jetzt wirklich.", ("calculator", {"expression": "2+2"}), "Geschrieben.", "Fertig."]
    ans, evs, sid = frag(GROSS)
    assert ans == "Fertig." and [e["ok"] for e in evs if e["type"] == "check"] == [False]
    assert "Nimm read_file" in modell.anfragen[1]["messages"][-1]["content"]
    assert store.get_messages(sid)[-1]["meta"]["steps"][0]["tries"] == 2


def test_streng_prueft_immer(modell):
    settings.set("boost.checker", "streng")
    modell.antworten = [("calculator", {"expression": "17*23"}), "Das sind 391."]
    frag("Was ist 17 mal 23?")
    assert len(modell.neben) == 1 and "Prüfe die Antwort" in modell.neben[0]


def test_ein_schritt_plan_geht_direkt(modell):
    modell.plan = {"steps": [{"goal": "alles auf einmal"}]}
    modell.antworten = ["Erledigt, hier das Ergebnis."]
    ans, evs, _ = frag(GROSS)
    assert ans == "Erledigt, hier das Ergebnis." and not [e for e in evs if e["type"] == "step"]


def test_zeit_um_im_plan_wird_ehrlich_gesagt(modell):
    modell.plan = {"steps": [{"goal": "Erstens"}, {"goal": "Zweitens"}]}

    def erster(messages, tools):
        for r in agent.ACTIVE_RUNS.values():
            r["ctx"].stats["deadline"] = time.time() - 1
        return "Erster Teil fertig."
    modell.antworten = [erster, "Zusammenfassung."]
    frag(GROSS)
    assert "Nicht mehr geschafft (die Zeit war um): Zweitens" in modell.anfragen[-1]["messages"][-1]["content"]


# ------------------------------------------------------------------ dazwischenreden, Team, Sprechen
def test_nachricht_waehrend_der_arbeit(modell):
    def mitten_drin(messages, tools):
        next(iter(agent.ACTIVE_RUNS.values()))["ctx"].inbox.append("Bitte auf Englisch")
        return "Der Vulkan ist aktiv."
    modell.antworten = [mitten_drin, "The volcano is active."]
    ans, evs, _ = frag("Erzähl mir etwas über den Hekla")
    assert ans == "The volcano is active." and "Bitte auf Englisch" in modell.anfragen[1]["messages"][-1]["content"]
    assert [e for e in evs if e["type"] == "steer" and e["consumed"]]
    assert gezeigt(evs) == ans  # die erste Antwort bleibt nicht davor stehen


def test_nach_einem_einwand_steht_nur_die_neue_antwort_da(modell):
    settings.set("boost.checker", "streng")
    modell.pruefer = {"ok": False, "problem": "Falsche Zahl"}
    modell.antworten = [("calculator", {"expression": "1+1"}), "Das Ergebnis ist drei.", "Das Ergebnis ist zwei."]
    ans, evs, _ = frag("Rechne bitte eins plus eins aus und erkläre mir das Ergebnis ausführlich")
    assert ans == "Das Ergebnis ist zwei." and gezeigt(evs) == ans


def test_sub_agent_aendert_nichts_am_auftraggeber(modell):
    modell.antworten = [("delegate", {"task": "Hallo!"}), "Hallo zurück", "Alles erledigt."]
    ans, _, _ = frag("Lass einen Agenten warum erklären")  # „erklären“ → schwer → gründlich
    assert ans == "Alles erledigt."
    assert [a["effort"] for a in modell.anfragen] == ["high", "low", "high"]


def test_sprechen_schweres_laeuft_im_hintergrund(modell, monkeypatch):
    los = []

    async def bg(task, history, sid, *_):
        los.append(task)
    monkeypatch.setattr(agent, "background_task", bg)
    ans, _, _ = frag("Recherchiere mir bitte die besten Kopfhörer", voice=True)
    assert ans == hintergrund.zusage() and los == ["Recherchiere mir bitte die besten Kopfhörer"] and not modell.anfragen


def test_sprechen_modell_gibt_selbst_ab(modell, monkeypatch):
    los = []

    async def bg(task, history, sid, *_):
        los.append(task)
    monkeypatch.setattr(hintergrund, "background_task", bg)
    modell.antworten = [("im_hintergrund", {"task": "Steuererklärung vorbereiten"})]
    ans, evs, _ = frag("Kümmere dich mal um meine Steuer", voice=True)
    assert ans == hintergrund.zusage() and los == ["Steuererklärung vorbereiten"] and len(modell.anfragen) == 1
    assert "im_hintergrund" in namen(modell.anfragen[0]) and kontext.MEHR not in namen(modell.anfragen[0])
    assert not [e for e in evs if e["type"] == "tool_call"]


def test_sprechen_kleines_sofort(modell):
    modell.antworten = ["Klar, hier ist einer."]
    ans, _, _ = frag("Erzähl mir einen Witz", voice=True)
    assert ans == "Klar, hier ist einer." and len(modell.anfragen) == 1 and modell.anfragen[0]["effort"] == "low"
    assert "Sprechmodus" in modell.anfragen[0]["messages"][0]["content"]


def test_wenn_dann_merker_kommt_einmal_mit(modell, monkeypatch):
    from flexano import tools_extra
    weg = []
    monkeypatch.setattr(tools_extra, "intents_matching", lambda t: [{"id": "i1", "trigger": "Pizza", "action": "An die Diät erinnern"}] if "Pizza" in t else [])
    monkeypatch.setattr(tools_extra, "intents_fired", lambda ids: weg.extend(ids))
    frag("Ich bestelle heute Pizza")
    assert "An die Diät erinnern" in modell.anfragen[0]["messages"][0]["content"] and weg == ["i1"]


def test_danach_wird_gelernt(modell):
    frag("Mein Hund heißt Bello")
    assert len(modell.gelernt) == 1


# ------------------------------------------------------------------ Lernen: nur wenn es etwas zu lernen gibt
@pytest.mark.parametrize("satz", ["Mein Hund heißt Bello.", "Ich wohne in Ulm.", "Nenn mich bitte Fabi", "Ich mag keinen Kaffee, was kann ich stattdessen trinken?", "I live in Berlin.", "Ab jetzt bitte kürzer."])
def test_persoenliches_wird_erkannt(satz):
    assert lernen.persoenlich(satz)


@pytest.mark.parametrize("satz", ["Kannst du mir helfen?", "Wie kann ich ein PDF drucken?", "Wo finde ich die Einstellungen?", "Was kann ich heute kochen?", "Soll ich das nehmen?", "Wie wird das Wetter?", "Öffne Firefox", "Was ist 3 mal 4?"])
def test_fragen_sind_nicht_persoenlich(satz):
    assert not lernen.persoenlich(satz)
