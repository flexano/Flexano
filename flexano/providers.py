"""Verbindung zu allen KI-Anbietern.

Ein einheitlicher Aufruf `chat(model_ref, messages, tools)` für alle Anbieter.
model_ref hat die Form "anbieter:modellname", z. B. "nvidia:nvidia/llama-3.3-nemotron-super-49b-v1.5".
Nachrichten sind intern im OpenAI-Format; für Claude wird umgewandelt.

Fehler werden hier verstanden (`fehlerart`, `wartezeit`) und gemerkt: PAUSEN sagt, welches Modell gerade nicht zu gebrauchen ist
und wie lange, STAND, was der Anbieter über seine Limits mitteilt. Ausweichen auf andere Modelle macht agent.py.
"""
from __future__ import annotations

import ast
import asyncio
import contextvars
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx

from . import ablage, kontext
from . import modellwechsel as mw
from .config import DATA, settings
from .fehler import swallowed
from .i18n import t as _t

# Die Bibliothek für Claude wird erst beim ersten Claude-Aufruf geladen: Sie allein braucht mehr als eine Sekunde.


# ------------------------------------------------------------------ Fehler verstehen
_ZEIT = re.compile(r"zeitüberschreitung|time[d ]?-?out|deadline exceeded", re.I)
_ZU_GROSS = re.compile(r"request too large|reduce (?:your|the) (?:message|prompt|input|length)|maximum context|context[_ ]length|context[_ ]window|"
                       r"(?:prompt|input|request) is too long|too many (?:input |prompt )?tokens in|payload too large", re.I)
_GUTHABEN = re.compile(r"insufficient[_ ](?:balance|credits?|funds|quota)|credit balance|(?:out of|no|not enough|more) credits|billing (?:hard )?limit|payment required", re.I)
_TAG = re.compile(r"per[- ]day|\b[TR]PD\b|daily|pro tag|tageslimit|tageskontingent|monthly|per month", re.I)
_LIMIT = re.compile(r"rate[- _]?limit|too many requests|quota|resource.?exhausted|per[- ]minute|\b[TR]PM\b|limit erreicht|am limit|concurren", re.I)
_KEY = re.compile(r"invalid.{0,12}(?:api|auth|access)?.{0,3}(?:key|token|credential)|(?:api|access)[ _-]?(?:key|token).{0,20}(?:not valid|invalid|expired|revoked|disabled|missing)|unauthori[sz]ed|authenticat|incorrect api key|key.{0,12}ungültig|permission denied", re.I)
_STOERUNG = re.compile(r"overloaded|überlastet|unavailable|internal (?:server )?error|bad gateway|gestört|no healthy upstream|provider returned error", re.I)
_NETZ = re.compile(r"verbindung fehlgeschlagen|nicht erreichbar|connection (?:error|refused|reset|closed)|disconnected|name or service|getaddrinfo|network is unreachable", re.I)

# Dauer in Texten: „try again in 14m24.5s“, „retry in 36.5s“, „in 450ms“, "retryDelay": "36s"
_DAUER = r"((?:\d+(?:\.\d+)?\s*(?:ms|milliseconds?|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![a-z])\s*)+)"
_WIEDER = re.compile(r"(?:try again|retry|available again|wait|resets?)\s*(?:in|after|for)?\s+(?:about\s+)?" + _DAUER, re.I)
_DELAY = re.compile(r"retry_?-?(?:delay|after)\W{1,5}" + _DAUER, re.I)
_TEIL = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|milli|h|m|s)", re.I)


def fehlerart(msg: str) -> str:
    """Warum hat es nicht geklappt?
    zeit · zu_gross (nur diese Anfrage) · guthaben · tag (Tageslimit) · limit (kurz) · weg (Modell gibt es nicht) · key · stoerung · verbindung · fehler"""
    m = (msg or "").strip()
    code = m[:3] if re.match(r"\d{3}\b", m) else ""
    if code in ("408", "504", "524") or _ZEIT.search(m):
        return "zeit"
    if code == "413" or (code in ("", "400", "422", "429") and _ZU_GROSS.search(m)):
        return "zu_gross"
    if code == "402" or _GUTHABEN.search(m):
        return "guthaben"
    if code == "429" or (code in ("", "400", "403", "503") and _LIMIT.search(m)):
        return "tag" if _TAG.search(m) else "limit"
    if mw.is_gone(m):
        return "weg"
    if code in ("401", "403") or (code in ("", "400") and _KEY.search(m)):
        return "key"
    if code[:1] == "5" or _STOERUNG.search(m):
        return "stoerung"
    if _NETZ.search(m):
        return "verbindung"
    return "fehler"


def dauer(text: str) -> float | None:
    """„1h2m3.5s“, „450ms“, „14m24s“ → Sekunden."""
    teile = _TEIL.findall(text or "")
    if not teile:
        return None
    return sum(float(n) * {"ms": .001, "milli": .001, "h": 3600, "m": 60, "s": 1}[e.lower()] for n, e in teile)


def wartezeit(msg: str) -> float | None:
    """Nach wie vielen Sekunden geht es laut Anbieter wieder? None = hat er nicht gesagt."""
    m = _WIEDER.search(msg or "") or _DELAY.search(msg or "")
    return dauer(m.group(1)) if m else None


