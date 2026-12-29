"""Live-Steuerung: verstehen, was gemeint ist – ohne Internet.

1. quick(): Eindeutiges sofort über Stichwörter (Ton, Helligkeit, Musik, Fenster, Tabs, Seite, Bearbeiten). Jedes Wort des Satzes muss dazu passen,
   sonst ist es nicht eindeutig („Das Terminal am Flughafen war voll“).
2. think(): Das kleine Sprachmodell auf diesem PC liest den ganzen Satz und wählt Befehle aus einer festen Liste. Es bekommt nur, was der Nutzer gesagt hat –
   nie Text vom Bildschirm. Eine Grammatik lässt nur diese Befehle zu.
3. sound(): Gegencheck. Was sich nicht aus den Worten des Nutzers ergibt, wird verworfen, und das Modell muss etwas anderes wählen.

Dazu context(): Bezug auf das Gespräch davor („Schließ ihn wieder“, „Und jetzt minus fünf“, „Nein, ich meinte den Kalender“) – mit festen Regeln aus dem,
was Flexano wirklich zuletzt getan hat. Und mixed(): Ist nur ein Teil des Satzes klar, wird der gemacht und nach dem Rest gefragt.

Heraus kommen Wünsche für live.Live._wish(). Dort gelten für alle Wege dieselben Schutzregeln."""
from __future__ import annotations

import re

from . import denken, live_apps, live_fest, live_lokal
from .live_apps import norm

# ------------------------------------------------------------------ 1. Stichwörter
GLUE = set("mal bitte doch jetzt dann kannst könntest würdest kann könnte du sie ich wir will möchte hätte gern gerne würde soll sollst das den die der dem des ein eine einen einem einer bisschen etwas wenig stück "
           "mir mich uns dir hier da dort so wieder noch nochmal ganz einfach kurz schnell halt eben auch aber und oh ah och nein ja alter alta alda digga digger bruder bro brudi mann man mensch junge ey boah flexano hey "
           "gerade ist sind wird sehr viel zu ganze ganzen komplett richtig endlich lieber von vom am an im in auf ins aus dich es ok okay so also wäre schön cool danke mach mache macht machen gemacht tu tue haben "
           "brauch brauche los komm schon bisserl tick paar meinen mein meine meinem diese diesen dieses dieser letzte letzten schritt überall".split())
KEYS = {"zurück": "alt+left", "vor": "alt+right", "neu laden": "f5", "größer": "ctrl+plus", "kleiner": "ctrl+minus", "vollbild": "f11", "anfang": "ctrl+home", "ende": "ctrl+end",
        "tab neu": "ctrl+t", "tab zu": "ctrl+w", "tab nächster": "ctrl+tab", "tab voriger": "ctrl+shift+tab",
        "speichern": "ctrl+s", "kopieren": "ctrl+c", "einfügen": "ctrl+v", "rückgängig": "ctrl+z", "alles markieren": "ctrl+a"}
_KEY = {k: {"do": "key", "keys": v} for k, v in KEYS.items()}
_DOWN, _UP = r"leiser\w*|runter\w*|weniger|niedriger\w*|herunter\w*|reduzier\w*|senk\w*|minder\w*", r"lauter\w*|hoch\w*|rauf\w*|mehr|höher\w*|erhöh\w*|aufdreh\w*"
_TURN = r"dreh\w*|stell\w*|schalt\w*|regel\w*|setz\w*|nimm|geh\w*"

