"""Live-Steuerung ohne KI und ohne Internet: Ansage verstehen, das passende Bedienelement im vorderen Fenster finden, bedienen.

· Die Namen der Knöpfe kommen vom System (Barrierefreiheit) und bleiben auf diesem PC.
· Es wird nicht geraten: Passt nichts, sagt Flexano das. Passt mehreres, fragt es nach.
· Ausgeführt wird über live.Live._act() – dort gelten dieselben Schutzregeln wie für jeden anderen Weg."""
from __future__ import annotations

import difflib
import re

from . import live_apps, live_fest, live_liste
from .config import settings
from .live_apps import norm

NOISE = set("knopf button taste schaltfläche schalter link feld textfeld eingabefeld menü menu menüpunkt punkt symbol icon reiter tab eintrag option kästchen haken häkchen "
            "fenster seite webseite programm oben unten links rechts hier da dort den dem des der die das ein eine einen einem einer auf im in am an ins zum zur vom von "
            "mir mich mal bitte jetzt the a an on in button please gerade ganz namens".split())
SITES = {"youtube": "youtube.com", "google": "google.com", "wikipedia": "de.wikipedia.org", "amazon": "amazon.de", "ebay": "ebay.de", "github": "github.com",
         "gmail": "mail.google.com", "google maps": "maps.google.com", "netflix": "netflix.com", "whatsapp": "web.whatsapp.com", "chatgpt": "chatgpt.com"}
VERBS = ["gib", "google", "öffne", "klick", "klicke", "drück", "drücke", "scroll", "scrolle", "schalte", "mach", "wechsle", "tippe", "schreibe", "rechne", "starte", "suche", "schließe",
         "minimiere", "wähle", "aktiviere", "deaktiviere", "speichern", "kopiere", "geh auf", "gehe"]
SLANG = r"alter|alta|alda|digg[ae]r?|bruder|bro|brudi|mann|man|mensch|junge|ey+|boah+|jo|komm( schon)?|los|hör mal|pass auf|endlich|schnell|kurz|einmal|einfach|doch|halt|eben|flexano"
FILLERS = re.compile(rf"^(ähm?|öhm?|hm+|also|so|ok|okay|ja|nein|hey|hallo|und|na|gut|genau|ich (möchte|will|wollte|brauche?|bräuchte?|hätte gerne?)|du (sollst|musst|kannst)|dass du|jetzt|{SLANG})[\s,.!]+", re.I)
TRAILING = re.compile(r"[\s,]+(alter|alta|digg[ae]r?|bruder|bro|mann|man|ey|endlich|danke|okay|ja)$", re.I)
# So spricht man, und so hört es die Spracherkennung: „öffnet“, „öffnen Sie“, „klickt“ … meinen alle dasselbe
FORMS = {f: base for base, forms in {
    "öffne": "öffnet öffnen öffnest öffn offne", "starte": "startet starten start", "mach": "macht machen mache machst", "schalte": "schaltet schalten schalt", "klick": "klickt klicken klicke",
    "drück": "drückt drücken drücke", "scroll": "scrollt scrollen scrolle", "tippe": "tippt tippen tipp", "schreibe": "schreibt schreiben schreib", "rechne": "rechnet rechnen", "suche": "sucht suchen such",
    "schließe": "schließt schließen schließ", "wechsle": "wechselt wechseln wechsel", "wähle": "wählt wählen wähl", "geh": "geht gehen gehe", "zeig": "zeigt zeigen zeige", "minimiere": "minimiert minimieren",
    "aktiviere": "aktiviert aktivieren", "deaktiviere": "deaktiviert deaktivieren", "speichere": "speichert", "kopiere": "kopiert"}.items() for f in forms.split()}
