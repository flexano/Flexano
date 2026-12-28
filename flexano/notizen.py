"""Notizen (mit Sichtbarkeit für die KI) und „Auftrag aufbereiten“: frei drauflosschreiben → Flexano fasst zusammen, fragt nach,
verbessert – und plant den Auftrag zur gewünschten Zeit.

Damit kein Text verloren geht: Jede Notiz behält ihre letzten Fassungen, und Gelöschtes liegt 30 Tage im Papierkorb.
Der Abgleich mit Notion steht in notion.py."""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime

from . import ablage, store
from .config import DATA
from .fehler import Eingabefehler, nebenbei
from .i18n import t as _t
from .tools import S, tool

FILE = DATA / "memory" / "notizen.json"
SICHT = {"immer": "KI kennt sie immer", "bedarf": "KI liest sie bei Bedarf", "privat": "Privat – KI sieht sie nie"}
PROMPT_MAX = 4000
TEXT_MAX = 50_000
FASSUNGEN = 6          # so viele frühere Fassungen bleiben je Notiz
PAPIERKORB = 30 * 86400


# ------------------------------------------------------------------ Notizen
def _alles() -> list[dict]:
    """Alles aus der Datei, auch der Papierkorb."""
    return [n for n in ablage.read_json(FILE, []) if isinstance(n, dict) and n.get("id")]


def _load() -> list[dict]:
    return [n for n in _alles() if not n.get("weg")]


def _store(items: list[dict]):
    """Speichern. Was länger als 30 Tage im Papierkorb liegt, verschwindet; von Notion-Seiten bleibt nur die Kennung –
    sonst käme die gelöschte Notiz beim nächsten Abgleich als „neue Seite“ zurück."""
    out, grenze = [], time.time() - PAPIERKORB
    for n in items:
        if n.get("weg") and float(n["weg"]) < grenze:
            if n.get("notion_id"):
                out.append({"id": n["id"], "notion_id": n["notion_id"], "weg": n["weg"], "leer": True})
            continue
        out.append(n)
    ablage.write_json(FILE, out, private=True, backup=True)


def all_notes() -> list[dict]:
    return sorted(_load(), key=lambda n: (not n.get("pinned"), -float(n.get("updated") or 0)))


def fuer_liste() -> list[dict]:
    """Für die Oberfläche: ohne die Texte der früheren Fassungen, nur deren Anzahl."""
    return [{**{k: v for k, v in n.items() if k != "alt"}, "fassungen": len(n.get("alt") or [])} for n in all_notes()]


def _mit_fassung(alt: dict, neu_text: str, von: str) -> list[dict]:
    """Bisherigen Text aufheben, wenn er sich ändert. Schnell hintereinander gespeichert zählt als eine Änderung."""
    fassungen = list(alt.get("alt") or [])
    text = str(alt.get("text") or "")
    if not text.strip() or text == neu_text:
        return fassungen
    if fassungen and von == "du" and alt.get("von", "du") == "du" and time.time() - float(alt.get("updated") or 0) < 120:
        return fassungen
    return (fassungen + [{"ts": float(alt.get("updated") or time.time()), "von": alt.get("von") or "du", "text": text}])[-FASSUNGEN:]


def save(note: dict, von: str = "du") -> dict:
    """Notiz anlegen oder ändern. von: „du“, „ki“ oder „notion“ (steht dann bei den früheren Fassungen)."""
    with ablage.lock(FILE):
        items = _alles()
        nid = str(note.get("id") or "") or uuid.uuid4().hex[:8]
        old = next((n for n in items if n["id"] == nid and not n.get("leer")), {})  # auch aus dem Papierkorb: Speichern holt sie zurück
        ki = note.get("ki", old.get("ki", "bedarf"))
        text = str(note.get("text", old.get("text", "")) or "")
        if len(text) > TEXT_MAX:
            raise Eingabefehler(_t("Die Notiz ist zu lang (höchstens {n} Zeichen). Teile sie auf oder nimm sie als Datei in die Wissensbasis auf.", n=f"{TEXT_MAX:,}".replace(",", ".")))
        notion = note.get("notion", False if ki == "privat" and old.get("ki") != "privat" else old.get("notion", ki != "privat"))  # privat gemacht → nicht mehr abgleichen
        gleich = bool(old) and text == old.get("text") and str(note.get("title", old.get("title"))) == old.get("title")
        n = {"id": nid, "title": str(note.get("title", old.get("title", "")) or "").strip()[:120] or _t("Notiz"),
             "text": text, "ki": ki if ki in SICHT else "bedarf",
             "pinned": bool(note.get("pinned", old.get("pinned", False))), "created": old.get("created") or time.time(),
             "updated": old["updated"] if gleich and old.get("updated") else time.time(), "von": old.get("von", von) if gleich else von,
             "alt": _mit_fassung(old, text, von), "notion_id": note.get("notion_id", old.get("notion_id", "")),
             "notion_synced": note.get("notion_synced", old.get("notion_synced", 0)), "notion_stand": note.get("notion_stand", old.get("notion_stand", "")),
             "notion": bool(notion),
             "dirty": bool(old.get("dirty")) if gleich else von != "notion"}  # dirty = hier geändert, noch nicht in Notion
        _store([x for x in items if x["id"] != nid] + [n])
        return n