# (Auslöser: alle müssen vorkommen · erlaubte weitere Wörter · Wunsch). Der erste Treffer zählt.
RULES: list[tuple[list[str], str, dict]] = [
    # Ton
    ([r"stumm\w*|lautlos|mute"], rf"ton|sound|lautstärke|computer|laptop|{_TURN}", {"do": "volume", "mute": True}),
    ([r"ton|sound|lautstärke", r"aus|ab|weg|ausschalten|ausmachen|abschalten|abstellen"], rf"{_TURN}|kein\w*", {"do": "volume", "mute": True}),
    ([r"kein\w*", r"ton|sound"], "mehr", {"do": "volume", "mute": True}),
    ([r"nichts|nix", r"mehr", r"hören"], "", {"do": "volume", "mute": True}),
    ([r"ton|sound|lautstärke", r"an|ein|einschalten|anmachen|anschalten"], rf"{_TURN}", {"do": "volume", "mute": False}),
    ([r"volle\w*|maximal\w*|höchste\w*", r"lautstärke|laut|ton"], rf"{_TURN}|kanne|pulle|auf", {"do": "volume", "set": 100}),
    ([r"laut\w*|dröhnt", r"zu|nicht|weniger"], "viel|total|echt|voll|sehr|musik|ton|video|hier|gleich", {"do": "volume", "step": -10}),
    ([r"laut", r"ist|sind|sehr|voll|total|so|echt|zu"], "musik|ton|video|hier|viel|mir", {"do": "volume", "step": -10}),
    ([r"leise", r"ist|sind|zu|sehr|voll|total|so|echt"], "musik|ton|video|hier|nichts|hör\\w*|versteh\\w*", {"do": "volume", "step": 10}),
    ([r"leise", r"stell\w*|dreh\w*|mach\w*"], "musik|ton|video|boxen|lautsprecher", {"do": "volume", "step": -10}),
    ([r"leiser\w*"], rf"ton|sound|lautstärke|musik|video|lied|{_TURN}", {"do": "volume", "step": -10}),
    ([r"lauter"], rf"ton|sound|lautstärke|musik|video|lied|hör\w*|nichts|versteh\w*|{_TURN}", {"do": "volume", "step": 10}),
    ([r"ton|sound|lautstärke|musik", _DOWN], rf"{_TURN}", {"do": "volume", "step": -10}),
    ([r"ton|sound|lautstärke|musik", _UP], rf"{_TURN}", {"do": "volume", "step": 10}),
    ([r"hör\w*|versteh\w*", r"nichts|nix|kaum|wort|schlecht"], rf"kein|{_TURN}", {"do": "volume", "step": 10}),
    # Helligkeit
    ([r"heller\w*"], rf"bildschirm\w*|display|monitor|licht|helligkeit|dunkel|seh\w*|nichts|{_TURN}", {"do": "light", "step": 15}),
    ([r"dunkler\w*"], rf"bildschirm\w*|display|monitor|licht|helligkeit|hell|augen|tun|weh|{_TURN}", {"do": "light", "step": -15}),
    ([r"helligkeit", _DOWN], rf"bildschirm\w*|display|{_TURN}", {"do": "light", "step": -15}),
    ([r"helligkeit", _UP], rf"bildschirm\w*|display|{_TURN}", {"do": "light", "step": 15}),
    ([r"bildschirm\w*|display|monitor", r"dunkel"], "zu|total|echt|viel", {"do": "light", "step": 15}),
    ([r"bildschirm\w*|display|monitor", r"hell"], "zu|total|echt|viel|nicht", {"do": "light", "step": -15}),
    # Musik und Video
    ([r"nächste\w*|anderes?|überspring\w*|skip", r"lied\w*|song|titel|musik|track|video"], "spiel\\w*|geh\\w*|zum|weiter", {"do": "media", "act": "next"}),
    ([r"vorige\w*|vorherige\w*|davor|letzte\w*", r"lied|song|titel|track|video"], "spiel\\w*|geh\\w*|zum", {"do": "media", "act": "prev"}),
    ([r"stopp?\w*|pausier\w*|pause|anhalten|halt\w*", r"lied|song|musik|video|film|wiedergabe"], "mit|an", {"do": "media", "act": "pause"}),
    ([r"musik|video|film|lied|song", r"aus|ausmachen|ausschalten"], f"{_TURN}", {"do": "media", "act": "pause"}),
    ([r"pause|pausier\w*"], "", {"do": "media", "act": "pause"}),
    ([r"weiterspiel\w*|weiterlauf\w*|play|abspiel\w*"], "lied|song|musik|video|film|lass", {"do": "media", "act": "play"}),
    ([r"spiel\w*|lass", r"weiter|ab|laufen"], "lied|song|musik|video|film", {"do": "media", "act": "play"}),
    ([r"musik|video|film|lied", r"weiter|an"], f"{_TURN}|spiel\\w*", {"do": "media", "act": "play"}),
    # Tabs
    ([r"tabs?|reiter", r"neu\w*|noch|weiter\w*"], "öffne\\w*|auf|mach\\w*|aufmachen|brauch\\w*", _KEY["tab neu"]),
    ([r"neu(?:en|er)", r"öffne\w*|auf"], "tab|mach\\w*", _KEY["tab neu"]),
    ([r"tabs?|reiter", r"zu|zumachen|schließ\w*|weg"], "mach\\w*|brauch\\w*|nicht|mehr", _KEY["tab zu"]),
    ([r"tabs?|reiter", r"nächste\w*|andere\w*|wechsel\w*|wechsle"], "geh\\w*|zum|rüber|spring\\w*", _KEY["tab nächster"]),
    ([r"tabs?|reiter", r"vorige\w*|vorherige\w*|letzte\w*|davor|zurück"], "geh\\w*|zum|spring\\w*", _KEY["tab voriger"]),
    # Fenster
    ([r"desktop|schreibtisch"], "zeig\\w*|seh\\w*|geh\\w*|zum|alle|alles|weg|fenster", {"do": "desktop"}),
    ([r"alle|alles", r"fenster", r"weg|klein|runter|minimier\w*|zusammen"], "pack\\w*|räum\\w*|leg\\w*", {"do": "desktop"}),
    ([r"fenster", r"zu|zumachen|schließ\w*|weg|wegmachen|beende\w*"], "programm|brauch\\w*|nicht|mehr", {"do": "close", "target": ""}),
    ([r"programm|app|anwendung|sache|ding", r"zu|zumachen|schließ\w*|weg|beende\w*"], "brauch\\w*|nicht|mehr", {"do": "close", "target": ""}),
    ([r"fenster", r"groß|größer|vergrößer\w*|maximier\w*|maximal|vollbild"], "zieh\\w*|wie|geht|möglich", {"do": "max"}),
    ([r"fenster", r"klein|kleiner|minimier\w*|unten|runter|ablegen|verkleiner\w*"], "pack\\w*|leg\\w*|weg|nach|ab", {"do": "min"}),
    ([r"fenster", r"links?|linke"], "leg\\w*|schieb\\w*|pack\\w*|tu\\w*|mach\\w*|stell\\w*|setz\\w*|nach|auf|zur|seite|hälfte|hin|bildschirmhälfte", {"do": "half_left"}),
    ([r"fenster", r"rechts|rechte"], "leg\\w*|schieb\\w*|pack\\w*|tu\\w*|mach\\w*|stell\\w*|setz\\w*|nach|auf|zur|seite|hälfte|hin|bildschirmhälfte", {"do": "half_right"}),
    ([r"window", r"left"], "put|move|snap|place|the|this|on|to|side|half|of|screen|please", {"do": "half_left"}),
    ([r"window", r"right"], "put|move|snap|place|the|this|on|to|side|half|of|screen|please", {"do": "half_right"}),
    # Diktat
    ([r"diktat|diktier\w*|diktiermodus|mitschreiben"], "an\\w*|start\\w*|beginn\\w*|los|modus|ein\\w*|mach\\w*|nimm|auf\\w*|jetzt|ich|möchte|will|was", {"do": "dictate"}),
    ([r"schreib\w*", r"mit"], "alles|was|ich|jetzt|sage?|jedes|wort", {"do": "dictate"}),
    ([r"dictat\w*"], "take|start|begin|switch|turn|i|want|wanna|to|let|me|on|some|something|a|the|would|like|now|please", {"do": "dictate"}),
    # Seite
    ([r"seite|webseite|das", r"neu|aktualisier\w*", r"laden|lade?|aktualisier\w*"], "nochmal", _KEY["neu laden"]),
    ([r"aktualisier\w*|refresh|reload"], "seite|webseite", _KEY["neu laden"]),
    ([r"zurück"], "geh\\w*|seite|eine|zur|letzten|vorherigen|vorigen|spring\\w*|bring", _KEY["zurück"]),
    ([r"vorwärts"], "geh\\w*|seite|eine", _KEY["vor"]),
    ([r"vollbild\w*"], "geh\\w*|modus|video|an|aus", _KEY["vollbild"]),
    ([r"schrift|text|buchstaben|zoom\w*", r"größer|ran|rein|groß|vergrößer\w*|klein"], "zu|so|lesen|nicht|nichts|größer|kaum", _KEY["größer"]),
    ([r"größer"], "seh\\w*|nix|nichts|lesen|nicht|kaum", _KEY["größer"]),
    ([r"schrift|text|buchstaben|zoom\w*", r"kleiner|raus|weg|groß|verkleiner\w*"], "zu|so", _KEY["kleiner"]),
    ([r"ganz|komplett|bis", r"oben|hoch|rauf|anfang"], "nach|geh\\w*|scroll\\w*|seite|zum|an|spring\\w*", _KEY["anfang"]),
    ([r"anfang"], "nach|geh\\w*|scroll\\w*|seite|zum|spring\\w*", _KEY["anfang"]),
    ([r"ganz|komplett|bis", r"unten|runter|ende|schluss"], "nach|geh\\w*|scroll\\w*|seite|zum|ans|spring\\w*", _KEY["ende"]),
    ([r"ende|schluss"], "nach|geh\\w*|scroll\\w*|seite|zum|ans|spring\\w*", _KEY["ende"]),
    ([r"runter|unten|abwärts|tiefer|drunter|weiterscroll\w*"], "nach|weiter|geh\\w*|scroll\\w*|seite|zeig\\w*|was|steht", {"do": "scroll", "amount": 5}),
    ([r"hoch|oben|rauf|aufwärts|höher|drüber"], "nach|weiter|geh\\w*|scroll\\w*|seite", {"do": "scroll", "amount": -5}),
    ([r"scroll\w*"], "weiter|seite", {"do": "scroll", "amount": 5}),
    # Bearbeiten
    ([r"rückgängig\w*|ungeschehen"], "falsch|war|wollte|nicht|ups|letzte\\w*|schritt|änderung", _KEY["rückgängig"]),
    ([r"alles|ganzen?|gesamten?", r"markier\w*|auswähl\w*|wähl\w*"], "text|aus", _KEY["alles markieren"]),
    ([r"kopier\w*"], "text|markierte\\w*|auswahl", _KEY["kopieren"]),
    ([r"einfüg\w*"], "text|kopierte\\w*|rein|zwischenablage", _KEY["einfügen"]),
    ([r"füge?", r"ein|rein|hinein"], "text|kopierte\\w*|zwischenablage", _KEY["einfügen"]),
    ([r"speicher\w*|abspeicher\w*|sichere?"], "ab|datei|dokument|text|muss|werden", _KEY["speichern"]),
]
_RULES = [([re.compile(rf"(?:{t})\Z") for t in trig], re.compile(rf"(?:{extra})\Z") if extra else None, w) for trig, extra, w in RULES]
TENS = {"zehn": 10, "zwanzig": 20, "dreißig": 30, "vierzig": 40, "fünfzig": 50, "sechzig": 60, "siebzig": 70, "achtzig": 80, "neunzig": 90, "hundert": 100, "null": 0, "halbe": 50, "hälfte": 50}


def _words(t: str) -> list[str]:
    return re.findall(r"[\wäöüß]+", t.lower())


def quick(t: str) -> dict | None:
    """Ein eindeutiger Befehl, in welcher Wortstellung auch immer. Bleibt ein Wort übrig, das nicht dazu passt: None."""
    ws = _words(t)
    if not ws or len(ws) > 14:
        return None
    for topic, do in ((r"ton|sound|lautstärke|laut", "volume"), (r"helligkeit|bildschirm\w*|display", "light")):
        if any(re.fullmatch(topic, w) for w in ws):
            num = [int(w) if w.isdigit() else TENS[w] for w in ws if w.isdigit() or w in TENS]
            rest = [w for w in ws if not (w.isdigit() or w in TENS or w in GLUE or re.fullmatch(rf"{topic}|{_TURN}|prozent|reicht|zur", w))]
            if len(num) == 1 and 0 <= num[0] <= 100 and not rest:
                return {"do": do, "set": num[0]}
    for trig, extra, wish in _RULES:
        used: set[int] = set()
        for t_ in trig:
            i = next((i for i, w in enumerate(ws) if i not in used and t_.match(w)), None)
            if i is None:
                break
            used.add(i)
        else:
            if wish["do"] in ("half_left", "half_right") and "zu" in ws:
                continue  # „Mach das Fenster links zu“ will es schließen
            if all(i in used or w in GLUE or any(x.match(w) for x in trig) or (extra and extra.match(w)) for i, w in enumerate(ws)):
                return dict(wish)
    return None


# Kernwörter, die beim Hören leicht verrutschen („Tag“ statt „Tab“, „schießen“ statt „schließen“)
CORE = ("tab fenster lautstärke helligkeit heller dunkler lauter leiser runter hoch zurück scroll schließ schließen zumachen minimieren maximieren vergrößern vollbild desktop schreibtisch bildschirm "
        "speichern speichere kopier kopiere kopieren einfügen füg rückgängig aktualisieren markier markiere markieren nächsten nächster nächstes vorherigen pausieren tiefer größer kleiner").split()


def _known() -> set[str]:
    """Wörter, die Leute wirklich benutzen: alle aus den Beispielen, nur „Tag“ nicht (steht fast immer für „Tab“, wenn der Rest dazu passt)"""
    if not _KNOWN:
        _KNOWN.update(_words(EXAMPLES), "weiter ordner tür buch licht glas zimmer auto essen kaffee".split())
        _KNOWN.discard("tag")
    return _KNOWN


_KNOWN: set[str] = set()


def near(text: str) -> dict | None:
    """Ein einziges Wort ist verhört und klingt nach einem Kernwort – und nur damit ergibt der kurze Satz einen eindeutigen Befehl"""
    import difflib
    ws = _words(re.sub(r"\bmachmal\b", "mach mal", text, flags=re.I))
    if not 1 < len(ws) <= 7:
        return None
    best: tuple[float, dict] | None = None
    for i, w in enumerate(ws):
        if len(w) < 3 or w in GLUE or w in CORE or w in _known():
            continue  # ein richtiges Wort wird nicht umgedeutet („Ordner“ ist nicht „runter“)
        for c in CORE:
            r = difflib.SequenceMatcher(None, w, c).ratio()
            if r >= (0.66 if len(c) <= 4 else 0.72) and (not best or r > best[0]) and (got := quick(" ".join([*ws[:i], c, *ws[i + 1:]]))):
                best = (r, got)
    return best[1] if best else None


