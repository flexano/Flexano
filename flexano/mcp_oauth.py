"""Anmelden per Klick für Apps im Netz (OAuth 2.1 nach der MCP-Autorisierungs-Spezifikation).

Ablauf:
 1. Die App antwortet ohne Anmeldung mit 401 und verweist auf ihre „Protected Resource Metadata“ (RFC 9728).
 2. Daraus: Anmelde-Server → dessen Metadaten (RFC 8414 / OpenID).
 3. Flexano meldet sich als App an – per Selbst-Registrierung (RFC 7591), sonst mit seiner Adresse als Kennung
    (Client-ID-Metadaten, z. B. Home Assistant).
 4. Du meldest dich im Browser beim Dienst an (mit PKCE S256, „resource“ nach RFC 8707).
 5. Der Dienst schickt dich zurück zu Flexano; Flexano tauscht den Code gegen Token und erneuert sie selbst.
Die Token liegen im Schlüsselspeicher (nie in den Einstellungen).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from .config import settings
from .i18n import t as _t

CALLBACK = "/api/apps/oauth/callback"
_PENDING: dict[str, dict] = {}  # state → laufende Anmeldung (10 Minuten gültig, nur einmal benutzbar)
_LOCKS: dict[tuple, asyncio.Lock] = {}  # je App: nur einer erneuert den Token, die anderen warten auf ihn


class LoginNeeded(RuntimeError):
    """Die App braucht eine Anmeldung (401 mit Hinweis auf OAuth)."""

    def __init__(self, metadata_url: str = ""):
        super().__init__(_t("Anmeldung nötig – unter Apps auf „Anmelden“ drücken."))
        self.metadata_url = metadata_url


class Abgelehnt(RuntimeError):
    """Der Dienst nimmt diese Anmeldung nicht (mehr) an – anders als „gerade nicht erreichbar“."""


def _key(app: str) -> str:
    from .mcp import secret_key
    return secret_key(app, "oauth")


def _load(app: str) -> dict:
    try:
        return json.loads(settings.secret(_key(app)) or "{}")
    except Exception:
        return {}


def _save(app: str, data: dict):
    settings.set_secret(_key(app), json.dumps(data) if data else "")


def logged_in(app: str) -> bool:
    return bool(_load(app).get("access_token"))


def logout(app: str):
    _save(app, {})


def metadata_url_from(www_authenticate: str) -> str:
    m = re.search(r'resource_metadata="([^"]+)"', www_authenticate or "")
    return m.group(1) if m else ""


def _scope_from(www_authenticate: str) -> str:
    m = re.search(r'\bscope="([^"]*)"', www_authenticate or "")
    return m.group(1).strip() if m else ""


def _origin(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, "", "", ""))


def _check_url(url: str, base: str):
    """Nur http(s); http nur, wenn auch die App selbst über http läuft (z. B. Home Assistant im Heimnetz)."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise RuntimeError(_t("Ungültige Adresse vom Anmelde-Server: {url}", url=url))
    if p.scheme == "http" and urlsplit(base).scheme == "https":
        raise RuntimeError(_t("Der Anmelde-Server will unverschlüsselt (http) arbeiten – abgelehnt."))


async def _json(c: httpx.AsyncClient, url: str) -> dict:
    try:
        r = await c.get(url)
        d = r.json() if r.status_code == 200 else {}
        return d if isinstance(d, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}


