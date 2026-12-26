"""Zeitangaben verstehen und ausgeben, wie man sie sagt: „morgen um halb neun“, „24.12.“, „in 20 Minuten“, „jeden Montag 7 Uhr“.

tag() → Datum · uhrzeit() → Uhrzeit · zeitpunkt() → beides · dauer() → Zeitspanne · wiederholung() → Cron-Zeitplan.
Alles ohne KI, rein aus dem Text. Was nicht eindeutig zu verstehen ist, ergibt None – geraten wird nicht.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta

TAGE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")

_WD = {"montag": 0, "monday": 0, "dienstag": 1, "tuesday": 1, "mittwoch": 2, "wednesday": 2, "donnerstag": 3, "thursday": 3, "freitag": 4, "friday": 4,
       "samstag": 5, "sonnabend": 5, "saturday": 5, "sonntag": 6, "sunday": 6}
_WD_SHORT = {"mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6, "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_WD_RX = r"(?:" + "|".join(_WD) + r")"
_MON = {"jan": 1, "jän": 1, "feb": 2, "mär": 3, "mae": 3, "mar": 3, "apr": 4, "mai": 5, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "okt": 10, "oct": 10,
        "nov": 11, "dez": 12, "dec": 12}
_MON_RX = r"(jan(?:uar|uary)?|jänner|feb(?:ruar|ruary)?|märz?|maerz|mar(?:ch)?|apr(?:il)?|mai|may|jun[ie]?|jul[iy]?|aug(?:ust)?|sept?(?:ember)?|okt(?:ober)?|" \
          r"oct(?:ober)?|nov(?:ember)?|dez(?:ember)?|dec(?:ember)?)"
_REL = {"vorgestern": -2, "gestern": -1, "yesterday": -1, "heute": 0, "today": 0, "übermorgen": 2, "morgen": 1, "tomorrow": 1}
_NUM = {"ein": 1, "eine": 1, "einen": 1, "einer": 1, "einem": 1, "eins": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
        "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "fünfzehn": 15, "zwanzig": 20, "dreißig": 30, "vierzig": 40, "fünfundvierzig": 45, "sechzig": 60,
        "neunzig": 90, "halbe": .5, "halben": .5, "anderthalb": 1.5, "eineinhalb": 1.5, "zweieinhalb": 2.5, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3}
_N = r"(\d+(?:[.,]\d+)?|" + "|".join(sorted(_NUM, key=len, reverse=True)) + r")"
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_UNIT_RX = r"(sekunden?|sek|seconds?|minuten?|minutes?|mins?|stunden?|std|hours?|tage?n?|days?|wochen?|weeks?|monate?n?|months?|jahre?n?|years?|[smhdw])\b\.?"


def _norm(text) -> str:
    t = re.sub(r",(?!\d)|(?<!\d),", ", ", str(text or "").lower().replace("uebermorgen", "übermorgen"))
    return " ".join(t.split())


def _unit(u: str) -> str:
    """Wort für eine Zeiteinheit → s, m, h, d, w, monat, jahr"""
    return ("monat" if u.startswith(("mona", "month")) else "jahr" if u[0] in "jy" else "h" if u.startswith(("st", "h")) else "d" if u[0] in "td" else u[0])


def _zahl(w: str) -> float:
    return float(_NUM[w]) if w in _NUM else float(w.replace(",", "."))


def _dauer(t: str) -> tuple[timedelta, int] | None:
    """(Spanne, ganze Monate) – Monate und Jahre sind unterschiedlich lang und zählen deshalb getrennt."""
    t = re.sub(r"\b(?:einer|eine|einen|ein)\s+(halbe[nr]?)\b", "halbe", t)
    t = re.sub(r"\b(?:einer?\s+)?viertelstunde\b", "15 minuten", re.sub(r"\b(?:einer?\s+)?dreiviertelstunde\b", "45 minuten", t))
    t = re.sub(r"\bhalbstunde\b|\bhalbe[nr]? stunde\b", "30 minuten", t)
    t = re.sub(r"(\d)\s*h\s*(\d{1,2})\b(?!\s*[a-z])", r"\1 h \2 m", t)
    secs, months, seen = 0.0, 0.0, False
    for m in re.finditer(rf"(?<![\w.,:]){_N}\s*{_UNIT_RX}", t):
        n, u = _zahl(m.group(1)), _unit(m.group(2))
        seen = True
        if u in ("monat", "jahr"):
            months += n * (12 if u == "jahr" else 1)
        else:
            secs += n * _UNIT[u]
    return (timedelta(seconds=secs + (months % 1) * 30 * 86400), int(months)) if seen else None


def dauer(text) -> timedelta | None:
    """„20 Minuten“, „1,5 h“, „eine halbe Stunde“, „1 Stunde 20 Minuten“ → Zeitspanne."""
    d = _dauer(_norm(text))
    return None if d is None else d[0] + timedelta(days=30 * d[1])


def _monate(d: date, n: int) -> date:
    """n Monate weiter – der 31. wird notfalls zum letzten Tag des Monats."""
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return d.replace(year=y, month=m + 1, day=min(d.day, calendar.monthrange(y, m + 1)[1]))


def plus(ts: float, art: str, n: int) -> float:
    """Wiederholung ausrechnen: art = daily, weekly, monthly, yearly. Der 31. und der 29.2. fallen nie aus, sondern rutschen auf den Monatsletzten."""
    d = datetime.fromtimestamp(ts)
    if art in ("daily", "weekly"):
        return (d + timedelta(days=n * (7 if art == "weekly" else 1))).timestamp()
    return _monate(d, n * (12 if art == "yearly" else 1)).timestamp()


def _jahr(y: str) -> int:
    return int(y) if len(y) == 4 else 2000 + int(y)


def _next_year(mon: int, day: int, heute: date) -> date | None:
    """Tag ohne Jahr → das nächste Mal, dass es ihn gibt."""
    for y in range(heute.year, heute.year + 9):
        try:
            d = date(y, mon, day)
        except ValueError:
            continue
        if d >= heute:
            return d
    return None


def tag(text, heute: date | None = None) -> date | None:
    """Datum aus Text: „2026-12-24“, „24.12.“, „24. Dezember“, „morgen“, „nächsten Montag“, „in 3 Tagen“, „vor 2 Wochen“."""
    heute = heute or date.today()
    t = _norm(text)
    try:
        if m := re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", t):
            return date(*map(int, m.groups()))
        if m := re.search(r"(?<![\d.:])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2}(?![\d:.]|\s*uhr))?", t):
            d, mo, y = m.groups()
            return date(_jahr(y), int(mo), int(d)) if y else _next_year(int(mo), int(d), heute)
        if m := re.search(rf"(?<![\d:])(\d{{1,2}})\.?\s*{_MON_RX}\b\.?(?:\s+(\d{{4}}))?", t):
            mo = _MON[m.group(2)[:3]]
            return date(int(m.group(3)), mo, int(m.group(1))) if m.group(3) else _next_year(mo, int(m.group(1)), heute)
        if m := re.search(rf"\b{_MON_RX}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", t):  # englisch: „December 24, 2026“
            mo = _MON[m.group(1)[:3]]
            return date(int(m.group(3)), mo, int(m.group(2))) if m.group(3) else _next_year(mo, int(m.group(2)), heute)
    except ValueError:
        return None
    wd = _wochentag(t)
    if wd is not None:
        ahead = (wd - heute.weekday()) % 7
        if re.search(r"\b(?:letzte[nrms]?|vergangene[nrms]?|last)\b", t):
            return heute - timedelta(days=(heute.weekday() - wd) % 7 or 7)
        if re.search(r"\b(?:nächste|kommende|next)[nrms]?\s+woche\b|\bnext week\b", t):
            return heute + timedelta(days=7 - heute.weekday() + wd)
        if ahead == 0 and re.search(r"\b(?:nächste|kommende)[nrms]?\b|\bnext\b", t):
            ahead = 7
        if m := re.search(rf"\bin\s+{_N}\s*wochen?\b", t):
            ahead += 7 * int(_zahl(m.group(1)))
        return heute + timedelta(days=ahead)
    for w, n in _REL.items():
        if re.search(rf"\b{w}\b", t):
            return heute + timedelta(days=n)
    if re.search(r"\b(?:nächste|kommende)[nr]?\s+woche\b|\bnext week\b", t):
        return heute + timedelta(days=7)
    if re.search(r"\b(?:nächste|kommende)[nr]?\s+monat\b|\bnext month\b", t):
        return _monate(heute, 1)
    if m := re.search(r"\b(in|vor|ago)\b", t):
        d = _dauer(t)
        if d and (d[0].days or d[1]):
            sign = 1 if m.group(1) == "in" else -1
            return _monate(heute, sign * d[1]) + timedelta(days=sign * d[0].days)
    return None


def _wochentag(t: str) -> int | None:
    if m := re.search(rf"\b({_WD_RX})s?\b", t):
        return _WD[m.group(1)]
    if m := re.match(r"(?:am |on )?(mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)(?:\.|,|$|(?=\s+(?:um\b|\d)))", t):
        return _WD_SHORT[m.group(1)]
    return None


_H = r"(\d{1,2}|" + "|".join(w for w in _NUM if 1 <= _NUM[w] <= 12 and len(w) > 2 and w not in ("eine", "einen", "einer", "einem", "one", "two", "three")
                              and _NUM[w] == int(_NUM[w])) + r")"
_PARTS = (("mitternacht|midnight", 0), ("mittags?|noon", 12), ("vormittags?", 10), ("nachmittags?|afternoon", 15), ("abends?|evening", 19),
          ("nachts?|night", 22), ("früh|morgens|am morgen|in der früh|morning", 8))


def uhrzeit(text) -> time | None:
    """Uhrzeit aus Text: „9:30“, „9 Uhr“, „halb neun“, „viertel nach acht“, „8 Uhr abends“, „mittags“."""
    t = _norm(text)
    h, mi = None, 0
    if m := re.search(r"(?<![\d.:])(\d{1,2}):(\d{2})(?!\d)", t) or re.search(r"(?<![\d.])(\d{1,2})\.(\d{2})\s*uhr\b", t):
        h, mi = int(m.group(1)), int(m.group(2))
    elif m := re.search(rf"\b{_H}\s*(?:minuten\s*)?(vor|nach)\s+(halb\s+)?{_H}\b", t):  # „zehn vor acht“, „fünf nach halb neun“
        off = int(_zahl(m.group(1))) * (-1 if m.group(2) == "vor" else 1) - (30 if m.group(3) else 0)
        h, mi = divmod((int(_zahl(m.group(4))) * 60 + off) % 1440, 60)
    elif m := re.search(rf"\b(halb|dreiviertel|viertel\s+(?:vor|nach)|viertel)\s+{_H}\b", t):
        off = {"halb": -30, "dreiviertel": -15, "viertel vor": -15, "viertel nach": 15, "viertel": -45}[" ".join(m.group(1).split())]
        h, mi = divmod((int(_zahl(m.group(2))) * 60 + off) % 1440, 60)
    elif m := re.search(rf"\b{_H}\s*(?:uhr|h\b|o'clock)(?:\s*(?:und\s+)?(\d{{1,2}})(?!\s*\.|\d|\s*(?:tag|woch|stund|minut)))?", t):
        h, mi = int(_zahl(m.group(1))), int(m.group(2) or 0)
    elif m := re.search(r"\b(\d{1,2})\s*(am|pm)\b(?!\s+\d)", t):
        h = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" else 0)
        return time(h, 0) if h < 24 else None
    elif m := re.search(rf"\b(?:um|ab|gegen|at)\s+{_H}\b(?!\s*[.:]?\d|\s*{_UNIT_RX})", t):
        h = int(_zahl(m.group(1)))
    if h is None:
        for rx, hour in _PARTS:
            if re.search(rf"\b(?:{rx})\b", t):
                return time(hour, 0)
        return None
    if 1 <= h < 12 and (re.search(r"\b(?:abends?|nachmittags?|evening|afternoon|pm)\b", t) or h >= 9 and re.search(r"\bnachts?\b", t)):
        h += 12
    if h == 24 and mi == 0:
        h = 0
    return time(h, mi) if h < 24 and mi < 60 else None


def zeitpunkt(text, jetzt: datetime | None = None, stunde: int | None = 9) -> datetime | None:
    """Tag und Uhrzeit aus Text. Ohne Uhrzeit gilt stunde (None: dann lieber nichts). Ohne Tag: das nächste Mal, dass es so spät ist."""
    jetzt = jetzt or datetime.now()
    raw = str(text or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{1,2}:\d{2}", raw):  # ISO, auch mit Zeitzone
        try:
            d = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", re.sub(r"(?<=[T ])(\d):", r"0\1:", raw)))
            return d.astimezone().replace(tzinfo=None) if d.tzinfo else d
        except ValueError:
            pass
    t = _norm(raw)
    if not t:
        return None
    u = uhrzeit(t)
    if re.search(r"\bin\b", t) and (span := _dauer(t)):  # „in 20 Minuten“, „in 3 Tagen um 9 Uhr“
        if span[0].days or span[1]:
            d = tag(t, jetzt.date())
            if d:
                return datetime.combine(d, u or jetzt.time().replace(second=0, microsecond=0))
        elif span[0]:
            return jetzt + span[0]
    d = tag(t, jetzt.date())
    if d is None and u is None:
        return None
    if d is None:
        at = datetime.combine(jetzt.date(), u)
        return at if at > jetzt else at + timedelta(days=1)
    if u is None:
        if stunde is None:
            return None
        u = time(stunde, 0)
    return datetime.combine(d, u)


def wiederholung(text) -> str | None:
    """„täglich um 8“, „jeden Montag und Freitag 18 Uhr“, „werktags 7:30“, „alle 2 Stunden“, „am 1. jedes Monats“ → Zeitplan."""
    t = _norm(text)
    if m := re.search(rf"\b(?:alle|every)\s+(?:{_N}\s*)?{_UNIT_RX}", t):
        n, key = _zahl(m.group(1)) if m.group(1) else 1, _unit(m.group(2))
        if key not in _UNIT:
            return None
        mins = int(n * _UNIT[key] / 60)
        if key == "d" and n == 1 and uhrzeit(t):
            return _cron(uhrzeit(t))
        if mins < 1:
            return None
        return f"every {mins}m" if mins % 60 else f"every {mins // 60}h" if mins % 1440 else f"every {mins // 1440}d"
    if re.search(r"\b(?:stündlich|jede\s+(?:volle\s+)?stunde|hourly|every hour)\b", t):
        return "0 * * * *"
    if re.search(r"\b(?:jede\s+minute|every minute)\b", t):
        return "every 1m"
    if re.search(r"\b(?:jede\s+halbe\s+stunde|halbstündlich)\b", t):
        return "every 30m"
    u = uhrzeit(t) or time(8, 0)
    if re.search(r"\b(?:werktags|wochentags|werktäglich|weekdays?|mo\w*\s*(?:-|–|bis)\s*fr\w*|jeden\s+werktag)\b", t):
        return _cron(u, days="1-5")
    if re.search(r"\b(?:jedes|am|every)\s+wochenende\b|\bwochenends\b|\bweekends?\b", t):
        return _cron(u, days="0,6")
    days = sorted({_WD[w] for w in re.findall(rf"\b({_WD_RX})s?\b", t)} |
                  ({_WD_SHORT[w] for w in re.findall(r"\b(mo|di|mi|do|fr|sa|so)\b\.?", t)} if re.search(r"\b(?:mo|di|mi|do|fr|sa|so)\b\.?\s*(?:,|/|\+|&|und\b)", t) else set()))
    if days and re.search(rf"\b(?:jede[nrms]?|immer|every|wöchentlich|weekly)\b|\b{_WD_RX}s\b|,|/|\bund\b|&|\+", t):
        return _cron(u, days=",".join(str((d + 1) % 7) for d in days))
    if re.search(r"\b(?:monatlich|monthly|jede[nrsm]?\s+monats?|every month)\b", t) or re.search(r"\bjede[nrm]\s+\d{1,2}\.(?:\s|$)", t):
        m = re.search(r"(?<![\d:])(\d{1,2})\.(?!\d)", t)
        dom = int(m.group(1)) if m else 1
        return _cron(u, dom=dom) if 1 <= dom <= 31 else None
    if re.search(r"\b(?:jährlich|jedes\s+jahr|yearly|every year)\b", t):
        d = tag(t)
        return f"{u.minute} {u.hour} {d.day} {d.month} *" if d else None
    if re.search(r"\b(?:täglich|jeden\s+tag|jeden\s+(?:morgen|abend|mittag|vormittag|nachmittag)|daily|every day|every morning|every evening)\b", t):
        if m := re.search(r"\bjeden\s+(morgen|abend|mittag|vormittag|nachmittag)\b", t):
            has = re.search(r"\d|\bhalb\b|\bviertel\b", t)
            u = u if has else time({"morgen": 8, "abend": 19, "mittag": 12, "vormittag": 10, "nachmittag": 15}[m.group(1)], 0)
        return _cron(u)
    if days and re.search(r"\b(?:wöchentlich|weekly)\b", t):
        return _cron(u, days=str((days[0] + 1) % 7))
    if re.search(r"\b(?:wöchentlich|jede\s+woche|weekly|every week)\b", t):
        return _cron(u, days="1")
    return None


def _cron(u: time, days: str = "*", dom="*") -> str:
    return f"{u.minute} {u.hour} {dom} * {days}"


# ------------------------------------------------------------------ Ausgeben
def lang(d: date) -> str:
    """„Donnerstag, 24. Dezember 2026“"""
    return f"{TAGE[d.weekday()]}, {d.day}. {MONATE[d.month - 1]} {d.year}"


def abstand(d: date, heute: date | None = None) -> str:
    n = (d - (heute or date.today())).days
    if n in (0, 1, 2, -1, -2):
        return {0: "heute", 1: "morgen", 2: "übermorgen", -1: "gestern", -2: "vorgestern"}[n]
    weeks = f" ({abs(n) // 7} Wochen" + (f" und {abs(n) % 7} Tage" if abs(n) % 7 else "") + ")" if abs(n) >= 14 else ""
    return (f"in {n} Tagen" if n > 0 else f"vor {-n} Tagen") + weeks


def wann(ts: float, jetzt: float | None = None) -> str:
    """Zeitpunkt kurz und menschlich: „heute 18:00“, „morgen 08:00“, „Mo, 28.12. 09:00“."""
    d = datetime.fromtimestamp(ts)
    now = datetime.fromtimestamp(jetzt) if jetzt is not None else datetime.now()
    n = (d.date() - now.date()).days
    day = {0: "heute", 1: "morgen", -1: "gestern"}.get(n) or f"{TAGE[d.weekday()][:2]}, {d.day:02d}.{d.month:02d}." + (str(d.year) if d.year != now.year else "")
    return f"{day} {d:%H:%M}"


def _hm(h: str, m: str) -> str:
    return f"{int(h):02d}:{int(m):02d}"


def plan_text(schedule: str) -> str:
    """Zeitplan in Worten: „täglich um 08:00“, „montags und freitags um 18:00“, „alle 30 Minuten“, „einmal am 24.12.2026 um 09:00“."""
    s = " ".join(str(schedule or "").split())
    if m := re.fullmatch(r"(?:every|alle)\s+(\d+)\s*(\w*)", s, re.I):
        n, u = int(m.group(1)), (m.group(2) or "m")[0].lower()
        one, many = {"m": ("Minute", "Minuten"), "h": ("Stunde", "Stunden"), "s": ("Stunde", "Stunden"), "d": ("Tag", "Tage"), "t": ("Tag", "Tage")}.get(u, ("", ""))
        return s if not one else f"jede{'n' if one == 'Tag' else ''} {one}" if n == 1 else f"alle {n} {many}"
    if re.match(r"(?:at|am|um)\s", s, re.I):
        d = zeitpunkt(s.split(None, 1)[1])
        return f"einmal am {d:%d.%m.%Y} um {d:%H:%M}" if d else s
    p = s.split()
    if len(p) != 5:
        return s
    mi, h, dom, mon, wd = p
    if mi.isdigit() and h == "*" and (dom, mon, wd) == ("*", "*", "*"):
        return "jede volle Stunde" if mi == "0" else f"stündlich um Minute {mi}"
    if not (mi.isdigit() and re.fullmatch(r"\d+(?:,\d+)*", h)):
        return s
    at = " und ".join(_hm(x, mi) for x in h.split(","))
    if (dom, mon, wd) == ("*", "*", "*"):
        return f"täglich um {at}"
    if (dom, mon) == ("*", "*"):
        if wd in ("1-5", "1,2,3,4,5"):
            return f"werktags um {at}"
        if wd in ("0,6", "6,0", "6,7", "6-7"):
            return f"am Wochenende um {at}"
        if re.fullmatch(r"\d(?:,\d)*", wd):
            names = [TAGE[(int(x) - 1) % 7].lower() + "s" for x in wd.split(",")]
            return (", ".join(names[:-1]) + " und " if len(names) > 1 else "") + names[-1] + f" um {at}"
    if dom.isdigit() and wd == "*":
        if mon == "*":
            return f"jeden Monat am {dom}. um {at}"
        if mon.isdigit() and 1 <= int(mon) <= 12:
            return f"jedes Jahr am {dom}. {MONATE[int(mon) - 1]} um {at}"
    return s
