"""Erweiterungen (Plugins wie bei OpenClaw) – ein Ordner pro Erweiterung in data/extensions/<name>/

    extension.json   Name, Titel, Beschreibung, Symbol, Einstellungen
    main.py          Python-Code (alles optional):
        TOOLS = [{"name", "description", "parameters", "run": funktion(args[, flexano])}]   neue Werkzeuge
        ROUTES = {"name": funktion(body[, flexano])}   eigene Schnittstellen  -> /api/ext/<erweiterung>/<name>
        async def run(flexano)                         Hintergrund-Aufgabe (z. B. eigener Chat-Kanal, Überwachung) – muss async sein
        def on_message(text, info) -> text|None     Hook: bevor Flexano eine Nachricht bearbeitet
        def after_answer(answer, info) -> text|None Hook: bevor die Antwort rausgeht
        def on_tool_call(name, args, info) -> None | "Grund zum Ablehnen" | dict (neue Argumente)
        async def on_startup(flexano)
        Werkzeuge, Schnittstellen und Hooks dürfen normale oder async Funktionen sein (normale laufen in einem eigenen Faden).
    page.html        eigene Dashboard-Seite (bekommt eine eigene Seite im Menü)

Das Objekt `flexano` (auch als Modul-Variable FLEXANO verfügbar) bietet:
    flexano.setting(key), flexano.set_setting(key, value), flexano.log(text), await flexano.notify(text),
    await flexano.ask(text) -> Antwort, await flexano.chat_message(chat, user, name, text, reply) (eigener Kanal),
    flexano.http (httpx-Client), flexano.data_dir (eigener Ordner für Dateien),
    await flexano.tool(name, args) -> Text   JEDES Flexano-Werkzeug und jede verbundene App benutzen (Browser, PC steuern,
        Programme öffnen, Befehle, Kalender, Home Assistant …) – mit denselben Sicherheitsregeln und Rückfragen wie im Chat,
    flexano.tools() -> Liste der verfügbaren Werkzeug-Namen
"""
from __future__ import annotations

import asyncio
import contextvars
import importlib.util
import inspect
import io
import json
import re
import sys
import time
import traceback
import zipfile
from pathlib import Path

from . import ablage, store
from .config import DATA, settings
from .fehler import Eingabefehler, nebenbei, swallowed
from .i18n import t as _t

# Werkzeug-Kontext des gerade laufenden Gesprächs (damit Rückfragen aus einer Erweiterung beim Nutzer ankommen)
_CTX: contextvars.ContextVar = contextvars.ContextVar("flexano_ext_ctx", default=None)
NO_TOOLS_FROM_EXT = {"feature_build", "extension_create", "tool_create"}  # keine Endlos-Schleifen „Funktion baut Funktion“


class ToolError(RuntimeError):
    """Ein Flexano-Werkzeug hat einen Fehler gemeldet (oder der Nutzer hat abgelehnt)."""


class NichtGefunden(LookupError):
    """Diese Erweiterung oder Schnittstelle gibt es nicht (oder sie ist ausgeschaltet)."""


EXT_DIR = DATA / "extensions"
EXT_DIR.mkdir(parents=True, exist_ok=True)
DATEIEN = ("extension.json", "main.py", "page.html", "README.md")
LOADED: dict[str, dict] = {}   # name -> {"module", "manifest", "error", "task", "provides"}
LADEZEIT = 60                  # Sekunden: so lange darf das Laden dauern
HOOKZEIT = 15                  # … und so lange ein Hook je Nachricht
_SCHLEIFE = {"create_task", "ensure_future", "get_running_loop", "get_event_loop"}  # so ein Code muss im Haupt-Faden laufen


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", _ohne_umlaute(name).lower()).strip("-")[:40] or "erweiterung"


def _ohne_umlaute(text) -> str:
    text = str(text or "")
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue"), ("ß", "ss")):
        text = text.replace(a, b)
    return text


