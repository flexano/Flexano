"""Modelle auf dem eigenen PC: Gespräche mit Ollama (eigene Schnittstelle), Herunterladen, Eintragen, Löschen."""
import asyncio
import json

import httpx
import pytest

from flexano import local, modelle, ollama, providers
from flexano.config import settings
from flexano.fehler import Eingabefehler

WERKZEUG = {"name": "wetter", "description": "Wetter an einem Ort", "parameters": {"type": "object", "properties": {"ort": {"type": "string"}}}}


def zeilen(*teile):
    return httpx.Response(200, headers={"content-type": "application/x-ndjson"}, content="".join(json.dumps(t) + "\n" for t in teile).encode())


@pytest.fixture
def server(monkeypatch):
    """Ein nachgebautes Ollama: `antworten` je Adresse, `anfragen` = was wirklich ankam."""
    class S:
        anfragen, antworten = [], {}
        show = {"capabilities": ["completion", "tools", "thinking"], "model_info": {"qwen35.context_length": 262144}, "thinking": {"values": [True, False], "default": True}}

        def an(self, pfad):
            return [b for p, b in self.anfragen if p == pfad]
    s = S()
    s.anfragen, s.antworten = [], {"/api/chat": [zeilen({"message": {"role": "assistant", "content": "Hallo"}, "done": False}, {"message": {"content": " du"}, "done": False},
                                                         {"done": True, "done_reason": "stop", "prompt_eval_count": 30, "eval_count": 2})]}

    def handler(req):
        s.anfragen.append((req.url.path, json.loads(req.content or b"{}")))
        if req.url.path == "/api/show" and "/api/show" not in s.antworten:
            return httpx.Response(200, json=s.show)
        liste = s.antworten.get(req.url.path) or [httpx.Response(404, json={"error": "not found"})]
        a = liste.pop(0) if len(liste) > 1 else liste[0]
        return a(req) if callable(a) else a
    monkeypatch.setattr(providers, "http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(ollama, "KENNT", {})
    monkeypatch.setattr(ollama, "_vorgabe", lambda: 8192)
    monkeypatch.setattr(local, "PULLS", {})
    for k in ("free_main", "free_fast", "free_checker", "vision", "local"):
        monkeypatch.setitem(settings.data["models"], k, [])
    monkeypatch.setitem(settings.data["models"], "local_ctx", 0)
    monkeypatch.setitem(settings.data["models"], "local_only", False)
    return s


def frage(text="Hallo", ref="ollama:qwen3.5:4b", **kw):
    return asyncio.run(providers.chat(ref, [{"role": "user", "content": text}], **kw))


# ------------------------------------------------------------------ Gespräch
def test_ollama_bekommt_gesagt_wie_viel_hineinpasst(server):
    stuecke = []

    async def zeige(t):
        stuecke.append(t)
    rep = frage(on_text=zeige, temperature=.3)
    assert rep.text == "Hallo du" and "".join(stuecke) == "Hallo du" and rep.usage["in"] == 30 and not rep.cut
    b, = server.an("/api/chat")
    assert b["options"]["num_ctx"] == 8192 and b["options"]["temperature"] == .3 and b["options"]["num_predict"] <= 8192 - 60
    assert providers.grenze("ollama:qwen3.5:4b") == 8192 and providers.fenster("ollama:qwen3.5:4b")


def test_das_fenster_des_modells_und_die_eigene_einstellung_zaehlen(server, monkeypatch):
    server.show = {"capabilities": ["completion"], "model_info": {"gemma2.context_length": 2048}}
    frage(ref="ollama:klein:1b")
    assert server.an("/api/chat")[0]["options"]["num_ctx"] == 2048
    monkeypatch.setitem(settings.data["models"], "local_ctx", 16000)
    assert ollama.weite("anderes:1b") == 16000 and ollama.weite("klein:1b") == 2048


def test_werkzeuge_bilder_und_ergebnisse_in_der_form_von_ollama(server):
    server.antworten["/api/chat"] = [zeilen({"message": {"content": "", "thinking": "Hm.", "tool_calls": [{"function": {"name": "wetter", "arguments": {"ort": "Köln"}}}]}, "done": False},
                                            {"done": True, "done_reason": "stop"})]
    rep = frage(tools=[WERKZEUG])
    assert rep.tool_calls[0]["name"] == "wetter" and rep.tool_calls[0]["arguments"] == {"ort": "Köln"} and rep.tool_calls[0]["id"] and rep.thinking == "Hm."
    verlauf = [{"role": "user", "content": "Und jetzt?", "images": [{"mime": "image/png", "data": "QUJD"}]},
               {"role": "assistant", "content": "", "tool_calls": rep.tool_calls},
               {"role": "tool", "tool_call_id": rep.tool_calls[0]["id"], "name": "wetter", "content": "18 Grad"}]
    asyncio.run(providers.chat("ollama:qwen3.5:4b", verlauf, [WERKZEUG]))
    nutzer, ki, ergebnis = server.an("/api/chat")[-1]["messages"]
    assert nutzer["images"] == ["QUJD"] and nutzer["content"] == "Und jetzt?"
    assert ki["tool_calls"][0]["function"] == {"index": 0, "name": "wetter", "arguments": {"ort": "Köln"}}
    assert ergebnis == {"role": "tool", "content": "18 Grad", "tool_name": "wetter"}


def test_kann_das_modell_keine_werkzeuge_wird_es_gar_nicht_erst_gefragt(server):
    server.show = {"capabilities": ["completion", "vision"]}
    with pytest.raises(providers.ProviderError) as e:
        frage(tools=[WERKZEUG])
    assert e.value.tools_unsupported and e.value.for_good and not server.an("/api/chat")


@pytest.mark.parametrize("stufe,stufen,soll", [("low", [True, False], False), ("low", ["low", "medium", "high"], "low"), ("max", ["low", "medium", "high"], "high"), ("high", [True, False], True),
                                               ("medium", [True, False], None), ("low", [False], None), ("high", [False], None)])
def test_wie_gruendlich_nachgedacht_wird(server, stufe, stufen, soll):
    server.show = {"capabilities": ["completion"], "thinking": {"values": stufen}}
    tok = providers.EFFORT.set(stufe)
    try:
        frage()
    finally:
        providers.EFFORT.reset(tok)
    assert server.an("/api/chat")[0].get("think") is soll or server.an("/api/chat")[0].get("think") == soll


def test_unbekannte_denkstufe_wird_weggelassen(server):
    gut = server.antworten["/api/chat"][0]
    server.antworten["/api/chat"] = [httpx.Response(400, json={"error": '"qwen3.5:4b" does not support thinking'}), gut]
    tok = providers.EFFORT.set("low")
    try:
        assert frage().text == "Hallo du" and "think" not in server.an("/api/chat")[1]
        frage()
        assert len(server.an("/api/chat")) == 3  # beim nächsten Mal gleich richtig
    finally:
        providers.EFFORT.reset(tok)


@pytest.mark.parametrize("antwort,art,text", [
    (httpx.Response(500, json={"error": "model requires more system memory (8.0 GiB) than is available (3.1 GiB)"}), "stoerung", "Arbeitsspeicher"),
    (zeilen({"message": {"content": "Hal"}, "done": False}, {"error": "an error was encountered while running the model"}), "stoerung", "encountered"),
    (zeilen({"message": {"content": "Hal"}, "done": False}), "verbindung", "brach ab")])
def test_fehler_sind_verstaendlich_und_keine_halben_antworten(server, antwort, art, text):
    server.antworten["/api/chat"] = [antwort]
    with pytest.raises(providers.ProviderError, match=text) as e:
        frage()
    assert e.value.kind == art


def test_ollama_laeuft_nicht(server):
    def weg(req):
        raise httpx.ConnectError("refused")
    server.antworten["/api/chat"] = [weg]
    with pytest.raises(providers.ProviderError, match="Ollama ist nicht erreichbar") as e:
        frage()
    assert e.value.kind == "verbindung"


def test_modelle_in_der_wolke_sind_nicht_lokal(server):
    assert providers.is_local("ollama:qwen3.5:4b") and not providers.is_local("ollama:gpt-oss:120b-cloud") and not providers.is_local("ollama:kimi:cloud")
    frage(ref="ollama:gpt-oss:120b-cloud")
    assert "num_ctx" not in server.an("/api/chat")[0]["options"] and providers.grenze("ollama:gpt-oss:120b-cloud") == 0


def test_ist_sonst_nichts_eingerichtet_arbeitet_das_lokale_modell(server, monkeypatch):
    monkeypatch.setattr(modelle, "auto_fallbacks", lambda *a: [])
    monkeypatch.setitem(settings.data["models"], "local", ["ollama:qwen3.5:4b"])
    R = modelle.roles(0)
    assert R["worker"] == R["fast"] == R["checker"] == ["ollama:qwen3.5:4b"]


def test_lm_studio_sagt_mit_wie_viel_platz_es_geladen_ist(server, monkeypatch):
    monkeypatch.setattr(providers, "STAND", {})
    monkeypatch.setattr(providers, "_LMSTUDIO", {})
    server.antworten["/api/v1/models"] = [httpx.Response(200, json={"models": [{"type": "llm", "key": "gemma-3-4b", "size_bytes": 3.4e9, "max_context_length": 131072, "capabilities": {"vision": True},
                                                                               "loaded_instances": [{"id": "gemma-3-4b", "config": {"context_length": 6000}}]}]})]
    asyncio.run(providers.vorbereiten("lmstudio:gemma-3-4b"))
    assert providers.grenze("lmstudio:gemma-3-4b") == 6000 and providers.fenster("lmstudio:gemma-3-4b")


# ------------------------------------------------------------------ Seite „Lokale KI“
def test_uebersicht_fragt_alle_auf_einmal(server):
    server.antworten["/api/tags"] = [httpx.Response(200, json={"models": [{"name": "qwen3.5:4b", "size": 3.4e9}, {"name": "gpt-oss:120b-cloud", "size": 300}]})]
    st = asyncio.run(local.status())
    a, b = st["engines"]["ollama"]["models"]
    assert a == {"name": "qwen3.5:4b", "size_gb": 3.4, "cloud": False, "kann": ["completion", "thinking", "tools"], "ctx": 8192} and b["cloud"]
    assert not st["engines"]["jan"]["running"] and st["recommend"]["models"]


def test_empfehlungen_werden_mit_dem_speicher_groesser():
    groessen = [max(gb for _n, gb, _w in local.recommend(ram)["models"]) for ram in (2, 8, 15, 32)]
    assert groessen == sorted(groessen) and all(gb < ram for gb, ram in zip(groessen, (2, 8, 15, 32)))


def laden(name="qwen3.5:4b"):
    meldungen = []

    async def sag(ev):
        meldungen.append(ev)
    asyncio.run(local.pull(name, sag))
    return meldungen


def test_herunterladen_zeigt_den_fortschritt_und_traegt_ein(server):
    server.antworten["/api/pull"] = [zeilen({"status": "pulling manifest"}, {"status": "pulling a", "digest": "a", "total": 3_000_000_000, "completed": 1_500_000_000},
                                            {"status": "pulling a", "digest": "a", "total": 3_000_000_000, "completed": 3_000_000_000}, {"status": "success"})]
    m = laden()
    assert any(x["pct"] == 50 and "1,5 von 3,0 GB" in x["status"] for x in m) and m[-1]["fertig"] and m[-1]["pct"] == 100
    assert settings.get("models.local") == ["ollama:qwen3.5:4b"] and server.an("/api/pull")[0]["model"] == "qwen3.5:4b"


@pytest.mark.parametrize("antwort,text", [
    (zeilen({"status": "pulling manifest"}, {"error": "pull model manifest: file does not exist"}), "gibt es bei Ollama nicht"),
    (httpx.Response(500, json={"error": "kaputt"}), "kaputt"), (zeilen({"status": "pulling manifest"}), "brach ab"),
    (zeilen({"status": "pulling a", "digest": "a", "total": 9 * 10**15}), "zu wenig Platz")])
def test_ein_fehler_beim_laden_traegt_nichts_ein(server, antwort, text):
    server.antworten["/api/pull"] = [antwort]
    m = laden()
    assert m[-1]["fehler"] and text in m[-1]["status"] and not settings.get("models.local")


def test_anhalten(server):
    async def lauf():
        haelt = asyncio.Event()

        async def langsam():
            yield b'{"status":"pulling a","digest":"a","total":1000000000,"completed":100000000}\n'
            haelt.set()
            await asyncio.sleep(30)
        server.antworten["/api/pull"] = [httpx.Response(200, content=langsam())]
        t = asyncio.create_task(local.pull("qwen3.5:4b"))
        await asyncio.wait_for(haelt.wait(), 5)
        assert local.pull_stop("qwen3.5:4b") and not local.pull_stop("anderes:1b")
        await asyncio.wait_for(t, 5)
    asyncio.run(lauf())
    assert local.PULLS["qwen3.5:4b"]["fehler"] and "angehalten" in local.PULLS["qwen3.5:4b"]["status"] and not local._LADEN


def test_loeschen_traegt_nur_aus_wenn_es_geklappt_hat(server):
    for k in ("free_main", "local"):
        settings.data["models"][k] = ["ollama:qwen3.5:4b", "ollama:anderes:1b"]
    server.antworten["/api/delete"] = [httpx.Response(500, json={"error": "in use"})]
    with pytest.raises(Eingabefehler, match="in use"):
        asyncio.run(local.delete("qwen3.5:4b"))
    assert settings.get("models.free_main")[0] == "ollama:qwen3.5:4b"
    server.antworten["/api/delete"] = [httpx.Response(200)]
    assert asyncio.run(local.delete("qwen3.5:4b")) and settings.get("models.free_main") == settings.get("models.local") == ["ollama:anderes:1b"]


def test_falsche_namen(server):
    assert local.name_pruefen(" ollama run gemma3:4b ") == "gemma3:4b" and local.name_pruefen("hf.co/unsloth/Qwen3-4B-GGUF:Q4_K_M")
    for x in ("", "a b", "; rm -rf", "x:y:z"):
        with pytest.raises(Eingabefehler):
            local.name_pruefen(x)
    with pytest.raises(Eingabefehler):
        local.use("groq:llama", "main")
    assert local.use("ollama:gemma3:4b", "fallback") and settings.get("models.free_main") == ["ollama:gemma3:4b"]
