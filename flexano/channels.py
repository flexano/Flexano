"""Chat-Kanäle: Discord, Slack, Matrix, E-Mail, ntfy, Signal – und der gemeinsame Ablauf, den auch Telegram benutzt.

Alle Kanäle teilen sich dieselbe Logik (Freigabe, Befehle, Gespräche, Anhänge, Erlaubnis-Fragen per Antwort „ja/immer/nein“).
Ein Dienst sagt nur, wie man dort liest, sendet und „schreibt …“ anzeigt.
"""
from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path

import httpx

from . import ablage, epost, kanaltext, providers, store
from .config import DATA, settings
from .epost import echt as mail_authentic, ohne_zitat as _strip_quote, sende as _smtp_send, text as _mail_body  # noqa: F401  (auch für den Assistenten)
from .fehler import nebenbei, swallowed
from .i18n import t as _t

STATUS: dict[str, dict] = {}
_tasks: dict[str, asyncio.Task] = {}
_staerke: dict[tuple, str] = {}
_regler: dict[tuple, int] = {}
_waiting: dict[tuple, str] = {}       # (kanal, chat) -> Erlaubnis-Frage, auf die gerade geantwortet werden kann
_danach: dict[tuple, list] = {}       # (kanal, chat) -> weitere Erlaubnis-Fragen, die noch gestellt werden
_asking: dict[tuple, str] = {}
_last_chat: dict[str, str] = {}       # kanal -> letzter Chat (für Benachrichtigungen)
_reihe: dict[tuple, asyncio.Lock] = {}
CHANNELS = ["discord", "slack", "matrix", "email", "ntfy", "signal"]
LABELS = {"telegram": "Telegram", "discord": "Discord", "slack": "Slack", "matrix": "Matrix", "email": "E-Mail", "ntfy": "ntfy (Handy-Push)", "signal": "Signal"}
JA, NEIN, IMMER = {"ja", "j", "yes", "y", "ok", "okay"}, {"nein", "n", "no"}, {"immer", "always"}
GROESSTE = 25_000_000   # größere Anhänge nimmt kein Kanal an
LAENGSTE_FRAGE = 12_000  # was länger ist, kann man auf dem Handy nicht mehr prüfen


SCHICKEN: ContextVar = ContextVar("kanal_datei", default=None)  # wie eine Datei in den Chat kommt, aus dem der Auftrag gerade kam: (Pfad, Text) → None


async def datei_schicken(path: str, text: str = "") -> bool:
    """Eine Datei dorthin schicken, wo der Auftrag herkam. False: kam nicht aus einem Chat, oder der Dienst kann es nicht."""
    schicke, p = SCHICKEN.get(), Path(path)
    if not schicke or not p.is_file():
        return False
    try:
        await schicke(p, text[:900])
        return True
    except Exception as e:
        store.log(f"Datei „{p.name}“ ging nicht in den Chat: {str(e) or type(e).__name__}", "warn")
        return False


async def _inhalt(p: Path, grenze_mb: int, dienst: str) -> bytes:
    if p.stat().st_size > grenze_mb * 1_000_000:
        raise RuntimeError(_t("„{name}“ ist zu groß für {dienst}. Du findest die Datei auf dem PC: {pfad}", name=p.name, dienst=dienst, pfad=str(p)))
    return await asyncio.to_thread(p.read_bytes)


class Gespraeche(dict):
    """(Kanal, Chat) → Gespräch. Übersteht einen Neustart: Auf dem Handy schreibst du einfach weiter."""
    DATEI = DATA / "kanal_gespraeche.json"

    def __init__(self):
        super().__init__({tuple(k.split("|", 1)): v for k, v in ablage.read_json(self.DATEI, {}).items() if "|" in k and isinstance(v, str)})

    def _merken(self):
        try:
            ablage.write_json(self.DATEI, {"|".join(k): v for k, v in self.items()})
        except OSError:
            swallowed()

    def __setitem__(self, k, v):
        if self.get(k) != v:
            super().__setitem__(k, v)
            self._merken()

    def pop(self, k, *default):
        da = k in self
        v = super().pop(k, *default)
        if da:
            self._merken()
        return v


_sessions = Gespraeche()


def conf(ch: str) -> dict:
    return settings.get(f"channels.{ch}") or {}


def _st(ch, **kw):
    STATUS.setdefault(ch, {"running": False, "error": "", "info": ""}).update(kw)


async def anfrage(dienst: str, methode: str, url: str, **kw) -> httpx.Response:
    """Anfrage an einen Dienst. Bremst er („zu viele Nachrichten“), wird gewartet; Verbindungsfehler werden wiederholt; ab 400 gibt es einen Fehler mit Grund."""
    for versuch in range(4):
        try:
            r = await providers.http().request(methode, url, **kw)
        except (httpx.ConnectError, httpx.ConnectTimeout):  # nichts angekommen → gefahrlos noch einmal
            if versuch == 3:
                raise RuntimeError(_t("{dienst} ist nicht erreichbar", dienst=dienst)) from None
            await asyncio.sleep(1 + 2 * versuch)
            continue
        if r.status_code != 429:
            break
        try:
            warten = float(r.headers.get("Retry-After") or r.json().get("retry_after") or 2)
        except Exception:
            warten = 2.0
        await asyncio.sleep(min(60, warten + .2))
    if r.status_code >= 400:
        raise RuntimeError(_t("{dienst} meldet {code}: {text}", dienst=dienst, code=r.status_code, text=r.text[:200]))
    return r


async def _laden(dienst: str, name: str, url: str, **kw) -> tuple[str, bytes] | None:
    """Einen Anhang holen. None = ging nicht (steht dann im Protokoll)."""
    try:
        r = await anfrage(dienst, "GET", url, timeout=90, **kw)
        if len(r.content) > GROESSTE:
            raise RuntimeError(_t("„{name}“ ist zu groß", name=name))
        return name, r.content
    except Exception as e:
        store.log(f"{dienst}: Anhang „{name}“ ging nicht: {e}", "warn")
        return None


