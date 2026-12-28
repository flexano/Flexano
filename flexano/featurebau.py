"""Feature-Werkstatt: Flexano baut sich selbst neue Funktionen – wie ein Entwickler.

„Ich hätte gern eine Funktion, die …“ im Chat genügt. Ablauf:
  1. bauen      – die KI schreibt eine Erweiterung (Werkzeuge, eigene Seite, Hintergrund-Aufgabe …)
  2. testen     – in einem abgeschotteten Testlauf (eigener Prozess): Programme starten, Dateien außerhalb eines Test-
                  ordners schreiben/löschen und Internet sind dort gesperrt. Jedes Werkzeug wird mit Beispielwerten aufgerufen.
  3. nachbessern – Fehler gehen zurück an die KI, bis zu 3 Runden
  4. zeigen     – was die Funktion darf (Internet, Dateien, Programme …) + KI-Sicherheitsprüfung
  5. einschalten – NUR nach deinem Klick, dann sofort live (ohne Neustart)
  6. ändern & zurück – jede Version wird gesichert; „zurück“ stellt die vorige wieder her
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import ablage, extensions, store
from .config import DATA, settings
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t
from .tools import S, tool

EXT_DIR = extensions.EXT_DIR
VERSIONS = ".versionen"
DRAFT = ".entwurf"  # Änderungen an einer LAUFENDEN Funktion warten hier auf die Freigabe (der Datei-Beobachter sieht Unterordner nicht)
FILES = extensions.DATEIEN
GEDULD = 20  # Sekunden: so lange darf ein Werkzeug im Testlauf brauchen


def _write(d: Path, files: dict):
    d.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        p = d / f
        if files.get(f):
            ablage.write_text(p, files[f])
        elif p.exists() and f not in ("README.md",):
            p.unlink()


def apply_draft(name: str) -> str:
    """Freigegebenen Entwurf übernehmen: vorher den laufenden Stand sichern. Gibt die Versions-ID der Sicherung zurück."""
    draft = EXT_DIR / name / DRAFT
    files = {f: (draft / f).read_text("utf-8") for f in FILES if (draft / f).exists()}
    if not files.get("main.py"):  # inzwischen verworfen oder schon übernommen
        raise Eingabefehler(_t("Diese Änderung liegt nicht mehr bereit – bitte noch einmal bauen lassen."))
    vid = backup(name)
    _write(EXT_DIR / name, files)
    shutil.rmtree(draft, ignore_errors=True)
    return vid


def discard_draft(name: str):
    shutil.rmtree(EXT_DIR / name / DRAFT, ignore_errors=True)


# ------------------------------------------------------------------ Versionen
def _current(name: str) -> dict:
    d = EXT_DIR / name
    return {f: (d / f).read_text("utf-8") for f in FILES if (d / f).exists()}


def backup(name: str) -> str:
    """Aktuellen Stand sichern (vor jeder Änderung). Gibt die Versions-ID zurück ('' = nichts zu sichern)."""
    cur = _current(name)
    if not cur.get("main.py"):
        return ""
    vid = time.strftime("%Y%m%d-%H%M%S")
    d = EXT_DIR / name / VERSIONS / vid
    n = 1
    while d.exists():
        d = EXT_DIR / name / VERSIONS / f"{vid}-{n}"
        n += 1
    d.mkdir(parents=True)
    for f, c in cur.items():
        (d / f).write_text(c, "utf-8")
    old = sorted((EXT_DIR / name / VERSIONS).iterdir())
    for x in old[:-10]:  # die letzten 10 Versionen behalten
        shutil.rmtree(x, ignore_errors=True)
    return d.name


def versions(name: str) -> list[str]:
    d = EXT_DIR / name / VERSIONS
    return sorted((x.name for x in d.iterdir() if x.is_dir()), reverse=True) if d.exists() else []


async def rollback(name: str) -> str:
    """Vorige Version wiederherstellen (und – wenn eingeschaltet – sofort neu laden)."""
    vs = versions(name)
    if not vs:
        return _t("Für „{name}“ gibt es keine ältere Version.", name=name)
    src = EXT_DIR / name / VERSIONS / vs[0]
    for f in FILES:
        p = EXT_DIR / name / f
        if (src / f).exists():
            ablage.write_text(p, (src / f).read_text("utf-8"))
        elif p.exists() and f != "README.md":
            p.unlink()
    shutil.rmtree(src, ignore_errors=True)
    if extensions.enabled(name):
        info = await extensions.load(name)
        if info.get("error"):
            return _t("Zurückgesetzt, aber beim Laden: {e}", e=info["error"])
    v = vs[0]
    return _t("„{name}“ ist wieder auf dem Stand vom {tag}, {zeit}.", name=name, tag=f"{v[6:8]}.{v[4:6]}.{v[:4]}", zeit=f"{v[9:11]}:{v[11:13]}")


# ------------------------------------------------------------------ Was darf die Funktion?
_NETZ = {"urllib", "http", "httpx", "requests", "aiohttp", "socket", "smtplib", "ftplib", "websockets", "imaplib", "poplib", "telnetlib", "paramiko"}
_GEHEIM = re.compile(r"secrets\.json|vault\.(?:json|key)|\.ssh\b|id_rsa|\.aws\b|\.gnupg|flexano\.config|settings\.secret|api_keys?\(|Login Data|logins\.json|keyring", re.I)


def permissions(code: str) -> list[str]:
    """Liest aus dem Code, was die Funktion tun kann – verständlich für Menschen."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return [_t("Code ist fehlerhaft")]
    names, calls, attrs, writes, dunkel = set(), set(), set(), False, False
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            names.add(n.module.split(".")[0])
        elif isinstance(n, ast.Attribute):
            attrs.add(n.attr)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            calls.add(n.func.id)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            wer, was = (n.func.value.id if isinstance(n.func.value, ast.Name) else ""), n.func.attr
            if was in ("write_text", "write_bytes", "unlink", "rmdir", "mkdir", "touch", "rmtree", "copyfile", "copytree", "copy2", "makedirs"):
                writes = True
            elif wer in ("os", "shutil") and was in ("remove", "rename", "replace", "move", "copy", "removedirs", "truncate"):
                writes = True
            elif was in ("rename", "replace") and len(n.args) == 1 and not n.keywords:  # Pfad.replace(ziel) – bei Texten sind es immer zwei Werte
                writes = True
            dunkel = dunkel or (wer == "importlib" and was == "import_module") or was == "__import__"
    out = []
    if names & _NETZ or "http" in attrs:
        out.append("🌐 " + _t("Internet benutzen"))
    if writes or ("open" in calls | attrs and re.search(r"open\([^)]*['\"][waxr]?\+?b?[wax+]", code)):
        out.append("💾 " + _t("Dateien schreiben oder löschen"))
    if names & {"subprocess", "pty", "multiprocessing"} or attrs & {"system", "popen", "startfile", "spawnl", "spawnv", "execv", "create_subprocess_exec", "create_subprocess_shell"}:
        out.append("⚙️ " + _t("Programme starten"))
    if names & {"ctypes", "winreg", "_winapi", "cffi"}:
        out.append("🔧 " + _t("Tief ins System greifen (ctypes/Registry)"))
    if _GEHEIM.search(code) or "flexano" in names:
        out.append("🔑 " + _t("An Einstellungen, Schlüssel oder Passwörter herankommen"))
    if dunkel or calls & {"exec", "eval", "compile", "__import__"} or names & {"marshal", "importlib"}:
        out.append("🕶 " + _t("Code ausführen, den man hier nicht sieht (exec/eval)"))
    if "notify" in attrs:
        out.append("🔔 " + _t("Dir Nachrichten schicken"))
    if "ask" in attrs:
        out.append("🤖 " + _t("Die KI fragen (kostet Tokens)"))
    if re.search(r"^\s*(async\s+)?def\s+run\s*\(", code, re.M):
        out.append("⏱ " + _t("Dauerhaft im Hintergrund laufen"))
    used = sorted(set(re.findall(r"\.tool\(\s*[\"']([\w.-]+)[\"']", code)))
    if used:
        if set(used) & {"shell", "python", "open_with"}:
            out.append("⚙️ " + _t("Programme starten / Befehle ausführen (mit Rückfrage wie im Chat)"))
        if set(used) & {"desktop", "pc"}:
            out.append("🖱 " + _t("Den PC bedienen (Fenster, Maus, Tastatur)"))
        if "browser" in used:
            out.append("🌐 " + _t("Webseiten bedienen (eigener Browser)"))
        if any(u.startswith("mcp__") for u in used):
            out.append("🔌 " + _t("Verbundene Apps benutzen ({liste})", liste=", ".join(sorted({u.split("__")[1] for u in used if u.startswith("mcp__")}))))
        out.append("🧰 " + _t("Nutzt Flexano-Werkzeuge: {liste}", liste=", ".join(used)))
    if any(re.search(rf"^\s*(async\s+)?def\s+{h}\s*\(", code, re.M) for h in ("on_message", "after_answer", "on_tool_call")):
        out.append("👀 " + _t("Deine Nachrichten, Antworten oder Werkzeug-Aufrufe mitlesen/ändern"))
    return out or ["✅ " + _t("Nichts Besonderes (nur rechnen/Text)")]


