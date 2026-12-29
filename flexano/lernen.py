"""Gedächtnis und Lernen: was Flexano aus einem Gespräch behält – und was er davon wieder mitbringt.

Vor der Antwort: `gedaechtnis_abschnitte()` holt Früheres dazu. Danach, im Hintergrund: `lernen()` merkt sich Neues über den Nutzer, zieht Lehren aus
Fehlern und schreibt Anleitungen für wiederkehrende Aufgaben. Dafür werden Modelle ohne knappes Tageslimit genommen, und nur, wenn es etwas zu lernen gibt.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from . import i18n, store
from .config import settings
from .modelle import ask_json, helfer, hintergrund_modelle, llm
from .providers import ProviderError
from .werkzeugwahl import umfang

# ------------------------------------------------------------------ Gedächtnis-Regler (0 = nichts … 4 = alles)
MEMORY = {
    0: {"label": "Nichts merken", "window": 10, "facts": 0, "recall": 0},
    1: {"label": "Wenig", "window": 20, "facts": 0, "recall": 0},
    2: {"label": "Normal", "window": 40, "facts": 4, "recall": 0},
    3: {"label": "Viel", "window": 80, "facts": 6, "recall": 3},
    4: {"label": "Alles", "window": 150, "facts": 10, "recall": 6},
}
MEMORY_PROMPT = {
    2: ("Merke dir wichtige, dauerhafte Dinge aus diesem Austausch. 'user' = über den Nutzer: Name, Familie & Freunde (mit Namen), Wohnort, Beruf, "
        "Vorlieben und Abneigungen, Gewohnheiten, Geräte, Hobbys, laufende Projekte und Ziele, Wünsche, wie er angesprochen werden will. "
        "'memory' = gleichbleibendes Wissen über seinen PC/seine Umgebung (Programme, Ordner, Konten, Abläufe). "
        "KEINE Momentaufnahmen (Wetter, Preise, Nachrichten, Speicher, Rechenergebnisse)."),
    3: ("Merke dir alles, was später nützlich sein kann. 'user' = über den Nutzer: Name, Familie & Freunde (mit Namen), Wohnort, Beruf, Vorlieben, "
        "Abneigungen, Gewohnheiten, Geräte, Hobbys, laufende Projekte, Ziele, Pläne, Entscheidungen und Absprachen mit dir, Meinungen. "
        "'memory' = Wissen über seinen PC/seine Umgebung und wichtige Ergebnisse aus Aufgaben (wo etwas gespeichert ist, was eingerichtet wurde). "
        "Bei Plänen mit Datum das Datum dazuschreiben. KEINE Momentaufnahmen wie Wetter oder Preise."),
    4: ("Merke dir alles Erwähnenswerte aus diesem Austausch, was du später wissen solltest: Fakten über den Nutzer und die Menschen in seinem Leben, "
        "Vorlieben, Pläne (mit Datum), Entscheidungen, Absprachen, Projekte, Ergebnisse von Aufgaben (wo etwas liegt, was gemacht wurde), "
        "Wissen über PC und Umgebung. Lieber ein Fakt zu viel als zu wenig – aber keine reinen Wiederholungen."),
}
MEMORY_PROMPT[0] = MEMORY_PROMPT[1] = MEMORY_PROMPT[2]
MEMORY_PROMPT_TAIL = (" Jeder Fakt als kurzer, eigenständiger Satz (z. B. „Der Hund des Nutzers heißt Bello.“). Nichts aus Test- oder Beispiel-Aufträgen. "
                      "NICHTS über dich selbst (deinen Namen, dass du eine KI bist, welches Modell gerade läuft). Nichts, was schon bekannt ist. "
                      "Wenn es nichts Neues gibt, leere Listen.\n" + 'Format: {"user": ["…"], "memory": ["…"]}')


def memory_level() -> int:
    try:
        return max(0, min(4, int(settings.get("memory.level", 2))))
    except (TypeError, ValueError):
        return 2


def gedaechtnis_abschnitte(mem: int, session_id: str, earlier: list, user_text: str, incognito: bool = False) -> list[tuple[int, str]]:
    """Zusatz für die Anweisung (mit Rang, siehe anweisung.py): Umgang mit dem Gedächtnis, Früheres aus diesem und aus anderen Gesprächen."""
    if mem == 0:
        out = [(1, "## Gedächtnis\nDer Nutzer möchte, dass du dir nichts dauerhaft merkst. Speichere nichts mit dem memory-Werkzeug.")]
    else:
        out = [(1, "## Gedächtnis\nSagt der Nutzer „merk dir …“ oder „vergiss nicht …“, speichere es SOFORT mit `memory` (target user oder memory) und bestätige kurz. "
                   "Sagt er „vergiss …“, entferne es dort. Fragt er, was du über ihn weißt, antworte aus dem Abschnitt „Was du über den Nutzer weißt“.")]
    if earlier:
        summ = ((store.session_get(session_id) or {}).get("early_summary") or "").strip()
        if summ:
            out.append((1, f"## Früher in diesem Gespräch (Zusammenfassung von {len(earlier)} älteren Nachrichten)\n{summ[:4000]}"))
        else:
            out.append((2, "## Früher in diesem Gespräch (Auszug)\n" + "\n".join(f"{m['role']}: {str(m['content'])[:200]}" for m in earlier[-8:])))
    if MEMORY[mem]["recall"] and not incognito and umfang(user_text) != "plaudern":
        hits = store.recall(user_text, session_id, MEMORY[mem]["recall"])
        if hits:
            out.append((3, "## Aus früheren Gesprächen (nur nutzen, wenn es zur Frage passt)\n" + "\n".join(
                f"- „{h['title'] or 'Gespräch'}“ ({time.strftime('%d.%m.%Y', time.localtime(h['updated'] or 0))}): {h['snip']}" for h in hits)))
    return out


# ------------------------------------------------------------------ Zusammenfassen
async def _still(ev: dict) -> None:
    pass


async def summarize_earlier(sid: str, earlier: list) -> None:
    """Den älteren Teil eines langen Gesprächs zusammenfassen (wird bei den nächsten Antworten mitgegeben)."""
    sess = store.session_get(sid) or {}
    upto = int(sess.get("early_upto") or 0)
    if len(earlier) - upto < 6 and sess.get("early_summary"):
        return  # erst wieder, wenn genug Neues dazugekommen ist
    old = sess.get("early_summary") or ""
    text = "\n".join(f"{m['role']}: {str(m['content'])[:1200]}" for m in (earlier[upto:] if old else earlier))[-12000:]
    try:
        rep = await llm(hintergrund_modelle(), [
            {"role": "system", "content": "Du pflegst die Zusammenfassung eines langen Gesprächs. Ergänze die bisherige Zusammenfassung um "
                                          "die neuen Nachrichten. Behalte ALLE wichtigen Fakten, Namen, Zahlen, Entscheidungen, Ergebnisse und offenen Punkte. "
                                          "Höchstens 15 knappe Stichpunkte, " + i18n.reply_language_name() + "."},
            {"role": "user", "content": f"Bisherige Zusammenfassung:\n{old or '(noch keine)'}\n\nNeue Nachrichten:\n{text}"}], None, _still, "zusammenfassen")
    except ProviderError:
        return
    if rep.text.strip():
        store.session_update(sid, early_summary=rep.text.strip()[:4000], early_upto=len(earlier))


async def summarize_session(sid: str, force: bool = False) -> bool:
    """Kurze Zusammenfassung eines Chats (für das Projekt-Wissen). Höchstens alle 2 Minuten neu."""
    s = store.session_get(sid)
    if not s or (not force and time.time() - (s.get("summary_at") or 0) < 120):
        return False
    msgs = [m for m in store.get_messages(sid) if m["role"] in ("user", "assistant")]
    if not msgs:
        return False
    text = "\n".join(f"{m['role']}: {m['content'][:1500]}" for m in msgs[-16:])[-9000:]
    try:
        rep = await llm(hintergrund_modelle(), [
            {"role": "system", "content": "Fasse dieses Gespräch in 3–8 Stichpunkten zusammen: Ziel, wichtige Fakten, "
                                          "Entscheidungen, Ergebnisse (Dateien, Zahlen), offene Punkte. " + i18n.reply_language_name() + ", knapp, nur Fakten."},
            {"role": "user", "content": text}], None, _still, "zusammenfassen")
    except ProviderError:
        return False
    if not rep.text.strip():
        return False
    store.session_update(sid, summary=rep.text.strip()[:2000], summary_at=time.time())
    return True


# ------------------------------------------------------------------ Gibt es überhaupt etwas zu merken?
_BITTE = (r"(?:will|möchte|hätte|wollte|würde|brauche?|suche?|frage|seh\w*|kann|könnte|muss|müsste|soll\w*|darf|dürfte|versteh\w*|weiß|wüsste|mein\w*|glaub\w*|denk\w*|sag\w*|schick\w*|zeig\w*|geb\w*|"
          r"nehm\w*|bekomm\w*|krieg\w*|find\w*)")
_AUSSAGE = re.compile(rf"\b(?:ich|wir)\s+(?!{_BITTE}\b)[a-zäöüß]{{2,}}|\b(?!(?:{_BITTE}|dass|ob|wenn|wie|was|wo|und|oder|damit|weil|bevor)\b)[a-zäöüß]{{2,}}(?:e|en|n|te|ten)\s+(?:ich|wir)\b|"
                      r"\b(?:bin|hab|war|mag|heiß)\s+ich\b|\bI(?:'m| am| have| live| work| like| love| hate| prefer| was)\b", re.I)
_TECHNIK = (r"pc|computer|laptop|rechner|bildschirm|desktop|ordner|datei\w*|download\w*|browser|drucker|maus|tastatur|wlan|internet|kalender|termine?|e?-?mails?|postfach|liste|einkaufsliste|"
            r"to-?do\w*|notiz\w*|frage|nachricht\w*|text|code|skript|akku|ip\w*|dokumente?|bilder|fotos|musik|lautstärke|ton|mikrofon|kamera|speicher\w*|festplatte|system|computer|files?|screen|folder")
_MEIN = re.compile(rf"\b(?:mein|unser|my|our)(?:e|en|em|er|es)?\s+(?!(?:{_TECHNIK})\b)[\wäöüß-]{{3,}}", re.I)
_DAUERHAFT = re.compile(r"\bab (?:jetzt|sofort|heute)\b|\bin zukunft\b|\bkünftig\b|\bnenn(?:e)? mich\b|\blieblings|\bgeburtstag\b|\bam liebsten\b|\ballergi|\bvegetar|\bvegan\b|\bimmer\b|\bnie(?:mals)?\b|"
                        r"\bfrom now on\b|\bfavou?rite\b|\bbirthday\b", re.I)
_VERAENDERT = {"write_file", "edit_file", "organize_files", "shell", "pc", "project_build", "feature_build", "github", "app_connect", "schedule_create", "trigger_create", "ssh", "model3d_create", "extension_create", "tool_create"}


def persoenlich(text: str) -> bool:
    """Steht in der Nachricht etwas über den Nutzer, das man sich merken könnte? („Mein Hund heißt Bello“ ja, „Kannst du mir helfen?“ nein)"""
    t = (text or "")[:3000]
    if _DAUERHAFT.search(t) or _MEIN.search(t):
        return True
    # In Fragen zählt nur, was vor dem letzten Komma steht: „Ich mag keinen Kaffee, was kann ich sonst trinken?“
    return any(_AUSSAGE.search(satz.rpartition(",")[0] if "?" in ende else satz) for satz, ende in re.findall(r"([^.!?\n]+)([.!?\n]*)", t))


# ------------------------------------------------------------------ Nach der Antwort
def _wuensche(mem: int) -> dict:
    """Was soll gelernt werden? (Einstellungen „Lernen“ und Gedächtnis-Regler)"""
    L = dict(settings.get("learning") or {})
    mode = L.get("mode", "alles")
    ziele = [t for t, k in (("user", "remember_user"), ("memory", "remember_env")) if L.get(k, True)]
    merken = L.get("auto_memory", True) and mode == "alles" and mem >= 2 and bool(ziele)  # Stufe 1: nur auf „merk dir“, das macht das Werkzeug
    return {"ziele": ziele if merken else [], "fehler": L.get("learn_from_mistakes", True) and mode == "alles" and mem > 0,
            "skills": L.get("auto_skills", True) and mode != "nichts", "ab": int(L.get("skill_min_tool_calls", 3) or 3)}


async def lernen(R: dict, task: str, answer: str, ctx, trace: dict, emit) -> None:
    mem = memory_level()
    will = _wuensche(mem)
    models = helfer(R) if R["level"] < 2 else R["planner"]
    try:
        benutzt = ctx.stats["tools"]
        neues = persoenlich(task) or (mem >= 3 and bool(_VERAENDERT & set(benutzt))) or (mem == 4 and umfang(task) != "plaudern")
        if will["ziele"] and neues and "memory" not in benutzt:  # hat er es sich schon selbst gemerkt, reicht das
            await _merken(models, mem, will["ziele"], task, answer, emit)
        failed = [s for s in trace["steps"] if not s["ok"] or s["tries"] > 1]
        if will["fehler"] and (failed or ctx.stats["errors"]):
            await _lektion(models, task, failed, ctx.stats["errors"], emit)
        if will["skills"] and ctx.stats["tool_calls"] >= will["ab"] and len(set(benutzt)) >= 2 and not [s for s in trace["steps"] if not s["ok"]]:
            await _skill(models, task, answer, benutzt, trace, emit)
    except ProviderError as e:
        store.log(f"Lernen nicht möglich: {e}", "warn")
    except Exception as e:
        store.log(f"Lernen fehlgeschlagen: {e!r}", "warn")


async def _merken(models: list, mem: int, ziele: list, task: str, answer: str, emit) -> None:
    j = await ask_json(models, MEMORY_PROMPT[mem] + MEMORY_PROMPT_TAIL,
                       f"Heute ist der {time.strftime('%d.%m.%Y')}.\nBekannt (Nutzer):\n{store.mem_read('user')[:2500]}\n\nBekannt (Notizen):\n{store.mem_read('memory')[:1500]}\n\n"
                       f"Nutzer: {task[:2000]}\nAssistent: {answer[:1500]}", _still, "merken", {"user": [], "memory": []})
    for tgt in ziele:
        facts = j.get(tgt)
        for fact in (facts if isinstance(facts, list) else [])[:MEMORY[mem]["facts"]]:
            if isinstance(fact, str) and 5 < len(fact) < 300 and store.mem_add(tgt, fact).startswith("Gemerkt"):  # nur wirklich Neues melden
                await emit({"type": "learned", "what": tgt, "text": fact})


async def _lektion(models: list, task: str, failed: list, errors: int, emit) -> None:
    j = await ask_json(models, "Formuliere aus den Problemen EINE kurze, allgemeine Lektion für die Zukunft (1 Satz, beginnt mit 'Bei …'). "
                               "Nur, wenn sie bei anderen Aufgaben wirklich hilft – nicht bei Störungen, Limits oder Einzelfällen. "
                               'Wenn nichts Allgemeines zu lernen ist: {"lesson": ""}. Format: {"lesson": "…"}',
                       f"Aufgabe: {task[:1500]}\nProbleme: {json.dumps(failed, ensure_ascii=False)[:2000]}\nWerkzeug-Fehler: {errors}", _still, "lektion", {"lesson": ""})
    text = str(j.get("lesson") or "").strip()[:300]
    if text and store.mem_add("lessons", text).startswith("Gemerkt"):
        await emit({"type": "learned", "what": "lesson", "text": text})


async def _skill(models: list, task: str, answer: str, benutzt: list, trace: dict, emit) -> None:
    existing = "\n".join(f"- {s['name']}: {s['description']}" for s in store.skills_all())[:3000]
    rel = store.skills_relevant(task, 1)
    info = (f"Aufgabe: {task[:2000]}\nBenutzte Werkzeuge (Reihenfolge): {benutzt[:40]}\n"
            f"Schritte: {json.dumps(trace['steps'], ensure_ascii=False)[:2500]}\nErgebnis: {answer[:2000]}")
    # 1) Entscheiden (kleines JSON – das schaffen auch schwache Modelle zuverlässig)
    j = await ask_json(models, "Du pflegst eine kleine Sammlung wiederverwendbarer Skills (Schritt-für-Schritt-Anleitungen für Aufgaben-ARTEN). "
                               "Lege nur dann einen an, wenn dieselbe Art von Aufgabe wahrscheinlich wiederkommt UND die Anleitung etwas enthält, das man nicht sowieso weiß "
                               "(eine bewährte Reihenfolge, genaue Befehle, Fallstricke). Einmaliges und Einfaches (eine Suche, eine Datei öffnen, ein Programm starten): nein. "
                               "Gibt es schon einen passenden Skill, nimm dessen Namen (er wird verbessert) – aber nur, wenn es Neues dazu gibt.\n"
                               'Format: {"create": true/false, "name": "kurzer-name-mit-bindestrichen", "description": "Wann der Skill nützlich ist (1 Satz)"}',
                       f"Vorhandene Skills:\n{existing or '(keine)'}\n\n{info}", _still, "skill entscheiden", {"create": False})
    if str(j.get("create")).lower() != "true" or not str(j.get("name") or "").strip():
        return
    name = rel[0]["name"] if rel and _same(rel[0]["name"], str(j["name"])) else str(j["name"])[:60]
    old = store.skill_get(name)
    # 2) Anleitung als normalen Markdown-Text schreiben lassen
    rep = await llm(models, [
        {"role": "system", "content": "Schreibe eine kurze, allgemeine Skill-Anleitung in Markdown (auf Deutsch) mit den Abschnitten: "
                                      "## Wann benutzen, ## Schritte (nummeriert, mit konkreten Werkzeugen/Befehlen), ## Fallstricke, ## Prüfen. "
                                      "Allgemein formulieren (für ähnliche Aufgaben), nicht nur für diesen Einzelfall. Keine persönlichen Angaben, keine Passwörter. "
                                      "Höchstens 40 Zeilen. Nur die Anleitung, kein JSON."},
        {"role": "user", "content": (f"Bisherige Version (verbessern, Bewährtes behalten):\n{old['body'][:3000]}\n\n" if old else "")
                                    + f"Skill: {name} – {j.get('description', '')}\n\n{info}"}], None, _still, "skill schreiben")
    body = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", rep.text.strip())
    if len(body) > 80 and not body.startswith("{"):
        r = await asyncio.to_thread(store.skill_save, name, str(j.get("description") or (old or {}).get("description", "")), body, created_by="auto")
        await emit({"type": "learned", "what": "skill", "text": r})


def _same(a: str, b: str) -> bool:
    a, b = a.lower().replace("_", "-"), b.lower().replace("_", "-")
    return a == b or a in b or b in a
