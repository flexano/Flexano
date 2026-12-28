"""Schlafen: Nachts, wenn niemand etwas von ihm will, räumt Flexano auf.

Wie Schlaf beim Menschen:
1. Leichtschlaf – die Gespräche des Tages durchgehen und Wichtiges ins Gedächtnis übernehmen.
2. Tiefschlaf   – das Gedächtnis aufräumen. Das Modell darf nur zusammenlegen und streichen, was es einzeln benennt, und jede Änderung wird geprüft.
3. Träumen      – einmal pro Woche nach wiederkehrenden Wünschen suchen und vorschlagen, sie zu übernehmen.
4. Aufwachen    – sich selbst und die Modelle prüfen und das Traum-Tagebuch schreiben. Was am Gedächtnis geändert wurde, lässt sich rückgängig machen.

Gefragt wird nur, wenn es etwas zu tun gibt, und zuerst Modelle ohne knappes Tageslimit – die knappen Anfragen gehören dem Nutzer.
"""
from __future__ import annotations

import hashlib
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import ablage, features, i18n, store, takt, zeit
from .config import DATA, settings
from .i18n import t as _t
from .lernen import MEMORY_PROMPT, MEMORY_PROMPT_TAIL, memory_level, persoenlich
from .modelle import ask_json, hintergrund_modelle, llm
from .providers import ProviderError
from .scheduler import next_run

DIARY = DATA / "memory" / "TRAUMTAGEBUCH.md"
IDEAS = DATA / "memory" / "VORSCHLAEGE.json"
LETZTER = DATA / "memory" / "letzter_schlaf.json"   # was am Gedächtnis geändert wurde: {"ts", "listen": {"user": {"vorher": […], "nachher": […]}}}
MEM_NAMES = {"user": "Über dich", "memory": "Notizen", "lessons": "Lektionen"}
SLEEP = {"running": False}
_SKIP_SOURCES = ("zeitplan", "helper", "hintergrund", "subagent", "plan", "auslöser")


async def _still(ev: dict) -> None:
    pass


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# ================================================================== Wann?
def last_activity() -> float:
    """Wann hat der Nutzer zuletzt selbst etwas geschrieben? (Automatische Läufe zählen nicht.)"""
    ph = ",".join("?" * len(_SKIP_SOURCES))
    r = store.q(f"SELECT MAX(m.ts) AS t FROM messages m JOIN sessions s ON s.id=m.session_id WHERE m.role='user' AND s.source NOT IN ({ph})", _SKIP_SOURCES, one=True)
    return float((r or {}).get("t") or 0)


def _zahl(key: str, sonst: float) -> float:
    try:
        return float(settings.get(key, sonst) or 0)
    except (TypeError, ValueError):
        return sonst


def sleep_due(now: datetime | None = None) -> bool:
    """Soll Flexano jetzt schlafen? Hängt von der Art ab (nachts / nach Pause / nur auf Knopfdruck)."""
    if not settings.get("nightshift.enabled") or SLEEP["running"]:
        return False
    now = now or datetime.now()
    mode = settings.get("nightshift.mode") or "nachts"
    if mode == "knopf":
        return False
    if mode == "pause":
        need, last, zuletzt = max(15.0, _zahl("nightshift.pause_minutes", 120)), _zahl("nightshift.last_ts", 0), last_activity()
        # nach einer Pause schlafen – höchstens alle 12 Stunden und nur, wenn seitdem etwas los war
        return (now.timestamp() - zuletzt) / 60 >= need and now.timestamp() - last > 12 * 3600 and zuletzt > last
    # nachts: ab der Uhrzeit, einmal pro Tag, und nur wenn der Nutzer gerade nicht mit Flexano arbeitet
    if not settings.get("nightshift.last_run"):  # erster Start: erst ab morgen Nacht
        settings.set("nightshift.last_run", now.strftime("%Y-%m-%d"))
        return False
    um = zeit.uhrzeit(str(settings.get("nightshift.time") or "03:30"))
    at = (um.hour, um.minute) if um else (3, 30)
    if settings.get("nightshift.last_run") == now.strftime("%Y-%m-%d") or (now.hour, now.minute) < at:
        return False
    return (now.timestamp() - last_activity()) / 60 >= max(0.0, _zahl("nightshift.idle_minutes", 30))


