"""Linux (X11) für die Live-Steuerung: Welches Fenster liegt wo, welches ist vorne, wie heißt der Knopf, ist das ein Passwort-Feld?

· Fenster, Titel und Programm kommen vom X-Server (EWMH: _NET_ACTIVE_WINDOW, _NET_CLIENT_LIST_STACKING, _NET_WM_PID).
· Knopfnamen und Passwort-Felder kommen über AT-SPI aus einem Hilfsprozess (live_atspi.py, System-Python mit „gi“).
  Hängt ein Programm, wird nur der Hilfsprozess neu gestartet – die Live-Steuerung wartet höchstens kurz.
Unter Wayland liefert X11 nichts Verlässliches; dann bleibt alles leer und live.py fragt vorsichtiger nach.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .fehler import swallowed

HELPER = Path(__file__).with_name("live_atspi.py")
TIMEOUT = 1.2


@dataclass
class Win:
    id: int = 0
    title: str = ""
    program: str = ""
    wm_class: str = ""
    pid: int = 0


# ================================================================== X11
def _display():
    from Xlib import display
    return display.Display()


_FREI: list = []            # offene Verbindungen, die gerade niemand benutzt
_FREI_LOCK = threading.Lock()


@contextlib.contextmanager
def verbunden():
    """Eine Verbindung zum X-Server, die danach für die nächste Frage bereitliegt. Sie jedes Mal neu aufzubauen dauert zehnmal
    so lange wie die Frage selbst, und der Wächter der Live-Steuerung fragt 25-mal pro Sekunde nach Maus und Esc."""
    with _FREI_LOCK:
        d = _FREI.pop() if _FREI else None
    d, gut = d or _display(), False
    try:
        yield d
        while d.pending_events():  # Meldungen, die niemand bestellt hat (neue Tastenbelegung), nicht ansammeln
            d.next_event()
        gut = True
    finally:
        with _FREI_LOCK:
            behalten = gut and not d.display.socket_error and len(_FREI) < 3
            if behalten:
                _FREI.append(d)
        if not behalten:
            with contextlib.suppress(Exception):  # schon abgerissen
                d.close()


def _wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) and not os.environ.get("DISPLAY")


def maus() -> tuple[int, int]:
    with verbunden() as d:
        p = d.screen().root.query_pointer()
        return p.root_x, p.root_y


def gedrueckt(taste: str) -> bool:
    """Ist diese Taste gerade unten? Eine einzelne Abfrage, mitgelesen wird nichts."""
    from Xlib import XK
    with verbunden() as d:
        code = d.keysym_to_keycode(XK.string_to_keysym(taste))
        return bool(code) and bool(d.query_keymap()[code // 8] & (1 << (code % 8)))


def _atom(d, name: str):
    return d.get_atom(name)  # merkt sich die Nummer, solange die Verbindung besteht


def _prop(d, win, name: str, kind=None):
    from Xlib import X
    try:
        p = win.get_full_property(_atom(d, name), kind if kind is not None else X.AnyPropertyType)
    except Exception:
        return None
    return p.value if p is not None else None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v)


def _program(pid: int) -> str:
    if not pid:
        return ""
    try:
        import psutil
        return psutil.Process(pid).name().lower()
    except Exception:
        return ""


def _pid(d, win) -> int:
    """Zu welchem Programm gehört das Fenster? Der X-Server weiß es sicher. Was ein Fenster selbst angibt, stimmt bei Flatpak-Programmen nicht."""
    from Xlib.ext import res
    try:
        got = d.res_query_client_ids([{"client": win.id, "mask": res.LocalClientPIDMask}])
        if pid := next((int(i.value[0]) for i in got.ids if i.value), 0):
            return pid
    except Exception:
        pass  # diese Auskunft gibt es hier nicht
    v = _prop(d, win, "_NET_WM_PID")
    return int(v[0]) if v is not None and len(v) else 0


def _describe(d, wid: int) -> Win:
    if not wid:
        return Win()
    win = d.create_resource_object("window", wid)
    title = _text(_prop(d, win, "_NET_WM_NAME", _atom(d, "UTF8_STRING"))) or _text(_prop(d, win, "WM_NAME"))
    try:
        cls = win.get_wm_class() or ()
    except Exception:
        cls = ()
    pid = _pid(d, win)
    return Win(wid, title, _program(pid), " ".join(c for c in cls if c).lower(), pid)


def active() -> Win:
    """Das Fenster, in das gerade getippt würde."""
    if _wayland():
        return Win()
    try:
        with verbunden() as d:
            v = _prop(d, d.screen().root, "_NET_ACTIVE_WINDOW")
            return _describe(d, int(v[0]) if v is not None and len(v) else 0)
    except Exception:
        swallowed()
        return Win()


def _hidden(d, win) -> bool:
    states = _prop(d, win, "_NET_WM_STATE")
    return states is not None and _atom(d, "_NET_WM_STATE_HIDDEN") in list(states)


def _frame_rect(d, win, root):
    """Fensterfläche auf dem Bildschirm (mit Rahmen, falls der Fenstermanager einen meldet)."""
    g = win.get_geometry()
    t = win.translate_coords(root, 0, 0)
    x, y = -t.x, -t.y
    ext = _prop(d, win, "_NET_FRAME_EXTENTS")
    if ext is not None and len(ext) == 4:
        left, right, top, bottom = (int(e) for e in ext)
        return x - left, y - top, g.width + left + right, g.height + top + bottom
    return x, y, g.width, g.height


def _sichtbar(d):
    """Alle Fenster, die auf dieser Arbeitsfläche zu sehen sind, das oberste zuerst: (Nummer, Fenster, Fläche mit Rahmen). Fehler, wenn die Fensterverwaltung nichts meldet."""
    root = d.screen().root
    stack = _prop(d, root, "_NET_CLIENT_LIST_STACKING")
    if stack is None:
        raise OSError("Fensterverwaltung meldet keine Fenster")
    current = _prop(d, root, "_NET_CURRENT_DESKTOP")
    for wid in reversed(list(stack)):
        win = d.create_resource_object("window", int(wid))
        try:
            if win.get_attributes().map_state != 2 or _hidden(d, win):  # 2 = IsViewable
                continue
            desk = _prop(d, win, "_NET_WM_DESKTOP")
            if current is not None and desk is not None and len(desk) and int(desk[0]) not in (int(current[0]), 0xFFFFFFFF):
                continue
            rect = _frame_rect(d, win, root)
        except Exception:
            continue  # gerade geschlossen
        yield int(wid), win, rect


def at(x: int, y: int) -> Win:
    """Das oberste sichtbare Programmfenster an dieser Stelle."""
    if _wayland():
        return Win()
    try:
        with verbunden() as d:
            for wid, _, (wx, wy, ww, wh) in _sichtbar(d):
                if wx <= x < wx + ww and wy <= y < wy + wh:
                    return _describe(d, wid)
    except Exception:
        swallowed()
    return Win()


def _no_shadow(d, win, rect):
    """Fenster mit eigenem Rahmen (GTK) zählen ihren durchsichtigen Schatten mit – abziehen."""
    ext = _prop(d, win, "_GTK_FRAME_EXTENTS")
    if ext is None or len(ext) != 4:
        return rect
    left, right, top, bottom = (int(e) for e in ext)
    return rect[0] + left, rect[1] + top, rect[2] - left - right, rect[3] - top - bottom


def popups() -> list[tuple[Win, tuple[int, int, int, int]]]:
    """Menüs, Aufklapplisten und Hinweise: Sie liegen über allem und stehen nicht in der Fensterliste."""
    out = []
    with verbunden() as d:
        for win in d.screen().root.query_tree().children:
            try:
                a = win.get_attributes()
                if a.map_state != 2 or not a.override_redirect:
                    continue
                w = _describe(d, win.id)
                if w.wm_class or w.pid:
                    g = win.get_geometry()
                    out.append((w, (g.x, g.y, g.width, g.height)))
            except Exception:
                continue
    return out


def bars() -> list[tuple[int, int, int, int]]:
    """Leisten am Bildschirmrand: alles, was nicht zur Arbeitsfläche gehört."""
    with verbunden() as d:
        s = d.screen()
        area = _prop(d, s.root, "_NET_WORKAREA")
        big_w, big_h = s.width_in_pixels, s.height_in_pixels
    if area is None or len(area) < 4:
        return []
    x, y, w, h = (int(v) for v in list(area)[:4])
    rects = [(0, 0, big_w, y), (0, y + h, big_w, big_h - y - h), (0, 0, x, big_h), (x + w, 0, big_w - x - w, big_h)]
    return [r for r in rects if r[2] > 0 and r[3] > 0]


def windows() -> list[tuple[Win, tuple[int, int, int, int]]]:
    """Alle nicht minimierten Fenster dieser Arbeitsfläche mit ihrer Fläche (x, y, Breite, Höhe), das oberste zuerst.
    Wirft einen Fehler, wenn das nicht geht (Wayland): Wer hier fragt, will es sicher wissen."""
    if _wayland():
        raise OSError("unter Wayland nicht möglich")
    out = []
    with verbunden() as d:
        for wid, win, rect in _sichtbar(d):
            try:
                out.append((_describe(d, wid), _no_shadow(d, win, rect)))
            except Exception:
                continue  # gerade geschlossen
        if d.display.socket_error:
            raise OSError("Verbindung zum Bildschirm abgerissen")  # sonst fehlten hier unbemerkt Fenster
    return out


def alle() -> list[tuple[Win, bool]]:
    """Wirklich alle Programmfenster, auch minimierte und auf anderen Arbeitsflächen → (Fenster, minimiert?), das zuletzt benutzte zuerst."""
    if _wayland():
        raise OSError("Fenster lassen sich unter Wayland nicht auflisten")
    out = []
    with verbunden() as d:
        for wid in reversed(list(_prop(d, d.screen().root, "_NET_CLIENT_LIST_STACKING") or [])):
            win = d.create_resource_object("window", int(wid))
            try:
                art = list(_prop(d, win, "_NET_WM_WINDOW_TYPE") or [])
                if art and art[0] in (_atom(d, "_NET_WM_WINDOW_TYPE_DESKTOP"), _atom(d, "_NET_WM_WINDOW_TYPE_DOCK")):
                    continue  # Schreibtisch und Leisten
                out.append((_describe(d, int(wid)), _hidden(d, win)))
            except Exception:
                continue  # gerade geschlossen
    return out


SHELLS = {"cinnamon", "gnome-shell", "plasmashell", "xfce4-panel", "mate-panel", "lxpanel", "lxqt-panel", "budgie-panel", "wf-panel"}


def shell() -> Win:
    """Leiste und Startmenü gehören zur Arbeitsoberfläche selbst, nicht zu einem Fenster."""
    try:
        import psutil
        for p in psutil.process_iter(["name", "uids"]):
            if (p.info["name"] or "").lower() in SHELLS and p.info["uids"] and p.info["uids"].real == os.getuid():
                return Win(0, "", p.info["name"].lower(), "", p.pid)
    except Exception:
        swallowed()
    return Win()


def _befehl(wid: int, kind: str, *data) -> None:
    """Eine Bitte an die Fensterverwaltung. Text in data steht für den Namen einer Eigenschaft."""
    if not wid:
        return
    try:
        from Xlib import X
        from Xlib.protocol import event
        with verbunden() as d:
            zahlen = [_atom(d, x) if isinstance(x, str) else int(x) & 0xFFFFFFFF for x in data]  # auch Stellen links vom Bildschirmrand
            ev = event.ClientMessage(window=d.create_resource_object("window", wid), client_type=_atom(d, kind), data=(32, (zahlen + [0] * 5)[:5]))
            d.screen().root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            d.sync()  # nicht flush(): So ist sicher, dass der Befehl angekommen ist
    except Exception:
        swallowed()


def to_front(wid: int) -> None:
    _befehl(wid, "_NET_ACTIVE_WINDOW", 2, 0, 0)  # 2 = Anfrage von einem Werkzeug wie einem Pager


def minimize(wid: int) -> None:
    _befehl(wid, "WM_CHANGE_STATE", 3)  # 3 = IconicState (ICCCM)


def close(wid: int) -> None:
    """Höflich schließen, wie ein Klick auf das X: Das Programm fragt selbst, ob noch gespeichert werden soll."""
    _befehl(wid, "_NET_CLOSE_WINDOW", 0, 2)


def maximize(wid: int, on: bool = True) -> None:
    _befehl(wid, "_NET_WM_STATE", int(on), "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ", 2)


def _platz(d, rect) -> tuple[int, int, int, int]:
    """Der freie Platz (ohne Leisten) auf dem Bildschirm, auf dem dieses Fenster zum größten Teil liegt."""
    root, s = d.screen().root, d.screen()
    x, y, w, h = rect
    area = _prop(d, root, "_NET_WORKAREA")
    ax, ay, aw, ah = (int(v) for v in list(area)[:4]) if area is not None and len(area) >= 4 else (0, 0, s.width_in_pixels, s.height_in_pixels)
    try:
        screens = [(m.x, m.y, m.width_in_pixels, m.height_in_pixels) for m in root.xrandr_get_monitors().monitors]
    except Exception:
        screens = []
    screens = screens or [(0, 0, s.width_in_pixels, s.height_in_pixels)]

    def shared(m):
        return max(0, min(x + w, m[0] + m[2]) - max(x, m[0])) * max(0, min(y + h, m[1] + m[3]) - max(y, m[1]))
    mx, my, mw, mh = max(screens, key=shared)
    left, top = max(mx, ax), max(my, ay)
    return left, top, min(mx + mw, ax + aw) - left, min(my + mh, ay + ah) - top


def half(wid: int, side: str) -> None:
    """Das Fenster auf die linke oder rechte Hälfte seines Bildschirms legen."""
    if not wid:
        return
    maximize(wid, False)  # ein großes Fenster lässt sich sonst nicht verschieben
    try:
        with verbunden() as d:
            win, root = d.create_resource_object("window", wid), d.screen().root
            x, y, w, h = _platz(d, _no_shadow(d, win, _frame_rect(d, win, root)))
            wide = w // 2
            x, w = (x, wide) if side == "left" else (x + wide, w - wide)
            shade, frame = _prop(d, win, "_GTK_FRAME_EXTENTS"), _prop(d, win, "_NET_FRAME_EXTENTS")
            if shade is not None and len(shade) == 4:  # der Schatten gehört zum Fenster, soll aber nicht mitzählen
                left, right, top, bottom = (int(v) for v in shade)
                x, y, w, h = x - left, y - top, w + left + right, h + top + bottom
            elif frame is not None and len(frame) == 4:  # die Größe gilt ohne den Rahmen der Fensterverwaltung
                left, right, top, bottom = (int(v) for v in frame)
                w, h = w - left - right, h - top - bottom
        _befehl(wid, "_NET_MOVERESIZE_WINDOW", 1 | 0xF << 8 | 2 << 12, x, y, w, h)  # 1 = gemessen an der linken oberen Ecke samt Rahmen
    except Exception:
        swallowed()


def mouse_button(down: bool, button: int = 1) -> None:
    from Xlib import X
    from Xlib.ext import xtest
    with verbunden() as d:
        xtest.fake_input(d, X.ButtonPress if down else X.ButtonRelease, button)
        d.sync()


# ================================================================== AT-SPI über den Hilfsprozess
def _python_with_gi() -> str | None:
    """Ein Python, in dem „gi“ (PyGObject) und AT-SPI vorhanden sind."""
    cands = [sys.executable, "/usr/bin/python3", shutil.which("python3") or ""]
    for exe in dict.fromkeys(c for c in cands if c and os.path.exists(c)):
        try:
            r = subprocess.run([exe, "-I", "-c", "import gi; gi.require_version('Atspi', '2.0'); from gi.repository import Atspi"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if r.returncode == 0:
                return exe
        except Exception:
            continue
    return None


class Atspi:
    """Spricht mit live_atspi.py. Jede Frage wartet höchstens TIMEOUT Sekunden."""
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.n = 0
        self.python: str | None = None
        self.pause = 0.0      # bis dahin nicht wieder versuchen: Es ging gerade nicht

    @property
    def broken(self) -> bool:
        return time.monotonic() < self.pause

    def _start(self) -> bool:
        if self.proc and self.proc.poll() is None:
            return True
        if self.broken:
            return False
        if self.python is None:
            self.python = _python_with_gi()
            if not self.python:
                self.pause = time.monotonic() + 600  # kein Python mit AT-SPI (oder der PC war gerade überlastet)
                return False
        try:
            self.proc = subprocess.Popen([self.python, "-I", str(HELPER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        except Exception:
            swallowed()
            self.pause = time.monotonic() + 60
            return False
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), name="live-atspi", daemon=True).start()
        try:
            first = json.loads(self.lines.get(timeout=5))
            if first.get("ready"):
                return True
        except Exception:
            pass
        self.close()
        self.pause = time.monotonic() + 60
        return False

    @staticmethod
    def _read(proc, lines):
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass

    def ask(self, timeout: float = TIMEOUT, **req) -> dict | None:
        with self.lock:
            if not self._start():
                return None
            self.n += 1
            req["id"] = self.n
            try:
                self.proc.stdin.write(json.dumps(req) + "\n")
                self.proc.stdin.flush()
                while True:
                    got = json.loads(self.lines.get(timeout=timeout))
                    if got.get("id") == self.n:
                        return got if got.get("ok") else None
            except (queue.Empty, OSError, ValueError):
                self.close()  # hängt oder kaputt: beim nächsten Mal frisch starten
                return None

    def close(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.close()
        except Exception:
            pass
        try:
            p.wait(0.5)
        except Exception:
            p.kill()


class Signs:
    """Nummern und Hinweise direkt auf dem Bildschirm (X11): ein Fenster nur in Form der Schilder. Klicks gehen hindurch, es bekommt nie den Fokus."""
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._run, name="live-schilder", daemon=True)
        self.t.start()

    def put(self, marks: list[dict], title: str = ""):
        self.q.put((marks, title))

    def close(self):
        self.q.put(None)
        self.t.join(2)

    def _run(self):
        try:
            self._loop()
        except Exception:
            swallowed()

    @staticmethod
    def pictures(marks: list[dict], size: tuple[int, int], title: str = "") -> list:
        """[(x, y, Bild)] – Nummern klein an der Ecke des Elements, Hinweise groß darunter, die Frage oben in der Mitte."""
        from PIL import Image, ImageDraw, ImageFont
        unit = max(1.0, size[1] / 1080)  # auf großen Bildschirmen mit viel mehr Punkten sonst winzig

        def sign(text, px, pad, h, wide):
            try:
                f = ImageFont.truetype("DejaVuSans-Bold.ttf", round(px * unit))
            except OSError:
                f = ImageFont.load_default(round(px * unit))
            while len(text) > 8 and f.getlength(text) > size[0] * 0.9:
                text = text[:-2].rstrip(" …") + "…"
            w, h = round(f.getlength(text) + pad * unit), round(h * unit)
            im = Image.new("RGB", (w, h), (16, 24, 34))
            d = ImageDraw.Draw(im)
            d.rectangle((0, 0, w - 1, h - 1), outline=(31, 178, 208), width=wide)
            d.text((w / 2, h / 2), text, font=f, fill="white", anchor="mm")
            return im

        def put(x, y, im):
            out.append((max(0, min(int(x), size[0] - im.width)), max(0, min(int(y), size[1] - im.height)), im))
        out: list = []
        for m in marks:
            if m.get("n"):
                put(m["x"], m["y"], sign(str(m["n"]), 12, 8, 18, 1))
                continue
            if text := str(m.get("text") or "")[:60]:
                im = sign(text, 17, 28, 36, 2)
                put(m["x"] - im.width // 2, m["y"] + 22 * unit, im)
            r = round(7 * unit)
            out.append((int(m["x"]) - r, int(m["y"]) - r, Image.new("RGB", (2 * r, 2 * r), (229, 72, 77))))
        if marks and title:
            im = sign(title, 16, 36, 40, 2)
            put((size[0] - im.width) // 2, 14 * unit, im)
        return out

    def _loop(self):
        from Xlib import X
        from Xlib.ext import shape
        d = _display()
        try:
            s = d.screen()
            win = s.root.create_window(0, 0, s.width_in_pixels, s.height_in_pixels, 0, s.root_depth, X.InputOutput, X.CopyFromParent,
                                       override_redirect=1, event_mask=X.ExposureMask)
            win.set_wm_name("Flexano Hinweise")
            win.set_wm_class("flexano-hinweise", "flexano-hinweise")
            win.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [])
            gc, pics, shown = win.create_gc(), [], False
            while True:
                try:
                    got = self.q.get(timeout=0.3)
                    if got is None:
                        break
                    pics = self.pictures(got[0], (s.width_in_pixels, s.height_in_pixels), got[1])
                    if pics:
                        win.shape_rectangles(shape.SO.Set, shape.SK.Bounding, 0, 0, 0, [(x, y, im.width, im.height) for x, y, im in pics])
                        if not shown:
                            win.map()
                        shown = True
                    elif shown:
                        win.unmap()
                        shown = False
                except queue.Empty:
                    pass
                while d.pending_events():
                    d.next_event()
                if shown:
                    win.raise_window()
                    for x, y, im in pics:
                        win.put_pil_image(gc, x, y, im)
                d.flush()
            win.destroy()
            d.flush()
        finally:
            d.close()
