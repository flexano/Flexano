"""MCP-Server anbinden (Model Context Protocol) – lokal (stdio) oder übers Netz (Streamable HTTP).

In den Einstellungen unter mcp.servers, z. B.:
  {"name": "files", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/DEIN-NAME"], "enabled": true}
  {"name": "homeassistant", "url": "http://homeassistant.local:8123/api/mcp",
   "headers": {"Authorization": "Bearer ${token}"}, "access": "nachfragen", "enabled": true}

Geheimnisse (Token, API-Keys) stehen NICHT in den Einstellungen: „${feld}“ in env/headers/args/url wird beim Start
durch den gespeicherten Schlüssel „app_<name>_<feld>“ ersetzt (Einstellungen → Apps).

Rechte pro App („access“):
  steuern    – die KI darf alles direkt benutzen
  nachfragen – nur Lesen geht direkt, alles andere fragt vorher (Standard für neue Apps)
  lesen      – nur Werkzeuge, die laut App nichts verändern; der Rest ist ausgeblendet
"""
from __future__ import annotations
from .fehler import nebenbei, swallowed

import asyncio
import base64
import hashlib
import json
import os
import re
import time

from . import osapi, prozesse, schutz, store
from .config import settings
from .i18n import t as _t

_servers: dict[str, "Server | HttpServer"] = {}
PROTOCOL = "2025-06-18"
CLIENT = {"name": "flexano", "version": "1.0"}
ACCESS = ("steuern", "nachfragen", "lesen")
_PH = re.compile(r"\$\{(\w+)\}")


def secret_key(app: str, field: str) -> str:
    return f"app_{re.sub(r'[^a-z0-9]+', '_', app.lower()).strip('_')}_{field}"


def _fill(value, app: str):
    """„${feld}“ durch den gespeicherten Schlüssel ersetzen (auch in Listen/Dicts)."""
    if isinstance(value, str):
        return _PH.sub(lambda m: settings.secret(secret_key(app, m.group(1))) or "", value)
    if isinstance(value, list):
        return [_fill(v, app) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, app) for k, v in value.items()}
    return value


def missing_secrets(conf: dict) -> list[str]:
    """Welche „${feld}“-Schlüssel fehlen noch?"""
    found = set(_PH.findall(json.dumps({k: conf.get(k) for k in ("env", "headers", "args", "url")})))
    return sorted(f for f in found if not settings.secret(secret_key(conf.get("name", ""), f)))