# ================================================================== 1. Leichtschlaf: den Tag durchgehen
def _day_transcript(since: float, limit_chars: int = 14000) -> str:
    """Die Gespräche seit dem letzten Schlaf – nur die Stellen, an denen der Nutzer etwas über sich gesagt hat, mit der Antwort dazu."""
    ph = ",".join("?" * len(_SKIP_SOURCES))
    rows = store.q(f"SELECT m.session_id, m.role, m.content FROM messages m JOIN sessions s ON s.id=m.session_id "
                   f"WHERE m.ts>? AND m.role IN ('user','assistant') AND s.source NOT IN ({ph}) ORDER BY m.session_id, m.ts", (since, *_SKIP_SOURCES))
    lines, dazu = [], None
    for r in rows:
        txt = str(r.get("content") or "").strip()
        if not txt:
            continue
        if r["role"] == "user":
            dazu = r["session_id"] if persoenlich(txt) else None
            if dazu:
                lines.append("Nutzer: " + txt[:900])
        elif dazu == r["session_id"]:
            lines.append("Assistent: " + txt[:250])
            dazu = None
    return "\n".join(lines)[-limit_chars:]


async def _learn_from_day(models: list, since: float) -> list[str] | None:
    """Dauerhafte Fakten aus den Gesprächen übernehmen → was neu ist. None = kein Modell hat geantwortet."""
    mem, mode = memory_level(), (settings.get("learning") or {}).get("mode", "alles")
    if mem < 2 or mode in ("nichts", "nur_skills"):  # der Nutzer will nicht, dass Flexano von selbst etwas merkt
        return []
    day = _day_transcript(since)
    if len(day) < 20:
        return []
    leer = {"user": [], "memory": []}
    j = await ask_json(models, "Du gehst im Schlaf die Gespräche des Tages noch einmal durch. " + MEMORY_PROMPT[mem] + MEMORY_PROMPT_TAIL,
                       f"Bekannt (Nutzer):\n{store.mem_read('user')[:3500]}\n\nBekannt (Notizen):\n{store.mem_read('memory')[:2500]}\n\n"
                       f"Gespräche seit dem letzten Schlaf:\n{day}", _still, "schlafen: lernen", leer)
    if j is leer:
        return None
    learned = []
    for tgt in ("user", "memory"):
        facts = j.get(tgt)
        for f in (facts if isinstance(facts, list) else [])[:12]:
            if isinstance(f, str) and 5 < len(f.strip()) < 300 and store.mem_add(tgt, f.strip()).startswith("Gemerkt"):
                learned.append(f"{_t(MEM_NAMES[tgt])}: {f.strip()}")
    return learned


# ================================================================== 2. Tiefschlaf: das Gedächtnis aufräumen
_FUELL = {"nutzer", "wird", "wurde", "sind", "hat", "haben", "eine", "einen", "einer", "seine", "seinen", "seiner", "ihre", "ihren", "auch", "noch", "sich", "dass", "nicht", "oder", "über", "beim"}


def _woerter(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-zäöüß]{4,}|\d+", text.lower()) if w not in _FUELL and w[:6] not in _FUELL}


def _deckt(neu: str, alt: str) -> float:
    """Wie viel von dem, was in alt steht, steht auch in neu? (0–1)"""
    w = _woerter(alt)
    return len(w & _woerter(neu)) / len(w) if w else 1.0