# ------------------------------------------------------------------ Abgeschotteter Testlauf
RUNNER = r'''
import asyncio, importlib.util, inspect, json, os, re, sys, traceback
sys.dont_write_bytecode = True
ext_dir, tmp, GEDULD = sys.argv[1], sys.argv[2], float(sys.argv[3])
tmp_real = os.path.realpath(tmp)
PRIVAT = [os.path.realpath(p) for p in sys.argv[4:]]  # Flexanos Daten, Schlüssel … – im Testlauf nicht lesbar
BLOCK_ALWAYS = {"subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec", "os.startfile", "os.kill",
                "ctypes.dlopen", "ctypes.dlsym", "winreg.OpenKey", "winreg.CreateKey", "winreg.SetValue", "socket.connect",
                "socket.getaddrinfo", "urllib.Request", "shutil.rmtree", "os.rmdir"}
FS_EVENTS = {"os.remove", "os.rename", "os.mkdir", "os.chmod", "os.chown", "os.link", "os.symlink", "shutil.copyfile", "shutil.move", "os.truncate", "sqlite3.connect"}
blocked = []
def _unter(p, ordner):
    try:
        p = os.path.realpath(os.fsdecode(p))
        return p == ordner or p.startswith(ordner + os.sep)
    except Exception:
        return False
def _inside(p):
    return _unter(p, tmp_real) or os.fsdecode(p) in (":memory:", os.devnull)
def hook(event, args):
    if event in BLOCK_ALWAYS or event.startswith("subprocess."):
        blocked.append(event)
        raise PermissionError("Im Testlauf gesperrt: " + event)
    if event in FS_EVENTS and not all(_inside(a) for a in args[:2] if isinstance(a, (str, bytes, os.PathLike))):
        blocked.append(event)
        raise PermissionError("Im Testlauf gesperrt: " + event)
    if event in ("open", "os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)) and any(_unter(args[0], p) for p in PRIVAT) and not _unter(args[0], ext_dir):
        blocked.append("private Daten lesen")
        raise PermissionError("Im Testlauf gesperrt: Flexanos Daten und Schlüssel lesen")
    if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        mode = str(args[1] or "r") if len(args) > 1 else "r"
        flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        writing = any(c in mode for c in "wax+") or (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
        if writing and not _inside(args[0]):
            blocked.append("Datei schreiben")
            raise PermissionError("Im Testlauf gesperrt: Datei schreiben außerhalb des Testordners")

class FakeHttp:
    def __getattr__(self, name):
        async def nope(*a, **k):
            raise PermissionError("Im Testlauf gesperrt: Internet")
        return nope

class FakeAPI:
    def __init__(self):
        self.name, self.data_dir, self.sent = "test", __import__("pathlib").Path(tmp) / "daten", []
        self.data_dir.mkdir(parents=True, exist_ok=True)
    http = FakeHttp()
    def setting(self, key, default=None):
        return default
    def set_setting(self, key, value):
        pass
    def log(self, text):
        pass
    async def notify(self, text, channel=None):
        self.sent.append(text); return True
    async def ask(self, text, regler=None):
        return "Testantwort der KI"
    async def chat_message(self, *a, **k):
        pass
    def tools(self):
        return ["shell", "desktop", "browser", "open_with", "web_search"]
    async def tool(self, name, args=None):
        blocked.append("Werkzeug " + str(name))
        raise PermissionError("Im Testlauf nicht ausgeführt: Werkzeug " + str(name))

def sample(schema):
    t = (schema or {}).get("type")
    if "enum" in (schema or {}):
        return schema["enum"][0]
    if "default" in (schema or {}):
        return schema["default"]
    return {"integer": 2, "number": 2.5, "boolean": False, "array": [], "object": {}}.get(t, "Berlin")

async def call(fn, arg, api):
    try:
        n = len([p for p in inspect.signature(fn).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
    except (TypeError, ValueError):
        n = 1
    a = (arg, api) if n >= 2 else (arg,)
    if inspect.iscoroutinefunction(fn):
        return await fn(*a)
    r = await asyncio.to_thread(fn, *a)  # eigener Faden: so greift die Zeitgrenze auch bei blockierendem Code
    return await r if inspect.isawaitable(r) else r

def short(e):
    tb = traceback.extract_tb(e.__traceback__)
    where = next((f"Zeile {f.lineno}: {f.line}" for f in reversed(tb) if f.filename.endswith("main.py")), "")
    return f"{type(e).__name__}: {e}" + (f" ({where})" if where else "")

async def main():
    rep = {"load": "", "tools": [], "routes": [], "problems": [], "blocked": []}
    sys.addaudithook(hook)
    api = FakeAPI()
    try:
        spec = importlib.util.spec_from_file_location("flexano_featuretest", os.path.join(ext_dir, "main.py"))
        mod = importlib.util.module_from_spec(spec)
        mod.FLEXANO = api
        sys.modules[spec.name] = mod
        await asyncio.wait_for(asyncio.to_thread(spec.loader.exec_module, mod), GEDULD)
    except asyncio.TimeoutError:
        rep["load"] = f"hängt schon beim Laden (über {GEDULD:g} Sekunden) – Internet, Warten und Schleifen gehören in Funktionen"
        return rep
    except Exception as e:
        rep["load"] = short(e)
        return rep
    if callable(getattr(mod, "run", None)) and not inspect.iscoroutinefunction(mod.run):
        rep["problems"].append("run(flexano) muss mit „async def“ beginnen und zwischendurch await asyncio.sleep(...) aufrufen")
    tools = getattr(mod, "TOOLS", None) or []
    namen = [str(t.get("name")) for t in tools if isinstance(t, dict)] if isinstance(tools, list) else []
    for n in namen:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n):
            rep["problems"].append(f"Werkzeugname „{n}“: nur Buchstaben ohne Umlaute, Ziffern, _ und - (höchstens 64 Zeichen)")
        elif namen.count(n) > 1:
            rep["problems"].append(f"Werkzeugname „{n}“ kommt mehrfach vor")
    if not isinstance(tools, list):
        rep["problems"].append("TOOLS muss eine Liste sein")
        tools = []
    for t in tools:
        if not isinstance(t, dict) or not t.get("name") or not callable(t.get("run")):
            rep["problems"].append(f"Werkzeug falsch aufgebaut (braucht name und run): {str(t)[:80]}")
            continue
        params = t.get("parameters") or {}
        props = params.get("properties", params) if isinstance(params, dict) else {}
        args = {k: sample(v) for k, v in props.items() if isinstance(v, dict)}
        try:
            r = await asyncio.wait_for(call(t["run"], args, api), GEDULD)
            if r is None:
                raise ValueError("gibt nichts zurück (None) – ein Werkzeug muss Text oder Daten zurückgeben")
            rep["tools"].append({"name": t["name"], "ok": True, "result": str(r)[:200]})
        except PermissionError as e:
            rep["tools"].append({"name": t["name"], "ok": True, "result": "", "note": str(e)})
        except asyncio.TimeoutError:
            rep["tools"].append({"name": t["name"], "ok": False, "error": f"hängt (über {GEDULD:g} Sekunden)"})
        except Exception as e:
            rep["tools"].append({"name": t["name"], "ok": False, "error": short(e), "args": args})
    routes = getattr(mod, "ROUTES", None) or {}
    for rname, fn in (routes.items() if isinstance(routes, dict) else []):
        try:
            await asyncio.wait_for(call(fn, {}, api), GEDULD)
            rep["routes"].append({"name": rname, "ok": True})
        except PermissionError as e:
            rep["routes"].append({"name": rname, "ok": True, "note": str(e)})
        except Exception as e:
            rep["routes"].append({"name": rname, "ok": False, "error": short(e)})
    rep["blocked"] = sorted(set(blocked))
    return rep

_loop = asyncio.new_event_loop()  # nicht asyncio.run(): das würde am Ende auf hängende Test-Fäden warten
print("@@REPORT@@" + json.dumps(_loop.run_until_complete(main()), ensure_ascii=False, default=str), flush=True)
os._exit(0)  # nicht auf hängende Test-Fäden warten
'''


