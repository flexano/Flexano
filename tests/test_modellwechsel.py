"""Automatischer Modellwechsel: nachgebauter Anbieter, der für abgeschaltete Modelle 404 meldet."""
import asyncio
import copy

import pytest

from flexano import config, live, modellwechsel as mw, providers
from flexano.config import settings
from flexano.providers import ProviderError, Reply

OLD = "groq:meta-llama/llama-4-scout-17b-16e-instruct"
NEW = "groq:qwen/qwen3.8-27b"
GONE_MSG = "404: {\"error\":{\"message\":\"The model `meta-llama/llama-4-scout-17b-16e-instruct` does not exist or you do not have access to it.\",\"code\":\"model_not_found\"}}"


class Anbieter:
    """Nachgebaut: kennt Modelle, die es gibt, und solche, die abgeschaltet sind."""
    def __init__(self):
        self.dead = {OLD}
        self.blind = set()          # gibt es, versteht aber keine Bilder
        self.error = {}             # ref → Fehlertext (Limit, Störung …)
        self.lists = {"groq": ["qwen/qwen3.8-27b", "whisper-large-v3"]}
        self.calls = []
        self.slow = {}              # ref → Sekunden, die der Test mit dem Testbild dauert

    async def chat(self, ref, messages, tools=None, temperature=None, max_tokens=None):
        self.calls.append(ref)
        await asyncio.sleep(0.01)  # wie ein echter Anbieter: andere Aufträge laufen derweil weiter
        if ref in self.error:
            raise ProviderError(self.error[ref], retryable=True)
        if ref in self.dead:
            raise ProviderError(GONE_MSG, retryable=True)
        has_img = any(m.get("images") for m in messages if isinstance(m, dict))
        if has_img and ref in self.blind:
            return Reply(text="Ich kann hier kein Bild erkennen.", model=ref)
        if has_img and "Zahl" in str(messages[-1].get("content")):
            await asyncio.sleep(self.slow.get(ref, 0))
            return Reply(text="47", model=ref)
        return Reply(text='{"say":"ok","do":[],"done":true}' if has_img else "OK", model=ref)

    async def list_models(self, p):
        if p not in self.lists:
            raise ProviderError("500: kaputt")
        return list(self.lists[p])


@pytest.fixture
def anbieter(monkeypatch):
    a = Anbieter()
    monkeypatch.setattr(providers, "_chat_once", a.chat)
    monkeypatch.setattr(providers, "list_models", a.list_models)
    real = settings.providers
    keyed = {"groq", "anthropic", "openrouter"}
    monkeypatch.setattr(settings, "providers", lambda: {k: {**v, "has_key": k in keyed} for k, v in real().items()})
    keep = copy.deepcopy(settings.get("models")), copy.deepcopy(settings.get("live"))
    for d in (mw.SWITCHED, mw.DEAD, mw.SEARCH, mw.FAILED):
        d.clear()
    mw.NOTES.clear()
    yield a
    settings.set("models", keep[0])
    settings.set("live", keep[1])
    for d in (mw.SWITCHED, mw.DEAD, mw.SEARCH, mw.FAILED):
        d.clear()


def bild():
    return [{"role": "user", "content": "Was siehst du?", "images": [{"mime": "image/png", "data": "AAAA"}]}]


def test_404_nimmt_das_naechste_eingetragene_und_merkt_es_sich(anbieter):
    settings.set("models.vision", [OLD, NEW])
    rep = asyncio.run(providers.chat(OLD, bild()))
    assert rep.model == NEW and rep.switched == "Modell gewechselt: llama-4-scout-17b-16e-instruct → qwen3.8-27b"
    assert settings.get("models.vision") == [NEW] and settings.get("models.retired")[OLD] == NEW
    assert mw.NOTES == ["Modell gewechselt: llama-4-scout-17b-16e-instruct → qwen3.8-27b"]
    anbieter.calls.clear()
    rep = asyncio.run(providers.chat(OLD, bild()))  # zweites Mal: gleich das neue, ohne erneuten Fehler
    assert anbieter.calls == [NEW] and rep.switched == ""


