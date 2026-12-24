"""Normale Fragen in der Live-Steuerung beantworten – mit einem kleinen Sprachmodell auf diesem PC, ohne Internet und ohne Limit.

Erwartet in DATA/sprachmodell: programm/llama-server (llama.cpp) und modell/*.gguf. Hier wird nie etwas heruntergeladen.
Der Dienst hört nur auf 127.0.0.1, verlangt einen zufälligen Schlüssel und beendet sich mit Flexano oder nach 15 Minuten Ruhe.
Seine Antworten sind nur Text: Daraus wird nie ein Klick oder Befehl."""
from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import secrets
import socket
import subprocess
import time

from . import osapi
from .config import DATA
from .fehler import swallowed

DIR = DATA / "sprachmodell"
IDLE = 900
TEMP = 0.1
DAYS = "Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag".split()
MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()
SYSTEM = """Du bist Flexano, ein freundlicher Assistent auf dem Laptop des Nutzers. Antworte auf Deutsch, per Du, in ein bis drei kurzen Sätzen, ohne Listen und ohne Markdown. Fragt der Nutzer in einer anderen Sprache, antworte in dieser.
Fragen zum Allgemeinwissen beantwortest du direkt. Nur Wetter, Nachrichten, Termine und den Bildschirm kennst du nicht: Du bist gerade ohne Internet und kannst nicht auf den Bildschirm sehen.
Du redest hier nur. Behaupte nie, du hättest etwas geöffnet, angeklickt oder erledigt."""

TALK = re.compile(
    r"(wie|was|wer|wen|wem|wessen|wo|woher|wohin|womit|wofür|wozu|wann|warum|wieso|weshalb|welche[rsnm]?|worin|woran|ist|sind|hat|haben|gibt|stimmt|darf|soll|sollte|muss|bist|hast|magst|weißt|kennst|glaubst|denkst|"
    r"erzähl|erzähle|erklär|erkläre|erklären|erzählen|sag mir|sagen|verrate|empfiehl|übersetze?|schreib mir|dicht|hallo|hi|hey|moin|servus|guten (morgen|tag|abend)|gute nacht|danke|dankeschön|tschüss|"
    r"ich (will|möchte|würde gerne?|wüsste gerne?) (mal )?wissen|ich frage mich|und (wie|was|wer|wo|wann|warum|wieso|du)|what|who|why|when|where|how|tell me|explain|hello|thanks)\b", re.I)


def is_talk(text: str) -> bool:
    """Frage oder Plauderei – im Unterschied zu einem Auftrag, den Flexano nicht verstanden hat (da soll es nicht so tun, als hätte es ihn erledigt)."""
    t = re.sub(r"^\W*((flexano|ähm?|also|so|ok|okay|mal|bitte|alter|alta|digg[ae]r?|bruder|bro|mann|man|ey+|boah+|jo|hey|sag mal)[\s,.]+)*", "", text.strip(), flags=re.I)
    t = re.sub(r"^(kannst|könntest|würdest) du (mir |uns )?(bitte |mal |kurz )*(?=(sagen|erklären|erzählen|verraten|helfen)\b|.*\b(sagen|erklären|erzählen|verraten|übersetzen)\W*$)", "sagen ", t, flags=re.I)
    return bool(TALK.match(t))


REFERS = re.compile(r"^\W*(und|aber|also|oder|warum|wieso|weshalb|echt|wirklich|and|but|why)\b|\b(dort|dazu|davon|dafür|damit|darüber|daran|dabei|er|ihn|ihm|sie|ihr|ihnen|sein|seine|ihre|dieser?|diese[sn]|das|nochmal|genauer|mehr|"
                    r"vorhin|eben|it|that|there|he|she|they)\b", re.I)


def refers(text: str) -> bool:
    """Bezieht sich die Frage auf das Gespräch davor? Sonst lenken alte Antworten ein kleines Modell nur ab und kosten Zeit."""
    return bool(REFERS.search(text))


def known(text: str) -> str:
    """Was Flexano sicher selbst weiß. Ein kleines Modell würde hier raten."""
    t, now = text.casefold(), time.localtime()
    if re.search(r"wie ?viel uhr|wie spät|uhrzeit|what time", t):
        return f"Es ist {now.tm_hour}:{now.tm_min:02d} Uhr."
    if re.search(r"(welcher|welchen|was für ein) (wochen)?tag|welches datum|der wievielte|den wievielten|what day|datum (ist )?heute", t) and not re.search(r"morgen|gestern|nächst|letzt|war |feiertag", t):
        return f"Heute ist {DAYS[now.tm_wday]}, der {now.tm_mday}. {MONTHS[now.tm_mon - 1]} {now.tm_year}."
    if re.fullmatch(r"\W*(und )?(was|was alles) kannst du( alles| so| denn)*\W*", t):
        return ("Ich öffne Programme, klicke auf Knöpfe, schalte Einstellungen um, tippe, suche und scrolle. Sag zum Beispiel „Öffne den Taschenrechner“ oder „Zeig Nummern“. "
                "Einfache Fragen beantworte ich auch, nur bei Fakten kann ich mich irren.")
    return ""


def model() -> str:
    return next((str(p) for p in sorted((DIR / "modell").glob("*.gguf")) if "mmproj" not in p.name), "")


def program() -> str:
    p = DIR / "programm" / ("llama-server.exe" if osapi.IS_WIN else "llama-server")
    return str(p) if p.is_file() else ""


def ready() -> bool:
    return bool(model() and program())


def _with_parent():
    """Linux: Stirbt Flexano, endet auch das Sprachmodell."""
    import ctypes
    import signal
    ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)


