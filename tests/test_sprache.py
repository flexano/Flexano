"""Hören und Sprechen: Reihenfolge, Ausfälle, die einzelnen Anbieter (nachgebaut), Vorlese-Text, Weckwort, Stimmerkennung, Installation."""
import asyncio
import difflib
import base64
import io
import json
import sys
import time
import wave

import httpx
import pytest

from flexano import hoeren, live, prozesse, providers, speaker, speech, voice
from flexano.config import settings
from flexano.fehler import Eingabefehler


def wav(sek=0.5, rate=16000, wert=1000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(int(wert).to_bytes(2, "little", signed=True) * int(sek * rate))
    return b.getvalue()


@pytest.fixture
def netz(monkeypatch):
    """Nachgebaute Anbieter: `antworten[Teil der Adresse]` = Antwort(en), `anfragen` = was ankam."""
    class N:
        anfragen, antworten, keys = [], {}, {"groq": ["g1"]}
    n = N()
    n.anfragen, n.antworten, n.keys = [], {}, {"groq": ["g1"]}

    def handler(req):
        n.anfragen.append(req)
        for teil, liste in n.antworten.items():
            if teil in str(req.url):
                a = liste.pop(0) if isinstance(liste, list) and len(liste) > 1 else liste[0] if isinstance(liste, list) else liste
                return a(req) if callable(a) else a
        return httpx.Response(404, json={"error": "nichts"})
    monkeypatch.setattr(providers, "http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(settings, "api_keys", lambda p: n.keys.get(p, []))
    monkeypatch.setattr(speech, "COOLDOWN", {})
    monkeypatch.setattr(speech, "_FUND", {"stt": [], "tts": [], "ts": time.time()})
    monkeypatch.setattr(hoeren, "ready", lambda: False)
    monkeypatch.setattr(hoeren, "piper_voice", lambda: "")
    monkeypatch.setattr(hoeren, "piper_voices", lambda alle=False: [])
    monkeypatch.setattr(hoeren.VOICE, "what", lambda: None)
    monkeypatch.setitem(settings.data["models"], "local_only", False)
    monkeypatch.setitem(settings.data["models"], "speech_to_text", "")
    for k, v in {"tts": "browser", "stt": "cloud", "style": "", "language": "de"}.items():
        monkeypatch.setitem(settings.data["voice"], k, v)
    return n


def hoer(ton=b"OggS....", name="nachricht.ogg"):
    return asyncio.run(speech.transcribe(ton, name))


def text(t):
    return httpx.Response(200, json={"text": t})


# ------------------------------------------------------------------ Hören
def test_faellt_einer_aus_kommt_der_naechste(netz):
    netz.keys = {"groq": ["g"], "openai": ["o"]}
    netz.antworten = {"groq.com": httpx.Response(429, json={"error": {"message": "Rate limit reached, try again in 7m30s"}}), "openai.com": text(" Hallo Welt ")}
    assert hoer() == "Hallo Welt" and speech.LAST["stt"] == "openai:gpt-transcribe"
    assert 400 < speech.COOLDOWN["groq:whisper-large-v3-turbo"] - time.time() < 460  # so lange, wie der Anbieter gesagt hat
    n = len(netz.anfragen)
    assert hoer() == "Hallo Welt" and len(netz.anfragen) == n + 1  # der andere wird jetzt gar nicht erst gefragt


def test_angaben_an_whisper_und_an_das_neue_modell_von_openai(netz):
    netz.keys = {"groq": ["g"]}
    netz.antworten = {"groq.com": text("a"), "openai.com": text("b")}
    hoer()
    assert b'name="language"\r\n\r\nde' in netz.anfragen[-1].content and b'filename="nachricht.ogg"' in netz.anfragen[-1].content
    netz.keys = {"openai": ["o"]}
    hoer()
    assert b"gpt-transcribe" in netz.anfragen[-1].content and b'name="language"' not in netz.anfragen[-1].content


def test_erfundenes_bei_stille_faellt_weg_und_die_zweite_meinung_zaehlt(netz):
    netz.keys = {"groq": ["g"], "openai": ["o"]}
    netz.antworten = {"groq.com": text("Untertitel der Amara.org-Community"), "openai.com": text("")}
    assert hoer() == "" and len(netz.anfragen) == 2
    netz.antworten["openai.com"] = text("Mach das Licht an")
    assert hoer() == "Mach das Licht an" and speech.COOLDOWN["groq:whisper-large-v3-turbo"] > time.time() + 3000


@pytest.mark.parametrize("t,erfunden", [("Untertitelung des ZDF, 2020", True), ("Copyright WDR 2021", True), ("Vielen Dank fürs Zuschauen!", True), ("Öffne die Untertitel", False),
                                        ("Schalte auf ZDF", False), ("", False)])
def test_geister(t, erfunden):
    assert speech.ghost(t) is erfunden and live.ghost is speech.ghost


def test_reine_geraeusche_gehen_nicht_ins_internet(netz, monkeypatch):
    monkeypatch.setattr(hoeren.VOICE, "what", lambda: ["stimme", ""])
    monkeypatch.setattr(hoeren, "voice_secs", lambda a: 0.0)
    assert hoer(wav(), "a.wav") == "" and not netz.anfragen
    monkeypatch.setattr(hoeren, "voice_secs", lambda a: 1.2)
    netz.antworten = {"groq.com": text("Hallo")}
    assert hoer(wav(), "a.wav") == "Hallo"

    def kaputt(a):
        raise RuntimeError("Helfer weg")
    monkeypatch.setattr(hoeren, "voice_secs", kaputt)  # die Prüfung ist nur eine Hilfe
    assert hoer(wav(), "a.wav") == "Hallo"


def test_die_erkennung_auf_diesem_pc_springt_zuletzt_ein(netz, monkeypatch):
    monkeypatch.setattr(hoeren, "ready", lambda: True)
    monkeypatch.setattr(hoeren, "verstehen", lambda a: "lokal verstanden")
    netz.antworten = {"groq.com": httpx.Response(503, text="overloaded")}
    assert speech.stt_chain() == ["groq:whisper-large-v3-turbo", "lokal"] and hoer() == "lokal verstanden"
    monkeypatch.setitem(settings.data["models"], "local_only", True)
    assert speech.stt_chain() == ["lokal"]
    n = len(netz.anfragen)
    assert asyncio.run(voice.stt(b"x", "a.ogg")) == "lokal verstanden" and len(netz.anfragen) == n
    monkeypatch.setattr(hoeren, "ready", lambda: False)
    with pytest.raises(RuntimeError, match="nicht installiert"):  # nie stillschweigend ins Internet
        asyncio.run(voice.stt(b"x", "a.ogg"))
    assert len(netz.anfragen) == n


def test_ganz_ohne_moeglichkeit_steht_da_was_fehlt(netz):
    netz.keys = {}
    with pytest.raises(RuntimeError, match="Groq-, OpenAI- oder Gemini-Key"):
        hoer()


def test_gemini_bekommt_den_ton_unveraendert_und_den_key_nur_im_kopf(netz):
    netz.keys = {"gemini": ["geheim"]}
    netz.antworten = {"generateContent": httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "hm", "thought": True}, {"text": "Guten Tag"}]}}]})}
    assert hoer(b"OggS123") == "Guten Tag"
    req = netz.anfragen[-1]
    teil = json.loads(req.content)["contents"][0]["parts"][1]["inline_data"]
    assert teil == {"mime_type": "audio/ogg", "data": base64.b64encode(b"OggS123").decode()} and req.headers["x-goog-api-key"] == "geheim" and "geheim" not in str(req.url)


