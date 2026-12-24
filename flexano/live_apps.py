"""Live-Steuerung: „Programm öffnen“ – ein installiertes Programm direkt starten, ohne Startmenü und ohne Zielen.

Regeln, hier im Programm geprüft und nicht der KI überlassen:
· Nur Programme, die das Startmenü anzeigt. Gestartet wird der Eintrag selbst; Befehle, Dateien oder Zusätze nimmt open() gar nicht an.
· Terminals, Systemverwaltung und alles, was Admin-Rechte oder eine Shell benutzt, gelten als heikel (App.risky) → nur per Knopf.
· Hat der Nutzer das Programm nicht selbst genannt (named), könnte der Name vom Bildschirm stammen → ebenfalls nur per Knopf.

Linux: .desktop-Dateien nach den Regeln der Arbeitsoberfläche. Windows: Get-StartApps, gestartet über shell:AppsFolder.
ACHTUNG: Der Windows-Teil ist UNGETESTET (nur mit nachgebauter Programmliste), bis er auf einem echten Windows-PC lief.
"""
from __future__ import annotations

import configparser
import gettext
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import osapi
from .fehler import swallowed

UNTESTED_WINDOWS = True  # erst auf False, wenn „Programm öffnen“ auf einem echten Windows-PC geprüft ist


@dataclass
class App:
    id: str
    name: str                                        # so steht es im Startmenü
    names: list[str] = field(default_factory=list)   # auch der englische Name
    generic: list[str] = field(default_factory=list)  # Oberbegriffe: „Webbrowser“
    file: str = ""
    risky: bool = False
    wm: str = ""    # Fensterklasse laut Startmenü-Eintrag
    exe: str = ""   # Name der gestarteten Datei


_CACHE: dict = {"ts": 0.0, "apps": []}
LOCALES = ("/usr/share/locale-langpack", "/usr/share/locale")

RISKY_CATEGORY = {"system", "settings", "hardwaresettings", "desktopsettings", "packagemanager", "terminalemulator", "security", "remoteaccess", "monitor"}
RISKY_NAME = re.compile(
    r"terminal|konsole|\bconsole\b|eingabeaufforderung|command prompt|powershell|\bshell\b|\bbash\b|\bcmd\b|\bwsl\b|ubuntu|debian|kali|"
    r"\broot\b|\badmin|verwaltung|systemsteuerung|control panel|\beinstellungen\b|\bsettings\b|registr|regedit|dienste|\bservices\b|"
    r"\bausführen\b|^run$|task.?manager|ereignisanzeige|event viewer|aufgabenplanung|task scheduler|richtlinie|policy|firewall|"
    r"partition|formatier|formatter|\bdisks?\b|datenträger|usb.?stick|imager?\b.*writer|abbilderstellung|installier|\binstall|aktualisierung|\bupdate|"
    r"treiber|driver|backup|sicherung|wiederherstell|recovery|timeshift|docker|podman|virtualbox|vmware|hyper-v|virt-manager|"
    r"rustdesk|anydesk|teamviewer|remote.?desktop|remotedesktop|passwor[dt]|kennwort|schlüsselbund|keepass|bitwarden|1password|seahorse|visual studio.*prompt", re.I)
# Startet nicht das Programm selbst, sondern eine Shell, ein Skript oder etwas mit Admin-Rechten
RISKY_EXEC = {"sh", "bash", "dash", "zsh", "fish", "pkexec", "sudo", "su", "gksu", "kdesu", "systemctl", "xdg-open", "python", "python3", "perl", "ruby", "node",
              "x-terminal-emulator", "gnome-terminal", "xterm", "konsole", "xfce4-terminal", "tilix", "kitty", "alacritty", "vim", "nvim"}


def norm(s: str) -> str:
    return re.sub(r"[\W_]+", " ", (s or "").casefold()).strip()


