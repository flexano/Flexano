"""Live-Steuerung, Stufe 1: feste Befehle, die Flexano selbst versteht – ohne KI, ohne Netz, ohne Limit.

parse() macht aus einer Ansage Schritte für live.Live._act(). Dort gelten dieselben Schutzregeln wie für Schritte der KI.
Es zählt nur der ganze Satz: Bleibt ein Teil unklar, kommt None zurück und die nächste Stufe übernimmt. Geraten wird nicht."""
from __future__ import annotations

import ast
import operator
import re

from . import live_apps

CALCULATORS = {"gnome-calculator", "kcalc", "galculator", "mate-calc", "qalculate-gtk", "calculatorapp.exe", "calculator.exe", "calc.exe"}
PLEASE = re.compile(r"^(bitte|kannst du( bitte| mal)*|könntest du( bitte| mal)*|please|flexano|hey flexano|jetzt|dann|mal)[\s,]+|[\s,]+(bitte|mal|jetzt|please)$", re.I)

KEYS = [
    (r"(speicher[ne]?|speichere|sichere?)( (das|es|die datei|das dokument))?( ab)?|save( it| the file)?", "ctrl+s"),
    (r"(kopier(en|e)?|copy)( (das|es|die auswahl|den text|it))?", "ctrl+c"),
    (r"(füge? (das |es |den text )?ein|einfügen|paste( it)?)", "ctrl+v"),
    (r"(mach (das|es) )?rückgängig( machen)?|undo( that)?", "ctrl+z"),
    (r"(alles (markieren|auswählen)|(markier(en|e)?|wähle?) alles( aus)?|select all)", "ctrl+a"),
    (r"(öffne (einen |ein )?)?neue[rns]? tab( öffnen)?|(open a )?new tab", "ctrl+t"),
    (r"(nächster|nächsten) tab|(geh |gehe |wechsle )?zum nächsten tab|next tab", "ctrl+tab"),
    (r"(vorheriger|vorherigen|letzter) tab|(geh |gehe |wechsle )?zum (vorherigen|letzten) tab|previous tab", "ctrl+shift+tab"),
    (r"schließe? (den |diesen )?tab|tab schließen|close (the )?tab", "ctrl+w"),
    (r"(geh |gehe )?(eine seite )?zurück|go back", "alt+left"),
    (r"(geh |gehe )?(eine seite )?vorwärts|go forward", "alt+right"),
    (r"(größer|vergrößern|vergrößere|zoom(e)? (rein|ran)|reinzoomen|zoom in)", "ctrl+plus"),
    (r"(kleiner|verkleinern|verkleinere|zoom(e)? (raus|weg)|rauszoomen|zoom out)", "ctrl+minus"),
    (r"(zoom zurücksetzen|normale größe|reset zoom)", "ctrl+0"),
    (r"vollbild( an| aus)?|full ?screen", "f11"),
    (r"(lade?|laden) (die seite |das )?neu|(seite )?neu laden|reload( the page)?", "f5"),
    (r"(scroll(?:en|e)?|geh(?:en|e)?|spring(?:en|e)?) (ganz )?(nach |an den |zum )(ganz )?(unten|ende)|scroll to (the )?bottom", ""),
    (r"(scroll(?:en|e)?|geh(?:en|e)?|spring(?:en|e)?) (ganz nach oben|an den anfang|zum anfang)|scroll to (the )?top", "ctrl+home"),
]
NAMED_KEYS = {"enter": "enter", "eingabe": "enter", "eingabetaste": "enter", "tab": "tab", "tabulator": "tab", "leertaste": "space", "space": "space",
              "pfeil hoch": "up", "pfeil runter": "down", "pfeil links": "left", "pfeil rechts": "right", "bild runter": "pagedown", "bild hoch": "pageup"}
WORDS = [(r"geteilt durch|durch|divided by|:|÷", "/"), (r"\bmal\b|\btimes\b|×|\bx\b|·", "*"), (r"\bplus\b", "+"), (r"\bminus\b|−|–", "-")]
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}


