"""Die Anweisung an das Modell: wer Flexano ist, wie er arbeitet, was er über den Nutzer weiß.

Sie besteht aus Abschnitten mit einem Rang. Wird es für ein Modell zu eng, fallen die mit hohem Rang zuerst weg (siehe kontext.py):
  0 = unverzichtbar · 1 = wichtig · 2 = hilfreich · 3 = nett zu haben
Vorne steht, was von Frage zu Frage gleich bleibt (das können Anbieter zwischenspeichern), hinten Uhrzeit, Kalender und Ähnliches.
"""
from __future__ import annotations

import re
import time

from . import extras, i18n, osapi, store
from .config import settings
from .fehler import swallowed
from .kontext import MEHR

WOCHENTAG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


def jetzt() -> str:
    t = time.localtime()
    return f"{WOCHENTAG[t.tm_wday]}, {time.strftime('%d.%m.%Y %H:%M', t)}"


# ------------------------------------------------------------------ Aufgaben, die EIN Werkzeug komplett erledigt
_BAU = r"\b(?:bau(?:e|en|t|st)?|erstell(?:e|en|t|st)?|programmier\w*|entwickel?n?|entwirf|mach(?:e|en|t|st)?|schreib(?:e|en|t|st)?|generier\w*|build|create|make|write)\b"
_WEB = r"\S*(?:webseite|website|homepage|web-?app|landing-?page|portfolio|quiz)\w*"
_DING = r"\S*(?:spiel|game|app|programm|rechner|präsentation|webseite|website)(?:e|s|chen)?\b"
_BUILD = re.compile(rf"{_BAU}(?:.{{0,60}}?\b{_WEB}|.{{0,40}}?\b(?:ein(?:e|en)?|a|an)\s+(?:[\w-]+\s+){{0,3}}?{_DING})", re.I | re.S)
_CHANGE = re.compile(rf"\b(?:änder|aender|verbesser|pass|erweiter)\w*\b.{{0,40}}?\b(?:mein|dein|das|die|den)\w*\s+(?:[\w-]+\s+)?(?:{_WEB}|\S*(?:spiel|projekt|programm|app)\b)", re.I | re.S)
_3D = re.compile(r"\b3\s*-?\s*d\b|\bstl\b|3d-druck|\bdrucken\b.{0,30}\b(teil|halter|modell)", re.I)


def whole_job_tool(text: str, tool_names: set) -> str:
    """Erledigt ein einziges Werkzeug die ganze Aufgabe (Webseite bauen, 3D-Modell …)? Dann darf niemand sie in Schritte zerlegen."""
    t = text or ""
    if "model3d_create" in tool_names and _3D.search(t) and re.search(r"\b(bau|erstell|mach|entwirf|entwerf|modellier|generier|änder|aender|design)", t, re.I):
        return "model3d_create"
    if "project_build" in tool_names and (_BUILD.search(t) or _CHANGE.search(t)) and "funktion" not in t.lower():
        return "project_build"
    if "feature_build" in tool_names and re.search(r"\bneue\w*\s+(funktion|fähigkeit)\b", t, re.I):
        return "feature_build"
    return ""