def test_ohne_eintrag_holt_es_die_liste_und_prueft_bilder_mit_testbild(anbieter):
    """Der Name verrät nichts – entscheidend ist, ob das Modell das Testbild lesen kann."""
    anbieter.lists["groq"] = ["acme/textonly-120b", "acme/allrounder-70b", "whisper-large-v3"]
    anbieter.blind = {"groq:acme/textonly-120b"}
    settings.set("models.vision", [OLD])
    settings.set("live.models", [OLD])
    rep = asyncio.run(providers.chat(OLD, bild()))
    assert rep.model == "groq:acme/allrounder-70b"
    assert settings.get("models.vision") == ["groq:acme/allrounder-70b"] == settings.get("live.models")


def test_textrolle_wechselt_auch(anbieter):
    settings.set("models.free_fast", [OLD, "groq:openai/gpt-oss-20b"])
    rep = asyncio.run(providers.chat(OLD, [{"role": "user", "content": "Hallo"}]))
    assert rep.model == "groq:openai/gpt-oss-20b" and settings.get("models.free_fast") == ["groq:openai/gpt-oss-20b"]


@pytest.mark.parametrize("msg", ["429: rate limit reached for model", "503: Service Unavailable", "Zeitüberschreitung nach 90 s (Modell überlastet)",
                                 "401: invalid api key", "500: internal error"])
def test_limit_und_stoerung_entfernen_nichts(anbieter, msg):
    settings.set("models.vision", [OLD, NEW])
    anbieter.dead.clear()
    anbieter.error[OLD] = msg
    with pytest.raises(ProviderError):
        asyncio.run(providers.chat(OLD, bild()))
    assert settings.get("models.vision") == [OLD, NEW] and not mw.SWITCHED and anbieter.calls == [OLD]


def test_nackter_404_bei_gelistetem_modell_ist_nur_eine_stoerung(anbieter):
    settings.set("models.vision", [OLD, NEW])
    anbieter.dead.clear()
    anbieter.error[OLD] = "404: Not Found"
    anbieter.lists["groq"].append(OLD.split(":", 1)[1])
    with pytest.raises(ProviderError):
        asyncio.run(providers.chat(OLD, bild()))
    assert settings.get("models.vision") == [OLD, NEW] and not mw.SWITCHED


def test_entfernt_erst_wenn_der_ersatz_funktioniert(anbieter):
    settings.set("models.vision", [OLD, NEW])
    anbieter.dead.add(NEW)
    anbieter.lists["groq"] = []
    with pytest.raises(ProviderError) as e:
        asyncio.run(providers.chat(OLD, bild()))
    assert "keinen kostenlosen Ersatz" in str(e.value) and "404" not in str(e.value)
    assert settings.get("models.vision") == [OLD, NEW] and not mw.SWITCHED


def test_nie_still_von_gratis_zu_bezahlt(anbieter):
    for role in ("free_fast", "free_checker"):
        settings.set(f"models.{role}", [])
    settings.set("models.free_main", [OLD])
    settings.set("models.premium", ["anthropic:claude-opus-5-5"])
    anbieter.lists = {"groq": [], "anthropic": ["claude-opus-5-5"]}
    with pytest.raises(ProviderError) as e:
        asyncio.run(providers.chat(OLD, [{"role": "user", "content": "Hallo"}]))
    assert "claude-opus-5-5" in str(e.value) and "wenn du es willst" in str(e.value)
    assert not any(c.startswith("anthropic:") for c in anbieter.calls) and settings.get("models.free_main") == [OLD]


def test_bezahlt_darf_zu_bezahlt_oder_gratis(anbieter):
    old = "anthropic:claude-alt-1"
    anbieter.dead = {old}
    settings.set("models.premium", [old, "anthropic:claude-opus-5-5"])
    assert asyncio.run(providers.chat(old, [{"role": "user", "content": "Hallo"}])).model == "anthropic:claude-opus-5-5"


def test_gleichzeitige_auftraege_suchen_nur_einmal(anbieter):
    settings.set("models.vision", [OLD, NEW])

    async def go():
        return await asyncio.gather(*[providers.chat(OLD, bild()) for _ in range(4)])
    reps = asyncio.run(go())
    assert {r.model for r in reps} == {NEW} and anbieter.calls.count(OLD) == 4 and mw.NOTES == [mw.NOTES[0]]