# ================================================================== Gemeinsame Logik
def _allowed(ch: str, user: str) -> bool:
    if ch == "ntfy" or ch.startswith("ext_"):
        return True  # ntfy: das geheime Thema schützt; Erweiterungs-Kanäle prüfen selbst
    if ch == "telegram":
        return str(user) in [str(x) for x in settings.get("telegram.allowed_users") or []]
    return str(user) in [str(x) for x in conf(ch).get("allowed", [])]


def _add_pending(ch, user, name):
    pend = settings.get("channels.pending") or []
    if any(p["channel"] == ch and str(p["id"]) == str(user) for p in pend):
        return
    neu = [*pend, {"channel": ch, "id": str(user), "name": str(name)[:80], "ts": time.time()}]
    zu_viel = [p for p in neu if p["channel"] == ch][:-15]  # sonst wächst die Liste mit jedem Fremden, der etwas schickt
    settings.set("channels.pending", [p for p in neu if p not in zu_viel])


def want_voice_reply(spoke: bool) -> bool:
    """Mit Sprachnachricht antworten? (wenn_sprache = nur wenn du selbst gesprochen hast)"""
    m = settings.get("voice.channel_reply") or "wenn_sprache"
    return m == "immer" or (m == "wenn_sprache" and spoke)


async def voice_note(text: str) -> bytes:
    """Antwort als Sprachnachricht (OGG/Opus) – mit der besten verfügbaren Stimme."""
    from . import speech
    data, _ = await speech.speak(kanaltext.schlicht(text)[0][:2500])
    return await speech.to_ogg_opus(data)


def ablegen(name: str, data: bytes) -> dict:
    """Anhang im Arbeitsordner speichern → so, wie der Agent ihn erwartet."""
    p = ablage.freier_platz(Path(settings.get("tools.workdir")) / "uploads", name)
    p.write_bytes(data)
    return {"path": str(p), "name": p.name}


@asynccontextmanager
async def _tippen(tippt, sid: str, alle: float = 4.5):
    """„schreibt …“ zeigen, solange gearbeitet wird – aber nicht, während Flexano selbst auf eine Antwort wartet."""
    if not tippt:
        yield
        return
    from .agent import APPROVALS, QUESTIONS

    async def lauf():
        while True:
            if not any(a.get("session") == sid for a in APPROVALS.values()) and not QUESTIONS:
                try:
                    await tippt()
                except Exception:
                    swallowed()
            await asyncio.sleep(alle)
    task = asyncio.create_task(lauf())
    try:
        yield
    finally:
        task.cancel()


# ------------------------------------------------------------------ Erlaubnis-Fragen als Text
def _frage_text(ev: dict) -> str:
    grund = str(ev["reason"])
    if len(grund) > LAENGSTE_FRAGE:
        return "🔐 " + _t("Flexano möchte etwas tun ({tool}), das zu lang ist, um es hier zu zeigen. Ansehen und erlauben geht im Dashboard. Zum Ablehnen antworte mit „nein“.", tool=ev["tool"])
    wahl = {"immer": _t("Antworte mit „ja“, „immer“ oder „nein“."), "gespraech": _t("Antworte mit „ja“, „immer“ (gilt nur in diesem Gespräch) oder „nein“.")}
    # Wörtlich: Aus „rm *.txt *.md“ darf beim Formatieren nichts verschwinden – wer es erlaubt, muss es genau so sehen
    return "🔐 " + _t("Darf ich das? ({tool})", tool=ev["tool"]) + "\n" + kanaltext.woertlich(grund) + "\n" + wahl.get(ev.get("always", "immer"), _t("Antworte mit „ja“ oder „nein“."))


async def _naechste_frage(key: tuple, reply) -> None:
    """Immer nur eine Frage auf einmal, sonst weiß niemand, worauf sich ein „ja“ bezieht."""
    from .agent import APPROVALS
    if _waiting.get(key) in APPROVALS:
        return
    _waiting.pop(key, None)
    while _danach.get(key):
        ev, reply = _danach[key].pop(0)
        if ev["id"] in APPROVALS:
            _waiting[key] = ev["id"]
            await reply(_frage_text(ev))
            return


async def erledigt(fid: str, ergebnis) -> None:
    """Eine Frage ist beantwortet – egal auf welchem Gerät. Knöpfe verschwinden, die nächste kommt dran."""
    from . import telegram
    await telegram.erledigt(fid, ergebnis)
    for key in [k for k, v in _asking.items() if v == fid]:
        _asking.pop(key, None)
    for key in [k for k, v in _waiting.items() if v == fid]:
        _waiting.pop(key, None)
        await _naechste_frage(key, None)


def _mehrere_offen(chat: str) -> bool:
    from . import telegram
    from .agent import APPROVALS
    return sum(fid in APPROVALS and str(f[0]) == chat for fid, f in telegram._FRAGEN.items()) > 1


async def _antwort_auf_frage(key: tuple, low: str, spoke: bool, reply) -> bool:
    """War das ein „ja/immer/nein“ auf eine offene Erlaubnis-Frage?"""
    from .agent import APPROVALS, resolve_approval
    a = APPROVALS.get(_waiting.get(key) or "")
    wort = low.strip(" .!")
    if not a or wort not in JA | NEIN | IMMER:
        return False
    if key[0] == "telegram" and _mehrere_offen(key[1]):  # dort stehen alle gleichzeitig: Welche wäre gemeint?
        await reply(_t("Gerade sind mehrere Fragen offen – tipp bitte auf den Knopf unter der Frage, die du meinst."))
        return True
    ok = wort not in NEIN
    if ok and spoke:  # Gesprochenes erlaubt nie etwas
        await reply(_t("Zum Erlauben bitte „ja“ tippen – gesprochen zählt es nicht."))
        return True
    if ok and len(str(a["reason"])) > LAENGSTE_FRAGE:
        await reply(_t("Das geht nur im Dashboard – dort siehst du alles, was Flexano tun möchte."))
        return True
    dauer = a.get("always", "immer") if wort in IMMER else ""
    resolve_approval(a["id"], ok, bool(dauer))
    await reply("❌ " + _t("Abgelehnt.") if not ok else {"immer": "♾ " + _t("Ab jetzt immer erlaubt."), "gespraech": "✅ " + _t("In diesem Gespräch erlaubt.")}.get(dauer, "✅ " + _t("Erlaubt.")))
    return True


