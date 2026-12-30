"""Sprechen: welche Stimmen und Spracherkennungen es gibt, Weckwort, „war ich gemeint?“, Installation auf Wunsch.
Wie die einzelnen Anbieter angesprochen werden und wer bei einem Ausfall einspringt, steht in speech.py, das Rechnen auf diesem PC in hoeren.py."""
from __future__ import annotations

import asyncio
import difflib
import importlib.util
import os
import re
import sys
import time

import httpx

from . import ablage, hoeren, prozesse, providers, speech, store
from .config import DATA, settings
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t

GEMINI = ["Kore", "Puck", "Charon", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr", "Callirrhoe", "Autonoe", "Enceladus", "Iapetus", "Umbriel",
          "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima",
          "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat"]
OPENAI = ["marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse"]
# ElevenLabs: Die Liste wird live vom Konto geladen; das hier sind bekannte fertige (mehrsprachige) Stimmen als Rückfall
ELEVENLABS = [{"id": "21m00Tcm4TlvDq8ikWAM", "label": "Rachel"}, {"id": "pNInz6obpgDQGcFmaJgB", "label": "Adam"},
              {"id": "EXAVITQu4vr4xnSDxMaL", "label": "Bella"}, {"id": "ErXwobaYiN019PkySvjV", "label": "Antoni"},
              {"id": "TxGEqnHWrfWFTfGW9XjX", "label": "Josh"}, {"id": "onwK4e9ZLuTAKqWW03F9", "label": "Daniel"}]
JE_SPRACHE = {
    "de": {"edge": ["de-DE-KatjaNeural", "de-DE-ConradNeural", "de-DE-AmalaNeural", "de-DE-KillianNeural", "de-DE-SeraphinaMultilingualNeural",
                    "de-DE-FlorianMultilingualNeural", "de-AT-IngridNeural", "de-AT-JonasNeural", "de-CH-LeniNeural", "de-CH-JanNeural"],
           "mistral": [{"id": "voice_481", "label": "Heidi"}, {"id": "voice_3158", "label": "Jonas"}],
           "deepgram": ["aura-2-julius-de", "aura-2-viktoria-de", "aura-2-elara-de", "aura-2-aurelia-de", "aura-2-fabian-de", "aura-2-lara-de", "aura-2-kara-de"],
           "piper": ["de_DE-thorsten-medium", "de_DE-kerstin-low", "de_DE-eva_k-x_low", "de_DE-karlsson-low", "de_DE-thorsten_emotional-medium"]},
    "en": {"edge": ["en-US-AriaNeural", "en-US-JennyNeural", "en-US-GuyNeural", "en-GB-SoniaNeural", "en-GB-RyanNeural"],
           "mistral": [{"id": "voice_478", "label": "Sheila"}, {"id": "voice_3150", "label": "James"}, {"id": "voice_1787", "label": "Mary (UK)"}, {"id": "voice_1788", "label": "David (UK)"}],
           "deepgram": ["aura-2-thalia-en", "aura-2-andromeda-en", "aura-2-helena-en", "aura-2-apollo-en"],
           "piper": ["en_US-lessac-medium", "en_US-ryan-medium", "en_GB-alba-medium"]},
}
TTS_LABEL = {"edge": "Microsoft Edge (inoffiziell, nur privat)", "gemini": "Google Gemini (sehr natürlich)", "mistral": "Mistral Voxtral (natürlich)",
             "openai": "OpenAI / ChatGPT-Stimmen (nur noch bis 5. Januar 2027)", "elevenlabs": "ElevenLabs (sehr natürlich, viele Stimmen)", "deepgram": "Deepgram Aura",
             "piper": "Piper (komplett lokal, offline)", "browser": "Browser-Stimme (lokal, sofort)"}
STT_LABEL = {"cloud": "Im Internet (schnell, z. B. Groq Whisper)", "lokal": "Auf diesem PC (offline & privat)"}
PIPER_DIR = DATA / "voices" / "piper"
_PIPER_NAME = re.compile(r"[a-z]{2}_[A-Z]{2}-\w{1,40}-(x_low|low|medium|high)")