def test_live_zeigt_nur_den_kurzen_hinweis(anbieter, monkeypatch):
    from PIL import Image

    from test_live import FakeDesk
    settings.set("live.models", [])
    settings.set("models.vision", [OLD, NEW])
    monkeypatch.setattr(live, "models", lambda: [OLD])
    lv = live.Live(lambda ev: asyncio.sleep(0), FakeDesk())
    lv.said = ["Mach was"]
    data, conv = asyncio.run(lv._think(Image.new("RGB", (400, 200))))
    texts = [m["text"] for m in lv.log]
    assert data and lv.model == NEW and "Modell gewechselt: llama-4-scout-17b-16e-instruct → qwen3.8-27b" in texts
    assert not any("404" in t or "does not exist" in t for t in texts)


def test_update_stellt_gespeicherte_einstellungen_um():
    data = {"models": {"vision": ["openrouter:x:free", OLD, NEW], "free_fast": [OLD], "routes": {"pc": [OLD]}, "speech_to_text": "groq:whisper"},
            "live": {"models": [OLD]}}
    assert config.retire_models(data)
    assert data["models"]["vision"] == ["openrouter:x:free", NEW] and data["models"]["free_fast"] == [NEW]
    assert data["models"]["routes"]["pc"] == [NEW] and data["live"]["models"] == [NEW]
    assert not config.retire_models(data)
    assert OLD not in str(config.DEFAULTS["models"]) and NEW in config.DEFAULTS["models"]["vision"]


def test_gelernte_wechsel_gelten_auch_fuer_alte_sicherungen():
    data = {"models": {"retired": {"nvidia:alt-1": "nvidia:neu-2"}, "free_main": ["nvidia:alt-1", "groq:x"]}}
    assert config.retire_models(data) and data["models"]["free_main"] == ["nvidia:neu-2", "groq:x"]


@pytest.mark.parametrize("msg,gone", [(GONE_MSG, True), ("400: The model `x` has been decommissioned and is no longer supported.", True),
                                      ("404: Not Found", True), ("429: Rate limit reached", False), ("503: model overloaded", False),
                                      ("Zeitüberschreitung nach 90 s", False), ("401: invalid api key", False)])
def test_erkennt_abgeschaltete_modelle(msg, gone):
    assert mw.is_gone(msg) is gone


def test_live_wartet_auf_die_suche_statt_abzubrechen(anbieter, monkeypatch):
    """Die Suche dauert länger als die Wartezeit – die Live-Steuerung zeigt „Suche neues Modell …“ und wartet weiter."""
    from PIL import Image

    from test_live import FakeDesk
    settings.set("live.models", [])
    settings.set("models.vision", [OLD, NEW])
    anbieter.slow[NEW] = 1.0
    monkeypatch.setattr(live, "models", lambda: [OLD])
    monkeypatch.setattr(live.Live._answer, "__defaults__", (0.3,))
    desk = FakeDesk()
    lv = live.Live(lambda ev: asyncio.sleep(0), desk)
    lv.said = ["Mach was"]
    data, _ = asyncio.run(lv._think(Image.new("RGB", (400, 200))))
    texts = [m["text"] for m in lv.log]
    assert data and lv.model == NEW and texts.index("Suche neues Modell …") < texts.index(next(t for t in texts if t.startswith("Modell gewechselt")))
    assert any(st and st[0].startswith("Suche neues Modell") for st in desk.shown)


def test_esc_stoppt_sofort_und_die_suche_laeuft_weiter(anbieter, monkeypatch):
    from test_live import FakeDesk
    settings.set("live.models", [])
    settings.set("models.vision", [OLD, NEW])
    anbieter.slow[NEW] = 1.5
    monkeypatch.setattr(live, "models", lambda: [OLD])
    desk = FakeDesk()
    lv = live.Live(lambda ev: asyncio.sleep(0), desk)

    async def go():
        import time
        await lv.start("Mach was")
        while not mw.searching():
            await asyncio.sleep(0.02)
        t = time.time()
        desk.escaped = True
        while lv.state != "aus":
            await asyncio.sleep(0.02)
        stopped = time.time() - t
        assert stopped < 0.5 and mw.searching() and not desk.acts  # gestoppt, aber die Suche läuft weiter
        await asyncio.gather(*mw.SEARCH.values())
    asyncio.run(go())
    assert mw.SWITCHED[OLD] == NEW and settings.get("models.vision") == [NEW]
