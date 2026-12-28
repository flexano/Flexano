"""Websuche und Webseiten lesen: je eine Funktion nach außen, viele Wege dahinter.

Reihenfolge: erst der gewählte Dienst mit eigenem Key, dann die offiziellen Gratis-Zugänge ohne Konto (You.com mit 100 Suchen
am Tag, danach Exa), zuletzt Bing, DuckDuckGo und Wikipedia. Ist ein Dienst am Limit oder will er einen Menschen sehen, wird er
eine Weile ausgelassen – umgangen wird nichts. Verschickt wird nur der Suchbegriff.

Bing beachtet bei automatischen Anfragen oft nur das erste Wort („beste Pizzeria Freiburg“ → „beste Schule“). Solche Treffer
werden erkannt und weggeworfen, statt die KI damit in die Irre zu führen.

lies() holt eine Seite oder ein Dokument (HTML, PDF, Word, Excel …) und macht lesbaren Text daraus. Weiterleitungen werden
einzeln geprüft: Flexanos eigene Schnittstelle ist für die KI tabu, auch über Umwege.
"""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import contextlib
import html
import json
import re
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import dokumente, providers, schutz, store, webtext
from .config import settings

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
FRESH = {"day": "day", "tag": "day", "heute": "day", "week": "week", "woche": "week", "month": "month", "monat": "month", "year": "year", "jahr": "year"}


@dataclass
class Hit:
    title: str
    url: str
    text: str = ""
    date: str = ""  # JJJJ-MM-TT, wenn bekannt


class Pause(Exception):
    """Dieser Dienst soll eine Weile ausgelassen werden (Limit erreicht oder automatische Anfragen gesperrt)."""

    def __init__(self, why: str, seconds: float):
        super().__init__(why)
        self.seconds = seconds


PAUSED: dict[str, tuple[float, str]] = {}      # Dienst → (bis wann, warum)
_CACHE: dict[tuple, tuple[float, list]] = {}   # gleiche Suche kurz hintereinander → nicht noch einmal fragen
CACHE_SECONDS = 900


def _strip(x: str) -> str:
    return " ".join(html.unescape(re.sub(r"<.*?>", "", x or "", flags=re.S)).split())


def _day(x) -> str:
    m = re.match(r"\d{4}-\d{2}-\d{2}", str(x or ""))
    return m.group() if m else ""


# ------------------------------------------------------------------ Gratis-Zugänge ohne Konto (offizielle MCP-Adressen)
_MCP: dict[str, tuple] = {}  # Name → (Ereignisschleife, angemeldete Verbindung)
MCP_URLS = {"you": "https://api.you.com/mcp/free", "exa": "https://mcp.exa.ai/mcp"}


async def _mcp_call(name: str, tool: str, args: dict) -> dict:
    from . import mcp
    loop = asyncio.get_running_loop()
    if _MCP.get(name, (None, None))[0] is not loop:
        s = mcp.HttpServer({"name": f"suche-{name}", "url": MCP_URLS[name]})
        await asyncio.wait_for(s._initialize(), 12)
        _MCP[name] = (loop, s)
    try:
        res = await _MCP[name][1].call("tools/call", {"name": tool, "arguments": args}, 20)
    except httpx.HTTPStatusError as e:
        _MCP.pop(name, None)
        if e.response.status_code == 429:
            raise Pause("Gratis-Limit erreicht", 3 * 3600) from None
        raise
    except Exception:
        _MCP.pop(name, None)  # nächstes Mal frisch anmelden
        raise
    text = "\n".join(c.get("text") or "" for c in res.get("content") or [] if c.get("type") == "text")
    if res.get("isError") or not text.strip() and not res.get("structuredContent"):
        if re.search(r"limit|quota|429|too many", text, re.I):
            raise Pause("Gratis-Limit erreicht", 3 * 3600)
        raise RuntimeError(text[:200] or "leere Antwort")
    return {"text": text, "data": res.get("structuredContent")}


