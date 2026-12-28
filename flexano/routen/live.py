"""Server-Bereich: Live-Steuerung (Bildschirm sehen und bedienen).

Wird am Ende von server.py geladen und hängt seine Routen an dieselbe App.
"""
from __future__ import annotations

import asyncio
import re
import time

from fastapi import File, UploadFile
from fastapi.responses import Response

from .. import denken, extras, hoeren, live, live_privat, micanzeige
from ..config import settings
from ..server import HTTPException, Request, _t, app


OPTS = {"brain": ("lokal", "gratis", "cloud"), "assistant": (True, False), "mouse": (True, False), "mic_after": ("an", "aus"), "voice_wait": (0, 1, 3), "mic_off_minutes": (10, 60, 0)}


def _on():
    if not extras.enabled("live"):
        raise HTTPException(403, _t("Die Live-Steuerung ist ausgeschaltet (Einstellungen → Extra-Funktionen)."))


@app.get("/api/live")
async def live_state():
    _on()
    s = live.get()
    return {**s.public(img=True), "models": live.models(), "text_models": live.live_liste.models(), "problem": s.allowed() if s.state == "aus" else "",
            "blocked": live_privat.entries(), "local": live.live_lokal.on(), "head": live.live_kopf.refs() if live.live_kopf.on() else [], "ear": hoeren.ready(), "brain": denken.ready(), "voice": bool(hoeren.piper_voice()),
            "opts": {k: settings.get(f"live.{k}") for k in ("brain", "assistant", "mouse", "mic_after", "voice_wait")} | {"mic_off_minutes": settings.get("voice.mic_off_minutes")}}


@app.post("/api/live/opts")
async def live_opts(body: dict):
    """Schalter auf der Live-Seite."""
    _on()
    for k, ok in OPTS.items():
        if k in body:
            if body[k] not in ok or isinstance(body[k], bool) != isinstance(ok[0], bool):
                raise HTTPException(400, _t("Diesen Wert gibt es nicht."))
            settings.set("voice.mic_off_minutes" if k == "mic_off_minutes" else f"live.{k}", body[k])
    return await live_state()


@app.post("/api/live/warm")
async def live_warm():
    _on()
    try:
        await live.warm()
    except Exception as e:
        raise HTTPException(400, _t("Spracherkennung: {e}", e=e))
    return {"ok": True}


@app.post("/api/live/blocked")
async def live_blocked(body: dict):
    """Programm sperren (add) oder wieder freigeben (remove). Passwort-Manager sind fest gesperrt und stehen nicht in der Liste."""
    _on()
    cur, add, rem = live_privat.entries(), str(body.get("add") or "").strip()[:80], str(body.get("remove") or "")
    known = True
    if add:
        if len(live_privat.norm(add)) < 3:
            raise HTTPException(400, _t("Der Name ist zu kurz."))
        known = bool(live.live_apps.find(add, strict=True)) if live.live_apps.supported() else True
        if live_privat.norm(add) not in map(live_privat.norm, cur):
            cur.append(add)
    settings.set("live.blocked", [x for x in cur if x != rem])
    return {"blocked": live_privat.entries(), "known": known}


@app.post("/api/live/start")
async def live_start(body: dict):
    _on()
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, _t("Sag mir erst, was ich tun soll."))
    why = await live.get().start(text[:2000], str(body.get("mode") or "machen"))
    if why:
        raise HTTPException(409, why)
    return live.get().public()


@app.post("/api/live/say")
async def live_say(body: dict):
    await live.get().say(str(body.get("text") or "")[:2000])
    return live.get().public()


@app.post("/api/live/stimme")
async def live_is_voice(file: UploadFile = File(...)):
    """Redet da gerade jemand – oder ist es ein Ton? Entscheidet, ob Flexano beim Vorlesen verstummt. Bleibt auf diesem PC, wird nicht gespeichert."""
    try:
        return {"voice": await asyncio.to_thread(hoeren.is_voice, await file.read())}
    except Exception as e:
        raise HTTPException(400, str(e)[:200])


@app.post("/api/live/vorlesen")
async def live_say_aloud(body: dict):
    """Mit der Stimme auf diesem PC vorlesen"""
    text = re.sub(r"https?://\S+", "", str(body.get("text") or ""))[:1500].strip()
    if not text or not hoeren.piper_voice():
        raise HTTPException(400, _t("Keine Stimme auf diesem PC gefunden."))
    try:
        return Response(await asyncio.to_thread(hoeren.say, text), media_type="audio/wav", headers={"Cache-Control": "no-store"})
    except Exception as e:
        raise HTTPException(400, str(e)[:200])