def merken(nid: str, stand: float, **felder) -> None:
    """Angaben des Abgleichs eintragen. stand = „updated“ der Fassung, die abgeglichen wurde: Hat sich die Notiz inzwischen
    wieder geändert, bleibt sie als geändert vorgemerkt."""
    with ablage.lock(FILE):
        items = _alles()
        for n in items:
            if n["id"] == nid:
                n.update(felder)
                if "dirty" not in felder:
                    n["dirty"] = float(n.get("updated") or 0) > stand + 0.001
        _store(items)


def delete(nid: str, endgueltig: bool = False) -> bool:
    """In den Papierkorb legen (30 Tage) – oder mit endgueltig sofort ganz weg."""
    with ablage.lock(FILE):
        items = _alles()
        n = next((x for x in items if x["id"] == nid and not x.get("leer")), None)
        if not n:
            return False
        if endgueltig:
            items = [x for x in items if x["id"] != nid]
            if n.get("notion_id"):
                items.append({"id": nid, "notion_id": n["notion_id"], "weg": time.time(), "leer": True})
        else:
            n["weg"] = time.time()
        _store(items)
        return True


def papierkorb() -> list[dict]:
    return sorted(({"id": n["id"], "title": n.get("title") or _t("Notiz"), "weg": n["weg"], "bis": float(n["weg"]) + PAPIERKORB}
                   for n in _alles() if n.get("weg") and not n.get("leer")), key=lambda n: -n["weg"])


def zurueckholen(nid: str) -> bool:
    """Aus dem Papierkorb zurück."""
    with ablage.lock(FILE):
        items = _alles()
        n = next((x for x in items if x["id"] == nid and x.get("weg") and not x.get("leer")), None)
        if not n:
            return False
        n.pop("weg")
        _store(items)
        return True


def fassungen(nid: str) -> list[dict]:
    n = next((x for x in _load() if x["id"] == nid), None)
    return list(reversed((n or {}).get("alt") or []))


def fassung_zurueck(nid: str, ts: float) -> dict:
    """Eine frühere Fassung wieder zur aktuellen machen (die jetzige bleibt als Fassung erhalten)."""
    f = next((x for x in fassungen(nid) if abs(float(x["ts"]) - float(ts)) < 0.01), None)
    if not f:
        raise Eingabefehler(_t("Diese Fassung gibt es nicht mehr."))
    with ablage.lock(FILE):
        items = _alles()
        n = next(x for x in items if x["id"] == nid)
        n["alt"] = [x for x in n.get("alt") or [] if x is not f and abs(float(x["ts"]) - float(ts)) >= 0.01]
        if str(n.get("text") or "").strip():
            n["alt"] = (n["alt"] + [{"ts": float(n.get("updated") or time.time()), "von": n.get("von") or "du", "text": n["text"]}])[-FASSUNGEN:]
        n.update(text=f["text"], updated=time.time(), von="du", dirty=True)
        _store(items)
        return n


def visible() -> list[dict]:
    """Was die KI überhaupt sehen darf (private Notizen NIE)."""
    return [n for n in all_notes() if n.get("ki") in ("immer", "bedarf")]


