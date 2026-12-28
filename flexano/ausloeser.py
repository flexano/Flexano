"""Auslöser: Es passiert etwas – eine neue Datei, eine geänderte Webseite, ein Aufruf von außen – und Flexano erledigt deinen Auftrag.

- Ordner: Eine Datei zählt erst, wenn sie fertig geschrieben ist. Kommen mehrere zusammen, ist das ein Auftrag mit allen, nicht zehn einzelne.
- Webseite: Verglichen wird der lesbare Text. Was bei jedem Laden anders ist (Werbung, Zähler), zählt nicht – und eine Fehlerseite ist nie eine Änderung.
- Webhook: Jeder Auslöser hat sein eigenes Geheimwort. Was während der Arbeit dazukommt, wird danach in einem Rutsch erledigt.

Was von außen kommt, ist für die KI fremder Text: Sie befolgt keine Anweisungen daraus, und danach laufen Programme nur mit deiner Erlaubnis.
"""
from __future__ import annotations

import asyncio
import difflib
import fnmatch
import hmac
import json
import os
import re
import secrets
import time
import urllib.parse
import uuid
from pathlib import Path

from . import automatisch, schutz, store, suche
from .config import settings
from .fehler import Eingabefehler, nebenbei, swallowed
from .i18n import t as _t
from .tools import S, tool

store.q("""CREATE TABLE IF NOT EXISTS triggers(id TEXT PRIMARY KEY, name TEXT, type TEXT, config TEXT, prompt TEXT, deliver TEXT,
           enabled INTEGER, state TEXT, last_check REAL, last_fired REAL, last_result TEXT)""")
for _sp in ("last_error", "last_sid"):
    try:
        store.q(f"ALTER TABLE triggers ADD COLUMN {_sp} TEXT DEFAULT ''")
    except Exception:
        pass

ARTEN = ("folder", "web", "webhook")
MERKEN = 60_000       # so viel Text einer Seite wird verglichen
NOCHMAL = 3           # Sekunden bis zum zweiten Laden, siehe bestaendig()
_UNFERTIG = (".part", ".crdownload", ".tmp", ".download", ".partial", ".opdownload")  # so heißen halbe Downloads
_WICHTIG = {"folder": ("path", "pattern"), "web": ("url", "contains"), "webhook": ()}  # ändert sich davon etwas, fängt das Beobachten neu an


# ================================================================== Speichern
def _json(text) -> dict:
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        swallowed()
        return {}


def alle() -> list[dict]:
    return [{**t, "config": _json(t["config"]), "state": _json(t["state"])} for t in store.q("SELECT * FROM triggers ORDER BY name")]


def holen(tid: str) -> dict | None:
    return next((t for t in alle() if t["id"] == tid), None)


def _zahl(v, sonst: float, mindestens: float) -> int:
    try:
        return int(max(mindestens, float(v)))
    except (TypeError, ValueError):
        return int(sonst)


