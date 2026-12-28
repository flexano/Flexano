"""Notizen ↔ Notion, in beide Richtungen.

Grundsätze:
- Private Notizen gehen nie hinaus (außer der Nutzer schaltet es für eine Notiz ausdrücklich ein).
- In Notion wird nur angefasst, was sich wirklich geändert hat: Zeile für Zeile verglichen. Bilder, Tabellen, Unterseiten und
  alles andere, was eine Notiz nicht zeigen kann, bleibt unberührt – und unveränderte Zeilen behalten Fettdruck und Links.
- Haben sich beide Seiten geändert, gilt die Notiz hier; die Notion-Fassung liegt danach unter „Frühere Fassungen“.
- Ein Problem mit einer Notiz hält die anderen nicht auf.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher

from . import notizen, store
from .fehler import swallowed
from .i18n import t as _t

API = "https://api.notion.com/v1"
HTTP_TRANSPORT = None  # nur für Tests
SYNC = {"running": False, "last": 0.0, "msg": ""}
TIEFE = 4       # so viele Ebenen verschachtelter Listen werden gelesen
EBENEN = 2      # … und so viele unter der ersten geschrieben (mehr nimmt Notion je Anfrage nicht)
WARTE_MAX = 60  # länger warten wir bei „zu viele Anfragen“ nicht am Stück


class NotionFehler(RuntimeError):
    """ganz: betrifft alles (Schlüssel, Verbindung) – sonst nur diese eine Seite."""
    def __init__(self, text: str, status: int = 0, ganz: bool = False):
        super().__init__(text)
        self.status, self.ganz = status, ganz


def conf() -> dict:
    from .config import settings
    return settings.get("notizen.notion") or {}


def token() -> str:
    from . import vault
    from .config import settings
    return vault._value("Notion") or settings.secret("notion_token") or ""


_ID = r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def page_id(ref: str) -> str:
    """Notion-Link oder ID → ID mit Bindestrichen. Hinter dem „?“ stehen oft weitere Kennungen (Ansicht, Block) – nur „p=“ ist eine Seite."""
    pfad, _, rest = str(ref or "").partition("?")
    p = re.search(r"(?:^|&)p=(" + _ID + ")", rest)
    m = [p.group(1)] if p else re.findall(_ID, pfad.partition("#")[0])
    if not m:
        return ""
    h = m[-1].replace("-", "").lower()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


# ------------------------------------------------------------------ Text ↔ Blöcke
_FORM = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)|`([^`\n]+)`|\*\*(?=\S)(.+?)(?<=\S)\*\*|~~(?=\S)(.+?)(?<=\S)~~|(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])")


def _stueck(text: str, url: str = "", **stil) -> list:
    return [{"type": "text", "text": {"content": text[i:i + 1900], **({"link": {"url": url[:2000]}} if url else {})}, **({"annotations": stil} if stil else {})}
            for i in range(0, len(text), 1900)]


def _rt(text: str) -> list:
    """Zeile → Textstücke für Notion; **fett**, *kursiv*, ~~durchgestrichen~~, `Code` und [Links](…) werden erkannt."""
    out, ende = [], 0
    for m in _FORM.finditer(text):
        out += _stueck(text[ende:m.start()])
        if m.group(2):
            out += _stueck(m.group(1), m.group(2))
        elif m.group(3):
            out += _stueck(m.group(3), code=True)
        elif m.group(4):
            out += _stueck(m.group(4), bold=True)
        elif m.group(5):
            out += _stueck(m.group(5), strikethrough=True)
        else:
            out += _stueck(m.group(6), italic=True)
        ende = m.end()
    out += _stueck(text[ende:])
    return out[:100] or [{"type": "text", "text": {"content": ""}}]


def _klartext(rt: list) -> str:
    """Textstücke aus Notion → Zeile (mit denselben Zeichen für Fett, Links …)."""
    out = []
    for x in rt or []:
        t = x.get("plain_text")
        if t is None:
            t = (x.get("text") or {}).get("content", "")
        an, url = x.get("annotations") or {}, x.get("href") or ((x.get("text") or {}).get("link") or {}).get("url") or ""
        kern = t.strip()
        if kern and "\n" not in kern:
            neu = kern
            if an.get("code"):
                neu = f"`{neu}`"
            elif url.startswith("http") and url.rstrip("/") != kern.rstrip("/"):
                neu = f"[{neu}]({url})"
            elif an.get("bold"):
                neu = f"**{neu}**"
            elif an.get("strikethrough"):
                neu = f"~~{neu}~~"
            elif an.get("italic"):
                neu = f"*{neu}*"
            t = t.replace(kern, neu, 1)
        out.append(t)
    return "".join(out)


def _putzen(zeile: str) -> str:
    """Verschiedene Schreibweisen derselben Sache gleich machen (nur zum Vergleichen und Hochladen)."""
    z = zeile.rstrip()
    if z.startswith("```"):
        return z
    z = re.sub(r"^[*•–]\s+", "- ", z)
    z = re.sub(r"^-\s+(\[[ xX]\]\s)", r"\1", z)
    z = re.sub(r"^\[X\]", "[x]", z)
    z = re.sub(r"^(\d+)\)\s+", r"\1. ", z)
    return "---" if re.fullmatch(r"(?:-{3,}|\*{3,}|_{3,})", z) else z


def zeilen(text: str) -> list[tuple[int, str]]:
    """Text einer Notiz → [(Ebene, Zeile)]. Ein Code-Block (``` … ```) zählt als eine Zeile."""
    out, roh, i = [], str(text or "").replace("\t", "  ").replace("\r", "").split("\n"), 0
    stufen: list[int] = []      # Einrückungen der offenen Ebenen
    nummern: dict[int, int] = {}  # Ebene → letzte Nummer; „1. 1. 1.“ und „1. 2. 3.“ sind dieselbe Liste
    while i < len(roh):
        z = roh[i]
        if z.strip().startswith("```"):
            j = next((k for k in range(i + 1, len(roh)) if roh[k].strip() == "```"), None)
            if j is not None:
                out.append((0, "\n".join([z.strip(), *roh[i + 1:j], "```"])))
                i, stufen, nummern = j + 1, [], {}
                continue
        i += 1
        kern = _putzen(z.strip())
        if not kern:
            out.append((0, ""))
            stufen, nummern = [], {}
            continue
        ein = len(z) - len(z.lstrip())
        while stufen and ein <= stufen[-1]:
            stufen.pop()
        tief = min(len(stufen), EBENEN)
        nummern = {t: n for t, n in nummern.items() if t <= tief}
        if m := re.match(r"\d+\.\s+(?=\S)", kern):
            nummern[tief] = nummern.get(tief, 0) + 1
            kern = f"{nummern[tief]}. " + kern[m.end():]
        else:
            nummern.pop(tief, None)
        out.append((tief, kern))
        if re.match(r"#{1,4}\s", kern) or kern == "---":
            stufen = []  # darunter kann nichts eingerückt sein
        else:
            stufen.append(ein)
    while out and not out[-1][1]:
        out.pop()
    while out and not out[0][1]:
        out.pop(0)
    return out


def als_text(zs: list[tuple[int, str]]) -> str:
    return "\n".join("  " * t + z if "\n" not in z else z for t, z in zs)


def block(zeile: str) -> dict:
    """Eine Zeile → ein Notion-Block."""
    def b(art, text, **mehr):
        return {"object": "block", "type": art, art: {"rich_text": _rt(text), **mehr}}
    if zeile.startswith("```"):
        kopf, _, rest = zeile.partition("\n")
        return {"object": "block", "type": "code", "code": {"rich_text": _stueck(rest.removesuffix("```").rstrip("\n"))[:100] or _rt(""), "language": _sprache(kopf[3:].strip())}}
    if zeile == "---":
        return {"object": "block", "type": "divider", "divider": {}}
    m = re.match(r"(#{1,3})\s+(.*)", zeile)
    if m:
        return b(f"heading_{len(m.group(1))}", m.group(2))
    m = re.match(r"\[([ x])\]\s+(.*)", zeile)
    if m:
        return b("to_do", m.group(2), checked=m.group(1) == "x")
    for muster, art in ((r"-\s+(.*)", "bulleted_list_item"), (r"\d+\.\s+(.*)", "numbered_list_item"), (r"▸\s+(.*)", "toggle"), (r">\s+(.*)", "quote")):
        m = re.match(muster, zeile)
        if m:
            return b(art, m.group(1))
    return b("paragraph", zeile)


_SPRACHEN = {"py": "python", "js": "javascript", "ts": "typescript", "sh": "shell", "bash": "bash", "c++": "c++", "cpp": "c++", "cs": "c#", "yml": "yaml", "md": "markdown", "": "plain text"}
_ERLAUBT = {"plain text", "python", "javascript", "typescript", "shell", "bash", "c", "c++", "c#", "java", "json", "yaml", "html", "css", "sql", "markdown", "go", "rust", "php", "ruby",
            "kotlin", "swift", "xml", "powershell", "lua", "r", "scala", "dart", "docker", "makefile", "latex", "diff"}


def _sprache(name: str) -> str:
    s = _SPRACHEN.get(name.lower(), name.lower())
    return s if s in _ERLAUBT else "plain text"


@dataclass
class Zeile:
    """Ein vorhandener Block in Notion, der sich als Text zeigen lässt."""
    id: str
    art: str
    text: str
    tiefe: int
    eltern: str
    fremd: bool = False   # enthält etwas, das die Notiz nicht zeigen kann (z. B. ein Bild in einer Aufklapp-Liste)


_VORNE = {"bulleted_list_item": "- ", "toggle": "▸ ", "quote": "> ", "callout": "> ", "paragraph": "", **{f"heading_{i}": "#" * i + " " for i in range(1, 5)}}


def _zeile(b: dict, nummer: int) -> str | None:
    """Block → Textzeile; None = lässt sich in einer Notiz nicht zeigen."""
    art = b.get("type") or ""
    inhalt = b.get(art) or {}
    if art in _VORNE:
        t = _klartext(inhalt.get("rich_text")).replace("\n", " ⏎ " if art != "paragraph" else "\n")
        return (_VORNE[art] + t).rstrip() if t.strip() else ""
    if art == "numbered_list_item":
        return f"{nummer}. " + _klartext(inhalt.get("rich_text")).replace("\n", " ⏎ ")
    if art == "to_do":
        return ("[x] " if inhalt.get("checked") else "[ ] ") + _klartext(inhalt.get("rich_text")).replace("\n", " ⏎ ")
    if art == "code":
        spr = inhalt.get("language") or ""
        return f"```{'' if spr == 'plain text' else spr}\n" + "".join(x.get("plain_text") or (x.get("text") or {}).get("content", "") for x in inhalt.get("rich_text") or []) + "\n```"
    if art == "divider":
        return "---"
    if art in ("bookmark", "embed", "link_preview"):
        return inhalt.get("url") or None
    return None


# ------------------------------------------------------------------ Verbindung
class Notion:
    def __init__(self, schluessel: str):
        import httpx
        kw = {"transport": HTTP_TRANSPORT} if HTTP_TRANSPORT else {}
        self.c = httpx.AsyncClient(timeout=30, headers={"Authorization": f"Bearer {schluessel}", "Notion-Version": "2022-06-28",
                                                        "User-Agent": "Flexano"}, **kw)

    async def req(self, method: str, path: str, **kw) -> dict:
        import httpx
        for versuch in range(6):
            try:
                r = await self.c.request(method, API + path, **kw)
            except httpx.HTTPError as e:
                if versuch >= 2 or method == "POST":  # eine neue Seite nie doppelt anlegen
                    raise NotionFehler(_t("Notion ist gerade nicht erreichbar.") if isinstance(e, httpx.ConnectError) else _t("Notion antwortet gerade nicht."), ganz=True) from None
                await asyncio.sleep(1 + versuch * 2)
                continue
            if r.status_code in (429, 529) or (r.status_code in (502, 503, 504) and method != "POST"):
                warte = min(WARTE_MAX, _zahl(r.headers.get("retry-after")) or 1.5 * (versuch + 1))
                if versuch < 5:
                    await asyncio.sleep(warte)
                    continue
                raise NotionFehler(_t("Notion ist gerade überlastet – beim nächsten Abgleich geht es weiter."), r.status_code, ganz=True)
            break
        if r.status_code == 401:
            raise NotionFehler(_t("Der Notion-Schlüssel ist ungültig."), 401, ganz=True)
        if r.status_code in (403, 404):
            raise NotionFehler(_t("Notion findet die Seite nicht – hast du die Seite mit deiner Integration geteilt („…“ → Verbindungen)?"), r.status_code)
        if r.status_code >= 400:
            try:
                text = str(r.json().get("message") or "")
            except ValueError:
                text = ""
            raise NotionFehler(_t("Notion meldet {code}: {text}", code=r.status_code, text=(text or r.text)[:200]), r.status_code)
        return r.json() if r.content else {}

    async def kinder(self, bid: str) -> list:
        out, cur = [], None
        while True:
            j = await self.req("GET", f"/blocks/{bid}/children", params={"page_size": 100, **({"start_cursor": cur} if cur else {})})
            out += j.get("results") or []
            cur = j.get("next_cursor")
            if not j.get("has_more") or not cur or len(out) > 5000:
                return out

    async def lesen(self, bid: str, tiefe: int = 0) -> tuple[list[Zeile], bool]:
        """Alle Zeilen einer Seite in ihrer Reihenfolge → (Zeilen, gibt es dazwischen Unlesbares?)"""
        out, fremd, nummer = [], False, 0
        for b in await self.kinder(bid):
            art = b.get("type") or ""
            nummer = nummer + 1 if art == "numbered_list_item" else 0
            text = _zeile(b, nummer)
            if text is None:
                fremd = True
                continue
            z = Zeile(b["id"], art, text, tiefe, bid)
            out.append(z)
            if b.get("has_children"):
                if tiefe < TIEFE:
                    unter, z.fremd = await self.lesen(b["id"], tiefe + 1)
                    out += unter
                else:
                    z.fremd = True
                fremd = fremd or z.fremd
        return out, fremd

    # -------- Schreiben
    async def _anhaengen(self, eltern: str, bloecke: list, nach: str | None = None, vorn: bool = False) -> str | None:
        """Blöcke einfügen: hinter `nach`, ganz vorn oder am Ende → Kennung des letzten neuen Blocks."""
        letzter = nach
        for i in range(0, len(bloecke), 100):
            body: dict = {"children": bloecke[i:i + 100]}
            if letzter:
                body["after"] = letzter
            elif vorn:
                body["position"] = {"type": "start"}
            j = await self.req("PATCH", f"/blocks/{eltern}/children", json=body)
            neu = [x.get("id") for x in j.get("results") or [] if x.get("id")]
            if letzter or vorn:  # mit „after“ liefert Notion auch die folgenden Blöcke mit – die eigenen stehen vorn
                letzter = neu[len(body["children"]) - 1] if len(neu) >= len(body["children"]) else (neu[-1] if neu else letzter)
        return letzter

    async def _weg(self, z: Zeile):
        if not z.fremd:  # nie etwas löschen, das die Notiz gar nicht zeigen konnte
            try:
                await self.req("DELETE", f"/blocks/{z.id}")
            except NotionFehler as e:
                if e.status not in (400, 404):  # 400/404: ist schon weg (z. B. mit der Zeile darüber)
                    raise

    async def schreiben(self, pid: str, text: str) -> None:
        """Seite auf den Stand der Notiz bringen – nur geänderte Zeilen. Danach nachsehen, ob es stimmt; sonst den Text neu schreiben."""
        soll = zeilen(text)
        ist, _ = await self.lesen(pid)
        if _gleich(ist, soll):
            return
        try:
            await self._angleichen(pid, ist, soll)
            ist, _ = await self.lesen(pid)
            if _gleich(ist, soll):
                return
        except NotionFehler as e:
            if e.ganz or e.status == 404:
                raise
            swallowed()
            ist, _ = await self.lesen(pid)
        await self._anhaengen(pid, _baum(soll))
        for z in ist:
            if z.tiefe == 0:
                await self._weg(z)

    async def _angleichen(self, pid: str, ist: list[Zeile], soll: list[tuple[int, str]]):
        a, b = [(min(z.tiefe, EBENEN), _putzen(z.text) if "\n" not in z.text else z.text) for z in ist], soll
        plan = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
        weg: list[Zeile] = []
        for tag, i1, i2, j1, j2 in reversed(plan):  # von hinten, dann stimmen die Stellen davor noch
            if tag == "equal":
                continue
            alt, neu = ist[i1:i2], list(b[j1:j2])
            anker = i1
            if tag == "replace":  # gleiche Art an gleicher Stelle: Text im Block ändern – Unterpunkte bleiben dran
                while alt and neu and alt[0].tiefe == neu[0][0] and _art(nb := block(neu[0][1]), alt[0].art) and alt[0].art != "divider":
                    await self.req("PATCH", f"/blocks/{alt[0].id}", json={alt[0].art: nb[nb["type"]]})
                    alt.pop(0)
                    neu.pop(0)
                    anker += 1
            weg += alt
            if neu:
                await self._einfuegen(pid, ist, anker, neu)
        for z in weg:
            await self._weg(z)

    async def _einfuegen(self, pid: str, ist: list[Zeile], i: int, neu: list[tuple[int, str]]):
        """Neue Zeilen vor ist[i] einfügen: hinter dem letzten Block derselben Ebene, sonst als erste Unterpunkte des Blocks darüber."""
        tiefe = min(t for t, _ in neu)
        eltern, nach = pid, None
        for z in reversed(ist[:i]):
            if z.tiefe == tiefe:
                eltern, nach = z.eltern, z.id
                break
            if z.tiefe < tiefe:
                eltern = z.id
                break
        await self._anhaengen(eltern, _baum([(t - tiefe, z) for t, z in neu]), nach, vorn=not nach and any(z.eltern == eltern for z in ist))

    async def close(self):
        await self.c.aclose()


def _art(neu: dict, alt: str) -> bool:
    """Passt der neue Inhalt in den alten Block? (Ein farbiger Hinweiskasten steht in der Notiz als Zitat.)"""
    return neu["type"] == alt or (alt == "callout" and neu["type"] == "quote")


def _gleich(ist: list[Zeile], soll: list[tuple[int, str]]) -> bool:
    return zeilen(_text(ist)) == soll


def _text(ist: list[Zeile]) -> str:
    return als_text([(z.tiefe, z.text) for z in ist])


def _inhalt(text: str) -> list:
    """Zum Vergleichen, ohne Leerzeilen (die hat Flexano früher nicht mit hochgeladen)."""
    return [z for z in zeilen(text) if z[1]]


def _baum(zs: list[tuple[int, str]]) -> list:
    """[(Ebene, Zeile)] → Blöcke mit Unterpunkten (Notion nimmt je Anfrage höchstens zwei Ebenen darunter)."""
    wurzeln: list = []
    offen: list[tuple[int, dict]] = []
    for t, z in zs:
        b = block(z)
        while offen and offen[-1][0] >= t:
            offen.pop()
        while len(offen) > EBENEN:
            offen.pop()
        art = offen[-1][1]["type"] if offen else ""
        if offen and art in ("bulleted_list_item", "numbered_list_item", "to_do", "toggle", "quote", "paragraph"):
            offen[-1][1][art].setdefault("children", []).append(b)
        else:
            offen = []
            wurzeln.append(b)
        offen.append((t, b))
    return wurzeln


def _zahl(v) -> float:
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return 0.0


def _zeit(ts: str) -> float:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ------------------------------------------------------------------ Abgleich
async def abgleich() -> dict:
    """Neues hoch, Geändertes in beide Richtungen, neue Seiten unter der Startseite werden Notizen."""
    c = conf()
    start, schluessel = page_id(c.get("parent", "")), token()
    if not c.get("enabled") or not start or not schluessel:
        return {"ok": False, "msg": _t("Notion-Abgleich ist nicht eingerichtet (Schlüssel + Startseite).")}
    if SYNC["running"]:
        return {"ok": False, "msg": _t("Läuft schon.")}
    SYNC["running"] = True
    z = {"up": 0, "down": 0, "new": 0}
    probleme: list[str] = []
    n = Notion(schluessel)
    try:
        for note in notizen.all_notes():
            if not note.get("notion"):
                continue
            try:
                if was := await _eine(n, note, start):
                    z[was] += 1
            except NotionFehler as e:
                if e.ganz:
                    raise
                probleme.append(f"„{note['title']}“: {e}")
            except ValueError as e:
                probleme.append(f"„{note['title']}“: {e}")
        bekannt = {x.get("notion_id") for x in notizen._alles() if x.get("notion_id")}  # auch Gelöschte: die kommen nicht zurück
        for b in await n.kinder(start):  # neue Seiten in Notion → neue Notizen
            if b.get("type") != "child_page" or b["id"] in bekannt:
                continue
            titel = (b.get("child_page") or {}).get("title") or "Notion"
            try:
                ist, _ = await n.lesen(b["id"])
                notizen.save({"title": titel, "text": _text(ist), "ki": "bedarf", "notion": True, "notion_id": b["id"],
                              "notion_synced": time.time()}, "notion")
                z["new"] += 1
            except NotionFehler as e:
                if e.ganz:
                    raise
                probleme.append(f"„{titel}“: {e}")
            except ValueError as e:
                probleme.append(f"„{titel}“: {e}")
        msg = _t("Notion: {up} hochgeladen, {down} aus Notion übernommen, {new} neu", **z)
        if probleme:
            msg += " · " + _t("{n} Problem(e): {p}", n=len(probleme), p="; ".join(probleme[:3]))
        if any(z.values()) or probleme:
            store.log(msg, "warn" if probleme else "info")
        SYNC.update(last=time.time(), msg=msg)
        return {"ok": not probleme, **z, "msg": msg, "probleme": probleme}
    except Exception as e:
        if not isinstance(e, NotionFehler):
            swallowed()
        text = str(e) or type(e).__name__
        SYNC.update(last=time.time(), msg=_t("Fehler: {e}", e=text))
        store.log(f"Notion-Abgleich: {text}", "warn")
        return {"ok": False, "msg": text}
    finally:
        SYNC["running"] = False
        await n.close()


async def _eine(n: Notion, note: dict, start: str) -> str | None:
    """Eine Notiz abgleichen → „up“, „down“ oder None (nichts zu tun)."""
    nid, pid, stand = note["id"], note.get("notion_id"), float(note.get("updated") or 0)
    titel = {"properties": {"title": {"title": _stueck(note["title"])}}}
    if not pid:  # neu → Seite anlegen
        bl = _baum(zeilen(note["text"]))
        j = await n.req("POST", "/pages", json={"parent": {"page_id": start}, **titel, "children": bl[:100]})
        notizen.merken(nid, stand, notion_id=j["id"], dirty=len(bl) > 100)  # sofort merken: Klappt der Rest nicht, gibt es die Seite nicht doppelt
        if len(bl) > 100:
            await n._anhaengen(j["id"], bl[100:])
        notizen.merken(nid, stand, notion_synced=time.time())
        return "up"
    try:
        pg = await n.req("GET", f"/pages/{pid}")
    except NotionFehler as e:
        if e.status == 404:
            raise NotionFehler(_t("Die Seite gibt es in Notion nicht mehr oder sie ist nicht mehr geteilt. Schalte bei der Notiz „Mit Notion abgleichen“ aus und wieder ein, um sie neu anzulegen."), 404) from None
        raise
    if pg.get("archived") or pg.get("in_trash"):
        notizen.merken(nid, stand, notion=False, notion_id="", notion_stand="")  # in Notion gelöscht → bleibt hier, wird nicht mehr abgeglichen
        return None
    fern, synced = str(pg.get("last_edited_time") or ""), float(note.get("notion_synced") or 0)
    # Notion rundet auf die Minute ab: Eine Änderung kurz nach dem letzten Abgleich trägt dieselbe Zeit → im Zweifel den Inhalt vergleichen
    verdacht = fern != note.get("notion_stand") or synced - _zeit(fern) < 120
    if note.get("dirty"):
        if verdacht and note.get("notion_stand"):  # beide Seiten geändert → die Fassung aus Notion aufheben, bevor sie überschrieben wird
            _aufheben(nid, _text((await n.lesen(pid))[0]))
        if _titel(pg) != note["title"]:
            await n.req("PATCH", f"/pages/{pid}", json=titel)
        await n.schreiben(pid, note["text"])
        notizen.merken(nid, stand, notion_synced=time.time(), notion_stand=fern)
        return "up"
    if not verdacht:
        return None
    text, neu_titel = _text((await n.lesen(pid))[0]), _titel(pg) or note["title"]
    if _inhalt(text) == _inhalt(note["text"]) and neu_titel == note["title"]:
        notizen.merken(nid, stand, notion_synced=time.time(), notion_stand=fern)
        return None
    notizen.save({"id": nid, "title": neu_titel, "text": text, "notion_synced": time.time(), "notion_stand": fern}, "notion")
    return "down"


def _titel(pg: dict) -> str:
    for p in (pg.get("properties") or {}).values():
        if isinstance(p, dict) and isinstance(p.get("title"), list):
            return "".join(x.get("plain_text") or (x.get("text") or {}).get("content", "") for x in p["title"]).strip()
    return ""


def _aufheben(nid: str, text: str):
    """Fassung aus Notion zu den früheren Fassungen legen (nur wenn sie anders ist)."""
    from . import ablage
    with ablage.lock(notizen.FILE):
        items = notizen._alles()
        for x in items:
            if x["id"] == nid and text.strip() and _inhalt(text) not in [_inhalt(f["text"]) for f in x.get("alt") or []] + [_inhalt(x["text"])]:
                x["alt"] = ((x.get("alt") or []) + [{"ts": time.time(), "von": "notion", "text": text}])[-notizen.FASSUNGEN:]
        notizen._store(items)


def faellig(now: float | None = None) -> bool:
    c = conf()
    if not c.get("enabled") or SYNC["running"]:
        return False
    try:
        minuten = max(5, int(c.get("interval") or 15))
    except (TypeError, ValueError):
        minuten = 15
    return (now or time.time()) - SYNC["last"] >= minuten * 60