def voice_key(engine: str) -> str:
    """Einstellungs-Name für die gewählte Stimme eines Anbieters (ohne Punkte/Doppelpunkte)."""
    return "voice_" + re.sub(r"[^a-zA-Z0-9_]", "_", engine)


def stimmen(engine: str) -> list:
    """Welche Stimmen gibt es dort – passend zur eingestellten Sprache?"""
    fest = {"gemini": GEMINI, "openai": OPENAI, "elevenlabs": ELEVENLABS}.get(engine)
    if fest:
        return fest
    liste = list((JE_SPRACHE.get(speech.sprache()) or JE_SPRACHE["en"]).get(engine, []))
    if engine == "piper":  # was schon da ist, zuerst
        liste = list(dict.fromkeys([p.stem for p in hoeren.piper_voices()] + liste))
    return liste


_EL_CACHE: dict = {}


async def elevenlabs_voices() -> list:
    """Alle Stimmen aus deinem ElevenLabs-Konto (eigene + fertige)."""
    if not settings.api_keys("elevenlabs"):
        return ELEVENLABS
    if _EL_CACHE.get("ts", 0) > time.time() - 3600:
        return _EL_CACHE["list"]
    try:
        r = await providers.http().get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": speech.key("elevenlabs")}, timeout=20)
        lst = [{"id": v["voice_id"], "label": v.get("name", v["voice_id"]) + (" (" + _t("eigene") + ")" if v.get("category") == "cloned" else "")}
               for v in r.json().get("voices", [])]
        if lst:
            _EL_CACHE.update(ts=time.time(), list=lst)
            return lst
    except (httpx.HTTPError, ValueError, KeyError):
        swallowed()
    return ELEVENLABS


def installed() -> dict:
    """Was kann dieser PC selbst? (auch das, was schon im System liegt)"""
    return {"edge": bool(importlib.util.find_spec("edge_tts")), "faster_whisper": hoeren.ready(), "piper": bool(hoeren.python("piper")),
            "piper_voices": sorted({p.stem for p in hoeren.piper_voices(alle=True)})}


def options() -> dict:
    inst = installed()
    da = {"browser": True, "edge": inst["edge"], "piper": inst["piper"] and bool(inst["piper_voices"])}
    need = {"gemini": "Gemini-Key", "openai": "OpenAI-Key", "mistral": "Mistral-Key", "elevenlabs": "ElevenLabs-Key", "deepgram": "Deepgram-Key", "piper": _t("Installation (unten)")}
    tts = [{"id": k, "label": _t(label), "ready": da.get(k, bool(settings.api_keys(k)) and speech.bereit(k)), "voices": stimmen(k), "local": k in ("browser", "piper"), "key": voice_key(k),
            "need": need.get(k, ""), "free_text": k == "elevenlabs"} for k, label in TTS_LABEL.items() if speech.bereit(k)]
    for r in speech._cache().get("tts", []):  # automatisch gefundene Stimm-Modelle anderer Anbieter (jeder OpenAI-kompatible Anbieter)
        p, model = r.split(":", 1)
        prov = (settings.providers().get(p) or {}).get("label", p).split(" (")[0]
        tts.append({"id": "compat:" + r, "label": f"{prov}: {model.split('/')[-1]}", "ready": speech._keyed(p),
                    "voices": ["hannah", "diana", "autumn", "austin", "daniel", "troy"] if "orpheus" in r else ["alloy", "nova", "echo", "onyx"],
                    "key": voice_key("compat:" + r), "need": f"{prov}-Key", "free_text": True})
    tts.append({"id": "anthropic", "label": _t("Anthropic (Claude) – bietet keine Stimme an"), "ready": False, "voices": [], "key": "", "info": True,
                "need": _t("Claude kann denken, aber nicht sprechen – nimm eine andere Stimme dazu")})
    stt = [{"id": "cloud", "label": _t(STT_LABEL["cloud"]), "ready": any(r != "lokal" for r in speech.stt_chain()), "model": settings.get("models.speech_to_text")},
           {"id": "lokal", "label": _t(STT_LABEL["lokal"]), "ready": inst["faster_whisper"], "local": True}]
    return {"tts": tts, "stt": stt, "installed": inst, "settings": settings.get("voice") or {}}


