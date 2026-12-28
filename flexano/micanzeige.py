"""„Mikrofon an“ immer sichtbar: ein kleines rotes Schild oben auf dem Bildschirm, auch wenn das Flexano-Fenster minimiert ist.

Das Dashboard meldet alle paar Sekunden, dass sein Mikrofon läuft. Bleibt die Meldung aus (Fenster zu, abgestürzt), verschwindet
das Schild von selbst. Klicks gehen hindurch. Linux: X11 (nicht Wayland). Windows: UNGETESTET. Sonst zeigt es nur das Dashboard."""
from __future__ import annotations

import asyncio
import queue
import threading
import time
from contextlib import asynccontextmanager

from . import osapi
from .fehler import nebenbei, swallowed

HOLD = 15.0   # so lange gilt eine Meldung
_seen: dict[str, float] = {}
_task: asyncio.Task | None = None
_sign = None


def picture(text: str, scale: float = 1.0):
    from PIL import Image, ImageDraw, ImageFont
    font = None
    for name in ("segoeuib.ttf", "DejaVuSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(name, round(14 * scale))
            break
        except OSError:
            continue
    font = font or ImageFont.load_default(round(14 * scale))
    h, r = round(30 * scale), round(6 * scale)
    w = round(font.getlength(text)) + h + r * 2
    im = Image.new("RGB", (w, h), (200, 30, 45))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w - 1, h - 1), outline=(255, 255, 255), width=max(1, round(scale)))
    d.ellipse((h / 2 - r, h / 2 - r, h / 2 + r, h / 2 + r), fill=(255, 255, 255))
    d.text((h, h / 2), text, font=font, fill="white", anchor="lm")
    return im


class XSign:
    """X11-Fenster ohne Rahmen, immer oben, ohne Fokus und durchklickbar."""
    def __init__(self, text: str):
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._run, args=(text,), name="mic-schild", daemon=True)
        self.t.start()

    def close(self):
        self.q.put(None)
        self.t.join(2)

    def _run(self, text: str):
        try:
            self._loop(text)
        except Exception:
            swallowed()

    def _loop(self, text: str):
        from Xlib import X
        from Xlib.ext import shape

        from .live_linux import _display
        d = _display()
        try:
            s = d.screen()
            im = picture(text, max(1.0, s.height_in_pixels / 1080))
            win = s.root.create_window((s.width_in_pixels - im.width) // 2, 0, im.width, im.height, 0, s.root_depth, X.InputOutput, X.CopyFromParent,
                                       override_redirect=1, event_mask=X.ExposureMask)
            win.set_wm_name("Flexano Mikrofon")
            win.set_wm_class("flexano-mikrofon", "flexano-mikrofon")
            win.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [])  # keine Fläche für Klicks: alles geht hindurch
            gc = win.create_gc()
            win.map()
            while True:
                while d.pending_events():
                    d.next_event()
                win.raise_window()
                win.put_pil_image(gc, 0, 0, im)
                d.flush()
                try:
                    if self.q.get(timeout=0.5) is None:
                        break
                except queue.Empty:
                    continue
            win.destroy()
            d.flush()
        finally:
            d.close()


class WinSign:  # UNGETESTET auf echtem Windows
    def __init__(self, text: str):
        from .live_desk import Desk, Overlay
        Desk()  # stellt auf echte Bildpunkte um, sonst säße das Schild bei 125 % Skalierung daneben
        w, h = osapi.screen_size()
        im = picture(text, max(1.0, h / 1080)).convert("RGBA")
        self.o = Overlay()
        self.o.put(((w - im.width) // 2, 0, im.width, im.height), im, [])

    def close(self):
        self.o.close()


def _make(text: str):
    try:
        return XSign(text) if osapi.IS_LINUX else WinSign(text) if osapi.IS_WIN else None
    except Exception:
        swallowed()
        return None


def an() -> bool:
    """Hört gerade ein Mikrofon zu?"""
    return any(end > time.monotonic() for end in _seen.values())


async def _watch():
    global _sign
    try:
        while an():
            await asyncio.sleep(0.5)
    finally:
        _seen.clear()
        s, _sign = _sign, None
        if s:
            await asyncio.to_thread(s.close)


@asynccontextmanager
async def waehrend(who: str):
    """Schild zeigen, solange der Block läuft (für Aufnahmen, die nicht aus dem Dashboard kommen)."""
    async def melden():
        while True:
            await report(who, True)
            await asyncio.sleep(HOLD / 3)
    await report(who, True)  # erst das Schild, dann das Mikrofon
    uhr = nebenbei(melden())
    try:
        yield
    finally:
        uhr.cancel()
        await report(who, False)


async def report(who: str, on: bool) -> None:
    """Meldung eines Dashboards auf diesem PC."""
    global _task, _sign
    if not on:
        _seen.pop(who, None)
        return
    if len(_seen) < 20 or who in _seen:
        _seen[who] = time.monotonic() + HOLD
    if _task is None or _task.done():
        from .i18n import t
        _sign = await asyncio.to_thread(_make, t("Flexano: Mikrofon ist an"))
        _task = asyncio.create_task(_watch())
