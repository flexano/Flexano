"""Telegram-Bot: mit Flexano vom Handy schreiben.

Einrichtung: Bei @BotFather einen Bot anlegen, Token im Dashboard eintragen, Telegram einschalten.
Dann dem Bot schreiben – beim ersten Mal erscheint im Dashboard eine Freigabe-Anfrage.

Hier steht nur, was Telegram besonders macht (Knöpfe, eine Nachricht, die sich beim Arbeiten aktualisiert, Alben). Der Ablauf einer
Nachricht – Befehle, Gespräche, Anhänge – ist derselbe wie bei allen Kanälen: channels.handle().
"""
from __future__ import annotations

import asyncio
import html as _html
import mimetypes
import re
import time
from contextvars import ContextVar
from pathlib import Path

import httpx

from . import channels, kanaltext, providers, store
from .config import settings
from .fehler import nebenbei, swallowed
from .i18n import t as _t

API = "https://api.telegram.org/bot{token}/{method}"
DATEI = "https://api.telegram.org/file/bot{token}/{path}"
GROESSTE = 20_000_000  # mehr gibt Telegram einem Bot nicht heraus
_task: asyncio.Task | None = None
status = {"running": False, "error": "", "bot": ""}
CHAT: ContextVar[int | None] = ContextVar("telegram_chat", default=None)  # aus welchem Chat kommt der Auftrag, der gerade läuft?
_FRAGEN: dict[str, tuple[int, int, str]] = {}  # offene Frage mit Knöpfen: ID → (Chat, Nachricht, Text)
_ALBEN: dict[str, list[dict]] = {}


class TelegramFehler(RuntimeError):
    def __init__(self, text: str, code: int = 0):
        super().__init__(text)
        self.code = code


def _token():
    return settings.secret("telegram_bot_token")


async def _ruf(method: str, timeout: float = 70, **kw):
    """Ein Aufruf der Bot-Schnittstelle. Bremst Telegram, wird so lange gewartet, wie es sagt. Fehlermeldungen enthalten nie die Adresse (darin steht der Token)."""
    tok = _token()
    if not tok:
        raise TelegramFehler(_t("Kein Telegram-Token"), 401)
    for versuch in range(4):
        try:
            r = await providers.http().post(API.format(token=tok, method=method), timeout=timeout, **kw)
            data = r.json()
        except (httpx.ConnectError, httpx.ConnectTimeout):  # nichts angekommen → gefahrlos noch einmal
            if versuch == 3 or method == "getUpdates":
                raise TelegramFehler(_t("{dienst} ist nicht erreichbar", dienst="Telegram")) from None
            await asyncio.sleep(1 + 2 * versuch)
            continue
        except httpx.HTTPError as e:
            raise TelegramFehler(_t("Verbindung zu Telegram abgebrochen") + f" ({type(e).__name__})") from None
        except ValueError:
            raise TelegramFehler(_t("{dienst} meldet {code}: {text}", dienst="Telegram", code=r.status_code, text=r.reason_phrase), r.status_code) from None
        if data.get("ok"):
            return data["result"]
        warten = (data.get("parameters") or {}).get("retry_after")
        if not warten or versuch == 3:
            raise TelegramFehler(data.get("description") or "Telegram-Fehler", data.get("error_code") or 0)
        await asyncio.sleep(min(60, float(warten) + .5))


async def api(method: str, **params):
    return await _ruf(method, json=params)


async def _text(method: str, html: str, schlicht: str, **kw) -> dict:
    """Formatierten Text senden oder ändern. Lehnt Telegram die Formatierung ab, geht derselbe Text schlicht hinaus."""
    try:
        return await api(method, text=html, parse_mode="HTML", **kw)
    except TelegramFehler as e:
        if e.code == 400 and "not modified" in str(e):
            return {}
        if e.code == 400 and re.search(r"parse|entit|tag", str(e), re.I):
            return await api(method, text=schlicht, **kw)
        raise


async def send(chat_id: int, text: str, **kw) -> list[int]:
    return [(await _text("sendMessage", h, s, chat_id=chat_id, **kw)).get("message_id") for h, s in kanaltext.telegram(text)]


