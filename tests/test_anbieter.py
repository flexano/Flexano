"""Modell-Anbindung: Fehler verstehen, Limits merken, stückweise Antworten, Claude – alles mit nachgebauten Anbietern, ohne Internet."""
import asyncio
import json
import time

import httpx
import pytest

from flexano import modellwechsel as mw
from flexano import providers
from flexano.config import settings
from flexano.providers import Mitlesen, ProviderError, dauer, extract_json_objects, fehlerart, repair_json, wartezeit

REF = "groq:openai/gpt-oss-120b"
OK = {"choices": [{"message": {"content": "Hallo!"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}


@pytest.fixture(autouse=True)
def frisch(monkeypatch):
    """Jeder Test mit eigenen Keys und ohne Gemerktes; geschlafen wird nicht wirklich."""
    monkeypatch.setattr(settings, "api_keys", lambda p: {"groq": ["k1"], "openrouter": ["o1"], "anthropic": ["a1"]}.get(p, []))
    for d in (providers.PAUSEN, providers.STAND, providers.KEY_COOLDOWN, providers.KEY_ACTIVE, providers._EIGEN, providers._NO_STREAM, providers._KEYS,
              mw.SWITCHED, mw.DEAD, mw.FAILED):
        d.clear()
    monkeypatch.setattr(providers, "_stand_da", True)
    slept = []

    async def sleep(s, *a):
        slept.append(s)
    monkeypatch.setattr(providers.asyncio, "sleep", sleep)
    yield slept
    providers._http = None


@pytest.fixture
def netz(monkeypatch):
    """Nachgebauter Anbieter: antworten[...] nacheinander, anfragen[...] zum Nachsehen."""
    class Netz:
        antworten: list = []
        anfragen: list = []
    n = Netz()
    n.antworten, n.anfragen = [], []

    def handler(req):
        n.anfragen.append(json.loads(req.content) if req.content else {})
        n.anfragen[-1]["_key"] = req.headers.get("authorization", "")
        a = n.antworten.pop(0) if len(n.antworten) > 1 else n.antworten[0]
        if isinstance(a, Exception):
            raise a
        if callable(a):
            return a(req)
        return a if isinstance(a, httpx.Response) else httpx.Response(200, json=a)

    def http():
        if providers._http is None:
            providers._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return providers._http
    monkeypatch.setattr(providers, "http", http)
    return n


def frage(ref=REF, text="Hallo", **kw):
    return asyncio.run(providers.chat(ref, [{"role": "user", "content": text}], **kw))


def fehler(status, text, headers=None):
    return httpx.Response(status, json={"error": {"message": text}}, headers=headers or {})


# ------------------------------------------------------------------ Fehler verstehen
@pytest.mark.parametrize("text,art", [
    ("429: Rate limit reached for model on tokens per minute (TPM): Limit 8000, Used 7000. Please try again in 7.5s", "limit"),
    ("429: Rate limit reached on requests per day (RPD): Limit 100. Please try again in 14m24s", "tag"),
    ("429: Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day", "tag"),
    ("413: Request too large for model on tokens per minute (TPM): Limit 8000, Requested 9611", "zu_gross"),
    ("400: This model's maximum context length is 8192 tokens", "zu_gross"),
    ("402: Insufficient credits", "guthaben"),
    ("400: Your credit balance is too low to access the API", "guthaben"),
    ("404: The model `x` does not exist or you do not have access to it.", "weg"),
    ("404: {\"status\":404,\"title\":\"Not Found\"}", "weg"),
    ("401: Invalid API Key", "key"),
    ("403: Forbidden", "key"),
    ("400: API key not valid. Please pass a valid API key.", "key"),
    ("400: API key expired. Please renew the API key.", "key"),
    ("503: overloaded", "stoerung"),
    ("529: Overloaded", "stoerung"),
    ("504: upstream request timeout", "zeit"),
    ("Zeitüberschreitung nach 90 s (Modell überlastet)", "zeit"),
    ("Verbindung fehlgeschlagen: All connection attempts failed", "verbindung"),
    ("400: messages.1: invalid role", "fehler"),
    ("400: {\"error\":{\"type\":\"invalid_request_error\",\"message\":\"unknown field foo\"}}", "fehler"),
])
def test_fehlerart(text, art):
    assert fehlerart(text) == art


@pytest.mark.parametrize("text,sek", [
    ("Please try again in 14m24.5s.", 864.5), ("try again in 450ms", .45), ("Please retry in 36.5s.", 36.5), ('"retryDelay": "36s"', 36),
    ("try again in 1h2m3s", 3723), ("Try again in 5 minutes.", 300), ("retry after 30 seconds", 30), ("try again in 5 more tries", None),
    ("try again later", None), ("", None),
])
def test_wartezeit(text, sek):
    got = wartezeit(text)
    assert got == (pytest.approx(sek) if sek is not None else None)


def test_dauer():
    assert dauer("16h4m48s") == 16 * 3600 + 4 * 60 + 48
    assert dauer("7.95s") == pytest.approx(7.95) and dauer("quatsch") is None


# ------------------------------------------------------------------ Pausen und Limits
def test_tageslimit_sperrt_genau_so_lange_wie_der_anbieter_sagt(netz):
    netz.antworten = [fehler(429, "Rate limit reached on requests per day (RPD): Limit 100. Please try again in 14m24s")]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.kind == "tag" and e.value.retry_in == pytest.approx(864)
    p = providers.pause(REF)
    assert p.exact and 860 < p.until - time.time() < 868


def test_wartezeit_aus_den_kopfzeilen(netz):
    netz.antworten = [fehler(429, "Too many requests", {"retry-after": "41"})]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.retry_in == 41 and providers.pause(REF).exact


def test_zu_grosse_anfrage_sperrt_das_modell_nicht_und_lehrt_die_grenze(netz):
    netz.antworten = [fehler(413, "Request too large for model `x` on tokens per minute (TPM): Limit 6000, Requested 9611, please reduce"), OK]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.kind == "zu_gross" and providers.pause(REF) is None and providers.grenze(REF) == 6000
    assert frage().text == "Hallo!"  # eine kleinere geht gleich danach


def test_grenzen_aus_kopfzeilen_und_wieder_da_nach_neustart(netz, monkeypatch):
    netz.antworten = [httpx.Response(200, json=OK, headers={"x-ratelimit-limit-tokens": "12000", "x-ratelimit-remaining-tokens": "9000", "x-ratelimit-reset-tokens": "7.9s",
                                                            "x-ratelimit-limit-requests": "100", "x-ratelimit-remaining-requests": "12", "x-ratelimit-reset-requests": "16h4m48s"})]
    frage()
    assert providers.grenze(REF) == 12000 and providers.knapp(REF)
    t = providers.tagesstand(REF)
    assert t["left"] == 12 and t["limit"] == 100 and t["reset"] - time.time() > 57000
    providers.STAND.clear()
    monkeypatch.setattr(providers, "_stand_da", False)
    assert providers.grenze(REF) == 12000  # aus der Datei
    assert providers.grenze("nvidia:irgendwas") == 0 and providers.grenze("groq:neu") == 8000


def test_anfragen_fuellen_sich_nach_und_bleiben_nach_neustart(netz, monkeypatch):
    kopf = {"x-ratelimit-limit-requests": "100", "x-ratelimit-remaining-requests": "33", "x-ratelimit-reset-requests": "16h4m48s"}  # 67 fehlen, jede braucht 864 s
    netz.antworten = [httpx.Response(200, json=OK, headers=kopf)]
    monkeypatch.setattr(providers, "_gesichert", 0.0)
    frage()
    t = providers.tagesstand(REF)
    assert t["left"] == 33 and t["takt"] == 864
    jetzt = time.time()
    monkeypatch.setattr(providers.time, "time", lambda: jetzt + 3 * 864 + 5)
    assert providers.tagesstand(REF)["left"] == 36  # drei sind inzwischen dazugekommen
    providers.STAND.clear()
    monkeypatch.setattr(providers, "_stand_da", False)
    assert providers.tagesstand(REF)["left"] == 36  # aus der Datei
    monkeypatch.setattr(providers.time, "time", lambda: jetzt + 86400)
    assert providers.tagesstand(REF) is None


def test_limit_auf_einen_schlag_zaehlt_nicht_hoch(netz, monkeypatch):
    netz.antworten = [httpx.Response(200, json=OK, headers={"x-ratelimit-limit-requests-day": "1000", "x-ratelimit-remaining-requests-day": "100", "x-ratelimit-reset-requests": "3h"})]
    frage()
    jetzt = time.time()
    monkeypatch.setattr(providers.time, "time", lambda: jetzt + 7200)
    t = providers.tagesstand(REF)
    assert t["left"] == 100 and not t["takt"]


def test_uebersicht_fuer_die_anzeige(netz, monkeypatch):
    netz.antworten = [httpx.Response(200, json=OK, headers={"x-ratelimit-limit-requests": "100", "x-ratelimit-remaining-requests": "12", "x-ratelimit-reset-requests": "21h7m12s"}), fehler(429, "Rate limit reached for requests per day (RPD): Limit 100, Used 100. Please try again in 14m24s")]
    echt = settings.providers
    monkeypatch.setattr(settings, "providers", lambda: {k: {**v, "has_key": v["has_key"] or k == "groq"} for k, v in echt().items()})
    frage()
    assert [(x["day"]["left"], x["pause"]) for x in providers.uebersicht() if x["ref"] == REF] == [(12, None)]
    with pytest.raises(ProviderError):
        frage()
    p = next(x for x in providers.uebersicht() if x["ref"] == REF)["pause"]
    assert p["kind"] == "tag" and 800 < p["until"] - time.time() < 900
    providers.key_changed(REF.split(":")[0])
    assert not [x for x in providers.uebersicht() if x["ref"] == REF]


def test_stoerung_einmal_nochmal_dann_laenger_werdende_pausen(netz, frisch):
    netz.antworten = [fehler(503, "overloaded"), OK]
    assert frage().text == "Hallo!" and frisch == [1.5]
    netz.antworten = [fehler(503, "overloaded")]
    laenge = []
    for _ in range(3):
        with pytest.raises(ProviderError):
            frage()
        laenge.append(round(providers.pause(REF).until - time.time()))
    assert laenge == [60, 120, 240]
    netz.antworten = [OK]
    frage()
    assert providers.pause(REF) is None  # klappt wieder → vergessen


def test_im_gespraech_wird_nie_gewartet(netz, frisch):
    tok = providers.FAST_FAIL.set(True)
    try:
        netz.antworten = [fehler(429, "rate limit, try again in 1s"), OK]
        with pytest.raises(ProviderError):
            frage()
    finally:
        providers.FAST_FAIL.reset(tok)
    assert frisch == []


def test_abgerissene_verbindung_und_kein_netz(netz):
    netz.antworten = [httpx.RemoteProtocolError("Server disconnected"), OK]
    assert frage().text == "Hallo!"
    netz.antworten = [httpx.ConnectError("Name or service not known")]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.kind == "verbindung"
    netz.antworten = [httpx.ReadTimeout("x")]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.kind == "zeit"


def test_antwort_ist_kein_json(netz):
    netz.antworten = [httpx.Response(200, text="<html>Wartung</html>")]
    with pytest.raises(ProviderError) as e:
        frage()
    assert e.value.kind == "stoerung" and "Wartung" in str(e.value)


def test_zweiter_key_springt_ein(netz, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", lambda p: ["k1", "k2"])
    netz.antworten = [lambda r: fehler(429, "requests per day, try again in 10m") if r.headers["authorization"].endswith("k1") else httpx.Response(200, json=OK)]
    assert frage().text == "Hallo!" and [a["_key"][-2:] for a in netz.anfragen] == ["k1", "k2"]
    frage()
    assert netz.anfragen[-1]["_key"].endswith("k2") and 590 < providers.KEY_COOLDOWN[("groq", 0)] - time.time() < 601
    # Einen bestimmten Key prüfen heißt: nur diesen
    tok = providers.KEY_ONLY.set(0)
    try:
        with pytest.raises(ProviderError):
            frage()
    finally:
        providers.KEY_ONLY.reset(tok)
    # neuer Key → alte Sperren sind hinfällig
    monkeypatch.setattr(settings, "api_keys", lambda p: ["k3"])
    netz.antworten = [OK]
    frage()
    assert not providers.KEY_COOLDOWN and netz.anfragen[-1]["_key"].endswith("k3")


# ------------------------------------------------------------------ Eigenheiten der Anbieter
def test_unbekannte_angaben_weglassen_und_merken(netz):
    def streng(req):
        b = json.loads(req.content)
        if "temperature" in b:
            return fehler(400, "Unsupported parameter: temperature")
        if "max_tokens" in b:
            return fehler(400, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.")
        return httpx.Response(200, json=OK)
    netz.antworten = [streng]
    assert frage(temperature=0.3, max_tokens=500).text == "Hallo!" and len(netz.anfragen) == 3
    frage(temperature=0.3, max_tokens=500)
    assert len(netz.anfragen) == 4 and netz.anfragen[-1]["max_completion_tokens"] == 500  # beim zweiten Mal gleich richtig


def test_antwortlaenge_auf_das_erlaubte_kuerzen(netz):
    netz.antworten = [fehler(400, "`max_tokens` must be less than or equal to `4096`, the maximum value for `max_tokens`"), OK]
    frage(max_tokens=8192)
    assert netz.anfragen[-1]["max_tokens"] == 4096


def test_denktiefe_nur_bekannte_werte(netz):
    netz.antworten = [OK]
    tok = providers.EFFORT.set("max")
    try:
        frage()
    finally:
        providers.EFFORT.reset(tok)
    assert netz.anfragen[-1]["reasoning_effort"] == "high"


TOOLS = [{"name": "now", "description": "Zeit", "parameters": {"type": "object", "properties": {}}}]


@pytest.mark.parametrize("text,immer", [
    ("`tools` is not supported with this model", True), ("registry.ollama.ai/library/gemma:2b does not support tools", True),
    ("No endpoints found that support tool use.", True), ("Function calling is not enabled for models/gemma-3", True),
    ('"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set', True),
    ("messages with role 'tool' must be a response to a preceding message with 'tool_calls'", False),
    ("Invalid schema for function 'browser': {} is not of type 'object'", False),
])
def test_modell_ohne_werkzeuge(netz, text, immer):
    netz.antworten = [fehler(400, text)]
    with pytest.raises(ProviderError) as e:
        frage(tools=TOOLS)
    assert e.value.tools_unsupported and e.value.for_good is immer


def test_misslungener_werkzeug_aufruf_geht_nicht_verloren(netz):
    netz.antworten = [httpx.Response(400, json={"error": {"message": "Failed to call a function.", "code": "tool_use_failed",
                                                          "failed_generation": '{"name": "now", "arguments": {}}'}})]
    rep = frage(tools=TOOLS)
    assert rep.stop == "tool_use_failed" and extract_json_objects(rep.text) == [{"name": "now", "arguments": {}}]


# ------------------------------------------------------------------ stückweise
def sse(*parts):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(f"data: {json.dumps(p) if p != '[DONE]' else p}\n\n" for p in parts).encode())


def mitlesen(netz, **kw):
    seen = []

    async def on_text(t):
        seen.append(t)
    return frage(on_text=on_text, **kw), seen


def d(**delta):
    return {"choices": [{"index": 0, "delta": delta}]}


def test_antwort_kommt_stueckweise(netz):
    netz.antworten = [sse(d(role="assistant", content=""), d(reasoning="Hm"), d(content="Hal"), d(content="lo!"), {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                          {"choices": [], "usage": {"prompt_tokens": 75, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 50}}}, "[DONE]")]
    rep, seen = mitlesen(netz)
    assert rep.text == "Hallo!" and "".join(seen) == "Hallo!" and rep.thinking == "Hm" and rep.usage == {"in": 75, "out": 20, "cached": 50} and rep.stop == "stop"
    assert netz.anfragen[0]["stream"] and netz.anfragen[0]["stream_options"] == {"include_usage": True}


def test_werkzeuge_stueckweise(netz):
    netz.antworten = [sse(d(tool_calls=[{"index": 0, "id": "a", "function": {"name": "now", "arguments": ""}}]), d(tool_calls=[{"index": 0, "function": {"arguments": '{"da'}}]),
                          d(tool_calls=[{"index": 0, "function": {"arguments": 'te": "heute"}'}}]), d(tool_calls=[{"index": 1, "id": "b", "function": {"name": "todo", "arguments": '{"action":"list"}'}}]), "[DONE]")]
    rep, seen = mitlesen(netz, tools=TOOLS)
    assert [(c["name"], c["arguments"]) for c in rep.tool_calls] == [("now", {"date": "heute"}), ("todo", {"action": "list"})] and seen == []
    # manche schicken jeden Aufruf fertig und immer mit derselben Nummer
    netz.antworten = [sse(d(tool_calls=[{"index": 0, "id": "a", "function": {"name": "now", "arguments": "{}"}}]), d(tool_calls=[{"index": 0, "id": "b", "function": {"name": "todo", "arguments": "{}"}}]), "[DONE]")]
    assert [c["name"] for c in mitlesen(netz, tools=TOOLS)[0].tool_calls] == ["now", "todo"]


def test_leere_stueckweise_antwort_wird_am_stueck_geholt(netz):
    netz.antworten = [sse("[DONE]"), OK]
    rep, _ = mitlesen(netz)
    assert rep.text == "Hallo!" and not netz.anfragen[1].get("stream") and REF in providers._NO_STREAM


def test_fehler_mitten_in_der_antwort(netz):
    netz.antworten = [sse(d(content="Ich"), {"error": {"message": "overloaded", "code": 503}})]
    with pytest.raises(ProviderError) as e:
        mitlesen(netz)
    assert e.value.kind == "stoerung"


def test_dienst_antwortet_trotzdem_am_stueck(netz):
    netz.antworten = [OK]
    assert mitlesen(netz)[0].text == "Hallo!"


@pytest.mark.parametrize("n", [1, 3, 7, 500])
@pytest.mark.parametrize("text,zeigt", [
    ("<think>Geheim</think>Hallo <b>du</b>", "Hallo <b>du</b>"),
    ("Das ist 3 < 4 und fertig <", "Das ist 3 < 4 und fertig <"),
    ("Moment.\n```json\n{\"tool\": \"now\", \"args\": {}}\n```", "Moment.\n"),
    ("Hier:\n```python\nprint('```')\n```\nFertig", "Hier:\n```python\nprint('```')\n```\nFertig"),
    ("Hier:\n```json\n{\"a\": 1}\n```\nFertig", "Hier:\n```json\n{\"a\": 1}\n```\nFertig"),
    ("{\"tool\": \"now\", \"args\": {}}", ""),
    ("Ok <tool_call><function=now></function></tool_call>", "Ok "),
])
def test_mitlesen_zeigt_nur_was_fuer_den_nutzer_ist(n, text, zeigt):
    seen = []

    async def out(t):
        seen.append(t)

    async def los():
        m = Mitlesen(out)
        for i in range(0, len(text), n):
            await m.feed(text[i:i + n])
        await m.ende()
    asyncio.run(los())
    assert "".join(seen) == zeigt


def test_mitlesen_nimmt_gedanken_ohne_anfang_zurueck():
    seen = []

    async def out(t):
        seen.append(t)

    async def los():
        m = Mitlesen(out)
        for p in ("Ich überlege", " noch.</thi", "nk>Hallo!"):
            await m.feed(p)
        await m.ende()
    asyncio.run(los())
    i = seen.index(None)
    assert "".join(seen[i + 1:]) == "Hallo!"
    assert providers._strip_think("Ich überlege noch.</think>Hallo!") == ("Hallo!", "Ich überlege noch.")
    assert providers._strip_think("Hallo<think>abgeschnitten") == ("Hallo", "abgeschnitten")


# ------------------------------------------------------------------ JSON
@pytest.mark.parametrize("kaputt,gut", [
    ('{"a": 1,}', {"a": 1}), ("{'a': 'b', 'c': True}", {"a": "b", "c": True}), ('{"text": "True oder None?", "ok": True}', {"text": "True oder None?", "ok": True}),
    ('{"code": "Zeile 1\nZeile 2"}', {"code": "Zeile 1\nZeile 2"}), ('{"a": {"b": [1, 2', {"a": {"b": [1, 2]}}), ("{a: 1, b: 'x'}", {"a": 1, "b": "x"}),
    ('```json\n{"a": 1}\n```', {"a": 1}), ('{"t": "Komma, }"}', {"t": "Komma, }"}), ('{"a": 1}', {"a": 1}),
])
def test_json_reparieren(kaputt, gut):
    assert repair_json(kaputt) == gut


def test_json_zwischen_saetzen():
    assert extract_json_objects('Er sagte "Hallo und {"tool": "now"} und {"b": "}"} fertig') == [{"tool": "now"}, {"b": "}"}]
    assert extract_json_objects("kein JSON") == [] and repair_json("nix") is None


# ------------------------------------------------------------------ Modell-Listen
@pytest.mark.parametrize("data", [{"data": [{"id": "b"}, {"id": "a"}]}, [{"id": "b"}, "a"], {"models": [{"name": "b"}, {"name": "a"}]}])
def test_modell_listen_in_jeder_form(netz, data):
    netz.antworten = [httpx.Response(200, json=data)]
    assert asyncio.run(providers.list_models("groq")) == ["a", "b"]


# ------------------------------------------------------------------ Claude
@pytest.fixture
def claude():
    """Echte Bibliothek, nachgebauter Server."""
    import anthropic
    import httpx2

    class C:
        antworten, anfragen = [], []
    c = C()
    c.antworten, c.anfragen = [], []

    def handler(req):
        c.anfragen.append({**json.loads(req.content), "_beta": req.headers.get("anthropic-beta", "")})
        a = c.antworten.pop(0) if len(c.antworten) > 1 else c.antworten[0]
        if isinstance(a, tuple):
            return httpx2.Response(a[0], json={"type": "error", "error": {"type": "x", "message": a[1]}}, headers=a[2] if len(a) > 2 else {})
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=a.encode())
    base = settings.providers()["anthropic"]["base_url"]
    providers._anthropic_clients[("a1", base)] = anthropic.AsyncAnthropic(api_key="a1", max_retries=0, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    yield c
    providers._anthropic_clients.clear()


def ereignisse(*blocks, stop="end_turn", model="claude-opus-5-6"):
    out = [("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
                                          "usage": {"input_tokens": 100, "output_tokens": 1, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}})]
    for i, b in enumerate(blocks):
        start, deltas = dict(b), []
        if b["type"] == "text":
            start, deltas = {"type": "text", "text": ""}, [{"type": "text_delta", "text": t} for t in (b["text"][:3], b["text"][3:])]
        elif b["type"] == "tool_use":
            start, deltas = {**b, "input": {}}, [{"type": "input_json_delta", "partial_json": json.dumps(b["input"])}]
        elif b["type"] == "thinking":
            start, deltas = {"type": "thinking", "thinking": "", "signature": ""}, [{"type": "signature_delta", "signature": b["signature"]}]
        out.append(("content_block_start", {"index": i, "content_block": start}))
        out += [("content_block_delta", {"index": i, "delta": x}) for x in deltas]
        out.append(("content_block_stop", {"index": i}))
    out += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 9}}), ("message_stop", {})]
    return "".join(f"event: {n}\ndata: {json.dumps({'type': n, **x})}\n\n" for n, x in out)


