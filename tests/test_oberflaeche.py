"""Design-Regeln der Oberfläche, die nie wieder kaputtgehen sollen.

- Keine System-Dialoge (confirm/prompt/alert): die sehen je nach Betriebssystem grau/eckig aus → fxConfirm/fxPrompt/fxChoose.
- Jedes Dropdown bekommt die Flexano-Optik (fxEnhance), jedes Datums-/Uhrzeitfeld den Flexano-Kalender (fxDateEnhance)
  – geprüft live in tools/ui_check.py.
"""
from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "flexano" / "web"


def _js() -> str:
    """Das ganze Dashboard-Skript (app.js + js/*.js)."""
    return "\n".join(f.read_text("utf-8") for f in [WEB / "app.js", *sorted((WEB / "js").glob("*.js"))])


def _code(f: str) -> str:
    return _js() if f == "app.js" else (WEB / f).read_text("utf-8")


def test_keine_system_dialoge():
    for f in ("app.js", "index.html"):
        code = _code(f)
        hits = [m.group(0) for m in re.finditer(r"(?<![\w.$])(?:window\.)?(confirm|prompt|alert)\(", code)]
        assert not hits, f"{f}: System-Dialog benutzt – bitte fxConfirm/fxPrompt nehmen: {hits[:3]}"


def test_nichts_ist_doppelt():
    """Alle Skripte werden zu einem zusammengesetzt: Bei zwei gleichen Namen gilt nur der letzte, bei zwei gleichen ids nur das erste Element."""
    namen = re.findall(r"^(?:async function|function|const|let|var|class) ([\w$]+)", _js(), re.M)
    ids = re.findall(r'\bid="([^"$]+)"', (WEB / "index.html").read_text("utf-8"))
    for liste in (namen, ids):
        assert not {n for n in liste if liste.count(n) > 1}