# ------------------------------------------------------------------ Hören und sprechen
async def stt(audio: bytes, filename: str = "sprache.webm", engine: str = "") -> str:
    engine = "lokal" if settings.get("models.local_only") else engine or settings.get("voice.stt") or "cloud"
    if engine != "lokal":
        return await speech.transcribe(audio, filename)
    if not await asyncio.to_thread(hoeren.ready):  # „auf diesem PC“ heißt auch: nicht stillschweigend ins Internet
        raise RuntimeError(_t("Die Spracherkennung auf diesem PC ist nicht installiert (Sprechen → Einstellungen)."))
    text = await asyncio.to_thread(hoeren.verstehen, audio)
    return "" if speech.ghost(text) else text


async def tts(text: str, engine: str = "", voice: str = "") -> tuple[bytes, str]:
    """Mit einer bestimmten Stimme sprechen (ohne Ersatz, wenn sie ausfällt – den sucht speech.speak)."""
    engine = engine or settings.get("voice.tts") or "browser"
    if engine == "browser":
        raise RuntimeError(_t("Die Browser-Stimme spricht im Browser selbst."))
    if settings.get("models.local_only") and engine != "piper" and not (engine.startswith("compat:") and providers.is_local(engine[7:])):
        raise RuntimeError(_t("Nur-lokal ist an – bitte Browser- oder Piper-Stimme wählen."))
    text = fuers_ohr(text)
    if not text:
        raise RuntimeError(_t("Da ist nichts zum Vorlesen."))
    if engine == "piper":  # welche vorhandene Stimme am besten passt, weiß hoeren.piper_voice
        return await speech.sprich(engine, text, voice)
    voice = voice or settings.get(f"voice.{voice_key(engine)}") or ""
    if not voice and (liste := stimmen(engine)) and engine != "elevenlabs":
        voice = liste[0]["id"] if isinstance(liste[0], dict) else liste[0]
    return await speech.sprich(engine, text, voice)


def fuers_ohr(text: str, hoechstens: int = 3000) -> str:
    """So, wie man es vorlesen würde: ohne Zeichen, Bilder, lange Adressen und Emojis; Tabellen zeilenweise, mit einer Pause nach jeder Zeile."""
    t = re.sub(r"```.*?(?:```|$)", "\n" + _t("Den Code siehst du im Chat.") + "\n", text or "", flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://(?:www\.)?([\w-]+(?:\.[\w-]+)+)(?:[/?#:]\S*?)?(?=[.,;:!?)\]>\"“”]*(?:\s|$))", r"\1", t)
    t = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u2190-\u21FF\u2300-\u23FF]", "", t)
    zeilen = []
    for z in t.splitlines():
        z = z.strip()
        if re.fullmatch(r"[|\s:=_*\-]*", z):  # leer oder nur eine Trennlinie
            continue
        if z.startswith("|") or z.count("|") > 1:
            z = ", ".join(c.strip() for c in z.strip("|").split("|") if c.strip())
        z = re.sub(r"^(#{1,6}\s+|[-*+•]\s+|>\s?)+", "", z)
        z = re.sub(r" (?=[.,!?;:])", "", re.sub(r"\s+", " ", re.sub(r"_+", " ", re.sub(r"[*`~#]+", "", z)))).strip()
        if z:
            zeilen.append(z if z[-1] in ".!?:;,…" else z + ".")
    t = re.sub(r"\s+", " ", " ".join(zeilen)).strip()
    return speech.stuecke(t, hoechstens)[0]


# ------------------------------------------------------------------ Weckwort
def wake_names(alle: bool = True) -> list[str]:
    """Auf welche Namen hört Flexano? `alle`: auch, was die Spracherkennung gern daraus macht."""
    names = settings.get("voice.wake_words") or []
    if isinstance(names, str):
        names = names.split(",")
    base = settings.get("general.name") or "Flexano"
    namen = {n.strip().lower(): n.strip() for n in reversed([*names, base, *(("flexano", "flex ano", "flexanno") if alle else ())]) if n.strip()}
    return list(reversed(namen.values()))


def _norm(t: str) -> str:
    return re.sub(r"[^a-zäöüß0-9]", " ", t.lower())  # gleiche Länge wie das Original


