"""Zeitplan: Aufgaben automatisch ausführen.

In welcher Form ein Zeitplan gespeichert ist, steht in takt.py. verstehen() macht aus dem, was Menschen sagen („morgen um 9“, „jeden Montag 7 Uhr“), so einen.
Reine Erinnerungen kommen ohne KI aus. Alles andere erledigt der Agent, und geht es gerade nicht, wird es nachgeholt (siehe automatisch.py).
"""
from __future__ import annotations
from .fehler import nebenbei

import asyncio
import re
import time
from datetime import datetime, timedelta

from . import automatisch, store, takt, zeit
from .config import settings
from .i18n import t as _t

RUNNING: set[str] = set()  # läuft gerade – derselbe Auftrag startet nicht zweimal nebeneinander


next_run = takt.naechster


def verstehen(text: str, jetzt: float | None = None) -> tuple[str, float | None]:
    """Zeitplan in Worten oder Kurzform → (gespeicherte Form, nächster Lauf). ("", None): nicht verstanden. (Plan, None): schon vorbei."""
    now = time.time() if jetzt is None else jetzt
    s = " ".join(str(text or "").strip().split())
    if (nr := next_run(s, now)) is not None:
        return s, nr
    if plan := takt.aus_text(s, datetime.fromtimestamp(now)):
        return plan, next_run(plan, now)
    if takt.wiederkehrend(s):  # „täglich außer an Feiertagen“ – daraus darf kein einmaliger Termin werden
        return "", None
    d = zeit.zeitpunkt(re.sub(r"^(?:at|once|einmal(?:ig)?)\s+", "", s, flags=re.I), datetime.fromtimestamp(now))
    if d is None:
        return "", None
    if d.second or d.microsecond:  # „in 20 Minuten“ → auf die volle Minute, nie zu früh
        d = d.replace(second=0, microsecond=0) + timedelta(minutes=1)
    plan = f"at {d:%Y-%m-%d %H:%M}"
    return plan, next_run(plan, now)


async def run_job(job: dict, emit=None, versuch: dict | None = None):
    if job["id"] in RUNNING:
        store.log(f"Zeitplan: '{job['name']}' läuft noch – dieser Lauf fällt aus", "warn")
        return ""
    RUNNING.add(job["id"])
    try:
        return await _run_job(job, emit, versuch)
    finally:
        RUNNING.discard(job["id"])


_ERINNERUNG = re.compile(r"\berinner|\bremind|\bdenk\w* (?:dr)?an\b|\bnicht vergessen\b|\bvergiss nicht\b|\bdon'?t forget\b", re.I)


def _einmalig(job: dict) -> bool:
    return bool(re.match(r"\s*(?:at|am|um)\s", str(job.get("schedule") or ""), re.I))


async def _erinnern(job: dict, emit) -> str:
    """Eine Erinnerung ist nur Text. Sie kommt pünktlich an, auch ohne Internet und wenn alle Modelle am Limit sind."""
    from . import channels
    text = str(job["prompt"]).strip()
    gleich = text.lower().strip(" .!") == str(job["name"]).lower().strip(" .!")
    await channels.deliver("⏰ " + (_t("Erinnerung") if gleich else job["name"]), text, job.get("deliver") or "dashboard", "", emit, art="erinnerung", ref=job["id"])
    store.q("UPDATE jobs SET last_run=?, last_error='' WHERE id=?", (time.time(), job["id"]))
    return text