def for_prompt() -> str:
    """Für die System-Anweisung: „immer“-Notizen ganz, „bei Bedarf“ nur als Titel."""
    out, size, notizen = [], 0, visible()
    for n in notizen:
        if n["ki"] == "immer":
            block = f"### {n['title']}\n{n['text'].strip()}"
            if size + len(block) > PROMPT_MAX:
                block = block[:max(0, PROMPT_MAX - size)] + " …"
            out.append(block)
            size += len(block)
            if size >= PROMPT_MAX:
                break
    more = [n["title"] for n in notizen if n["ki"] == "bedarf"]
    txt = ("## Notizen des Nutzers (beachten)\n" + "\n\n".join(out)) if out else ""
    if more:
        txt += ("\n\n" if txt else "") + "Weitere Notizen (bei Bedarf mit `notes` lesen): " + ", ".join(f"„{t}“" for t in more[:40])
        if len(more) > 40:
            txt += f" und {len(more) - 40} weitere (mit list ansehen)"
    return txt


def _find(ref: str) -> dict | None:
    ref = (ref or "").strip().strip("„“\"'").lower()
    vs = visible()
    return next((n for n in vs if n["id"] == ref), None) or next((n for n in vs if n["title"].lower() == ref), None) \
        or next((n for n in vs if ref and ref in n["title"].lower()), None)