@pytest.mark.parametrize("p,antwort,kopf", [
    ("elevenlabs", {"text": "Hi"}, "xi-api-key"), ("deepgram", {"results": {"channels": [{"alternatives": [{"transcript": "Hi"}]}]}}, "authorization")])
def test_reine_sprach_anbieter(netz, p, antwort, kopf):
    netz.keys = {p: ["k1"]}
    netz.antworten = {p: httpx.Response(200, json=antwort)}
    assert hoer() == "Hi" and "k1" in netz.anfragen[-1].headers[kopf]


def test_grosse_aufnahmen_werden_erst_verkleinert(netz, monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO", 40_000)
    netz.antworten = {"groq.com": text("lang")}
    assert hoer(wav(4), "lang.wav") == "lang"
    inhalt = netz.anfragen[-1].content
    assert len(inhalt) < 40_000 and b'filename="aufnahme.ogg"' in inhalt and b"OggS" in inhalt


def test_suche_nach_sprach_modellen(netz, monkeypatch, tmp_path):
    monkeypatch.setattr(speech, "CACHE", tmp_path / "s.json")
    netz.keys = {"groq": ["g"], "mistral": ["m"]}

    async def liste(p):
        return {"groq": ["whisper-large-v3", "canopylabs/orpheus-v1-english", "llama"], "mistral": ["voxtral-mini-transcribe-3", "voxtral-mini-tts-3-0", "mistral-large"]}.get(p) or []
    monkeypatch.setattr(providers, "list_models", liste)
    d = asyncio.run(speech.discover(force=True))
    assert set(d["stt"]) == {"groq:whisper-large-v3", "mistral:voxtral-mini-transcribe-3"} and d["tts"] == []  # die englische Stimme passt nicht zu Deutsch
    monkeypatch.setitem(settings.data["voice"], "language", "en")
    assert asyncio.run(speech.discover(force=True))["tts"] == ["groq:canopylabs/orpheus-v1-english"]
    assert json.loads((tmp_path / "s.json").read_text())["stt"]


# ------------------------------------------------------------------ Sprechen
def sag(engine, t="Hallo **du**!", stimme=""):
    return asyncio.run(voice.tts(t, engine, stimme))


def test_gemini_stimme_mit_stil(netz, monkeypatch):
    netz.keys = {"gemini": ["k"]}
    monkeypatch.setitem(settings.data["voice"], "style", "ruhig")
    monkeypatch.setitem(settings.data["voice"], "voice_gemini", "Puck")
    netz.antworten = {"interactions": httpx.Response(200, json={"steps": [{"type": "thought"}, {"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": base64.b64encode(wav()).decode()}]}]})}
    data, mime = sag("gemini")
    b = json.loads(netz.anfragen[-1].content)
    assert data[:4] == b"RIFF" and mime == "audio/wav" and b["generation_config"]["speech_config"] == [{"voice": "Puck"}]
    assert b["input"][0]["content"][0] == {"type": "text", "text": "Hallo du!", "annotations": [{"type": "speech_metadata", "style": "ruhig"}]}


