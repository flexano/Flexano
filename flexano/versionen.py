"""Frühere Fassungen von Projekten und 3D-Modellen: vor jeder Änderung sichern, bei Bedarf zurückholen.

Eine Fassung ist ein Ordner „.versionen/JJJJMMTT-HHMMSS“ neben den Dateien. Beim Zurückholen geht nichts verloren:
Die ersetzte neuere Fassung liegt danach als eigenes Projekt im Papierkorb.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from . import ablage, papierkorb
from .i18n import t as _t

ORDNER = ".versionen"
BEHALTEN = 10
GROESSTE = 25_000_000  # größere Dateien (Videos …) werden nicht mitgesichert – und beim Zurückholen nicht angefasst
_ANDERES = {"__pycache__", "node_modules", "venv"}
_LAUFEND = {"_speicher.json"}  # Spielstände gehören zum laufenden Projekt, nicht zu einer Fassung


def kurzname(text: str) -> str:
    """„Mein Spiel für Öä!“ → „mein-spiel-fuer-oeae“ (Ordnername und Teil des Links)"""
    t = str(text).lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:40] or "projekt"  # genau so lassen: vorhandene Ordner und Links heißen danach


def mit_aenderung(bisher: str, neu: str, grenze: int = 4000) -> str:
    """Den ursprünglichen Wunsch um eine Änderung ergänzen. Wird es zu lang, fallen Änderungen in der Mitte weg – nie der Anfang oder das Neueste."""
    return kuerzen(f"{bisher}\n\nÄNDERUNG: {neu}" if bisher else neu, grenze)


def kuerzen(text: str, grenze: int) -> str:
    return text if len(text) <= grenze else text[:grenze // 3] + "\n…\n" + text[-(grenze - grenze // 3):]


def dateien(d: Path) -> dict[str, Path]:
    """Alle Dateien eines Projekts, wie sie zusammengehören: ohne Verstecktes, Versionen und Zwischenstände. Schlüssel: „bilder/a.png“."""
    out = {}
    for ort, unter, namen in os.walk(d):
        unter[:] = sorted(u for u in unter if not u.startswith(".") and u not in _ANDERES)
        for n in sorted(namen):
            p = Path(ort) / n
            if not n.startswith(".") and n not in _LAUFEND and p.is_file():
                out[p.relative_to(d).as_posix()] = p
    return out


def _fassung(d: Path) -> dict[str, Path]:
    fs = dateien(d)
    if (bild := d / ".vorschau.png").is_file():
        fs[bild.name] = bild
    return {rel: p for rel, p in fs.items() if p.stat().st_size <= GROESSTE}


def liste(d: Path) -> list[str]:
    """Namen der gesicherten Fassungen, die neueste zuerst."""
    v = d / ORDNER
    return sorted((x.name for x in v.iterdir() if x.is_dir() and not x.name.startswith(".")), reverse=True) if v.is_dir() else []


def _kopieren(fs: dict[str, Path], ziel: Path):
    for rel, p in fs.items():
        (ziel / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, ziel / rel)


def sichern(d: Path) -> str:
    """Den jetzigen Stand als Fassung ablegen → ihr Name („“ = es gibt noch nichts zu sichern)."""
    fs = _fassung(d)
    if not fs:
        return ""
    name = stamm = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while (d / ORDNER / name).exists():
        name, n = f"{stamm}-{n}", n + 1
    halb = d / ORDNER / f".{name}"  # erst vollständig kopieren, dann umbenennen: eine halbe Fassung taucht nie auf
    shutil.rmtree(halb, ignore_errors=True)
    _kopieren(fs, halb)
    halb.rename(d / ORDNER / name)
    for alt in liste(d)[BEHALTEN:]:
        shutil.rmtree(d / ORDNER / alt, ignore_errors=True)
    return name


def zurueck(d: Path, art: str, kopf: str, titel: str, eigene) -> str:
    """Die jüngste Fassung zurückholen → Text für den Nutzer. kopf: Datei mit den Angaben zum Projekt, bleibt immer da.
    eigene(rel): Hat Flexano diese Datei gemacht? Nur solche verschwinden, wenn es sie in der alten Fassung nicht gab."""
    vs = liste(d)
    if not vs:
        return _t("Keine frühere Version vorhanden.")
    quelle, jetzt = d / ORDNER / vs[0], _fassung(d)
    alt = {p.relative_to(quelle).as_posix(): p for p in quelle.rglob("*") if p.is_file()}
    neuere = freier_ordner(d.parent, f"{d.name}-neuere-fassung")
    try:
        _kopieren(jetzt, neuere)
        for rel, p in alt.items():
            ablage.write_bytes(d / rel, p.read_bytes())
        for rel, p in jetzt.items():
            if rel not in alt and rel != kopf and eigene(rel):
                p.unlink(missing_ok=True)
        shutil.rmtree(quelle, ignore_errors=True)
    finally:  # auch wenn unterwegs etwas schiefging (Platte voll): als halbes Projekt in der Liste soll es nicht stehen bleiben
        papierkorb.weg(neuere, art, _t("{titel} (neuere Fassung)", titel=titel))
    v = vs[0]
    return _t("Zurück auf die vorige Version vom {tag} um {zeit} Uhr. Die neuere liegt im Papierkorb.", tag=f"{v[6:8]}.{v[4:6]}.{v[:4]}", zeit=f"{v[9:11]}:{v[11:13]}")


def freier_ordner(ort: Path, name: str) -> Path:
    """Neuen Ordner anlegen; ist der Name vergeben, mit Nummer: „spiel“, „spiel-2“ …"""
    for i in range(1, 10_000):
        d = ort / (name if i == 1 else f"{name}-{i}")
        try:
            d.mkdir(parents=True)
            return d
        except FileExistsError:
            continue
    raise OSError(name)