_ONES = {w: i for i, w in enumerate("null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn sechzehn siebzehn achtzehn neunzehn".split())} | {"ein": 1, "eine": 1, "zwo": 2}
_TENS = {w: i * 10 + 20 for i, w in enumerate("zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split())} | {"dreissig": 30}


def spoken_number(w: str) -> int | None:
    """„siebenunddreißig“ → 37, „zweihundertfünf“ → 205"""
    if w in _ONES:
        return _ONES[w]
    if w in _TENS:
        return _TENS[w]
    for word, size in (("tausend", 1000), ("hundert", 100)):
        if word in w:
            a, b = w.split(word, 1)
            left, right = (spoken_number(a) if a else 1), (spoken_number(b.removeprefix("und")) if b else 0)
            return None if left is None or right is None or left >= 1000 or right >= size else left * size + right
    m = re.fullmatch(r"(\w+?)und(\w+)", w)
    return _TENS[m.group(2)] + _ONES[m.group(1)] if m and m.group(2) in _TENS and _ONES.get(m.group(1), 99) < 10 else None


def calc(expr: str) -> tuple[str, str] | None:
    """„5 plus 3“ → ("5+3", "8"). Nur Grundrechenarten und Klammern."""
    e = expr.lower().strip().rstrip("?=. ")
    e = re.sub(r"[a-zäöüß]+", lambda m: str(n) if (n := spoken_number(m.group())) is not None else m.group(), e)
    for pat, op in WORDS:
        e = re.sub(pat, op, e)
    e = re.sub(r"\s+", "", e).replace(",", ".")
    if len(e) > 60 or not re.fullmatch(r"[0-9.+\-*/()]+", e) or not re.search(r"\d[)]*[+\-*/][(]*[-]?\d", e) or "**" in e or "//" in e:
        return None

    def go(n):
        if isinstance(n, ast.Expression):
            return go(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.operand))
        raise ValueError(e)
    try:
        v = go(ast.parse(e, mode="eval"))
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, RecursionError):
        return None
    v = round(v, 10)
    return e, (str(int(v)) if v == int(v) else str(v)).replace(".", ",")


_OPS = [("*", r"mal|times|x|×|·"), ("+", r"plus"), ("-", r"minus|weniger"), ("/", r"durch|÷|:")]


def find_calc(text: str) -> str:
    """Die Rechnung mitten in einem Satz („Hundert minus siebenunddreißig, rechne das mal“ → „100-37“), leer: keine eindeutige.
    Zahlen und Rechenzeichen kommen immer aus dem Satz selbst – ein Sprachmodell vertauscht dabei gern Ziffern."""
    t = re.sub(r"geteilt durch|dividiert durch|multipliziert mit", lambda m: "durch" if "durch" in m.group() else "mal", text.lower())
    runs, run = [], []
    for w in re.findall(r"\d+(?:[.,]\d+)?|[a-zäöüß]+|[+*/×·÷:−–-]", t):
        n = w if w[0].isdigit() else spoken_number(w)
        op = w if w in "+*/-" else "-" if w in "−–" else next((o for o, p in _OPS if re.fullmatch(p, w)), "")
        if n is not None and len(run) % 2 == 0:
            run.append(str(n).replace(",", "."))
        elif op and len(run) % 2 == 1:
            run.append(op)
        else:
            runs, run = [*runs, run], [str(n)] if n is not None else []
    good = [r[:len(r) - 1 + len(r) % 2] for r in [*runs, run] if len(r) >= 3]
    return "".join(good[0]) if len(good) == 1 else ""


def clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip().strip("!.").strip()
    while True:
        new = PLEASE.sub("", t).strip()
        new = re.sub(r"^([a-zäöüß]+) (?:(?:bitte|mal|jetzt|doch|please) )+", r"\1 ", new, flags=re.I)  # „Öffne mal …“
        if new == t:
            return t
        t = new


def _open(name: str) -> list[dict] | None:
    name = re.sub(r"^(mir )?(bitte )?(den|die|das|mein|meine|meinen|the|my)\s+", "", name.strip(), flags=re.I)
    name = re.sub(r"^(programm|app|anwendung)\s+", "", name, flags=re.I).strip(" „“\"'")
    hits = live_apps.find(name, strict=True) if live_apps.supported() else []
    return [{"a": "open", "app": name}] if hits else None