# ------------------------------------------------------------------ Arbeitsregeln: nur die, zu denen auch das Werkzeug dabei ist
_GEHEIM = ("secret_list", "secret_request", "shell", "browser", "http_request", "ssh", "pc")
REGELN: list[tuple[tuple, str]] = [
    ((), "Was du sicher weißt (Smalltalk, Allgemeinwissen, Texte, Übersetzungen), beantwortest du sofort und ohne Werkzeug."),
    (("*",), "Soll etwas getan werden, dann tu es mit den Werkzeugen und sag danach kurz, was passiert ist. Nicht nur erklären, wie es geht."),
    ((MEHR,), f"Fehlt dir ein passendes Werkzeug, hol es mit `{MEHR}`. Sag nie „das kann ich nicht“, ohne dort nachgesehen und es versucht zu haben."),
    (("calculator",), "Rechne nie im Kopf, nimm `calculator`."),
    (("web_search",), "Alles, was sich ändert (Nachrichten, Preise, Versionen, Ämter, Öffnungszeiten), schlägst du mit `web_search` nach, Genaueres mit `web_fetch`. Reichen "
                      "1–2 gute Quellen, hör auf zu suchen. Findest du nach 3 Suchen nichts Genaues, sag das und gib höchstens eine klar gekennzeichnete Schätzung."),
    (("*",), "Meldet ein Werkzeug einen Fehler, lies ihn und geh anders vor. Nie zweimal genau dasselbe versuchen."),
    ((), "Erfinde nichts: keine Ergebnisse, Links, Zahlen oder Dateiinhalte. Hat etwas nicht geklappt, sag es ehrlich."),
    (("write_file", "edit_file", "shell"), "Dateien erst ansehen, dann ändern. Nach einer Änderung kurz prüfen, ob sie stimmt."),
    (("memory",), "Nennt der Nutzer etwas Dauerhaftes über sich (Name, Vorlieben, Geräte, Pläne), merk es dir mit `memory` (target=user). "
                 "Sagt er, was du ab jetzt immer oder nie tun sollst, speicher es dort als Regel (target=rules)."),
    (("show",), "Soll der Nutzer etwas sehen (Bild, Datei, Tabelle, Diagramm) → `show`."),
    (("browser",), "Webseiten mit Klicks, Formularen oder Login → `browser`, reines Lesen → `web_fetch`."),
    (("pc",), "Der PC gehört zu deinen Aufgaben: Lautstärke, Helligkeit, WLAN, Bluetooth, Fenster, Drucker, Installieren → `pc`. Ein Programm oder eine Datei öffnen → `open_with`. "
              "Fremde Programme bedienen: `pc` look, dann click/type/key. Admin-Rechte: `pc` admin (Passwort kommt aus dem Tresor)."),
    (("calendar",), "Nennt der Nutzer einen Termin, trag ihn mit `calendar` ein. Richte dich nach dem Kalender (Urlaub, Termine)."),
    (("ask_user",), "Liegt eine Entscheidung wirklich beim Nutzer (Geschmack, Geld, Konto, fehlende Angabe) → `ask_user` mit 2–5 Möglichkeiten. Kleinigkeiten entscheidest du selbst."),
    (_GEHEIM, "Passwörter und API-Keys nie im Klartext verlangen oder schreiben. Der Platzhalter {{tresor:NAME}} wird beim Ausführen durch den echten Wert ersetzt, du siehst ihn nie. "
              "Vorhandene Namen zeigt `secret_list`, Fehlendes erfragt `secret_request`."),
]
HINWEISE: list[tuple[tuple, str]] = [
    (("feature_build",), "Will der Nutzer eine NEUE Funktion oder Fähigkeit für Flexano → immer `feature_build` (testet, fragt nach Zusatzpaketen, schaltet ohne Neustart ein). "
                         "Nie selbst Dateien in den extensions-Ordner schreiben oder Pakete dafür installieren."),
    (("project_build",), "Will der Nutzer eine Webseite, Web-App, ein Spiel, einen Rechner, ein Quiz oder ein Programm FÜR SICH → `project_build` mit der ganzen Aufgabe in einem Aufruf "
                         "(baut, testet im Browser, sichert Versionen). Ändern: project_build mit name. Nicht von Hand mit write_file."),
    (("widget",), "Widget für den Handy-Startbildschirm → `widget` action=add mit einem LESENDEN Werkzeug als Quelle. Danach erklären, wie man es am Handy hinzufügt."),
    (("github",), "GitHub: Links mit action=open url=… öffnen. „Was liegt an?“ → overview. Code ändern: erst lesen (read/search), dann change (alle Dateien in einem Commit + PR). Roter Build → ci."),
    (("media_edit",), "Bild, Musik oder Video bearbeiten (auch Anhänge) → `media_edit`. Anbieter oder Modell nur angeben, wenn der Nutzer eins nennt."),
    (("model3d_create",), "3D-Modell oder Druckteil → `model3d_create` (baut und prüft, GLB/STL/OBJ). Angehängte 3D-Dateien: einbauen mit attach, umwandeln mit `model3d_convert`."),
    (("network",), "Heimnetz: `network` findet Geräte, pingt, prüft Ports und weckt per Wake-on-LAN. Smart-Home-Geräte und Web-Schnittstellen → `http_request`."),
    (("adb",), "Fire TV und Android-Geräte → `adb`."),
    (("ssh",), "Andere Rechner (Raspberry Pi, NAS, Server) → `ssh`."),
]
ZUGRIFF = {
    "aus": "KOMPLETT GESCHÜTZT – keine Datei- und PC-Werkzeuge. Sag dem Nutzer, wenn du dafür Zugriff bräuchtest.",
    "nur_lesen": "NUR LESEN – nichts verändern oder ausführen.",
    "nachfragen": "NACHFRAGEN – Veränderndes bestätigt der Nutzer vorher (die Rückfrage kommt von selbst, frag nicht zusätzlich).",
    "ohne_loeschen": "BEARBEITEN, NICHTS LÖSCHEN – anlegen und ändern ja, LÖSCHEN ist gesperrt (lieber umbenennen oder verschieben).",
    "klug": "AUTO – Harmloses selbst, Riskantes wird geprüft oder gefragt.",
    "voll": "VOLLER ZUGRIFF – trotzdem umsichtig, nichts Unnötiges löschen.",
}