def _ziel() -> int | None:
    """Der Chat, aus dem der Auftrag kam – sonst der, in dem du zuletzt geschrieben hast."""
    chat = CHAT.get() or settings.get("telegram.notify_chat") or (settings.get("telegram.allowed_users") or [None])[0]
    return int(chat) if chat else None


async def notify(text: str) -> str:
    chat = _ziel()
    if not chat or not _token():
        return _t("Telegram ist nicht eingerichtet.")
    try:
        await send(chat, text)
    except TelegramFehler as e:
        return str(e)
    return _t("Auf Telegram geschickt.")


# ------------------------------------------------------------------ Fragen mit Knöpfen
async def _wann_fragen(source: str) -> None:
    """Wurde am PC gefragt, bekommt er erst den Vortritt – das Handy soll nicht bei jeder Kleinigkeit brummen."""
    if source != "telegram":
        from . import push
        await asyncio.sleep(40 if push.watching() else 6)


async def ask_approval(aid: str, tool: str, reason: str, always: str = "immer", source: str = "telegram"):
    from .agent import APPROVALS
    chat = _ziel()
    if not chat or not _token() or not settings.get("telegram.enabled"):
        return
    await _wann_fragen(source)
    if aid not in APPROVALS:
        return
    zu_lang = len(reason) > channels.LAENGSTE_FRAGE
    teile = [_t("(Zu lang, um es hier zu zeigen. Ansehen und erlauben geht im Dashboard.)")] if zu_lang else kanaltext.teile(reason, 3600)
    # In einem Kasten und Zeichen für Zeichen: Wer etwas erlaubt, muss genau das sehen, was ausgeführt wird
    texte = [f"<pre>{_html.escape(t, quote=False)}</pre>" for t in teile] if not zu_lang else teile
    texte[0] = "🔐 <b>" + _html.escape(_t("Erlaubnis nötig ({tool}):", tool=tool), quote=False) + "</b>\n" + texte[0]
    knoepfe = [] if zu_lang else [{"text": "✅ " + _t("Erlauben"), "callback_data": f"ok:{aid}"}]
    if always and not zu_lang:
        knoepfe.append({"text": "♾ " + _t("Immer") if always == "immer" else "💬 " + _t("In diesem Gespräch"), "callback_data": f"always:{aid}"})
    knoepfe.append({"text": "❌ " + _t("Ablehnen"), "callback_data": f"no:{aid}"})
    for i, t in enumerate(texte):
        m = await api("sendMessage", chat_id=chat, text=t, parse_mode="HTML", **({"reply_markup": {"inline_keyboard": [knoepfe[:2], knoepfe[2:]] if len(knoepfe) > 2 else [knoepfe]}} if i == len(texte) - 1 else {}))
    _FRAGEN[aid] = (chat, m["message_id"], texte[-1])
    if CHAT.get():
        channels._waiting[("telegram", str(chat))] = aid  # ein getipptes „ja“ geht auch – aber nur für Fragen aus diesem Chat
    if aid not in APPROVALS:  # wurde in derselben Sekunde woanders beantwortet
        await erledigt(aid, None)


async def ask_question(qid: str, question: str, options: list, multi: bool = False, source: str = "telegram"):
    from .agent import QUESTIONS
    chat = _ziel()
    if not chat or not _token() or not settings.get("telegram.enabled"):
        return
    await _wann_fragen(source)
    if qid not in QUESTIONS:
        return
    kb = [] if multi else [[{"text": o[:60], "callback_data": f"q:{qid}:{i + 1}"}] for i, o in enumerate(options)]
    kb.append([{"text": "⏭ " + _t("Überspringen"), "callback_data": f"q:{qid}:-"}])
    if multi and options:
        question += "\n\n" + "\n".join(f"{i + 1}. {o}" for i, o in enumerate(options))
    hinweis = _t("Mehreres geht auch: Schreib die Nummern mit Komma, zum Beispiel 1,3.") if multi and options else \
        _t("(oder einfach eine eigene Antwort schreiben)") if options else _t("Schreib mir einfach deine Antwort.")
    html, schlicht = kanaltext.telegram(f"❓ {question[:3500]}\n\n{hinweis}")[0]
    m = await _text("sendMessage", html, schlicht, chat_id=chat, reply_markup={"inline_keyboard": kb})
    _FRAGEN[qid] = (chat, m["message_id"], html)
    if qid not in QUESTIONS:
        await erledigt(qid, None)