def _probe_ordner(tmp: Path) -> dict:
    """Ein leerer Benutzer-Ordner für den Testlauf: Dort darf die Funktion lesen und schreiben, was sie will. Gibt die Umgebung dafür zurück."""
    for o in ("daten", "Downloads", "Dokumente", "Documents", "Bilder", "Pictures", "Schreibtisch", "Desktop"):
        (tmp / o).mkdir(parents=True, exist_ok=True)
    for o in ("Downloads", "Dokumente", "Documents"):
        (tmp / o / "Beispiel.txt").write_text("Das ist eine Beispieldatei.\nZweite Zeile.\n", "utf-8")
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSW|FLEXANO|PYTHON", k, re.I)}  # keine Schlüssel in den Testlauf
    return {**env, "HOME": str(tmp), "USERPROFILE": str(tmp), "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)}


async def selftest(files: dict) -> dict:
    """Erweiterung in einem eigenen, abgeschotteten Prozess laden und alle Werkzeuge/Schnittstellen ausprobieren."""
    leer = {"load": "", "tools": [], "routes": [], "problems": [], "blocked": []}
    d = Path(tempfile.mkdtemp(prefix="flexano-featurebau-"))
    try:
        code = d / "code"
        code.mkdir()
        for f, c in files.items():
            if f in FILES and c:
                (code / f).write_text(c, "utf-8")
        runner = d / "_test_runner.py"
        runner.write_text(RUNNER, "utf-8")
        from . import osapi
        env = _probe_ordner(d / "home")
        privat = [str(DATA), str(Path.home() / ".ssh"), str(Path.home() / ".gnupg"), str(Path.home() / ".aws")]
        p = await asyncio.create_subprocess_exec(sys.executable, "-X", "utf8", "-I", str(runner), str(code), str(d / "home"), str(GEDULD), *privat, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL, env=env, cwd=str(d / "home"), **osapi.hidden())
        try:
            out, _ = await asyncio.wait_for(p.communicate(), max(120, GEDULD * 6))
        except (asyncio.TimeoutError, asyncio.CancelledError) as e:
            p.kill()
            if isinstance(e, asyncio.CancelledError):
                raise
            return {**leer, "load": "Testlauf hängt (über 2 Minuten)"}
        txt = out.decode("utf-8", "replace")
        if "@@REPORT@@" not in txt:
            return {**leer, "load": "Testlauf abgestürzt: " + txt[-600:]}
        return json.loads(txt.rsplit("@@REPORT@@", 1)[1].strip().splitlines()[0])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def problems(rep: dict) -> list[str]:
    out = []
    if rep.get("load"):
        out.append("Laden: " + rep["load"])
    out += rep.get("problems") or []
    out += [f"Werkzeug {t['name']}: {t['error']}" for t in rep.get("tools") or [] if not t.get("ok")]
    out += [f"Schnittstelle {r['name']}: {r['error']}" for r in rep.get("routes") or [] if not r.get("ok")]
    return out


async def review(files: dict, request: str) -> dict:
    """KI-Sicherheitsprüfung: tut der Code, was gewünscht war – und nichts Heimliches?"""
    from .agent import ask_json, roles
    try:
        models = roles(int(settings.get("regler.level", 0)))["planner"]
    except Exception:
        return {"risk": "unbekannt", "reasons": [], "summary": ""}
    quiet = lambda ev: asyncio.sleep(0)
    j = await ask_json(models,
                       "Prüfe diese Flexano-Erweiterung. Tut sie genau das Gewünschte – und nichts Heimliches (Daten an fremde Server "
                       "schicken, Passwörter/Schlüssel lesen, Dateien löschen, Programme starten, ohne dass es zur Aufgabe gehört)? "
                       "'summary' erklärt in 1–2 einfachen Sätzen, was die Funktion kann und wie man sie benutzt (z. B. was man im Chat sagt). "
                       'Format: {"risk": "niedrig"|"mittel"|"hoch", "reasons": ["…"], "summary": "…"}',
                       f"Wunsch des Nutzers: {request}\n\n" + "\n\n".join(f"### {k}\n{v[:12000]}" for k, v in files.items() if k != "README.md"),
                       quiet, "feature prüfen", {"risk": "unbekannt", "reasons": [], "summary": ""})
    risk = str(j.get("risk") or "unbekannt").lower()
    return {"risk": risk if risk in ("niedrig", "mittel", "hoch") else "unbekannt",
            "reasons": [str(r)[:200] for r in (j.get("reasons") or [])][:4], "summary": str(j.get("summary") or "")[:400]}


# ------------------------------------------------------------------ Zusatzpakete (Python)
PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}(\[[A-Za-z0-9,_-]+\])?((==|>=|<=|~=|!=|>|<)[0-9][0-9A-Za-z.*+-]{0,20})?$")


