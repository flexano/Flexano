"""Normale Fragen in der Live-Steuerung beantworten – mit einem kleinen Sprachmodell auf diesem PC, ohne Internet und ohne Limit.

Erwartet in DATA/sprachmodell: programm/llama-server (llama.cpp) und modell/*.gguf. Hier wird nie etwas heruntergeladen.
Der Dienst hört nur auf 127.0.0.1, verlangt einen zufälligen Schlüssel und beendet sich mit Flexano oder nach 15 Minuten Ruhe.
Seine Antworten sind nur Text: Daraus wird nie ein Klick oder Befehl."""
from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import time

from . import osapi
from .config import DATA
from .fehler import nebenbei, swallowed
from .i18n import t as _t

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
        return _t("Es ist {zeit} Uhr.", zeit=f"{now.tm_hour}:{now.tm_min:02d}")
    if re.search(r"(welcher|welchen|was für ein) (wochen)?tag|welches datum|der wievielte|den wievielten|what day|datum (ist )?heute", t) and not re.search(r"morgen|gestern|nächst|letzt|war |feiertag", t):
        return _t("Heute ist {wochentag}, der {tag}. {monat} {jahr}.", wochentag=_t(DAYS[now.tm_wday]), tag=now.tm_mday, monat=_t(MONTHS[now.tm_mon - 1]), jahr=now.tm_year)
    if re.fullmatch(r"\W*(und )?(was|was alles) kannst du( alles| so| denn)*\W*", t):
        return _t("Ich öffne Programme, klicke auf Knöpfe, schalte Einstellungen um, tippe, suche und scrolle. Sag zum Beispiel „Öffne den Taschenrechner“ oder „Zeig Nummern“. "
                  "Einfache Fragen beantworte ich auch, nur bei Fakten kann ich mich irren.")
    return ""


def model() -> str:
    return next((str(p) for p in sorted((DIR / "modell").glob("*.gguf")) if "mmproj" not in p.name), "")


def program() -> str:
    p = DIR / "programm" / ("llama-server.exe" if osapi.IS_WIN else "llama-server")
    return str(p) if p.is_file() else ""


def _notes():
    """Hier merkt sich das Sprachmodell, was es über die Befehle gelesen hat (nur Flexanos eigene Beispiele, nichts vom Nutzer)."""
    d = DIR / "merker"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ready() -> bool:
    return bool(model() and program())


def _with_parent():
    """Linux: Stirbt Flexano, endet auch das Sprachmodell."""
    import ctypes
    import signal
    ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)


class Brain:
    def __init__(self):
        self.proc, self.port, self.key, self.used, self.lock, self.primed, self.learning, self.lesson = None, 0, "", 0.0, None, False, None, ""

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
            self.key, self.primed, self.lesson = secrets.token_hex(16), False, ""
            env = {k: v for k, v in os.environ.items() if not k.startswith("LLAMA_")} | {"LLAMA_API_KEY": self.key, "LD_LIBRARY_PATH": str(DIR / "programm")}
            self.proc = subprocess.Popen([program(), "-m", model(), "--host", "127.0.0.1", "--port", str(self.port), "-c", "14336", "-np", "2", "--offline", "--slot-save-path", str(_notes()) + os.sep,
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
            nebenbei(self._rest(self.proc))

    def _http(self):
        import httpx
        # verify=False: hier läuft nichts verschlüsselt, es bleibt auf diesem PC. Das Laden der Zertifikate kostete bei jeder Frage 20 bis 40 ms
        return httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}", headers={"Authorization": f"Bearer {self.key}"}, trust_env=False, timeout=60, verify=False)

    async def _rest(self, proc):
        while self.proc is proc and proc.poll() is None:
            await asyncio.sleep(20)
            if time.time() - self.used > IDLE and self.proc is proc:
                return self.close()

    async def learn(self, lesson: list[dict]):
        """Die Beispiele zum Verstehen lesen lassen. Das dauert beim ersten Mal eine Weile, danach liegt der Stand als Datei bereit (0,1 s)."""
        await self.start()
        if self.learning is None:
            self.learning = asyncio.Lock()
        async with self.learning:
            text = json.dumps(lesson, ensure_ascii=False)
            if self.lesson == text:
                return
            file = f"plan-{hashlib.sha256(f'{model()}|{os.path.getsize(model())}|{os.path.getmtime(program())}|{text}'.encode()).hexdigest()[:24]}.bin"
            async with self._http() as h:
                if (_notes() / file).is_file():
                    r = await h.post("/slots/1?action=restore", json={"filename": file})
                    if r.status_code == 200:
                        self.lesson = text
                        return
                r = await h.post("/v1/chat/completions", timeout=240, json={"messages": [*lesson, {"role": "user", "content": "Hm"}], "max_tokens": 1, "temperature": 0, "cache_prompt": True,
                                                                           "id_slot": 1, "chat_template_kwargs": {"enable_thinking": False}})
                if r.status_code != 200:
                    raise RuntimeError(f"Das Sprachmodell meldet einen Fehler ({r.status_code}).")
                self.lesson = text
                if (await h.post("/slots/1?action=save", json={"filename": file})).status_code == 200:
                    for old in sorted(_notes().glob("plan-*.bin"), key=lambda p: p.stat().st_mtime)[:-2]:  # je 140 MB: nur die zwei neuesten Stände behalten
                        old.unlink(missing_ok=True)

    def learned(self, lesson: list[dict]) -> bool:
        return self.lesson == json.dumps(lesson, ensure_ascii=False)

    async def plan(self, lesson: list[dict], text: str, grammar: str) -> str:
        """Einen Satz in Befehle übersetzen. Die Grammatik lässt nur erlaubte Befehle zu."""
        await self.learn(lesson)
        self.used = time.time()
        async with self._http() as h:
            r = await h.post("/v1/chat/completions", json={"messages": [*lesson, {"role": "user", "content": text}], "max_tokens": 90, "temperature": 0, "grammar": grammar, "cache_prompt": True,
                                                           "id_slot": 1, "chat_template_kwargs": {"enable_thinking": False}})
        if r.status_code != 200:
            raise RuntimeError(f"Das Sprachmodell meldet einen Fehler ({r.status_code}).")
        return ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""

    async def warm(self):
        """Laden und die Anweisung schon einmal lesen lassen, damit die erste Frage nicht darauf wartet."""
        await self.start()
        if not self.primed:
            self.primed = True
            async for _ in self.ask([{"role": "user", "content": "Hallo"}], 1):
                pass
        from . import live_plan
        await self.learn(live_plan.lesson())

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