def _regeln(namen: set, tabelle: list) -> list[str]:
    return [f"- {text}" for wofuer, text in tabelle if not wofuer or (namen if wofuer == ("*",) else namen & set(wofuer))]


# ------------------------------------------------------------------ zusammensetzen
def _versuch(fn) -> str:
    """Ein Abschnitt aus einem anderen Bereich (Kalender, Notizen …) darf nie die ganze Antwort verhindern."""
    try:
        return fn() or ""
    except Exception:
        swallowed()
        return ""


def _wer(profile: dict | None) -> str:
    g = settings.get("general")
    boss = g.get("name") or "Flexano"
    if not profile:
        return g.get("persona", "")
    # Ein Agent aus dem Team: zuerst SEINE Identität, nicht die von Flexano
    who = f"Du bist {profile['name']}" + (f", zuständig für {profile['role']}" if profile.get("role") else "") + f", ein Spezialist im Team von {boss}."
    parts = [who + (f" Deine Aufgabe: {profile['description']}" if profile.get("description") else "")
             + f"\nWenn man fragt, wer du bist, stellst du dich mit diesem Namen und dieser Rolle vor (nicht als {boss})."]
    if profile.get("prompt"):
        parts.append("## Wer du bist und wie du arbeitest\n" + profile["prompt"])
    art = g.get("persona", "").replace(f"Du bist {boss}, ein persönlicher KI-Assistent", "Ihr seid ein persönliches KI-Team")
    return "\n\n".join([*parts, "## Allgemeine Art\n" + art] if art else parts)


def _kalender() -> str:
    from .kalender import paused_now, upcoming_text
    cal = upcoming_text(3)
    out = "## Kalender des Nutzers (nächste 3 Tage – richte dich danach)\n" + cal if cal else ""
    return out + ("\n" if out else "") + "Laut Kalender hat der Nutzer gerade frei oder Urlaub – keine unnötigen Störungen." if paused_now() else out


def _skills(text: str, k: int) -> tuple[str, list]:
    rel = store.skills_relevant(text, k)
    if not rel:
        return "", []
    platz, teile = 7000, []
    for s in rel:
        body = s["body"][:min(4000, platz)]
        if len(body) < 200 and len(s["body"]) > 200:
            break
        teile.append(f"### Skill: {s['name']}\n{body}")
        platz -= len(body)
    return "## Passende Skills (deine gespeicherten Anleitungen – befolge sie!)\n" + "\n\n".join(teile), rel