START = re.compile(rf"^({'|'.join(sorted([*FORMS, *FORMS.values()], key=len, reverse=True))})\b", re.I)
ASKING = re.compile(r"\b(wie|was|wer|wen|wem|wo|wann|warum|wieso|weshalb|welche\w*|ob|wenn|falls|dass|ist|hat|habe|wird|würde|nicht|kein\w*|nie|ohne)\b", re.I)
MORE = re.compile(r"^(hauptmenü|menü|menu|weitere\w*|mehr|more|optionen|options|einstellungen|anpassen .*|customize .*)( |$)", re.I)
ORDINAL = [("erste", "eins", "first", "1"), ("zweite", "zwei", "second", "2"), ("dritte", "drei", "third", "3"), ("vierte", "vier", "fourth", "4"), ("fünfte", "fünf", "fifth", "5"),
           ("sechste", "sixth"), ("siebte", "siebente", "seventh"), ("achte", "eighth"), ("neunte", "ninth"), ("zehnte", "tenth")]
SIDES = [(r"\b(ober(e|en|er|es|ste|sten|ster)|oben|top|upper)\b", 1, min), (r"\b(unter(e|en|er|es|ste|sten|ster)|unten|bottom|lower)\b", 1, max),
         (r"\b(linke[nrs]?|links|left)\b", 0, min), (r"\b(rechte[nrs]?|rechts|right)\b", 0, max)]


def on() -> bool:
    """Nur lokal? Dann geht aus der Live-Steuerung nichts ins Internet, auch nicht als Ersatz."""
    return settings.get("live.brain") != "cloud" or bool(settings.get("models.local_only"))


def here(ref: str) -> bool:
    """Rechnet dieses Modell wirklich auf diesem PC? („…:cloud“ läuft bei Ollama im Internet)"""
    from .agent import is_local_ref
    return is_local_ref(ref)


# ------------------------------------------------------------------ Freitext: suchen und eingeben
# Was danach kommt, ist Inhalt: Es wird nicht zerlegt, nicht gekürzt und nicht als Befehl gelesen.
LITTLE = r"(?:(?:mal|bitte|jetzt|doch|einfach|kurz|schnell|dann|da|dort|hier|oben|unten|mir|uns|für mich|noch|erstmal)\s+)*"
PLACES = {"youtube": "https://www.youtube.com/results?search_query={}", "you tube": "https://www.youtube.com/results?search_query={}", "wikipedia": "https://de.wikipedia.org/w/index.php?search={}",
          "amazon": "https://www.amazon.de/s?k={}", "ebay": "https://www.ebay.de/sch/i.html?_nkw={}", "github": "https://github.com/search?q={}", "google maps": "https://www.google.com/maps/search/{}",
          "maps": "https://www.google.com/maps/search/{}"}
_WHERE = (r"(?:(?:in|im|ins|bei|auf|über|unter)\s+(?:(?:der|die|das|den|dem|meinem|meinen)\s+)?)(?P<{}>google maps|maps|youtube|you tube|wikipedia|amazon|ebay|github|google|internet|netz|web|browser|firefox|chrome|google chrome|"
          r"adress(?:zeile|leiste|feld)|url ?(?:zeile|leiste)|such(?:leiste|zeile|maschine)|suche)")
_SEARCH = re.compile(rf"(?:{{0}}\s+)?(?:suche?|sucht|google|googel[en]?|googelt|recherchiere?|finde? (?:mal )?(?:heraus|raus)|(?:guck|schau|sieh)e? (?:mal )?nach|(?:guck|schau)e?)\b,?\s+{LITTLE}(?:{_WHERE.format('a')}\s+)?{LITTLE}"
                     rf"(?:(?:nach|:)\s+)?(?P<text>.+?)(?:\s+{_WHERE.format('b')})?".replace("{0}", "ich suche|du sollst"), re.I | re.S)
_INPUT = re.compile(rf"(?:gib|gibt?|gebe|gebt|gieb|giet|trag|trage|tippe?|tippt|schreibe?|schreibt|eingeben|eingabe)\b[:,]?\s+{LITTLE}(?:ein[:,]?\s+)?(?:{_WHERE.format('a')}[:,]?\s+)?{LITTLE}(?:(?:ein|folgendes|den text|das wort)[:,]?\s+)?"
                    rf"(?P<text>.+?)(?:\s+{_WHERE.format('b')})?(?:\s+ein)?", re.I | re.S)
