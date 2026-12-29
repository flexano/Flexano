"""Nur passende Werkzeuge mitgeben.

Flexano hat über 80 Werkzeuge. Alle Beschreibungen zusammen sind fast 10.000 Tokens – bei jeder Frage. Das überschreitet die Limits vieler
Gratis-Zugänge, macht jede Antwort langsamer, und kleine Modelle greifen bei so viel Auswahl öfter daneben. Deshalb sucht dieses Modul
anhand der Frage (und dessen, was gerade benutzt wurde) die passenden heraus.

Es geht nichts verloren: `more_tools` nennt dem Modell alle übrigen und lädt sie nach. Ruft es eins auf, das nicht dabei war, klappt das auch.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from . import extras
from .kontext import MEHR
from .tools import Tool

BUDGET = 11_000   # so viele Zeichen Beschreibung ungefähr (ohne die Grundausstattung)
IMMER_ALLE = 14   # bei so wenigen Werkzeugen lohnt Aussuchen nicht


@dataclass
class Bund:
    """Werkzeuge, die zusammengehören: Passt eins, kommen alle mit."""
    titel: str
    worte: re.Pattern
    tools: tuple
    gewicht: float = 1.0
    tut: bool = True  # hier wird etwas getan (nicht nur nachgesehen) → Rückfragen an den Nutzer können nötig sein


def _w(muster: str) -> re.Pattern:
    """Wortanfänge, getrennt mit | – „wetter|regen“ findet auch „Wetterbericht“. „=wort“ gilt nur als ganzes Wort, „*“ davor auch mitten im Wort."""
    teile, tiefe, start = [], 0, 0
    for i, c in enumerate(muster + "|"):
        tiefe += (c in "([") - (c in ")]")
        if c == "|" and not tiefe:
            teile.append(muster[start:i])
            start = i + 1
    fertig = [rf"\b(?:{t[1:]})\b" if t[0] == "=" else t[1:] if t[0] == "*" else rf"\b(?:{t})" for t in teile]
    return re.compile("|".join(re.sub(r"=(\w+\??)", r"\\b\1\\b", t) for t in fertig), re.I)


_TAG = "montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag"
GRUND = ("web_search", "web_fetch", "calculator")
BUENDEL: list[Bund] = [
    Bund("Zeit", _w(r"uhrzeit|wie spät|datum|wochentag|=kw|kalenderwoche|wie viele tage|wie lange (?:noch )?bis|tage bis|an welchem tag|what time|what day|weekday"), ("now",), 1, False),
    Bund("Wetter", _w(r"wetter|regn|=regen|schnei|schnee|sonnig|=sonne|temperatur|gewitter|=wind|windig|sturm|regenschirm|=schirm|wie (?:warm|kalt)|weather|rain|forecast"), ("weather",), 2, False),
    Bund("Wikipedia", _w(r"wikipedia|wer (?:war|ist|sind)|was (?:ist|sind|war) (?:ein|eine|der|die|das)\b|biograf|geboren|=einwohner|hauptstadt|who (?:is|was)"), ("wikipedia",), .6, False),
    Bund("Dateien", _w(r"datei|ordner|verzeichnis|download|=dokumente?|dokumenten?ordner|=pdfs?|=word|=excel|tabellen?dokument|=pfad|speicher\w* .{0,40}(?:=als|=in|=unter|=im)|abspeicher|"
                       r"umbenenn|verschieb|aufräum|räum\w* .{0,40}=auf|sortier|duplikat|doppelte|papierkorb|speicherplatz|=platz|lösch\w* .{0,40}(?:datei|ordner|bild|foto|video|=alle)|rename|clean ?up|duplicates?|disk space|schreibtisch|=desktop|=files?|folder|directory|"
                       r"*\.(?:txt|md|py|js|ts|html?|css|csv|tsv|docx?|xlsx?|pptx?|odt|ods|json|ya?ml|log|ini|conf|pdf|epub|eml|xml|sh)\b|*(?:^|\s)~?/[\w.-]+|*[A-Z]:\\"),
         ("search_files", "read_file", "list_dir", "write_file", "edit_file", "organize_files", "folder_report", "undo"), 1.2),
    Bund("Befehle & Code", _w(r"befehl|terminal|kommandozeile|=shell|=bash|skript|=script|python|programmier|=code|codier|installier|=git|=npm|=pip|docker|=dienst|=prozesse?|kompilier|"
                              r"entpack|=zip|komprimier|verkleiner|konvertier|umwandel|"
                              r"debug|speicherplatz|festplatte|arbeitsspeicher|=ram|=cpu|auslastung|systeminfo|=linux|=logs?|=server|berechne .{0,40}(?:liste|alle|primzahl)|run |execute|command"),
         ("shell", "python"), 1),
    Bund("PC", _w(r"öffne|=öffnen|aufmachen|=mach .{0,40}(?:=auf|=zu|=an|=aus)|starte|=starten|schließ|programm|=apps?|fenster|lautstärke|=lauter|=leiser|stummschalt|=stumm|=ton|helligkeit|=heller|=dunkler|"
                  r"=wlan|wi-?fi|bluetooth|=akku|batterie|bildschirm|=screenshot|=maus|tastatur|=tippe?|klick|kamera|webcam|mikrofon|kopfhörer|drucke|=drucken|drucker|sperr|herunterfahr|"
                  r"=fahr .{0,30}=herunter|neu ?start|standby|ruhezustand|=musik|spotify|youtube|=pausier|=pause|nächste[sr]? (?:lied|titel|song)|=lied|=open|launch|=volume|brightness|=mute|"
                  r"=firefox|=chrome|=browser|texteditor|=taschenrechner|=steam|einstellungen"), ("pc", "open_with"), 1.2),
    Bund("Zwischenablage", _w(r"zwischenablage|clipboard|=kopier|=kopiere|kopier\w* .{0,30}(?:text|link|adresse|inhalt)"), ("desktop",), 1.5),
    Bund("Bildschirm bedienen", _w(r"live-?steuerung|bedien\w* .{0,30}(?:bildschirm|=pc|computer|maus)|zeig mir,? wo|=übernimm|klick\w* (?:für mich|dich)|=steuer"), ("live_control",), 1.5),
    Bund("Browser", _w(r"browser|=webseiten?|website|login|einlogg|=anmelden|=melde .{0,30}=an|formular|bestell|warenkorb|=buche?|=buchen|ausfüll|ticket|reservier|checkout|=log ?in|sign ?in|captcha"),
         ("browser",), 1),
    Bund("Kalender", _w(rf"termin|kalender|verabred|=treffen|meeting|geburtstag|urlaub|=ferien|arzt|zahnarzt|=feiertag|wann habe ich|habe ich .{{0,30}}(?:frei|zeit|vor)|"
                        rf"(?:=am|=für|=nächsten?|=kommenden?) (?:{_TAG})|\d{{1,2}}(?:[:.]\d\d)? ?uhr|=trage? .{{0,80}}=ein|=eintragen|nächste woche|=übermorgen|appointment|calendar"), ("calendar",), 1.1),
    Bund("Aufgabenliste", _w(r"aufgabenliste|to-?do|=liste|einkauf|abhak|=erledigt|=muss noch|besorg|=aufgaben?|task list"), ("todo",), 1),
    Bund("Zeitplan & Erinnerungen", _w(rf"erinner|=weck|=wecker|täglich|wöchentlich|monatlich|stündlich|jeden? (?:tag|morgen|abend|nacht|woche|monat|stunde|{_TAG})|"
                                       rf"alle \d+ (?:min|stund|tag)|in \d+ (?:min|stund|tag|sek)|in (?:einer|einem|zwei|drei) (?:min|stund|tag|woche)|regelmäßig|=automatisch|=timer|zeitplan|geplante|remind|every (?:day|week|hour|morning)"),
         ("schedule_create", "schedule_list", "schedule_delete"), 1.2),
    Bund("Auslöser & Wenn-dann", _w(r"=sobald|immer wenn|=wenn ich|=falls .{0,60}(?:sag|meld|erinner|schick)|auslöser|webhook|bei jeder neuen|=überwach|=beobachte|wieder auf lager|preis\w* .{0,30}(?:fällt|sinkt)|trigger|whenever"),
         ("trigger_create", "trigger_list", "trigger_delete", "intent"), 1),
    Bund("Gedächtnis & Notizen", _w(r"=merke?|gemerkt|vergiss|=notizen?|notier|aufschreib|=schreib .{0,20}=auf|weißt du (?:noch|über)|was weißt du|über mich|mein \w*name|ich heiße|lieblings|gedächtnis|remember|=notes?|"
                                    r"ab (?:jetzt|sofort|heute|morgen)\b|=künftig|=zukünftig|in zukunft|=nie(?:mals)? (?:mehr|wieder)|=regeln?|from now on|"
                                    r"(?:antworte|schreib|sprich|rede|frag|nenn|sag|mach|benutz|verwend|nimm|meld|erklär|du (?:sollst|darfst|musst))\w* .{0,60}(?:=immer|=nie|=niemals|=always|=never)|"
                                    r"(?:=immer|=nie|=niemals|=always|=never) .{0,40}(?:antwort|schreib|sag|frag|benutz|verwend|mach|meld|answer|write|use)"),
         ("memory", "notes"), 1.2),
    Bund("Frühere Gespräche", _w(r"letztes mal|letzte woche .{0,40}(?:gesagt|besprochen|gefragt)|neulich|damals|=vorhin|haben wir .{0,40}(?:besprochen|geredet|gemacht)|hatten wir|hab\w* ich .{0,60}(?:gesagt|erzählt|gefragt|geschrieben)|gespräch|früherer? chat|last time|earlier chat"),
         ("session_search",), 1, False),
    Bund("Wissensbasis", _w(r"wissensbasis|=unterlagen|meine[nr]? dokument|handbuch|hochgeladen|nachschlag|knowledge"), ("knowledge_search", "knowledge_add"), 1, False),
    Bund("Gründliche Recherche", _w(r"recherch|gründlich|=studien?|marktübersicht|=bericht|ausführlich\w* .{0,40}(?:vergleich|bericht|analys)|vergleich\w* .{0,60}(?:modelle|anbieter|produkte|preise|tests)|=report|deep research"),
         ("deep_research",), 1, False),
    Bund("Bilder", _w(r"*^\W*(?:bitte )?male? |=malen|=male (?:mir|uns|ein)|zeichne|=bilde? von|bild\w* .{0,30}(?:mal|erstell|generier|mach|erzeug)|(?:mal|erstell|generier|mach|erzeug)\w* .{0,40}(?:=bild|foto|grafik|logo|poster|illustration|hintergrund|avatar)|"
                      r"=logo|illustr|=draw|=picture|generate .{0,20}image|image of"), ("image_generate",), 1.5),
    Bund("Zeigen", _w(r"=zeige?|=anzeigen|diagramm|=chart|visualisier|=grafik|vorschau|=ansehen|=show"), ("show",), 1, False),
    Bund("Bild ansehen", _w(r"was (?:ist|siehst|steht) .{0,30}(?:bild|foto|screenshot)|beschreib\w* .{0,20}(?:bild|foto)|=foto|=bild|look at"), ("look_at_image",), .8, False),
    Bund("Musik, Videos & Bildbearbeitung", _w(r"=lied|=song|=video|=film|=audio|=mp3|=mp4|=gif|schneide|zuschneid|=filter|tonspur|untertitel|bearbeit\w* .{0,30}(?:bild|foto|video)|(?:bild|foto)\w* .{0,30}bearbeit|komponier|=beat|edit .{0,20}(?:video|photo)"),
         ("media_edit", "media_info", "music_create", "video_create"), 1.2),
    Bund("Nachrichten an den Nutzer", _w(r"benachrichtig|sag\w* mir bescheid|=bescheid|meld\w* dich|=push|ruf\w* mich|=anrufen|telegram|schick\w* mir .{0,30}(?:nachricht|handy|push)|aufs handy|notify|call me"),
         ("notify_user", "call_user", "telegram_send"), 1.2),
    Bund("Passwörter", _w(r"passw|kennwort|zugangsdaten|api-?key|=tresor|geheimnis|=pin|=login|anmelde|credential"), ("secret_list", "secret_request"), 1),
    Bund("Heimnetz & Geräte", _w(r"netzwerk|heimnetz|=router|ip-?adresse|=ip|=ping|=ports?|geräte? im|smart-?home|shelly|=hue|tasmota|=lampen?|=licht|steckdose|heizung|thermostat|=api|=rest|schnittstelle|internet .{0,30}(?:langsam|geht nicht|verbindung)|wake.on.lan"),
         ("network", "http_request"), 1.1),
    Bund("Andere Rechner (SSH)", _w(r"=ssh|raspberry|=pi|=nas|=server|=vps|remote"), ("ssh",), 1.3),
    Bund("Fernseher & Android", _w(r"fernseh|=tv|fire ?tv|netflix|=prime|disney|android-?(?:tv|handy|tablet)|=adb"), ("adb",), 1.5),
    Bund("Team", _w(r"=agenten?|=team|delegier|=parallel|spezialist|=gleichzeitig .{0,40}(?:recherch|such|mach)|sub-?agent"), ("delegate", "agent_list", "agent_create"), 1),
    Bund("Neue Funktionen für Flexano", _w(r"neue\w* (?:funktion|fähigkeit|werkzeug)|funktion\w* .{0,30}(?:bau|einbau|hinzu|änder|rückgängig)|(?:bau|erweiter)\w* dich|erweiterung|bring dir .{0,30}=bei|=lerne? .{0,30}(?:zu|können)|"
                                           r"eigenes werkzeug|=plugin|new feature|extension"), ("feature_build", "feature_list", "feature_rollback", "tool_create", "tool_list", "extension_create"), 1.5),
    Bund("Eigene Projekte (Webseite, Spiel, App)", _w(r"(?:bau|erstell|programmier|entwickel|mach|schreib|änder|verbesser)\w* .{0,60}(?:webseite|website|homepage|web-?app|=app|spiel|=game|quiz|rechner|landingpage|portfolio|präsentation|=programm)|"
                                                      r"mein\w* (?:projekt|webseite|website|spiel|=app)|=projekte?|veröffentlich|snake|tetris|=build .{0,30}(?:website|game|app)"),
         ("project_build", "project_list", "project_run", "project_export", "project_rollback", "project_publish"), 1.5),
    Bund("3D-Werkstatt", _w(r"=3-? ?d|3-?d-|=stl|=glb|druckteil|handyhalter|=halterung"), ("model3d_create", "model3d_list", "model3d_convert", "model3d_rollback"), 2),
    Bund("GitHub", _w(r"github|=issues?|pull-?request|=prs?|=repos?|repository|=commits?|=branch|=release|roter? build|=merge"), ("github",), 1.5),
    Bund("Apps verbinden", _w(r"verbind\w* .{0,40}(?:app|konto|dienst|mit)|=mcp|integration|notion|slack|=gmail|google|outlook|todoist|trello|home ?assistant|dropbox|=app .{0,30}(?:hinzu|verbind)|connect"),
         ("app_search", "app_connect"), .9),
    Bund("Post & Tagesplanung", _w(r"e-?mails?|=mails?|posteingang|antwort\w* .{0,30}(?:auf|ihm|ihr|chef|nachricht)|was soll ich .{0,20}antworten|whatsapp|=nachrichten|plan\w* .{0,20}(?:tag|woche)|tagesplan|tagesüberblick|briefing|inbox|reply to"),
         ("assistant", "assistant_send"), 1.1),
    Bund("Handy-Widgets", _w(r"widget|startbildschirm"), ("widget",), 2),
    Bund("Skills (gespeicherte Anleitungen)", _w(r"=skills?|anleitung\w* .{0,30}(?:speicher|merk|anleg)|gespeicherte anleitung"), ("skill_view", "skill_list", "skill_save", "skill_delete"), 1.2, False),
]
FRAGEN = "ask_user"
_ZU_BUND = {t: b for b in BUENDEL for t in b.tools}
_TUN = re.compile(r"^\W*(?:bitte |kannst du (?:mir |bitte )?|könntest du |ich (?:will|möchte|hätte gern),? (?:dass du )?)?(?:mach|stell|schalt|tu|leg|richt|änder|setz|dreh|nimm|geh|hol|lad|schick|lösch|entfern|aktivier|deaktivier|"
                  r"verbinde|trenne|spiel|stopp|beend|turn|set|do|make|put|switch|play|stop|delete)\w*\b", re.I)
_FUELL = {"eine", "einen", "einer", "einem", "eines", "oder", "und", "nicht", "wenn", "wird", "werden", "wurde", "kann", "sind", "auch", "nach", "über", "unter", "durch", "beim", "vom", "zum", "zur", "alle", "aller",
          "für", "mit", "von", "aus", "der", "die", "das", "den", "dem", "des", "ist", "nutzer", "nutzers", "optional", "string", "the", "and", "for", "with", "from", "that", "this", "your", "get", "list",
          "bitte", "mir", "mich", "mein", "meine", "meinen", "dein", "deine", "ich", "du", "wie", "was", "wer", "wann", "welche", "welcher", "welches", "heute", "morgen", "gerade", "jetzt", "noch", "mal", "tool", "user", "data", "using", "returns"}


def _worte(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zäöüß0-9]{3,}", (text or "").lower().replace("_", " ")) if w not in _FUELL}


def _passt(worte: set[str], t: Tool) -> float:
    """Wie gut passt ein Werkzeug (App, Erweiterung), für das es keine festen Stichworte gibt?"""
    name, desc = _worte(re.sub(r"^(?:mcp__|plugin_)", "", t.name).replace("__", " ")), _worte(t.description[:600])
    treffer = 0.0
    for w in worte:
        if w in name or (len(w) > 4 and any(n.startswith(w[:5]) for n in name)):
            treffer += 2
        elif w in desc or (len(w) > 6 and any(d.startswith(w[:6]) for d in desc)):
            treffer += .7
    return treffer


def _groesse(t: Tool) -> int:
    return len(json.dumps(t.schema(), ensure_ascii=False))


@dataclass
class Wahl:
    dabei: list[Tool]
    rest: list[Tool]


def waehle(tools: list[Tool], text: str, frueher: list[str] | None = None, benutzt: list[str] | None = None, budget: int = BUDGET, zusatz: str = "") -> Wahl:
    """Aus allen erlaubten Werkzeugen die passenden heraussuchen, das wichtigste zuerst.
    frueher: letzte Nachrichten (neueste zuerst) · benutzt: Werkzeuge aus den letzten Antworten · zusatz: z. B. passende Skills, die Werkzeuge nennen."""
    if len(tools) <= IMMER_ALLE:
        return Wahl(list(tools), [])
    da = {t.name: t for t in tools}
    punkte: dict[str, float] = {}

    def plus(name: str, n: float) -> None:
        if name in da:
            punkte[name] = punkte.get(name, 0) + n

    for gewicht, quelle in ((1.0, text), *((.45 / (i + 1), f) for i, f in enumerate((frueher or [])[:2]))):
        quelle = (quelle or "")[:6000]
        for b in BUENDEL:
            n = len({m.group(0).lower() for m in b.worte.finditer(quelle)})
            if n:
                for i, name in enumerate(b.tools):
                    plus(name, gewicht * (b.gewicht * min(n, 4) + 1) - i * .01)
    for name in set(benutzt or []):  # „mach das nochmal“ – die eben benutzten gehören dazu
        for x in (_ZU_BUND[name].tools if name in _ZU_BUND else (name,)):
            plus(x, .8 if x == name else .4)
    if zusatz:
        for name in da:
            if re.search(rf"\b{re.escape(name)}\b", zusatz):
                plus(name, 1)
    if _TUN.search(text or "") and not any(_ZU_BUND.get(n) and _ZU_BUND[n].tut and p >= 1 for n, p in punkte.items()):
        for name in ("pc", "open_with"):  # etwas soll getan werden, aber wir wissen nicht womit: meist ist der PC gemeint
            plus(name, 1)
    # Apps, Erweiterungen und eigene Werkzeuge: sind es wenige, kommen alle mit
    fremd = [t for t in tools if t.name not in _ZU_BUND and t.name not in GRUND and t.name not in (FRAGEN, "extra_feature")]
    worte = _worte(text) | {w for f in (frueher or [])[:1] for w in _worte(f)}
    for t in fremd:
        n = _passt(worte, t) + (.5 if len(fremd) <= 6 else 0)
        if n >= (.5 if len(fremd) <= 6 else 1.4):
            plus(t.name, n)
    aus = [k for k, v in extras.EXTRAS.items() if v["tools"] and not extras.enabled(k)]
    if "extra_feature" in da and any(b.worte.search(text or "") for b in BUENDEL for k in aus if set(b.tools) & set(extras.EXTRAS[k]["tools"])):
        plus("extra_feature", 3)
    if any(_ZU_BUND[n].tut for n in punkte if n in _ZU_BUND) or re.search(r"\bfrag\w* mich\b", text or "", re.I):
        plus(FRAGEN, .3)

    for i, name in enumerate(GRUND):
        plus(name, 1.2 - i * .1)
    dabei, voll = [], 0
    for name, _ in sorted(punkte.items(), key=lambda x: -x[1]):
        g = 0 if name in GRUND else _groesse(da[name])
        if voll and voll + g > budget:
            continue
        dabei.append(da[name])
        voll += g
    namen = {t.name for t in dabei}
    return Wahl(dabei, [t for t in tools if t.name not in namen])


# ------------------------------------------------------------------ Der Rest: nachladen
def _titel(t: Tool) -> str:
    if t.name in _ZU_BUND:
        return _ZU_BUND[t.name].titel
    if t.group.startswith("mcp:"):
        return "App " + t.group[4:]
    return "Weitere" if t.name in GRUND or t.name in (FRAGEN, "extra_feature") else "Eigene Werkzeuge"


def uebersicht(rest: list[Tool]) -> str:
    """Alle übrigen Werkzeuge in Stichworten, nach Thema."""
    gruppen: dict[str, list[str]] = {}
    for t in rest:
        gruppen.setdefault(_titel(t), []).append(t.name)
    return "\n".join(f"{k}: {', '.join(v[:12])}{' …' if len(v) > 12 else ''}" for k, v in gruppen.items())


def mehr_tool(rest: list[Tool]) -> Tool:
    """Das Werkzeug, mit dem sich das Modell weitere holt. Ausgeführt wird es direkt in der Werkzeug-Schleife."""
    async def nie(a, ctx):  # pragma: no cover
        return ""
    return Tool(MEHR, "", "Lädt weitere Werkzeuge nach. Brauchst du für die Aufgabe eins davon, rufe das hier zuerst auf und benutze es danach. Vorhanden:\n" + uebersicht(rest),
                {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}, "description": "Namen aus der Liste"}}, "required": ["names"]}, nie)


def laden(namen, rest: list[Tool]) -> tuple[list[Tool], list[str]]:
    """→ (gefundene Werkzeuge, unbekannte Namen). Versteht auch Themen („Kalender“) und ungefähre Namen."""
    if isinstance(namen, str):
        namen = re.split(r"[,;\s]+", namen)
    out, fehlt = [], []
    for n in [str(x).strip().strip("`") for x in (namen or []) if str(x).strip()][:12]:
        k = n.lower()
        hits = [t for t in rest if t.name.lower() == k] or [t for t in rest if _titel(t).lower() == k or t.group.lower() in (k, "mcp:" + k)] or [t for t in rest if len(k) > 3 and k in t.name.lower()]
        out += [t for t in hits if t not in out]
        if not hits:
            fehlt.append(n)
    return out[:10], fehlt


# ------------------------------------------------------------------ Was für eine Anfrage ist das?
_PLAUDERN = re.compile(r"^\W*(?:hallo|hi|hey|moin|servus|grüß \w+|guten (?:morgen|tag|abend)|gute nacht|danke\w*|vielen dank|super|ok(?:ay)?|cool|toll|perfekt|passt|alles klar|tschüss|bis (?:dann|später|morgen)|"
                       r"wie geht(?: es|'?s)?(?: dir)?|na\b|was geht|hello|thanks|thank you|bye|good (?:morning|night|evening))\b", re.I)
_GROSS = _w(r"recherch|vergleich|analysier|auswert|=bericht|=konzept|programmier|entwickel|=teste?|gründlich|ausführlich|=komplett|=alle|=jede[nrs]?|überarbeit|umstell|migrier|organisier|=plane?|refactor|automatisier")
_REIHE = _w(r"=danach|=dann|anschließend|=außerdem|zusätzlich|zuerst|=erst|als nächstes|zum schluss|schließlich|=und (?:speicher|schick|erstell|mach|schreib|sag|leg|lösch|öffne)\w*|=then|afterwards|finally")
_SCHWER = _w(r"warum|erklär|beweis|löse|=formel|optimier|=code|programmier|algorithm|strategie|=plan|abwäg|entscheid|vor- und nachteil|unterschied|rechne|wahrscheinlich|debug|fehler")


def umfang(text: str) -> str:
    """„plaudern“ (kurz, kein Werkzeug nötig) · „normal“ · „schwer“ (gut nachdenken) · „gross“ (viele Schritte, die aufeinander aufbauen)."""
    t = (text or "").strip()
    if len(t) < 70 and _PLAUDERN.search(t) and not re.search(r"\?.*\w{4,}", t):
        rest = _PLAUDERN.sub("", t, count=1)
        if len(re.findall(r"\w{3,}", rest)) <= 6 and not ist_auftrag(rest):
            return "plaudern"
    punkte = min(3, len(re.findall(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+\S", t)))
    punkte += min(2, len({m.group(0).lower() for m in _GROSS.finditer(t)})) + min(3, len(_REIHE.findall(t)))
    punkte += (len(t) > 400) + (len(t) > 1200)
    if punkte >= 4:
        return "gross"
    return "schwer" if _SCHWER.search(t) or len(t) > 500 or punkte >= 2 else "normal"


def ist_auftrag(text: str) -> bool:
    """Soll etwas getan oder nachgesehen werden, wofür es ein Werkzeug gibt?"""
    return bool(_TUN.search(text)) or any(b.worte.search(text) for b in BUENDEL)


_GEHT_NICHT = re.compile(r"\b(?:kann|konnte|könnte|darf) (?:ich |das |dir )?(?:leider |dir |das |hier |aktuell |derzeit |momentan )*(?:nicht|keine?n?)\b|\bkein(?:en)? (?:direkten )?(?:zugriff|zugang)\b|\bnicht in der lage\b|"
                         r"\bkeine möglichkeit\b|\b(?:can(?:no|')t|unable to|don't have (?:access|the ability))\b", re.I)


def gibt_auf(text: str) -> bool:
    """Sagt die Antwort „das kann ich nicht“? (Nur kurze Antworten und nur am Anfang – sonst ist etwas anderes gemeint.)"""
    return len(text or "") < 900 and bool(_GEHT_NICHT.search((text or "")[:350]))
