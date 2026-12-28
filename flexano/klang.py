"""Kleines Tonstudio: macht aus Noten Musik – ganz ohne Zusatzpakete und ohne Internet.

Ein Stück besteht aus Teilen (Strophe, Refrain …) mit Akkorden und einer Melodie. Bass, Begleitung und Schlagzeug spielt das
Tonstudio nach dem gewählten Stil dazu. So klingt es auch dann rund, wenn ein kleines Modell nur wenige Noten liefert.

    {"title": "Sommer", "bpm": 112, "stil": "pop", "lead": "gitarre",
     "parts": {"A": {"chords": "C G Am F", "melody": "E4:1 G4:0.5 A4:0.5 R:2 …"}, "B": {…}}, "order": ["A", "B", "A"]}

Auch die ältere Schreibweise mit fertigen Notenlisten (melody, bass, chords, drums direkt im Stück) wird gespielt.
"""
from __future__ import annotations

import functools
import math
import random
import re
import wave
from array import array
from itertools import accumulate, repeat
from operator import add, mul
from pathlib import Path

RATE = 32000
LAENGSTE = 180  # Sekunden

# Klangfarbe: Obertöne (Grundton zuerst), Anschlag in s, Abklingen pro s (0 = Ton hält), Ausklang in s
KLANG = {
    "piano": ((1, .55, .32, .2, .12, .08, .05, .03), .004, 2.0, .25),
    "epiano": ((1, .1, .28, .04, .1, .02), .006, 1.4, .3),
    "synth": ((1, .5, .33, .25, .2, .17, .14, .12, .11, .1), .008, 1.1, .12),
    "streicher": ((1, .55, .38, .24, .16, .1, .07), .11, 0, .3),
    "flaeche": ((1, .4, .22, .12, .06), .3, 0, .5),
    "orgel": ((1, .7, .45, .35, .1, .2, 0, .15), .012, 0, .06),
    "floete": ((1, .22, .08, .03), .05, 0, .1),
    "trompete": ((1, .9, .75, .5, .35, .22, .14, .08), .025, .25, .08),
    "bass": ((1, .6, .3, .12, .05), .006, 1.6, .06),
}
SAITEN = {"gitarre": 1, "harfe": 3}  # gezupft: so oft wird der Anschlag geglättet (mehr = weicher)
LEAD = (*[k for k in KLANG if k not in ("bass", "flaeche")], *SAITEN, "glocke")

# Begleitung je Stil. Schlagzeug in Sechzehnteln, Bass und Akkorde als (Schlag, Länge, Halbtöne über dem Grundton)
_ACHTEL = [(i / 2, .5, 0) for i in range(8)]
STILE = {
    "pop": {"k": "x.....x.x.......", "s": "....x.......x...", "h": "x.x.x.x.x.x.x.x.", "bass": [(0, 1.5, 0), (1.5, .5, 0), (2, 1.5, 0), (3.5, .5, 7)],
            "akkord": [(0, 1.5), (1.5, 1), (2.5, 1.5)], "klang": "epiano"},
    "rock": {"k": "x.......x.x.....", "s": "....x.......x...", "h": "x.x.x.x.x.x.x.x.", "bass": _ACHTEL, "akkord": [(0, 1), (1, 1), (2, 1), (3, 1)], "klang": "synth"},
    "ballade": {"k": "x.........x.....", "s": "........x.......", "h": "x...x...x...x...", "bass": [(0, 2, 0), (2, 2, 7)], "akkord": "gebrochen", "klang": "piano"},
    "electro": {"k": "x...x...x...x...", "s": "....x.......x...", "o": "..x...x...x...x.", "bass": [(.5, .5, 0), (1.5, .5, 0), (2.5, .5, 0), (3.5, .5, 12)],
                "akkord": [(0, .75), (.75, .75), (1.5, .5), (2, .75), (2.75, .75), (3.5, .5)], "klang": "synth"},
    "hiphop": {"k": "x..x......x.....", "s": "....x.......x...", "h": "x.x.x.xxx.x.x.x.", "bass": [(0, .75, 0), (.75, 1.25, 0), (2.5, 1.5, 0)], "akkord": [(0, 4)], "klang": "epiano"},
    "jazz": {"k": "x.......x.......", "h": "x..xx..xx..xx..x", "bass": [(0, 1, 0), (1, 1, 4), (2, 1, 7), (3, 1, 9)], "akkord": [(0, .5), (1.75, 1)], "klang": "epiano"},
    "walzer": {"k": "x...........", "h": "....x...x...", "bass": [(0, 1, 0)], "akkord": [(1, 1), (2, 1)], "klang": "piano", "takt": 3},
    "ambient": {"bass": [(0, 4, 0)], "akkord": [(0, 4)], "klang": "flaeche"},
    "reggae": {"k": "........x.......", "s": "........x.......", "h": "x.x.x.x.x.x.x.x.", "bass": [(0, 1, 0), (1.5, .5, 0), (2, 1, 7), (3, 1, 0)],
               "akkord": [(.5, .4), (1.5, .4), (2.5, .4), (3.5, .4)], "klang": "orgel"},
    "latin": {"k": "x.....x.x.....x.", "s": "...x..x...x..x..", "h": "x.x.x.x.x.x.x.x.", "bass": [(0, 1.5, 0), (1.5, .5, 7), (2, 1.5, 7), (3.5, .5, 0)],
              "akkord": [(0, .75), (1.5, .5), (2.5, .75), (3.5, .5)], "klang": "gitarre"},
    "marsch": {"k": "x.......x.......", "s": "....x.x.....x.xx", "bass": [(0, 1, 0), (2, 1, 7)], "akkord": [(1, 1), (3, 1)], "klang": "trompete"},
    "keins": {"akkord": [(0, 4)], "klang": "flaeche"},
}

