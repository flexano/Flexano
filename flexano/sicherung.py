"""Sicherung: Gespräche, Notizen, Gedächtnis, Skills, Einstellungen … in einer ZIP-Datei – ohne Schlüssel und Passwörter.

  erstellen(ziel)     schreibt eine Sicherung (Dashboard, `flexano backup`, einmal in der Woche von selbst)
  ansehen(datei)      was steckt drin, von wann ist sie, stammt sie von diesem PC?
  einspielen(datei)   zurückspielen – vorher wird der jetzige Stand gesichert

Stammt eine Sicherung nicht von diesem PC, übernimmt Flexano nur harmlose Einstellungen (FREMD_OK). Zugriffsrechte, Kanäle, KI-Anbieter
und verbundene Apps bleiben, wie sie hier sind, und Erweiterungen und eigene Werkzeuge warten auf deine Freigabe. So kann eine
untergeschobene Datei nichts anstellen.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from . import __version__, ablage, osapi, schutz, store
from .config import DATA, SKILLS_DIR, settings
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t

ORT = DATA / "sicherungen"        # die automatischen
KENNUNG = "flexano-sicherung.json"
BEHALTEN = 4
_KEY = DATA / "sicherung.key"     # womit dieser PC seine Sicherungen unterschreibt
# Kommt nie hinein – und wird auch nie daraus eingespielt
GEHEIM = re.compile(r"^(secrets|vault|sessions|tls)\b|\.(key|pem|crt|p12)$|kaputt|\.bak$|\.tmp$|\.teil$|^flexano\.(db|pid)", re.I)
ZUGANG = re.compile(r"\.(key|pem|p12|pfx|kdbx)$|^\.env(\.|$)|^\.netrc$|^id_(rsa|ed25519|ecdsa)$", re.I)  # Zugangsdaten zwischen deinen eigenen Dateien
# Lässt sich neu laden, gehört nur zu diesem PC oder ist selbst schon eine Sicherung
OHNE = {"app-fenster", "browser-profile", "cache", "voices", "bin", "logs", "updates", "tmp", "tools", "sprachmodell", "spracherkennung", "texterkennung", "papierkorb",
        "checkpoints", "sicherungen", "handy-app", "homeassistant", "modell_listen.json", "modell-grenzen.json", "ssh_known_hosts", "settings.json", "skills", "workspace"}
UNTERWEGS = {"__pycache__", ".git", ".venv", "node_modules", ".entwurf"}
GEPACKT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp3", ".ogg", ".m4a", ".mp4", ".webm", ".mov", ".zip", ".gz", ".7z", ".pdf", ".docx", ".xlsx", ".pptx", ".apk", ".onnx"}
GRENZE = 200 * 2**20              # größere einzelne Dateien aus dem Arbeitsordner bleiben draußen
# Nur das übernimmt Flexano aus einer fremden Sicherung. Alles andere (Zugriff, Kanäle, Anbieter, Apps, Update-Quelle …) bleibt, wie es hier ist
FREMD_OK = ("general", "regler", "models", "boost", "learning", "agents", "nightshift", "chat", "appearance", "calendar", "faehigkeiten", "memory", "voice", "media",
            "extras", "push", "show", "ask", "helper", "plan", "assistent", "setup")
IMMER_BEHALTEN = ("server", "handy.geraete", "tools.workdir", "models.local_only")  # gehört zu diesem PC


# ------------------------------------------------------------------ Was hinein kommt
def _dateien(wurzel: Path, vorne: str, eigene: bool = False):
    """eigene=True: deine Dateien im Arbeitsordner – da heißt „sessions.py“ nicht „geheim“."""
    for ordner, unter, namen in os.walk(wurzel):  # Verknüpfungen (eigene Projektordner) werden nicht verfolgt
        unter[:] = sorted(u for u in unter if u not in UNTERWEGS and (eigene or not GEHEIM.search(u)))
        for n in sorted(namen):
            p = Path(ordner) / n
            if (eigene or not GEHEIM.search(n)) and p.is_file() and not p.is_symlink():
                yield p, f"{vorne}/{p.relative_to(wurzel).as_posix()}"


def inhalt(dateien: bool = True):
    """(Datei, Name in der Sicherung) – alles außer Datenbank und Einstellungen, die kommen bereinigt dazu."""
    for p in sorted(DATA.iterdir()):
        if p.name in OHNE or GEHEIM.search(p.name) or p.is_symlink():
            continue
        if p.name == "voice_id":
            yield from ((f, f"data/voice_id/{f.name}") for f in sorted(p.glob("*.json")))
        elif p.is_dir():
            yield from _dateien(p, f"data/{p.name}")
        elif p.is_file():
            yield p, f"data/{p.name}"
    if SKILLS_DIR.is_dir():
        yield from _dateien(SKILLS_DIR, "skills")
    werk = Path(settings.get("tools.workdir") or DATA / "workspace")
    if dateien and werk.is_dir() and DATA.resolve() in werk.resolve().parents:  # ein eigener Arbeitsordner irgendwo auf dem PC gehört nicht hinein
        yield from _dateien(werk, "arbeitsordner", eigene=True)


def _einstellungen() -> bytes:
    """Einstellungen ohne Passwort und gekoppelte Geräte."""
    d = json.loads(json.dumps(settings.data, default=str))
    (d.get("server") or {}).pop("password", None)
    (d.get("handy") or {}).pop("geraete", None)
    return schutz.scrub(json.dumps(d, ensure_ascii=False, indent=1)).encode()


def _datenbank(ziel: Path) -> dict:
    """Datenbank sauber kopieren, auch während Flexano hineinschreibt. Gibt zurück, was drin ist."""
    quelle = sqlite3.connect(f"file:{store.DB_FILE}?mode=ro", uri=True)
    neu = sqlite3.connect(ziel)
    try:
        quelle.backup(neu)
        neu.execute("PRAGMA journal_mode=DELETE")
        return _zahlen(neu)
    finally:
        neu.close()
        quelle.close()


def _zahlen(db: sqlite3.Connection) -> dict:
    out = {}
    for name, sql in (("gespraeche", "SELECT COUNT(*) FROM sessions WHERE source!='subagent'"), ("nachrichten", "SELECT COUNT(*) FROM messages"), ("termine", "SELECT COUNT(*) FROM events"),
                      ("zeitplaene", "SELECT COUNT(*) FROM jobs"), ("aufgaben", "SELECT COUNT(*) FROM todos")):
        try:
            out[name] = db.execute(sql).fetchone()[0]
        except sqlite3.Error:
            pass  # diese Tabelle gibt es (dort) nicht
    return out


# ------------------------------------------------------------------ Unterschrift dieses PCs
def _unterschrift(info: dict) -> str:
    try:
        key = _KEY.read_bytes()
    except OSError:
        key = secrets.token_bytes(32)
        ablage.write_text(_KEY, key.hex(), private=True)
        key = _KEY.read_bytes()
    text = json.dumps({k: v for k, v in info.items() if k != "unterschrift"}, sort_keys=True, ensure_ascii=False)
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ Erstellen
def erstellen(ziel, dateien: bool = True) -> dict:
    """Sicherung nach `ziel` schreiben. Gibt zurück: {"dateien": Anzahl, "groesse": Bytes, "ausgelassen": [(Name, Grund)], …}"""
    ziel = Path(ziel)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    geheim = [w.encode() for _n, w in schutz._known_secrets()]
    info: dict = {"art": "flexano-sicherung", "version": __version__, "ts": time.time(), "rechner": platform.node(), "inhalt": {}, "zahlen": {}}
    ausgelassen, summen, halb = [], info["inhalt"], ziel.with_name(ziel.name + ".teil")
    try:
        with tempfile.TemporaryDirectory(prefix="flexano-sicherung-") as tmp, zipfile.ZipFile(halb, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            def rein(name: str, daten: bytes) -> None:
                summen[name] = hashlib.sha256(daten).hexdigest()
                z.writestr(name, daten, zipfile.ZIP_STORED if PurePosixPath(name).suffix.lower() in GEPACKT else zipfile.ZIP_DEFLATED)
            if store.DB_FILE.exists():
                db = Path(tmp) / "flexano.db"
                from . import notizen
                info["zahlen"] = {**_datenbank(db), "notizen": len(notizen.all_notes())}
                summen["data/flexano.db"] = _summe(db)
                z.write(db, "data/flexano.db")
            rein("data/settings.json", _einstellungen())
            for p, name in inhalt(dateien):
                if ZUGANG.search(p.name):
                    ausgelassen.append((name, _t("Zugangsdaten")))
                    continue
                try:
                    groesse = p.stat().st_size
                    if groesse > GRENZE:
                        ausgelassen.append((name, _t("sehr groß ({mb} MB)", mb=groesse // 2**20)))
                        continue
                    daten = p.read_bytes()
                except OSError as e:  # gerade gelöscht oder nicht lesbar
                    ausgelassen.append((name, str(e.strerror or e)))
                    continue
                if any(w in daten for w in geheim):  # zweites Netz: Kein bekannter Schlüssel verlässt den PC, egal in welcher Datei er steht
                    ausgelassen.append((name, _t("enthält einen deiner Schlüssel")))
                    continue
                rein(name, daten)
            info["ausgelassen"] = [n for n, _g in ausgelassen][:200]
            info["unterschrift"] = _unterschrift(info)
            z.writestr(KENNUNG, json.dumps(info, ensure_ascii=False, indent=1))
        osapi.chmod_private(halb)
        ablage._patiently(os.replace, halb, ziel)  # unter Windows hält der Virenscanner neue Dateien kurz fest
    finally:
        halb.unlink(missing_ok=True)
    return {"pfad": str(ziel), "dateien": len(summen), "groesse": ziel.stat().st_size, "ausgelassen": ausgelassen, "zahlen": info["zahlen"], "ts": info["ts"]}


def _summe(p: Path) -> str:
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if sys.version_info >= (3, 11) else hashlib.sha256(f.read()).hexdigest()


def dateiname(vorne: str = "Flexano-Sicherung") -> str:
    return f"{vorne}-{time.strftime('%Y-%m-%d_%H%M%S')}.zip"


# ------------------------------------------------------------------ Lesen (auch Sicherungen aus älteren Versionen)
class _Paket:
    """Eine Sicherung lesen: ZIP (jetzt und früher aus dem Dashboard) oder .tar.gz (früher `flexano backup`)."""

    def __init__(self, pfad):
        self.pfad = Path(pfad)
        try:
            if zipfile.is_zipfile(self.pfad):
                self.z, self.t = zipfile.ZipFile(self.pfad), None
                roh = {i.filename: i for i in self.z.infolist() if not i.is_dir()}
            else:
                self.z, self.t = None, tarfile.open(self.pfad)
                roh = {m.name: m for m in self.t.getmembers() if m.isfile()}
        except (OSError, zipfile.BadZipFile, tarfile.TarError) as e:
            raise Eingabefehler(_t("Das ist keine lesbare Sicherung von Flexano.")) from e
        self.namen = {}
        for name, m in roh.items():
            neu = re.sub(r"^\.flexano/", "data/", name)
            neu = re.sub(r"^data/(skills)/", r"\1/", re.sub(r"^data/workspace/", "arbeitsordner/", neu))
            teile = PurePosixPath(neu.replace("\\", "/")).parts
            # Nur bekannte Orte, kein „..“, keine Laufwerke, keine Namen, die Windows stillschweigend kürzt („settings.json.“)
            if len(teile) > 1 and teile[0] in ("data", "skills", "arbeitsordner") and not any(t == ".." or ":" in t or t != t.rstrip(". ") for t in teile):
                self.namen["/".join(teile)] = m
        self.groesse = sum(getattr(m, "file_size", 0) or getattr(m, "size", 0) for m in self.namen.values())
        try:
            self.info = json.loads(self.z.read(KENNUNG)) if self.z and KENNUNG in roh else {}
        except (ValueError, KeyError):
            self.info = {}
        if "data/settings.json" not in self.namen and "data/flexano.db" not in self.namen:
            self.zu()
            raise Eingabefehler(_t("Das ist keine lesbare Sicherung von Flexano."))

    def lesen(self, name: str) -> bytes:
        m = self.namen[name]
        return self.z.read(m) if self.z else self.t.extractfile(m).read()

    def nach(self, name: str, ziel: Path) -> None:
        m = self.namen[name]
        with (self.z.open(m) if self.z else self.t.extractfile(m)) as q, ziel.open("wb") as f:
            shutil.copyfileobj(q, f, 1 << 20)

    def eigene(self) -> bool:
        """Von diesem PC geschrieben und seitdem unverändert?"""
        soll = self.info.get("inhalt")
        if not self.z or not isinstance(soll, dict) or not hmac.compare_digest(str(self.info.get("unterschrift") or ""), _unterschrift(self.info)):
            return False
        return all(soll.get(n) == hashlib.sha256(self.lesen(n)).hexdigest() for n in self.namen)

    def zu(self) -> None:
        (self.z or self.t).close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.zu()


def ansehen(pfad) -> dict:
    """Was steckt in dieser Sicherung?"""
    with _Paket(pfad) as p:
        ts = p.info.get("ts") or Path(pfad).stat().st_mtime
        return {"ts": ts, "version": p.info.get("version", ""), "rechner": p.info.get("rechner", ""), "zahlen": p.info.get("zahlen") or {}, "dateien": len(p.namen),
                "groesse": Path(pfad).stat().st_size, "eigene": p.eigene(), "ausgelassen": p.info.get("ausgelassen") or []}


# ------------------------------------------------------------------ Einspielen
def _setze(ziel: dict, weg: str, quelle: dict) -> None:
    """Wert an der Stelle „a.b“ aus `quelle` übernehmen (gibt es ihn dort nicht, fällt er auch hier weg)."""
    *vorne, letzter = weg.split(".")
    q, z = quelle, ziel
    for t in vorne:
        q, z = (q.get(t) or {}) if isinstance(q, dict) else {}, z.setdefault(t, {})
    if isinstance(q, dict) and letzter in q:
        z[letzter] = q[letzter]
    else:
        z.pop(letzter, None)


def einspielen(pfad, vorher_sichern: bool = True) -> dict:
    """Sicherung zurückspielen. Danach muss Flexano neu starten. Dateien, die es nur hier gibt, bleiben liegen."""
    with _Paket(pfad) as p, tempfile.TemporaryDirectory(prefix="flexano-einspielen-") as tmp:
        if p.groesse * 1.2 + 300 * 2**20 > shutil.disk_usage(DATA).free:
            raise Eingabefehler(_t("Für diese Sicherung ist zu wenig Platz auf der Festplatte ({mb} MB nötig).", mb=p.groesse // 2**20))
        eigene = p.eigene()
        neue_db = None
        if "data/flexano.db" in p.namen:  # erst prüfen, dann irgendetwas ändern
            neue_db = Path(tmp) / "flexano.db"
            p.nach("data/flexano.db", neue_db)
            try:
                with closing(sqlite3.connect(neue_db)) as c:  # sonst bliebe die Datei offen, und Windows könnte sie nicht wegräumen
                    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise sqlite3.DatabaseError("integrity")
                    c.execute("SELECT COUNT(*) FROM sessions").fetchone()
            except sqlite3.Error as e:
                raise Eingabefehler(_t("Die Datenbank in dieser Sicherung ist beschädigt.")) from e
        neu = None
        if "data/settings.json" in p.namen:
            try:
                neu = json.loads(p.lesen("data/settings.json"))
                if not isinstance(neu, dict):
                    raise ValueError
            except ValueError as e:
                raise Eingabefehler(_t("Die Einstellungen in dieser Sicherung sind beschädigt.")) from e
        vorher = ""
        if vorher_sichern:
            platz = ablage.freier_platz(ORT, dateiname("vor-dem-Einspielen"))  # nie die Sicherung überschreiben, die gerade eingespielt wird
            try:
                vorher = erstellen(platz)["pfad"]
            except BaseException:
                platz.unlink(missing_ok=True)
                raise
        werk, wartet, n = Path(settings.get("tools.workdir") or DATA / "workspace"), set(), 0
        for name in p.namen:
            teile = PurePosixPath(name).parts
            klein = [t.lower() for t in teile]  # Windows und macOS unterscheiden Groß und Klein nicht
            if teile[0] == "arbeitsordner":
                gesperrt = bool(ZUGANG.search(teile[-1]))
            else:
                gesperrt = any(GEHEIM.search(t) for t in teile[1:]) or (teile[0] == "data" and klein[1] in OHNE)
            if gesperrt:
                continue
            ziel = {"data": DATA, "skills": SKILLS_DIR, "arbeitsordner": werk}[teile[0]].joinpath(*teile[1:])
            if klein[:2] == ["data", "extensions"] and len(teile) > 3:
                if (DATA / "extensions" / teile[2]).is_symlink():
                    continue  # dort hängt inzwischen dein eigener Projektordner
                if not eigene and teile[2] not in wartet:
                    wartet.add(teile[2])
                    (DATA / "extensions" / teile[2]).mkdir(parents=True, exist_ok=True)
                    (DATA / "extensions" / teile[2] / ".wartet").touch()
            if not eigene and klein[:2] == ["data", "plugins"] and not klein[-1].endswith(".pending"):
                ziel, _ = ziel.with_name(ziel.name + ".pending"), wartet.add(ziel.stem)
            ziel.parent.mkdir(parents=True, exist_ok=True)
            p.nach(name, ziel)
            n += 1
        if neu is not None:
            if not eigene:
                neu = {**settings.data, **{k: neu[k] for k in FREMD_OK if isinstance(neu.get(k), dict)}}
            for weg in IMMER_BEHALTEN:
                _setze(neu, weg, settings.data)
            settings.replace_all(json.loads(json.dumps(neu, default=str)))
        if neue_db:
            quelle = sqlite3.connect(neue_db)
            try:
                with store._db_lock:
                    quelle.backup(store._db)
            finally:
                quelle.close()
    store.log("Sicherung eingespielt: " + Path(pfad).name)
    return {"ok": True, "dateien": n, "vorher": vorher, "eigene": eigene, "wartet": sorted(wartet)}


# ------------------------------------------------------------------ Von selbst, einmal in der Woche
def liste() -> list[dict]:
    if not ORT.is_dir():
        return []
    return [{"name": f.name, "ts": f.stat().st_mtime, "groesse": f.stat().st_size, "automatisch": f.name.startswith("auto-")}
            for f in sorted(ORT.glob("*.zip"), key=lambda f: -f.stat().st_mtime)]


def pfad(name: str) -> Path:
    p = ORT / Path(name).name
    if p.suffix != ".zip" or not p.is_file():
        raise Eingabefehler(_t("Diese Sicherung gibt es nicht (mehr)."))
    return p


def faellig() -> bool:
    tage = {"täglich": 1, "wöchentlich": 7}.get(settings.get("backup.auto", "wöchentlich"), 0)
    letzte = max((x["ts"] for x in liste() if x["automatisch"]), default=0)
    return bool(tage) and time.time() - letzte > tage * 86400 - 3600


def automatisch() -> dict | None:
    """Sichern, wenn es wieder so weit ist. Die letzten vier bleiben, ältere automatische gehen weg."""
    if not faellig():
        return None
    ORT.mkdir(parents=True, exist_ok=True)
    platz = store.DB_FILE.stat().st_size * 2 + 200 * 2**20
    if shutil.disk_usage(ORT).free < platz:
        store.log("Automatische Sicherung ausgelassen: zu wenig Platz auf der Festplatte", "warn")
        return None
    r = erstellen(ORT / dateiname("auto"), dateien=False)
    for x in [x for x in liste() if x["automatisch"]][BEHALTEN:]:
        try:
            (ORT / x["name"]).unlink()
        except OSError:
            swallowed()
    store.log(f"Automatische Sicherung erstellt ({r['groesse'] // 1024} KB)")
    return r
