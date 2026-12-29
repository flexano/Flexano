"""Der Agent: nimmt eine Nachricht entgegen und kümmert sich, bis die Antwort steht.

Regler (0–3):
  0  Nur Standard-Modelle. Der Schlau-Booster gleicht die Schwächen aus.
  1  Standard-Modelle arbeiten. Nur wenn ein Schritt trotz Wiederholung scheitert, hilft das Premium-Modell.
  2  Premium plant und prüft, Standard-Modelle erledigen die eigentliche Arbeit.
  3  Nur Premium (Claude/ChatGPT). Ein einfacher, schneller Ablauf.

So läuft eine Aufgabe ab:
  - Regeln (nicht das Modell) erkennen, wie groß sie ist. Fast alles beantwortet EINE Schleife mit den passenden Werkzeugen – meist mit ein, zwei Anfragen.
  - Nur wirklich große Aufgaben werden geplant und Schritt für Schritt erledigt.
  - Ein Prüfer schaut dann drüber, wenn etwas verdächtig ist (Fehler, nichts getan, aufgegeben) oder der Nutzer es so eingestellt hat.
  - Danach wird im Hintergrund gelernt.

Die Bausteine: modelle.py (wer antwortet, Ausweichen), anweisung.py (System-Anweisung), werkzeugwahl.py (welche Werkzeuge), schleife.py (Werkzeug-Schleife),
kontext.py (Länge), lernen.py (Gedächtnis), hintergrund.py (Sprechen). Hier: der Ablauf, Rückfragen und Erlaubnisse.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import uuid

from . import anweisung, i18n, providers, store, werkzeugwahl
from .anweisung import build_system, jetzt as _jetzt, whole_job_tool  # noqa: F401
from .automatisch import QUELLEN
from .channels import LABELS
from .config import settings
from .fehler import nebenbei, swallowed
from .hintergrund import VOICE_FAST, VOICE_TOOLS, background_task, dauert_laenger, werkzeug as _im_hintergrund, zusage
from .i18n import t as _t
from .lernen import MEMORY, MEMORY_PROMPT, MEMORY_PROMPT_TAIL, gedaechtnis_abschnitte, lernen, memory_level, summarize_earlier, summarize_session  # noqa: F401
from .modelle import (USED, _usable, _with_fallback, ask_json, auto_fallbacks, is_local_ref, junk_answer, llm, parse_text_tool_calls, roles)  # noqa: F401
from .providers import EFFORT, FAST_FAIL, ProviderError, extract_json_objects  # noqa: F401
from .schleife import Anzeige, Schleife, ein_befehl, evidence_from, tool_loop  # noqa: F401
from .tools import GESPRAECH_OK, Ctx, active_tools, immer_schluessel, nur_im_gespraech
from .werkzeugwahl import umfang

APPROVALS: dict[str, dict] = {}     # offene Erlaubnis-Anfragen
QUESTIONS: dict[str, dict] = {}     # offene Rückfragen an den Nutzer (ask_user)
ACTIVE_RUNS: dict[str, dict] = {}
INKOGNITO: dict[str, dict] = {}   # Gespräch → {"zeit", "verlauf"}: steht nur hier im Arbeitsspeicher
ABGEBROCHEN = "⏹ Abgebrochen."

REGLER_TEXT = {0: "Standard", 1: "Standard + Notfall-Premium", 2: "Premium plant, Standard arbeitet", 3: "Nur Premium"}


# ------------------------------------------------------------------ Stärke-Regler
STRENGTH = {
    "schnell": {"label": "Schnell", "effort": "low", "over": {"plan": False, "verify_steps": False, "final_check": False, "council": 0,
                                                              "self_consistency": 1, "max_step_retries": 0, "max_tool_rounds": 8, "max_task_minutes": 4}},
    "medium": {"label": "Medium", "effort": "medium", "over": {"plan": True, "verify_steps": True, "final_check": False, "council": 0,
                                                              "self_consistency": 1, "max_step_retries": 1, "max_tool_rounds": 10, "max_task_minutes": 6}},
    "stark": {"label": "Stark", "effort": "high", "over": {"plan": True, "verify_steps": True, "final_check": True, "council": 0,
                                                          "self_consistency": 1, "max_step_retries": 2, "max_tool_rounds": 14, "max_task_minutes": 10}},
    "ultra": {"label": "Ultra", "effort": "max", "over": {"plan": True, "verify_steps": True, "final_check": True, "council": 3,
                                                         "self_consistency": 2, "max_step_retries": 3, "max_tool_rounds": 20, "max_task_minutes": 20}},
    "eigene": {"label": "Eigene", "effort": "", "over": {}},
}
# Einfaches braucht kein langes Nachdenken: So gründlich je nach Aufgabe (sonst gilt „effort“ von oben)
_GRUENDLICH = {"medium": {"plaudern": "low"}, "stark": {"plaudern": "low", "normal": "medium"}}

CHECKER = {
    "aus": "",
    "locker": ("Du bist ein wohlwollender Prüfer. Lehne NUR ab, wenn das Ergebnis eindeutig falsch ist, die verlangte Aktion gar nicht "
               "ausgeführt wurde oder offensichtlich etwas Wichtiges fehlt. Kleinigkeiten, Formulierungen und fehlende Extras sind ok. Im Zweifel: ok."),
    "normal": ("Du bist ein sorgfältiger Prüfer. Prüfe, ob der Schritt erledigt ist. Achte auf erfundene Fakten, Rechenfehler, nicht ausgeführte "
               "Aktionen und Fehler in den Werkzeug-Ergebnissen. Wenn die Werkzeug-Ergebnisse das Ziel belegen, ist es ok – auch wenn die "
               "Antwort nicht jede Zahl wiederholt."),
    "streng": ("Du bist ein strenger Prüfer. Prüfe, ob der Schritt wirklich vollständig erledigt ist. Achte auf erfundene Fakten, "
               "Rechenfehler, nicht ausgeführte Aktionen, Lücken und Fehler in den Werkzeug-Ergebnissen."),
}


def boost_for(strength: str | None) -> dict:
    s = (strength or settings.get("boost.strength") or "stark").lower()
    b = {**(settings.get("boost") or {}), **STRENGTH.get(s, STRENGTH["stark"])["over"]}
    chk = settings.get("boost.checker") or "normal"
    if chk == "aus":
        b["verify_steps"] = b["final_check"] = False
    elif chk == "locker":
        b["max_step_retries"] = min(int(b.get("max_step_retries", 1)), 1)
    elif chk == "streng":
        b["max_step_retries"] = int(b.get("max_step_retries", 2)) + 1
        b["final_check"] = True
    b["checker"] = chk
    return b


def _checker_note() -> str:
    return (f"Heute ist der {time.strftime('%d.%m.%Y')}. Dein eigenes Wissen kann veraltet sein – neue Modelle, Produkte und "
            "Ereignisse, die du nicht kennst, sind NICHT automatisch erfunden. Urteile anhand der Belege (Werkzeug-Ergebnisse). "
            "Klar als Schätzung gekennzeichnete Werte sind in Ordnung, wenn sie plausibel sind. ")


def _ok(j: dict) -> bool:
    return bool(j.get("ok", True)) and str(j.get("ok", True)).lower() not in ("false", "nein", "no")


def _short(text: str, n: int = 220) -> str:
    t = re.sub(r"[#*`>|]+", "", (text or "")).strip()
    t = re.sub(r"\s+", " ", t)
    return (t[:n].rsplit(" ", 1)[0] + " …") if len(t) > n else t


async def _rundruf(ev: dict) -> None:
    """An alle offenen Oberflächen (nicht nur an die, in der gefragt wurde)."""
    server = sys.modules.get(f"{__package__}.server")  # im Terminal läuft keiner
    if server is None:
        return
    try:
        await server.broadcast(ev)
    except Exception:
        swallowed()


class Agent:
    def __init__(self, emit, source="dashboard", profile: dict | None = None, depth: int = 0, regler: int | None = None,
                 incognito: bool = False, strength: str | None = None, voice: bool = False, eltern: "Agent | None" = None):
        self.incognito = incognito
        self.voice = voice
        self.strength = (strength or settings.get("boost.strength") or "stark").lower()
        if self.strength not in STRENGTH:
            self.strength = "stark"
        self.emit_cb = emit
        self.source = source
        self.profile = profile
        self.depth = depth
        self.regler = regler
        self.eltern = eltern          # der Agent, der diesen hier beauftragt hat
        self.extra_context = ""       # „Situation“: was der Nutzer gerade vor sich hat
        self.fremd = ""               # steht im Auftrag selbst schon fremder Text (z. B. von einer Webseite)? Dann von wo
        self.ohne: frozenset = frozenset()  # Werkzeuge, die bei diesem Auftrag nicht dabei sind
        self.sparsam = False          # Modelle, die heute schon halb verbraucht sind, erst zum Schluss nehmen
        self.fehler: Exception | None = None  # warum es keine richtige Antwort gab
        self.run_id = uuid.uuid4().hex[:10]
        self.session_id = ""
        self.ctx: Ctx | None = None
        self.abbruch_text = ABGEBROCHEN  # was nach einem Abbruch stehen bleibt
        self._imgs: list | None = None
        self._bau: dict = {}
        self._beilagen: dict = {}     # was an der Nachricht hing, zum Anzeigen im Gespräch
        self._frage_da = False        # steht die Nachricht des Nutzers schon im Gespräch?

    # ---------------- Melden, fragen, um Erlaubnis bitten
    async def emit(self, ev: dict):
        ev.setdefault("ts", time.time())
        if self.depth:
            ev["depth"] = self.depth
        # Live-Anzeige: was macht Flexano gerade?
        run = ACTIVE_RUNS.get(self.run_id)
        if run is not None:
            run["im_werkzeug"] = ev["type"] == "tool_call" or run.get("im_werkzeug", False) and ev["type"] != "tool_result"
        wer = self
        while wer is not None:  # Lebenszeichen, auch für den, der diesen Agenten losgeschickt hat und auf ihn wartet
            if r := ACTIVE_RUNS.get(wer.run_id):
                r["zuletzt"] = time.time()
            wer = wer.eltern
        if run is not None and ev["type"] in ("status", "plan", "step", "tool_call", "check", "model", "warn", "subagent"):
            desc = {"tool_call": lambda: f"🔧 {ev.get('name')} {json.dumps(ev.get('args'), ensure_ascii=False, default=str)[:80]}",
                    "step": lambda: f"Schritt {ev.get('index', 0) + 1}: {ev.get('goal', '')[:80]}",
                    "model": lambda: f"denkt mit {ev.get('model')} ({ev.get('purpose')})",
                    "plan": lambda: f"Plan mit {len(ev.get('steps', []))} Schritten"}.get(ev["type"], lambda: str(ev.get("text") or ev.get("problem") or ev["type"])[:100])()
            run["activity"] = desc
            run["log"] = (run.get("log", []) + [f"{time.strftime('%H:%M:%S')} {desc}"])[-40:]
        try:
            await self.emit_cb(ev)
        except Exception:
            swallowed()
        if ev["type"] in ("subagent", "start", "final"):
            await _rundruf({"type": "team_live", "event": ev["type"], "agent": ev.get("agent") if ev["type"] == "subagent" else (self.profile or {}).get("name", ""),
                            "state": ev.get("state") or ev["type"], "depth": self.depth, "task": (ev.get("task") or "")[:120]})

    def _gewartet(self, sekunden: float) -> None:
        """Zeit, in der auf den Nutzer gewartet wurde, zählt nicht zur Zeitgrenze – auch nicht bei dem, der den Auftrag gab."""
        for k in ("deadline", "step_deadline"):
            if self.ctx and self.ctx.stats.get(k):
                self.ctx.stats[k] += sekunden
        if self.eltern:
            self.eltern._gewartet(sekunden)

    async def approve(self, tool: str, reason: str, args: dict | None = None) -> bool:
        start = time.time()
        try:
            ok = await erlaubnis(tool, reason, args or {}, self.emit, self.source, self.session_id, self.run_id, merkbar(tool, args or {}))
        finally:
            self._gewartet(time.time() - start)
        if ok is None:
            await self.emit({"type": "status", "text": _t("Keine Antwort auf die Rückfrage – sicherheitshalber abgelehnt.")})
        return bool(ok)

    async def ask(self, question: str, options: list | None = None, multi: bool = False, secret: dict | None = None) -> str | None:
        """Stellt dem Nutzer eine Frage und wartet auf die Antwort (None = keine Antwort)."""
        qid = uuid.uuid4().hex[:8]
        fut = asyncio.get_running_loop().create_future()
        opts = [str(o)[:80] for o in (options or [])][:8]
        QUESTIONS[qid] = {"id": qid, "question": question, "options": opts, "multi": multi, "future": fut,
                          "source": self.source, "ts": time.time(), "secret": secret, "run": self.run_id, "gespraech": self.session_id}
        from . import channels, telegram
        start, antwort = time.time(), None
        try:
            await self.emit({"type": "question", "id": qid, "question": question, "options": opts, "multi": multi, "secret": secret, "gespraech": self.session_id})
            await _rundruf({"type": "question", "id": qid, "question": question, "options": opts, "multi": multi, "source": self.source, "secret": secret, "gespraech": self.session_id})
            if self.source != "terminal" and (self.source == "telegram" or settings.get("telegram.enabled")):  # die Knöpfe dort gehen an das laufende Flexano
                nebenbei(telegram.ask_question(qid, question + ("\n\n🔐 Schick mir den Wert als Antwort – ich lege ihn sofort in den Tresor und lösche deine Nachricht." if secret else ""),
                                               opts, multi, self.source))
            antwort = await asyncio.wait_for(fut, float(settings.get("ask.timeout", 600) or 600))
            return antwort
        except asyncio.TimeoutError:
            return None
        finally:
            QUESTIONS.pop(qid, None)
            self._gewartet(time.time() - start)
            nebenbei(self.emit({"type": "question_done", "id": qid}))
            nebenbei(_rundruf({"type": "question_done", "id": qid}))
            nebenbei(channels.erledigt(qid, antwort))

    async def spawn(self, task: str, agent_name: str, parent: Ctx) -> str:
        """Einen Spezialisten aus dem Team beauftragen."""
        prof = store.agent_get(agent_name) if agent_name else None
        sub = Agent(self.emit_cb, source="subagent", profile=prof, depth=self.depth + 1, incognito=self.incognito, strength=self.strength, eltern=self,
                    regler=(prof or {}).get("regler") if (prof or {}).get("regler") is not None else self.regler)
        sid = inkognito_gespraech() if self.incognito else store.new_session(title=f"Sub-Agent: {task[:50]}", source="subagent", agent=agent_name)
        try:
            return await sub.run(task, sid)
        finally:
            INKOGNITO.pop(sid, None)
            if sub.ctx and self.ctx and sub.ctx.stats.get("veraendert"):
                self.ctx.stats["veraendert"] = True

    # ---------------- Eine Nachricht bearbeiten
    async def run(self, user_text: str, session_id: str, images: list | None = None, files: list | None = None) -> str:
        from .studio import FORCE
        merker = [(v, v.set(w)) for v, w in ((USED, []), (EFFORT, EFFORT.get()), (FAST_FAIL, FAST_FAIL.get()), (FORCE, FORCE.get()))]
        try:
            return await self._run(user_text, session_id, images, files)
        finally:
            for var, tok in merker:  # nichts davon darf in den Agenten zurückwirken, der diesen hier beauftragt hat
                var.reset(tok)

    async def _run(self, user_text: str, session_id: str, images: list | None = None, files: list | None = None) -> str:
        self.session_id = session_id
        level = self.regler if self.regler is not None else int(settings.get("regler.level", 0) or 0)
        try:
            R = roles(level, self.profile)
        except ProviderError as e:  # noch kein Modell eingerichtet: Frage und Grund bleiben im Gespräch stehen
            self.fehler = e
            self._frage_merken(session_id, user_text, not self._nachrichten(session_id))
            await self.emit({"type": "error", "text": str(e)})
            return await self._fertig(f"⚠️ {e}", session_id, {"level": level, "tools": [], "steps": [], "model": "", "helpers": []})
        if R["note"]:
            await self.emit({"type": "warn", "text": R["note"]})
        level = R["level"]
        if self.source in QUELLEN and level < 3 and not (self.profile or {}).get("model"):
            R["worker"] = sorted(R["worker"], key=lambda ref: providers.knapp(ref, .5))  # was heute schon halb verbraucht ist, gehört dem Nutzer
        weak = level < 3 and settings.get("boost.enabled", True)
        allowed = (self.profile or {}).get("tools") or None
        tools = [t for t in active_tools(allowed) if t.name not in self.ohne]
        if self.depth >= settings.get("agents.max_depth", 2):
            tools = [t for t in tools if t.name != "delegate"]
        if self.incognito:  # nichts merken, nichts lernen
            tools = [t for t in tools if t.name not in ("memory", "skill_save", "session_search")]
        ctx = self.ctx = Ctx(emit=self.emit, approve=self.approve, ask=self.ask if self.depth == 0 and self.source != "subagent" else None,
                             session_id=session_id, depth=self.depth, spawn=self.spawn, allowed=allowed, source=self.source, agent=(self.profile or {}).get("name", ""))
        ctx.stats["strength"] = self.strength
        if self.fremd:
            ctx.stats.update(tainted=self.fremd, taint_sources=[self.fremd])
        ctx.stats["live"] = self.source in ("dashboard", "terminal") and not self.depth  # die Antwort schon beim Schreiben zeigen
        minutes = float(boost_for(self.strength).get("max_task_minutes", 8) or 0)
        if self.eltern and self.eltern.ctx and self.eltern.ctx.stats.get("deadline"):
            ctx.stats["deadline"] = self.eltern.ctx.stats["deadline"]
        elif minutes:
            ctx.stats["deadline"] = time.time() + minutes * 60
        ACTIVE_RUNS[self.run_id] = {"session": session_id, "ctx": ctx, "started": time.time(), "task": user_text[:200], "activity": "startet",
                                    "eltern": self.eltern.run_id if self.eltern else "",
                                    "aio": asyncio.current_task() if self.depth == 0 and self.source in ("dashboard", "terminal") else None}
        trace: dict = {"steps": [], "level": level}
        try:
            await self.emit({"type": "start", "run_id": self.run_id, "level": level, "level_text": REGLER_TEXT[level],
                             "worker": R["worker"][:1], "session": session_id, "strength": self.strength,
                             "strength_label": STRENGTH[self.strength]["label"]})
            from . import extensions
            hinfo = {"source": self.source, "session": session_id, "depth": self.depth}
            verlauf, earlier, benutzt = self._verlauf(session_id)
            roh = user_text
            if self.depth == 0 and (images or files):  # im Gespräch stehen später deine Worte und die Anhänge – nicht der ganze Text daraus
                from .features import vorschaubilder
                self._beilagen = {"bilder": await asyncio.to_thread(vorschaubilder, images), "dateien": [{"name": str(f.get("name") or f["path"]), "kind": str(f.get("kind") or "file")} for f in files or []]}
            user_text, anhang = await self._anhaenge(user_text, images, files, R)
            if self.depth == 0:
                user_text = await extensions.hook_message(user_text, hinfo)
            self._frage_merken(session_id, user_text, not verlauf and not earlier, roh)
            anlass = self._anlass(user_text)
            try:
                answer = await self._antworten(R, user_text, verlauf, earlier, benutzt, tools, ctx, trace, weak, anlass, anhang)
                if anlass:
                    from .tools_extra import intents_fired
                    intents_fired([h["id"] for h in anlass])
            except ProviderError as e:
                self.fehler = e
                answer = f"⚠️ {e}"
                await self.emit({"type": "error", "text": str(e)})
            except Exception as e:
                self.fehler = e
                store.log(f"Agent-Fehler: {e!r}", "error")
                swallowed()
                answer = "⚠️ " + _t("Interner Fehler: {fehler}", fehler=e)
                await self.emit({"type": "error", "text": str(e)})
            if ctx.stats.get("cancel"):  # über Telegram & Co. gestoppt (im Dashboard bricht gleich die ganze Aufgabe ab)
                return self._abbruch(session_id, user_text)
        except asyncio.CancelledError:
            self._abbruch(session_id, user_text)
            raise
        finally:
            ACTIVE_RUNS.pop(self.run_id, None)
        if self.depth == 0:
            answer = await extensions.hook_answer(answer, {**hinfo, "question": user_text})
        used = USED.get() or []
        main = [u["ref"] for u in used if not u["helper"]]
        answered_by = main[-1] if main else (used[-1]["ref"] if used else "")
        await self._fertig(answer, session_id, {"level": level, "tools": ctx.stats["tools"][-50:], "steps": trace["steps"], "model": answered_by,
                                                "helpers": list(dict.fromkeys(u["ref"] for u in used if u["ref"] != answered_by))})
        if not self.incognito and not self.depth and not answer.startswith("⚠️"):
            nebenbei(lernen(R, user_text, answer, ctx, trace, self.emit))
            if earlier and memory_level() >= 2:
                nebenbei(summarize_earlier(session_id, earlier))
            if (store.session_get(session_id) or {}).get("project"):
                nebenbei(summarize_session(session_id))
        return answer

    async def _fertig(self, answer: str, session_id: str, meta: dict) -> str:
        self._schreiben(session_id, {"role": "assistant", "content": answer, "meta": meta})
        leftover = list(self.ctx.inbox) if self.ctx else []
        if self.ctx:
            self.ctx.stats["fertig"] = True  # ab hier liest niemand mehr mit, siehe nachreichen()
            self.ctx.inbox.clear()
        await self.emit({"type": "final", "text": answer, "session": session_id, "pending": leftover, "model": meta["model"], "helpers": meta["helpers"]})
        if self.incognito:  # wer das Gespräch vorher in der Datenbank angelegt hat, soll auch dort nichts zurücklassen
            store.delete_session(session_id)
        return answer

    def _abbruch(self, session_id: str, frage: str) -> str:
        """Gestoppt: Was schon zu lesen war, bleibt stehen."""
        text = self.ctx.stats["anzeige"].text.strip() if self.ctx.stats.get("anzeige") else ""
        self.abbruch_text = (text + "\n\n" if len(text) >= 40 else "") + ABGEBROCHEN
        self._frage_merken(session_id, frage, False)
        self._schreiben(session_id, {"role": "assistant", "content": self.abbruch_text, "meta": {"cancelled": True}})
        if self.incognito:
            store.delete_session(session_id)
        nebenbei(self.emit({"type": "final", "text": self.abbruch_text, "session": session_id, "cancelled": True}))
        return self.abbruch_text

    def _nachrichten(self, session_id: str) -> list[dict]:
        return INKOGNITO.get(session_id, {}).get("verlauf", []) if self.incognito else store.get_messages(session_id)

    def _schreiben(self, session_id: str, nachricht: dict) -> None:
        """Ins Gespräch schreiben. Inkognito kommt nichts davon in die Datenbank, auch nicht kurz."""
        if self.incognito:
            INKOGNITO.setdefault(session_id, {"zeit": time.time(), "verlauf": []})["verlauf"].append(nachricht)
        else:
            store.add_message(session_id, nachricht)

    def _frage_merken(self, session_id: str, text: str, neu: bool, titel: str = "") -> None:
        """Die Nachricht des Nutzers ins Gespräch schreiben (genau einmal). Ein neues Gespräch bekommt seinen Namen daraus."""
        if self._frage_da:
            return
        self._frage_da = True
        nachricht: dict = {"role": "user", "content": text}
        if self._beilagen or (titel and titel != text):
            nachricht["meta"] = {"text": titel or text, **self._beilagen}
        self._schreiben(session_id, nachricht)
        if neu and not self.incognito:
            store.rename_session(session_id, ((titel or text).strip() or text.strip()).split("\n")[0][:60] or "Gespräch")

    # ---------------- Vorbereiten
    async def _anhaenge(self, user_text: str, images: list | None, files: list | None, R: dict) -> tuple[str, bool]:
        """Anhänge (Video, Musik, Dateien) in Text und Bilder umwandeln. Bilder bekommt das Hauptmodell direkt, wenn es sehen kann, sonst beschreibt sie ein Bild-Modell.
        → (Text, war etwas angehängt?)"""
        self._imgs = None
        if files:
            from .features import prepare_attachments
            extra, more = await prepare_attachments(files, user_text, self.emit)
            if extra:
                user_text = (user_text or "Schau dir den Anhang an.") + "\n\n" + extra
            images = (images or []) + more
        if not images:
            return user_text, bool(files)
        user_text = user_text if user_text.strip() else "Was ist auf dem Bild?"
        vm = settings.get("models.vision_mode") or "automatisch"
        can_see = bool(R["worker"]) and (R["worker"][0] in _usable(settings.get("models.vision") or []) or R["level"] == 3)
        if vm == "direkt" or (vm == "automatisch" and can_see):
            self._imgs = images
            await self.emit({"type": "status", "text": _t("Gebe {n} Bild(er) direkt an {modell}", n=len(images), modell=R["worker"][0])})
            return user_text, True
        from .features import describe_images
        await self.emit({"type": "status", "text": _t("Schaue mir {n} Bild(er) an …", n=len(images))})
        desc = await describe_images(images, user_text)
        await self.emit({"type": "text", "text": "👁 " + desc[:1500]})
        return user_text + f"\n\n[Angehängte Bilder – Beschreibung durch das Bild-Modell]\n{desc}", True

    def _verlauf(self, session_id: str) -> tuple[list, list, list]:
        """→ (die letzten Nachrichten, alle davor, zuletzt benutzte Werkzeuge)"""
        out: list[dict] = []
        benutzt: list[list] = []
        for m in self._nachrichten(session_id):
            text, meta = str(m.get("content") or ""), m.get("meta") or {}
            if m["role"] not in ("user", "assistant"):
                continue
            if m["role"] == "assistant" and text.startswith(ABGEBROCHEN[:13]):  # abgebrochener Auftrag: ihn (und die Frage) nicht weiter bearbeiten
                if out and out[-1]["role"] == "user":
                    out.pop()
                continue
            if m["role"] == "assistant" and text.startswith("⚠️"):
                text = "(Diese Nachricht konnte ich wegen einer Störung nicht beantworten.)"
            if m["role"] == "assistant":
                benutzt.append(meta.get("tools") or [])
            out.append({"role": m["role"], "content": text, "alt": True})
        if out and out[-1]["role"] == "user" and self.depth == 0:  # unbeantwortete Frage (z. B. nach Absturz) nicht doppelt bearbeiten
            out.pop()
        win = MEMORY[memory_level()]["window"]
        return out[-win:], out[:-win], [t for liste in benutzt[-2:] for t in liste]

    def _anlass(self, user_text: str) -> list:
        """Wenn-dann-Merker, die durch diese Nachricht ausgelöst werden."""
        if self.depth or self.source in ("subagent", "hintergrund"):
            return []
        try:
            from .tools_extra import intents_matching
            return intents_matching(user_text)
        except Exception:
            swallowed()
            return []

    def _zusaetze(self, R: dict, user_text: str, earlier: list, session_id: str) -> list[tuple[int, str]]:
        """Abschnitte der Anweisung, die nur zu diesem Gespräch gehören (mit Rang, siehe anweisung.py)."""
        out: list[tuple[int, str]] = []
        if self.depth == 0:
            out += gedaechtnis_abschnitte(memory_level(), session_id, earlier, user_text, self.incognito)
            if R.get("worker"):
                ref = R["worker"][0]
                prov = (settings.providers().get(ref.split(":", 1)[0]) or {}).get("label", ref.split(":", 1)[0])
                out.append((3, f"## Technik (nur wenn der Nutzer fragt)\nDu bist {(self.profile or {}).get('name') or settings.get('general.name') or 'Flexano'}. Gerade denkst du mit dem KI-Modell "
                               f"„{ref.split(':', 1)[1]}“ über {prov} (Regler {R['level']}, Stärke {STRENGTH[self.strength]['label']}). Bei Ausfällen springen automatisch Ersatz-Modelle ein."))
            project = (store.session_get(session_id) or {}).get("project")
            if project:
                out.append((1, store.project_context(project, session_id)))
        if self.source in LABELS and not self.depth:
            out.append((0, f"## Kanal\nDer Nutzer schreibt dir über {LABELS[self.source]}, meist am Handy: antworte eher kurz. Dateien und Bilder bekommt er mit `show` in den Chat."))
        if self.extra_context:
            out.append((0, "## Situation\n" + self.extra_context))
        if self.voice:
            out.append((0, "## Sprechmodus\nDeine Antwort wird laut vorgelesen. Antworte wie im Gespräch: kurz (meist 1–3 Sätze), natürlich, "
                           "ohne Markdown, ohne Sternchen, ohne Tabellen, ohne Aufzählungszeichen, ohne Emojis und ohne Links. Zahlen und Uhrzeiten so, "
                           "wie man sie spricht. Kommentiere nie deine eigenen Emojis oder Formatierungen."))
        return [(r, t) for r, t in out if t]

    def _kopf(self, tools: list) -> dict:
        """Die System-Nachricht, passend zu den Werkzeugen, die dabei sind."""
        b = self._bau
        parts, fest = anweisung.abschnitte(b["text"], self.profile, b["weak"], tools, b["anlass"])
        return anweisung.nachricht([*parts, *b["zusatz"]], fest)

    def _auswahl(self, text: str, tools: list, verlauf: list, benutzt: list, premium: bool, art: str = "normal") -> werkzeugwahl.Wahl:
        """Welche Werkzeuge bekommt das Modell beschrieben?"""
        if premium or not settings.get("boost.pick_tools", True):
            return werkzeugwahl.Wahl(tools, [])
        if art == "plaudern":  # „Guten Morgen“ braucht kein Werkzeug
            return werkzeugwahl.Wahl([], [])
        frueher = [m["content"] for m in reversed(verlauf) if m["role"] == "user"][:2]
        skills = " ".join(s["body"][:3000] for s in store.skills_relevant(text, 2))
        return werkzeugwahl.waehle(tools, text, frueher, benutzt, zusatz=skills + (" show" if self.source in LABELS else ""))

    def _denktiefe(self, art: str) -> None:
        EFFORT.set(_GRUENDLICH.get(self.strength, {}).get(art, STRENGTH[self.strength]["effort"]))

    # ---------------- Welcher Weg?
    async def _antworten(self, R, user_text, verlauf, earlier, benutzt, tools, ctx, trace, weak, anlass, anhang) -> str:
        if self.depth == 0:
            quick = await self._schnellbefehl(user_text, ctx, anhang)
            if quick is not None:
                return quick
        art = umfang(user_text) if not anhang else "schwer"
        self._denktiefe(art)
        self._bau = {"text": user_text, "weak": weak, "anlass": anlass, "zusatz": self._zusaetze(R, user_text, earlier, self.session_id)}
        ctx.stats["ein_befehl"] = not verlauf_offen(verlauf) and ein_befehl(user_text) and not anlass and not self.profile
        if self.voice and self.depth == 0 and self.source == "dashboard" and (settings.get("voice.call_model") or "schnell") == "schnell":
            return await self._gespraech(R, user_text, verlauf, benutzt, tools, ctx)
        if not weak:
            return await self._direkt(R, user_text, verlauf, self._auswahl(user_text, tools, verlauf, benutzt, R["level"] == 3, art), ctx, {**boost_for(self.strength), "final_check": False}, 2)
        return await self._boosted(R, user_text, verlauf, benutzt, tools, ctx, trace, art)

    async def _schnellbefehl(self, user_text: str, ctx: Ctx, anhang: bool) -> str | None:
        """„Mach Netflix an“ & Co.: sofort, ohne auf ein KI-Modell zu warten."""
        try:
            from .studio import FORCE, directives
            FORCE.set(directives(user_text))  # „diesmal mit …“ aus dem „+“-Menü
        except Exception:
            swallowed()
        if anhang:
            return None
        try:
            from .grundlagen import tv_quick
            return await tv_quick(user_text, ctx)
        except Exception as e:
            store.log(f"Fernseher-Schnellbefehl: {e}", "warn")
            return None

    async def _gespraech(self, R, user_text, verlauf, benutzt, tools, ctx) -> str:
        """Sprechen/Anruf „Schnell“: Ein schnelles Modell antwortet sofort, Schweres läuft im Hintergrund mit dem großen."""
        if dauert_laenger(user_text):
            nebenbei(background_task(user_text, verlauf, self.session_id, self.ohne, self.fremd))
            await self.emit({"type": "status", "text": _t("Größere Aufgabe – läuft im Hintergrund mit dem großen Modell")})
            return zusage()
        FAST_FAIL.set(True)
        EFFORT.set("low")
        schnell = _usable(settings.get("voice.fast_models") or VOICE_FAST)  # große Modelle auf sehr schneller Hardware zuerst
        models = list(dict.fromkeys(schnell + (R.get("fast") or []) + (R.get("worker") or [])))
        if self.sparsam:
            models.sort(key=lambda ref: providers.knapp(ref, .5))
        self._bau["zusatz"].append((0, "Du führst gerade ein lockeres Gespräch: plaudere, erzähle Witze, beantworte Fragen, gib Tipps – du bist nicht nur zum "
                                       "Ausführen von Befehlen da. Antworte freundlich und natürlich in 1–3 Sätzen."))
        da = [t for t in tools if t.name in VOICE_TOOLS]
        wahl = self._auswahl(user_text, da, verlauf, benutzt, False).dabei if len(da) > werkzeugwahl.IMMER_ALLE else da
        s = Schleife(models, [self._kopf(wahl), *verlauf[-20:], self._frage(user_text)], [*wahl, _im_hintergrund(verlauf, self.session_id, self.ohne)], ctx,
                     boost_for("schnell").get("max_tool_rounds", 8))
        return await self._nachtraege(s, (await s.lauf())[0])

    def _frage(self, text: str) -> dict:
        return {"role": "user", "content": text, **({"images": self._imgs} if self._imgs else {})}

    # ---------------- Eine Schleife, eine Antwort (fast alles)
    async def _direkt(self, R, user_text, verlauf, wahl, ctx, b, mal: int = 1) -> str:
        s = Schleife(R["worker"], [self._kopf(wahl.dabei), *verlauf, self._frage(user_text)], wahl.dabei, ctx, int(b.get("max_tool_rounds", 15)) * mal, rest=wahl.rest)
        answer, _ = await s.lauf()
        answer = await self._nachtraege(s, answer)
        if b.get("final_check") and self._zweifel(ctx, b):
            answer = await self._nachpruefen(R, s, user_text, answer, b)
        return answer

    async def _nachtraege(self, s: Schleife, answer: str) -> str:
        """Kam während der Arbeit noch eine Nachricht? Dann gleich weiterarbeiten statt aufzuhören."""
        for _ in range(3):
            if not s.ctx.inbox or self.depth or s.ctx.stats.get("cancel"):
                break
            await self.emit({"type": "status", "text": _t("Baue deine Zusatz-Nachricht noch ein …")})
            answer, _ = await s.nochmal()
        return answer

    def _zweifel(self, ctx: Ctx, b: dict) -> bool:
        """Lohnt sich eine Endkontrolle? Jede kostet eine Anfrage – also nur bei Fehlern, vielen Schritten oder wenn der Nutzer es streng möchte."""
        if ctx.stats.get("cancel") or (ctx.stats.get("deadline") and time.time() > ctx.stats["deadline"]):
            return False
        if self.strength == "ultra" or b["checker"] == "streng":
            return ctx.stats["tool_calls"] > 0
        return ctx.stats["tool_calls"] > 0 and (ctx.stats["errors"] > 0 or ctx.stats["tool_calls"] >= 4)

    async def _nachpruefen(self, R, s: Schleife, task: str, answer: str, b: dict) -> str:
        """Endkontrolle nach einer Schleife. Bei einem Einwand arbeitet sie mit den Werkzeugen weiter."""
        problem = await self._einwand(R, task, answer, evidence_from(s.msgs))
        if not problem:
            return answer
        s.msgs.append({"role": "user", "content": f"Ein Prüfer hat deine Antwort bemängelt: {problem}\nKorrigiere das (bei Bedarf mit Werkzeugen) und gib dann die endgültige Antwort."})
        s.models, s.zweck, s.runden = R["escalate"] or (R["worker"] if R["level"] < 2 else R["planner"]), "verbessern", 6
        try:
            new, _ = await s.nochmal()
        except ProviderError:
            return answer  # Verbessern nicht möglich (z. B. Limit) – die fertige Antwort trotzdem liefern
        return answer if junk_answer(new) else new

    async def _einwand(self, R, task: str, answer: str, evidence: str) -> str:
        """Was ist an der Antwort falsch? ("" = nichts)"""
        j = await ask_json(R["checker"],
                           _checker_note() + "Prüfe die Antwort an den Nutzer. Beantwortet sie die Anfrage? Ist etwas erfunden oder "
                           "widersprüchlich zu den Belegen? Was durch die Belege gedeckt ist, gilt als richtig. Stil und Kleinigkeiten sind egal.\n"
                           'Format: {"ok": true/false, "problem": "…"}',
                           f"Anfrage: {task}\n\nBelege (Werkzeug-Ergebnisse):\n{evidence[-8000:] or '(keine Werkzeuge benutzt)'}\n\nAntwort:\n{answer[:4000]}",
                           self.emit, "endkontrolle", {"ok": True})
        if _ok(j):
            return ""
        problem = str(j.get("problem") or "nicht vollständig")
        await self.emit({"type": "check", "index": -1, "ok": False, "problem": problem[:300]})
        return problem

    # ---------------- Schlau-Booster
    async def _boosted(self, R, user_text, verlauf, benutzt, tools, ctx, trace, art) -> str:
        b = boost_for(self.strength)
        R = await self._eigene_wege(R, user_text, verlauf)
        if not b.get("triage", True):
            art = "gross"  # Einordnen ausgeschaltet: alles gründlich
        plan = b.get("plan", True) and art != "plaudern" and (art == "gross" or self.strength == "ultra") and not whole_job_tool(user_text, {t.name for t in tools})
        if plan:
            await self.emit({"type": "status", "text": _t("Größere Aufgabe – erstelle Plan")})
            if self._imgs:  # die einzelnen Schritte brauchen eine Beschreibung
                from .features import describe_images
                user_text += "\n\n[Angehängte Bilder – Beschreibung]\n" + await describe_images(self._imgs, user_text)
                self._imgs = None
            steps = await self._planen(R, user_text, verlauf, tools, b)
            if len(steps) > 1:
                return await self._nach_plan(R, user_text, verlauf, benutzt, steps, tools, ctx, trace, b)
        return await self._direkt(R, user_text, verlauf, self._auswahl(user_text, tools, verlauf, benutzt, False, art), ctx, b)

    async def _eigene_wege(self, R, user_text, verlauf) -> dict:
        """Hat der Nutzer für Programmieren, Recherche … eigene Modelle eingestellt? Nur dann muss die Art der Aufgabe bestimmt werden."""
        routes = {k: _usable(v) for k, v in (settings.get("models.routes") or {}).items() if v}
        if R["level"] >= 3 or not any(routes.values()):
            return R
        convo = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in verlauf[-4:])
        j = await ask_json(R["fast"], "Ordne die letzte Nachricht ein. category: code (Programmieren), research (Recherche/Fakten), pc (Computer bedienen/Dateien), "
                                      'creative (Texte, Ideen, Bilder), chat (Rest).\nFormat: {"category": "code|research|pc|creative|chat"}',
                           f"Verlauf:\n{convo}\n\nLetzte Nachricht:\n{user_text[:3000]}", self.emit, "einordnen", {"category": "chat"})
        cat = str(j.get("category", "chat")).lower()
        route = routes.get(cat)
        if not route:
            return R
        await self.emit({"type": "status", "text": _t("Aufgabe der Art „{art}“ – nehme dafür {modell}", art=cat, modell=route[0])})
        return {**R, "worker": route + [m for m in R["worker"] if m not in route]}

    async def _planen(self, R, user_text, verlauf, tools, b) -> list[dict]:
        convo = "\n".join(f"{m['role']}: {m['content'][:600]}" for m in verlauf[-6:])
        plan = await ask_json(R["planner"],
                              "Du planst Aufgaben für einen KI-Assistenten mit Werkzeugen. Zerlege die Aufgabe in SO WENIGE Schritte wie nötig "
                              "(meist 1–5). Jeder Schritt muss für ein kleines Modell allein machbar sein und etwas NEUES erledigen. "
                              "KEINE Schritte zum Überprüfen, Verifizieren oder Zusammenfassen – das passiert danach automatisch. "
                              "Eine Recherche zu einer Frage ist EIN Schritt. Geht die ganze Aufgabe mit EINEM Komplett-Werkzeug "
                              "(project_build = Webseite/Spiel/App/Programm bauen oder ändern, feature_build = neue Flexano-Funktion, "
                              "deep_research = gründliche Recherche), ist das EIN einziger Schritt mit der KOMPLETTEN Aufgabe – nie nach "
                              "HTML/CSS/JavaScript o. Ä. aufteilen. "
                              f"Schreibe die Schritte auf {i18n.reply_language_name()}. Verfügbare Werkzeuge: {', '.join(t.name for t in tools)}.\n"
                              'Format: {"steps": [{"goal": "was genau tun", "done_when": "woran man sieht, dass es fertig ist"}]}',
                              f"Bisheriger Verlauf:\n{convo}\n\nAufgabe:\n{user_text}", self.emit, "planen", {"steps": []})
        steps = plan.get("steps")
        return [{"goal": str(s["goal"]), "done_when": str(s.get("done_when") or "")} for s in (steps if isinstance(steps, list) else [])
                if isinstance(s, dict) and s.get("goal")][: int(b.get("max_steps_per_task", 12))]

    async def _nach_plan(self, R, user_text, verlauf, benutzt, steps, tools, ctx, trace, b) -> str:
        await self.emit({"type": "plan", "steps": steps})
        results: list[dict] = []
        for i, step in enumerate(steps):
            if ctx.stats.get("cancel") or (ctx.stats.get("deadline") and time.time() > ctx.stats["deadline"]):
                break
            if ctx.stats.get("deadline"):  # fairer Zeitanteil pro Schritt, 90 s Reserve fürs Zusammenfassen
                left = ctx.stats["deadline"] - 90 - time.time()
                ctx.stats["step_deadline"] = time.time() + max(60, left / (len(steps) - i))
            res = await self._run_step(R, user_text, verlauf, benutzt, steps, i, results, tools, ctx, b)
            results.append(res)
            trace["steps"].append({"goal": step["goal"], "ok": res["ok"], "tries": res["tries"], "model": res["model"]})
        ctx.stats.pop("step_deadline", None)
        if ctx.stats.get("cancel"):
            return ABGEBROCHEN
        # Antwort zusammenstellen
        summary = "\n\n".join(f"### Schritt {i + 1}: {steps[i]['goal']}\n{'✓' if r['ok'] else '✗'} {r['result']}" for i, r in enumerate(results))
        if len(results) < len(steps):
            summary += "\n\nNicht mehr geschafft (die Zeit war um): " + "; ".join(s["goal"] for s in steps[len(results):])
        if ctx.stats.get("steer_notes") and self.depth == 0:
            user_text += "\n\n[Nachträgliche Wünsche des Nutzers – in der Antwort berücksichtigen:]\n" + "\n".join(f"- {n}" for n in ctx.stats["steer_notes"])
        if ctx.inbox and self.depth == 0:
            extra = list(ctx.inbox)
            ctx.inbox.clear()
            await self.emit({"type": "steer", "texts": extra, "consumed": True})
            user_text += "\n\n[Während der Arbeit hat der Nutzer noch geschrieben – unbedingt mit berücksichtigen/beantworten:]\n" + "\n".join(f"- {t}" for t in extra)
        try:
            return await self._zusammenfuegen(R, verlauf, user_text, summary, ctx, b, all(r["ok"] for r in results))
        except ProviderError as e:
            await self.emit({"type": "warn", "text": str(e)[:300]})
            return f"⚠️ {e}\n\nDas habe ich bis dahin herausgefunden:\n\n{summary}"

    async def _zusammenfuegen(self, R, verlauf, user_text, summary, ctx, b, alles_ok: bool) -> str:
        kopf = self._kopf([])
        prompt = (f"Ursprüngliche Anfrage:\n{user_text}\n\nErgebnisse der Arbeitsschritte:\n{summary}\n\n"
                  "Schreibe jetzt die Antwort an den Nutzer. Nur auf Basis der Ergebnisse oben – nichts erfinden. "
                  "Wenn etwas nicht geklappt hat, sag es klar. Kurz und verständlich.")
        models = R["planner"] if R["level"] >= 2 else R["worker"]
        zeige = ctx.stats["anzeige"] = Anzeige(self.emit) if ctx.stats.get("live") else None

        async def schreiben(msgs: list, zweck: str, live=None) -> str:
            rep = await llm(models, msgs, None, self.emit, zweck, on_text=live)
            if junk_answer(rep.text):  # nochmal, diesmal ausdrücklich ohne Werkzeuge
                if live:
                    await live(None)
                rep = await llm(models, [{"role": "system", "content": "Schreibe nur Text für den Nutzer. Du hast KEINE Werkzeuge."}, msgs[-1]], None, self.emit, zweck, on_text=live)
            return rep.text if not junk_answer(rep.text) else summary

        frage = [kopf, *verlauf[-4:], {"role": "user", "content": prompt}]
        if int(b.get("council", 0) or 0) >= 2:
            answer = await self._council(R, frage, user_text, summary, int(b["council"]), zeige)
        else:
            n = max(1, int(b.get("self_consistency", 1)))
            cands = [await schreiben(frage, "antwort schreiben", zeige if n == 1 else None) for _ in range(n)]
            answer = cands[0] if n == 1 else await self._pick_best(R, user_text, cands, summary)
        if b.get("final_check") and self._zweifel(ctx, b) and (not alles_ok or ctx.stats["errors"] or b["checker"] == "streng" or self.strength == "ultra"):
            problem = await self._einwand(R, user_text, answer, summary)
            if problem:
                if zeige:
                    await zeige(None)
                try:
                    new = await schreiben([kopf, *verlauf[-4:], {"role": "user", "content": f"{prompt}\n\nDein Entwurf:\n{answer}\n\nEin Prüfer hat ihn bemängelt: {problem}\nSchreibe die verbesserte Antwort."}],
                                          "verbessern", zeige)
                    answer = new if new != summary else answer
                except ProviderError:
                    swallowed()
        return answer

    def _verdacht(self, step: dict, result: str, tools_used: list, fehler: bool, b: dict) -> bool:
        """Muss ein Prüfer auf diesen Schritt schauen? Jede Prüfung kostet eine Anfrage – also nur, wenn etwas komisch ist oder der Nutzer es streng möchte."""
        if self.strength == "ultra" or b["checker"] == "streng":
            return True
        return fehler or junk_answer(result) or werkzeugwahl.gibt_auf(result) or (not tools_used and werkzeugwahl.ist_auftrag(step["goal"]))

    async def _run_step(self, R, task, verlauf, benutzt, steps, i, prev, tools, ctx, b) -> dict:
        step = steps[i]
        plan_txt = "\n".join(f"{'✓' if j < i else ('→' if j == i else ' ')} {j + 1}. {s['goal']}" for j, s in enumerate(steps))
        prev_txt = "\n".join(f"Schritt {j + 1}: {r['result'][:1500]}" for j, r in enumerate(prev)) or "(noch keine)"
        await self.emit({"type": "step", "index": i, "goal": step["goal"], "state": "start"})
        notes = ctx.stats.get("steer_notes") or []
        if notes:
            task = task + "\n\nNachträgliche Wünsche des Nutzers (unbedingt mit einbauen):\n" + "\n".join(f"- {n}" for n in notes)
        user = (f"Gesamtaufgabe: {task}\n\nPlan:\n{plan_txt}\n\nErgebnisse bisher:\n{prev_txt}\n\n"
                f"Erledige JETZT NUR Schritt {i + 1}: {step['goal']}\nFertig, wenn: {step.get('done_when', '')}\n"
                "Benutze die Werkzeuge. Am Ende: schreibe kurz das konkrete Ergebnis dieses Schritts (Fakten, Pfade, Zahlen).")
        wahl = self._auswahl(step["goal"], tools, [{"role": "user", "content": task}], benutzt, False)
        s = Schleife(R["worker"], [self._kopf(wahl.dabei), {"role": "user", "content": user}], wahl.dabei, ctx, int(b.get("max_tool_rounds", 15)), "schritt", wahl.rest)
        tries, ok, result, problem = 0, True, "", ""
        max_tries = 1 + int(b.get("max_step_retries", 2))
        while True:
            tries += 1
            calls, errors = ctx.stats["tool_calls"], ctx.stats["errors"]
            result, _ = await s.lauf()
            used = ctx.stats["tools"][calls:]
            if ctx.stats.get("cancel") or not b.get("verify_steps", True) or not self._verdacht(step, result, used, ctx.stats["errors"] > errors, b):
                ok = not ctx.stats.get("cancel") and not junk_answer(result)
                break
            tool_log = "\n".join(f"- {m['name']}: {str(m['content'])[:400]}" for m in s.msgs if m["role"] == "tool")[-4000:]
            j = await ask_json(R["checker"],
                               _checker_note() + (CHECKER.get(b["checker"]) or CHECKER["normal"]) + "\n"
                               'Format: {"ok": true/false, "problem": "was fehlt/falsch ist", "hint": "konkreter Tipp, wie es geht"}',
                               f"Schritt: {step['goal']}\nFertig, wenn: {step.get('done_when', '')}\n\nBenutzte Werkzeuge: {used}\n"
                               f"Werkzeug-Ergebnisse:\n{tool_log}\n\nErgebnis des Assistenten:\n{result[:3000]}",
                               self.emit, "prüfen", {"ok": True})
            ok, problem = _ok(j), str(j.get("problem") or "")
            await self.emit({"type": "check", "index": i, "ok": ok, "problem": problem[:300], "try": tries})
            if ok or time.time() > min(ctx.stats.get("deadline") or float("inf"), ctx.stats.get("step_deadline") or float("inf")):
                break
            if tries >= max_tries:
                if not R["escalate"] or s.models is R["escalate"]:
                    break
                s.models = R["escalate"]
                await self.emit({"type": "status", "text": _t("Schritt {n} klappt mit dem Standard-Modell nicht – Premium-Modell hilft", n=i + 1)})
            s.msgs.append({"role": "user", "content": f"Prüfer: Noch nicht erledigt. Problem: {problem}\nTipp: {j.get('hint', '')}\nKorrigiere das jetzt mit den Werkzeugen."})
        await self.emit({"type": "step", "index": i, "goal": step["goal"], "state": "done", "ok": ok, "result": result[:600]})
        mode = settings.get("chat.progress", "normal")
        if mode != "aus" and self.depth == 0:
            head = f"{'✓' if ok else '⚠️'} Schritt {i + 1} von {len(steps)}{' erledigt' if ok else ' nur teilweise geschafft'}: {step['goal']}"
            await self.emit({"type": "progress", "index": i, "total": len(steps), "ok": ok,
                             "text": head if mode == "kurz" else head + (f"\n{_short(result)}" if _short(result) else "")})
        return {"result": result, "ok": ok, "tries": tries, "model": s.models[0] if s.models else "", "problem": problem}

    async def _council(self, R, frage: list, task: str, evidence: str, n: int, zeige) -> str:
        """Rat der Modelle: verschiedene Modelle antworten parallel, ein Richter vereint das Beste."""
        pool: list[str] = []
        for key in ("free_main", "free_checker", "free_fast"):
            for ref in _usable(settings.get(f"models.{key}")):
                if ref.split(":", 1)[1].split(":")[0] not in [p.split(":", 1)[1].split(":")[0] for p in pool] and not providers.pause(ref):
                    pool.append(ref)
        pool = pool[:n] or R["worker"][:1]
        await self.emit({"type": "status", "text": _t("Rat der Modelle: {n} Modelle antworten gleichzeitig", n=len(pool))})

        async def ask(ref: str) -> str:
            try:
                return (await llm([ref], frage, None, self.emit, "rat")).text
            except ProviderError:
                return ""
        answers = [t for t in await asyncio.gather(*(ask(r) for r in pool)) if t.strip() and not junk_answer(t)]
        if not answers:  # keiner hat geantwortet: ganz normal schreiben lassen
            return (await llm(R["worker"], frage, None, self.emit, "antwort schreiben", on_text=zeige)).text
        if len(answers) == 1:
            return answers[0]
        listing = "\n\n".join(f"### Antwort von Modell {i + 1}\n{t}" for i, t in enumerate(answers))
        judge = R["planner"] if R["level"] >= 2 else (R["checker"] or R["worker"])
        rep = await llm(judge, [frage[0], {"role": "user", "content": f"Anfrage: {task}\n\nBelege:\n{evidence[:6000]}\n\nMehrere Modelle haben geantwortet:\n{listing}\n\n"
                                           "Schreibe daraus die BESTE endgültige Antwort an den Nutzer: übernimm, was richtig und durch die "
                                           "Belege gedeckt ist, lass Widersprüchliches/Erfundenes weg. Nur die Antwort, ohne Kommentar zu den Modellen."}],
                        None, self.emit, "richter", on_text=zeige)
        return rep.text if not junk_answer(rep.text) else max(answers, key=len)

    async def _pick_best(self, R, task: str, cands: list, evidence: str) -> str:
        listing = "\n\n".join(f"### Antwort {i + 1}\n{c}" for i, c in enumerate(cands))
        j = await ask_json(R["checker"], 'Wähle die beste Antwort: korrekt, vollständig, belegt durch die Ergebnisse, verständlich. Format: {"best": Nummer}',
                           f"Anfrage: {task}\n\nErgebnisse:\n{evidence[:6000]}\n\n{listing}", self.emit, "beste wählen", {"best": 1})
        try:
            return cands[max(0, min(len(cands) - 1, int(j.get("best", 1)) - 1))]
        except (TypeError, ValueError):
            return cands[0]


def verlauf_offen(verlauf: list) -> bool:
    """Endete die letzte Antwort mit einer Frage an den Nutzer? Dann ist „mach das“ kein eigener kurzer Befehl."""
    return bool(verlauf) and verlauf[-1]["role"] == "assistant" and verlauf[-1]["content"].rstrip().endswith("?")


# ------------------------------------------------------------------ Antworten auf Rückfragen
def resolve_question(qid: str, answer: str, from_vault: bool = False) -> bool:
    q = QUESTIONS.get(qid)
    if not q or q["future"].done():
        return False
    a = str(answer or "").strip()
    if q.get("secret") and a and not from_vault:  # Geheimnis nie im Klartext an die KI: erst in den Tresor
        from . import vault
        sec = q["secret"]
        vault.put(sec.get("name") or "Geheimnis", a, sec.get("kind") or "passwort", sec.get("why") or "")
        a = "Gespeichert als {{tresor:" + (sec.get("name") or "Geheimnis") + "}}"
    # Nummern („2“ oder „1,3“) in Antwort-Texte übersetzen
    if q["options"] and a and all(x.strip().isdigit() for x in a.split(",")):
        idx = [int(x) - 1 for x in a.split(",")]
        if all(0 <= i < len(q["options"]) for i in idx):
            a = ", ".join(q["options"][i] for i in idx)
    q["future"].set_result(a)
    return True


def latest_question(source: str = "") -> dict | None:
    qs = [q for q in QUESTIONS.values() if not source or q["source"] == source]
    return max(qs, key=lambda q: q["ts"]) if qs else None


# ------------------------------------------------------------------ Erlaubnisse
def _programme(command: str) -> list[str]:
    """Programme eines Befehls, für die „Immer erlauben“ gelten darf."""
    from . import schutz
    out = []
    for part in schutz.split_commands(command or ""):
        try:
            first = schutz.program(schutz.words(part)[0])
        except (ValueError, IndexError):
            continue
        if first and first not in out and first not in schutz.NEVER_REMEMBER:
            out.append(first)
    return out


async def erlaubnis(tool: str, reason: str, args: dict, emit, source: str, session: str = "", run: str = "", immer: str = "") -> bool | None:
    """Fragt den Nutzer um Erlaubnis – als Karte im Dashboard und (wenn eingerichtet) in Telegram. None = keine Antwort."""
    from . import channels, telegram
    aid = uuid.uuid4().hex[:8]
    fut = asyncio.get_running_loop().create_future()
    APPROVALS[aid] = {"id": aid, "tool": tool, "reason": reason, "args": args, "future": fut, "source": source, "ts": time.time(),
                      "session": session, "gespraech": session, "run": run, "always": immer}
    ok = None
    try:
        await emit({"type": "approval", "id": aid, "tool": tool, "reason": reason, "always": immer, "gespraech": session})
        if source != "terminal" and (source == "telegram" or settings.get("telegram.enabled")):
            nebenbei(telegram.ask_approval(aid, tool, reason, immer, source))
        ok = await asyncio.wait_for(fut, settings.get("tools.approval_timeout", 300))
        return ok
    except asyncio.TimeoutError:
        return None
    finally:
        APPROVALS.pop(aid, None)
        nebenbei(emit({"type": "approval_done", "id": aid}))
        nebenbei(_rundruf({"type": "approval_done", "id": aid}))  # auch auf den anderen Geräten verschwinden lassen
        nebenbei(channels.erledigt(aid, ok))


def merkbar(tool: str, args: dict) -> str:
    """Was bewirkt „Immer erlauben“ hier? „immer“ · „gespraech“ (zu mächtig, gilt nur in diesem Gespräch) · "" (geht nicht)"""
    if tool == "shell":
        return "immer" if _programme(args.get("command", "")) else ""
    if tool == "browser" and args.get("kaufen"):  # Geld ausgeben und Dateien hergeben: jedes Mal fragen
        return ""
    return "gespraech" if nur_im_gespraech(tool, args) else "immer"


def resolve_approval(aid: str, ok: bool, always: bool = False) -> bool:
    a = APPROVALS.get(aid)
    if not a or a["future"].done():
        return False
    if ok and always:
        remember_allowed(a["tool"], a.get("args") or {}, a.get("session") or "")
    a["future"].set_result(ok)
    return True


def remember_allowed(tool: str, args: dict, session: str = ""):
    """'Immer erlauben': bei Befehlen die Programmnamen merken, sonst das Werkzeug – hat es Aktionen, nur diese eine."""
    if tool == "shell":
        allow = list(settings.get("tools.auto_allow") or [])
        settings.set("tools.auto_allow", allow + [p for p in _programme(args.get("command", "")) if p not in allow])
    elif nur_im_gespraech(tool, args):
        GESPRAECH_OK.add((session, immer_schluessel(tool, args)))
        store.log(f"In diesem Gespräch erlaubt: {immer_schluessel(tool, args)}")
        return
    else:
        al = list(settings.get("tools.always_tools") or [])
        key = immer_schluessel(tool, args)
        if key not in al:
            settings.set("tools.always_tools", [*al, key])
    store.log(f"Immer erlaubt: {immer_schluessel(tool, args)} {str(args.get('command') or '')[:80]}")


def inkognito_gespraech(sid: str | None = None) -> str:
    """Ein Inkognito-Gespräch weiterführen oder ein neues beginnen. Nach zwei Stunden ohne Nachricht ist es weg."""
    jetzt = time.time()
    for k in [k for k, v in INKOGNITO.items() if jetzt - v["zeit"] > 7200]:
        del INKOGNITO[k]
    if not sid or sid not in INKOGNITO:
        sid = "inkognito-" + uuid.uuid4().hex[:12]
        INKOGNITO[sid] = {"zeit": jetzt, "verlauf": []}
    INKOGNITO[sid]["zeit"] = jetzt
    return sid


def nachreichen(session_id: str, text: str) -> Ctx | None:
    """Eine Nachricht in den laufenden Auftrag dieses Gesprächs geben. None: Es läuft keiner (mehr), der sie noch liest."""
    for r in sorted(ACTIVE_RUNS.values(), key=lambda r: -r.get("started", 0)):  # immer der neueste Durchgang
        ctx = r.get("ctx")
        if session_id and r.get("session") == session_id and ctx is not None and ctx.depth == 0 and not ctx.stats.get("fertig") and not ctx.stats.get("cancel"):
            ctx.inbox.append(text)
            return ctx
    return None


def cancel(run_id: str | None = None, session_id: str | None = None, hard: bool = True):
    """Eine laufende Aufgabe stoppen – samt allem, was sie an Sub-Agenten abgegeben hat."""
    ziel = {rid for rid, r in ACTIVE_RUNS.items() if rid == run_id or (session_id and r["session"] == session_id)}
    while neu := {rid for rid, r in ACTIVE_RUNS.items() if r.get("eltern") in ziel} - ziel:
        ziel |= neu
    for rid in ziel:
        r = ACTIVE_RUNS[rid]
        r["ctx"].stats["cancel"] = True
        for a in [a for a in APPROVALS.values() if a.get("run") == rid]:  # wartet sie gerade auf eine Antwort? Die kommt nicht mehr
            resolve_approval(a["id"], False)
        for q in [q for q in QUESTIONS.values() if q.get("run") == rid and not q["future"].done()]:
            q["future"].set_result(None)
        t = r.get("aio")
        if hard and t and not t.done():
            t.cancel()  # sofort beenden – auch mitten in einer KI-Antwort