# ------------------------------------------------------------------ Eine Nachricht bearbeiten
async def handle(ch: str, chat: str, user: str, name: str, text: str, reply, images: list | None = None,
                 audio: tuple | None = None, reply_voice=None, files: list | None = None, kopf: str = "", tippt=None,
                 melde=None, antworte=None, vorher=None, befehl=None, schicke=None):
    """images: [{"mime", "data"}] · audio: Sprachnachricht (Bytes, Dateiname) · files: [(Name, Bytes)] · kopf: nur für die KI davorgesetzt
    tippt(): „schreibt …“ zeigen · melde(ev): eigene Anzeige des Fortschritts · antworte(text): wie die fertige Antwort hinausgeht · schicke(Pfad, Text): Datei
    vorher(text): True, wenn der Dienst die Nachricht selbst erledigt hat · befehl(name, wert): eigene Ausführung der Menü-Befehle"""
    from .agent import QUESTIONS, resolve_question
    from . import befehle
    key = (ch, str(chat))
    if not _allowed(ch, user):
        _add_pending(ch, user, name)
        await reply("👋 " + _t("Du bist noch nicht freigeschaltet. Bitte im Flexano-Dashboard unter „Kanäle“ freigeben."))
        return
    spoke = False
    if audio:  # Sprachnachricht → Text (mit dem besten verfügbaren Weg)
        try:
            from . import speech
            heard = (await speech.transcribe(audio[0], audio[1]) or "").strip()
        except Exception as e:
            await reply(_t("Sprachnachricht konnte nicht erkannt werden: {e}", e=str(e)[:200]))
            return
        if not heard:
            await reply("🎤 " + _t("Ich habe leider nichts verstanden – sag's bitte nochmal."))
            return
        await reply(f"🎤 „{heard}“")
        text, spoke = ((text + "\n") if text else "") + heard, True
    _last_chat[ch] = str(chat)
    SCHICKEN.set(schicke)
    t = (text or "").strip()
    low = t.lower()
    if t and await _antwort_auf_frage(key, low, spoke, reply):
        return
    qid = _asking.get(key)
    if t and qid in QUESTIONS and not t.startswith("/"):
        _asking.pop(key, None)
        resolve_question(qid, "" if low in ("überspringen", "skip") else t)
        await reply("✅ " + _t("Danke, ich mache weiter."))
        return
    if vorher and await vorher(t):
        return
    cmd = befehle.parse(t) or (("anruf", "") if low in ("anruf", "ruf mich an", "telefonieren") else ("hilfe", "") if low == "hilfe" else None)
    if cmd:
        await (befehl(*cmd) if befehl else befehle.run(*cmd, key, {"sessions": _sessions, "regler": _regler, "staerke": _staerke}, reply, source=ch))
        return
    if befehle.unknown(t):
        await reply(_t("Den Befehl kenne ich nicht. /hilfe zeigt alle Befehle."))
        return
    anhang = [ablegen(n, d) for n, d in files or []]
    if t or images or anhang:
        await _beantworte(key, t, reply, images, anhang, reply_voice, kopf, tippt, melde, antworte or reply, spoke)


async def _beantworte(key: tuple, t: str, reply, images, anhang: list, reply_voice, kopf: str, tippt, melde, antworte, spoke: bool):
    from .agent import Agent, nachreichen
    from .server import broadcast
    ch, sid = key[0], store.ensure_session(_sessions.get(key), source=key[0])
    _sessions[key] = sid
    if t and not images and not anhang and nachreichen(sid, t):
        await reply("📝 " + _t("Nehme ich gleich mit auf."))
        return
    reihe = _reihe.setdefault(key, asyncio.Lock())
    if reihe.locked():
        await reply("📝 " + _t("Kommt gleich dran."))
    nachher: list[str] = []

    async def emit(ev):
        typ = ev["type"]
        if typ == "approval" and ch != "telegram":  # Telegram fragt mit Knöpfen (telegram.ask_approval)
            _danach.setdefault(key, []).append((ev, reply))
            await _naechste_frage(key, reply)
        elif typ == "question" and ch != "telegram":
            _asking[key] = ev["id"]
            opts = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(ev.get("options") or []))
            text = f"❓ {ev['question']}" + (f"\n{opts}\n\n" + _t("Antworte mit der Nummer oder eigenem Text.") if opts else "")
            if ev.get("secret"):
                text += "\n\n🔐 " + _t("Am sichersten trägst du das im Dashboard ein. Schickst du es hier, kommt es in den Tresor, aber deine Nachricht musst du danach selbst löschen.")
            await reply(text)
        elif not ev.get("depth"):  # was Sub-Agenten im Einzelnen tun, gehört nicht in den Chat
            if typ == "final":
                nachher.extend(ev.get("pending") or [])
            if melde:
                await melde(ev)
            elif typ == "progress" and settings.get("chat.progress_channels"):
                await reply(ev["text"][:1500])
            elif typ == "plan" and settings.get("chat.checklist", True):
                await reply("📋 " + _t("Plan:") + "\n" + "\n".join(f"{i + 1}. {s['goal']}" for i, s in enumerate(ev["steps"])))
        if typ in ("learned", "approval", "final"):
            await broadcast({**ev, "source": ch})

    async with reihe:
        async with _tippen(tippt, sid):
            try:
                answer = await Agent(emit, source=ch, regler=_regler.get(key), strength=_staerke.get(key), voice=spoke).run(
                    (kopf + t).strip(), sid, images=images or None, files=anhang or None)
            except Exception as e:  # sonst wartet jemand am Handy vergeblich
                swallowed()
                store.log(f"{LABELS.get(ch, ch)}: {type(e).__name__}: {e}", "error")
                answer = "⚠️ " + _t("Das hat leider nicht geklappt: {e}", e=str(e)[:300] or type(e).__name__)
        await antworte(answer)
        if reply_voice and want_voice_reply(spoke) and answer and not answer.startswith("⚠️"):
            try:
                await reply_voice(await voice_note(answer))
            except Exception as e:
                store.log(f"{LABELS.get(ch, ch)}: Sprachantwort ging nicht: {e}", "warn")
    if nachher:  # kam erst an, als die Antwort schon fertig war
        await _beantworte(key, "\n".join(nachher), reply, None, [], reply_voice, "", tippt, melde, antworte, spoke)