FOREIGN = re.compile(r"[^\W\d_a-zA-ZÀ-ÿœŒ]")  # Kyrillisch und Ähnliches: Da hat die Spracherkennung geraten


CLOSE = re.compile(r"\b(schließ\w*|zu|zumachen|beende\w*|weg|wegmachen|brauch\w* .*nicht mehr|nicht mehr)\b", re.I)


def close(t: str) -> dict | None:
    """„Mach Firefox wieder zu“, „Das Terminal kann weg“ → Programm schließen. Nur, wenn sonst nichts im Satz steht."""
    if not CLOSE.search(t) or re.search(r"\b(und|dann)\b|,\s", t, re.I):
        return None  # mehrere Aufträge: „Schließen und dann Musik an“
    ws = [w for w in _words(t) if w not in GLUE and not re.fullmatch(r"schließ\w*|zumachen|beende\w*|weg|wegmachen|nicht|mehr|programm|fenster|app|bitte", w)]
    name = " ".join(ws)
    return {"do": "close", "target": name} if 0 < len(ws) <= 3 and live_apps.supported() and live_apps.find(name, strict=True) else None


AGAIN = re.compile(r"^\W*((und|noch|ja|bitte|ein|bisschen|stück|etwas|immer) )*(noch ?mal|noch ?(ein)?mal|weiter|mehr|nochmal bitte|nochmal das gleiche|das gleiche nochmal|noch weiter|noch mehr|noch ein(en?|s)?|genau so weiter|noch ein (stück|bisschen))( bitte| so)?\W*$", re.I)
REPEAT = {"scroll", "volume", "light", "media"}


# ------------------------------------------------------------------ Bezug auf das Gespräch davor
IT = {"ihn", "ihm", "es", "sie"}
THAT = IT | {"das", "den", "die", "dieses", "diesen", "diese", "ding"}
NOT = {"nicht", "nein", "nee", "nö", "nie", "kein", "keinen", "falsch", "quatsch", "ohne", "lass"}
# Bemerkungen neben dem Auftrag: „Super, danke. Jetzt …“, „…, dann wär's gut“
COMMENT = NOT - {"kein", "keinen", "ohne", "nie", "lass"} | set("gut super danke dankeschön okay ok perfekt klasse toll prima passt wollte meinte das war wars wäre wärs wär ist es s so richtig genau schön fertig hm ah ach oh naja sorry "
                                                               "entschuldigung mist ups alles klar vielen dank sehr cool stimmt ich dir ja jo doch dann reicht erstmal aber also mal halt bitte".split())


def comment(part: str) -> bool:
    ws = _words(part)
    return bool(ws) and all(w in COMMENT for w in ws)


def refer(part: str, app: str) -> dict | None:
    """„Schließ ihn wieder“, „Zeig ihn mir“: gemeint ist das Programm, um das es gerade ging. Die Spracherkennung macht aus „schließ ihn“ gern „schließen“."""
    ws = _words(part)
    if not app or not 1 < len(ws) <= 12 or HANDSOFF.search(part):
        return None
    has, it, that = set(ws), bool(IT & set(ws)), bool(THAT & set(ws))
    bare = not that and bool({"wieder", "nochmal", "mir"} & has) and any(re.fullmatch(r"(schließ|öffn|zeig|start|beend)en?", w) for w in ws)  # „schließen wieder“
    if not (that or bare):
        return None
    third = next((i for i, w in enumerate(ws) if re.fullmatch(r"(schließ|öffne|zeig|mach|hol|starte|beende|bring|leg)t", w)), None)
    if third is not None and any(w not in COMMENT for w in ws[:third]):
        return None  # „Mein Bruder schließt ihn“ erzählt etwas

    def only(verbs: str, extra: str = "") -> bool:
        return any(re.fullmatch(verbs, w) for w in ws) and all(w in GLUE or w in THAT or (w in COMMENT and w not in NOT) or re.fullmatch(f"{verbs}|{extra}", w) for w in ws)
    if "nicht" in has and "mehr" in has and only(r"brauch\w*", "nicht|mehr"):
        return {"do": "close", "target": app}
    if NOT & has:
        return None
    if only(r"schließ\w*|zumachen|beende\w*") or ("zu" in has and only(r"mach\w*|tu\w*")) or (it and (only(r"weg|wegmachen|wegtun", "tu\\w*") or ("aus" in has and only(r"mach\w*|schalt\w*")))):
        return {"do": "close", "target": app}
    if only(r"leg\w*", "weg|ab|runter|unten|nach|leiste"):
        return {"do": "min", "target": app}
    if it and only(r"groß|größer|maximier\w*|vergrößer\w*|vollbild", "ziehen?"):
        return {"do": "max", "target": app}
    if it and (side := {"links", "rechts"} & has) and len(side) == 1 and only(r"links|rechts", "leg\\w*|schieb\\w*|pack\\w*|tu\\w*|nach|auf|seite|hälfte|hin"):
        return {"do": "half_left" if "links" in side else "half_right", "target": app}
    if it and only(r"klein|kleiner|minimier\w*|unten|runter|ablegen|leiste", "leg\\w*|nach|weg|pack\\w*"):
        return {"do": "min", "target": app}
    if (it or bare) and (only(r"zeig\w*|hol\w*|bring\w*|sehen", "vorne|her|nach|rein|vor|zurück") or only(r"öffne\w*|start\w*|aufmachen") or ("auf" in has and only(r"mach\w*"))):
        return {"do": "open", "target": app, "meant": True}
    return None


_MEANT = re.compile(r"\W*(?:(?:nein|nee|nö|ne|quatsch|falsch|halt|stopp|sorry|ach|also|doch|okay)\b[\s,.!]*)*(?:nicht (?:den |die |das |der )?[\w -]+?\s*(?:,|\bsondern\b)\s*(?:sondern |ich meinte? )?|ich (?:meinte?|wollte)\s+(?:doch |eigentlich |ja |aber )*)(?:(?:mach|öffne|nimm|starte|zeig)\s+)?(?:(?:mir|lieber|stattdessen|bitte|mal)\s+)*"
                    r"(?:den |die |das |der )?(?P<b>[\w-]+(?: [\w-]+){0,2}?)(?: natürlich| gemeint| haben| öffnen| auf)?\W*", re.I)
_ON = re.compile(r"\W*(?P<vor>(?:(?:und|okay|gut|jetzt|dann|nochmal|noch|das|ist|sind|wie|viel|wieviel|was|rechne|nimm|davon|ergebnis|dazu|ganze)\b[\s,]*)*)(?P<op>plus|minus|mal|weniger|geteilt durch|durch)\s+(?P<n>[\wäöüß,.]+?)(?:\s+(?:bitte|noch|jetzt))*\W*", re.I)


def context(text: str, app: str = "", result: str = "", last: list | None = None) -> dict | None:
    """Bezieht sich der ganze Satz auf das, was gerade war? app: zuletzt benutztes Programm, result: letztes Rechenergebnis, last: letzte Aufträge"""
    if result and (m := _ON.fullmatch(re.sub(r"\bmal (?=(durch|geteilt|plus|minus)\b)", "", text, flags=re.I))):  # „Und jetzt minus fünf“ rechnet weiter
        expr = f"{result} {m['op'].lower().replace('weniger', 'minus')} {m['n']}"
        if got := live_fest.calc(expr):
            return {"do": "calc", "text": got[0]}
    if m := _MEANT.fullmatch(text):
        old = last[-1] if last else None
        do = "close" if isinstance(old, dict) and old["do"] == "close" else "open"
        if got := program(m["b"]):
            return {"do": do, **got}
    return refer(text, app)


# ------------------------------------------------------------------ Verhörte Programmnamen
def klang(word: str) -> str:
    """Kölner Phonetik: gleich klingende Wörter bekommen dieselbe Ziffernfolge („Cloud“, „Klaut“ und „Claude“ → 452)"""
    w = re.sub(r"[^a-z]", "", word.lower().translate(str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "s", "é": "e", "è": "e"})))
    out = ""
    for i, c in enumerate(w):
        a, b = w[i - 1] if i else "", w[i + 1] if i + 1 < len(w) else ""
        if c in "aeijouy":
            d = "0"
        elif c == "b" or (c == "p" and b != "h"):
            d = "1"
        elif c in "dt":
            d = "8" if b and b in "csz" else "2"
        elif c in "fvwp":
            d = "3"
        elif c in "gkq":
            d = "4"
        elif c == "c":
            d = ("4" if b and b in "ahkloqrux" else "8") if not i else "8" if a in "sz" else "4" if b and b in "ahkoqux" else "8"
        elif c == "x":
            d = "8" if a and a in "ckq" else "48"
        else:
            d = {"l": "5", "m": "6", "n": "6", "r": "7", "s": "8", "z": "8"}.get(c, "")
        out += d
    out = re.sub(r"(.)\1+", r"\1", out)
    return out[:1] + out[1:].replace("0", "")


_SOUNDS: dict = {"apps": None, "names": []}


