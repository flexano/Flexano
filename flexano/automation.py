"""Automatik: der Takt, in dem Flexano von selbst nachsieht, dazu die Mithilfe und der Modell-Scout.

Alle paar Sekunden läuft `loop()` einmal durch seine Liste. Jeder Punkt steht für sich: Geht einer schief, laufen die anderen weiter, und was länger dauert,
läuft nebenher. Die Bausteine dahinter: ausloeser.py, automatisch.py (Nachholen), schlafen.py, scheduler.py, kalender.py, plan.py, assistent.py, doctor.py.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from . import ablage, ausloeser, automatisch, providers, store
from .config import DATA, settings
from .fehler import nebenbei
from .i18n import t as _t

# ================================================================== Modell-Scout
HEALTH: dict[str, dict] = {}
BENCH: dict = {"running": False, "results": [], "ts": 0, "found": []}

BENCH_TASKS = [
    ("rechnen", "Was ist 17*23+5? Antworte nur mit der Zahl.", lambda r: "396" in r.text.replace(".", "").replace(" ", "")),
    ("json", 'Gib NUR dieses JSON ausgefüllt zurück: {"hauptstadt": "...", "land": "Frankreich"}',
     lambda r: bool(providers.extract_json_objects(r.text)) and "paris" in r.text.lower()),
    ("deutsch", "Nenne genau drei Obstsorten, durch Kommas getrennt, ohne weiteren Text.",
     lambda r: len([x for x in r.text.strip().strip(".").split(",") if x.strip()]) == 3 and len(r.text) < 80),
    ("werkzeug", "Benutze das Werkzeug calculator, um 1234*5678 zu berechnen.", lambda r: any(t["name"] == "calculator" for t in r.tool_calls)),
]
CALC_SCHEMA = [{"name": "calculator", "description": "Rechnet", "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}}]


async def health_check(refs: list[str] | None = None, sparsam: bool = False) -> dict:
    """Antworten die eingestellten Modelle? sparsam: keine Anfrage für Modelle, von denen wir es ohnehin wissen (heute benutzt oder gerade am Limit)."""
    from .modelle import _usable
    if refs is None:
        m = settings.get("models")
        refs = list(dict.fromkeys(r for k in ("free_main", "free_fast", "free_checker", "vision", "premium") for r in (m.get(k) or [])))
    refs, now = _usable(refs), time.time()
    benutzt = {r["model"]: r for r in store.q("SELECT model, MAX(ts) ts, ROUND(AVG(seconds),1) s FROM usage WHERE ok=1 AND ts>? GROUP BY model", (now - 86400,))} if sparsam else {}
    sem = asyncio.Semaphore(4)

    async def one(ref):
        pause = providers.pause(ref)
        if sparsam and pause and pause.exact:
            HEALTH[ref] = {"ok": False, "error": pause.text, "limit": True, "bis": pause.until, "ts": now}
            return
        if u := benutzt.get(ref):
            HEALTH[ref] = {"ok": True, "answer": "", "seconds": u["s"], "ts": u["ts"]}
            return
        async with sem:
            r = await providers.test(ref)
            p = providers.pause(ref)
            HEALTH[ref] = {**r, "ts": time.time(), **({"limit": True, "bis": p.until} if not r["ok"] and p and p.kind in ("limit", "tag") else {})}
    await asyncio.gather(*(one(r) for r in refs))
    for weg in set(HEALTH) - set(refs):  # nicht mehr eingestellt
        HEALTH.pop(weg, None)
    return HEALTH


async def discover() -> list[str]:
    """Sucht kostenlose Modelle mit Werkzeug-Unterstützung bei OpenRouter (dort ändert sich das Angebot ständig)."""
    try:
        r = await providers.http().get("https://openrouter.ai/api/v1/models", timeout=30)
        data = r.json().get("data", [])
    except Exception as e:
        store.log(f"Scout: {e}", "warn")
        return []
    free = [m["id"] for m in data if m["id"].endswith(":free") and "tools" in (m.get("supported_parameters") or [])]
    known = set(settings.get("_scout_known") or [])
    new = [f for f in free if f not in known]
    if known and new:
        store.log(f"Scout: neue Modelle gefunden: {', '.join(new[:10])}")
    if new:
        settings.set("_scout_known", sorted(set(free) | known))
    BENCH["found"] = [f"openrouter:{f}" for f in free]
    return BENCH["found"]


async def benchmark(refs: list[str]) -> list[dict]:
    from .modelle import _usable
    refs = _usable(refs)[:16]
    BENCH.update(running=True, results=[], ts=time.time())
    sem = asyncio.Semaphore(3)

    async def one(ref):
        async with sem:
            score, t0, notes = 0, time.time(), []
            for name, prompt, check in BENCH_TASKS:
                try:
                    rep = await asyncio.wait_for(providers.chat(ref, [{"role": "user", "content": prompt}],
                                                                CALC_SCHEMA if name == "werkzeug" else None, max_tokens=3000), 90)
                    ok = check(rep)
                except Exception as e:
                    ok, rep = False, None
                    notes.append(f"{name}: {(str(e) or type(e).__name__)[:80]}")
                score += 1 if ok else 0
                if not ok and rep is not None:
                    notes.append(f"{name}: ✗")
            res = {"model": ref, "score": score, "max": len(BENCH_TASKS), "seconds": round(time.time() - t0, 1), "notes": notes}
            BENCH["results"].append(res)
            return res
    try:
        out = await asyncio.gather(*(one(r) for r in refs))
    finally:
        BENCH["running"] = False
    out.sort(key=lambda x: (-x["score"], x["seconds"]))
    BENCH["results"] = out
    return out


# ================================================================== Mithilfe (Aufpasser)
HELPER_FILE = DATA / "memory" / "AUFPASSEN.md"
HELPER_DEFAULT = """# Worauf Flexano aufpassen soll
# (eine Sache pro Zeile – Flexano meldet sich nur, wenn wirklich etwas Wichtiges ist)
- Sind offene Punkte auf meiner Aufgabenliste heute fällig?
- Ist auf dem PC der Speicherplatz knapp (unter 10 %)?
"""
HELPER_STATE = {"running": False, "last_result": "", "last_ts": 0}


def helper_list() -> str:
    if not HELPER_FILE.exists():
        ablage.write_text(HELPER_FILE, HELPER_DEFAULT)
    return HELPER_FILE.read_text("utf-8", "replace")


def helper_save(text: str):
    ablage.write_text(HELPER_FILE, text)


def _zahl(key: str, sonst: float) -> float:
    try:
        v = settings.get(key, sonst)
        return float(sonst if v in (None, "") else v)
    except (TypeError, ValueError):
        return sonst


def _quiet() -> bool:
    h, a, b = datetime.now().hour, int(_zahl("helper.quiet_from", 22)), int(_zahl("helper.quiet_to", 7))
    return (a <= h or h < b) if a > b else (a <= h < b)


async def helper_run(broadcast, force: bool = False) -> str:
    """Geht die Aufpass-Liste durch. Meldet sich nur, wenn etwas wichtig ist – und nicht jede Stunde mit derselben Sache."""
    if HELPER_STATE["running"]:
        return _t("läuft schon")
    items = [z for z in helper_list().splitlines() if z.strip() and not z.lstrip().startswith("#")]
    if not items:
        return _t("Liste ist leer.")
    HELPER_STATE["running"] = True
    settings.set("helper.last", time.time())
    try:
        task = ("Du bist im Modus MITHILFE: Prüfe still die folgende Aufpass-Liste des Nutzers mit deinen Werkzeugen. "
                "Wenn NICHTS davon gerade wichtig ist oder Handeln braucht, antworte NUR mit dem Wort NICHTS. "
                "Sonst schreib eine kurze, freundliche Meldung (max. 5 Zeilen) mit dem, was wichtig ist, und einem Vorschlag.\n\n" + "\n".join(items))
        letzte, wann = str(settings.get("helper.last_msg") or ""), _zahl("helper.last_msg_ts", 0)
        if letzte and time.time() - wann < 20 * 3600 and not force:
            task += (f"\n\nDas hast du ihm schon gemeldet ({time.strftime('%d.%m. %H:%M', time.localtime(wann))}):\n{letzte[:1500]}\n"
                     "Sag es nicht noch einmal, außer es ist deutlich schlimmer geworden. Ist nichts Neues dazugekommen: NICHTS.")
        e = await automatisch.erledigen(automatisch.Auftrag("helper", "helper", "🤝 " + _t("Flexano-Mithilfe"), task, "helper", settings.get("helper.target") or "dashboard",
                                                            still=("NICHTS", "NICHTS WICHTIGES", "NOTHING"), naechster=time.time(), leise=True), broadcast)
        HELPER_STATE.update(last_result=(_t("Nichts Wichtiges.") if e.still else e.text)[:1500], last_ts=time.time())
        if e.ok and not e.still:
            settings.set("helper.last_msg", e.text[:1500])
            settings.set("helper.last_msg_ts", time.time())
        return HELPER_STATE["last_result"]
    finally:
        HELPER_STATE["running"] = False


# ================================================================== Der Takt
STARTED = time.time()
TAKT = 15  # Sekunden
_GEMELDET: dict[str, tuple[str, float]] = {}  # Fehler je Punkt: derselbe steht höchstens einmal pro Stunde im Protokoll
_ZULETZT: dict[str, float] = {}


async def full_access_expiry(broadcast) -> bool:
    """Sicherheit: Die Stufe „Voll“ (alles ohne Nachfrage) gilt nur eine begrenzte Zeit, dann wieder „Klug“."""
    if (settings.get("access.level") or "") != "voll":
        return False
    hours = _zahl("access.full_hours", 24)
    if hours <= 0:
        return False
    since = _zahl("access.full_since", 0)
    if not since:  # alte Einstellung ohne Zeitpunkt: ab jetzt zählen
        settings.set("access.full_since", time.time())
        return False
    if time.time() - since < hours * 3600:
        return False
    settings.set("access.level", "klug")
    from . import channels
    await channels.deliver("🛡 " + _t("Volle Kontrolle beendet"),
                           _t("Nach {h} Stunden steht Flexano wieder auf „Klug“: Harmloses macht es selbst, Riskantes fragt es. "
                              "Wieder einschalten: Einstellungen → Zugriff.", h=f"{hours:g}"), "dashboard", "", broadcast)
    return True


async def _kalender(broadcast) -> None:
    from .kalender import remind_loop_tick
    await remind_loop_tick(broadcast)


def _alle(name: str, sekunden: float, nach_start: float = 0) -> bool:
    """Ist das wieder dran? (gezählt seit dem letzten Mal, beim ersten Mal seit dem Start)"""
    now = time.time()
    if now - _ZULETZT.get(name, STARTED + nach_start - sekunden) < sekunden:
        return False
    _ZULETZT[name] = now
    return True


async def _doktor(broadcast) -> None:
    if not _alle("doktor", 30 * 60, 30 * 60):
        return
    from . import channels, doctor
    rep = await doctor.run(fix=True, live=_alle("doktor netz", 6 * 3600, 30 * 60), test_models=False)
    fixed = [f for f in rep["findings"] if f["fixed"]]
    fails = [f for f in rep["findings"] if f["status"] == "fail" and not f["fixed"]]
    if fixed:
        await broadcast({"type": "job_done", "name": "🩺 " + _t("Doktor"), "text": _t("Selbst repariert:") + " " + "; ".join(f["name"] for f in fixed)})
    key = "|".join(sorted(f["name"] for f in fails))
    if key != (settings.get("_doctor_last_alert") or ""):  # dieselbe Meldung nicht ständig wiederholen
        settings.set("_doctor_last_alert", key)
        if fails:
            await channels.deliver("🩺 " + _t("Flexano braucht dich"), "\n".join(f"- {f['name']}: {f['detail']}" for f in fails), "dashboard", "", broadcast)


async def _mithilfe(broadcast) -> None:
    if settings.get("helper.enabled") and not _quiet() and time.time() - _zahl("helper.last", 0) > max(10.0, _zahl("helper.interval", 60)) * 60:
        await helper_run(broadcast)


async def _arbeitsplan(broadcast) -> None:
    from . import plan
    if plan.due():  # regelmäßig hineinschauen und erledigen, was fällig ist
        await plan.check(broadcast)


async def _github(broadcast) -> None:
    from . import extras, github_hub
    if extras.enabled("github") and github_hub.watch_due():  # Review-Anfragen, Erwähnungen, rote Builds melden
        github_hub.WATCH["last"] = time.time()
        await github_hub.watch(broadcast)


async def _post(broadcast) -> None:
    from . import assistent
    if assistent.mail_due():  # Postfach lesen (nur lesen) und auswerten
        assistent.STATE["mail_last"] = time.time()
        await assistent.mail_check(broadcast)


async def _briefing(broadcast) -> None:
    from . import assistent
    if assistent.briefing_due():
        await assistent.send_briefing(broadcast)


async def _notion(broadcast) -> None:
    from . import notion
    if notion.faellig():
        notion.SYNC["last"] = time.time()
        await notion.abgleich()


async def _schlafen(broadcast) -> None:
    from . import schlafen
    if schlafen.sleep_due():
        settings.set("nightshift.last_run", datetime.now().strftime("%Y-%m-%d"))
        await schlafen.nightshift(broadcast)


async def _updates(broadcast) -> None:
    if time.time() - _zahl("_update_checked", 0) > 86400 and time.time() - STARTED > 300:  # einmal am Tag, 5 Minuten nach dem Start
        settings.set("_update_checked", time.time())
        from . import updater
        await updater.periodic(broadcast)


async def _faehigkeiten(broadcast) -> None:
    if time.time() - _zahl("_cap_checked", 0) > 86400 and time.time() - STARTED > 120:
        settings.set("_cap_checked", time.time())
        from . import faehigkeiten
        await faehigkeiten.periodic(broadcast)


async def _papierkorb(broadcast) -> None:
    """Einmal am Tag: Was seit 30 Tagen im Papierkorb liegt, geht endgültig weg."""
    if time.time() - _zahl("_papierkorb_ts", 0) > 86400:
        settings.set("_papierkorb_ts", time.time())
        from . import papierkorb
        await asyncio.to_thread(papierkorb.aufraeumen)


async def _sicherung(broadcast) -> None:
    """Einmal in der Woche (oder am Tag) eine Sicherung anlegen."""
    if time.time() - STARTED > 300 and time.time() - _zahl("_sicherung_geprueft", 0) > 3600:
        settings.set("_sicherung_geprueft", time.time())
        from . import sicherung
        await asyncio.to_thread(sicherung.automatisch)


PUNKTE = {"Auslöser": lambda broadcast: ausloeser.pruefen(broadcast),  # erst beim Aufruf nachsehen: ausloeser.py und dieses Modul laden sich gegenseitig
          "Nachholen": automatisch.nachholen, "Volle Kontrolle": full_access_expiry, "Kalender-Erinnerung": _kalender, "Doktor": _doktor, "Mithilfe": _mithilfe,
          "Arbeitsplan": _arbeitsplan, "GitHub": _github, "Post": _post, "Briefing": _briefing, "Notion": _notion, "Schlafen": _schlafen, "Updates": _updates,
          "Fähigkeiten-Check": _faehigkeiten, "Papierkorb": _papierkorb, "Sicherung": _sicherung}
_LAEUFT: dict[str, asyncio.Task] = {}


async def _punkt(name: str, fn, broadcast) -> None:
    try:
        await fn(broadcast)
    except Exception as e:
        text, now = f"{type(e).__name__}: {e}", time.time()
        alt = _GEMELDET.get(name)
        if not alt or alt[0] != text or now - alt[1] > 3600:
            _GEMELDET[name] = (text, now)
            store.log(f"Automatik – {name}: {text}", "error")


async def loop(broadcast):
    while True:
        for name, fn in PUNKTE.items():
            t = _LAEUFT.get(name)
            if t is None or t.done():  # läuft der Punkt noch (z. B. eine lange Aufgabe), kommt er erst danach wieder dran
                _LAEUFT[name] = nebenbei(_punkt(name, fn, broadcast))
        await asyncio.sleep(TAKT)
