"""Hören und Sprechen auf diesem PC: ohne Internet, ohne Limit. Benutzt nur, was schon da ist – in Flexanos Umgebung oder im
System-Python –, und lädt nichts herunter. Fehlt etwas, gibt es einen klaren Fehler und keinen stillen Ausweg ins Internet.
Gerechnet wird in Hilfsprozessen (hoeren_helfer.py), die sich nach einer Weile ohne Sprache von selbst beenden.

· PARAKEET versteht ganze Sätze am besten (DATA/spracherkennung, Paket onnx-asr) · EAR (faster-whisper) hilft bei einzelnen kurzen Wörtern
· VOICE unterscheidet Stimmen von Tönen und Geräuschen und liest mit Piper vor · WER erkennt, ob es deine Stimme ist (speaker.py)"""
from __future__ import annotations

import array
import base64
import importlib.util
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
from .i18n import t as _t

HELPER = Path(__file__).with_name("hoeren_helfer.py")
IDLE = 900  # nach 15 Minuten ohne Sprache den Arbeitsspeicher wieder freigeben
_PY: dict[str, str] = {}  # Paket → Python, in dem es installiert ist ("" = nirgends)
_SUCHT = threading.Lock()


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
    with _SUCHT:  # wer gleichzeitig fragt, wartet auf das Ergebnis
        if need in _PY:
            return _PY[need]
        if importlib.util.find_spec(need):
            _PY[need] = sys.executable
            return sys.executable
        sicher = True
        for exe in dict.fromkeys(c for c in ("/usr/bin/python3", shutil.which("python3")) if c and os.path.exists(c)):
            try:
                code = "import importlib.util as u, sys; sys.exit(0 if u.find_spec('" + need + "') else 1)"
                if subprocess.run([exe, "-P", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0:
                    _PY[need] = exe
                    return exe
            except (OSError, subprocess.SubprocessError):  # gerade überlastet? Beim nächsten Mal noch einmal nachsehen
                swallowed()
                sicher = False
        if sicher:
            _PY[need] = ""
        return ""


def neu_suchen() -> None:
    """Gerade wurde etwas installiert."""
    importlib.invalidate_caches()
    _PY.clear()


def ready() -> bool:
    return bool(python() and (model_dir() or better()))


def better() -> bool:
    d = DATA / "spracherkennung"
    return (d / "modell" / "encoder-model.int8.onnx").is_file() and (d / "paket" / "onnx_asr").is_dir() and bool(python())


def piper_voices(alle: bool = False) -> list[Path]:
    """Die vorhandenen Piper-Stimmen in deiner Sprache."""
    muster = "*.onnx" if alle else f"{(settings.get('voice.language') or 'de')[:2]}*.onnx"
    return [p for d in (DATA / "voices" / "piper", Path.home() / "piper" / "voices") for p in sorted(d.glob(muster)) if Path(f"{p}.json").is_file()]


def piper_voice() -> str:
    """Eine schon vorhandene Piper-Stimme – die eingestellte zuerst."""
    want = settings.get("voice.voice_piper") or ""
    found = [*(p for p in piper_voices(alle=True) if p.stem == want), *piper_voices()]
    return str(found[0]) if found and python("piper") else ""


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
        raise RuntimeError(_t("Die Aufnahme ließ sich nicht lesen."))
    return raw


class Ear:
    """Ein Hilfsprozess. what() nennt seine Aufrufteile oder None, wenn etwas fehlt, `need` das Paket, das sein Python haben muss."""
    def __init__(self, what=_whisper, need: str = "faster_whisper"):
        self.what, self.need, self.args, self.proc, self.lines, self.lock, self.n, self.used = what, need, None, None, queue.Queue(), threading.Lock(), 0, 0.0

    def _start(self):
        args = self.what()
        if self.proc and self.proc.poll() is None:
            if args == self.args:
                return
            self.close()  # inzwischen ist etwas anderes eingestellt, z. B. eine andere Stimme
        if not args:
            raise RuntimeError(_t("Die lokale Spracherkennung ist nicht installiert (faster-whisper mit Modell)."))
        self.args = args
        self.proc = subprocess.Popen([python(self.need), "-P", str(HELPER), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), name="hoeren", daemon=True).start()
        try:
            json.loads(self.lines.get(timeout=40))["ready"]
        except Exception:
            self.close()
            raise RuntimeError(_t("Die lokale Spracherkennung startet nicht.")) from None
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
                raise RuntimeError(_t("Die lokale Spracherkennung hat nicht geantwortet."))
        if not got.get("ok"):
            raise RuntimeError(got.get("error") or _t("Die lokale Spracherkennung hat nicht geantwortet."))
        return got

    def hear(self, audio: bytes, hints: str = "") -> str:
        return self.ask("hear", audio, lang=(settings.get("voice.language") or "de")[:2], hints=hints)["text"]

    def close(self):
        p, self.proc = self.proc, None
        if p:
            p.kill()
            p.wait()


def _wer():
    from .speaker import MODEL
    return ["wer", str(MODEL)] if python("onnxruntime") and MODEL.exists() else None


EAR, PARAKEET, VOICE, WER = Ear(), Ear(_parakeet), Ear(_stimme), Ear(_wer, "onnxruntime")


def verstehen(audio: bytes) -> str:
    """Einen ganzen Satz (oder eine Sprachnachricht) mit der besten vorhandenen Erkennung in Text verwandeln."""
    if not better():
        return EAR.hear(audio)
    pcm, text = pcm16k(audio), []
    stueck = 2 * 16000 * 30  # lange Aufnahmen in Stücken: Am Stück wächst der Speicher mit der Länge
    while pcm:
        ende = len(pcm) if len(pcm) <= stueck * 1.3 else _stille(pcm, stueck)
        text.append(PARAKEET.hear(_wav(pcm[:ende])))
        pcm = pcm[ende:]
    return " ".join(t for t in text if t).strip()


def _stille(pcm: bytes, bis: int) -> int:
    """Die leiseste Stelle in den letzten acht Sekunden davor – mitten im Wort zu schneiden verdirbt zwei Wörter."""
    fenster = 2 * 1600  # 0,1 Sekunden
    stellen = range(bis - 2 * 16000 * 8, bis, fenster)
    return min(stellen, key=lambda i: sum(abs(x) for x in array.array("h", pcm[i:i + fenster])[::4])) + fenster // 2


def _wav(pcm: bytes) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)
    return b.getvalue()


def voice_secs(audio: bytes) -> float:
    """Wie viele Sekunden davon sind eine Stimme? Töne, Klopfen, Musik ohne Gesang und Rauschen ergeben 0."""
    return float(VOICE.ask("voice", audio)["secs"])


def is_voice(audio: bytes) -> bool:
    return voice_secs(audio) >= 0.15


def say(text: str, voice: str = "") -> bytes:
    """Mit der lokalen Stimme vorlesen → WAV. Mit `voice` eine bestimmte andere (zum Ausprobieren)."""
    if voice and voice != Path(piper_voice()).stem:
        datei = next((str(p) for p in piper_voices(alle=True) if p.stem == voice), "")
        if not datei or not python("piper"):
            raise RuntimeError(_t("Die Piper-Stimme „{name}“ ist nicht installiert.", name=voice))
        probe = Ear(lambda: ["stimme", datei], "piper")
        try:
            return base64.b64decode(probe.ask("say", text=text)["wav"])
        finally:
            probe.close()
    return base64.b64decode(VOICE.ask("say", text=text)["wav"])


def warm():
    for e in ((PARAKEET, EAR, VOICE) if better() else (EAR, VOICE)):
        if e.what():
            e.warm()
