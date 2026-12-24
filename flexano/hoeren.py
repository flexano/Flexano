"""Hören und Sprechen der Live-Steuerung auf diesem PC: ohne Internet, ohne Limit. Benutzt nur, was schon da ist – in Flexanos Umgebung oder im
System-Python –, und lädt nichts herunter. Fehlt etwas, gibt es einen klaren Fehler und keinen stillen Ausweg ins Internet.

· PARAKEET versteht ganze Sätze am besten (DATA/spracherkennung, Paket onnx-asr) · EAR (faster-whisper) hilft bei einzelnen kurzen Wörtern
· VOICE unterscheidet Stimmen von Tönen und Geräuschen und liest mit Piper vor"""
from __future__ import annotations

import base64
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

from .config import DATA, settings
from .fehler import swallowed

HELPER = Path(__file__).with_name("hoeren_helfer.py")
IDLE = 900  # nach 15 Minuten ohne Sprache den Arbeitsspeicher wieder freigeben
_PY: dict = {}


def model_dir() -> str:
    """Ordner eines schon geladenen Modells – die eingestellte Größe zuerst."""
    want = settings.get("voice.local_stt_model") or "base"
    hubs = [DATA / "voices" / "whisper", Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface") / "hub"]
    for name in dict.fromkeys((want, "small", "base", "tiny")):
        for hub in hubs:
            for d in sorted(hub.glob(f"models--Systran--faster-whisper-{name}/snapshots/*")):
                if (d / "model.bin").exists() and (d / "config.json").exists():
                    return str(d)
    return ""


def python(need: str = "faster_whisper") -> str:
    """Ein Python, in dem dieses Paket schon installiert ist."""
    if need not in _PY:
        _PY[need] = ""
        for exe in dict.fromkeys(c for c in (sys.executable, "/usr/bin/python3", shutil.which("python3")) if c and os.path.exists(c)):
            try:
                code = "import importlib.util as u, sys; sys.exit(0 if u.find_spec('" + need + "') else 1)"
                if subprocess.run([exe, "-P", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0:
                    _PY[need] = exe
                    break
            except Exception:
                swallowed()
    return _PY[need]


def ready() -> bool:
    return bool(python() and (model_dir() or better()))


def better() -> bool:
    d = DATA / "spracherkennung"
    return (d / "modell" / "encoder-model.int8.onnx").is_file() and (d / "paket" / "onnx_asr").is_dir() and bool(python())


def piper_voice() -> str:
    """Eine schon vorhandene Piper-Stimme – die eingestellte zuerst."""
    want = settings.get("voice.voice_piper") or ""
    found = [p for d in (DATA / "voices" / "piper", Path.home() / "piper" / "voices") for p in sorted(d.glob(f"{(settings.get('voice.language') or 'de')[:2]}*.onnx")) if Path(f"{p}.json").is_file()]
    return next((str(p) for p in [*(p for p in found if p.stem == want), *found]), "") if found and python("piper") else ""


def _whisper():
    return ["whisper", model_dir()] if python() and model_dir() else None


def _parakeet():
    return ["parakeet", str(DATA / "spracherkennung" / "modell"), str(DATA / "spracherkennung" / "paket")] if better() else None


def _stimme():
    voice = piper_voice()  # beide Pakete müssen im selben Python liegen, sonst nur die Stimmerkennung
    return ["stimme", voice if voice and python("piper") == python() else ""] if python() else None


def pcm16k(audio: bytes) -> bytes:
    """Das Dashboard schickt schon 16 kHz mono; alles andere wandelt ffmpeg um."""
    try:
        with wave.open(io.BytesIO(audio)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2):
                return w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        pass
    from .features import ffmpeg_exe
    raw = subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], input=audio, capture_output=True, timeout=60).stdout
    if not raw:
        raise RuntimeError("Die Aufnahme ließ sich nicht lesen.")
    return raw


class Ear:
    """Ein Hilfsprozess. what() nennt seine Aufrufteile oder None, wenn etwas fehlt."""
    def __init__(self, what=_whisper):
        self.what, self.proc, self.lines, self.lock, self.n, self.used = what, None, queue.Queue(), threading.Lock(), 0, 0.0

    def _start(self):
        if self.proc and self.proc.poll() is None:
            return
        args = self.what()
        if not args:
            raise RuntimeError("Die lokale Spracherkennung ist nicht installiert (faster-whisper mit Modell).")
        self.proc = subprocess.Popen([python(), "-P", str(HELPER), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), name="hoeren", daemon=True).start()
        try:
            json.loads(self.lines.get(timeout=40))["ready"]
        except Exception:
            self.close()
            raise RuntimeError("Die lokale Spracherkennung startet nicht.") from None
        self.used = time.time()
        threading.Thread(target=self._rest, args=(self.proc,), name="hoeren-pause", daemon=True).start()

    @staticmethod
    def _read(proc, lines):
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass
        lines.put("{}")

    def _rest(self, proc):
        while proc.poll() is None:
            time.sleep(20)
            if time.time() - self.used > IDLE:
                with self.lock:
                    if self.proc is proc:
                        self.close()
                return

    def warm(self):
        with self.lock:
            self._start()

    def ask(self, op: str, audio: bytes = b"", **more) -> dict:
        pcm = pcm16k(audio) if audio else b""
        with self.lock:
            self._start()
            self.n, self.used = self.n + 1, time.time()
            try:
                self.proc.stdin.write(json.dumps({"id": self.n, "op": op, "pcm": base64.b64encode(pcm).decode(), **more}) + "\n")
                self.proc.stdin.flush()
                got = json.loads(self.lines.get(timeout=30))
            except (queue.Empty, OSError, ValueError):
                got = {}
            if got.get("id") != self.n:
                self.close()
                raise RuntimeError("Die lokale Spracherkennung hat nicht geantwortet.")
        if not got.get("ok"):
            raise RuntimeError(got.get("error") or "Lokale Spracherkennung fehlgeschlagen")
        return got

    def hear(self, audio: bytes, hints: str = "") -> str:
        return self.ask("hear", audio, lang=(settings.get("voice.language") or "de")[:2], hints=hints)["text"]

    def close(self):
        p, self.proc = self.proc, None
        if p:
            p.kill()
            p.wait()


EAR, PARAKEET, VOICE = Ear(), Ear(_parakeet), Ear(_stimme)


def voice_secs(audio: bytes) -> float:
    """Wie viele Sekunden davon sind eine Stimme? Töne, Klopfen, Musik ohne Gesang und Rauschen ergeben 0."""
    return float(VOICE.ask("voice", audio)["secs"])


def is_voice(audio: bytes) -> bool:
    return voice_secs(audio) >= 0.15


def say(text: str) -> bytes:
    """Mit der lokalen Stimme vorlesen → WAV"""
    return base64.b64decode(VOICE.ask("say", text=text)["wav"])


def warm():
    for e in ((PARAKEET, EAR, VOICE) if better() else (EAR, VOICE)):
        if e.what():
            e.warm()
