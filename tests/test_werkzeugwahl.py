"""Welche Werkzeuge bekommt das Modell – und was für eine Anfrage ist das?"""
import os
import tempfile

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import extras, kontext, werkzeugwahl as W  # noqa: E402
from flexano.tools import TOOLS, Tool, active_tools, alle_laden, angaben, sieht_nur_nach  # noqa: E402

alle_laden()


def namen(text, **kw):
    return [t.name for t in W.waehle(active_tools(), text, **kw).dabei]


@pytest.mark.parametrize("text, werkzeuge", [
    ("Wie wird das Wetter morgen in Ulm?", ["weather"]),
    ("Regnet es heute noch?", ["weather"]),
    ("Wer ist gerade Bundeskanzler?", ["wikipedia", "web_search"]),
    ("Was kostet ein iPhone 17?", ["web_search", "web_fetch"]),
    ("Trag am Freitag um 15 Uhr Zahnarzt ein", ["calendar"]),
    ("Habe ich morgen etwas vor?", ["calendar"]),
    ("Erinnere mich in 20 Minuten an die Pizza", ["schedule_create"]),
    ("Weck mich jeden Tag um 7", ["schedule_create"]),
    ("Setz Milch auf die Einkaufsliste", ["todo"]),
    ("Merk dir, dass ich Vegetarier bin", ["memory"]),
    ("Mach lauter", ["pc"]),
    ("Öffne Firefox", ["pc", "open_with"]),
    ("Mach das Fenster zu", ["pc"]),
    ("Mach einen Screenshot", ["pc"]),
    ("Räum meinen Download-Ordner auf", ["organize_files", "folder_report"]),
    ("Lies die Datei ~/notizen.txt", ["read_file"]),
    ("Finde alle PDFs auf dem Desktop", ["search_files"]),
    ("Mal mir ein Bild von einem Fuchs", ["image_generate"]),
    ("Bau mir eine Webseite für meinen Verein", ["project_build"]),
    ("Erstelle ein 3D-Modell von einem Handyhalter", ["model3d_create"]),
    ("Welche Issues sind auf GitHub offen?", ["github"]),
    ("Mach Netflix auf dem Fernseher an", ["adb"]),
    ("Ist mein Raspberry Pi per SSH erreichbar?", ["ssh"]),
    ("Welche Geräte sind im Heimnetz?", ["network"]),
    ("Gibt es neue Mails?", ["assistant"]),
    ("Sag mir Bescheid, sobald die Grafikkarte wieder auf Lager ist", ["trigger_create", "notify_user"]),
    ("Kopier den Text in die Zwischenablage", ["desktop"]),
    ("Kannst du mir eine neue Funktion einbauen?", ["feature_build"]),
    ("Was haben wir letzte Woche besprochen?", ["session_search"]),
    ("Installiere VLC", ["shell"]),
    ("Remind me tomorrow to call mom", ["schedule_create"]),
])
def test_passende_werkzeuge_sind_dabei(text, werkzeuge):
    got = namen(text)
    assert not [w for w in werkzeuge if w not in got], got


def test_auswahl_ist_klein_und_nichts_geht_verloren():
    alle = active_tools()
    for text in ("Hallo", "Wie wird das Wetter?", "Räum meinen Download-Ordner auf und schick mir danach eine Nachricht aufs Handy", "Was ist 3 mal 4?"):
        w = W.waehle(alle, text)
        assert {t.name for t in w.dabei} | {t.name for t in w.rest} == {t.name for t in alle} and not {t.name for t in w.dabei} & {t.name for t in w.rest}
        assert sum(len(str(t.schema())) for t in w.dabei) < W.BUDGET + 4000
        assert {"web_search", "calculator"} <= {t.name for t in w.dabei}  # die Grundausstattung ist immer dabei


def test_wenige_werkzeuge_kommen_alle_mit():
    alle = active_tools()[:10]
    assert W.waehle(alle, "Hallo") == W.Wahl(alle, [])


def test_eben_benutztes_und_letzte_frage_zaehlen_mit():
    assert "calendar" in namen("Und übermorgen?", frueher=["Welche Termine habe ich morgen?"])
    assert "calendar" in namen("Mach das nochmal", benutzt=["calendar"])


def test_skill_nennt_ein_werkzeug():
    assert "media_edit" in namen("Bereite die Aufnahme vor", zusatz="1. Mit media_edit die Stille entfernen")


def _app(name, beschreibung, gruppe="mcp:wetterapp"):
    async def fn(a, ctx):
        return ""
    return Tool(name, gruppe, beschreibung, {"type": "object", "properties": {}}, fn)


def test_apps_nach_namen_und_beschreibung():
    viele = [_app(f"mcp__crm__feld_{i}", "Etwas anderes ohne Bezug", "mcp:crm") for i in range(20)]
    spotify = _app("mcp__spotify__play", "Spielt einen Titel ab", "mcp:spotify")
    w = W.waehle([*active_tools(), *viele, spotify], "Spiel auf Spotify Musik zum Kochen")
    assert spotify in w.dabei and not [t for t in viele if t in w.dabei]
    w = W.waehle([*active_tools(), *viele[:3]], "Hallo")  # nur wenige Apps: alle dabei
    assert all(t in w.dabei for t in viele[:3])


def test_ausgeschaltete_extras_lassen_sich_einschalten():
    extras.set_enabled("tv", False)
    try:
        assert "extra_feature" in namen("Mach Netflix auf dem Fernseher an")
        assert "extra_feature" not in namen("Wie wird das Wetter?")
    finally:
        extras.set_enabled("tv", True)


