"""Server-Bereich: Sprache, Einrichtung und Fähigkeiten-Check.

Wird am Ende von server.py geladen und hängt seine Routen an dieselbe App.
"""
from __future__ import annotations

# ruff: noqa: F401  (gemeinsame Namen aus dem Server)
from ..fehler import nebenbei
from .. import neustart
from .. import voice as voice_mod
from ..server import (  # noqa: E402
    File,
    HTMLResponse,
    HTTPException,
    Request,
    UploadFile,
    _Resp,
    _login_cookie,
    _t,
    _token,
    app,
    asyncio,
    push_mod,
    settings,
    store,
)


# ------------------------------------------------------------------ Sprache


@app.get("/api/voice/options")
async def voice_options():
    return {**await asyncio.to_thread(voice_mod.options), "install_state": voice_mod.INSTALL_STATE, "wake_names": voice_mod.wake_names(alle=False)}


@app.post("/api/voice/tts")
async def voice_tts(body: dict):
    try:
        if body.get("engine"):  # bestimmte Stimme ausprobieren
            data, mime = await voice_mod.tts(body.get("text", ""), body.get("engine", ""), body.get("voice", ""))
        else:  # normal: eingestellte Stimme, bei Ausfall automatisch die nächste
            from .. import speech
            data, mime = await speech.speak(body.get("text", ""))
    except Exception as e:
        raise HTTPException(400, str(e)[:300])
    return _Resp(data, media_type=mime, headers={"Cache-Control": "no-store"})


@app.get("/api/voice/voices")
async def voice_voices(engine: str):
    if engine == "elevenlabs":
        return await voice_mod.elevenlabs_voices()
    return voice_mod.stimmen(engine)


@app.get("/api/speech")
async def speech_overview():
    from .. import speech
    return await asyncio.to_thread(speech.overview)


@app.post("/api/speech/discover")
async def speech_discover():
    from .. import speech
    await speech.discover(force=True)
    return await asyncio.to_thread(speech.overview)


@app.post("/api/voice/hear")
async def voice_hear(file: UploadFile = File(...), mode: str = "wake"):
    """Ein Stück Sprache: erkennen und (im Weckwort-Modus) prüfen, ob Flexano gerufen wurde."""
    audio, name = await file.read(), file.filename or "audio.webm"
    from .. import speaker
    try:
        who = await speaker.check(audio)
        if not who["ok"]:  # Stimmerkennung: das warst nicht du
            return {"text": "", "wake": False, "command": "", "not_you": True, "score": who.get("score")}
        text = await voice_mod.stt(audio, name)
    except Exception as e:
        raise HTTPException(400, str(e)[:300])
    if mode == "wake":
        wake, cmd = voice_mod.find_wake(text)
        return {"text": text, "wake": wake, "command": cmd}
    return {"text": text, "wake": True, "command": text}


# ---- Einrichtung & Fähigkeiten-Check (Dashboard-Assistent)
@app.get("/api/setup/state")
async def setup_state():
    from .. import einrichtung
    provs = settings.providers()
    has = [p for p, c in provs.items() if settings.api_keys(p) or c.get("custom") and c.get("no_key")] + list(settings.get("models.local") or [])
    if has and not settings.get("setup.done"):
        settings.set("setup.done", True)  # wer schon Keys, ein eigenes oder ein lokales Modell hat, braucht den Willkommens-Assistenten nicht
    return {"done": bool(settings.get("setup.done")), "has_ai": bool(has), "user_name": settings.get("general.user_name") or "",
            "providers": [{"id": p, "why": why, "label": provs[p]["label"], "url": provs[p].get("key_url", ""), "set": p in has}
                          for p, why in einrichtung.start_providers() if p in provs],
            "others": [{"id": p, "label": c["label"], "url": c.get("key_url", ""), "set": p in has} for p, c in provs.items()
                       if not c.get("no_key") and p not in dict(einrichtung.START_PROVIDERS)]}