GUESS = """Du übersetzt gesprochene Sätze in genau einen Befehl für einen Computer. Der Satz kann Hörfehler und Umgangssprache enthalten. Antworte nur mit einer Zeile:
öffnen: <Programm>
suchen: <Suchbegriff>
eingeben: <Text>
klicken: <Name des Knopfs>
scrollen: runter | hoch
frage
unklar
Benutze nur Wörter aus dem Satz. Fragt der Nutzer etwas oder plaudert er, antworte „frage“. Passt nichts, antworte „unklar“."""
SHOTS = [("Ich bräuchte da mal so den Firefox", "öffnen: Firefox"), ("Ich würde gern wissen was für Filme mit Brad Pitt laufen, schau das mal im Netz nach", "suchen: Filme mit Brad Pitt"),
         ("Da soll jetzt Hallo Welt stehen", "eingeben: Hallo Welt"), ("Den Knopf mit Abbrechen da, den nimm mal", "klicken: Abbrechen"), ("Das muss weiter nach unten", "scrollen: runter"),
         ("Der Hund liegt auf dem Sofa", "unklar"), ("Findest du Katzen eigentlich gut", "frage"), ("Räum das alles mal auf", "unklar"), ("Lösch das alles", "unklar")]


async def guess(text: str) -> tuple[str, str]:
    """Einen nicht verstandenen Satz deuten → (was, worum es geht). Jedes Wort muss vom Nutzer stammen: Das Modell darf nichts dazuerfinden."""
    talk = [m for q, a in SHOTS for m in ({"role": "user", "content": q}, {"role": "assistant", "content": a})]
    out = ""
    async for piece in BRAIN.ask([*talk, {"role": "user", "content": text[:300]}], 40, GUESS, 0.0):
        out += piece
    what, _, rest = out.strip().split("\n")[0].partition(":")
    what, rest = what.strip().lower(), rest.strip(" „“\"'.")
    if what in ("frage", "unklar"):
        return what, ""
    if what == "scrollen":
        return what, "hoch" if "hoch" in rest else "runter"
    said, used = re.findall(r"\w+", text.casefold()), re.findall(r"\w+", rest.casefold())
    if what not in ("öffnen", "suchen", "eingeben", "klicken") or not used or not all(any(u == s or (len(u) > 4 and (u in s or s in u and len(s) > 3)) for s in said) for u in used):
        return "unklar", ""
    return what, rest


class Brain:
    def __init__(self):
        self.proc, self.port, self.key, self.used, self.lock, self.primed = None, 0, "", 0.0, None, False

    async def start(self):
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            self.used = time.time()
            if self.proc and self.proc.poll() is None:
                return
            if not ready():
                raise RuntimeError("Für Fragen fehlt ein Sprachmodell auf diesem PC.")
            import psutil
            if psutil.virtual_memory().available < 2.6e9:
                raise RuntimeError("Für Fragen ist gerade zu wenig Arbeitsspeicher frei. Schließ ein paar Programme und frag nochmal.")
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self.port = s.getsockname()[1]
            self.key, self.primed = secrets.token_hex(16), False
            env = {k: v for k, v in os.environ.items() if not k.startswith("LLAMA_")} | {"LLAMA_API_KEY": self.key, "LD_LIBRARY_PATH": str(DIR / "programm")}
            self.proc = subprocess.Popen([program(), "-m", model(), "--host", "127.0.0.1", "--port", str(self.port), "-c", "8192", "-np", "2", "--offline",
                                          "-t", str(max(2, (os.cpu_count() or 4) // 2))], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, preexec_fn=_with_parent if osapi.IS_LINUX else None)
            end = time.time() + 40
            async with self._http() as h:
                while True:
                    try:
                        if (await h.get("/health", timeout=2)).status_code == 200:
                            break
                    except Exception:
                        pass
                    if self.proc.poll() is not None or time.time() > end:
                        self.close()
                        raise RuntimeError("Das Sprachmodell startet nicht.")
                    await asyncio.sleep(0.15)
            asyncio.create_task(self._rest(self.proc))

    def _http(self):
        import httpx
        return httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}", headers={"Authorization": f"Bearer {self.key}"}, trust_env=False, timeout=60)

    async def _rest(self, proc):
        while self.proc is proc and proc.poll() is None:
            await asyncio.sleep(20)
            if time.time() - self.used > IDLE and self.proc is proc:
                return self.close()

    async def warm(self):
        """Laden und die Anweisung schon einmal lesen lassen, damit die erste Frage nicht darauf wartet."""
        await self.start()
        if not self.primed:
            self.primed = True
            async for _ in self.ask([{"role": "user", "content": "Hallo"}], 1):
                pass
            await guess("Hallo")

    async def ask(self, talk: list[dict], limit: int = 220, system: str = "", temp: float = TEMP):
        """Liefert die Antwort stückweise."""
        await self.start()
        body = {"messages": [{"role": "system", "content": system or SYSTEM}, *talk], "max_tokens": limit, "temperature": temp, "stream": True, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False}, "id_slot": 1 if system else 0}
        async with self._http() as h, h.stream("POST", "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                raise RuntimeError(f"Das Sprachmodell meldet einen Fehler ({r.status_code}).")
            async for line in r.aiter_lines():
                self.used = time.time()
                if line.startswith("data: ") and line != "data: [DONE]":
                    piece = ((json.loads(line[6:]).get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if piece:
                        yield piece

    def close(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(3)
            except Exception:
                swallowed()
                p.kill()


BRAIN = Brain()
atexit.register(BRAIN.close)