async def erledigt(fid: str, ergebnis) -> None:
    """Die Frage ist beantwortet (hier oder am PC) oder abgelaufen: Knöpfe weg, Ergebnis dazuschreiben."""
    frage = _FRAGEN.pop(fid, None)
    if not frage:
        return
    chat, nachricht, text = frage
    stand = {True: "✅ " + _t("Erlaubt."), False: "❌ " + _t("Abgelehnt."), None: "⌛ " + _t("Erledigt."), "": "⏭ " + _t("übersprungen")}.get(ergebnis) or \
        "✅ " + (_t("Gespeichert.") if "{{tresor:" in str(ergebnis) else str(ergebnis)[:300])
    try:
        await api("editMessageText", chat_id=chat, message_id=nachricht, text=f"{text}\n\n<b>{_html.escape(stand, quote=False)}</b>", parse_mode="HTML")
    except TelegramFehler:
        swallowed()


async def _knopf(cq: dict):
    """Ein Knopf wurde angetippt."""
    from .agent import resolve_approval, resolve_question
    daten = cq.get("data") or ""
    chat = ((cq.get("message") or {}).get("chat") or {}).get("id")

    async def ok(text: str):
        try:
            await api("answerCallbackQuery", callback_query_id=cq["id"], text=text)
        except TelegramFehler:  # nach einer Weile nimmt Telegram das nicht mehr an – der Knopf wirkt trotzdem
            swallowed()
    if not _allowed(cq["from"]["id"]):
        await ok(_t("Du bist hier nicht freigeschaltet."))
        return
    CHAT.set(chat)
    if daten == "tunnel:on":
        await ok(_t("Schalte ein …"))
        await _tunnel_then_call(chat)
    elif daten.startswith("cmd:"):
        _, name, val = daten.split(":", 2)
        await ok("✔")
        await run_command(chat, name, val)
    elif daten.startswith("q:"):
        _, qid, ans = daten.split(":", 2)
        await ok(_t("Danke!") if resolve_question(qid, "" if ans == "-" else ans) else _t("Schon beantwortet"))
    else:
        act, _, aid = daten.partition(":")
        if act in ("ok", "always", "no"):
            done = resolve_approval(aid, act != "no", act == "always")
            await ok({"ok": _t("Erlaubt"), "always": _t("Erlaubt, ab jetzt ohne Nachfrage"), "no": _t("Abgelehnt")}[act] if done else _t("Schon erledigt"))


# ------------------------------------------------------------------ Dateien
async def send_file(path, caption: str = ""):
    """Datei an den Nutzer schicken (Bilder als Foto, sonst als Dokument)."""
    chat, p = _ziel(), Path(path)
    if not chat or not _token() or not p.is_file():
        return
    if p.stat().st_size > 49_000_000:
        await send(chat, _t("„{name}“ ist zu groß für {dienst}. Du findest die Datei auf dem PC: {pfad}", name=p.name, dienst="Telegram", pfad=str(p)))
        return
    photo = p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and p.stat().st_size < 9_000_000
    inhalt = await asyncio.to_thread(p.read_bytes)
    for als_foto in ([True, False] if photo else [False]):  # sehr schmale oder riesige Bilder nimmt Telegram nur als Datei
        try:
            await _ruf("sendPhoto" if als_foto else "sendDocument", 120, data={"chat_id": str(chat), "caption": caption[:900]}, files={"photo" if als_foto else "document": (p.name, inhalt)})
            return
        except TelegramFehler as e:
            if not als_foto:
                store.log(f"Telegram Datei: {e}", "warn")


async def _laden(datei: dict, name: str) -> bytes | None:
    if (datei.get("file_size") or 0) > GROESSTE:
        raise TelegramFehler(_t("„{name}“ ist zu groß – Telegram gibt Bots nur Dateien bis 20 MB.", name=name))
    f = await api("getFile", file_id=datei["file_id"])
    try:
        r = await providers.http().get(DATEI.format(token=_token(), path=f["file_path"]), timeout=120)
    except httpx.HTTPError as e:
        raise TelegramFehler(_t("Verbindung zu Telegram abgebrochen") + f" ({type(e).__name__})") from None
    if r.status_code != 200:
        raise TelegramFehler(_t("{dienst} meldet {code}: {text}", dienst="Telegram", code=r.status_code, text=name), r.status_code)
    return r.content