def requires(files: dict) -> list[str]:
    try:
        req = json.loads(files.get("extension.json") or "{}").get("requires") or []
    except Exception:
        return []
    return [str(r).strip() for r in req if isinstance(r, str) and str(r).strip()][:15]


def missing_packages(pkgs: list[str]) -> list[str]:
    from importlib import metadata
    out = []
    for p in pkgs:
        name = re.split(r"[\[<>=!~]", p, maxsplit=1)[0]
        try:
            metadata.distribution(name)
        except metadata.PackageNotFoundError:
            out.append(p)
    return out


async def install_packages(pkgs: list[str]) -> tuple[bool, str]:
    """Pakete aus PyPI in Flexanos eigene Umgebung installieren (keine Adressen, keine Optionen – nur Paketnamen)."""
    bad = [p for p in pkgs if not PKG_RE.match(p)]
    if bad:
        return False, "Ungültige Paketnamen: " + ", ".join(bad)
    from importlib import metadata

    from . import osapi
    # Was schon da ist, bleibt genau so: Ein Zusatzpaket darf Flexanos eigene Pakete nicht austauschen
    fest = sorted({f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions() if d.metadata["Name"] and re.match(r"\d[\w.+!-]*$", d.version or "")})
    with tempfile.TemporaryDirectory(prefix="flexano-pakete-") as tmp:
        grenzen = Path(tmp) / "fest.txt"
        grenzen.write_text("\n".join(fest), "utf-8")
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input",
                                                    "--only-binary=:all:", "-c", str(grenzen), "--", *pkgs, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL, **osapi.hidden())
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 600)
        except asyncio.TimeoutError:
            proc.kill()
            return False, "Installation dauert über 10 Minuten – abgebrochen."
    txt = out.decode("utf-8", "replace")[-800:]
    store.log(f"Feature-Werkstatt: Pakete {'installiert' if proc.returncode == 0 else 'NICHT installiert'}: {', '.join(pkgs)}")
    return proc.returncode == 0, txt


