"""Kalender: Termine des Nutzers + alles, was Flexano automatisch macht.

Flexano kennt die nächsten Termine (stehen in seiner Anweisung), erinnert rechtzeitig,
und geplante Automatik-Aufgaben pausieren während Einträgen mit „Automatik pausieren“ (z. B. Urlaub).
"""
from __future__ import annotations

import math
import time
import uuid
from datetime import datetime, timedelta

from . import store, zeit
from .config import settings
from .fehler import Eingabefehler
from .i18n import t as _t

store.q("""CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, title TEXT, start REAL, end REAL, all_day INTEGER, notes TEXT,
           kind TEXT, remind_min INTEGER, repeat TEXT, pause_auto INTEGER, source TEXT, created REAL, reminded REAL)""")

KINDS = {"termin": "Termin", "erinnerung": "Erinnerung", "urlaub": "Urlaub / frei", "fokus": "Fokus-Zeit", "geburtstag": "Geburtstag", "aufgabe": "Aufgabe"}


def _ts(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    v = str(v or "").strip()
    d = zeit.zeitpunkt(v, stunde=0)  # versteht auch „morgen 14 Uhr“, „24.12.“, „nächsten Montag“
    if d is None:
        raise Eingabefehler(_t("Datum nicht verstanden: {wert} (so geht es: 2026-11-05 14:30)", wert=v))
    return d.timestamp()


def save(ev: dict) -> dict:
    eid = ev.get("id") or uuid.uuid4().hex[:10]
    start = _ts(ev["start"])
    if not ev.get("id"):  # gleichen Termin nicht doppelt anlegen
        dup = store.q("SELECT id FROM events WHERE lower(title)=lower(?) AND abs(start-?) < 60", (str(ev.get("title") or "Termin")[:200], start), one=True)
        if dup:  # vorhandenen Eintrag ergänzen statt überschreiben
            eid = dup["id"]
            old = get(eid) or {}
            ev = {**old, **{k: v for k, v in ev.items() if v not in (None, "") and k not in ("id",)}}
            ev["title"] = old.get("title") or ev.get("title")
    all_day = 1 if ev.get("all_day") else 0
    end = _ts(ev["end"]) if ev.get("end") else (start + 86400 - 1 if all_day else start + 3600)
    if end < start:  # nur eine Uhrzeit als Ende („bis 16:00“) meint den Tag des Beginns
        e, d0 = datetime.fromtimestamp(end), datetime.fromtimestamp(start)
        end = e.replace(year=d0.year, month=d0.month, day=d0.day).timestamp()
        end = end if end > start else start + 3600
    row = (str(ev.get("title") or "Termin")[:200], start, end, all_day, str(ev.get("notes") or "")[:4000], ev.get("kind") or "termin",
           int(ev.get("remind_min") if ev.get("remind_min") not in (None, "") else (15 if not all_day else 0)),
           ev.get("repeat") or "", 1 if ev.get("pause_auto") else 0, ev.get("source") or "user")
    if store.q("SELECT id FROM events WHERE id=?", (eid,), one=True):
        store.q("UPDATE events SET title=?, start=?, end=?, all_day=?, notes=?, kind=?, remind_min=?, repeat=?, pause_auto=?, source=?, reminded=0 WHERE id=?", (*row, eid))
    else:
        store.q("INSERT INTO events(title,start,end,all_day,notes,kind,remind_min,repeat,pause_auto,source,id,created,reminded) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (*row, eid, time.time()))
    return get(eid)


def get(eid: str) -> dict | None:
    return store.q("SELECT * FROM events WHERE id=?", (eid,), one=True)


def delete(eid: str):
    store.q("DELETE FROM events WHERE id=?", (eid,))


PERIOD = {"daily": 1, "weekly": 7, "monthly": 28, "yearly": 365}  # kürzester Abstand in Tagen


def between(a: float, b: float) -> list[dict]:
    """Alle Einträge im Zeitraum, Wiederholungen ausgerechnet."""
    out = []
    for e in store.q("SELECT * FROM events WHERE start <= ? AND (repeat != '' OR end >= ?)", (b, a)):
        dur = e["end"] - e["start"]
        if e["repeat"] not in PERIOD:
            if e["end"] >= a:
                out.append({**e, "occ": e["start"]})
            continue
        n = max(0, int((a - dur - e["start"]) / 86400 / {"monthly": 31, "yearly": 366}.get(e["repeat"], PERIOD[e["repeat"]])) - 1)  # gleich in die Nähe springen
        for i in range(n, n + 6000):
            s = zeit.plus(e["start"], e["repeat"], i)
            if s > b:
                break
            if s + dur >= a:
                out.append({**e, "start": s, "end": s + dur, "occ": s})
    return sorted(out, key=lambda x: x["start"])


JE_TAG = 12  # so viele Läufe einer Aufgabe stehen höchstens an einem Tag


def _ab(plan: str, t: float, ziel: float) -> float | None:
    """Der erste Lauf ab diesem Zeitpunkt. „Alle 2 Stunden“ zählt dabei vom bekannten Lauf t aus weiter, nicht vom Ziel."""
    from .scheduler import next_run
    if t >= ziel:
        return t
    if not plan.strip().lower().startswith(("every", "alle")):
        return next_run(plan, ziel - 1)
    schritt = (next_run(plan, t) or 0) - t
    return t + math.ceil((ziel - t) / schritt) * schritt if schritt > 0 else None


def jobs_between(a: float, b: float) -> list[dict]:
    """Geplante Automatik-Aufgaben als Kalender-Einträge (zum Anzeigen): was noch kommt, und wann jede zuletzt lief.
    Von sehr häufigen Aufgaben stehen je Tag nur die ersten da – sonst wäre nach ein paar Tagen Schluss oder die Liste endlos."""
    from .scheduler import next_run
    out, jetzt = [], time.time()
    for j in store.jobs_all():
        if not j["enabled"]:
            continue
        zeiten = [j["last_run"]] if j["last_run"] and a <= j["last_run"] <= min(b, jetzt) else []
        t = j["next_run"] if (j["next_run"] or 0) > jetzt else next_run(j["schedule"], jetzt)
        t = _ab(j["schedule"], t, a) if t else None
        tag, n = None, 0
        while t and t <= b and len(zeiten) < 1000:
            heute = datetime.fromtimestamp(t).date()
            tag, n = heute, n + 1 if heute == tag else 1
            if n > JE_TAG:  # weiter am nächsten Tag
                t = _ab(j["schedule"], t, datetime.combine(heute + timedelta(days=1), datetime.min.time()).timestamp())
                continue
            zeiten.append(t)
            t = next_run(j["schedule"], t)
        out += [{"id": "job-" + j["id"], "job": j["id"], "title": j["name"], "start": t, "end": t + 900, "kind": "automatik",
                 "notes": j["prompt"], "all_day": 0} for t in zeiten]
    return sorted(out, key=lambda x: x["start"])


def free_slots(date: str, h0: int = 8, h1: int = 20, min_minutes: int = 30) -> list[tuple[float, float]]:
    """Freie Zeiten an einem Tag (zwischen h0 und h1 Uhr), ganztägige Einträge zählen nicht."""
    d = datetime.fromtimestamp(_ts(date))
    day0 = d.replace(hour=h0, minute=0, second=0).timestamp()
    day1 = d.replace(hour=h1, minute=0, second=0).timestamp()
    busy = sorted((e["start"], e["end"]) for e in between(day0, day1) if not e["all_day"])
    free, t = [], max(day0, -(-time.time() // 900) * 900) if d.date() == datetime.now().date() else day0  # heute: erst ab jetzt
    for s_, e_ in busy:
        if s_ >= t + min_minutes * 60:
            free.append((t, min(s_, day1)))
        t = max(t, e_)
    if day1 >= t + min_minutes * 60:
        free.append((t, day1))
    return free


def paused_now(ts: float | None = None) -> dict | None:
    ts = ts or time.time()
    for e in between(ts - 86400 * 2, ts + 1):
        if e["pause_auto"] and e["start"] <= ts <= e["end"]:
            return e
    return None


WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
REP = {"daily": "täglich", "weekly": "wöchentlich", "monthly": "monatlich", "yearly": "jährlich"}


def fmt(e: dict) -> str:
    s = datetime.fromtimestamp(e["start"])
    when = WT[s.weekday()] + s.strftime(" %d.%m.%Y") + ("" if e["all_day"] else s.strftime(" %H:%M") + datetime.fromtimestamp(e["end"]).strftime("–%H:%M"))
    extra = (" (Automatik pausiert)" if e.get("pause_auto") else "") + (f" [{REP.get(e['repeat'], e['repeat'])}]" if e.get("repeat") else "")
    extra += f" · Erinnerung {e['remind_min']} Min. vorher" if e.get("remind_min") else ""
    return f"{when} · {e['title']} ({KINDS.get(e['kind'], e['kind'])}){extra}" + (f" – {e['notes'][:120]}" if e.get("notes") else "")


def upcoming_text(days: int = 3) -> str:
    now = time.time()
    evs = between(now, now + days * 86400)
    if not evs:
        return ""
    return "\n".join("- " + fmt(e) for e in evs[:12])


async def remind_loop_tick(broadcast):
    """Erinnerungen verschicken (wird vom Automatik-Takt aufgerufen)."""
    now = time.time()
    far = store.q("SELECT max(remind_min) AS m FROM events", one=True)
    for e in between(now - 3600, now + 86400 + 60 * min(int((far or {}).get("m") or 0), 60 * 24 * 60)):  # auch „eine Woche vorher“
        if not e["remind_min"]:
            continue
        due = e["start"] - e["remind_min"] * 60
        key = f"{e['id']}@{int(e['occ'])}"
        if due <= now < e["start"] + 60 and key not in (settings.get("_cal_reminded") or []):
            done = (settings.get("_cal_reminded") or [])[-300:] + [key]
            settings.set("_cal_reminded", done)
            from . import channels
            mins = max(0, int((e["start"] - now) / 60))
            when = "jetzt" if mins < 1 else f"in {mins} Minuten" if mins < 120 else zeit.wann(e["start"], now)
            text = f"📅 {e['title']} – {when}" + (f"\n{e['notes'][:300]}" if e.get("notes") else "")
            await channels.deliver("📅 Erinnerung", text, settings.get("calendar.remind_target") or "dashboard", "", broadcast)