def test_mistral_openai_elevenlabs_deepgram(netz):
    netz.keys = {p: ["k"] for p in ("mistral", "openai", "elevenlabs", "deepgram")}
    netz.antworten = {"mistral.ai": httpx.Response(200, json={"audio_data": base64.b64encode(b"ID3m").decode()}), "openai.com": httpx.Response(200, content=b"ID3o"),
                      "/v1/voices": httpx.Response(200, json={"voices": [{"voice_id": "meine", "name": "Ich", "category": "cloned"}]}), "text-to-speech": httpx.Response(200, content=b"ID3e"),
                      "deepgram.com": httpx.Response(200, content=b"ID3d", headers={"content-type": "audio/mpeg"})}
    voice._EL_CACHE.clear()
    assert [sag(e)[0] for e in ("mistral", "elevenlabs", "deepgram")] == [b"ID3m", b"ID3e", b"ID3d"]
    assert any("text-to-speech/meine" in str(r.url) for r in netz.anfragen) and "aura-2-julius-de" in str(netz.anfragen[-1].url)
    voice._EL_CACHE.clear()


def test_openai_stimmen_enden_von_selbst(netz, monkeypatch):
    netz.keys = {"openai": ["k"]}
    netz.antworten = {"openai.com": httpx.Response(200, content=b"ID3o")}
    monkeypatch.setattr(speech, "OPENAI_STIMME_BIS", time.time() + 100)
    assert sag("openai")[0] == b"ID3o" and "openai" in speech.tts_chain() and any(x["id"] == "openai" and x["ready"] for x in voice.options()["tts"])
    monkeypatch.setattr(speech, "OPENAI_STIMME_BIS", time.time() - 100)
    assert "openai" not in speech.tts_chain() and not any(x["id"] == "openai" for x in voice.options()["tts"])
    with pytest.raises(providers.ProviderError, match="abgeschaltet"):
        sag("openai")