def _angehaengt(msg: dict) -> list[tuple[str, dict]]:
    """Alles, was an der Nachricht hängt (außer Sprachnachrichten): [(Dateiname, Datei)]"""
    n, out = msg.get("message_id", 0), []
    if msg.get("photo"):
        out.append((f"foto_{n}.jpg", msg["photo"][-1]))
    for art in ("animation", "document", "audio", "video"):
        if (f := msg.get(art)) and not (art == "document" and msg.get("animation")):
            out.append((f.get("file_name") or f"{art}_{n}{mimetypes.guess_extension(f.get('mime_type') or '') or ''}", f))
    return out


# ------------------------------------------------------------------ Eine Nachricht, die sich beim Arbeiten aktualisiert
class Entwurf:
    """Erst der Plan mit Häkchen, dann die Antwort, während sie entsteht. Bei schnellen Antworten kommt gleich die fertige."""
    TAKT = 2.0  # öfter mag Telegram es nicht

    def __init__(self, chat_id: int):
        self.chat = chat_id
        self._neu()

    def _neu(self):
        self.id, self.schritte, self.stand, self.text = None, [], {}, ""
        self.zuletzt, self.offen, self.ende, self.task = 0.0, False, asyncio.Event(), None

    def _inhalt(self) -> tuple[str, str]:
        zeichen = {"done": "✅", "fail": "⚠️", "run": "▸"}
        plan = [f"{zeichen.get(self.stand.get(i), '▢')} {s['goal'][:120]}" for i, s in enumerate(self.schritte)]
        if plan:
            fertig = sum(v in ("done", "fail") for v in self.stand.values())
            return kanaltext.telegram(_t("Ich arbeite daran …") + (f" ({fertig}/{len(plan)})" if fertig else "") + "\n\n" + "\n".join(plan))[0]
        return kanaltext.telegram(self.text[:3800].rstrip() + " …")[0]

    async def melde(self, ev: dict):
        typ = ev["type"]
        if typ == "plan" and settings.get("chat.checklist", True):
            self.schritte, self.zuletzt = ev["steps"], 0
        elif typ == "step" and self.schritte:
            self.stand[ev["index"]] = "run" if ev["state"] == "start" else ("done" if ev.get("ok") else "fail")
        elif typ == "delta" and not self.schritte:
            if not self.zuletzt:
                self.zuletzt = time.time()  # erst nach einem Takt anfangen: Meist ist die Antwort bis dahin fertig
            self.text = ev["text"] if ev.get("reset") else self.text + ev["text"]
            if len(self.text) < 40 or len(self.text) > 3800:
                return
        elif typ == "progress" and settings.get("chat.progress_channels"):
            await send(self.chat, ev["text"][:1500])
            return
        else:
            return
        self.offen = True
        if not self.task or self.task.done():
            self.task = nebenbei(self._zeichnen())

    async def _zeichnen(self):
        while self.offen and not self.ende.is_set():
            warten = self.TAKT - (time.time() - self.zuletzt)
            if warten > 0:
                try:
                    await asyncio.wait_for(self.ende.wait(), warten)
                    return
                except asyncio.TimeoutError:
                    pass
            self.offen = False
            html, schlicht = self._inhalt()
            try:
                if self.id is None:
                    self.id = (await _text("sendMessage", html, schlicht, chat_id=self.chat)).get("message_id")
                else:
                    await _text("editMessageText", html, schlicht, chat_id=self.chat, message_id=self.id)
            except TelegramFehler:
                swallowed()
            self.zuletzt = time.time()

    async def fertig(self, antwort: str):
        self.ende.set()
        if self.task:
            await asyncio.wait([self.task], timeout=15)
        nachricht, plan = self.id, self.schritte
        teile = kanaltext.telegram(antwort)
        if nachricht and plan:  # der Plan bleibt stehen, die Antwort kommt als neue Nachricht (mit Ton)
            html, schlicht = kanaltext.telegram(_t("Fertig") + " ✔\n\n" + "\n".join(f"{'⚠️' if self.stand.get(i) == 'fail' else '✅'} {s['goal'][:120]}" for i, s in enumerate(plan)))[0]
        elif nachricht:
            html, schlicht = teile.pop(0)
        self._neu()
        if nachricht:
            try:
                await _text("editMessageText", html, schlicht, chat_id=self.chat, message_id=nachricht)
            except TelegramFehler:
                swallowed()
                if not plan:
                    teile.insert(0, (html, schlicht))
        for h, s in teile:
            await _text("sendMessage", h, s, chat_id=self.chat)