def spanne(secs: float) -> str:
    """„14 Min.“, „3 Std.“ – für Meldungen."""
    return _t("{n} Std.", n=f"{secs / 3600:.0f}") if secs >= 5400 else _t("{n} Min.", n=max(1, int(secs // 60)))


def grund(e: Exception) -> str:
    """Kurzer Grund statt roher Fehlermeldung: „Limit“, „Tageslimit erreicht, etwas frei in 14 Min.“"""
    m = str(e)
    art = "zeit" if isinstance(e, asyncio.TimeoutError) else getattr(e, "kind", "") or fehlerart(m)
    wait = getattr(e, "retry_in", None) or wartezeit(m) or 0
    return {"zeit": _t("zu langsam"), "tag": _t("Tageslimit erreicht, etwas frei in {zeit}", zeit=spanne(wait)) if wait >= 60 else _t("Tageslimit erreicht"), "limit": _t("Limit"),
            "zu_gross": _t("Anfrage zu lang"), "guthaben": _t("Guthaben aufgebraucht"), "key": _t("Key abgelehnt"), "weg": _t("gibt es dort nicht mehr"),
            "verbindung": _t("keine Verbindung"), "stoerung": _t("Anbieter gestört") + (f" ({m[:3]})" if m[:3].isdigit() else "")}.get(art) or m.split(":", 1)[0][:40] or _t("Fehler")


def _kopf_wartezeit(headers) -> float | None:
    """Dasselbe aus den Kopfzeilen: Retry-After (Sekunden oder Datum), sonst der nächste Zeitpunkt aus X-RateLimit-Reset."""
    v = str(headers.get("retry-after") or "").strip()
    if v:
        try:
            return max(0.0, float(v))
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(v).timestamp() - time.time())
            except (ValueError, TypeError):
                return dauer(v)
    v = str(headers.get("x-ratelimit-reset") or "").strip()
    if v.isdigit():  # OpenRouter: Zeitpunkt in (Milli-)Sekunden
        t = int(v) / (1000 if len(v) > 11 else 1)
        if t > 1_000_000_000:
            return max(0.0, t - time.time())
    return None


class ProviderError(Exception):
    """Ein Anbieter hat nicht geantwortet. `kind` sagt warum (siehe `fehlerart`), `retry_in`, nach wie vielen Sekunden es laut Anbieter
    wieder geht (None = unbekannt)."""

    def __init__(self, msg: str, retryable: bool = False, tools_unsupported: bool = False, retry_in: float | None = None, kind: str = ""):
        super().__init__(msg)
        self.retryable = retryable
        self.tools_unsupported = tools_unsupported  # Werkzeuge gehen so nicht → als Text-JSON probieren
        self.for_good = False                       # … und zwar bei diesem Modell nie, nicht nur bei dieser Anfrage
        self.kind = kind or fehlerart(msg)
        self.retry_in = retry_in if retry_in is not None else wartezeit(msg)


@dataclass
class Reply:
    text: str = ""
    tool_calls: list = field(default_factory=list)  # [{"id","name","arguments":dict}]
    thinking: str = ""
    raw: list | None = None  # Claude: Original-Blöcke (müssen unverändert zurück)
    model: str = ""
    usage: dict = field(default_factory=dict)
    stop: str = ""
    switched: str = ""  # „Modell gewechselt: alt → neu“, wenn das gewünschte Modell nicht mehr existiert

    @property
    def cut(self) -> bool:
        """Mittendrin abgeschnitten, weil die erlaubte Länge aufgebraucht war?"""
        return self.stop in ("length", "max_tokens", "model_context_window_exceeded")


def split_ref(ref: str) -> tuple[str, str]:
    if ":" not in ref:
        raise ProviderError(f"Modell '{ref}' braucht die Form anbieter:modell")
    p, m = ref.split(":", 1)
    return p.strip(), m.strip()


EFFORT: contextvars.ContextVar = contextvars.ContextVar("flexano_effort", default="")  # wie gründlich nachgedacht wird (Stärke-Regler; „low“ spart Tokens)
FAST_FAIL: contextvars.ContextVar = contextvars.ContextVar("flexano_fast_fail", default=False)  # Gespräch: bei Limit sofort zum nächsten Modell, nicht warten
_usage_cb = None  # wird von store.py gesetzt


def set_usage_callback(cb):
    global _usage_cb
    _usage_cb = cb


_http: httpx.AsyncClient | None = None
_http_loop = None


def http() -> httpx.AsyncClient:
    """Die gemeinsame Verbindung für alle Web-Aufrufe (hält Verbindungen offen, das spart jedes Mal den Aufbau)."""
    global _http, _http_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = _http_loop
    if _http is None or _http.is_closed or (loop is not _http_loop and _http_loop is not None):  # an einen beendeten Ablauf gebunden → neu
        _http = httpx.AsyncClient(timeout=httpx.Timeout(settings.get("models.request_timeout", 90) or 90, connect=20), follow_redirects=True)
    _http_loop = loop
    return _http


LOCAL_PROVIDERS = {"ollama", "lmstudio", "llamacpp", "localai", "vllm", "jan", "koboldcpp"}


def is_local(ref: str) -> bool:
    """Läuft das Modell auf diesem PC? („ollama:…-cloud“ läuft bei Ollama im Internet)"""
    p = ref.split(":", 1)[0]
    if p in LOCAL_PROVIDERS:
        return not re.search(r"[:-]cloud$", ref)
    url = (settings.providers().get(p, {}) or {}).get("base_url", "")
    return any(h in url for h in ("://localhost", "://127.0.0.1", "://0.0.0.0", "://[::1]"))


def provider_conf(name: str) -> dict:
    provs = settings.providers()
    if name not in provs:
        raise ProviderError(f"Unbekannter Anbieter '{name}'")
    conf = provs[name]
    if not conf.get("enabled", True):
        raise ProviderError(f"Anbieter '{name}' ist ausgeschaltet")
    keys = settings.api_keys(name)
    if _KEYS.get(name) != keys:
        if name in _KEYS:
            key_changed(name)
        _KEYS[name] = keys
    if not keys and not conf.get("no_key"):
        raise ProviderError(f"Für '{conf['label']}' fehlt der API-Key (Dashboard → Modelle & Keys)", kind="key")
    return {**conf, "key": keys[0] if keys else "", "keys": keys}


_KEYS: dict[str, list] = {}  # zuletzt gesehene Keys: Ändert sie jemand (egal wo), sind alte Sperren hinfällig


# ------------------------------------------------------------------ Pausen: Was gerade nicht geht, nicht ständig neu versuchen
@dataclass
class Pause:
    until: float
    kind: str
    exact: bool = False  # hat der Anbieter selbst so gesagt – vorher zu fragen ist zwecklos
    times: int = 1       # wie oft hintereinander
    text: str = ""


PAUSEN: dict[str, Pause] = {}
_PAUSE = {"limit": 60, "tag": 3600, "guthaben": 6 * 3600, "key": 3600, "weg": 3600, "stoerung": 60, "zeit": 180, "verbindung": 15}


def pause(ref: str) -> Pause | None:
    """Ist das Modell gerade zu nichts zu gebrauchen? Dann warum und bis wann."""
    p = PAUSEN.get(ref)
    return p if p and p.until > time.time() else None


def _pausieren(ref: str, e: ProviderError) -> None:
    """Zu große oder falsche Anfragen sagen nichts über das Modell: Eine kleinere kann gleich danach klappen."""
    secs = _PAUSE.get(e.kind)
    if not secs:
        return
    old = PAUSEN.get(ref)
    times = old.times + 1 if old and old.kind == e.kind and old.until > time.time() - 600 else 1
    exact = e.retry_in is not None and e.kind in ("limit", "tag")
    if exact:
        secs = min(e.retry_in + 0.3, 86400)
    elif e.kind in ("stoerung", "zeit", "verbindung"):
        secs = min(secs * 2 ** (times - 1), 900)
    PAUSEN[ref] = Pause(time.time() + secs, e.kind, exact, times, str(e)[:300])


# ------------------------------------------------------------------ Was die Anbieter über ihre Limits sagen
GRENZEN_FILE = DATA / "modell-grenzen.json"
_GRENZE_VORGABE = {"groq": 8000}  # Gratis-Zugang: so viele Tokens pro Minute, also auch höchstens so viel auf einmal
STAND: dict[str, dict] = {}       # Modell → {"max": Tokens je Anfrage, "fenster": gilt das für Frage + Antwort?, "tag": …, "tag_rest": …, "tag_bis": …, "min_rest": …, "min_bis": …}
_stand_da = False
_LMSTUDIO: dict[str, float] = {}  # wann zuletzt gefragt wurde, mit wie viel Platz das Modell geladen ist


async def vorbereiten(ref: str) -> None:
    """Programme auf diesem PC kürzen zu lange Anfragen selbst, mittendrin und ohne etwas zu sagen. Darum vorher fragen, wie viel hineinpasst."""
    p, _, model = mw.current(ref).partition(":")
    if p == "ollama":
        from . import ollama
        await ollama.zeig(model)
    elif p == "lmstudio" and time.time() - _LMSTUDIO.get(model, 0) > 300:  # dort lässt sich das zwischendurch umstellen
        _LMSTUDIO[model] = time.time()
        from . import local
        if n := await local.lmstudio_fenster(model):
            _grenze_merken(f"{p}:{model}", n, fenster=True)


def _stand(ref: str) -> dict:
    global _stand_da
    if not _stand_da:
        _stand_da = True
        for k, v in ablage.read_json(GRENZEN_FILE, {}, dict).items():
            if isinstance(v, dict) and (v.get("ts", 0) > time.time() - 14 * 86400 or v.get("tag_bis", 0) > time.time()):
                STAND.setdefault(k, {}).update({x: v[x] for x in ("max", "ts", "fenster", *_TAGFELDER) if x in v})
    return STAND.setdefault(ref, {})


_TAGFELDER = ("tag", "tag_rest", "tag_ab", "tag_bis")
_gesichert = 0.0


def _stand_sichern() -> None:
    global _gesichert
    _gesichert = time.time()
    try:
        ablage.write_json(GRENZEN_FILE, {k: {x: v[x] for x in ("max", "ts", "fenster", *_TAGFELDER) if x in v} for k, v in STAND.items() if v.get("max") or v.get("tag")})
    except OSError:
        swallowed()


def _grenze_merken(ref: str, tokens: int, fenster: bool = False) -> None:
    s = _stand(ref)
    if s.get("fenster") and not fenster and s["max"] < tokens:
        return  # das Fenster des Modells ist kleiner als das Limit pro Minute: das kleinere zählt
    neu = s.get("max") != tokens
    s.update(max=tokens, ts=time.time(), fenster=fenster)
    if neu:
        _stand_sichern()


def grenze(ref: str) -> int:
    """Wie viele Tokens passen höchstens in eine Anfrage an dieses Modell? 0 = keine bekannte Grenze."""
    ref = mw.current(ref)
    if ref.startswith("ollama:"):
        from . import ollama
        return ollama.weite(ref.split(":", 1)[1])
    return int(_stand(ref).get("max") or _GRENZE_VORGABE.get(ref.split(":", 1)[0], 0))


def fenster(ref: str) -> bool:
    """Gilt die Grenze für Frage und Antwort zusammen (Kontext-Fenster des Modells) statt pro Minute?"""
    ref = mw.current(ref)
    return ref.startswith("ollama:") or bool(_stand(ref).get("fenster"))


def _kopfzeilen(ref: str, h) -> None:
    """Groq, Cerebras und andere schreiben in jede Antwort, was erlaubt und was noch frei ist."""
    def zahl(*names) -> int | None:
        for n in names:
            v = str(h.get(n) or "")
            if v.isdigit():
                return int(v)
        return None
    s = _stand(ref)
    if (n := zahl("x-ratelimit-limit-tokens", "x-ratelimit-limit-tokens-minute")) and n > 500:
        _grenze_merken(ref, n)
        rest = zahl("x-ratelimit-remaining-tokens", "x-ratelimit-remaining-tokens-minute")
        if rest is not None:
            s["min_rest"], s["min_bis"] = rest, time.time() + (dauer(str(h.get("x-ratelimit-reset-tokens") or "")) or 60)
    groq = ref.startswith("groq:")  # dort zählt „requests“ immer pro Tag, bei anderen meist pro Minute
    tag = zahl("x-ratelimit-limit-requests-day", *(("x-ratelimit-limit-requests",) if groq else ()))
    rest = zahl("x-ratelimit-remaining-requests-day", *(("x-ratelimit-remaining-requests",) if groq else ()))
    if tag and rest is not None:
        s.update(tag=tag, tag_rest=rest, tag_ab=time.time(), tag_bis=time.time() + (dauer(str(h.get("x-ratelimit-reset-requests") or "")) or 86400))
        if time.time() - _gesichert > 60:  # damit die Anzeige auch nach einem Neustart stimmt
            _stand_sichern()


def _grenze_aus_fehler(ref: str, msg: str) -> None:
    """„Limit 8000, Requested 9611“, „maximum context length is 8192 tokens“, „210000 tokens > 200000 maximum“ → merken."""
    minute = re.search(r"tokens per minute.{0,20}?limit\D{0,3}(\d{3,8})", msg, re.I | re.S)
    m = (minute or re.search(r"maximum context length (?:is|of) (\d{3,8})", msg, re.I)
         or re.search(r">\s*(\d{3,8}) maximum", msg, re.I) or re.search(r"context (?:window|length|size)\D{1,20}(\d{3,8})", msg, re.I))
    if m and 1000 <= int(m.group(1)) <= 5_000_000:
        _grenze_merken(ref, int(m.group(1)), fenster=not minute)


def sparen(ref: str) -> bool:
    """Hat das Modell ein Tageslimit? Dann nicht für Nebenaufgaben verbrauchen, solange es andere gibt."""
    return bool(_stand(mw.current(ref)).get("tag")) or ref.split(":", 1)[0] in ("groq", "openrouter", "gemini")


def knapp(ref: str, teil: float = .35) -> bool:
    """Gehen dem Modell heute bald die Anfragen aus (weniger als dieser Teil ist übrig)? Dann lieber für Wichtiges aufheben."""
    s = tagesstand(ref)
    return bool(s) and s["left"] < max(10, teil * s["limit"])


def tagesstand(ref: str) -> dict | None:
    """Wie viele Anfragen gerade noch gehen. Bei Groq füllt sich das Limit laufend nach (bei 100 am Tag alle 14 Minuten eine),
    bei anderen auf einen Schlag. Woran man das merkt: Bis alles wieder frei ist, dauert es genau so lange, wie Anfragen fehlen."""
    s, jetzt = _stand(mw.current(ref)), time.time()
    if not s.get("tag") or s.get("tag_bis", 0) <= jetzt:
        return None
    takt, frei = 86400 / s["tag"], s["tag_rest"]
    nach = abs(s["tag_bis"] - s.get("tag_ab", 0) - (s["tag"] - frei) * takt) < takt + 2
    if nach:
        frei = max(frei, s["tag"] - math.ceil((s["tag_bis"] - jetzt) / takt))
    return {"limit": s["tag"], "left": frei, "reset": s["tag_bis"], "takt": round(takt) if nach else 0}


def uebersicht() -> list[dict]:
    """Für die Anzeige: eingestellte Modelle, bei denen ein Tageslimit bekannt ist oder die gerade Pause haben."""
    m = settings.get("models") or {}
    refs = [r for k in ("free_main", "free_fast", "free_checker", "vision", "premium") for r in m.get(k) or []] + [r for l in (m.get("routes") or {}).values() for r in l or []]
    da = settings.providers()
    out = []
    for ref in dict.fromkeys(mw.current(r) for r in [*refs, *(r for r in STAND if STAND[r].get("tag"))]):
        if not da.get(ref.split(":", 1)[0], {}).get("has_key"):
            continue
        tag, p = tagesstand(ref), pause(ref)
        if tag or p:
            out.append({"ref": ref, "day": tag, "pause": {"until": p.until, "kind": p.kind} if p else None})
    return out


# ------------------------------------------------------------------ Key-Rotation
KEY_COOLDOWN: dict[tuple, float] = {}   # (anbieter, key-nummer) -> bis wann überspringen
KEY_ACTIVE: dict[str, int] = {}         # anbieter -> zuletzt erfolgreich benutzter Key
KEY_ONLY: contextvars.ContextVar = contextvars.ContextVar("flexano_key_only", default=None)  # nur diesen Key benutzen (zum Testen eines neuen)
_KEY_PAUSE = {"key": 6 * 3600, "guthaben": 3600, "tag": 3600, "limit": 120}


def keys_status() -> dict:
    now = time.time()
    out = {}
    for p in settings.providers():
        n = len(settings.api_keys(p))
        if n:
            out[p] = {"count": n, "active": KEY_ACTIVE.get(p, 0),
                      "paused": {i: int(KEY_COOLDOWN[(p, i)] - now) for i in range(n) if KEY_COOLDOWN.get((p, i), 0) > now}}
    return out


def key_changed(provider: str) -> None:
    """Neuer oder gelöschter Key: alles Gemerkte über die alten vergessen."""
    KEY_ACTIVE.pop(provider, None)
    for ref in [r for r in STAND if r.split(":", 1)[0] == provider]:  # die Restzahlen gehörten zum alten Key
        for x in _TAGFELDER:
            STAND[ref].pop(x, None)
    for k in [k for k in KEY_COOLDOWN if k[0] == provider]:
        KEY_COOLDOWN.pop(k, None)
    for ref in [r for r in PAUSEN if r.split(":", 1)[0] == provider]:
        PAUSEN.pop(ref, None)


# ------------------------------------------------------------------ Gedanken und Werkzeug-Befehle von der Antwort trennen
THINK_RE = re.compile(r"<think(?:ing)?>(.*?)</think(?:ing)?>", re.S)
_THINK_END = re.compile(r"</think(?:ing)?>")


def _strip_think(text: str) -> tuple[str, str]:
    text = text or ""
    thoughts = [m.strip() for m in THINK_RE.findall(text)]
    clean = THINK_RE.sub("", text)
    if m := _THINK_END.search(clean):  # manche Modelle schicken nur das Ende: Alles davor waren Gedanken
        thoughts.insert(0, clean[:m.start()].strip())
        clean = _THINK_END.sub("", clean[m.end():])
    if m := re.search(r"<think(?:ing)?>", clean):  # offen und nie beendet (abgeschnitten)
        thoughts.append(clean[m.end():].strip())
        clean = clean[:m.start()]
    return clean.strip(), "\n".join(t for t in thoughts if t).strip()


class Mitlesen:
    """Reicht beim Schreiben nur weiter, was für den Nutzer ist: keine <think>-Gedanken und keine Werkzeug-Befehle, die als Text kommen.
    `out(text)` bekommt neue Stücke, `out(None)` heißt: alles bisher Gezeigte war doch nicht für ihn."""
    START = ("<think>", "<thinking>", "</think>", "</thinking>", "```", "<tool_call", "<function=", "<|tool", "[TOOL_CALLS]")
    _BLOCK = re.compile(r"```(?:json|tool\w*)?\s*\{")                       # ```json { … – vielleicht ein Werkzeug-Befehl
    _BLOCK_BALD = re.compile(r"```(?:j|js|jso|json|t|to|too|tool\w*)?\s*$")  # könnte noch einer werden
    _BEFEHL = re.compile(r'"(?:tool|name|function|action)"\s*:')

    def __init__(self, out: Callable[[str | None], Awaitable[None]]):
        self.out, self.buf, self.mode, self.shown = out, "", "text", False

    async def _zeig(self, text: str) -> None:
        if text and (self.shown or text.strip()):
            self.shown = True
            await self.out(text)

    async def feed(self, piece: str) -> None:
        self.buf += piece
        while self.buf:
            if self.mode == "stumm":  # ab hier nur noch ein Werkzeug-Befehl
                self.buf = ""
                return
            if self.mode == "think":
                m = _THINK_END.search(self.buf)
                if not m:
                    self.buf = self.buf[-12:]
                    return
                self.buf, self.mode = self.buf[m.end():].lstrip(), "text"
                continue
            if self.mode == "block":  # erst am Ende weiß man, ob es ein Werkzeug-Befehl war
                end = self.buf.find("```", 3)
                if end < 0:
                    return
                block, self.buf, self.mode = self.buf[:end + 3], self.buf[end + 3:], "text"
                if not self._BEFEHL.search(block):
                    await self._zeig(block)
                continue
            if not self.shown and re.match(r"\s*\{", self.buf):
                self.mode = "stumm"
                continue
            hits = [(self.buf.find(x), x) for x in self.START if x in self.buf]
            if not hits:  # nichts Auffälliges: alles zeigen, bis auf ein Ende, das der Anfang einer Marke sein könnte
                keep = next((n for n in range(min(12, len(self.buf)), 0, -1) if any(x.startswith(self.buf[-n:]) for x in self.START)), 0)
                text, self.buf = self.buf[:len(self.buf) - keep], self.buf[len(self.buf) - keep:]
                await self._zeig(text)
                return
            i, x = min(hits)
            if x.startswith("</"):  # Gedanken ohne Anfang: Was schon zu sehen war, gehörte dazu
                if self.shown:
                    self.shown = False
                    await self.out(None)
                self.buf = self.buf[i + len(x):].lstrip()
                continue
            await self._zeig(self.buf[:i])
            self.buf = self.buf[i:]
            if x.startswith("<think"):
                self.buf, self.mode = self.buf[len(x):], "think"
            elif x != "```":
                self.mode = "stumm"
            elif self._BLOCK.match(self.buf):
                self.mode = "block"
            elif self._BLOCK_BALD.match(self.buf):
                return  # abwarten, was danach kommt
            else:  # gewöhnlicher Code
                await self._zeig(self.buf[:3])
                self.buf = self.buf[3:]

    async def ende(self) -> None:
        """Was am Schluss noch zurückgehalten wurde (z. B. ein einzelnes „<“)."""
        if self.mode == "text" or (self.mode == "block" and not self._BEFEHL.search(self.buf)):
            await self._zeig(self.buf)
        self.buf = ""


# ------------------------------------------------------------------ OpenAI-kompatibel
def _to_openai_messages(messages: list, flatten_tools: bool) -> list:
    out = []
    for m in messages:
        role = m["role"]
        if role == "tool":
            if flatten_tools:
                out.append({"role": "user", "content": f"[Ergebnis von Werkzeug {m.get('name', '')}]\n{m['content']}"})
            else:
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"] or "(leer)"})
        elif role == "assistant":
            msg = {"role": "assistant", "content": m.get("content") or ""}
            tcs = m.get("tool_calls") or []
            if tcs and flatten_tools:
                calls = "\n".join("```json\n" + json.dumps({"tool": t["name"], "args": t["arguments"]}, ensure_ascii=False) + "\n```" for t in tcs)
                msg["content"] = (msg["content"] + "\n" + calls).strip()
            elif tcs:
                msg["tool_calls"] = [{"id": t["id"], "type": "function",
                                      "function": {"name": t["name"], "arguments": json.dumps(t["arguments"], ensure_ascii=False)}}
                                     for t in tcs]
                if not msg["content"]:
                    msg["content"] = None
            out.append(msg)
        elif role == "user" and m.get("images"):
            parts = [{"type": "text", "text": m["content"] or "Was ist auf dem Bild?"}]
            for im in m["images"]:
                parts.append({"type": "image_url", "image_url": {"url": f"data:{im['mime']};base64,{im['data']}"}})
            out.append({"role": "user", "content": parts})
        else:
            out.append({"role": role, "content": m["content"]})
    # gleiche Rollen hintereinander zusammenführen (manche Anbieter mögen das nicht)
    merged = []
    for m in out:
        if merged and m["role"] in ("user", "system") and merged[-1]["role"] == m["role"] and isinstance(m["content"], str) and isinstance(merged[-1]["content"], str):
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append(m)
    return merged


_EIGEN: dict[str, dict] = {}    # was ein Modell nicht mag, einmal gelernt: {"ohne": {"temperature"}, "max_key": "max_completion_tokens", "max": 8192}
_NO_STREAM: set[str] = set()    # kommt mit stückweisen Antworten nicht zurecht
_NO_TOOLS = re.compile(
    r"\b(?:tools?|function|tool[- ](?:use|choice|call\w*)|function[- ]call\w*)\W{0,3}\s*(?:is|are)\s*(?:not|n't)\s+(?:\w+\s+)?(?:supported|enabled|available|allowed)"
    r"|\b(?:not|n't|cannot|can't)\s+(?:\w+\s+)?(?:support|use|accept|handle)\w*\s+(?:\w+\s+)?(?:tools?|function|tool[- ])"
    r"|no endpoints[^.]{0,40}tool|requires? --enable-auto-tool-choice|unsupported[^.]{0,20}\btools?\b", re.I)
_TOOL_KAPUTT = re.compile(r"tool_use_failed|failed_generation|failed to call a function|tool call validation|failed to parse tool|not in request\.tools", re.I)


def _anfrage(ref: str, model: str, messages: list, tools, temperature, max_tokens, stream: bool) -> dict:
    eig = _EIGEN.get(ref, {})
    ohne = eig.get("ohne", ())
    body = {"model": model, "messages": _to_openai_messages(messages, flatten_tools=not tools)}
    if tools:
        body["tools"] = [{"type": "function", "function": t} for t in tools]
        body["tool_choice"] = "auto"
    if temperature is not None and "temperature" not in ohne:
        body["temperature"] = temperature
    if max_tokens and "max_tokens" not in ohne:
        body[eig.get("max_key", "max_tokens")] = min(int(max_tokens), eig.get("max", 10**9))
    if (eff := EFFORT.get()) and "gpt-oss" in model and "reasoning_effort" not in ohne:
        body["reasoning_effort"] = {"xhigh": "high", "max": "high"}.get(eff, eff)  # mehr als „high“ kennen diese Modelle nicht
    if stream:
        body["stream"] = True
        if "stream_options" not in ohne:
            body["stream_options"] = {"include_usage": True}
    return body


def _anpassen(ref: str, body: dict, low: str) -> bool:
    """Lehnt der Anbieter eine Angabe ab, die nicht nötig ist? Dann weglassen und für die nächsten Male merken."""
    eig = _EIGEN.setdefault(ref, {"ohne": set()})
    for k in ("stream_options", "reasoning_effort", "temperature"):
        if k in body and k in low:
            body.pop(k)
            eig["ohne"].add(k)
            return True
    k = eig.get("max_key", "max_tokens")
    if k in body and ("max_tokens" in low or "max_completion_tokens" in low):
        m = re.search(r"(?:less than or equal to|at most|maximum(?: value)?(?: is| of)?|<=|up to|supports)\D{0,12}(\d{3,7})", low)
        if m and 0 < int(m.group(1)) < body[k]:
            body[k] = eig["max"] = int(m.group(1))
        elif k == "max_tokens":
            body["max_completion_tokens"] = body.pop("max_tokens")
            eig["max_key"] = "max_completion_tokens"
        else:
            body.pop(k)
            eig["ohne"].add("max_tokens")
        return True
    return False


async def _lesen(r: httpx.Response, on_text) -> dict:
    """Stückweise Antwort (SSE) zu derselben Form zusammensetzen, die auch am Stück kommt."""
    text, thoughts, calls, stop, usage = [], [], [], "", {}
    at: dict = {}  # Nummer des Aufrufs beim Anbieter → Stelle in calls
    seh = Mitlesen(on_text) if on_text else None
    async for line in r.aiter_lines():
        if not line.startswith("data:"):
            continue  # Leerzeilen und Lebenszeichen („: OPENROUTER PROCESSING“)
        chunk = line[5:].strip()
        if chunk == "[DONE]":
            break
        try:
            d = json.loads(chunk)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("error"):
            err = d["error"] if isinstance(d["error"], dict) else {"message": str(d["error"])}
            code = str(err.get("code") or "")
            raise ProviderError(f"{code + ': ' if code.isdigit() and len(code) == 3 else ''}{json.dumps(err, ensure_ascii=False)[:600]}", retryable=True)
        usage = d.get("usage") or (d.get("x_groq") or {}).get("usage") or usage
        for ch in d.get("choices") or []:
            delta = ch.get("delta") or ch.get("message") or {}
            if t := delta.get("content"):
                t = t if isinstance(t, str) else "".join(str(p.get("text") or "") for p in t if isinstance(p, dict))
                text.append(t)
                if seh:
                    await seh.feed(t)
            if t := delta.get("reasoning_content") or delta.get("reasoning"):
                thoughts.append(str(t))
            for tc in delta.get("tool_calls") or []:
                fn = tc.get("function") or {}
                i = tc.get("index")
                key = i if i is not None else (tc.get("id") or len(calls) - 1)
                pos = at.get(key)
                if pos is None or (fn.get("name") and tc.get("id") and calls[pos]["id"] and tc["id"] != calls[pos]["id"]):  # neuer Aufruf
                    calls.append({"id": tc.get("id") or "", "function": {"name": fn.get("name") or "", "arguments": ""}})
                    pos = at[key] = len(calls) - 1
                elif fn.get("name") and not calls[pos]["function"]["name"]:
                    calls[pos]["function"]["name"] = fn["name"]
                a = fn.get("arguments")
                if a:
                    calls[pos]["function"]["arguments"] += a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)
            stop = ch.get("finish_reason") or stop
    if seh:
        await seh.ende()
    msg = {"content": "".join(text), "reasoning": "".join(thoughts), "tool_calls": calls}
    return {"choices": [{"message": msg, "finish_reason": stop}], "usage": usage}


async def _senden(url: str, headers: dict, body: dict, timeout: httpx.Timeout, on_text) -> tuple[int, httpx.Headers, str, dict]:
    """Eine Anfrage → (Status, Kopfzeilen, Fehlertext, Antwort)."""
    if not body.get("stream"):
        r = await http().post(url, headers=headers, json=body, timeout=timeout)
        if r.status_code != 200:
            return r.status_code, r.headers, r.text[:4000], {}
        return 200, r.headers, "", _als_json(r.text)
    async with http().stream("POST", url, headers=headers, json=body, timeout=timeout) as r:
        if r.status_code != 200:
            await r.aread()
            return r.status_code, r.headers, r.text[:4000], {}
        if "event-stream" not in r.headers.get("content-type", "event-stream"):  # antwortet trotzdem am Stück
            await r.aread()
            return 200, r.headers, "", _als_json(r.text)
        return 200, r.headers, "", await _lesen(r, on_text)


def _als_json(text: str) -> dict:
    try:
        d = json.loads(text)
    except ValueError:
        raise ProviderError(f"Unlesbare Antwort vom Anbieter: {text.strip()[:200] or '(leer)'}", retryable=True, kind="stoerung") from None
    if not isinstance(d, dict):
        raise ProviderError(f"Unerwartete Antwort vom Anbieter: {str(d)[:200]}", retryable=True, kind="stoerung")
    if d.get("error") and not d.get("choices"):
        raise ProviderError(json.dumps(d["error"], ensure_ascii=False)[:600], retryable=True)
    return d


async def _openai_chat(conf, model, messages, tools, temperature, max_tokens, on_text=None, patience: float | None = None) -> Reply:
    ref = conf["ref"]
    url = conf["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if conf.get("key"):
        headers["Authorization"] = f"Bearer {conf['key']}"
    if "openrouter" in url:
        headers["HTTP-Referer"] = "http://localhost"
        headers["X-Title"] = "Flexano"
    limit = float(settings.get("models.request_timeout", 90) or 90)
    if is_local(ref):
        limit = max(limit, 600)  # auf dem eigenen PC darf es dauern: Allein das Lesen einer langen Anfrage kostet dort Minuten
    elif patience:
        limit = min(limit, patience)
    timeout = httpx.Timeout(limit, connect=min(10, limit))
    if fenster(ref):  # Frage und Antwort teilen sich den Platz: nicht mehr verlangen, als noch hineinpasst
        frage = kontext.gewicht(messages) + kontext.tokens(json.dumps(tools, ensure_ascii=False) if tools else "")
        max_tokens = max(256, min(int(max_tokens or 8192), int(grenze(ref) - 1.08 * frage - 60)))
    stream = bool(on_text) and ref not in _NO_STREAM
    body = _anfrage(ref, model, messages, tools, temperature, max_tokens, stream)
    tries = 0
    while True:
        try:
            status, head, txt, data = await _senden(url, headers, body, timeout, on_text)
        except httpx.ConnectTimeout:
            raise ProviderError("Verbindung fehlgeschlagen: Der Anbieter antwortet nicht", retryable=True, kind="verbindung") from None
        except httpx.TimeoutException:
            # Modell hängt (z. B. Warteschlange beim Gratis-Anbieter) → sofort zum nächsten Modell
            raise ProviderError(f"Zeitüberschreitung nach {limit:.0f} s (Modell überlastet)", retryable=True, kind="zeit") from None
        except httpx.HTTPError as e:
            tries += 1
            if tries < 2 and not isinstance(e, httpx.ConnectError):  # abgerissen: einmal gleich nochmal
                if on_text:
                    await on_text(None)
                await asyncio.sleep(0.5)
                continue
            raise ProviderError(f"Verbindung fehlgeschlagen: {str(e) or type(e).__name__}", retryable=True, kind="verbindung") from e
        _kopfzeilen(ref, head)
        if status == 200:
            rep = _antwort(data, model)
            if stream and not rep.text and not rep.tool_calls and not rep.thinking and ref not in _NO_STREAM:
                _NO_STREAM.add(ref)  # leer: Manche Dienste können stückweise nicht zusammen mit Werkzeugen
                stream = False
                body = _anfrage(ref, model, messages, tools, temperature, max_tokens, False)
                continue
            return rep
        low = txt.lower()
        if status == 400 and tries < 6 and _anpassen(ref, body, low):
            tries += 1
            continue
        msg = f"{status}: {txt[:600]}"
        if status in (400, 404, 422) and tools and _TOOL_KAPUTT.search(txt):
            # Das Modell wollte ein Werkzeug benutzen, nur in falscher Form (oder eins, das nicht dabei war). Was es geschrieben hat, steht im Fehler.
            wanted = _versucht(txt)
            if wanted:
                return Reply(text=wanted, model=model, stop="tool_use_failed")
            e = ProviderError(f"Werkzeug-Aufruf misslungen: {txt[:300]}", retryable=True, tools_unsupported=True, kind="fehler")
            raise e
        if status in (400, 404, 422) and tools and ("tool" in low or "function" in low) and not (status == 404 and mw.GONE.search(txt)):
            e = ProviderError(f"Modell kann keine Werkzeuge: {txt[:300]}", tools_unsupported=True, kind="fehler")
            e.for_good = bool(_NO_TOOLS.search(txt))
            raise e
        e = ProviderError(msg, retryable=status in (401, 402, 403, 404, 408, 413, 429) or status >= 500, retry_in=wartezeit(txt) or _kopf_wartezeit(head))
        if e.kind == "zu_gross":
            _grenze_aus_fehler(ref, txt)
        short = e.kind == "stoerung" or (e.kind == "limit" and (e.retry_in or 9) <= 2.5)
        if short and tries < 1 and not FAST_FAIL.get():  # gleich wieder frei oder nur ein Schluckauf
            tries += 1
            await asyncio.sleep((e.retry_in or 1.5) + 0.2 if e.kind == "limit" else 1.5)
            continue
        raise e


def _versucht(txt: str) -> str:
    """Aus der Fehlermeldung holen, was das Modell eigentlich schreiben wollte (Groq: failed_generation)."""
    try:
        err = json.loads(txt).get("error") or {}
        return str(err.get("failed_generation") or "").strip()
    except (ValueError, AttributeError):
        m = re.search(r'"failed_generation"\s*:\s*("(?:[^"\\]|\\.)*")', txt)
        try:
            return json.loads(m.group(1)).strip() if m else ""
        except ValueError:
            return ""


def _antwort(data: dict, model: str) -> Reply:
    if not data.get("choices"):
        raise ProviderError(f"Leere Antwort: {str(data)[:300]}", retryable=True, kind="stoerung")
    ch = data["choices"][0] or {}
    msg = ch.get("message") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):  # manche schicken Teile statt Text
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    text, thoughts = _strip_think(str(content))
    thoughts = str(msg.get("reasoning_content") or msg.get("reasoning") or "") + thoughts
    calls = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        args = fn.get("arguments") or "{}"
        if isinstance(args, str):
            fixed = repair_json(args)
            args = fixed if isinstance(fixed, dict) else {"_raw": args}
        calls.append({"id": tc.get("id") or f"call_{int(time.time() * 1000)}_{i}", "name": fn.get("name") or "", "arguments": args if isinstance(args, dict) else {"_raw": str(args)}})
    u = data.get("usage") or {}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return Reply(text=text, tool_calls=calls, thinking=thoughts.strip(), model=model,
                 usage={"in": u.get("prompt_tokens") or 0, "out": u.get("completion_tokens") or 0, "cached": cached},
                 stop=ch.get("finish_reason") or "")


# ------------------------------------------------------------------ Claude (Anthropic SDK)
_anthropic_clients: dict = {}
# Bei diesen Modellen leitet die API eine abgelehnte Anfrage selbst an ein passendes anderes Modell weiter
FALLBACK_MODELS = ("claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1", "claude-mythos-5-1", "claude-fable-5",
                   "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_DENK_BLOECKE = ("thinking", "redacted_thinking", "connector_text")


def _anthropic_client(key: str, base_url: str):
    import anthropic
    k = (key, base_url)
    if k not in _anthropic_clients:
        _anthropic_clients[k] = anthropic.AsyncAnthropic(api_key=key, base_url=base_url or None, max_retries=1)
    return _anthropic_clients[k]


def _to_anthropic(messages: list, model: str, replay: bool = True) -> tuple[list, list]:
    """→ (Anweisung in Blöcken, Nachrichten). replay=False: Denk-Blöcke weglassen – sie gelten nur, solange davor nichts geändert wurde."""
    system: list = []
    for m in messages:
        if m["role"] != "system" or not m["content"]:
            continue
        fest = int(m.get("stable") or 0)  # so viele Zeichen am Anfang bleiben von Frage zu Frage gleich → zwischenspeichern
        if 0 < fest < len(m["content"]):
            system.append({"type": "text", "text": m["content"][:fest], "cache_control": {"type": "ephemeral"}})
            system.append({"type": "text", "text": m["content"][fest:]})
        else:
            system.append({"type": "text", "text": m["content"]})
    out: list = []

    def push(role, blocks):
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        r = m["role"]
        if r == "system":
            continue
        if r == "user":
            blocks = [{"type": "image", "source": {"type": "base64", "media_type": im["mime"], "data": im["data"]}}
                      for im in (m.get("images") or [])]
            push("user", blocks + [{"type": "text", "text": m["content"] or "(leer)"}])
        elif r == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"] or "(leer)",
                           **({"is_error": True} if m.get("is_error") else {})}])
        elif r == "assistant":
            if replay and m.get("raw") and m.get("raw_model") == model:
                push("assistant", m["raw"])  # unverändert zurückgeben (Denk-Blöcke!)
            else:
                blocks = []
                if (m.get("content") or "").strip():
                    blocks.append({"type": "text", "text": m["content"]})
                for t in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": t["id"], "name": t["name"], "input": t["arguments"]})
                if blocks:
                    push("assistant", blocks)
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(Start)"}]})
    return system, out