CL = "anthropic:claude-opus-5-6"


def test_claude_antwortet_stueckweise_und_spart_beim_verlauf(claude):
    claude.antworten = [ereignisse({"type": "thinking", "signature": "s1"}, {"type": "text", "text": "Hallo Welt"}, {"type": "tool_use", "id": "t1", "name": "now", "input": {"date": "heute"}}, stop="tool_use")]
    seen = []

    async def on_text(t):
        seen.append(t)
    msgs = [{"role": "system", "content": "FESTwechselnd", "stable": 4}, {"role": "user", "content": "Hi"}]
    rep = asyncio.run(providers.chat(CL, msgs, TOOLS, on_text=on_text))
    assert rep.text == "Hallo Welt" == "".join(seen) and rep.tool_calls == [{"id": "t1", "name": "now", "arguments": {"date": "heute"}}]
    assert rep.usage == {"in": 200, "out": 9, "cached": 1000}
    a = claude.anfragen[0]
    assert a["system"][0] == {"type": "text", "text": "FEST", "cache_control": {"type": "ephemeral"}} and a["system"][1]["text"] == "wechselnd"
    assert a["fallbacks"] == "default" and "server-side-fallback" in a["_beta"] and a["tools"][0]["eager_input_streaming"] and "thinking" not in a and "temperature" not in a
    # Der nächste Durchgang schickt die Gedanken unverändert zurück
    msgs += [{"role": "assistant", "content": rep.text, "tool_calls": rep.tool_calls, "raw": rep.raw, "raw_model": "claude-opus-5-6"},
             {"role": "tool", "tool_call_id": "t1", "name": "now", "content": "12 Uhr"}]
    asyncio.run(providers.chat(CL, msgs, TOOLS))
    assert [b["type"] for b in claude.anfragen[1]["messages"][1]["content"]] == ["thinking", "text", "tool_use"]
    assert claude.anfragen[1]["messages"][1]["content"][0]["signature"] == "s1"