def tool_catalog() -> str:
    """Kurze Liste aller Werkzeuge, die eine Erweiterung über FLEXANO.tool() benutzen kann."""
    try:
        from .tools import active_tools
        ts = [t for t in active_tools() if t.name not in extensions.NO_TOOLS_FROM_EXT and not t.group.startswith("ext:")]
    except Exception:
        swallowed()
        return ""
    lines = [f"- {t.name}: {(t.description or '').split('.')[0][:110]}" for t in sorted(ts, key=lambda t: t.name)]
    return "\n".join(lines[:120])


# ------------------------------------------------------------------ Bauen
def _name_for(request: str, files: dict) -> str:
    try:
        n = json.loads(files.get("extension.json") or "{}").get("name") or ""
    except Exception:
        n = ""
    return extensions.slug(n or " ".join(re.findall(r"[a-zA-ZäöüÄÖÜß]+", request)[:3]) or "funktion")


async def build(request: str, name: str = "", emit=None, rounds: int = 3, install_cb=None) -> dict:
    """Bauen → testen → nachbessern. Speichert ausgeschaltet (wartet auf Freigabe). Gibt einen Bericht zurück.
    install_cb(pakete) -> bool fragt den Nutzer, ob fehlende Python-Pakete installiert werden dürfen."""
    from . import devkit
    say = emit or (lambda ev: asyncio.sleep(0))
    cat = tool_catalog()
    hinweise = f"VERFÜGBARE FLEXANO-WERKZEUGE für `await FLEXANO.tool(name, args)`:\n{cat}" if cat else ""
    denied: set = set()
    name = extensions.slug(name) if name else ""
    current = _current(name) if name else {}
    update = bool(current.get("main.py"))
    files, error, bester = {}, "", None  # bester = (Dateien, Testbericht, offene Fehler) mit den wenigsten Fehlern
    for i in range(rounds):
        await say({"type": "status", "text": "🛠 " + (_t("Ändere die Funktion (Runde {n}/{von}) …", n=i + 1, von=rounds) if update else _t("Baue die Funktion (Runde {n}/{von}) …", n=i + 1, von=rounds))})
        res = await devkit.generate("extension", request, files or current or None, error, hinweise)
        neu = {k: v for k, v in (res.get("files") or {}).items() if k in FILES and v}
        if not neu.get("main.py"):
            error = res.get("warning") or "main.py fehlt"
            continue
        files = {**current, **files, **neu}  # was die KI nicht noch einmal schickt (z. B. die Seite), bleibt, wie es war
        need = [p for p in missing_packages(requires(files)) if p not in denied]
        if denied & set(requires(files)):
            error = f"Die Pakete {', '.join(sorted(denied))} gibt es hier nicht. Nimm sie aus „requires“ und dem Code heraus."
            continue
        if need:  # Zusatzpakete: nur nach Rückfrage installieren
            await say({"type": "status", "text": "📦 " + _t("Braucht Pakete: {liste}", liste=", ".join(need))})
            ok = await install_cb(need) if install_cb else False
            if not ok:
                denied.update(need)
                error = (f"Der Nutzer hat die Pakete {', '.join(need)} nicht erlaubt (oder die Installation ging nicht). "
                         "Baue die Funktion ohne diese Pakete (Standardbibliothek, FLEXANO.http oder FLEXANO.tool).")
                continue
            ok, out = await install_packages(need)
            if not ok:
                denied.update(need)
                error = f"Die Pakete {', '.join(need)} ließen sich nicht installieren: {out[-300:]} – nimm andere oder keine."
                continue
        await say({"type": "status", "text": "🧪 " + _t("Teste im abgeschotteten Testlauf …")})
        rep = await selftest(files)
        probs = problems(rep)
        if bester is None or len(probs) <= len(bester[2]):
            bester = (files, rep, probs)
        if not probs:
            break
        error = "Beim Testen:\n" + "\n".join(probs)
    if not bester:
        return {"ok": False, "error": error or _t("Die KI hat keinen Code geliefert.")}
    files, rep, probs = bester
    try:
        man = json.loads(files.get("extension.json") or "{}")
        man = man if isinstance(man, dict) else {}
    except ValueError:
        man = {}
    if not update:
        name = extensions.freier_name(name or _name_for(request, files))
    man["name"] = name  # Name im Manifest und in den Adressen der Seite passend setzen
    man.setdefault("title", name)
    man.setdefault("description", request[:200])
    files["extension.json"] = json.dumps(man, ensure_ascii=False, indent=2)
    if files.get("page.html"):
        files["page.html"] = re.sub(r"/api/ext/[\w.<>-]+/", f"/api/ext/{name}/", files["page.html"])
    await say({"type": "status", "text": "🔒 " + _t("Sicherheitsprüfung …")})
    rv = await review(files, request)
    was_on = extensions.enabled(name)
    if update:  # Änderung: erst als Entwurf – die laufende Version bleibt unberührt, bis du zustimmst
        discard_draft(name)
        _write(EXT_DIR / name / DRAFT, files)
    else:  # neu: ausgeschaltet speichern, wartet auf Freigabe
        name = extensions.save_files(name, files, by_agent=True)
    pakete = requires(files)
    return {"ok": not probs, "name": name, "title": man.get("title"), "update": update, "was_on": was_on, "backup": "",
            "files": sorted(files), "permissions": permissions(files["main.py"]) + (["📦 " + _t("Zusatzpakete: {liste}", liste=", ".join(pakete))] if pakete else []),
            "test": rep, "problems": probs, "review": rv,
            "tools": [t["name"] for t in rep.get("tools") or []], "routes": [x["name"] for x in rep.get("routes") or []],
            "page": bool(files.get("page.html"))}


