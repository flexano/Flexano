"""Dateien lesen, ändern und finden – die Arbeit hinter read_file, write_file, edit_file, list_dir und search_files.

Worauf es ankommt:
• Modelle geben eine Textstelle selten zeichengenau wieder. Beim Ändern zählen deshalb auch andere Leerzeichen und
  Einrückungen – aber nur, wenn die Stelle eindeutig ist. Sonst sagt die Antwort, wo sie vorkommt oder was am nächsten liegt.
• Kodierung und Zeilenenden einer Datei bleiben, wie sie waren.
• Alles hat Grenzen: Riesige Dateien, Geräte und endlose Ordner halten Flexano nicht auf.
"""
from __future__ import annotations
from .fehler import swallowed

import ast
import difflib
import fnmatch
import json
import os
import re
import stat
import threading
import time
import unicodedata
import warnings
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import dokumente, schutz

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".avif", ".ico"}
LONG_LINE = 1500  # so viel zeigt read_file höchstens von einer einzelnen Zeile


class GehtNicht(ValueError):
    """Verständliche Meldung, warum etwas mit einer Datei nicht ging."""


def groesse(n: float) -> str:
    if n < 1000:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1000
        if n < 999.5 or unit == "TB":
            return (f"{n:.1f}" if n < 10 else f"{n:.0f}").replace(".", ",") + f" {unit}"
    return ""


# ------------------------------------------------------------------ Kodierung
def _encoding(raw: bytes, whole: bool = True) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    for cut in range(1 if whole else 4):  # eine Probe kann mitten in einem Zeichen enden
        try:
            raw[:len(raw) - cut].decode("utf-8")
            return "utf-8"
        except UnicodeDecodeError:
            continue
    try:
        raw.decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"  # verlustfrei, auch bei seltsamen Bytes


def _binary(probe: bytes) -> bool:
    return b"\0" in probe and probe[:2] not in (b"\xff\xfe", b"\xfe\xff")


def laden(p: Path) -> tuple[str, str]:
    """Ganze Textdatei → (Text mit den Zeilenenden der Datei, Kodierung)."""
    raw = p.read_bytes()
    if _binary(raw[:8192]):
        raise GehtNicht(f"{p} ist keine Textdatei.")
    enc = _encoding(raw)
    return raw.decode(enc), enc


def sichern(p: Path, text: str, enc: str = "utf-8") -> str:
    """Text speichern, am Stück ersetzt. Gibt einen Hinweis zurück, wenn die alte Kodierung nicht mehr reichte."""
    from . import ablage
    note = ""
    try:
        raw = text.encode(enc)
    except UnicodeEncodeError:
        raw, note = text.encode("utf-8"), f" (jetzt als UTF-8 gespeichert – {enc} kennt nicht alle Zeichen)"
    try:
        ablage.write_bytes(p, raw)
    except PermissionError:  # Der Ordner ist gesperrt, die Datei selbst aber beschreibbar
        if not p.is_file():
            raise
        with open(p, "r+b") as f:
            f.write(raw)
            f.truncate()
    return note


# ------------------------------------------------------------------ Lesen
def fehlt(p: Path) -> str:
    """„Gibt es nicht“ – mit dem, was am ähnlichsten heißt."""
    parent = p.parent
    while not parent.is_dir() and parent != parent.parent:
        parent = parent.parent
    if parent != p.parent:
        want, what = p.relative_to(parent).parts[0], f"Den Ordner gibt es nicht: {p.parent}"
    else:
        want, what = p.name, f"Datei gibt es nicht: {p}"
    try:
        names = {c.name.casefold(): c.name for c in list(os.scandir(parent))[:5000]}
    except OSError:
        return what
    close = [names[x] for x in difflib.get_close_matches(want.casefold(), list(names), 4, 0.6)]
    stem = Path(want).stem.casefold()
    close += [n for k, n in names.items() if len(stem) > 2 and stem in k and n not in close][:4 - len(close)]
    return what + (f"\nÄhnlich heißt dort: {', '.join(close)}" if close else "")


