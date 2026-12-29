"""Lokaler Server: Dashboard + API."""
from __future__ import annotations
from .fehler import Eingabefehler, gemerkt, nebenbei, swallowed

import asyncio
import hashlib
import hmac
import ipaddress
import json
import re
import secrets as _secrets
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import time as _time

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from .config import OPTIONEN, PROVIDERS, SCHEMA, SECRET_NAMES, settings, WORKSPACE, SKILLS_DIR, DATA
from . import i18n, push as push_mod
from .i18n import t as _t
from . import agent as agent_mod, ausloeser, automatisch, automation, channels, devkit, doctor, extensions, features, mcp, migrate, providers, schlafen, scheduler, store, takt, telegram
from . import ablage, neustart, ordnen, papierkorb, sicherung, strom
from . import research, featurebau, grundlagen  # noqa: F401  (Werkzeuge deep_research, feature_build, network/ssh/adb/http_request)
from .tools import TOOLS, active_tools
from . import extras, live

WEB = Path(__file__).parent / "web"
_listeners: set[asyncio.Queue] = set()


async def broadcast(ev: dict):
    for q in list(_listeners):
        try:
            q.put_nowait(ev)
        except asyncio.QueueFull:  # dieses Fenster liest seit Langem nicht mehr mit: Verbindung schließen, es meldet sich dann neu und holt alles nach
            _listeners.discard(q)
            q.get_nowait()
            q.put_nowait(None)


push_mod.BROADCAST = broadcast


@asynccontextmanager
async def lifespan(app):
    tasks = [asyncio.create_task(scheduler.loop(broadcast)), asyncio.create_task(automation.loop(broadcast))]
    telegram.restart()
    from . import speech as _speech
    nebenbei(_speech.discover())
    from . import remote as _rem
    nebenbei(_rem.autostart_tunnel())
    channels.restart()
    devkit.write_guide_and_helpers()
    await extensions.load_all()
    tasks.append(asyncio.create_task(devkit.watch(broadcast)))
    tasks.append(asyncio.create_task(migrate.loop()))

    async def first_check():
        await asyncio.sleep(8)
        rep = await doctor.run(fix=True, live=True, test_models=False)
        fixed = [f for f in rep["findings"] if f["fixed"]]
        if fixed:
            await broadcast({"type": "job_done", "name": "🩺 " + _t("Doktor"), "text": _t("Selbst repariert:") + " " + "; ".join(f["name"] for f in fixed)})
    nebenbei(first_check())
    nebenbei(mcp.start_all())
    store.log("Flexano gestartet")
    yield
    try:  # Tunnel beim Beenden mitnehmen (startet beim nächsten Start von selbst wieder, wenn er an war)
        _rem.zumachen()
    except Exception:
        swallowed()
    for t in tasks:
        t.cancel()
    await asyncio.gather(mcp.stop_all(), browser_mod.close(), return_exceptions=True)


app = FastAPI(title="Flexano", lifespan=lifespan)


def _token():
    """Ist ein Passwort gesetzt? (Kennung des Passworts – Anmeldungen hängen daran, ein neues Passwort meldet alle ab.)"""
    pw = settings.get("server.password") or ""
    return hashlib.sha256(("flexano:" + pw).encode()).hexdigest() if pw else ""


# ------------------------------------------------------------------ Anmeldung & Schutz
# Jede Anmeldung bekommt ein eigenes, zufälliges Sitzungs-Token. Gespeichert wird nur dessen Hash.
SESSIONS_FILE = DATA / "sessions.json"
SESSION_DAYS = 90
_LOGIN_FAILS: dict[str, list[float]] = {}
BREMSE = 1.0  # Sekunden Wartezeit nach einem falschen Passwort oder Kopplungs-Code (bremst Durchprobieren)


def _load_sessions() -> dict:
    d = ablage.read_json(SESSIONS_FILE, {})
    now, pw = time.time(), _token()
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("exp", 0) > now and pw and v.get("pw") == pw}


def _save_sessions(d: dict):
    ablage.write_json(SESSIONS_FILE, d, private=True, indent=None)


def _new_session(request: Request | None, kind: str = "password") -> str:
    tok = _secrets.token_urlsafe(32)
    d = _load_sessions()
    d[hashlib.sha256(tok.encode()).hexdigest()] = {
        "pw": _token(), "created": time.time(), "exp": time.time() + SESSION_DAYS * 86400, "kind": kind,
        "agent": ((request.headers.get("user-agent") if request else "") or "")[:160]}
    _save_sessions(d)
    return tok


def _session_ok(tok: str | None) -> bool:
    if not tok or not _token():
        return False
    return hashlib.sha256(tok.encode()).hexdigest() in _load_sessions()


def _login_cookie(r, request: Request, *how):
    r.set_cookie("flexano_auth", _new_session(request, *how), httponly=True, samesite="strict",
                 max_age=SESSION_DAYS * 86400, secure=request.url.scheme == "https" or _via_tunnel(request))


def _logged_in(request: Request) -> bool:
    return _session_ok(request.cookies.get("flexano_auth")) or _session_ok(request.headers.get("x-flexano-token"))


# ---------------- Tunnel: so sicher wie möglich
_ALL_FAILS: list[float] = []  # Fehlversuche ALLER Absender (gegen Angriffe von vielen Adressen gleichzeitig)
GLOBAL_LIMIT = 30


def _via_tunnel(request: Request) -> bool:
    """Kommt die Anfrage über den Cloudflare-Tunnel (also aus dem Internet)?"""
    return bool(request.headers.get("cf-connecting-ip"))


def _session_kind(request: Request) -> str:
    d = _load_sessions()
    for tok in (request.cookies.get("flexano_auth"), request.headers.get("x-flexano-token")):
        if tok:
            h = hashlib.sha256(tok.encode()).hexdigest()
            s = d.get(h)
            if s:
                if s.get("kind"):
                    return s["kind"]
                # Anmeldungen von vor diesem Update: gekoppelte Handys erkennen (die sollen nicht ausgesperrt werden)
                return "device" if any(x.get("session") == h for x in handy.devices()) else "password"
    return ""


def _tunnel_password_allowed() -> bool:
    return bool(settings.get("remote.tunnel_password", False))


def _global_locked() -> bool:
    now = time.time()
    _ALL_FAILS[:] = [x for x in _ALL_FAILS if now - x < 3600]
    return len(_ALL_FAILS) >= GLOBAL_LIMIT


def _global_fail(what: str, request: Request):
    _ALL_FAILS.append(time.time())
    if len(_ALL_FAILS) == GLOBAL_LIMIT:
        _security_alert("🛡 Anmeldung gesperrt", f"{GLOBAL_LIMIT} Fehlversuche ({what}) in einer Stunde – Anmelden und Koppeln von außen ist für "
                                                  f"eine Stunde gesperrt. Letzter Versuch von {_client_id(request)}.")


def _fehlversuch(who: str) -> None:
    """Merken, wer sich gerade vertan hat (für die Sperre nach zehn Versuchen in 15 Minuten)."""
    now = time.time()
    for k, zeiten in list(_LOGIN_FAILS.items()):  # Altes vergessen – sonst wächst die Liste mit jeder neuen Adresse
        if all(now - t > 900 for t in zeiten):
            _LOGIN_FAILS.pop(k, None)
    _LOGIN_FAILS[who] = [t for t in _LOGIN_FAILS.get(who, []) if now - t < 900] + [now]


def _security_alert(title: str, text: str):
    """Sofort Bescheid geben (PC + Handy-App + eingestellte Kanäle)."""
    store.log(f"{title}: {text}", "warn")
    try:
        from . import channels
        nebenbei(channels.deliver(title, text, settings.get("remote.alert_target") or "dashboard", "", broadcast))
    except Exception:
        swallowed()