@app.post("/api/live/voice")
async def live_voice(body: dict):
    """Gesprochene Ansage – kommt vom Mikrofon und ist deshalb auch während Flexanos eigener Klicks erlaubt. Ein „Ja“ zählt
    nur, wenn der Nutzer ein Programm öffnen wollte, das er selbst genannt hat. Alles andere (Senden, Löschen, Terminal-Eingaben …) gibt es
    nur per Knopf, sonst könnte ein Video im Hintergrund etwas erlauben. ago: vor wie vielen Sekunden fertig gesprochen wurde."""
    s, text = live.get(), str(body.get("text") or "")[:2000].strip()
    q = s.question or {}
    if live.QUIET.match(text):  # „Hör auf zu reden“ beendet nur das Vorlesen
        return {**s.public(), "ignored": True, "quiet": True}
    if live.own_voice(text, str(body.get("over") or "")):  # das war Flexanos eigene Stimme aus dem Lautsprecher
        return {**s.public(), "ignored": True, "echo": True}
    if s.dictating is not None and q.get("kind") != "erlauben":
        from ..live_diktat import zaehlt
        if zaehlt(text):
            await s.say(text)
        return s.public()
    if s.state == "frage" and q.get("kind") == "erlauben" and live.agrees(text, q.get("voice") or ""):
        if not q.get("voice"):
            return {**s.public(), "button": True}
        try:
            ago = min(30.0, max(0.0, float(body.get("ago") or 0)))
        except (TypeError, ValueError):
            ago = 30.0
        if time.time() - ago - q["ts"] < 0.5:  # gesprochen, bevor die Frage zu sehen war: gilt nicht ihr
            return {**s.public(), "early": True}
        await s.answer(True)
        return {**s.public(), "allowed": True}
    if s.state == "frage" and q.get("kind") == "erlauben":
        if re.fullmatch(r"\W*(9|neun|nei|nö|nee|ne)\W*", text, re.I) or (re.match(r"\W*nein\b", text, re.I) and live.unclear(text)):
            text = "Nein"  # so verhört sich ein kurzes „Nein“ („9“, „Nein, das passt“) – im Zweifel nichts tun
        elif live.unclear(text):
            return {**s.public(), "early": True}
    if s.state == "aus":
        if live.STOP.match(text) or live.NO.match(text):  # „Stopp“/„Nein“ ist kein Auftrag, bricht aber einen gerade angezeigten ab
            return {**s.public(), "ignored": True, "cancel": True}
        # Nichts läuft: Gesprochenes startet nie direkt. Füllsel fallen weg, sonst zeigt das Dashboard den Text kurz an
        # (zum Abbrechen) und startet erst danach über /api/live/start.
        return {**s.public(), "ignored": True} if live.filler(text) else {**s.public(), "confirm": text}
    if live.filler(text) and not (s.state == "frage" and (s.question or {}).get("kind") == "frage"):
        return {**s.public(), "ignored": True}  # „ja, ja“ unterbricht die Arbeit nicht – eine Antwort auf eine Rückfrage schon
    await s.say(text)
    return s.public()


@app.post("/api/live/answer")
async def live_answer(body: dict):
    await live.get().answer(bool(body.get("ok")))
    return {"ok": True}


@app.post("/api/live/pause")
async def live_pause():
    await live.get().pause(_t("Pause."))
    return live.get().public()


@app.post("/api/live/resume")
async def live_resume():
    await live.get().resume()
    return live.get().public()


@app.post("/api/live/stop")
async def live_stop():
    await live.get().stop()
    return live.get().public()


@app.post("/api/mic")
async def mic_state(request: Request, body: dict):
    """Das Dashboard meldet, dass sein Mikrofon läuft → rotes Schild auf dem Bildschirm (nur für Fenster auf diesem PC, nicht fürs Handy)."""
    if request.client and request.client.host in ("127.0.0.1", "::1") and not any(h in request.headers for h in ("x-forwarded-for", "cf-connecting-ip", "forwarded")):
        await micanzeige.report(str(body.get("id") or "?")[:40], bool(body.get("on")))
    return {"ok": True}