def _befehl(rest: str) -> str:
    """Was nach dem Weckwort kommt – das Fragezeichen am Ende bleibt, es sagt dem Modell etwas."""
    rest = rest.lstrip(" ,.!?:;–-").rstrip()
    return rest if rest.endswith("?") else rest.rstrip(" ,.!:;–-")


def find_wake(text: str) -> tuple[bool, str]:
    """Kommt das Weckwort vor (auch ähnlich klingend)? Gibt (ja/nein, Befehl danach) zurück."""
    n = _norm(text)
    for w in sorted(wake_names(), key=len, reverse=True):
        letters = _norm(w).replace(" ", "")
        if not letters:
            continue
        m = re.search(r"(?<![a-zäöüß0-9])" + r"\s*".join(map(re.escape, letters)), n)
        if m:
            return True, _befehl(text[m.end():])
    # unscharf: eines der ersten Wörter klingt wie ein Weckwort („Jörvis“, „Flexplas“ …)
    words = [(mm.group(), mm.end()) for mm in re.finditer(r"[a-zäöüß0-9]+", n)][:5]
    sens = settings.get("voice.sensitivity")
    schwelle = 0.75 - 0.2 * float(0.5 if sens is None else sens)
    for i in range(len(words)):
        for j in (1, 2):
            if i + j > len(words):
                continue
            cand = "".join(x[0] for x in words[i:i + j])
            for w in wake_names():
                name = _norm(w).replace(" ", "")
                if abs(len(cand) - len(name)) <= 3 and difflib.SequenceMatcher(None, cand, name).ratio() >= schwelle:
                    return True, _befehl(text[words[i + j - 1][1]:])
    return False, ""


# ------------------------------------------------------------------ Installation auf Wunsch
INSTALL_STATE: dict = {}  # was → „läuft“, „fertig“ oder „Fehler: …“
_PAKET = {"edge": "edge-tts", "faster_whisper": "faster-whisper", "piper": "piper-tts"}
INSTALLIERBAR = (*_PAKET, "piper_voice")


async def _pip(*pakete: str) -> None:
    r = await prozesse.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", *pakete], timeout=1800, env=prozesse.umgebung())
    if r.code:
        raise RuntimeError(r.out.strip()[-300:] or _t("Das Herunterladen dauerte zu lange."))
    hoeren.neu_suchen()


async def install(what: str, voice: str = "") -> str:
    if what not in INSTALLIERBAR:
        raise Eingabefehler(_t("Das lässt sich hier nicht installieren."))
    if INSTALL_STATE.get(what) == "läuft":
        return _t("Wird schon installiert.")
    INSTALL_STATE[what] = "läuft"
    try:
        if what in _PAKET and not (hoeren.python(what) if what != "edge" else installed()["edge"]):
            await _pip(_PAKET[what])
        if what == "faster_whisper" and not hoeren.model_dir():  # Modell einmal laden (etwa 150 MB)
            name = settings.get("voice.local_stt_model") or "base"
            r = await prozesse.run([hoeren.python(), "-P", "-c", "import sys; from faster_whisper import WhisperModel; WhisperModel(sys.argv[1], device='cpu', compute_type='int8', download_root=sys.argv[2])",
                                    name if name in ("tiny", "base", "small") else "base", DATA / "voices" / "whisper"], timeout=1800, env=prozesse.umgebung())
            if r.code or not hoeren.model_dir():
                raise RuntimeError(r.out.strip()[-300:] or _t("Das Herunterladen dauerte zu lange."))
        if what == "piper_voice" or (what == "piper" and not hoeren.piper_voices()):
            await _piper_stimme(voice or stimmen("piper")[0])
        INSTALL_STATE[what] = "fertig"
        return _t("Fertig installiert.")
    except Exception as e:
        INSTALL_STATE[what] = _t("Fehler:") + " " + str(e)[:200]
        store.log(f"Installation {what}: {e}", "error")
        return INSTALL_STATE[what]


async def _piper_stimme(name: str) -> None:
    if not _PIPER_NAME.fullmatch(name):
        raise Eingabefehler(_t("Diese Stimme gibt es nicht."))
    land, sprecher, guete = name.split("-")
    base = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/{land.split('_')[0]}/{land}/{sprecher}/{guete}/{name}"
    for ext in (".onnx", ".onnx.json"):
        await laden(base + ext, PIPER_DIR / f"{name}{ext}")