class _App:
    """Was beide Verbindungsarten gemeinsam haben."""
    kind = ""

    def __init__(self, conf: dict):
        self.conf = conf
        self.name = conf["name"]
        self.tools: list = []
        self.error = ""
        self.needs_login = False
        self.version = PROTOCOL  # was der Server beim Anmelden bestätigt hat
        self._id = 0

    async def call(self, method: str, params: dict, timeout: float = 120) -> dict:
        raise NotImplementedError

    async def _load_tools(self):
        out, cursor = [], None
        for _ in range(50):  # manche Server liefern ihre Werkzeuge seitenweise
            res = await self.call("tools/list", {"cursor": cursor} if cursor else {}, 60)
            out += [t for t in res.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        self.tools = out

    @staticmethod
    def _answer(msg: dict) -> dict:
        """Auch der Server darf fragen: „Lebst du noch?“ und „Welche Ordner?“ beantworten wir, alles andere lehnen wir ab."""
        out = {"jsonrpc": "2.0", "id": msg.get("id")}
        if msg.get("method") == "ping":
            return {**out, "result": {}}
        if msg.get("method") == "roots/list":
            return {**out, "result": {"roots": []}}
        return {**out, "error": {"code": -32601, "message": "Method not found"}}

    @staticmethod
    def _result(msg: dict) -> dict:
        if "error" in msg:
            e = msg["error"]
            raise RuntimeError(str(e.get("message") or e) if isinstance(e, dict) else str(e))
        return msg.get("result") or {}


class Server(_App):
    """Lokales Programm, spricht MCP über stdin/stdout. Stürzt es ab, wird es beim nächsten Aufruf neu gestartet."""
    kind = "stdio"

    def __init__(self, conf: dict):
        super().__init__(conf)
        self.proc = None
        self._pending: dict[int, asyncio.Future] = {}
        self._stderr = ""
        self._stopped = False
        self._lock = asyncio.Lock()
        self._restarted = 0.0

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self):
        from .appkatalog import which, extra_path
        env = {**os.environ, **_fill(self.conf.get("env") or {}, self.name)}
        if extra_path():  # mitgeliefertes Node.js für npx-Apps
            env["PATH"] = extra_path() + os.pathsep + env.get("PATH", "")
        cmd = which(self.conf["command"]) or self.conf["command"]  # Windows: npx/uvx sind .cmd-Dateien; uvx auch aus der Flexano-Umgebung
        if not which(self.conf["command"]) and self.conf["command"] in ("npx", "uvx"):
            raise RuntimeError({"npx": "Node.js fehlt – unter Apps auf „Node.js laden“ drücken.",
                                "uvx": "uv fehlt – unter Apps auf „uv installieren“ drücken."}[self.conf["command"]])
        self._stderr, self._stopped = "", False
        self.proc = await asyncio.create_subprocess_exec(
            cmd, *_fill(self.conf.get("args") or [], self.name), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, limit=2 ** 24, **(osapi.hidden() if osapi.IS_WIN else {"start_new_session": True}))
        nebenbei(self._reader(self.proc), dauernd=True)
        nebenbei(self._errors(self.proc), dauernd=True)
        try:
            res = await self._ask("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT}, 120)
            self.version = str(res.get("protocolVersion") or PROTOCOL)
            await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            await self._load_tools()
        except BaseException:  # auch bei Zeitüberschreitung: kein halb gestartetes Programm übrig lassen
            await asyncio.shield(nebenbei(self.stop()))
            raise

    async def _send(self, msg):
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def _errors(self, proc):
        """Fehlerausgabe mitlesen – das Ende davon erklärt, warum eine App nicht startet."""
        while chunk := await proc.stderr.read(4096):
            self._stderr = (self._stderr + chunk.decode("utf-8", "replace"))[-3000:]

    async def _reader(self, proc):
        while True:
            try:
                line = await proc.stdout.readline()
            except ValueError:  # eine einzelne Nachricht über 16 MB
                continue
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue  # Plaudereien auf der Standardausgabe
            if not isinstance(msg, dict):
                continue
            if "method" in msg:
                if msg.get("id") is not None:
                    nebenbei(self._send(self._answer(msg)))
                elif msg["method"] == "notifications/tools/list_changed":
                    nebenbei(self._load_tools())
                continue
            fut = self._pending.pop(msg.get("id"), None)
            if fut and not fut.done():
                fut.set_result(msg)
        await asyncio.sleep(0.05)  # die letzten Zeilen der Fehlerausgabe noch abwarten
        for fut in self._pending.values():  # nichts ewig warten lassen
            if not fut.done():
                fut.set_exception(RuntimeError(self._why()))
        self._pending.clear()

    def _why(self) -> str:
        lines = [x.strip() for x in prozesse.sauber(self._stderr).splitlines() if x.strip()]
        hint = next((x for x in reversed(lines) if re.search(r"error|fehler|not found|cannot|denied|invalid|missing", x, re.I)), lines[-1] if lines else "")
        return "Das Programm der App hat sich beendet" + (f": {hint[:300]}" if hint else "")

    async def _ask(self, method, params, timeout):
        self._id += 1
        rid = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return self._result(await asyncio.wait_for(fut, timeout))
        except (asyncio.TimeoutError, asyncio.CancelledError) as e:
            if self.alive and method != "initialize":  # der App sagen, dass niemand mehr wartet
                nebenbei(self._send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": rid, "reason": "abgebrochen"}}))
            if isinstance(e, asyncio.CancelledError):
                raise
            raise RuntimeError(f"keine Antwort nach {int(timeout)} Sekunden") from None
        except (BrokenPipeError, ConnectionResetError):
            raise RuntimeError(self._why()) from None
        finally:
            self._pending.pop(rid, None)

    async def call(self, method, params, timeout=120):
        if not self.alive and not self._stopped:
            async with self._lock:
                if not self.alive:
                    if time.monotonic() - self._restarted < 20:  # stürzt immer wieder ab → nicht endlos neu starten
                        raise RuntimeError(self._why())
                    self._restarted = time.monotonic()
                    store.log(f"MCP '{self.name}' lief nicht mehr – starte neu", "warn")
                    await asyncio.wait_for(self.start(), 120)
        return await self._ask(method, params, timeout)

    async def stop(self):
        self._stopped = True
        if self.alive:
            await prozesse.stop(self.proc)  # samt allem, was npx & Co. gestartet haben


class HttpServer(_App):
    """App im Netz (z. B. Home Assistant), spricht MCP über „Streamable HTTP“."""
    kind = "http"

    def __init__(self, conf: dict):
        super().__init__(conf)
        self._session = ""
        self._ready = False  # erst nach dem Anmelden steht fest, welche Fassung beide sprechen
        self._client = None

    def _headers(self) -> dict:
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
             **{k: v for k, v in _fill(self.conf.get("headers") or {}, self.name).items() if v}}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        if self._ready:
            h["MCP-Protocol-Version"] = self.version
        return h

    async def _post(self, msg: dict, timeout: float = 120) -> dict | None:
        """Nachricht schicken → die Antwort mit unserer Nummer (None: keine)."""
        import httpx
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=timeout, follow_redirects=True, verify=not self.conf.get("insecure_tls", False))
        from . import mcp_oauth
        url = _fill(self.conf["url"], self.name)
        oauth = self.conf.get("auth") == "oauth"
        for attempt in (0, 1):
            h = self._headers()
            if oauth:  # Anmelden per Klick: Token holen (und bei Bedarf selbst erneuern)
                h["Authorization"] = "Bearer " + await mcp_oauth.access_token(self.name, force_refresh=attempt == 1)
            async with self._client.stream("POST", url, json=msg, headers=h, timeout=timeout) as r:
                if r.status_code == 401 and oauth:
                    if attempt == 0:
                        continue
                    mcp_oauth.logout(self.name)
                    raise mcp_oauth.LoginNeeded()
                if r.status_code == 401 and "authorization" not in {k.lower() for k in h}:
                    # ohne Token gefragt und der Dienst will eine Anmeldung → „Anmelden“ anbieten, falls er OAuth kann
                    raise mcp_oauth.LoginNeeded(mcp_oauth.metadata_url_from(r.headers.get("www-authenticate", "")))
                if r.status_code in (401, 403):
                    raise RuntimeError(f"Zugang abgelehnt ({r.status_code}) – stimmt der Schlüssel/Token?")
                if r.status_code == 404 and self._session:
                    self._session = ""  # Sitzung abgelaufen → einmal neu anmelden
                    raise ConnectionResetError("Sitzung abgelaufen")
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                if sid := r.headers.get("mcp-session-id"):
                    self._session = sid
                if "id" not in msg or "method" not in msg:
                    return None  # Mitteilungen bekommen keine Antwort
                if "text/event-stream" in r.headers.get("content-type", ""):
                    return await self._events(r, msg["id"])
                data = json.loads(await r.aread())
                return next((m for m in data if m.get("id") == msg["id"]), None) if isinstance(data, list) else data
        return None

    async def _events(self, r, want) -> dict | None:
        """Antwort aus einem Ereignis-Strom holen – ohne zu warten, bis der Server die Leitung schließt."""
        data: list[str] = []
        async for line in r.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
                continue
            if line.strip() or not data:
                continue
            msg = _event(data)
            data = []
            if msg is None:
                continue
            if "method" in msg:
                if msg.get("id") is not None:
                    nebenbei(self._post(self._answer(msg), 30))
            elif msg.get("id") == want:
                return msg
        msg = _event(data)
        return msg if msg and msg.get("id") == want else None

    async def call(self, method, params, timeout=120, _retry=True):
        self._id += 1
        try:
            msg = await self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}, timeout)
        except ConnectionResetError:
            if not _retry:
                raise
            await self._initialize()
            return await self.call(method, params, timeout, _retry=False)
        if not isinstance(msg, dict):
            raise RuntimeError("Keine Antwort von der App")
        return self._result(msg)

    async def _initialize(self):
        self._session, self._ready = "", False
        res = await self.call("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT}, 30, _retry=False)
        self.version, self._ready = str(res.get("protocolVersion") or PROTOCOL), True
        try:
            await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 30)
        except Exception:
            swallowed()  # manche Server antworten darauf nicht – egal

    async def start(self):
        await self._initialize()
        await self._load_tools()

    async def stop(self):
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                swallowed()
            self._client = None


