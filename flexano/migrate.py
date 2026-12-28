"""Umzug & Sync: Wissen und Skills zwischen Flexano, Hermes Agent und OpenClaw übertragen – in beide Richtungen,
einmalig oder dauerhaft abgeglichen.

Hermes   (~/.hermes):              memories/MEMORY.md, memories/USER.md (Einträge mit „§“ getrennt), SOUL.md,
                                    skills/<kategorie>/<name>/SKILL.md, cron/jobs.json
OpenClaw (~/.openclaw/workspace):  MEMORY.md, USER.md (Markdown-Listen), SOUL.md, memory/JJJJ-MM-TT.md (Tagebuch),
                                    skills/<name>/SKILL.md  (+ ~/.openclaw/skills)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from .config import DATA, SKILLS_DIR, settings
from . import ablage, features, store
from .abgleich import ohne_doppelte, zusammenfuehren
from .i18n import t as _t

ITEMS = {"memory": "Notizen (MEMORY.md)", "user": "Wissen über dich (USER.md)", "persona": "Persönlichkeit (SOUL.md)",
         "skills": "Skills", "diary": "Tagebuch-Notizen → Wissensbasis", "jobs": "Zeitpläne"}


def items_labels() -> dict:
    """Bezeichnungen in der Sprache der Oberfläche (für das Dashboard)."""
    return {"memory": _t("Notizen (MEMORY.md)"), "user": _t("Wissen über dich (USER.md)"), "persona": _t("Persönlichkeit (SOUL.md)"),
            "skills": _t("Skills"), "diary": _t("Tagebuch-Notizen → Wissensbasis"), "jobs": _t("Zeitpläne")}


# ------------------------------------------------------------------ Wo liegen Hermes und OpenClaw?
def default_path(kind: str) -> Path:
    if kind == "hermes":
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
    return Path(os.environ.get("OPENCLAW_HOME") or Path.home() / ".openclaw").expanduser()


def target_path(kind: str) -> Path:
    p = (settings.get(f"sync.{kind}.path") or "").strip()
    return Path(p).expanduser() if p else default_path(kind)


def _oc_workspace(base: Path) -> Path:
    # Man kann den OpenClaw-Ordner oder direkt den Workspace angeben
    return base if (base / "SOUL.md").exists() or (base / "MEMORY.md").exists() or base.name.startswith("workspace") else base / "workspace"


def paths(kind: str, base: Path | None = None) -> dict:
    base = base or target_path(kind)
    if kind == "hermes":
        return {"base": base, "memory": base / "memories" / "MEMORY.md", "user": base / "memories" / "USER.md", "persona": base / "SOUL.md",
                "skills": [base / "skills"], "skills_write": base / "skills" / "flexano", "jobs": base / "cron" / "jobs.json", "diary": None}
    ws = _oc_workspace(base)
    return {"base": base, "memory": ws / "MEMORY.md", "user": ws / "USER.md", "persona": ws / "SOUL.md",
            "skills": [ws / "skills", base / "skills"], "skills_write": ws / "skills", "jobs": None, "diary": ws / "memory"}


def detect() -> dict:
    out = {}
    for kind in ("hermes", "openclaw"):
        p = paths(kind)
        found = p["base"].exists()
        out[kind] = {"path": str(p["base"]), "found": found, "label": "Hermes Agent" if kind == "hermes" else "OpenClaw",
                     "sync": settings.get(f"sync.{kind}") or {}, "counts": preview(kind)["counts"] if found else {}}
    return out


# ------------------------------------------------------------------ Lesen & Schreiben der fremden Formate
def _read_entries(path: Path | None, kind: str) -> list[str]:
    if not path or not path.exists():
        return []
    txt = path.read_text("utf-8", "replace")
    if kind == "hermes":  # nur eine Zeile allein mit „§“ trennt – „§ 573c BGB“ gehört zum Text
        return [e.strip() for e in store._SEP_LINE.split(txt) if e.strip()]
    # OpenClaw: Markdown – Listenpunkte sind Einträge; Absätze ohne Liste als ganzer Eintrag
    entries, para = [], []
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("#") or s.startswith("<!--"):
            if para:
                entries.append(" ".join(para)); para = []
            continue
        m = re.match(r"^[-*+]\s+(.*)", s)
        if m:
            if para:
                entries.append(" ".join(para)); para = []
            entries.append(m.group(1).strip())
        elif s:
            para.append(s)
        elif para:
            entries.append(" ".join(para)); para = []
    if para:
        entries.append(" ".join(para))
    return [e for e in entries if len(e) > 2]


def _backup(path: Path):
    """Vor der ersten Änderung am Tag eine Sicherung danebenlegen; die zehn neuesten bleiben."""
    if not path.exists():
        return
    alte = sorted(path.parent.glob(f"{path.name}.flexano-sicherung-*"))
    if not any(time.strftime("%Y%m%d") in a.name for a in alte):
        shutil.copy2(path, path.with_name(f"{path.name}.flexano-sicherung-{time.strftime('%Y%m%d-%H%M%S')}"))
        for a in alte[:-9]:
            a.unlink(missing_ok=True)


def _write_entries(path: Path, entries: list[str], kind: str, title: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    if kind == "hermes":
        ablage.write_text(path, "\n§\n".join(entries))
        return
    old = path.read_text("utf-8", "replace") if path.exists() else ""
    head = old.split("\n- ")[0].strip() if old.strip().startswith("#") else f"# {title}"
    head = "\n".join(z for z in head.splitlines() if not re.match(r"^[-*+]\s", z.strip()))
    ablage.write_text(path, head.strip() + "\n\n" + "\n".join("- " + " ".join(e.split()) for e in entries) + "\n")


def _skill_dirs(roots: list[Path], skip: str = "") -> dict[str, Path]:
    out = {}
    for r in roots:
        if r and r.exists():
            for p in r.rglob("SKILL.md"):
                if skip and skip in p.parts:
                    continue
                s = store._parse_skill(p)
                if s and s["name"] not in out:
                    out[s["name"]] = p.parent
    return out


def _flexano_skills(exclude_from: str = "") -> dict[str, Path]:
    out = {}
    for s in store.skills_all():
        d = Path(s["path"]).parent
        if exclude_from and f"von-{exclude_from}" in d.parts:
            continue  # was von dort kam, nicht zurückschicken
        if "importiert" in d.parts:
            continue
        out[s["name"]] = d
    return out


# ------------------------------------------------------------------ Vorschau
def preview(kind: str) -> dict:
    p = paths(kind)
    flexano_mem, flexano_user = store.mem_entries("memory"), store.mem_entries("user")
    their_mem, their_user = _read_entries(p["memory"], kind), _read_entries(p["user"], kind)
    theirs = _skill_dirs(p["skills"], skip="flexano" if kind == "hermes" else "")
    mine = _flexano_skills(kind)
    have = {s["name"] for s in store.skills_all()}
    jobs = _read_jobs(p) if p["jobs"] else []
    diary = sorted(p["diary"].glob("*.md")) if p["diary"] and p["diary"].exists() else []
    def neue(da: list[str], dazu: list[str]) -> int:
        return len(ohne_doppelte(da, dazu)) - len(ohne_doppelte(da))
    new_mem, new_user = neue(flexano_mem, _ohne_lektionen(their_mem)), neue(flexano_user, their_user)
    return {"counts": {
        "import": {"memory": max(0, new_mem), "user": max(0, new_user), "skills": len([n for n in theirs if n not in have]),
                   "persona": 1 if p["persona"].exists() else 0, "jobs": len(jobs), "diary": len(diary)},
        "export": {"memory": neue(their_mem, flexano_mem), "user": neue(their_user, flexano_user),
                   "skills": len([n for n in mine if n not in theirs]), "persona": 1},
        "theirs": {"memory": len(their_mem), "user": len(their_user), "skills": len(theirs)}}}


LEKTION = "Lektion: "  # so stehen Flexanos Lektionen drüben zwischen den Notizen


def _ohne_lektionen(entries: list[str]) -> list[str]:
    return [e for e in entries if not e.startswith(LEKTION)]


def _read_jobs(p) -> list[dict]:
    try:
        data = json.loads(p["jobs"].read_text("utf-8"))
        jobs = data.get("jobs", data) if isinstance(data, dict) else data
        if isinstance(jobs, dict):
            jobs = [{**v, "id": v.get("id") or k} for k, v in jobs.items()]
        return [j for j in jobs if isinstance(j, dict) and j.get("prompt")]
    except Exception:
        return []


# ------------------------------------------------------------------ Übertragen
def import_from(kind: str, items: list[str]) -> list[str]:
    p = paths(kind)
    label = "Hermes" if kind == "hermes" else "OpenClaw"
    log = []
    for tgt in ("memory", "user"):
        if tgt in items:
            mine = store.mem_entries(tgt)
            merged = mine + ohne_doppelte(mine, _ohne_lektionen(_read_entries(p[tgt], kind)))[len(ohne_doppelte(mine)):]
            if len(merged) > len(mine):
                features.checkpoint(store.MEM_FILES[tgt], f"Import von {label}")
                store.mem_write(tgt, store.SEP.join(merged))
            log.append(_t("{name}: {n} neue Einträge", name=items_labels()[tgt], n=len(merged) - len(mine)))
    if "persona" in items and p["persona"].exists():
        soul = p["persona"].read_text("utf-8", "replace").strip()
        if soul and soul != (settings.get("general.persona") or "").strip():
            _backup_persona()
            settings.set("general.persona", soul[:6000])
            log.append(_t("Persönlichkeit übernommen (SOUL.md)"))
    if "skills" in items:
        n = 0
        have = {s["name"] for s in store.skills_all()}
        for name, d in _skill_dirs(p["skills"], skip="flexano" if kind == "hermes" else "").items():
            if name in have:
                continue
            dest = SKILLS_DIR / f"von-{kind}" / (store._slug(name) or "skill")
            shutil.copytree(d, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.pyc", "__pycache__", "node_modules", ".git"))
            n += 1
        log.append(_t("Skills: {n} übernommen", n=n))
    if "diary" in items and p["diary"] and p["diary"].exists():
        n = 0
        known = {d["name"] for d in features.knowledge_list()}
        for f in sorted(p["diary"].glob("*.md")):
            nm = f"{label}-Tagebuch {f.stem}"
            if nm not in known:
                features.knowledge_add(f, nm)
                n += 1
        log.append(_t("Tagebuch: {n} Tage in die Wissensbasis", n=n))
    if "jobs" in items and p["jobs"]:
        from .scheduler import verstehen
        n = 0
        names = {j["name"] for j in store.jobs_all()}
        for j in _read_jobs(p):
            sch = j.get("schedule") or {}
            expr = sch.get("expr") if isinstance(sch, dict) else str(sch)
            if isinstance(sch, dict) and sch.get("kind") == "interval":
                mins = sch.get("minutes") or (sch.get("seconds") or 0) / 60 or sch.get("every")
                expr = f"every {int(mins)}m" if mins else None
            name = f"{j.get('name') or j['id']} ({label})"
            plan, naechster = verstehen(str(expr or ""))
            if not plan or name in names or naechster is None:
                continue
            store.job_save({"name": name, "schedule": plan, "prompt": j["prompt"], "deliver": "dashboard", "enabled": False, "next_run": naechster})
            n += 1
        log.append(_t("Zeitpläne: {n} übernommen (ausgeschaltet, damit nichts doppelt läuft)", n=n))
    store.log(f"Import von {label}: " + "; ".join(log))
    return log


def export_to(kind: str, items: list[str]) -> list[str]:
    p = paths(kind)
    label = "Hermes" if kind == "hermes" else "OpenClaw"
    log = []
    for tgt in ("memory", "user"):
        if tgt in items:
            theirs = _read_entries(p[tgt], kind)
            mine = store.mem_entries(tgt)
            if tgt == "memory":
                mine = mine + [LEKTION + z for z in store.mem_entries("lessons")]
            merged = theirs + ohne_doppelte(theirs, mine)[len(ohne_doppelte(theirs)):]
            if len(merged) > len(theirs) or not p[tgt].exists():
                _write_entries(p[tgt], merged, kind, "Erinnerungen" if tgt == "memory" else "Über den Nutzer")
            log.append(_t("{name}: {n} neue Einträge", name=items_labels()[tgt], n=len(merged) - len(theirs)))
    if "persona" in items:
        _backup(p["persona"]) if p["persona"].exists() else p["persona"].parent.mkdir(parents=True, exist_ok=True)
        ablage.write_text(p["persona"], (settings.get("general.persona") or "") + "\n")
        log.append(_t("Persönlichkeit geschrieben (SOUL.md)"))
    if "skills" in items:
        n = 0
        theirs = _skill_dirs(p["skills"])
        for name, d in _flexano_skills(kind).items():
            if name in theirs:
                continue
            dest = p["skills_write"] / (store._slug(name) or "skill")
            shutil.copytree(d, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".disabled", "__pycache__"))
            n += 1
        log.append(_t("Skills: {n} übertragen", n=n))
    store.log(f"Export zu {label}: " + "; ".join(log))
    return log


def _backup_persona():
    """Die bisherige Persönlichkeit als Datei aufheben, bevor eine andere sie ersetzt."""
    alt = (settings.get("general.persona") or "").strip()
    if alt:
        ablage.write_text(DATA / "memory" / f"persoenlichkeit-{time.strftime('%Y%m%d-%H%M%S')}.md", alt + "\n")


STAND = DATA / "sync_stand.json"  # was beim letzten Abgleich auf beiden Seiten stand


def sync(kind: str) -> list[str]:
    """Abgleich in beide Richtungen. Neues geht auf die andere Seite, Gelöschtes wird dort auch gelöscht (siehe abgleich.py),
    bei gleichen Skills gewinnt die neuere Fassung."""
    items = [i for i in (settings.get(f"sync.{kind}.items") or ["memory", "user", "skills"]) if i in ("memory", "user", "skills")]
    p, log = paths(kind), []
    label = "Hermes" if kind == "hermes" else "OpenClaw"
    alles = ablage.read_json(STAND, {})
    stand = alles.get(kind) if isinstance(alles.get(kind), dict) else {}
    archiv = store.ARCHIVE.read_text("utf-8", "replace") if store.ARCHIVE.exists() else ""
    for tgt in ("memory", "user"):
        if tgt not in items:
            continue
        dort = _read_entries(p[tgt], kind)
        lektionen = [e[len(LEKTION):] for e in dort if e.startswith(LEKTION)] if tgt == "memory" else []
        dort = _ohne_lektionen(dort) if tgt == "memory" else dort
        neu_dort, geaendert, zahlen = [], False, {"neu": 0, "weg": 0}
        for ziel, fern in [(tgt, dort)] + ([("lessons", lektionen)] if tgt == "memory" else []):
            with ablage.lock(store.MEM_FILES[ziel]):
                hier = store.mem_entries(ziel)
                e = zusammenfuehren(stand.get(ziel), hier, fern, archiv)
                if e["hier"] != hier:
                    features.checkpoint(store.MEM_FILES[ziel], f"Abgleich mit {label}")
                    store.mem_write(ziel, store.SEP.join(e["hier"]))
            if e["unsicher"]:
                log.append(_t("{name}: Auf einer Seite fehlt auf einmal sehr viel – vorsichtshalber nichts gelöscht.", name=items_labels()[tgt]))
            geaendert = geaendert or e["dort"] != fern
            neu_dort += [LEKTION + z for z in e["dort"]] if ziel == "lessons" else e["dort"]
            zahlen["neu"] += e["hier_neu"] + e["dort_neu"]
            zahlen["weg"] += e["hier_weg"] + e["dort_weg"]
            da = {" ".join(x.lower().split()) for x in e["dort"]}
            stand[ziel] = [x for x in e["hier"] if " ".join(x.lower().split()) in da]
        if geaendert:
            _write_entries(p[tgt], neu_dort, kind, "Erinnerungen" if tgt == "memory" else "Über den Nutzer")
        log.append(_t("{name}: {n} ergänzt, {w} entfernt", name=items_labels()[tgt], n=zahlen["neu"], w=zahlen["weg"]))
    if "skills" in items:
        log.append(_sync_skills(kind, p, stand))
    ablage.write_json(STAND, {**alles, kind: stand})
    settings.set(f"sync.{kind}.last", time.time())
    return log


def _sync_skills(kind: str, p: dict, stand: dict) -> str:
    """Fehlende Skills auf beide Seiten bringen, Geändertes nach Datum. Wurde einer gelöscht, kommt er nicht zurück – auf der anderen Seite bleibt er liegen."""
    ignore = shutil.ignore_patterns(".disabled", "*.pyc", "__pycache__", "node_modules", ".git")
    bekannt = set(stand.get("skills") or [])
    dort, hier = _skill_dirs(p["skills"], skip="flexano" if kind == "hermes" else ""), {s["name"]: Path(s["path"]) for s in store.skills_all()}
    neu = aktualisiert = 0
    for name, d in dort.items():
        if name not in hier and name not in bekannt:
            shutil.copytree(d, SKILLS_DIR / f"von-{kind}" / (store._slug(name) or "skill"), dirs_exist_ok=True, ignore=ignore)
            neu += 1
    alle_dort = _skill_dirs(p["skills"])
    for name, d in _flexano_skills(kind).items():
        if name not in alle_dort and name not in bekannt:
            shutil.copytree(d, p["skills_write"] / (store._slug(name) or "skill"), dirs_exist_ok=True, ignore=ignore)
            neu += 1
    for name, meins in hier.items():
        o = alle_dort[name] / "SKILL.md" if name in alle_dort else None
        if not o or not o.exists() or o.read_bytes() == meins.read_bytes():
            continue
        if o.stat().st_mtime > meins.stat().st_mtime + 2:
            features.checkpoint(meins, f"Abgleich mit {kind}")
            shutil.copy2(o, meins)
        else:
            _backup(o)
            shutil.copy2(meins, o)
        aktualisiert += 1
    stand["skills"] = sorted(bekannt | (set(_skill_dirs(p["skills"])) & {s["name"] for s in store.skills_all()}))
    return _t("Skills: {n} neu, {a} aktualisiert", n=neu, a=aktualisiert)


async def loop():
    """Läuft im Hintergrund: Abgleich alle X Minuten, wenn eingeschaltet."""
    import asyncio
    while True:
        for kind in ("hermes", "openclaw"):
            c = settings.get(f"sync.{kind}") or {}
            if c.get("enabled") and time.time() - float(c.get("last") or 0) > float(c.get("interval") or 30) * 60:
                if paths(kind)["base"].exists():
                    try:
                        await asyncio.get_running_loop().run_in_executor(None, sync, kind)
                    except Exception as e:
                        store.log(f"Sync mit {kind}: {e}", "warn")
                        settings.set(f"sync.{kind}.last", time.time())
        await asyncio.sleep(60)