_FREE = re.compile(r"(such|sucht|suche|google|googel\w*|recherchier\w*|finde? (mal )?(heraus|raus)|guck\w* (mal )?nach|schau\w* (mal )?nach|gib|gibt|gebe|gebt|gieb|giet|trag|trage|tipp|tippe|tippt|schreib|schreibe|schreibt|eingeben|eingabe)\b", re.I)


def free(t: str) -> dict | None:
    """„Gib in Firefox ein, wer Dune gedreht hat“, „Such auf YouTube nach Pfannkuchen“ → Inhalt und Ort"""
    t = t.strip().rstrip("?!").strip()
    entry = bool(re.match(r"(gib|gibt|gebe|gebt|gieb|giet|trag|tipp|schreib|eingeb|eingab)", t, re.I))
    if entry and not re.match(r"(tipp|schreib)", t, re.I) and not re.search(r"\bein\b|^einge|^eingab", t, re.I):
        return None  # „Gib mir das Terminal“ ist keine Eingabe
    m = (_INPUT if entry else _SEARCH).fullmatch(t)
    if not m or (not entry and re.match(r"(guck|schau)", t, re.I) and not re.search(r"\bnach\b", t, re.I)):
        return None
    where = (m.group("a") or m.group("b") or "").lower()
    text = re.sub(r"^(?:ein|nach)[:,]?\s+", "", m.group("text").strip(" ,:")).strip(" „“\"',")
    if entry:  # „Schreib da mal rein, ich bin um sechs da“: Der Anfang gehört noch zum Befehl
        text = re.sub(r"^(?:(?:da|dort|hier|mal|bitte|jetzt|doch) )*(?:rein|hin|hinein)[:,]?\s+(?=\S)", "", text, flags=re.I)
    if not text:
        return None
    if entry and not where and re.search(r"\s(?:in|ins)\s+(?:das |den |die )?(?:(?:text|eingabe)?feld )?\S+$", t, re.I) and not re.match(r"(gib|geb|gieb|giet)", t, re.I):
        return None  # „Schreib Anna in das Feld Name“: ein benanntes Feld, das regelt wish()
    if where in PLACES:
        from urllib.parse import quote_plus
        return {"do": "web", "text": PLACES[where].format(quote_plus(text)), "target": text, "say": text}
    if where:
        return {"do": "web", "text": text, "target": text, "query": True}
    return {"do": "input" if entry else "search", "text": text, "target": text}


def place(site: str, text: str) -> str:
    """Adresse der Suche auf dieser Seite, sonst leer"""
    from urllib.parse import quote_plus
    return PLACES[site].format(quote_plus(text)) if site in PLACES else ""


# „Klick mit rechts auf …“, „Zweimal auf … klicken“, „Auf … doppelklicken“
_ZWEITE = re.compile(r"(?:(?:mach\w*|mit) (?:einen |nem |einem )?)?(?P<art>doppel ?klick|rechts ?klick)(?:e|en)? (?:auf )?(?P<was>.+)"
                     r"|(?:klick|klicke|klicken|drück|drücke|tippe?) (?P<wie>mit rechts|mit der rechten (?:maus)?taste|doppelt|zweimal)(?: auf)? (?P<ziel>.+)"
                     r"|(?=.*\bklick)(?P<hin>mit rechts|rechts|mit der rechten (?:maus)?taste|doppelt|zweimal) (?:klicke?n? )?auf (?P<ende>.+?)(?: klicke?n?)?"
                     r"|auf (?P<vor>.+) (?P<nach>rechts ?klicken|doppel ?klicken|doppelt klicken)", re.I)