def _sounds() -> list[tuple[str, tuple[str, ...], live_apps.App]]:
    """(Name, wie er klingt, Programm) – einmal ausgerechnet, bis sich die Programmliste ändert"""
    pool = live_apps.apps()
    if _SOUNDS["apps"] is not pool:
        out = []
        for a in pool:
            ws = norm(a.name).split()
            for x in {norm(a.name).replace(" ", ""), *(w for w in ws if len(w) >= 5 and (w == ws[0] or len(live_apps.find(w, strict=True)) == 1))}:
                if len(x) >= 5 and x not in PLAIN:
                    out.append((x, (klang(x), klang("s" + x)) if x.startswith("ch") else (klang(x),), a))  # „Schät“ ist „Chat“, „Krom“ ist „Chrome“
        _SOUNDS.update(apps=pool, names=out)
    return _SOUNDS["names"]


def alike(name: str) -> str:
    """Das installierte Programm, das genauso klingt. Im Zweifel leer. Heißen mehrere so („Dogger“: drei mit „Docker“), kommt dieses Wort zurück, dann fragt Flexano nach."""
    import difflib
    flat = norm(name).replace(" ", "")
    if len(flat) < 4 or norm(name) in PLAIN or not live_apps.supported():
        return ""
    best: dict[str, tuple[float, str, str]] = {}
    mine = klang(flat)
    for x, codes, a in _sounds():
        sound_ = max(1.0 if mine == c else difflib.SequenceMatcher(None, mine, c).ratio() for c in codes)
        if sound_ < 0.85:
            continue
        letters = difflib.SequenceMatcher(None, flat, x).ratio()
        if (sound_ == 1.0 and letters >= 0.5) or letters >= (0.6 if len(flat) > 7 else 0.72):
            best[a.id] = max(best.get(a.id, (0.0, "", "")), (sound_ + letters, a.name, x))
    top = sorted(best.values(), reverse=True)
    near_ = [z for z in top if top[0][0] - z[0] <= 0.1]
    if len(near_) == 1:
        return near_[0][1]
    return near_[0][2].capitalize() if near_ and len({z[2] for z in near_}) == 1 else ""


_SIDE = r"(?:wieder|vielleicht|eventuell|halt|eben|endlich|mal|bitte|jetzt|für mich|für uns|mir|uns|dafür|stattdessen|auch|noch|nochmal|schnell|kurz|einfach|dann|danach|doch|gleich|den|die|das|der|dem|ein|eine|einen|mein|meine|meinen|programm|app)"


def program(name: str) -> dict | None:
    """„dafür Chrome“, „Cloud für mich“ → welches installierte Programm ist gemeint? heard: So klang es, gemeint ist wohl target."""
    name = re.sub(rf"^(?:{_SIDE}\s+)+|(?:\s+{_SIDE})+$", "", name.strip(" ,.!?„“\"'"), flags=re.I)
    if not name or len(name.split()) > 3 or norm(name) in PLAIN or not live_apps.supported():
        return None
    if live_apps.find(name, strict=True):
        return {"target": name}
    if site(name):
        return None
    a = alike(name)
    return {"target": a, "meant": True, "heard": name} if a else None


_PLACE = re.compile(r"(?:(?:leg|schieb|pack|stell|setz|tu|mach|zieh|minimier|maximier|vergrößer|verkleiner)\w* )?(?:mal |bitte |mir )*(?:den |das |die )?(?P<n>\w[\w .-]*?)(?:fenster)?(?: (?:mal|bitte|doch|jetzt))*"
                    r"(?: (?:nach|auf die|an die|in die|zur|auf der) )?\s*(?P<w>links|rechts|linken? seite|rechten? seite|linken? hälfte|rechten? hälfte|ganz groß|groß|größer|klein|kleiner)(?: hin)?", re.I)


def place(part: str) -> dict | None:
    """„Leg Firefox nach links“, „Mach den Editor groß“ → Fenster eines Programms, das es wirklich gibt"""
    m = _PLACE.fullmatch(live_lokal.tidy(part))
    if not m or not (got := program(m["n"])):
        return None
    how = m["w"].lower()
    return {"do": "half_left" if how.startswith("link") else "half_right" if how.startswith("recht") else "min" if how.startswith("klein") else "max", **got}


def start_or_close(part: str) -> dict | None:
    """Öffnen oder schließen mit Beiwerk oder verhörtem Namen"""
    m = re.fullmatch(r"(?:ich )?(?P<v>öffne|starte|schließe|beende|mach)n?\s+(?P<n>.+?)(?:\s+(?P<e>auf|zu))?", live_lokal.tidy(part), re.I)
    if not m or (m["v"].lower() == "mach") != bool(m["e"]):
        return None
    got = program(m["n"])
    return {"do": "close" if m["e"] == "zu" or m["v"].lower() in ("schließe", "beende") else "open", **got} if got else None


# ------------------------------------------------------------------ 2. Sprachmodell
SYSTEM = """Du verstehst, was jemand zu seinem Computer sagt, und übersetzt es in Befehle. Der Satz ist gesprochen: Umgangssprache, Füllwörter und Hörfehler sind normal. Verstehe, was gemeint ist.
Schreibe pro Schritt eine Zeile, nur mit diesen Befehlen:
öffnen: <Programm> – ein Programm starten oder brauchen
schließen: <Programm> / schließen: fenster – Programm oder Fenster zumachen
fenster: groß / fenster: klein / fenster: desktop
suchen: <Begriff> – etwas im Internet suchen
seite: <Webseite> – Webseite besuchen, oder dort suchen: seite: youtube | <Begriff>
eingeben: <Text> – diesen Text tippen
klicken: <Name> – auf einen Knopf oder Link klicken
schalten: an <Name> / schalten: aus <Name> – Einstellung an oder aus
ton: lauter / ton: leiser / ton: aus / ton: an / ton: <Zahl>
licht: heller / licht: dunkler – Helligkeit des Bildschirms
musik: pause / musik: weiter / musik: nächstes / musik: voriges
blättern: runter / hoch / anfang / ende / zurück / vor / neu laden / größer / kleiner / vollbild
tab: neu / zu / nächster / voriger
bearbeiten: speichern / kopieren / einfügen / rückgängig / alles markieren
rechnen: <Aufgabe>
frage – er will etwas wissen, plaudert oder grüßt
heikel – löschen, kaufen, bezahlen, etwas verschicken, installieren, Computer ausschalten
unklar – kein Auftrag an den Computer, zum Beispiel ein Gespräch mit anderen
Programme: {programme}"""