def aufraeumen(entries: list[str], j: dict) -> tuple[list[str], int]:
    """Die Vorschläge des Modells anwenden, soweit dabei nichts verloren geht → (neue Liste, wie viele abgelehnt wurden)."""
    def nummern(v) -> list[int]:
        return sorted({int(x) - 1 for x in (v if isinstance(v, list) else [v]) if str(x).strip().isdigit() and 0 < int(x) <= len(entries)})

    ersatz: dict[int, str] = {}
    weg: set[int] = set()
    nein = 0
    for z in j.get("zusammen") if isinstance(j.get("zusammen"), list) else []:
        nr = nummern(z.get("nr")) if isinstance(z, dict) else []
        text = store._mem_clean(z.get("text")) if isinstance(z, dict) else ""
        if len(nr) < 2 or not 5 < len(text) < 600 or set(nr) & (weg | set(ersatz)):
            nein += 1
            continue
        alte = [entries[i] for i in nr]
        (zahlen, verneint), (neueste, zuletzt) = store._facts(text), store._facts(alte[-1])  # das Neuere gilt: dessen Zahlen und dessen „nicht“ müssen stimmen
        if any(_deckt(text, e) < .5 for e in alte) or not neueste <= zahlen or verneint != zuletzt:
            nein += 1
            continue
        ersatz[nr[-1]] = text
        weg |= set(nr[:-1])
    einzeln = []
    for z in j.get("weg") if isinstance(j.get("weg"), list) else []:
        nr, grund = (nummern(z.get("nr")), str(z.get("grund") or "")) if isinstance(z, dict) else (nummern(z), "")
        for i in nr:
            if i in weg or i in ersatz:
                continue
            bleibt = [ersatz.get(k, e) for k, e in enumerate(entries) if k != i and k not in weg and k not in einzeln]
            if re.search(r"doppel|schon|steht", grund, re.I) and not any(_deckt(e, entries[i]) >= .6 for e in bleibt):
                nein += 1  # angeblich doppelt, steht aber nirgends sonst
                continue
            einzeln.append(i)
    if len(einzeln) > max(2, len(entries) / 3):  # so viel auf einmal streicht nur ein Modell, das die Aufgabe nicht verstanden hat
        nein, einzeln = nein + len(einzeln), []
    weg |= set(einzeln)
    return [ersatz.get(i, e) for i, e in enumerate(entries) if i not in weg], nein


async def _consolidate(target: str, models: list, changes: dict | None = None) -> str:
    """Eine Gedächtnis-Liste aufräumen. Trägt in `changes` ein, was genau wegfiel und was neu ist."""
    name, entries = _t(MEM_NAMES.get(target, target)), store.mem_entries(target)
    if len(entries) < 3:
        return f"{name}: " + _t("nichts zu tun")
    sauber = dict(settings.get("nightshift.sauber") or {})
    if sauber.get(target) == _hash("\n".join(entries)):
        return f"{name}: " + _t("seit dem letzten Aufräumen unverändert")
    leer: dict = {}
    j = await ask_json(models, "Räume diese nummerierte Gedächtnis-Liste auf (höhere Nummer = neuer).\n"
                               "- zusammen: Einträge, die dasselbe sagen oder zusammengehören, zu EINEM Satz verbinden. Alle Namen, Zahlen und Einzelheiten müssen darin bleiben. "
                               "Widersprechen sie sich, gilt der neuere.\n"
                               "- weg: nur Momentaufnahmen, die heute nichts mehr wert sind (Wetter, Preise, freier Speicher), und echte Doppelte.\n"
                               "Alles andere bleibt, wie es ist – nenne es nicht. Im Zweifel nichts ändern.\n"
                               'Format: {"zusammen": [{"nr": [1, 4], "text": "…"}], "weg": [{"nr": 3, "grund": "Momentaufnahme"}]}',
                       "\n".join(f"{i + 1}. {e}" for i, e in enumerate(entries)), _still, "aufräumen", leer)
    if j is leer:
        return f"{name}: " + _t("kein Modell frei, beim nächsten Mal")
    new, nein = aufraeumen(entries, j)
    unsicher = " " + _t("({n} Vorschläge waren unsicher und wurden nicht übernommen)", n=nein) if nein else ""
    with ablage.lock(store.MEM_FILES[target]):
        if store.mem_entries(target) != entries:  # inzwischen kam etwas dazu
            return f"{name}: " + _t("hat sich währenddessen geändert, beim nächsten Mal")
        if new != entries:
            store.mem_write(target, store.SEP.join(new))
    settings.set("nightshift.sauber", {**sauber, target: _hash("\n".join(new))})
    if new == entries:
        return f"{name}: " + _t("schon aufgeräumt") + unsicher
    if changes is not None:
        changes.setdefault("removed", []).extend(f"{name}: {e}" for e in entries if e not in new)
        changes.setdefault("merged", []).extend(f"{name}: {e}" for e in new if e not in entries)
    return f"{name}: {len(entries)} → {len(new)}" + unsicher