def test_nachladen_versteht_namen_themen_und_ungefaehres():
    rest = W.waehle(active_tools(), "Hallo").rest
    for gefragt, erwartet in ((["weather"], "weather"), ("Kalender", "calendar"), (["`github`"], "github"), ("schedule", "schedule_create"), ("GitHub, weather", "weather")):
        neu, fehlt = W.laden(gefragt, rest)
        assert erwartet in [t.name for t in neu] and not fehlt
    assert W.laden(["gibtesnicht"], rest) == ([], ["gibtesnicht"])


def test_uebersicht_nennt_alle_uebrigen():
    rest = W.waehle(active_tools(), "Hallo").rest
    text = W.mehr_tool(rest).description
    assert W.mehr_tool(rest).name == kontext.MEHR and "Kalender: calendar" in text and len(text) < 3500


@pytest.mark.parametrize("text, art", [
    ("Hallo", "plaudern"), ("Guten Morgen!", "plaudern"), ("Danke dir, super!", "plaudern"), ("Hey Flexano, wie geht es dir?", "plaudern"), ("Gute Nacht", "plaudern"),
    ("Hallo, öffne bitte Firefox", "normal"), ("Wie wird das Wetter?", "normal"), ("Mach lauter", "normal"), ("Guten Morgen, was steht heute im Kalender?", "normal"),
    ("Warum ist der Himmel blau?", "schwer"), ("Erklär mir den Unterschied zwischen TCP und UDP", "schwer"),
    ("Recherchiere gründlich drei Anbieter, vergleiche sie ausführlich und schreibe danach einen Bericht als Datei", "gross"),
    ("Such alle Rechnungen aus 2025, sortiere sie nach Monat, erstelle danach eine Tabelle und schick sie mir anschließend per Mail", "gross"),
])
def test_umfang(text, art):
    assert W.umfang(text) == art


def test_gibt_auf_erkennt_nur_echtes_aufgeben():
    for t in ("Das kann ich leider nicht.", "Ich habe keinen Zugriff auf deinen Kalender.", "Dazu bin ich nicht in der Lage.", "I can't do that."):
        assert W.gibt_auf(t), t
    for t in ("Erledigt.", "Die Datei gibt es nicht.", "Das ist kein Problem.", "Bei Regen kannst du nicht grillen. " * 40):
        assert not W.gibt_auf(t), t


def test_terminal_hat_dieselben_werkzeuge_wie_der_server():
    import subprocess
    import sys
    code = "from flexano import agent, tools; tools.alle_laden(); a = set(tools.TOOLS); import flexano.server; print(sorted(set(tools.TOOLS) ^ a))"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "[]", r.stdout + r.stderr


# ------------------------------------------------------------------ Angaben des Modells zurechtrücken
SCHEMA = {"properties": {"n": {"type": "integer"}, "an": {"type": "boolean"}, "query": {"type": "string"}, "liste": {"type": "array", "items": {"type": "string"}}, "art": {"type": "string", "enum": ["PDF", "txt"]}},
          "required": ["query"]}


@pytest.mark.parametrize("rein, raus", [
    ({"query": "x", "n": "5"}, {"query": "x", "n": 5}), ({"query": "x", "n": 5.0}, {"query": "x", "n": 5}), ({"query": "x", "n": "viele"}, {"query": "x", "n": "viele"}),
    ({"query": "x", "an": "ja"}, {"query": "x", "an": True}), ({"query": "x", "an": "false"}, {"query": "x", "an": False}), ({"query": "x", "an": 1}, {"query": "x", "an": True}),
    ({"query": "x", "liste": '["a", "b"]'}, {"query": "x", "liste": ["a", "b"]}), ({"query": "x", "liste": "a, b"}, {"query": "x", "liste": ["a", "b"]}), ({"query": "x", "liste": "a"}, {"query": "x", "liste": ["a"]}),
    ({"query": 5}, {"query": "5"}), ({"query": "x", "art": "pdf"}, {"query": "x", "art": "PDF"}), ({"q": "Hund"}, {"query": "Hund"}), ({"q": "Hund", "n": 3, "x": "y"}, {"q": "Hund", "n": 3, "x": "y"}),
])
def test_angaben(rein, raus):
    assert angaben(rein, SCHEMA) == raus


def test_einzahl_statt_mehrzahl():
    schema = {"properties": {"tasks": {"type": "array", "items": {"type": "object"}}}, "required": ["tasks"]}
    assert angaben({"task": "Suche Hotels"}, schema) == {"tasks": ["Suche Hotels"]}
    assert angaben({"text": "Suche Hotels"}, schema) == {"text": "Suche Hotels"}


def test_nur_nachsehen_darf_gleichzeitig_laufen():
    for name, args in (("web_search", {}), ("read_file", {}), ("http_request", {"url": "x"}), ("pc", {"action": "wifi_status"}), ("calendar", {"action": "list"}), ("github", {"action": "overview"})):
        assert sieht_nur_nach(name, args, TOOLS.get(name)), (name, args)
    for name, args in (("shell", {"command": "ls"}), ("write_file", {}), ("http_request", {"method": "post"}), ("pc", {"action": "volume"}), ("calendar", {"action": "add"}), ("github", {"action": "merge"}), ("memory", {})):
        assert not sieht_nur_nach(name, args, TOOLS.get(name)), (name, args)
    lesen, schreiben = _app("mcp__x__get", "d"), _app("mcp__x__set", "d")
    schreiben.writes = True
    assert sieht_nur_nach("mcp__x__get", {}, lesen) and not sieht_nur_nach("mcp__x__set", {}, schreiben)