@app.post("/api/setup/provider")
async def setup_provider(body: dict):
    """Key speichern und gleich mit einer echten Antwort testen."""
    from .. import einrichtung
    p = body.get("provider", "")
    if p not in settings.providers():
        raise HTTPException(400, _t("Unbekannter Anbieter"))
    if (body.get("key") or "").strip():
        return await einrichtung.add_and_test(p, body["key"])
    return await einrichtung.test_provider(p)


@app.post("/api/setup/auto")
async def setup_auto():
    from .. import einrichtung
    return {"done": await einrichtung.auto_assign()}


@app.post("/api/setup/done")
async def setup_done(body: dict):
    if body.get("user_name"):
        settings.set("general.user_name", body["user_name"].strip()[:60])
    settings.set("setup.done", True)
    return {"ok": True}


@app.get("/api/commands")
async def commands_list(where: str = "dashboard"):
    from .. import befehle
    return befehle.menu(where)


@app.get("/api/update")
async def update_check(force: int = 0):
    from .. import updater
    info = await asyncio.to_thread(updater.check, bool(force))
    return {**{k: v for k, v in info.items() if k != "expect"}, "last": updater.last(), "laeuft": updater.STAND["laeuft"]}


@app.get("/api/update/stand")
async def update_stand():
    """Wie weit ist das laufende Update? (für die Anzeige)"""
    from .. import updater
    return {"laeuft": updater.STAND["laeuft"], "zeilen": updater.STAND["zeilen"][-12:]}


@app.post("/api/update/apply")
async def update_apply():
    """Update einspielen, dann neu starten (der Wächter startet sofort mit der neuen Version)."""
    from .. import updater
    log = []
    try:
        res = await asyncio.to_thread(updater.apply, log.append)
    except Exception as e:
        raise HTTPException(400, str(e)[:400])
    if not res.get("nothing"):
        store.log(f"Update {res['from']} → {res['to']} – starte neu")
        neustart.bald()
    return {**res, "log": log}


@app.post("/api/update/rollback")
async def update_rollback():
    from .. import updater
    try:
        res = await asyncio.to_thread(updater.rollback, lambda m: None)
    except Exception as e:
        raise HTTPException(400, str(e)[:400])
    neustart.bald()
    return res


@app.get("/api/autostart")
async def autostart_get():
    from ..cli import AUTOSTART
    return {"on": AUTOSTART.exists()}


@app.post("/api/autostart")
async def autostart_set(body: dict):
    import argparse
    from .. import cli
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        cli.cmd_autostart(argparse.Namespace(aktion="an" if body.get("on") else "aus"))
    return {"on": cli.AUTOSTART.exists()}


@app.get("/api/faehigkeiten")
async def caps():
    from .. import faehigkeiten
    return faehigkeiten.summary()


@app.post("/api/faehigkeiten/fix")
async def caps_fix(body: dict):
    from .. import faehigkeiten
    return {"done": await faehigkeiten.auto_fix(include_downloads=bool(body.get("downloads"))), **faehigkeiten.summary()}


@app.get("/anruf/{cid}")
async def call_open(cid: str, request: Request, t: str = "", tg: str = ""):
    """Link aus Telegram/Push: prüft den Einmal-Schlüssel, meldet an und öffnet die Anruf-Seite."""
    from .. import call
    from fastapi.responses import RedirectResponse
    if not call.check(cid, t):
        return HTMLResponse("<meta charset=utf-8><meta name=viewport content='width=device-width'><body style='font:18px system-ui;padding:40px;text-align:center'>📞 "
                            + _t("Dieser Anruf ist abgelaufen.") + "<br><br><a href='/'>" + _t("Zu Flexano") + "</a></body>", status_code=410)
    r = RedirectResponse(f"/?anruf={cid}" + ("&tg=1" if tg else "") + "#voice", status_code=303)
    if _token():
        _login_cookie(r, request, "link")
    return r


@app.get("/api/call/{cid}")
async def call_info(cid: str):
    from .. import call
    i = call.info(cid)
    if not i:
        raise HTTPException(404, _t("Anruf nicht gefunden oder abgelaufen"))
    return i


@app.post("/api/call/{cid}")
async def call_update(cid: str, body: dict):
    from .. import call
    call.update(cid, **{k: v for k, v in body.items() if k in ("state", "session")})
    return {"ok": True}


