"""Programme starten, ohne dass etwas hängen bleibt oder übrig bleibt.

run() räumt zuverlässig auf:
• Zeitlimit oder „Stopp“ beenden die ganze Prozess-Familie, nicht nur die Shell davor.
• Ein im Hintergrund gestartetes Programm („server &“) hält Flexano nicht auf: Sobald der Befehl selbst fertig ist, geht es weiter.
• Riesige Ausgaben füllen nicht den Speicher – Anfang und Ende bleiben erhalten.
"""
from __future__ import annotations
from .fehler import nebenbei, swallowed

import asyncio
import os
import re
import signal
from dataclasses import dataclass

from . import osapi


@dataclass
class Result:
    code: int | None = None      # Rückgabecode (None: abgebrochen)
    data: bytes = b""            # Ausgabe (Fehlerausgabe eingemischt)
    timed_out: bool = False
    background: bool = False     # der Befehl ist fertig, hat aber etwas gestartet, das weiterläuft
    dropped: int = 0             # so viele Bytes in der Mitte weggelassen

    @property
    def out(self) -> str:
        return decode(self.data)


def decode(raw: bytes) -> str:
    """Ausgabe eines Programms → Text. Windows-Programme schreiben oft in der alten Konsolen-Kodierung statt UTF-8."""
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            txt = raw.decode("oem" if osapi.IS_WIN else "utf-8", "replace")
        except LookupError:
            txt = raw.decode("utf-8", "replace")
    return txt.replace("\r\n", "\n")


_ESC = re.compile(r"\x1b(?:\[[0-9;:?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[0-~])")


def sauber(text: str) -> str:
    """Farben, Cursor-Sprünge und überschriebene Fortschrittsbalken aus einer Ausgabe entfernen – übrig bleibt, was man am Ende sähe."""
    if "\x1b" in text:
        text = _ESC.sub("", text)
    if "\r" in text:
        text = "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    if "\x08" in text:
        text = re.sub(r"[^\n]\x08", "", text)
    return re.sub(r"[\x00-\x08\x0b\x0e-\x1f]", "", text)


class _Buffer:
    """Behält Anfang und Ende einer Ausgabe; die Mitte fällt weg, wenn sie zu groß wird."""

    def __init__(self, keep: int):
        self.half = max(1024, keep // 2)
        self.head, self.tail = bytearray(), bytearray()
        self.dropped, self.closed = 0, False

    def add(self, b: bytes):
        if self.closed:
            return
        room = self.half - len(self.head)
        if room > 0:
            self.head += b[:room]
            b = b[room:]
        self.tail += b
        over = len(self.tail) - self.half
        if over > self.half // 4:  # nicht bei jedem Häppchen umkopieren
            del self.tail[:over]
            self.dropped += over

    def value(self) -> bytes:
        if not self.dropped:
            return bytes(self.head + self.tail)
        return bytes(self.head) + f"\n… [{self.dropped} Bytes ausgelassen] …\n".encode() + bytes(self.tail)


def _family(pid: int) -> list:
    try:
        import psutil
        return psutil.Process(pid).children(recursive=True)
    except Exception:
        return []


def _signal(proc, family: list, force: bool):
    """Alle beenden: erst die Prozess-Gruppe, dann, was sich daraus gelöst hat."""
    if osapi.IS_WIN:
        try:
            import subprocess
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10, **osapi.hidden())
        except Exception:
            swallowed()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)  # eigene Sitzung: Gruppe = Prozessnummer
        except (ProcessLookupError, PermissionError):
            pass
    for p in family:
        try:
            if p.is_running():
                p.kill() if force else p.terminate()
        except Exception:
            pass
    if proc.returncode is None and force:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def stop(proc, patience: float = 1.5) -> None:
    """Programm samt allem beenden, was es gestartet hat – erst höflich, nach kurzer Zeit hart."""
    family = _family(proc.pid)
    _signal(proc, family, force=False)
    end = asyncio.get_running_loop().time() + patience
    while asyncio.get_running_loop().time() < end:
        if proc.returncode is not None and not any(_alive(p) for p in family):
            return
        await asyncio.sleep(0.05)
    _signal(proc, family + _family(proc.pid), force=True)


def _alive(p) -> bool:
    try:
        return p.is_running() and p.status() != "zombie"
    except Exception:
        return False


def umgebung(**dazu: str) -> dict:
    """Umgebung für fremde oder selbst gebaute Programme: alles wie gewohnt, nur ohne Schlüssel, Passwörter und Flexanos eigene Angaben."""
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSW|FLEXANO|PYTHON", k, re.I)}
    return {**env, "PYTHONUTF8": "1", **dazu}


async def run(cmd: list, *, cwd=None, timeout: float = 60, env: dict | None = None, stdin: bytes | None = None,
              keep: int = 400_000, grace: float = 0.4) -> Result:
    """Programm unsichtbar ausführen und die Ausgabe einsammeln. Wirft nur, wenn es sich gar nicht starten lässt."""
    opts = osapi.hidden() if osapi.IS_WIN else {"start_new_session": True}
    proc = await asyncio.create_subprocess_exec(
        *[str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE, **opts)
    buf = _Buffer(keep)

    async def read():
        while chunk := await proc.stdout.read(65536):
            buf.add(chunk)

    async def feed():
        try:
            proc.stdin.write(stdin)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # das Programm wollte nicht (alles) lesen
        finally:
            proc.stdin.close()

    loop = asyncio.get_running_loop()
    reader = nebenbei(read())
    if stdin is not None:
        nebenbei(feed())
    end = loop.time() + max(0.1, timeout)
    res = Result()
    try:
        # Nicht auf proc.wait() warten: das kommt erst zurück, wenn auch alle Hintergrund-Kinder ihre Ausgabe schließen
        while proc.returncode is None:
            left = end - loop.time()
            if left <= 0:
                res.timed_out = True
                await stop(proc)
                break
            if reader.done():
                await asyncio.sleep(min(0.02, left))
            else:
                await asyncio.wait({reader}, timeout=min(0.1, left))
        await asyncio.wait({reader}, timeout=grace)
        res.background = not reader.done() and not res.timed_out
    except asyncio.CancelledError:  # „Stopp“: nichts darf im Verborgenen weiterlaufen
        await asyncio.shield(nebenbei(stop(proc)))
        raise
    finally:
        res.data, res.dropped = buf.value(), buf.dropped
        buf.closed = True  # was ein Hintergrund-Programm noch ausgibt, wird weiter gelesen (sonst bliebe es stehen), aber nicht behalten
    res.code = None if res.timed_out else proc.returncode
    return res