def _stellen(text: str, worte: list[str], breite: int = 350, hoechstens: int = 3) -> str:
    """Die Stellen rund um die Treffer – bei langen Notizen steht das Gesuchte selten am Anfang."""
    if len(text) <= breite * 3:
        return text
    klein, orte = text.lower(), []
    for w in worte:
        start = klein.find(w)
        while start >= 0 and len(orte) < 40:
            orte.append(start)
            start = klein.find(w, start + breite)
    teile, ende = [], -1
    for o in sorted(orte):
        a, b = max(0, o - breite // 2), min(len(text), o + breite // 2)
        if a <= ende:
            continue
        a = text.rfind("\n", max(0, a - 120), a) + 1 or a
        teile.append(("… " if a else "") + text[a:b].strip() + (" …" if b < len(text) else ""))
        ende = b
        if len(teile) >= hoechstens:
            break
    return "\n".join(teile) or text[:breite * 3] + " …"


def suchen(query: str) -> list[tuple[dict, str]]:
    """Notizen, in denen alle Suchwörter vorkommen; gibt es keine, dann die mit den meisten Treffern."""
    worte = [w for w in re.findall(r"\w+", str(query or "").lower()) if len(w) > 1]
    if not worte:
        return []
    treffer = []
    for n in visible():
        titel, text = n["title"].lower(), n["text"].lower()
        da = sum(1 for w in worte if w in titel or w in text)
        if da:
            treffer.append((da, sum(w in titel for w in worte), n))
    voll = [x for x in treffer if x[0] == len(worte)] or [x for x in treffer if x[0] >= max(1, len(worte) // 2)]
    voll.sort(key=lambda x: (-x[0], -x[1]))
    return [(n, _stellen(n["text"], worte)) for _, _, n in voll[:8]]


@tool("notes", "memory",
      "Notizen des Nutzers: list, read (note=Titel/ID), search (query), add (title, text), append (note, text), update (note, text = der "
      "KOMPLETTE neue Inhalt). Neue Notizen sind „bei Bedarf“ sichtbar. Private Notizen des Nutzers siehst du nicht – das ist Absicht.",
      {"action": S("list | read | search | add | append | update", enum=["list", "read", "search", "add", "append", "update"]), "note": S("Titel oder ID"), "title": S("Titel für add"),
       "text": S("Inhalt"), "query": S("Suchwort")}, ["action"])
async def t_notes(a, ctx):
    act = str(a.get("action") or "list").lower()
    if act == "list":
        vs = visible()
        return "\n".join(f"- {n['title']} (ID {n['id']}, {SICHT[n['ki']]})" for n in vs) or "Keine (für dich sichtbaren) Notizen."
    if act == "search":
        return "\n\n".join(f"### {n['title']} (ID {n['id']})\n{stelle}" for n, stelle in suchen(a.get("query") or a.get("text") or a.get("note") or "")) or "Nichts gefunden."
    if act == "add":
        if not str(a.get("text") or a.get("title") or "").strip():
            return "Nicht angelegt: title oder text fehlt."
        n = save({"title": a.get("title") or (str(a.get("text") or "").strip().split("\n")[0][:60]), "text": a.get("text") or "", "ki": "bedarf"}, "ki")
        return f"Notiz „{n['title']}“ angelegt (ID {n['id']})."
    n = _find(str(a.get("note") or a.get("title") or ""))
    if not n:
        namen = ", ".join(f"„{x['title']}“" for x in visible()[:15])
        return "Diese Notiz gibt es nicht (oder sie ist privat)." + (f" Vorhanden: {namen}" if namen else "")
    if act == "read":
        return f"### {n['title']}\n{n['text']}"
    text = str(a.get("text") or "")
    if act in ("append", "update") and not text.strip():
        return "Nichts geändert: text fehlt."
    if act == "append":
        save({"id": n["id"], "text": (n["text"].rstrip() + "\n" + text).strip()}, "ki")
        return f"An „{n['title']}“ angehängt."
    if act == "update":
        save({"id": n["id"], "text": text}, "ki")
        return f"„{n['title']}“ aktualisiert. Die vorige Fassung bleibt auf der Seite „Notizen“ unter „Frühere Fassungen“."
    return "Unbekannte Aktion."


# ------------------------------------------------------------------ Auftrag aufbereiten
REFINE = """Der Nutzer hat dir frei aufgeschrieben, was du (ein KI-Assistent mit Werkzeugen: PC, Web, Apps, Dateien, Nachrichten …) für ihn
tun sollst. Mach daraus einen klaren Auftrag.
- "titel": kurzer Name (max. 6 Wörter)
- "verstanden": 2–4 einfache Sätze in Du-Form: So habe ich es verstanden (damit der Nutzer prüfen kann, ob es stimmt)
- "auftrag": der vollständige, präzise Auftrag an die KI (alle Details, Ziel, Ergebnis) – so, dass sie ihn später OHNE Rückfrage
  richtig erledigen kann. Den Zeitpunkt NICHT hineinschreiben, der steht in "zeit"
- "fragen": höchstens 3 kurze Rückfragen zu Dingen, die wirklich unklar sind und das Ergebnis ändern (jeweils {"frage": "...",
  "optionen": ["...", "..."]}); ist alles klar, leere Liste
- "zeit": Vorschlag, wann es laufen soll: {"art": "jetzt"|"einmal"|"taeglich"|"wochentage"|"intervall"|"worte", "uhrzeit": "HH:MM",
  "datum": "YYYY-MM-DD", "tage": [1..7 = Mo..So], "minuten": Zahl, "text": "…"} – nur was im Text steht oder sich klar ergibt, sonst
  "jetzt". "worte" mit "text" für alles, was nicht in die anderen Arten passt, z. B. "jeden zweiten Dienstag um 19:30",
  "am letzten Freitag im Monat um 16 Uhr", "alle 2 Stunden von 8 bis 20 Uhr"
- "nur_aenderungen": true, wenn sich der Nutzer nur melden lassen will, wenn sich etwas ändert
Schreib in der Sprache des Nutzers."""


async def refine(text: str, answers: list | None = None, previous: dict | None = None) -> dict:
    from .agent import ask_json, roles
    from .config import settings
    R = roles(int(settings.get("regler.level", 0)))
    tage = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
    jetzt = datetime.now()
    user = f"Jetzt: {tage[jetzt.weekday()]}, {jetzt.strftime('%d.%m.%Y %H:%M')}\n\nTEXT DES NUTZERS:\n{text.strip()[:8000]}"
    if previous:
        user += f"\n\nDEIN BISHERIGES VERSTÄNDNIS:\n{json.dumps({k: previous.get(k) for k in ('titel', 'auftrag')}, ensure_ascii=False)}"
    qa = [x for x in (answers or []) if isinstance(x, dict) and str(x.get("a") or "").strip()]
    if qa:
        user += "\n\nANTWORTEN DES NUTZERS AUF DEINE RÜCKFRAGEN (einarbeiten, nicht nochmal fragen):\n" + \
                "\n".join(f"- {x.get('q')}: {x.get('a')}" for x in qa)

    async def quiet(ev):
        pass
    j = await ask_json(R["worker"], REFINE, user, quiet, "auftrag", {"titel": _t("Auftrag"), "verstanden": "", "auftrag": text, "fragen": [], "zeit": {"art": "jetzt"}})
    fr = []
    for f in (j.get("fragen") if isinstance(j.get("fragen"), list) else [])[:3]:
        if isinstance(f, dict) and str(f.get("frage") or "").strip():
            opt = f.get("optionen") if isinstance(f.get("optionen"), list) else []
            fr.append({"frage": str(f["frage"])[:200], "optionen": [str(o)[:80] for o in opt if str(o).strip()][:5]})
        elif isinstance(f, str) and f.strip():
            fr.append({"frage": f[:200], "optionen": []})
    z = j.get("zeit") if isinstance(j.get("zeit"), dict) else {"art": "jetzt"}
    try:
        schedule_of(z)
    except ValueError:  # erfundene oder unmögliche Zeit → lieber gar keine vorschlagen
        z = {"art": "jetzt"}
    return {"titel": str(j.get("titel") or _t("Auftrag"))[:80], "verstanden": str(j.get("verstanden") or "")[:1500],
            "auftrag": str(j.get("auftrag") or text)[:6000], "fragen": fr, "zeit": z, "nur_aenderungen": bool(j.get("nur_aenderungen"))}


def schedule_of(z: dict) -> str:
    """Zeit-Auswahl → Zeitplan für den Zeitplaner ('' = sofort)."""
    from . import scheduler
    art = str(z.get("art") or "jetzt").lower()
    if art == "jetzt":
        return ""
    if art in ("worte", "cron"):
        plan, naechster = scheduler.verstehen(str(z.get("text") or z.get("cron") or "").strip())
        if not plan:
            raise Eingabefehler(_t("Das verstehe ich noch nicht. Zum Beispiel: „täglich um 8“ oder „morgen um 9“"))
        return plan
    hm = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", str(z.get("uhrzeit") or "").strip())
    h, m = (int(hm.group(1)), int(hm.group(2))) if hm else (8, 0)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise Eingabefehler(_t("Uhrzeit ungültig"))
    if art == "einmal":
        d = str(z.get("datum") or "").strip() or datetime.now().strftime("%Y-%m-%d")
        try:
            datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            raise Eingabefehler(_t("Datum ungültig")) from None
        return f"at {d} {h:02d}:{m:02d}"
    if art == "taeglich":
        return f"{m} {h} * * *"
    if art == "wochentage":
        days = sorted({int(x) % 7 for x in (z.get("tage") or []) if str(x).isdigit() and 1 <= int(x) <= 7})  # 7 = So → 0
        if not days:
            raise Eingabefehler(_t("Bitte mindestens einen Wochentag wählen"))
        return f"{m} {h} * * {','.join(map(str, days))}"
    if art == "intervall":
        try:
            n = int(z.get("minuten") or 0)
        except (TypeError, ValueError):
            n = 0
        if n < 5:
            raise Eingabefehler(_t("Mindestens alle 5 Minuten"))
        return f"every {n}m" if n % 60 else f"every {n // 60}h"
    raise Eingabefehler(_t("Unbekannte Zeit-Art"))


async def plan_job(data: dict, broadcast=None) -> dict:
    """Aufbereiteten Auftrag speichern (Zeitplan) oder sofort starten."""
    from . import scheduler
    sched = schedule_of(data.get("zeit") or {})
    job = {"name": str(data.get("titel") or _t("Auftrag"))[:80], "prompt": str(data.get("auftrag") or "").strip(),
           "deliver": data.get("deliver") or "dashboard", "only_changes": bool(data.get("nur_aenderungen")), "agent": data.get("agent") or ""}
    if not job["prompt"]:
        raise Eingabefehler(_t("Der Auftrag ist leer"))
    if not sched:
        job["id"] = "sofort-" + uuid.uuid4().hex[:6]
        nebenbei(scheduler.run_job(job, broadcast))
        store.log(f"Auftrag „{job['name']}“ sofort gestartet")
        return {"ok": True, "when": "jetzt"}
    nr = scheduler.next_run(sched, time.time())
    if nr is None:
        raise Eingabefehler(_t("Dieser Zeitpunkt liegt in der Vergangenheit oder ist ungültig"))
    jid = store.job_save({**job, "schedule": sched, "next_run": nr})
    store.log(f"Auftrag „{job['name']}“ geplant: {sched}")
    return {"ok": True, "id": jid, "schedule": sched, "next_run": nr}
