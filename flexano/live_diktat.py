"""Live-Steuerung: Diktat. „Schreib mit“ – und alles, was der Nutzer sagt, steht wörtlich dort, wo der Cursor ist, bis er „Diktat Ende“ sagt.

Dabei denkt keine KI mit, und der Text verlässt den PC nicht. „Neue Zeile“, „Neuer Absatz“ und „Streich das“ gehen zwischendurch, gesprochene Satzzeichen auch.
Für jedes Stück gelten dieselben Schutzregeln wie beim Tippen sonst: nichts in Passwort-Felder, in ein Terminal nur mit Erlaubnis."""
from __future__ import annotations

import asyncio
import re
import time

from . import live
from .i18n import t as _t
from .speech import ghost

STILLE = 600  # so lange (Sekunden) wartet er auf den nächsten Satz
_SATZ = r"(?:^|[.,;:!?–-])\s*(?:und |so |okay |ok )?"  # am Anfang oder nach einem Satzzeichen: „Er hat das Diktat fertig“ ist Text
ENDE = re.compile(r"(?:^|[\s.,;:!?–-])(?:ende )?diktat\W*(?:ende|beenden)\W*$|" + _SATZ + r"(?:(?:das )?diktat\W*(?:aus|ausmachen|ausschalten|stopp?|fertig|vorbei|schluss)|ende (?:des |vom )?diktats?|"
                  r"beende (?:mal )?(?:das )?diktat|(?:hör|hört) (?:jetzt |bitte |mal )*auf (?:mitzuschreiben|zu schreiben|mit(?: dem)? (?:diktat|diktieren|mitschreiben|schreiben))|"
                  r"schreib (?:jetzt |bitte )?nicht mehr mit|(?:ich bin )?fertig mit (?:dem )?(?:diktat|diktieren)|"
                  r"(?:and |then )?(?:please )?(?:(?:end|stop|finish) (?:the )?dictation|dictation (?:end|off|over|stop|finished|done)|stop (?:dictating|writing (?:this |that |it )?down)|(?:i['’]?m )?done dictating))\W*$", re.I)
WEG = re.compile(r"^\W*(?:streich|lösch|nimm|mach)\w* (?:bitte |mal )*(?:das|den satz|das letzte|den letzten satz)(?: bitte| mal| wieder| nochmal)*(?: weg| raus| zurück)?\W*$|^\W*(?:das|das letzte|den letzten satz) (?:wieder )?(?:weg|streichen|löschen|raus)\W*$|"
                 r"^\W*(?:delete|remove|scratch|undo|strike) (?:that|the last (?:sentence|one|part))(?: again| please)*\W*$", re.I)
ZEICHEN = {"komma": ",", "punkt": ".", "fragezeichen": "?", "ausrufezeichen": "!", "ausrufungszeichen": "!", "doppelpunkt": ":", "strichpunkt": ";", "semikolon": ";",
           "comma": ",", "period": ".", "full stop": ".", "question mark": "?", "exclamation mark": "!", "exclamation point": "!", "semicolon": ";"}
MITTENDRIN = re.compile(r"[ \t,.;:!?]*\b(" + "|".join(k for k in ZEICHEN if k not in ("punkt", "period")) + r")\b[ \t,.;:!?]*", re.I)  # „Punkt“ ist mitten im Satz meist ein Wort
UMBRUCH = re.compile(r"[ \t]*,?[ \t]*\b(neue zeile|nächste zeile|neuer absatz|nächster absatz|"
                     r"(?<!\ba )(?<!\bthe )(?<!\bthis )(?<!\bour )(?<!\bmy )new (?:line|paragraph))\b[ \t,.;:!?]*", re.I)  # „a new line of shoes“ ist Text


def schrift(text: str) -> str:
    """Gesprochenes so, wie es dastehen soll: „Hallo Anna Komma neue Zeile wie geht es dir Fragezeichen“ → „Hallo Anna,⏎wie geht es dir?“"""
    text = text.strip()
    if (allein := re.sub(r"[^\w ]+", "", text).strip().lower()) in ZEICHEN:
        return ZEICHEN[allein]
    if re.fullmatch(r"\W*absatz\W*", text, re.I):
        return "\n\n"
    text = UMBRUCH.sub(lambda m: "\n\n" if re.search("absatz|paragraph", m[1], re.I) else "\n", text)
    text = MITTENDRIN.sub(lambda m: ZEICHEN[m[1].lower()] + " ", text)
    return re.sub(r"\n([a-zäöü])", lambda m: "\n" + m[1].upper(), re.sub(r"[ \t]+(?=\n|$)", "", text))