async def laden(url: str, ziel) -> None:
    """Eine große Datei herunterladen: erst daneben, dann in einem Schritt an ihren Platz – eine halbe Datei sieht sonst aus wie eine ganze."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    halb = ziel.with_name(ziel.name + ".part")
    try:
        async with providers.http().stream("GET", url, timeout=httpx.Timeout(120, connect=15), follow_redirects=True) as r:
            if r.status_code != 200:
                raise RuntimeError(_t("{name} ließ sich nicht herunterladen (HTTP {code}).", name=ziel.name, code=r.status_code))
            soll = int(r.headers.get("content-length") or 0) if not r.headers.get("content-encoding") else 0
            with halb.open("wb") as f:
                async for stueck in r.aiter_bytes(1 << 18):
                    await asyncio.to_thread(f.write, stueck)
        if soll and halb.stat().st_size != soll:
            raise RuntimeError(_t("Die Verbindung brach ab."))
        ablage._patiently(os.replace, halb, ziel)
    finally:
        halb.unlink(missing_ok=True)


# ------------------------------------------------------------------ War ich gemeint? (beim Dazwischenreden)
STOP_RE = re.compile(r"^\s*(stopp|stop|halt|abbrechen|aufhören|hör auf|sei still|ruhe|lass es|vergiss es)\b", re.I)


async def addressed(text: str, said: str = "", question: str = "", working: bool = False) -> dict:
    """Prüft, ob ein dazwischen gesagter Satz an Flexano gerichtet ist – oder an jemand anderen im Raum."""
    text = (text or "").strip()
    if not text:
        return {"to_me": False, "how": "leer", "reason": _t("nichts verstanden")}
    wake, cmd = find_wake(text)
    if wake:
        return {"to_me": True, "how": "weckwort", "reason": _t("Weckwort gehört"), "command": cmd or text}
    if STOP_RE.search(text):
        return {"to_me": True, "how": "stopp", "reason": _t("Stopp-Wort"), "command": text}
    if said and difflib.SequenceMatcher(None, _norm(text), _norm(said), autojunk=False).find_longest_match().size >= max(12, len(_norm(text)) * 0.6):
        return {"to_me": False, "how": "echo", "reason": _t("war nur meine eigene Stimme (Echo)")}
    from . import modelle
    name = settings.get("general.name") or "Flexano"
    sicherheitshalber = {"an_mich": True, "grund": ""}
    sys_ = (f"Du bist der Zuhör-Filter des Sprachassistenten „{name}“. Das Mikrofon hört alles im Raum. Entscheide, ob der neue Satz "
            f"AN DEN ASSISTENTEN gerichtet ist (Ergänzung, Korrektur, Rückfrage oder neuer Auftrag) oder ob die Person mit jemand anderem redet, "
            f"telefoniert, mit sich selbst murmelt oder ob es Hintergrund ist (Fernseher, Radio). Im Zweifel, wenn der Satz gut zum Thema passt "
            f"oder wie ein Befehl an den Assistenten klingt: an_mich=true. Persönliche Anrede an andere Menschen (Namen, „Schatz“, „Mama“), "
            f"Smalltalk ohne Bezug, oder Sätze über den Assistenten in der dritten Person: an_mich=false.")
    usr = (f"Letzte Frage an den Assistenten: {question[:400] or '(keine)'}\n"
           f"Was der Assistent gerade {'bearbeitet' if working else 'sagt'}: {said[:400] or '(arbeitet noch)'}\n"
           f"Neuer Satz vom Mikrofon: {text[:400]}\n\n"
           'Antworte als JSON: {"an_mich": true oder false, "grund": "kurz"}')
    try:
        j = await asyncio.wait_for(modelle.ask_json(modelle.roles(0)["fast"], sys_, usr, _noemit, "zuhören", sicherheitshalber), 8)
    except (providers.ProviderError, asyncio.TimeoutError):  # lieber einmal zu viel reagieren, als einen Auftrag zu überhören
        j = sicherheitshalber
    return {"to_me": bool(j.get("an_mich", True)), "how": "ki", "reason": str(j.get("grund") or "")[:160], "command": text}


async def _noemit(ev):
    pass