async def discover(server_url: str, metadata_url: str = "") -> dict:
    """Anmelde-Server und seine Adressen herausfinden."""
    scope, base = "", _origin(server_url)
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        if not metadata_url:
            r = await c.post(server_url, json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
                             headers={"Accept": "application/json, text/event-stream"})
            www = r.headers.get("www-authenticate", "")
            metadata_url, scope = metadata_url_from(www), _scope_from(www)
        if metadata_url:
            _check_url(metadata_url, server_url)
        prm, path = {}, urlsplit(server_url).path.rstrip("/")
        for u in dict.fromkeys(x for x in (metadata_url, f"{base}/.well-known/oauth-protected-resource{path}", f"{base}/.well-known/oauth-protected-resource") if x):
            if prm := await _json(c, u):
                break
        resource = str(prm.get("resource") or server_url)
        if _origin(resource).lower() != base.lower():  # sonst bekäme diese App den Zugang zu einem ganz anderen Dienst in die Hand
            raise RuntimeError(_t("Die App verlangt eine Anmeldung für einen anderen Dienst ({host}) – abgelehnt.", host=urlsplit(resource).netloc or resource[:80]))
        issuer = str((prm.get("authorization_servers") or [None])[0] or base)
        _check_url(issuer, server_url)
        ipath = urlsplit(issuer).path.rstrip("/")
        meta = {}
        for u in dict.fromkeys((f"{_origin(issuer)}/.well-known/oauth-authorization-server{ipath}", f"{_origin(issuer)}/.well-known/openid-configuration{ipath}",
                                f"{issuer.rstrip('/')}/.well-known/oauth-authorization-server", f"{issuer.rstrip('/')}/.well-known/openid-configuration")):
            meta = await _json(c, u)
            if meta.get("authorization_endpoint"):
                break
    if not meta.get("authorization_endpoint") or not meta.get("token_endpoint"):
        raise RuntimeError(_t("Diese App bietet keine Anmeldung per Klick an – bitte einen Token eintragen."))
    for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        if meta.get(k):
            _check_url(meta[k], server_url)
    if "S256" not in (meta.get("code_challenge_methods_supported") or ["S256"]):
        raise RuntimeError(_t("Der Anmelde-Server unterstützt kein sicheres PKCE (S256)."))
    # Nur die Rechte, die die App selbst nennt – nicht alles, was der Anmelde-Server zu vergeben hat
    rights = scope.split() or [str(x) for x in prm.get("scopes_supported") or []]
    if rights and "offline_access" in (meta.get("scopes_supported") or []) and "offline_access" not in rights:
        rights.append("offline_access")  # sonst müsste man sich ständig neu anmelden
    return {"resource": resource, "issuer": issuer, "scope": " ".join(rights),
            **{k: meta.get(k) for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint")}}


async def _register(url: str, redirect: str) -> dict:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(url, json={
            "client_name": "Flexano", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"})
    if r.status_code >= 400:
        raise RuntimeError(_t("Der Dienst hat Flexano nicht als App angenommen ({code}).", code=r.status_code))
    return r.json()


async def start(app: str, server_url: str, flexano_base: str) -> str:
    """Anmeldung beginnen. Gibt die Adresse zurück, die im Browser geöffnet wird."""
    redirect = flexano_base.rstrip("/") + CALLBACK
    try:
        meta = await discover(server_url)
        if meta.get("registration_endpoint"):
            reg = await _register(meta["registration_endpoint"], redirect)
        else:  # Adresse als Kennung (z. B. Home Assistant / IndieAuth)
            reg = {"client_id": flexano_base.rstrip("/") + "/"}
    except (httpx.HTTPError, ValueError) as e:
        raise RuntimeError(_t("Der Dienst ist gerade nicht erreichbar ({e}).", e=str(e)[:120] or type(e).__name__)) from None
    if not reg.get("client_id"):
        raise RuntimeError(_t("Der Dienst hat Flexano keine Kennung gegeben."))
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    for s, p in list(_PENDING.items()):
        if time.time() - p["ts"] > 600:
            _PENDING.pop(s, None)
    _PENDING[state] = {"app": app, "verifier": verifier, "redirect": redirect, "client_id": reg["client_id"],
                       "client_secret": reg.get("client_secret") or "", "auth_method": reg.get("token_endpoint_auth_method") or "",
                       "token_endpoint": meta["token_endpoint"], "resource": meta["resource"], "ts": time.time()}
    q = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": redirect, "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256", "resource": meta["resource"]}
    if meta["scope"]:
        q["scope"] = meta["scope"]
    sep = "&" if "?" in meta["authorization_endpoint"] else "?"
    return meta["authorization_endpoint"] + sep + urlencode(q)


async def _token_request(who: dict, data: dict) -> dict:
    """who = gespeicherte Angaben zur Anmeldung (Adresse, Kennung, Geheimnis)."""
    data = {**data, "client_id": who["client_id"]}
    basic = None
    if who.get("client_secret"):
        if who.get("auth_method") == "client_secret_basic":
            basic = httpx.BasicAuth(who["client_id"], who["client_secret"])
        else:
            data["client_secret"] = who["client_secret"]
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(who["token_endpoint"], data=data, headers={"Accept": "application/json"}, **({"auth": basic} if basic else {}))
    except httpx.HTTPError as e:
        raise RuntimeError(_t("Der Anmelde-Server ist gerade nicht erreichbar ({e}).", e=str(e)[:120] or type(e).__name__)) from None
    if r.status_code in (400, 401, 403):
        raise Abgelehnt(_t("Der Dienst hat die Anmeldung abgelehnt ({code})", code=r.status_code))
    if r.status_code >= 400:
        raise RuntimeError(_t("Der Anmelde-Server ist gerade gestört ({code}).", code=r.status_code))
    try:
        tok = r.json()
    except ValueError:
        tok = {}
    if not isinstance(tok, dict) or not tok.get("access_token"):
        raise RuntimeError(_t("Der Dienst hat keinen Zugangs-Token geschickt."))
    return tok


def _until(tok: dict) -> float:
    """Wann läuft der Token ab? 0 = der Dienst sagt nichts dazu (dann gilt er, bis der Dienst ihn ablehnt)."""
    try:
        return time.time() + float(tok["expires_in"])
    except (KeyError, TypeError, ValueError):
        return 0


async def finish(state: str, code: str) -> str:
    """Rückkehr vom Dienst: Code gegen Token tauschen. Gibt den App-Namen zurück."""
    p = _PENDING.pop(state, None)  # nur einmal benutzbar
    if not p or time.time() - p["ts"] > 600:
        raise RuntimeError(_t("Diese Anmeldung ist abgelaufen oder unbekannt – bitte noch einmal auf „Anmelden“ drücken."))
    tok = await _token_request(p, {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect"],
                                   "code_verifier": p["verifier"], "resource": p["resource"]})
    _save(p["app"], {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or "", "expires_at": _until(tok),
                     **{k: p[k] for k in ("token_endpoint", "client_id", "client_secret", "auth_method", "resource")}})
    return p["app"]


async def access_token(app: str, force_refresh: bool = False) -> str:
    """Gültigen Zugangs-Token liefern – bei Bedarf selbst erneuern.

    Abgemeldet wird nur, wenn der Dienst die Anmeldung wirklich ablehnt – nicht, weil gerade das Internet fehlt."""
    d = _load(app)
    if not d.get("access_token"):
        raise LoginNeeded()
    due = bool(d.get("refresh_token") and d.get("expires_at")) and time.time() > float(d["expires_at"]) - 60
    if not force_refresh and not due:
        return d["access_token"]
    async with _LOCKS.setdefault((app, id(asyncio.get_running_loop())), asyncio.Lock()):
        now = _load(app)
        if now.get("access_token") and now["access_token"] != d["access_token"]:
            return now["access_token"]  # inzwischen hat ein anderer Aufruf erneuert (der alte Erneuerungs-Token gilt nur einmal)
        if not d.get("refresh_token"):
            logout(app)
            raise LoginNeeded()
        try:
            tok = await _token_request(d, {"grant_type": "refresh_token", "refresh_token": d["refresh_token"], "resource": d.get("resource", "")})
        except Abgelehnt:
            logout(app)
            raise LoginNeeded() from None
        d.update(access_token=tok["access_token"], expires_at=_until(tok), refresh_token=tok.get("refresh_token") or d["refresh_token"])
        _save(app, d)
        return d["access_token"]