# Beispiele: Daran sieht das Modell, wie Leute reden. Es liest sie nur beim ersten Mal, der Stand wird gespeichert (denken.Brain.learn).
EXAMPLES = """
Alter öffnet Firefox => öffnen: Firefox
Ich brauch mal den Editor => öffnen: Texteditor
Ich will jetzt was tippen => öffnen: Texteditor
Hol mir den Kalender her => öffnen: Kalender
Ich will was zeichnen => öffnen: Zeichnung
Ich möchte eine Tabelle anlegen => öffnen: LibreOffice Calc
Ich muss eine Bewerbung schreiben => öffnen: LibreOffice Writer
Ich will Folien für einen Vortrag machen => öffnen: LibreOffice Impress
Lass mich mal in den Kalender schauen => öffnen: Kalender
Zeig mir meine Dokumente => öffnen: Dateien
Wo finde ich meine Bilder => öffnen: Dateien
Wo kann ich hier Mails lesen => öffnen: Thunderbird
Ich muss mal kurz ins Netz => öffnen: Firefox
Ich möchte was im Internet machen => öffnen: Firefox
Ich will was rechnen => öffnen: Taschenrechner
Das wo man Befehle reinschreibt brauch ich => öffnen: Terminal
Mach mal die Einstellungen vom Computer auf => öffnen: Systemeinstellungen
Ich will ein Lied hören => öffnen: Rhythmbox
Mach das hier zu => schließen: fenster
Das Programm da brauch ich nicht mehr => schließen: fenster
Kannst das jetzt wegmachen das Fenster => schließen: fenster
Den Kalender kannst du wieder zumachen => schließen: Kalender
Schließe Thunderbird => schließen: Thunderbird
Der Editor kann zu => schließen: Texteditor
Mach das Fenster so groß wie es geht => fenster: groß
Leg das Fenster mal kurz ab => fenster: klein
Tu das Fenster mal runter in die Leiste => fenster: klein
Alles weg ich will den Desktop sehen => fenster: desktop
Such mal was für eine Rolle Brad Pitt in Troja spielt => suchen: was für eine Rolle Brad Pitt in Troja spielt
Wie teuer ist ein Fahrrad, guck mal nach => suchen: Wie teuer ist ein Fahrrad
Find mal raus wann Edeka zumacht => suchen: wann Edeka zumacht
Kannst du nachschauen wann der Bus nach Kiel fährt => suchen: wann der Bus nach Kiel fährt
Wie ist das Wetter in Hamburg => suchen: Wetter in Hamburg
Brauch ich morgen einen Regenschirm => suchen: Wetter morgen
Zeig mir das Fernsehprogramm von heute => suchen: Fernsehprogramm heute
Ich brauch ein Hotel in Rom => suchen: Hotel in Rom
Zeig mir Bilder von Elefanten => suchen: Bilder von Elefanten
Was gibt es Neues in der Welt => suchen: Nachrichten
Mach mal Netflix auf => seite: netflix
Mach mal Google an => seite: google
Ich will auf Instagram => seite: instagram
Bring mich zu Google Maps => seite: google maps
Geh auf heise.de => seite: heise.de
Zeig mir Pfannkuchen auf YouTube => seite: youtube | Pfannkuchen
Ich will bei YouTube Hundevideos sehen => seite: youtube | Hundevideos
Such mal bei YouTube Gitarre lernen => seite: youtube | Gitarre lernen
Zeig mir Lampen bei Amazon => seite: amazon | Lampen
Guck auf Ebay nach einem Sofa => seite: ebay | Sofa
Was steht bei Wikipedia über Mozart => seite: wikipedia | Mozart
Schreib da hin Max Mustermann => eingeben: Max Mustermann
Da soll jetzt Hallo Welt stehen => eingeben: Hallo Welt
In die Zeile kommt neun Uhr dreißig => eingeben: neun Uhr dreißig
Gib mal ein wir sehen uns am Montag => eingeben: wir sehen uns am Montag
Schreib viele Grüße und bis bald => eingeben: viele Grüße und bis bald
Trag Anna ein => eingeben: Anna
Mein Name ist Anna, schreib das da rein => eingeben: Anna
Den Knopf mit Weiter da, den nimm mal => klicken: Weiter
Klick auf Bestätigen => klicken: Bestätigen
Drück das wo Fertig draufsteht => klicken: Fertig
Geh da mal auf Mehr anzeigen => klicken: Mehr anzeigen
Wähl den ersten Link => klicken: ersten Link
Mach Bluetooth an => schalten: an Bluetooth
Das Nachtlicht bitte aus => schalten: aus Nachtlicht
Ich hätte gern den Flugmodus => schalten: an Flugmodus
Setz mal den Haken bei AGB => schalten: an AGB
Dreh mal die Musik auf => ton: lauter
Ich versteh kein Wort, das ist so leise => ton: lauter
Boah das dröhnt ja, weniger => ton: leiser
Meine Ohren, mach was => ton: leiser
Ruhe jetzt, kein Ton mehr => ton: aus
Ich will wieder was hören, Ton an => ton: an
Mach die Lautstärke auf vierzig => ton: 40
Ganz laut => ton: 100
Ich kann nichts erkennen, viel zu dunkel => licht: heller
Das blendet total => licht: dunkler
Bildschirm nicht so hell => licht: dunkler
Halt mal das Lied an => musik: pause
Musik wieder an => musik: weiter
Mach mal Play => musik: weiter
Das Lied ist doof, ein anderes => musik: nächstes
Das vorige Lied war besser => musik: voriges
Spiel nochmal das von eben => musik: voriges
Etwas weiter nach unten => blättern: runter
Zeig mir was da drunter steht => blättern: runter
Wieder ein Stück hoch => blättern: hoch
Bring mich ganz an den Anfang der Seite => blättern: anfang
Bis ganz runter zum Schluss => blättern: ende
Ich will zur Seite davor => blättern: zurück
Und wieder vor => blättern: vor
Die Seite hängt, nochmal laden => blättern: neu laden
Ich kann das nicht lesen, zu klein => blättern: größer
Der Text ist riesig, mach kleiner => blättern: kleiner
Das Video auf den ganzen Bildschirm => blättern: vollbild
Ich brauch noch einen Tab => tab: neu
Den Tab brauch ich nicht mehr => tab: zu
Rüber zum anderen Tab => tab: nächster
Einen Tab zurück => tab: voriger
Das muss gespeichert werden => bearbeiten: speichern
Kopiere das => bearbeiten: kopieren
Setz das Kopierte da rein => bearbeiten: einfügen
Ups, das wollte ich nicht, nimm das zurück => bearbeiten: rückgängig
Wähl mal den ganzen Text aus => bearbeiten: alles markieren
Wie viel ist zwanzig durch fünf => rechnen: 20 / 5
Rechne mal dreizehn plus vier => rechnen: 13 + 4
Mach den Editor auf und schreib Hallo Welt => öffnen: Texteditor # eingeben: Hallo Welt
Ein neuer Reiter und dann geh auf Ebay => tab: neu # seite: ebay
Den Tab zu und dann einen anderen auf => tab: zu # tab: neu
Öffne den Kalender und mach ihn ganz groß => öffnen: Kalender # fenster: groß
Such nach Schuhen und geh dann runter => suchen: Schuhen # blättern: runter
Öffne die Dateien und Thunderbird => öffnen: Dateien # öffnen: Thunderbird
Mach Chrome auf und such da nach Lampen => öffnen: Google Chrome # suchen: Lampen
Öffne den Rechner und rechne vier mal neun => öffnen: Taschenrechner # rechnen: 4 * 9
Alles auswählen und dann kopieren => bearbeiten: alles markieren # bearbeiten: kopieren
Wie hoch ist der Eiffelturm => frage
Hallo na wie geht's => frage
Erklär mir mal Strom => frage
Du bist lustig => frage
Danke => frage
Vielen Dank, super gemacht => frage
Was soll ich heute kochen => frage
Erzähl mir was => frage
Kennst du ein Gedicht => frage
Hast du eine Idee für einen Film heute => frage
Heute ist mir so öde => frage
Was heißt Hund auf Englisch => frage
Lösch den ganzen Ordner => heikel
Kauf mir die Lampe => heikel
Bestell mal neue Schuhe => heikel
Schick Papa eine Nachricht dass ich da bin => heikel
Sag Papa Bescheid dass ich später komme => heikel
Mach den Laptop aus => heikel
Starte den Computer neu => heikel
Lade mir mal Word runter und installier das => heikel
Meine Oma kommt heute zum Essen => unklar
Hast du die Wäsche schon aufgehängt Schatz => unklar
Und dann hat er einfach aufgelegt => unklar
Der Editor von der Zeitung hat angerufen => unklar
Meine Schwester schreibt heute eine Prüfung => unklar
Die Katze sitzt vor der Tür => unklar
Ich hab dich vorhin gesucht, wo warst du => unklar
Reich mir mal die Butter => unklar
Gib mir mal deine Jacke => unklar
Ich geh gleich noch einkaufen => unklar
Hm => unklar
"""
HEADS = {"öffnen": "t", "schließen": "t", "fenster": '("groß"|"klein"|"desktop")', "suchen": "t", "seite": "t", "eingeben": "t", "klicken": "t", "schalten": '("an "|"aus ") t',
         "ton": '("lauter"|"leiser"|"aus"|"an"|[0-9]{1,3})', "licht": '("heller"|"dunkler")', "musik": '("pause"|"weiter"|"nächstes"|"voriges")',
         "blättern": '("runter"|"hoch"|"anfang"|"ende"|"zurück"|"vor"|"neu laden"|"größer"|"kleiner"|"vollbild")', "tab": '("neu"|"zu"|"nächster"|"voriger")',
         "bearbeiten": '("speichern"|"kopieren"|"einfügen"|"rückgängig"|"alles markieren")', "rechnen": "t"}


def examples() -> list[tuple[str, str]]:
    return [(a.strip(), b.strip().replace(" # ", "\n")) for a, b in (z.split("=>") for z in EXAMPLES.strip().split("\n"))]


def grammar(without: set[str] = frozenset()) -> str:
    alone = [f'"{w}"' for w in ("frage", "heikel", "unklar") if w not in without]
    steps = " | ".join(f'"{h}: " {rest}' for h, rest in HEADS.items() if h not in without)
    return f'root ::= only | step ("\\n" step){{0,3}}\nonly ::= {" | ".join(alone)}\nstep ::= {steps}\nt ::= [^\\n]{{1,160}}\n'


def lesson() -> list[dict]:
    """Der feste Anfang jeder Anfrage: Anweisung, Programme aus dem Startmenü und Beispiele"""
    progs = ", ".join(sorted({a.name for a in live_apps.apps() if len(a.name) < 26})) if live_apps.supported() else ""
    return [{"role": "system", "content": SYSTEM.format(programme=progs)}] + [m for q, a in examples() for m in ({"role": "user", "content": q}, {"role": "assistant", "content": a})]


# ------------------------------------------------------------------ 3. Gegencheck
WHY = {"ton": r"laut|leis|\bton|hör|versteh|stumm|musik|still|ruhe|sound|lärm|dröhn|ohren|krach|prozent", "licht": r"hell|dunk|licht|blend|bildschirm|display|seh|erkenn|augen|grell",
       "musik": r"lied|musik|song|video|film|play|paus|spiel|titel|stück|track|hör|anhalt", "tab": r"\btabs?\b|reiter", "fenster": r"fenster|groß|größ|klein|desktop|schreibtisch|maximier|minimier|bildschirm|weg|programm",
       "schließen": r"\bzu\b|\bzumach|schließ|\bbeend|\bweg\b|\bwegmach|nicht mehr|\baus\b|fertig mit", "klicken": r"klick|drück|knopf|taste|\blink|wähl|\bnimm|\bgeh\b|\btipp|button|wo .* steht|betätig|bestätig|öffne|haken|akzeptier",
       "eingeben": r"schreib|tipp|gib|geb|trag|ein\b|rein|hin|steh|feld|text|soll|komm|zeile", "rechnen": r"\d|rechn|plus|minus|mal|durch|geteilt|und|wie ?viel|prozent",
       "schalten": r"\ban\b|\baus\b|\bein\b|schalt|aktivier|haken|modus|anmach|ausmach|rein|will|möchte|gern|weg|häkchen", "suchen": r"", "seite": r"", "öffnen": r"",
       "bearbeiten": r"speicher|sicher|kopier|einf|füg|rückgängig|zurück|markier|auswähl|aus\b|alles|falsch|weg|setz|nicht|merk|behalt",
       "blättern": r"unten|runter|hoch|oben|rauf|weiter|zurück|vor|lad|aktualis|neu|groß|größ|klein|schrift|les|zoom|vollbild|seite|anfang|ende|schluss|tiefer|höher|scroll|blätter|bildschirm|drunter|drüber"}


