"""Plan & Regeln: Du sagst Flexano, WIE es arbeiten soll (Regeln) und WAS es tun soll (Arbeitsplan).

Regeln   – wie Flexano antwortet, wann es dir schreiben darf, was es nie tun soll. Gelten IMMER (jeder Chat, jede Automatik).
Plan     – z. B. der Tagesplan. Kommt von hier, aus Notion (oder jeder anderen verbundenen App), aus einer Datei oder einer
           Webseite. Flexano schaut regelmäßig hinein, erledigt Fälliges, merkt sich Erledigtes und meldet sich nur so oft,
           wie du willst (z. B. nur bei Kritischem).
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from datetime import datetime
from pathlib import Path

from . import ablage, store, zeit
from .config import DATA, settings
from .fehler import swallowed
from .i18n import t as _t

RULES = DATA / "memory" / "REGELN.md"
PLAN = DATA / "memory" / "ARBEITSPLAN.md"
STATE = DATA / "memory" / "plan_stand.json"
LEVELS = ["nein", "info", "wichtig", "kritisch"]
NOTIFY_MIN = {"alles": "info", "wichtig": "wichtig", "kritisch": "kritisch", "nie": None}
RUN = {"running": False}

RULES_TEMPLATE = """## Wie du antwortest
- (z. B. kurz und auf den Punkt, duzen, Listen statt langer Texte)

## Wann du mir Nachrichten schickst
- (z. B. nur wenn etwas kritisch ist – nicht zwischen 22 und 7 Uhr)

