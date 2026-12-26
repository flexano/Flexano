"""Zeitplan: Aufgaben automatisch ausführen (Cron, 'every 30m', 'at 2026-11-04 09:00').

Gespeichert wird immer eine dieser drei Formen. verstehen() macht daraus, was Menschen sagen („morgen um 9“, „jeden Montag 7 Uhr“).
"""
from __future__ import annotations
from .fehler import nebenbei

import asyncio
import re
import time
from datetime import datetime, timedelta

from . import store, zeit
from .config import settings

_NAMES = {**{n: i for i, n in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))},
          **{n: i for i, n in enumerate(("so", "mo", "di", "mi", "do", "fr", "sa"))},
          **{n: i for i, n in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}}
_SHORT = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *",
          "@annually": "0 0 1 1 *"}
_UNITS = {"m": 60, "h": 3600, "s": 3600, "d": 86400, "t": 86400}
RUNNING: set[str] = set()  # läuft gerade – derselbe Auftrag startet nicht zweimal nebeneinander


def _num(x: str) -> int:
    return _NAMES[x] if x in _NAMES else int(x)


def _field(spec: str, lo: int, hi: int) -> set[int]:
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


def _cron(expr: str, after: float) -> float | None:
    """Nächster Zeitpunkt, zu dem ein Cron-Ausdruck passt (sucht tageweise, höchstens gut acht Jahre – für den 29. Februar)."""
    parts = _SHORT.get(expr, expr).split()
    if len(parts) != 5:
        return None
    mins, hours, days, months, wdays = (_field(parts[0], 0, 59), _field(parts[1], 0, 23), _field(parts[2], 1, 31), _field(parts[3], 1, 12), _field(parts[4], 0, 7))
    wdays = {w % 7 for w in wdays}
    either = not parts[2].startswith("*") and not parts[4].startswith("*")  # wie bei cron üblich: Tag UND Wochentag angegeben → eins von beiden genügt
    start = datetime.fromtimestamp(after).replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = start.replace(hour=0, minute=0)
    for _ in range(366 * 8 + 3):
        by_date, by_week = day.day in days, (day.weekday() + 1) % 7 in wdays
        if day.month in months and (by_date or by_week if either else by_date and by_week):
            for h in sorted(hours):
                for m in sorted(mins):
                    t = day.replace(hour=h, minute=m)
                    if t >= start and t.timestamp() > after:
                        return t.timestamp()
        day += timedelta(days=1)
    return None


def next_run(schedule: str, after: float) -> float | None:
    s = " ".join((schedule or "").strip().lower().split())
    try:
        m = re.fullmatch(r"(?:every|alle)\s+(\d+)\s*(m|min|minuten?|h|std|stunden?|d|tag|tage)?", s)
        if m:
            n = int(m.group(1))
            return after + n * _UNITS[(m.group(2) or "m")[0]] if n > 0 else None
        m = re.fullmatch(r"(?:at|am|um)\s+(.+)", s)
        if m:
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


def verstehen(text: str, jetzt: float | None = None) -> tuple[str, float | None]:
    """Zeitplan in Worten oder Kurzform → (gespeicherte Form, nächster Lauf). ("", None): nicht verstanden. (Plan, None): schon vorbei."""
    now = time.time() if jetzt is None else jetzt
    s = " ".join(str(text or "").strip().split())
    if (nr := next_run(s, now)) is not None:
        return s, nr
    if plan := zeit.wiederholung(s):
        return plan, next_run(plan, now)
    d = zeit.zeitpunkt(re.sub(r"^(?:at|once|einmal(?:ig)?)\s+", "", s, flags=re.I), datetime.fromtimestamp(now))
    if d is None:
        return "", None
    if d.second or d.microsecond:  # „in 20 Minuten“ → auf die volle Minute, nie zu früh
        d = d.replace(second=0, microsecond=0) + timedelta(minutes=1)
    plan = f"at {d:%Y-%m-%d %H:%M}"
    return plan, next_run(plan, now)


async def run_job(job: dict, emit=None):
    if job["id"] in RUNNING:
        store.log(f"Zeitplan: '{job['name']}' läuft noch – dieser Lauf fällt aus", "warn")
        return ""
    RUNNING.add(job["id"])
    try:
        return await _run_job(job, emit)
    finally:
        RUNNING.discard(job["id"])