# ------------------------------------------------------------------ Nachrichten annehmen
def _allowed(uid) -> bool:
    return channels._allowed("telegram", str(uid))


async def _handle(msg: dict, weitere: list | None = None):
    """Eine Nachricht (bei einem Album: alle zusammen) bearbeiten."""
    chat_id, user = msg["chat"]["id"], msg.get("from") or {}
    uid, name = user.get("id"), (user.get("first_name", "") + " " + user.get("last_name", "")).strip()
    if not _allowed(uid):
        pending = settings.get("telegram.pending") or []
        if not any(p["id"] == uid for p in pending):
            settings.set("telegram.pending", [*pending, {"id": uid, "name": name, "username": user.get("username", ""), "ts": time.time()}][-15:])
        await send(chat_id, "👋 " + _t("Hallo! Du bist noch nicht freigeschaltet. Bitte im Flexano-Dashboard unter 'Telegram' freigeben."))
        return
    CHAT.set(chat_id)
    if not settings.get("telegram.notify_chat"):
        settings.set("telegram.notify_chat", chat_id)
    alle = [msg, *(weitere or [])]
    text = next((t for m in alle if (t := m.get("text") or m.get("caption"))), "")
    if status["bot"]:  # in Gruppen spricht man den Bot mit @Name an
        text = re.sub(rf"(?<!\S){re.escape(status['bot'])}\b", "", text).strip()
    if ort := msg.get("location"):
        text = (text + "\n" if text else "") + f"Mein Standort: {ort['latitude']}, {ort['longitude']}"
    if k := msg.get("contact"):
        text = (text + "\n" if text else "") + f"Kontakt: {k.get('first_name', '')} {k.get('last_name', '')}, {k.get('phone_number', '')}".replace(" ,", ",")
    audio, files = None, []
    stimme = msg.get("voice") or msg.get("video_note")
    try:
        if stimme:
            if not settings.get("telegram.voice", True):
                await send(chat_id, _t("Sprachnachrichten sind ausgeschaltet (Dashboard → Kanäle → Telegram)."))
                return
            audio = (await _laden(stimme, _t("Sprachnachricht")), "voice.ogg" if msg.get("voice") else "notiz.mp4")
        for m in alle:
            for dateiname, datei in _angehaengt(m):
                files.append((dateiname, await _laden(datei, dateiname)))
    except TelegramFehler as e:
        await send(chat_id, "⚠️ " + str(e))
        if not text and not files:
            return
    kopf = ""
    zitat = msg.get("reply_to_message") or {}
    if (zitiert := (msg.get("quote") or {}).get("text") or zitat.get("text") or zitat.get("caption")):  # „darauf antworten“: sonst weiß niemand, was mit „das“ gemeint ist
        from .features import untrusted
        kopf = f"[Bezieht sich auf diese Nachricht im Chat:]\n{untrusted(zitiert[:2000], 'einer früheren Nachricht')}\n\n"
    entwurf = Entwurf(chat_id)

    async def reply(t):
        await send(chat_id, t)

    async def tippt():
        await api("sendChatAction", chat_id=chat_id, action="typing")

    async def reply_voice(ogg):
        await _ruf("sendVoice", 120, data={"chat_id": str(chat_id)}, files={"voice": ("antwort.ogg", ogg, "audio/ogg")})

    async def befehl(n, wert):
        await run_command(chat_id, n, wert)

    async def vorher(t):
        return await _antwort(msg, t) or await _weitergeleitet(msg, t)
    await channels.handle("telegram", str(chat_id), str(uid), name, text, reply, audio=audio, reply_voice=reply_voice, files=files, kopf=kopf,
                          tippt=tippt, melde=entwurf.melde, antworte=entwurf.fertig, vorher=vorher, befehl=befehl, schicke=send_file)


