"""Papierkorb: Was gelöscht wird (Erweiterungen, Skills, Projekte, 3D-Modelle …), liegt hier noch 30 Tage
und lässt sich mit einem Klick zurückholen (Seite „Sicherung & Papierkorb“)."""
from __future__ import annotations

import os
import secrets
import shutil
import time
from pathlib import Path

from . import ablage
from .config import DATA
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t

ORT = DATA / "papierkorb"
INDEX = ORT / "index.json"
TAGE = 30
ARTEN = {"erweiterung": "Erweiterung", "skill": "Skill", "projekt": "Projekt", "modell3d": "3D-Modell", "werkzeug": "Werkzeug", "agent": "Agent",
         "datei": "Datei", "ordner": "Ordner", "gespraech": "Gespräch"}


def _da(p: Path) -> bool:
    return p.exists() or p.is_symlink()


def eintragen(neue: dict) -> None:
    with ablage.lock(INDEX):
        ablage.write_json(INDEX, {**ablage.read_json(INDEX, {}), **neue})


def weg(pfad, art: str = "datei", titel: str = "", sammeln: dict | None = None) -> str:
    """Legt eine Datei oder einen Ordner in den Papierkorb. Gibt die Nummer zum Zurückholen zurück ('' = gab es nicht).
    sammeln: Bei sehr vielen auf einmal kommen die Einträge hier hinein – danach einmal eintragen() statt tausendmal schreiben."""
    pfad = Path(os.path.abspath(pfad))
    if not _da(pfad):
        return ""
    kid = f"{int(time.time()):x}-{secrets.token_hex(3)}"
    (ORT / kid).mkdir(parents=True)
    try:
        shutil.move(str(pfad), str(ORT / kid / pfad.name))
    except OSError:
        shutil.rmtree(ORT / kid, ignore_errors=True)
        raise
    eintrag = {kid: {"pfad": str(pfad), "art": art, "titel": titel or pfad.name, "ts": time.time()}}
    if sammeln is None:
        eintragen(eintrag)
    else:
        sammeln.update(eintrag)
    return kid


def liste() -> list[dict]:
    out = []
    for kid, e in ablage.read_json(INDEX, {}).items():
        if _da(ORT / kid / Path(e["pfad"]).name):
            out.append({"id": kid, "titel": e["titel"], "art": e["art"], "was": _t(ARTEN.get(e["art"], "Datei")), "pfad": e["pfad"], "ts": e["ts"], "bis": e["ts"] + TAGE * 86400})
    return sorted(out, key=lambda e: -e["ts"])


def _vergessen(*kids: str) -> dict | None:
    with ablage.lock(INDEX):
        alle = ablage.read_json(INDEX, {})
        e = [alle.pop(k, None) for k in kids]
        if any(e):
            ablage.write_json(INDEX, alle)
    return e[0] if e else None


def zurueck_viele(kids: list[str]) -> tuple[int, list[str]]:
    """Wie zurueck(), aber der Index wird nur einmal gelesen und geschrieben. → (wie viele, was nicht ging)"""
    alle, da, fehler = ablage.read_json(INDEX, {}), [], []
    for k in kids:
        try:
            zurueck(k, alle)
            da.append(k)
        except (OSError, ValueError, shutil.Error) as e:
            fehler.append(f"{(alle.get(k) or {}).get('titel') or k}: {getattr(e, 'strerror', None) or e}")
    _vergessen(*da)
    return len(da), fehler


def zurueck(kid: str, index: dict | None = None) -> Path:
    """Holt etwas an seinen alten Platz zurück. Liegt dort inzwischen etwas anderes, bekommt es eine Nummer dazu."""
    e = (ablage.read_json(INDEX, {}) if index is None else index).get(kid)
    quelle = ORT / kid / Path(e["pfad"]).name if e else None
    if not quelle or not _da(quelle):
        raise Eingabefehler(_t("Das liegt nicht mehr im Papierkorb."))
    if e["art"] == "gespraech":  # hat keinen Platz auf der Platte, sondern kommt wieder in die Datenbank
        from . import store
        store.gespraech_zurueck(ablage.read_json(quelle, {}))
        _vergessen(kid)
        shutil.rmtree(ORT / kid, ignore_errors=True)
        return Path((e["titel"] or _t("Gespräch")).replace("/", "∕"))
    ziel, n = Path(e["pfad"]), 2
    while _da(ziel):
        ziel = Path(e["pfad"]).with_name(f"{Path(e['pfad']).stem}-{n}{Path(e['pfad']).suffix}")
        n += 1
    ziel.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(quelle), str(ziel))
    if index is None:
        _vergessen(kid)
    shutil.rmtree(ORT / kid, ignore_errors=True)
    return ziel


def endgueltig(kid: str) -> bool:
    if not _vergessen(kid):
        return False
    shutil.rmtree(ORT / kid, ignore_errors=True)
    return True


def aufraeumen() -> int:
    """Alles, was länger als 30 Tage hier liegt, endgültig löschen."""
    n = 0
    for kid, e in ablage.read_json(INDEX, {}).items():
        try:
            if time.time() - float(e.get("ts") or 0) > TAGE * 86400:
                n += endgueltig(kid)
        except Exception:
            swallowed()
    return n