async def _run_job(job: dict, emit=None, versuch: dict | None = None):
    if job.get("remind"):
        return await _erinnern(job, emit)
    only = bool(job.get("only_changes"))
    last = (job.get("last_result") or "").strip()
    last = "" if last.startswith(("Fehler", "⚠️")) else last
    task = (f"[Automatisch geplante Aufgabe „{job['name']}“ – jetzt fällig. Der Nutzer liest dein Ergebnis später als Nachricht.]\n"
            f"Auftrag: {job['prompt']}\n\n"
            "Erledige den Auftrag. Ist es eine Erinnerung, schreib die Erinnerung direkt an den Nutzer (kurz, freundlich, z. B. "
            "„Zeit, ein Glas Wasser zu trinken! 💧“).")
    if last:  # Gedächtnis: was beim letzten Mal herauskam
        when = time.strftime("%d.%m. %H:%M", time.localtime(job.get("last_run") or time.time()))
        task += f"\n\nDein Ergebnis beim letzten Mal ({when}) – zum Vergleichen, nicht einfach wiederholen:\n{last[:2500]}"
    if only:
        task += ("\n\nWICHTIG: Melde dich nur, wenn sich gegenüber dem letzten Mal etwas Wesentliches geändert hat. "
                 "Ist alles im Grunde gleich geblieben, antworte NUR mit dem Wort UNVERÄNDERT.")
    gespeichert = store.job_get(job["id"])
    e = await automatisch.erledigen(automatisch.Auftrag(
        "job", job["id"], f"⏰ {job['name']}", task, "zeitplan", job.get("deliver") or "dashboard", worum=str(job["prompt"]),
        profil=store.agent_get(job["agent"]) if job.get("agent") else None, still=("UNVERÄNDERT", "UNCHANGED") if only and last else (),
        fremd=job.get("fremd") or "",
        naechster=(gespeichert or {}).get("next_run") if (gespeichert or {}).get("enabled") else None,
        daten={} if gespeichert else {k: job.get(k) for k in ("id", "name", "schedule", "prompt", "deliver", "agent", "only_changes")},
        notfalls=str(job["prompt"]) if _einmalig(job) and _ERINNERUNG.search(f"{job['name']} {job['prompt']}") else ""), emit, versuch)
    now = time.time()
    if not e.ok:
        store.q("UPDATE jobs SET last_run=?, last_error=?, last_sid=? WHERE id=?", (now, e.text.removeprefix("⚠️").strip()[:600], e.sid, job["id"]))
    elif e.still:  # altes Ergebnis bleibt der Vergleich
        store.q("UPDATE jobs SET last_run=?, last_error='' WHERE id=?", (now, job["id"]))
        store.log(f"Zeitplan: '{job['name']}' – nichts Neues, keine Meldung")
    else:
        store.q("UPDATE jobs SET last_run=?, last_result=?, last_error='', last_sid=? WHERE id=?", (now, e.text[:4000], e.sid, job["id"]))
    return e.text


async def _nachholen(ref: str, daten: dict, broadcast, versuch: dict) -> None:
    job = store.job_get(ref) or daten  # sofort gestartete Aufträge stehen nicht im Zeitplan
    if not job.get("prompt"):
        raise LookupError(ref)  # inzwischen gelöscht
    if ref in RUNNING:
        return  # läuft gerade ohnehin; der Eintrag kommt in einer Stunde noch einmal dran
    await run_job(job, broadcast, versuch)


automatisch.HANDWERKER["job"] = _nachholen


async def spaeter(jid: str, minuten: float) -> float:
    """„In 10 Minuten noch einmal“ → wann. Der ursprüngliche Zeitplan bleibt, wie er ist."""
    job = store.job_get(jid)
    if not job:
        raise LookupError(jid)
    ab = datetime.fromtimestamp(time.time() + max(1.0, min(float(minuten), 7 * 1440)) * 60).replace(second=0, microsecond=0)
    store.job_save({"name": job["name"], "prompt": job["prompt"], "deliver": job["deliver"], "agent": job["agent"], "remind": job["remind"], "fremd": job["fremd"],
                    "schedule": f"at {ab:%Y-%m-%d %H:%M}", "next_run": ab.timestamp()})
    return ab.timestamp()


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
    if not (job.get("remind") and _einmalig(job)) and (pz := paused_now(now)):  # Kalender sagt: gerade Pause (z. B. Urlaub) → nach der Pause weitermachen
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