def abschnitte(task_text: str, profile: dict | None, weak: bool, tools: list, anlass: list | None = None) -> tuple[list[tuple[int, str]], int]:
    """→ (Abschnitte mit Rang, wie viele davon vorne von Frage zu Frage gleich bleiben).
    anlass: Wenn-dann-Merker, die gerade greifen."""
    namen = {t.name for t in tools}
    parts: list[tuple[int, str]] = [(0, _wer(profile))]
    from .plan import rules_text
    if rules := _versuch(rules_text):  # Plan & Regeln: gelten immer
        parts.append((0, "## Regeln des Nutzers (IMMER befolgen – sie gehen allem anderen vor, nur Sicherheit geht vor)\n" + rules))
    if weak:
        parts.append((0, "## So arbeitest du\n" + "\n".join(_regeln(namen, REGELN))))
    hints = _regeln(namen, HINWEISE)
    if "extra_feature" in namen and extras.for_prompt():
        hints.append(extras.for_prompt())
    lvl = settings.get("access.level") or "nachfragen"
    hints.append(f"- Zugriffsstufe gerade: {ZUGRIFF.get(lvl, lvl)}")
    parts.append((0, "## Wichtig\n" + "\n".join(hints)))
    fest = len(parts)

    if u := store.mem_read("user").strip():
        parts.append((1, "## Was du über den Nutzer weißt\n- " + u.replace("\n§\n", "\n- ")))
    from . import assistent, notizen
    parts.append((1, _versuch(notizen.for_prompt)))
    parts.append((2, _versuch(assistent.for_prompt)))
    if m := store.mem_read("memory").strip():
        parts.append((2, "## Deine Notizen\n- " + m.replace("\n§\n", "\n- ")))
    if lessons := store.mem_read("lessons").strip():
        parts.append((3, "## Lektionen aus früheren Fehlern\n- " + lessons.replace("\n§\n", "\n- ")[-2000:]))
    team = store.agent_children(profile["name"] if profile else "") if "delegate" in namen else []
    if team:
        parts.append((2, "## Dein Team (gib passende Teilaufgaben mit delegate an sie ab)\n" +
                      "\n".join(f"- {c.get('icon', '🤖')} {c['name']} ({c.get('role') or '-'}): {c['description']}" for c in team)))
    text, rel = _skills(task_text, settings.get("boost.inject_skills", 3) if weak else 2)
    parts.append((2, text))
    if "skill_view" in namen:
        rest = [s["name"] for s in store.skills_all() if s["enabled"] and s not in rel]
        if rest:
            parts.append((3, "Weitere Skills (mit skill_view laden, wenn passend): " + ", ".join(rest[:60])))
    parts.append((2, _versuch(_kalender)))
    if anlass:
        parts.append((0, "## Wenn-dann-Merker, die JETZT greifen (unbedingt umsetzen oder erwähnen)\n" + "\n".join(f"- Anlass „{h['trigger']}“: {h['action']}" for h in anlass)))
    name = (settings.get("general.user_name") or "").strip()
    parts.append((0, (f"Nutzer: {name}. " if name else "") + f"{i18n.reply_language()} Jetzt ist {jetzt()} Uhr. Arbeitsordner: {settings.get('tools.workdir')}. {osapi.describe()}."))
    fest = sum(1 for _, t in parts[:fest] if t)
    return [(r, t) for r, t in parts if t], fest


def nachricht(parts: list[tuple[int, str]], fest: int = 0) -> dict:
    """Die Abschnitte als System-Nachricht. `stable`: so viele Zeichen am Anfang ändern sich selten."""
    return {"role": "system", "content": "\n\n".join(t for _, t in parts), "parts": list(parts), "stable": len("\n\n".join(t for _, t in parts[:fest]))}


def dazu(msg: dict, text: str, rang: int = 0) -> dict:
    """Dieselbe Nachricht mit einem Abschnitt mehr am Ende."""
    return {**msg, "content": msg["content"] + "\n\n" + text, **({"parts": [*msg["parts"], (rang, text)]} if msg.get("parts") else {})} if text else msg


def build_system(task_text: str, profile: dict | None, weak: bool, tools: list) -> str:
    """Die Anweisung als ein Text."""
    return nachricht(*abschnitte(task_text, profile, weak, tools))["content"]