async def _antwort(msg: dict, text: str) -> bool:
    """Wartet Flexano gerade auf eine Antwort? Dann ist diese Nachricht sie."""
    from .agent import latest_question, resolve_question
    q = latest_question()
    chat_id = msg["chat"]["id"]
    gestellt = _FRAGEN.get(q["id"]) if q else None
    if not gestellt or gestellt[0] != chat_id or not text or text.startswith("/") or not resolve_question(q["id"], text):  # nur was hier auch gefragt wurde
        return False
    if q.get("secret"):
        try:
            await api("deleteMessage", chat_id=chat_id, message_id=msg.get("message_id"))
        except TelegramFehler:
            swallowed()
            await send(chat_id, "🔐 " + _t("Sicher im Tresor gespeichert. Lösch bitte deine Nachricht hier noch selbst – das ging nicht."))
            return True
        await send(chat_id, "🔐 " + _t("Sicher im Tresor gespeichert (deine Nachricht habe ich gelöscht). Ich mache weiter."))
    else:
        await send(chat_id, "✅ " + _t("Danke, ich mache weiter."))
    return True


async def _weitergeleitet(msg: dict, text: str) -> bool:
    """Eine weitergeleitete Nachricht wertet der Assistent aus (Termine, Aufgaben, Antwortvorschläge)."""
    from . import assistent
    fwd, chat_id = assistent.forwarded_sender(msg), msg["chat"]["id"]
    if fwd is None or not text or not assistent.conf()["enabled"] or not assistent.conf()["telegram_forward"]:
        return False
    await api("sendChatAction", chat_id=chat_id, action="typing")
    try:
        it = assistent.add_message(text, fwd, "", "telegram", {"message_id": f"tg-{chat_id}-{msg.get('message_id')}"})
        it = await assistent.analyze(it["id"])
        await send(chat_id, assistent.telegram_reply_text(it))
    except Exception as e:
        swallowed()
        await send(chat_id, _t("Konnte die Nachricht nicht auswerten: {e}", e=e))
    return True


async def send_call_button(chat_id, text: str, link: dict):
    """„📞 Anrufen“-Knopf: öffnet den Anruf DIREKT IN TELEGRAM (Mini-App). Geht nur mit sicherer Adresse (Fernzugriff „Von überall“)."""
    url = link["url"]
    if url.startswith("https://") and not re.match(r"https://\d+\.\d+\.\d+\.\d+", url):  # echte https-Adresse (nicht das WLAN-Zertifikat)
        kb = {"inline_keyboard": [[{"text": "📞 " + _t("Anrufen – direkt hier in Telegram"), "web_app": {"url": url + "&tg=1"}}]]}
        try:
            await api("sendMessage", chat_id=chat_id, text=text, reply_markup=kb)
            return
        except TelegramFehler as e:
            store.log(f"Telegram-Anrufknopf: {e}", "warn")
    kb = {"inline_keyboard": [[{"text": "🌐 " + _t("Fernzugriff einschalten (einmalig ca. 30 MB laden)"), "callback_data": "tunnel:on"}]]}
    await api("sendMessage", chat_id=chat_id, reply_markup=kb,
              text=text.split("\n")[0] + "\n\n" + _t("Damit der Anruf direkt hier in Telegram klappt, braucht Flexano eine sichere Internet-Adresse (Fernzugriff „Von überall“). Tipp auf den Knopf – danach kommt der Anrufen-Knopf."))


async def run_command(chat_id, name: str, arg: str = ""):
    """Ein Menü-Befehl (/regler, /anruf …) – bei Auswahl-Befehlen ohne Wert mit Knöpfen zum Antippen."""
    from . import befehle

    async def reply(t):
        await send(chat_id, t)

    async def reply_call(link):
        await send_call_button(chat_id, "📞 " + _t("Hier geht's zum Anruf:"), link)
    await befehle.run(name, arg, ("telegram", str(chat_id)), {"sessions": channels._sessions, "regler": channels._regler, "staerke": channels._staerke}, reply, "telegram", reply_call)
    choices = next((ch for c, _, ch in befehle.COMMANDS if c == name), None)
    if choices and not arg:
        await api("sendMessage", chat_id=chat_id, text=_t("Antippen zum Ändern:"),
                  reply_markup={"inline_keyboard": [[{"text": _t(label), "callback_data": f"cmd:{name}:{v}"}] for v, label in choices]})