def verstehen(text: str) -> tuple[str, str]:
    """→ („ende“, was davor noch zu schreiben ist) · („weg“, "") · („pause“, "") · („weiter“, "") · („text“, Text)"""
    if m := ENDE.search(text):
        davor = text[:m.start() + (text[m.start()] in ".!?")]
        return "ende", schrift(davor) if re.search(r"\w", davor) else ""
    if WEG.match(text):
        return "weg", ""
    if live.PAUSE.match(text):
        return "pause", ""
    if live.GO_ON.match(text):
        return "weiter", ""
    return "text", schrift(text)


async def _tippen(lv, text: str, davor: str) -> str:
    """Tippt das Stück mit passendem Abstand zum vorigen. Gibt zurück, was wirklich getippt wurde ("" = ging nicht, lv.why sagt warum)."""
    if text[:1].isalnum() or text[:1] in "„\"'(–-":
        klebt = not davor[-1].isspace() if davor else (await asyncio.to_thread(lv.desk.mine, ""))[2]
        text = (" " if klebt else "") + text
    el = await asyncio.to_thread(lv.desk.focus)
    chat = bool(live.CHAT.search(el.window) or live.CHAT.search(el.program))  # dort schickt Enter die Nachricht ab
    stuecke = re.split(r"(\n)", text)
    schritte = [{"a": "key", "keys": "shift+enter" if chat else "enter"} if s == "\n" else {"a": "type", "text": s, "target": "Feld"} for s in stuecke if s]
    return text if await lv._steps(schritte) and not lv.denied else ""


async def mitschreiben(lv) -> bool:
    """Läuft, bis der Nutzer „Diktat Ende“ sagt, stoppt oder lange nichts mehr sagt."""
    await lv._clear()
    getippt: list[str] = []
    offen, pause, lv.dictating = "", False, []
    hinweis, pausiert = _t("Ich schreibe mit. Sag „Diktat Ende“, wenn du fertig bist."), _t("Pause. Sag „weiter“, wenn es weitergehen soll.")
    lv.desk.expected = None
    await lv.note("flexano", hinweis)
    still, lv.hush = lv.hush, True
    try:
        while True:
            lv.state = "frage"
            lv.question = {"kind": "diktat", "text": pausiert if pause else hinweis}  # jedes Mal neu: dazwischen kann er um Erlaubnis gefragt haben
            lv.desk.show(_t("Flexano schreibt mit · Esc = Stopp") if not pause else _t("Diktat macht Pause · Esc = Stopp"))
            await lv.tell()
            lv.wake.clear()
            if not lv.dictating:
                try:
                    await asyncio.wait_for(lv.wake.wait(), STILLE)
                except asyncio.TimeoutError:
                    lv.why = _t("Ich habe lange nichts mehr gehört und schreibe nicht mehr mit.")
                    return True
            if lv.state != "frage":
                raise live.Halt
            if not lv.dictating:
                continue
            lv.state, lv.started = "laeuft", time.time()  # das Zeitlimit zählt ab dem letzten Satz
            art, text = verstehen(lv.dictating.pop(0))
            if art in ("pause", "weiter") and (art == "pause" or pause):
                pause = art == "pause"
                await lv.note("flexano", pausiert if pause else _t("Weiter geht es."))
                continue
            if pause and art != "ende":
                continue
            if art == "weg":
                await _zurueck(lv, getippt)
                continue
            text = f"{offen} {text}".strip(" ") if offen else text
            if text and not pause:
                lv.why, lv.denied = "", False
                if da := await _tippen(lv, text, getippt[-1] if getippt else ""):
                    getippt.append(da)
                    lv._wrote(da)
                    offen = ""
                elif lv.denied:
                    offen = ""
                else:
                    offen = text  # beim nächsten Mal mit
                    await lv.note("flexano", lv.why)
            if art == "ende":
                lv.why = _t("Ich schreibe nicht mehr mit.")
                return True
    finally:
        lv.dictating, lv.hush, lv.steps, lv.denied = None, still, 0, False
        if lv.state != "aus":
            lv.question = None
            if lv.state == "frage":
                lv.state = "laeuft"


async def _zurueck(lv, getippt: list[str]) -> None:
    """„Streich das“: das zuletzt Diktierte wieder weg. Steht es nachweislich noch da, genau das. Sonst über „Rückgängig“, das sich zurückholen lässt."""
    if not getippt:
        return await lv.note("flexano", _t("Ich habe noch nichts geschrieben."))
    wo = (await asyncio.to_thread(lv.desk.mine, getippt[-1]))[0]
    if await lv._steps([{"a": "key", "keys": k} for k in {"part": ["backspace"], "all": ["ctrl+a", "backspace"]}.get(wo, ["ctrl+z"])]):
        getippt.pop()


def zaehlt(text: str) -> bool:
    """Ist das etwas zum Mitschreiben oder nur ein Geräusch, aus dem die Erkennung einen Satz gemacht hat?"""
    return bool(re.search(r"\w", text or "")) and not ghost(text)