async def _improve_skills(models: list) -> list[str]:
    """Von selbst angelegte Anleitungen einmal glätten – jede Fassung nur einmal, sonst schreibt sie sich Nacht für Nacht kaputt."""
    fertig = list(settings.get("nightshift.skills_ok") or [])
    autos = [s for s in store.skills_all() if s["created_by"] in ("auto", "agent") and 200 < len(s["body"]) <= 6000 and _hash(s["body"].strip()) not in fertig]
    autos.sort(key=lambda s: Path(s["path"]).stat().st_mtime, reverse=True)
    done = []
    for s in autos[:2]:
        alt = s["body"].strip()
        rep = await llm(models, [{"role": "system", "content": "Verbessere diese Skill-Anleitung: klarer, korrekt, allgemein gültig. Behalte alle Befehle, Werkzeug-Namen, Pfade und Fallstricke "
                                                               "wörtlich. Erfinde nichts dazu. Gib NUR die verbesserte Anleitung in Markdown zurück."},
                                 {"role": "user", "content": alt}], None, _still, "skill verbessern")
        neu = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", rep.text.strip())
        befehle = set(re.findall(r"`([^`\n]{3,})`", alt))
        ok = .6 * len(alt) < len(neu) < 1.8 * len(alt) and not neu.startswith("{") and sum(b in neu for b in befehle) >= .8 * len(befehle)
        if ok and neu != alt:
            features.checkpoint(Path(s["path"]), "Schlafen")
            store.skill_save(s["name"], s["description"], neu, created_by=s["created_by"])
            done.append(s["name"])
        fertig.append(_hash(neu if ok else alt))
    if autos:
        settings.set("nightshift.skills_ok", fertig[-300:])
    return done


# ================================================================== 3. Träumen: Muster erkennen → Vorschläge
def ideas_load() -> dict:
    return {"open": [], "dismissed": [], "accepted": [], **ablage.read_json(IDEAS, {}, dict)}


def ideas_save(d: dict):
    ablage.write_json(IDEAS, d)


def _week_overview(days: int = 14, limit_chars: int = 9000) -> str:
    """Was der Nutzer in den letzten Tagen gefragt hat – mit Wochentag und Uhrzeit (für Muster)."""
    ph = ",".join("?" * len(_SKIP_SOURCES))
    rows = store.q(f"SELECT m.content, m.ts FROM messages m JOIN sessions s ON s.id=m.session_id WHERE m.role='user' AND m.ts>? "
                   f"AND s.source NOT IN ({ph}) ORDER BY m.ts", (time.time() - days * 86400, *_SKIP_SOURCES))
    out = []
    for r in rows:
        if txt := " ".join(str(r.get("content") or "").split()):
            d = datetime.fromtimestamp(r["ts"])
            out.append(f"{zeit.TAGE[d.weekday()][:2]} {d:%d.%m. %H:%M}: {txt[:200]}")
    return "\n".join(out)[-limit_chars:]