_TON = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11, "H": 11}
_NOTE = re.compile(r"([A-Ha-h])(is|es|s|#|♯|b|♭)?(-?\d)?")
_AKKORD = re.compile(r"([A-H])(#|♯|b|♭)?(maj7|maj|min7|min|moll|m7|m6|m|dim|aug|sus2|sus4|add9|6|7|9)?(?:/[A-H][#b♯♭]?)?")
_ZUSATZ = re.compile(r"(?:[\d#b♯♭()+°ø,/]|sus|add|maj|dim|aug|no|[A-H](?=[#b♯♭]?$))*")  # „Dm7b5“, „G7#9“: gespielt wird der Akkord ohne die Feinheiten
_ARTEN = {"": (0, 4, 7), "maj": (0, 4, 7), "m": (0, 3, 7), "min": (0, 3, 7), "moll": (0, 3, 7), "maj7": (0, 4, 7, 11), "7": (0, 4, 7, 10), "m7": (0, 3, 7, 10),
          "min7": (0, 3, 7, 10), "6": (0, 4, 7, 9), "m6": (0, 3, 7, 9), "9": (0, 4, 7, 10, 14), "add9": (0, 4, 7, 14), "dim": (0, 3, 6), "aug": (0, 4, 8), "sus2": (0, 2, 7),
          "sus4": (0, 5, 7)}


# ------------------------------------------------------------------ Noten lesen
def note(text: str) -> int | None:
    """„C4“, „F#3“, „Bb5“, „Es4“ → Nummer der Taste (69 = Kammerton a). Pause oder Unsinn: None."""
    m = _NOTE.fullmatch(str(text or "").strip())
    if not m:
        return None
    vor = {"is": 1, "#": 1, "♯": 1, "es": -1, "s": -1, "b": -1, "♭": -1}.get(m[2] or "", 0)
    return max(12, min(108, 12 * (int(m[3] or 4) + 1) + _TON[m[1].upper()] + vor))


def _dauer(x, sonst: float = 1.0) -> float:
    try:
        d = float(x)
    except (TypeError, ValueError):
        return sonst
    return d if 0 < d <= 64 else sonst


def noten(wert) -> list[tuple[list[str], float]]:
    """Notenfolge in jeder üblichen Schreibweise → [(gleichzeitige Töne, Schläge)]."""
    if isinstance(wert, str):
        wert = [x for x in re.split(r"[\s|]+", wert) if x]
    out = []
    for x in wert if isinstance(wert, (list, tuple)) else []:
        if isinstance(x, dict):
            n, d = x.get("n") or x.get("note") or "R", x.get("d") or x.get("beats")
        elif isinstance(x, (list, tuple)) and x:
            n, d = x[0], x[1] if len(x) > 1 else 1
        else:
            n, _, d = str(x).partition(":")
        out.append((str(n).replace(",", " ").replace("+", " ").split(), _dauer(d or 1)))
    return out