## Was du nie tust
- (z. B. nie ohne Rückfrage E-Mails verschicken oder Termine absagen)
"""


def _read(p: Path) -> str:
    try:
        return p.read_text("utf-8", "replace")
    except FileNotFoundError:
        return ""
    except OSError:
        swallowed()
        return ""


def rules_text() -> str:
    """Nur das, was der Nutzer wirklich geschrieben hat (ohne die Platzhalter der Vorlage)."""
    lines = [l for l in _read(RULES).splitlines() if l.strip() and not re.match(r"^\s*-\s*\(z\. B\..*\)\s*$", l)]
    body = [l for l in lines if not l.startswith("#")]
    return "\n".join(lines).strip() if body else ""


def get() -> dict:
    return {"rules": _read(RULES) or RULES_TEMPLATE, "plan": _read(PLAN), "settings": settings.get("plan") or {}}


def save(rules: str | None = None, plan: str | None = None):
    for p, txt in ((RULES, rules), (PLAN, plan)):
        if txt is not None:
            ablage.write_text(p, txt[:50_000])


# ------------------------------------------------------------------ Regeln aus dem Gespräch („Schreib mir ab jetzt nie nach 22 Uhr“)
_WEITERE = "## Weitere Regeln"


def _regeln() -> list[str]:
    return [m.group(1).strip() for z in rules_text().splitlines() if (m := re.match(r"\s*(?:[-*•]|\d+[.)])?\s*(.+)", z)) and not z.startswith("#")]


def _finde_regel(teil: str) -> tuple[str, str]:
    """→ (die Regel, "") oder ("", warum nicht)"""
    want = " ".join(str(teil or "").lower().split())
    da = _regeln()
    hit = [x for x in da if want and want in " ".join(x.lower().split())]
    if len(hit) == 1 or len(set(hit)) == 1:
        return hit[0], ""
    return "", ("Das passt auf mehrere Regeln:" if hit else "So eine Regel gibt es nicht. Vorhanden:") + "\n" + ("\n".join(f"- {x}" for x in hit or da) or "keine")


def regel(aktion: str, text: str = "", alt: str = "") -> str:
    """Eine Regel dazuschreiben, ändern oder streichen. Alles andere in der Datei bleibt, wie der Nutzer es geschrieben hat."""
    text = " ".join(str(text or "").split()).lstrip("-• ").strip()
    with ablage.lock(RULES):
        datei = _read(RULES) or RULES_TEMPLATE
        if aktion == "add":
            if not text:
                return "Der Text der Regel fehlt."
            if text.lower() in (x.lower() for x in _regeln()):
                return "Diese Regel gibt es schon."
            save(rules=datei.rstrip() + ("" if _WEITERE in datei else f"\n\n{_WEITERE}") + f"\n- {text}\n")
            return f"Regel gespeichert, gilt ab sofort immer: {text}"
        da, warum = _finde_regel(alt or text)
        if not da:
            return warum
        zeilen = datei.splitlines()
        i = next(i for i, z in enumerate(zeilen) if da in z)
        if aktion == "replace" and text:
            zeilen[i] = zeilen[i].replace(da, text)
        elif aktion == "remove":
            del zeilen[i]
        else:
            return "Unbekannte Aktion. Möglich: add, replace, remove."
        save(rules="\n".join(zeilen).rstrip() + "\n")
        return f"Regel {'geändert' if aktion == 'replace' else 'gestrichen'}: {text if aktion == 'replace' else da}"


# ------------------------------------------------------------------ Stand des Tages
def state() -> dict:
    s = ablage.read_json(STATE, {}, dict)
    today = datetime.now().strftime("%Y-%m-%d")
    if s.get("day") != today:  # neuer Tag → Erledigtes zurücksetzen, Protokoll behalten
        s = {"day": today, "done": [], "log": (s.get("log") or [])[-30:]}
    return s


def _eintragen(done: list[str], offen: list[str], level: str, msg: str) -> None:
    with ablage.lock(STATE):
        st = state()
        st["done"] = (st["done"] + done)[-100:]
        st["log"] = ((st.get("log") or []) + [{"ts": time.time(), "done": done, "open": offen[:20], "level": level, "msg": msg[:600]}])[-30:]
        if msg and level != "nein":
            st["gemeldet"] = ((st.get("gemeldet") or []) + [msg[:300]])[-10:]
        ablage.write_json(STATE, st)


async def _plan_source() -> tuple[str, str, str]:
    """(Plantext, Hinweis für die KI, woher er kommt, falls ihn auch andere ändern können). Bei Apps liest die KI den Plan selbst mit den Werkzeugen der App."""
    c = settings.get("plan") or {}
    src, where = c.get("source") or "lokal", (c.get("where") or "").strip()
    if src == "datei" and where:
        from . import dokumente
        p = Path(where).expanduser()
        if not p.is_file():
            raise RuntimeError(_t("Die Datei gibt es nicht: {pfad}", pfad=p))
        text = await asyncio.to_thread(dokumente.text_aus, p) if p.suffix.lower() in dokumente.KINDS else _read(p)
        return text[:20_000], f"(aus der Datei {where})", ""
    if src == "url" and where:
        from . import suche
        page = await suche.lies(where if "://" in where else "https://" + where, frisch=True)
        if page.status >= 400 or not page.text.strip():
            raise RuntimeError(page.note or _t("Die Seite antwortet mit einem Fehler ({code})", code=page.status))
        return page.text[:20_000], f"(von {where})", where
    if src == "app" and c.get("app"):
        return "", (f"Der Plan steht in der App „{c['app']}“{f' unter: {where}' if where else ''}. Lies ihn ZUERST mit den Werkzeugen "
                    f"dieser App (mcp__{c['app']}__…) – er kann sich jederzeit geändert haben."), ""
    return _read(PLAN)[:20_000], "", ""


def due(now: float | None = None) -> bool:
    c = settings.get("plan") or {}
    if not c.get("enabled") or RUN["running"]:
        return False
    now = now or time.time()
    iv = max(5, int(float(c.get("interval", 30) or 30)))
    if now - float(c.get("last", 0) or 0) < iv * 60:
        return False
    a, b = int(c.get("quiet_from", 22) or 0), int(c.get("quiet_to", 7) or 0)
    h = datetime.fromtimestamp(now).hour
    quiet = (a <= h or h < b) if a > b else (a <= h < b)
    return not quiet


def should_notify(level: str) -> bool:
    need = NOTIFY_MIN.get((settings.get("plan") or {}).get("notify") or "kritisch")
    if need is None or level not in LEVELS:
        return False
    return LEVELS.index(level) >= LEVELS.index(need) and level != "nein"


async def _etwas_faellig(text: str, st: dict, seit: float) -> bool:
    """Kurz und sparsam nachfragen, ob sich ein ganzer Durchgang lohnt. Alle 30 Minuten den vollen Agenten loszuschicken kostet das halbe Tageslimit."""
    from .modelle import ask_json, hintergrund_modelle
    models = hintergrund_modelle()
    if not models:
        return True

    async def still(ev):
        pass
    leer = {"faellig": True}
    j = await ask_json(models, "Du liest den Arbeitsplan eines Nutzers und entscheidest nur, ob JETZT etwas davon zu tun ist. Fällig ist, was eine Uhrzeit oder einen Tag hat, der erreicht ist, "
                               "und alles ohne Zeitangabe – solange es heute noch nicht erledigt ist. Im Zweifel: ja.\n"
                               'Format: {"faellig": true} oder {"faellig": false}',
                       f"Jetzt: {_jetzt()}. Zuletzt nachgesehen: {time.strftime('%d.%m. %H:%M', time.localtime(seit)) if seit else 'noch nie'}.\n"
                       f"Heute schon erledigt: {', '.join(st['done']) or 'noch nichts'}.\n\nARBEITSPLAN:\n{text[:8000]}", still, "arbeitsplan: fällig?", leer)
    return j.get("faellig") is not False


def _jetzt() -> str:
    d = datetime.now()
    return f"{zeit.TAGE[d.weekday()]}, {d:%d.%m.%Y %H:%M}"


def _auswerten(answer: str) -> tuple[list[str], list[str], str, str]:
    """Antwort des Agenten → (erledigt, offen, wie wichtig, Nachricht)"""
    from .providers import extract_json_objects
    objs = [o for o in extract_json_objects(answer or "") if isinstance(o, dict) and set(o) & {"erledigt", "offen", "melden", "nachricht"}]
    j = objs[-1] if objs else {"melden": "info", "nachricht": (answer or "")[:500]}

    def liste(v) -> list[str]:
        return [str(x).strip()[:200] for x in (v if isinstance(v, list) else [v] if v else []) if str(x).strip()]
    level = str(j.get("melden") or "nein").lower()
    return liste(j.get("erledigt")), liste(j.get("offen")), level if level in LEVELS else "info", str(j.get("nachricht") or "").strip()


async def check(broadcast=None, force: bool = False) -> dict:
    """Einmal in den Plan schauen und erledigen, was fällig ist."""
    from . import automatisch, channels
    if RUN["running"]:
        return {"ok": False, "text": _t("Läuft schon.")}
    RUN["running"] = True
    c = settings.get("plan") or {}
    seit = float(c.get("last") or 0)
    settings.set("plan.last", time.time())
    try:
        text, hint, fremd = await _plan_source()
        if not text.strip() and not hint:
            return {"ok": False, "text": _t("Der Plan ist leer.")}
        st = state()
        h = hashlib.sha256((text or hint).encode()).hexdigest()[:16]
        changed = h != c.get("last_hash")
        if text and not changed and not force and not await _etwas_faellig(text, st, seit):
            return {"ok": True, "done": [], "level": "nein", "msg": "", "notified": False}
        gemeldet = st.get("gemeldet") or []
        task = (f"[Du arbeitest selbstständig nach dem Arbeitsplan des Nutzers. Er ist gerade NICHT am Gerät. Jetzt: {_jetzt()}.]\n"
                + (f"{hint}\n" if hint else "")
                + (f"\nARBEITSPLAN {'(hat sich seit dem letzten Mal GEÄNDERT) ' if changed and c.get('last_hash') else ''}:\n{text}\n" if text else "")
                + f"\nHeute schon erledigt: {', '.join(st['done']) or 'noch nichts'}.\n"
                + ("Heute schon gemeldet (nicht noch einmal, außer es ist schlimmer geworden): " + " | ".join(gemeldet) + "\n" if gemeldet else "")
                + "Erledige jetzt, was laut Plan fällig ist und was du selbst erledigen kannst. Nichts doppelt machen. Nicht nachfragen – "
                "riskante Aktionen werden wie immer freigegeben oder abgelehnt. Bei Unklarem: lieber auslassen und als offen notieren.\n"
                + ("Hake Erledigtes in der App im Plan ab, wenn das möglich ist.\n" if c.get("check_off") and c.get("source") == "app" else "")
                + "Antworte am Ende NUR mit JSON: {\"erledigt\": [\"kurz, was du gerade erledigt hast\"], \"offen\": [\"was noch ansteht\"], "
                  "\"melden\": \"nein\"|\"info\"|\"wichtig\"|\"kritisch\", \"nachricht\": \"was der Nutzer wissen muss (kurz)\"}. "
                  "„kritisch“ nur, wenn der Nutzer wirklich sofort etwas wissen oder tun muss.")
        e = await automatisch.ausfuehren(automatisch.Auftrag("plan", "plan", "📋 " + _t("Arbeitsplan"), task, "plan", fremd=fremd), broadcast)
        if not e.ok:  # z. B. alle Modelle am Limit: beim nächsten Mal wieder, dafür muss niemand gestört werden
            if e.sid and not e.halb:
                store.delete_session(e.sid)
            return {"ok": False, "text": e.text.removeprefix("⚠️").strip()}
        settings.set("plan.last_hash", h)
        done, offen, level, msg = _auswerten(e.text)
        schon = msg and msg[:300] in gemeldet
        _eintragen(done, offen, level, msg)
        if not done and level == "nein":
            store.delete_session(e.sid)  # stille Durchläufe nicht im Verlauf sammeln
        notified = bool(msg and (should_notify(level) and not schon or force))
        if notified:
            icon = {"kritisch": "🚨", "wichtig": "❗", "info": "📋"}.get(level, "📋")
            await channels.deliver(f"{icon} " + _t("Arbeitsplan"), msg, c.get("target") or ("alle" if level == "kritisch" else "dashboard"), e.sid, broadcast)
        store.log(f"Arbeitsplan: {len(done)} erledigt, melden={level}{' (gesendet)' if notified else ''}")
        return {"ok": True, "done": done, "level": level, "msg": msg, "notified": notified}
    except Exception as e:
        store.log(f"Arbeitsplan: Fehler {e}", "error")
        return {"ok": False, "text": str(e)}
    finally:
        RUN["running"] = False