def _claude_fehler(e) -> ProviderError:
    """Fehler der Bibliothek in unsere Form bringen."""
    import anthropic
    if isinstance(e, anthropic.APITimeoutError):
        return ProviderError("Zeitüberschreitung bei Claude", retryable=True, kind="zeit")
    if isinstance(e, anthropic.APIConnectionError):
        return ProviderError(f"Claude nicht erreichbar: {e}", retryable=True, kind="verbindung")
    text = getattr(e, "message", "") or str(e)
    status = getattr(e, "status_code", 0) or 0
    head = getattr(getattr(e, "response", None), "headers", None) or {}
    if isinstance(e, anthropic.AuthenticationError):
        return ProviderError(f"Claude-Key ungültig: {text}", retryable=True, kind="key")
    if isinstance(e, anthropic.PermissionDeniedError):
        return ProviderError(f"Claude: Der Key darf das nicht: {text}", retryable=True, kind="key")
    if isinstance(e, anthropic.NotFoundError):
        return ProviderError(f"404: Claude-Modell nicht gefunden: {text}", retryable=True, kind="weg")
    if isinstance(e, anthropic.RateLimitError):
        return ProviderError(f"Claude-Limit erreicht: {text}", retryable=True, kind="tag" if _TAG.search(text) else "limit", retry_in=_kopf_wartezeit(head))
    if isinstance(e, anthropic.BadRequestError):
        kind = fehlerart("400: " + text)
        return ProviderError(f"Claude: {text}", retryable=kind != "fehler", kind=kind)
    kind = "stoerung" if status >= 500 or status in (0, 200) else fehlerart(f"{status}: {text}")  # 200: Fehler mitten in der Antwort
    return ProviderError(f"Claude {status or ''}: {text}".replace(" :", ":"), retryable=True, kind=kind, retry_in=_kopf_wartezeit(head))