def akkord(toene: list[str]) -> tuple[int, ...] | None:
    """„Am7“ oder einzelne Töne („A3 C4 E4“) → Tonabstände ab dem Grundton, davor der Grundton (0–11)."""
    if len(toene) == 1 and (m := _AKKORD.match(toene[0])):
        rest = toene[0][m.end():]
        if not rest or (note(toene[0]) is None and _ZUSATZ.fullmatch(rest)):
            grund = (_TON[m[1]] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m[2] or "", 0)) % 12
            return (grund, *_ARTEN[m[3] or ""])
    ns = sorted(n for n in map(note, toene) if n is not None)
    return (ns[0] % 12, *(n - ns[0] for n in ns)) if ns else None


def _lage(a: tuple[int, ...], vorher: tuple[int, ...]) -> tuple[int, ...]:
    """Den Akkord so greifen, dass die Finger wenig springen – das klingt verbunden."""
    klasse = sorted({(a[0] + x) % 12 for x in a[1:]})
    griffe = []
    for i in range(len(klasse)):
        g = [52 + (klasse[i] - 52) % 12]
        for k in klasse[i + 1:] + klasse[:i]:
            g.append(g[-1] + ((k - g[-1]) % 12 or 12))
        griffe.append(tuple(g))
    ziel = vorher or (55, 60, 64)
    mitte = sum(ziel) / len(ziel)
    return min(griffe, key=lambda g: (abs(sum(g) / len(g) - mitte), g))


# ------------------------------------------------------------------ Töne erzeugen
@functools.lru_cache(maxsize=64)
def _welle(obertoene: tuple) -> list[float]:
    w = [sum(s * math.sin(2 * math.pi * (h + 1) * i / 4096) for h, s in enumerate(obertoene) if s) for i in range(4096)]
    spitze = max(map(abs, w)) or 1
    return [x / spitze for x in w]


def _lies(tabelle: list[float], freq: float, n: int, ab: float = 0.0) -> list[float]:
    schritt, start = max(1, round(freq / RATE * 4096 * 65536)), int(ab * 4096 * 65536)
    return [tabelle[(p >> 16) & 4095] for p in range(start, start + n * schritt, schritt)]


