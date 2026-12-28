"""Flexano-Doktor: prüft alles und repariert selbst, was sich gefahrlos reparieren lässt.

Läuft automatisch beim Start und alle 30 Minuten, auf Knopfdruck im Dashboard
und im Terminal mit:  flexano doctor

Was der Doktor nicht tut: Er wirft kein Modell hinaus und sortiert keins um, nur weil es gerade am Limit ist – das legt sich von selbst. Und was du geschrieben
hast (eigene Werkzeuge, Skills), schiebt er nicht weg, sondern sagt, was daran nicht stimmt. Langsame Prüfungen laufen nebenher, das Dashboard wartet nie darauf.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

from . import config, i18n
from .config import DATA, DEFAULTS, ROOT, SKILLS_DIR, pip_args, settings
from .fehler import swallowed
from .i18n import t as _t

LAST: dict = {"ts": 0, "findings": [], "running": False}
STUMM = 30 * 60           # so viele Sekunden ohne jedes Lebenszeichen, dann hängt eine Aufgabe
STUMM_WERKZEUG = 3 * 3600  # … und wenn gerade ein Werkzeug arbeitet (ein großer Download, ein langer Befehl)


def F(area, name, status, detail="", fixed=False, fix=""):
    return {"area": area, "name": name, "status": status, "detail": detail, "fixed": fixed, "fix": fix}


# ================================================================== Grundlagen
def check_basics(fix: bool) -> list:
    out = []
    v = sys.version_info
    out.append(F(_t("Grundlagen"), _t("Python-Version"), "ok" if v >= (3, 10) else "fail", f"{v.major}.{v.minor}"))
    missing = []
    for mod in ("fastapi", "uvicorn", "httpx", "anthropic", "yaml", "websockets", "pypdf", "multipart"):
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append(mod)
    if missing and fix:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", *pip_args()], capture_output=True, text=True, timeout=600)
        out.append(F(_t("Grundlagen"), _t("Programm-Bausteine"), "ok" if r.returncode == 0 else "fail",
                     _t("fehlten: {liste} – {ergebnis}", liste=", ".join(missing), ergebnis=_t("nachinstalliert") if r.returncode == 0 else r.stderr[-300:]), fixed=r.returncode == 0))
    else:
        out.append(F(_t("Grundlagen"), _t("Programm-Bausteine"), "fail" if missing else "ok",
                     _t("fehlen: {liste}", liste=", ".join(missing)) if missing else _t("alle vorhanden"), fix="nachinstallieren" if missing else ""))
    created = []
    for d in (DATA, SKILLS_DIR, Path(settings.get("tools.workdir") or DATA / "workspace"), DATA / "memory", DATA / "agents",
              DATA / "logs", DATA / "checkpoints", DATA / "knowledge", DATA / "plugins"):
        if not d.exists():
            if fix:
                d.mkdir(parents=True, exist_ok=True)
                created.append(d.name)
    try:
        t = DATA / ".schreibtest"
        t.write_text("ok")
        t.unlink()
        out.append(F(_t("Grundlagen"), _t("Ordner"), "ok", (_t("neu angelegt:") + " " + ", ".join(created)) if created else _t("alle da und beschreibbar"), fixed=bool(created)))
    except Exception as e:
        out.append(F(_t("Grundlagen"), _t("Ordner"), "fail", _t("Datenordner nicht beschreibbar: {e}", e=e)))
    free = shutil.disk_usage(DATA).free / 1e9
    out.append(F(_t("Grundlagen"), _t("Speicherplatz"), "ok" if free > 2 else "warn" if free > 0.5 else "fail", _t("{gb} GB frei", gb=f"{free:.1f}")))
    sf = config.SECRETS_FILE
    if sf.exists() and sys.platform == "win32":  # Windows: Benutzerordner ist schon privat
        out.append(F(_t("Grundlagen"), _t("Schutz der Keys"), "ok", _t("liegt in deinem Benutzerordner")))
    elif sf.exists():
        mode = stat.S_IMODE(sf.stat().st_mode)
        if mode != 0o600 and fix:
            os.chmod(sf, 0o600)
            out.append(F(_t("Grundlagen"), _t("Schutz der Keys"), "ok", _t("Dateirechte waren zu offen – auf „nur du“ gesetzt"), fixed=True))
        else:
            out.append(F(_t("Grundlagen"), _t("Schutz der Keys"), "ok" if mode == 0o600 else "warn", _t("nur für dich lesbar") if mode == 0o600 else oct(mode)))
    for r in config.REPAIRS:
        out.append(F(_t("Grundlagen"), _t("Einstellungsdatei"), "warn", r, fixed=True))
    config.REPAIRS.clear()
    week = time.time() - 7 * 86400
    for k in sorted(DATA.glob("*.kaputt-*")):
        if k.stat().st_mtime > week:
            out.append(F(_t("Grundlagen"), _t("Wiederhergestellt"), "warn",
                         _t("{datei} war beschädigt und wurde aus der Sicherung wiederhergestellt ({zeit})", datei=k.name.split(".kaputt")[0], zeit=time.strftime("%d.%m. %H:%M", time.localtime(k.stat().st_mtime)))))
    return out


# ================================================================== Einstellungen
def check_settings(fix: bool) -> list:
    from .tools import _MODULE, TOOLS
    out = []
    lv = settings.get("regler.level")
    if not isinstance(lv, int) or not 0 <= lv <= 3:
        if fix:
            settings.set("regler.level", 0)
        out.append(F(_t("Einstellungen"), _t("Regler"), "warn", _t("ungültiger Wert {wert}", wert=repr(lv)) + (" " + _t("– auf 0 gesetzt") if fix else ""), fixed=fix))
    known = {t.group for t in TOOLS.values()} | {"plugin"}
    en = settings.get("tools.enabled") or []
    bad = [g for g in en if g not in known and not str(g).startswith("mcp:")]
    if bad and all(f"{__package__}.{m}" in sys.modules for m in _MODULE):  # ließ sich ein Modul nicht laden, fehlen seine Gruppen nur gerade
        if fix:
            settings.set("tools.enabled", [g for g in en if g not in bad])
        out.append(F(_t("Einstellungen"), _t("Werkzeug-Liste"), "warn", _t("unbekannte Einträge {liste}", liste=", ".join(map(str, bad))) + (" " + _t("entfernt") if fix else ""), fixed=fix))
    provs = settings.providers()
    removed, nokey = [], []
    for role in ("free_main", "free_fast", "free_checker", "premium", "vision"):
        refs = settings.get(f"models.{role}") or []
        good = []
        for r in refs:
            if not isinstance(r, str) or ":" not in r or r.split(":", 1)[0] not in provs:
                removed.append(f"{role}: {r}")
                continue
            if not provs[r.split(":", 1)[0]].get("has_key"):
                nokey.append(r)
            good.append(r)
        if len(good) != len(refs) and fix:
            settings.set(f"models.{role}", good)
    if removed:
        out.append(F(_t("Einstellungen"), _t("Modell-Einträge"), "warn", (_t("kaputte Einträge entfernt:") if fix else _t("kaputte Einträge:")) + " " + ", ".join(removed), fixed=fix))
    def nutzbar(refs) -> list[str]:
        return [r for r in refs or [] if isinstance(r, str) and (c := provs.get(r.split(":", 1)[0])) and c.get("has_key") and c.get("enabled", True)]

    haupt, premium = nutzbar(settings.get("models.free_main")), nutzbar(settings.get("models.premium"))
    if haupt or premium and settings.get("regler.level") in (2, 3):
        n = len(haupt) or len(premium)
        out.append(F(_t("Einstellungen"), _t("Modelle"), "ok", (_t("1 Hauptmodell nutzbar") if n == 1 else _t("{n} Hauptmodelle nutzbar", n=n)) + (_t("; ohne Key: {n}", n=len(set(nokey))) if nokey else "")))
    elif (refill := nutzbar(DEFAULTS["models"]["free_main"])) and fix:
        settings.set("models.free_main", refill)
        out.append(F(_t("Einstellungen"), _t("Hauptmodell"), "warn", _t("kein nutzbares Modell eingestellt – Standardmodelle wieder eingetragen"), fixed=True))
    else:
        out.append(F(_t("Einstellungen"), _t("Hauptmodell"), "fail", _t("kein Modell mit API-Key – unter „Modelle & Keys“ einen Key eintragen")))
    wd = Path(settings.get("tools.workdir") or "")
    if not wd.is_dir():
        if fix:
            wd = DATA / "workspace"
            wd.mkdir(parents=True, exist_ok=True)
            settings.set("tools.workdir", str(wd))
        out.append(F(_t("Einstellungen"), _t("Arbeitsordner"), "warn", _t("existierte nicht") + (" " + _t("– Standardordner gesetzt") if fix else ""), fixed=fix))
    if settings.get("server.host") not in ("127.0.0.1", "localhost") and not settings.get("server.password"):
        out.append(F(_t("Einstellungen"), _t("Dashboard-Sicherheit"), "fail", _t("Dashboard ist im Netzwerk erreichbar, aber ohne Passwort! (Alle Einstellungen → Dashboard)")))
    return out


# ================================================================== Daten
def _datenbank_pruefen(datei: Path) -> str:
    """„ok“ oder was nicht stimmt. Mit eigener Verbindung, die nur liest: Die Prüfung dauert bei großen Datenbanken und soll niemanden aufhalten."""
    con = sqlite3.connect(f"file:{datei}?mode=ro", uri=True, timeout=30)
    try:
        return "; ".join(str(r[0]) for r in con.execute("PRAGMA quick_check(5)"))
    finally:
        con.close()


def check_data(fix: bool) -> list:
    from . import features, store
    out = []
    try:
        val = _datenbank_pruefen(store.DB_FILE)
        if val == "ok":
            out.append(F(_t("Daten"), _t("Datenbank"), "ok", _t("in Ordnung")))
        else:
            wieder = False
            if fix:
                kopie = store.DB_FILE.with_name(f"flexano.db.sicherung-{int(time.time())}")
                if not list(DATA.glob("flexano.db.sicherung-*")):  # eine Kopie genügt, nicht alle 30 Minuten eine neue
                    shutil.copy(store.DB_FILE, kopie)
                store.q("REINDEX")
                wieder = _datenbank_pruefen(store.DB_FILE) == "ok"
            out.append(F(_t("Daten"), _t("Datenbank"), "ok" if wieder else "fail",
                         _t("Fehler: {fehler}", fehler=val[:200]) + (" " + (_t("– Sicherung angelegt, Index neu aufgebaut") if wieder else _t("– eine Kopie liegt im Datenordner, reparieren ging nicht")) if fix else ""), fixed=wieder))
    except Exception as e:
        out.append(F(_t("Daten"), _t("Datenbank"), "fail", str(e)[:200]))
    try:
        n = store.q("SELECT COUNT(*) n FROM usage", one=True)["n"]
        if n > 200000 and fix:
            store.q("DELETE FROM usage WHERE ts < ?", (time.time() - 120 * 86400,))
            out.append(F(_t("Daten"), _t("Statistik"), "ok", _t("alte Einträge (über 4 Monate) aufgeräumt"), fixed=True))
    except Exception:
        swallowed()
    cps = sorted((DATA / "checkpoints").iterdir()) if (DATA / "checkpoints").exists() else []
    if len(cps) > 300 and fix:
        for d in cps[:-300]:
            shutil.rmtree(d, ignore_errors=True)
        out.append(F(_t("Daten"), _t("Sicherungspunkte"), "ok", _t("{n} alte entfernt", n=len(cps) - 300), fixed=True))
    kaputt, ohne = [], []
    for sk in store.skills_all():
        if not sk["enabled"]:
            continue
        if sk["text"].startswith("---") and not sk["meta"]:
            kaputt.append(sk["dir"])
        elif not sk["description"]:
            ohne.append(sk["dir"])
    if kaputt:
        out.append(F(_t("Daten"), _t("Skills"), "warn", _t("Der Kopf der Datei ist fehlerhaft, Flexano findet den Skill deshalb nicht:") + " " + ", ".join(kaputt)))
    if ohne:
        out.append(F(_t("Daten"), _t("Skills"), "warn", _t("ohne Beschreibung, Flexano weiß deshalb nicht, wann er passt:") + " " + ", ".join(ohne)))
    if not kaputt and not ohne:
        out.append(F(_t("Daten"), _t("Skills"), "ok", _t("{n} in Ordnung", n=len(store.skills_all()))))
    bad_plugins = [p for p in features.plugins_all() if p.get("error")]
    out.append(F(_t("Daten"), _t("Eigene Werkzeuge"), "warn" if bad_plugins else "ok",
                 "; ".join(f"{p.get('name') or p['file']}: {str(p['error'])[:120]}" for p in bad_plugins) + " " + _t("– in der Werkstatt reparieren oder löschen") if bad_plugins else _t("in Ordnung")))
    bad_agents = []
    for p in (DATA / "agents").glob("*.json"):
        try:
            json.loads(p.read_text("utf-8"))
        except Exception:
            bad_agents.append(p.name)
            if fix:
                p.rename(p.with_name(p.name + ".kaputt"))
    if bad_agents:
        out.append(F(_t("Daten"), _t("Agenten-Profile"), "warn", _t("kaputte Dateien beiseitegelegt:") + " " + ", ".join(bad_agents), fixed=fix))
    for tgt in ("user", "memory"):
        size = len(store.mem_read(tgt))
        lim = store.mem_limit(tgt)
        if size > lim * 1.5:
            out.append(F(_t("Daten"), _t("Gedächtnis"), "warn", _t("{tgt}: {size} Zeichen (Grenze {lim}) – beim Schlafen räumt Flexano auf", tgt=tgt, size=size, lim=lim)))
    return out


# ================================================================== Laufzeit (nur wenn der Server läuft)
def _flexano_pids() -> list[int]:
    """Nur der Server selbst („python -m flexano run“) dieser Installation – nicht „flexano doctor“ oder der Wächter."""
    try:
        import psutil
    except Exception:
        return []
    pids, home = [], os.environ.get("FLEXANO_HOME", "")
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = [c for c in (p.info["cmdline"] or []) if not c.startswith("-X") and c != "utf8"]
            if len(cmd) >= 3 and (cmd[-2:] == ["-m", "flexano"] or cmd[-3:] == ["-m", "flexano", "run"]):
                if Path(p.cwd()).resolve() != ROOT:
                    continue
                try:
                    same = p.environ().get("FLEXANO_HOME", "") == home
                except Exception:
                    same = False  # nicht feststellbar → lieber in Ruhe lassen
                if same:
                    pids.append(p.pid)
        except Exception:
            swallowed()
    return pids


def _doppelte(fix: bool) -> dict:
    from .osapi import own_family, terminate
    fam = own_family()  # venv unter Windows: Starter-Prozess + echter Prozess gehören zusammen
    others = [p for p in _flexano_pids() if p not in fam]
    if not others:
        return F(_t("Laufzeit"), _t("Prozesse"), "ok", _t("Flexano läuft genau einmal"))
    if fix:
        for p in others:
            terminate(p, force=True)
    return F(_t("Laufzeit"), _t("Doppelte Flexano-Prozesse"), "warn", _t("{n} alte(r) Prozess(e)", n=len(others)) + (" " + _t("beendet") if fix else ""), fixed=fix)


def _abgefangen() -> dict:
    from .fehler import summary
    n, top = summary(24)
    if not n:
        return F(_t("Laufzeit"), _t("Abgefangene Fehler (24 h)"), "ok", _t("keine"))
    return F(_t("Laufzeit"), _t("Abgefangene Fehler (24 h)"), "ok" if n < 100 else "warn",
             _t("{n} kleinere Fehler abgefangen – häufigste Stellen: {wo}", n=n, wo=" · ".join(f"{w} ×{k}" for w, k, _x in top)))


async def check_runtime(fix: bool) -> list:
    from . import agent as agent_mod, automatisch, channels, extensions, mcp, scheduler, store, telegram
    from .ausloeser import alle as ausloeser_alle
    lz = _t("Laufzeit")
    out = [await asyncio.to_thread(_doppelte, fix)]
    stuck = [r for r in agent_mod.ACTIVE_RUNS.values() if time.time() - max(r["started"], r.get("zuletzt") or 0) > (STUMM_WERKZEUG if r.get("im_werkzeug") else STUMM)]
    for r in stuck:
        if fix:
            r["ctx"].stats["cancel"] = True
    if stuck:
        out.append(F(lz, _t("Hängende Aufgaben"), "warn", _t("{n} seit über 30 Min. ohne Lebenszeichen", n=len(stuck)) + (" " + _t("– abgebrochen") if fix else ""), fixed=fix))
    old = [a for a in agent_mod.APPROVALS.values() if time.time() - a["ts"] > float(settings.get("tools.approval_timeout", 300)) + 60]
    for a in old:
        if fix:
            agent_mod.resolve_approval(a["id"], False)
    if old:
        out.append(F(_t("Laufzeit"), _t("Offene Erlaubnis-Fragen"), "warn", _t("{n} veraltet", n=len(old)) + (" " + _t("– abgelehnt") if fix else ""), fixed=fix))
    for x in extensions.all_info():
        if x["enabled"] and x["error"]:
            if fix:
                await extensions.load(x["name"])
            again = extensions.LOADED.get(x["name"], {}).get("error")
            out.append(F(lz, _t("Erweiterung {name}", name=x["title"]), "fail" if again else "ok",
                         (again or _t("nach Neuladen wieder in Ordnung"))[:200] + (" " + _t("– in der Werkstatt „🩹 Fehler von KI reparieren lassen“") if again else ""), fixed=fix and not again))
    for m in mcp.status():
        if not m["error"]:
            continue
        name = _t("App {name}", name=m["name"])
        if m["needs_login"]:  # da hilft kein Neustart
            out.append(F(lz, name, "warn", _t("wartet auf deine Anmeldung (Apps → anmelden)")))
            continue
        again = m["error"]
        if fix:
            again = await mcp.neu_starten(m["name"])
        out.append(F(lz, name, "fail" if again else "ok", again[:200] if again else _t("nach einem Neustart wieder verbunden"), fixed=fix and not again))
    for ch, st in channels.status().items():
        if not (settings.get("telegram.enabled") if ch == "telegram" else settings.get(f"channels.{ch}.enabled")):
            continue
        name = _t("Kanal {name}", name=channels.LABELS.get(ch, ch))
        if st.get("running") and not st.get("error"):
            out.append(F(lz, name, "ok", (_t("verbunden") + " " + (st.get("info") or "")).strip()))
            continue
        lebt = telegram.laeuft() if ch == "telegram" else channels.laeuft(ch)  # verbindet sich sonst von selbst neu
        if fix and not lebt:
            telegram.restart() if ch == "telegram" else channels.restart(ch)
        out.append(F(lz, name, "fail", (st.get("error") or _t("nicht verbunden"))[:200] + " " + (_t("– versucht es von selbst weiter") if lebt else _t("– neu gestartet") if fix else "")))
    for j in store.jobs_all():
        if j["enabled"] and not j["next_run"]:
            plan, nr = scheduler.verstehen(j["schedule"])
            if fix:
                store.q("UPDATE jobs SET schedule=?, next_run=?, enabled=? WHERE id=?", (plan or j["schedule"], nr, 1 if nr else 0, j["id"]))
            out.append(F(lz, _t("Zeitplan „{name}“", name=j["name"]), "warn", (_t("Zeitplan neu berechnet") if nr else _t("Zeitplan ungültig – ausgeschaltet")) if fix else _t("kein nächster Termin"), fixed=fix))
    spaeter = automatisch.offen()
    for t in ausloeser_alle():
        if t["enabled"] and t["last_error"] and ("trigger", t["id"]) not in spaeter:
            out.append(F(lz, _t("Auslöser „{name}“", name=t["name"]), "warn", t["last_error"][:200]))
    try:
        out.append(_abgefangen())
    except Exception as e:
        out.append(F(lz, _t("Abgefangene Fehler (24 h)"), "warn", str(e)[:200]))
    return out


# ================================================================== Verbindungen
# Adressen, die wirklich den Key prüfen. Bei diesen Anbietern antwortet die Modellliste jedem, auch mit falschem Key.
_KEY_PROBE = {"openrouter": "https://openrouter.ai/api/v1/key", "huggingface": "https://huggingface.co/api/whoami-v2"}
_LISTE_OFFEN = {"nvidia", "pollinations", "github", "chutes", "deepinfra", "novita"}  # und hier gibt es nichts Besseres


async def _key_ok(p: str, conf: dict, key: str) -> str:
    """„ok“, „falsch“, „offen“ (lässt sich so nicht prüfen) oder warum es gerade nicht geht."""
    from . import providers
    try:
        if conf["kind"] == "anthropic":
            r = await providers.http().get(conf["base_url"].rstrip("/") + "/v1/models", timeout=12, headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
        else:
            r = await providers.http().get(_KEY_PROBE.get(p) or conf["base_url"].rstrip("/") + "/models", timeout=12, headers={"Authorization": f"Bearer {key}"})
    except Exception as e:
        return providers.grund(e) if str(e) else _t("keine Verbindung")
    if r.status_code == 200:
        return "offen" if p in _LISTE_OFFEN else "ok"
    if r.status_code == 401 or r.status_code in (400, 403) and providers.fehlerart(f"400: {r.text[:500]}") == "key":  # 403 allein kann auch „diese Liste nicht“ heißen
        return "falsch"
    return "offen" if r.status_code in (403, 404, 405) else providers.grund(providers.ProviderError(f"{r.status_code}: {r.text[:200]}"))


async def _internet() -> bool:
    from . import providers

    async def eins(url: str) -> bool:
        try:
            return (await providers.http().get(url, timeout=8)).status_code < 500
        except Exception:
            return False
    return any(await asyncio.gather(*(eins(u) for u in ("https://www.google.com/generate_204", "https://one.one.one.one/"))))


async def check_connections(fix: bool, test_models: bool, sparsam: bool = False) -> list:
    from . import providers, store
    vb = _t("Verbindungen")
    out, geantwortet = [], False
    dran = [(p, conf, settings.api_keys(p)) for p, conf in settings.providers().items() if not conf.get("no_key") and conf.get("enabled", True) and settings.api_keys(p)]
    alle = await asyncio.gather(*(asyncio.gather(*(_key_ok(p, conf, k) for k in keys)) for p, conf, keys in dran))
    for (p, conf, keys), erg in zip(dran, alle):
        geantwortet = geantwortet or any(e in ("ok", "falsch", "offen") for e in erg)
        bad = [i + 1 for i, e in enumerate(erg) if e == "falsch"]
        for i in bad:
            providers.KEY_COOLDOWN[(p, i - 1)] = time.time() + 6 * 3600
        other = [e if len(keys) == 1 else _t("Key {nr}: {code}", nr=i + 1, code=e) for i, e in enumerate(erg) if e not in ("ok", "falsch", "offen")]
        if bad:
            status, detail = ("warn" if len(bad) < len(keys) else "fail"), _t("Key {nr} ungültig oder gesperrt – neuen Key eintragen", nr=", ".join(map(str, bad)))
            if len(bad) < len(keys):
                detail += " " + _t("(Flexano benutzt solange die anderen)")
        elif other:
            status, detail = "warn", "; ".join(other)
        elif "offen" in erg:
            zuletzt = store.q("SELECT MAX(ts) t FROM usage WHERE ok=1 AND model LIKE ?", (p + ":%",), one=True)["t"]
            status, detail = "ok", _t("zuletzt erfolgreich benutzt am {wann}", wann=time.strftime("%d.%m. %H:%M", time.localtime(zuletzt))) if zuletzt else _t("erreichbar, der Key zeigt sich erst beim Benutzen")
        else:
            status, detail = "ok", _t("Key gültig") if len(keys) == 1 else _t("{n} Keys gültig", n=len(keys))
        out.append(F(vb, conf["label"], status, detail))
    if not geantwortet and not await _internet():
        return [F(vb, _t("Internet"), "fail", _t("nicht erreichbar – Flexano kann solange nur lokale Modelle nutzen"))]
    out.insert(0, F(vb, _t("Internet"), "ok", _t("erreichbar")))
    if test_models:
        out += await _modelle_pruefen(sparsam)
    return out


async def _modelle_pruefen(sparsam: bool = False) -> list:
    """Antworten die eingestellten Modelle? Am Limit ist kein Fehler: Das gibt sich, und solange springt das nächste ein."""
    from . import modellwechsel
    from .automation import HEALTH, health_check
    rollen = {"free_main": _t("Hauptmodelle"), "free_fast": _t("Schnelle Modelle"), "free_checker": _t("Prüfer"), "vision": _t("Bilder verstehen")}
    vorher = {r: list(settings.get(f"models.{r}") or []) for r in rollen}
    await health_check(sparsam=sparsam)
    out = []
    for role, name in rollen.items():
        refs = settings.get(f"models.{role}") or []
        for alt in vorher[role]:  # gibt es ein Modell nicht mehr, hat modellwechsel.py es beim Testen schon ersetzt
            if alt not in refs:
                neu = modellwechsel.current(alt)
                out.append(F(_t("Verbindungen"), name, "warn", _t("{alt} gibt es nicht mehr", alt=modellwechsel.short(alt)) + (" " + _t("– ersetzt durch {neu}", neu=modellwechsel.short(neu)) if neu != alt else ""), fixed=True))
        da = {r: HEALTH[r] for r in refs if r in HEALTH}
        if not da:
            continue
        gut = [r for r, h in da.items() if h.get("ok")]
        voll = [modellwechsel.short(r) + (f" ({_t('bis')} {time.strftime('%H:%M', time.localtime(h['bis']))})" if h.get("bis") else "") for r, h in da.items() if h.get("limit")]
        rest = [f"{modellwechsel.short(r)}: {_grund(h)}" for r, h in da.items() if not h.get("ok") and not h.get("limit")]
        text = [_t("{a} von {b} antworten", a=len(gut), b=len(da))]
        if voll:
            text.append(_t("am Limit:") + " " + ", ".join(voll))
        if rest:
            text.append(_t("gestört:") + " " + ", ".join(rest))
        out.append(F(_t("Verbindungen"), name, "ok" if gut and not rest else "warn", "; ".join(text)))
    return out


def _grund(h: dict) -> str:
    from . import providers
    return providers.grund(RuntimeError(str(h.get("error") or "")))


# ================================================================== Gesamt
async def run(fix: bool = True, live: bool = True, test_models: bool = False, runtime: bool = True, sparsam: bool = False) -> dict:
    """Alles prüfen. Läuft schon eine Prüfung, wird auf sie gewartet – sonst stünde dort ein Ergebnis von vorhin.

    sparsam: Modelle, von denen wir es ohnehin wissen (heute benutzt, gerade am Limit), bekommen keine Test-Anfrage – sie zählt ja aufs Tageslimit."""
    for _ in range(600):
        if not LAST["running"]:
            break
        await asyncio.sleep(.2)
    LAST["running"] = True
    findings = []

    async def teil(name: str, was) -> None:
        try:
            findings.extend(await was)
        except Exception as e:
            findings.append(F(_t("Doktor"), name, "fail", _t("Prüfung abgestürzt: {e}", e=e)))
    try:
        await teil(_t("Grundlagen"), asyncio.to_thread(check_basics, fix))
        await teil(_t("Einstellungen"), asyncio.to_thread(check_settings, fix))
        await teil(_t("Daten"), asyncio.to_thread(check_data, fix))
        if runtime:
            await teil(_t("Laufzeit"), check_runtime(fix))
        if live:
            await teil(_t("Verbindungen"), check_connections(fix, test_models, sparsam))
        else:  # was die letzte Prüfung im Netz ergab, gilt weiter
            findings += [f for f in LAST["findings"] if f["area"] == _t("Verbindungen")]
    finally:
        LAST.update(ts=time.time(), findings=findings, running=False)
    from . import store
    for f in findings:
        if f["fixed"] and not (not live and f["area"] == _t("Verbindungen")):
            store.log(f"Doktor repariert: {f['name']} – {f['detail']}")
    return LAST


async def explain(models_level: int | None = None) -> str:
    """Die KI liest Doktor-Bericht und Fehlerprotokoll und erklärt verständlich, was los ist."""
    from . import store
    from .modelle import llm, roles
    probs = [f for f in LAST.get("findings", []) if f["status"] != "ok"]
    logs = store.q("SELECT level, msg, ts FROM logs WHERE level IN ('error','warn') ORDER BY id DESC LIMIT 40")
    text = ("Doktor-Bericht (nur Probleme):\n" + ("\n".join(f"- [{f['status']}] {f['area']} / {f['name']}: {f['detail']}" for f in probs) or "keine") +
            "\n\nLetzte Fehler/Warnungen im Protokoll:\n" + "\n".join(f"- {time.strftime('%d.%m. %H:%M', time.localtime(l['ts']))} {l['msg'][:300]}" for l in logs))
    R = roles(int(settings.get("regler.level", 0)) if models_level is None else models_level)
    quiet = lambda ev: asyncio.sleep(0)
    rep = await llm(R["planner"], [
        {"role": "system", "content": "Du bist der Techniker von Flexano, einem KI-Assistenten. Erkläre einem Laien auf " + i18n.reply_language_name() + ", kurz und freundlich: "
                                      "1) Was ist los (wichtigstes zuerst, Wiederholungen zusammenfassen), 2) Was Flexano schon selbst repariert hat, "
                                      "3) Was der Nutzer konkret tun soll (Schritt für Schritt, mit den Namen der Dashboard-Seiten). "
                                      "Wenn alles gut ist, sag das in einem Satz. Keine Fachbegriffe ohne Erklärung.\n\n"
                                      "FAKTEN über Flexano (nur diese benutzen, nichts erfinden):\n"
                                      "- Dashboard-Seiten heißen genau: Übersicht, Chat, Aufgaben, Kalender, Automatik & Mithilfe, Gedächtnis, Wissensbasis, Apps, Kanäle, Einstellungen. "
                                      "Unter Einstellungen: Modelle & Keys, Regler & Stärke, Modell-Scout, Skills, Werkstatt, Werkzeuge, Zugriff & Rechte, Nutzung & Kosten, Updates, Doktor, "
                                      "Sicherung & Papierkorb, Alle Einstellungen.\n"
                                      "- Keys trägt man unter „Modelle & Keys“ ein; pro Anbieter sind mehrere Keys möglich (automatischer Wechsel).\n"
                                      "- Modelle findet und testet man unter „Modell-Scout“, welche Flexano benutzt, steht unter „Modelle & Keys“. "
                                      "Nenne KEINE konkreten Modellnamen, die nicht im Bericht stehen.\n"
                                      "- Limits der Anbieter (429, quota, per day, „Tageslimit“) erholen sich von selbst, nach Minuten oder am nächsten Tag; Flexano weicht solange auf andere "
                                      "Modelle aus und holt automatische Aufgaben nach. Das ist kein Fehler. Mehr Anbieter eintragen gibt mehr Ausweichmöglichkeiten.\n"
                                      "- „413 Request too large“ betrifft Flexanos interne Arbeitsschritte, nicht die Länge der Nutzer-Nachrichten; "
                                      "Flexano weicht dann automatisch aus. Der Nutzer muss dafür nichts tun."},
        {"role": "user", "content": text[:12000]}], None, quiet, "doktor")
    return rep.text


def print_report(rep: dict):
    icons = {"ok": "\033[32m✔\033[0m", "warn": "\033[33m!\033[0m", "fail": "\033[31m✘\033[0m"}
    area = None
    for f in rep["findings"]:
        if f["area"] != area:
            area = f["area"]
            print(f"\n\033[1m{area}\033[0m")
        print(f"  {icons.get(f['status'], '?')} {f['name']}: {f['detail']}" + ("  \033[36m(" + _t("repariert") + ")\033[0m" if f["fixed"] else ""))
    n = {s: sum(1 for f in rep["findings"] if f["status"] == s) for s in ("ok", "warn", "fail")}
    print("\n  " + _t("{ok} in Ordnung · {warn} Hinweise · {fail} Probleme · {fixed} repariert", ok=n["ok"], warn=n["warn"], fail=n["fail"], fixed=sum(f["fixed"] for f in rep["findings"])) + "\n")


def cli():
    """flexano doctor – funktioniert auch, wenn das Dashboard nicht startet."""
    print("\n  🩺 " + _t("Flexano-Doktor prüft alles …"))
    for p in _flexano_pids():
        if p != os.getpid():
            print("  " + _t("(Flexano läuft gerade als Prozess {pid} – Laufzeit-Prüfungen bitte im Dashboard)", pid=p))
            break
    rep = asyncio.run(run(fix=True, live=True, test_models=True, runtime=False))
    print_report(rep)
