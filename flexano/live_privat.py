"""Live-Steuerung: Programme, aus denen nichts an einen KI-Anbieter geht – weder die Knopfliste noch das Bild.

· Passwort-Manager sind immer gesperrt, weitere Programme stehen in „live.blocked“ (Seite Live-Steuerung).
· Erkannt wird ein Programm am Prozess, an der Fensterklasse und am Titel. Im Zweifel wird eher zu viel gesperrt als zu wenig.
· Im Bild sind gesperrte Fenster schwarz. Ist nicht festzustellen, wo sie liegen, geht gar kein Bild hinaus.
"""
from __future__ import annotations

import configparser
import functools
import os
import re
import shlex

from . import live_apps
from .config import settings
from .live_apps import norm

ALWAYS = re.compile(
    r"\b(keepass\w*|kpcli|bitwarden|1password|onepassword|lastpass|dashlane|nordpass|enpass|roboform|buttercup|proton ?pass|passbolt|padloc|psono|"
    r"vaultwarden|keeper (password|security|desktop|vault)|keeperpasswordmanager|sticky ?password|password ?safe|pwsafe|gorilla|qtpass|gopass\w*|authpass|"
    r"macpass|strongbox|keyguard|seahorse|kwalletmanager\d*|kwalletd\d*|gcr prompter|pinentry\w*|ssh askpass|ksshaskpass|authenticator|authy|"
    r"gnome (passwords|secrets)|org gnome world secrets|passwörter und schlüssel|passwords and keys|"
    r"(passwort|kennwort|password) ?-?(manager|tresor|safe|vault)|chrome password manager|google passwortmanager)\b", re.I)
SKIP = {"env", "sh", "bash", "python", "python3", "flatpak", "snap", "java", "wine", "electron", "node", "perl", "mono", "pkexec", "sudo", "run", "gio", "gtk launch"}


class Unknown(Exception):
    """Ein gesperrtes Programm läuft, aber das System sagt nicht, wo sein Fenster liegt."""


class Private(Exception):
    """Ein gesperrtes Programm liegt vorne: nichts verschicken."""


def _exec(file: str) -> list[str]:
    """Programmdatei und Fensterklasse aus dem Startmenü-Eintrag (Linux)."""
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    try:
        cp.read(file, encoding="utf-8")
        e = cp["Desktop Entry"]
        parts = [p for p in shlex.split(e.get("Exec", "")) if not re.match(r"^\w+=", p)]
    except (configparser.Error, KeyError, OSError, UnicodeError, ValueError):
        return []
    while parts and norm(os.path.basename(parts[0])) in SKIP:
        parts.pop(0)
    return [e.get("StartupWMClass", ""), os.path.basename(parts[0]) if parts and not parts[0].startswith("-") else ""]


@functools.lru_cache(maxsize=256)
def aliases(entry: str) -> tuple[str, ...]:
    """Unter welchen Namen ein eingetragenes Programm auftauchen kann: „Taschenrechner“ läuft als gnome-calculator."""
    out = [norm(re.sub(r"\.exe$", "", entry.strip(), flags=re.I))]
    try:
        hits = live_apps.find(entry, strict=True) if live_apps.supported() else []
    except Exception:
        hits = []
    for a in hits:
        out += [norm(n) for n in (*a.names, re.sub(r"\.desktop$", "", a.id))]
        out += [norm(re.sub(r"\.(py|exe|sh)$", "", x)) for x in (_exec(a.file) if a.file else [])]
    return tuple(dict.fromkeys(x for x in out if len(x) >= 3 and x not in SKIP))


def entries() -> list[str]:
    return [str(x).strip() for x in settings.get("live.blocked") or [] if len(norm(str(x))) >= 3]


def why(program: str = "", wm_class: str = "", title: str = "") -> str:
    """Name der Sperre, die auf dieses Fenster zutrifft – oder leer."""
    parts = [f" {norm(x)} " for x in (re.sub(r"\.exe$", "", program or "", flags=re.I), wm_class, title)]
    if any(ALWAYS.search(p) for p in parts):
        return "Passwort-Manager"
    for e in entries():
        if any(f" {n} " in p for n in aliases(e) for p in parts):
            return e
    return ""