def tidy(text: str) -> str:
    """Füllwörter und Höflichkeit weg: „Ähm, kannst du mir mal das Terminal öffnen?“ → „öffne das Terminal“"""
    t = live_fest.clean(re.sub(r"\b(mal|bitte|doch|jetzt),\s+", r"\1 ", text, flags=re.I))  # „Mach mal, Firefox auf“
    while True:
        new = live_fest.clean(FILLERS.sub("", t).strip(" ,"))
        if new == t:
            break
        t = new
    if m := _ZWEITE.fullmatch(t):
        return f"{'rechtsklick' if 'recht' in (m['art'] or m['wie'] or m['hin'] or m['nach']).lower() else 'doppelklick'} auf {m['was'] or m['ziel'] or m['ende'] or m['vor']}"
    m = re.fullmatch(r"(?:ich (?:will|möchte|würde gerne?|wüsste gerne?) )?(?:(?:mal )?wissen,? )?(.{3,}?),? (?:guck|schau|such|google|sieh)\w*(?: das| es| danach| mal| bitte| doch| kurz)*(?: (?:im|in|bei|auf) (?:netz|internet|web|google))?(?: das| mal)*(?: nach)?", t, re.I)
    if m and not _FREE.match(t) and re.search(r"(netz|internet|web|google|nach)$", t, re.I) and not START.match(t):  # „Welche Rolle hat sie in Dune, guck mal im Netz“
        return f"suche im internet nach {m.group(1)}"
    m = re.fullmatch(r"(?:nach )?(.{2,}) (suchen|googeln|eingeben|eintippen|eintragen|reinschreiben|hinschreiben|reintippen|reintragen|finden)", t, re.I) if not _FREE.match(t) and not re.match(r"(wo|wie|was|kann)\b", t, re.I) else None
    if m:  # „nach Pfannkuchen suchen“, „Robert Downey Junior eingeben“
        if m.group(2).lower() in ("suchen", "googeln", "finden"):
            return f"suche {m.group(1)}" if re.match(r"(im|in|auf|bei) ", m.group(1), re.I) else f"suche nach {m.group(1)}"
        return "gib ein " + re.sub(r"^(?:(?:da|dort|hier|mal|bitte|doch|noch|jetzt|das wort|den text|den namen) )+", "", m.group(1), flags=re.I)
    for i, w in enumerate(ws := t.split(" ")):  # „Bruder, such mal …“: Ab hier ist alles Inhalt
        if i <= 2 and _FREE.match(" ".join(ws[i:])) and not ASKING.search(" ".join(ws[:i])) and not (i and START.match(t)):
            return " ".join(ws[i:])
    while (new := TRAILING.sub("", t).strip()) != t and new:
        t = new
    ws = t.split(" ")
    if not START.match(t) and not re.match(r"[„“\"']", t):  # „Walter öffnet Firefox“: ein, zwei unbekannte Wörter vor dem Befehl stören nicht
        for i in (1, 2):
            if len(ws) > i + 1 and START.match(ws[i]) and not ASKING.search(" ".join(ws[:i])):
                t = " ".join(ws[i:])
                break
    t = re.sub(r"^(\w+) sie\b", r"\1", t, flags=re.I) if START.match(t) else t
    if len(ws) > 1:  # ein einzelnes „Speichern“ oder „Kopieren“ bleibt, wie es ist
        t = START.sub(lambda m: FORMS.get(m.group(1).lower(), m.group(1)), t)
    m = None if re.match(r"(klick|drück|tipp|wähl|schreib|such|öffne|geh|zeig|schalte|mach)\w* ", t, re.I) else re.fullmatch(r"(?:mir |uns )?(.+?) (öffnen|starten|aufmachen|anklicken|einschalten|anschalten|anmachen|ausschalten|ausmachen|umschalten|schließen)\??", t, re.I)
    if m:
        verb = {"öffnen": "öffne {}", "starten": "öffne {}", "aufmachen": "öffne {}", "anklicken": "klick auf {}", "einschalten": "schalte {} an", "anschalten": "schalte {} an",
                "anmachen": "schalte {} an", "ausschalten": "schalte {} aus", "ausmachen": "schalte {} aus", "umschalten": "schalte {} um", "schließen": "schließe {}"}[m.group(2).lower()]
        t = verb.format(m.group(1))
    t = re.sub(r"\s+(?:von|in|bei) (?:diesem|dem|der|dieser) (?:programm|editor|fenster|app|anwendung|seite|webseite)$|\s+hier$", "", t, flags=re.I)
    t = re.sub(r"^(öffne|öffnet|starte|startet|mach|macht|zeig) (mir|uns) (mal |bitte )*", r"\1 ", t, flags=re.I)
    t = re.sub(r"^(\w+) (?:(?:doch|endlich|schnell|kurz|einmal|einfach|halt|bitte|mal|jetzt) )+", r"\1 ", t, flags=re.I) if START.match(t) and not re.match(r"(tippe|schreibe)\b", t, re.I) else t
    return t.rstrip("?").strip()