async def dream(models: list) -> list[dict] | None:
    """Wiederkehrende Wünsche finden und daraus Vorschläge machen (z. B. ein Zeitplan). None = kein Modell hat geantwortet."""
    week = _week_overview()
    if week.count("\n") < 5:  # zu wenig Gespräche für Muster
        return []
    d = ideas_load()
    known = [i["title"] for i in d["open"] + d["dismissed"] + d["accepted"]]
    jobs = [f"{j['name']} ({takt.in_worten(j['schedule'])})" for j in store.jobs_all()]
    leer = {"ideas": []}
    j = await ask_json(models,
                       "Du bist Flexano und „träumst“: Du suchst in den Nachrichten des Nutzers der letzten zwei Wochen nach "
                       "WIEDERKEHRENDEN Mustern (gleiche Frage zu ähnlicher Zeit, regelmäßige Aufgaben), die Flexano ihm künftig "
                       "von selbst abnehmen könnte – als Zeitplan. Nur echte Muster (mindestens 3-mal an verschiedenen Tagen), nichts Erfundenes, höchstens 3 "
                       "Vorschläge, keine, die es schon gibt oder die abgelehnt wurden. Zeitplan im Cron-Format (Minute Stunde Tag Monat "
                       "Wochentag, 0=Sonntag). 'why' spricht den Nutzer direkt an (z. B. „Du fragst fast jeden Morgen nach dem Wetter.“). "
                       f"'prompt' ist der Auftrag, den Flexano dann jedes Mal erledigt. Schreib auf {i18n.reply_language_name()}. Wenn es kein klares Muster gibt: leere Liste.\n"
                       'Format: {"ideas": [{"title": "Kurzer Name", "why": "…", "schedule": "0 7 * * *", "prompt": "…"}]}',
                       f"Schon vorhandene Zeitpläne: {', '.join(jobs) or 'keine'}\nSchon vorgeschlagen/abgelehnt: {', '.join(known) or 'nichts'}\n\n"
                       f"Nachrichten:\n{week}", _still, "schlafen: träumen", leer)
    if j is leer:
        return None
    new = []
    for i in (j.get("ideas") if isinstance(j.get("ideas"), list) else [])[:3]:
        if not isinstance(i, dict):
            continue
        title, why, sched, prompt = (str(i.get(k) or "").strip() for k in ("title", "why", "schedule", "prompt"))
        if not (title and prompt and sched) or title.lower() in {k.lower() for k in known} or not next_run(sched, time.time()):
            continue  # unvollständig, schon bekannt oder ungültiger Zeitplan
        new.append({"id": uuid.uuid4().hex[:8], "title": title[:80], "why": why[:300], "schedule": sched[:60], "prompt": prompt[:1000], "ts": time.time()})
    if new:
        with ablage.lock(IDEAS):
            d = ideas_load()
            ideas_save({**d, "open": (d["open"] + new)[-10:]})
    return new


def idea_answer(iid: str, accept: bool) -> dict:
    """Vorschlag annehmen (wird ein Zeitplan) oder ablehnen (kommt nie wieder)."""
    with ablage.lock(IDEAS):
        d = ideas_load()
        i = next((x for x in d["open"] if x["id"] == iid), None)
        if not i:
            raise KeyError(iid)
        d["open"] = [x for x in d["open"] if x["id"] != iid]
        if accept:
            i["job"] = store.job_save({"name": i["title"], "schedule": i["schedule"], "prompt": i["prompt"], "deliver": "dashboard", "next_run": next_run(i["schedule"], time.time())})
            d["accepted"] = [*d["accepted"], i][-100:]
        else:
            d["dismissed"] = [*d["dismissed"], {"title": i["title"], "ts": time.time()}][-100:]
        ideas_save(d)
    return i


# ================================================================== Traum-Tagebuch und Rückgängig
DIARY_HEAD = "# Traum-Tagebuch\nWas Flexano im Schlaf an seinem Gedächtnis geändert hat (neuester Eintrag oben).\n"
DIARY_MARK = "\n## 🌙 "


def _diary_write(started: float, learned: list, changes: dict, skills: list, report: list, ideas: list | None = None):
    """Neuester Eintrag oben. Klar lesbar, was sich geändert hat; war nichts, dann eine Zeile."""
    teile = [(_t("Neu gelernt aus den Gesprächen"), learned), (_t("Zusammengefasst (neue Fassung)"), changes.get("merged")), (_t("Entfernt (doppelt oder veraltet)"), changes.get("removed")),
             (_t("Skills verbessert"), skills), (_t("Geträumt – Vorschläge für dich"), [f"{i['title']}: {i['why']}" for i in ideas or []])]
    text = "\n".join(f"**{titel}**\n" + "\n".join(f"- {p}" for p in punkte) + "\n" for titel, punkte in teile if punkte) or _t("Ruhige Nacht: nichts zu ändern.") + "\n"
    entry = f"{datetime.fromtimestamp(started):%d.%m.%Y %H:%M}\n\n{text}" + (f"\n{_t('Technischer Bericht:')}\n" + "\n".join(f"- {r}" for r in report) + "\n" if report else "")
    _diary_save([entry] + _diary_entries()[:59])  # nur die letzten 60 Nächte behalten


