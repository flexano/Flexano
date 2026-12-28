"""Anzeige: Flexano zeigt Dateien, Webseiten, HTML und 3D-Modelle im Dashboard."""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import base64
import hashlib
import mimetypes
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import unquote

from . import ablage, prozesse
from .config import DATA, settings
from .fehler import Eingabefehler
from .i18n import t as _t

FILE = DATA / "shown.json"
CACHE = DATA / "cache" / "preview"

KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif", ".ico"},
    "video": {".mp4", ".webm", ".mov", ".mkv", ".ogv", ".m4v"},
    "audio": {".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".opus"},
    "pdf": {".pdf"},
    "model3d": {".glb", ".gltf", ".obj", ".stl", ".ply", ".fbx", ".3mf", ".dae"},
    "markdown": {".md", ".markdown"},
    "table": {".csv", ".tsv"},
    "html": {".html", ".htm"},
    "office": {".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp"},
    "text": {".txt", ".log", ".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".css", ".xml", ".c",
             ".cpp", ".h", ".java", ".rs", ".go", ".rb", ".php", ".sql", ".kt", ".swift", ".lua", ".r", ".tex", ".env.example", ".conf"},
}


def kind_of(path: str) -> str:
    ext = Path(path).suffix.lower()
    for k, exts in KINDS.items():
        if ext in exts:
            return k
    mt = mimetypes.guess_type(path)[0] or ""
    if mt.startswith("text/"):
        return "text"
    try:
        with open(path, "rb") as f:  # nur den Anfang – die Datei kann riesig sein
            head = f.read(2048)
        if b"\0" not in head:
            head.decode("utf-8", "strict" if len(head) < 2048 else "ignore")  # am Ende kann ein Umlaut durchgeschnitten sein
            return "text"
    except (OSError, UnicodeDecodeError):
        pass
    return "other"


def _load() -> list:
    return [x for x in ablage.read_json(FILE, []) if isinstance(x, dict) and x.get("id")]


def _save(items: list):
    ablage.write_json(FILE, items[-150:])


def vergessen(i: str) -> None:
    """Aus dem Verlauf nehmen (die Datei selbst bleibt)."""
    with ablage.lock(FILE):
        _save([x for x in _load() if x["id"] != i])


def leeren() -> None:
    with ablage.lock(FILE):
        _save([])


def all_items() -> list:
    return list(reversed(_load()))


def get(i: str) -> dict | None:
    return next((x for x in _load() if x["id"] == i), None)


def _forbidden(p: Path) -> bool:
    from .schutz import private_path
    return private_path(p) or p.name == "shadow"


def register(path: str = "", url: str = "", html: str = "", title: str = "", note: str = "") -> dict:
    item = {"id": uuid.uuid4().hex[:10], "ts": time.time(), "title": title, "note": note}
    if html:
        item.update(kind="html", html=html[:500_000], title=title or "HTML")
    elif url:
        url = str(url).strip()
        if not re.match(r"https?://[^\s/]", url, re.I):  # „javascript:…“ liefe sonst mit allen Rechten im Dashboard
            raise Eingabefehler(_t("Die Adresse muss mit http:// oder https:// beginnen."))
        item.update(kind="url", url=url, title=title or url)
    else:
        p = Path(path).expanduser().resolve()
        if _forbidden(p):
            raise Eingabefehler(_t("Diese Datei ist geschützt."))
        if not p.exists():
            raise Eingabefehler(_t("Datei nicht gefunden: {pfad}", pfad=p))
        if p.is_dir():
            alle = sorted(p.iterdir(), key=lambda f: (not f.is_dir(), f.name.lower()))  # Ordner zuerst
            item.update(kind="folder", path=str(p), title=title or p.name, mehr=max(0, len(alle) - 300),
                        files=[{"name": f.name, "dir": f.is_dir(), "size": f.stat().st_size if f.is_file() else 0, "kind": "folder" if f.is_dir() else kind_of(str(f))} for f in alle[:300]])
        else:
            item.update(kind=kind_of(str(p)), path=str(p), title=title or p.name, size=p.stat().st_size, ext=p.suffix.lower().lstrip("."),
                        mime=mimetypes.guess_type(str(p))[0] or "")
    with ablage.lock(FILE):
        items = _load()
        if item.get("path"):  # dieselbe Datei kurz hintereinander nochmal gezeigt → keine doppelte Karte
            for old in items[-20:]:
                if old.get("path") == item["path"] and time.time() - old.get("ts", 0) < 1800:
                    items.remove(old)
                    item["id"] = old["id"]
                    break
        items.append(item)
        _save(items)
    return item