async def deliver(title: str, text: str, target: str, sid: str = "", broadcast=None, art: str = "", ref: str = ""):
    """Ergebnis einer automatischen Aufgabe zustellen: dashboard, alle, oder ein Kanal-Name. art und ref: was es ist (für Knöpfe im Dashboard)."""
    if broadcast:
        await broadcast({"type": "job_done", "name": title, "text": text[:1500], "session": sid, "art": art, "ref": ref})
    if target in ("dashboard", "", None):
        try:
            from . import osapi
            await asyncio.to_thread(osapi.notify, title, kanaltext.schlicht(text)[0][:300])
        except Exception:
            swallowed()
        return
    done, errs = await melden(f"**{title}**\n\n{text}", settings.get("channels.notify") or [] if target == "alle" else [target])
    if not done:  # sonst merkt niemand, dass das Ergebnis nie ankam
        store.log(f"„{title}“ konnte nicht zugestellt werden ({target}): {'; '.join(errs) or 'kein Kanal eingestellt'}", "warn")
        await deliver(title, text, "dashboard")  # dann wenigstens am PC zeigen


def _mitlesen(ch: str, text: str) -> None:
    """Was von selbst kam, gehört mit ins Gespräch: Antwortest du auf dem Handy „erzähl mehr“, weiß Flexano, wovon die Rede ist."""
    from . import telegram
    chat = telegram._ziel() if ch == "telegram" else _last_chat.get(ch) or next((k[1] for k in reversed(_sessions) if k[0] == ch), "")
    sid = _sessions.get((ch, str(chat))) if chat else None
    if sid and store.session_get(sid):
        store.add_message(sid, {"role": "assistant", "content": text[:4000], "meta": {"auto": True}})


async def melden(text: str, targets: list[str]) -> tuple[list[str], list[str]]:
    """An mehrere Kanäle gleichzeitig schicken → (angekommen über, Fehler)"""
    from . import telegram
    done, errs = [], []

    async def eins(ch: str):
        try:
            if ch == "telegram":
                r = await telegram.notify(text)
                if r == _t("Auf Telegram geschickt."):
                    done.append(ch)
                else:
                    errs.append(f"telegram: {r}")
            elif ch in SENDERS and conf(ch).get("enabled"):
                await SENDERS[ch](None, text)
                done.append(ch)
            else:
                errs.append(f"{ch}: " + _t("nicht eingerichtet"))
        except Exception as e:
            errs.append(f"{ch}: {e}")
            return
        if ch in done:
            try:
                _mitlesen(ch, text)
            except Exception:
                swallowed()
    await asyncio.gather(*(eins(ch) for ch in targets))
    return done, errs


async def notify(text: str, channel: str | None = None) -> str:
    done, errs = await melden(text, [channel] if channel else (settings.get("channels.notify") or []))
    if not done:
        return _t("Konnte nicht benachrichtigen –") + " " + ("; ".join(errs) or _t("kein Kanal eingestellt (Dashboard → Kanäle)"))
    return _t("Benachrichtigt über:") + " " + ", ".join(done)


async def _supervise(ch: str, coro_fn):
    """Kanal am Laufen halten, bei Fehlern neu verbinden – erst schnell, dann in größeren Abständen."""
    delay = 5
    while conf(ch).get("enabled"):
        start = time.time()
        try:
            _st(ch, running=True, error="")
            await coro_fn()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _st(ch, running=False, error=(str(e) or type(e).__name__)[:300])
            store.log(f"Kanal {LABELS.get(ch, ch)}: {str(e) or type(e).__name__}", "warn")
        if time.time() - start > 120:  # lief gut und brach dann ab → gleich wieder verbinden
            delay = 5
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)
    _st(ch, running=False)


# ================================================================== Discord
DISCORD_API = "https://discord.com/api/v10"
_DISCORD: dict = {}  # zuletzt verbundener Discord-Bot (für neues Menü nach Sprachwechsel)


def _discord_kopf() -> dict:
    return {"Authorization": f"Bot {settings.secret('discord_bot_token')}"}


async def _discord():
    import websockets
    token = settings.secret("discord_bot_token")
    if not token:
        raise RuntimeError("Kein Discord-Token")
    async with websockets.connect("wss://gateway.discord.gg/?v=10&encoding=json", max_size=2 ** 24) as ws:
        hello = json.loads(await ws.recv())
        seq, me = {"s": None}, {}

        async def beat():
            while True:
                await asyncio.sleep(hello["d"]["heartbeat_interval"] / 1000)
                await ws.send(json.dumps({"op": 1, "d": seq["s"]}))
        hb = asyncio.create_task(beat())
        await ws.send(json.dumps({"op": 2, "d": {"token": token, "intents": (1 << 9) | (1 << 12) | (1 << 15),
                                                 "properties": {"os": "linux", "browser": "flexano", "device": "flexano"}}}))
        try:
            async for raw in ws:
                ev = json.loads(raw)
                if ev.get("s") is not None:
                    seq["s"] = ev["s"]
                if ev["op"] == 1:  # Discord fragt nach einem Lebenszeichen
                    await ws.send(json.dumps({"op": 1, "d": seq["s"]}))
                if ev["op"] in (7, 9):
                    raise RuntimeError("Discord verlangt Neuverbindung")
                if ev["op"] != 0:
                    continue
                if ev["t"] == "READY":
                    me = ev["d"]["user"]
                    _st("discord", info="@" + me.get("username", ""))
                    _DISCORD["app_id"] = (ev["d"].get("application") or {}).get("id") or me.get("id")
                    nebenbei(_safe(_discord_menu(_DISCORD["app_id"])))
                elif ev["t"] == "INTERACTION_CREATE" and ev["d"].get("type") == 2:
                    nebenbei(_safe(_discord_slash(ev["d"])))
                elif ev["t"] == "MESSAGE_CREATE":
                    nebenbei(_safe(_discord_nachricht(ev["d"], me)))
        except websockets.ConnectionClosed:
            pass
        finally:
            hb.cancel()
        warum = {4004: _t("Discord lehnt den Bot-Token ab."), 4014: _t("Im Discord-Entwicklerportal fehlt „Message Content Intent“ (Bot → Privileged Gateway Intents).")}
        raise RuntimeError(warum.get(ws.close_code) or _t("Discord hat die Verbindung beendet ({code})", code=ws.close_code))