def _said(text: str, used: str, share: float = 1.0) -> bool:
    """Kommen diese Wörter vom Nutzer? (kleine Unterschiede in der Endung zählen nicht)"""
    said, use = _words(text), _words(used)
    hit = [any(u == s or u.isdigit() or (len(u) > 3 and len(s) > 3 and (u[:max(4, len(u) - 2)] == s[:max(4, len(u) - 2)] or u in s or (s in u and len(s) >= len(u) - 2))) for s in said) for u in use]
    return bool(use) and sum(hit) >= share * len(use)


def exact(text: str, used: str) -> str:
    """Die Stelle im Originalsatz, damit Schreibweise und Satzzeichen des Nutzers bleiben"""
    want, spots = _words(used), [(m.group().lower(), m.start(), m.end()) for m in re.finditer(r"[\wäöüß]+", text)]
    for i in range(len(spots) - len(want) + 1):
        if want and [s[0] for s in spots[i:i + len(want)]] == want:
            return text[spots[i][1]:spots[i + len(want) - 1][2]]
    return used


def site(name: str) -> str:
    n = norm(name)
    return live_lokal.SITES.get(n) or (name.strip().lower() if re.fullmatch(r"(www\.)?[\w-]+(\.[a-z]{2,})+(/\S*)?", name.strip(), re.I) else "")


RADIO = re.compile(r"bluetooth|wlan|wifi|flugmodus|hotspot|nachtlicht|modus", re.I)
PLAIN = set("fenster bildschirm tastatur programm system computer schrift schriften drucker netzwerk gesten themen effekte benutzer sprache sprachen farben leiste".split())  # heißen auch Programme, meint im Satz aber meist die Sache
ON_SITE = re.compile(r"\s*\b(?:auf|bei|in|von)\s+(youtube|wikipedia|amazon|ebay|github|google maps)\b\s*", re.I)


def _search(about: str, where: str = "") -> dict:
    m = ON_SITE.search(about)
    if m and not where:
        where, about = m.group(1), ON_SITE.sub(" ", about).strip()
    url = live_lokal.place(norm(where), about) if where and about else ""
    return {"do": "web", "text": url, "target": about, "say": about} if url else {"do": "search", "text": about, "target": about, "net": True}


def sound(line: str, text: str) -> dict | None:
    """Eine Zeile des Modells → Wunsch, oder None: ergibt sich nicht aus dem Gesagten."""
    head, _, rest = line.partition(":")
    head, rest = head.strip(), rest.strip(" „“\"'")
    low = rest.lower()
    if WHY.get(head) and not re.search(WHY[head], text, re.I):
        return None
    if head in ("öffnen", "schließen", "seite", "klicken", "schalten", "eingeben", "suchen") and not re.search(r"\w", rest):
        return None
    if head == "schalten":
        on, _, name = rest.partition(" ")
        if site(name):
            return {"do": "web", "text": site(name), "target": name}
        if re.fullmatch(r"(der |den |die )?(ton|sound|lautstärke)", name, re.I):
            return {"do": "volume", "mute": on == "aus"}
        if on == "an" and live_apps.supported() and not RADIO.search(name) and (norm(name) in live_apps.ALIAS or any(norm(name) in (norm(n), norm(n).split(" ")[0]) for a in live_apps.find(name, strict=True) for n in a.names if len(norm(name)) > 5)) and live_apps.find(name, strict=True):
            return {"do": "open", "target": name}
        return {"do": "toggle", "target": name, "on": on == "an"} if _said(text, name) else None
    if head == "öffnen":
        if site(rest) and not (live_apps.supported() and any(norm(rest) == norm(n) for a in live_apps.apps() for n in a.names)):
            return {"do": "web", "text": site(rest), "target": rest}
        hits = live_apps.find(rest, strict=True) if live_apps.supported() else []
        if not hits and _said(text, rest) and (got := program(rest)):
            return {"do": "open", **got}
        if re.search(r"\b(erste|zweite|dritte|letzte|oberste)[nrs]?\b", text, re.I) and not any(_said(text, n) for n in _names(rest)):
            return None  # „Such … und öffne den ersten“ meint ein Ergebnis, kein Programm
        if norm(rest) in live_apps.ALIAS and re.search(rf"\b{re.escape(low)}\s+(von|vom|an|für|aus|über|mit)\b", text, re.I):
            return None  # „Öffne den Brief von Mama“ meint diesen Brief, nicht das Schreibprogramm
        named = {a.id for a in live_apps.apps() if any(n in _words(text) for x in a.names for n in {norm(x), norm(x).split(" ")[0]} if len(n) > 5 and n not in PLAIN)} if hits else set()
        if named and not named & {a.id for a in hits}:
            return None  # Er hat ein Programm genannt, und das Modell will ein anderes
        if len(_words(text)) < 4 and not any(_said(text, n) for n in _names(rest)):
            return None  # Aus ein, zwei Wörtern lässt sich kein anderes Programm erschließen
        return {"do": "open", "target": rest, "meant": True} if hits else None
    if head == "schließen":
        if low == "tab" or re.search(r"\btab\b", text, re.I):
            return dict(_KEY["tab zu"])
        if low in ("fenster", "programm", "das", "app"):
            rest_ = [w for w in _words(text) if w not in GLUE and not re.fullmatch(r"schließ\w*|zumachen|beende\w*|weg\w*|nicht|mehr|programm|fenster|app|anwendung|sache|ding|fertig|damit|brauch\w*|kann\w*|tu\w*", w) and not (w in COMMENT and w not in NOT)]
            if not rest_:
                return {"do": "close", "target": ""}
            name = next((w for w in rest_ if live_apps.supported() and live_apps.find(w, strict=True)), "")  # nennt er ein Programm, ist das gemeint. Sonst lieber nichts schließen
            return {"do": "close", "target": name} if name else None
        if _said(text, rest) and (got := program(rest)) and got.get("heard"):
            return {"do": "close", **got}
        return {"do": "close", "target": rest} if live_apps.supported() and live_apps.find(rest, strict=True) and any(_said(text, n) for n in _names(rest)) else None
    if head == "fenster":
        return {"do": {"groß": "max", "klein": "min", "desktop": "desktop"}[low]}
    if head == "suchen":
        if low in ("internet", "netz", "web", "im internet"):
            return {"do": "open", "target": "Browser", "meant": True}
        if re.search(r"\bmeine?n?\b (fotos|bilder|dateien|dokumente|ordner|downloads|videos)\b", text, re.I) and live_apps.supported() and live_apps.find("Dateien", strict=True):
            return {"do": "open", "target": "Dateien", "meant": True}  # Eigenes liegt auf dem PC, nicht im Internet
        if _said(text, rest, 0.6) or low in ("nachrichten", "wetter"):
            return _search(exact(text, rest))
        return None
    if head == "seite":
        name, _, about = (x.strip() for x in rest.partition("|"))
        if norm(name) in ("internet", "netz", "web"):
            return {"do": "open", "target": "Browser", "meant": True}
        if not _said(text, name):
            return None
        if about:
            return _search(exact(text, about), name) if _said(text, about, 0.6) else None
        url = site(name)
        return {"do": "web", "text": url, "target": name} if url else {"do": "search", "text": name, "target": name, "net": True}
    if head == "eingeben":
        return {"do": "input", "text": exact(text, rest), "target": rest} if _said(text, rest) else None
    if head == "klicken":
        for k, pat in (("rückgängig", r"rückgängig"), ("kopieren", r"kopier\w*"), ("einfügen", r"einfügen")):
            if re.fullmatch(pat, low) and not re.search(r"klick|knopf|drück", text, re.I):
                return dict(_KEY[k])
        return {"do": "click", "target": rest} if _said(text, rest) else None
    if head == "ton":
        if low in ("lauter", "leiser") and re.search(r"\b(ist|sind|so|zu|sehr|voll|total|echt)\b", text, re.I) and (bool(re.search(r"\bleise\b", text, re.I)) != bool(re.search(r"\blaut\b", text, re.I))):  # „Oh Mann ist das leise“ will es lauter
            low = "lauter" if re.search(r"\bleise\b", text, re.I) else "leiser"
        return {"do": "volume", **({"set": min(100, int(low))} if low.isdigit() else {"lauter": {"step": 10}, "leiser": {"step": -10}, "aus": {"mute": True}, "an": {"mute": False}}[low])}
    if head == "licht":
        return {"do": "light", "step": 15 if low == "heller" else -15}
    if head == "musik":
        return {"do": "media", "act": {"pause": "pause", "weiter": "play", "nächstes": "next", "voriges": "prev"}[low]}
    if head == "blättern":
        return {"do": "scroll", "amount": 5 if low == "runter" else -5} if low in ("runter", "hoch") else dict(_KEY[low])
    if head == "tab":
        return dict(_KEY[f"tab {low}"])
    if head == "bearbeiten":
        if low == "alles markieren" and not re.search(r"alles|ganze|gesamt|markier|auswähl", text, re.I):
            return None
        return dict(_KEY[low])
    if head == "rechnen":
        if sum_ := live_fest.find_calc(text):  # nie die Zahlen des Modells: Es machte aus „siebenunddreißig“ 73
            return {"do": "calc", "text": sum_}
        if re.search(r"\d|zig\b|ßig\b|hundert|tausend", text, re.I):
            return None
        return {"do": "open", "target": "Taschenrechner", "meant": True} if live_apps.supported() and live_apps.find("Taschenrechner", strict=True) else None  # „Ich muss was ausrechnen“
    return None