def test_ohne_key_steht_da_was_fehlt(netz):
    netz.keys = {}
    for e, name in (("gemini", "Gemini"), ("openai", "OpenAI"), ("elevenlabs", "ElevenLabs"), ("deepgram", "Deepgram")):
        with pytest.raises(providers.ProviderError, match=name):
            sag(e)


def test_ersatz_wenn_die_eingestellte_stimme_ausfaellt(netz, monkeypatch):
    netz.keys = {"gemini": ["k"]}
    monkeypatch.setitem(settings.data["voice"], "tts", "gemini")
    netz.antworten = {"interactions": httpx.Response(500, text="kaputt")}
    with pytest.raises(RuntimeError, match="gestört"):
        asyncio.run(speech.speak("Hallo"))
    monkeypatch.setattr(hoeren, "piper_voice", lambda: "/x/de.onnx")
    monkeypatch.setattr(hoeren, "say", lambda t, v="": wav())
    assert asyncio.run(speech.speak("Hallo"))[1] == "audio/wav" and speech.LAST["tts"] == "piper"


def test_nur_lokal_laesst_keine_stimme_im_internet_zu(netz, monkeypatch):
    netz.keys = {"gemini": ["k"]}
    monkeypatch.setitem(settings.data["models"], "local_only", True)
    with pytest.raises(RuntimeError, match="Nur-lokal"):
        sag("gemini")
    assert speech.tts_chain("gemini") == [] and not netz.anfragen


def test_lange_texte_in_stuecken_und_wieder_zusammen():
    t = "Das ist ein Satz. " * 30
    teile = speech.stuecke(t, 190)
    assert all(len(x) <= 190 and x.endswith(".") for x in teile) and " ".join(teile) == t.strip()
    assert speech.stuecke("a" * 25, 10) == ["a" * 10, "a" * 10, "aaaaa"] and speech.stuecke("", 5) == [""]
    with wave.open(io.BytesIO(speech.verbinden([wav(.5, 24000), wav(.25, 24000)]))) as w:
        assert w.getnframes() == 18000 and w.getframerate() == 24000
    assert speech.verbinden([b"ID3a", b"ID3b"]) == b"ID3aID3b"


BEISPIELE = [
    ("**Hallo** _du_!\n\n- Brot\n- Milch 🥛", "Hallo du! Brot. Milch."), ("# Titel\nText mit `code` und [Link](https://x.de/a?b=c)", "Titel. Text mit code und Link."),
    ("Siehe https://www.wetter.de/koeln/morgen.html?x=1.", "Siehe wetter.de."), ("| Tag | Grad |\n|---|:--:|\n| Mo | 12 |", "Tag, Grad. Mo, 12."),
    ("Vorher\n```python\nprint(1)\n```\nNachher", "Vorher. Den Code siehst du im Chat. Nachher."), ("Datei mein_neues_bild.png", "Datei mein neues bild.png."),
    ("![Bild](/x.png)", ""), ("2 * 3 = 6", "2 3 = 6."), ("> Zitat\n---\nEnde", "Zitat. Ende."),
    ("Siehe https://x.de/a. Dann (https://www.y.org/b) komm.", "Siehe x.de. Dann (y.org) komm."), ("## Überschrift: Übung\n1. Äpfel\n2. Öl", "Überschrift: Übung. 1. Äpfel. 2. Öl.")]


@pytest.mark.parametrize("ein,aus", BEISPIELE)
def test_so_klingt_es_vorgelesen(ein, aus):
    assert voice.fuers_ohr(ein) == aus


def test_zu_langes_hoert_an_einem_satzende_auf():
    t = voice.fuers_ohr("Das ist ein ganzer Satz. " * 200, 1000)
    assert 900 < len(t) <= 1000 and t.endswith("Satz.")


def test_uebersicht_zeigt_nur_passende_stimmen(netz, monkeypatch):
    netz.keys = {"mistral": ["k"]}
    o = {x["id"]: x for x in voice.options()["tts"]}
    assert o["mistral"]["ready"] and o["mistral"]["voices"][0]["label"] == "Heidi" and not o["gemini"]["ready"] and not o["piper"]["ready"]
    monkeypatch.setitem(settings.data["voice"], "language", "en")
    assert voice.stimmen("mistral")[0]["label"] == "Sheila" and voice.stimmen("edge")[0].startswith("en-")
    assert speech.overview()["tts"][0]["label"] == "Mistral Voxtral"


