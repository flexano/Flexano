"""Spracherkennung der Live-Steuerung auf diesem PC: ohne Internet, ohne Limit. Benutzt ein schon vorhandenes faster-whisper samt Modell –
in Flexanos Umgebung oder im System-Python – und lädt nichts herunter. Fehlt es, gibt es einen klaren Fehler und keinen stillen Ausweg ins Internet."""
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


def python() -> str:
    if "exe" not in _PY:
        _PY["exe"] = ""
        for exe in dict.fromkeys(c for c in (sys.executable, "/usr/bin/python3", shutil.which("python3")) if c and os.path.exists(c)):
            try:
                code = "import importlib.util as u, sys; sys.exit(0 if u.find_spec('faster_whisper') else 1)"
                if subprocess.run([exe, "-P", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0:
                    _PY["exe"] = exe
                    break
            except Exception:
                swallowed()
    return _PY["exe"]


def ready() -> bool:
    return bool(model_dir() and python())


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
    def __init__(self):
        self.proc, self.lines, self.lock, self.n, self.used = None, queue.Queue(), threading.Lock(), 0, 0.0

    def _start(self):
        if self.proc and self.proc.poll() is None:
            return
        exe, model = python(), model_dir()
        if not (exe and model):
            raise RuntimeError("Die lokale Spracherkennung ist nicht installiert (faster-whisper mit Modell).")
        self.proc = subprocess.Popen([exe, "-P", str(HELPER), model], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), name="hoeren", daemon=True).start()
        try:
            json.loads(self.lines.get(timeout=30))["ready"]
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

    def hear(self, audio: bytes, hints: str = "") -> str:
        pcm = pcm16k(audio)
        with self.lock:
            self._start()
            self.n, self.used = self.n + 1, time.time()
            try:
                self.proc.stdin.write(json.dumps({"id": self.n, "pcm": base64.b64encode(pcm).decode(), "lang": (settings.get("voice.language") or "de")[:2], "hints": hints}) + "\n")
                self.proc.stdin.flush()
                got = json.loads(self.lines.get(timeout=30))
            except (queue.Empty, OSError, ValueError):
                got = {}
            if got.get("id") != self.n:
                self.close()
                raise RuntimeError("Die lokale Spracherkennung hat nicht geantwortet.")
        if not got.get("ok"):
            raise RuntimeError(got.get("error") or "Lokale Spracherkennung fehlgeschlagen")
        return got["text"]

    def close(self):
        p, self.proc = self.proc, None
        if p:
            p.kill()
            p.wait()


EAR = Ear()