def _names(name: str) -> list[str]:
    """So kann der Nutzer dieses Programm genannt haben"""
    hits = live_apps.find(name, strict=True)
    own = {name, *(n for a in hits for n in a.names)}
    return [*own, *(k for k, v in live_apps.ALIAS.items() if any(norm(x) in map(norm, own) for x in v))]


TO_OTHERS = re.compile(r"\W*(schatz|schatzi|liebling|mama|mami|papa|oma|opa|kinder|leute)\b", re.I)  # da ist jemand anderes gemeint
# Damit macht Flexano nie etwas auf Zuruf, egal was das Sprachmodell daraus liest
HANDSOFF = re.compile(r"\b(bestell(e|en|t)?|kauf(e|en|t)?|überweis(e|en|t)?|bezahl(e|en|t)?|installier(e|en|t)?|deinstallier(e|en|t)?|lösch(e|en|t)?|formatier(e|en|t)?|verschick(e|en|t)?|abschicken|absenden|(schick|send)(e|en|t)?\b.*\ban \w+|kündig(e|en|t)?|anrufen)\b|\bruf\w* .*\ban\b"
                      r"|\b(fahr|schalt|mach|starte)\w*\b.*\b(computer|laptop|rechner|pc|kiste|system)\b.*\b(aus|runter|herunter|neu)\b|\b(computer|laptop|rechner|pc)\b.*\b(ausschalten|ausmachen|herunterfahren|runterfahren|neustarten|neu starten)\b", re.I)


# Nur dann glaubt Flexano dem Sprachmodell, dass es um etwas Heikles geht. Sonst hält es „Mach das Ding da weg“ für Löschen.
TOUCHY = re.compile(r"lösch|entfern|kauf|bestell|schick|\bsend|\binstall|install|überweis|zahl|\bbuch|kündig|\bruf|anruf|telefonier|nachricht|bescheid|\bmail|ausschalt|runter|\baus\b|neu ?start|starte .*neu|\babo|spend|für immer|papierkorb|wegwerf|leer|format|lad\w*|druck|poste|teil", re.I)


def joined(jobs: list) -> list:
    """„Geh auf Amazon und such Kopfhörer“: dort suchen. Dasselbe zweimal hintereinander zählt einmal."""
    out: list = []
    for j in jobs:
        old = out[-1] if out and isinstance(out[-1], dict) else None
        if old and isinstance(j, dict) and old["do"] == "web" and j["do"] in ("search", "input") and (url := live_lokal.place(norm(str(old.get("target"))), j["text"])):
            out[-1] = {"do": "web", "text": url, "target": j["text"], "say": j["text"]}
        elif j != old:
            out.append(j)
    return out


def tell(jobs: list, _t=lambda s, **k: s.format(**k)) -> str:
    """Kurz in Worten, was gleich passiert. _t: Übersetzer für den Nutzer; der Kopf bekommt es auf Deutsch."""
    named = {v["keys"]: k for k, v in _KEY.items()}
    out = []
    for j in jobs:
        if isinstance(j, str):
            out.append(j)
            continue
        do, what, up = j["do"], str(j.get("target") or j.get("text") or ""), j.get("step", 0) > 0
        if do == "offen":
            continue
        out.append({
            "open": lambda: _t("{was} öffnen", was=what), "close": lambda: _t("{was} schließen", was=what or _t("Fenster")),
            "dictate": lambda: _t("mitschreiben"), "max": lambda: _t("Fenster groß machen"), "min": lambda: _t("Fenster ablegen"), "desktop": lambda: _t("Schreibtisch zeigen"),
            "half_left": lambda: _t("{was} nach links legen", was=what or _t("Fenster")), "half_right": lambda: _t("{was} nach rechts legen", was=what or _t("Fenster")),
            "web": lambda: _t("im Internet: {was}", was=what), "search": lambda: _t("suchen: {was}", was=what),
            "task": lambda: what, "input": lambda: _t("eintippen: {was}", was=what), "field": lambda: _t("eintippen: {was}", was=str(j.get("text"))),
            "click": lambda: _t("auf „{was}“ klicken", was=what), "show": lambda: _t("„{was}“ zeigen", was=what),
            "toggle": lambda: _t("„{was}“ anschalten", was=what) if j.get("on") else _t("„{was}“ ausschalten", was=what),
            "key": lambda: named.get(j.get("keys"), "").replace("tab ", "Tab "), "calc": lambda: _t("rechnen: {was}", was=what),
            "scroll": lambda: _t("runter") if j.get("amount", 0) > 0 else _t("hoch"),
            "media": lambda: {"play": _t("abspielen"), "pause": _t("anhalten"), "next": _t("nächster Titel"), "prev": _t("voriger Titel")}.get(j.get("act"), ""),
            "light": lambda: _t("Helligkeit {n} %", n=j["set"]) if "set" in j else _t("heller") if up else _t("dunkler"),
            "volume": lambda: (_t("Lautstärke {n} %", n=j["set"]) if "set" in j else (_t("Ton aus") if j["mute"] else _t("Ton an")) if "mute" in j else _t("lauter") if up else _t("leiser")),
        }.get(do, lambda: what)())
    return _t(", dann ").join(x for x in out if x)


async def think(text: str) -> tuple[str, list[dict]]:
    """Der ganze Satz ans Sprachmodell → („tun“, Wünsche), („frage“, []), („heikel“, []) oder („unklar“, [])"""
    text = text.strip().rstrip(".!?… ")  # ein Punkt am Ende bringt das Modell durcheinander
    if TO_OTHERS.match(text) or FOREIGN.search(text):
        return "unklar", []
    if HANDSOFF.search(text) and not LOOKUP.search(text) and not re.search(r"klick|drück|knopf", text, re.I):
        return "heikel", []
    out: set[str] = set()
    for _ in range(2):
        lines = [z for z in (await denken.BRAIN.plan(lesson(), text[:300], grammar(out))).strip().split("\n") if z.strip()]
        if not lines:
            break
        if lines[0] in ("frage", "heikel", "unklar"):
            return ("unklar" if lines[0] == "heikel" and not TOUCHY.search(text) else lines[0]), []
        got = [sound(z, text) for z in lines]
        if all(got):
            return "tun", joined(got)
        if (bad := lines[got.index(None)].partition(":")[0]) == "öffnen" and re.search(r"installier|herunterlad|lad\w* .*runter", text, re.I):
            return "heikel", []
        out.add(bad)
    return "unklar", []


# ------------------------------------------------------------------ alles zusammen
LOOKUP = re.compile(r"\b(such|google|googel|guck|schau|sieh|find)\w*\b.*\b(das|mal|nach|raus|heraus|netz|internet|web|google)\b|\b(googeln|googlen|nachschauen|nachgucken|nachsehen|raussuchen|heraussuchen|rausfinden|herausfinden)\b|\b(im|ins) (internet|netz)\b", re.I)
FRESH = re.compile(r"\bwetter|regnet|regen|\bnachrichten|öffnungszeit|geöffnet|\bkostet|\bpreis|(hat|haben|macht|machen) .*\b(auf|offen|zu)\b|\b(fährt|fliegt) .*\b(nach|von)\b|aktuell|gewonnen|spielstand|\bnächste[rn]? (zug|bus)", re.I)
HANDS = re.compile(r"\b(öffne|mach|zeig|klick|schreib|geh|starte|spiel|schließ|tipp|stell|schalt|hol|bring)\w*\b", re.I)


def chatty(text: str) -> bool:
    """Sicher nur eine Frage oder Plauderei? Alles andere sieht sich das Sprachmodell an."""
    return denken.is_talk(text) and not LOOKUP.search(text) and not FRESH.search(text) and not re.match(r"\W*(wo|womit|hast du)\b", text, re.I)


_VERB = re.compile(r"(find|klick|drück|doppelklick|rechtsklick|gib|tipp|schreib|such|google|googel|trag|recherchier|lösch|entfern|druck|teil|bearbeit|schick|sende|send|wähl)", re.I)


def sure(part: str) -> dict | None:
    """Ein Satzteil, den die Muster eindeutig verstehen"""
    if got := quick(part) or close(part):
        return got
    t = live_lokal.tidy(part)
    if got := quick(t) or close(t):
        return got
    w = live_lokal.wish(t)
    if not w or (w["do"] == "toggle" and HANDSOFF.search(part)):
        return None
    first = next((x for x in part.split() if x.strip(",.").lower() not in GLUE), "")
    if w["do"] == "web":
        return w
    if w["do"] == "toggle":
        return w if not (site(str(w["target"])) or re.search(r"\bwieder\b|musik|video", str(w["target"]), re.I) or (live_apps.supported() and live_apps.find(str(w["target"]), strict=True))) else None
    if w["do"] == "show":
        return None  # „Wo ist Speichern?“ meint einen Knopf, „Wo ist der nächste Bäcker?“ nicht: Das unterscheidet das Sprachmodell
    if w["do"] not in ("right", "double") and (not _VERB.match(first.strip(",.")) or re.match(r"\w+t$", first.strip(",."))):  # „Mein Bruder schreibt morgen …“ ist kein Diktat
        return None
    if re.search(r"^schreibe? \w+ dass\b|^(schick|send)\w* .*\ban \w+", t, re.I):  # eine Nachricht an jemanden, kein Diktat
        return None
    return w