def werkzeugname(name) -> str:
    """Die KI-Anbieter nehmen in Werkzeugnamen nur einfache Buchstaben, Ziffern, _ und - (sonst lehnen sie die ganze Anfrage ab)."""
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", _ohne_umlaute(name)).strip("_")[:64]


def freier_name(name: str) -> str:
    """„wetter“, sonst „wetter-2“ … – so überschreibt Neues nie eine vorhandene Erweiterung."""
    name, n = slug(name), 2
    frei = name
    while (EXT_DIR / frei).exists() or (EXT_DIR / frei).is_symlink():
        frei = f"{name[:36]}-{n}"
        n += 1
    return frei


# ------------------------------------------------------------------ Schnittstelle für Erweiterungen
class FlexanoAPI:
    def __init__(self, name: str):
        self.name = name
        self.data_dir = EXT_DIR / name / "daten"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    @property
    def http(self):
        from . import providers
        return providers.http()

    def setting(self, key, default=None):
        val = (settings.get(f"extensions.{self.name}") or {}).get(key)
        if val is None:
            val = ((manifest(self.name).get("settings") or {}).get(key) or {}).get("default", default)
        return val

    def set_setting(self, key, value):
        cur = dict(settings.get(f"extensions.{self.name}") or {})
        cur[key] = value
        settings.set(f"extensions.{self.name}", cur)

    def log(self, text):
        store.log(f"[{self.name}] {text}")

    async def notify(self, text, channel=None):
        from . import channels
        return await channels.notify(text, channel)

    async def ask(self, text, regler=None):
        from .agent import Agent
        sid = store.new_session(title=f"🧩 {self.name}: {text[:40]}", source="erweiterung")

        async def emit(ev):
            pass
        return await Agent(emit, source="erweiterung", regler=regler).run(text, sid)

    async def chat_message(self, chat, user, name, text, reply):
        """Für eigene Chat-Kanäle: Nachricht an Flexano geben, Antwort kommt über reply(text)."""
        from . import channels
        await channels.handle(f"ext_{self.name}", str(chat), str(user), name or str(user), text, reply)

    def tools(self) -> list[str]:
        """Namen aller Werkzeuge, die diese Erweiterung über tool() benutzen kann."""
        from .tools import active_tools
        return sorted(t.name for t in active_tools() if t.name not in NO_TOOLS_FROM_EXT and not t.group.startswith(f"ext:{self.name}"))

    async def tool(self, name: str, args: dict | None = None) -> str:
        """Ein Flexano-Werkzeug benutzen – genau wie die KI im Chat (gleiche Rechte, gleiche Rückfragen).
        Läuft die Erweiterung gerade für ein Gespräch, landen Rückfragen dort. Im Hintergrund (ohne Gespräch) wird bei
        riskanten Aktionen NICHT gefragt, sondern abgelehnt – außer Flexano steht auf „Voll“."""
        from .tools import Ctx, run_tool
        if name in NO_TOOLS_FROM_EXT:
            raise ToolError(f"Werkzeug „{name}“ ist für Erweiterungen gesperrt.")
        ctx = _CTX.get()
        if ctx is None:
            async def _emit(ev):
                pass

            async def _deny(*a, **k):
                self.log(f"Rückfrage im Hintergrund abgelehnt: {a[:2]}")
                return False
            ctx = Ctx(emit=_emit, approve=_deny, source=f"erweiterung:{self.name}")
        res, err = await run_tool(name, args or {}, ctx)
        if err:
            raise ToolError(res)
        return res


# ------------------------------------------------------------------ Laden
def manifest(name: str) -> dict:
    try:
        m = json.loads((EXT_DIR / name / "extension.json").read_text("utf-8"))
        return m if isinstance(m, dict) else {"name": name}
    except Exception:
        return {"name": name}


def enabled(name: str) -> bool:
    return name in (settings.get("extensions_enabled") or [])