def test_claude_verlauf_geaendert_dann_ohne_alte_gedanken(claude):
    claude.antworten = [(400, "messages.1.content.0: thinking block is bound to a different conversation"), ereignisse({"type": "text", "text": "Weiter"})]
    msgs = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Oh", "tool_calls": [], "raw": [{"type": "thinking", "thinking": "", "signature": "alt"}, {"type": "text", "text": "Oh"}],
                                                "raw_model": "claude-opus-5-6"}, {"role": "user", "content": "Und?"}]
    assert asyncio.run(providers.chat(CL, msgs)).text == "Weiter"
    assert claude.anfragen[1]["messages"][1]["content"] == [{"type": "text", "text": "Oh"}]


def test_claude_anderes_modell_uebernimmt_mittendrin(claude):
    claude.antworten = [ereignisse({"type": "thinking", "signature": "s1"}, {"type": "text", "text": "Anfang "}, {"type": "tool_use", "id": "alt", "name": "now", "input": {}},
                                   {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}, "trigger": {"type": "refusal", "category": "cyber"}},
                                   {"type": "text", "text": "Ende"}, {"type": "tool_use", "id": "neu", "name": "now", "input": {}}, stop="tool_use")]
    rep = asyncio.run(providers.chat(CL, [{"role": "user", "content": "Hi"}], TOOLS))
    assert [c["id"] for c in rep.tool_calls] == ["neu"]
    assert [b["type"] for b in rep.raw] == ["text", "fallback", "text", "tool_use"] and rep.raw[1]["from"] == {"model": "claude-opus-5-6"}


