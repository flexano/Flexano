"""Stimmerkennung: Flexano reagiert (wenn eingeschaltet) nur auf deine Stimme.

Du sprichst beim Einrichten ein paar Sätze. Daraus entsteht ein „Stimm-Fingerabdruck“ (256 Zahlen).
Später wird jeder gehörte Satz damit verglichen – passt er nicht, wird er ignoriert (andere Leute, Fernseher).
Alles läuft lokal auf dem PC (Modell: WeSpeaker ResNet34, CC-BY-4.0, ca. 26 MB; gerechnet wird in hoeren_helfer.py).
Es werden keine Aufnahmen gespeichert, nur der Fingerabdruck.
"""
from __future__ import annotations

import asyncio
import math
import time

from . import ablage, hoeren, store
from .config import DATA, settings
from .fehler import Eingabefehler
from .i18n import t as _t

DIR = DATA / "voice_id"
MODEL = DIR / "speaker.onnx"
PROFILE = DIR / "profil.json"
MODEL_URL = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx"
STATE = {"install": ""}


def ready() -> bool:
    return MODEL.exists() and MODEL.stat().st_size > 1_000_000


def profile() -> dict | None:
    p = ablage.read_json(PROFILE, {}, dict)
    return p if p.get("mean") else None


def schwelle() -> float:
    v = settings.get("voice.speaker_threshold")
    return float(0.5 if v in (None, "") else v)


def status() -> dict:
    p = profile()
    return {"model": ready(), "installing": STATE["install"], "enrolled": bool(p), "samples": len((p or {}).get("samples", [])),
            "since": (p or {}).get("created"), "on": bool(settings.get("voice.speaker_lock")), "threshold": schwelle()}


async def install() -> str:
    from . import voice
    if STATE["install"] == "läuft":
        return "ok"
    STATE["install"] = "läuft"
    try:
        if not await asyncio.to_thread(hoeren.python, "onnxruntime"):
            await voice._pip("onnxruntime", "numpy")
        if not ready():
            await voice.laden(MODEL_URL, MODEL)
        STATE["install"] = ""
        return "ok"
    except Exception as e:
        store.log(f"Stimmerkennung installieren: {e}", "error")
        STATE["install"] = (_t("Fehler:") + f" {e}")[:200]
        return STATE["install"]


async def embed_audio(audio: bytes) -> list[float] | None:
    """Der Fingerabdruck dieser Aufnahme. None = zu kurz."""
    if not ready():
        raise RuntimeError(_t("Das Stimm-Modell ist noch nicht installiert."))
    if not hoeren.WER.what():
        raise RuntimeError(_t("Die Stimmerkennung braucht noch ein Paket – bitte unter „Sprechen“ neu einrichten."))
    return (await asyncio.to_thread(hoeren.WER.ask, "wer", audio))["zahlen"]


def _aehnlich(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


async def enroll(samples: list[tuple[bytes, str]]) -> dict:
    """Aus mehreren Sprachproben den Stimm-Fingerabdruck bauen."""
    embs = [e for audio, _name in samples if (e := await embed_audio(audio))]
    if len(embs) < 2:
        raise Eingabefehler(_t("Zu wenig deutliche Sprache – bitte jede Probe ein paar Sekunden lang sprechen."))
    mean = [sum(x) / len(embs) for x in zip(*embs)]
    laenge = math.sqrt(_aehnlich(mean, mean)) or 1
    mean = [x / laenge for x in mean]
    sims = [_aehnlich(e, mean) for e in embs]  # wie ähnlich sind die Proben untereinander? (zeigt, wie zuverlässig das Profil ist)
    await asyncio.to_thread(ablage.write_json, PROFILE, {"mean": mean, "samples": embs, "created": time.time()}, private=True)
    store.log(f"Stimmprofil eingerichtet ({len(embs)} Proben, Übereinstimmung {min(sims):.2f}–{max(sims):.2f})")
    return {"ok": True, "samples": len(embs), "quality": round(min(sims), 2)}


async def score(audio: bytes, filename: str = "") -> float | None:
    """Wie sehr klingt das nach dir? 1 = sicher du, um 0 = jemand anderes. None = zu kurz zum Prüfen."""
    p = profile()
    if not p or not ready():
        return None
    e = await embed_audio(audio)
    return round(max(_aehnlich(e, x) for x in [p["mean"], *p.get("samples", [])]), 3) if e else None


async def check(audio: bytes, filename: str = "") -> dict:
    """Für /api/voice/hear: Ist das der eingerichtete Nutzer? (Nur wenn Stimmerkennung an ist. Lässt sie sich nicht ausführen, gibt es einen
    Fehler – sie einfach zu überspringen hieße, doch auf jeden zu hören.)"""
    if not settings.get("voice.speaker_lock") or not profile() or not ready():
        return {"checked": False, "ok": True}
    s = await score(audio)
    if s is None:  # sehr kurz („Stopp“, „ja“) → durchlassen
        return {"checked": False, "ok": True, "score": None}
    return {"checked": True, "ok": s >= schwelle(), "score": s, "threshold": schwelle()}


def forget() -> None:
    PROFILE.unlink(missing_ok=True)
