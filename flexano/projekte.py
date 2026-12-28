"""Projekt-Baukasten: Flexano baut eigene Webseiten, Web-Apps, Spiele und Programme – testet sie selbst im Browser,
behebt Fehler, zeigt eine Vorschau und sichert jede Version.

Sicherheit: Projekte laufen abgeschottet (CSP-Sandbox = eigener, „leerer“ Ursprung). Ihr JavaScript kann Flexanos
Schnittstelle also NICHT bedienen. Jedes Projekt hat einen geheimen Link (auch fürs Handy im WLAN) – ohne Link kein Zugriff.
Spielstände/Einstellungen (localStorage) speichert Flexano pro Projekt.
"""
from __future__ import annotations
from .fehler import swallowed

import ast
import asyncio
import hashlib
import hmac
import io
import mimetypes
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

from . import ablage, osapi, probelauf, prozesse, schutz, store, versionen
from .config import DATA, settings
from .i18n import t as _t
from .tools import S, tool

MAX_FILES = 25
MAX_BYTES = 2_000_000
STORE_MAX = 1_000_000
BEILAGE_MAX = 100_000_000
INTERN = {"projekt.json", "_speicher.json"}
TEXT_EXT = {".html", ".htm", ".css", ".js", ".mjs", ".json", ".svg", ".txt", ".md", ".py", ".toml", ".csv", ".xml", ".webmanifest"}
DATEN_EXT = {".json", ".svg", ".txt", ".md", ".csv", ".xml"}  # davon sieht die KI bei großen Dateien nur den Anfang
# Abgeschottet: eigener „leerer“ Ursprung → das Projekt-JavaScript kann Flexanos Schnittstelle nicht bedienen
KOPF = {"Content-Security-Policy": "sandbox allow-scripts allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox allow-pointer-lock "
                                   "allow-downloads allow-orientation-lock allow-presentation",
        "Access-Control-Allow-Origin": "*",  # sonst darf das Projekt nicht einmal seine eigenen Module, Schriften und Daten laden
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def root() -> Path:
    d = Path(settings.get("tools.workdir") or (Path.home() / "Flexano")).expanduser() / "Projekte"
    d.mkdir(parents=True, exist_ok=True)
    return d


slug = versionen.kurzname


def pdir(name: str) -> Path:
    return root() / slug(name)


# ------------------------------------------------------------------ Geheimer Link
def _key() -> bytes:
    f = DATA / "projekte.key"
    try:
        k = f.read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        k = ""
    if len(k) < 32:  # fehlt, oder beim Schreiben ging der Strom aus
        k = secrets.token_hex(32)
        ablage.write_text(f, k, private=True, durable=True)
    return k.encode()


def token(name: str) -> str:
    return hmac.new(_key(), slug(name).encode(), hashlib.sha256).hexdigest()[:20]


def link(name: str, absolute: bool = False) -> str:
    rel = f"/projekte/{slug(name)}-{token(name)}/"
    if not absolute:
        return rel
    host = settings.get("server.host") or "127.0.0.1"
    port = int(settings.get("server.port") or 8765)
    if host in ("0.0.0.0", "::"):
        from .grundlagen import own_ip
        host = own_ip()
    return f"http://{host}:{port}{rel}"


def resolve(key: str) -> Path | None:
    """„name-token“ aus dem Link → Projektordner (nur mit richtigem Token)."""
    m = re.fullmatch(r"([a-z0-9-]{1,40})-([0-9a-f]{20})", key or "")
    if not m or not hmac.compare_digest(m.group(2), token(m.group(1))):
        return None
    d = root() / m.group(1)
    return d if d.is_dir() else None


def start_file(d: Path) -> str:
    """Startdatei: index.html – sonst die größte HTML-Datei (falls von Hand angelegt)."""
    if (d / "index.html").exists():
        return "index.html"
    htmls = sorted((f for f in d.glob("*.htm*") if f.is_file()), key=lambda f: f.stat().st_size, reverse=True)
    return htmls[0].name if htmls else ""


def guard_write(path: Path) -> str:
    """Neue Projekte nur über project_build (dann wird getestet, gesichert, abgeschottet). Vorhandene darf man bearbeiten."""
    try:
        rel = path.resolve().relative_to(root().resolve())
    except (ValueError, OSError):
        return ""
    if not rel.parts or len(rel.parts) < 2 and not path.suffix:
        return ""
    if (root() / rel.parts[0] / "projekt.json").exists():
        return ""
    return ("Neue Webseiten, Spiele und Programme bitte mit project_build bauen (testet im Browser, bessert nach, sichert Versionen) – "
            "nicht von Hand in den Projekte-Ordner schreiben.")


# ------------------------------------------------------------------ Dateien und Angaben
def meta(d: Path) -> dict:
    return ablage.read_json(d / "projekt.json", {}, dict)


def _online(d: Path, **neu):
    with ablage.lock(d / "projekt.json"):
        m = meta(d)
        m.setdefault("online", {}).update(neu)
        ablage.write_json(d / "projekt.json", m)


def alle_dateien(d: Path) -> dict[str, Path]:
    """Alles, was zum Projekt gehört, auch Bilder, Töne und Schriften – ohne Flexanos eigene Angaben."""
    return {rel: p for rel, p in versionen.dateien(d).items() if rel not in INTERN}


def quelltexte(d: Path) -> dict[str, str]:
    """Die Textdateien, die eine KI lesen und ändern kann. Große Datendateien gehören nicht dazu."""
    out = {}
    for rel, p in alle_dateien(d).items():
        art = p.suffix.lower()
        if art in TEXT_EXT and p.stat().st_size < (20_000 if art in DATEN_EXT else 400_000):
            out[rel] = p.read_text("utf-8", "replace")
    return out


def all_projects() -> list[dict]:
    out = []
    for d in root().iterdir():
        if not (d / "projekt.json").is_file():
            continue
        m = meta(d)
        wunsch, *aenderungen = str(m.get("request") or "").split("\n\nÄNDERUNG: ")
        out.append({"name": d.name, "title": m.get("title") or d.name, "kind": m.get("kind", "web"), "request": wunsch, "aenderung": aenderungen[-1] if aenderungen else "",
                    "updated": m.get("updated", 0), "versions": len(versionen.liste(d)), "link": link(d.name), "path": str(d),
                    "preview": (d / ".vorschau.png").exists(), "online": {k: v for k, v in (m.get("online") or {}).items() if k in ("github", "netlify") and v}})
    return sorted(out, key=lambda p: -p["updated"])


def versions(name: str) -> list[str]:
    return versionen.liste(pdir(name))


def rollback(name: str) -> str:
    d = pdir(name)
    m = meta(d)
    text = versionen.zurueck(d, "projekt", "projekt.json", m.get("title") or d.name, lambda rel: Path(rel).suffix.lower() in TEXT_EXT)
    if m.get("online"):  # wo es veröffentlicht ist, hat mit der Fassung nichts zu tun
        _online(d, **m["online"])
    return text


# ------------------------------------------------------------------ Erzeugen
RULES_WEB = """Du baust eine fertige, schöne, funktionierende Webseite / Web-App / ein Browser-Spiel.
- Reines HTML/CSS/JavaScript ohne Build-Schritt. Einstieg: index.html. Weitere Dateien (style.css, game.js …) relativ verlinken.
- Skripte als normales <script src="…">, keine ES-Module (die gehen beim Öffnen per Doppelklick nicht).
- Bibliotheken nur, wenn sie wirklich helfen, per <script src> von https://cdn.jsdelivr.net oder https://cdnjs.cloudflare.com mit fester Version.
- Spiele: <canvas> oder DOM, Steuerung mit Tastatur UND Maus/Touch (Handy!), Start-/Neustart-Knopf, Punktestand, Spielende.
- Highscore/Einstellungen in localStorage (wird automatisch pro Projekt gespeichert). Die Seite läuft abgeschottet: Cookies, IndexedDB,
  Service-Worker und Web-Worker aus eigenen Dateien gehen nicht.
- Bilder/Grafiken: als SVG/Canvas/CSS selbst zeichnen, Emojis oder die Dateien, die laut Aufgabe schon im Projekt liegen – nie Bilddateien erfinden.
- Modernes, ansprechendes Design mit gut lesbaren Kontrasten, passt sich an Handy (ab 360 px, <meta name="viewport">) und PC an,
  Texte auf Deutsch (außer anders gewünscht).
- Keine Dateien/Adressen von Flexano aufrufen, keine Tracker, keine Formulare an fremde Server, keine Schlüssel oder Passwörter im Code.
- Keine Platzhalter („hier kommt …“): alles muss echt funktionieren."""

RULES_PY = """Du baust ein fertiges, funktionierendes Python-Programm.
- Einstieg: main.py (mit if __name__ == "__main__":). Python 3.10+.
- Fenster-Programme mit tkinter (ist immer dabei), sonst Kommandozeile. Bevorzugt nur Standardbibliothek.
  Zusatzpakete nur, wenn nötig – dann in requirements.txt (eine Zeile pro Paket).
- Ordentliche Fehlermeldungen, Texte auf Deutsch (außer anders gewünscht). Keine Platzhalter: alles muss echt funktionieren.
- Liest/schreibt nur Dateien, die der Nutzer auswählt bzw. im eigenen Ordner. Keine Schlüssel oder Passwörter im Code."""

FORMAT = """Halte den Code kompakt (kein unnötiger Kommentar-Ballast). {was} Die Startdatei heißt {main}, Verweise immer relativ ohne „/“ am Anfang. Genau so:
### pfad/datei.ext
```sprache
…Inhalt…
```
Enthält eine Datei selbst Zeilen mit ```, nimm für ihren Block ```` als Rahmen. Zuerst eine Zeile TITEL: <kurzer Name des Projekts>. Sonst keine Erklärungen."""
WAS_NEU = "Gib JEDE Datei vollständig zurück."
WAS_AENDERN = ("Gib nur die Dateien zurück, die sich ändern oder neu dazukommen – diese aber VOLLSTÄNDIG, nie nur Ausschnitte oder „… bleibt wie bisher“. "
               "Alle anderen bleiben von selbst, wie sie sind. Soll eine Datei weg: eine Zeile LÖSCHEN: pfad/datei.ext.")

FILE_RE = re.compile(r"((?:\.{1,2}/)*[\w][\w./-]*\.(?:html?|css|js|mjs|json|svg|txt|md|py|toml|csv|xml|webmanifest))\b", re.I)
DEFAULT_NAME = {"html": "index.html", "css": "style.css", "javascript": "script.js", "js": "script.js", "python": "main.py",
                "py": "main.py", "json": "data.json", "svg": "bild.svg"}
_BLOCK = re.compile(r"^[ \t]*(`{3,})([^\n`]*)\n(.*?)\n[ \t]*\1[ \t]*$", re.S | re.M)
# „// … Rest wie bisher“: Das Modell hat sich Arbeit gespart, der Datei fehlt ein Teil
_LUECKE = re.compile(r"^[ \t]*(?://|#|/\*|<!--)?[ \t]*(?:\.\.\.|…)[^\n]{0,80}?\b(?:rest\w*|bleib\w*|unverändert|gleich|wie (?:bisher|oben|vorher)|existing|unchanged|same|"
                     r"remaining|bestehend\w*|bisherig\w*)\b|"
                     r"(?://|#|/\*|<!--)[ \t]*(?:rest of (?:the |your )?(?:code|file|script)|restliche\w* (?:code|datei|inhalt)|(?:existing|bestehender|bisheriger) code)\b", re.I | re.M)


def _safe(rel: str) -> str:
    rel = rel.strip().replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel or ".." in rel.split("/"):
        return ""
    while rel.startswith("./"):
        rel = rel[2:]
    return "" if rel in INTERN or rel.startswith(".") or "/." in rel else rel


def _dateiname(davor: str, info: str) -> str:
    """Wie heißt die Datei in diesem Codeblock? Steht in seiner ersten Zeile oder in einer der beiden Zeilen davor."""
    for zeile in (info, *reversed([z for z in davor.splitlines() if z.strip()][-2:])):
        if hit := FILE_RE.search(zeile.replace("`", " ").replace("*", " ")):
            return hit.group(1)
    return ""


def parse_files(text: str) -> tuple[str, dict[str, str]]:
    """Dateien aus der KI-Antwort holen – egal ob „### datei“, „**datei**“, „datei:“ oder ```html index.html."""
    text = text or ""
    title = (re.search(r"TITEL:\s*\**(.+?)\**\s*$", text, re.M) or [None, ""])[1].strip()[:60]
    files: dict[str, str] = {}
    ende = 0
    for m in _BLOCK.finditer(text):
        info, body = m.group(2).strip(), m.group(3)
        name = _dateiname(text[ende:m.start()], info)
        ende = m.end()
        if not name:
            name = DEFAULT_NAME.get((info.split() or [""])[0].lower(), "")
            if not name or name in files:
                continue
        rel = _safe(name)
        if rel and rel not in files:
            files[rel] = body
    return title, dict(list(files.items())[:MAX_FILES])


def _angefangen(text: str) -> str:
    """Name der Datei, die am Ende der Antwort abgeschnitten wurde ('' = alles vollständig)."""
    rest = _BLOCK.sub("\n", text or "")
    m = re.search(r"^[ \t]*`{3,}([^\n`]*)$", rest, re.M)
    return _safe(_dateiname(rest[:m.start()], m.group(1))) if m else ""


def tidy(files: dict[str, str], kind: str) -> dict[str, str]:
    """Typische KI-Fehler gerade biegen: Startdatei anders genannt, Pfade mit „/“ am Anfang (gehen im Projekt-Link nicht)."""
    files = dict(files)
    main = "main.py" if kind == "python" else "index.html"
    ext = ".py" if kind == "python" else (".html", ".htm")
    if main not in files:
        cands = [k for k in files if k.lower().endswith(ext)]
        if cands:
            old = max(cands, key=lambda k: len(files[k]))
            files[main] = files.pop(old)
            for k in files:
                files[k] = files[k].replace(f'"{old}"', f'"{main}"').replace(f"'{old}'", f"'{main}'")
    if kind != "python":
        for k in list(files):
            txt = files[k]
            for f in files:
                for q in ('"', "'", "("):
                    txt = txt.replace(f"{q}/{f}", f"{q}{f}")
            files[k] = txt
    return files


def guess_kind(request: str) -> str:
    r = request.lower()
    if re.search(r"\bpython|\btkinter\b", r):
        return "python"
    if re.search(r"webseite|website|web-?app|homepage|browser|\bhtml|javascript|\bspiel|\bgame", r):
        return "web"
    if re.search(r"\bskripte?s?\b|\bscripts?\b|kommandozeile|konsole|\bcli\b|\.exe\b|desktop-?\s?(?:programm|app|anwendung)|windows-?programm", r):
        return "python"
    return "web"


def missing_refs(files: dict[str, str], kind: str, da: set[str] | frozenset = frozenset()) -> list[str]:
    """Dateien, auf die verwiesen wird, die aber fehlen (z. B. weil die KI-Antwort zu lang war und abgeschnitten wurde). da: liegt schon im Projekt."""
    main = "main.py" if kind == "python" else "index.html"
    out = [] if main in files else [main]
    if kind == "python":
        return out
    for name, txt in files.items():
        if not name.endswith((".html", ".htm", ".css", ".js", ".mjs")):
            continue
        refs = re.findall(r"""(?:src|href)\s*=\s*["']([^"'#?]+)["']""", txt) + re.findall(r"""import\s[^;]*?from\s*["'](\.{1,2}/[^"']+)["']""", txt)
        base = name.rsplit("/", 1)[0] + "/" if "/" in name else ""
        for r in refs:
            if re.match(r"^[a-z][\w+.-]*:|^//|^/", r, re.I):
                continue
            rel = _safe(base + r.lstrip("./") if not r.startswith("../") else r)
            if rel and rel not in files and rel not in da and rel not in out and "." + rel.rsplit(".", 1)[-1].lower() in TEXT_EXT:
                out.append(rel)
    return out[:6]


def _beschreibe(rel: str, p: Path) -> str:
    """Eine Zeile über eine Datei, die im Projekt liegt, für die KI."""
    art, groesse = (mimetypes.guess_type(p.name)[0] or "").split("/")[0], p.stat().st_size
    if p.suffix.lower() in TEXT_EXT:
        with open(p, encoding="utf-8", errors="replace") as f:
            anfang = f.read(700)
        return f"- {rel} ({groesse // 1024 + 1} KB), beginnt so:\n{anfang}" + (" …" if groesse > 700 else "")
    if art == "image":
        try:
            from PIL import Image
            with Image.open(p) as im:
                return f"- {rel} (Bild, {im.width}×{im.height})"
        except Exception:
            swallowed()
    return f"- {rel} ({ {'image': 'Bild', 'audio': 'Ton', 'video': 'Video', 'font': 'Schrift'}.get(art, 'Datei')}, {groesse // 1024 + 1} KB)"


async def generate(kind: str, request: str, current: dict | None, error: str, extra: dict[str, Path] | None = None) -> tuple[str, dict]:
    """→ (Titel, alle Textdateien des Projekts danach). Was die KI nicht nennt, bleibt, wie es war. extra: was sonst noch im Projekt liegt."""
    from .devkit import _ask
    current, extra = dict(current or {}), extra or {}
    regeln = (RULES_PY if kind == "python" else RULES_WEB) + "\n\n" + FORMAT.format(was=WAS_AENDERN if current else WAS_NEU, main="main.py" if kind == "python" else "index.html")
    user = f"AUFGABE: {request}"
    if extra:
        user += "\n\nDIESE DATEIEN LIEGEN SCHON IM PROJEKT (unter genau diesen Namen benutzen, nicht zurückgeben):\n" + "\n".join(_beschreibe(k, p) for k, p in list(extra.items())[:40])
    if current:
        user += "\n\nBISHERIGER STAND:\n" + "\n\n".join(f"### {k}\n```\n{v}\n```" for k, v in current.items())
    if error:
        user += f"\n\nBEIM TESTEN GEFUNDEN – bitte beheben:\n{error[:3500]}"
    antwort = await _ask(regeln, user)
    title, neu = parse_files(antwort)
    halb = [k for k, v in neu.items() if len(v) < len(current.get(k, "")) and _LUECKE.search(v)]
    if offen := _angefangen(antwort):
        halb.append(offen)
    files = current | {k: v for k, v in neu.items() if k not in halb}
    for k in re.findall(r"^[ \t*-]*LÖSCHEN:\s*`?([^\s`]+)`?\s*$", _BLOCK.sub("", antwort or ""), re.M):
        files.pop(_safe(k), None)
    if not neu and not halb:
        return title, {}
    files = tidy(files, kind)
    # Was nur halb ankam oder ganz fehlt, einzeln nachholen
    for _ in range(2):
        need = list(dict.fromkeys([*halb, *missing_refs(files, kind, set(extra))]))
        if not need:
            break
        for name in need:
            ctx = "\n\n".join(f"### {k}\n```\n{v[:12000]}\n```" for k, v in files.items() if k != name or k in halb)
            _, one = parse_files(await _ask(regeln, f"{user}\n\nSCHON FERTIG:\n{ctx}\n\nGib jetzt NUR die Datei {name} vollständig zurück "
                                                    f"(### {name} + Codeblock), passend zu den fertigen Dateien."))
            body = one.get(name) or (next(iter(one.values())) if len(one) == 1 else "")
            if body:
                files[name] = body
        halb = []
        files = tidy(files, kind)
    return title, files


# ------------------------------------------------------------------ Testen
SHIM = """<script>/* Flexano: Speicher für abgeschottete Projekte */(function(){var D={};try{var x=new XMLHttpRequest();x.open('GET','_speicher',false);x.send();if(x.status==200)D=JSON.parse(x.responseText||'{}')||{}}catch(e){}
var T=null;function save(){clearTimeout(T);T=setTimeout(function(){try{fetch('_speicher',{method:'POST',body:JSON.stringify(D),keepalive:true})}catch(e){}},300)}
function mk(p){var o={getItem:function(k){k=p+k;return Object.prototype.hasOwnProperty.call(D,k)?D[k]:null},setItem:function(k,v){D[p+k]=String(v);save()},
removeItem:function(k){delete D[p+k];save()},clear:function(){Object.keys(D).forEach(function(k){if(k.indexOf(p)==0)delete D[k]});save()},
key:function(i){return Object.keys(D).filter(function(k){return k.indexOf(p)==0}).map(function(k){return k.slice(p.length)})[i]||null}};
Object.defineProperty(o,'length',{get:function(){return Object.keys(D).filter(function(k){return k.indexOf(p)==0}).length}});return o}
var ok=true;try{window.localStorage.getItem('x')}catch(e){ok=false}
if(!ok){try{Object.defineProperty(window,'localStorage',{value:mk('l:'),configurable:true});Object.defineProperty(window,'sessionStorage',{value:mk('s:'),configurable:true})}catch(e){}}})();</script>"""

_INHALT = """() => ({text: (document.body && document.body.innerText || '').trim().length, flaeche: document.querySelectorAll('canvas').length,
  teile: document.body ? document.body.querySelectorAll('*').length : 0, handy: !!document.querySelector('meta[name=viewport]')})"""
_ZU_BREIT = """() => { const b = document.documentElement, w = innerWidth; if (b.scrollWidth <= w + 8) return '';
  const weit = (x) => x.getBoundingClientRect().right, e = [...document.body.querySelectorAll('*')].filter((x) => weit(x) > w + 8 && x.offsetWidth).sort((x, y) => weit(y) - weit(x))[0];
  const k = e && typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\\s+/)[0] : '';
  return `${b.scrollWidth} statt ${w} Pixel` + (e ? `, am weitesten ragt <${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''}${k}> hinaus` : ''); }"""


def inject(html: str) -> str:
    m = re.search(r"<head[^>]*>", html, re.I)
    if m:
        return html[:m.end()] + SHIM + html[m.end():]
    return SHIM + html


async def _ausprobieren(buehne, start: str, fehler: list[str]) -> bytes:
    """Seite öffnen und benutzen wie ein Mensch: ansehen, klicken, Tasten drücken, dann noch einmal in Handy-Breite. → Bild für die Vorschau"""
    basis = buehne.adresse + "p/"
    page = await buehne.seite(1100, 750)
    kurz = lambda t: str(t).replace(basis, "")

    def antwort(r):
        if r.status >= 400 and "favicon" not in r.url:
            fehler.append(f"Datei fehlt ({r.status}): {kurz(r.url)}" if r.url.startswith(basis) else f"Adresse antwortet mit Fehler {r.status}: {r.url[:200]}")

    def konsole(m):
        if m.type == "error" and not m.text.startswith("Failed to load resource"):  # das melden antwort() und nicht_geladen() genauer
            ort = m.location or {}
            fehler.append(f"Konsole: {kurz(m.text)}" + (f" ({kurz(ort['url'])} Zeile {ort.get('lineNumber', 0) + 1})" if str(ort.get("url") or "").startswith(basis) else ""))

    def nicht_geladen(r):
        if "ERR_ABORTED" not in (r.failure or "") and "favicon" not in r.url:
            fehler.append(f"Ließ sich nicht laden: {kurz(r.url)[:200]} ({r.failure})")
    page.on("pageerror", lambda e: fehler.append("JavaScript-Fehler: " + kurz(" ".join((getattr(e, "stack", "") or str(e)).split("\n")[:3]))))
    page.on("console", konsole)
    page.on("response", antwort)
    page.on("requestfailed", nicht_geladen)
    await page.goto(basis + quote(start), wait_until="load", timeout=30000)
    await page.wait_for_timeout(1200)
    info = await page.evaluate(_INHALT)
    bild = await page.screenshot()
    if info["text"] < 3 and not info["flaeche"] and info["teile"] < 3 or _einfarbig(bild):
        fehler.append("Die Seite ist leer – nichts wird angezeigt.")
    knoepfe = page.locator("button:visible, [role=button]:visible, input[type=button]:visible")
    for i in range(min(3, await knoepfe.count())):
        try:
            await knoepfe.nth(i).click(timeout=1200)
            await page.wait_for_timeout(200)
        except Exception:
            swallowed()  # verdeckt oder wieder verschwunden
    await page.mouse.click(550, 375)
    for k in ("Space", "ArrowRight", "ArrowUp", "ArrowLeft", "Enter"):
        await page.keyboard.press(k)
        await page.wait_for_timeout(120)
    await page.wait_for_timeout(500)
    if info["flaeche"] and not _einfarbig(jetzt := await page.screenshot()):
        bild = jetzt  # ein Spiel sieht man besser, wenn es läuft
    if not info["handy"]:
        fehler.append("Fürs Handy fehlt <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> – ohne das ist dort alles winzig.")
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.wait_for_timeout(300)
    if zu_breit := await page.evaluate(_ZU_BREIT):
        fehler.append(f"Auf dem Handy ist die Seite zu breit ({zu_breit}).")
    return bild


def _einfarbig(png: bytes) -> bool:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            return len(im.convert("RGB").getcolors(1_000_000) or [1, 2]) < 2
    except Exception:
        swallowed()
        return False


async def test_web(d: Path, extra: dict[str, Path] | None = None) -> dict:
    """Projekt in einem unsichtbaren Browser ausprobieren, unter denselben Bedingungen wie später beim Nutzer (abgeschottet).
    extra: Dateien, die dazugehören, aber woanders liegen. → {"errors", "shot", "note"}"""
    rep = {"errors": [], "shot": "", "note": ""}
    start = start_file(d)
    if not start:
        rep["errors"].append("index.html fehlt")
        return rep
    fehler: list[str] = []
    try:
        async with probelauf.offen({"/p/": d, **{f"/p/{rel}": p for rel, p in (extra or {}).items()}}, internet=True, kopf=KOPF, html=inject) as buehne:
            bild = await asyncio.wait_for(_ausprobieren(buehne, start, fehler), 75)
        (d / ".vorschau.png").write_bytes(bild)
        rep["shot"] = str(d / ".vorschau.png")
    except probelauf.KeinBrowser as e:
        rep["note"] = _t("{e} Deshalb habe ich nur die Dateien geprüft.", e=e)
    except Exception as e:
        if isinstance(e, asyncio.TimeoutError) or type(e).__name__ == "TimeoutError":
            fehler.append("Die Seite reagiert nicht mehr oder lädt endlos (Endlosschleife? Warten auf eine Adresse, die nicht antwortet?).")
        else:
            rep["note"] = _t("Der Browser-Test brach ab: {e}", e=str(e)[:150])
    rep["errors"] = [e[:400] for e in dict.fromkeys(fehler)][:15]
    return rep


# Paketname, wenn er anders heißt als das, was man importiert
_PAKET = {"pil": "pillow", "cv2": "opencv-python", "yaml": "pyyaml", "bs4": "beautifulsoup4", "sklearn": "scikit-learn", "skimage": "scikit-image", "serial": "pyserial",
          "dateutil": "python-dateutil", "docx": "python-docx", "pptx": "python-pptx", "fitz": "pymupdf", "crypto": "pycryptodome", "dotenv": "python-dotenv", "wx": "wxpython",
          "gi": "pygobject", "mpl_toolkits": "matplotlib", "win32api": "pywin32", "win32con": "pywin32", "win32gui": "pywin32", "win32com": "pywin32", "pythoncom": "pywin32"}


def anforderungen(d: Path) -> list[str]:
    f = d / "requirements.txt"
    zeilen = f.read_text("utf-8", "replace").splitlines() if f.is_file() else []
    return [re.sub(r"\s+", "", z.split("#")[0].split(";")[0]) for z in zeilen if z.split("#")[0].strip()]


def _importe(baum: ast.AST) -> set[str]:
    """Was das Programm unbedingt braucht (ein Import in try … except darf fehlen)."""
    out: set[str] = set()
    offen: list[ast.AST] = [baum]
    while offen:
        k = offen.pop()
        if isinstance(k, ast.Import):
            out |= {a.name.split(".")[0] for a in k.names}
        elif isinstance(k, ast.ImportFrom) and k.module and not k.level:
            out.add(k.module.split(".")[0])
        elif not isinstance(k, ast.Try):
            offen += ast.iter_child_nodes(k)
    return out


async def test_python(d: Path) -> dict:
    rep = {"errors": [], "shot": "", "note": ""}
    if not (d / "main.py").exists():
        rep["errors"].append("main.py fehlt")
        return rep
    programme = {rel: p for rel, p in alle_dateien(d).items() if p.suffix == ".py"}
    eigene, gebraucht = {rel.split("/")[0].removesuffix(".py") for rel in programme}, set()
    for rel, f in programme.items():
        try:
            gebraucht |= _importe(ast.parse(f.read_text("utf-8")))
        except (SyntaxError, ValueError) as e:
            rep["errors"].append(f"Syntaxfehler in {rel} Zeile {getattr(e, 'lineno', '?')}: {getattr(e, 'msg', e)}")
    from .featurebau import PKG_RE
    pakete = anforderungen(d)
    if bad := [z for z in pakete if not PKG_RE.match(z)]:
        rep["errors"].append("Ungültige Einträge in requirements.txt: " + ", ".join(bad))
    norm = lambda n: re.sub(r"[-_.]+", "-", re.split(r"[\[<>=!~]", n)[0]).lower()
    da = {norm(p) for p in pakete}
    fehlt = sorted(m for m in gebraucht - eigene - set(sys.stdlib_module_names) if norm(m) not in da and _PAKET.get(m.lower(), "") not in da)
    if fehlt:
        rep["errors"].append("Diese Pakete werden benutzt, stehen aber nicht in requirements.txt: " + ", ".join(_PAKET.get(m.lower(), m) for m in fehlt))
    rep["note"] = _t("Ich habe den Code geprüft, aber nicht gestartet. Starten geht mit project_run.")
    return rep


async def vision_check(shot: str, request: str) -> str:
    """Ein Bild-Modell schaut aufs Vorschaubild: sieht das aus wie gewünscht? ('' = passt / nicht prüfbar)"""
    try:
        from . import features
        txt = await features.describe_images([features.image_from_file(shot)],
                                             f"Das ist ein Bildschirmfoto einer gerade gebauten App. Gewünscht war: „{versionen.kuerzen(request, 700)}“. "
                                             "Antworte NUR mit OK, wenn es ordentlich aussieht und zum Wunsch passt. Sonst nenne kurz die "
                                             "sichtbaren Probleme (z. B. leer, kaputtes Layout, Text überlappt, fehlt etwas Wichtiges).")
    except Exception:
        return ""
    t = (txt or "").strip()
    return "" if not t or re.match(r"\W*OK\b", t, re.I) or t.startswith("(") else t[:800]


# ------------------------------------------------------------------ Bauen (erzeugen → testen → nachbessern)
def _beilage(p: Path, ordner: Path) -> Path:
    """Kopie eines Anhangs fürs Projekt. Fotos werden für Webseiten verkleinert und verlieren dabei ihre Aufnahmedaten (Ort!)."""
    name = re.sub(r"[^\w.-]+", "-", p.name).strip("-.") or "datei"
    ziel = ablage.freier_platz(ordner, name)
    if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
        try:
            from PIL import Image, ImageOps
            with Image.open(p) as im:
                if not getattr(im, "is_animated", False):
                    art = im.format
                    im = ImageOps.exif_transpose(im)
                    im.thumbnail((2000, 2000))
                    im.info.pop("exif", None)
                    im.save(ziel, art, **({"quality": 88} if art in ("JPEG", "WEBP") else {"optimize": True}))
                    return ziel
        except Exception:
            swallowed()  # dann eben unverändert
    shutil.copyfile(p, ziel)
    return ziel


def _schreiben(d: Path, files: dict[str, str], vorher: dict[str, str]):
    """Nur anfassen, was sich geändert hat. Gelöscht wird nur, was die KI ausdrücklich weghaben wollte."""
    for rel in vorher:
        if rel not in files:
            (d / rel).unlink(missing_ok=True)
    for rel, txt in files.items():
        f = (d / rel).resolve()
        if d.resolve() in f.parents and vorher.get(rel) != txt:
            ablage.write_text(f, txt)


async def build(request: str, name: str = "", kind: str = "", emit=None, rounds: int = 3, beilagen: list[Path] | None = None) -> dict:
    from .providers import ProviderError
    say = emit or (lambda ev: asyncio.sleep(0))
    alt = pdir(name) if name and pdir(name).is_dir() else None
    m = meta(alt) if alt else {}
    kind = kind if kind in ("web", "python") else (m.get("kind") or guess_kind(request))
    vorher = quelltexte(alt) if alt else {}
    auftrag = versionen.mit_aenderung(m.get("request", ""), request) if alt else request
    files, title, error, angesehen = dict(vorher), m.get("title", ""), "", False
    bestes: tuple[dict, dict, bytes] | None = None
    with tempfile.TemporaryDirectory(prefix="flexano-bau-", ignore_cleanup_errors=True) as ort:
        extra = {rel: p for rel, p in alle_dateien(alt).items() if rel not in vorher} if alt else {}
        neu = {}
        for p in beilagen or []:
            q = await asyncio.to_thread(_beilage, p, Path(ort) / "dateien")
            rel, n = f"dateien/{q.name}", 2
            while rel in extra or rel in vorher:
                rel, n = f"dateien/{q.stem}-{n}{q.suffix}", n + 1
            neu[rel] = q
        extra |= neu
        for r in range(1, rounds + 1):
            await say({"type": "status", "text": "🛠 " + (_t("Projekt: Runde {n} – baue …", n=r) if r == 1 else _t("Projekt: Runde {n} – bessere nach …", n=r))})
            try:
                t, stand = await generate(kind, auftrag, files, error, extra)
            except ProviderError:
                if bestes:
                    break  # kein Modell mehr frei: lieber den guten Stand abliefern als gar nichts
                raise
            title = title or t
            if not stand:
                error = "Es kam keine Datei zurück. Halte dich genau an das Format (### datei + Codeblock)."
                continue
            if sum(len(v) for v in stand.values()) > MAX_BYTES:
                error = "Zu groß – bitte schlanker (unter 2 MB Text)."
                continue
            files = stand
            hier = Path(ort) / f"runde{r}"
            hier.mkdir()
            _schreiben(hier, files, {})
            await say({"type": "status", "text": "🧪 " + (_t("Projekt: Teste im Browser (Runde {n}) …", n=r) if kind == "web" else _t("Projekt: Prüfe Code …"))})
            rep = await (test_web(hier, extra) if kind == "web" else test_python(hier))
            if not rep["errors"] and rep.get("shot") and r < rounds and not angesehen and settings.get("projekte.vision_check", True):
                angesehen = True  # das Aussehen nur einmal prüfen lassen
                if look := await vision_check(rep["shot"], auftrag):
                    rep["errors"].append("Aussehen: " + look)
            if not bestes or len(rep["errors"]) <= len(bestes[1]["errors"]):
                bestes = (files, rep, Path(rep["shot"]).read_bytes() if rep.get("shot") else b"")
            if not rep["errors"]:
                break
            error = "\n".join(rep["errors"])
        if not bestes:
            return {"ok": False, "error": error or _t("Nichts gebaut.")}
        files, rep, bild = bestes
        title = title or request[:40]
        d = alt or versionen.freier_ordner(root(), slug(name or title))

        def ablegen():
            if alt:
                versionen.sichern(d)
            _schreiben(d, files, vorher)
            for rel, p in neu.items():
                (d / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, d / rel)
            if bild:
                ablage.write_bytes(d / ".vorschau.png", bild)
            jetzt = time.time()
            ablage.write_json(d / "projekt.json", {**m, "title": title, "kind": kind, "request": auftrag, "created": m.get("created", jetzt), "updated": jetzt})
        await asyncio.to_thread(ablegen)
    store.log(f"Projekt „{title}“ {'geändert' if alt else 'gebaut'} ({len(files) + len(extra)} Dateien)")
    return {"ok": True, "name": d.name, "title": title, "kind": kind, "files": sorted([*files, *extra]), "path": str(d),
            "problems": rep["errors"], "note": rep.get("note", ""), "link": link(d.name), "changed": bool(alt)}


# ------------------------------------------------------------------ Werkzeuge für die KI
def _gibt_es(a) -> Path | None:
    d = pdir(str(a.get("name") or ""))
    return d if (d / "projekt.json").exists() else None


def _unbekannt(a) -> str:
    return f"Projekt „{a.get('name')}“ gibt es nicht (project_list)."


@tool("project_build", "plugins",
      "Baut ein EIGENES PROJEKT für den Nutzer: Webseite, Web-App, Browser-Spiel, Rechner, Quiz, Präsentation, Dashboard … "
      "(kind=web) oder ein Python-Programm mit Fenster/Kommandozeile (kind=python). Schreibt den Code, testet ihn selbst im "
      "Browser (klickt, drückt Tasten, prüft Fehler, Handy-Ansicht und Aussehen), bessert nach und zeigt eine Vorschau. Zum ÄNDERN eines "
      "Projekts name aus project_list angeben. Fotos, Logos, Musik oder Daten des Nutzers einbauen: files=Pfade. "
      "(Für neue Flexano-Funktionen dagegen: feature_build.)",
      {"request": S("Was gebaut/geändert werden soll – möglichst genau (Inhalt, Aussehen, Steuerung …)"),
       "name": S("Nur zum Ändern: Name des vorhandenen Projekts"), "kind": S("web (Standard) oder python"),
       "files": {"type": "array", "items": {"type": "string"}, "description": "Pfade von Dateien, die ins Projekt sollen (Bilder, Töne, Daten)"}}, ["request"])
async def t_project_build(a, ctx):
    from .tools import _path
    mit = a.get("files") or []
    beilagen = [_path(str(p)) for p in ([mit] if isinstance(mit, str) else mit)]
    for p in beilagen:
        if not p.is_file():
            return _t("Die Datei „{name}“ gibt es nicht.", name=p.name)
        if p.stat().st_size > BEILAGE_MAX:
            return _t("„{name}“ ist mit über 100 MB zu groß für ein Projekt.", name=p.name)
    r = await build(str(a["request"]), str(a.get("name") or ""), str(a.get("kind") or ""), getattr(ctx, "emit", None), beilagen=beilagen)
    if not r.get("ok"):
        return _t("Das Projekt ließ sich nicht bauen: {grund}", grund=r.get("error"))
    lines = [f"✅ Projekt „{r['title']}“ {'geändert' if r['changed'] else 'gebaut'} (Name: {r['name']}, {len(r['files'])} Dateien: "
             f"{', '.join(r['files'][:8])}). Ordner: {r['path']}"]
    if r["kind"] == "web":
        lines.append(f"Vorschau/Link: {r['link']}" + (f" · im WLAN/Handy: {link(r['name'], True)}" if (settings.get("server.host") or "") in ("0.0.0.0", "::") else ""))
        try:
            from . import viewer
            await viewer.show({"url": r["link"], "title": r["title"], "note": _t("Dein Projekt – läuft abgeschottet")}, ctx)
        except Exception:
            swallowed()
    else:
        lines.append("Starten: project_run (fragt vorher). Zum Weitergeben: project_export.")
    if r["problems"]:
        lines.append("⚠️ Noch offen nach 3 Runden: " + " | ".join(r["problems"][:5]))
    if r["note"]:
        lines.append(r["note"])
    return "\n".join(lines)


@tool("project_list", "plugins", "Zeigt alle eigenen Projekte (Webseiten, Spiele, Programme) mit Name, Art und Link.", {})
async def t_project_list(a, ctx):
    ps = await asyncio.to_thread(all_projects)
    if not ps:
        return "Noch keine Projekte. Bauen mit project_build."
    return "\n".join(f"- {p['name']}: „{p['title']}“ ({'Programm' if p['kind'] == 'python' else 'Web'}, {p['versions']} frühere Versionen)"
                     f" – {p['link'] + ' · ' if p['kind'] == 'web' else ''}{p['path']}" + "".join(f" · online: {u}" for u in p["online"].values()) for p in ps)


def _run_approval(a):
    d = pdir(str(a.get("name") or ""))
    if meta(d).get("kind") == "python":
        return _t("Selbst gebautes Programm „{name}“ auf deinem PC starten?", name=d.name) + f"\n{d / 'main.py'}"
    return None


async def _pakete_da(ctx, pakete: list[str], frage: str) -> str:
    """Fehlende Pakete nach Rückfrage installieren → '' oder warum es nicht geht."""
    from .featurebau import install_packages, missing_packages
    need = missing_packages(pakete)
    if not need:
        return ""
    if not (getattr(ctx, "approve", None) and await ctx.approve("pakete", frage + "\n" + "\n".join(f"• {p}" for p in need), {"packages": need})):
        return "Ohne die Pakete geht es nicht – der Nutzer hat sie nicht erlaubt."
    ok, out = await install_packages(need)
    return "" if ok else _t("Die Pakete ließen sich nicht installieren: {grund}", grund=out[-300:])


@tool("project_run", "plugins", "Öffnet ein Projekt: Web-Projekte im Browser des Nutzers, Python-Programme werden gestartet (mit Rückfrage).",
      {"name": S("Projektname")}, ["name"], _run_approval)
async def t_project_run(a, ctx):
    d = _gibt_es(a)
    if not d:
        return _unbekannt(a)
    if meta(d).get("kind") != "python":
        import webbrowser
        url = link(d.name, True)
        await asyncio.to_thread(webbrowser.open, url)
        return _t("Im Browser geöffnet: {url}", url=url)
    if grund := await _pakete_da(ctx, anforderungen(d), _t("Das Programm braucht diese Python-Pakete. Installieren (in Flexanos eigene Umgebung)?")):
        return grund
    ok, text = await starten(d)
    return text if ok else text + f"\n→ mit project_build (name={d.name}) beheben lassen."


async def starten(d: Path) -> tuple[bool, str]:
    """Python-Programm eines Projekts starten → (lief ohne Fehler an, Text für den Nutzer)."""
    code = "\n".join(v for k, v in quelltexte(d).items() if k.endswith(".py"))
    if re.search(r"\binput\s*\(|\bcurses\b|\bgetpass\b", code) and not re.search(r"\b(?:tkinter|PyQt\d|PySide\d|pygame|wx|kivy)\b", code):
        # fragt im Text nach Eingaben → braucht ein Fenster, in das man tippen kann
        befehl = [sys.executable, "main.py"]
        if osapi.IS_LINUX:
            befehl = ["sh", "-c", '"$0" main.py; printf "\\n%s" "$1"; read -r _', sys.executable, _t("Fertig. Enter schließt dieses Fenster.")]
        await asyncio.to_thread(osapi.open_terminal, befehl, str(d), prozesse.umgebung())
        return True, _t("„{name}“ läuft in einem eigenen Terminal-Fenster.", name=d.name)
    py = sys.executable
    if osapi.IS_WIN and Path(py).with_name("pythonw.exe").exists():
        py = str(Path(py).with_name("pythonw.exe"))  # ohne schwarzes Fenster bei Fenster-Programmen
    logf = d / ".ausgabe.log"
    with open(logf, "wb") as lf:  # Popen statt asyncio: Das Programm soll weiterlaufen, auch wenn Flexano neu startet
        proc = subprocess.Popen([py, "main.py"], cwd=str(d), stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=prozesse.umgebung(PYTHONUNBUFFERED="1"), **osapi.detach())
    for _ in range(80):
        if proc.poll() is not None:
            break
        await asyncio.sleep(0.1)
    else:
        return True, _t("Läuft (Fenster/Programm „{name}“ ist offen).", name=d.name)
    txt = logf.read_text("utf-8", "replace")[-3000:].strip()
    if proc.returncode == 0:
        return True, _t("Das Programm ist durchgelaufen. Ausgabe:") + "\n" + (txt or "–")
    return False, _t("Das Programm ist mit einem Fehler beendet (Code {nr}):", nr=proc.returncode) + "\n" + txt


def _zip(d: Path, ziel) -> None:
    with zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, p in alle_dateien(d).items():
            zf.write(p, f"{d.name}/{rel}")


@tool("project_export", "plugins",
      "Packt ein Projekt zum Weitergeben: format=zip (alle Dateien) oder format=exe (Python-Programm als einzelne startbare Datei für dieses "
      "Betriebssystem, lädt dafür einmalig „PyInstaller“ nach Rückfrage). Ergebnis liegt im Arbeitsordner.",
      {"name": S("Projektname"), "format": S("zip (Standard) oder exe")}, ["name"])
async def t_project_export(a, ctx):
    d = _gibt_es(a)
    if not d:
        return _unbekannt(a)
    out_dir = Path(settings.get("tools.workdir") or Path.home())
    if str(a.get("format") or "zip").lower() != "exe":
        z = ablage.freier_platz(out_dir, f"{d.name}.zip")
        await asyncio.to_thread(_zip, d, z)
        return "✅ " + _t("Gepackt: {datei}", datei=z)
    if meta(d).get("kind") != "python":
        return _t("Als Programm-Datei geht nur ein Python-Programm. Bei Webseiten: als ZIP packen oder den Link teilen.")
    if grund := await _pakete_da(ctx, ["pyinstaller", *anforderungen(d)], _t("Zum Packen braucht Flexano diese Python-Pakete (aus dem offiziellen PyPI). Installieren?")):
        return grund
    gui = any("tkinter" in v for k, v in quelltexte(d).items() if k.endswith(".py"))
    with tempfile.TemporaryDirectory(prefix="flexano-packen-", ignore_cleanup_errors=True) as tmp:
        r = await prozesse.run([sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm", *(["--windowed"] if gui else []), "--name", d.name,
                                "--distpath", f"{tmp}/fertig", "--workpath", f"{tmp}/arbeit", "--specpath", tmp, str(d / "main.py")], cwd=d, timeout=900, env=prozesse.umgebung())
        if r.timed_out:
            return _t("Das Packen dauerte über 15 Minuten, ich habe es abgebrochen.")
        fertig = Path(tmp) / "fertig" / (d.name + (".exe" if osapi.IS_WIN else ""))
        if not fertig.is_file():
            return _t("Packen ging nicht:") + "\n" + r.out[-1200:]
        ziel = ablage.freier_platz(out_dir, fertig.name)
        await asyncio.to_thread(shutil.copy2, fertig, ziel)  # samt Ausführ-Recht
    return "✅ " + _t("Fertig: {datei}", datei=ziel) + ("" if osapi.IS_WIN else "\n" + _t("Das läuft nur auf diesem Betriebssystem. Eine .exe für Windows entsteht nur auf einem Windows-PC."))


@tool("project_rollback", "plugins", "Setzt ein Projekt auf die vorige Version zurück (jede Änderung wird gesichert, die letzten 10).",
      {"name": S("Projektname")}, ["name"])
async def t_project_rollback(a, ctx):
    d = _gibt_es(a)
    return await asyncio.to_thread(rollback, d.name) if d else _unbekannt(a)


# ------------------------------------------------------------------ Veröffentlichen (GitHub Pages / Netlify)
HTTP_TRANSPORT = None  # nur für Tests


def _token(kind: str) -> str:
    if kind == "github":
        from . import github_hub
        return github_hub.token()
    from . import vault
    return vault._value("Netlify") or settings.secret("netlify_token") or ""


def _fuers_netz(d: Path) -> dict[str, Path]:
    """Alles, was online gehen soll. Steht irgendwo ein gespeicherter Schlüssel drin, geht nichts online."""
    dateien = alle_dateien(d)
    if not dateien:
        raise RuntimeError(_t("Das Projekt hat keine Dateien."))
    for rel, p in dateien.items():
        if p.suffix.lower() in TEXT_EXT and p.stat().st_size < 5_000_000 and schutz.scrub(text := p.read_text("utf-8", "replace")) != text:
            raise RuntimeError(_t("In „{datei}“ steht einer deiner gespeicherten Schlüssel. Öffentlich könnte ihn jeder lesen, deshalb stelle ich das nicht online.", datei=rel))
    return dateien


async def publish_github(name: str) -> str:
    from . import github_hub as gh
    d = pdir(name)
    dateien = await asyncio.to_thread(lambda: {rel: p.read_bytes() for rel, p in _fuers_netz(d).items()})
    ich, repo = (await gh.call("GET", "/user"))["login"], f"flexano-{d.name}"[:90]
    try:
        info = await gh.call("GET", f"/repos/{ich}/{repo}")
    except gh.GHError as e:
        if e.status != 404:
            raise
        info = await gh.call("POST", "/user/repos", json={"name": repo, "auto_init": True, "private": False, "description": (meta(d).get("title") or d.name)[:200]})
    zweig = info.get("default_branch") or "main"
    weg = [x for x in (meta(d).get("online") or {}).get("github_files", []) if x not in dateien]  # gab es beim letzten Mal noch
    await gh.commit(ich, repo, zweig, {".nojekyll": b"", **dateien, **dict.fromkeys(weg)}, "Aktualisiert mit Flexano")
    _online(d, github_files=sorted(dateien))
    try:
        seite = await gh.call("GET", f"/repos/{ich}/{repo}/pages")
    except gh.GHError as e:
        if e.status != 404:
            raise
        seite = await gh.call("POST", f"/repos/{ich}/{repo}/pages", json={"source": {"branch": zweig, "path": "/"}})
    url = seite.get("html_url") or f"https://{ich.lower()}.github.io/{repo}/"
    _online(d, github=url)
    store.log(f"Projekt „{d.name}“ auf GitHub Pages veröffentlicht: {url}")
    return url


async def publish_netlify(name: str) -> str:
    import httpx
    d = pdir(name)

    def packen() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, p in _fuers_netz(d).items():
                zf.write(p, rel)
        return buf.getvalue()
    paket, site = await asyncio.to_thread(packen), (meta(d).get("online") or {}).get("netlify_site", "")
    async with httpx.AsyncClient(timeout=300, headers={"User-Agent": "Flexano", "Authorization": f"Bearer {_token('netlify')}", "Content-Type": "application/zip"},
                                 **({"transport": HTTP_TRANSPORT} if HTTP_TRANSPORT else {})) as c:
        r = await c.post(f"https://api.netlify.com/api/v1/sites/{quote(site)}/deploys", content=paket) if site else None
        if r is None or r.status_code == 404:  # noch nie veröffentlicht oder dort gelöscht
            r = await c.post("https://api.netlify.com/api/v1/sites", content=paket)
    if r.status_code == 401:
        raise RuntimeError(_t("Der Netlify-Schlüssel ist ungültig."))
    if r.status_code >= 400:
        raise RuntimeError(_t("Netlify meldet {status}: {text}", status=r.status_code, text=r.text[:200]))
    j = r.json()
    site = j.get("site_id") or j.get("id") or site
    url = j.get("ssl_url") or j.get("url") or f"https://{j.get('name') or site}.netlify.app/"
    _online(d, netlify=url, netlify_site=site)
    store.log(f"Projekt „{d.name}“ auf Netlify veröffentlicht: {url}")
    return url


def _wohin(a) -> str:
    return "netlify" if str(a.get("where") or "").lower().startswith("netlify") else "github"


def _publish_approval(a):
    d = pdir(str(a.get("name") or ""))
    dateien = list(alle_dateien(d)) if d.is_dir() else []
    return (_t("Projekt „{titel}“ ÖFFENTLICH ins Internet stellen ({ziel})?", titel=meta(d).get("title") or d.name, ziel="Netlify" if _wohin(a) == "netlify" else "GitHub Pages") + "\n" +
            _t("Jeder mit dem Link kann es sehen. Dateien ({n}): {liste}", n=len(dateien), liste=", ".join(dateien[:60])) +
            (" " + _t("… und {n} weitere", n=len(dateien) - 60) if len(dateien) > 60 else ""))


@tool("project_publish", "plugins",
      "Stellt ein Web-Projekt ÖFFENTLICH ins Internet: where=github (GitHub Pages, kostenlos) oder netlify. Fragt den Nutzer immer "
      "vorher. Braucht einen Schlüssel im Tresor („GitHub“ bzw. „Netlify“) – fehlt er, mit secret_request darum bitten "
      "(GitHub: Fine-grained Token mit Rechten Administration + Contents + Pages; Netlify: User settings → Applications → Personal access token). "
      "Nochmal aufrufen = Aktualisieren.",
      {"name": S("Projektname"), "where": S("github (Standard) oder netlify")}, ["name"], _publish_approval)
async def t_project_publish(a, ctx):
    d = _gibt_es(a)
    if not d:
        return _unbekannt(a)
    if meta(d).get("kind") == "python":
        return _t("Ein Python-Programm läuft nicht als Webseite. Zum Weitergeben kannst du es packen lassen (ZIP oder Programm-Datei).")
    where = _wohin(a)
    if not _token(where):
        return (f"Es fehlt der Schlüssel „{'Netlify' if where == 'netlify' else 'GitHub'}“ im Tresor. Bitte den Nutzer mit secret_request darum "
                + ("(Netlify → User settings → Applications → Personal access tokens → New access token)."
                   if where == "netlify" else
                   "(github.com → Settings → Developer settings → Fine-grained tokens → Generate: Repository access „All repositories“, "
                   "Rechte Administration, Contents und Pages auf „Read and write“)."))
    try:
        url = await (publish_netlify if where == "netlify" else publish_github)(d.name)
    except Exception as e:
        return _t("Veröffentlichen ging nicht: {e}", e=e)
    return f"🌍 Online: {url}" + ("\n" + _t("GitHub Pages braucht beim ersten Mal 1–2 Minuten. Ist dein GitHub-Konto gesperrt oder versteckt, bleibt die Seite unsichtbar – dann lieber Netlify.")
                                 if where == "github" else "")


from .tools import TOOLS as _TOOLS  # noqa: E402
_TOOLS["project_publish"].force_ask = True  # öffentlich → immer fragen, auch bei „Voll“
