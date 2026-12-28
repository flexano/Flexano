"""Sprechen und Anrufen: Ein schnelles Modell antwortet sofort, alles Größere erledigt das große Modell im Hintergrund.

Was groß ist, sagt schon der Satz („recherchiere …“, „bau mir …“). Ist es nicht eindeutig, entscheidet das schnelle Modell selbst und gibt die
Aufgabe mit dem Werkzeug `im_hintergrund` ab. Ist sie fertig, kommt das Ergebnis im Gespräch, sonst als Benachrichtigung.
"""
from __future__ import annotations

import re

from . import providers, store
from .config import settings
from .fehler import nebenbei
from .i18n import t as _t
from .modelle import llm, roles
from .schleife import INTERN
from .tools import Ctx, Tool
from .werkzeugwahl import umfang

GROSSES = re.compile(r"recherchier|such (mir )?(alles|ausführlich)|vergleich|analysier|programmier|\bcode\b|skript|erstell\w* (mir )?(eine?n? )?(datei|programm|website|webseite|"
                     r"präsentation|tabelle|bericht|dokument|app)|schreib\w* (mir )?(einen|eine) (bericht|text|artikel|brief|aufsatz)|install|einricht|"
                     r"fass\w* .*(datei|pdf|dokument|ordner) zusammen|plan(e|ung) .* (reise|woche|projekt)|\bbau\w* (mir )?", re.I)
VOICE_TOOLS = {"now", "calculator", "weather", "web_search", "web_fetch", "wikipedia", "pc", "desktop", "calendar", "memory", "notes", "todo", "notify_user",
               "call_user", "open_with", "schedule_create", "schedule_list", "schedule_delete", "knowledge_search", "ask_user", "secret_list", "show", "image_generate"}
VOICE_FAST = ["groq:openai/gpt-oss-120b", "cerebras:gpt-oss-120b", "groq:qwen/qwen3.8-27b", "sambanova:Meta-Llama-3.3-70B-Instruct",
              "gemini:gemini-3.1-flash-lite"]


def dauert_laenger(text: str) -> bool:
    """Braucht das sicher länger (Recherche, mehrere Schritte, Dateien, Code)?"""
    return len(text or "") > 300 or bool(GROSSES.search(text or "")) or umfang(text) == "gross"


def zusage() -> str:
    return _t("Alles klar, darum kümmere ich mich im Hintergrund. Ich sag dir Bescheid, sobald ich fertig bin.")


def werkzeug(history: list, voice_sid: str, ohne: frozenset = frozenset()) -> Tool:
    """Damit gibt das schnelle Modell eine Aufgabe an das große ab. ohne: Werkzeuge, die auch dort fehlen sollen"""
    async def los(a: dict, ctx: Ctx) -> str:
        nebenbei(background_task(str(a.get("task") or "").strip() or "?", history, voice_sid, ohne, str(ctx.stats.get("tainted") or "")))
        ctx.stats["antwort"] = zusage()
        return "Läuft im Hintergrund."
    return Tool("im_hintergrund", INTERN, "Gibt eine größere Aufgabe an das große Modell ab, das sie in Ruhe erledigt: Recherche über mehrere Quellen, mehrere Arbeitsschritte, Dateien oder "
                                          "Programme erstellen und bearbeiten, alles, was länger als etwa 20 Sekunden dauert oder wofür du kein Werkzeug hast.",
                {"type": "object", "properties": {"task": {"type": "string", "description": "Die ganze Aufgabe, so wie der Nutzer sie meint, mit allen Angaben"}}, "required": ["task"]}, los)


async def _still(ev: dict) -> None:
    pass


def _melder(sid: str):
    """Fragt die Aufgabe um Erlaubnis, muss das jemand sehen: sonst wartet sie vergeblich und wird am Ende abgelehnt."""
    from . import push

    async def emit(ev: dict) -> None:
        if ev.get("type") == "approval" and push.BROADCAST:
            await push.BROADCAST(ev)
        if ev.get("type") in ("approval", "question"):
            nebenbei(push.run_needs(ev, sid))
    return emit


async def background_task(task: str, history: list, voice_sid: str, ohne: frozenset = frozenset(), fremd: str = "") -> None:
    """Das große Modell erledigt die Aufgabe in Ruhe; danach erfährst du das Ergebnis im Gespräch (oder per Push).
    fremd: Von dort kam fremder Text, bevor die Aufgabe entstand – dann fragt es vor allem Heiklen nach."""
    from . import live, push
    from .agent import Agent
    ctxt = "\n".join(f"{m['role']}: {str(m['content'])[:300]}" for m in history[-6:])
    bsid = store.new_session(source="hintergrund")
    store.rename_session(bsid, "🔧 " + task.strip().split("\n")[0][:55])
    full = task + (f"\n\n(Kommt aus einem Sprachgespräch. Bisheriger Verlauf:\n{ctxt})" if ctxt else "")
    providers.FAST_FAIL.set(False)  # im Hintergrund darf gewartet werden
    try:
        ag = Agent(_melder(bsid), source="hintergrund")
        ag.ohne, ag.fremd = ohne, fremd
        ans = await ag.run(full, bsid)
    except Exception as e:
        ans = f"⚠️ Das hat nicht geklappt: {e}"
    short = ans
    if len(ans) > 240 or re.search(r"[*#|`\[]", ans):  # zum Vorlesen zu lang oder voller Formatierung
        try:
            R = roles(int(settings.get("regler.level", 0) or 0))
            rep = await llm(R.get("fast") or R["worker"], [
                {"role": "system", "content": "Fasse das Ergebnis für ein Telefongespräch in 1 bis 3 kurzen, gesprochenen Sätzen "
                                              "zusammen. Ohne Markdown, ohne Aufzählungen, ohne Links. Nenne das Wichtigste."},
                {"role": "user", "content": f"Aufgabe: {task[:500]}\n\nErgebnis:\n{ans[:4000]}"}], None, _still, "zusammenfassen")
            short = rep.text.strip() or ans
        except Exception:
            short = ans[:400]
    if store.session_get(voice_sid):  # das Gespräch kann inzwischen gelöscht sein
        store.add_message(voice_sid, {"role": "assistant", "content": "Ergebnis aus dem Hintergrund: " + short, "meta": {"background": bsid}})
    aus_live = bool(live.LIVE) and live.LIVE.chat == voice_sid  # der Auftrag kam aus der Live-Steuerung: Dort gehört auch die Antwort hin
    if aus_live:
        await live.LIVE.note("flexano", short)
    if push.BROADCAST:
        await push.BROADCAST({"type": "bg_done", "voice_session": voice_sid, "session": bsid, "text": short, "title": task[:80], "live": aus_live})
    if not push.watching():
        await push.send("✅ " + _t("Hintergrund-Aufgabe fertig"), short[:300], "done", bsid)