async def _discord_nachricht(d: dict, me: dict):
    if d["author"].get("bot"):
        return
    mentioned = any(m["id"] == me.get("id") for m in d.get("mentions", []))
    mode = conf("discord").get("respond_in_servers", "mention")
    if d.get("guild_id") and not (mode == "all" or (mode == "mention" and mentioned)):
        return
    cid, audio, files = d["channel_id"], None, []
    if _allowed("discord", d["author"]["id"]):
        for att in d.get("attachments", [])[:8]:
            stimme = (att.get("content_type") or "").startswith("audio/") and bool(d.get("flags", 0) & (1 << 13))  # Sprachnachricht, keine Musikdatei
            datei = await _laden("Discord", att.get("filename") or "datei", att["url"])
            if datei and stimme:
                audio = (datei[1], datei[0])
            elif datei:
                files.append(datei)

    async def reply(msg):
        await _discord_send(cid, msg)

    async def reply_voice(ogg):
        await anfrage("Discord", "POST", f"{DISCORD_API}/channels/{cid}/messages", headers=_discord_kopf(), files={"files[0]": ("antwort.ogg", ogg, "audio/ogg")})

    async def tippt():
        await anfrage("Discord", "POST", f"{DISCORD_API}/channels/{cid}/typing", headers=_discord_kopf())
    await handle("discord", cid, d["author"]["id"], d["author"].get("username", ""), re.sub(r"<@!?\d+>", "", d.get("content", "")).strip(), reply,
                 audio=audio, reply_voice=reply_voice, files=files, tippt=tippt, schicke=partial(_discord_datei, cid))


async def _discord_datei(cid: str, p: Path, text: str):
    await anfrage("Discord", "POST", f"{DISCORD_API}/channels/{cid}/messages", headers=_discord_kopf(), timeout=120,
                  data={"payload_json": json.dumps({"content": text, "allowed_mentions": {"parse": []}})}, files={"files[0]": (p.name, await _inhalt(p, 10, "Discord"))})


async def register_menus():
    """Menüs neu anmelden (z. B. nach Sprachwechsel)."""
    if _DISCORD.get("app_id"):
        await _discord_menu(_DISCORD["app_id"])


async def _discord_menu(app_id: str):
    """Slash-Befehle bei Discord anmelden (nur wenn sich die Liste geändert hat – Discord begrenzt das)."""
    import hashlib
    from . import befehle
    cmds = [{"name": "frag", "description": _t("Flexano etwas fragen"), "type": 1,
             "options": [{"type": 3, "name": "text", "description": _t("Deine Frage oder dein Auftrag"), "required": True}]}]
    for c, d, ch in befehle.COMMANDS:
        item = {"name": c, "description": _t(d)[:100], "type": 1}
        if ch:
            item["options"] = [{"type": 3, "name": "wert", "description": _t("Auswählen"), "required": False,
                                "choices": [{"name": _t(label)[:100], "value": v} for v, label in ch]}]
        cmds.append(item)
    h = hashlib.sha1(json.dumps(cmds, sort_keys=True).encode()).hexdigest()[:12]
    if conf("discord").get("_menu") == h:
        return
    await anfrage("Discord", "PUT", f"{DISCORD_API}/applications/{app_id}/commands", headers=_discord_kopf(), json=cmds)
    settings.set("channels.discord", {**conf("discord"), "_menu": h})


async def _discord_slash(d: dict):
    """Ein Slash-Befehl wurde benutzt → sofort „denkt nach …“ zeigen, dann antworten."""
    await anfrage("Discord", "POST", f"{DISCORD_API}/interactions/{d['id']}/{d['token']}/callback", json={"type": 5})
    data = d.get("data") or {}
    user = (d.get("member") or {}).get("user") or d.get("user") or {}
    opt = {o["name"]: o.get("value") for o in data.get("options") or []}
    text = str(opt.get("text") or "") if data.get("name") == "frag" else f"/{data.get('name')} {opt.get('wert') or ''}".strip()
    haken, cid, start, ersetzt = f"{DISCORD_API}/webhooks/{d['application_id']}/{d['token']}", d.get("channel_id") or (d.get("channel") or {}).get("id"), time.time(), False

    async def reply(msg):
        nonlocal ersetzt
        for c in kanaltext.discord(msg):
            if time.time() - start > 14 * 60:  # danach nimmt Discord nur noch gewöhnliche Nachrichten an
                await _discord_send(cid, c)
            elif ersetzt:
                await anfrage("Discord", "POST", haken, json={"content": c})
            else:  # die „denkt nach …“-Nachricht ersetzen
                ersetzt = True
                await anfrage("Discord", "PATCH", f"{haken}/messages/@original", json={"content": c})
    await handle("discord", cid, user.get("id", ""), user.get("username", ""), text, reply, schicke=partial(_discord_datei, cid))


