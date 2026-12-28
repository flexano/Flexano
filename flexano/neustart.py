"""Flexano sauber neu starten: erst alles ordentlich schließen (Kanäle, Apps, Tunnel, Datenbank), dann neu.

Normalerweise startet der Wächter den Server gleich wieder (Rückgabe 3 = „gewollt“). Läuft Flexano ohne ihn
(`flexano run` im Vordergrund), startet es sich selbst neu.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys

CODE = 3
SERVER: list = []     # die laufenden uvicorn-Server (setzt cmd_run)
_geplant = False


def geplant() -> bool:
    return _geplant


def bald(sekunden: float = 1.5) -> None:
    """In ein paar Augenblicken neu starten (die Antwort an den Browser geht vorher noch raus)."""
    global _geplant
    _geplant = True
    loop = asyncio.get_running_loop()
    loop.call_later(sekunden, _schliessen)
    loop.call_later(sekunden + 12, lambda: os._exit(CODE))  # hängt beim Schließen etwas, geht es trotzdem weiter


def _schliessen() -> None:
    if not SERVER:
        os._exit(CODE)
    for s in SERVER:
        s.should_exit = True


def beenden() -> None:
    """Am Ende von `flexano run`: War ein Neustart gewünscht?"""
    if not _geplant:
        return
    if os.environ.get("FLEXANO_WAECHTER") or os.environ.get("INVOCATION_ID") or os.path.exists("/.dockerenv"):  # Wächter, systemd, Docker
        raise SystemExit(CODE)
    befehl = [sys.executable, "-m", "flexano", "run"]
    if sys.platform == "win32":  # execv löst sich dort von der Konsole
        raise SystemExit(subprocess.call(befehl))
    os.execv(sys.executable, befehl)