async def _run_job(job: dict, emit=None):
    from .agent import Agent
    prof = store.agent_get(job["agent"]) if job.get("agent") else None
    sid = store.new_session(title=f"⏰ {job['name']}", source="zeitplan", agent=job.get("agent") or "")

    async def _emit(ev):
        if emit and ev.get("type") in ("job_done", "learned", "approval"):
            await emit(ev)
    only = bool(job.get("only_changes"))
    last = (job.get("last_result") or "").strip()
    try:
        task = (f"[Automatisch geplante Aufgabe „{job['name']}“ – jetzt fällig. Der Nutzer liest dein Ergebnis später als Nachricht.]\n"
                f"Auftrag: {job['prompt']}\n\n"
                "Erledige den Auftrag. Ist es eine Erinnerung, schreib die Erinnerung direkt an den Nutzer (kurz, freundlich, z. B. "
                "„Zeit, ein Glas Wasser zu trinken! 💧“).")
        if last and not last.startswith("Fehler"):  # Gedächtnis: was beim letzten Mal herauskam
            when = time.strftime("%d.%m. %H:%M", time.localtime(job.get("last_run") or time.time()))
            task += f"\n\nDein Ergebnis beim letzten Mal ({when}) – zum Vergleichen, nicht einfach wiederholen:\n{last[:2500]}"
        if only:
            task += ("\n\nWICHTIG: Melde dich nur, wenn sich gegenüber dem letzten Mal etwas Wesentliches geändert hat. "
                     "Ist alles im Grunde gleich geblieben, antworte NUR mit dem Wort UNVERÄNDERT.")
        res = await Agent(_emit, source="zeitplan", profile=prof).run(task, sid)
    except Exception as e:
        store.log(f"Zeitplan: '{job['name']}' – {type(e).__name__}: {e}", "error")
        res = f"Fehler: {str(e) or type(e).__name__}"
    if only and last and res.strip().upper().strip(" .!").startswith("UNVERÄNDERT"):
        store.q("UPDATE jobs SET last_run=? WHERE id=?", (time.time(), job["id"]))  # altes Ergebnis bleibt der Vergleich
        store.delete_session(sid)  # stille Läufe nicht im Verlauf sammeln
        store.log(f"Zeitplan: '{job['name']}' – nichts Neues, keine Meldung")
        return res
    store.q("UPDATE jobs SET last_run=?, last_result=? WHERE id=?", (time.time(), res[:4000], job["id"]))
    from . import channels
    await channels.deliver(f"⏰ {job['name']}", res, job.get("deliver") or "dashboard", sid, emit)
    return res


def _due(job: dict, now: float, broadcast) -> None:
    """Einen Auftrag prüfen: starten, verschieben oder in Ruhe lassen."""
    if not job["next_run"]:
        nr = next_run(job["schedule"], now)
        store.q("UPDATE jobs SET next_run=?, enabled=? WHERE id=?", (nr, 1 if nr else 0, job["id"]))
        if not nr:
            store.log(f"Zeitplan: '{job['name']}' ausgeschaltet – der Zeitplan „{job['schedule']}“ hat keinen nächsten Termin", "warn")
        return
    if job["next_run"] > now:
        return
    from .kalender import paused_now
    if pz := paused_now(now):  # Kalender sagt: gerade Pause (z. B. Urlaub) → nach der Pause weitermachen
        nr = next_run(job["schedule"], pz["end"]) or pz["end"] + 60  # Einmaliges nicht verlieren, sondern nachholen
        store.q("UPDATE jobs SET next_run=? WHERE id=?", (nr, job["id"]))
        store.log(f"Zeitplan: '{job['name']}' pausiert wegen Kalender-Eintrag „{pz['title']}“")
        return
    # Vom geplanten Zeitpunkt aus rechnen, damit „alle 30 Minuten“ nicht langsam wandert; Verpasstes wird nur einmal nachgeholt
    nr = next_run(job["schedule"], job["next_run"])
    if nr is not None and nr <= now:
        nr = next_run(job["schedule"], now)
    store.q("UPDATE jobs SET next_run=?, enabled=? WHERE id=?", (nr, 1 if nr else 0, job["id"]))
    store.log(f"Zeitplan: starte '{job['name']}'")
    nebenbei(run_job(job, broadcast))


async def loop(broadcast):
    while True:
        if settings.get("scheduler.enabled", True):
            now = time.time()
            for job in store.jobs_all():
                if job["enabled"]:
                    try:  # ein kaputter Auftrag hält die anderen nicht auf
                        _due(job, now, broadcast)
                    except Exception as e:
                        store.log(f"Zeitplan-Fehler bei '{job.get('name')}': {e}", "error")
        await asyncio.sleep(20)