def lesen(p: Path, ab: int = 1, anzahl: int = 0, limit: int = 6000) -> str:
    """Inhalt einer Datei mit Zeilennummern. ab < 0: die letzten Zeilen. Gekürzt wird nur an Zeilengrenzen."""
    if not p.exists():
        raise GehtNicht(fehlt(p))
    if p.is_dir():
        return ordner(p)
    st = p.stat()
    if not stat.S_ISREG(st.st_mode):
        raise GehtNicht(f"{p} ist keine gewöhnliche Datei (Gerät oder Verbindung).")
    suf = p.suffix.lower()
    if suf in IMAGES:
        return f"{p} ist ein Bild ({groesse(st.st_size)}). Mit look_at_image kannst du es ansehen."
    if dokumente.kann(p):
        try:
            text = dokumente.text_aus(p)
        except dokumente.Unlesbar as e:
            raise GehtNicht(str(e)) from None
        if not text.strip():
            return f"In {p} steht kein lesbarer Text ({dokumente.KINDS[suf]}, {groesse(st.st_size)}) – vermutlich nur Bilder."
        lines = text.split("\n")
        return _zeigen(f"{p} – Text aus dem {dokumente.KINDS[suf]}-Dokument", iter(lines), ab, anzahl, limit, len(lines))
    with open(p, "rb") as f:
        probe = f.read(65536)
    if _binary(probe[:8192]):
        return f"{p} ist keine Textdatei ({suf or 'ohne Endung'}, {groesse(st.st_size)})."
    if not probe:
        return f"{p} ist leer."
    enc = _encoding(probe, whole=len(probe) < 65536)
    with open(p, encoding=enc, errors="replace") as f:
        return _zeigen(str(p), _stream(f), ab, anzahl, limit)


def _stream(f):
    """Zeilen einer Datei, ohne je eine riesige Zeile ganz in den Speicher zu holen."""
    while line := f.readline(LONG_LINE + 1):
        if line.endswith("\n"):
            yield line[:-1]
            continue
        rest = 0
        while part := f.readline(65536):
            rest += len(part)
            if part.endswith("\n"):
                break
        yield line + (f" … [+{rest} Zeichen]" if rest > 1 else "")


def _zeigen(kopf: str, zeilen, ab: int, anzahl: int, limit: int, gesamt: int = 0) -> str:
    anzahl = anzahl if anzahl > 0 else 2000
    out: list[str] = []
    used, n, last = 0, 0, 0
    if ab < 0:  # vom Ende her
        tail: deque = deque(maxlen=min(-ab, 5000))
        for n, line in enumerate(zeilen, 1):
            tail.append((n, line))
        keep: deque = deque()
        for i, line in reversed(tail):
            row = f"{i:5}| {line[:LONG_LINE]}"
            if used + len(row) > limit and keep:
                break
            keep.appendleft(row)
            used += len(row) + 1
            last = max(last, i)
        first = n - len(keep) + 1
        return f"{kopf} (Zeilen {first}-{n} von {n})\n" + "\n".join(keep)
    ab = max(1, ab)
    full = False
    for n, line in enumerate(zeilen, 1):
        if n < ab or full:
            continue
        row = f"{n:5}| {line if len(line) <= LONG_LINE + 40 else line[:LONG_LINE] + f' … [+{len(line) - LONG_LINE} Zeichen]'}"
        if out and (used + len(row) > limit or len(out) >= anzahl):
            full = True
            continue
        out.append(row[:max(limit, 200)])
        used += len(row) + 1
        last = n
    n = gesamt or n
    if not out:
        raise GehtNicht(f"{kopf} hat nur {n} Zeilen.")
    more = f"\n… noch {n - last} Zeilen – weiter mit start_line={last + 1}" if last < n else ""
    return f"{kopf} (Zeilen {ab}-{last} von {n})\n" + "\n".join(out) + more