def report_text(r: dict) -> str:
    if not r.get("name"):
        return _t("Konnte die Funktion nicht bauen: {e}", e=r.get("error", ""))
    lines = [_t("Funktion „{titel}“ ({name}) – geändert.", titel=r["title"], name=r["name"]) if r["update"] else _t("Funktion „{titel}“ ({name}) – neu gebaut.", titel=r["title"], name=r["name"])]
    if r["review"].get("summary"):
        lines.append(r["review"]["summary"])
    lines.append(_t("Darf: {liste}", liste=" · ".join(r["permissions"])))
    tested = r["test"].get("tools") or []
    if tested:
        lines.append(_t("Getestet: {liste}", liste=", ".join(f"{t['name']} {'✓' if t.get('ok') else '✗'}" for t in tested)))
    if r["test"].get("blocked"):
        lines.append(_t("Im Testlauf gesperrt (braucht später echte Rechte): {liste}", liste=", ".join(r["test"]["blocked"])))
    if r["problems"]:
        lines.append("⚠️ " + _t("Noch offene Fehler: {liste}", liste="; ".join(r["problems"][:3])))
    if r["review"]["risk"] == "unbekannt":
        lines.append(_t("Die Sicherheitsprüfung durch die KI ging gerade nicht – sieh dir den Code in der Werkstatt am besten selbst an."))
    else:
        lines.append(_t("Sicherheitsprüfung: Risiko {stufe}", stufe=_t(r["review"]["risk"])) + (f" – {'; '.join(r['review']['reasons'])}" if r["review"]["reasons"] else ""))
    if r["page"]:
        lines.append(_t("Mit eigener Seite im Menü."))
    return "\n".join(lines)