def _event(data: list[str]) -> dict | None:
    try:
        msg = json.loads("\n".join(data)) if data else None
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


def make(conf: dict):
    return HttpServer(conf) if conf.get("url") else Server(conf)


async def start_one(conf: dict):
    s = make(conf)
    miss = missing_secrets(conf)
    if miss:
        s.error = "Es fehlt noch: " + ", ".join(miss)
    else:
        try:
            await asyncio.wait_for(s.start(), 150 if s.kind == "stdio" else 60)  # npx & Co. laden beim ersten Mal erst herunter
            store.log(f"MCP '{s.name}' gestartet: {len(s.tools)} Werkzeuge")
        except Exception as e:
            from .mcp_oauth import LoginNeeded
            s.error = str(e) or type(e).__name__
            s.needs_login = isinstance(e, LoginNeeded)
            store.log(f"MCP '{s.name}' Fehler: {s.error}", "warn" if s.needs_login else "error")
    return s


async def start_all():
    await stop_all()
    confs = [c for c in settings.get("mcp.servers", []) or []
             if c.get("enabled", True) and c.get("name") and (c.get("command") or c.get("url"))]

    async def one(conf):
        s = await start_one(conf)
        if old := _servers.pop(conf["name"], None):  # inzwischen von Hand neu gestartet
            await old.stop()
        _servers[conf["name"]] = s
    await asyncio.gather(*(one(c) for c in confs))  # eine langsame App hält die anderen nicht auf