def ordner(p: Path, limit: int = 300) -> str:
    """Inhalt eines Ordners: erst Ordner, dann Dateien mit Größe und Datum."""
    if not p.is_dir():
        raise GehtNicht(f"{p} ist eine Datei, kein Ordner." if p.exists() else fehlt(p))
    rows = []
    try:
        entries = list(os.scandir(p))
    except PermissionError:
        raise GehtNicht(f"Diesen Ordner darf ich nicht öffnen: {p}") from None
    for e in entries:
        try:
            is_dir = e.is_dir()
            st = e.stat()
            info = "" if is_dir else f"  ({groesse(st.st_size)}, {time.strftime('%d.%m.%Y', time.localtime(st.st_mtime))})"
        except OSError:  # Verknüpfung ins Leere
            is_dir, info = False, "  (Verknüpfung ins Leere)"
        rows.append((not is_dir, e.name.casefold(), ("📁 " if is_dir else "📄 ") + e.name + info))
    if not rows:
        return f"{p} ist leer."
    rows.sort()
    folders = sum(not r[0] for r in rows)
    more = f"\n… und {len(rows) - limit} weitere (mit search_files gezielt suchen)" if len(rows) > limit else ""
    return f"{p} ({folders} Ordner, {len(rows) - folders} Dateien)\n" + "\n".join(r[2] for r in rows[:limit]) + more


# ------------------------------------------------------------------ Ändern
_NUMBERED = re.compile(r"^ *\d+\| ?")
_TYPO = str.maketrans({"„": '"', "“": '"', "”": '"', "«": '"', "»": '"', "‚": "'", "‘": "'", "’": "'", "–": "-", "—": "-", "\u00a0": " ", "\u202f": " "})


def _unnumbered(s: str) -> str:
    """Zeilennummern aus der Anzeige von read_file entfernen, falls das Modell sie mitkopiert hat."""
    lines = s.split("\n")
    full = [x for x in lines if x.strip()]
    return "\n".join(_NUMBERED.sub("", x) for x in lines) if full and all(_NUMBERED.match(x) for x in full) else s


def _indent(line: str) -> str:
    return line[:len(line) - len(line.lstrip())]


def _shift(new: str, old: str, real: str) -> str:
    """Hat das Modell anders eingerückt als die Datei, bekommt der neue Text die Einrückung der Datei."""
    o, r = ([x for x in t.split("\n") if x.strip()] for t in (old, real))
    first = {_indent(o[0]): _indent(r[0])}
    # Oft fehlt nur der ersten Zeile die Einrückung (abgeschnitten) – deshalb zählt sie getrennt von den übrigen
    rest = {_indent(x): _indent(y) for x, y in zip(o[1:], r[1:])} if len(o) == len(r) and len(o) > 1 else first
    out: list[str] = []
    begun = False
    for x in new.split("\n"):
        if x.strip():
            ind = _indent(x)
            known = first if not begun and ind in first else rest
            base = max((k for k in known if ind.startswith(k)), key=len, default=None)
            x = (ind if base is None else known[base] + ind[len(base):]) + x[len(ind):]
            begun = True
        out.append(x)
    return "\n".join(out)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def ersetzen(text: str, old: str, new: str, alle: bool = False) -> tuple[str, list[int], str]:
    """Textstelle austauschen → (neuer Text, Zeilen der Änderungen, Hinweis). Wirft GehtNicht mit einer Hilfe zum Weitermachen."""
    nl = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    if not old:
        raise GehtNicht("old ist leer. Für eine neue Datei oder einen ganz neuen Inhalt nimm write_file.")
    if old == new:
        raise GehtNicht("old und new sind gleich – es gibt nichts zu ändern.")
    tries = [(old, new)]
    if _unnumbered(old) != old:
        tries.append((_unnumbered(old), _unnumbered(new)))
    for o, n in tries:  # 1. genau so, wie angegeben
        o, n = o.replace("\n", nl), n.replace("\n", nl)
        at = [m.start() for m in re.finditer(re.escape(o), text)]
        if len(at) == 1 or at and alle:
            return text.replace(o, n), [_line_of(text, x) for x in at], ""
        if at:
            raise _mehrfach(text, at)
    old, new = tries[-1]
    # 2. dieselben Wörter, nur Leerzeichen, Einrückung, Zeilenumbrüche oder Anführungszeichen weichen ab
    parts = old.translate(_TYPO).split()
    if parts and len(parts) < 4000:
        plain = text.translate(_TYPO)  # gleich lang: Jedes Zeichen wird durch genau eines ersetzt
        rx = re.compile(r"\s+".join(re.escape(x) for x in parts))
        found = list(rx.finditer(plain))
        if len(found) == 1:
            a, b = found[0].span()
            body = new.strip("\n")
            if old.lstrip("\n")[:1].isspace() or "\n" in old.strip():  # ganze Zeilen: samt Einrückung ersetzen
                start = text.rfind("\n", 0, a) + 1
                if not text[start:a].strip():
                    body = _shift(body, old.strip("\n"), text[start:b])
                    a = start
            return (text[:a] + body.replace("\n", nl) + text[b:], [_line_of(text, a)],
                    " Die Leerzeichen waren in der Datei anders – die Stelle war trotzdem eindeutig.")
        if found:
            raise _mehrfach(text, [m.start() for m in found])
    raise GehtNicht("Diese Stelle gibt es in der Datei nicht." + _aehnlich(text, old))