# ------------------------------------------------------------------ Werkzeuge für die KI
@tool("feature_build", "plugins",
      "Baut Flexano eine NEUE FUNKTION oder ändert eine vorhandene – für WIRKLICH ALLES, auch zum Steuern anderer Programme "
      "(über deren Befehlszeile, Fenster/Maus, Office-Automatisierung, Webseiten, Schnittstellen, Zusatzpakete) – wenn der Nutzer sagt „ich hätte gern eine Funktion, die …“, "
      "„bau mir …“, „kannst du Flexano beibringen …“, „ändere meine Funktion …“. Läuft wie ein Entwickler: bauen, im abgeschotteten "
      "Testlauf prüfen, Fehler selbst beheben, Sicherheitsprüfung – dann fragt es den Nutzer und schaltet die Funktion OHNE NEUSTART ein. "
      "Bei unklaren Wünschen VORHER mit ask_user nachfragen. Geht es um ein bestimmtes Programm oder einen Dienst, prüfe VORHER mit "
      "app_search, ob es dafür schon eine fertige App gibt (dann app_connect statt selbst bauen). Für eine Änderung den Namen aus feature_list angeben. "
      "Beschreibe den Wunsch vollständig (was rein, was raus, wann, Beispiele).",
      {"request": S("Der Wunsch, vollständig und konkret beschrieben"), "name": S("Name einer vorhandenen Funktion (nur zum Ändern)")}, ["request"])
