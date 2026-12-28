"""Flexano als eigenes Programm-Fenster (ohne Adressleiste und Tabs).

Nutzt einen Chromium-Browser im „App-Modus“ (Edge, Chrome, Brave, Chromium – oder das Chromium,
das Flexano für die Browser-Steuerung schon mitbringt). Eigenes Profil → eigenes Fenster und Symbol,
getrennt vom normalen Browser. Keine Zusatzpakete.
"""
from __future__ import annotations
from .fehler import swallowed

import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from . import ablage, osapi
from .config import DATA

PROFILE = DATA / "app-fenster"


def _playwright_chromium() -> str | None:
    """Das Chromium, das Playwright heruntergeladen hat (falls vorhanden)."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            exe = p.chromium.executable_path
        return exe if exe and Path(exe).exists() else None
    except Exception:
        return None


def find_browser() -> str | None:
    """Pfad zu einem Chromium-artigen Browser, der Seiten als eigenes Fenster öffnen kann."""
    from .browser import find_browser as suchen
    return suchen() or _playwright_chromium()


def _allow_microphone(url: str):
    """Mikrofon für das Dashboard im App-Profil erlauben (sonst fragt die Sprechen-Seite jedes Mal)."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    pref = PROFILE / "Default" / "Preferences"
    try:
        data = json.loads(pref.read_text("utf-8")) if pref.exists() else {}
    except Exception:
        return  # Profil gehört gerade dem laufenden Fenster – nicht anfassen
    exc = data.setdefault("profile", {}).setdefault("content_settings", {}).setdefault("exceptions", {})
    key = f"{origin},*"
    mic = exc.setdefault("media_stream_mic", {})
    if mic.get(key, {}).get("setting") == 1:
        return
    mic[key] = {"setting": 1}
    exc.setdefault("notifications", {})[key] = {"setting": 1}
    try:
        ablage.write_json(pref, data)
    except Exception:
        swallowed()


def command(url: str, exe: str) -> list[str]:
    return [exe, f"--app={url}", f"--user-data-dir={PROFILE}", "--class=Flexano", "--name=Flexano",
            "--window-size=1280,860", "--no-first-run", "--no-default-browser-check"]


def open_window(url: str) -> bool:
    """Programm-Fenster öffnen. False = kein passender Browser gefunden."""
    exe = find_browser()
    if not exe:
        return False
    _allow_microphone(url)
    subprocess.Popen(command(url, exe), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **osapi.detach())
    return True