def pending(name: str) -> bool:
    return (EXT_DIR / name / ".wartet").exists()


def _provides(mod, name) -> list:
    out = []
    tools = getattr(mod, "TOOLS", None)
    if tools:
        out.append(_t("1 Werkzeug") if len(tools) == 1 else _t("{n} Werkzeuge", n=len(tools)))
    for h, label in (("on_message", _t("Hook: Nachricht")), ("after_answer", _t("Hook: Antwort")), ("on_tool_call", _t("Hook: Werkzeug")),
                     ("run", _t("Hintergrund-Aufgabe")), ("on_startup", _t("Start-Aktion"))):
        if callable(getattr(mod, h, None)):
            out.append(label)
    if getattr(mod, "ROUTES", None):
        out.append(_t("Schnittstellen"))
    if (EXT_DIR / name / "page.html").exists():
        out.append(_t("Dashboard-Seite"))
    return out


def _haupt_faden(code) -> bool:
    return bool(code and _SCHLEIFE & set(code.co_names))


async def _call(fn, *a):
    """Funktion einer Erweiterung aufrufen. Normale (nicht async) Funktionen laufen in einem eigenen Faden:
    Wartet dort etwas (Internet, sleep …), läuft Flexano trotzdem weiter."""
    if inspect.iscoroutinefunction(fn):
        return await fn(*a)
    r = fn(*a) if _haupt_faden(getattr(fn, "__code__", None)) else await asyncio.to_thread(fn, *a)
    return await r if inspect.isawaitable(r) else r


async def _invoke(fn, arg, api):
    """Ruft fn(arg) oder – wenn die Funktion zwei Werte erwartet – fn(arg, flexano) auf."""
    try:
        n = len([p for p in inspect.signature(fn).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
    except (TypeError, ValueError):
        n = 1
    return await _call(fn, *((arg, api) if n >= 2 else (arg,)))


async def _supervise(name: str, info: dict):
    """Hält die Hintergrund-Aufgabe am Laufen: Nach einem Fehler startet sie mit wachsendem Abstand neu."""
    delay = 5
    while LOADED.get(name) is info and enabled(name):
        seit = time.time()
        gut = asyncio.get_running_loop().call_later(60, lambda: info.update(error=""))  # läuft wieder eine Minute → alter Fehler ist erledigt
        try:
            await info["module"].run(info["api"])
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            delay = 5 if time.time() - seit > 600 else delay
            info["error"] = _t("Hintergrund-Aufgabe: {e}", e=f"{type(e).__name__}: {e}")
            info["trace"] = traceback.format_exc()[-2000:]
            store.log(f"Erweiterung {name}: {e}", "warn")
        finally:
            gut.cancel()
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)


async def load(name: str, hintergrund: bool = True) -> dict:
    """hintergrund=False: nur Werkzeuge und Hooks (im Terminal – was sie dauerhaft tut, erledigt schon das laufende Flexano)."""
    await unload(name)
    d = EXT_DIR / name
    info = {"module": None, "manifest": manifest(name), "error": "", "trace": "", "task": None, "provides": [], "loaded_at": time.time()}
    LOADED[name] = info
    if pending(name):
        info["error"] = _t("Wartet auf deine Freigabe")
        return info
    if not (d / "main.py").exists():
        info["error"] = _t("main.py fehlt")
        return info
    modname = f"flexano_ext_{name.replace('-', '_')}"
    try:
        spec = importlib.util.spec_from_file_location(modname, d / "main.py")
        mod = importlib.util.module_from_spec(spec)
        api = FlexanoAPI(name)
        mod.FLEXANO = api
        mod.NOVA = api  # alte Erweiterungen (vor der Umbenennung) laufen weiter
        sys.modules[modname] = mod  # sonst scheitern z. B. @dataclass und pickle
        code = await asyncio.to_thread(spec.loader.get_code, modname)
        if _haupt_faden(code):
            spec.loader.exec_module(mod)
        else:
            await asyncio.wait_for(asyncio.to_thread(spec.loader.exec_module, mod), LADEZEIT)
        info.update(module=mod, api=api, provides=_provides(mod, name))
        _werkzeuge(name, info)
        if hintergrund and callable(getattr(mod, "on_startup", None)):
            await asyncio.wait_for(_call(mod.on_startup, api), LADEZEIT)
        if hintergrund and callable(getattr(mod, "run", None)):
            if inspect.iscoroutinefunction(mod.run):
                info["task"] = nebenbei(_supervise(name, info), dauernd=True)
            else:
                info["error"] = _t("run(flexano) muss mit „async def“ beginnen – die Hintergrund-Aufgabe läuft nicht.")
        store.log(f"Erweiterung geladen: {name}")
    except asyncio.TimeoutError:
        info["error"] = _t("Hängt beim Laden (über {n} Sekunden)", n=LADEZEIT)
        store.log(f"Erweiterung {name}: {info['error']}", "error")
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
        info["trace"] = traceback.format_exc()[-2000:]
        store.log(f"Erweiterung {name} Fehler: {e}", "error")
    return info


async def unload(name: str):
    info = LOADED.pop(name, None)
    task = (info or {}).get("task")
    if task and not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=3)  # erst Verbindungen und Dateien schließen lassen, dann kommt der neue Stand
    sys.modules.pop(f"flexano_ext_{name.replace('-', '_')}", None)