async def _you(q: str, n: int, fresh: str) -> list[Hit]:
    args = {"query": q[:400], "count": max(3, min(20, n))}
    if fresh:
        args["freshness"] = fresh
    r = await _mcp_call("you", "you-search", args)
    res = (r["data"] or json.loads(r["text"])).get("results") or {}
    rows = [*(res.get("news") or []), *(res.get("web") or [])] if fresh else [*(res.get("web") or []), *(res.get("news") or [])]
    out = []
    for x in rows:
        parts = []
        for p in [x.get("description") or "", *(x.get("snippets") or [])]:
            p = _strip(p)
            if p and not any(p[:60] in y or y[:60] in p for y in parts):
                parts.append(p)
        out.append(Hit(_strip(x.get("title")), x.get("url") or "", " … ".join(parts), _day(x.get("page_age"))))
    return out


async def _exa_free(q: str, n: int, fresh: str) -> list[Hit]:
    r = await _mcp_call("exa", "web_search_exa", {"query": q[:400] + (f" (aus dem letzten {dict(day='Tag', week='Woche', month='Monat', year='Jahr')[fresh]})" if fresh else ""),
                                                  "numResults": max(3, min(10, n))})
    out = []
    for block in re.split(r"\n+---\n+(?=Title: )", r["text"]):
        m = re.match(r"\s*Title: (.*?)\nURL: (\S+)\n(?:Published: (.*?)\n)?(?:Author: .*?\n)?(?:Highlights:|Text:)?\s*(.*)", block, re.S)
        if m:
            body = re.sub(r"[#*_`>]+", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(4) or ""))
            out.append(Hit(_strip(m.group(1)), m.group(2), " ".join(body.split()), _day(m.group(3))))
    return out


# ------------------------------------------------------------------ Klassische Suchseiten
def _challenge(r) -> None:
    """Will die Seite einen Menschen sehen? Dann in Ruhe lassen – nicht umgehen."""
    if r.status_code in (202, 403, 429) or re.search(r"<title>\s*captcha|bots use DuckDuckGo too|unusual traffic", r.text[:20000], re.I):
        raise Pause("sperrt automatische Anfragen", 2 * 3600)


async def _bing(q: str, n: int, fresh: str) -> list[Hit]:
    params = {"q": q}
    if fresh:
        params["filters"] = {"day": 'ex1:"ez1"', "week": 'ex1:"ez2"', "month": 'ex1:"ez3"', "year": f'ex1:"ez5_{int(time.time() // 86400) - 365}_{int(time.time() // 86400)}"'}[fresh]
    r = await providers.http().get("https://www.bing.com/search", params=params, headers={**UA, "Accept": "*/*"}, timeout=10)
    out = []
    for block in r.text.split('<li class="b_algo"')[1:]:
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if m and m.group(1).startswith("http"):
            href = html.unescape(m.group(1))
            u = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("u", [""])[0]
            if u.startswith("a1"):  # Bing-Umleitung entschlüsseln
                try:
                    import base64
                    href = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode()
                except Exception:
                    swallowed()
            sn = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
            out.append(Hit(_strip(m.group(2)), href, _strip(sn.group(1) if sn else "")))
    if out and not passt(q, out):
        raise RuntimeError("Treffer passen nicht zur Anfrage")
    return out


