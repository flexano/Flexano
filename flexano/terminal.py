"""Flexano im Terminal: `flexano chat` (Gespräch mit Rückfragen) und `flexano ask` (eine Frage, auch für Skripte und Pipes).

Flexano arbeitet in einem eigenen Faden, die Eingabe bleibt im Haupt-Faden: So stoppt Strg+C nur die laufende Antwort,
und was nebenbei gelernt wird, läuft weiter, während du tippst.
"""
from __future__ import annotations

import asyncio
import queue
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from . import ablage, fehler, i18n, store
from .cli import B, C, D, WARN, X
from .config import settings
from .i18n import t as _t

HILFE = (("/neu", "neues Gespräch anfangen"), ("/gespraeche", "die letzten Gespräche zeigen"), ("/weiter 3", "Gespräch Nummer 3 weiterführen"),
         ("/datei PFAD", "Datei oder Bild mitschicken"), ("/staerke NAME", "wie gründlich: schnell, medium, stark, ultra"),
         ("/regler 0-3", "0 = nur Standard-Modelle … 3 = nur Premium"), ("/exit", "beenden"))
JA = ("j", "ja", "y", "yes")


class Schreiber:
    """Schreibt eine Markdown-Antwort lesbar ins Terminal, während sie entsteht."""

    def __init__(self, aus=None, farbig: bool = True):
        self.aus, self.farbig = aus or sys.stdout, farbig
        self.text = self._puffer = ""
        self._code = False
        self._mitten = False  # steht der Zeiger mitten in einer Zeile?

    def _inline(self, z: str) -> str:
        if not self.farbig:
            return z
        z = re.sub(r"`([^`]+)`", lambda m: f"{C}{m[1]}{X}", z)
        z = re.sub(r"\*\*(.+?)\*\*", lambda m: f"{B}{m[1]}{X}", z)
        return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", lambda m: m[1] if m[1] == m[2] else f"{m[1]} {D}({m[2]}){X}", z)

    def _raus(self, z: str, ende: bool) -> None:
        if not self._mitten:
            if z.lstrip().startswith("```"):
                self._code = not self._code
                self.aus.write((D + z + X if self.farbig else z) + "\n")
                return
            if not self._code and self.farbig:
                if m := re.match(r"#{1,6}\s+(.*)", z):
                    z = f"{B}{m[1].replace('**', '')}{X}"
                z = re.sub(r"^(\s*)[-*]\s+", r"\1• ", z)
        self.aus.write((C + z + X if self.farbig else z) if self._code else self._inline(z))
        self._mitten = not ende
        if ende:
            self.aus.write("\n")

    def dazu(self, text: str) -> None:
        self.text += text
        self._puffer += text
        while "\n" in self._puffer:
            zeile, self._puffer = self._puffer.split("\n", 1)
            self._raus(zeile, True)
        if len(self._puffer) > 40 and not self._code and self._puffer.lstrip()[:1] not in ("#", "|", "`"):  # lange Absätze schon zeigen
            teil = self._puffer[:self._puffer.rfind(" ") + 1]
            if teil.strip() and teil.count("**") % 2 == 0 and teil.count("`") % 2 == 0 and teil.count("[") == teil.count("]"):
                self._puffer = self._puffer[len(teil):]
                self._raus(teil, False)
        self.aus.flush()

    def fertig(self) -> None:
        if self._puffer or self._mitten:
            rest, self._puffer = self._puffer, ""
            self._raus(rest, True)
        self._code = False
        self.aus.flush()