def app_wish(t: str) -> str:
    """„Firefox“, „Terminal auf“, „Hol mal Firefox her“, „Zeig mir das Terminal“ → „öffne Firefox“. Nur, wenn genau so ein Programm heißt."""
    if not live_apps.supported():
        return ""
    ws = t.split()
    for i in range(1, min(4, len(ws))):  # „Alter waffnet Firefox“: verhörtes „öffnet“ direkt vor einem Programmnamen
        near = max(difflib.SequenceMatcher(None, ws[i - 1].casefold(), v).ratio() for v in ("öffne", "öffnet", "starte", "startet"))
        if 0.7 <= near and not ASKING.search(" ".join(ws[:i])) and (got := app_wish(" ".join(ws[i:]))):
            return got
    t = re.sub(r"^(?:such|suche|finde?)\s+(?=(?:mir\s+)?(?:den|die|das|mein)\s)", "zeig ", t, flags=re.I)  # „Such das Terminal“
    name = re.sub(r"^(?:hol|hole|bring|bringe|zeig|nimm|geh|mach|gib|lass|lade?)\s+(?:(?:mir|uns|mal|bitte|auf|in|zu|zum|zur)\s+)*", "", t, flags=re.I)
    name = re.sub(r"\s+(?:auf|her|haben|sehen|offen|hoch|benutzen|anzeigen|nach vorne)$", "", name, flags=re.I)
    name = re.sub(r"^(?:den|die|das|dem|der|mein|meine|meinen|einen?|the|my)\s+(?:(?:programm|app)\s+)?", "", name, flags=re.I).strip()
    q = norm(name)
    if len(q) < 3 or len(q.split()) > 4:
        return ""
    exact = q in live_apps.ALIAS or any(q in map(norm, (*a.names, *a.generic)) for a in live_apps.apps())
    return f"öffne {name}" if live_apps.find(name, strict=True) and (exact or (len(q) >= 5 and len(live_apps.find(name, strict=True)) == 1)) else ""


def split(t: str) -> list[str]:
    if re.search(r"[„“\"]", t):
        return [t]
    raw = re.split(r"(\s*,?\s+(?:und dann|und danach|und|dann|danach|and then|and|then)\s+|\s*,\s+|(?<!\b[a-zäöü]r)(?<!\bst)(?<!\bz\.b)(?<!\b[a-z])[.;]\s+)", t, flags=re.I)
    parts: list[str] = []
    for i in range(0, len(raw), 2):
        p = tidy(raw[i])
        if not p:
            continue
        if parts and _FREE.match(parts[-1]) and not START.match(p) and not _FREE.match(p):
            parts[-1] += raw[i - 1] + raw[i]  # „Such nach Salz und Pfeffer“: gehört noch zum Inhalt
        else:
            parts.append(raw[i].strip() if _FREE.match(raw[i].strip()) else p)
    return parts or [t]