async def _anthropic_chat(conf, model, messages, tools, max_tokens, on_text=None, nur_text: bool = False) -> Reply:
    import anthropic
    client = _anthropic_client(conf["key"], conf.get("base_url"))
    ref = conf["ref"]
    ohne = _EIGEN.setdefault(ref, {"ohne": set()})["ohne"]
    direkt = "api.anthropic.com" in (conf.get("base_url") or "api.anthropic.com")  # Zwischenstationen kennen nicht jede Angabe
    replay = any(m.get("raw") for m in messages)
    if FAST_FAIL.get():
        client = client.with_options(max_retries=0)
    for attempt in range(5):
        system, msgs = _to_anthropic(messages, model, replay)
        kw: dict = {"model": model, "max_tokens": max(max_tokens or 16000, 16000), "messages": msgs}  # das Nachdenken zählt mit
        if system:
            kw["system"] = system
        if tools:
            kw["tools"] = [{"name": t["name"], "description": t.get("description", ""), "input_schema": t["parameters"],
                            **({"eager_input_streaming": True} if direkt and "eager" not in ohne else {})} for t in tools]
            if nur_text:  # die Werkzeuge bleiben beschrieben (sonst gälte der Verlauf nicht mehr), benutzt werden darf keins
                kw["tool_choice"] = {"type": "none"}
        if direkt:
            kw["cache_control"] = {"type": "ephemeral"}  # bei jeder Werkzeug-Runde kommt der ganze Verlauf erneut: der Anfang kostet dann nur noch einen Bruchteil
        effort = EFFORT.get() or settings.get("models.anthropic_effort", "medium")
        if effort and "effort" not in ohne:
            kw["output_config"] = {"effort": effort}
        umleiten = direkt and model in FALLBACK_MODELS and "fallbacks" not in ohne
        api = client.beta.messages if umleiten else client.messages
        if umleiten:
            kw.update(fallbacks="default", betas=[_FALLBACK_BETA])
        try:
            async with api.stream(**kw) as s:
                if on_text:
                    async for t in s.text_stream:
                        await on_text(t)
                resp = await s.get_final_message()
            break
        except anthropic.BadRequestError as e:
            low = str(e.message).lower()
            if on_text:
                await on_text(None)
            if replay and ("thinking" in low or "signature" in low or "different conversation" in low or "fallback" in low):
                replay = False  # der Verlauf wurde gekürzt oder der Key gewechselt: ohne die alten Gedanken weiter
            elif "output_config" in kw and ("effort" in low or "output_config" in low):
                ohne.add("effort")
            elif umleiten and ("fallback" in low or "beta" in low):
                ohne.add("fallbacks")
            elif tools and "eager" in low:
                ohne.add("eager")
            else:
                raise _claude_fehler(e) from e
        except ValueError as e:  # Werkzeug-Eingabe war kein JSON – die Anfrage noch einmal stellen
            if on_text:
                await on_text(None)
            if attempt >= 2:
                raise ProviderError(f"Claude hat einen unlesbaren Werkzeug-Aufruf geschickt: {e}", retryable=True, kind="fehler") from e
        except anthropic.APIError as e:
            raise _claude_fehler(e) from e
    else:
        raise ProviderError("Claude hat die Anfrage mehrfach abgelehnt", retryable=True, kind="fehler")

    blocks = [b.to_dict(mode="json") for b in resp.content]
    # Hat unterwegs ein anderes Modell übernommen? Dann gelten Gedanken und Werkzeug-Aufrufe des ersten nicht mehr.
    cut = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    raw = [b for i, b in enumerate(blocks) if i > cut or b.get("type") not in ("tool_use", *_DENK_BLOECKE)]
    text = "\n".join(b["text"] for b in raw if b.get("type") == "text").strip()
    thinking = "\n".join(b.get("thinking") or "" for b in raw if b.get("type") == "thinking").strip()
    calls = [{"id": b["id"], "name": b["name"], "arguments": dict(b.get("input") or {})} for b in raw if b.get("type") == "tool_use"]
    stop = resp.stop_reason or ""
    if stop == "refusal":
        text, calls, raw = "(Claude hat diese Anfrage abgelehnt.)", [], None
    u = resp.usage
    read, write = getattr(u, "cache_read_input_tokens", 0) or 0, getattr(u, "cache_creation_input_tokens", 0) or 0
    # Für den Budget-Wächter in volle Tokens umgerechnet: Gespeichertes lesen kostet ein Zehntel oder weniger, Speichern ein Viertel mehr
    return Reply(text=text, tool_calls=calls, thinking=thinking, raw=raw, model=resp.model or model,
                 usage={"in": round(u.input_tokens + 0.1 * read + 1.25 * write), "out": u.output_tokens, "cached": read}, stop=stop)