async def neu_starten(name: str) -> str:
    """Nur diese eine App neu starten → "" oder warum es nicht ging."""
    conf = next((c for c in settings.get("mcp.servers", []) or [] if c.get("name") == name and c.get("enabled", True)), None)
    if not conf:  # ausgeschaltet oder entfernt
        if old := _servers.pop(name, None):
            await old.stop()
        return ""
    s = await start_one(conf)
    if old := _servers.pop(name, None):
        await old.stop()
    _servers[name] = s
    return s.error


async def stop_all():
    old = list(_servers.values())
    _servers.clear()
    await asyncio.gather(*(s.stop() for s in old), return_exceptions=True)


def status():
    return [{"name": n, "kind": s.kind, "tools": [t["name"] for t in s.tools], "error": s.error,
             "access": s.conf.get("access") or "steuern", "needs_login": s.needs_login} for n, s in list(_servers.items())]


def _read_only(t: dict) -> bool:
    return bool((t.get("annotations") or {}).get("readOnlyHint"))


def full_name(server: str, tool: str) -> str:
    """Name für die KI. Die Anbieter erlauben nur Buchstaben, Ziffern, _ und -, höchstens 64 Zeichen – gekürzte Namen bleiben eindeutig."""
    full = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp__{server}__{tool}")
    return full if len(full) <= 64 else full[:55] + "_" + hashlib.sha1(f"{server}/{tool}".encode()).hexdigest()[:8]