# ------------------------------------------------------------------ Weckwort und „meinst du mich?“
@pytest.mark.parametrize("satz,ja,befehl", [("Flexano, wie wird das Wetter?", True, "wie wird das Wetter?"), ("Hey Flex Ano mach Musik an", True, "mach Musik an"),
                                            ("Flexana, stopp", True, "stopp"), ("Wie wird das Wetter?", False, ""), ("Das ist reflexanoartig", False, "")])
def test_weckwort(monkeypatch, satz, ja, befehl):
    monkeypatch.setitem(settings.data["voice"], "wake_words", ["Flexano"])
    monkeypatch.setitem(settings.data["voice"], "sensitivity", 0.5)
    assert voice.find_wake(satz) == (ja, befehl)


def test_empfindlichkeit_null_ist_nicht_mittel(monkeypatch):
    monkeypatch.setitem(settings.data["voice"], "wake_words", ["Flexano"])
    monkeypatch.setitem(settings.data["voice"], "sensitivity", 1)
    assert voice.find_wake("Flecksaro, hallo")[0]
    monkeypatch.setitem(settings.data["voice"], "sensitivity", 0)
    assert not voice.find_wake("Flecksaro, hallo")[0]


def test_war_ich_gemeint(monkeypatch):
    from flexano import modelle

    async def json_(models, s, u, emit, zweck, default):
        return {"an_mich": False, "grund": "redet mit Mama"}
    monkeypatch.setattr(modelle, "roles", lambda n: {"fast": ["x:y"]})
    monkeypatch.setattr(modelle, "ask_json", json_)
    lauf = lambda *a: asyncio.run(voice.addressed(*a))  # noqa: E731
    assert lauf("Stopp mal")["how"] == "stopp" and lauf("Flexano, lauter")["command"] == "lauter" and lauf("")["to_me"] is False
    assert lauf("es wird morgen sonnig und warm", "Also, es wird morgen sonnig und warm in Köln.")["how"] == "echo"
    assert lauf("Mama, wann gibt es Essen?")["to_me"] is False

    def nichts(n):
        raise providers.ProviderError("Noch kein Modell eingerichtet")
    monkeypatch.setattr(modelle, "roles", nichts)
    assert lauf("Und morgen?")["to_me"] is True


# ------------------------------------------------------------------ Stimmerkennung
def test_nur_auf_meine_stimme(monkeypatch, tmp_path):
    ich, du = [1.0, 0.0], [0.0, 1.0]
    monkeypatch.setattr(speaker, "PROFILE", tmp_path / "profil.json")
    monkeypatch.setattr(speaker, "ready", lambda: True)
    monkeypatch.setattr(hoeren.WER, "what", lambda: ["wer", "x"])
    monkeypatch.setattr(hoeren.WER, "ask", lambda op, a: {"zahlen": {b"ich": ich, b"du": du, b"kurz": None}[a]})
    monkeypatch.setitem(settings.data["voice"], "speaker_lock", True)
    monkeypatch.setitem(settings.data["voice"], "speaker_threshold", 0.5)
    pruef = lambda a: asyncio.run(speaker.check(a))  # noqa: E731
    assert pruef(b"du") == {"checked": False, "ok": True}  # noch nichts eingelernt
    with pytest.raises(Eingabefehler, match="Zu wenig"):
        asyncio.run(speaker.enroll([(b"ich", "a"), (b"kurz", "b")]))
    assert asyncio.run(speaker.enroll([(b"ich", "a"), (b"ich", "b")]))["quality"] == 1.0
    assert sys.platform == "win32" or (tmp_path / "profil.json").stat().st_mode & 0o077 == 0  # Stimmdaten gehen niemanden etwas an
    assert pruef(b"ich")["ok"] and not pruef(b"du")["ok"] and pruef(b"kurz")["ok"]
    monkeypatch.setattr(hoeren.WER, "what", lambda: None)
    with pytest.raises(RuntimeError, match="Paket"):  # lässt sie sich nicht ausführen, wird nicht einfach jeder durchgelassen
        pruef(b"du")
    speaker.forget()
    assert speaker.profile() is None