def _diary_entries() -> list[str]:
    return [e for e in diary_read().split(DIARY_MARK)[1:] if e.strip()]


def _diary_save(entries: list[str]):
    ablage.write_text(DIARY, DIARY_HEAD + "".join(DIARY_MARK + e.rstrip("\n") + "\n" for e in entries))


def diary_read() -> str:
    return DIARY.read_text("utf-8", "replace") if DIARY.exists() else ""


def can_undo() -> bool:
    return bool(ablage.read_json(LETZTER, {}, dict).get("listen") or settings.get("nightshift.last_checkpoints"))


def sleep_undo() -> str:
    """Den letzten Schlaf rückgängig machen. Was du dir seitdem hast merken lassen (oder gelöscht hast), bleibt so."""
    listen = ablage.read_json(LETZTER, {}, dict).get("listen") or {}
    alte = list(settings.get("nightshift.last_checkpoints") or [])
    if not listen and not alte:
        return _t("Es gibt keinen Schlaf zum Rückgängigmachen.")
    for tgt, v in listen.items():
        if tgt not in store.MEM_FILES:
            continue
        with ablage.lock(store.MEM_FILES[tgt]):
            jetzt, vorher, nachher = store.mem_entries(tgt), v["vorher"], v["nachher"]
            features.checkpoint(store.MEM_FILES[tgt], "vor dem Rückgängigmachen")
            store.mem_write(tgt, store.SEP.join([e for e in vorher if e in jetzt or e not in nachher] + [e for e in jetzt if e not in vorher and e not in nachher]))
    if not listen:  # Schlaf aus einer früheren Version: ganze Dateien zurückholen, in umgekehrter Reihenfolge
        for cid in reversed(alte):
            features.checkpoint_restore(cid)
    LETZTER.unlink(missing_ok=True)
    settings.set("nightshift.last_checkpoints", [])
    entries = _diary_entries()
    if entries:  # Vermerk direkt unter dem Datum des letzten Schlafs
        note = f"> ↩️ {datetime.now():%d.%m.%Y %H:%M}: " + _t("Dieser Schlaf wurde rückgängig gemacht.") + "\n\n"
        entries[0] = entries[0].replace("\n\n", "\n\n" + note, 1)
        _diary_save(entries)
    return _t("Der letzte Schlaf ist rückgängig gemacht – das Gedächtnis ist wieder wie vorher.")


# ================================================================== Eine Nacht
async def nightshift(broadcast=None) -> str:
    if SLEEP["running"]:
        return _t("Flexano schläft gerade schon.")
    SLEEP["running"] = True
    try:
        return await _nightshift(broadcast)
    finally:
        SLEEP["running"] = False