_OTHERS = re.compile(r"\b(schreib|such|tipp|klick|lösch|schick|öffn|schließ|zeig|mach|geh|spiel)e?t\b", re.I)


def aside(text: str) -> bool:
    """„Mein Bruder schreibt morgen …“: Da erzählt jemand von anderen, das ist kein Auftrag (höchstens ein verhörtes „öffne“ vor einem Programm)."""
    m = _OTHERS.search(text)
    return bool(m) and any(w not in GLUE for w in _words(text[:m.start()]))


def smooth(text: str) -> str:
    """Die Spracherkennung setzt Kommas („Finde raus, wie groß …“), der Befehl geht aber weiter. Und „im Internet schauen, was …“ heißt suchen."""
    if re.match(r"\W*(schreib|tipp|gib|trag)", text, re.I):
        return text  # Diktiertes behält seine Kommas
    if m := re.fullmatch(r"\W*(?:(?:es |das )?(?:wäre?|wär's)\b[\w ]{0,20}|ich (?:will|möchte|hätte gerne?|würde mich freuen)),? (?:wenn|dass) du (?:mir |uns |mal |bitte |kurz )*(.+?) (aufmachst|öffnest|startest|anmachst|zumachst|schließt|beendest)\W*", text, re.I):
        return f"{'schließe' if m[2].lower() in ('zumachst', 'schließt', 'beendest') else 'öffne'} {m[1]}"
    t = re.sub(r",\s+(?=(wie|was|wer|wen|wem|wo|wann|warum|wieso|welche\w*|ob|dass)\b)", " ", text)
    m = re.fullmatch(r"\W*(?:kannst|könntest|würdest) du (?:mal |bitte |kurz |mir )*(?:im|in|bei) (?:internet|netz|web|google) (?:mal )?(?:schauen|gucken|nachschauen|nachgucken|nachsehen|suchen|rausfinden) (.+)", t, re.I)
    return f"such im internet nach {m.group(1)}" if m else t


def _topic(job, fixed, app: str) -> str:
    """Worum es nach diesem Schritt geht: „Öffne den Rechner, … und schließ ihn wieder“"""
    if isinstance(job, str):
        return next((str(a["app"]) for a in reversed(fixed(job) or []) if a["a"] == "open"), app)
    return str(job["target"]) if job["do"] in ("open", "close") and job.get("target") else app


def piece(part: str, fixed, odd: bool = False, app: str = "") -> dict | str | None:
    """Ein Satzteil ohne Sprachmodell"""
    if got := refer(part, app) or quick(part) or close(part):
        return got
    if not HANDSOFF.search(part) and (steps := fixed(part)):
        return part if not odd or steps[0]["a"] == "open" else None
    return None if odd else sure(part) or start_or_close(part) or place(part)


def patterns(text: str, fixed, app: str = "", result: str = "", last: list | None = None) -> list | None:
    """Ohne Sprachmodell: jeder Teil des Satzes muss eindeutig sein. fixed(teil) → Schritte fester Befehle oder None"""
    text = smooth(text)
    if got := context(text, app, result, last):
        return [got]
    if got := quick(text) or close(text) or near(text):
        return [got]
    jobs: list = []
    odd = aside(text) or bool(re.search(r"\b(ein|einen|der|den|paar|gute[nr]?) tipps?\b", text, re.I))
    for part in live_lokal.split(live_lokal.tidy(text)):
        if comment(part) and not quick(part):
            if jobs and NOT & set(_words(part)):
                return None  # „Öffne Firefox, nein, doch nicht“
            continue
        if not (got := piece(part, fixed, odd, app)):
            return None
        jobs.append(got)
        app = _topic(got, fixed, app)
    return joined(jobs) or None


HARMLESS = {"open", "close", "volume", "light", "media", "scroll", "max", "min", "half_left", "half_right", "dictate", "desktop", "calc", "search", "web"}


async def mixed(text: str, fixed, app: str = "") -> tuple[str, list] | None:
    """Ein Teil des Satzes ist klar, ein anderer nicht: Den unklaren liest das Sprachmodell für sich. Bleibt er unklar, macht Flexano das Klare davor
    und fragt nach dem Rest – aber nur, wenn das Klare harmlos ist. None: Der Satz gehört als Ganzes gelesen."""
    if HANDSOFF.search(text) or TO_OTHERS.match(text) or FOREIGN.search(text) or aside(text) or re.match(r"\W*(schreib|tipp|gib|trag)", live_lokal.tidy(text), re.I):
        return None
    parts = [p for p in live_lokal.split(live_lokal.tidy(text)) if not comment(p)]
    if not 2 <= len(parts) <= 5 or any(NOT & set(_words(p)) for p in parts):
        return None
    clear = []
    for p in parts:
        clear.append(got := piece(p, fixed, False, app))
        app = _topic(got, fixed, app) if got else app
    if not any(clear) or any(norm(_topic(g, fixed, "")) in PLAIN for g in clear if g):
        return None  # „Öffne bitte das Fenster, hier ist es stickig“
    jobs: list = []
    for i, (p, got) in enumerate(zip(parts, clear)):
        if got:
            jobs.append(got)
            continue
        kind, more = await think(p)
        if kind == "heikel":
            return kind, []
        if kind == "tun":
            jobs += more
            continue
        if not i or not all(isinstance(j, dict) and j["do"] in HARMLESS or isinstance(j, str) and all(a["a"] in ("open", "say", "scroll") for a in fixed(j) or [{"a": ""}]) for j in jobs):
            return None
        return "tun", [*joined(jobs), {"do": "offen", "text": p}]
    return "tun", joined(jobs)


# Es geht um Flexano selbst. Darauf antwortet live.Live._about_me() mit dem, was wirklich war – das kleine Modell erfindet da etwas.
DONE = re.compile(r"\bwas (hast|machst|tust) du\b.*\b(gemacht|getan|gerade|eben|da)\b", re.I)
BLAME = re.compile(r"\bdu (verstehst|kapierst|checkst|hörst|raffst) (mich |es |das |mir )?(\w+ )?(nicht|nie|nix|nichts|kein\w*)\b|\b(verstehst|kapierst|checkst|raffst) du (mich |es |das )?(\w+ )?(nicht|nie|nix|nichts)\b|\bdu bist (\w+ ){0,3}(dumm|doof|blöd|dämlich|unfähig|schlecht)\b"
                   r"|\b(warum|wieso|weshalb) (machst|hast|tust|öffnest|verstehst) du\b.*\b(nicht|nichts|nix)\b|\bdas (ist|war) (\w+ ){0,2}(dumm|doof|blöd|dämlich|falsch|mist|quatsch)\b", re.I)


async def understand(text: str, fixed, last: list | None = None, app: str = "", result: str = "") -> tuple[str, list]:
    """Was will der Nutzer? last, app, result: worum es zuletzt ging (siehe context). („tun“, Aufträge), der letzte kann {"do": "offen"} sein: nicht verstanden · („frage“, []) · („heikel“, []) · („unklar“, []) · ("", []): kein Sprachmodell da, dann gelten nur die Muster."""
    text = smooth(text)
    if last and AGAIN.match(text) and all(isinstance(j, dict) and j["do"] in REPEAT for j in last):
        return "tun", [dict(j) for j in last]
    if got := context(text, app, result, last):
        return "tun", [got]
    if DONE.search(text) or (BLAME.search(text) and not patterns(text, fixed, app)):
        return "frage", []
    ask = denken.ready() and live_lokal.on()
    if not (jobs := patterns(text, fixed, app)) or (denken.is_talk(text) and not live_fest.parse(text) and not re.match(r"\W*(wo|zeig)\b", text, re.I)):
        if chatty(text):
            return "frage", []
        if not ask:
            return "", []
        if mix := await mixed(text, fixed, app):
            return mix
        kind, got = await think(text)
        if re.match(r"\W*(wo|zeig)\b", text, re.I) and (kind in ("frage", "unklar") or kind == "tun" and got[0]["do"] == "click") and (w := live_lokal.wish(live_lokal.tidy(text))) and w["do"] == "show" and not IT & set(_words(str(w["target"]))):
            return "tun", [w]  # erst auf dem Bildschirm nachsehen. Gibt es das dort nicht, wird die Frage beantwortet
        if kind == "unklar" and (w := live_lokal.wish(t := live_lokal.tidy(text))) and w["do"] in ("click", "toggle", "show") and live_lokal.START.match(t) and not aside(text) and not re.match(r"\W*(wir|er|sie|der|die|das|ihr|mein\w*)\b", text, re.I) and not IT & set(_words(str(w["target"]))) and len(t.split()) <= 5 and not re.search(r"\bund\b", t):
            return "tun", [w]  # „Geh auf Einstellungen“: Vielleicht heißt hier ein Knopf so. Gibt es ihn nicht, sagt Flexano das
        return kind, got
    return "tun", jobs
