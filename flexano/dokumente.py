"""Text aus Dokumenten holen: PDF, Word, Excel, PowerPoint, OpenDocument, RTF, EPUB, E-Mail, HTML und reiner Text.

Ohne Zusatzpakete (nur pypdf, das ohnehin dabei ist). Was gar keinen Text hat – etwa ein eingescanntes PDF –, wird mit der
Texterkennung gelesen, wenn sie eingerichtet ist. Zu große Archive werden abgelehnt, statt den Speicher zu füllen.
"""
from __future__ import annotations
from .fehler import swallowed

import html
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

from . import osapi
from .webtext import decode, html_to_text

MAX_UNPACKED = 200_000_000  # so viel darf ein gepacktes Dokument höchstens auspacken
KINDS = {".pdf": "PDF", ".docx": "Word", ".docm": "Word", ".xlsx": "Excel", ".xlsm": "Excel", ".pptx": "PowerPoint", ".pptm": "PowerPoint",
         ".odt": "OpenDocument-Text", ".ods": "OpenDocument-Tabelle", ".odp": "OpenDocument-Präsentation", ".rtf": "RTF", ".epub": "E-Book",
         ".eml": "E-Mail"}


class Unlesbar(ValueError):
    """Verständliche Meldung, warum ein Dokument nicht gelesen werden kann."""


def kann(path) -> bool:
    """Ist das ein Dokument, aus dem sich Text holen lässt (kein reiner Text)?"""
    return Path(path).suffix.lower() in KINDS


def text_aus(path, seiten: int | None = None, scan: bool = True) -> str:
    """Der Text eines Dokuments. seiten: bei PDFs nur so viele Seiten vom Anfang. scan: eingescannte Seiten per Texterkennung lesen."""
    p = Path(path)
    suf = p.suffix.lower()
    try:
        if suf == ".pdf":
            return _pdf(p, seiten, scan)
        if suf in (".docx", ".docm"):
            return _docx(p)
        if suf in (".xlsx", ".xlsm"):
            return _xlsx(p)
        if suf in (".pptx", ".pptm"):
            return _pptx(p)
        if suf in (".odt", ".ods", ".odp"):
            return _odf(p)
        if suf == ".epub":
            return _epub(p)
        if suf == ".rtf":
            return _rtf(p.read_text("latin-1"))
        if suf == ".eml":
            return _eml(p.read_bytes())
    except Unlesbar:
        raise
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise Unlesbar(f"„{p.name}“ ist beschädigt oder kein echtes {KINDS[suf]}-Dokument ({type(e).__name__})") from None
    if suf in (".html", ".htm", ".xhtml"):
        title, txt = html_to_text(decode(p.read_bytes()))
        return f"# {title}\n\n{txt}" if title else txt
    return klartext(p.read_bytes())