async def _ddg(q: str, n: int, fresh: str) -> list[Hit]:
    r = await providers.http().post("https://html.duckduckgo.com/html/", data={"q": q, **({"df": fresh[0]} if fresh else {})}, headers=UA, timeout=8)
    _challenge(r)
    out = []
    for block in r.text.split('class="result__body')[1:]:
        m = re.search(r'class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        href = html.unescape(m.group(1))
        if "uddg=" in href:
            href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
        if "duckduckgo.com/y.js" in href:  # Werbung
            continue
        sn = re.search(r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', block, re.S)
        out.append(Hit(_strip(m.group(2)), href, _strip(sn.group(1) if sn else "")))
    return out


async def _wikipedia(q: str, n: int, fresh: str) -> list[Hit]:
    r = await providers.http().get("https://de.wikipedia.org/w/api.php", headers={"User-Agent": "Flexano/2"}, timeout=8,
                                   params={"action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": 5})
    return [Hit(x["title"] + " – Wikipedia", "https://de.wikipedia.org/wiki/" + urllib.parse.quote(x["title"].replace(" ", "_")),
                _strip(x.get("snippet", "")), _day(x.get("timestamp"))) for x in r.json().get("query", {}).get("search", [])]


_STOP = set("""der die das den dem des ein eine einen einem einer und oder aber wie was wer wann warum wieso weshalb welche welcher welches wo
wohin ist sind war waren hat haben kann können soll man ich du er sie es wir ihr mein dein mit ohne für von vom zum zur zu nach bei aus auf in im
am an über unter the a an and or of for to in on is are what when where who how why with best beste bester bestes besten""".split())


def passt(q: str, hits: list[Hit]) -> bool:
    """Haben die Treffer wirklich mit der ganzen Anfrage zu tun – oder nur mit einem einzelnen Wort daraus?"""
    words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", q.lower())) if w not in _STOP]
    if len(words) < 2:
        return True
    need = max(2, (len(words) + 1) // 2) if len(words) > 2 else 2

    def score(h: Hit) -> int:
        text = f"{h.title} {h.url} {h.text}".lower()
        return sum((w[:max(4, len(w) - 2)] if len(w) > 5 else w) in text for w in words)  # Beugungen zählen mit
    top = hits[:6]
    return sum(score(h) >= need for h in top) * 3 >= len(top)  # wenigstens ein Drittel passt


# ------------------------------------------------------------------ Dienste mit eigenem Key
async def _keyed(eng: str, q: str, n: int, fresh: str) -> list[Hit] | None:
    """Der in den Einstellungen gewählte Dienst – None: nicht eingerichtet."""
    key = settings.secret("searxng_url" if eng == "searxng" else f"{eng}_api_key")
    if eng in ("gratis", "") or not key:
        return None
    c = providers.http()

    async def ask(method: str, url: str, **kw) -> dict:
        r = await c.request(method, url, **kw)
        if r.status_code == 429 or r.status_code == 402:
            raise Pause("Limit erreicht", 3600)
        if r.status_code in (401, 403):
            raise RuntimeError(f"Key abgelehnt ({r.status_code})")
        r.raise_for_status()
        return r.json()
    if eng == "brave":
        d = await ask("GET", "https://api.search.brave.com/res/v1/web/search", timeout=15, headers={"X-Subscription-Token": key, "Accept": "application/json"},
                      params={"q": q, "count": n, **({"freshness": "p" + fresh[0]} if fresh else {})})
        return [Hit(_strip(x.get("title")), x["url"], _strip(x.get("description")), _day(x.get("page_age"))) for x in (d.get("web") or {}).get("results", [])]
    if eng == "tavily":
        d = await ask("POST", "https://api.tavily.com/search", timeout=20, headers={"Authorization": "Bearer " + key},
                      json={"query": q, "max_results": n, **({"time_range": fresh} if fresh else {})})
        return [Hit(x.get("title", ""), x["url"], x.get("content", ""), _day(x.get("published_date"))) for x in d.get("results", [])]
    if eng == "searxng":
        d = await ask("GET", key.rstrip("/") + "/search", params={"q": q, "format": "json", **({"time_range": fresh} if fresh else {})}, timeout=15)
        return [Hit(x.get("title", ""), x["url"], x.get("content", ""), _day(x.get("publishedDate"))) for x in d.get("results", [])]
    if eng == "exa":  # KI-Suche, liefert gleich Textauszüge mit
        d = await ask("POST", "https://api.exa.ai/search", timeout=20, headers={"x-api-key": key},
                      json={"query": q, "numResults": n, "type": "auto", "contents": {"highlights": True}})
        return [Hit(x.get("title") or x["url"], x["url"], " … ".join(x.get("highlights") or []) or (x.get("text") or "")[:600], _day(x.get("publishedDate")))
                for x in d.get("results", [])]
    if eng == "serper":  # Google-Ergebnisse
        d = await ask("POST", "https://google.serper.dev/search", timeout=15, headers={"X-API-KEY": key},
                      json={"q": q, "num": n, "hl": (settings.get("voice.language") or "de")[:2], **({"tbs": f"qdr:{fresh[0]}"} if fresh else {})})
        hits = [Hit(x.get("title", ""), x["link"], x.get("snippet", "")) for x in d.get("organic", [])]
        box = d.get("answerBox") or {}
        if hits and (box.get("answer") or box.get("snippet")):
            hits.insert(0, Hit("Direkte Antwort", box.get("link") or hits[0].url, str(box.get("answer") or box.get("snippet"))))
        return hits
    if eng == "firecrawl":
        d = (await ask("POST", "https://api.firecrawl.dev/v2/search", timeout=30, headers={"Authorization": "Bearer " + key}, json={"query": q, "limit": n})).get("data") or {}
        return [Hit(x.get("title", ""), x["url"], x.get("description", "")) for x in ((d.get("web") if isinstance(d, dict) else d) or []) if x.get("url")]
    if eng == "perplexity":  # Antwort mit Quellen
        d = await ask("POST", "https://api.perplexity.ai/chat/completions", timeout=60, headers={"Authorization": "Bearer " + key},
                      json={"model": "sonar", "messages": [{"role": "user", "content": q}]})
        hits = [Hit(x.get("title") or x["url"], x["url"], x.get("snippet", ""), _day(x.get("date"))) for x in (d.get("search_results") or []) if x.get("url")] or \
               [Hit(u, u) for u in (d.get("citations") or [])]
        answer = ((d.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        if answer and hits:
            hits.insert(0, Hit("Perplexity-Antwort", hits[0].url, answer))
        return hits
    return None


NAMES = {"you": "You.com", "exa": "Exa", "bing": "Bing", "ddg": "DuckDuckGo", "wikipedia": "Wikipedia"}
FREE = {"you": _you, "exa": _exa_free, "bing": _bing, "ddg": _ddg, "wikipedia": _wikipedia}


async def search(query: str, n: int = 6, fresh: str = "") -> tuple[list[Hit], str, list[str]]:
    """Suchen → (Treffer, Name des Dienstes, was unterwegs nicht ging)."""
    q = " ".join(str(query or "").split())
    fresh = FRESH.get(str(fresh or "").strip().lower(), "")
    n = max(1, min(20, n))
    if not q:
        return [], "", ["leere Anfrage"]
    eng = settings.get("tools.web_search_engine") or "gratis"
    key = (eng, q.lower(), n, fresh)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1], hit[2], []
    errors: list[str] = []

    async def attempt(name: str, label: str, call) -> list[Hit] | None:
        until, why = PAUSED.get(name, (0, ""))
        if until > time.time():
            errors.append(f"{label}: {why}")
            return None
        try:
            return await call()
        except Pause as e:
            PAUSED[name] = (time.time() + e.seconds, str(e))
            store.log(f"Websuche: {label} {e} – wird {int(e.seconds // 60)} Minuten ausgelassen", "warn")
            errors.append(f"{label}: {e}")
        except Exception as e:
            swallowed()
            errors.append(f"{label}: {str(e)[:120] or type(e).__name__}")
        return None

    def tidy(rows: list[Hit] | None) -> list[Hit]:
        seen, out = set(), []
        for h in rows or []:
            k = h.url.split("#")[0].rstrip("/")
            if h.url.startswith(("http://", "https://")) and (k not in seen or h.title.endswith("-Antwort")):
                seen.add(k)
                out.append(h)
        return out[:n]
    rows = tidy(await attempt(f"key:{eng}", eng.capitalize(), lambda: _keyed(eng, q, n, fresh)))
    label = eng.capitalize()
    for name, fn in FREE.items():
        if rows:
            break
        rows, label = tidy(await attempt(name, NAMES[name], lambda fn=fn: fn(q, n, fresh))), NAMES[name]
    if rows:
        if len(_CACHE) > 200:
            _CACHE.clear()
        _CACHE[key] = (time.time(), rows, label)
    return rows, label if rows else "", errors


def as_text(hits: list[Hit], limit: int = 6000) -> str:
    """Treffer für die KI: Titel, Adresse, Auszug – so lang, wie Platz ist."""
    room = max(220, min(1100, limit // max(1, len(hits)) - 140))
    out = []
    for i, h in enumerate(hits, 1):
        body = h.text if len(h.text) <= room else h.text[:room].rsplit(" ", 1)[0] + " …"
        date = f" ({'.'.join(reversed(h.date.split('-')))})" if h.date else ""
        out.append(f"{i}. {h.title or h.url}{date}\n   {h.url}" + (f"\n   {body}" if body else ""))
    return "\n\n".join(out)


# ------------------------------------------------------------------ Seiten und Dokumente lesen
class Gesperrt(RuntimeError):
    """Diese Adresse darf die KI nicht abrufen."""


@dataclass
class Page:
    url: str
    status: int = 0
    kind: str = ""           # Inhaltstyp, z. B. „text/html“
    title: str = ""
    text: str = ""
    links: list = field(default_factory=list)
    note: str = ""           # was der Leser wissen sollte (Fehlerseite, nur per JavaScript lesbar …)
    size: int = 0


_PAGES: dict[str, tuple[float, Page]] = {}
MAX_BYTES = 25_000_000
_FILES = {"application/pdf": ".pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx", "application/rtf": ".rtf", "text/rtf": ".rtf",
          "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx", "application/epub+zip": ".epub",
          "application/vnd.oasis.opendocument.text": ".odt", "application/vnd.oasis.opendocument.spreadsheet": ".ods", "message/rfc822": ".eml"}


async def hole(url: str, timeout: float = 20, limit: int = MAX_BYTES) -> tuple[str, int, str, bytes]:
    """Adresse abrufen → (endgültige Adresse, Status, Inhaltstyp, Inhalt – höchstens limit Bytes)."""
    for _ in range(10):
        if schutz.own_address(url):
            raise Gesperrt("Das ist Flexanos eigene Schnittstelle – darüber darf sich die KI keine Rechte geben.")
        async with providers.http().stream("GET", url, headers=UA, timeout=timeout, follow_redirects=False) as r:
            if r.has_redirect_location:
                url = urllib.parse.urljoin(url, r.headers["location"])
                if not url.lower().startswith(("http://", "https://")):
                    raise Gesperrt(f"Weiterleitung zu einer Adresse, die keine Webseite ist: {url[:80]}")
                continue
            raw = bytearray()
            async for chunk in r.aiter_bytes():
                raw += chunk
                if len(raw) >= limit:
                    break
            return url, r.status_code, r.headers.get("content-type", "").lower(), bytes(raw)
    raise RuntimeError("zu viele Weiterleitungen")


async def _service(mode: str, url: str) -> str:
    """Über einen Lese-Dienst holen: Jina Reader (geht auch ohne Key) oder Firecrawl (Key nötig). Leer = ging nicht."""
    c = providers.http()
    try:
        if mode == "firecrawl" and settings.secret("firecrawl_api_key"):
            r = await c.post("https://api.firecrawl.dev/v2/scrape", timeout=60, json={"url": url, "formats": ["markdown"]},
                             headers={"Authorization": "Bearer " + settings.secret("firecrawl_api_key")})
            d = r.json().get("data") or {}
            md = d.get("markdown") or ""
            return f"# {(d.get('metadata') or {}).get('title', '')}\n\n{md}" if md else ""
        h = {"Accept": "text/plain", "X-Return-Format": "markdown"}
        if settings.secret("jina_api_key"):
            h["Authorization"] = "Bearer " + settings.secret("jina_api_key")
        r = await c.get("https://r.jina.ai/" + url, headers=h, timeout=45)
        return r.text if r.status_code == 200 and len(r.text.strip()) > 50 else ""
    except Exception:
        swallowed()
        return ""


async def lies(url: str, frisch: bool = False) -> Page:
    """Seite oder Dokument → lesbarer Text. Wirft, wenn die Adresse gesperrt oder nicht erreichbar ist. frisch: nichts Zwischengespeichertes nehmen."""
    hit = None if frisch else _PAGES.get(url)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    mode = settings.get("tools.web_reader") or "direkt"
    if schutz.own_address(url):
        raise Gesperrt("Das ist Flexanos eigene Schnittstelle – darüber darf sich die KI keine Rechte geben.")
    p = None
    if mode in ("jina", "firecrawl"):  # immer über einen Lese-Dienst (z. B. für Seiten mit viel JavaScript)
        txt = await _service(mode, url)
        p = Page(url, 200, "text/markdown", "", txt) if txt else None
    if p is None:
        try:
            p = await _direct(url)
        except Gesperrt:
            raise
        except Exception:
            if mode != "auto":
                raise
            p = Page(url, 0, note="nicht erreichbar")
        if mode == "auto" and (p.note or len(p.text.strip()) < 400 and "html" in p.kind):
            txt = await _service("jina", url)
            if txt:
                p = Page(url, 200, "text/markdown", "", txt)
            elif not p.status:
                raise RuntimeError("Seite nicht erreichbar")
    if p.text and p.status < 400:
        if len(_PAGES) > 60:
            _PAGES.clear()
        _PAGES[url] = (time.time(), p)
    return p


async def _direct(url: str) -> Page:
    url, status, kind, raw = await hole(url)
    p = Page(url, status, kind, size=len(raw))
    mime = kind.split(";")[0].strip()
    suffix = _FILES.get(mime) or (Path(urllib.parse.urlparse(url).path).suffix.lower() if mime in ("application/octet-stream", "") else "")
    if raw[:5] == b"%PDF-":
        suffix = ".pdf"
    if suffix in dokumente.KINDS:
        with tempfile.TemporaryDirectory(prefix="flexano-web-") as d:
            f = Path(d) / f"dokument{suffix}"
            f.write_bytes(raw)
            try:
                p.text = await asyncio.to_thread(dokumente.text_aus, f)
                p.note = "" if p.text else "In dem Dokument steht kein lesbarer Text (nur Bilder?)."
            except dokumente.Unlesbar as e:
                p.note = str(e)
        p.title = urllib.parse.unquote(Path(urllib.parse.urlparse(url).path).name)
    elif "html" in kind or not kind and raw[:300].lstrip()[:1] == b"<":
        page = webtext.lesen(webtext.decode(raw, kind), url)
        p.title, p.text, p.links = page["title"], page["text"], page["links"]
        if len(p.text) < 200 and page["description"]:
            p.text = (page["description"] + "\n\n" + p.text).strip()
        if status in (403, 429, 503) and re.search(r"just a moment|captcha|are you (?:a )?human|attention required|access denied", p.title + p.text[:600], re.I):
            p.note = "Die Seite lässt automatische Leser nicht zu. Nimm eine andere Quelle oder das Werkzeug browser."
        elif len(p.text) < 200 and b"<script" in raw:
            p.note = "Die Seite baut ihren Inhalt erst im Browser auf. Für den ganzen Inhalt das Werkzeug browser nehmen (open, dann text)."
    elif re.search(r"json|text|xml|javascript|yaml|csv", kind):
        p.text = webtext.decode(raw, kind)
        if "json" in kind:
            with contextlib.suppress(ValueError):
                p.text = json.dumps(json.loads(p.text), ensure_ascii=False, indent=1)
    else:
        p.note = f"Datei vom Typ {mime or 'unbekannt'} ({len(raw)} Bytes) – kein Text."
    if status >= 400:
        p.note = f"Fehlerseite: HTTP {status}" + (". " + p.note if p.note else "")
    return p


def teile(text: str, limit: int) -> list[str]:
    """Langen Text in Teile schneiden – möglichst zwischen Absätzen, sonst zwischen Zeilen oder Wörtern."""
    out = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", limit // 2, limit), 0) or max(text.rfind("\n", limit // 2, limit), 0) or max(text.rfind(" ", limit // 2, limit), 0) or limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return out + [text]


def stellen(text: str, wort: str, limit: int) -> str:
    """Nur die Stellen einer langen Seite, an denen ein Stichwort vorkommt."""
    terms = [t for t in re.split(r"\s+", wort.strip()) if t]
    rx = re.compile("|".join([re.escape(wort.strip())] + [re.escape(t) for t in terms if len(t) > 3]), re.I)
    spans: list[list[int]] = []
    for m in rx.finditer(text):
        a, b = max(0, m.start() - 260), min(len(text), m.end() + 340)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = b
        else:
            spans.append([a, b])
    out, used = [], 0
    for a, b in spans:
        part = ("… " if a else "") + text[a:b].strip() + (" …" if b < len(text) else "")
        if used + len(part) > limit:
            out.append(f"({len(spans) - len(out)} weitere Stellen weggelassen)")
            break
        out.append(part)
        used += len(part)
    return "\n\n".join(out)
