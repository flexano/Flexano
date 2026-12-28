"""Was sich wiederholt: „jeden zweiten Montag um 9“ verstehen, den nächsten Lauf ausrechnen, den Zeitplan in Worten sagen.

Gespeichert wird immer eine dieser Formen:
  0 8 * * 1-5                         Cron. Zusätzlich: „1#2“ = zweiter Montag im Monat, „5#L“ = letzter Freitag, „L“ = letzter Tag des Monats
  every 30m · every 2h · every 3d     gerechnet ab dem Anlegen
  every 14d at 09:00 from 2027-01-04  fester Abstand in Tagen, mit Uhrzeit und erstem Tag
  at 2026-12-24 09:00                 einmalig

Alles ohne KI. Was nicht eindeutig zu verstehen ist, ergibt None: Lieber nachfragen als zur falschen Zeit klingeln.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from . import zeit
from .zeit import _MON_RX, _N, _UNIT, _UNIT_RX, _WD, _WD_RX, _WD_SHORT, MONATE, TAGE, _norm, _unit, _zahl, uhrzeit

# ================================================================== Ausrechnen
_NAMEN = {**{n: i for i, n in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))},
          **{n: i for i, n in enumerate(("so", "mo", "di", "mi", "do", "fr", "sa"))},
          **{n: i for i, n in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}}
_KURZ = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *",
         "@annually": "0 0 1 1 *"}
_EINHEIT = {"m": 60, "h": 3600, "s": 3600, "d": 86400, "t": 86400}
_FEST = re.compile(r"every\s+(\d+)d\s+at\s+(\d{1,2}):(\d{2})\s+from\s+(\d{4}-\d{2}-\d{2})")


def _num(x: str) -> int:
    return _NAMEN[x] if x in _NAMEN else int(x)


def _feld(spec: str, lo: int, hi: int) -> set[int]:
    out = set()
    for part in spec.split(","):
        part, _, step = part.partition("/")
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = map(_num, part.split("-"))
        else:
            a = _num(part)
            b = hi if step else a  # „5/15“ = ab 5 alle 15
        if not (lo <= a <= hi and lo <= b <= hi):
            raise ValueError(f"{part}: außerhalb von {lo}–{hi}")
        out.update(range(a, b + 1, int(step or 1)) if a <= b else [*range(a, hi + 1, int(step or 1)), *range(lo, b + 1, int(step or 1))])  # „fr-mo“
    return out


def _tage(spec: str) -> tuple[set[int], bool]:
    """Tag-Feld → (Tage, auch der letzte des Monats?)"""
    teile = spec.split(",")
    rest = ",".join(x for x in teile if x != "l")
    return _feld(rest, 1, 31) if rest else set(), "l" in teile


def _wochentage(spec: str) -> tuple[set[int], list[tuple[int, int]]]:
    """Wochentag-Feld → (Wochentage, [(Wochentag, wievielter im Monat; 0 = letzter)])"""
    normal, nte = [], []
    for x in spec.split(","):
        w, raute, n = x.partition("#")
        if raute:
            if n != "l" and not 1 <= int(n) <= 5:
                raise ValueError(x)
            nte.append((_num(w) % 7, 0 if n == "l" else int(n)))
        else:
            normal.append(x)
    return {w % 7 for w in _feld(",".join(normal), 0, 7)} if normal else set(), nte


def _cron(expr: str, after: float) -> float | None:
    """Nächster Zeitpunkt, zu dem ein Cron-Ausdruck passt (sucht tageweise, höchstens gut acht Jahre – für den 29. Februar)."""
    parts = _KURZ.get(expr, expr).split()
    if len(parts) != 5:
        return None
    mins, hours, months = _feld(parts[0], 0, 59), _feld(parts[1], 0, 23), _feld(parts[3], 1, 12)
    (days, letzter), (wdays, nte) = _tage(parts[2]), _wochentage(parts[4])
    either = not parts[2].startswith("*") and not parts[4].startswith("*")  # wie bei cron üblich: Tag UND Wochentag angegeben → eins von beiden genügt
    start = datetime.fromtimestamp(after).replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = start.replace(hour=0, minute=0)
    for _ in range(366 * 8 + 3):
        wd = (day.weekday() + 1) % 7
        by_date = day.day in days or letzter and (day + timedelta(days=1)).day == 1
        by_week = wd in wdays or any(wd == w and (n == (day.day - 1) // 7 + 1 if n else (day + timedelta(days=7)).month != day.month) for w, n in nte)
        if day.month in months and (by_date or by_week if either else by_date and by_week):
            for h in sorted(hours):
                for m in sorted(mins):
                    t = day.replace(hour=h, minute=m)
                    if t >= start and t.timestamp() > after:
                        return t.timestamp()
        day += timedelta(days=1)
    return None


def naechster(plan: str, after: float) -> float | None:
    """Wann ist ein gespeicherter Zeitplan nach diesem Zeitpunkt wieder dran? None: nie mehr oder unlesbar."""
    s = " ".join((plan or "").strip().lower().split())
    try:
        if m := re.fullmatch(r"(?:every|alle)\s+(\d+)\s*(m|min|minuten?|h|std|stunden?|d|tag|tage)?", s):
            n, u = int(m.group(1)), (m.group(2) or "m")[0]
            if n <= 0:
                return None
            if u in "dt":  # Kalendertage, damit die Uhrzeit bei der Zeitumstellung gleich bleibt
                return (datetime.fromtimestamp(after) + timedelta(days=n)).timestamp()
            return after + n * _EINHEIT[u]
        if m := _FEST.fullmatch(s):
            n, start = int(m.group(1)), date.fromisoformat(m.group(4))
            if n <= 0:
                return None
            k = max(0, (datetime.fromtimestamp(after).date() - start).days // n)
            for i in (k, k + 1):
                t = datetime.combine(start + timedelta(days=i * n), time(int(m.group(2)), int(m.group(3)))).timestamp()
                if t > after:
                    return t
            return None
        if m := re.fullmatch(r"(?:at|am|um)\s+(.+)", s):
            for fmt in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%Y-%m-%dt%H:%M"):
                try:
                    t = datetime.strptime(m.group(1).strip(), fmt).timestamp()
                    return t if t > after else None
                except ValueError:
                    pass
            return None
        return _cron(s, after)
    except (ValueError, KeyError, OverflowError, OSError):
        return None


# ================================================================== Verstehen
_JEDE = r"(?:jede[nrsm]?|each|every)"
_ORD = {"erste": 1, "zweite": 2, "dritte": 3, "vierte": 4, "letzte": 0, "andere": 2, "first": 1, "second": 2, "third": 3, "fourth": 4, "last": 0, "other": 2,
        "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "1.": 1, "2.": 2, "3.": 3, "4.": 4}
_ORD_RX = r"(?:erste|zweite|dritte|vierte|letzte|andere)[nrs]?|first|second|third|fourth|last|other|1st|2nd|3rd|4th|[1-4]\."
_IM_MONAT = r"(?:im|in|des|eines|jede[sn]|of)\s+(?:the\s+|each\s+|every\s+|jede[sn]\s+)?(?:monat\w*|month)\b"
_WERKTAGS = r"\b(?:werktags|wochentags|werktäglich|weekdays?|unter der woche|(?:jede[nm]\s+|an\s+)?werktage?n?)\b"
_WOCHENENDE = r"\b(?:wochenende[ns]?|wochenends|weekends?)\b"
_TAEGLICH = r"\b(?:tag)?täglich\b|\bdaily\b|\b" + _JEDE + r"\s+(?:einzelnen\s+|single\s+)?(?:tag|day|morgen|morning|mittag|vormittag|nachmittag|afternoon|abend|evening|nacht|night)\b"
_KURZTAG = r"(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)"
_BIS = r"\s*(?:-|–|bis(?:\s+zum)?|to|through|till|until)\s*"
_UND = r"\s*(?:,|/|\+|&|\bund\b|\band\b|\bsowie\b)\s*"
_DATUM = rf"(?:dem\s+|am\s+|on\s+|the\s+)*(?:\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}\.\s?\d{{1,2}}\.(?:\s?\d{{4}}|\d{{2}})?|\d{{1,2}}\.?\s*{_MON_RX}\b\.?(?:\s+\d{{4}})?|{_MON_RX}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}})?|" \
         rf"übermorgen|morgen|heute|today|tomorrow|(?:nächste|kommende)[nrms]?\s+(?:woche|monat|{_WD_RX})|next\s+(?:week|month|{_WD_RX})|{_WD_RX})"
# Damit ist etwas gemeint, das hier nicht vorkommt – dann lieber nichts verstehen als das Falsche
_HAKEN = re.compile(r"\b(?:bis|until|till|außer|ausser|ausgenommen|except|nicht|not|ohne|without|für\s+(?:\d|ein|zwei|drei|die\s+nächste)|for\s+(?:\d|a|one|two|three|the\s+next)|tagsüber|during|"
                    r"(?:\d+|ein|zwei|drei|vier|fünf|einige|mehr)\s*-?mal|\d+\s*x|times|once|twice|feiertag\w*|holidays?|ferien|ungerade\w*|gerade\w*|odd|even|zufällig\w*|random\w*|sonnenauf\w*|sonnenunter\w*|sunrise|sunset)\b")


def wiederkehrend(text) -> bool:
    """Klingt das nach etwas, das immer wieder kommt?"""
    t = _norm(text)
    return bool(re.search(rf"\b(?:{_JEDE}|immer|regelmäßig|\w*täglich|\w*tägig|\w*wöchentlich|\w*monatlich|\w*jährlich|\w*stündlich|minütlich|daily|hourly|\w*weekly|fortnightly|monthly|quarterly|yearly|annually|weekdays|"
                          rf"weekends|werktags|wochentags|wochenends|{_WD_RX}s)\b|\balle\s+(?:{_N}\s*)?{_UNIT_RX}|\b(?:am|an|on)\s+(?:the\s+)?(?:wochenenden?|weekend|werktagen)\b|\b{_KURZTAG}\.?\s*(?:-|–|bis)\s*{_KURZTAG}\b|"
                          rf"\b(?:{_ORD_RX})\s+(?:{_WD_RX}|tag|day)\s+{_IM_MONAT}|\b{_MON_RX}\b{_UND}{_MON_RX}\b|\b(?:pro|a|per)\s+(?:tag|woche|monat|day|week|month)\b|\b(?:{_WD_RX}|{_KURZTAG})\b\.?{_UND}(?:{_WD_RX}|{_KURZTAG})\b", t))


def _genannte(t: str) -> set[int]:
    """Welche Wochentage kommen vor? (0 = Montag) „mo-do“, „montags und freitags“, „Mo, Mi, Fr“, „werktags“"""
    out = set()

    def spanne(m):
        a, b = (_WD.get(x.rstrip("s"), _WD_SHORT.get(x, _WD.get(x))) for x in m.groups())
        out.update((a + i) % 7 for i in range((b - a) % 7 + 1))
        return " "
    t = re.sub(rf"\b({_WD_RX}s?|{_KURZTAG})\b\.?{_BIS}({_WD_RX}s?|{_KURZTAG})\b\.?", spanne, t)
    if re.search(_WERKTAGS, t):
        out.update(range(5))
    if re.search(_WOCHENENDE, t):
        out.update((5, 6))
    out.update(_WD[w] for w in re.findall(rf"\b({_WD_RX})s?\b", t))
    if re.search(rf"\b{_KURZTAG}\b\.?{_UND}|{_UND}\b{_KURZTAG}\b|\b{_JEDE}\s+{_KURZTAG}\b", t):  # einzeln wäre „so“ oder „do“ zu oft etwas anderes
        out.update(_WD_SHORT[w] for w in re.findall(rf"\b({_KURZTAG})\b", t))
    return out


def _wochentage_in(t: str) -> tuple[set[int], str]:
    """→ (Wochentage ohne die ausgenommenen, Text ohne den „außer“-Teil)"""
    teile = re.split(r"\b(?:außer|ausser|ausgenommen|except(?:\s+on)?|(?:aber\s+)?nicht\s+(?:am|an|sonn|sams)\b|but\s+not(?:\s+on)?)", t, maxsplit=1)
    ja = _genannte(teile[0])
    if len(teile) == 1:
        return ja, t
    weg = _genannte(teile[1])
    if not weg:
        return ja, t  # „außer an Feiertagen“ → bleibt stehen und fällt unten auf
    return (ja or set(range(7))) - weg, teile[0] + " " + re.sub(rf"\b{_WD_RX}s?\b|{_WOCHENENDE}|{_WERKTAGS}|^\s*(?:am|an|dem|den)\b", " ", teile[1])


def _tagesteil(t: str) -> str:
    m = re.search(r"\b(?:morgens|vormittags?|nachmittags?|abends?|nachts?|afternoon|evening|night|pm|am(?=\s*$|\s*,))\b", t)
    return m.group() if m else ""


def _zeiten(t: str) -> list[time] | None:
    """Alle Uhrzeiten: „8 und 20 Uhr“, „7:30, 12:30 und 18:30“. None: Zu verschiedenen Tagen gehören verschiedene Zeiten – das sind zwei Aufträge."""
    out, davor, tage_bei, zeit_bei = [], "", [], []
    klar = re.search(r"\buhr\b|\d:\d\d|\b(?:um|at)\s+\d|\d\s*(?:am|pm)\b|o'clock", t)
    for i, x in enumerate(re.split(_UND, t)):
        x = x.strip()
        if _genannte(x) or re.search(_TAEGLICH, x):
            tage_bei.append(i)
        u = uhrzeit(x)
        if klar and (m := re.search(r"(?:^|\s)(\d{1,2}(?:[.:]\d{2})?)$", x)):  # „täglich 8“ in „täglich 8 und 20 Uhr“
            u = uhrzeit(f"{m.group(1)} uhr {_tagesteil(x) or davor}") or u
        if u:
            zeit_bei.append(i)
            davor = _tagesteil(x) or davor
            if u not in out:
                out.append(u)
    if len(out) > 1 and tage_bei and not (tage_bei[-1] <= zeit_bei[0] or tage_bei[0] >= zeit_bei[-1]):
        return None  # „werktags um 7 und am Wochenende um 9“
    return out


_ZEIT = r"(\d{1,2}(?::\d{2})?(?:\s*(?:am|pm))?)"


def _fenster(t: str) -> tuple[tuple[time, time] | None, str]:
    """„von 8 bis 20 Uhr“, „zwischen 9:00 und 17:00“, „ab 8 Uhr“ → ((von, bis), Text ohne das)"""
    m = re.search(rf"\b(?:von|zwischen|from|between)\s+{_ZEIT}\s*(?:uhr)?\s*(?:bis|und|to|and|until|-|–)\s*{_ZEIT}\s*(?:uhr)?", t) or re.search(rf"(?<![\d.]){_ZEIT}\s*(?:uhr)?\s*(?:-|–|bis)\s*{_ZEIT}\s*uhr", t)
    if not m:
        m = re.search(rf"\b(?:ab|from)\s+{_ZEIT}\s*(?:uhr)?(?!\s*\.)", t)
        a = uhrzeit(m.group(1) if re.search(r":|m$", m.group(1)) else m.group(1) + " uhr") if m else None
        return (None, t) if m is None or a is None else ((a, time(23, 59)), t[:m.start()] + " " + t[m.end():])
    a, b = (uhrzeit(x if re.search(r":|m$", x) else x + " uhr") for x in m.groups())
    if a is None or b is None:
        return None, t
    return (a, time(23, 59) if b == time(0) else b), t[:m.start()] + " " + t[m.end():]  # „bis 24 Uhr“


def _abstand(t: str) -> tuple[float, str] | None:
    """„alle 2 Stunden“, „jeden zweiten Tag“, „zweiwöchentlich“, „vierteljährlich“ → (Anzahl, Einheit)"""
    if m := re.search(rf"\b(?:alle|every)\s+(?!second\s+(?:{_WD_RX}|day|week|month|hour))(?:{_N}\s*)?{_UNIT_RX}(?:\s*(?:und\s+|and\s+)?{_N}\s*{_UNIT_RX})?", t):
        n, u = _zahl(m.group(1)) if m.group(1) else 1.0, _unit(m.group(2))
        if m.group(3):  # „alle 2 Stunden und 30 Minuten“
            v = _unit(m.group(4))
            if u not in _UNIT or v not in _UNIT:
                return None
            return (n * _UNIT[u] + _zahl(m.group(3)) * _UNIT[v]) / 60, "m"
        return None if n == 1 and u in ("w", "monat", "jahr") else (n, u)
    for rx, n, u in ((r"\b(?:jede\s+halbe\s+stunde|halbstündlich|every\s+half\s+(?:an\s+)?hour)\b", 30, "m"), (r"\b(?:jede\s+viertelstunde|viertelstündlich|every\s+quarter\s+(?:of\s+an\s+)?hour)\b", 15, "m"),
                     (r"\b(?:stündlich|jede\s+(?:volle\s+)?stunde|hourly)\b", 1, "h"), (r"\b(?:jede\s+minute|minütlich)\b", 1, "m"),
                     (r"\b(?:zweiwöchentlich|14-?tägig|vierzehntägig|biweekly|fortnightly|every\s+fortnight)\b", 14, "d"),
                     (r"\b(?:vierteljährlich|quartalsweise|jedes\s+quartal|quarterly|every\s+quarter)\b", 3, "monat"), (r"\b(?:halbjährlich|half-yearly)\b", 6, "monat")):
        if re.search(rx, t):
            return n, u
    if (m := re.search(rf"\b{_JEDE}\s+({_ORD_RX})\s+(tag|day|woche|week|monat|month|stunde|hour)\b(?!\s+{_IM_MONAT})", t)) and _ord(m.group(1)) > 1:
        return _ord(m.group(1)), _unit(m.group(2))
    return None


def _ord(w: str) -> int:
    return _ORD[w] if w in _ORD else _ORD[re.sub(r"[nrs]$", "", w)]


def _cronplan(zeiten: list[time], dom="*", mon="*", wd="*") -> str | None:
    """Mehrere Uhrzeiten gehen in einem Zeitplan nur, wenn die Minuten gleich sind."""
    if len({z.minute for z in zeiten}) != 1:
        return None
    return f"{zeiten[0].minute} {','.join(str(z.hour) for z in sorted(zeiten))} {dom} {mon} {wd}"


def _wd_feld(tage: set[int]) -> str:
    nrs = sorted((d + 1) % 7 for d in tage)
    return "*" if len(nrs) == 7 else "1-5" if nrs == [1, 2, 3, 4, 5] else ",".join(map(str, nrs))


def _im_takt(n: float, u: str, tage: set[int], fenster, t: str) -> str | None:
    """Mehrmals am Tag: „alle 30 Minuten zwischen 9 und 17 Uhr“, „werktags stündlich“"""
    mins = round(n * _UNIT[u] / 60)
    if mins < 1:
        return None
    if (m := re.search(r"\bminute\s+(\d{1,2})\b", t)) and mins == 60 and not fenster and int(m.group(1)) < 60:
        return f"{int(m.group(1))} * * * {_wd_feld(tage) if tage else '*'}"
    if not fenster and not tage:
        if u == "h" and n == 1 and not re.search(r"\b(?:alle|every)\s+(?:1|eine)\b", t):
            return "0 * * * *"
        return f"every {mins}m" if mins % 60 else f"every {mins // 60}h" if mins % 1440 else f"every {mins // 1440}d"
    wd = _wd_feld(tage) if tage else "*"
    von, bis = fenster or (time(0), time(23, 59))
    if von >= bis:
        return None
    if mins % 60 == 0 and mins < 1440 and (bis.hour > von.hour):
        letzte = bis.hour if (bis.hour, bis.minute) >= (bis.hour, von.minute) else bis.hour - 1
        schritt = f"/{mins // 60}" if mins > 60 else ""
        return f"{von.minute} {f'{von.hour}-{letzte}' if fenster else '*'}{schritt} * * {wd}"
    if mins < 60 and 60 % mins == 0 and not von.minute and bis.minute in (0, 59):
        return f"*/{mins} {f'{von.hour}-{bis.hour - (not bis.minute)}' if fenster else '*'} * * {wd}"
    return None


def aus_text(text, jetzt: datetime | None = None) -> str | None:
    """Wiederholung in Worten → Zeitplan. None: keine Wiederholung oder nicht eindeutig (siehe wiederkehrend())."""
    t, jetzt = _norm(text), jetzt or datetime.now()
    if not wiederkehrend(t):
        return None
    ab = None
    if (m := re.search(rf"\b(?:ab|beginnend|starting|beginning)\s+({_DATUM})", t)) and (ab := zeit.tag(m.group(1), jetzt.date())):
        t = t[:m.start()] + " " + t[m.end():]
    abstand = _abstand(t)
    fenster, ohne_fenster = _fenster(t)
    if abstand and abstand[1] in ("s", "m", "h"):
        t = ohne_fenster
    elif fenster and fenster[1] != time(23, 59):  # „täglich von 8 bis 20 Uhr“ – und was genau dann?
        return None
    tage, t = _wochentage_in(t)
    ohne_spannen = re.sub(rf"\b(?:{_WD_RX}s?|{_KURZTAG})\b\.?{_BIS}(?:{_WD_RX}s?|{_KURZTAG})\b\.?", " ", t)
    if _HAKEN.search(ohne_spannen):
        return None

    if abstand and abstand[1] in ("s", "m", "h"):
        return _im_takt(*abstand, tage, fenster, t) if not ab else None
    zeiten = _zeiten(ohne_spannen)
    if zeiten is None:
        return None
    genannt = bool(zeiten)
    zeiten = zeiten or [time(8, 0)]

    def fest(n: int, tag_: int | None = None) -> str | None:
        """Fester Abstand in Tagen – ab dem ersten passenden Tag, an dem es noch nicht zu spät ist."""
        if len(zeiten) != 1:
            return None
        d = max(ab or jetzt.date(), jetzt.date())
        while (tag_ is not None and d.weekday() != tag_) or datetime.combine(d, zeiten[0]) <= jetzt:
            d += timedelta(days=1)
        return f"every {n}d at {zeiten[0]:%H:%M} from {d}"

    # „jeden ersten Montag im Monat“, „jeden zweiten Montag“
    if m := re.search(rf"\b({_ORD_RX})\s+({_WD_RX})\b(\s+{_IM_MONAT})?", t):
        n = _ord(m.group(1))
        if m.group(3) or n < 2:
            return _cronplan(zeiten, wd=f"{(_WD[m.group(2)] + 1) % 7}#{n or 'L'}") if not ab and len(tage) == 1 else None
        return fest(7 * n, _WD[m.group(2)]) if len(tage) == 1 else None
    if abstand and abstand[1] in ("d", "w"):
        n = round(abstand[0] * (7 if abstand[1] == "w" else 1))
        if len(tage) > 1 and n > 1 or n < 1 or abstand[0] % 1:
            return None
        if n > 1:
            return fest(n, *tage) if genannt or tage or ab else f"every {n}d"
    if abstand and abstand[1] == "monat" and abstand[0] > 1:
        n, d = int(abstand[0]), _monatstage(t)
        if 12 % n or tage or ab:
            return None
        erster = (ab or jetzt.date()).month if d or (ab or jetzt.date()).day <= 28 else (ab or jetzt.date()).month + 1
        return _cronplan(zeiten, dom=d or min((ab or jetzt.date()).day, 28), mon=",".join(map(str, sorted({(erster - 1 + i * n) % 12 + 1 for i in range(12 // n)}))))

    monate = {zeit._MON[x[:3]] for x in re.findall(rf"\b{_MON_RX}\b", t)}
    if len(monate) > 1:  # „am 15. im März und September“
        return _cronplan(zeiten, dom=_monatstage(t) or 1, mon=",".join(map(str, sorted(monate)))) if not ab and not tage else None
    jaehrlich = re.search(r"\b(?:jährlich|jedes\s+jahr|yearly|annually|every\s+year|each\s+year)\b", t)
    if jaehrlich or re.search(rf"\b{_JEDE}\s+(?:\d{{1,2}}\.\s?\d{{1,2}}\.|\d{{1,2}}\.\s*{_MON_RX}\b)", t):
        d = zeit.tag(t, jetzt.date())
        return _cronplan(zeiten, dom=d.day, mon=d.month) if d and not ab and not tage else None
    if re.search(rf"\b(?:monatlich|monthly|{_JEDE}\s+(?:monats?|month)|(?:im|pro|per|a)\s+(?:monat|month)|monatsende|monatsanfang|monatsersten)\b|\b(?:of|des|eines)\s+(?:the\s+|each\s+|every\s+)?(?:monats?|month)\b", t) \
            or re.search(rf"\b{_JEDE}\s+\d{{1,2}}(?:\.(?:\s|$)|st\b|nd\b|rd\b|th\b)", t):
        return _cronplan(zeiten, dom=_monatstage(t) or 1) if not ab and not tage else None
    if tage:
        if len(tage) == 7:
            return fest(1) if ab else _cronplan(zeiten)
        if ab:
            return fest(7, *tage) if len(tage) == 1 else None
        return _cronplan(zeiten, wd=_wd_feld(tage))
    if re.search(_TAEGLICH, t) or re.search(r"\bevery\s+1?\s*d(?:ay)?\b|\b(?:pro|a|per)\s+(?:tag|day)\b", t) or abstand and abstand[1] == "d":
        if not genannt and re.search(rf"\b{_JEDE}\s+(?:nacht|night)\b", t):
            zeiten = [time(22, 0)]
        return fest(1) if ab else _cronplan(zeiten)
    if re.search(rf"\b(?:wöchentlich|weekly|{_JEDE}\s+(?:woche|week)|(?:pro|a|per)\s+(?:woche|week))\b", t):
        return fest(7, None if ab else 0) if ab else _cronplan(zeiten, wd="1")
    return None


def _monatstage(t: str) -> str:
    """„am 1. und 15.“ → „1,15“, „am letzten Tag des Monats“ → „L“, nichts gesagt → „“"""
    if re.search(r"\bmonatsende\b|\b(?:letzte[nrm]?|last)\s+(?:tag|day)\b|\bende\s+(?:des|jedes|eines)\s+monats\b|\bend\s+of\s+(?:the|each|every)\s+month\b", t):
        return "L"
    tage = sorted({int(x) for x in re.findall(r"(?<![\d:.])(\d{1,2})\.(?!\s?\d)|(?<!\d)(\d{1,2})(?:st|nd|rd|th)\b", t) for x in x if x})
    return ",".join(map(str, tage)) if tage and all(1 <= x <= 31 for x in tage) else ""


# ================================================================== In Worten
_WORTE = {
    "de": {"und": " und ", "um": " um ", "von": " von {a} bis {b}", "täglich": "täglich", "werktags": "werktags", "wochenende": "am Wochenende", "außer": "täglich außer {t}", "spanne": "{a} bis {b}",
           "stunde": "jede volle Stunde", "minute": "stündlich um Minute {m}", "monat": "jeden Monat am {d}", "ultimo": "letzten Tag", "jahr": "jedes Jahr am {d}", "nte": "jeden {n} {t} im Monat",
           "monate": "am {d} im {m}", "einmal": "einmal am {d} um {u}", "zweiter": "jeden zweiten Tag", "tage": "alle {n} Tage", "wochen": "alle {n} Wochen {t}", "woche": "{t}",
           "ord": {1: "ersten", 2: "zweiten", 3: "dritten", 4: "vierten", 5: "fünften", 0: "letzten"}, "datum": "%d.%m.%Y",
           "einheit": {"m": ("jede Minute", "alle {n} Minuten"), "h": ("jede Stunde", "alle {n} Stunden"), "d": ("jeden Tag", "alle {n} Tage")}},
    "en": {"und": " and ", "um": " at ", "von": " from {a} to {b}", "täglich": "daily", "werktags": "on weekdays", "wochenende": "on weekends", "außer": "daily except {t}", "spanne": "{a} to {b}",
           "stunde": "every hour", "minute": "hourly at minute {m}", "monat": "every month on the {d}", "ultimo": "last day", "jahr": "every year on {d}", "nte": "every {n} {t} of the month",
           "monate": "on the {d} in {m}", "einmal": "once on {d} at {u}", "zweiter": "every other day", "tage": "every {n} days", "wochen": "every {n} weeks on {t}", "woche": "on {t}",
           "ord": {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 0: "last"}, "datum": "%Y-%m-%d",
           "einheit": {"m": ("every minute", "every {n} minutes"), "h": ("every hour", "every {n} hours"), "d": ("every day", "every {n} days")}},
}
_TAGE_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONATE_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def _reihe(xs: list[str], und: str) -> str:
    return (", ".join(xs[:-1]) + und if len(xs) > 1 else "") + xs[-1]


def in_worten(plan: str, sprache: str = "de") -> str:
    """„täglich um 08:00“, „montags und freitags um 18:00“, „alle 2 Wochen montags um 09:00“, „einmal am 24.12.2026 um 09:00“. Unlesbares kommt unverändert zurück."""
    s = " ".join(str(plan or "").split())
    en = sprache != "de"
    w = _WORTE["en" if en else "de"]

    def namen(tage: list[int]) -> list[str]:  # 0 = Montag
        return [_TAGE_EN[d] + "s" if en else TAGE[d].lower() + "s" for d in tage]
    try:
        if m := re.fullmatch(r"(?:every|alle)\s+(\d+)\s*(\w*)", s, re.I):
            n, u = int(m.group(1)), {"s": "h", "t": "d"}.get((m.group(2) or "m")[0].lower(), (m.group(2) or "m")[0].lower())
            return w["einheit"][u][n != 1].format(n=n)
        if m := _FEST.fullmatch(s.lower()):
            n, d = int(m.group(1)), date.fromisoformat(m.group(4))
            um = w["um"] + f"{int(m.group(2)):02d}:{m.group(3)}"
            if d > date.today() + timedelta(days=n):
                um += (" starting " if en else " ab ") + d.strftime(w["datum"])
            if n % 7 == 0:
                t = namen([d.weekday()])[0]
                return (w["woche"].format(t=t) if n == 7 else w["wochen"].format(n=n // 7, t=t)) + um
            return (w["täglich"] if n == 1 else w["zweiter"] if n == 2 else w["tage"].format(n=n)) + um
        if re.match(r"(?:at|am|um)\s", s, re.I):
            d = zeit.zeitpunkt(s.split(None, 1)[1])
            return w["einmal"].format(d=d.strftime(w["datum"]), u=f"{d:%H:%M}") if d else s
        p = _KURZ.get(s.lower(), s).lower().split()
        if len(p) != 5:
            return s
        mi, h, dom, mon, wd = p
        # Uhrzeit(en)
        if mi.isdigit() and h == "*":
            wann, um = w["stunde"] if mi == "0" else w["minute"].format(m=mi), ""
        elif (m := re.fullmatch(r"\*/(\d+)", mi)) and (f := re.fullmatch(r"\*|(\d+)-(\d+)", h)):
            wann = w["einheit"]["m"][m.group(1) != "1"].format(n=m.group(1))
            um = w["von"].format(a=f"{int(f.group(1)):02d}:00", b=f"{int(f.group(2)) + 1:02d}:00") if f.group(1) else ""
        elif mi.isdigit() and (f := re.fullmatch(r"(?:\*|(\d+)-(\d+))(?:/(\d+))?", h)):
            n = int(f.group(3) or 1)
            wann = w["einheit"]["h"][n != 1].format(n=n)
            letzte = int(f.group(2)) - (int(f.group(2)) - int(f.group(1))) % n if f.group(1) else 0
            um = w["von"].format(a=f"{int(f.group(1)):02d}:{int(mi):02d}", b=f"{letzte:02d}:{int(mi):02d}") if f.group(1) else ""
        elif mi.isdigit() and re.fullmatch(r"\d+(?:,\d+)*", h):
            wann, um = "", w["um"] + _reihe([f"{int(x):02d}:{int(mi):02d}" for x in h.split(",")], w["und"])
        else:
            return s
        # Tag(e)
        if (dom, mon, wd) == ("*", "*", "*"):
            return wann + um if wann else w["täglich"] + um
        if (dom, mon) == ("*", "*"):
            tage, nte = _wochentage(wd)
            tage = sorted((d - 1) % 7 for d in tage)
            if nte:
                if tage or wann:
                    return s
                was = _reihe([w["nte"].format(n=w["ord"][n], t=_TAGE_EN[(d - 1) % 7] if en else TAGE[(d - 1) % 7]) for d, n in nte], w["und"])
            elif tage == [0, 1, 2, 3, 4]:
                was = w["werktags"]
            elif tage == [5, 6]:
                was = w["wochenende"]
            elif len(tage) == 6:
                was = w["außer"].format(t=namen([({*range(7)} - {*tage}).pop()])[0])
            elif len(tage) > 2 and tage == list(range(tage[0], tage[-1] + 1)):
                a, b = namen([tage[0], tage[-1]])
                was = w["spanne"].format(a=a, b=b)
            else:
                was = ("on " if en else "") + _reihe(namen(tage), w["und"])
            return f"{wann}{um}, {was}" if wann else was + um
        if wann or wd != "*":
            return s
        tage, letzter = _tage(dom)
        if dom.startswith("*"):
            return s
        if mon.isdigit() and not letzter and len(tage) == 1:
            d, m_ = tage.pop(), int(mon)
            return w["jahr"].format(d=f"{_MONATE_EN[m_ - 1]} {d}" if en else f"{d}. {MONATE[m_ - 1]}") + um
        ds = _reihe([f"{d}{_endung(d)}" if en else f"{d}." for d in sorted(tage)] + ([w["ultimo"]] if letzter else []), w["und"])
        if mon == "*":
            return w["monat"].format(d=ds) + um
        monate = sorted(_feld(mon, 1, 12))
        return w["monate"].format(d=ds, m=_reihe([(_MONATE_EN if en else MONATE)[x - 1] for x in monate], w["und"])) + um
    except (ValueError, KeyError, IndexError, TypeError):
        return s


def _endung(n: int) -> str:
    return "th" if 10 < n % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
