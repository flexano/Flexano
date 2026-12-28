"""Die Werkzeug-Schleife: Modell fragen → Werkzeuge ausführen → Ergebnisse zurückgeben, bis eine Antwort steht.

  - Die Antwort erscheint schon beim Schreiben (`Anzeige`).
  - Fehlt ein Werkzeug, holt sich das Modell mit `more_tools` weitere dazu (werkzeugwahl.py).
  - Was nur nachsieht, läuft gleichzeitig. Was etwas verändert, läuft der Reihe nach – und nicht weiter, wenn der Nutzer Nein sagt.
  - Abgeschnittene Antworten werden zu Ende geschrieben, abgeschnittene Aufrufe nie ausgeführt.
  - Dreht sich das Modell im Kreis, wird es darauf hingewiesen.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from . import extras, i18n, kontext, providers, werkzeugwahl
from .config import settings
from .i18n import t as _t
from .kontext import MEHR
from .modelle import _is_free_ref, _strip_json_blocks, helfer, junk_answer, llm
from .providers import ProviderError, Reply
from .tools import Ctx, active_tools, run_tool, sieht_nur_nach

ABGEBROCHEN = "Abgebrochen."
INTERN = "intern"  # Gruppe für Werkzeuge, die es nur in dieser einen Schleife gibt (stehen in keiner Liste)


class Anzeige:
    """Zeigt die Antwort schon beim Schreiben. Kommt dann doch ein Werkzeug-Aufruf, wird das Gezeigte wieder zurückgenommen."""
    TAKT = .05  # höchstens 20 Stücke pro Sekunde, sonst hat die Oberfläche mehr zu tun als nötig

    def __init__(self, emit):
        self.emit, self.text, self._neu, self._fest, self._zuletzt = emit, "", "", "", 0.0

    async def __call__(self, stueck: str | None) -> None:
        if stueck is None:
            return await self.zurueck()
        self.text += stueck
        self._neu += stueck
        if time.monotonic() - self._zuletzt >= self.TAKT:
            await self._raus()

    async def _raus(self) -> None:
        neu, self._neu, self._zuletzt = self._neu, "", time.monotonic()
        if neu:
            await self.emit({"type": "delta", "text": neu})

    def behalten(self) -> None:
        """Bis hierhin stimmt es: Der Rest der Antwort kommt noch."""
        self._fest = self.text

    async def zurueck(self) -> None:
        """Was seit dem letzten `behalten` kam, war doch nicht die Antwort."""
        schon_da = len(self.text) - len(self._neu) > len(self._fest)
        self.text, self._neu = self._fest, ""
        if schon_da:
            await self.emit({"type": "delta", "reset": True, "text": self._fest})


def frist(ctx: Ctx) -> float:
    """Bis wann muss es fertig sein? (Zeitgrenze der Aufgabe und des einzelnen Schritts)"""
    return min(x for x in (ctx.stats.get("deadline"), ctx.stats.get("step_deadline"), float("inf")) if x)


def evidence_from(msgs: list) -> str:
    """Alles, was Werkzeuge in dieser Aufgabe geliefert haben."""
    return "\n".join(f"[{m.get('name')}] {str(m.get('content'))[:1500]}" for m in msgs if m.get("role") == "tool")


async def tool_loop(models: list, messages: list, tools: list, ctx: Ctx, max_rounds: int, purpose: str = "arbeiten", rest: list | None = None) -> tuple[str, list]:
    """→ (Antwort, alle Nachrichten). `rest`: Werkzeuge, die es auch gibt, die dem Modell aber nicht beschrieben werden."""
    return await Schleife(models, messages, tools, ctx, max_rounds, purpose, rest).lauf()


class Schleife:
    def __init__(self, models: list, messages: list, tools: list, ctx: Ctx, runden: int, zweck: str = "arbeiten", rest: list | None = None):
        self.models, self.msgs, self.ctx, self.runden, self.zweck = models, messages, ctx, runden, zweck
        self.tools, self.rest = list(tools or []), list(rest or [])
        self.zeige = None
        if ctx.stats.get("live") and not ctx.depth and zweck != "schritt":  # Zwischenschritte sind nicht die Antwort
            self.zeige = ctx.stats["anzeige"] = Anzeige(ctx.emit)
        self.schon: dict[str, tuple[int, bool]] = {}  # derselbe Aufruf: wie oft, zuletzt ein Fehler?
        self.ermahnt = self.nachgehakt = False
        self.anfang = ""       # erster Teil einer Antwort, die zu lang für ein Mal war
        self.fortgesetzt = 0

    # ---------------- Ablauf
    async def nochmal(self) -> tuple[str, list]:
        """Weiterarbeiten, obwohl schon eine Antwort dastand (Zuruf des Nutzers, Einwand der Endkontrolle): Die neue ersetzt sie."""
        if self.zeige:
            self.zeige._fest = ""
            await self.zeige.zurueck()
        self.anfang, self.fortgesetzt = "", 0
        return await self.lauf()

    async def lauf(self) -> tuple[str, list]:
        ctx = self.ctx
        zeit_um = False
        for _ in range(self.runden):
            if ctx.stats.get("cancel"):
                return ABGEBROCHEN, self.msgs
            if time.time() > frist(ctx):
                await ctx.emit({"type": "warn", "text": _t("Die Zeit für diesen Teil ist um – ich fasse zusammen, was ich habe.")})
                zeit_um = True
                break
            await self._post()
            await self._verdichten()
            rep = await llm(self.models, self.msgs, self._angebot(), ctx.emit, self.zweck, on_text=self.zeige, alle=self.rest)
            if rep.thinking:
                await ctx.emit({"type": "thinking", "text": rep.thinking[:3000]})
            antwort = await (self._werkzeuge(rep) if rep.tool_calls else self._antwort(rep))
            if antwort is not None:
                return antwort, self.msgs
        return await self._schluss(zeit_um), self.msgs

    def _angebot(self) -> list:
        return [*self.tools, werkzeugwahl.mehr_tool(self.rest)] if self.rest else self.tools

    async def _post(self) -> None:
        """Hat der Nutzer während der Arbeit etwas geschrieben?"""
        ctx = self.ctx
        if not ctx.inbox or ctx.depth:
            return
        extra = list(ctx.inbox)
        ctx.inbox.clear()
        self.msgs.append({"role": "user", "content": "[Nachricht des Nutzers, während du arbeitest – berücksichtige sie ab jetzt:]\n" + "\n".join(extra)})
        ctx.stats.setdefault("steer_notes", []).extend(extra)
        await ctx.emit({"type": "steer", "texts": extra, "consumed": True})

    async def _verdichten(self) -> None:
        async def zusammenfassen(text: str) -> str:
            try:
                rep = await llm(helfer({"worker": self.models}), [
                    {"role": "system", "content": "Fasse den bisherigen Verlauf knapp zusammen: Ziele, Ergebnisse, offene Punkte, wichtige Fakten, Zahlen und Dateien."},
                    {"role": "user", "content": text}], None, self.ctx.emit, "zusammenfassen")
                return rep.text
            except ProviderError:
                return ""
        grenze = int(settings.get("boost.context_chars", 60000) or 60000)
        if self.models and not _is_free_ref(self.models[0]):
            grenze *= 4  # bezahlte Modelle können viel mehr auf einmal lesen
        self.msgs, zusammengefasst = await kontext.verdichten(self.msgs, grenze, zusammenfassen)
        if zusammengefasst:
            await self.ctx.emit({"type": "status", "text": _t("Älterer Verlauf zusammengefasst")})

    # ---------------- Das Modell hat geantwortet
    async def _hinweis(self, antwort: str, hinweis: str) -> None:
        """Die Antwort gilt nicht: Dem Modell sagen, was stattdessen gebraucht wird."""
        if self.zeige:
            await self.zeige.zurueck()
        self.msgs += [{"role": "assistant", "content": antwort or "(leer)"}, {"role": "user", "content": hinweis}]

    async def _antwort(self, rep: Reply) -> str | None:
        text = rep.text
        if rep.cut and text.strip() and self.fortgesetzt < 2:
            self.fortgesetzt += 1
            self.anfang += text
            if self.zeige:
                self.zeige.behalten()
            self.msgs += [{"role": "assistant", "content": text},
                          {"role": "user", "content": "Deine Antwort wurde abgeschnitten, weil sie zu lang war. Schreib genau an der Stelle weiter, an der du aufgehört hast – "
                                                      "ohne Einleitung und ohne etwas zu wiederholen."}]
            return None
        if not self.anfang:
            if junk_answer(text) and not self.ermahnt and "json" not in self._auftrag().lower():
                self.ermahnt = True
                await self._hinweis(text, "Das war weder eine gültige Werkzeug-Benutzung noch eine Antwort. Benutze die Werkzeuge über die Werkzeug-Funktion – "
                                          "oder antworte jetzt in normalem Text.")
                return None
            if self.rest and not self.nachgehakt and werkzeugwahl.gibt_auf(text):
                self.nachgehakt = True
                await self._hinweis(text, f"Du hast mehr Werkzeuge, als dir gerade beschrieben sind. Sieh in der Liste von `{MEHR}` nach, hol das passende und erledige es damit. "
                                          "Passt wirklich keins, gib deine Antwort noch einmal.")
                return None
        self.msgs.append({"role": "assistant", "content": text})
        return self.anfang + text

    def _auftrag(self) -> str:
        return next((str(m.get("content") or "") for m in reversed(self.msgs) if m["role"] == "user" and not m.get("alt")), "")

    # ---------------- Das Modell will Werkzeuge benutzen
    async def _werkzeuge(self, rep: Reply) -> str | None:
        ctx = self.ctx
        if self.zeige:
            await self.zeige.zurueck()
        sichtbar = rep.text if rep.raw is not None else _strip_json_blocks(rep.text)
        if sichtbar.strip():
            await ctx.emit({"type": "text", "text": sichtbar[:2000]})
        msg = {"role": "assistant", "content": rep.text if rep.raw is not None else sichtbar, "tool_calls": rep.tool_calls}
        if rep.raw is not None:
            msg["raw"], msg["raw_model"] = rep.raw, providers.split_ref(rep.model)[1]
        self.msgs.append(msg)
        self.msgs += await self._ausfuehren(rep.tool_calls, rep.cut)
        if ctx.stats.pop("tools_changed", False):  # gerade wurde eine Extra-Funktion eingeschaltet → ihre Werkzeuge dazunehmen
            da = {t.name for t in self.tools}
            self._dazu([t for t in active_tools(ctx.allowed) if t.name not in da and extras.is_extra(t.name)])
        if ctx.stats.get("cancel"):
            return ABGEBROCHEN
        if fertig := ctx.stats.pop("antwort", None):  # ein Werkzeug hat die Antwort gleich mitgebracht
            return fertig
        if len(rep.tool_calls) == 1 and ctx.stats.get("ein_befehl") and not self.msgs[-1]["is_error"]:
            return kurz_gesagt(rep.tool_calls[0], self.msgs[-1]["content"])
        return None

    async def _ausfuehren(self, calls: list, abgeschnitten: bool) -> list[dict]:
        out: list[dict] = []
        nein = False
        i = 0
        while i < len(calls):
            j = i
            while j < len(calls) and sieht_nur_nach(calls[j]["name"], calls[j]["arguments"], self._finde(calls[j]["name"])):
                j += 1
            if j > i:  # nur nachsehen: alles auf einmal
                out += await asyncio.gather(*(self._einer(tc, abgeschnitten and tc is calls[-1]) for tc in calls[i:j]))
                i = j
                continue
            tc = calls[i]
            if self.ctx.stats.get("cancel"):
                out.append(self._ergebnis(tc, ABGEBROCHEN, True))
            elif nein:
                out.append(self._ergebnis(tc, "Nicht ausgeführt: Der Nutzer hat den Schritt davor nicht erlaubt.", True))
            else:
                self.ctx.stats.pop("abgelehnt", None)
                out.append(await self._einer(tc, abgeschnitten and tc is calls[-1]))
                nein = bool(self.ctx.stats.pop("abgelehnt", None))
            i += 1
        return out

    @staticmethod
    def _ergebnis(tc: dict, text: str, fehler: bool) -> dict:
        return {"role": "tool", "tool_call_id": tc["id"], "name": tc["name"], "content": text, "is_error": fehler}

    def _finde(self, name: str):
        return next((t for t in [*self.tools, *self.rest] if t.name == name), None)

    async def _einer(self, tc: dict, abgeschnitten: bool = False) -> dict:
        ctx, name, args = self.ctx, tc["name"], tc["arguments"]
        if name == MEHR:
            return self._ergebnis(tc, *(await self._mehr(args)))
        t = self._finde(name)
        if t in self.rest:  # gibt es, war nur nicht beschrieben: einfach machen
            self._dazu([t])
        if t and t.group == INTERN:
            return self._ergebnis(tc, str(await t.fn(args, ctx)), False)
        await ctx.emit({"type": "tool_call", "id": tc["id"], "name": name, "args": args})
        if abgeschnitten:
            res, err = ("Dieser Aufruf wurde mittendrin abgeschnitten, weil er zu lang war, und deshalb NICHT ausgeführt. Teile ihn auf – lange Dateien zum Beispiel "
                        "erst mit dem Anfang anlegen und den Rest danach anfügen."), True
        elif zu_oft := self._zu_oft(tc, t):
            res, err = zu_oft, True
        else:
            res, err = await run_tool(name, args, ctx)
            self._merken(tc, t, err)
        await ctx.emit({"type": "tool_result", "id": tc["id"], "name": name, "result": res[:3000], "error": err})
        return self._ergebnis(tc, res, err)

    # ---------------- Im Kreis?
    @staticmethod
    def _schluessel(tc: dict) -> str:
        return tc["name"] + json.dumps(tc["arguments"], sort_keys=True, ensure_ascii=False, default=str)

    def _zu_oft(self, tc: dict, t) -> str:
        n, fehler = self.schon.get(self._schluessel(tc), (0, False))
        if n >= 6 or (n >= 2 and (fehler or sieht_nur_nach(tc["name"], tc["arguments"], t))):
            return (f"Du rufst dieses Werkzeug zum {n + 1}. Mal genauso auf" + (", und es ging schon vorher nicht" if fehler else " und bekämst wieder dasselbe")
                    + ". Geh anders vor oder antworte mit dem, was du hast.")
        return ""

    def _merken(self, tc: dict, t, fehler: bool) -> None:
        k = self._schluessel(tc)
        n = self.schon.get(k, (0, False))[0] + 1
        if not fehler and not sieht_nur_nach(tc["name"], tc["arguments"], t):
            self.schon.clear()  # etwas hat sich geändert: Nochmal nachzusehen ist jetzt sinnvoll
        self.schon[k] = (n, fehler)

    # ---------------- Weitere Werkzeuge
    def _dazu(self, neu: list) -> None:
        if not neu:
            return
        self.tools += [t for t in neu if t not in self.tools]
        self.rest = [t for t in self.rest if t not in neu]
        self.msgs = kontext.ohne_original(self.msgs)  # Claude: die alten Gedanken gelten nur bei gleicher Werkzeug-Liste

    async def _mehr(self, args: dict) -> tuple[str, bool]:
        gefragt = args.get("names") or args.get("name") or args.get("tools") or args.get("tool") or []
        neu, fehlt = werkzeugwahl.laden(gefragt, self.rest)
        schon = [n for n in fehlt if self._finde(str(n))]
        fehlt = [n for n in fehlt if n not in schon]
        self._dazu(neu)
        if neu:
            await self.ctx.emit({"type": "status", "text": _t("Hole Werkzeuge dazu: {names}", names=", ".join(t.name for t in neu))})
        text = (f"Geladen: {', '.join(t.name for t in neu)}. Du kannst sie ab jetzt benutzen." if neu else "") + (f" Schon da: {', '.join(schon)}." if schon else "")
        if fehlt:
            text += f" Gibt es nicht: {', '.join(map(str, fehlt))}. Vorhanden:\n{werkzeugwahl.uebersicht(self.rest)}"
        return text.strip() or "Gib mit names an, welche Werkzeuge du brauchst.", not (neu or schon)

    # ---------------- Runden oder Zeit aufgebraucht
    async def _schluss(self, zeit_um: bool) -> str:
        self.msgs.append({"role": "user", "content": ("Die Zeit für diese Aufgabe ist um." if zeit_um else "Du hast die maximale Anzahl an Werkzeug-Runden erreicht.")
                          + " Fasse jetzt zusammen, was du erreicht hast und was fehlt."})
        rep = await llm(self.models, self.msgs, self.tools, self.ctx.emit, "abschließen", on_text=self.zeige, nur_text=True)
        text = rep.text if not junk_answer(rep.text) else "Ich konnte diesen Teil nicht abschließen. Gefunden habe ich:\n" + evidence_from(self.msgs)[-2500:]
        self.msgs.append({"role": "assistant", "content": text})
        return self.anfang + text


# ------------------------------------------------------------------ „Mach lauter“ – dafür muss niemand zweimal nachdenken
_KURZ = re.compile(r"^\W*(?:(?:hey|hallo|bitte|flexano|kannst du|könntest du|mach|mal|mir)\W+)*(.*)$", re.I | re.S)


def ein_befehl(text: str) -> bool:
    """Ist das nur ein einziger kurzer Befehl? Dann reicht als Antwort, was das Werkzeug meldet."""
    t = (text or "").strip()
    return len(t) <= 70 and "?" not in t and not re.search(r"\b(?:und|dann|danach|außerdem|aber|falls|wenn|warum|sag|erklär|and|then|if)\b|[,;:\n]", _KURZ.sub(r"\1", t), re.I)


def kurz_gesagt(tc: dict, res: str) -> str | None:
    """Der eine Satz für den Nutzer – oder None, wenn das Modell die Antwort schreiben soll."""
    if i18n.reply_language_name() != "Deutsch" or len(res) > 160 or "\n" in res.strip():
        return None
    a = tc["arguments"]
    act, v = str(a.get("action") or "").lower(), str(a.get("value") or "").strip().lower()
    if tc["name"] in ("pc", "desktop") and act == "volume" and (m := re.match(r"Lautstärke jetzt: (\d+) %( \(stumm\))?$", res)):
        return "Der Ton ist jetzt stumm." if m.group(2) else f"Die Lautstärke ist jetzt bei {m.group(1)} %."
    if tc["name"] == "pc" and act == "brightness" and (m := re.match(r"Helligkeit: (\d+) %$", res)):
        return f"Die Helligkeit ist jetzt bei {m.group(1)} %."
    if tc["name"] == "pc" and act == "lock" and "gesperrt" in res:
        return "Der Bildschirm ist gesperrt."
    if tc["name"] == "pc" and act == "media" and res.startswith("Medien-Taste"):
        return {"next": "Nächster Titel.", "prev": "Voriger Titel.", "stop": "Gestoppt."}.get(v, "Erledigt.")
    if tc["name"] == "pc" and act in ("focus", "close_window", "maximize", "minimize") and res == "Erledigt.":
        return "Erledigt."
    if tc["name"] == "open_with" and act == "start" and (m := re.match(r"Geöffnet mit ([^:]+)$", res)):
        return f"{m.group(1)} ist offen."
    return None