def _one(t: str, windows: list, front: str) -> list[dict] | None:
    """Ein einzelner Befehl. front: Programm, das dann vorne ist („rechner“ nach „Öffne den Taschenrechner“)."""
    m = re.fullmatch(r"(?:öffne|öffnen|starte|starten|open|launch|start) (.+)", t, re.I) or re.fullmatch(r"(?:mach|mache) (.+) auf", t, re.I)
    if m:
        for pat, key in KEYS:  # „öffne einen neuen Tab“
            if key and re.fullmatch(pat, t, re.I):
                return [{"a": "key", "keys": key}]
        return _open(m.group(1))
    m = re.fullmatch(r"(?:rechne|berechne|rechne aus|calculate|was ist|was sind|was ergibt|was macht|wie ?viel ist|wie ?viel sind|what is) (?:mal )?(.+?)(?: aus)?", t, re.I)
    if m:
        got = calc(m.group(1))
        if not got:
            return None
        if front in CALCULATORS or front == "rechner":
            return [{"a": "key", "keys": "esc"}, {"a": "type", "text": got[0], "target": "Rechenanzeige"}, {"a": "key", "keys": "enter"},
                    {"a": "say", "text": f"{got[0]} = {got[1]}"}]
        return [{"a": "say", "text": f"{got[0]} = {got[1]}"}]
    m = re.fullmatch(r"(?:tippe|tipp|schreibe|schreib|type|write)(?: ein)?:? (.+)", t, re.I | re.S)
    if m:
        text = m.group(1).strip()
        q = re.fullmatch(r"[„“\"'](.+)[“”\"']", text, re.S)
        if not q and re.match(r"(da|dort|hier|mal|bitte|jetzt|doch|rein|hin)\b", text, re.I):
            return None  # „Schreib da mal rein, …“: Das versteht live_lokal.free()
        if not q and re.search(r"\b(und|dann|danach|in (das|den|die)|ins|and|then|into)\b|\b(eine?n?|den|die|das|an|mir|a|an|the)\b", text, re.I):
            return None  # „Schreib eine Mail an …“ ist kein Diktat, „… und speichere“ wäre mehrdeutig
        return [{"a": "type", "text": q.group(1) if q else text}]
    m = re.fullmatch(r"(?:drücke?|press)(?: auf)?(?: die)?(?: taste)? (.+?)(?:-?taste)?", t, re.I)
    if m:
        k = m.group(1).lower().strip()
        k = NAMED_KEYS.get(k) or NAMED_KEYS.get(k + "taste") or (k if re.fullmatch(r"f([1-9]|1[0-2])", k) else None)
        return [{"a": "key", "keys": k}] if k else None
    m = re.fullmatch(r"(?:wechsle|wechsel|geh|gehe|switch) (?:zu|zum|zur|to)(?: fenster| programm)? (.+?)(?:-fenster)?", t, re.I)
    if m:
        w = window(m.group(1), windows)
        return [{"a": "window", "do": "front", "id": w.id, "name": m.group(1)}] if w else None
    m = re.fullmatch(r"minimier(?:en|e)?(?: (.+))?|minimize(?: (.+))?", t, re.I)
    if m:
        name = re.sub(r"^(das |dieses |the |this )?(fenster|window)?\s*", "", (m.group(1) or m.group(2) or "").strip(), flags=re.I)
        if not name:
            return [{"a": "window", "do": "min", "id": 0, "name": ""}]
        w = window(name, windows)
        return [{"a": "window", "do": "min", "id": w.id, "name": name}] if w else None
    for pat, key in KEYS:
        if re.fullmatch(pat, t, re.I):
            return [{"a": "key", "keys": key or "ctrl+end"}] if key or re.search(r"ganz|ende|bottom", t, re.I) else [{"a": "scroll", "amount": 5}]
    m = re.fullmatch(r"(?:scroll(?:en|e)?|scrolle)(?: (?:mal|weiter|etwas|ein bisschen|ein stück))*(?: nach)? (unten|runter|oben|hoch|down|up)|(?:scroll(?:en|e)?|scrolle) weiter", t, re.I)
    if m:
        return [{"a": "scroll", "amount": -5 if (m.group(1) or "").lower() in ("oben", "hoch", "up") else 5}]
    return None


def window(name: str, windows: list):
    """Genau ein offenes Fenster mit diesem Namen – sonst None."""
    n = live_apps.norm(re.sub(r"^(den|dem|der|die|das|meinem|meiner|the)\s+", "", name.strip(), flags=re.I))
    if len(n) < 3:
        return None

    def words(w):
        return f" {live_apps.norm(w.title)} {live_apps.norm(w.program)} {live_apps.norm(w.wm_class)} "
    hits = [w for w in windows if f" {n} " in words(w)] or [w for w in windows if f" {n}" in words(w)]
    if not hits and live_apps.supported():  # „Taschenrechner“ heißt als Prozess gnome-calculator, „Dateien“ heißt nemo
        ids = " ".join(live_apps.norm(f"{a.id} {a.file}") for a in live_apps.find(name, strict=True))
        hits = [w for w in windows if w.program and f" {live_apps.norm(w.program)} " in f" {ids} "]
    return hits[0] if len(hits) == 1 else None


def parse(text: str, windows: list | None = None, front: str = "") -> list[dict] | None:
    """Ansage → Schritte, oder None: nicht (ganz) verstanden."""
    windows, t = windows or [], clean(text)
    if not t or len(t) > 600:
        return None
    whole = _one(t, windows, front)
    if whole is not None:
        return whole
    if re.search(r"[„“\"]", t):
        return None
    parts = [clean(p) for p in re.split(r"\s*,?\s+(?:und dann|und danach|und|dann|danach|and then|and|then)\s+|\s*,\s+|\s*[.;]\s+", t) if p.strip()]
    if not 2 <= len(parts) <= 5:
        return None
    out: list[dict] = []
    for p in parts:
        got = _one(p, windows, front)
        if got is None:
            return None
        if got[0]["a"] == "open":
            hit = live_apps.find(got[0]["app"], strict=True)
            front = "rechner" if len(hit) == 1 and any("calculator" in live_apps.norm(f"{n} {hit[0].id}") for n in (*hit[0].names, "")) else ""
        out += got
    return out
