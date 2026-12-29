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