async def _use(s: _App, tool: str, args: dict, ctx) -> str:
    title = s.conf.get("title") or s.name
    try:
        res = await s.call("tools/call", {"name": tool, "arguments": args})
    except OSError as e:
        raise RuntimeError(f"Die App „{title}“ ist nicht erreichbar ({e})") from None
    except Exception as e:
        if type(e).__module__.startswith("httpx"):
            raise RuntimeError(f"Die App „{title}“ ist nicht erreichbar ({str(e) or type(e).__name__})") from None
        raise
    out = []
    for c in res.get("content") or []:
        kind = c.get("type")
        if kind == "text":
            out.append(c.get("text") or "")
        elif kind in ("image", "audio") and c.get("data"):
            out.append(await _save(s.name, c, ctx))
        elif kind == "resource":
            r = c.get("resource") or {}
            out.append(r.get("text") or f"[Datei: {r.get('uri', '')}]")
        elif kind == "resource_link":
            out.append(f"[Datei: {c.get('name') or ''} {c.get('uri', '')}]")
        else:
            out.append(f"[{kind}]")
    text = "\n".join(x for x in out if x)
    if not text:
        extra = res.get("structuredContent")
        text = json.dumps(extra, ensure_ascii=False, indent=1) if extra else "" if res.get("isError") else "Erledigt (die App hat nichts zurückgemeldet)."
    if res.get("isError"):
        raise RuntimeError(text[:2000] or "Die App meldet einen Fehler ohne Beschreibung")
    from .features import untrusted
    from .tools import _cut
    return untrusted(_cut(text), f"App {title}")


async def _save(app: str, c: dict, ctx) -> str:
    """Bild oder Ton von einer App im Arbeitsordner ablegen und im Chat zeigen."""
    from .tools import _path
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/ogg": "ogg"}.get(c.get("mimeType") or "", "")
    if not ext:
        return f"[{c.get('type')} im Format {c.get('mimeType')}]"
    try:
        raw = base64.b64decode(c["data"], validate=False)
    except ValueError:
        return f"[{c.get('type')}, beschädigt]"
    p = _path("apps") / f"{re.sub(r'[^a-z0-9]+', '-', app.lower()).strip('-') or 'app'}-{time.strftime('%Y%m%d-%H%M%S')}-{hashlib.sha1(raw).hexdigest()[:6]}.{ext}"
    p.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(p.write_bytes, raw)
    if c["type"] == "image":
        await ctx.emit({"type": "image", "path": str(p)})
        return f"[Bild gespeichert: {p} – der Nutzer sieht es im Chat, ansehen kannst du es mit look_at_image]"
    return f"[Ton gespeichert: {p}]"


def _frage(app: str, aktion: str, args: dict) -> str:
    """Was die App genau tun soll – mit allem, was ihr übergeben wird."""
    zeilen = [f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in (args or {}).items()]
    return "\n".join([_t("Die App „{app}“ soll „{aktion}“ ausführen", app=app, aktion=aktion), *([schutz.sichtbar("\n".join(zeilen))] if zeilen else [])])


def tools():
    from .tools import Tool
    out = []
    for sname, s in list(_servers.items()):
        access = s.conf.get("access") or "steuern"  # alte Einträge ohne „access“ verhalten sich wie bisher
        title = s.conf.get("title") or sname
        for t in s.tools:
            ro = _read_only(t)
            if access == "lesen" and not ro:
                continue

            async def fn(args, ctx, _s=s, _n=t["name"]):
                return await _use(_s, _n, args, ctx)

            ask = None
            if access == "nachfragen" and not ro:
                def ask(args, _title=title, _n=t["name"]):
                    return _frage(_title, _n, args)
            out.append(Tool(full_name(sname, t["name"]), f"mcp:{sname}", (t.get("description") or t.get("title") or t["name"])[:1000],
                            t.get("inputSchema") or {"type": "object", "properties": {}}, fn, ask, force_ask=ask is not None, writes=not ro))
    return out


def get(name):
    return next((t for t in tools() if t.name == name), None)