async def _tunnel_then_call(chat_id):
    from . import remote, call
    await send(chat_id, "🌐 " + _t("Schalte den Fernzugriff ein (beim ersten Mal 30–60 Sekunden) …"))
    st = await remote.start_tunnel()
    if not st.get("tunnel_url"):
        await send(chat_id, _t("Das hat leider nicht geklappt: {fehler}. Im Dashboard unter Fernzugriff nochmal probieren.", fehler=st.get("error") or _t("unbekannter Fehler")))
        return
    link = await call.start("Du wolltest telefonieren.", source="telegram", incoming=True)
    await send_call_button(chat_id, "✅ " + _t("Fernzugriff ist an.") + " 📞 " + _t("Jetzt anrufen:"), link)


async def register_menu():
    """Befehls-Menü bei Telegram anmelden (das „/“-Menü wie bei BotFather)."""
    from . import befehle
    try:
        await api("setMyCommands", commands=[{"command": c, "description": _t(d)[:256]} for c, d, _ in befehle.COMMANDS])
        await api("setChatMenuButton", menu_button={"type": "commands"})
        await api("setMyShortDescription", short_description=_t("Dein persönlicher KI-Assistent – schreiben, sprechen, telefonieren."))
    except TelegramFehler as e:
        store.log(f"Telegram-Menü: {e}", "warn")


async def _verbinden() -> bool:
    """Beim Hochfahren ist das Internet oft noch nicht da → so lange versuchen, bis es klappt. Nur ein falscher Token beendet das."""
    pause = 5
    while settings.get("telegram.enabled"):
        try:
            status.update(running=True, error="", bot="@" + (await api("getMe")).get("username", ""))
            store.log(f"Telegram verbunden als {status['bot']}")
            return True
        except TelegramFehler as e:
            falsch = e.code in (401, 404)
            text = _t("Telegram kennt diesen Bot-Token nicht. Bitte bei @BotFather nachsehen und neu eintragen.") if falsch else str(e)
            if text != status["error"]:
                store.log(f"Telegram: {text}", "error" if falsch else "warn")
            status.update(running=False, error=text)
            if falsch:
                return False
        await asyncio.sleep(pause)
        pause = min(300, pause * 2)
    return False


async def _poll():
    if not await _verbinden():
        return
    nebenbei(_safe(register_menu()))
    offset, fehler = 0, 0
    while settings.get("telegram.enabled"):
        try:
            ups = await api("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query"])
        except TelegramFehler as e:
            fehler += 1
            doppelt = e.code == 409
            status.update(running=fehler < 3, error=_t("Ein zweites Programm benutzt gerade denselben Bot (zum Beispiel Flexano auf einem anderen PC).") if doppelt else str(e))
            await asyncio.sleep(min(60, 3 * 2 ** min(fehler, 5)))
            continue
        if fehler:
            fehler = 0
            status.update(running=True, error="")
        for u in ups:
            offset = u["update_id"] + 1
            _annehmen(u)
    status["running"] = False


def _annehmen(u: dict) -> None:
    if "callback_query" in u:
        nebenbei(_safe(_knopf(u["callback_query"])))
        return
    m = u.get("message")
    if not m:
        return
    album = m.get("media_group_id")  # mehrere Bilder auf einmal kommen als einzelne Nachrichten
    if album and album in _ALBEN:
        _ALBEN[album].append(m)
    elif album:
        _ALBEN[album] = [m]
        nebenbei(_safe(_album(album)))
    else:
        nebenbei(_safe(_handle(m)))


async def _album(album: str):
    await asyncio.sleep(1.5)
    erste, *rest = _ALBEN.pop(album)
    await _handle(erste, rest)


async def _safe(coro):
    try:
        await coro
    except Exception as e:
        swallowed()
        store.log(f"Telegram-Nachricht: {str(e) or type(e).__name__}", "error")


def laeuft() -> bool:
    return bool(_task and not _task.done())


def restart():
    global _task
    if _task and not _task.done():
        _task.cancel()
    status.update(running=False, error="", bot="")
    if settings.get("telegram.enabled") and _token():
        _task = nebenbei(_poll())
