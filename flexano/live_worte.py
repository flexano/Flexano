"""Live-Steuerung: was der Nutzer von einem Schritt liest und hört.

Im Verlauf steht jeder Schritt auf Deutsch in fester Form („geklickt: …“, „NICHT gemacht: …“). Den liest die KI, und der Code erkennt daran,
was passiert ist. Hier wird daraus der Satz für den Nutzer, in seiner Sprache und an ihn gerichtet."""
from __future__ import annotations

import re

from .i18n import t as _t

_ORT = r"(?: \(dort liegt laut System: .*\))?"
DONE = [
    (r"geklickt: (.*?)" + _ORT, lambda m: _t("geklickt: {was}", was=m[1])),
    (r"doppelt geklickt: (.*?)" + _ORT, lambda m: _t("doppelt geklickt: {was}", was=m[1])),
    (r"rechts geklickt: (.*?)" + _ORT, lambda m: _t("rechts geklickt: {was}", was=m[1])),
    (r"gezogen: (.*)", lambda m: _t("gezogen: {was}", was=m[1])),
    (r"getippt: (.*)", lambda m: _t("getippt: {was}", was=m[1])),
    (r"Taste (.*)", lambda m: _t("Taste {was}", was=m[1])),
    (r"gescrollt \((-?)\d+\)", lambda m: _t("nach oben gescrollt") if m[1] else _t("nach unten gescrollt")),
    (r"gewartet", lambda m: _t("gewartet")),
    (r"Programm geöffnet: (.*)", lambda m: _t("Programm geöffnet: {was}", was=m[1])),
    (r"Programm war schon offen, nach vorne geholt: (.*)", lambda m: _t("Programm war schon offen, nach vorne geholt: {was}", was=m[1])),
    (r"Fenster geschlossen: (.*)", lambda m: _t("Fenster geschlossen: {was}", was=m[1])),
    (r"Fenster nach vorne geholt: (.*)", lambda m: _t("Fenster nach vorne geholt: {was}", was=m[1])),
    (r"Fenster groß gemacht: (.*)", lambda m: _t("Fenster groß gemacht: {was}", was=m[1])),
    (r"Fenster nach (links|rechts) gelegt: (.*)", lambda m: _t("Fenster nach links gelegt: {was}", was=m[2]) if m[1] == "links" else _t("Fenster nach rechts gelegt: {was}", was=m[2])),
    (r"Fenster minimiert: (.*)", lambda m: _t("Fenster minimiert: {was}", was=m[1])),
]
WHY = [
    (r"Element \d+ ist nicht mehr da", lambda m: _t("Die Stelle ist nicht mehr da oder verdeckt.")),
    (r"Kein Fenster zum Scrollen", lambda m: _t("Vorne liegt kein Fenster zum Scrollen.")),
    (r"(Vorne|Dort) liegt ein gesperrtes Programm|Das ist ein gesperrtes Programm", lambda m: _t("Vorne liegt ein gesperrtes Programm, das bediene ich nicht.")),
    (r"das Flexano-Fenster", lambda m: _t("Vorne liegt nur mein eigenes Fenster. Hol zuerst das Programm nach vorne, das ich bedienen soll.")),
    (r"Dafür brauche ich die Maus", lambda m: _t("Dafür brauche ich die Maus, und „Maus benutzen“ ist ausgeschaltet.")),
    (r"„(.*)“ lässt sich ohne Maus nicht auslösen", lambda m: _t("„{was}“ lässt sich ohne Maus nicht auslösen. Schalte „Maus benutzen“ ein.", was=m[1])),
    (r"Es hat sich ein anderes Fenster davorgeschoben", lambda m: _t("Es hat sich ein anderes Fenster davorgeschoben, deshalb habe ich aufgehört.")),
    (r"Beim Tippen hat sich", lambda m: _t("Beim Tippen hat sich ein anderes Fenster oder ein Passwort-Feld davorgeschoben, deshalb habe ich aufgehört.")),
    (r"Passwörter und Zahlungsdaten", lambda m: _t("Passwörter und Zahlungsdaten gib bitte selbst ein.")),
    (r"Das Startmenü öffnest du nicht per Taste", lambda m: _t("Das Startmenü öffne ich nicht per Taste. Sag einfach „Öffne …“ und den Namen des Programms.")),
    (r"Das Fenster ist nicht \(mehr\) da", lambda m: _t("Das Fenster ist nicht mehr da.")),
    (r"„(.*)“ ist noch offen", lambda m: _t("„{was}“ ist noch offen. Vielleicht fragt es, ob es speichern soll. Das entscheidest du.", was=m[1])),
    (r"„(.*)“ ließ sich nicht verschieben", lambda m: _t("„{was}“ ließ sich nicht verschieben.", was=m[1])),
    (r"geht nur unter Linux und Windows", lambda m: _t("Programme direkt öffnen geht nur unter Linux und Windows.")),
    (r"Im Startmenü gibt es kein Programm „(.*?)“", lambda m: _t("Im Startmenü gibt es kein Programm „{name}“.", name=m[1])),
    (r"„(.*)“ wurde gestartet, aber", lambda m: _t("„{name}“ wurde gestartet, aber es ist kein Fenster aufgegangen.", name=m[1])),
]


def said(line: str) -> str:
    """„geklickt: Speichern“ → derselbe Satz in der Sprache des Nutzers. Unbekanntes bleibt, wie es ist."""
    line = line.removeprefix("- ")
    return next((say(m) for pattern, say in DONE if (m := re.fullmatch(pattern, line, re.S))), line)


def why(line: str) -> str:
    """Warum ein Schritt nicht ging, für den Nutzer: ohne die Angaben, die nur der KI helfen"""
    if got := next((say(m) for pattern, say in WHY if (m := re.search(pattern, line, re.S))), ""):
        return got
    line = re.sub(r"^(- )?(NICHT gemacht|Ging nicht):? ?", "", line)
    inner = re.fullmatch(r"\{.*?\} ?\((.*)\)", line, re.S)  # „{'a': 'click'} (Grund)“
    return (inner.group(1) if inner else line)[:200]
