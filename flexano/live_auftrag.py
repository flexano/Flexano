"""Live-Steuerung: Was keinen Bildschirm braucht, erledigt Flexanos Assistent – wie im Chat.

„Erinner mich morgen um acht an den Müll“, „Wie wird das Wetter?“, „Setz Milch auf die Liste“: Der Kopf (live_kopf.py) gibt so etwas als Auftrag weiter.
· Maus, Tastatur, Fenster und Programme bekommt der Assistent hier nicht. Die bedient nur die Live-Steuerung, mit ihren eigenen Schutzregeln.
· Will er etwas tun, das eine Erlaubnis braucht, steht die Frage auf der Live-Seite. Dafür zählt nur der Knopf, nie ein gesprochenes „Ja“.
· Steht im Auftrag etwas vom Bildschirm, gilt er als fremder Text: Dann fragt der Assistent vor allem Heiklen nach."""
from __future__ import annotations

import asyncio
import time

from . import store
from .agent import Agent
from .i18n import t as _t
from .live import MEMORY, Halt

OHNE = frozenset({"pc", "desktop", "live_control", "open_with", "show", "browser", "shell", "python"})
GEDULD = 3.0      # so lange (Sekunden) wartet der Nutzer, ohne dass er etwas hört
HOECHSTENS = 240  # was länger dauert, gibt der Assistent selbst in den Hintergrund


class Helfer(Agent):
    """Der Assistent im Auftrag der Live-Steuerung: Rückfragen und Erlaubnisse laufen über sie."""

    def __init__(self, live, foreign: bool = False):
        super().__init__(self._ereignis, source="dashboard", voice=True)
        self.live, self.ohne, self.sparsam = live, OHNE, True
        self.fremd = "Bildschirm" if foreign else ""

    async def _ereignis(self, ev: dict) -> None:
        pass

    async def approve(self, tool: str, reason: str, args: dict | None = None) -> bool:
        lv, start = self.live, time.time()
        if reason in lv.refused:
            return False
        try:
            return await lv._allow(reason, tool, None, same_window=False)
        except Halt:
            if lv.state == "aus":
                raise asyncio.CancelledError from None
            return False
        finally:
            self._gewartet(time.time() - start)

    async def ask(self, question: str, options: list | None = None, multi: bool = False, secret: dict | None = None) -> str | None:
        if secret:  # Passwörter gehören nicht ins Mikrofon
            return None
        lv, start, turn = self.live, time.time(), self.live.turn
        lv.thinking = None  # seine Antwort soll diesen Auftrag nicht abbrechen
        try:
            await lv._ask_user(question + (" " + _t("Zur Auswahl: {namen}.", namen=", ".join(map(str, options))) if options else ""))
        finally:
            lv.thinking = lv.helper
            self._gewartet(time.time() - start)
        if lv.state == "aus":
            raise asyncio.CancelledError
        if lv.state != "laeuft" or lv.turn == turn:
            return None
        lv.fresh = False
        return lv.said[-1]


async def erledigen(lv, text: str, foreign: bool = False) -> tuple[bool, str, bool]:
    """→ (hat es geklappt?, was der Assistent sagt, hat er dafür Fremdes gelesen, z. B. eine Webseite?). Redet der Nutzer dazwischen, bricht der Auftrag ab.
    foreign: Im Auftrag steht etwas, das der Nutzer nicht selbst gesagt hat."""
    if not (lv.chat and time.time() - lv.chatted < MEMORY and store.session_get(lv.chat)):
        lv.chat = store.new_session(source="live")
    ag = Helfer(lv, foreign)
    lv.desk.expected = None  # der Nutzer darf die Maus solange selbst benutzen
    lv.helper = lv.thinking = asyncio.create_task(ag.run(text, lv.chat))
    try:
        done, _ = await asyncio.wait({lv.helper}, timeout=GEDULD)
        if not done and lv.state == "laeuft":
            await lv.note("flexano", _t("Einen Moment, ich kümmere mich darum."))
        answer = str(await lv._answer(lv.helper, HOECHSTENS) or "").strip()
    except asyncio.TimeoutError:
        return False, _t("Das hat zu lange gedauert."), False
    except asyncio.CancelledError:
        if ag.ctx and ag.ctx.stats.get("veraendert"):  # nicht nochmal von vorn, sonst gibt es die Erinnerung doppelt
            lv.rest = lv.rest[1:]
            await lv.note("flexano", _t("Damit hatte ich schon angefangen: {was}", was=text[:200]))
        raise
    finally:
        lv.helper = lv.thinking = None
        lv.chatted = time.time()
    read = bool(ag.ctx and ag.ctx.stats.get("tainted"))
    if ag.fehler or not answer or answer.startswith("⚠️"):
        return False, answer.removeprefix("⚠️").strip() or _t("Darauf habe ich keine Antwort bekommen."), read
    return True, answer, read