async def _discord_send(chat, text):
    if not chat:
        uid = (conf("discord").get("allowed") or [None])[0]
        if not uid:
            raise RuntimeError(_t("kein freigegebener Discord-Nutzer"))
        chat = (await anfrage("Discord", "POST", f"{DISCORD_API}/users/@me/channels", headers=_discord_kopf(), json={"recipient_id": str(uid)})).json()["id"]
    for c in kanaltext.discord(text):
        await anfrage("Discord", "POST", f"{DISCORD_API}/channels/{chat}/messages", headers=_discord_kopf(), json={"content": c, "allowed_mentions": {"parse": []}})


# ================================================================== Slack (Socket Mode – kein öffentlicher Server nötig)
async def _slack_ruf(methode: str, token: str = "", **daten) -> dict:
    r = (await anfrage("Slack", "POST", f"https://slack.com/api/{methode}", headers={"Authorization": f"Bearer {token or settings.secret('slack_bot_token')}"}, json=daten)).json()
    if not r.get("ok"):
        raise RuntimeError(f"Slack: {r.get('error')}")
    return r


async def _slack():
    import websockets
    app, bot = settings.secret("slack_app_token"), settings.secret("slack_bot_token")
    if not app or not bot:
        raise RuntimeError(_t("Slack braucht App-Token (xapp-) und Bot-Token (xoxb-)"))
    r = await _slack_ruf("apps.connections.open", app)
    _st("slack", info="verbunden")
    async with websockets.connect(r["url"], max_size=2 ** 24) as ws:
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("envelope_id"):
                await ws.send(json.dumps({"envelope_id": msg["envelope_id"]}))
            if msg.get("type") == "disconnect":
                return  # Slack wechselt den Server regelmäßig – gleich neu verbinden
            ev = (msg.get("payload") or {}).get("event") or {}
            if msg.get("type") != "events_api" or ev.get("bot_id") or ev.get("subtype") not in (None, "file_share"):
                continue
            if ev.get("type") == "app_mention" or (ev.get("type") == "message" and ev.get("channel_type") == "im"):
                nebenbei(_safe(_slack_nachricht(ev, bot)))


async def _slack_nachricht(ev: dict, bot: str):
    chat, files, user = ev["channel"], [], ev.get("user", "")
    if _allowed("slack", user):
        for f in (ev.get("files") or [])[:8]:
            if f.get("url_private") and (datei := await _laden("Slack", f.get("name") or "datei", f["url_private"], headers={"Authorization": f"Bearer {bot}"})):
                files.append(datei)

    async def reply(m):
        await _slack_send(chat, m)
    await handle("slack", chat, user, user, re.sub(r"<@[A-Z0-9]+>", "", ev.get("text", "")).strip(), reply, files=files, schicke=partial(_slack_datei, chat))


async def _slack_datei(chat: str, p: Path, text: str):
    """Braucht den Bot-Scope files:write. Erst einen Platz holen, dann hochladen, dann im Chat zeigen."""
    data, h = await _inhalt(p, 100, "Slack"), {"Authorization": f"Bearer {settings.secret('slack_bot_token')}"}
    platz = (await anfrage("Slack", "GET", "https://slack.com/api/files.getUploadURLExternal", headers=h, params={"filename": p.name, "length": len(data)})).json()
    if not platz.get("ok"):
        raise RuntimeError(f"Slack: {platz.get('error')}")
    await anfrage("Slack", "POST", platz["upload_url"], content=data, timeout=120)
    await _slack_ruf("files.completeUploadExternal", files=[{"id": platz["file_id"], "title": p.name}], channel_id=chat, initial_comment=text)


async def _slack_send(chat, text):
    if not chat:
        uid = (conf("slack").get("allowed") or [None])[0]
        if not uid:
            raise RuntimeError(_t("kein freigegebener Slack-Nutzer"))
        chat = (await _slack_ruf("conversations.open", users=uid))["channel"]["id"]
    for c in kanaltext.slack(text):
        await _slack_ruf("chat.postMessage", channel=chat, text=c)


# ================================================================== Matrix (Element)
_VERSCHLUESSELT: set[str] = set()  # Räume, in denen Flexano schon gesagt hat, dass es dort nichts lesen kann


def _matrix_zugang() -> tuple[str, dict]:
    return conf("matrix").get("homeserver", "").rstrip("/") + "/_matrix/client/v3", {"Authorization": f"Bearer {settings.secret('matrix_access_token')}"}


async def _matrix():
    if not conf("matrix").get("homeserver") or not settings.secret("matrix_access_token"):
        raise RuntimeError(_t("Matrix braucht Homeserver und Access-Token"))
    base, h = _matrix_zugang()
    me = (await anfrage("Matrix", "GET", f"{base}/account/whoami", headers=h)).json().get("user_id")
    _st("matrix", info=me)
    since = (await anfrage("Matrix", "GET", f"{base}/sync", headers=h, params={"timeout": 0})).json().get("next_batch")
    while conf("matrix").get("enabled"):
        data = (await anfrage("Matrix", "GET", f"{base}/sync", headers=h, params={"since": since, "timeout": 30000}, timeout=60)).json()
        since = data.get("next_batch", since)
        rooms = data.get("rooms", {})
        for room in rooms.get("invite", {}):
            nebenbei(_safe(anfrage("Matrix", "POST", f"{base}/join/{room}", headers=h, json={})))
        for room, rd in rooms.get("join", {}).items():
            for ev in rd.get("timeline", {}).get("events", []):
                if ev.get("sender") == me:
                    continue
                if ev.get("type") == "m.room.encrypted" and room not in _VERSCHLUESSELT:
                    _VERSCHLUESSELT.add(room)
                    nebenbei(_safe(_matrix_send(room, "🔒 " + _t("Dieser Raum ist verschlüsselt, das kann ich leider nicht lesen. Leg bitte einen Raum ohne Verschlüsselung an und lade mich dorthin ein."))))
                elif ev.get("type") == "m.room.message":
                    nebenbei(_safe(_matrix_nachricht(room, ev, me)))


