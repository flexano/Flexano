"""Dateien aufräumen: verschieben, kopieren, umbenennen, in den Papierkorb legen, Ordner anlegen – viele auf einmal.

Worauf es ankommt:
• Erst wird alles durchgerechnet, ohne etwas anzufassen. Genau dieser Plan steht in der Rückfrage, und genau er wird ausgeführt.
• Es wird nie etwas überschrieben: Gibt es den Namen schon, kommt eine Nummer dazu. „Löschen“ heißt immer Papierkorb.
• Jeder Durchgang lässt sich als Ganzes rückgängig machen.
• Schlüssel, Standardordner, das System und Flexanos eigene Daten bleiben, wo sie sind.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from . import ablage, dateien, papierkorb, schutz
from .config import DATA, WORKSPACE, settings
from .dateien import GehtNicht, groesse
from .fehler import swallowed
from .i18n import t as _t

ORT = DATA / "aufgeraeumt"
BEHALTEN = 40        # so viele Durchgänge lassen sich rückgängig machen
HOECHSTENS = 5000    # Schritte auf einmal
ZEIGEN = 400         # so viele Namen stehen höchstens einzeln in der Rückfrage

ARTEN = {"move": ("move", "mv", "verschieben", "verschiebe"), "copy": ("copy", "cp", "kopieren", "kopiere"), "rename": ("rename", "ren", "umbenennen"),
         "trash": ("trash", "delete", "remove", "rm", "löschen", "papierkorb"), "mkdir": ("mkdir", "create", "folder", "ordner", "anlegen")}
_ART = {w: k for k, ws in ARTEN.items() for w in ws}

TYPEN = {
    "Bilder": "jpg jpeg png gif webp bmp tif tiff heic heif avif svg ico raw cr2 cr3 nef arw dng psd xcf",
    "Videos": "mp4 mkv mov avi webm m4v mpg mpeg wmv flv 3gp ts",
    "Musik": "mp3 flac wav ogg opus m4a aac wma mid midi",
    "Dokumente": "pdf doc docx odt rtf txt md epub mobi pages tex eml msg xps djvu",
    "Tabellen": "xls xlsx ods csv tsv numbers",
    "Präsentationen": "ppt pptx odp key",
    "Archive": "zip rar 7z tar gz bz2 xz tgz tbz2 txz zst",
    "Programme": "exe msi deb rpm appimage dmg pkg apk flatpakref snap jar run",
    "Abbilder": "iso img vmdk vdi qcow2",
    "3D-Modelle": "stl 3mf obj glb gltf step stp ply fbx blend gcode",
    "Code": "py js jsx tsx html htm css json yaml yml xml sh bat ps1 c h cpp java kt go rs rb php sql ipynb toml ini",
    "Schriften": "ttf otf woff woff2",
}
_TYP = {e: k for k, v in TYPEN.items() for e in v.split()}
_HALB = (".part", ".crdownload", ".partial", ".download", ".tmp", ".opdownload")  # wird gerade noch heruntergeladen
_PLATZ = re.compile(r"\{(\w+)\}")
_WORT = {"jahr": "jahr", "year": "jahr", "monat": "monat", "month": "monat", "tag": "tag", "day": "tag", "typ": "typ", "type": "typ", "art": "typ",
         "endung": "endung", "ext": "endung", "name": "name", "stem": "name", "nr": "nr", "n": "nr", "nummer": "nr"}


@dataclass
class Schritt:
    art: str
    von: Path | None = None
    nach: Path | None = None
    ordner: bool = False
    bytes: int = 0
    dateien: int = 1


@dataclass
class Plan:
    schritte: list[Schritt] = field(default_factory=list)
    neue: list[Path] = field(default_factory=list)      # Ordner, die dafür angelegt werden
    hinweise: list[str] = field(default_factory=list)

    def pfade(self) -> list[Path]:
        return [p for s in self.schritte for p in (s.von, s.nach) if p] + self.neue


# ------------------------------------------------------------------ Pfade
def _ort(p: str) -> Path:
    """Vollständiger Pfad. Eine Verknüpfung bleibt sie selbst – verschoben wird sie, nicht das, worauf sie zeigt."""
    p = os.path.expanduser(str(p).strip())
    if not os.path.isabs(p):
        p = os.path.join(str(settings.get("tools.workdir")), p)
    q = Path(os.path.abspath(p))
    return q.parent.resolve() / q.name if q.name else q


def _da(p: Path) -> bool:
    return os.path.lexists(p)


def _kurz(p: Path) -> str:
    try:
        return "~/" + p.relative_to(Path.home()).as_posix() if p != Path.home() else "~"
    except ValueError:
        return str(p)


def _standard() -> set[Path]:
    """Schreibtisch, Downloads, Bilder … – die gehören dem System und bleiben, wo sie sind."""
    h = Path.home()
    out = {h / n for n in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "Movies", "Templates", "Public", "Library", "Applications", "AppData", "OneDrive")}
    try:
        for m in re.finditer(r'^XDG_\w+_DIR="\$HOME/?([^"]*)"', (h / ".config" / "user-dirs.dirs").read_text("utf-8"), re.M):
            out.add(h / m[1])
    except OSError:
        pass
    return {p.resolve() for p in out}


def _oberhalb(p: Path, q: Path) -> bool:
    return p == q or p in q.parents


_WINDOWS = {"windows", "program files", "program files (x86)", "programdata", "users", "recovery", "boot", "system volume information"}


def _tabu(p: Path, weg: bool, standard: set[Path]) -> str:
    """Darf dieser Ort angefasst werden? weg = er soll danach nicht mehr dort sein. '' = ja."""
    if schutz.private_path(p) or schutz.private_path(p.resolve()) or p.name.lower() in (".ssh", ".gnupg", ".aws"):
        return f"{_kurz(p)} ist geschützt (Schlüssel, Tresor, Anmeldungen)."
    if p == Path(p.anchor) or os.path.ismount(p) or (p.parent == Path(p.anchor) and (os.name != "nt" or p.name.lower() in _WINDOWS)):
        return f"{p} gehört zum System."
    d, code = DATA.resolve(), Path(__file__).resolve().parent
    if _oberhalb(p, Path.home().resolve()) or _oberhalb(p, d) or weg and (_oberhalb(p, code) or code in p.parents):
        return f"{_kurz(p)} ist zu groß gefasst: Darin liegen dein ganzer persönlicher Ordner oder Flexano selbst. Nimm einzelne Dateien oder Unterordner."
    if weg and _oberhalb(p, Path(settings.get("tools.workdir")).resolve()):
        return f"{_kurz(p)} ist Flexanos Arbeitsordner."
    if weg and d in p.parents and not _oberhalb(WORKSPACE.resolve(), p):
        return f"{_kurz(p)} gehört zu Flexanos eigenen Daten. Kopieren geht, wegnehmen nicht."
    if weg and p in standard:
        return f"{_kurz(p)} ist ein Standardordner. Der Inhalt lässt sich aufräumen, der Ordner selbst bleibt."
    if weg and p.parent == Path.home().resolve() and p.name.startswith(".") and p.is_dir() and not p.is_symlink():
        return f"{_kurz(p)} enthält Einstellungen von Programmen und bleibt, wo er ist."
    return ""


def _ziel_tabu(p: Path) -> str:
    if schutz.private_path(p) or schutz.private_path(p.resolve()):
        return f"{_kurz(p)} ist geschützt."
    if DATA.resolve() in p.parents and not _oberhalb(WORKSPACE.resolve(), p):
        return f"{_kurz(p)} gehört zu Flexanos eigenen Daten – dorthin lässt sich nichts legen."
    from .projekte import guard_write
    return guard_write(p)


# ------------------------------------------------------------------ Muster wie *.pdf oder Bilder/**/*.{jpg,png}
def _klammern(s: str) -> list[str]:
    m = re.search(r"\{([^{}]*,[^{}]*)\}", s)
    return [x for teil in m[1].split(",") for x in _klammern(s[:m.start()] + teil.strip() + s[m.end():])] if m else [s]


def _regel(muster: str) -> re.Pattern:
    out, i = "", 0
    while i < len(muster):
        c = muster[i]
        if muster.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
            continue
        if muster.startswith("**", i):
            out, i = out + ".*", i + 2
            continue
        if c == "[" and (e := muster.find("]", i + 2)) > 0:
            out, i = out + "[" + re.sub(r"^!", "^", muster[i + 1:e]).replace("\\", "\\\\") + "]", e + 1
            continue
        out, i = out + ("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)), i + 1
    return re.compile(out, re.I)


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _natuerlich(p: Path) -> list:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", _nfc(p.name).casefold()) if x]


def finde(muster: str, ende: float) -> list[Path]:
    """Alles, was zu einem Muster passt: Dateien, mit / am Ende Ordner. Verstecktes und halbe Downloads bleiben außen vor."""
    nur_ordner = muster.endswith(("/", os.sep))
    roh = os.path.expanduser(muster.strip()).replace("\\", "/") if os.sep == "\\" else os.path.expanduser(muster.strip())
    teile = [t for t in roh.split("/") if t not in ("", ".")]
    n = next(i for i, t in enumerate(teile) if re.search(r"[*?\[]", t))
    basis = _ort(("/" if roh.startswith("/") else "") + "/".join(teile[:n]) or ".")
    if not basis.is_dir():
        raise GehtNicht(dateien.fehlt(basis))
    rest = _nfc("/".join(teile[n:]))
    regel, tief, versteckt = _regel(rest), 99 if "**" in rest else rest.count("/"), any(t.startswith(".") for t in teile[n:])
    out: list[Path] = []
    for wurzel, dirs, files in os.walk(basis):
        rel = Path(wurzel).relative_to(basis)
        if not versteckt:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in dirs if nur_ordner else files:
            if (name.startswith(".") and not versteckt) or name.lower().endswith(_HALB) or (name.startswith("~$")):
                continue
            if regel.fullmatch(_nfc((rel / name).as_posix())):
                out.append(Path(wurzel) / name)
        if len(rel.parts) >= tief:
            dirs[:] = []
        if len(out) > HOECHSTENS or time.monotonic() > ende:
            raise GehtNicht(f"Zu „{muster}“ passt zu viel (mehr als {HOECHSTENS} Dateien) oder die Suche dauert zu lange. Grenze es ein.")
    return sorted(out, key=_natuerlich)


# ------------------------------------------------------------------ Platzhalter im Ziel: {jahr} {monat} {tag} {typ} {endung} {name} {nr}
def _datum(p: Path) -> time.struct_time:
    """Bei Fotos der Tag der Aufnahme, sonst die letzte Änderung."""
    if p.suffix.lower() in (".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".webp", ".png"):
        try:
            from PIL import Image
            with Image.open(p) as im:
                ex = im.getexif()
                roh = ex.get_ifd(0x8769).get(36867) or ex.get(306)
            if roh:
                return time.strptime(str(roh)[:10].replace("-", ":"), "%Y:%m:%d")
        except Exception:
            pass
    return time.localtime(p.lstat().st_mtime)


def typ(p: Path) -> str:
    return _t(_TYP.get(p.suffix.lower().lstrip("."), "Sonstiges"))


def _einsetzen(ziel: str, p: Path, nr: int, breite: int) -> str:
    wann = None

    def wert(m: re.Match) -> str:
        nonlocal wann
        w = _WORT.get(m[1].lower())
        if not w:
            raise GehtNicht(f"Den Platzhalter {{{m[1]}}} gibt es nicht. Möglich: {{jahr}} {{monat}} {{tag}} {{typ}} {{endung}} {{name}} {{nr}}.")
        if w in ("jahr", "monat", "tag"):
            wann = wann or _datum(p)
            return time.strftime({"jahr": "%Y", "monat": "%m", "tag": "%d"}[w], wann)
        return {"typ": lambda: typ(p), "endung": lambda: p.suffix.lower().lstrip(".") or _t("ohne Endung"), "name": lambda: p.stem, "nr": lambda: str(nr).zfill(breite)}[w]()
    return _PLATZ.sub(wert, ziel)


def _mit_endung(name: str, p: Path, ordner: bool) -> str:
    """„Rechnung“ statt „Rechnung.pdf“ gesagt? Die Endung bleibt."""
    return name if ordner or not p.suffix or re.search(r"\.(?=\w*[A-Za-z])\w{1,10}$", name) else name + p.suffix


# ------------------------------------------------------------------ Planen
class _Welt:
    """Wie es nach den bisherigen Schritten aussähe – ohne dass etwas davon schon passiert ist."""

    def __init__(self):
        self.neu: dict[Path, bool] = {}   # Pfad → Ordner?
        self.fort: set[Path] = set()

    def da(self, p: Path) -> bool:
        return p in self.neu or (_da(p) and not any(q in self.fort for q in (p, *p.parents)))

    def ordner(self, p: Path) -> bool:
        return self.neu[p] if p in self.neu else (p.is_dir() and self.da(p))

    def weg(self, p: Path):
        self.neu.pop(p, None)
        self.fort.add(p)

    def hin(self, p: Path, ordner: bool):
        self.neu[p] = ordner
        self.fort.discard(p)

    def frei(self, p: Path) -> Path:
        n, stamm, endung = 2, p.stem, p.suffix
        q = p
        while self.da(q):
            q = p.with_name(f"{stamm} ({n}){endung}")
            n += 1
        return q


def _inhalt(p: Path, neu: Path, ende: float) -> tuple[int, int]:
    """(Dateien, Bytes) eines Ordners. Liegt Geschütztes darin, das am neuen Platz nicht mehr geschützt wäre, geht es nicht."""
    n = menge = 0
    for wurzel, dirs, files in os.walk(p):
        for name in (*files, *(d for d in dirs if d.startswith("."))):
            q = Path(wurzel) / name
            if schutz.private_path(q) and not schutz.private_path(neu / q.relative_to(p)):
                raise GehtNicht(f"In {_kurz(p)} liegt Geschütztes ({_kurz(q)}). Nimm die anderen Dateien einzeln.")
        for name in files:
            try:
                menge += os.lstat(os.path.join(wurzel, name)).st_size
            except OSError:
                continue
            n += 1
        if time.monotonic() > ende:
            raise GehtNicht(f"{_kurz(p)} ist zu groß, um ihn vorher durchzusehen. Nimm kleinere Ordner.")
    return n, menge


def _liste(v) -> list[str]:
    return [str(x) for x in (v if isinstance(v, list) else [v]) if str(x or "").strip()]


def planen(ops) -> Plan:
    """Rechnet alle Schritte durch, ohne etwas zu verändern."""
    if isinstance(ops, str):
        from .providers import repair_json
        ops = repair_json(ops)
    ops = [ops] if isinstance(ops, dict) else ops
    if not isinstance(ops, list) or not ops or not all(isinstance(o, dict) for o in ops):
        raise GehtNicht('ops ist eine Liste von Schritten, z. B. [{"do": "move", "from": "~/Downloads/*.pdf", "to": "~/Dokumente/"}].')
    plan, welt, standard, ende = Plan(), _Welt(), _standard(), time.monotonic() + 40

    def anlegen(d: Path):
        fehlend = []
        while not welt.da(d):
            fehlend.append(d)
            d = d.parent
        if not welt.ordner(d):
            raise GehtNicht(f"{_kurz(d)} ist kein Ordner.")
        for x in reversed(fehlend):
            if msg := _ziel_tabu(x):
                raise GehtNicht(msg)
            welt.hin(x, True)
            plan.neue.append(x)

    for nr, o in enumerate(ops, 1):
        art = _ART.get(str(o.get("do") or o.get("action") or o.get("op") or "").strip().lower())
        von = _liste(next((o[k] for k in ("from", "source", "src", "path", "file", "files") if o.get(k)), None))
        nach = str(next((o[k] for k in ("to", "target", "dest", "destination", "dst", "name") if o.get(k)), "") or "").strip()
        if not art:
            raise GehtNicht(f"Schritt {nr}: do muss move, copy, rename, trash oder mkdir sein.")
        if art == "mkdir":
            for x in von or _liste(nach):
                d = _ort(x)
                if welt.da(d):
                    plan.hinweise.append(f"Den Ordner {_kurz(d)} gibt es schon.")
                else:
                    anlegen(d)
            continue
        if not von:
            raise GehtNicht(f"Schritt {nr}: from fehlt (welche Datei?).")
        if art != "trash" and not nach:
            raise GehtNicht(f"Schritt {nr}: to fehlt ({'wie soll sie heißen' if art == 'rename' else 'wohin'}?).")
        if art == "rename" and re.search(r"[\\/]", nach):
            neu_ort = _ort(nach)
            if len(von) == 1 and neu_ort.parent == _ort(von[0]).parent:
                nach = neu_ort.name
            else:
                raise GehtNicht(f"Schritt {nr}: Bei rename ist to nur der neue Name. Für einen anderen Ordner nimm move.")

        # Welche Dateien?
        quellen, viele = [], len(von) > 1
        for x in von:
            einzeln = _ort(x)
            if re.search(r"[*?\[]|\{[^{}]*,[^{}]*\}", x) and not welt.da(einzeln):
                viele = True
                gefunden = []
                for m in _klammern(x):
                    gefunden += finde(m, ende) if re.search(r"[*?\[]", m) else [q] if welt.da(q := _ort(m)) else []
                gefunden = [q for q in dict.fromkeys(gefunden) if welt.da(q)]
                if not gefunden:
                    plan.hinweise.append(f"Zu „{x}“ passt nichts.")
                quellen += gefunden
            elif welt.da(einzeln):
                quellen.append(einzeln)
            else:
                raise GehtNicht(f"Schritt {nr}: " + (f"{_kurz(einzeln)} ist nach den Schritten davor nicht mehr dort." if _da(einzeln) else dateien.fehlt(einzeln)))
        quellen = list(dict.fromkeys(quellen))
        if tage := o.get("older_days"):
            grenze = time.time() - max(0, float(re.sub(r"[^\d.]", "", str(tage)) or 0)) * 86400
            quellen = [q for q in quellen if _da(q) and q.lstat().st_mtime < grenze]
            if not quellen:
                plan.hinweise.append(f"Nichts davon ist älter als {tage} Tage.")

        letzter = re.split(r"[\\/]", nach.rstrip("/\\"))[-1] if nach else ""
        je_name = any(_WORT.get(m.lower()) in ("name", "nr") for m in _PLATZ.findall(letzter)) and not nach.endswith(("/", "\\"))
        if art == "rename" and len(quellen) > 1 and not je_name:
            raise GehtNicht(f"Schritt {nr}: Mehrere Dateien brauchen verschiedene Namen – nimm {{nr}} oder {{name}} in to, z. B. „Urlaub {{nr}}“.")
        for i, q in enumerate(quellen, 1):
            ordner = welt.ordner(q) and not q.is_symlink()
            if msg := _tabu(q, art != "copy", standard):
                raise GehtNicht(f"Schritt {nr}: {msg}")
            ziel = None
            if art != "trash":
                z = _einsetzen(nach, q, i, max(2, len(str(len(quellen)))))
                if art == "rename":
                    if z in (".", ".."):
                        raise GehtNicht(f"Schritt {nr}: „{z}“ ist kein Name.")
                    ziel = q.with_name(_mit_endung(z, q, ordner))
                else:
                    zp = _ort(z)
                    hinein = z.endswith(("/", "\\")) or welt.ordner(zp) or (viele and not je_name) or (not je_name and not ordner and q.suffix and not zp.suffix)
                    ziel = zp / q.name if hinein else zp.with_name(_mit_endung(zp.name, q, ordner))
                if ziel == q:
                    if art != "copy":
                        plan.hinweise.append(f"{_kurz(q)} {'heißt schon so' if art == 'rename' else 'liegt schon dort'}.")
                        continue
                if ordner and q in ziel.parents:
                    if viele:
                        continue
                    raise GehtNicht(f"Schritt {nr}: {_kurz(q)} kann nicht in sich selbst liegen.")
                if msg := _ziel_tabu(ziel):
                    raise GehtNicht(f"Schritt {nr}: {msg}")
                anlegen(ziel.parent)
                gleich = welt.da(ziel) and _da(ziel) and _da(q) and ziel.name.lower() == q.name.lower() and ziel.parent == q.parent and os.path.samefile(ziel, q)
                ziel = ziel if gleich and art != "copy" else welt.frei(ziel)  # nur Groß/klein geändert, auf Windows und Mac dieselbe Datei
            s = Schritt(art, q, ziel, ordner)
            if _da(q):
                if ordner:
                    s.dateien, s.bytes = _inhalt(q, ziel or papierkorb.ORT / "x" / q.name, ende)
                else:
                    s.bytes = q.lstat().st_size
            plan.schritte.append(s)
            if art != "copy":
                welt.weg(q)
            if ziel:
                welt.hin(ziel, ordner)
            if len(plan.schritte) > HOECHSTENS:
                raise GehtNicht(f"Das sind mehr als {HOECHSTENS} Schritte – bitte aufteilen.")
    return plan


# ------------------------------------------------------------------ Der gezeigte Plan ist der ausgeführte
_PLAENE: OrderedDict[str, Plan] = OrderedDict()


def _schluessel(args: dict) -> str:
    return hashlib.sha256(json.dumps(args.get("ops"), sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def vorbereiten(args: dict) -> Plan:
    k = _schluessel(args)
    plan = _PLAENE[k] = planen(args.get("ops"))
    _PLAENE.move_to_end(k)
    while len(_PLAENE) > 50:
        _PLAENE.popitem(last=False)
    return plan


def vorbereitet(args: dict, weg: bool = False) -> Plan | None:
    k = _schluessel(args)
    return _PLAENE.pop(k, None) if weg else _PLAENE.get(k)


def loescht(ops) -> bool:
    if isinstance(ops, str):
        from .providers import repair_json
        ops = repair_json(ops)
    return any(isinstance(o, dict) and _ART.get(str(o.get("do") or o.get("action") or o.get("op") or "").strip().lower()) == "trash" for o in (ops if isinstance(ops, list) else [ops]))


# ------------------------------------------------------------------ Zeigen
def _kopf(art: str) -> str:
    return {"move": _t("Verschieben"), "copy": _t("Kopieren"), "rename": _t("Umbenennen"), "trash": _t("In den Papierkorb")}[art]


def zusammenfassung(plan: Plan) -> str:
    n = {a: sum(s.art == a for s in plan.schritte) for a in ("move", "copy", "rename", "trash")}
    teile = [_t("{n} verschieben", n=n["move"]) if n["move"] else "", _t("{n} kopieren", n=n["copy"]) if n["copy"] else "", _t("{n} umbenennen", n=n["rename"]) if n["rename"] else "",
             _t("{n} in den Papierkorb", n=n["trash"]) if n["trash"] else "", _t("{n} Ordner anlegen", n=len(plan.neue)) if plan.neue else ""]
    return " · ".join(t for t in teile if t)


def beschreibe(plan: Plan) -> str:
    """Für die Rückfrage: jeder Name, nach Ordnern zusammengefasst."""
    zeigen = schutz.sichtbar
    out, gezeigt = [_t("Dateien aufräumen:") + " " + zusammenfassung(plan)], 0
    gruppen: OrderedDict[tuple, list[Schritt]] = OrderedDict()
    for s in plan.schritte:
        gruppen.setdefault((s.art, s.von.parent, s.nach.parent if s.nach else None), []).append(s)

    def was(s: Schritt) -> str:
        return zeigen(s.von.name, 300) + (" (" + _t("Ordner mit {n} Dateien, {groesse}", n=s.dateien, groesse=groesse(s.bytes)) + ")" if s.ordner else "")
    for (art, a, b), ss in gruppen.items():
        ziel = "" if b is None or art == "rename" else f" → {zeigen(_kurz(b), 600)}"
        out.append(f"\n{_kopf(art)}: {zeigen(_kurz(a), 600)}{ziel}")
        for s in ss[:max(0, ZEIGEN - gezeigt)]:
            out.append(f"  • {was(s)}" + (f" → {zeigen(s.nach.name, 300)}" if s.nach and s.nach.name != s.von.name else ""))
        if len(ss) > ZEIGEN - gezeigt:
            out.append("  • " + _t("… und {n} weitere aus diesem Ordner", n=len(ss) - max(0, ZEIGEN - gezeigt)))
        gezeigt += len(ss)
    if plan.neue:
        out.append("\n" + _t("Neue Ordner:"))
        out += [f"  • {zeigen(_kurz(d), 600)}" for d in plan.neue[:60]] + (["  • …"] if len(plan.neue) > 60 else [])
    if any(s.art == "trash" for s in plan.schritte):
        out.append("\n" + _t("Aus dem Papierkorb lässt sich {tage} Tage lang alles zurückholen.", tage=papierkorb.TAGE))
    return "\n".join(out)


# ------------------------------------------------------------------ Ausführen
def _bewegen(a: Path, b: Path):
    try:
        os.rename(a, b)
    except OSError:  # anderes Laufwerk: kopieren, dann erst weg
        shutil.move(str(a), str(b))


def _nummer(p: Path) -> Path:
    return _Welt().frei(p)


def ausfuehren(plan: Plan, stop: threading.Event | None = None) -> str:
    """Führt den Plan aus. Klappt etwas nicht, geht es mit dem Rest weiter; am Ende steht da, was war."""
    getan, fehler, anders, ordner, korb = [], [], [], [], {}
    kid = f"auf-{int(time.time()):x}{secrets.token_hex(2)}"
    abgebrochen = False

    def eltern(d: Path):
        fehlend = []
        while not d.exists():
            fehlend.append(d)
            d = d.parent
        for x in reversed(fehlend):
            x.mkdir()
            ordner.append(str(x))
    try:
        for d in plan.neue:
            try:
                eltern(d)
            except OSError as e:
                fehler.append(f"{_kurz(d)}: {e.strerror or e}")
        for s in plan.schritte:
            if stop and stop.is_set():
                abgebrochen = True
                break
            try:
                if not _da(s.von):
                    fehler.append(f"{_kurz(s.von)}: nicht mehr da")
                    continue
                eintrag = {"art": s.art, "von": str(s.von)}
                if s.art == "trash":
                    eintrag["kid"] = papierkorb.weg(s.von, "ordner" if s.ordner else "datei", sammeln=korb)
                    if len(korb) >= 200:
                        papierkorb.eintragen(korb)
                        korb.clear()
                else:
                    eltern(s.nach.parent)
                    nach = s.nach
                    if _da(nach) and not (s.art != "copy" and os.path.samefile(nach, s.von)):
                        nach = _nummer(nach)
                    if s.art == "copy":
                        if s.ordner:
                            shutil.copytree(s.von, nach, symlinks=True)
                        else:
                            shutil.copy2(s.von, nach, follow_symlinks=False)
                    else:
                        _bewegen(s.von, nach)
                    eintrag["nach"] = str(nach)
                    if s.art != "rename" and nach.name != s.von.name and s.von.name.rsplit(".", 1)[0] + " (" in nach.name:
                        anders.append(f"{s.von.name} → {nach.name}")
                getan.append(eintrag)
            except shutil.Error as e:
                fehler.append(f"{_kurz(s.von)}: {str(e)[:200]}")
            except OSError as e:
                fehler.append(f"{_kurz(s.von)}: {e.strerror or e}")
    finally:
        if korb:
            papierkorb.eintragen(korb)
        if getan or ordner:
            _merken(kid, plan, getan, ordner)
    n = {a: sum(e["art"] == a for e in getan) for a in ("move", "copy", "rename", "trash")}
    teile = [f"{n[a]} {w}" for a, w in (("move", "verschoben"), ("copy", "kopiert"), ("rename", "umbenannt"), ("trash", "in den Papierkorb gelegt")) if n[a]]
    if ordner:
        teile.append(f"{len(ordner)} Ordner angelegt")
    out = [("Abgebrochen. Bis dahin: " if abgebrochen else "Fertig: ") + (", ".join(teile) or "nichts zu tun") + "."]
    if anders:
        out.append("Den Namen gab es am Ziel schon, darum mit Nummer: " + "; ".join(anders[:12]) + (f" … und {len(anders) - 12} weitere" if len(anders) > 12 else ""))
    if fehler:
        out.append(f"Ging nicht ({len(fehler)}):\n" + "\n".join("- " + f for f in fehler[:15]) + ("\n…" if len(fehler) > 15 else ""))
    out += plan.hinweise[:12]
    if getan or ordner:
        out.append(f"Alles davon lässt sich zurücknehmen: undo mit id={kid} (oder auf der Seite „Sicherung & Papierkorb“).")
    return "\n".join(out)


# ------------------------------------------------------------------ Rückgängig
def _merken(kid: str, plan: Plan, getan: list, ordner: list) -> None:
    try:
        ORT.mkdir(parents=True, exist_ok=True)
        ablage.write_json(ORT / f"{kid}.json", {"id": kid, "ts": time.time(), "titel": zusammenfassung(plan), "getan": getan, "ordner": ordner})
        for alt in sorted(ORT.glob("auf-*.json"), key=lambda p: p.stat().st_mtime)[:-BEHALTEN]:
            alt.unlink(missing_ok=True)
    except OSError:
        swallowed()


def verlauf(n: int = BEHALTEN) -> list[dict]:
    out = []
    for p in sorted(ORT.glob("auf-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n] if ORT.is_dir() else []:
        e = ablage.read_json(p, {}, dict)
        if e.get("id"):
            orte = list(dict.fromkeys(_kurz(Path(x["von"]).parent) for x in e.get("getan") or [])) or [_kurz(Path(x)) for x in (e.get("ordner") or [])[:1]]
            out.append({"id": e["id"], "ts": e.get("ts"), "titel": e.get("titel") or "", "wo": orte[:3], "zurueck": bool(e.get("zurueck"))})
    return out


def zurueck(kid: str) -> str:
    """Nimmt einen Durchgang als Ganzes zurück, in umgekehrter Reihenfolge."""
    kid = str(kid).strip()
    datei = ORT / f"{kid}.json"
    if not re.fullmatch(r"auf-[0-9a-f]+", kid) or not datei.exists():
        return _t("Diesen Durchgang gibt es nicht mehr.")
    with ablage.lock(datei):
        e = ablage.read_json(datei, {}, dict)
        if e.get("zurueck"):
            return _t("Das wurde schon rückgängig gemacht.")
        n, fehler, kids = 0, [], []

        def holen():
            nonlocal n
            if kids:
                m, f = papierkorb.zurueck_viele(kids)
                n += m
                fehler.extend(f)
                kids.clear()
        for x in reversed(e.get("getan") or []):
            von, nach = Path(x["von"]), Path(x["nach"]) if x.get("nach") else None
            if x["art"] == "trash":
                kids.append(x["kid"])
                continue
            holen()  # die Reihenfolge zählt: Der alte Platz kann in einem Ordner liegen, der selbst verschoben wurde
            try:
                if not _da(nach):
                    fehler.append(_t("{name}: nicht mehr da", name=_kurz(nach)))
                    continue
                elif x["art"] == "copy":
                    papierkorb.weg(nach, "ordner" if nach.is_dir() else "datei")
                else:
                    von.parent.mkdir(parents=True, exist_ok=True)
                    _bewegen(nach, von if not _da(von) or os.path.samefile(von, nach) else _nummer(von))
                n += 1
            except (OSError, ValueError, shutil.Error) as err:
                fehler.append(f"{_kurz(von)}: {getattr(err, 'strerror', None) or err}")
        holen()
        for d in sorted(e.get("ordner") or [], key=len, reverse=True):
            try:
                os.rmdir(d)  # nur, wenn er leer ist
            except OSError:
                pass
        ablage.write_json(datei, {**e, "zurueck": time.time()})
    return _t("Rückgängig gemacht: {n} Dateien und Ordner sind wieder an ihrem alten Platz.", n=n) + ("\n" + _t("Ging nicht:") + "\n" + "\n".join("- " + f for f in fehler[:15]) if fehler else "")


# ------------------------------------------------------------------ Was belegt den Platz?
_UEBERSPRINGEN = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache"}


def _abdruck(p: Path, ganz: bool) -> str:
    h = hashlib.blake2b(digest_size=16)
    with open(p, "rb") as f:
        if not ganz:
            h.update(f.read(65536))
        else:
            while b := f.read(1 << 20):
                h.update(b)
    return h.hexdigest()


def bericht(basis: Path, stop: threading.Event | None = None, sekunden: float = 40) -> str:
    """Überblick über einen Ordner: Größe, Arten, große und alte Dateien, Doppeltes, leere Ordner. Verändert nichts."""
    if not basis.is_dir():
        raise GehtNicht(f"{basis} ist kein Ordner." if basis.exists() else dateien.fehlt(basis))
    ende, jetzt = time.monotonic() + sekunden, time.time()
    arten: dict[str, list[int]] = {}
    unter: dict[str, int] = {}
    alle: list[tuple[int, float, Path]] = []
    leer, halb, n, summe, gesehen, knapp = [], [], 0, 0, set(), ""
    for wurzel, dirs, files in os.walk(basis):
        w = Path(wurzel)
        rel = w.relative_to(basis)
        still = any(t in _UEBERSPRINGEN or t.startswith(".") for t in rel.parts)
        if not dirs and not files and not still and w != basis:
            leer.append(w)
        for name in files:
            p = w / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if (st.st_dev, st.st_ino) in gesehen and st.st_nlink > 1:
                continue
            if st.st_nlink > 1:
                gesehen.add((st.st_dev, st.st_ino))
            n, summe = n + 1, summe + st.st_size
            a = arten.setdefault(_TYP.get(p.suffix.lower().lstrip("."), "Sonstiges"), [0, 0])
            a[0], a[1] = a[0] + 1, a[1] + st.st_size
            if rel.parts:
                unter[rel.parts[0]] = unter.get(rel.parts[0], 0) + st.st_size
            if not still and not name.startswith(".") and not p.is_symlink():
                alle.append((st.st_size, st.st_mtime, p))
                if name.lower().endswith(_HALB):
                    halb.append(p)
        if (stop and stop.is_set()) or time.monotonic() > ende:
            knapp = "Der Ordner ist sehr groß – das ist nur ein Teil."
            break
    if not n and not leer:
        return f"{_kurz(basis)} ist leer."

    def zeile(p: Path) -> str:
        return p.relative_to(basis).as_posix()
    out = [f"{_kurz(basis)}: {n} Dateien, {groesse(summe)}." + (f" {knapp}" if knapp else "")]
    out.append("Nach Art: " + ", ".join(f"{k} {v[0]}× {groesse(v[1])}" for k, v in sorted(arten.items(), key=lambda x: -x[1][1])))
    if unter:
        out.append("Größte Unterordner: " + ", ".join(f"{k}/ {groesse(v)}" for k, v in sorted(unter.items(), key=lambda x: -x[1])[:10]))
    out.append("Größte Dateien:\n" + "\n".join(f"- {zeile(p)} ({groesse(g)}, {time.strftime('%d.%m.%Y', time.localtime(m))})" for g, m, p in sorted(alle, key=lambda x: -x[0])[:12]))
    alt = [x for x in alle if x[1] < jetzt - 365 * 86400]
    if alt:
        out.append(f"Seit über einem Jahr nicht geändert: {len(alt)} Dateien, {groesse(sum(x[0] for x in alt))}. Die größten: " + ", ".join(zeile(p) for _, _, p in sorted(alt, key=lambda x: -x[0])[:6]))

    # Doppeltes: erst gleiche Größe, dann der Anfang, dann der ganze Inhalt
    nach_groesse: dict[int, list[Path]] = {}
    for g, _, p in alle:
        if g > 0 and not schutz.private_path(p):
            nach_groesse.setdefault(g, []).append(p)
    doppelt, offen = [], False
    for g, ps in sorted(((g, ps) for g, ps in nach_groesse.items() if len(ps) > 1), key=lambda x: -x[0] * (len(x[1]) - 1)):
        gruppen = [ps]
        for ganz in (False, True):
            neu: dict[str, list[Path]] = {}
            for i, gr in enumerate(gruppen):
                for p in gr:
                    if time.monotonic() > ende or (stop and stop.is_set()):
                        offen = True
                        break
                    try:
                        neu.setdefault(f"{i}-{_abdruck(p, ganz)}", []).append(p)
                    except OSError:
                        continue
            gruppen = [x for x in neu.values() if len(x) > 1]
            if g <= 65536:
                break
        if offen:
            break
        doppelt += [(g, sorted(x, key=lambda p: (len(p.name), str(p)))) for x in gruppen]
    if doppelt:
        doppelt.sort(key=lambda x: -x[0] * (len(x[1]) - 1))
        out.append(f"Doppelte Dateien (gleicher Inhalt): {len(doppelt)} Gruppen, {groesse(sum(g * (len(x) - 1) for g, x in doppelt))} zu viel."
                   + "\n" + "\n".join(f"- {groesse(g)}: " + " = ".join(zeile(p) for p in x[:6]) + (f" … ({len(x)}×)" if len(x) > 6 else "") for g, x in doppelt[:15]) + ("\n…" if len(doppelt) > 15 else ""))
    if offen:
        out.append("Die Suche nach Doppeltem ist nicht ganz fertig geworden.")
    if halb:
        out.append("Abgebrochene Downloads: " + ", ".join(zeile(p) for p in halb[:8]))
    if leer:
        out.append(f"Leere Ordner ({len(leer)}): " + ", ".join(zeile(p) + "/" for p in leer[:10]) + (" …" if len(leer) > 10 else ""))
    return "\n".join(out)