def _mehrfach(text: str, at: list[int]) -> GehtNicht:
    where = ", ".join(str(_line_of(text, x)) for x in at[:12]) + (" …" if len(at) > 12 else "")
    return GehtNicht(f"Die Stelle kommt {len(at)}-mal vor (Zeilen {where}). Nimm mehr Text davor und danach mit, "
                      "damit sie eindeutig ist – oder setze all=true, um alle zu ändern.")


def _aehnlich(text: str, old: str) -> str:
    """Die ähnlichste Stelle zum Abschreiben – hilft mehr als „nicht gefunden“."""
    lines = text.split("\n")[:20000]
    olds = [x for x in old.split("\n")]
    k = max(range(len(olds)), key=lambda i: len(olds[i].strip()))
    want = olds[k].strip()
    if len(want) < 4:
        return " Lies die Datei und nimm den Text genau so, wie er dort steht."
    best = difflib.get_close_matches(want, list({x.strip() for x in lines if x.strip()}), 1, 0.55)
    if not best:
        return " Lies die Datei und nimm den Text genau so, wie er dort steht."
    i = next(i for i, x in enumerate(lines) if x.strip() == best[0])
    a, b = max(0, i - k - 1), min(len(lines), i - k + len(olds) + 1)
    b = min(max(b, i + 2), a + 25)
    return " Am ähnlichsten ist:\n" + "\n".join(f"{n + 1:5}| {lines[n].rstrip()[:300]}" for n in range(a, b)) + "\nNimm den Text genau so, wie er dort steht (ohne Zeilennummern)."