def test_knoepfe_rufen_nur_was_es_gibt():
    js, html = _js(), (WEB / "index.html").read_text("utf-8")
    da = set(re.findall(r"(?:function|const|let|var|class)\s+([\w$]+)", js)) | set(re.findall(r"window\.([\w$]+)\s*=", js)) | set(re.findall(r"[,{]\s*([\w$]+)\s*(?=[,}=])", js))
    da |= {"if", "for", "setTimeout", "clearTimeout", "encodeURIComponent", "Number", "String", "parseInt", "parseFloat", "requestAnimationFrame", "fetch", "return", "function", "blur"}  # blur(5px) steht in einem Stil
    ruft = {f for text in (js, html) for h in re.findall(r'\bon[a-z]+="([^"]*)"', text) for f in re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", h)}
    assert not ruft - da


def test_dropdown_baukasten_ist_da():
    js, html = _js(), (WEB / "index.html").read_text("utf-8")
    assert "function fxEnhance" in js and "MutationObserver" in js
    assert ".fxpop{" in html and "border-radius:14px" in html.split(".fxpop{", 1)[1].split("}", 1)[0]


def test_kalender_baukasten_ist_da():
    js, html = _js(), (WEB / "index.html").read_text("utf-8")
    assert "function fxDateEnhance" in js and 'input[type="date"]' in js and 'input[type="datetime-local"]' in js
    assert "input.fx-hidden" in html and ".fxday{" in html and ".fxtime{" in html


def test_keine_monats_oder_wochenfelder():
    """month/week kann der Flexano-Kalender (noch) nicht – also gar nicht erst benutzen."""
    for f in ("app.js", "index.html"):
        code = _code(f)
        assert not re.search(r"""type=["']?(month|week)""", code), f"{f}: type=month/week gefunden"


def test_hintergrund_ergebnis_spricht_nur_das_fragende_geraet():
    """Fragt man am Handy, darf der PC zu Hause nicht plötzlich losreden (nur das Gerät mit derselben Sprech-Sitzung)."""
    js = _js()
    assert "if (!inVoice || !VSID || ev.voice_session !== VSID)" in js
    assert "window.FlexanoTTS" in js and "NATIVE_TTS?.stop()" in js


def test_symbolknoepfe_und_auswahlfelder_haben_namen():
    """Knöpfe nur mit Symbol brauchen einen title (daraus wird der Name zum Vorlesen), Auswahlfelder und Textfelder eine Beschriftung."""
    js, html = _js(), (WEB / "index.html").read_text("utf-8")
    ohne = []
    for text in (js, html):
        for m in re.finditer(r"<button\b((?:[^>\"]|\"[^\"]*\")*)>((?:(?!</button>).){0,400})</button>", text, re.S):
            rest = re.sub(r"\$\{ic\([^}]*\)\}|<svg.*?</svg>|<[^>]*>|[\s×✕✖＋+−–]|&times;", "", m.group(2))
            if not rest and not re.search(r"\b(?:title|aria-label)=", m.group(1)):
                ohne.append(m.group(0)[:140])
    beschriftet = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', html))
    for m in re.finditer(r"<(?:select|textarea)\b[^>]*>", html):
        vor = html[:m.start()]
        wer = re.search(r'\bid="([^"]+)"', m.group(0))
        if not re.search(r"\b(?:title|aria-label|placeholder)=", m.group(0)) and vor.rfind("<label") <= vor.rfind("</label") and not (wer and wer.group(1) in beschriftet):
            ohne.append(m.group(0)[:140])
    assert not ohne, "\n".join(ohne)


def test_jede_auswahl_hat_einen_lesbaren_namen():
    from flexano.config import DEFAULTS, OPTIONEN, SCHEMA
    for pfad, (_, _, art, werte) in SCHEMA.items():
        if art == "select" and pfad != "general.ui_language":
            assert set(OPTIONEN.get(pfad, {})) == set(werte), pfad
            stand = DEFAULTS
            for teil in pfad.split("."):
                stand = stand[teil]
            assert stand in werte, pfad
    assert set(OPTIONEN) <= set(SCHEMA)


def _nackt(s: str) -> str:
    """JavaScript ohne Kommentare, Texte und Suchmuster – was in `${…}` steht, bleibt da."""
    out, stapel, letzte, i, n = [], [], "", 0, len(s)
    while i < n:
        c = s[i]
        if s.startswith("//", i):
            i = s.find("\n", i) if s.find("\n", i) > 0 else n
            continue
        if s.startswith("/*", i):
            i = s.find("*/", i) + 2
            continue
        if c in "\"'":
            i += 1
            while s[i] != c:
                i += 2 if s[i] == "\\" else 1
            out.append('""')
            i, letzte = i + 1, '"'
            continue
        if c == "/" and (letzte == "" or letzte in "(,=:[!&|?{};+>" or re.search(r"\b(return|typeof|case)\s*$", "".join(out[-12:]))):
            i, klammer = i + 1, False
            while s[i] != "/" or klammer:
                klammer = True if s[i] == "[" else False if s[i] == "]" else klammer
                i += 2 if s[i] == "\\" else 1
            i, letzte = i + 1, "x"
            continue
        if c == "`" or (c == "}" and stapel and stapel[-1] == 0):
            if c == "}":
                stapel.pop()
            i += 1
            while s[i] != "`" and not s.startswith("${", i):
                i += 2 if s[i] == "\\" else 1
            if s[i] == "`":
                out.append(' "" ')
                i, letzte = i + 1, '"'
            else:
                stapel.append(0)
                out.append(" (")
                i, letzte = i + 2, "("
            continue
        if stapel and c in "{}":
            stapel[-1] += 1 if c == "{" else -1
        out.append(c)
        letzte = letzte if c.isspace() else c
        i += 1
    return "".join(out)


def test_jeder_benutzte_name_ist_da():
    """Wer einen Namen umbenennt oder entfernt, vergisst leicht eine Stelle – im Browser fällt das erst auf, wenn die Seite aufgeht."""
    js = _nackt(_js())
    da = set(re.findall(r"\b(?:const|let|var|function|class)\s+([\w$]+)", js)) | set(re.findall(r"window\.([\w$]+)\s*=", js))
    da |= set(re.findall(r"[,{(]\s*([A-Z][A-Z0-9_]+)\s*(?==|,|\)|\})", js))
    gross = set(re.findall(r"(?<![.\w$])([A-Z][A-Z0-9_]+)\b(?!\s*:[^:])", js))
    fehlt = sorted(gross - da - {"CSS", "JSON", "URL"})
    assert not fehlt, fehlt
    for teil in re.findall(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*(?:=>|\{)", js) + re.findall(r"(?:const|let|var)\s*([\[{][^;=]*[\]}])\s*(?==|\bof\b)", js):
        da |= set(re.findall(r"[\w$]+", teil))  # Parameter und zerlegte Namen
    for teil in re.findall(r"(?:const|let|var)\s+([^;]+);", js):
        da |= set(re.findall(r"(?:^|,)\s*([\w$]+)\s*(?==|,|$)", teil))
    da |= set(re.findall(r"([\w$]+)\s*=>", js)) | set(re.findall(r"([\w$]+)\s*\([^()]*\)\s*\{", js))
    browser = set("""if for while switch catch return typeof function async await of in new delete void else do case throw import fetch setTimeout clearTimeout setInterval clearInterval
        parseInt parseFloat isNaN isFinite Number String Boolean Array ArrayBuffer Object Map Set Date Math Promise RegExp Error Blob File FileReader FormData URL URLSearchParams AbortController
        Audio AudioContext MediaRecorder EventSource WebSocket Notification Image Uint8Array Int16Array Float32Array DataView TextDecoder TextEncoder encodeURIComponent decodeURIComponent
        requestAnimationFrame matchMedia getComputedStyle getSelection MutationObserver IntersectionObserver ResizeObserver structuredClone atob btoa addEventListener Event CustomEvent
        KeyboardEvent MouseEvent DOMParser AudioWorkletNode SpeechSynthesisUtterance Option scrollTo super cancelAnimationFrame browser""".split())
    fehlt = sorted(set(re.findall(r"(?<![.\w$])([a-zA-Z_$][\w$]*)\s*\(", js)) - da - browser)
    assert not fehlt, fehlt