@app.post("/api/call")
async def call_new(body: dict):
    """Anruf starten (z. B. Test-Anruf aus den Einstellungen)."""
    from .. import call
    return await call.start(body.get("reason") or _t("Das ist ein Test-Anruf. Hörst du mich gut?"), source="dashboard", ring=bool(body.get("ring", True)))


@app.post("/api/presence")
async def presence(body: dict):
    """Das Dashboard meldet, ob es gerade sichtbar ist (für „Push nur, wenn ich weg bin“)."""
    push_mod.seen(str(body.get("client", ""))[:40], bool(body.get("visible")))
    return {"ok": True}


@app.post("/api/push/test")
async def push_test():
    where = await push_mod.send("🔔 Test von Flexano", "So sehen Push-Nachrichten aus.", "test")
    return {"ok": True, "where": where}


_SUN: dict = {}


@app.get("/api/sun")
async def sun(place: str = ""):
    """Sonnenauf- und -untergang heute am Ort (für den automatischen Hell-/Dunkel-Modus)."""
    import httpx
    from datetime import date
    place = (place or settings.get("appearance.place") or "").strip()
    if not place:
        return {"ok": False, "error": _t("Kein Ort eingestellt")}
    key = f"{place.lower()}|{date.today()}"
    if key in _SUN:
        return _SUN[key]
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            g = (await c.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": place, "count": 1, "language": "de"})).json()
            if not g.get("results"):
                return {"ok": False, "error": _t("Ort „{ort}“ nicht gefunden", ort=place)}
            r = g["results"][0]
            w = (await c.get("https://api.open-meteo.com/v1/forecast", params={"latitude": r["latitude"], "longitude": r["longitude"],
                 "daily": "sunrise,sunset", "timezone": "auto", "forecast_days": 1, "timeformat": "unixtime"})).json()
        out = {"ok": True, "place": f"{r['name']}" + (f", {r.get('admin1')}" if r.get("admin1") else ""),
               "sunrise": w["daily"]["sunrise"][0], "sunset": w["daily"]["sunset"][0]}
        _SUN.clear()
        _SUN[key] = out
        return out
    except Exception as e:
        return {"ok": False, "error": _t("Sonnenzeiten nicht abrufbar: {e}", e=e)[:200]}


@app.get("/api/voice/speaker")
async def speaker_status():
    from .. import speaker
    return speaker.status()


@app.post("/api/voice/speaker/install")
async def speaker_install():
    from .. import speaker
    nebenbei(speaker.install())
    return {"ok": True}


@app.post("/api/voice/speaker/enroll")
async def speaker_enroll(files: list[UploadFile] = File(...)):
    from .. import speaker
    try:
        return await speaker.enroll([(await f.read(), f.filename or "probe.webm") for f in files[:8]])
    except Exception as e:
        raise HTTPException(400, str(e)[:300])


@app.post("/api/voice/speaker/test")
async def speaker_test(file: UploadFile = File(...)):
    from .. import speaker
    try:
        s = await speaker.score(await file.read())
    except Exception as e:
        raise HTTPException(400, str(e)[:300])
    return {"score": s, "threshold": speaker.schwelle(), "ok": s is not None and s >= speaker.schwelle()}


@app.delete("/api/voice/speaker")
async def speaker_forget():
    from .. import speaker
    speaker.forget()
    settings.set("voice.speaker_lock", False)
    return {"ok": True}


@app.post("/api/voice/addressed")
async def voice_addressed(body: dict):
    """Beim Dazwischenreden: War der Satz für Flexano gemeint – oder für jemand anderen?"""
    return await voice_mod.addressed(body.get("text", ""), body.get("said", ""), body.get("question", ""), bool(body.get("working")))


@app.post("/api/voice/install")
async def voice_install(body: dict):
    what = str(body.get("what") or "")
    if what not in voice_mod.INSTALLIERBAR:
        raise HTTPException(400, _t("Das lässt sich hier nicht installieren."))
    nebenbei(voice_mod.install(what, str(body.get("voice") or "")))
    return {"ok": True}