def _adresse_ok(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme.lower() in ("http", "https") and bool(re.fullmatch(r"[^\s/@:]+\.[^\s/@:]+|localhost|[0-9a-f:]+", u.hostname or "", re.I)) and (u.port or 1) > 0 and not re.search(r"\s", url)
    except ValueError:
        return False


def _pruefe(art: str, cfg: dict, neu: bool) -> dict:
    if art not in ARTEN:
        raise Eingabefehler(_t("Unbekannte Art: {art}", art=art))
    if art == "folder":
        p = Path(str(cfg.get("path") or "~/Downloads").strip()).expanduser()
        if neu and not p.is_dir():
            raise Eingabefehler(_t("Den Ordner gibt es nicht: {pfad}", pfad=p))
        cfg.update(path=str(p), interval=_zahl(cfg.get("interval"), 30, 10), pattern=str(cfg.get("pattern") or "").strip())
    elif art == "web":
        url = str(cfg.get("url") or "").strip()
        url = url if "://" in url or not url else "https://" + url
        if not _adresse_ok(url):
            raise Eingabefehler(_t("Das ist keine Internet-Adresse: {url}", url=url or "–"))
        if schutz.own_address(url):
            raise Eingabefehler(_t("Flexano kann sich nicht selbst beobachten."))
        cfg.update(url=url, interval=_zahl(cfg.get("interval"), 1800, 60), contains=str(cfg.get("contains") or "").strip())
    else:
        cfg["token"] = str(cfg.get("token") or secrets.token_urlsafe(18))
    return cfg


def speichern(t: dict) -> str:
    """Neu anlegen oder (mit id) ändern. Beim Ändern bleibt stehen, was nicht angegeben ist."""
    alt = holen(t.get("id") or "")
    tid = t.get("id") or uuid.uuid4().hex[:8]
    t = {"name": "Auslöser", "prompt": "", "deliver": "dashboard", "enabled": True, **(alt or {}), **{k: v for k, v in t.items() if v is not None}}
    cfg = {**((alt or {}).get("config") or {} if alt and alt["type"] == t["type"] else {}), **(t.get("config") or {})}
    cfg = _pruefe(str(t.get("type") or ""), cfg, alt is None)
    von_vorn = not alt or alt["type"] != t["type"] or any((alt["config"].get(k) or "") != (cfg.get(k) or "") for k in _WICHTIG[t["type"]])
    store.q("""INSERT INTO triggers(id,name,type,config,prompt,deliver,enabled,state,last_check,last_fired,last_result,last_error)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, type=excluded.type,
               config=excluded.config, prompt=excluded.prompt, deliver=excluded.deliver, enabled=excluded.enabled""",
            (tid, str(t["name"])[:120], t["type"], json.dumps(cfg, ensure_ascii=False), str(t["prompt"] or ""), t["deliver"] or "dashboard", 1 if t["enabled"] else 0, "{}", 0, None, "", ""))
    if alt and von_vorn:
        store.q("UPDATE triggers SET state='{}', last_check=0, last_error='' WHERE id=?", (tid,))
        automatisch.vergessen("trigger", tid)
        _GEPRUEFT.pop(tid, None)
    _SPAETER.pop(tid, None)
    return tid


def loeschen(tid: str) -> None:
    store.q("DELETE FROM triggers WHERE id=?", (tid,))
    automatisch.vergessen("trigger", tid)
    for d in (_WARTET, _GEPRUEFT, _SPAETER):
        d.pop(tid, None)


for _t_ in alle():  # Webhooks aus früheren Versionen kannten nur das gemeinsame Geheimwort
    if _t_["type"] == "webhook" and not _t_["config"].get("token"):
        store.q("UPDATE triggers SET config=? WHERE id=?", (json.dumps(_pruefe("webhook", _t_["config"], False), ensure_ascii=False), _t_["id"]))


# ================================================================== Es ist etwas passiert → Auftrag erledigen
_WARTET: dict[str, list[str]] = {}   # Auslöser → was noch zu bearbeiten ist
_ARBEITET: set[str] = set()


def melden(t: dict, info: str, broadcast=None):
    """Etwas ist passiert. Arbeitet Flexano gerade schon für diesen Auslöser, kommt es danach dran."""
    _WARTET.setdefault(t["id"], []).append(info)
    if t["id"] not in _ARBEITET:
        _ARBEITET.add(t["id"])
        return nebenbei(_abarbeiten(t["id"], broadcast))


async def _abarbeiten(tid: str, broadcast) -> None:
    try:
        while infos := _WARTET.pop(tid, None):
            t = holen(tid)
            if t:
                await _erledigen(t, infos, broadcast)
    finally:
        _ARBEITET.discard(tid)


async def _erledigen(t: dict, infos: list[str], broadcast, versuch: dict | None = None) -> str:
    mehr = f"\n\n(… und noch {len(infos) - 20} weitere Male)" if len(infos) > 20 else ""
    was = "\n\n".join(infos[:20])[:20_000] + mehr
    nur_wenn = t["type"] == "web" and not t["config"].get("contains")
    text = (f"[Automatischer Auslöser „{t['name']}“ hat ausgelöst. Der Nutzer liest dein Ergebnis später als Nachricht.]\n"
            f"Was passiert ist:\n{was}\n\nAuftrag: {t['prompt'] or 'Fasse kurz zusammen, was passiert ist.'}")
    if nur_wenn:
        text += "\n\nIst die Änderung für den Auftrag bedeutungslos (z. B. nur Werbung, ein Zähler oder das Datum), antworte NUR mit dem Wort NICHTS."
    fremd = {"web": urllib.parse.urlparse(t["config"].get("url", "")).hostname or "Webseite", "webhook": f"Webhook „{t['name']}“",
             "folder": f"neue Dateien in {t['config'].get('path')}"}.get(t["type"], "")
    e = await automatisch.erledigen(automatisch.Auftrag("trigger", t["id"], f"⚡ {t['name']}", text, "auslöser", t.get("deliver") or "dashboard", worum=t["prompt"] or "",
                                                        still=("NICHTS", "NOTHING") if nur_wenn else (), fremd=fremd, daten={"infos": infos[:50]}), broadcast, versuch)
    now = time.time()
    if not e.ok:
        store.q("UPDATE triggers SET last_fired=?, last_error=?, last_sid=? WHERE id=?", (now, e.text.removeprefix("⚠️").strip()[:600], e.sid, t["id"]))
    elif e.still:
        store.q("UPDATE triggers SET last_error='' WHERE id=?", (t["id"],))
    else:
        store.q("UPDATE triggers SET last_fired=?, last_result=?, last_error='', last_sid=? WHERE id=?", (now, e.text[:4000], e.sid, t["id"]))
    return e.text


async def _nachholen(ref: str, daten: dict, broadcast, versuch: dict) -> None:
    t = holen(ref)
    if not t or not daten.get("infos"):
        raise LookupError(ref)
    await _erledigen(t, list(daten["infos"]), broadcast, versuch)


automatisch.HANDWERKER["trigger"] = _nachholen


# ================================================================== Nachsehen, ob etwas passiert ist
_GEPRUEFT: dict[str, float] = {}   # wann zuletzt (im Speicher – so muss nicht alle 30 Sekunden auf die Platte geschrieben werden)
_SPAETER: dict[str, float] = {}    # Seite nicht erreichbar: erst dann wieder
_SCHAUT: set[str] = set()


def _merken(t: dict, stand: dict) -> None:
    if stand != t["state"] or time.time() - (t["last_check"] or 0) > 900:
        store.q("UPDATE triggers SET state=?, last_check=? WHERE id=?", (json.dumps(stand, ensure_ascii=False), time.time(), t["id"]))


def _faellig(t: dict, now: float) -> bool:
    if not t["enabled"] or t["type"] == "webhook" or t["id"] in _SCHAUT or _SPAETER.get(t["id"], 0) > now:
        return False
    alle_s = float(t["config"].get("interval") or 60)
    if t["state"].get("neu"):
        alle_s = min(alle_s, 10)  # da wird gerade eine Datei geschrieben: bald wieder nachsehen
    return now - max(_GEPRUEFT.get(t["id"], 0), t["last_check"] or 0) >= alle_s


async def pruefen(broadcast) -> None:
    """Alle fälligen Auslöser gleichzeitig prüfen – eine langsame Webseite hält die Ordner nicht auf."""
    now = time.time()
    await asyncio.gather(*(_pruefe_einen(t, broadcast) for t in alle() if _faellig(t, now)))


async def _pruefe_einen(t: dict, broadcast) -> None:
    _SCHAUT.add(t["id"])
    _GEPRUEFT[t["id"]] = time.time()
    try:
        info, stand = await (_ordner if t["type"] == "folder" else _webseite)(t)
        if t["state"].get("fehler"):
            store.q("UPDATE triggers SET last_error='' WHERE id=?", (t["id"],))
        _merken(t, stand)
        if info:
            melden(t, info, broadcast)
    except Exception as e:
        await _gescheitert(t, e, broadcast)
    finally:
        _SCHAUT.discard(t["id"])


async def _gescheitert(t: dict, e: Exception, broadcast) -> None:
    """Nicht erreichbar: seltener versuchen und nach einem Tag einmal Bescheid sagen. Der gemerkte Stand bleibt."""
    text = str(e) or type(e).__name__
    st = {**t["state"], "fehler": int(t["state"].get("fehler") or 0) + 1, "seit": t["state"].get("seit") or time.time()}
    _SPAETER[t["id"]] = time.time() + min(float(t["config"].get("interval") or 60) * 2 ** min(st["fehler"], 6), 6 * 3600)
    if st["fehler"] == 1:
        store.log(f"Auslöser „{t['name']}“: {text}", "warn")
    if time.time() - st["seit"] > 86400 and not st.get("gesagt"):
        st["gesagt"] = True
        from . import channels
        await channels.deliver(f"⚡ {t['name']}", _t("Seit gestern komme ich nicht mehr heran: {grund} Ich versuche es weiter. Brauchst du den Auslöser nicht mehr, lösch ihn unter Automatik.", grund=text.rstrip(".") + "."),
                               t.get("deliver") or "dashboard", "", broadcast)
    store.q("UPDATE triggers SET last_error=? WHERE id=?", (text[:600], t["id"]))
    _merken(t, st)


async def jetzt(t: dict, broadcast=None) -> str:
    """Knopf „Jetzt prüfen“: sofort nachsehen und sagen, was dabei herauskam."""
    if t["type"] == "webhook":
        aufruf(t, _t("Das ist ein Probe-Aufruf aus dem Dashboard."), broadcast)
        return _t("Probe-Aufruf geschickt, Flexano arbeitet jetzt daran.")
    if t["id"] in _SCHAUT:
        return _t("Flexano sieht gerade schon nach.")
    vorher = (t["last_error"], len(_WARTET.get(t["id"], [])) + (t["id"] in _ARBEITET))
    _SPAETER.pop(t["id"], None)
    await _pruefe_einen(t, broadcast)
    neu = holen(t["id"]) or t
    if neu["last_error"] and neu["state"].get("fehler"):
        return _t("Geht gerade nicht:") + " " + neu["last_error"]
    if len(_WARTET.get(t["id"], [])) + (t["id"] in _ARBEITET) > vorher[1]:
        return _t("Da ist etwas Neues, Flexano arbeitet jetzt daran.")
    return _t("Alles in Ordnung, nichts Neues.")


# ------------------------------------------------------------------ Ordner
def passt(name: str, muster: str) -> bool:
    """„*.pdf“, „*.pdf, *.docx“, „pdf“ oder „rechnung*“ – Groß- und Kleinschreibung ist egal."""
    teile = [m.strip().lower() for m in re.split(r"[,;]", muster or "") if m.strip()]
    teile = [m if re.search(r"[*?\[.]", m) else f"*.{m}" for m in teile]
    return not teile or any(fnmatch.fnmatchcase(name.lower(), m) for m in teile)


def _dateien(ordner: Path, muster: str) -> dict[str, tuple[list, float]]:
    """Name → ([Größe, Änderungszeit], zuletzt angefasst). Halbe Downloads und Versteckte zählen nicht."""
    da = {}
    with os.scandir(ordner) as es:
        for e in es:
            try:
                if e.is_file():
                    da[e.name] = e.stat()
            except OSError:
                continue  # gerade verschwunden oder eine kaputte Verknüpfung
    halb = {n[:-len(u)] for n in da for u in _UNFERTIG if n.lower().endswith(u)}  # Firefox legt „x.pdf“ leer an und füllt „x.pdf.part“
    return {n: ([s.st_size, round(s.st_mtime, 2)], max(s.st_mtime, s.st_ctime)) for n, s in da.items()
            if not n.startswith((".", "~$")) and not n.lower().endswith(_UNFERTIG) and n not in halb and passt(n, muster)}


async def _ordner(t: dict) -> tuple[str, dict]:
    """→ (was passiert ist, neuer Stand)"""
    p, alt = Path(t["config"]["path"]), t["state"]
    if not await asyncio.to_thread(p.is_dir):
        raise FileNotFoundError(_t("Den Ordner gibt es nicht: {pfad}", pfad=p))
    da = await asyncio.to_thread(_dateien, p, t["config"].get("pattern") or "")
    if "seen" in alt and "da" not in alt:  # Stand einer früheren Version: nur Namen
        alt = {"da": {n: None for n in alt["seen"]}}
    if "da" not in alt:  # zum ersten Mal: nur merken, was schon da ist
        return "", {"da": {n: s for n, (s, _) in da.items()}}
    kenne, weg, wartet = dict(alt["da"]), dict(alt.get("weg") or {}), alt.get("neu") or {}
    neu, fertig, jetzt = {}, [], time.time()
    for n, (s, angefasst) in da.items():
        if n in kenne:
            kenne[n] = s
        elif weg.get(n) == s:
            kenne[n] = weg.pop(n)  # dieselbe Datei ist wieder da (USB-Stick eingesteckt)
        elif jetzt - angefasst > 20 or wartet.get(n) == s:
            fertig.append(n)
            kenne[n] = s
            weg.pop(n, None)
        else:
            neu[n] = s  # wird vielleicht noch geschrieben → beim nächsten Mal
    for n in [n for n in kenne if n not in da]:
        weg[n] = kenne.pop(n)
    stand = {"da": kenne, "weg": dict(list(weg.items())[-5000:]), "neu": neu}
    if not fertig:
        return "", stand
    fertig.sort(key=lambda n: da[n][0][1])
    zeilen = [f"- {p / n} ({_groesse(da[n][0][0])})" for n in fertig[:60]]
    if len(fertig) > 60:
        zeilen.append(f"- … und {len(fertig) - 60} weitere")
    return ("Neue Datei:\n" if len(fertig) == 1 else f"{len(fertig)} neue Dateien (erledige den Auftrag für alle zusammen):\n") + "\n".join(zeilen), stand


def _groesse(n: int) -> str:
    return f"{n} Bytes" if n < 1000 else f"{n / 1000:.0f} KB" if n < 1_000_000 else f"{n / 1_000_000:.1f} MB".replace(".", ",")


# ------------------------------------------------------------------ Webseite
_VOR = re.compile(r"\b(?:vor|seit)\s+(?:etwa\s+|ca\.?\s+)?(?:\d+|einer?|einem)\s+(?:sekunde|minute|stunde|tag)\w*|\b(?:\d+|an?)\s+(?:second|minute|hour|day)s?\s+ago\b|\bgerade eben\b|\bjust now\b", re.I)
_STAND = re.compile(r"\b(?:stand|aktualisiert|zuletzt|uhrzeit|updated|generated|loaded|geladen|server time|serverzeit)\b", re.I)
_UHR = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\b\d{1,2}\.\d{1,2}\.(?:\d{2,4})?|\b\d{4}-\d{2}-\d{2}\b")


def _kern(zeile: str) -> str:
    """Woran man eine Zeile wiedererkennt – ohne „vor 5 Minuten“ und „Stand: 12:31 Uhr“."""
    z = _VOR.sub("", zeile)
    if _STAND.search(z):
        z = _UHR.sub("", z)
    return " ".join(z.split()).lower()


def aenderung(alt: str, neu: str) -> str:
    """Welche Zeilen sind dazugekommen oder verschwunden? "" = keine von Bedeutung (nur umsortiert, andere Uhrzeit)."""
    a, n = alt.splitlines(), neu.splitlines()
    ka, kn = {_kern(z) for z in a} | {""}, {_kern(z) for z in n} | {""}
    out = []
    for z in difflib.unified_diff(a, n, lineterm="", n=1):
        if z.startswith(("---", "+++", "@@")) or z[:1] == "+" and _kern(z[1:]) in ka or z[:1] == "-" and _kern(z[1:]) in kn:
            continue
        out.append(z[:500])
    return "\n".join(out[:160])[:6000] if any(z[:1] in "+-" for z in out) else ""


def bestaendig(erste: str, zweite: str) -> str:
    """Nur die Zeilen, die beim zweiten Laden wieder da sind. Wechselnde Werbung, Zähler und Zufälliges fallen so heraus."""
    k = {_kern(z) for z in zweite.splitlines()}
    return "\n".join(z for z in erste.splitlines() if _kern(z) in k)


async def _seite(url: str) -> str:
    p = await asyncio.wait_for(suche.lies(url, frisch=True), 90)
    if p.status >= 400 or (p.note and not p.text.strip()):
        raise RuntimeError(p.note or _t("Die Seite antwortet mit einem Fehler ({code})", code=p.status))
    return p.text[:MERKEN]


async def _webseite(t: dict) -> tuple[str, dict]:
    from .features import untrusted
    c, st = t["config"], t["state"]
    text = await _seite(c["url"])
    if want := " ".join((c.get("contains") or "").lower().split()):
        da = want in " ".join(text.lower().split())
        return (f"Auf {c['url']} steht jetzt „{c['contains']}“." if da and not st.get("hit") else ""), {"hit": da}
    erstes_mal = "text" not in st or "hash" in st  # „hash“: Stand einer früheren Version, mit Werbung und Zählern darin
    if not erstes_mal and not aenderung(st["text"], text):
        return "", {"text": st["text"]}
    await asyncio.sleep(NOCHMAL)
    text = bestaendig(text, await _seite(c["url"]))
    diff = "" if erstes_mal else aenderung(st["text"], text)
    if not diff:
        return "", {"text": text}
    return f"Die Webseite {c['url']} hat sich geändert (- war vorher, + ist neu):\n{untrusted(diff, c['url'])}", {"text": text}


# ------------------------------------------------------------------ Webhook
def darf(t: dict, geheim: str) -> bool:
    """Stimmt das Geheimwort? Es gilt das eigene des Auslösers oder das gemeinsame aus den Einstellungen."""
    erlaubt = [x for x in (t["config"].get("token"), settings.secret("webhook_secret")) if x]
    return bool(geheim) and any([hmac.compare_digest(str(geheim).encode(), str(x).encode()) for x in erlaubt])


def aufruf(t: dict, inhalt: str, broadcast=None):
    from .features import untrusted
    return melden(t, f"Aufruf um {time.strftime('%H:%M:%S')} mit diesen Daten:\n{untrusted(inhalt.strip()[:8000] or '(keine)', 'Webhook')}", broadcast)


# ================================================================== Werkzeuge
def beschreiben(t: dict) -> str:
    c = t["config"]
    return {"folder": lambda: f"neue Datei in {c.get('path')}" + (f" ({c['pattern']})" if c.get("pattern") else ""),
            "web": lambda: f"{c.get('url')} " + (f"zeigt „{c['contains']}“" if c.get("contains") else "ändert sich"),
            "webhook": lambda: "Aufruf von außen"}.get(t["type"], lambda: t["type"])()


async def _probe(t: dict) -> str:
    """Gleich beim Anlegen nachsehen, ob es überhaupt geht – sonst wartet der Nutzer ewig auf etwas, das nie kommt."""
    try:
        text = await _seite(t["config"]["url"])
    except Exception as e:
        return f" ACHTUNG, die Seite ist gerade nicht lesbar: {e} Sag das dem Nutzer."
    want = " ".join((t["config"].get("contains") or "").lower().split())
    if want:
        return f" „{t['config']['contains']}“ steht jetzt {'SCHON auf der Seite, die erste Meldung kommt also gleich' if want in ' '.join(text.lower().split()) else 'noch nicht auf der Seite'}."
    return f" Die Seite ist lesbar ({len(text)} Zeichen)." if len(text.strip()) > 200 else " ACHTUNG: Auf der Seite ist fast kein Text zu lesen, Änderungen fallen dort vielleicht nicht auf. Sag das dem Nutzer."


@tool("trigger_create", "triggers",
      "Legt einen Auslöser an, der automatisch eine Aufgabe startet. type='folder' (neue Datei in Ordner: path, pattern z. B. '*.pdf'), "
      "'web' (Webseite ändert sich: url; optional contains = Text, auf den gewartet wird, z. B. 'auf Lager'), "
      "'webhook' (Aufruf von außen, z. B. Home Assistant oder iPhone-Kurzbefehl). prompt = was dann zu tun ist. Mit id wird ein vorhandener geändert.",
      {"type": S("folder|web|webhook", enum=["folder", "web", "webhook"]), "name": S("Name"), "prompt": S("Was tun, wenn ausgelöst"),
       "path": S("Ordner (folder)"), "pattern": S("Dateimuster (folder, optional)"), "url": S("Adresse (web)"),
       "contains": S("Warten auf diesen Text (web, optional)"), "interval": S("Prüfabstand in Sekunden (optional)", "integer"),
       "deliver": S("dashboard, telegram, ntfy, discord, email … oder 'alle'"), "id": S("vorhandenen Auslöser ändern (optional)"),
       "enabled": {"type": "boolean", "description": "false = ausschalten, ohne ihn zu löschen (nur mit id)"}}, ["type", "name", "prompt"])
async def t_trig(a, ctx):
    from .tools import melde_ziel
    alt = _finden(a["id"]) if a.get("id") else None
    if a.get("id") and not isinstance(alt, dict):
        return alt
    ziel, hinweis = melde_ziel(a.get("deliver"), ctx, alt)
    try:
        tid = speichern({"id": (alt or {}).get("id"), "type": a["type"], "name": a["name"], "prompt": a["prompt"], "deliver": ziel, "enabled": a.get("enabled"),
                         "config": {k: a[k] for k in ("path", "pattern", "url", "contains", "interval") if a.get(k)}})
    except Eingabefehler as e:
        return f"Nicht angelegt: {e}"
    t = holen(tid)
    kopf = f"Auslöser {'geändert' if alt else 'angelegt'} (ID {tid}): {beschreiben(t)}.{hinweis}"
    if t["type"] == "web":
        return kopf + await _probe(t)
    if t["type"] == "webhook":
        return kopf + " Die fertige Adresse zum Aufrufen (mit Geheimwort) steht im Dashboard unter Automatik → Auslöser, dort gibt es einen Knopf zum Kopieren."
    return kopf + " Dateien, die schon da sind, zählen nicht."


def _finden(was: str) -> dict | str:
    ts, was = alle(), str(was).strip()
    hit = [t for t in ts if t["id"] == was] or [t for t in ts if t["name"].strip().lower() == was.lower()]
    if len(hit) == 1:
        return hit[0]
    return ("Mehrere Auslöser heißen so – nimm die ID:\n" if hit else "Diesen Auslöser gibt es nicht. Vorhanden:\n") + ("\n".join(f"- {t['id']}: {t['name']}" for t in (hit or ts)) or "keine")


@tool("trigger_list", "triggers", "Zeigt alle Auslöser.", {})
async def t_trig_list(a, ctx):
    return "\n".join(f"- {t['id']}: {t['name']} – {beschreiben(t)}{'' if t['enabled'] else ' (aus)'}"
                     + (f", zuletzt ausgelöst {time.strftime('%d.%m. %H:%M', time.localtime(t['last_fired']))}" if t["last_fired"] else "")
                     + (f", Problem: {t['last_error'][:150]}" if t["last_error"] else "") for t in alle()) or "Keine."


@tool("trigger_delete", "triggers", "Löscht einen Auslöser.", {"id": S("ID oder Name")}, ["id"])
async def t_trig_del(a, ctx):
    t = _finden(a["id"])
    if not isinstance(t, dict):
        return t
    loeschen(t["id"])
    return f"Gelöscht: {t['name']}"
