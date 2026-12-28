"""Dateien sicher speichern und lesen.

Drei Regeln, damit nie etwas verloren geht:
1. Geschrieben wird erst eine eigene Zwischendatei, die dann an die Stelle der alten tritt. So gibt es nie eine halbe
   Datei – auch nicht, wenn zwei Prozesse (Server und Terminal-Befehl) gleichzeitig speichern oder der Strom ausfällt.
2. Geheimes ist vom ersten Byte an nur für dich lesbar (0600), nicht erst nach dem Schreiben.
3. Eine beschädigte Datei wird beiseitegelegt, nie überschrieben. Gibt es eine Sicherungskopie (.bak), geht es damit weiter.

Absichtlich ohne Abhängigkeiten zu anderen Flexano-Modulen: auch config.py speichert hierüber.
"""
from __future__ import annotations
from .fehler import swallowed

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

REPAIRS: list[str] = []  # was beim Laden automatisch repariert wurde (für den Doktor)

_LOCKS: dict[str, threading.RLock] = {}
_GUARD = threading.Lock()
_UMASK = os.umask(0o022)  # einmal beim Start nachsehen (geht nur über Setzen) …
os.umask(_UMASK)          # … und sofort zurückstellen


def lock(path) -> threading.RLock:
    """Für „lesen, ändern, speichern“ am Stück: `with ablage.lock(DATEI): …` – sonst überschreiben sich zwei Änderungen."""
    key = os.path.abspath(str(path))
    with _GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _patiently(fn, *args):
    """Windows: Virenscanner oder ein Leser halten eine Datei oft für Sekundenbruchteile fest → kurz warten statt scheitern."""
    for attempt in range(12):
        try:
            return fn(*args)
        except PermissionError:
            if sys.platform != "win32" or attempt == 11:
                raise
            time.sleep(0.05)


def write_bytes(path, data: bytes, private: bool = False, durable: bool = False) -> None:
    """Datei in einem Rutsch ersetzen. private: nur für dich lesbar. durable: erst fertig, wenn es wirklich auf der Platte liegt."""
    path = Path(os.path.realpath(path))  # eine Verknüpfung bleibt eine Verknüpfung – ersetzt wird ihr Ziel
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name[:60]}.", suffix=".tmp", dir=path.parent)  # legt mit 0600 an
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        if not private:
            try:
                mode = path.stat().st_mode & 0o777  # Rechte der bisherigen Datei behalten
            except OSError:
                mode = 0o666 & ~_UMASK
            os.chmod(tmp, mode)
        _patiently(os.replace, tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_text(path, text: str, private: bool = False, durable: bool = False) -> None:
    write_bytes(path, text.encode("utf-8"), private, durable)


def write_json(path, data, private: bool = False, backup: bool = False, indent: int | None = 1) -> None:
    """backup=True: daneben liegt immer eine .bak mit dem zuletzt erfolgreich gespeicherten Stand."""
    raw = json.dumps(data, ensure_ascii=False, indent=indent).encode("utf-8")
    path = Path(path)
    write_bytes(path, raw, private, durable=backup)
    if backup:
        write_bytes(path.with_name(path.name + ".bak"), raw, private)


def _load(p: Path, kind):
    data = json.loads(_patiently(p.read_bytes).decode("utf-8-sig"))
    if kind and not isinstance(data, kind):
        raise ValueError(f"erwartet {kind.__name__}, gefunden {type(data).__name__}")
    return data


def set_aside(p: Path) -> Path | None:
    """Beschädigte Datei behalten, aber aus dem Weg räumen → neuer Pfad (None: ging nicht)."""
    aside = p.with_name(f"{p.name}.kaputt-{int(time.time())}")
    try:
        _patiently(os.replace, p, aside)
        os.chmod(aside, 0o600)
        return aside
    except OSError:
        swallowed()
        return None


def read_json(path, default, kind=None):
    """JSON lesen. Fehlt die Datei: Sicherungskopie, sonst default. Beschädigt: beiseitelegen, dann ebenso.
    kind: was darin stehen muss (dict oder list; ohne Angabe: dieselbe Art wie default)."""
    p = Path(path)
    kind = kind or (type(default) if isinstance(default, (dict, list)) else None)
    bak = p.with_name(p.name + ".bak")
    aside = None
    if p.exists():
        try:
            return _load(p, kind)
        except FileNotFoundError:
            pass  # zwischen Nachsehen und Lesen verschwunden
        except Exception:
            swallowed()
            aside = set_aside(p)
            if aside is None:  # liegt noch da und darf nicht überschrieben werden → lieber laut scheitern
                raise
    if bak.exists():
        try:
            data = _load(bak, kind)
            REPAIRS.append(f"{p.name} war beschädigt – letzte gute Kopie wiederhergestellt (kaputte Datei: {aside.name})" if aside
                           else f"{p.name} fehlte – aus der Sicherungskopie wiederhergestellt")
            return data
        except Exception:
            swallowed()
    if aside:
        REPAIRS.append(f"{p.name} war beschädigt und es gab keine gute Kopie – Standardwerte genommen (kaputte Datei: {aside.name})")
    return default


_VERBOTEN = dict.fromkeys(map(ord, '<>:"/\\|?*'), "_") | dict.fromkeys(range(32))


def freier_platz(ordner, name: str) -> Path:
    """Legt eine leere Datei an, die es noch nicht gab, und gibt ihren Pfad zurück: „Foto.jpg“, sonst „Foto (2).jpg“ …
    So überschreiben sich zwei gleichnamige Anhänge nie, auch wenn sie im selben Moment kommen."""
    ordner = Path(ordner)
    ordner.mkdir(parents=True, exist_ok=True)
    name = Path(str(name or "").replace("\\", "/")).name.translate(_VERBOTEN).strip(". ") or "datei"
    stamm, endung = Path(name).stem, Path(name).suffix[:20]
    while len((stamm + endung).encode()) > 180:  # mehr als 255 Bytes nimmt kein Dateisystem
        stamm = stamm[:-1]
    for i in range(1, 10_000):
        p = ordner / (f"{stamm}{endung}" if i == 1 else f"{stamm} ({i}){endung}")
        try:
            os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
            return p
        except FileExistsError:
            continue
    raise OSError(f"Zu viele Dateien mit dem Namen „{name}“ in {ordner}")