def _form(werte, n: int, anschlag: float, abfall: float, ausklang: float) -> array:
    """Lautstärke-Verlauf auf einen Ton legen."""
    if abfall:
        werte = map(mul, werte, accumulate(repeat(math.exp(-abfall / RATE), n - 1), mul, initial=1.0))
    out = array("f", werte)
    a, r = min(n // 2, int(anschlag * RATE)), min(n // 2, int(ausklang * RATE))
    for i in range(a):
        out[i] *= i / a
    for i in range(r):
        out[n - 1 - i] *= i / r
    return out


def _saite(freq: float, n: int, weich: int) -> array:
    """Gezupfte Saite: ein kurzes Rauschen läuft im Kreis und wird dabei immer weicher (Karplus-Strong)."""
    p = max(8, round(RATE / freq))
    rnd = random.Random(p)
    b = [rnd.uniform(-1, 1) for _ in range(p)]
    for _ in range(weich):
        b = [(x + y) / 2 for x, y in zip(b, b[1:] + b[:1])]
    roh, takt = list(b), .4985 if freq < 500 else .4965
    echt = (p + .5) * freq / RATE  # ganze Kreislängen treffen den Ton nicht genau → beim Lesen ausgleichen
    while len(roh) < n * echt + 2:
        b = [takt * (x + y) for x, y in zip(b, b[1:] + b[:1])]
        roh += b
    out = array("f", bytes(4 * n))
    for i in range(n):
        q = i * echt
        k = int(q)
        out[i] = roh[k] + (roh[k + 1] - roh[k]) * (q - k)
    spitze = max(map(abs, out)) or 1
    return _form(map(mul, out, repeat(1 / spitze)), n, .001, 0, .05)


@functools.lru_cache(maxsize=1500)
def ton(klang: str, taste: int, laenge: int, verstimmt: float = 0.0) -> array:
    """Ein Ton als Abtastwerte. laenge in Tausendstelsekunden (so passt er oft und wird nur einmal gerechnet)."""
    freq = 440 * 2 ** ((taste - 69 + verstimmt) / 12)
    if klang in SAITEN:
        return _saite(freq, int((laenge / 1000 + .5) * RATE), SAITEN[klang])
    if klang == "glocke":
        n = int((laenge / 1000 + 1.2) * RATE)
        sinus, w = _welle((1,)), array("f", bytes(4 * n))
        for mal, laut, ab in ((1, 1, 2.2), (2.76, .5, 3.6), (5.4, .25, 5.5), (8.93, .12, 8)):
            if freq * mal < RATE / 2.2:
                w = array("f", map(add, w, _form(map(mul, _lies(sinus, freq * mal, n), repeat(laut / 1.9)), n, .002, ab, .1)))
        return w
    ober, an, ab, aus = KLANG[klang]
    ober = tuple(s for h, s in enumerate(ober) if freq * (h + 1) < RATE / 2.2) or (1,)
    n = max(64, int((laenge / 1000 + aus) * RATE))
    if not ab:  # Ton hält: zwei leicht verstimmte Stimmen klingen lebendiger als eine
        w = _welle(ober)
        return _form(map(mul, map(add, _lies(w, freq * 1.0015, n), _lies(w, freq * .9985, n, .37)), repeat(.5)), n, an, 0, aus)
    ab *= 1 + max(0, taste - 60) / 40  # hohe Töne verklingen schneller
    tief = _form(_lies(_welle(ober[:2]), freq, n), n, an, ab, aus)
    if len(ober) < 3:
        return tief
    hell = _form(_lies(_welle((0, 0, *ober[2:])), freq, n), n, an, ab * 2.5, aus)  # das Helle am Anschlag verschwindet zuerst
    return array("f", map(add, map(mul, tief, repeat(.72)), map(mul, hell, repeat(.28))))


@functools.lru_cache(maxsize=8)
def trommel(art: str) -> array:
    """k = Bassdrum, s = Snare, h = Hi-Hat, o = offene Hi-Hat."""
    rnd = random.Random(7)
    n = int({"k": .34, "s": .22, "h": .05, "o": .3}[art] * RATE)
    if art == "k":
        out, ph = array("f"), 0.0
        for i in range(n):
            t = i / RATE
            ph += 2 * math.pi * (46 + 110 * math.exp(-t * 34)) / RATE
            out.append(math.sin(ph) * math.exp(-t * 8.5) + .25 * rnd.uniform(-1, 1) * math.exp(-t * 400))
        return _form(out, n, 0, 0, .05)
    rausch = [rnd.uniform(-1, 1) for _ in range(n + 2)]
    hell = [b - a for a, b in zip(rausch, rausch[1:])]  # Tiefen herausnehmen
    if art == "s":
        return array("f", (.42 * hell[i] * math.exp(-i / RATE * 19) + .5 * math.sin(2 * math.pi * 188 * i / RATE) * math.exp(-i / RATE * 28) for i in range(n)))
    hell = [b - a for a, b in zip(hell, hell[1:])]
    return _form((.3 * x for x in hell), n, 0, 55 if art == "h" else 9, .01)


# ------------------------------------------------------------------ Aus dem Stück werden Ereignisse
def _teile(song: dict) -> tuple[list[dict], bool]:
    """Teile in Spielreihenfolge. Zweiter Wert: ältere Schreibweise ohne Teile (dann spielt nur, was dasteht)."""
    teile = song.get("parts") if isinstance(song.get("parts"), dict) else {}
    teile = {str(k): v for k, v in teile.items() if isinstance(v, dict) and (v.get("chords") or v.get("melody"))}
    if not teile:
        return [song], True
    folge = song.get("order")
    folge = re.findall(r"\w+", folge) if isinstance(folge, str) else [str(x) for x in folge or []]
    return [dict(teile[x], name=x) for x in folge if x in teile] or [dict(v, name=k) for k, v in teile.items()], False


def spielbar(song) -> bool:
    """Steht darin wenigstens ein Ton, den das Tonstudio versteht?"""
    return isinstance(song, dict) and any(note(n) is not None or akkord([n]) for t in _teile(song)[0] for k in ("melody", "chords") for ns, _ in noten(t.get(k)) for n in ns)


def _tempo(song: dict) -> float:
    try:
        bpm = float(str(song.get("bpm") or 100).lower().replace("bpm", "").replace(",", "."))
    except ValueError:
        bpm = 100.0
    return max(50.0, min(200.0, bpm)) if bpm == bpm else 100.0


def ereignisse(song: dict, sekunden: float = 0) -> tuple[list[tuple], float]:
    """→ [(Beginn in s, Abtastwerte, laut links, laut rechts)], Länge in s. sekunden: so lange wird wiederholt."""
    stil = STILE.get(str(song.get("stil") or "").lower(), None)
    lead = str(song.get("lead") or "piano").lower().replace("ö", "oe")
    lead = lead if lead in LEAD else "piano"
    schlag, aus = 60 / _tempo(song), []
    teile, alt = _teile(song)
    stil = {} if alt and stil is None else stil or STILE["pop"]
    takt = stil.get("takt", 4)
    ziel = min(LAENGSTE, sekunden) / schlag if sekunden else 0

    def spiele(beginn, klang, tasten, laenge, laut, wo=0.0):
        ms = max(60, min(12_000, round(laenge * schlag * 1000)))
        for t in tasten:
            aus.append((beginn * schlag, ton(klang, t, ms), laut * (1 - max(0, wo)), laut * (1 + min(0, wo))))

    jetzt, griff, runde = 0.0, (), 0
    while True:
        for nr, teil in enumerate(teile):
            folge = [(akkord(ns), d) for ns, d in noten(teil.get("chords")) if not all(re.fullmatch("[-–—]+", n) for n in ns)]  # „C - G - Am“
            melodie, bassnoten = noten(teil.get("melody")), noten(teil.get("bass"))
            einzeln = all(d == 1 for _, d in folge) and not alt  # „C G Am F“ ohne Längen: jeder Akkord ein Takt
            folge = [(a, takt if einzeln else d) for a, d in folge]
            lang = sum(d for _, d in folge) or sum(d for _, d in melodie) or takt
            lang = math.ceil(lang / takt - 1e-6) * takt if not alt else max([lang, *(sum(d for _, d in noten(teil.get(k))) for k in ("melody", "bass", "drums"))])
            leise = not alt and (str(teil.get("name", "")).lower().startswith(("intro", "outro")) or (nr == 0 and runde == 0 and len(teile) > 2))
            t = 0.0
            for a, d in folge:
                if a and t < lang:
                    griff = _lage(a, griff)
                    if alt or not stil:
                        spiele(jetzt + t, "flaeche", griff, d, .13)
                    else:
                        _begleite(spiele, stil, jetzt + t, min(d, lang - t), a, griff, takt, bool(bassnoten))
                t += d
            t = 0.0
            for ns, d in melodie:
                if t >= lang:
                    break
                tasten = [n for n in map(note, ns) if n is not None]
                betont = 1.08 if t % 1 < .01 else .94
                spiele(jetzt + t, lead, tasten, min(d, lang - t), .34 * betont / max(1, len(tasten)) ** .5, .12)
                t += d
            t = 0.0
            for ns, d in bassnoten:
                if t >= lang:
                    break
                spiele(jetzt + t, "bass", [n for n in map(note, ns) if n is not None], d, .3)
                t += d
            t, eigene = 0.0, noten(teil.get("drums"))
            for ns, d in eigene:
                if t >= lang:
                    break
                for x in "".join(ns).lower():
                    if x in "ksho":
                        aus.append(((jetzt + t) * schlag, trommel(x), *_TROMMEL[x]))
                t += d
            if not eigene and stil:
                for i in range(int(lang * 4)):
                    for x in "ksho":
                        muster = stil.get(x, "")
                        if muster and muster[i % len(muster)] == "x" and not (leise and x in "ks"):
                            aus.append(((jetzt + i / 4) * schlag, trommel(x), *(v * (1 if i % 4 == 0 else .8) for v in _TROMMEL[x])))
            jetzt += lang
            if ziel and jetzt >= ziel:
                break
        runde += 1
        if not ziel or jetzt >= ziel or runde > 200:
            break
    return aus, min(LAENGSTE, sekunden or jetzt * schlag + .8)


_TROMMEL = {"k": (.62, .62), "s": (.34, .38), "h": (.13, .2), "o": (.12, .17)}


def _begleite(spiele, stil: dict, ab: float, lang: float, a: tuple, griff: tuple, takt: int, eigener_bass: bool):
    grund = 36 + (a[0] - 36) % 12  # tiefe Oktave
    quinte = next((x for x in a[1:] if x in (6, 7, 8)), 7)
    klang, muster = stil.get("klang", "epiano"), stil.get("akkord") or []
    for t0 in range(0, math.ceil(lang), takt):
        rest = lang - t0
        for beginn, d, hoch in ([] if eigener_bass else stil.get("bass") or []):
            if beginn < rest:
                hoch = quinte if hoch == 7 else (next((x for x in a[1:] if x in (3, 4)), 4) if hoch == 4 else hoch)
                spiele(ab + t0 + beginn, "bass", [grund + hoch], min(d, rest - beginn), .3)
        if muster == "gebrochen":  # Töne nacheinander, auf und ab
            auf = [*griff, griff[0] + 12]
            weg = auf + auf[-2:0:-1]
            for i in range(int(min(rest, takt) * 2)):
                spiele(ab + t0 + i / 2, klang, [weg[i % len(weg)]], 1, .17, -.2)
            continue
        for beginn, d in muster:
            if beginn < rest:
                spiele(ab + t0 + beginn, klang, griff, min(d, rest - beginn), .2 / len(griff) ** .5, -.22)


# ------------------------------------------------------------------ Mischen und speichern
def mische(ereignisse_: list[tuple], sekunden: float) -> tuple[array, array]:
    n = int(sekunden * RATE)
    seiten = []
    for seite in (2, 3):
        puffer = array("f", bytes(4 * n))
        for beginn, *werte in ereignisse_:
            w, laut = werte[0], werte[seite - 1]
            a = int(beginn * RATE)
            e = min(n, a + len(w))
            for i in range(a, e, 16384):  # in Häppchen, damit der Rest von Flexano zwischendurch drankommt
                j = min(e, i + 16384)
                puffer[i:j] = array("f", map(add, puffer[i:j], map(mul, w[i - a:j - a], repeat(laut))))
        seiten.append(puffer)
    return seiten[0], seiten[1]


def synth(song: dict, ziel: Path, sekunden: float = 0) -> float:
    """Stück spielen und als WAV speichern → Länge in Sekunden."""
    ev, lang = ereignisse(song, sekunden)
    links, rechts = mische(ev, lang)
    ev.clear()
    ton.cache_clear()  # die einzelnen Töne belegen schnell über 100 MB und passen selten zum nächsten Stück
    spitze = max((max(map(abs, s[i:i + 65536]), default=0) for s in (links, rechts) for i in range(0, len(s), 65536)), default=0) or 1
    faktor = 1.25 / spitze  # etwas über voll aussteuern und die Spitzen weich abrunden: klingt satter
    with wave.open(str(ziel), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        for i in range(0, len(links), 16384):
            teil = array("h", bytes(4 * len(links[i:i + 16384])))
            for k, s in enumerate((links, rechts)):
                teil[k::2] = array("h", map(int, map(mul, map(math.tanh, map(mul, s[i:i + 16384], repeat(faktor))), repeat(32000.0))))
            f.writeframes(teil.tobytes())
    return lang


# ------------------------------------------------------------------ Ohne KI: selbst etwas ausdenken
_WORT_STIL = (("walzer", r"walzer|waltz"), ("electro", r"ele[ck]tro|techno|house|dance|trance|club|edm"), ("hiphop", r"hip.?hop|rap|lo.?fi|beat"), ("jazz", r"jazz|swing|blues|bar"),
              ("rock", r"rock|metal|punk"), ("reggae", r"reggae|ska"), ("latin", r"latin|salsa|bossa|samba|tango"), ("marsch", r"marsch|march|zirkus"),
              ("ambient", r"ambient|ruhig|calm|medit|schlaf|sleep|relax|entspann|weltraum|space"), ("ballade", r"ballade|traurig|sad|romanti|liebe|love|sanft|klavier|piano"))
_WORT_LEAD = (("gitarre", r"gitarre|guitar|folk|country"), ("harfe", r"harfe|harp|märchen|fee"), ("glocke", r"glocke|bell|weihnacht|christmas|spieluhr"), ("floete", r"fl[öo]e?te|flute"),
              ("streicher", r"streich|geige|violin|orchest|episch|epic|film"), ("trompete", r"trompet|bläser|brass|marsch"), ("orgel", r"orgel|organ|kirche"),
              ("synth", r"synth|ele[ck]tro|techno|house|spiel|game|8.?bit|retro"), ("piano", r"klavier|piano"))
_RHYTHMEN = ((1, 1, 1, 1), (1, .5, .5, 1, 1), (1.5, .5, 1, 1), (.5, .5, 1, .5, .5, 1), (2, 1, 1), (1, 1, 2), (.5, .5, .5, .5, 2), (3, 1))


def ausdenken(wunsch: str, rnd: random.Random | None = None) -> dict:
    """Ein kleines Stück passend zu den Worten – nach den Regeln, nach denen einfache Lieder gebaut sind."""
    rnd = rnd or random.Random()
    w = (wunsch or "").lower()
    stil = next((s for s, rx in _WORT_STIL if re.search(rx, w)), "pop")
    moll = bool(re.search(r"traurig|sad|dunkel|dark|düster|melanchol|spannend|gruse|horror|nacht|moll|minor|episch|epic", w)) or (stil in ("electro", "hiphop") and rnd.random() < .6)
    bpm = {"ambient": 70, "ballade": 74, "hiphop": 86, "reggae": 82, "jazz": 120, "walzer": 126, "electro": 124, "rock": 132}.get(stil, 108) + rnd.randint(-6, 6)
    if re.search(r"schnell|fast|energie|energ|wild|action", w):
        bpm += 24
    folgen = ("Am F C G", "Am Dm Em Am", "Am G F Em", "Dm F C Am") if moll else ("C G Am F", "C Am F G", "F G Em Am", "C F Am G", "C Em F G")
    leiter, takt = (57, 59, 60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79), STILE[stil].get("takt", 4)
    hoch = rnd.randint(-4, 4)  # andere Tonart, sonst klänge jedes Stück gleich
    namen = "C C# D D# E F F# G G# A A# B".split()

    def versetzt(a: str) -> str:
        m = _AKKORD.fullmatch(a)
        return namen[(_TON[m[1]] + hoch) % 12] + a[1:]

    def melodie(folge: str, hell: int) -> str:
        motiv = rnd.sample(_RHYTHMEN, 2)
        out, pos = [], 7 + hell
        for i, a in enumerate(folge.split()):
            toene = {(akkord([a])[0] + x) % 12 for x in akkord([a])[1:]}
            t = 0.0
            for d in motiv[i % 2] if i < 3 else (2, 2) if takt == 4 else (3,):
                d = min(d, takt - t)
                if d <= 0:
                    break
                pos = max(1, min(12, pos + rnd.choice((-2, -1, -1, 0, 1, 1, 2))))
                if t % 2 == 0:  # auf den betonten Schlägen ein Ton aus dem Akkord
                    pos = min(range(1, 13), key=lambda k: (leiter[k] % 12 not in toene, abs(k - pos)))
                n = leiter[pos] + hoch
                out.append(f"{'R' if t and rnd.random() < .1 else namen[n % 12] + str(n // 12 - 1)}:{d:g}")
                t += d
        return " ".join(out)
    teile = {}
    for name, hell in (("A", 0), ("B", 3)):
        f = rnd.choice(folgen)
        halb = melodie(f, hell)
        teile[name] = {"chords": " ".join(versetzt(a) for a in f.split() * 2), "melody": f"{halb} {halb if rnd.random() < .5 else melodie(f, hell)}"}
    return {"title": "", "bpm": bpm, "stil": stil, "lead": next((k for k, rx in _WORT_LEAD if re.search(rx, w)), "piano"), "parts": teile, "order": ["A", "A", "B", "A", "B", "B"]}