# ------------------------------------------------------------------ Öffentliche Funktionen
async def chat(ref: str, messages: list, tools: list | None = None, temperature: float | None = None,
               max_tokens: int | None = None, *, on_text: Callable[[str | None], Awaitable[None]] | None = None,
               patience: float | None = None, nur_text: bool = False) -> Reply:
    """Ein Aufruf. Meldet der Anbieter, dass es das Modell nicht gibt, sucht modellwechsel.py Ersatz und macht damit weiter.
    on_text(stück): bekommt die Antwort schon beim Schreiben (None = das bisher Gezeigte verwerfen).
    patience: so viele Sekunden höchstens auf ein Lebenszeichen warten (wenn es andere Modelle gibt).
    nur_text: jetzt kein Werkzeug mehr benutzen, nur noch antworten."""
    asked = ref
    ref = mw.current(ref)
    extra = {k: v for k, v in (("on_text", on_text), ("patience", patience), ("nur_text", nur_text)) if v}
    try:
        rep = await _chat_once(ref, messages, tools, temperature, max_tokens, **extra)
    except ProviderError as e:
        if mw.BUSY.get() or e.tools_unsupported or not mw.is_gone(str(e)):
            raise

        async def call(other: str) -> Reply:
            return await _chat_once(other, messages, tools, temperature, max_tokens, **extra)
        call.vision = any(isinstance(m, dict) and m.get("images") for m in messages)
        rep, new = await mw.recover(ref, e, call)
        rep.switched = f"Modell gewechselt: {mw.short(asked)} → {mw.short(new)}"
        rep.model = new
    return rep