async def _matrix_nachricht(room: str, ev: dict, me: str):
    base, h = _matrix_zugang()
    hs, cont, sender = base.split("/_matrix/")[0], ev.get("content", {}), ev["sender"]
    body, audio, files = cont.get("body", ""), None, []
    if str(cont.get("url", "")).startswith("mxc://") and _allowed("matrix", sender):
        pfad, name = cont["url"][6:], cont.get("filename") or body or "datei"
        datei = await _laden("Matrix", name, f"{hs}/_matrix/client/v1/media/download/{pfad}", headers=h) or await _laden("Matrix", name, f"{hs}/_matrix/media/v3/download/{pfad}", headers=h)
        body = body if cont.get("filename") and body != cont["filename"] else ""  # sonst steht dort nur der Dateiname
        if datei and "org.matrix.msc3245.voice" in cont:
            audio = (datei[1], datei[0] if "." in datei[0] else "voice.ogg")
        elif datei:
            files.append(datei)

    async def reply(m):
        await _matrix_send(room, m)

    async def reply_voice(ogg):
        await _matrix_datei(room, "antwort.ogg", ogg, {"org.matrix.msc3245.voice": {}})

    async def schicke(p, text):
        await _matrix_datei(room, p.name, await _inhalt(p, 50, "Matrix"), {})

    async def tippt():
        await anfrage("Matrix", "PUT", f"{base}/rooms/{room}/typing/{me}", headers=h, json={"typing": True, "timeout": 6000})
    await handle("matrix", room, sender, sender, body, reply, audio=audio, reply_voice=reply_voice, files=files, tippt=tippt, schicke=schicke)


async def _matrix_datei(room: str, name: str, data: bytes, dazu: dict):
    base, h = _matrix_zugang()
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    art = {"image": "m.image", "audio": "m.audio", "video": "m.video"}.get(mime.split("/")[0], "m.file")
    up = (await anfrage("Matrix", "POST", f"{base.split('/_matrix/')[0]}/_matrix/media/v3/upload", headers={**h, "Content-Type": mime}, params={"filename": name}, content=data, timeout=120)).json()
    await anfrage("Matrix", "PUT", f"{base}/rooms/{room}/send/m.room.message/{uuid.uuid4().hex}", headers=h,
                  json={"msgtype": art, "body": name, "url": up["content_uri"], "info": {"mimetype": mime, "size": len(data)}, **dazu})


async def _matrix_send(chat, text):
    base, h = _matrix_zugang()
    chat = chat or _last_chat.get("matrix") or conf("matrix").get("notify_room") or next((k[1] for k in reversed(_sessions) if k[0] == "matrix"), "")
    if not chat:
        raise RuntimeError(_t("noch kein Matrix-Raum bekannt – schreib Flexano einmal an"))
    for part in kanaltext.teile(kanaltext.ohne_tabellen(text), 15000) or ["(leer)"]:
        await anfrage("Matrix", "PUT", f"{base}/rooms/{chat}/send/m.room.message/{uuid.uuid4().hex}", headers=h,
                      json={"msgtype": "m.text", "body": kanaltext.schlicht(part)[0], "format": "org.matrix.custom.html", "formatted_body": kanaltext.web(part)})


# ================================================================== E-Mail
async def _email():
    c = conf("email")
    if not (c.get("address") and c.get("imap_host") and c.get("smtp_host") and settings.secret("email_password")):
        raise RuntimeError(_t("E-Mail: Adresse, IMAP-/SMTP-Server und Passwort nötig"))
    _st("email", info=c["address"])
    while conf("email").get("enabled"):
        for m in await asyncio.to_thread(epost.auftraege):
            if m.get("pending"):
                _add_pending("email", m["from"], m.get("name") or m["from"])
            else:
                nebenbei(_safe(_email_nachricht(m)))
        await asyncio.sleep(max(20, int(conf("email").get("interval") or 60)))


async def _email_nachricht(m: dict):
    subj = m["subject"] if m["subject"].lower().startswith("re:") else "Re: " + m["subject"]

    async def reply(text):
        await asyncio.to_thread(epost.sende, m["from"], subj, text, m["id"], True)

    async def schicke(p, text):
        await asyncio.to_thread(epost.sende, m["from"], subj, text or p.name, m["id"], True, [(p.name, await _inhalt(p, 20, "E-Mail"))])
    text, kopf = m["text"], f"Betreff: {m['subject']}\n\n" if m["subject"] else ""
    if not text and not m["files"]:  # manche schreiben den ganzen Auftrag in den Betreff
        text, kopf = m["subject"], ""
    await handle("email", m["from"], m["from"], m["from"], text, reply, files=m["files"], kopf=kopf, schicke=schicke)


async def _email_send(chat, text):
    to = chat or (conf("email").get("allowed") or [None])[0]
    if not to:
        raise RuntimeError(_t("keine freigegebene E-Mail-Adresse"))
    await asyncio.to_thread(epost.sende, to, f"{settings.get('general.name')}: {kanaltext.schlicht(text)[0].split(chr(10))[0][:80]}", text, "", True)


# ================================================================== ntfy (kostenlose Push-App, ohne Anmeldung)
_NTFY: dict = {}  # letzte gesehene Nachricht: Nach einem Abbruch geht es genau dort weiter


def _ntfy_url() -> str:
    c = conf("ntfy")
    return f"{(c.get('server') or 'https://ntfy.sh').rstrip('/')}/{c['topic']}"


def _ntfy_headers(title: str = "") -> dict:
    h = {"Tags": "flexano"}
    if title:  # Umlaute dürfen in Kopfzeilen nur so verpackt stehen (RFC 2047)
        h["Title"] = title if title.isascii() else f"=?UTF-8?B?{base64.b64encode(title.encode()).decode()}?="
    tok = settings.secret("ntfy_token")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