# ================================================================== Linux
def _dirs() -> list[Path]:
    """Ordner mit Startmenü-Einträgen, der eigene zuerst: Er hat Vorrang vor gleichnamigen Einträgen vom System."""
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    roots = [home, *[Path(p) for p in (os.environ.get("XDG_DATA_DIRS") or "").split(":") if p], home / "flatpak/exports/share",
             Path("/var/lib/flatpak/exports/share"), Path("/usr/local/share"), Path("/usr/share"), Path("/var/lib/snapd/desktop")]
    return list(dict.fromkeys(r / "applications" for r in roots))


def _lang() -> str:
    from .i18n import system_lang
    return (system_lang() or "de")[:2]


def _translated(e, key: str, lang: str) -> list[str]:
    """Übersetzter Text zuerst. Ubuntu und Mint legen Übersetzungen oft in Sprachpakete statt in die Datei („Calculator“ → „Taschenrechner“)."""
    base = e.get(key, "").strip()
    if not base:
        return []
    own = next((v.strip() for k, v in e.items() if k.startswith(f"{key}[{lang}") and v.strip()), "")
    domain = e.get("X-Ubuntu-Gettext-Domain", "") or e.get("X-GNOME-Gettext-Domain", "")
    if not own and domain:
        for d in LOCALES:
            try:
                got = gettext.translation(domain, d, [lang]).gettext(base)
            except (OSError, UnicodeError, ValueError):
                continue
            if got != base:
                own = got
                break
    return list(dict.fromkeys(x for x in (own, base) if x))


def _exe(cmd: str) -> str:
    """Programmdatei – nur, wenn der Eintrag sie direkt und ohne besonderes Profil oder Web-App startet."""
    try:
        parts = [p for p in shlex.split(cmd) if not p.startswith("%")]
    except ValueError:
        return ""
    return "" if not parts or any(p.startswith(("--app", "--class", "--profile")) for p in parts) else os.path.basename(parts[0])


def _exec_risky(cmd: str) -> bool:
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return True
    while parts and (os.path.basename(parts[0]) == "env" or re.match(r"^\w+=", parts[0])):
        parts.pop(0)
    if not parts:
        return True
    prog = os.path.basename(parts[0])
    return prog in RISKY_EXEC or prog.endswith((".sh", ".py", ".pl"))