# ------------------------------------------------------------------ Installation
def test_stimme_herunterladen_ganz_oder_gar_nicht(netz, monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "PIPER_DIR", tmp_path)
    monkeypatch.setattr(voice, "INSTALL_STATE", {})
    netz.antworten = {".onnx.json": httpx.Response(200, content=b"{}"), ".onnx": httpx.Response(200, content=b"modell")}
    assert "Fertig" in asyncio.run(voice.install("piper_voice", "de_DE-kerstin-low")) and voice.INSTALL_STATE["piper_voice"] == "fertig"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["de_DE-kerstin-low.onnx", "de_DE-kerstin-low.onnx.json"]
    netz.antworten = {".onnx": httpx.Response(200, content=b"halb", headers={"content-length": "400"})}
    assert "Fehler" in asyncio.run(voice.install("piper_voice", "de_DE-karlsson-low")) and len(list(tmp_path.iterdir())) == 2
    assert "Fehler" in asyncio.run(voice.install("piper_voice", "../../boese")) and voice.INSTALL_STATE["piper_voice"].startswith("Fehler")
    with pytest.raises(Eingabefehler):
        asyncio.run(voice.install("rm -rf"))


def test_was_schon_da_ist_wird_nicht_neu_installiert(monkeypatch):
    monkeypatch.setattr(voice, "INSTALL_STATE", {})
    monkeypatch.setattr(hoeren, "python", lambda need="faster_whisper": "/usr/bin/python3")
    monkeypatch.setattr(hoeren, "model_dir", lambda: "/modell")

    async def nie(*a, **k):
        raise AssertionError("nichts installieren")
    monkeypatch.setattr(prozesse, "run", nie)
    assert asyncio.run(voice.install("faster_whisper")) == "Fertig installiert."


def test_wer_gleichzeitig_nach_einem_paket_fragt_bekommt_dieselbe_antwort(monkeypatch):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(hoeren, "_PY", {})
    monkeypatch.setattr(hoeren.importlib.util, "find_spec", lambda n: None)
    wie = {"code": 0}

    def lauf(*a, **k):
        time.sleep(.05)
        if wie["code"] is None:
            raise subprocess.TimeoutExpired("python3", 10)
        return subprocess.CompletedProcess(a, wie["code"])
    monkeypatch.setattr(hoeren.subprocess, "run", lauf)
    with ThreadPoolExecutor(6) as p:
        assert len(set(p.map(lambda _: hoeren.python("piper"), range(6)))) == 1 and hoeren.python("piper")
    wie["code"] = None
    assert hoeren.python("anderes") == "" and "anderes" not in hoeren._PY  # überlastet heißt nicht „nicht da“
    wie["code"] = 1
    assert hoeren.python("anderes") == "" and hoeren._PY["anderes"] == ""


# ------------------------------------------------------------------ … und einmal echt, wenn die Pakete auf diesem PC liegen
@pytest.mark.skipif(not (hoeren.ready() and hoeren.piper_voice() and hoeren.python("piper") == hoeren.python()), reason="keine Sprach-Pakete auf diesem PC")
def test_echt_sprechen_und_verstehen(monkeypatch):
    monkeypatch.setitem(settings.data["voice"], "language", "de")
    try:
        satz = "Morgen regnet es in Hamburg, nimm einen Schirm mit."
        data = hoeren.say(satz)
        gehoert = hoeren.verstehen(data)
        gleich = difflib.SequenceMatcher(None, satz.lower(), gehoert.lower()).ratio()  # Piper spricht jedes Mal etwas anders: einzelne Buchstaben dürfen abweichen
        assert data[:4] == b"RIFF" and gleich > .8 and hoeren.voice_secs(data) > 1, gehoert
        assert not hoeren.voice_secs(wav(1, wert=0)) and hoeren.VOICE.args == hoeren._stimme()
    finally:
        hoeren.EAR.close(), hoeren.PARAKEET.close(), hoeren.VOICE.close()