async def _ntfy():
    c = conf("ntfy")
    if not c.get("topic"):
        raise RuntimeError(_t("ntfy braucht ein Thema (Topic)"))
    url = _ntfy_url()
    _st("ntfy", info=url)
    if not c.get("listen", True):
        while conf("ntfy").get("enabled"):
            await asyncio.sleep(60)
        return
    h = _ntfy_headers()
    h.pop("Tags", None)
    params = {"since": _NTFY[url]} if _NTFY.get(url) else {}
    async with providers.http().stream("GET", url + "/json", headers=h, params=params, timeout=httpx.Timeout(20, read=150)) as r:  # alle 45 s kommt ein Lebenszeichen
        if r.status_code >= 400:
            raise RuntimeError(_t("{dienst} meldet {code}: {text}", dienst="ntfy", code=r.status_code, text=(await r.aread()).decode("utf-8", "replace")[:200]))
        async for line in r.aiter_lines():
            ev = json.loads(line) if line.strip() else {}
            if ev.get("event") != "message":
                continue
            _NTFY[url] = ev.get("id") or _NTFY.get(url)
            if "flexano" not in (ev.get("tags") or []):
                nebenbei(_safe(_ntfy_nachricht(c["topic"], ev)))


async def _ntfy_nachricht(topic: str, ev: dict):
    async def reply(m):
        await _ntfy_send(None, m)
    att = ev.get("attachment") or {}
    datei = await _laden("ntfy", att.get("name") or "datei", att["url"]) if str(att.get("url", "")).startswith("https://") else None

    async def schicke(p, text):
        kopf = _ntfy_headers(settings.get("general.name") or "Flexano")
        await anfrage("ntfy", "PUT", _ntfy_url(), content=await _inhalt(p, 15, "ntfy"), headers={**kopf, "Filename": f"=?UTF-8?B?{base64.b64encode(p.name.encode()).decode()}?="}, timeout=120)
    await handle("ntfy", topic, "ntfy", "Handy", ev.get("message", ""), reply, files=[datei] if datei else None, schicke=schicke)


async def _ntfy_send(chat, text):
    for part in kanaltext.schlicht(text, 3600):
        await anfrage("ntfy", "POST", _ntfy_url(), content=part.encode("utf-8"), headers=_ntfy_headers(settings.get("general.name") or "Flexano"))


# ================================================================== Signal (über signal-cli-rest-api)
async def _signal():
    c = conf("signal")
    api, num = c.get("api_url", "").rstrip("/"), c.get("number", "")
    if not api or not num:
        raise RuntimeError(_t("Signal braucht die Adresse der signal-cli-rest-api und deine Bot-Nummer"))
    _st("signal", info=num)
    while conf("signal").get("enabled"):
        for item in (await anfrage("Signal", "GET", f"{api}/v1/receive/{num}", timeout=60)).json() or []:
            env = item.get("envelope", {})
            dm = env.get("dataMessage") or {}
            if (dm.get("message") or dm.get("attachments")) and (env.get("sourceNumber") or env.get("source")):
                nebenbei(_safe(_signal_nachricht(api, num, env, dm)))
        await asyncio.sleep(3)


async def _signal_nachricht(api: str, num: str, env: dict, dm: dict):
    src, audio, files = env.get("sourceNumber") or env.get("source"), None, []
    if _allowed("signal", src):
        for att in (dm.get("attachments") or [])[:8]:
            art = str(att.get("contentType", ""))
            datei = await _laden("Signal", att.get("filename") or f"datei.{art.split('/')[-1].split(';')[0] or 'bin'}", f"{api}/v1/attachments/{att['id']}") if att.get("id") else None
            if datei and art.startswith("audio/") and (att.get("voiceNote") or not att.get("filename")):
                audio = (datei[1], datei[0])
            elif datei:
                files.append(datei)

    async def reply(m):
        await _signal_send(src, m)

    async def anhang(name, data, text=""):
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        await anfrage("Signal", "POST", f"{api}/v2/send", timeout=120, json={"message": text, "number": num, "recipients": [src],
                                                                            "base64_attachments": [f"data:{mime};filename={name};base64,{base64.b64encode(data).decode()}"]})

    async def reply_voice(ogg):
        await anhang("antwort.ogg", ogg)

    async def schicke(p, text):
        await anhang(re.sub(r"[;,]", "_", p.name), await _inhalt(p, 90, "Signal"), text)

    async def tippt():
        await anfrage("Signal", "PUT", f"{api}/v1/typing-indicator/{num}", json={"recipient": src})
    await handle("signal", src, src, env.get("sourceName") or src, dm.get("message") or "", reply, audio=audio, reply_voice=reply_voice, files=files, tippt=tippt, schicke=schicke)


async def _signal_send(chat, text):
    c = conf("signal")
    to = chat or (c.get("allowed") or [None])[0]
    if not to:
        raise RuntimeError(_t("keine freigegebene Signal-Nummer"))
    for part in kanaltext.schlicht(text, 6000):
        await anfrage("Signal", "POST", f"{c['api_url'].rstrip('/')}/v2/send", json={"message": part, "number": c["number"], "recipients": [to]})


# ================================================================== Start/Stop
RUNNERS = {"discord": _discord, "slack": _slack, "matrix": _matrix, "email": _email, "ntfy": _ntfy, "signal": _signal}
SENDERS = {"discord": _discord_send, "slack": _slack_send, "matrix": _matrix_send, "email": _email_send, "ntfy": _ntfy_send, "signal": _signal_send}


async def _safe(coro):
    try:
        await coro
    except Exception as e:
        swallowed()
        store.log(f"Kanal-Nachricht: {str(e) or type(e).__name__}", "error")


def restart(ch: str | None = None):
    for name in ([ch] if ch else CHANNELS):
        t = _tasks.pop(name, None)
        if t and not t.done():
            t.cancel()
        _st(name, running=False, error="", info="")
        if conf(name).get("enabled"):
            _tasks[name] = nebenbei(_supervise(name, RUNNERS[name]))


def laeuft(ch: str) -> bool:
    """Kümmert sich gerade jemand um diesen Kanal (auch wenn er auf den nächsten Versuch wartet)?"""
    t = _tasks.get(ch)
    return bool(t and not t.done())


def status() -> dict:
    from . import telegram
    out = {"telegram": {"running": telegram.status["running"], "error": telegram.status["error"], "info": telegram.status.get("bot", "")}}
    for ch in CHANNELS:
        out[ch] = STATUS.get(ch, {"running": False, "error": "", "info": ""})
    return out