def blocked(w) -> str:
    """w: live_linux.Win oder live_desk.Element."""
    return why(w.program, w.wm_class, getattr(w, "title", None) or getattr(w, "window", ""))


def running() -> bool:
    """Läuft gerade irgendein gesperrtes Programm? (Nur gefragt, wenn das System die Fenster nicht nennt.)"""
    import psutil
    return any(why(p.info.get("name") or "") for p in psutil.process_iter(["name"]))


def look(desk) -> dict:
    """Wo liegen gesperrte Fenster? {"wins": …, "popups": …, "bar": …} – Unknown, wenn das nicht zu klären ist."""
    try:
        return {"wins": desk.windows(), "popups": desk.popups(), "bars": desk.bars()}
    except Exception:
        if running():
            raise Unknown from None
        return {"wins": [], "popups": [], "bars": []}


def cover(seen: dict, size: tuple[int, int], area: tuple[int, int, int, int]):
    """Schwarz-Maske (255 = verdecken) in Bildgröße, None = nichts zu verdecken."""
    from PIL import Image, ImageDraw
    if not any(blocked(w) for w, _ in seen["wins"]) and not any(blocked(w) for w, _ in seen["popups"]):
        return None
    left, top, w, h = area
    sx, sy = size[0] / max(1, w), size[1] / max(1, h)
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)

    def paint(rect, value, pad):
        x, y, b, t = rect
        box = [(x - left) * sx - pad, (y - top) * sy - pad, (x + b - left) * sx + pad, (y + t - top) * sy + pad]
        if box[2] > box[0] and box[3] > box[1]:
            d.rectangle(box, fill=value)
    from .live import terminal
    for win, rect in reversed(seen["wins"]):  # von unten nach oben: Was darüber liegt, ist wieder zu sehen – außer es scheint durch
        if blocked(win):
            paint(rect, 255, 2)
        elif not terminal_like(win, terminal):
            paint(rect, 0, -10)  # runde Ecken und Schatten bleiben verdeckt
    for rect in seen["bars"]:
        paint(rect, 255, 0)  # die Leiste zeigt Fenstertitel und Vorschauen
    for win, rect in seen["popups"]:
        if blocked(win):
            paint(rect, 255, 2)
    return m


def terminal_like(win, terminal) -> bool:
    """Terminals sind oft durchsichtig: Dahinter könnte ein gesperrtes Fenster durchscheinen."""
    from .live_desk import Element
    return terminal(Element("", win.title, win.program, False, True, win.wm_class))


def capture(desk):
    """Bildschirmbild, in dem gesperrte Programme schwarz sind. Der einzige Weg, auf dem die Live-Steuerung Bilder holt."""
    before = look(desk)
    img = desk.capture()
    after = look(desk)  # vorher und nachher: Zwischen Fensterliste und Bild kann ein Fenster aufgehen
    for seen in (before, after):
        m = cover(seen, img.size, desk.area)
        if m is not None:
            img = img.copy()
            img.paste((0, 0, 0), (0, 0), m)
    return img


def hide_in_file(path) -> None:
    """Dasselbe für ein fertiges Bildschirmfoto (Werkzeuge „look“ und „screenshot“ im Chat). Geht es nicht, wird das Foto gelöscht."""
    from PIL import Image

    from .live_desk import Desk
    from .pc import screen_size
    try:
        desk = Desk()
        seen = look(desk)
        with Image.open(path) as im:
            img = im.convert("RGB")
        m = cover(seen, img.size, (0, 0, *screen_size()))
        if m is not None:
            img.paste((0, 0, 0), (0, 0), m)
            img.save(path)
    except Unknown:
        os.unlink(path)
        raise ValueError("Ein gesperrtes Programm (z. B. ein Passwort-Manager) läuft, und es ist nicht festzustellen, wo sein Fenster liegt. "
                         "Deshalb gibt es kein Bildschirmfoto.") from None