def pruefen(p: Path, text: str) -> str:
    """Gleich nach dem Speichern sagen, wenn eine Datei so gar nicht funktionieren kann."""
    suf = p.suffix.lower()
    if len(text) > 1_000_000:
        return ""
    try:
        if suf in (".py", ".pyw"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ast.parse(text.lstrip("\ufeff"))
        elif suf in (".json", ".webmanifest"):
            json.loads(text.lstrip("\ufeff"))
        elif suf == ".toml":
            try:
                import tomllib
            except ImportError:  # Python 3.10
                return ""
            tomllib.loads(text)
    except SyntaxError as e:
        return f"\n⚠️ Python-Fehler in Zeile {e.lineno}: {e.msg}" + (f" → {e.text.strip()[:120]}" if e.text else "")
    except json.JSONDecodeError as e:
        return f"\n⚠️ Kein gültiges JSON – Zeile {e.lineno}, Spalte {e.colno}: {e.msg}"
    except (ValueError, RecursionError, MemoryError) as e:
        return f"\n⚠️ Die Datei ist so nicht gültig: {str(e)[:160]}"
    return ""


# ------------------------------------------------------------------ Suchen
SKIP = {"node_modules", "__pycache__", "venv", "site-packages", "Trash", "$RECYCLE.BIN", "System Volume Information", "lost+found"}
SKIP_FULL = {"/proc", "/sys", "/dev", "/run", "/snap", str(Path.home() / "Library"), str(Path.home() / "AppData")}  # nur genau diese Ordner
TEXTY = re.compile(r"\.(?:txt|md|rst|log|csv|tsv|json|ya?ml|toml|ini|cfg|conf|xml|html?|css|jsx?|tsx?|py|sh|bat|ps1|c|h|cpp|hpp|java|kt|go|rs|rb|php|sql|"
                   r"tex|srt|vtt|ics|vcf|eml|desktop|service|env|properties|gradle)$", re.I)
MAX_TEXT = 4_000_000


def falten(s: str) -> str:
    """Für Vergleiche: Groß/klein egal, „Müller“ = „Mueller“, „Café“ = „Cafe“."""
    s = unicodedata.normalize("NFC", s).casefold()
    s = s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


@dataclass
class Fund:
    path: Path
    size: int = 0
    mtime: float = 0.0
    lines: list = field(default_factory=list)  # (Zeile oder 0, Text)
    more: int = 0


def suchen(base: Path, name: str = "", text: str = "", regex: bool = False, limit: int = 60, seconds: float = 20,
           stop: threading.Event | None = None) -> tuple[list[Fund], list[Fund], str]:
    """Dateien nach Namen und/oder Inhalt suchen → (Funde, Dateien mit allen Wörtern verstreut, warum vorzeitig Schluss war)."""
    if not base.is_dir():
        raise GehtNicht(f"{base} ist kein Ordner." if base.exists() else fehlt(base))
    end = time.monotonic() + seconds
    want = falten(name.strip())
    glob = bool(re.search(r"[*?\[]", want))
    words = want.split()

    def fits(n: str) -> bool:
        f = falten(n)
        return fnmatch.fnmatchcase(f, want) if glob else all(w in f for w in words)
    rx, singles = None, []
    if text.strip():
        try:
            rx = re.compile(text if regex else r"\s+".join(re.escape(w) for w in text.split()), re.I)
        except re.error as e:
            raise GehtNicht(f"Das Suchmuster ist ungültig: {e}") from None
        singles = [re.compile(re.escape(w), re.I) for w in text.split()] if not regex and len(text.split()) > 1 else []
    hits: list[Fund] = []
    loose: list[Fund] = []
    docs: list[Fund] = []
    why = ""
    todo = deque([str(base)])
    while todo:
        if stop is not None and stop.is_set():
            return hits, loose, "abgebrochen"
        if time.monotonic() > end:
            why = f"nach {int(seconds)} Sekunden aufgehört"
            break
        if len(hits) >= limit * (1 if rx else 5):
            why = "zu viele Treffer"
            break
        try:
            entries = sorted(os.scandir(todo.popleft()), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in SKIP and not e.name.startswith(".") and e.path not in SKIP_FULL:
                        if not rx and want and fits(e.name) and not schutz.private_path(Path(e.path)):
                            st = e.stat()
                            hits.append(Fund(Path(e.path), -1, st.st_mtime))
                        todo.append(e.path)
                    continue
                if not e.is_file() or want and not fits(e.name):
                    continue
                st = e.stat()
            except OSError:
                continue
            f = Fund(Path(e.path), st.st_size, st.st_mtime)
            if schutz.private_path(f.path.resolve() if e.is_symlink() else f.path):
                continue
            if rx is None:
                hits.append(f)
            elif dokumente.kann(f.path):
                docs.append(f)
            elif st.st_size <= MAX_TEXT and (TEXTY.search(e.name) or st.st_size < 400_000):
                _hinein(f, rx, singles, hits, loose)
                if time.monotonic() > end:
                    break
    for f in sorted(docs, key=lambda f: -f.mtime):  # Dokumente zuletzt, neueste zuerst: Auspacken dauert länger
        if len(hits) >= limit or stop is not None and stop.is_set():
            break
        if time.monotonic() > end + 5:
            why = why or f"nach {int(seconds)} Sekunden aufgehört – nicht alle Dokumente durchgesehen"
            break
        _hinein(f, rx, singles, hits, loose, doc=True)
    hits.sort(key=lambda f: -f.mtime)
    loose.sort(key=lambda f: -f.mtime)
    return hits, loose, why


def _hinein(f: Fund, rx, singles, hits: list, loose: list, doc: bool = False):
    """Steht das Gesuchte in dieser Datei?"""
    try:
        if doc:
            text = dokumente.text_aus(f.path, seiten=60, scan=False)
        else:
            raw = f.path.read_bytes()
            if _binary(raw[:4096]):
                return
            text = raw.decode("utf-8", "replace") if raw[:2] not in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-16", "replace")
    except (OSError, ValueError):
        return
    except Exception:  # beschädigtes Dokument
        swallowed()
        return
    seen = set()
    for m in rx.finditer(text):
        line = _line_of(text, m.start())
        if line in seen:
            continue
        seen.add(line)
        if len(f.lines) < 4:
            f.lines.append((0 if doc else line, _umgebung(text, m.start(), m.end())))
        else:
            f.more += 1
            if f.more > 500:
                break
    if f.lines:
        hits.append(f)
    elif singles and all(s.search(text) for s in singles):
        for s in singles[:3]:
            m = s.search(text)
            f.lines.append((0 if doc else _line_of(text, m.start()), _umgebung(text, m.start(), m.end())))
        loose.append(f)


def _umgebung(text: str, a: int, b: int) -> str:
    start = max(text.rfind("\n", 0, a) + 1, a - 80)
    end = text.find("\n", b)
    end = min(end if end >= 0 else len(text), b + 120)
    return " ".join(text[start:end].split())


def funde_text(base: Path, hits: list[Fund], loose: list[Fund], why: str, inhalt: bool, limit: int = 60, chars: int = 6000) -> str:
    """Suchergebnis für die KI: kurz, neueste zuerst."""
    def row(f: Fund) -> str:
        try:
            name = str(f.path.relative_to(base))
        except ValueError:
            name = str(f.path)
        info = "Ordner" if f.size < 0 else f"{groesse(f.size)}, {time.strftime('%d.%m.%Y', time.localtime(f.mtime))}"
        out = f"- {name}  ({info})"
        for n, t in f.lines:
            out += f"\n    {f'Zeile {n}: ' if n else ''}{t[:220]}"
        return out + (f"\n    … und {f.more} weitere Stellen" if f.more else "")
    shown = hits or loose
    if not shown:
        return f"Nichts gefunden in {base}" + (f" ({why})" if why else "") + "."
    head = (f"{len(shown)}{'+' if why == 'zu viele Treffer' else ''} {'Treffer' if hits else 'Dateien enthalten alle Wörter, aber nicht am Stück,'} in {base}"
            " (neueste zuerst)" + (f" – {why}" if why else "") + ":")
    out, used = [head], len(head)
    for i, f in enumerate(shown[:limit]):
        r = row(f)
        if used + len(r) > chars:
            break
        out.append(r)
        used += len(r) + 1
    left = len(shown) - (len(out) - 1)
    if left > 0:
        out.append(f"… und {left} weitere. Genauer suchen (name, query oder ein Unterordner als path).")
    return "\n".join(out)