async def _chat_once(ref: str, messages: list, tools: list | None = None, temperature: float | None = None,
                     max_tokens: int | None = None, on_text=None, patience: float | None = None, nur_text: bool = False) -> Reply:
    pname, model = split_ref(ref)
    conf = provider_conf(pname)
    max_tokens = max_tokens or settings.get("models.max_tokens", 8192)
    t0 = time.time()
    keys = conf["keys"] or [""]
    now = time.time()
    # Erst der zuletzt funktionierende Key, dann die anderen; pausierte Keys ganz hinten
    start = KEY_ACTIVE.get(pname, 0) % len(keys)
    order = [(start + i) % len(keys) for i in range(len(keys))]
    order.sort(key=lambda i: KEY_COOLDOWN.get((pname, i), 0) > now)
    if (only := KEY_ONLY.get()) is not None and only < len(keys):
        order = [only]
    last_err = None
    for idx in order:
        c = {**conf, "key": keys[idx], "ref": ref}
        try:
            if c["kind"] == "anthropic":
                rep = await _anthropic_chat(c, model, messages, tools, max_tokens, on_text, nur_text)
            elif pname == "ollama":
                from . import ollama
                rep = await ollama.chat(c, model, messages, None if nur_text else tools, temperature, max_tokens, on_text)
            else:
                rep = await _openai_chat(c, model, messages, None if nur_text else tools, temperature, max_tokens, on_text, patience)
        except ProviderError as e:
            _record(ref, 0, 0, time.time() - t0, idx + 1, False, e.kind)
            last_err = e
            if len(order) < 2 or e.kind not in _KEY_PAUSE:
                break
            KEY_COOLDOWN[(pname, idx)] = time.time() + (e.retry_in if e.retry_in is not None and e.kind in ("limit", "tag") else _KEY_PAUSE[e.kind])
            if on_text:
                await on_text(None)
            continue
        if KEY_ACTIVE.get(pname, 0) != idx and len(keys) > 1:
            from . import store
            store.log(f"{conf['label']}: arbeite jetzt mit Key Nr. {idx + 1}")
        KEY_ACTIVE[pname] = idx
        KEY_COOLDOWN.pop((pname, idx), None)
        PAUSEN.pop(ref, None)
        rep.model = ref
        _record(ref, rep.usage.get("in", 0), rep.usage.get("out", 0), time.time() - t0, idx + 1, True, "")
        return rep
    _pausieren(ref, last_err)
    raise last_err


