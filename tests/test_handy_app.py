"""Die Android-App lässt sich hier nicht bauen – aber ihre Texte und Seiten lassen sich prüfen."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main"
UI = APP / "assets" / "ui"


def _kotlin() -> str:
    return "\n".join(f.read_text("utf-8") for f in sorted((APP / "java").rglob("*.kt")))


def _texte(ordner: str) -> dict[str, str]:
    return dict(re.findall(r'<string name="(\w+)"[^>]*>(.*?)</string>', (APP / "res" / ordner / "strings.xml").read_text("utf-8")))


def test_jeder_text_ist_da_und_uebersetzt():
    de, en = _texte("values"), _texte("values-en")
    assert set(de) - set(en) <= {"app_name"} and not set(en) - set(de)
    benutzt = set(re.findall(r"R\.string\.(\w+)", _kotlin()))
    for f in (APP / "res").rglob("*.xml"):
        benutzt |= set(re.findall(r"@string/(\w+)", f.read_text("utf-8")))
    benutzt |= set(re.findall(r"@string/(\w+)", (APP / "AndroidManifest.xml").read_text("utf-8")))
    assert not benutzt - set(de)
    for k in en:  # gleiche Platzhalter
        assert sorted(re.findall(r"%\d\$s", de[k])) == sorted(re.findall(r"%\d\$s", en[k])), k


@pytest.mark.skipif(not shutil.which("node"), reason="Node fehlt")
def test_app_seiten_sind_ganz_auf_englisch():
    """Jeder sichtbare Text und jede Meldung aus der App hat eine englische Fassung."""
    meldungen = set(re.findall(r'(?:Exception|put\("msg",|return|var last =|last = )\s*\(?"([^"$]{12,})"', _kotlin()))
    meldungen |= {m for m in re.findall(r'"([^"$(]+ nicht erreichbar) \(\$', _kotlin())}
    meldungen -= {"Zertifikat passt nicht zu deinem Flexano", "Verbinde mit deinem PC …"}  # steht nur in Klammern dahinter bzw. auf der Seite
    assert len(meldungen) >= 8
    seiten = {}
    for f in sorted(UI.glob("*.html")):
        s = f.read_text("utf-8")
        texte = [x.strip() for x in re.findall(r"<(\w+)(?=[^>]*\sdata-t[\s>])[^>]*>(.*?)</\1>", s, re.S) for x in [x[1]]]
        texte += re.findall(r'[^\w]t\("((?:[^"\\]|\\.)*)"\)', s)
        seiten[f.name] = {"en": (re.search(r"window\.EN_TEXT = (\{.*?\});", s, re.S) or [0, "{}"])[1], "texte": texte}
    code = "const window = {}, document = { addEventListener() {}, getElementById: () => null };\n" \
        "Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' } });\n" + (UI / "ui.js").read_text("utf-8") + "\nconst fehlt = [];\n"
    for name, x in seiten.items():
        code += f"window.EN_TEXT = {x['en']};\nfor (const s of {json.dumps(x['texte'], ensure_ascii=False)}) if (!(s in window.EN_TEXT) && !(s in EN_COMMON)) fehlt.push({json.dumps(name)} + ': ' + s);\n"
    code += f"window.EN_TEXT = {{}};\nfor (const s of {json.dumps(sorted(meldungen), ensure_ascii=False)}) if (!(s in EN_COMMON)) fehlt.push('Meldung: ' + s);\n"
    code += "console.log(JSON.stringify([fehlt, appText('Fehler 500'), appText('Im WLAN nicht erreichbar (timeout)'), appText('PC nicht erreichbar'), appText('something else')]));"
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    fehlt, *rest = json.loads(r.stdout)
    assert not fehlt
    assert rest == ["Error 500", "Not reachable on Wi-Fi (timeout)", "PC not reachable", "something else"]


def test_app_oeffnet_nur_eigene_adressen():
    """Den Hauptbildschirm können auch andere Apps starten – ein mitgeschickter Weg darf nie zu einer fremden Adresse werden."""
    haupt = next((APP / "java").rglob("MainActivity.kt")).read_text("utf-8")
    assert haupt.count('getStringExtra("path")') == 1 and 'getStringExtra("path")?.takeIf { it.startsWith("/") }' in haupt
    assert 'url.startsWith("$b/")' in haupt