async def _nightshift(broadcast=None) -> str:
    from . import automation, channels, doctor
    started = time.time()
    store.log("Schlafen startet")
    models = hintergrund_modelle()
    vorher = {t: store.mem_entries(t) for t in MEM_NAMES}
    report, learned, changes, imp, ideas, probleme = [], [], {}, [], [], []
    an = settings.get("nightshift") or {}
    if an.get("learn_from_day", True) and models:
        try:
            since = _zahl("nightshift.learned_ts", 0) or _zahl("nightshift.last_ts", 0) or started - 86400
            got = await _learn_from_day(models, since)
            if got is None:
                report.append(_t("Lernen: kein Modell frei, beim nächsten Mal"))
            else:
                learned = got
                settings.set("nightshift.learned_ts", started)
        except Exception as e:
            report.append(_t("Lernen: Fehler {e}", e=e))
    if an.get("consolidate_memory", True) and models:
        for tgt in MEM_NAMES:
            try:
                report.append(await _consolidate(tgt, models, changes))
            except Exception as e:
                report.append(f"{_t(MEM_NAMES[tgt])}: " + _t("Fehler {e}", e=e))
    nachher = {t: store.mem_entries(t) for t in MEM_NAMES}
    listen = {t: {"vorher": vorher[t], "nachher": nachher[t]} for t in MEM_NAMES if vorher[t] != nachher[t]}
    if listen:
        ablage.write_json(LETZTER, {"ts": started, "listen": listen})
        settings.set("nightshift.last_checkpoints", [])
    if an.get("improve_skills", True) and models:
        try:
            imp = await _improve_skills(models)
        except ProviderError as e:
            report.append(f"Skills: {e}")
        except Exception as e:
            report.append(_t("Skills: Fehler {e}", e=e))
    if an.get("dream", True) and models and started - _zahl("nightshift.last_dream", 0) > 6 * 86400:
        try:
            got = await dream(models)
            if got is not None:
                ideas = got
                settings.set("nightshift.last_dream", started)
        except Exception as e:
            report.append(_t("Träumen: Fehler {e}", e=e))
    if an.get("scout_models", True):
        try:
            kannte = set(settings.get("_scout_known") or [])
            neu = [f for f in await automation.discover() if f.split(":", 1)[1] not in kannte] if kannte else []
            if neu:
                report.append(_t("Neue kostenlose Modelle bei OpenRouter: {liste}", liste=", ".join(neu[:8])))
        except Exception as e:
            report.append(_t("Modelle: Fehler {e}", e=e))
    try:
        rep = await doctor.run(fix=True, live=True, test_models=an.get("scout_models", True), sparsam=True)
        report.append(_t("Doktor: {n} repariert", n=sum(1 for f in rep["findings"] if f["fixed"])))
        probleme = [f"{f['name']}: {f['detail']}" for f in rep["findings"] if f["status"] == "fail" and not f["fixed"]]
    except Exception as e:
        report.append(_t("Doktor: Fehler {e}", e=e))
    settings.set("nightshift.last_run", datetime.now().strftime("%Y-%m-%d"))
    settings.set("nightshift.last_ts", started)
    try:
        _diary_write(started, learned, changes, imp, report + probleme, ideas)
    except OSError as e:
        store.log(f"Traum-Tagebuch: {e}", "warn")
    for i in ideas:  # Vorschläge als eigene, freundliche Nachricht
        await channels.deliver("💡 " + _t("Mir ist etwas aufgefallen"), f"{i['why']}\n\n{_t('Vorschlag')}: **{i['title']}** ({takt.in_worten(i['schedule'])})\n"
                               + _t("Annehmen oder ablehnen: Automatik → 🌙 Schlafen → Vorschläge"), "dashboard", "", broadcast)
    return await _guten_morgen(learned, changes, imp, probleme, broadcast)


async def _guten_morgen(learned: list, changes: dict, imp: list, probleme: list, broadcast) -> str:
    """Nur etwas sagen, wenn es etwas zu sagen gibt – nicht jede Nacht ein neues Gespräch anlegen."""
    from . import channels
    zeilen = [*(f"- 🧠 {x}" for x in learned[:8]), *(f"- 🧹 {x}" for x in changes.get("merged", [])[:5]), *(f"- 🗑 {x}" for x in changes.get("removed", [])[:5]),
              *(f"- 🧩 {_t('Skill verbessert:')} {x}" for x in imp), *(f"- ⚠️ {x}" for x in probleme[:5])]
    kurz = _t("Neu gelernt: {a} · zusammengefasst: {b} · entfernt: {c}", a=len(learned), b=len(changes.get("merged", [])), c=len(changes.get("removed", [])))
    store.log("Ausgeschlafen – " + kurz)
    if not zeilen:
        return _t("Ruhige Nacht: nichts zu ändern.")
    text = f"{kurz}\n\n" + "\n".join(zeilen) + "\n\n" + _t("Alles nachlesen und rückgängig machen: Automatik → 🌙 Schlafen → Traum-Tagebuch")
    sid = store.new_session(title="🌙 " + _t("Ausgeschlafen"), source="zeitplan")
    store.add_message(sid, {"role": "assistant", "content": text})
    await channels.deliver("🌙 " + _t("Ausgeschlafen"), text, "dashboard", sid, broadcast)
    return text