def test_claude_fehler_werden_verstanden(claude):
    for antwort, art in (((429, "rate_limit", {"retry-after": "12"}), "limit"), ((529, "Overloaded"), "stoerung"), ((401, "invalid x-api-key"), "key"),
                         ((400, "Your credit balance is too low"), "guthaben"), ((400, "prompt is too long: 1200000 tokens > 1000000 maximum"), "zu_gross")):
        claude.antworten = [antwort]
        providers.PAUSEN.clear()
        with pytest.raises(ProviderError) as e:
            asyncio.run(providers.chat(CL, [{"role": "user", "content": "Hi"}]))
        assert e.value.kind == art, antwort
        if art == "limit":
            assert e.value.retry_in == 12


def test_claude_aeltere_modelle_ohne_denktiefe(claude):
    claude.antworten = [(400, "This model does not support the effort parameter."), ereignisse({"type": "text", "text": "Ok"}, model="claude-haiku-4-5")]
    ref = "anthropic:claude-haiku-4-5"
    assert asyncio.run(providers.chat(ref, [{"role": "user", "content": "Hi"}])).text == "Ok"
    asyncio.run(providers.chat(ref, [{"role": "user", "content": "Hi"}]))
    assert "output_config" in claude.anfragen[0] and "output_config" not in claude.anfragen[2] and "fallbacks" not in claude.anfragen[0]


def test_claude_ablehnung_fuehrt_kein_werkzeug_aus(claude):
    claude.antworten = [ereignisse({"type": "tool_use", "id": "t", "name": "now", "input": {}}, stop="refusal")]
    rep = asyncio.run(providers.chat(CL, [{"role": "user", "content": "Hi"}], TOOLS))
    assert rep.tool_calls == [] and "abgelehnt" in rep.text and rep.raw is None


def test_die_claude_bibliothek_bremst_den_start_nicht():
    import subprocess
    import sys
    code = "import sys, flexano.providers; print('anthropic' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.strip() == "False"