def wish(t: str) -> dict | None:
    """Ein Teil der Ansage → {"do": click/toggle/field/web/keys, …} oder None: nicht verstanden."""
    if got := free(t):
        return got
    m = re.fullmatch(r"(?:geh|gehe|gehen|navigiere|surfe|öffne) (?:auf|zu|zur seite|die seite|die webseite|die internetseite)? ?((?:www\.)?[\w-]+(?:\.[a-z]{2,})+(?:/\S*)?|[\w ]+)", t, re.I)
    if m:
        site = m.group(1).strip()
        url = SITES.get(norm(site)) or (site if re.fullmatch(r"(www\.)?[\w-]+(\.[a-z]{2,})+(/\S*)?", site, re.I) else "")
        if url:
            return {"do": "web", "text": url, "target": site}
    m = (re.fullmatch(r"(?:tippe|tipp|schreibe|schreib|gib|type|write) (.+) (?:in|ins)(?: das| den| die)?(?: feld| textfeld| eingabefeld)? (.+?)(?: ein)?", t, re.I))
    if m:
        return {"do": "field", "text": m.group(1).strip(" „“\"'"), "target": m.group(2)}
    m = re.fullmatch(r"(?:schalte|schalt|mach|mache|stell|stelle|dreh|turn) (.+) (an|ein|rein|aus|um|on|off)", t, re.I) or re.fullmatch(r"(?:schalte|schalt|turn) (on|off) (.+)", t, re.I)
    if m:
        a, b = m.groups()
        target, how = (b, a) if a.lower() in ("on", "off") else (a, b)
        return {"do": "toggle", "target": target, "on": {"an": True, "ein": True, "rein": True, "on": True, "aus": False, "off": False}.get(how.lower())}
    m = re.fullmatch(r"(aktivier|deaktivier)e? (.+)", t, re.I)
    if m:
        return {"do": "toggle", "target": m.group(2), "on": m.group(1).lower() == "aktivier"}
    m = re.fullmatch(r"(?:klick|klicke|drück|drücke|tipp|tippe|wähl|wähle|öffne|geh|gehe|click|press|open|select|choose|zeig|zeige)(?: \w+)? im menü (.+?)(?: (?:auf |den punkt |die |das |den )(.+))?", t, re.I)
    if m:
        return {"do": "click", "target": m.group(2) or m.group(1), "menu": m.group(1) if m.group(2) else ""}
    m = re.fullmatch(r"(?:schick|schicke|sende|send)(?: (.+?))?(?: (?:ab|weg|los))?", t, re.I)  # fragt vor dem Klick (RISKY)
    if m:
        return {"do": "click", "target": f"{m.group(1) or ''} senden".strip()}
    m = re.fullmatch(r"(lösche|entferne|kopiere|drucke|teile|bearbeite|aktualisiere)(?: (.+))?", t, re.I)
    if m:
        verb = {"lösche": "löschen", "entferne": "entfernen", "kopiere": "kopieren", "drucke": "drucken", "teile": "teilen", "bearbeite": "bearbeiten", "aktualisiere": "aktualisieren"}[m.group(1).lower()]
        return {"do": "click", "target": f"{m.group(2) or ''} {verb}".strip()}
    m = re.fullmatch(r"(doppelklick|rechtsklick)e? (?:auf )?(.+)", t, re.I)
    if m:
        return {"do": "double" if m.group(1).lower().startswith("d") else "right", "target": m.group(2)}
    m = re.fullmatch(r"(?:klick|klicke|drück|drücke|tipp|click|press)(?: (?:auf|on|an))? (.+?)(?: an)?", t, re.I) or re.fullmatch(r"(?:wähl|wähle|select|choose) (.+?)(?: aus)?", t, re.I)
    if m:
        return {"do": "click", "target": m.group(1)}
    m = re.fullmatch(r"(?:öffne|starte|open|geh zu|gehe zu|geh auf|gehe auf|geh in|geh in) (.+)", t, re.I)
    if m:
        return {"do": "click", "target": m.group(1), "open": True}
    m = re.fullmatch(r"(?:zeig|zeige)(?: mir)?,? (?:wo (?:ist|sind|finde ich|stelle ich) )?(.+?)(?: (?:ist|sind|um|ein|finde))?", t, re.I) or re.fullmatch(
        r"wo (?:ist|sind|finde ich|stelle ich|kann ich) (.+?)(?: (?:um|ein|aus|an|ändern|einstellen|finden|umstellen))?", t, re.I)
    if m:
        return {"do": "show", "target": m.group(1)}
    return None


def wanted(target: str) -> list[str]:
    ws = norm(target).split()
    return [w for w in ws if w not in NOISE] or ws


