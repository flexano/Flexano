"""Mit jedem installierten Programm arbeiten: Programme finden, starten, Dateien damit öffnen.

Welche Programme es gibt, sagt live_apps – dieselbe Liste wie bei der Live-Steuerung. Es gelten auch dieselben Regeln:
Terminals und Systemverwaltung starten nur mit Erlaubnis, und passen mehrere Programme, wird nachgefragt.
Eine Datei, die selbst ein Programm oder Skript ist, wird ebenfalls nur mit Erlaubnis geöffnet: Öffnen hieße da Ausführen.
"""
from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import live_apps, osapi
from .i18n import t as _t
from .live_apps import App

AUSFUEHRBAR = {".exe", ".msi", ".msix", ".bat", ".cmd", ".com", ".scr", ".pif", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".reg", ".lnk", ".cpl", ".url",
               ".jar", ".desktop", ".appimage", ".sh", ".bash", ".zsh", ".fish", ".run", ".bin", ".deb", ".rpm", ".flatpakref", ".flatpak", ".snap",
               ".command", ".app", ".pkg", ".dmg", ".scpt", ".workflow", ".py", ".pyw", ".pl", ".rb"}
_NUR_TEXT = {".sh", ".bash", ".zsh", ".fish", ".js", ".py", ".pyw", ".pl", ".rb"}  # hier öffnet unter Linux und macOS ein Editor – dort harmlos


def liste(neu: bool = False) -> list[App]:
    return _mac() if osapi.IS_MAC else live_apps.apps(neu)


def _mac() -> list[App]:
    orte = [Path("/Applications"), Path("/System/Applications"), Path.home() / "Applications", Path("/Applications/Utilities"), Path("/System/Applications/Utilities")]
    da = {f.stem: f for o in orte if o.is_dir() for f in sorted(o.glob("*.app"))}
    return [App(n, n, [n], [], str(f), bool(live_apps.RISKY_NAME.search(n))) for n, f in sorted(da.items(), key=lambda x: x[0].lower())]


def uebersicht(suche: str = "") -> list[dict]:
    """Für das Dashboard: alle Programme, nach Namen sortiert."""
    s = live_apps.norm(suche)
    return [{"id": a.id, "name": a.name, "generic": a.generic[0] if a.generic else ""} for a in sorted(liste(), key=lambda a: a.name.lower())
            if not s or any(s in live_apps.norm(x) for x in (*a.names, *a.generic))]