class Chat:
    """Ein Gespräch im Terminal. `einmal`: nur eine Frage, die Antwort (und sonst nichts) kommt in die normale Ausgabe."""

    def __init__(self, einmal: bool = False):
        from .tools import alle_laden
        alle_laden()
        self.einmal = einmal
        self.sid = store.new_session(source="terminal")
        self.regler: int | None = None
        self.staerke: str | None = None
        self.dateien: list[dict] = []
        self.fragbar = bool(sys.stdin and sys.stdin.isatty() and self.neben.isatty())  # sitzt da jemand, der antworten kann?
        self.farbig = bool(X) and self.neben.isatty()
        self._status = False
        self.liste: list[dict] = []
        self.post: queue.Queue = queue.Queue()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="Flexano", daemon=True).start()
        self._lauf(self._erweiterungen())

    @property
    def neben(self):
        """Wohin alles außer der Antwort geht."""
        return sys.stderr if self.einmal else sys.stdout

    # ---------------- Faden & Ausgabe
    def _lauf(self, coro, zeit: float | None = None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(zeit)

    async def _erweiterungen(self) -> None:
        from . import extensions
        try:
            await extensions.load_all(hintergrund=False)  # nur ihre Werkzeuge: Was sie dauerhaft tun, tut schon das laufende Flexano
        except Exception:
            fehler.swallowed()

    async def emit(self, ev: dict) -> None:
        self.post.put(ev)

    def zeile(self, text: str = "", leise: bool = False) -> None:
        self.ruhe()
        print(f"{D}{text}{X}" if leise and self.farbig else text, file=self.neben, flush=True)

    def status(self, text: str) -> None:
        """Kurze Zeile, die gleich wieder verschwindet: was Flexano gerade tut."""
        if self.farbig:
            breite = shutil.get_terminal_size((80, 20)).columns - 4
            self.neben.write(f"\r\033[K  {D}{' '.join(text.split())[:breite]}{X}")
            self.neben.flush()
            self._status = True

    def ruhe(self) -> None:
        if self._status:
            self.neben.write("\r\033[K")
            self.neben.flush()
            self._status = False

    def eingabe(self, frage: str) -> str:
        self.ruhe()
        if not self.einmal:
            return input(frage)
        print(frage, end="", file=self.neben, flush=True)  # die normale Ausgabe bleibt für die Antwort frei
        return input()

    # ---------------- Rückfragen
    def _erlaubnis(self, ev: dict) -> None:
        from .agent import resolve_approval
        grund = str(ev.get("reason") or ev.get("tool") or "")
        if not self.fragbar:
            self.loop.call_soon_threadsafe(resolve_approval, ev["id"], False)
            return self.zeile(f"  {WARN} " + _t("Abgelehnt (braucht Erlaubnis): {grund}", grund=grund[:300]))
        self.zeile("\n  🔐 " + grund.replace("\n", "\n     "))
        merken = {"immer": _t("i = immer erlauben"), "gespraech": _t("i = in diesem Gespräch immer erlauben")}.get(ev.get("always") or "", "")
        wahl = ", ".join(x for x in (_t("j = ja"), _t("n = nein"), merken) if x)
        a = self.eingabe(f"  {_t('Erlauben?')} [{wahl}] ").strip().lower()
        immer = bool(merken) and a in ("i", "immer", "a", "always")
        self.loop.call_soon_threadsafe(resolve_approval, ev["id"], immer or a in JA, immer)

    def _frage(self, ev: dict) -> None:
        from .agent import resolve_question
        if not self.fragbar:
            self.loop.call_soon_threadsafe(resolve_question, ev["id"], "")
            return
        opts = ev.get("options") or []
        self.zeile(f"\n  ❓ {B if self.farbig else ''}{ev.get('question', '')}{X if self.farbig else ''}")
        for i, o in enumerate(opts, 1):
            self.zeile(f"     {i}) {o}")
        if ev.get("secret"):
            import getpass
            a = getpass.getpass("  " + _t("Wert (bleibt unsichtbar, kommt in den Tresor):") + " ")
        else:
            hinweis = _t("Nummer(n) oder eigene Antwort") if opts else _t("Deine Antwort")
            a = self.eingabe(f"  {hinweis} [{_t('Enter = überspringen')}]: ")
        self.loop.call_soon_threadsafe(resolve_question, ev["id"], a)

    # ---------------- Eine Nachricht
    def _zeigen(self, ev: dict, s: Schreiber) -> None:
        art = ev["type"]
        if art == "delta" and not ev.get("depth"):
            if ev.get("reset"):  # war doch noch nicht die Antwort
                s.fertig()
                s.text = ""
                if ev.get("text"):
                    s.text = ev["text"]
                return
            if not s.text:
                self.ruhe()
                if not self.einmal:
                    s.aus.write("\n")
            s.dazu(ev.get("text") or "")
        elif art == "approval":
            s.fertig()
            self._erlaubnis(ev)
        elif art == "question":
            s.fertig()
            self._frage(ev)
        elif art == "warn" or (art == "error" and ev.get("depth")):
            self.zeile(f"  ⚠️ {ev.get('text', '')}")
        elif self.einmal or s._mitten:
            return
        elif art == "status":
            self.status(ev.get("text") or "")
        elif art == "model" and not ev.get("depth"):
            self.status(_t("denkt mit {modell} …", modell=str(ev.get("model") or "").split(":", 1)[-1]))
        elif art == "plan":
            self.zeile("  📋 " + _t("Plan:") + "".join(f"\n     {i}. {x.get('goal', '')}" for i, x in enumerate(ev.get("steps") or [], 1)), True)
        elif art == "progress":
            self.zeile("  " + str(ev.get("text") or "").split("\n")[0], True)
        elif art == "tool_call":
            args = " ".join(f"{k}={str(v)[:70]}" for k, v in (ev.get("args") or {}).items()) if isinstance(ev.get("args"), dict) else str(ev.get("args") or "")
            self.zeile(f"  {'  ' * int(ev.get('depth') or 0)}🔧 {ev.get('name')} {' '.join(args.split())[:110]}", True)
        elif art == "check" and not ev.get("ok"):
            self.zeile("  🔍 " + _t("Prüfer:") + f" {ev.get('problem', '')}", True)
        elif art == "learned":
            self.zeile("  🧠 " + _t("gelernt ({was}):", was=ev.get("what", "")) + f" {str(ev.get('text') or '')[:120]}", True)

    def antworten(self, text: str) -> bool:
        """Eine Nachricht bearbeiten und die Antwort zeigen. False = ging nicht (oder gestoppt)."""
        from .agent import Agent, cancel
        agent = Agent(self.emit, source="terminal", regler=self.regler, strength=self.staerke)
        dateien, self.dateien = self.dateien, []
        lauf = asyncio.run_coroutine_threadsafe(agent.run(text, self.sid, files=dateien or None), self.loop)
        s = Schreiber(sys.stdout, bool(X) and sys.stdout.isatty())
        start, gestoppt = time.time(), 0
        while True:
            try:
                try:
                    ev = self.post.get(timeout=.2)
                except queue.Empty:
                    if lauf.done() and self.post.empty():
                        break
                    continue
                if ev["type"] == "final" and not ev.get("depth"):
                    self._schluss(ev, s, time.time() - start)
                elif not gestoppt or ev["type"] not in ("approval", "question"):
                    self._zeigen(ev, s)
            except (KeyboardInterrupt, EOFError):
                gestoppt += 1
                if gestoppt > 1:
                    raise KeyboardInterrupt from None
                self.status(_t("Stoppe … (noch einmal Strg+C beendet Flexano im Terminal)"))
                self.loop.call_soon_threadsafe(lambda: cancel(run_id=agent.run_id))
        self.ruhe()
        try:
            lauf.result()
        except BaseException:  # abgebrochen: Der Text dazu steht schon da
            return False
        return agent.fehler is None and not gestoppt

    def _schluss(self, ev: dict, s: Schreiber, sek: float) -> None:
        """Die fertige Antwort: Was schon dasteht, nicht noch einmal schreiben."""
        ganz, da = str(ev.get("text") or ""), s.text
        self.ruhe()
        if da.strip() and ganz.startswith(da.rstrip()):
            s.dazu(ganz[len(da):] if ganz.startswith(da) else ganz[len(da.rstrip()):].lstrip(" "))
        else:
            s.fertig()
            if not self.einmal:
                s.aus.write("\n")
            s.text = ""
            s.dazu(ganz)
        s.fertig()
        if not self.einmal:
            modell = str(ev.get("model") or "").split(":", 1)[-1]
            self.zeile("  " + " · ".join(x for x in (modell, f"{sek:.1f} s".replace(".", "," if i18n.current() == "de" else ".")) if x) + "\n", True)

    # ---------------- Befehle
    def befehl(self, msg: str) -> bool:
        """„/…“ ausführen. True = beenden."""
        wort, _, rest = msg.partition(" ")
        wort, rest = wort.lower().replace("ä", "ae").replace("ö", "oe"), rest.strip()
        if wort in ("/exit", "/ende", "/quit", "/q"):
            return True
        if wort == "/neu":
            self.sid, self.dateien = store.new_session(source="terminal"), []
            self.zeile(_t("Neues Gespräch.") + "\n")
        elif wort in ("/gespraeche", "/verlauf", "/liste"):
            self.liste = [x for x in store.list_sessions(40) if x["source"] != "subagent" and x["id"] != self.sid and store.get_messages(x["id"])][:12]
            for i, x in enumerate(self.liste, 1):
                self.zeile(f"  {i:>2}) {x['title'] or _t('(ohne Titel)')}  {D}{time.strftime('%d.%m. %H:%M', time.localtime(x['updated']))}{X}")
            self.zeile(("  " + _t("Weiterführen mit /weiter NUMMER")) if self.liste else ("  " + _t("Noch keine früheren Gespräche.")), True)
        elif wort == "/weiter":
            if not self.liste:
                self.befehl("/gespraeche")
            if rest.isdigit() and 1 <= int(rest) <= len(self.liste):
                x = self.liste[int(rest) - 1]
                self.sid = x["id"]
                self.zeile(f"\n  {B}{x['title']}{X}")
                for m in [m for m in store.get_messages(self.sid) if m["role"] in ("user", "assistant")][-2:]:
                    self.zeile(f"  {_t('Du') if m['role'] == 'user' else 'Flexano'}: " + str(m.get("content") or "").strip()[:600].replace("\n", "\n  "), True)
                self.zeile()
        elif wort == "/datei":
            self._datei(rest)
        elif wort == "/regler":
            if rest in ("0", "1", "2", "3"):
                self.regler = int(rest)
                self.zeile(_t("Regler steht auf {n}.", n=rest))
            else:
                self.zeile(_t("Nutzung: /regler 0..3"))
        elif wort == "/staerke":
            from .agent import STRENGTH
            if rest.lower() in STRENGTH:
                self.staerke = rest.lower()
                self.zeile(_t("Stärke: {name}", name=_t(STRENGTH[self.staerke]["label"])))
            else:
                self.zeile(_t("Möglich: {liste}", liste=", ".join(STRENGTH)))
        else:
            for name, was in HILFE:
                self.zeile(f"  {C}{name:<16}{X} {_t(was)}")
            self.zeile("  " + _t("Strg+C stoppt die laufende Antwort. Ein \\ am Ende der Zeile = es geht in der nächsten weiter."), True)
        return False

    def _datei(self, pfad: str) -> bool:
        p = Path(pfad.strip().strip("'\"").replace("\\ ", " ")).expanduser() if pfad.strip() else None
        if not p or not p.is_file():
            self.zeile(f"  {WARN} " + _t("Datei nicht gefunden: {pfad}", pfad=pfad or "–"))
            return False
        ziel = ablage.freier_platz(Path(settings.get("tools.workdir")) / "uploads", p.name)
        shutil.copyfile(p, ziel)
        self.dateien.append({"path": str(ziel), "name": p.name})
        self.zeile("  📎 " + _t("{name} geht mit der nächsten Nachricht mit.", name=p.name))
        return True

    def lesen(self) -> str:
        """Eine Nachricht eintippen. Eingefügter Text mit mehreren Zeilen bleibt eine Nachricht."""
        zeilen = [input(f"{B}{_t('Du')}:{X} ")]
        while zeilen[-1].endswith("\\"):
            zeilen[-1] = zeilen[-1][:-1]
            zeilen.append(input("  … "))
        while _wartet_noch():
            zeilen.append(input(""))
        return "\n".join(zeilen).strip()

    def schleife(self) -> None:
        try:
            import readline  # noqa: F401  (Pfeiltasten und frühere Eingaben)
        except ImportError:
            pass
        self.zeile("\n  " + _t("Flexano im Terminal. /hilfe zeigt alle Befehle, /exit beendet.") + "\n")
        while True:
            try:
                msg = self.lesen()
                if not msg:
                    continue
                if msg.startswith("/") and "/" not in msg[1:].split(" ")[0] or msg in ("exit", "ende"):
                    if self.befehl(msg if msg.startswith("/") else "/exit"):
                        break
                    continue
                self.antworten(msg)
            except (EOFError, KeyboardInterrupt):
                print()
                break
        self.zu()

    def zu(self, sekunden: float = 20) -> None:
        """Was noch nebenbei läuft (Lernen, Merken), darf fertig werden."""
        ende = time.time() + sekunden
        try:
            while fehler.offen() and time.time() < ende:
                if time.time() > ende - sekunden + 1:
                    self.status(_t("Merke mir noch, was wichtig war … (Strg+C beendet sofort)"))
                time.sleep(.1)
            if (b := sys.modules.get("flexano.browser")) and b.B.ctx:  # seinen eigenen Browser ordentlich schließen
                asyncio.run_coroutine_threadsafe(b.close(), self.loop).result(8)
        except KeyboardInterrupt:
            pass
        except Exception:
            fehler.swallowed()
        self.ruhe()
        self.loop.call_soon_threadsafe(self.loop.stop)


def _wartet_noch() -> bool:
    """Liegt nach dem Enter gleich noch mehr da? Dann wurde ein mehrzeiliger Text eingefügt."""
    if sys.platform == "win32" or not sys.stdin.isatty():
        return False
    import select
    return bool(select.select([sys.stdin], [], [], .03)[0])


def _aus_pipe() -> str:
    """Was über eine Pipe kommt: `cat fehler.log | flexano ask "Was ist da los?"`"""
    if not sys.stdin or sys.stdin.isatty():
        return ""
    if sys.platform != "win32":
        import select
        try:
            if not select.select([sys.stdin], [], [], 3)[0]:  # offene Leitung, über die nichts kommt (z. B. in einem Dienst)
                return ""
        except (OSError, ValueError):
            return ""
    return sys.stdin.read(400_000).strip()


def chatten() -> None:
    Chat().schleife()


def fragen(frage: str, dateien: list[str] | None = None) -> bool:
    """Eine Frage stellen. Nur die Antwort steht in der normalen Ausgabe – alles andere in der Fehler-Ausgabe."""
    dazu = _aus_pipe()
    if not frage.strip() and not dazu:
        print("  " + _t("Nutzung: flexano ask \"Frage\"   (auch: cat datei.txt | flexano ask \"Fasse das zusammen\")"), file=sys.stderr)
        return False
    chat = Chat(einmal=True)
    if not all(chat._datei(d) for d in dateien or []):
        return False
    text = frage.strip() + (("\n\n" if frage.strip() else "") + dazu if dazu else "")
    try:
        ok = chat.antworten(text)
        chat.zu()
        return ok
    except KeyboardInterrupt:
        return False
