"""Sprache für alle Wege (Dashboard, Telegram, Discord, Anrufe …): hören (Sprache → Text) und sprechen (Text → Stimme).

Flexano richtet das selbst ein – mit dem, was gerade da ist:
- bekannte Anbieter (Groq, OpenAI, Mistral, Gemini, ElevenLabs, Deepgram, Together, DeepInfra …),
- JEDER andere Anbieter mit OpenAI-kompatibler Schnittstelle (auch eigene oder lokale Server): Flexano schaut in dessen
  Modell-Liste nach Sprach-Modellen (whisper, transcribe, voxtral, tts, speech …) und nimmt sie automatisch dazu,
- auf diesem PC (hoeren.py): Spracherkennung und Piper-Stimme, ganz ohne Internet.
Fällt einer aus (Limit, Fehler, kein Key), springt automatisch der nächste ein.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import time
import wave
from pathlib import Path

import httpx

from . import ablage, hoeren, prozesse, providers
from .config import DATA, settings
from .fehler import swallowed
from .i18n import t as _t
from .providers import ProviderError

CACHE = DATA / "sprach_modelle.json"
COOLDOWN: dict[str, float] = {}
LAST: dict[str, str] = {}  # zuletzt erfolgreich (für die Anzeige)
_FUND: dict = {}           # gefundene Sprach-Modelle (steht auch in CACHE)

# Bekannte Anbieter → bestes Modell. (Anbieter-Name wie in Flexano; nur wenn ein Key da ist.)
STT_KNOWN = [("groq", "whisper-large-v3-turbo"), ("openai", "gpt-transcribe"), ("mistral", "voxtral-mini-transcribe-3"),
             ("deepinfra", "openai/whisper-large-v3-turbo"), ("together", "openai/whisper-large-v3"), ("fireworks", "whisper-v3")]
STT_WORDS = re.compile(r"whisper|transcri|voxtral(?!.*tts)|scribe|speech-to-text|stt|parakeet|canary", re.I)
TTS_WORDS = re.compile(r"(^|[-_/])tts|text-to-speech|speech(?!.*to-text)|kokoro|orpheus|playai|aura|sonic|piper", re.I)
FOREIGN = re.compile(r"english|arabic|chinese|japanese|korean|french|spanish|hindi|portuguese|russian|italian|turkish|dutch|saudi|[-_](en|zh|ja|ar|fr|es)([-_]|$)", re.I)
LANG_OK = {"de": r"german|deutsch|multilingual|[-_]de([-_]|$)", "en": r"english|multilingual|[-_]en([-_]|$)"}
SPEECH_ONLY = {"elevenlabs": "ElevenLabs", "deepgram": "Deepgram"}  # reine Sprach-Anbieter (nur Key, keine Chat-Modelle)
OPENAI_STIMME_BIS = 1799193600  # 6.1.2027: Danach gibt es bei OpenAI keine Stimmen mehr über diesen Weg
MAX_AUDIO = 24_000_000          # mehr nehmen Groq und OpenAI auf einmal nicht an
_PAUSE = {"limit": 60, "tag": 3600, "guthaben": 6 * 3600, "key": 3600, "weg": 86400, "stoerung": 60, "zeit": 120, "verbindung": 30}

# Was die Spracherkennung bei Stille oder Rauschen gern erfindet
GHOST = re.compile(r"^\W*untertitel(ung)?(\W*$|\s+(der amara|von|des (zdf|swr|wdr|ndr|br|mdr)|im auftrag|für funk)\b)|amara\.org|"
                   r"vielen dank für(s| das) zu(schauen|hören)|thanks? for watching|^\W*bis zum nächsten mal\W*$|"
                   r"abonnier(t|en) (den|meinen) kanal|^\W*(copyright\W+)?(wdr|swr|zdf|ndr|mdr|br|orf)(\W+20\d\d)?\W*$", re.I)


def ghost(text: str) -> bool:
    """Hat die Spracherkennung das nur erfunden (Stille, Rauschen)?"""
    t = (text or "").strip()
    return len(t) < 90 and bool(GHOST.search(t))


def sprache() -> str:
    return (settings.get("voice.language") or "de")[:2]


def nur_lokal() -> bool:
    return bool(settings.get("models.local_only"))


def key(p: str) -> str:
    """Der Key eines Sprach-Anbieters – fehlt er, eine Meldung, mit der man etwas anfangen kann."""
    keys = settings.api_keys(p)
    if not keys:
        name = SPEECH_ONLY.get(p) or (settings.providers().get(p) or {}).get("label", p)
        raise ProviderError(_t("Für {anbieter} fehlt der API-Key.", anbieter=name), kind="key")
    return keys[0]


def _keyed(p: str) -> bool:
    if p in SPEECH_ONLY:
        return bool(settings.api_keys(p))
    conf = settings.providers().get(p)
    return bool(conf) and conf.get("enabled", True) and (bool(settings.api_keys(p)) or bool(conf.get("no_key")))


# ------------------------------------------------------------------ Modell-Listen durchsuchen (einmal am Tag)
def _cache() -> dict:
    if not _FUND:
        _FUND.update({"stt": [], "tts": [], "ts": 0} | ablage.read_json(CACHE, {}, dict))
    return _FUND


async def discover(force: bool = False) -> dict:
    """Schaut bei allen eingerichteten Anbietern nach Sprach-Modellen."""
    if not force and time.time() - (_cache().get("ts") or 0) < 86400:
        return _cache()
    found: dict = {"stt": [], "tts": [], "ts": time.time()}
    provs, lang = settings.providers(), sprache()

    async def one(p):
        if provs[p].get("kind") != "openai" or not _keyed(p) or p in ("pollinations", "llm7", "openrouter", "nvidia", "huggingface"):
            return
        try:
            ids = await asyncio.wait_for(providers.list_models(p), 12)
        except (ProviderError, asyncio.TimeoutError):
            return
        for m in ids:
            if re.search(r"live|realtime|embed|vision", m, re.I):
                continue  # Live-Modelle brauchen eine andere Schnittstelle
            if STT_WORDS.search(m):
                found["stt"].append(f"{p}:{m}")
            elif TTS_WORDS.search(m) and p not in ("gemini", "openai", "mistral") and not (FOREIGN.search(m) and not re.search(LANG_OK.get(lang, "multilingual"), m, re.I)):
                found["tts"].append(f"{p}:{m}")  # Gemini, OpenAI und Mistral haben ihren eigenen Weg
    await asyncio.gather(*(one(p) for p in provs))
    _FUND.clear()
    _FUND.update(found)
    try:
        await asyncio.to_thread(ablage.write_json, CACHE, found)
    except OSError:
        swallowed()
    return found


# ------------------------------------------------------------------ Reihenfolge festlegen
def stt_chain() -> list[str]:
    """Alle Wege, Sprache zu verstehen – bester zuerst."""
    out = []
    own = settings.get("models.speech_to_text") or ""
    if nur_lokal() or settings.get("voice.stt") == "lokal":
        out.append("lokal")
    if own and own != "auto" and _keyed(own.split(":", 1)[0]):
        out.append(own)
    out += [f"{p}:{m}" for p, m in STT_KNOWN if _keyed(p)]
    if _keyed("elevenlabs"):
        out.append("elevenlabs:scribe_v3")
    if _keyed("deepgram"):
        out.append("deepgram:nova-3")
    out += [r for r in _cache().get("stt", []) if _keyed(r.split(":", 1)[0])]
    if _keyed("gemini"):
        out.append("gemini:" + _gemini_model())
    if hoeren.ready():
        out.append("lokal")
    if nur_lokal():
        out = [r for r in out if r == "lokal" or providers.is_local(r)]
    return list(dict.fromkeys(r for r in out if r != "lokal" or hoeren.ready()))


def tts_chain(preferred: str = "") -> list[str]:
    """Alle Wege zu sprechen – die eingestellte Stimme zuerst."""
    out = []
    pref = preferred or settings.get("voice.tts") or "browser"
    if pref != "browser":
        out.append(pref)  # Edge nur, wenn selbst ausgewählt (inoffizieller Dienst, nie automatisch)
    out += [p for p in ("gemini", "mistral", "openai", "elevenlabs", "deepgram") if _keyed(p) and bereit(p)]
    out += ["compat:" + r for r in _cache().get("tts", []) if _keyed(r.split(":", 1)[0])]
    if hoeren.piper_voice():
        out.append("piper")
    if nur_lokal():
        out = [e for e in out if e == "piper" or (e.startswith("compat:") and providers.is_local(e.split(":", 1)[1]))]
    return list(dict.fromkeys(out))


def bereit(engine: str) -> bool:
    """OpenAI schaltet seine Stimmen am 6.1.2027 ab; der Nachfolger spricht nur noch in Live-Gesprächen."""
    return engine != "openai" or time.time() < OPENAI_STIMME_BIS


def _gemini_model() -> str:
    for k in ("vision", "free_main", "free_fast"):
        for r in settings.get(f"models.{k}") or []:
            if r.startswith("gemini:"):
                return r.split(":", 1)[1]
    return "gemini-3.5-flash"


def _frei(ref: str) -> bool:
    return COOLDOWN.get(ref, 0) <= time.time()


def _pausieren(ref: str, e: Exception) -> None:
    art = getattr(e, "kind", "") or providers.fehlerart(str(e))
    if secs := _PAUSE.get(art):
        wait = getattr(e, "retry_in", None)
        COOLDOWN[ref] = time.time() + (min(wait, 86400) if wait and art in ("limit", "tag") else secs)


def _gut(r: httpx.Response) -> httpx.Response:
    if r.status_code != 200:
        raise ProviderError(f"{r.status_code}: {r.text[:300]}", retry_in=providers.wartezeit(r.text) or providers._kopf_wartezeit(r.headers))
    return r


# ------------------------------------------------------------------ Hören
async def transcribe(audio: bytes, filename: str = "sprache.webm") -> str:
    """Sprache → Text. Probiert der Reihe nach alle verfügbaren Wege. Erfundenes bei Stille („Untertitel der Amara.org-Community“) fällt weg."""
    chain = stt_chain()
    if not chain:
        raise RuntimeError(_t("Keine Spracherkennung verfügbar – trag z. B. einen Groq-, OpenAI- oder Gemini-Key ein oder installiere die lokale Erkennung."))
    if await _nur_geraeusch(audio):
        return ""
    if len(audio) > MAX_AUDIO:
        audio, filename = await _kleiner(audio, filename), "aufnahme.ogg"
    errs, empty = [], []
    for ref in sorted(chain, key=lambda r: not _frei(r))[:4]:
        try:
            text = (await _stt_one(ref, audio, filename) or "").strip()
        except Exception as e:
            errs.append(f"{ref}: {providers.grund(e)}")
            _pausieren(ref, e)
            continue
        if not text or ghost(text):  # nichts verstanden → zur Sicherheit noch den nächsten Weg fragen
            empty.append(ref)
            if len(empty) >= 2:
                return ""  # zwei sagen „nichts“ → da war wohl wirklich nichts
            continue
        for r in empty:  # dieser Weg hat versagt, obwohl gesprochen wurde → eine Weile hinten anstellen
            COOLDOWN[r] = time.time() + 3600
        LAST["stt"] = ref
        return text
    if empty:
        return ""
    raise RuntimeError(_t("Spracherkennung fehlgeschlagen –") + " " + " · ".join(errs[:4]))


async def _nur_geraeusch(audio: bytes) -> bool:
    """Klopfen, Rauschen, Tippen? Das prüft dieser PC in Millisekunden – dann geht nichts ins Internet, und kein Limit wird verbraucht."""
    if len(audio) > 1_000_000 or not audio.startswith(b"RIFF") or not hoeren.VOICE.what():
        return False
    try:
        return await asyncio.to_thread(hoeren.voice_secs, audio) < 0.1
    except Exception:
        swallowed()
        return False


async def _ffmpeg(audio: bytes, *args) -> bytes:
    """Ton umwandeln. Über Dateien: Manche Formate (mp4, m4a) lassen sich nicht aus einem Strom lesen."""
    import tempfile
    from .features import ffmpeg_exe
    with tempfile.TemporaryDirectory(prefix="flexano-ton-") as d:
        ein, aus = Path(d) / "ein", Path(d) / "aus"
        await asyncio.to_thread(ein.write_bytes, audio)
        r = await prozesse.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", ein, "-vn", "-ac", "1", *args, aus], timeout=300)
        if r.code or not aus.exists():
            raise RuntimeError(_t("Die Aufnahme ließ sich nicht lesen."))
        return await asyncio.to_thread(aus.read_bytes)


async def _kleiner(audio: bytes, filename: str) -> bytes:
    klein = await _ffmpeg(audio, "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", "-f", "ogg")
    if len(klein) > MAX_AUDIO:
        raise RuntimeError(_t("Die Aufnahme ist zu lang (höchstens etwa zwei Stunden)."))
    return klein


async def _stt_one(ref: str, audio: bytes, filename: str) -> str:
    if ref == "lokal":
        return await asyncio.to_thread(hoeren.verstehen, audio)
    p, model = ref.split(":", 1)
    model = model.removeprefix("models/")
    http, lang = providers.http(), sprache()
    if p == "elevenlabs":
        r = _gut(await http.post("https://api.elevenlabs.io/v1/speech-to-text", headers={"xi-api-key": key(p)}, files={"file": (filename, audio)},
                                 data={"model_id": model, "language_code": lang, "tag_audio_events": "false"}, timeout=120))
        return r.json().get("text", "")
    if p == "deepgram":
        r = _gut(await http.post("https://api.deepgram.com/v1/listen", params={"model": model, "language": lang, "smart_format": "true"},
                                 headers={"Authorization": f"Token {key(p)}", "Content-Type": "application/octet-stream"}, content=audio, timeout=120))
        return r.json()["results"]["channels"][0]["alternatives"][0]["transcript"]
    if p == "gemini":
        return await _stt_gemini(model, audio, filename)
    conf = providers.provider_conf(p)  # jeder OpenAI-kompatible Anbieter
    base = "https://audio-prod.us-virginia-1.direct.fireworks.ai/v1" if p == "fireworks" else conf["base_url"].rstrip("/")
    daten = {"model": model}
    if model != "gpt-transcribe":  # das erkennt die Sprache selbst und nimmt die alte Angabe nicht an
        daten["language"] = lang
    if "whisper" in model:
        daten["temperature"] = "0"
    r = _gut(await http.post(base + "/audio/transcriptions", headers={"Authorization": f"Bearer {conf['key']}"} if conf.get("key") else {},
                             files={"file": (filename, audio)}, data=daten, timeout=120))
    try:
        d = r.json()
        return d.get("text", "") if isinstance(d, dict) else str(d)
    except ValueError:
        return r.text


async def _stt_gemini(model: str, audio: bytes, filename: str) -> str:
    """Gemini hört direkt zu (Ton im Gespräch)."""
    art = {".wav": "wav", ".mp3": "mp3", ".ogg": "ogg", ".oga": "ogg", ".webm": "webm", ".flac": "flac", ".aac": "aac"}.get(Path(filename).suffix.lower())
    if not art or len(audio) > 14_000_000:  # höchstens 20 MB, und verpackt wird ein Drittel mehr daraus
        audio, art = await _ffmpeg(audio, "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", "-f", "ogg"), "ogg"
    teile = [{"text": "Schreib genau auf, was gesagt wird (wörtlich, ohne Kommentar). Wenn nichts gesagt wird, antworte leer."},
             {"inline_data": {"mime_type": f"audio/{art}", "data": base64.b64encode(audio).decode()}}]
    r = _gut(await providers.http().post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", headers={"x-goog-api-key": key("gemini")},
                                         json={"contents": [{"parts": teile}], "generationConfig": {"temperature": 0}}, timeout=120))
    parts = ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


# ------------------------------------------------------------------ Sprechen
async def speak(text: str, preferred: str = "") -> tuple[bytes, str]:
    """Text → Stimme (Audio-Bytes, MIME). Probiert der Reihe nach alle verfügbaren Stimmen."""
    from . import voice
    errs = []
    for eng in sorted(tts_chain(preferred), key=lambda e: not _frei("tts:" + e)):
        try:
            data, mime = await voice.tts(text, eng)
            if data:
                LAST["tts"] = eng
                return data, mime
        except Exception as e:
            errs.append(f"{eng}: {providers.grund(e)}")
            _pausieren("tts:" + eng, e)
    raise RuntimeError(_t("Keine Stimme verfügbar") + (" – " + " · ".join(errs[:4]) if errs else "."))


async def _tts_gemini(text: str, voice: str) -> tuple[bytes, str]:
    satz: dict = {"type": "text", "text": text}
    if stil := settings.get("voice.style"):
        satz["annotations"] = [{"type": "speech_metadata", "style": stil}]
    r = _gut(await providers.http().post("https://generativelanguage.googleapis.com/v1beta/interactions", headers={"x-goog-api-key": key("gemini")}, timeout=120,
                                         json={"model": settings.get("voice.gemini_model") or "gemini-3.8-flash-tts", "input": [{"type": "user_input", "content": [satz]}],
                                               "response_format": {"type": "audio"}, "generation_config": {"speech_config": [{"voice": voice or "Kore"}]}}))
    ton = [c for s in r.json().get("steps") or [] if s.get("type") == "model_output" for c in s.get("content") or [] if c.get("type") == "audio" and c.get("data")]
    if not ton:
        raise ProviderError("Leere Antwort", kind="stoerung")
    data, mime = base64.b64decode(ton[-1]["data"]), ton[-1].get("mime_type") or "audio/wav"
    if data[:4] != b"RIFF" and "l16" in mime.lower():  # rohe Zahlen ohne Kopf
        data = _wav([data], int((re.search(r"rate=(\d+)", mime) or [0, 24000])[1]))
    return data, "audio/wav"


async def _tts_openai(text: str, voice: str) -> tuple[bytes, str]:
    if not bereit("openai"):
        raise ProviderError(_t("OpenAI hat seine Stimmen abgeschaltet – nimm eine andere."), kind="weg")
    body = {"model": settings.get("voice.openai_model") or "gpt-4o-mini-tts", "voice": voice or "nova", "input": text, "response_format": "mp3"}
    if settings.get("voice.style"):
        body["instructions"] = settings.get("voice.style")  # z. B. „ruhig und freundlich sprechen“
    r = _gut(await providers.http().post("https://api.openai.com/v1/audio/speech", headers={"Authorization": f"Bearer {key('openai')}"}, json=body, timeout=120))
    return r.content, "audio/mpeg"


async def _tts_mistral(text: str, voice: str) -> tuple[bytes, str]:
    r = _gut(await providers.http().post("https://api.mistral.ai/v1/audio/speech", headers={"Authorization": f"Bearer {key('mistral')}"}, timeout=120,
                                         json={"model": "voxtral-mini-tts-3-0", "input": text, "voice_id": voice or "voice_481", "language": sprache(), "response_format": "mp3"}))
    return base64.b64decode(r.json()["audio_data"]), "audio/mpeg"


async def _tts_elevenlabs(text: str, voice: str) -> tuple[bytes, str]:
    if not voice:
        from .voice import elevenlabs_voices
        voice = (await elevenlabs_voices())[0]["id"]
    r = _gut(await providers.http().post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}", headers={"xi-api-key": key("elevenlabs")},
                                         json={"text": text, "model_id": "eleven_multilingual_v2"}, timeout=120))
    return r.content, "audio/mpeg"


async def _tts_deepgram(text: str, voice: str) -> tuple[bytes, str]:
    r = _gut(await providers.http().post("https://api.deepgram.com/v1/speak", params={"model": voice or "aura-2-julius-de"}, headers={"Authorization": f"Token {key('deepgram')}"},
                                         json={"text": text}, timeout=120))
    return r.content, r.headers.get("content-type", "audio/mpeg")


async def _tts_edge(text: str, voice: str) -> tuple[bytes, str]:
    try:
        import edge_tts
    except ImportError:
        raise ProviderError(_t("Die Edge-Stimmen sind nicht installiert."), kind="weg") from None
    out = bytearray()
    async for chunk in edge_tts.Communicate(text, voice or "de-DE-KatjaNeural", rate=settings.get("voice.rate") or "+0%").stream():
        if chunk["type"] == "audio":
            out += chunk["data"]
    return bytes(out), "audio/mpeg"


async def _tts_piper(text: str, voice: str) -> tuple[bytes, str]:
    return await asyncio.to_thread(hoeren.say, text, voice), "audio/wav"


async def _tts_compat(ref: str, text: str, voice: str) -> tuple[bytes, str]:
    """Jeder OpenAI-kompatible Anbieter mit einem Stimm-Modell"""
    p, model = ref.split(":", 1)
    conf, groq = providers.provider_conf(p), "orpheus" in ref  # das spricht nur WAV, hat eigene Stimmen und nimmt höchstens 200 Zeichen
    teile, mime = [], "audio/mpeg"
    for stueck in stuecke(text, 190) if groq else [text]:
        r = _gut(await providers.http().post(conf["base_url"].rstrip("/") + "/audio/speech", headers={"Authorization": f"Bearer {conf['key']}"} if conf.get("key") else {},
                                             json={"model": model, "input": stueck, "voice": voice or ("hannah" if groq else "alloy"), "response_format": "wav" if groq else "mp3"}, timeout=120))
        teile.append(r.content)
        mime = r.headers.get("content-type", "audio/mpeg")
    return verbinden(teile), mime


SPRECHER = {"gemini": _tts_gemini, "openai": _tts_openai, "mistral": _tts_mistral, "elevenlabs": _tts_elevenlabs, "deepgram": _tts_deepgram, "edge": _tts_edge, "piper": _tts_piper}
_HOECHSTENS = {"openai": 4000, "deepgram": 1900, "elevenlabs": 9000}  # Zeichen auf einmal


async def sprich(engine: str, text: str, voice: str = "") -> tuple[bytes, str]:
    """Mit genau dieser Stimme sprechen – Längeres in Stücken, wenn der Anbieter nicht alles auf einmal nimmt."""
    if engine.startswith("compat:"):
        return await _tts_compat(engine[7:], text, voice)
    mach = SPRECHER.get(engine)
    if not mach:
        raise RuntimeError(_t("Diese Stimme gibt es nicht."))
    teile = [await mach(s, voice) for s in stuecke(text, _HOECHSTENS.get(engine, 10**9))]
    return verbinden([d for d, _m in teile]), teile[0][1]


def stuecke(text: str, hoechstens: int) -> list[str]:
    """An Satzenden teilen, sonst an Kommas oder Leerzeichen."""
    out, rest = [], text.strip()
    while len(rest) > hoechstens:
        kopf = rest[:hoechstens + 1]
        i = max((m.end() for m in re.finditer(r"[.!?…:]\s", kopf)), default=0) or max((m.end() for m in re.finditer(r"[,;–]\s", kopf)), default=0) or kopf.rfind(" ") + 1 or hoechstens
        out.append(rest[:i].strip())
        rest = rest[i:].strip()
    return [*out, rest] if rest or not out else out


def _wav(teile: list[bytes], rate: int = 24000, kanaele: int = 1, breite: int = 2) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(kanaele)
        w.setsampwidth(breite)
        w.setframerate(rate)
        for t in teile:
            w.writeframes(t)
    return b.getvalue()


def verbinden(teile: list[bytes]) -> bytes:
    """Mehrere Tonstücke derselben Stimme hintereinander (MP3 lässt sich einfach aneinanderhängen, WAV nicht)."""
    if len(teile) < 2 or not all(t[:4] == b"RIFF" for t in teile):
        return b"".join(teile)
    roh = []
    for t in teile:
        with wave.open(io.BytesIO(t)) as w:
            form = (w.getframerate(), w.getnchannels(), w.getsampwidth())
            roh.append(w.readframes(w.getnframes()))
    return _wav(roh, *form)


async def to_ogg_opus(data: bytes) -> bytes:
    """Für Sprachnachrichten (Telegram & Co. wollen OGG/Opus)."""
    return await _ffmpeg(data, "-c:a", "libopus", "-b:a", "32k", "-f", "ogg")


def overview() -> dict:
    from .voice import TTS_LABEL
    labels = {k: v.split(" (")[0] for k, v in TTS_LABEL.items()} | {"lokal": _t("Auf diesem PC"), "piper": _t("Piper (auf diesem PC)")}

    def nice(r):
        return labels.get(r) or r.replace("compat:", "").replace("models/", "").replace(":", " · ")
    return {"stt": [{"ref": r, "label": nice(r)} for r in stt_chain()], "tts": [{"ref": r, "label": nice(r)} for r in tts_chain()],
            "last": LAST, "searched": _cache().get("ts") or None,
            "speech_only": {k: {"label": v, "set": bool(settings.api_keys(k))} for k, v in SPEECH_ONLY.items()}}
