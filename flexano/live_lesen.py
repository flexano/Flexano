"""Text im vorderen Fenster erkennen, wenn das Programm ihn nicht selbst herausgibt (Chrome und viele andere Programme tun das nicht).

Tesseract liest ihn aus dem Bild. Das passiert nur auf diesem PC: Das Bild wird weder gespeichert noch verschickt.
· Gelesen wird nur das vordere Fenster. Was darüber liegt, gesperrte Programme und Passwort-Felder sind vorher schwarz.
· Wechselt dabei das Fenster oder ist nicht zu klären, wo gesperrte Fenster liegen, wird nichts gelesen.
· Tesseract liegt in DATA/texterkennung (wie ein entpacktes Paket) oder ist im System installiert, jeweils mit deutschen Sprachdaten.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache

from . import live_privat
from .config import DATA
from .fehler import swallowed

DIR = DATA / "texterkennung"
ENOUGH = 200   # so viel Text aus der Barrierefreiheit reicht, dann wird nicht zusätzlich gelesen
ZOOM = 1.5     # kleine Schrift braucht mehr Pixel (gemessen: 1 → 91 %, 1,5 → 100 % der Wörter)
LONG = 2880    # breitere Bilder nicht noch vergrößern
TOKEN = re.compile(r"(?=\S*\d)(?=\S*[A-Za-z])[\w\-+/=.]{24,}")  # sieht aus wie ein Schlüssel; verlesen würde ihn schutz.scrub nicht erkennen
NOTE = "(Mit Texterkennung vom Bild gelesen, einzelne Zeichen können falsch sein.)"


@lru_cache(maxsize=1)
def tool() -> tuple[str, str, dict] | None:
    """(Programm, Sprachen, Umgebung) – None, wenn keine Texterkennung mit Deutsch da ist."""
    exe, env = DIR / "usr" / "bin" / "tesseract", dict(os.environ)
    if exe.is_file():
        libs = next(iter(sorted((DIR / "usr" / "lib").glob("*-linux-gnu"))), DIR / "usr" / "lib")
        data = next(iter(sorted((DIR / "usr" / "share" / "tesseract-ocr").glob("*/tessdata"))), None)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(x for x in (str(libs), env.get("LD_LIBRARY_PATH")) if x)
        if data:
            env["TESSDATA_PREFIX"] = str(data)
        exe = str(exe)
    else:
        exe = shutil.which("tesseract")
    if not exe:
        return None
    try:
        got = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=5, env=env, stdin=subprocess.DEVNULL, **_quiet())
        langs = set(got.stdout.split())
    except (OSError, subprocess.SubprocessError):
        swallowed()
        return None
    if "deu" not in langs:
        return None
    env["OMP_THREAD_LIMIT"] = str(min(4, max(1, (os.cpu_count() or 2) // 2)))  # der PC soll dabei flüssig bleiben
    return exe, "deu+eng" if "eng" in langs else "deu", env


def _quiet() -> dict:
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def picture(desk):
    """Nur das vordere Fenster als Graustufenbild – None, wenn das nicht sicher geht."""
    from PIL import ImageDraw
    front = desk.window()
    wins = desk.windows()
    n = next((n for n, (w, _) in enumerate(wins) if w.id == front), None)
    if not front or n is None or live_privat.blocked(wins[n][0]):
        return None
    over = [r for _, r in wins[:n]] + [r for w, r in desk.popups() if not w.pid or w.pid != wins[n][0].pid]
    listed = desk.controls() or {}
    over += [i["rect"] for i in listed.get("items", []) if i.get("password")]
    img = live_privat.capture(desk)
    if desk.window() != front or [(w.id, r) for w, r in desk.windows()] != [(w.id, r) for w, r in wins]:
        return None  # dazwischen ist etwas aufgegangen oder verschoben worden
    left, top, wide, high = desk.area
    sx, sy = img.width / max(1, wide), img.height / max(1, high)

    def box(r):
        return [max(0, round((r[0] - left) * sx)), max(0, round((r[1] - top) * sy)), min(img.width, round((r[0] + r[2] - left) * sx)), min(img.height, round((r[1] + r[3] - top) * sy))]
    img = img.copy()
    d = ImageDraw.Draw(img)
    for r in over:
        q = box(r)
        if q[2] > q[0] and q[3] > q[1]:
            d.rectangle(q, fill=(0, 0, 0))
    q = box(wins[n][1])
    return img.crop(q).convert("L") if q[2] - q[0] >= 40 and q[3] - q[1] >= 20 else None


def recognize(img) -> str:
    """Text in diesem Graustufenbild. Das Bild geht direkt ans Programm, nie über die Festplatte."""
    from PIL import Image, ImageOps, ImageStat
    if not (t := tool()):
        return ""
    exe, langs, env = t
    if ImageStat.Stat(img).median[0] < 110:  # helle Schrift auf dunklem Grund
        img = ImageOps.invert(img)
    zoom = min(ZOOM, max(1.0, LONG / img.width))
    if zoom > 1:
        img = img.resize((round(img.width * zoom), round(img.height * zoom)), Image.LANCZOS)
    raw = io.BytesIO()
    img.save(raw, "PPM")
    try:
        got = subprocess.run([exe, "stdin", "stdout", "-l", langs, "--psm", "3", "--dpi", str(round(96 * zoom))], input=raw.getvalue(), capture_output=True, timeout=15, env=env, **_quiet())
    except (OSError, subprocess.SubprocessError):
        swallowed()
        return ""
    return tidy(got.stdout.decode("utf-8", "replace")) if got.returncode == 0 else ""


def tidy(text: str) -> str:
    """Zeilen ohne echte Wörter (verlesene Symbole) weglassen, Schlüsselartiges auch."""
    out = []
    for line in text.splitlines():
        line = TOKEN.sub("(ausgelassen)", " ".join(line.split()))
        if re.search(r"[^\W_]{2}|\d", line):
            out.append(line)
    return "\n".join(out)


def read(desk, known: str = "") -> str:
    """Der Text des vorderen Fensters: was das Programm selbst hergibt, und wenn das wenig ist, dazu das Gelesene."""
    if len(known.strip()) >= ENOUGH or not tool():
        return known
    try:
        img = picture(desk)
        seen = recognize(img) if img is not None else ""
    except live_privat.Unknown:
        return known
    except Exception:
        swallowed()
        return known
    return "\n".join(x for x in (known.strip(), NOTE, seen) if x) if seen else known