def match(items: list[dict], target: str, fields: bool = False) -> list[dict]:
    """Die am besten passenden Elemente: genauer Name vor allen Wörtern vor Synonymen. Mehrere = nachfragen, keins = gibt es hier nicht."""
    from .live import TURNS
    raw, want = target.strip().casefold(), wanted(target)
    if not raw:
        return []
    good = []
    for it in items:
        kind, name = live_liste.KINDS.get(it["role"], ""), live_liste.clean(it["name"])
        if not kind or not name or "disabled" in it["states"] or (fields and kind not in live_liste.FIELDS):
            continue
        have_all = norm(name).split()
        have = [w for w in have_all if w not in NOISE] or have_all
        if name.casefold() == raw or (have_all and have_all == norm(target).split()):
            good.append((0, 0, it))
            continue
        if not want or not have or TURNS & set(want) != TURNS & set(have):
            continue
        extra = max(0, len(have) - len(want))
        if have == want:
            good.append((1, 0, it))
        elif all(any(live_liste.same_word(w, h) for h in have) for w in want):
            good.append((2, extra, it))
        elif all(any(live_liste.same_word(x, h) for x in _alike(w) for h in have) for w in want):
            good.append((3, extra, it))
        elif len("".join(want)) >= 5 and "".join(want) == "".join(have):  # „Dunkel Modus“ ~ „Dunkelmodus“
            good.append((1, 1, it))
    if not good:
        return []
    best = min(g[:2] for g in good)
    return [it for a, b, it in good if (a, b) == best]


def _alike(word: str) -> set[str]:
    return {word} | {x for group in live_liste.SAME if word in group for x in group}


SHOW_NUMBERS = re.compile(r"(zeig|zeige|blende?|show)( mir)?( bitte)?( die| alle)? (nummern|zahlen|numbers)( an| ein)?|nummern( zeigen| an)?", re.I)


def number(answer: str) -> int | None:
    """„Klick auf die 7“, „Nummer zwölf“, „7“ → Zahl"""
    m = re.fullmatch(r"(?:(?:klick|klicke|drück|drücke|nimm|click)(?: auf)? )?(?:die |den |das )?(?:nummer |number )?(\d{1,3}|[a-zäöüß]+)", norm(answer))
    return _count(m.group(1)) if m else None


def _count(w: str) -> int | None:
    return int(w) if w.isdigit() else None if w in ("ein", "eine") else live_fest.spoken_number(w)


def aimed(answer: str) -> tuple[int, dict] | None:
    """Mehr als ein Klick auf eine Nummer: „Rechtsklick auf die 3“, „Schreib Hallo in die Vier“ → (Nummer, was dort geschehen soll)"""
    t = tidy(answer)
    m = re.fullmatch(r"(doppelklick|rechtsklick|(?:klicke? |drücke? )?(?:doppelt|rechts))e?(?: auf)? (?:die |den |das )?(?:nummer )?(\w+)", t, re.I)
    if m and (n := _count(m.group(2).lower())) is not None:
        return n, {"do": "right" if "recht" in m.group(1).lower() else "double"}
    m = re.fullmatch(r"(?:tippe?|schreibe?|gib|trage?) (.+) (?:in|bei|auf|unter)(?: das| den| die)?(?: feld)?(?: nummer)? (\w+)(?: ein)?", t, re.I)
    if m and (n := _count(m.group(2).lower())) is not None:
        return n, {"do": "field", "text": m.group(1).strip(" „“\"'")}
    return None


def pick(answer: str, options: list[dict]) -> list[dict]:
    """Antwort auf „Welches meinst du?“: „das zweite“, „das letzte“, „das obere“ oder der Name"""
    n = number(answer)
    if n is not None:
        return [options[n - 1]] if 1 <= n <= len(options) else []
    ws, short = set(norm(answer).split()), len(answer.split()) <= 4
    for i, names in enumerate(ORDINAL[:len(options)]):
        if ws & {n + e for n in names for e in ("", "r", "s", "n")}:
            return [options[i]]
    if got := match(options, re.sub(r"^(ich meine|nimm|das|den|die)\s+", "", answer.strip(" .!"), flags=re.I)):
        return got
    if short and re.search(r"\b(letzte[nrs]?|last)\b", answer, re.I):
        return [options[-1]]
    for words, axis, far in SIDES:
        if short and re.search(words, answer, re.I):
            edge = far(o["rect"][axis] for o in options)
            return [o for o in options if abs(o["rect"][axis] - edge) < 4]
    return []