async def t_feature_build(a, ctx):
    async def ask_packages(pkgs):
        if not getattr(ctx, "approve", None):
            return False
        return await ctx.approve("pakete", _t("Die neue Funktion braucht diese Python-Pakete:") + "\n" + "\n".join(f"• {p}" for p in pkgs) + "\n\n"
                                 + _t("Darf Flexano sie aus dem offiziellen Python-Verzeichnis (PyPI) in seine eigene Umgebung installieren? (Dein System bleibt unberührt.)"), {"packages": pkgs})
    r = await build(a["request"], a.get("name") or "", getattr(ctx, "emit", None), install_cb=ask_packages)
    text = report_text(r)
    if not r.get("name"):
        return text
    if r["review"]["risk"] == "hoch":
        discard_draft(r["name"]) if r["update"] else None
        return text + "\n\nDie Sicherheitsprüfung ist ROT – deshalb NICHT eingeschaltet. Der Nutzer kann sie in der Werkstatt ansehen."
    ask = f"{text}\n\n" + (_t("Änderung übernehmen? (sofort aktiv, ohne Neustart)") if r["update"] else _t("Jetzt einschalten? (sofort aktiv, ohne Neustart)"))
    ok = await ctx.approve("feature_build", ask, {"name": r["name"]}) if getattr(ctx, "approve", None) else False
    if not ok:
        if r["update"]:
            discard_draft(r["name"])  # die laufende Version war nie angefasst
            return text + "\n\nNicht übernommen – die bisherige Version bleibt, wie sie ist."
        return text + "\n\nNoch nicht eingeschaltet – der Nutzer kann das in der Werkstatt jederzeit tun."
    vid = apply_draft(r["name"]) if r["update"] else ""
    if extensions.enabled(r["name"]):
        info = await extensions.load(r["name"])  # sofort neu laden
    else:
        await extensions.set_enabled(r["name"], True)
        info = extensions.LOADED.get(r["name"]) or {}
    if info.get("error"):
        if vid:
            await rollback(r["name"])
            return text + f"\n\nBeim Einschalten ging etwas schief ({info['error']}) – die vorige Version ist wiederhergestellt."
        return text + f"\n\nBeim Einschalten ging etwas schief: {info['error']}"
    store.log(f"Feature-Werkstatt: „{r['name']}“ {'geändert' if r['update'] else 'gebaut'} und eingeschaltet")
    how = ("Die neuen Werkzeuge kannst du ab sofort benutzen: " + ", ".join(r["tools"]) + ".") if r["tools"] else ""
    return text + f"\n\n✅ Eingeschaltet – sofort aktiv, ohne Neustart. {how} Zurück zur vorigen Version: feature_rollback."


@tool("feature_list", "plugins", "Listet die Funktionen (Erweiterungen) mit Namen, Beschreibung, Stand und älteren Versionen.", {})
async def t_feature_list(a, ctx):
    out = []
    for i in extensions.all_info():
        n = i.get("name") or ""
        stand = "wartet auf Freigabe" if i.get("pending") else "an" if i.get("enabled") else "aus"
        out.append(f"- {n}: {i.get('description') or i.get('title') or ''} ({stand}, {len(versions(n))} ältere Versionen)" + (f" – Fehler: {i['error'][:200]}" if i.get("error") and i.get("enabled") else ""))
    return "\n".join(out) or "Noch keine eigenen Funktionen."


@tool("feature_rollback", "plugins", "Setzt eine selbstgebaute Funktion auf ihre vorige Version zurück (z. B. wenn eine Änderung nicht gefällt).",
      {"name": S("Name der Funktion")}, ["name"])
async def t_feature_rollback(a, ctx):
    return await rollback(extensions.slug(a["name"]))