def _own_terminal() -> str:
    """Das im System eingestellte Terminal. Mint trägt GNOME Terminal nur für GNOME und Unity ein, benutzt es unter Cinnamon aber selbst."""
    for schema in ("org.cinnamon.desktop.default-applications.terminal", "org.mate.applications-terminal", "org.gnome.desktop.default-applications.terminal"):
        try:
            r = subprocess.run(["gsettings", "get", schema, "exec"], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip(" '\n"):
                name = os.path.basename(r.stdout.strip(" '\n"))
                return os.path.basename(os.path.realpath(shutil.which(name) or name)).removesuffix(".wrapper") if name == "x-terminal-emulator" else name
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def _linux() -> list[App]:
    own_terminal = _own_terminal()
    desks, lang, seen, out = {d for d in (os.environ.get("XDG_CURRENT_DESKTOP") or "").split(":") if d}, _lang(), set(), []
    for d in _dirs():
        for f in sorted(d.rglob("*.desktop")) if d.is_dir() else []:
            fid = str(f.relative_to(d)).replace("/", "-")
            if fid in seen:
                continue
            cp = configparser.RawConfigParser(strict=False, interpolation=None)
            cp.optionxform = str
            try:
                cp.read(f, encoding="utf-8")
                e = cp["Desktop Entry"]
            except (configparser.Error, KeyError, OSError, UnicodeError):
                continue
            seen.add(fid)  # auch ein ausgeblendeter eigener Eintrag verdeckt den vom System
            only, never = ({x for x in e.get(k, "").split(";") if x} for k in ("OnlyShowIn", "NotShowIn"))
            if (e.get("Type", "Application") != "Application" or "true" in (e.get("NoDisplay", "").lower(), e.get("Hidden", "").lower())
                    or (desks and ((only and not only & desks) or never & desks) and not (own_terminal and e.get("Exec", "").strip() == own_terminal)) or not e.get("Exec", "").strip()
                    or (e.get("TryExec") and not shutil.which(e["TryExec"]))):
                continue
            names = _translated(e, "Name", lang) or [f.stem]
            cats = {c.lower() for c in e.get("Categories", "").split(";") if c}
            risky = (bool(cats & RISKY_CATEGORY) or e.get("Terminal", "").lower() == "true" or _exec_risky(e["Exec"])
                     or any(RISKY_NAME.search(n) for n in (*names, fid)))
            out.append(App(fid, names[0], names, _translated(e, "GenericName", lang), str(f), risky, e.get("StartupWMClass", "").strip(), _exe(e["Exec"])))
    return out


# ================================================================== Windows (UNGETESTET, siehe oben)
_WIN_HARMLESS = re.compile(r"\\(notepad|mspaint|snippingtool|charmap|magnify|osk|calc|wordpad|write)\.exe$", re.I)


def _windows() -> list[App]:
    raw = osapi.ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
    data = json.loads(raw or "[]")
    return _from_startapps(data if isinstance(data, list) else [data])


def _from_startapps(rows: list[dict]) -> list[App]:
    out = []
    for r in rows:
        name, aid = str(r.get("Name") or "").strip(), str(r.get("AppID") or "").strip()
        if (not name or not aid or re.match(r"^[a-z][a-z0-9+.-]+://", aid, re.I) or re.search(r"\.(url|html?|chm|pdf|txt|rtf|bat|cmd|ps1|vbs|js)$", aid, re.I)
                or re.search(r"uninstall|deinstall|readme|liesmich", name, re.I)):
            continue
        system = bool(re.search(r"\{[0-9a-f-]{36}\}\\", aid, re.I) and re.search(r"\\(system32|syswow64)\\|^\{(1AC14E77|D65231B0)", aid, re.I)
                      and not _WIN_HARMLESS.search(aid)) or bool(re.search(r"\.msc$|immersivecontrolpanel|administrative tools|WindowsTerminal", aid, re.I))
        out.append(App(aid, name, [name], [], "", system or bool(RISKY_NAME.search(name))))
    return out


# ================================================================== gemeinsam
def supported() -> bool:
    return osapi.IS_LINUX or osapi.IS_WIN


def apps(refresh: bool = False) -> list[App]:
    """Alle Programme aus dem Startmenü – ohne Flexano selbst."""
    if refresh or not _CACHE["apps"] or time.time() - _CACHE["ts"] > 300:
        got = _linux() if osapi.IS_LINUX else _windows() if osapi.IS_WIN else []
        _CACHE.update(ts=time.time(), apps=[a for a in got if not norm(a.name).startswith("flexano")])
    return _CACHE["apps"]


# Wie man im Alltag sagt → Namen im Startmenü (das erste vorhandene zählt)
ALIAS = {w: names for ws, names in {
    "rechner": ["Taschenrechner", "Calculator", "Rechner"], "feuerfox|feuerfuchs|fire fox": ["Firefox"], "internet|netz": ["Browser", "Web Browser", "Webbrowser"],
    "explorer|datei explorer|dateimanager|datei manager|ordner|meine dateien": ["Dateien", "Files", "Datei-Explorer"], "konsole|kommandozeile|shell": ["Terminal", "Eingabeaufforderung"],
    "editor|texteditor|text editor|notepad": ["Textbearbeitung", "Texteditor", "Text Editor", "Editor"], "mail|mails|email|e mail|emails|e mails|mailprogramm": ["Thunderbird", "Mail", "Outlook"],
    "word": ["Word", "LibreOffice Writer"], "excel": ["Excel", "LibreOffice Calc"], "powerpoint|power point": ["PowerPoint", "LibreOffice Impress"], "musik": ["Rhythmbox", "Musik"],
    "fotos|bilder": ["Fotos", "Pix"], "tabelle|tabellen|kalkulation": ["Excel", "LibreOffice Calc"], "präsentation|folien": ["PowerPoint", "LibreOffice Impress"], "brief|schreibprogramm|textverarbeitung": ["Word", "LibreOffice Writer"],
    "screenshot": ["Bildschirmfoto", "Screenshot"]}.items() for w in ws.split("|")}


def find(query: str, pool: list[App] | None = None, strict: bool = False) -> list[App]:
    """strict: nur ganze Wörter („Datei“ findet dann nicht „Dateien“, „die Datei“ meint ja kein Programm).
    Passende Programme: genauer Name vor Wortanfang (auch im Oberbegriff: „Browser“) vor Wortteil. Mehrere Treffer heißt: nachfragen."""
    q, pool = norm(query), apps() if pool is None else pool
    if len(q) < 2:
        return []
    words = q.split()

    def starts(a: App) -> bool:
        return any(all(any(w == x if strict else w.startswith(x) for w in norm(n).split()) for x in words) for n in (*a.names, *a.generic))
    tests = [lambda a: q in map(norm, a.names), starts] + ([] if strict else [lambda a: len(q) >= 4 and any(q in norm(n) for n in a.names)])
    for n, test in enumerate(tests):
        hits = [a for a in pool if test(a)]
        if hits:
            return hits
        for other in ALIAS.get(q, []) if n == 0 else []:
            if norm(other) != q and (hits := [a for a in pool if norm(other) in map(norm, (*a.names, *a.generic))] or [a for a in pool if any(norm(x).startswith(norm(other) + " ") for x in a.names)]):
                return hits
    return []


def belongs(app: App, win) -> bool:
    """Gehört dieses offene Fenster (live_linux.Win) zu diesem Startmenü-Eintrag?"""
    have = {norm(x) for x in (win.program, *win.wm_class.split()) if x}
    stem = app.id.removesuffix(".desktop")
    want = {norm(stem), norm(app.wm), norm(app.exe)} - {""}
    if app.exe in ("google-chrome", "google-chrome-stable", "chromium", "firefox") and not app.wm:
        want = {norm(stem)}  # „google-chrome“ startet auch Web-Apps, das Programm selbst heißt aber wie sein Eintrag
    return bool(have & want) or bool(app.exe) and norm(app.exe + " server") in have


def named(query: str, app: App, said: list[str]) -> bool:
    """Hat der Nutzer dieses Programm selbst genannt? Sonst könnte der Name aus einer Webseite oder Mail auf dem Bildschirm stammen."""
    text = f" {norm(' '.join(said))} "
    q = norm(query)
    return any(f" {n} " in text for n in map(norm, app.names)) or (len(q) >= 3 and f" {q} " in text) or (
        len(q) >= 5 and any(q in w for w in text.split()))


def risky_name(name: str) -> bool:
    """Gehört diese Beschriftung zu einem heiklen Programm? (für Klicks in Startmenü und Leiste)"""
    n = norm(name)
    try:
        return bool(n) and (bool(RISKY_NAME.search(n)) or any(a.risky and n in map(norm, a.names) for a in apps()))
    except Exception:
        swallowed()
        return bool(RISKY_NAME.search(n))


def open(app: App) -> None:  # noqa: A001 – heißt auch im Auftrag der KI so
    """Den Startmenü-Eintrag starten. Nimmt absichtlich nur ein App-Objekt aus apps(), keinen Befehl und keine Zusätze."""
    if not any(a is app for a in apps()):
        raise ValueError("Programm steht nicht im Startmenü")
    if osapi.IS_WIN:
        os.startfile("shell:AppsFolder\\" + app.id)  # type: ignore[attr-defined]
        return
    cmd = ["gio", "launch", app.file] if shutil.which("gio") else ["gtk-launch", app.id] if shutil.which("gtk-launch") else None
    if not cmd:
        raise ValueError("gio und gtk-launch fehlen")
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         cwd=str(Path.home()))
    try:
        if p.wait(3):
            raise ValueError(f"Start fehlgeschlagen (Fehlercode {p.returncode})")
    except subprocess.TimeoutExpired:
        pass  # manche Programme halten den Starter offen