def names(items: list[dict], n: int = 5) -> list[str]:
    out = []
    for it in items:
        name = live_liste.clean(it["name"])
        if live_liste.KINDS.get(it["role"]) and len(norm(name)) >= 3 and name[:40] not in out:
            out.append(name[:40])
    return out[:n]


# ================================================================== Verhörer ausbügeln
def vocabulary(items: list[dict] | None = None) -> list[str]:
    """Namen, die gerade in Frage kommen: installierte Programme und sichtbare Knöpfe."""
    out = []
    try:
        for a in live_apps.apps():
            out += [a.name] if len(a.name) <= 24 else []
            first = re.split(r"[\s-]", a.name)[0]  # „Firefox Web Browser“ heißt für alle „Firefox“
            if first != a.name and len(first) >= 6 and not a.risky and len(live_apps.find(first, strict=True)) == 1:
                out.append(first)
    except Exception:
        pass
    out += [n for n in names(items or [], 40) if len(n) <= 30]
    return list(dict.fromkeys([*out, "Browser", "Texteditor", "Dunkelmodus", "YouTube", *(s.title() for s in SITES)]))


def echo(text: str, hints: str) -> bool:
    """Hat die Spracherkennung nur die Hinweisliste nachgeplappert?"""
    known = {_flat(h) for h in hints.split(",")}
    parts = [_flat(p) for p in re.split(r"[,.]", text) if p.strip()]
    return len(parts) >= 3 and sum(p in known for p in parts) >= len(parts) - 1


def _flat(s: str) -> str:
    return norm(s).replace(" ", "")


def repair(text: str, vocab: list[str]) -> str:
    """Gesprochenes: „Öffne den Texte die Tor“ → „Öffne den Texteditor“. Nur, was einem bekannten Namen sehr ähnlich klingt. Diktiertes bleibt unverändert."""
    words = re.sub(r"^(\w+), ", r"\1 ", text.strip()).split()
    if not words or len(words) > 20:
        return text
    first = _flat(words[0])
    if first and first not in map(_flat, VERBS):
        near = max(VERBS, key=lambda v: difflib.SequenceMatcher(None, first, _flat(v)).ratio())
        if len(first) >= 4 and abs(len(first) - len(_flat(near))) <= 2 and difflib.SequenceMatcher(None, first, _flat(near)).ratio() >= 0.79:
            words[0] = near.capitalize()
    if re.match(r"(tipp|schreib|gib|type|write)", words[0], re.I):
        return " ".join(words)
    known = {_flat(v): v for v in vocab if len(_flat(v)) >= 5}
    i = 1
    while i < len(words):
        best = (0.0, 0, "")
        for n in (3, 2, 1):
            part = words[i:i + n]
            flat = _flat(" ".join(part))
            if len(part) < n or len(flat) < 5:
                continue
            if flat in known:  # stimmt schon (oder nur getrennt geschrieben)
                best = (2.0, n, known[flat])
                break
            if n > 1 and any(_flat(w) in known for w in part):
                continue  # „du Firefox“: Der Name steht schon da, das andere Wort bleibt
            for k, v in known.items():
                if abs(len(k) - len(flat)) <= 2:
                    r = difflib.SequenceMatcher(None, flat, k).ratio()
                    if r >= (0.86 if len(k) <= 6 else 0.82) and r > best[0]:  # „leiser“ ist nicht „Leiste“
                        best = (r, n, v)
        if best[1]:
            tail = re.search(r"[.,!?]*$", words[i + best[1] - 1]).group()
            words[i:i + best[1]] = [best[2] + tail]
        i += 1
    return " ".join(words)
