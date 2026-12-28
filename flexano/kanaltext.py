"""Antworten für die Chat-Kanäle aufbereiten.

Modelle schreiben Markdown. Telegram und Matrix wollen HTML, Slack hat eine eigene Schreibweise, Signal und Push-Nachrichten zeigen nur
schlichten Text – und jeder Dienst hat eine andere Höchstlänge. Hier wird umgeschrieben und an Absätzen geteilt statt mitten im Wort.
Was in einem Code-Block steht, bleibt Zeichen für Zeichen gleich (wichtig für Befehle, die jemand erlauben soll).
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from typing import Callable

_ZAUN = re.compile(r"^\s{0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)[ \t]*$")
_TITEL = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_LINIE = re.compile(r"^\s{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_PUNKT = re.compile(r"^(\s*)[-*+]\s+(?:\[([ xX])\]\s+)?(.*)$")
_ZITAT = re.compile(r"^\s{0,3}>\s?(.*)$")
_TRENNER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$|^\s*\|\s*:?-+:?\s*\|\s*$")

_URL = r"(?:https?://|mailto:|tel:)(?:[^\s()<>]|\([^\s()<>]*\))+"
_CODE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_LINK = re.compile(rf'!?\[([^\]\n]*)\]\(<?({_URL})>?(?:\s+"[^"\n]*")?\)')
_NACKT = re.compile(rf"<({_URL})>|({_URL})")
_FETT = re.compile(r"\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?!\*)|(?<!\w)__(?=[^\s_])(.+?)(?<=[^\s_])__(?!\w)")
_KURSIV = re.compile(r"(?<![\w*\\])\*(?=[^\s*])([^*]+?)(?<=[^\s*])\*(?![\w*])|(?<![\w_\\])_(?=[^\s_])([^_]+?)(?<=[^\s_])_(?!\w)")
_DURCH = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_STEUER = dict.fromkeys(range(9))  # diese Zeichen benutzt _im_satz selbst als Platzhalter
_FORMEL = re.compile(r"\\\((.+?)\\\)|\\\[(.+?)\\\]|\$\$(.+?)\$\$")


@dataclass(frozen=True)
class Stil:
    esc: Callable[[str], str]
    fett: tuple[str, str]
    kursiv: tuple[str, str]
    durch: tuple[str, str]
    code: tuple[str, str]
    link: Callable[[str, str], str]          # (fertiger Text, Adresse)
    block: Callable[[str, str], str]         # (Inhalt, Sprache)
    zitat: Callable[[str], str]              # (fertige Zeilen)
    umbruch: str = "\n"


# ------------------------------------------------------------------ Zerlegen
def _naechster(zaun: str, zeile: str) -> str:
    """Zustand nach dieser Zeile: "" = außerhalb, sonst der Zaun, der den Code-Block geöffnet hat."""
    m = _ZAUN.match(zeile)
    if not m:
        return zaun
    if not zaun:
        return m[1] + m[2]
    auf = re.match(r"[`~]+", zaun)[0]
    return "" if not m[2] and m[1][0] == auf[0] and len(m[1]) >= len(auf) else zaun


def _bloecke(md: str) -> list[tuple[str, str]]:
    """→ [(Sprache oder None für normalen Text, Inhalt)]"""
    out: list[tuple[str | None, list[str]]] = []
    zaun = ""
    for zeile in md.split("\n"):
        neu = _naechster(zaun, zeile)
        if neu != zaun:
            if neu:
                out.append((neu.lstrip("`~"), []))
            else:
                out.append((None, []))
            zaun = neu
            continue
        if not out:
            out.append((None, []))
        out[-1][1].append(zeile)
    return [(s, "\n".join(z)) for s, z in out if s is not None or z]


def _zellen(zeile: str) -> list[str]:
    z = zeile.strip().removeprefix("|")
    z = z[:-1] if z.endswith("|") and not z.endswith("\\|") else z
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", z)]


def ohne_tabellen(md: str) -> str:
    """Tabellen werden Listen: Auf dem Handy sind Spalten unlesbar, und kaum ein Dienst kann sie."""
    out: list[str] = []
    zaun, zeilen, i = "", (md or "").replace("\r\n", "\n").translate(_STEUER).split("\n"), 0
    while i < len(zeilen):
        z = zeilen[i]
        neu = _naechster(zaun, z)
        if not zaun and not neu and "|" in z and i + 1 < len(zeilen) and _TRENNER.match(zeilen[i + 1]):
            kopf, i = _zellen(z), i + 2
            while i < len(zeilen) and "|" in zeilen[i] and zeilen[i].strip():
                werte = _zellen(zeilen[i])
                erste = werte[0] if werte else ""
                paare = [(k, w) for k, w in zip(kopf[1:] + [""] * len(werte), werte[1:]) if w]
                if len(kopf) == 2:
                    rest = paare[0][1] if paare else ""
                else:
                    rest = " · ".join(f"{k}: {w}" if k else w for k, w in paare)
                fett = erste if not erste or "**" in erste else f"**{erste}**"
                out.append("- " + (f"{fett}: {rest}" if len(kopf) == 2 and rest and fett else " – ".join(x for x in (fett, rest) if x)))
                i += 1
            continue
        zaun = neu
        out.append(z)
        i += 1
    return "\n".join(out)


def _im_satz(text: str, s: Stil) -> str:
    """Fett, kursiv, Links und Code innerhalb einer Zeile."""
    fertig: list[str] = []

    def weg(x: str) -> str:
        fertig.append(x)
        return f"\0{len(fertig) - 1}\0"

    text = _CODE.sub(lambda m: weg(s.code[0] + s.esc(m[2].strip() if m[2].strip() else m[2]) + s.code[1]), text)
    text = _FORMEL.sub(lambda m: weg(s.esc((m[1] or m[2] or m[3]).strip())), text)
    text = _LINK.sub(lambda m: weg(s.link(_im_satz(m[1], s) if m[1].strip() else "", m[2])), text)
    text = _NACKT.sub(lambda m: weg(s.link("", m[1] or m[2].rstrip(".,;:!?")) + s.esc("" if m[1] else m[2][len(m[2].rstrip(".,;:!?")):])), text)
    text = s.esc(text)
    marken = {}  # erst am Ende einsetzen: Slacks *fett* sähe sonst wieder wie kursiv aus
    for i, (muster, paar) in enumerate(((_FETT, s.fett), (_DURCH, s.durch), (_KURSIV, s.kursiv))):
        a, b = chr(1 + 2 * i), chr(2 + 2 * i)
        marken |= {ord(a): paar[0], ord(b): paar[1]}
        text = muster.sub(lambda m, a=a, b=b: a + next(g for g in m.groups() if g is not None) + b, text)
    text = re.sub(r"\\([*_`~#>\[\]()|\\])", r"\1", text).translate(marken)
    while "\0" in text:  # auch Verschachteltes (Code in einem Link) wieder einsetzen
        text = re.sub(r"\0(\d+)\0", lambda m: fertig[int(m[1])], text)
    return text


def umschreiben(md: str, s: Stil) -> str:
    teile_: list[tuple[bool, str]] = []  # (eigener Block?, Text)
    zitat: list[str] = []

    def zitat_fertig():
        if zitat:
            teile_.append((True, s.zitat(s.umbruch.join(zitat))))
            zitat.clear()
    for sprache, inhalt in _bloecke(ohne_tabellen(md).strip("\n")):
        if sprache is not None:
            zitat_fertig()
            teile_.append((True, s.block(inhalt, sprache)))
            continue
        for z in inhalt.split("\n"):
            if m := _ZITAT.match(z):
                zitat.append(_im_satz(m[1], s))
                continue
            zitat_fertig()
            if m := _TITEL.match(z):
                teile_.append((False, s.fett[0] + _im_satz(m[2].replace("**", ""), s) + s.fett[1] if m[2] else ""))
            elif _LINIE.match(z):
                teile_.append((False, "———"))
            elif m := _PUNKT.match(z):
                teile_.append((False, m[1].replace("\t", "  ") + {"": "•", " ": "☐"}.get(m[2] or "", "☑") + " " + _im_satz(m[3], s)))
            else:
                teile_.append((False, _im_satz(z, s)))
    zitat_fertig()
    out = ""
    for i, (block, t) in enumerate(teile_):
        if i:
            out += "\n" if block or teile_[i - 1][0] else s.umbruch
        out += t
    return out.strip("\n")


# ------------------------------------------------------------------ Teilen
def teile(text: str, n: int) -> list[str]:
    """Stücke von höchstens n Zeichen, geteilt an Absätzen, Zeilen, Sätzen oder Wörtern.
    Ein Code-Block, der nicht hineinpasst, wird geschlossen und im nächsten Stück wieder geöffnet."""
    rest, zaun, out = (text or "").strip("\n"), "", []
    while rest.strip():
        kopf = zaun + "\n" if zaun else ""
        if len(kopf) + len(rest) <= n:
            out.append(kopf + rest)
            break
        platz = max(1, n - len(kopf) - 12)  # Rest: Platz, um einen offenen Block zu schließen
        fenster = rest[:platz]
        for sep, ab in (("\n\n", .4), ("\n", .4), (". ", .4), ("! ", .4), ("? ", .4), (" ", .2)):
            schnitt = fenster.rfind(sep)
            if schnitt >= platz * ab:
                schnitt += len(sep.rstrip())
                break
        else:
            schnitt = platz
        stueck, rest = rest[:schnitt], rest[schnitt:]
        for zeile in stueck.split("\n"):
            zaun = _naechster(zaun, zeile)
        rest = rest.removeprefix("\n") if zaun else rest.lstrip()
        out.append(kopf + stueck.rstrip() + ("\n" + re.match(r"[`~]+", zaun)[0] if zaun else ""))
    return out


# ------------------------------------------------------------------ Die einzelnen Dienste
def _esc(t: str) -> str:
    return _html.escape(t, quote=False)


def _html_link(text: str, url: str) -> str:
    return f'<a href="{_html.escape(url)}">{text or _esc(url)}</a>'


def _html_block(inhalt: str, sprache: str) -> str:
    return f'<pre><code class="language-{_html.escape(sprache)}">{_esc(inhalt)}</code></pre>' if sprache else f"<pre>{_esc(inhalt)}</pre>"


_TELEGRAM = Stil(_esc, ("<b>", "</b>"), ("<i>", "</i>"), ("<s>", "</s>"), ("<code>", "</code>"), _html_link, _html_block, lambda t: f"<blockquote>{t}</blockquote>")
_WEB = Stil(_esc, ("<b>", "</b>"), ("<i>", "</i>"), ("<del>", "</del>"), ("<code>", "</code>"), _html_link, _html_block, lambda t: f"<blockquote>{t}</blockquote>", "<br>\n")
_SLACK = Stil(_esc, ("*", "*"), ("_", "_"), ("~", "~"), ("`", "`"), lambda t, u: f"<{_esc(u)}|{t}>" if t else f"<{_esc(u)}>",
              lambda t, _: f"```\n{_esc(t)}\n```", lambda t: "\n".join("> " + z for z in t.split("\n")))
_SCHLICHT = Stil(str, ("", ""), ("", ""), ("", ""), ("", ""), lambda t, u: f"{t} ({u})" if t and t != u else u.removeprefix("mailto:"),
                 lambda t, _: t, lambda t: "\n".join("> " + z for z in t.split("\n")))


def telegram(md: str, n: int = 3900) -> list[tuple[str, str]]:
    """→ [(HTML, derselbe Teil als schlichter Text, falls Telegram das HTML ablehnt)]"""
    return [(umschreiben(t, _TELEGRAM), umschreiben(t, _SCHLICHT)) for t in teile(ohne_tabellen(md), n)] or [("(leer)", "(leer)")]


def slack(md: str, n: int = 3500) -> list[str]:
    return [umschreiben(t, _SLACK) for t in teile(ohne_tabellen(md), n)] or ["(leer)"]


def discord(md: str, n: int = 1950) -> list[str]:
    """Discord kann Markdown, nur keine Tabellen, Linien und kleinen Überschriften."""
    out, zaun = [], ""
    for z in ohne_tabellen(md).split("\n"):
        neu = _naechster(zaun, z)
        if not zaun and not neu:
            if (m := _TITEL.match(z)) and len(m[1]) > 3:
                z = f"**{m[2].replace('**', '')}**"
            elif _LINIE.match(z):
                z = "———"
        zaun = neu
        out.append(z)
    return teile("\n".join(out), n) or ["(leer)"]


def schlicht(md: str, n: int = 0) -> list[str]:
    """Ohne jede Auszeichnung (Signal, Push, E-Mail-Text). n = 0: nicht teilen."""
    text = ohne_tabellen(md)
    return [umschreiben(t, _SCHLICHT) for t in (teile(text, n) if n else [text] if text.strip() else [])] or ["(leer)"]


def web(md: str) -> str:
    """HTML für Matrix und E-Mail."""
    return umschreiben(md, _WEB)


def woertlich(text: str) -> str:
    """Text, der genau so ankommen muss (ein Befehl, der erlaubt werden soll): als Code-Block, dessen Zaun im Text nicht vorkommt."""
    laengste = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    return f"{'`' * (laengste + 1)}\n{text}\n{'`' * (laengste + 1)}"