def _ordner() -> list[Path]:
    return sorted(d for d in EXT_DIR.iterdir() if d.is_dir() and not d.name.startswith("."))


async def load_all(hintergrund: bool = True):
    for d in _ordner():
        if enabled(d.name) and not pending(d.name):
            await load(d.name, hintergrund)


def all_info() -> list[dict]:
    out = []
    for d in _ordner():
        m = manifest(d.name)
        info = LOADED.get(d.name, {})
        out.append({"name": d.name, "title": m.get("title") or d.name, "description": m.get("description", ""), "icon": m.get("icon", "🧩"),
                    "version": m.get("version", ""), "author": m.get("author", ""), "enabled": enabled(d.name), "pending": pending(d.name),
                    "loaded": bool(info.get("module")), "error": info.get("error", ""), "trace": info.get("trace", ""),
                    "provides": info.get("provides") or [], "has_page": (d / "page.html").exists(),
                    "settings_schema": m.get("settings") if isinstance(m.get("settings"), dict) else {}, "settings": settings.get(f"extensions.{d.name}") or {},
                    "files": sorted(p.name for p in d.iterdir() if p.is_file() and not p.name.startswith(".")),
                    "linked": str(d.resolve()) if d.is_symlink() else "",
                    "versions": len([v for v in (d / ".versionen").iterdir() if v.is_dir()]) if (d / ".versionen").exists() else 0})
    return out


# ------------------------------------------------------------------ Hooks (werden vom Agenten aufgerufen)
def _active():
    return [(n, i["module"]) for n, i in list(LOADED.items()) if i.get("module") and enabled(n)]


async def _hook(name: str, mod, was: str, *a):
    """Einen Hook aufrufen. Fehler stehen im Protokoll; hängt er, wird er bis zum nächsten Laden übersprungen – so hält eine kaputte Erweiterung nie den Chat auf."""
    info, fn = LOADED.get(name) or {}, getattr(mod, was, None)
    if not callable(fn) or was in info.get("haengt", ()):
        return None
    try:
        return await asyncio.wait_for(_call(fn, *a), HOOKZEIT)
    except asyncio.TimeoutError:
        info.setdefault("haengt", set()).add(was)
        info["error"] = _t("{hook} hängt (über {n} Sekunden) – wird bis zum Neuladen übersprungen", hook=was, n=HOOKZEIT)
        store.log(f"Erweiterung {name}: {info['error']}", "warn")
    except Exception as e:
        store.log(f"Hook {was} ({name}): {type(e).__name__}: {e}", "warn")
    return None