def text_of(item: dict, limit: int = 300_000) -> str:
    """Anfang der Datei als Text. Ein Protokoll mit mehreren GB wird dafür nicht ganz gelesen."""
    from .dateien import _encoding
    with open(item["path"], "rb") as f:
        roh = f.read(limit * 4)
    text = roh.decode(_encoding(roh, whole=len(roh) < limit * 4), "replace").lstrip("\ufeff")
    return text if len(text) <= limit and len(roh) < limit * 4 else text[:limit] + "\n\n… " + _t("(hier gekürzt, die Datei ist länger)")


# ------------------------------------------------------------------ Webseiten aus dem Ordner
_EINGEBETTET = 12_000_000  # so viel Zubehör nimmt eine Seite höchstens mit


def seite(item: dict) -> str:
    """Webseite als ein Stück: Aussehen, Skripte und Bilder aus demselben Ordner kommen direkt hinein.
    So lässt sie sich eingesperrt zeigen und funktioniert trotzdem vollständig – auch auf dem Handy."""
    if not item.get("path"):
        return item.get("html") or ""
    datei = Path(item["path"])
    if datei.suffix.lower() not in KINDS["html"] or not datei.is_file():
        raise Eingabefehler(_t("Die Datei gibt es nicht mehr."))
    ordner, rest = datei.parent.resolve(), [_EINGEBETTET]

    def holen(adresse: str, von: Path = ordner) -> Path | None:
        """Zubehör neben der Seite – nie von außerhalb des Ordners, nie etwas Geschütztes."""
        ziel = re.split(r"[?#]", unquote(adresse.strip()))[0]
        if not ziel or re.match(r"[a-z][a-z0-9+.-]*:|//|#", adresse.strip(), re.I):
            return None
        p = (ordner / ziel.lstrip("/") if ziel.startswith("/") else von / ziel).resolve()
        if ordner not in p.parents or not p.is_file() or _forbidden(p) or p.stat().st_size > rest[0]:
            return None
        rest[0] -= p.stat().st_size
        return p

    def daten(p: Path) -> str:
        return f"data:{mimetypes.guess_type(p.name)[0] or 'application/octet-stream'};base64,{base64.b64encode(p.read_bytes()).decode()}"

    def css(text: str, von: Path) -> str:
        def bild(m):
            p = holen(m.group(2), von)
            return f'url("{daten(p)}")' if p else m.group(0)
        return re.sub(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", bild, text)

    def aussehen(m):
        ziel = re.search(r"""href\s*=\s*["']?([^"'\s>]+)""", m.group(0), re.I)
        p = holen(ziel.group(1)) if ziel and re.search(r"stylesheet", m.group(0), re.I) else None
        return f"<style>\n{css(p.read_text('utf-8', 'replace'), p.parent)}\n</style>" if p else m.group(0)

    def skript(m):
        p = holen(m.group(3))
        if not p:
            return m.group(0)
        return f"<script{m.group(1)}{m.group(4)}>\n" + p.read_text("utf-8", "replace").replace("</script", "<\\/script") + "\n</script>"

    def quelle(m):
        p = holen(m.group(3))
        return f'{m.group(1)}{m.group(2)}{daten(p)}{m.group(2)}' if p else m.group(0)
    html = datei.read_text("utf-8", "replace")
    html = re.sub(r"<link\b[^>]*>", aussehen, html, flags=re.I)
    html = re.sub(r"""<script\b([^>]*?)\ssrc\s*=\s*(["']?)([^"'\s>]+)\2([^>]*)>\s*</script>""", skript, html, flags=re.I)
    html = re.sub(r"""(<(?:img|source|video|audio|image|input)\b[^>]*?\s(?:src|poster|href|xlink:href)\s*=\s*)(["'])([^"'>]+)\2""", quelle, html, flags=re.I)
    return re.sub(r"(<style\b[^>]*>)(.*?)(</style>)", lambda m: m.group(1) + css(m.group(2), ordner) + m.group(3), html, flags=re.I | re.S)


async def office_pdf(item: dict) -> Path:
    """Word/Excel/PowerPoint → PDF (mit LibreOffice) für die Vorschau."""
    src = Path(item.get("path") or "")
    if not src.is_file():
        raise Eingabefehler(_t("Die Datei gibt es nicht mehr."))
    h = hashlib.sha1(f"{src}{src.stat().st_mtime}".encode()).hexdigest()[:16]
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / f"{h}.pdf"
    if out.exists():
        out.touch()  # zuletzt gebraucht
        return out
    from . import osapi
    office = osapi.libreoffice()
    if not office:
        raise Eingabefehler(_t("Für die Vorschau von Office-Dateien wird LibreOffice gebraucht (kostenlos). Öffne die Datei sonst oben mit einem Programm."))
    tmp = Path(tempfile.mkdtemp(prefix="umwandeln-", dir=CACHE))
    try:
        # Eigenes Profil: So klappt es auch, wenn LibreOffice gerade offen ist, und es fasst deine Einstellungen nicht an
        r = await prozesse.run([office, "--headless", "--norestore", f"-env:UserInstallation={(tmp / 'profil').as_uri()}", "--convert-to", "pdf", "--outdir", tmp, src], timeout=120)
        made = next(tmp.glob("*.pdf"), None)
        if not made:
            raise RuntimeError(_t("Die Umwandlung hat zu lange gedauert.") if r.timed_out else _t("LibreOffice konnte die Datei nicht umwandeln. Ist sie mit einem Passwort geschützt oder beschädigt?"))
        made.replace(out)
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, True)
    for alt in sorted(CACHE.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)[40:]:  # nur die letzten Vorschauen behalten
        alt.unlink(missing_ok=True)
    return out


