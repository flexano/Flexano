"""Webseiten → lesbarer Text.

Menüs, Kopf- und Fußzeilen fallen weg (außer die Seite besteht nur daraus), Überschriften, Listen und Tabellen bleiben
erkennbar. Auf Wunsch kommen die Links der Seite dazu, damit die KI gezielt weiterklicken kann.
"""
from __future__ import annotations
from .fehler import swallowed

import re
import urllib.parse
from html.parser import HTMLParser

HARD = {"script", "style", "noscript", "svg", "template", "iframe", "object", "canvas", "math", "select", "datalist"}  # nie lesbar
FRAME = {"nav", "footer", "header", "aside"}  # Drumherum
BLOCK = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "section", "article", "main", "blockquote", "dt", "dd", "pre",
         "figcaption", "form", "fieldset", "details", "summary", "hr", "address", "caption"}
VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr", "area", "base", "col", "embed", "param", "track"}


class _Text(HTMLParser):
    def __init__(self, base: str = ""):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out: list[tuple[str, bool, bool]] = []   # (Text, im Drumherum?, im Hauptteil?)
        self.title = self.description = ""
        self.links: list[tuple[str, str, bool]] = []  # (Beschriftung, Adresse, im Drumherum?)
        self.hard: list[str] = []
        self.frame: list[str] = []
        self.main = self.article = self.pre = 0
        self._title_open = False
        self._link: list | None = None

    def add(self, text: str):
        self.out.append((text, bool(self.frame), bool(self.main or self.article)))

    def handle_starttag(self, tag, attrs):
        if self.hard:
            if tag == self.hard[-1] and tag not in VOID:
                self.hard.append(tag)
            return
        if tag in HARD:
            self.hard.append(tag)
            return
        a = dict(attrs)
        if tag == "title":
            self._title_open = not self.title
        elif tag == "meta":
            if (a.get("name") or a.get("property") or "").lower() in ("description", "og:description") and not self.description:
                self.description = (a.get("content") or "").strip()
        elif tag in FRAME and not (tag == "header" and (self.main or self.article)):  # die Überschrift eines Artikels gehört dazu
            self.frame.append(tag)
        elif tag == "main":
            self.main += 1
        elif tag == "article":
            self.article += 1
        elif tag == "pre":
            self.pre += 1
        if tag == "br":
            self.add("\n")
        elif tag in ("td", "th"):
            self.add(" | ")
        elif tag in BLOCK:
            self.add("\n")
            if tag == "li":
                self.add("- ")
            elif len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
                self.add("\n" + "#" * min(4, int(tag[1]) + 1) + " ")
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
                self._link = [[], urllib.parse.urljoin(self.base, href) if self.base else href]
        elif tag == "img" and (a.get("alt") or "").strip() and self._link is not None:
            self._link[0].append(a["alt"].strip())

    def handle_startendtag(self, tag, attrs):
        if tag in HARD:  # <svg/>: schließt sich selbst, darf nicht den Rest der Seite verschlucken
            return
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.hard:
            if tag == self.hard[-1]:
                self.hard.pop()
            elif tag in ("body", "html"):
                self.hard.clear()
            return
        if tag == "title":
            self._title_open = False
        elif tag in FRAME and tag in self.frame:
            while self.frame and self.frame.pop() != tag:  # nicht geschlossene Kinder gleich mit beenden
                pass
        elif tag == "main":
            self.main = max(0, self.main - 1)
        elif tag == "article":
            self.article = max(0, self.article - 1)
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
        elif tag == "a" and self._link is not None:
            label = " ".join(" ".join(self._link[0]).split())
            if label and self._link[1].startswith(("http://", "https://")):
                self.links.append((label[:90], self._link[1], bool(self.frame)))
            self._link = None
        if tag in BLOCK:
            self.add("\n")

    def handle_data(self, d):
        if self._title_open:
            self.title += d
            return
        if self.hard:
            return
        if self._link is not None:
            self._link[0].append(d)
        self.add(d if self.pre else re.sub(r"\s+", " ", d))


def _tidy(parts: list[str]) -> str:
    txt = "".join(parts).replace("\u00ad", "").replace("\u200b", "").replace("\u00a0", " ")
    txt = "\n".join(re.sub(r"[ \t]{2,}", " ", x).rstrip() if not x.startswith("    ") else x.rstrip() for x in txt.split("\n"))
    txt = re.sub(r"(?m)^ (?=\S)", "", txt)
    txt = re.sub(r"(?m)^\| ", "", txt)                       # erste Zelle einer Tabellenzeile
    txt = re.sub(r"(?m)^(?:- *|#+ *|\|? *)$\n?", "", txt)    # leere Listenpunkte, Überschriften und Zellen
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


def lesen(html: str, base: str = "") -> dict:
    """HTML → {"title", "text", "description", "links": [(Beschriftung, Adresse), …]}"""
    p = _Text(base)
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        swallowed()
    body = _tidy([t for t, frame, _ in p.out if not frame])
    main = _tidy([t for t, frame, inside in p.out if inside and not frame])
    if len(main) > 400 and len(main) > len(body) * 0.35:  # klar abgegrenzter Hauptteil → nur der
        body = main
    if len(body) < 200:  # die Seite besteht (fast) nur aus Kopf, Menü und Fuß – oder ein <nav> wurde nie geschlossen
        everything = _tidy([t for t, _, _ in p.out])
        if len(everything) > len(body) * 2:
            body = everything
    seen, links = set(), []
    for label, url, frame in sorted(p.links, key=lambda x: x[2]):  # erst die Links aus dem Inhalt, dann die aus Menüs
        if url.split("#")[0] not in seen:
            seen.add(url.split("#")[0])
            links.append((label, url))
    return {"title": " ".join(p.title.split()), "text": body, "description": p.description, "links": links}


def html_to_text(h: str) -> tuple[str, str]:
    r = lesen(h)
    return r["title"], r["text"]


def decode(raw: bytes, content_type: str = "") -> str:
    """Bytes einer Seite → Text: Zeichensatz aus dem Kopf, sonst aus der Seite selbst, sonst raten."""
    m = re.search(r"charset=[\"']?([\w.:-]+)", content_type or "", re.I) or \
        re.search(rb"<meta[^>]{0,200}?charset=[\"']?\s*([\w.:-]+)", raw[:4096], re.I) or \
        re.search(rb"<\?xml[^>]{0,100}encoding=[\"']([\w.:-]+)", raw[:200], re.I)
    names = []
    if m:
        name = m.group(1)
        names.append(name.decode("ascii", "replace") if isinstance(name, bytes) else name)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        names.insert(0, "utf-16")
    for name in (*names, "utf-8-sig"):
        try:
            return raw.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("cp1252", "replace") if not names else raw.decode("utf-8", "replace")