def _gio(*cmd: str) -> str:
    try:
        return subprocess.run(["gio", *cmd], capture_output=True, text=True, errors="replace", timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def dateiart(pfad: str) -> str:
    m = re.search(r"content-type: (\S+)", _gio("info", "-a", "standard::content-type", pfad)) if osapi.IS_LINUX else None
    return m.group(1) if m else mimetypes.guess_type(pfad)[0] or "application/octet-stream"


def passende(pfad: str) -> dict:
    """Welche Programme können diese Datei öffnen? Das Standard-Programm zuerst."""
    art = dateiart(pfad)
    if not osapi.IS_LINUX:
        return {"mime": art, "default": "", "apps": []}
    text = _gio("mime", art)
    standard = re.search(r"^Default application.*: (\S+\.desktop)$", text, re.M)
    ids = list(dict.fromkeys([*([standard.group(1)] if standard else []), *re.findall(r"^\s+(\S+\.desktop)$", text, re.M)]))
    da = {a.id: a for a in liste()}
    return {"mime": art, "default": ids[0] if standard else "",
            "apps": [{"id": i, "name": da[i].name, "default": bool(standard) and i == ids[0]} for i in ids if i in da]}


def finden(name: str, pfad: str = "") -> list[App]:
    """Programme mit diesem Namen. Für eine bestimmte Datei zählen zuerst die, die sie auch öffnen können."""
    genau = [a for a in liste() if a.id in (name, name + ".desktop")]
    treffer = genau or live_apps.find(name, liste())
    if len(treffer) > 1 and pfad:
        reihe = [x["id"] for x in passende(pfad)["apps"]]
        treffer = sorted((a for a in treffer if a.id in reihe), key=lambda a: reihe.index(a.id))[:1] or treffer
    return treffer


def ist_programm(pfad: str) -> bool:
    """Würde „Öffnen“ diese Datei ausführen?"""
    p = Path(pfad)
    endung = p.suffix.lower()
    if endung in AUSFUEHRBAR:
        return osapi.IS_WIN or endung not in _NUR_TEXT
    try:
        with p.open("rb") as f:
            anfang = f.read(4)
    except OSError:
        return False
    return anfang.startswith((b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"))


def heikel(a: dict) -> str | None:
    """Braucht dieser Aufruf die Erlaubnis des Nutzers? → Grund"""
    aktion, pfad, name = _was(a)
    if aktion == "open" and pfad and not _netz(pfad) and ist_programm(_voll(pfad)):
        return _t("„{datei}“ öffnen. Das ist ein Programm oder Skript – beim Öffnen wird es ausgeführt.", datei=_voll(pfad))
    if aktion in ("start", "open") and name and (r := next((x for x in finden(name, _voll(pfad) if pfad and not _netz(pfad) else "") if x.risky), None)):
        return _t("„{name}“ starten (Terminal, Einstellungen oder Systemverwaltung)", name=r.name)
    return None


def _was(a: dict) -> tuple[str, str, str]:
    pfad, name = str(a.get("path") or "").strip(), str(a.get("app") or "").strip()
    return str(a.get("action") or ("open" if pfad else "start" if name else "list")).strip().lower(), pfad, name


def _netz(pfad: str) -> bool:
    return bool(re.match(r"^(?:https?://|mailto:|tel:)", pfad, re.I))


def _voll(pfad: str) -> str:
    from .tools import _path
    return str(_path(pfad))


async def starten(app: App | None, dateien: list[str]) -> str:
    """Programm starten oder Dateien damit öffnen (app=None: mit dem Standard-Programm)."""
    if app is None and not dateien:
        return "Weder Programm noch Datei angegeben."
    womit = app.name if app else _t("dem Standard-Programm")
    try:
        if osapi.IS_WIN:
            await asyncio.to_thread(_windows, app, dateien)
        else:
            if osapi.IS_LINUX and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                return "Das geht hier nicht: Flexano läuft gerade ohne Bildschirm."
            if osapi.IS_MAC:
                cmd = ["open", *(["-a", app.file] if app else []), *dateien]
            elif app is None:
                cmd = ["xdg-open", dateien[0]]
            else:
                cmd = ["gio", "launch", app.file, *dateien] if shutil.which("gio") else ["gtk-launch", app.id, *dateien]
            p = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                                                     start_new_session=True, cwd=str(Path.home()))
            try:
                if code := await asyncio.wait_for(asyncio.shield(p.wait()), 3):
                    return f"Das hat nicht geklappt: {womit} ließ sich nicht starten (Fehlercode {code})."
            except asyncio.TimeoutError:
                pass  # manche Programme halten den Starter offen
    except (OSError, ValueError) as e:
        return f"Das hat nicht geklappt: {e}"
    return f"Geöffnet mit {womit}" + (f": {', '.join(dateien)}" if dateien else "")


def _windows(app: App | None, dateien: list[str]):
    if app is None:
        return os.startfile(dateien[0])  # type: ignore[attr-defined]
    if not dateien:
        return live_apps.open(app)
    # Eine Datei nimmt nur die Verknüpfung im Startmenü entgegen, nicht der Eintrag selbst
    orte = [Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs", Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Microsoft/Windows/Start Menu/Programs"]
    link = next((f for o in orte if o.is_dir() for f in o.rglob("*.lnk") if f.stem.lower() == app.name.lower()), None)
    if not link:
        raise ValueError(f"„{app.name}“ nimmt so keine Datei entgegen – öffne sie mit dem Standard-Programm.")
    subprocess.Popen(["cmd", "/c", "start", "", str(link), *dateien], **osapi.hidden())


async def tool(a: dict) -> str:
    """Für das Werkzeug open_with."""
    aktion, pfad, name = _was(a)
    if aktion == "list":
        da = await asyncio.to_thread(uebersicht, name)
        return f"{len(da)} Programme:\n" + "\n".join(f"- {x['name']}" + (f" ({x['generic']})" if x["generic"] else "") for x in da[:200])
    if pfad and not _netz(pfad):
        if re.match(r"^[a-z][a-z0-9+.-]+:(?!\\)", pfad, re.I) and not re.match(r"^[a-z]:[\\/]", pfad, re.I):
            return "Solche Adressen öffne ich nicht – nur Dateien und Webseiten."
        pfad = _voll(pfad)
        if not Path(pfad).exists():
            return f"Datei nicht gefunden: {pfad}"
    if aktion == "which":
        if not pfad or _netz(pfad):
            return "path fehlt."
        r = await asyncio.to_thread(passende, pfad)
        return f"Dateityp: {r['mime']}\nPassende Programme:\n" + ("\n".join(f"- {x['name']}{' (Standard)' if x['default'] else ''}" for x in r["apps"]) or "keine gefunden")
    if aktion not in ("open", "start"):
        return f"Die Aktion „{aktion}“ gibt es nicht. Möglich: open, which, start, list."
    if not pfad and not name:
        return "path oder app fehlt."
    app = None
    if name:
        treffer = await asyncio.to_thread(finden, name, "" if not pfad or _netz(pfad) else pfad)
        if not treffer:
            nah = [x["name"] for x in (await asyncio.to_thread(passende, pfad))["apps"][:10]] if pfad and not _netz(pfad) else []
            return f"Das Programm „{name}“ ist nicht installiert." + (f" Diese Datei öffnen können: {', '.join(nah)}." if nah else " Mit action=list siehst du alle.")
        if len(treffer) > 1:
            return f"Da passen mehrere Programme: {', '.join(x.name for x in treffer[:8])}. Frag den Nutzer, welches er meint."
        app = treffer[0]
    return await starten(app, [pfad] if pfad else [])