def _record(ref, tin, tout, secs, key_no, ok, err):
    if not _usage_cb:
        return
    try:
        _usage_cb(ref, tin, tout, secs, key_no=key_no, ok=ok, err=err)
    except Exception:
        swallowed()


_BILL: dict = {}


async def billing(pname: str) -> dict | None:
    """Echte Kontostände/Verbrauch direkt beim Anbieter (wo es das gibt). 5 Min. zwischengespeichert."""
    hit = _BILL.get(pname)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    out = None
    try:
        conf = provider_conf(pname)
        keys = conf.get("keys") or []
        if pname == "openrouter":
            items = []
            for i, k in enumerate(keys):
                r = await http().get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {k}"}, timeout=15)
                if r.status_code == 200:
                    d = r.json().get("data") or {}
                    items.append({"key": i + 1, "used_usd": d.get("usage"), "limit_usd": d.get("limit"), "left_usd": d.get("limit_remaining"),
                                  "free_tier": d.get("is_free_tier"), "today_usd": d.get("usage_daily"), "month_usd": d.get("usage_monthly")})
            out = {"provider": pname, "label": "OpenRouter", "keys": items,
                   "hint": "Standard-Modelle (:free): je nach Konto 50–1000 Anfragen pro Tag."}
        elif pname == "deepseek" and keys:
            r = await http().get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {keys[0]}"}, timeout=15)
            if r.status_code == 200:
                d = r.json()
                bi = (d.get("balance_infos") or [{}])[0]
                out = {"provider": pname, "label": "DeepSeek", "keys": [{"key": 1, "balance": bi.get("total_balance"), "currency": bi.get("currency")}]}
        elif pname == "moonshot" and keys:
            r = await http().get(conf["base_url"].rstrip("/") + "/users/me/balance", headers={"Authorization": f"Bearer {keys[0]}"}, timeout=15)
            if r.status_code == 200:
                d = r.json().get("data") or {}
                out = {"provider": pname, "label": "Moonshot", "keys": [{"key": 1, "balance": d.get("available_balance"), "currency": "USD"}]}
    except Exception:
        swallowed()
        out = None
    _BILL[pname] = (time.time(), out)
    return out