def _client_id(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _am_pc(request: Request) -> bool:
    """Kommt die Anfrage wirklich von diesem PC (nicht über Tunnel, WLAN oder einen fremden Namen)?"""
    return bool(request.client and request.client.host in ("127.0.0.1", "::1") and _host_ok(request)
                and not (request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")))


def _host_ok(request: Request) -> bool:
    """Schutz vor DNS-Rebinding: Am eigenen PC ohne Login nur unter Adressen, die keine fremde Webseite kontrollieren kann
    (localhost, IP-Adressen, *.local) – oder unter Namen, die in den Einstellungen freigegeben sind."""
    h = (request.headers.get("host") or "").strip().lower()
    if h.startswith("["):
        h = h[1:h.find("]")] if "]" in h else h[1:]
    elif h.count(":") == 1:
        h = h.rsplit(":", 1)[0]
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost") or h.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    extra = settings.get("server.allowed_hosts") or []
    if isinstance(extra, str):
        extra = extra.replace(";", ",").split(",")
    return h in {str(x).strip().lower() for x in extra if str(x).strip()}


def _cross_site(request: Request) -> bool:
    """Kommt die Anfrage von einer fremden Webseite (CSRF)? Browser verraten das in Sec-Fetch-Site und Origin."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        from urllib.parse import urlparse
        o = urlparse(origin)
        return origin == "null" or (o.netloc or "").lower() != (request.headers.get("host") or "").lower()
    return False


@app.exception_handler(Eingabefehler)
async def eingabefehler(request: Request, exc: Eingabefehler):
    return JSONResponse({"detail": str(exc)}, 400)


@app.exception_handler(Exception)
async def unerwartet(request: Request, exc: Exception):
    """Ein Fehler in Flexano selbst: im Protokoll steht wo, im Dashboard was – statt nur „Internal Server Error“."""
    where = gemerkt(exc, "Server")
    store.log(f"Fehler bei {request.method} {request.url.path} in {where}: {type(exc).__name__}: {exc}", "error")
    return JSONResponse({"detail": _t("Da ist in Flexano etwas schiefgegangen ({was}). Es steht im Protokoll.", was=f"{type(exc).__name__}, {where}")}, 500)


@app.middleware("http")
async def sprache(request: Request, call_next):
    """Sprache der Oberfläche für diese Anfrage merken (Kopfzeile von app.js)."""
    lang = i18n.norm(request.headers.get("x-flexano-lang"))
    tok = i18n.REQUEST_LANG.set(lang) if lang else None
    try:
        return await call_next(request)
    finally:
        if tok:
            i18n.REQUEST_LANG.reset(tok)


@app.middleware("http")
async def auth(request: Request, call_next):
    tok = _token()
    p = request.url.path
    api = p.startswith("/api/")
    # Ausnahmen: Webhooks (Geheimwort) und die Rückkehr von einer App-Anmeldung (kommt vom Dienst, geschützt durch
    # ein einmaliges, zufälliges „state“ – ohne laufende Anmeldung passiert dort nichts)
    if api and not p.startswith("/api/hook/") and p != "/api/apps/oauth/callback" and _cross_site(request):
        return JSONResponse({"error": _t("Anfrage von einer fremden Webseite blockiert.")}, status_code=403)
    loopback = bool(request.client and request.client.host in ("127.0.0.1", "::1"))
    proxied = bool(request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for"))
    here = _am_pc(request)
    if p.startswith("/api/dev/"):
        dev = settings.secret("dev_token")
        given = request.headers.get("x-flexano-dev-token", "")
        if dev and given and hmac.compare_digest(given, dev):
            return await call_next(request)
        if not dev and here and not tok:
            return await call_next(request)  # nur auf diesem PC ohne Passwort: frei
        if _logged_in(request):
            return await call_next(request)
        return JSONResponse({"error": _t("Entwickler-Schlüssel fehlt oder falsch (Dashboard → Werkstatt → Entwickeln mit …)")}, status_code=401)
    # Klickt die Live-Steuerung gerade selbst, darf von diesem PC aus nichts freigegeben oder verstellt werden (Stopp geht immer)
    if (loopback and not proxied and api and request.method not in ("GET", "HEAD") and live.own_click()
            and p not in ("/api/live/stop", "/api/live/pause", "/api/live/voice", "/api/live/stimme", "/api/live/vorlesen", "/api/transcribe", "/api/voice/tts", "/api/mic")):
        return JSONResponse({"error": _t("Flexano klickt gerade selbst. Bewege kurz die Maus (dann macht es Pause) und versuch es nochmal.")}, status_code=409)
    if here and not settings.get("server.login_local"):
        return await call_next(request)  # am eigenen PC kein Login nötig (Fernzugriff braucht das Passwort)
    if api and p not in ("/api/login", "/api/handy/verbinden") and not p.startswith("/api/hook/"):
        if not tok:  # Zugriff von außen ohne gesetztes Passwort: niemals offen
            return JSONResponse({"error": _t("Zugriff von außen ist erst mit Passwort möglich (am PC: Einstellungen → Server).")}, status_code=403)
        if not _logged_in(request):
            return JSONResponse({"error": "login"}, status_code=401)
        # Über den Tunnel (aus dem Internet): nur gekoppelte Geräte und Einmal-Links – Passwort-Anmeldungen nur, wenn erlaubt
        if _via_tunnel(request) and _session_kind(request) == "password" and not _tunnel_password_allowed():
            return JSONResponse({"error": "login", "detail": _t("Über den Tunnel geht es nur mit der gekoppelten Flexano-App.")}, status_code=401)
    return await call_next(request)


def _einbetten() -> str:
    """Wer darf Flexano in einer eigenen Seite zeigen? Nur Flexano selbst, Telegram (Mini-App), VS Code und freigegebene Adressen.
    Sonst könnte eine fremde Webseite das Dashboard unsichtbar über einen Knopf legen und den Klick umlenken."""
    extra = settings.get("server.allowed_hosts") or []
    namen = extra.replace(";", ",").split(",") if isinstance(extra, str) else extra
    frei = [n for n in (str(x).strip().lower() for x in namen) if n and n.isascii() and all(z.isalnum() or z in ".-" for z in n)]
    return " ".join(["frame-ancestors 'self' https://web.telegram.org https://*.telegram.org vscode-webview:", *(f"http://{n}:* https://{n}:*" for n in frei)])


@app.middleware("http")
async def sicherheits_kopfzeilen(request: Request, call_next):
    """Browser-Schutz für jede Antwort (als letzte Schicht registriert = gilt auch für Ablehnungen der Anmelde-Prüfung); über den Tunnel zusätzlich: nur noch verschlüsselt (HSTS)."""
    r = await call_next(request)
    r.headers.setdefault("X-Content-Type-Options", "nosniff")
    r.headers.setdefault("Referrer-Policy", "no-referrer")
    r.headers.setdefault("Permissions-Policy", "geolocation=(), payment=(), usb=()")
    r.headers.setdefault("Content-Security-Policy", _einbetten())
    if _via_tunnel(request):
        r.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        r.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    return r


@app.post("/api/login")
async def login(body: dict, request: Request):
    pw = settings.get("server.password") or ""
    who, now = _client_id(request), time.time()
    tunnel = _via_tunnel(request)
    if tunnel and not _tunnel_password_allowed():
        raise HTTPException(403, _t("Über den Tunnel ist die Anmeldung mit Passwort aus Sicherheitsgründen aus. Nutze die gekoppelte "
                                    "Flexano-App – oder erlaube es am PC unter Fernzugriff → Sicherheit."))
    if tunnel and _global_locked():
        raise HTTPException(429, _t("Zu viele Fehlversuche – Anmelden von außen ist für eine Stunde gesperrt."))
    fails = [t for t in _LOGIN_FAILS.get(who, []) if now - t < 900]
    if len(fails) >= 10:
        raise HTTPException(429, _t("Zu viele Versuche. Bitte in 15 Minuten nochmal."))
    given = str(body.get("password") or "")
    if not pw or not hmac.compare_digest(given.encode(), pw.encode()):
        _fehlversuch(who)
        if tunnel or not (request.client and request.client.host in ("127.0.0.1", "::1")):
            _global_fail("Passwort", request)
        await asyncio.sleep(BREMSE)
        raise HTTPException(401, _t("Falsches Passwort"))
    _LOGIN_FAILS.pop(who, None)
    r = JSONResponse({"ok": True})
    _login_cookie(r, request)
    if tunnel:
        _security_alert("🔐 Neue Anmeldung über den Tunnel", f"Mit Passwort von {who} ({(request.headers.get('user-agent') or '?')[:80]}). "
                                                            "Warst du das nicht: am PC unter Fernzugriff ein neues Passwort erzeugen (meldet alle ab).")
    return r


@app.post("/api/logout")
async def logout(request: Request, body: dict | None = None):
    """Abmelden – mit {"all": true} auf allen Geräten."""
    d = _load_sessions()
    if (body or {}).get("all"):
        d = {}
    else:
        c = request.cookies.get("flexano_auth")
        if c:
            d.pop(hashlib.sha256(c.encode()).hexdigest(), None)
    _save_sessions(d)
    r = JSONResponse({"ok": True})
    r.delete_cookie("flexano_auth")
    return r


@app.get("/")
async def index(request: Request):
    # Am eigenen PC über die WLAN-Adresse geöffnet? → localhost (dort gehen Mikrofon & Kamera ohne Warnung)
    try:
        from . import remote as _rm
        me, host = _rm.lan_ip(), (request.url.hostname or "")
        if request.client and request.client.host == me and host == me and request.url.scheme == "http":
            from fastapi.responses import RedirectResponse
            return RedirectResponse(f"http://localhost:{request.url.port or 8765}/" + (("?" + request.url.query) if request.url.query else ""), status_code=307)
    except Exception:
        swallowed()
    # Skript direkt einbetten (Werbeblocker blockieren sonst manchmal app.js)
    html = (WEB / "index.html").read_text("utf-8")
    from .oberflaeche import js_bundle
    js = js_bundle().replace("</script", "<\\/script")
    html = html.replace('<script src="/web/app.js"></script>', f"<script>\n{js}\n</script>")
    icons = WEB / "vendor" / "icons.svg"
    if icons.exists():  # Symbole direkt einbetten
        html = html.replace("<body>", "<body>\n" + icons.read_text("utf-8"), 1)
    # Aussehen schon beim Laden setzen (kein Flackern)
    if request.query_params.get("tg") or "Telegram" in (request.headers.get("user-agent") or ""):  # als Mini-App in Telegram geöffnet
        html = html.replace("</head>", '<script src="https://telegram.org/js/telegram-web-app.js"></script>\n</head>', 1)
    # Sprache: Einstellung, sonst Browser, sonst System
    lang = i18n.norm(settings.get("general.ui_language"))
    if not lang:
        al = (request.headers.get("accept-language") or "").split(",")
        lang = next((n for n in (i18n.norm(x.split(";")[0]) for x in al) if n), None) or i18n.system_lang()
    tr = json.dumps(i18n.merged(lang), ensure_ascii=False).replace("</", "<\\/")
    html = html.replace('<html lang="de">', f'<html lang="{lang}">', 1)
    html = html.replace("</head>", f"<script>window.LANG={json.dumps(lang)};window.I18N={tr};window.LANGS={json.dumps(i18n.LANGS, ensure_ascii=False)};</script>\n</head>", 1)
    look = json.dumps(settings.get("appearance") or {}).replace("</", "<\\/")
    html = html.replace("</head>", f"<script>window.__LOOK={look};</script>\n</head>", 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/web/vendor/{sub:path}")
async def web_vendor(sub: str):
    base = (WEB / "vendor").resolve()
    f = (base / sub).resolve()
    if base not in f.parents or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="text/javascript" if f.suffix == ".js" else None, headers={"Cache-Control": "max-age=86400"})


@app.get("/web/{name}")
async def web_file(name: str):
    if name == "app.js":  # das ganze Dashboard-Skript (alle Teile zusammen)
        from .oberflaeche import js_bundle
        return _Resp(js_bundle(), media_type="text/javascript", headers={"Cache-Control": "no-store"})
    f = (WEB / name).resolve()
    if WEB.resolve() not in f.parents or not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ Zustand & Einstellungen
@app.get("/api/state")
async def state():
    return {
        "settings": settings.public(), "schema": {k: list(v) for k, v in SCHEMA.items()}, "options": OPTIONEN,
        "providers": settings.providers(), "secrets": settings.secrets_status(),
        "regler": agent_mod.REGLER_TEXT,
        "tools": [{"name": t.name, "group": t.group, "description": t.description} for t in TOOLS.values()],
        "tool_groups": sorted({t.group for t in TOOLS.values()}), "extras": extras.status(),
        "mcp": mcp.status(), "telegram": telegram.status,
        "paths": {"data": str(DATA), "skills": str(SKILLS_DIR), "workspace": str(WORKSPACE)},
        "approvals": [{k: v for k, v in a.items() if k not in ("future", "args")} for a in agent_mod.APPROVALS.values()],
        "questions": [{k: v for k, v in q.items() if k != "future"} for q in agent_mod.QUESTIONS.values()],
        "channels": channels.status(), "budget": features.budget_status(),
        "runs": [{"id": k, "session": v["session"], "task": v["task"], "started": v["started"]} for k, v in agent_mod.ACTIVE_RUNS.items()],
    }


@app.post("/api/settings")
async def save_settings(body: dict):
    data = body.get("data", body)
    if data.get("server", {}).get("password") == "********":
        data["server"].pop("password")
    old_tg = settings.get("telegram.enabled")
    old_lang = i18n.current()
    settings.update(data)
    if "telegram" in data and settings.get("telegram.enabled") != old_tg:
        telegram.restart()
    elif i18n.current() != old_lang:  # Befehls-Menüs in der neuen Sprache anmelden
        nebenbei(_menus_neu())
    if "models" in data and "request_timeout" in data["models"]:
        providers._http = None
    return {"ok": True}


async def _menus_neu():
    try:
        if settings.get("telegram.enabled"):
            await telegram.register_menu()
    except Exception as e:
        store.log(f"Telegram-Menü: {e}", "warn")
    try:
        await channels.register_menus()
    except Exception as e:
        store.log(f"Discord-Menü: {e}", "warn")


@app.get("/api/i18n/{lang}")
async def i18n_table(lang: str):
    return {"lang": i18n.norm(lang) or "de", "table": i18n.merged(lang), "langs": i18n.LANGS}


@app.get("/api/extras")
async def extras_list():
    return {"items": extras.listing()}


@app.post("/api/extras")
async def extras_set(body: dict):
    """Extra-Funktion ein-/ausschalten. Gelöscht wird dabei nichts."""
    try:
        extras.set_enabled(str(body.get("id") or ""), bool(body.get("enabled")))
    except KeyError:
        raise HTTPException(404, _t("Diese Extra-Funktion gibt es nicht."))
    if not extras.enabled("live"):
        await live.get().stop()  # läuft sie gerade? Dann ist hier Schluss
    await broadcast({"type": "extras", "status": extras.status()})  # andere offene Fenster und das Handy ziehen gleich nach
    return {"ok": True, "status": extras.status()}


@app.put("/api/settings/raw")
async def replace_settings(body: dict):
    if body.get("server", {}).get("password") == "********":
        body["server"]["password"] = settings.get("server.password")
    settings.replace_all(body)
    telegram.restart()
    return {"ok": True}


@app.post("/api/secret")
async def set_secret(body: dict):
    name = body["name"]
    allowed = set(SECRET_NAMES) | {f"{k}_api_key" for k in settings.get("custom_providers", {})}
    if name not in allowed:
        raise HTTPException(400, _t("Unbekannter Schlüssel"))
    settings.set_secret(name, body.get("value", ""))
    if name == "telegram_bot_token":
        telegram.restart()
    return {"ok": True}


@app.get("/api/models/{provider}")
async def models(provider: str):
    try:
        return {"models": await providers.list_models(provider)}
    except Exception as e:
        return {"models": [], "error": str(e)[:400]}


@app.post("/api/test")
async def test_model(body: dict):
    return await providers.test(body["ref"])


@app.post("/api/providers/custom")
async def add_provider(body: dict):
    name = "".join(c for c in str(body.get("name") or "").lower() if c.isalnum() or c in "-_")
    if not name or name in PROVIDERS:
        raise HTTPException(400, _t("Ungültiger oder schon vergebener Name"))
    url = str(body.get("base_url") or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, _t("Die Adresse muss mit http:// oder https:// beginnen."))
    cp = settings.get("custom_providers", {})
    cp[name] = {"label": body.get("label") or name, "base_url": url, "kind": body.get("kind", "openai"),
                "free": bool(body.get("free", True)), "no_key": bool(body.get("no_key", False)), "enabled": True}
    settings.set("custom_providers", cp)
    return {"ok": True}


@app.delete("/api/providers/custom/{name}")
async def del_provider(name: str):
    cp = settings.get("custom_providers", {})
    if cp.pop(name, None) is not None:
        for i in reversed(range(len(settings.api_keys(name)))):  # sonst ginge der Schlüssel später an eine andere Adresse mit demselben Namen
            settings.remove_api_key(name, i)
        settings.set_secret(f"{name}_api_key", "")
    settings.set("custom_providers", cp)
    return {"ok": True}


# ------------------------------------------------------------------ Chat
@app.post("/api/chat")
async def chat(body: dict):
    text = (body.get("message") or "").strip()
    images = [im for im in (body.get("images") or []) if isinstance(im, dict) and im.get("data")][:4]
    files = [f for f in (body.get("files") or []) if isinstance(f, dict) and f.get("path")][:6]
    if not text and not images and not files:
        raise HTTPException(400, _t("Leere Nachricht"))
    nummer = str(body.get("lauf") or "")
    if not re.fullmatch(r"[0-9a-f]{16}", nummer):
        nummer = ""
    elif schon := strom.suche("", nummer):  # dieselbe Nachricht noch einmal (die Verbindung brach beim Senden ab): nicht doppelt arbeiten
        return _strom_antwort(schon)
    inkognito = bool(body.get("incognito"))
    sid = agent_mod.inkognito_gespraech(body.get("session_id")) if inkognito else store.ensure_session(body.get("session_id"), project=body.get("project") or "")
    prof = store.agent_get(body["agent"]) if body.get("agent") else None
    regler = body.get("regler")
    regler = int(regler) if regler is not None and str(regler) != "" else None
    voice, want_push = bool(body.get("voice")), bool(body.get("push"))
    auftrag = strom.Strom(sid, text, inkognito, len(images) + len(files), nummer)

    async def emit(ev):
        auftrag.melden(ev)
        if ev["type"] in ("learned", "approval"):
            await broadcast(ev)
        if ev["type"] in ("approval", "question") and not voice:
            nebenbei(push_mod.run_needs(ev, sid))

    ag = agent_mod.Agent(emit, source="dashboard", profile=prof, regler=regler, strength=body.get("strength") or None,
                         incognito=inkognito, voice=voice)
    ag.extra_context = str(body.get("context") or "")[:600]

    async def runner():
        try:
            answer = await ag.run(text, sid, images=images or None, files=files or None)
            if not voice and not inkognito:
                nebenbei(push_mod.run_done(answer, time.time() - auftrag.start, sid, want_push))
        except asyncio.CancelledError:
            auftrag.melden({"type": "final", "text": ag.abbruch_text, "session": sid, "cancelled": True})
        except Exception as e:
            swallowed()
            auftrag.melden({"type": "error", "text": str(e)})
            auftrag.melden({"type": "final", "text": f"⚠️ {e}", "session": sid})
        finally:
            auftrag.melden({"type": "final", "text": "", "session": sid})  # zählt nur, falls bis hier keine Antwort kam: Niemand soll ewig warten
            if not inkognito:
                nebenbei(broadcast({"type": "arbeitet", "session": sid, "lauf": auftrag.id, "an": False}))

    nebenbei(runner())
    if not inkognito:
        await broadcast({"type": "arbeitet", "session": sid, "lauf": auftrag.id, "an": True})
    return _strom_antwort(auftrag)


def _strom_antwort(auftrag: strom.Strom, ab: int = 0) -> StreamingResponse:
    return StreamingResponse(auftrag.lesen(ab), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/chat/strom")
async def chat_strom(session_id: str = "", ab: int = 0, lauf: str = "", laufend: bool = False):
    """Einen laufenden (oder gerade fertigen) Auftrag weiterlesen – nach einer Unterbrechung oder auf einem zweiten Gerät."""
    if not (auftrag := strom.suche(session_id, lauf, laufend)):
        raise HTTPException(404, _t("Dieser Auftrag läuft nicht mehr."))
    return _strom_antwort(auftrag, ab)


@app.get("/api/chat/laufend")
async def chat_laufend():
    return strom.laufende()


@app.post("/api/cancel")
async def cancel(body: dict):
    agent_mod.cancel(session_id=body.get("session_id"), run_id=body.get("run_id"))
    return {"ok": True}


@app.get("/api/events")
async def events():
    async def stream():
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        _listeners.add(q)  # erst hier: Bricht jemand vor dem ersten Zeichen ab, bliebe die Schlange sonst für immer
        try:
            yield ": hallo\n\n"  # der Browser weiß so sofort, dass die Verbindung steht
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 20)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
        finally:
            _listeners.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@app.get("/api/approvals")
async def approvals():
    return [{k: v for k, v in a.items() if k not in ("future", "args")} for a in agent_mod.APPROVALS.values()]


@app.post("/api/approvals/{aid}")
async def approve(aid: str, body: dict):
    ok = agent_mod.resolve_approval(aid, bool(body.get("ok")), bool(body.get("always")))
    await broadcast({"type": "approval_done", "id": aid})
    return {"ok": ok}


# ------------------------------------------------------------------ Verlauf
@app.get("/api/sessions")
async def sessions(archived: int = 0, project: str | None = None):
    return store.list_sessions(300, bool(archived), project)


@app.patch("/api/sessions/{sid}")
async def session_patch(sid: str, body: dict):
    store.session_update(sid, **{k: body[k] for k in ("title", "pinned", "archived", "project") if k in body})
    if body.get("project"):
        nebenbei(agent_mod.summarize_session(sid))
    return store.session_get(sid)


@app.get("/api/projects")
async def projects():
    return store.projects_all()


@app.post("/api/projects")
async def project_save(body: dict):
    return store.project_save(body)


@app.delete("/api/projects/{pid}")
async def project_del(pid: str, chats: int = 0):
    store.project_delete(pid, bool(chats))
    return {"ok": True}


@app.post("/api/projects/{pid}/learn")
async def project_learn(pid: str):
    """Alle Chats des Projekts (neu) zusammenfassen, damit das Wissen aktuell ist."""
    n = 0
    for c in store.list_sessions(100, False, pid):
        if await agent_mod.summarize_session(c["id"], force=True):
            n += 1
    return {"count": n}


@app.get("/api/sessions/{sid}")
async def session(sid: str):
    return [m for m in store.get_messages(sid) if m["role"] in ("user", "assistant")]


@app.delete("/api/sessions/{sid}")
async def del_session(sid: str):
    agent_mod.cancel(session_id=sid)
    if agent_mod.INKOGNITO.pop(sid, None) is not None:
        return {"ok": True, "papierkorb": ""}
    return {"ok": True, "papierkorb": await asyncio.to_thread(store.gespraech_weg, sid)}


@app.get("/api/search")
async def search(q: str):
    return store.search_sessions(q, 30)


# ------------------------------------------------------------------ Skills
@app.get("/api/skills")
async def skills():
    return [{k: v for k, v in s.items() if k != "text"} | {"size": len(s["text"])} for s in store.skills_all()]


@app.get("/api/skills/{name}")
async def skill(name: str):
    s = store.skill_get(name)
    if not s:
        raise HTTPException(404)
    return s


@app.post("/api/skills")
async def save_skill(body: dict):
    if body.get("text"):
        return {"ok": True, "msg": store.skill_save_raw(body["name"], body["text"])}
    return {"ok": True, "msg": store.skill_save(body["name"], body.get("description", ""), body.get("content", ""), created_by="nutzer")}


@app.post("/api/skills/{name}/toggle")
async def toggle_skill(name: str, body: dict):
    store.skill_toggle(name, bool(body.get("enabled")))
    return {"ok": True}


@app.delete("/api/skills/{name}")
async def del_skill(name: str):
    kid = store.skill_weg(name)
    return {"ok": kid is not None, "papierkorb": kid or ""}


@app.get("/api/skillkatalog")
async def skills_katalog(q: str = ""):
    from . import skillhub
    try:
        return {"items": await skillhub.search(q)}
    except Exception as e:
        raise HTTPException(502, _t("Der Skill-Katalog (ClawHub) ist gerade nicht erreichbar: {e}", e=str(e)[:200]))


@app.post("/api/skillkatalog/{slug}")
async def skills_katalog_install(slug: str, body: dict):
    """Skill prüfen und – wenn sicher – nur die Anleitung übernehmen (ausgeschaltet)."""
    from . import skillhub
    try:
        r = await skillhub.install(slug, str(body.get("version") or ""), bool(body.get("accept_warning")), str(body.get("owner") or ""))
    except Eingabefehler:
        raise
    except FileNotFoundError:
        raise HTTPException(400, _t("Diesen Skill gibt es nicht."))
    except Exception as e:
        raise HTTPException(502, _t("Der Skill-Katalog (ClawHub) ist gerade nicht erreichbar: {e}", e=str(e)[:200]))
    r.pop("text", None)
    r["rules"] = [_t(x) for x in r.get("rules") or []]
    return r


@app.post("/api/skills/import")
async def import_skills(body: dict):
    try:
        return {"ok": True, "count": store.skills_import(body["path"])}
    except Exception as e:
        raise HTTPException(400, str(e))


# ------------------------------------------------------------------ Gedächtnis
@app.get("/api/memory")
async def memory():
    return {k: store.mem_read(k) for k in store.MEM_FILES}


@app.post("/api/memory")
async def save_memory(body: dict):
    if body["target"] not in store.MEM_FILES:
        raise HTTPException(400)
    store.mem_write(body["target"], body.get("text", ""))
    return {"ok": True}


# ------------------------------------------------------------------ Agenten
@app.get("/api/agents")
async def agents():
    return store.agents_all()


@app.post("/api/agents")
async def save_agent(body: dict):
    return {"ok": True, "msg": store.agent_save(body)}


@app.delete("/api/agents/{name}")
async def del_agent(name: str):
    return {"ok": True, "papierkorb": store.agent_delete(name)}


# ------------------------------------------------------------------ Zeitplan
def _job_plan(text: str) -> tuple[str, float]:
    plan, nr = scheduler.verstehen(text)
    if not plan:
        raise HTTPException(400, _t("Zeitplan nicht verstanden. Beispiele: „täglich um 8“, „jeden Montag 18:30“, „alle 30 Minuten“, „morgen um 9“, „0 8 * * *“"))
    if nr is None:
        raise HTTPException(400, _t("Dieser Zeitpunkt ist schon vorbei: {wann}", wann=takt.in_worten(plan, i18n.current())))
    return plan, nr


@app.get("/api/jobs")
async def jobs():
    spaeter = automatisch.offen()
    return [{**j, "plan": takt.in_worten(j["schedule"], i18n.current()), "laeuft": j["id"] in scheduler.RUNNING, "nachholen": spaeter.get(("job", j["id"]))} for j in store.jobs_all()]


@app.get("/api/jobs/plan")
async def job_plan(text: str = ""):
    """Vorschau beim Tippen: Was versteht Flexano unter „jeden zweiten Dienstag um 8“?"""
    plan, nr = scheduler.verstehen(text)
    return {"ok": nr is not None, "plan": takt.in_worten(plan, i18n.current()) if plan else "", "next_run": nr}


@app.post("/api/jobs")
async def save_job(body: dict):
    """Neu anlegen oder (mit id) ändern. Beim Ändern bleibt stehen, was nicht angegeben ist."""
    alt = store.job_get(body["id"]) if body.get("id") else None
    if body.get("id") and not alt:
        raise HTTPException(404, _t("Diese Aufgabe gibt es nicht mehr."))
    neu = {k: body[k] for k in ("name", "prompt", "deliver", "agent", "only_changes", "remind", "enabled") if k in body}
    if not alt and not str(neu.get("prompt") or "").strip():
        raise HTTPException(400, _t("Schreib noch dazu, was Flexano dann tun soll."))
    if "schedule" in body or not alt or neu.get("enabled") and not alt["enabled"]:
        neu["schedule"], neu["next_run"] = _job_plan(str(body.get("schedule") or (alt or {}).get("schedule") or ""))
    else:
        neu["next_run"] = alt["next_run"]
    if alt:
        automatisch.vergessen("job", alt["id"])
    return {"ok": True, "id": store.job_save({**neu, **({"id": alt["id"]} if alt else {})})}


@app.delete("/api/jobs/{jid}")
async def del_job(jid: str):
    store.job_delete(jid)
    return {"ok": True}


@app.post("/api/jobs/{jid}/run")
async def run_job(jid: str):
    job = store.job_get(jid)
    if not job:
        raise HTTPException(404, _t("Diese Aufgabe gibt es nicht mehr."))
    if jid in scheduler.RUNNING:
        raise HTTPException(409, _t("Läuft schon"))
    nebenbei(scheduler.run_job(job, broadcast))
    return {"ok": True}


@app.post("/api/jobs/{jid}/spaeter")
async def job_spaeter(jid: str, body: dict | None = None):
    """Erinnerung: „In 10 Minuten noch einmal“."""
    try:
        ts = await scheduler.spaeter(jid, float((body or {}).get("minuten") or 10))
    except LookupError:
        raise HTTPException(404, _t("Diese Aufgabe gibt es nicht mehr."))
    return {"ok": True, "ts": ts}


# ------------------------------------------------------------------ Telegram / MCP / Statistik
@app.post("/api/telegram/pending")
async def tg_pending(body: dict):
    uid = int(body["id"])
    pending = [p for p in settings.get("telegram.pending", []) if p["id"] != uid]
    settings.set("telegram.pending", pending)
    if body.get("allow"):
        users = settings.get("telegram.allowed_users", [])
        if uid not in users:
            users.append(uid)
        settings.set("telegram.allowed_users", users)
    return {"ok": True}


@app.post("/api/telegram/restart")
async def tg_restart():
    telegram.restart()
    await asyncio.sleep(2)
    return telegram.status


@app.post("/api/telegram/test")
async def tg_test():
    return {"msg": await telegram.notify("✅ " + _t("Testnachricht von Flexano"))}


@app.post("/api/mcp/restart")
async def mcp_restart():
    await mcp.start_all()
    return mcp.status()


# ---- Apps (Programme & Dienste verbinden – über MCP)
from . import appkatalog  # noqa: E402


@app.get("/api/apps")
async def apps_list():
    return {"installed": appkatalog.installed(), "featured": appkatalog.FEATURED, "needs": appkatalog.requirements()}


@app.get("/api/apps/katalog")
async def apps_katalog(q: str = "", cursor: str = ""):
    try:
        return await appkatalog.search(q, cursor)
    except Exception as e:
        raise HTTPException(502, _t("Das App-Verzeichnis ist gerade nicht erreichbar: {e}", e=str(e)[:200]))


async def _apps_add(conf: dict, secrets: dict, access: str) -> dict:
    conf = appkatalog.add(conf, secrets, access)
    return await appkatalog.restart(conf["name"])


@app.post("/api/apps/featured")
async def apps_featured(body: dict):
    conf, secrets = appkatalog._featured_conf(str(body.get("id")), body.get("values") or {})
    feat = next((f for f in appkatalog.FEATURED if f["id"] == body.get("id")), {})
    return await _apps_add(conf, secrets, body.get("access") or feat.get("access") or "nachfragen")


@app.post("/api/apps/katalog")
async def apps_from_katalog(body: dict):
    conf, secrets = appkatalog.registry_conf(body.get("entry") or {}, body.get("option") or {}, body.get("values") or {})
    return await _apps_add(conf, secrets, body.get("access") or "nachfragen")


@app.post("/api/apps/eigene")
async def apps_custom(body: dict):
    import shlex
    import sys
    title = str(body.get("title") or "").strip()[:60]
    if not title:
        raise HTTPException(400, _t("Bitte einen Namen angeben."))
    conf = {"name": appkatalog.slug(title), "title": title, "source": "eigene"}
    secrets = {}
    url, cmd = str(body.get("url") or "").strip(), str(body.get("command") or "").strip()
    if url:
        if not url.startswith(("http://", "https://")):
            raise HTTPException(400, _t("Die Adresse muss mit http:// oder https:// beginnen."))
        conf.update(url=url, headers={})
        if body.get("token"):
            conf["headers"]["Authorization"] = "Bearer ${token}"
            secrets["token"] = str(body["token"])
    elif cmd:
        try:
            parts = shlex.split(cmd, posix=sys.platform != "win32")
        except ValueError:
            raise HTTPException(400, _t("Im Befehl fehlt ein Anführungszeichen."))
        conf.update(command=parts[0], args=parts[1:], env={})
    else:
        raise HTTPException(400, _t("Bitte ein Programm (Befehl) oder eine Adresse angeben."))
    return await _apps_add(conf, secrets, body.get("access") or "nachfragen")


@app.post("/api/apps/uv")
async def apps_install_uv():
    try:
        return {"text": await appkatalog.install_uv()}
    except Exception as e:
        raise HTTPException(500, _t("uv konnte nicht installiert werden: {e}", e=str(e)[:300]))


@app.post("/api/apps/{name}/anmelden")
async def apps_login(name: str, request: Request):
    """Anmelden per Klick: Adresse für den Browser liefern (Rückkehr zu /api/apps/oauth/callback)."""
    from . import mcp_oauth
    conf = next((s for s in settings.get("mcp.servers", []) or [] if s.get("name") == name), None)
    if not conf or not conf.get("url"):
        raise HTTPException(404, _t("Diese App gibt es nicht."))
    base = f"http://localhost:{settings.get('server.port') or 8765}"  # Rückkehr immer zu Flexano auf diesem PC
    try:
        url = await mcp_oauth.start(name, mcp._fill(conf["url"], name), base)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"url": url}


@app.get("/api/apps/oauth/callback")
async def apps_login_callback(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    from . import mcp_oauth
    page = ("<!doctype html><meta charset=utf-8><title>Flexano</title><body style=\"font-family:system-ui;max-width:520px;margin:15vh auto;"
            "text-align:center\"><h2>{h}</h2><p>{p}</p><script>try{{window.opener&&window.opener.postMessage('flexano-login','*')}}catch(e){{}}"
            "</script></body>")
    import html as _html
    if error or not code:
        return HTMLResponse(page.format(h="⚠️ " + _t("Anmeldung abgebrochen"), p=_html.escape(error_description or error or _t("Kein Code erhalten."))), 400)
    try:
        name = await mcp_oauth.finish(state, code)
    except Exception as e:
        return HTMLResponse(page.format(h="⚠️ " + _t("Anmeldung fehlgeschlagen"), p=_html.escape(str(e))), 400)
    servers = list(settings.get("mcp.servers", []) or [])
    for s in servers:
        if s.get("name") == name:
            s["auth"] = "oauth"
            s["headers"] = {k: v for k, v in (s.get("headers") or {}).items() if k.lower() != "authorization"}
    settings.set("mcp.servers", servers)
    st = await appkatalog.restart(name)
    msg = _t("{name} ist verbunden", name=st.get("title") or name) if st.get("running") else _t("Angemeldet, aber die App meldet: {e}", e=st.get("error", ""))
    return HTMLResponse(page.format(h="✅ " + _t("Angemeldet"), p=_html.escape(msg) + "<br><br>" + _t("Du kannst dieses Fenster schließen.")))


@app.post("/api/apps/{name}/abmelden")
async def apps_logout(name: str):
    from . import mcp_oauth
    mcp_oauth.logout(name)
    return await appkatalog.restart(name)


@app.post("/api/apps/homeassistant/installieren")
async def apps_ha_install():
    if appkatalog.HA_INSTALL["running"]:
        raise HTTPException(409, _t("Läuft schon"))
    nebenbei(appkatalog.ha_install())
    return {"ok": True}


@app.get("/api/apps/homeassistant/installieren")
async def apps_ha_install_status():
    s = dict(appkatalog.HA_INSTALL)
    s["step"], s["error"] = _t(s["step"]) if s["step"] else "", _t(s["error"]) if s["error"] else ""
    return s


@app.post("/api/apps/homeassistant/melden")
async def apps_ha_notify():
    """Home Assistant → Flexano: Webhook anlegen und die passenden Zeilen für Home Assistant liefern."""
    ausloeser.speichern({"id": "homeassistant", "name": _t("Home Assistant meldet sich"), "type": "webhook", "config": {},
                             "prompt": "Sag dem Nutzer kurz und freundlich Bescheid, was Home Assistant meldet. "
                                       "Klingt es wichtig oder dringend (Alarm, Rauch, Wasser, Tür offen in der Nacht), sag das deutlich.",
                             "deliver": "dashboard", "enabled": True})
    host = settings.get("server.host") or "127.0.0.1"
    if host == "0.0.0.0":
        from .remote import lan_ip
        host = lan_ip()
    url = f"http://{host}:{settings.get('server.port') or 8765}/api/hook/homeassistant?secret={ausloeser.holen('homeassistant')['config']['token']}"
    yaml = ("# 1) " + _t("In configuration.yaml einfügen, dann Home Assistant neu starten") + "\n"
            "rest_command:\n  flexano:\n"
            f"    url: \"{url}\"\n    method: POST\n    content_type: \"text/plain; charset=utf-8\"\n    payload: \"{{{{ message }}}}\"\n\n"
            "# 2) " + _t("Beispiel-Automatik (Einstellungen → Automationen → YAML bearbeiten)") + "\n"
            "alias: " + _t("Haustür an Flexano melden") + "\ntriggers:\n  - trigger: state\n    entity_id: binary_sensor.haustuer\n    to: \"on\"\n"
            "actions:\n  - action: rest_command.flexano\n    data:\n      message: " + _t("Die Haustür wurde geöffnet.") + "\n")
    return {"yaml": yaml, "local_only": host in ("127.0.0.1", "localhost")}


@app.post("/api/apps/node")
async def apps_install_node():
    try:
        return {"text": await appkatalog.install_node()}
    except Exception as e:
        raise HTTPException(500, _t("Node.js konnte nicht geladen werden: {e}", e=str(e)[:300]))


@app.post("/api/apps/{name}")
async def apps_update(name: str, body: dict):
    try:
        appkatalog.update(name, body)
    except KeyError:
        raise HTTPException(404, _t("Diese App gibt es nicht."))
    return await appkatalog.restart(name)


@app.post("/api/apps/{name}/neustart")
async def apps_restart(name: str):
    return await appkatalog.restart(name)


@app.delete("/api/apps/{name}")
async def apps_remove(name: str):
    try:
        appkatalog.remove(name)
    except KeyError:
        raise HTTPException(404, _t("Diese App gibt es nicht."))
    await appkatalog.restart(name)  # beendet sie
    return {"ok": True}


@app.get("/api/stats")
async def stats(days: int = 30):
    return {"usage": store.usage_summary(days),
            "logs": store.q("SELECT * FROM logs ORDER BY id DESC LIMIT 200"),
            "counts": {"sessions": store.q("SELECT COUNT(*) n FROM sessions", one=True)["n"],
                       "messages": store.q("SELECT COUNT(*) n FROM messages", one=True)["n"],
                       "skills": len(store.skills_all()), "agents": len(store.agents_all()),
                       "jobs": len(store.jobs_all()), "tools": len(active_tools())}}



# ================================================================== Neue Funktionen
@app.get("/manifest.json")
async def manifest():
    return JSONResponse({"name": settings.get("general.name", "Flexano"), "short_name": settings.get("general.name", "Flexano"),
                         "start_url": "/", "display": "standalone", "background_color": "#1f2a33", "theme_color": "#1fb3cf",
                         "icons": [{"src": "/web/brand/flexano-192.png", "sizes": "192x192", "type": "image/png"},
                                   {"src": "/web/brand/flexano-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                                   {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
                         # „Teilen mit Flexano“: erscheint im Teilen-Menü des Handys, wenn Flexano als App installiert ist
                         "share_target": {"action": "/api/share", "method": "POST", "enctype": "multipart/form-data",
                                          "params": {"title": "title", "text": "text", "url": "url",
                                                     "files": [{"name": "files", "accept": ["image/*", "video/*", "audio/*", "application/pdf",
                                                                                            "text/*", ".doc", ".docx", ".xlsx", ".csv", "*/*"]}]}}})


_SHARES: dict[str, dict] = {}  # „Teilen mit Flexano“ vom Handy: kurz zwischenspeichern, bis das Dashboard es abholt


@app.post("/api/share")
async def share_in(request: Request):
    """Ziel im Teilen-Menü des Handys (PWA „share_target“): Links, Texte, Fotos, Dateien → Chat."""
    from fastapi.responses import RedirectResponse
    form = await request.form()
    parts = [str(form.get(k) or "").strip() for k in ("title", "text", "url")]
    text = "\n".join(dict.fromkeys(p for p in parts if p))[:8000]  # doppelte (z. B. Link in Text und URL) nur einmal
    d, files = Path(settings.get("tools.workdir")) / "uploads", []
    for f in form.getlist("files")[:10]:
        if not getattr(f, "filename", None):
            continue
        dest = ablage.freier_platz(d, f.filename)
        await _empfangen(f, dest)
        files.append({"path": str(dest), "name": dest.name, "mime": getattr(f, "content_type", "") or ""})
    sid = _secrets.token_urlsafe(9)
    for k, v in list(_SHARES.items()):
        if _time.time() - v["ts"] > 3600:
            _SHARES.pop(k, None)
    _SHARES[sid] = {"text": text, "files": files, "ts": _time.time()}
    return RedirectResponse(f"/?share={sid}#chat", status_code=303)


@app.get("/api/share/{sid}")
async def share_get(sid: str):
    s = _SHARES.pop(sid, None)  # nur einmal abholbar
    if not s:
        raise HTTPException(404, _t("Das Geteilte ist nicht mehr da – bitte noch einmal teilen."))
    return s


@app.get("/sw.js")
async def service_worker():
    """Kleiner Service Worker: macht Flexano auf dem Handy installierbar (für „Teilen mit Flexano“). Speichert nichts."""
    from fastapi.responses import Response
    js = "self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));self.addEventListener('fetch',()=>{});"
    return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-store"})


@app.get("/icon.svg")
async def icon():
    return FileResponse(WEB / "brand" / "flexano-icon.svg", media_type="image/svg+xml")


@app.get("/web/brand/{name}")
async def brand_file(name: str):
    f = (WEB / "brand" / name).resolve()
    if (WEB / "brand").resolve() not in f.parents or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "max-age=86400"})


# Im Flexano-Datenordner: diese Dateien/Ordner gibt /api/file nie heraus (Schlüssel, Tresor, Passwort, Anmeldungen, Browser-Cookies …)
# (die Liste steht in schutz.py – sie gilt auch für die KI-Werkzeuge)
def _private(p: Path) -> bool:
    if p.suffix.lower() in (".key", ".pem") or p.name.startswith("flexano.db"):
        return True
    from .schutz import private_path
    return private_path(p)


def _safe_file(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    roots = [Path(settings.get("tools.workdir")).resolve(), DATA.resolve()]
    if not any(r == p or r in p.parents for r in roots) or _private(p):
        raise HTTPException(403, _t("Nur Dateien aus dem Arbeitsordner"))
    if not p.is_file():
        raise HTTPException(404)
    return p


def _datei(p, **kopf) -> FileResponse:
    """Eine Datei ausliefern. Webseiten und Zeichnungen (SVG) können Programme enthalten: Sie laufen eingesperrt und kommen nicht an das Dashboard."""
    p = Path(p)
    kopf = {k.replace("_", "-"): v for k, v in kopf.items()}
    if p.suffix.lower() in (".html", ".htm", ".xhtml", ".xht", ".svg", ".svgz", ".xml", ".xsl", ".mht", ".mhtml"):
        kopf["Content-Security-Policy"] = "sandbox allow-scripts allow-forms allow-popups allow-modals; " + _einbetten()
    return FileResponse(p, headers=kopf)


@app.get("/api/file")
async def get_file(path: str):
    return _datei(_safe_file(path))


async def _empfangen(file: UploadFile, ziel: Path) -> None:
    """Hochgeladenes in Stücken auf die Platte schreiben: Ein Film muss so nicht erst komplett in den Arbeitsspeicher."""
    try:
        with ziel.open("wb") as f:
            while stueck := await file.read(1 << 20):
                await asyncio.to_thread(f.write, stueck)
    except BaseException:
        ziel.unlink(missing_ok=True)
        raise


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), knowledge: int = 0):
    dest = ablage.freier_platz(Path(settings.get("tools.workdir")) / "uploads", file.filename or "datei")
    await _empfangen(file, dest)
    msg = ""
    if knowledge:
        try:
            msg = await asyncio.to_thread(features.knowledge_add, dest)
        except Exception as e:
            msg = f"Konnte nicht aufnehmen: {e}"
    return {"path": str(dest), "msg": msg}


@app.post("/api/transcribe")
async def transcribe(file: UploadFile = File(...), live_only: bool = False):
    """live_only: Mikrofon der Live-Steuerung – steht sie auf „Nur lokal“, bleibt die Aufnahme auf diesem PC."""
    try:
        if live_only and live.live_lokal.on():
            text = await live.hear(await file.read())
            return {"text": "" if live.ghost(text) else text}
        from . import voice
        return {"text": await voice.stt(await file.read(), file.filename or "audio.webm")}
    except Exception as e:
        raise HTTPException(400, _t("Spracherkennung: {e}", e=e))


# ---- Wissensbasis
@app.get("/api/knowledge")
async def knowledge():
    return features.knowledge_list()


@app.delete("/api/knowledge/{did}")
async def knowledge_del(did: str):
    features.knowledge_delete(did)
    return {"ok": True}


@app.get("/api/knowledge/search")
async def knowledge_search(q: str):
    return features.knowledge_search(q, 8)


# ---- Rückgängig
@app.get("/api/checkpoints")
async def checkpoints():
    return features.checkpoints_list(200)


@app.post("/api/checkpoints/{cid}/restore")
async def checkpoint_restore(cid: str):
    return {"msg": features.checkpoint_restore(cid)}


@app.get("/api/aufgeraeumt")
async def aufgeraeumt_liste():
    return {"items": await asyncio.to_thread(ordnen.verlauf)}


@app.post("/api/aufgeraeumt/{kid}/zurueck")
async def aufgeraeumt_zurueck(kid: str):
    return {"msg": await asyncio.to_thread(ordnen.zurueck, kid)}


@app.get("/api/papierkorb")
async def papierkorb_liste():
    return {"items": papierkorb.liste()}


@app.post("/api/papierkorb/{kid}/zurueck")
async def papierkorb_zurueck(kid: str):
    ziel = await asyncio.to_thread(papierkorb.zurueck, kid)
    return {"ok": True, "name": ziel.name, "pfad": str(ziel)}


@app.delete("/api/papierkorb/{kid}")
async def papierkorb_endgueltig(kid: str):
    return {"ok": await asyncio.to_thread(papierkorb.endgueltig, kid)}


# ---- Aufgabenliste
@app.get("/api/todos")
async def todos():
    return features.todos()


@app.post("/api/todos")
async def todo_save(body: dict):
    if body.get("id"):
        features.todo_set(int(body["id"]), **{k: v for k, v in body.items() if k != "id"})
        return {"ok": True}
    return {"id": features.todo_add(body.get("text", ""), body.get("due", ""), body.get("note", ""))}


@app.delete("/api/todos/{tid}")
async def todo_del(tid: int):
    features.todo_delete(tid)
    return {"ok": True}


# ---- Eigene Werkzeuge
@app.get("/api/plugins")
async def plugins():
    return features.plugins_all()


@app.post("/api/plugins/approve")
async def plugin_approve(body: dict):
    features.plugin_approve(body["file"], bool(body.get("ok")))
    return {"ok": True}


@app.delete("/api/plugins/{file}")
async def plugin_del(file: str):
    return {"ok": True, "papierkorb": features.plugin_delete(file)}


@app.post("/api/plugins/test")
async def plugin_test(body: dict):
    try:
        return {"result": await features.plugin_run(body["name"], body.get("args") or {})}
    except RuntimeError as e:
        return {"result": str(e)}


# ---- Auslöser & Webhooks
@app.get("/api/triggers")
async def triggers():
    from . import remote
    spaeter, (basis, nur_hier) = automatisch.offen(), remote.adresse()
    return [{**{k: v for k, v in t.items() if k != "state"}, "laeuft": t["id"] in ausloeser._ARBEITET, "nachholen": spaeter.get(("trigger", t["id"])),
             **({"hook": f"{basis}/api/hook/{t['id']}?secret={t['config'].get('token', '')}", "nur_hier": nur_hier} if t["type"] == "webhook" else {})} for t in ausloeser.alle()]


@app.post("/api/triggers")
async def trigger_save(body: dict):
    if not body.get("id") and not str(body.get("prompt") or "").strip():
        raise HTTPException(400, _t("Schreib noch dazu, was Flexano dann tun soll."))
    neu = {k: body[k] for k in ("id", "name", "type", "prompt", "deliver", "enabled", "config") if k in body}
    if isinstance(neu.get("config"), dict):
        neu["config"].pop("token", None)  # das Geheimwort vergibt Flexano selbst
        if body.get("neues_geheimwort"):
            neu["config"]["token"] = ""
    return {"id": await asyncio.to_thread(ausloeser.speichern, neu)}


@app.post("/api/triggers/{tid}/pruefen")
async def trigger_check(tid: str):
    t = ausloeser.holen(tid)
    if not t:
        raise HTTPException(404, _t("Diesen Auslöser gibt es nicht mehr."))
    return {"msg": await ausloeser.jetzt(t, broadcast)}


@app.delete("/api/triggers/{tid}")
async def trigger_del(tid: str):
    ausloeser.loeschen(tid)
    return {"ok": True}


@app.api_route("/api/hook/{tid}", methods=["GET", "POST", "PUT"])
async def webhook(tid: str, request: Request, secret: str = ""):
    """Aufruf von außen. Das Geheimwort steht in der Adresse oder in einer Kopfzeile (X-Flexano-Secret oder Authorization: Bearer …)."""
    geheim = secret or request.headers.get("x-flexano-secret") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    t = ausloeser.holen(tid)
    if not t or t["type"] != "webhook" or not ausloeser.darf(t, geheim):  # dieselbe Antwort, ob es den Auslöser gibt oder nicht
        raise HTTPException(403, _t("Falsches oder fehlendes Webhook-Geheimwort"))
    if not t["enabled"]:
        return {"ok": False, "msg": _t("Dieser Auslöser ist ausgeschaltet.")}
    raw = b""
    async for teil in request.stream():
        raw += teil
        if len(raw) > 64_000:
            break
    werte = {k: v for k, v in request.query_params.items() if k != "secret"}
    ausloeser.aufruf(t, "\n".join(x for x in (json.dumps(werte, ensure_ascii=False) if werte else "", raw.decode("utf-8", "replace")) if x), broadcast)
    return {"ok": True, "msg": _t("Auftrag gestartet")}


# ---- Kanäle
@app.post("/api/channels/restart")
async def channels_restart(body: dict | None = None):
    ch = (body or {}).get("channel")
    if ch == "telegram" or not ch:
        telegram.restart()
    if ch != "telegram":
        channels.restart(ch)
    await asyncio.sleep(3)
    return channels.status()


@app.post("/api/channels/pending")
async def channels_pending(body: dict):
    pend = [p for p in settings.get("channels.pending", []) if not (p["channel"] == body["channel"] and str(p["id"]) == str(body["id"]))]
    settings.set("channels.pending", pend)
    if body.get("allow"):
        allowed = list(settings.get(f"channels.{body['channel']}.allowed") or [])
        if str(body["id"]) not in [str(a) for a in allowed]:
            allowed.append(str(body["id"]))
        settings.set(f"channels.{body['channel']}.allowed", allowed)
    return {"ok": True}


@app.post("/api/channels/test")
async def channels_test(body: dict):
    return {"msg": await channels.notify("✅ " + _t("Testnachricht von {name}", name=settings.get("general.name")), body.get("channel"))}


# ---- Modell-Scout
@app.post("/api/scout/health")
async def scout_health():
    return await automation.health_check()


@app.get("/api/scout")
async def scout_state():
    return {"health": automation.HEALTH, **automation.BENCH}


@app.post("/api/scout/discover")
async def scout_discover():
    return {"found": await automation.discover()}


@app.post("/api/scout/bench")
async def scout_bench(body: dict):
    if automation.BENCH["running"]:
        raise HTTPException(409, _t("Läuft schon"))
    refs = body.get("refs") or []
    nebenbei(automation.benchmark(refs))
    return {"ok": True}


# ---- Nachtschicht, Budget, Backup, Übersicht
@app.post("/api/nightshift")
async def nightshift_now():
    if schlafen.SLEEP["running"]:
        raise HTTPException(409, _t("Flexano schläft gerade schon."))
    nebenbei(schlafen.nightshift(broadcast))
    return {"ok": True}


@app.get("/api/nightshift/diary")
async def nightshift_diary():
    return {"text": schlafen.diary_read(), "running": schlafen.SLEEP["running"],
            "can_undo": schlafen.can_undo(), "last_activity": schlafen.last_activity()}


# ---- Plan & Regeln
@app.get("/api/plan")
async def plan_get():
    from . import plan as plan_mod
    d = plan_mod.get()
    st = plan_mod.state()
    d["state"] = {"done": st["done"], "log": list(reversed(st.get("log") or []))[:15]}
    d["running"] = plan_mod.RUN["running"]
    d["apps"] = [s.get("name") for s in settings.get("mcp.servers", []) or [] if s.get("enabled", True)]
    return d


@app.post("/api/plan")
async def plan_save(body: dict):
    from . import plan as plan_mod
    plan_mod.save(body.get("rules"), body.get("plan"))
    if isinstance(body.get("settings"), dict):
        cur = dict(settings.get("plan") or {})
        allowed = {"enabled", "source", "app", "where", "interval", "notify", "target", "check_off", "quiet_from", "quiet_to"}
        cur.update({k: v for k, v in body["settings"].items() if k in allowed})
        settings.set("plan", cur)
    return {"ok": True}


@app.post("/api/plan/jetzt")
async def plan_now():
    from . import plan as plan_mod
    if plan_mod.RUN["running"]:
        raise HTTPException(409, _t("Läuft schon"))
    nebenbei(plan_mod.check(broadcast, force=True))
    return {"ok": True}


@app.get("/api/nightshift/ideas")
async def nightshift_ideas():
    return {"open": [{**i, "plan": takt.in_worten(i.get("schedule") or "", i18n.current())} for i in schlafen.ideas_load()["open"]]}


@app.post("/api/nightshift/ideas/{iid}")
async def nightshift_idea(iid: str, body: dict):
    try:
        i = schlafen.idea_answer(iid, bool(body.get("accept")))
    except KeyError:
        raise HTTPException(404, _t("Diesen Vorschlag gibt es nicht mehr."))
    return {"ok": True, "job": i.get("job", "")}


@app.post("/api/nightshift/undo")
async def nightshift_undo():
    return {"text": schlafen.sleep_undo()}


@app.get("/api/budget")
async def budget():
    return features.budget_status()


@app.get("/api/lebt")
async def lebt():
    """Läuft Flexano, und seit wann? Nach einem Neustart steht hier eine andere Zahl."""
    return {"start": automation.STARTED}


@app.get("/api/backup")
async def backup():
    """Frische Sicherung herunterladen (ohne Schlüssel und Passwörter)."""
    from starlette.background import BackgroundTask
    tmp = Path(tempfile.mkdtemp(prefix="flexano-backup-"))
    try:
        r = await asyncio.to_thread(sicherung.erstellen, tmp / sicherung.dateiname())
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return FileResponse(r["pfad"], media_type="application/zip", filename=Path(r["pfad"]).name, background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True))


@app.get("/api/sicherungen")
async def sicherungen():
    return {"items": sicherung.liste(), "auto": settings.get("backup.auto"), "ordner": str(sicherung.ORT)}


@app.post("/api/sicherungen")
async def sicherung_jetzt():
    r = await asyncio.to_thread(sicherung.erstellen, sicherung.ORT / sicherung.dateiname("manuell"))
    return {**r, "name": Path(r["pfad"]).name}


@app.get("/api/sicherungen/{name}")
async def sicherung_laden(name: str):
    p = sicherung.pfad(name)
    return FileResponse(p, media_type="application/zip", filename=p.name)


@app.delete("/api/sicherungen/{name}")
async def sicherung_loeschen(name: str):
    sicherung.pfad(name).unlink()
    return {"ok": True}


@app.post("/api/sicherungen/hochladen")
async def sicherung_hochladen(file: UploadFile = File(...)):
    """Eine Sicherungs-Datei bereitlegen und zeigen, was darin steckt. Eingespielt wird sie erst nach deinem Klick."""
    p = ablage.freier_platz(sicherung.ORT, sicherung.dateiname("hochgeladen"))
    try:
        await _empfangen(file, p)
        return {"name": p.name, **await asyncio.to_thread(sicherung.ansehen, p)}
    except BaseException:
        p.unlink(missing_ok=True)
        raise


@app.get("/api/sicherungen/{name}/inhalt")
async def sicherung_inhalt(name: str):
    return {"name": name, **await asyncio.to_thread(sicherung.ansehen, sicherung.pfad(name))}


@app.post("/api/sicherungen/{name}/einspielen")
async def sicherung_einspielen(name: str):
    """Zurückspielen und neu starten."""
    p = sicherung.pfad(name)
    r = await asyncio.to_thread(sicherung.einspielen, p)
    if p.name.startswith("hochgeladen-"):
        p.unlink(missing_ok=True)
    neustart.bald()
    return {**r, "vorher": Path(r["vorher"]).name}


@app.get("/api/overview")
async def overview():
    jobs = sorted([j for j in store.jobs_all() if j["enabled"] and j["next_run"]], key=lambda j: j["next_run"])[:5]
    today = _time.time() - 86400
    return {
        "budget": features.budget_status(), "channels": channels.status(), "health": automation.HEALTH,
        "jobs": jobs, "todos": [t for t in features.todos() if t["status"] != "erledigt"][:8],
        "recent": store.list_sessions(6),
        "learned": store.q("SELECT msg, ts FROM logs WHERE msg LIKE 'Skill%' OR msg LIKE 'Immer erlaubt%' OR msg LIKE 'Nachtschicht%' OR msg LIKE 'Schlafen%' ORDER BY id DESC LIMIT 6"),
        "calls_today": store.q("SELECT COUNT(*) n FROM usage WHERE ok = 1 AND ts > ?", (today,), one=True)["n"],
        "counts": {"skills": len(store.skills_all()), "plugins": len(features.plugins_all()), "knowledge": len(features.knowledge_list()),
                   "triggers": len(ausloeser.alle()), "jobs": len(store.jobs_all()), "memory": len(store.mem_entries("user")) + len(store.mem_entries("memory"))},
        "pending_plugins": [p["name"] for p in features.plugins_all() if not p["approved"]],
        "pending_users": (settings.get("channels.pending") or []) + [{"channel": "telegram", **p} for p in settings.get("telegram.pending", [])],
        "runs": [{"id": k, "task": v["task"], "started": v["started"], "activity": v.get("activity", ""), "log": v.get("log", [])}
                 for k, v in agent_mod.ACTIVE_RUNS.items()],
    }


# ---- Mehrere Keys pro Anbieter
@app.get("/api/keys")
async def keys_list():
    st = providers.keys_status()
    return {p: {"previews": settings.key_previews(p), **st.get(p, {})} for p in settings.providers() if settings.api_keys(p)}


@app.get("/api/limits")
async def limits_list():
    return providers.uebersicht()


@app.post("/api/keys/{provider}")
async def keys_add(provider: str, body: dict):
    if provider not in settings.providers() or not (body.get("key") or "").strip():
        raise HTTPException(400, _t("Anbieter oder Key fehlt"))
    return {"count": settings.add_api_key(provider, body["key"])}


@app.delete("/api/keys/{provider}/{index}")
async def keys_remove(provider: str, index: int):
    settings.remove_api_key(provider, index)
    providers.key_changed(provider)
    return {"ok": True}


from fastapi.responses import Response as _Resp  # noqa: E402
# ------------------------------------------------------------------ Eigener Browser
from . import browser as browser_mod, viewer as viewer_mod, apps as apps_mod  # noqa: E402


@app.get("/api/browser")
async def browser_status():
    return browser_mod.status()


@app.get("/api/browser/frame")
async def browser_frame():
    img = await browser_mod.frame(70)
    if not img:
        return _Resp(status_code=204)
    return _Resp(img, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/browser/input")
async def browser_input(body: dict):
    try:
        return await browser_mod.user_input(body)
    except Exception as e:
        raise HTTPException(400, str(e)[:300])


@app.post("/api/browser/setup")
async def browser_setup():
    return {"msg": await browser_mod.setup()}


# ------------------------------------------------------------------ Anzeige
@app.get("/api/show")
async def show_list():
    return [{k: v for k, v in x.items() if k != "html"} for x in viewer_mod.all_items()]


@app.post("/api/show")
async def show_add(body: dict):
    try:
        item = viewer_mod.register(path=body.get("path", ""), url=body.get("url", ""), html=body.get("html", ""), title=body.get("title", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    pub = {k: v for k, v in item.items() if k != "html"}
    await broadcast({"type": "show", "item": pub, "quiet": True})
    return pub


@app.delete("/api/show")
async def show_clear():
    viewer_mod.leeren()
    return {"ok": True}


def _show_item(i: str) -> dict:
    it = viewer_mod.get(i)
    if not it:
        raise HTTPException(404, _t("Nicht mehr vorhanden"))
    return it


@app.get("/api/show/{i}")
async def show_get(i: str):
    return _show_item(i)


@app.delete("/api/show/{i}")
async def show_del(i: str):
    viewer_mod.vergessen(i)
    return {"ok": True}


@app.get("/api/show/{i}/file")
async def show_file(i: str):
    it = _show_item(i)
    if not it.get("path") or not Path(it["path"]).is_file():
        raise HTTPException(404, _t("Die Datei gibt es nicht mehr."))
    return _datei(it["path"], Cache_Control="no-store")


@app.get("/api/show/{i}/seite")
async def show_seite(i: str):
    """Eine Webseite samt ihren Bildern, Farben und Skripten aus demselben Ordner – eingesperrt, ohne Zugriff auf das Dashboard."""
    html = await asyncio.to_thread(viewer_mod.seite, _show_item(i))
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-popups allow-modals; " + _einbetten()})


@app.get("/api/show/{i}/text")
async def show_text(i: str):
    it = _show_item(i)
    if not it.get("path") or not Path(it["path"]).is_file():
        raise HTTPException(404, _t("Die Datei gibt es nicht mehr."))
    return {"text": await asyncio.to_thread(viewer_mod.text_of, it)}


@app.get("/api/show/{i}/pdf")
async def show_pdf(i: str):
    it = _show_item(i)
    try:
        return FileResponse(await viewer_mod.office_pdf(it), media_type="application/pdf")
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/show/{i}/{sub:path}")
async def show_sibling(i: str, sub: str):
    """Zusatzdateien neben einem 3D-Modell (Texturen, .bin) – nur aus demselben Ordner."""
    it = _show_item(i)
    base = Path(it.get("path", "/nix")).parent.resolve()
    f = (base / sub).resolve()
    if base not in f.parents or not f.is_file() or viewer_mod._forbidden(f):
        raise HTTPException(404)
    return _datei(f)


# ------------------------------------------------------------------ Programme
@app.get("/api/programme")
async def programme_list(q: str = ""):
    return await asyncio.to_thread(apps_mod.uebersicht, q)


@app.get("/api/apps/for/{i}")
async def apps_for(i: str):
    it = _show_item(i)
    if not it.get("path"):
        return {"mime": "", "apps": []}
    return await asyncio.to_thread(apps_mod.passende, it["path"])


@app.post("/api/apps/open")
async def apps_open(body: dict):
    path = body.get("path") or ""
    if body.get("item"):
        it = _show_item(body["item"])
        path = it.get("path") or it.get("url") or ""
    app_ = None
    if body.get("app"):
        app_ = next(iter(await asyncio.to_thread(apps_mod.finden, str(body["app"]), path)), None)
        if not app_:
            raise HTTPException(404, _t("Dieses Programm gibt es nicht."))
    return {"msg": await apps_mod.starten(app_, [path] if path else [])}


# ------------------------------------------------------------------ Rückfragen
@app.get("/api/questions")
async def questions():
    return [{k: v for k, v in q.items() if k != "future"} for q in agent_mod.QUESTIONS.values()]


@app.post("/api/questions/{qid}")
async def answer_question(qid: str, body: dict):
    return {"ok": agent_mod.resolve_question(qid, body.get("answer", ""))}


# ------------------------------------------------------------------ Mithilfe
@app.get("/api/helper")
async def helper_get():
    return {"list": automation.helper_list(), "state": automation.HELPER_STATE,
            "settings": {k: settings.get("helper." + k) for k in ("enabled", "interval", "quiet_from", "quiet_to", "target", "last")}}


@app.post("/api/helper")
async def helper_set(body: dict):
    if "list" in body:
        automation.helper_save(body["list"])
    for k in ("enabled", "interval", "quiet_from", "quiet_to", "target"):
        if k in body:
            settings.set("helper." + k, body[k])
    return {"ok": True}


@app.post("/api/helper/run")
async def helper_run():
    return {"msg": await automation.helper_run(broadcast, force=True)}


@app.post("/api/tools/run")
async def tools_run(body: dict):
    """Ein Werkzeug direkt ausprobieren (mit denselben Sicherheitsabfragen wie im Chat)."""
    from .tools import Ctx, run_tool

    async def emit(ev):
        if ev.get("type") in ("show", "approval", "question"):
            await broadcast(ev)
    ag = agent_mod.Agent(emit, source="dashboard")
    ctx = Ctx(emit=emit, approve=ag.approve, ask=ag.ask, session_id="tooltest", source="dashboard")
    res, err = await run_tool(body.get("name", ""), body.get("args") or {}, ctx)
    return {"result": res, "error": err}



# ------------------------------------------------------------------ Während der Arbeit reinschreiben
@app.post("/api/chat/steer")
async def chat_steer(body: dict):
    sid, text = body.get("session_id"), (body.get("message") or "").strip()
    if not text:
        raise HTTPException(400, _t("Leer"))
    ctx = agent_mod.nachreichen(sid, text)
    if ctx:
        await ctx.emit({"type": "steer", "texts": [text], "consumed": False})
    return {"ok": bool(ctx)}


# ------------------------------------------------------------------ Nutzung & Abrechnung
@app.get("/api/usage")
async def usage(days: int = 30):
    return features.usage_report(max(1, min(days, 120)))


@app.get("/api/billing")
async def billing():
    out = []
    for p in ("openrouter", "deepseek", "moonshot"):
        if settings.api_keys(p):
            b = await providers.billing(p)
            if b:
                out.append(b)
    return out


@app.get("/api/strengths")
async def strengths():
    return {k: {"label": v["label"], "over": v["over"]} for k, v in agent_mod.STRENGTH.items()}


from . import handy  # noqa: E402


# ------------------------------------------------------------------ Weitere Bereiche (eigene Dateien in flexano/routen/)
# Am Ende laden: Sie hängen ihre Routen an dieselbe App und benutzen die Namen von oben.
from .routen import entwickler as _r_entwickler  # noqa: E402,F401
from .routen import einrichtung as _r_einrichtung  # noqa: E402,F401
from .routen import medien as _r_medien  # noqa: E402,F401
from .routen import projekte as _r_projekte  # noqa: E402,F401
from .routen import handy as _r_handy  # noqa: E402,F401
from .routen import live as _r_live  # noqa: E402,F401
from .routen import assistent as _r_assistent  # noqa: E402,F401