async def hook_message(text: str, info: dict) -> str:
    for n, m in _active():
        r = await _hook(n, m, "on_message", text, info)
        text = r if isinstance(r, str) else text
    return text


async def hook_answer(answer: str, info: dict) -> str:
    for n, m in _active():
        r = await _hook(n, m, "after_answer", answer, info)
        answer = r if isinstance(r, str) else answer
    return answer


async def hook_tool(name: str, args: dict, info: dict):
    """Gibt (args, ablehnungsgrund) zurück."""
    for n, m in _active():
        r = await _hook(n, m, "on_tool_call", name, args, info)
        if isinstance(r, str) and r:
            return args, f"Erweiterung „{n}“ hat abgelehnt: {r}"
        if isinstance(r, dict):
            args = r
    return args, None


def _werkzeuge(name: str, info: dict) -> list:
    """Werkzeuge einer geladenen Erweiterung – einmal aufgebaut, neu nur, wenn sie ihre Liste selbst ändert."""
    from .tools import Tool
    roh = getattr(info["module"], "TOOLS", None)
    roh = roh if isinstance(roh, (list, tuple)) else []
    if info.get("von") == len(roh):
        return info["werkzeuge"]
    out, api = [], info.get("api")
    for t in roh:
        try:
            fn, wname = t["run"], werkzeugname(t["name"])
            if not callable(fn) or not wname:
                raise ValueError("braucht name und run")

            async def run(args, ctx, _fn=fn, _api=api):
                tok = _CTX.set(ctx)  # Rückfragen aus flexano.tool() landen in diesem Gespräch
                try:
                    r = await _invoke(_fn, args, _api)
                finally:
                    _CTX.reset(tok)
                return r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, default=str)
            params = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
            if params.get("type") != "object":
                params = {"type": "object", "properties": params, "required": [str(r) for r in t.get("required") or []]}
            out.append(Tool(wname, f"ext:{name}", str(t.get("description") or "")[:800], params, run, None))
        except Exception as e:
            info["error"] = info["error"] or _t("Ein Werkzeug ist fehlerhaft: {e}", e=e)
            store.log(f"Werkzeug aus {name} fehlerhaft: {e}", "warn")
    info.update(von=len(roh), werkzeuge=out)
    return out


def tools():
    return [t for n, _ in _active() for t in _werkzeuge(n, LOADED[n])]


def _dashboard_ctx(name: str):
    """Kontext für Klicks auf der eigenen Seite einer Erweiterung: Rückfragen erscheinen als Karte im Dashboard."""
    from .agent import erlaubnis
    from .tools import Ctx

    async def emit(ev):
        try:
            from .server import broadcast
            await broadcast(ev)
        except Exception:
            swallowed()

    async def approve(tool: str, reason: str, args: dict | None = None) -> bool:
        return await erlaubnis(tool, f"[{name}] {reason}", args or {}, emit, f"erweiterung:{name}") or False
    return Ctx(emit=emit, approve=approve, source=f"erweiterung:{name}")


async def route(name: str, rname: str, body: dict):
    info = LOADED.get(name)
    if not info or not info.get("module") or not enabled(name):
        raise NichtGefunden(_t("Die Erweiterung „{name}“ läuft gerade nicht.", name=name))
    routes = getattr(info["module"], "ROUTES", None)
    fn = routes.get(rname) if isinstance(routes, dict) else None
    if not callable(fn):
        raise NichtGefunden(_t("Diese Schnittstelle gibt es nicht."))
    tok = _CTX.set(_dashboard_ctx(name))  # du hast auf der Seite geklickt → Rückfragen kommen ins Dashboard
    try:
        return await _invoke(fn, body, info.get("api"))
    finally:
        _CTX.reset(tok)