async def list_models(pname: str) -> list[str]:
    conf = provider_conf(pname)
    if conf["kind"] == "anthropic":
        import anthropic
        try:
            return [m.id async for m in _anthropic_client(conf["key"], conf.get("base_url")).models.list()]
        except anthropic.APIError as e:
            raise _claude_fehler(e) from e
    headers = {"Authorization": f"Bearer {conf['key']}"} if conf.get("key") else {}
    try:
        r = await http().get(conf["base_url"].rstrip("/") + "/models", headers=headers, timeout=httpx.Timeout(20, connect=8))
    except httpx.HTTPError as e:
        raise ProviderError(f"Verbindung fehlgeschlagen: {str(e) or type(e).__name__}", retryable=True, kind="verbindung") from e
    if r.status_code != 200:
        raise ProviderError(f"{r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
    except ValueError:
        raise ProviderError(f"Unlesbare Modellliste: {r.text[:120]}", kind="stoerung") from None
    items = data if isinstance(data, list) else (data.get("data") or data.get("models") or []) if isinstance(data, dict) else []
    ids = {str(it.get("id") or it.get("name") or "") if isinstance(it, dict) else str(it) for it in items}
    return sorted(i for i in ids if i)


async def test(ref: str) -> dict:
    t0 = time.time()
    try:
        # Denkende Modelle brauchen Platz zum Nachdenken, sonst bleibt die Antwort leer
        rep = await chat(ref, [{"role": "user", "content": "Antworte nur mit dem Wort: OK"}], max_tokens=2000)
        if not rep.text.strip():
            return {"ok": False, "error": "Leere Antwort (Modell hat nur nachgedacht)", "seconds": round(time.time() - t0, 1)}
        return {"ok": True, "answer": rep.text[:200], "seconds": round(time.time() - t0, 1)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:500]}


async def transcribe(audio: bytes, filename: str = "voice.ogg") -> str:
    """Sprache → Text: nimmt automatisch den besten verfügbaren Weg (siehe speech.py)."""
    from . import speech
    return await speech.transcribe(audio, filename)


# ------------------------------------------------------------------ JSON reparieren
def repair_json(s: str):
    """Versucht kaputtes JSON von schwachen Modellen zu retten."""
    if not isinstance(s, str):
        return s
    s = s.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    got = _laden(s)
    if got is not None:
        return got
    # erstes {...} herausschneiden
    obj = extract_json_objects(s)
    return obj[0] if obj else None


def _laden(s: str):
    """Ein Stück JSON lesen: erst streng, dann mit echten Zeilenumbrüchen in Texten, als Python-Schreibweise, zuletzt geflickt."""
    try:
        return json.loads(s, strict=False)  # erlaubt Zeilenumbrüche und Tabs innerhalb von Texten
    except ValueError:
        pass
    if s[:1] in "{[" and ("'" in s or "True" in s or "False" in s or "None" in s):
        try:
            got = ast.literal_eval(s)
            if isinstance(got, (dict, list)):
                return got
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            pass
    try:
        return json.loads(_fix(s), strict=False)
    except ValueError:
        return None


_STUECKE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)


def _fix(s: str) -> str:
    """Häufige Fehler ausbessern – nur zwischen den Texten, nie darin."""
    out, pos = [], 0
    for m in _STUECKE.finditer(s):
        out += [_fix_aussen(s[pos:m.start()]), m.group(0)]
        pos = m.end()
    out.append(_fix_aussen(s[pos:]))
    s = "".join(out)
    s = re.sub(r",(\s*[}\]])", r"\1", s)  # Komma am Ende
    return s + _offen(s)


def _fix_aussen(t: str) -> str:
    t = re.sub(r"(?<=[{,\s])'([^'\n]+?)'(\s*):", r'"\1"\2:', t)  # 'key':
    t = re.sub(r"^'([^'\n]+?)'(\s*):", r'"\1"\2:', t)
    t = re.sub(r":(\s*)'([^'\n]*?)'(?=\s*(?:[,}\]]|$))", lambda m: ":" + m.group(1) + json.dumps(m.group(2), ensure_ascii=False), t)  # : 'wert'
    t = re.sub(r"(?<=[{,])(\s*)([A-Za-z_]\w*)(\s*):", r'\1"\2"\3:', t)  # key:
    return re.sub(r"\b(True|False|None)\b", lambda m: {"True": "true", "False": "false", "None": "null"}[m.group(1)], t)


def _offen(s: str) -> str:
    """Welche Klammern fehlen am Ende? (in der richtigen Reihenfolge)"""
    stack = []
    for ch in _STUECKE.sub('""', s):
        if ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    return "".join(reversed(stack))


def extract_json_objects(text: str) -> list:
    """Alle {…} aus einem Text holen, auch zwischen normalen Sätzen."""
    out, depth, start, in_str, esc = [], 0, 0, False, False
    for i, ch in enumerate(text or ""):
        if in_str:  # nur innerhalb von {…}: Anführungszeichen im Satz davor haben nichts zu sagen
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif depth:
            if ch == '"':
                in_str = True
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    got = _laden(text[start:i + 1])
                    if got is not None:
                        out.append(got)
    if depth and not out:  # abgeschnitten: retten, was da ist
        got = _laden(text[start:])
        if isinstance(got, dict):
            out.append(got)
    return out