async def show(a: dict, ctx=None) -> str:
    """Vom Agenten: etwas in der Anzeige zeigen."""
    from .tools import _path
    path = a.get("path") or ""
    if path and not path.startswith(("http://", "https://")):
        path = str(_path(path))
    elif path:
        a["url"] = path
        path = ""
    item = register(path=path, url=a.get("url", ""), html=a.get("html", ""), title=a.get("title", ""), note=a.get("note", ""))
    pub, geschickt = {k: v for k, v in item.items() if k != "html"}, False
    try:
        from .server import broadcast
        await broadcast({"type": "show", "item": pub})
    except Exception:
        swallowed()
    if ctx is not None:
        try:
            await ctx.emit({"type": "show", "item": pub, "depth": getattr(ctx, "depth", 0)})
        except Exception:
            swallowed()
        if settings.get("show.to_telegram", True) and item.get("path") and item["kind"] != "folder":
            from . import channels
            geschickt = await channels.datei_schicken(item["path"], item.get("title", ""))
    what = {"model3d": "3D-Modell (drehbar)", "image": "Bild", "video": "Video", "audio": "Audio", "pdf": "PDF", "office": "Office-Dokument",
            "table": "Tabelle", "markdown": "Dokument", "text": "Text/Code", "html": "HTML-Seite", "url": "Webseite", "folder": "Ordner"}.get(item["kind"], "Datei")
    return f"Wird jetzt im Dashboard unter „🖼️ Anzeige“ gezeigt: {what} – {item.get('title')}" + (" (und in den Chat geschickt)" if geschickt else "")