def klartext(raw: bytes) -> str:
    """Bytes einer Textdatei → Text, egal ob UTF-8, UTF-16 oder alte Windows-Kodierung."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


# ------------------------------------------------------------------ Hilfen für die gepackten Formate
def _open(p: Path) -> zipfile.ZipFile:
    z = zipfile.ZipFile(p)
    if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
        z.close()
        raise Unlesbar(f"„{p.name}“ ist ausgepackt zu groß")
    return z


def _xml(z: zipfile.ZipFile, name: str) -> ET.Element:
    raw = z.read(name)
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw[:4000]:  # echte Office-Dateien haben so etwas nie
        raise Unlesbar("das Dokument enthält unerlaubte Teile")
    return ET.fromstring(raw)


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def _attr(e, name: str, default: str = "") -> str:
    return next((v for k, v in e.attrib.items() if k.rsplit("}", 1)[-1] == name), default)


def _squeeze(txt: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", txt)).strip()


def _natural(names) -> list:
    return sorted(names, key=lambda n: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)])


# ------------------------------------------------------------------ PDF
def _pdf(p: Path, limit: int | None, scan: bool = True) -> str:
    pages = _pdf_fast(p, limit)
    if pages is None:
        pages = _pdf_python(p, limit)
    out = [f"[Seite {i}]\n{t.strip()}" if len(pages) > 1 else t.strip() for i, t in enumerate(pages, 1) if t.strip()]
    if not out:
        return _scan(p, min(limit or 20, 20)) if scan else ""
    return "\n\n".join(out)


def _pdf_fast(p: Path, limit: int | None) -> list[str] | None:
    """Mit pdftotext (viel schneller, hält Tabellen und Rechnungen in Zeilen zusammen). None: Programm fehlt oder kann es nicht."""
    if not shutil.which("pdftotext"):
        return None

    def run(*opts) -> list[str] | None:
        r = subprocess.run(["pdftotext", "-enc", "UTF-8", *opts, *(["-l", str(limit)] if limit else []), str(p.resolve()), "-"],
                           capture_output=True, timeout=120, **osapi.hidden())
        if r.returncode:
            if b"assword" in r.stderr:
                raise Unlesbar(f"„{p.name}“ ist mit einem Passwort geschützt")
            return None
        return r.stdout.decode("utf-8", "replace").split("\f")[:-1]
    try:
        pages = run("-layout")
        if pages and any(_two_columns(t) for t in pages):  # Zeitungssatz: Spalten nacheinander statt nebeneinander
            plain = run() or []
            pages = [q if _two_columns(t) else t for t, q in zip(pages, plain)] if len(plain) == len(pages) else pages
    except (OSError, subprocess.SubprocessError):
        swallowed()
        return None
    return None if pages is None else [re.sub(r"(?<=\S) {4,}(?=\S)", "   ", re.sub(r"\n{3,}", "\n\n", _dedent(t))) for t in pages]


def _dedent(t: str) -> str:
    """Den gemeinsamen linken Rand einer Seite weglassen."""
    lines = [x.rstrip() for x in t.split("\n")]
    pad = min((len(x) - len(x.lstrip()) for x in lines if x), default=0)
    return "\n".join(x[pad:] for x in lines)


def _two_columns(t: str) -> bool:
    lines = [x for x in t.split("\n") if len(x.split()) > 5]
    both = sum(any(len(x[:m.start()].split()) > 3 and len(x[m.end():].split()) > 3 for m in re.finditer(r"(?<=\S) {3,}(?=\S)", x)) for x in lines)
    return len(lines) > 12 and both > len(lines) * 0.6


def _pdf_python(p: Path, limit: int | None) -> list[str]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        r = PdfReader(str(p))
        if r.is_encrypted and not r.decrypt(""):
            raise Unlesbar(f"„{p.name}“ ist mit einem Passwort geschützt")
        pages = r.pages[:limit] if limit else r.pages
        out = []
        for page in pages:
            try:
                out.append(page.extract_text() or "")
            except Exception:
                swallowed()
                out.append("")
        return out
    except PdfReadError as e:
        raise Unlesbar(f"„{p.name}“ ist beschädigt ({e})") from None


def _scan(p: Path, pages: int) -> str:
    """Eingescanntes PDF (nur Bilder): Seiten rendern und mit der Texterkennung lesen – wenn beides da ist."""
    from . import live_lesen
    if not shutil.which("pdftoppm") or not live_lesen.tool():
        return ""
    from PIL import Image
    out = []
    with tempfile.TemporaryDirectory(prefix="flexano-scan-") as d:
        subprocess.run(["pdftoppm", "-r", "200", "-gray", "-png", "-l", str(pages), str(p), str(Path(d) / "s")], capture_output=True, timeout=180, **osapi.hidden())
        for i, f in enumerate(_natural(x.name for x in Path(d).glob("*.png")), 1):
            with Image.open(Path(d) / f) as im:
                t = live_lesen.recognize(im.convert("L"))
            if t:
                out.append(f"[Seite {i}, per Texterkennung]\n{t}")
    return "\n\n".join(out)


# ------------------------------------------------------------------ Word
def _docx(p: Path) -> str:
    with _open(p) as z:
        body = _xml(z, "word/document.xml")
        notes = [_xml(z, n) for n in ("word/footnotes.xml", "word/endnotes.xml") if n in z.namelist()]

    def para(e) -> str:
        out = []
        for x in e.iter():
            t = _tag(x)
            if t == "t":
                out.append(x.text or "")
            elif t == "tab":
                out.append("\t")
            elif t in ("br", "cr"):
                out.append("\n")
        txt = "".join(out)
        style = next((_attr(x, "val") for x in e.iter() if _tag(x) == "pStyle"), "")
        m = re.match(r"(?:Heading|berschrift|Überschrift|Titel|Title)\s*(\d?)", style)
        if m and txt.strip():
            return "#" * min(4, int(m.group(1) or 1)) + " " + txt
        if any(_tag(x) == "numPr" for x in e.iter()) and txt.strip():
            return "- " + txt.strip()
        return txt

    def walk(e, out: list):
        for x in e:
            t = _tag(x)
            if t == "p":
                out.append(para(x))
            elif t == "tbl":
                for row in (r for r in x if _tag(r) == "tr"):
                    cells = []
                    for c in (c for c in row if _tag(c) == "tc"):
                        inner: list = []
                        walk(c, inner)
                        cells.append(" ".join(" ".join(inner).split()))
                    out.append(" | ".join(cells))
                out.append("")
            elif t in ("body", "sdt", "sdtContent", "ins", "smartTag", "customXml"):
                walk(x, out)
        return out
    text = "\n".join(walk(body, []))
    foot = [para(x) for n in notes for x in n.iter() if _tag(x) == "p"]
    foot = [f for f in foot if f.strip()]
    return _squeeze(text + ("\n\nFußnoten:\n" + "\n".join(foot) if foot else ""))


# ------------------------------------------------------------------ Excel
def _is_date(fmt_id: int, code: str) -> bool:
    if 14 <= fmt_id <= 22 or 45 <= fmt_id <= 47:
        return True
    plain = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code or "").lower()
    return bool(re.search(r"[ymdhs]", plain)) and "general" not in plain and "0.00e" not in plain


def _xl_date(v: float) -> str:
    if v < 1:
        return str(timedelta(days=v)).split(".")[0]
    d = datetime(1899, 12, 30) + timedelta(days=v)
    if d.microsecond >= 500_000:
        d += timedelta(seconds=1)
    return d.strftime("%Y-%m-%d" if v == int(v) else "%Y-%m-%d %H:%M")


def _col(ref: str) -> int:
    n = 0
    for c in re.match(r"[A-Z]*", ref).group():
        n = n * 26 + ord(c) - 64
    return n - 1


def _xlsx(p: Path, max_rows: int = 5000) -> str:
    out = []
    with _open(p) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in _xml(z, "xl/sharedStrings.xml"):
                shared.append("".join(t.text or "" for t in si.iter() if _tag(t) == "t"))
        dates: list[bool] = []
        if "xl/styles.xml" in names:
            st = _xml(z, "xl/styles.xml")
            codes = {int(_attr(f, "numFmtId", "0")): _attr(f, "formatCode") for f in st.iter() if _tag(f) == "numFmt"}
            xfs = next((x for x in st if _tag(x) == "cellXfs"), [])
            dates = [_is_date(int(_attr(x, "numFmtId", "0")), codes.get(int(_attr(x, "numFmtId", "0")), "")) for x in xfs]
        rels = {_attr(r, "Id"): _attr(r, "Target") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        for sh in (x for x in _xml(z, "xl/workbook.xml").iter() if _tag(x) == "sheet"):
            target = rels.get(_attr(sh, "id"), "").lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            if target not in names:
                continue
            rows, cut = [], False
            for row in (r for r in _xml(z, target).iter() if _tag(r) == "row"):
                if len(rows) >= max_rows:
                    cut = True
                    break
                cells: dict[int, str] = {}
                for i, c in enumerate(x for x in row if _tag(x) == "c"):
                    kind = _attr(c, "t")
                    v = next((x.text or "" for x in c if _tag(x) == "v"), "")
                    if kind == "s" and v:
                        v = shared[int(v)] if int(v) < len(shared) else ""
                    elif kind == "inlineStr":
                        v = "".join(t.text or "" for t in c.iter() if _tag(t) == "t")
                    elif kind == "b":
                        v = "WAHR" if v == "1" else "FALSCH"
                    elif v and kind != "str":
                        style = int(_attr(c, "s", "0") or 0)
                        try:
                            f = float(v)
                            v = _xl_date(f) if style < len(dates) and dates[style] else format(f, ".15g")
                        except (ValueError, OverflowError):
                            pass
                    if v:
                        cells[_col(_attr(c, "r")) if _attr(c, "r") else i] = " ".join(str(v).split())
                if cells:
                    rows.append(" | ".join(cells.get(i, "") for i in range(min(max(cells) + 1, 200))))
            out.append(f"## Tabelle „{_attr(sh, 'name')}“\n" + "\n".join(rows) + (f"\n… (nur die ersten {max_rows} Zeilen)" if cut else ""))
    return "\n\n".join(out).strip()


# ------------------------------------------------------------------ PowerPoint, OpenDocument, EPUB, RTF, E-Mail
def _pptx(p: Path) -> str:
    out = []
    with _open(p) as z:
        for i, name in enumerate(_natural(n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), 1):
            paras = ["".join(t.text or "" for t in x.iter() if _tag(t) == "t") for x in _xml(z, name).iter() if _tag(x) == "p"]
            note = name.replace("slides/slide", "notesSlides/notesSlide")
            notes = ["".join(t.text or "" for t in x.iter() if _tag(t) == "t") for x in _xml(z, note).iter() if _tag(x) == "p"] if note in z.namelist() else []
            notes = [n for n in notes if n.strip() and not n.strip().isdigit()]
            out.append(f"## Folie {i}\n" + "\n".join(x for x in paras if x.strip()) + ("\nNotizen: " + " ".join(notes) if notes else ""))
    return "\n\n".join(out)


def _odf(p: Path) -> str:
    with _open(p) as z:
        root = _xml(z, "content.xml")

    def inline(e) -> str:
        out = [e.text or ""]
        for x in e:
            t = _tag(x)
            out.append(" " * int(_attr(x, "c", "1") or 1) if t == "s" else "\t" if t == "tab" else "\n" if t == "line-break" else
                       "" if t in ("annotation", "tracked-changes") else inline(x))
            out.append(x.tail or "")
        return "".join(out)

    def walk(e, out: list):
        for x in e:
            t = _tag(x)
            if t == "p":
                out.append(inline(x))
            elif t == "h":
                out.append("#" * min(4, int(_attr(x, "outline-level", "1") or 1)) + " " + inline(x))
            elif t == "list-item":
                inner: list = []
                walk(x, inner)
                out.append("- " + "\n".join(inner))
            elif t == "table":
                if _attr(x, "name"):
                    out.append(f"\n## Tabelle „{_attr(x, 'name')}“")
                for row in (r for r in x.iter() if _tag(r) == "table-row"):
                    cells = []
                    for c in (c for c in row if _tag(c) in ("table-cell", "covered-table-cell")):
                        inner = []
                        walk(c, inner)
                        cells += [" ".join(" ".join(inner).split())] * min(int(_attr(c, "number-columns-repeated", "1") or 1), 50 if inner else 1)
                    line = " | ".join(cells).rstrip(" |")
                    if line:
                        out.append(line)
                out.append("")
            elif t == "page":
                out.append(f"\n## Folie „{_attr(x, 'name')}“")
                walk(x, out)
            elif t != "tracked-changes":
                walk(x, out)
        return out
    body = next((x for x in root if _tag(x) == "body"), root)
    return _squeeze("\n".join(walk(body, [])))


def _epub(p: Path) -> str:
    import posixpath
    from urllib.parse import unquote
    with _open(p) as z:
        opf = next(_attr(x, "full-path") for x in _xml(z, "META-INF/container.xml").iter() if _tag(x) == "rootfile")
        pkg = _xml(z, opf)
        items = {_attr(x, "id"): _attr(x, "href") for x in pkg.iter() if _tag(x) == "item"}
        title = next((x.text or "" for x in pkg.iter() if _tag(x) == "title"), "")
        out = [f"# {title}"] if title else []
        for ref in (x for x in pkg.iter() if _tag(x) == "itemref"):
            name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), unquote(items.get(_attr(ref, "idref"), ""))))
            if name in z.namelist():
                out.append(html_to_text(decode(z.read(name)))[1])
    return "\n\n".join(x for x in out if x)


_RTF_SKIP = re.compile(r"\\(?:(?:fonttbl|colortbl|stylesheet|info|pict|themedata|colorschememapping|latentstyles|datastore|listtable|"
                       r"listoverridetable|generator|header[lrf]?|footer[lrf]?)(?![a-z])|\*)")


def _rtf(s: str) -> str:
    if not s.lstrip().startswith("{\\rtf"):
        raise Unlesbar("das ist kein RTF-Dokument")
    m = re.search(r"\\ansicpg(\d+)", s)
    page = f"cp{m.group(1)}" if m else "cp1252"
    out, stack, skip, uc, i = [], [], False, 1, 0
    while i < len(s):
        c = s[i]
        if c == "{":
            stack.append((skip, uc))
            if _RTF_SKIP.match(s, i + 1):
                skip = True
            i += 1
        elif c == "}":
            skip, uc = stack.pop() if stack else (False, 1)
            i += 1
        elif c == "\\":
            if s[i + 1:i + 2] == "'":
                if not skip:
                    try:
                        out.append(bytes([int(s[i + 2:i + 4], 16)]).decode(page, "replace"))
                    except (ValueError, LookupError):
                        pass
                i += 4
                continue
            m = re.compile(r"\\([a-z]+)(-?\d+)? ?", re.I).match(s, i)
            if not m:
                if not skip:
                    out.append({"~": " ", "_": "-", "-": ""}.get(s[i + 1:i + 2], s[i + 1:i + 2]))
                i += 2
                continue
            word, num = m.group(1), m.group(2)
            i = m.end()
            if word == "uc":
                uc = int(num or 1)
            elif word == "u" and num:
                if not skip:
                    out.append(chr(int(num) % 65536))
                for _ in range(uc):  # Ersatzzeichen für alte Programme überspringen
                    i += 4 if s[i:i + 2] == "\\'" else 1
            elif not skip:
                out.append({"par": "\n", "line": "\n", "tab": "\t", "cell": " | ", "row": "\n", "endash": "–", "emdash": "—", "bullet": "•",
                            "lquote": "‘", "rquote": "’", "ldblquote": "“", "rdblquote": "”"}.get(word, ""))
        else:
            if not skip and c not in "\r\n":
                out.append(c)
            i += 1
    return _squeeze("".join(out))


def _eml(raw: bytes) -> str:
    from email import policy
    from email.parser import BytesParser
    m = BytesParser(policy=policy.default).parsebytes(raw)
    head = "\n".join(f"{n}: {m[k]}" for n, k in (("Von", "from"), ("An", "to"), ("Datum", "date"), ("Betreff", "subject")) if m[k])
    part = m.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        try:
            body = part.get_content()
        except (LookupError, UnicodeError):
            body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if part.get_content_type() == "text/html":
            body = html_to_text(body)[1]
    files = [html.unescape(a.get_filename() or "?") for a in m.iter_attachments()]
    return head + "\n\n" + body.strip() + (f"\n\nAnhänge: {', '.join(files)}" if files else "")