# ------------------------------------------------------------------ Verwalten
def save_files(name: str, files: dict, by_agent: bool = False) -> str:
    """Speichert die Dateien einer Erweiterung. Von der KI geschrieben: neu und ausgeschaltet, bis du sie freigibst – nie über eine vorhandene."""
    name = freier_name(name) if by_agent else slug(name)
    d = EXT_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    if by_agent and settings.get("security.plugins_need_approval", True):
        (d / ".wartet").touch()  # zuerst: ab der ersten Datei wartet sie auf Freigabe
    for fname in DATEIEN:
        if files.get(fname) is not None:
            ablage.write_text(d / fname, str(files[fname]))
    if not (d / "extension.json").exists():
        ablage.write_json(d / "extension.json", {"name": name, "title": name, "description": ""}, indent=2)
    return name


def check_code(code: str) -> str:
    import ast
    try:
        ast.parse(code)
        return ""
    except SyntaxError as e:
        return _t("Syntaxfehler in Zeile {n}: {was}", n=e.lineno, was=e.msg)
    except ValueError as e:  # z. B. Null-Zeichen im Text
        return str(e)


async def set_enabled(name: str, on: bool):
    if on and not (EXT_DIR / name / "main.py").exists():
        raise Eingabefehler(_t("Erweiterung „{name}“ gibt es nicht (oder main.py fehlt)", name=name))
    en = [x for x in (settings.get("extensions_enabled") or []) if x != name]
    if on:
        en.append(name)
        (EXT_DIR / name / ".wartet").unlink(missing_ok=True)
    settings.set("extensions_enabled", en)
    if on:
        await load(name)
    else:
        await unload(name)


async def delete(name: str) -> str:
    """In den Papierkorb legen (30 Tage). Gibt die Nummer zum Zurückholen zurück."""
    from . import papierkorb
    name = slug(name)
    titel = manifest(name).get("title") or name
    await set_enabled(name, False)
    p = EXT_DIR / name
    if p.is_symlink() or (sys.platform == "win32" and p.exists() and p.resolve() != p.parent.resolve() / p.name):
        p.unlink() if p.is_symlink() else p.rmdir()  # verknüpfter Projektordner: nur die Verknüpfung lösen, dein Projekt bleibt
        return ""
    return papierkorb.weg(p, "erweiterung", titel)


def export_zip(name: str) -> bytes:
    if not (EXT_DIR / name).is_dir():
        raise Eingabefehler(_t("Erweiterung „{name}“ gibt es nicht (oder main.py fehlt)", name=name))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted((EXT_DIR / name).iterdir()):
            if f.is_file() and not f.name.startswith(".") and f.name not in ("flexano_stub.py", "lokal_testen.py"):
                z.write(f, f"{name}/{f.name}")
    return buf.getvalue()


def import_zip(data: bytes) -> str:
    """Erweiterung aus einer ZIP-Datei: bekommt immer einen eigenen Ordner und wartet auf deine Freigabe."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            haupt = min((i.filename for i in infos if Path(i.filename).name == "main.py"), key=lambda n: n.count("/"), default="")
            if not haupt:
                raise Eingabefehler(_t("Keine main.py in der ZIP-Datei"))
            ordner = haupt[:-len("main.py")]
            files = {}
            for i in infos:
                if i.filename.startswith(ordner) and i.filename[len(ordner):] in DATEIEN:
                    if i.file_size > 2_000_000:
                        raise Eingabefehler(_t("„{name}“ ist zu groß für eine Erweiterung.", name=i.filename))
                    files[i.filename[len(ordner):]] = z.read(i).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError, NotImplementedError, RuntimeError) as e:
        raise Eingabefehler(_t("Das ist keine lesbare Erweiterungs-ZIP: {e}", e=e)) from e
    name = freier_name(Path(ordner).name or "importiert")
    (EXT_DIR / name).mkdir(parents=True)
    (EXT_DIR / name / ".wartet").touch()  # Importiertes erst nach Freigabe
    return save_files(name, files)
