"""Linux (X11) für die Live-Steuerung: Welches Fenster liegt wo, welches ist vorne, wie heißt der Knopf, ist das ein Passwort-Feld?

· Fenster, Titel und Programm kommen vom X-Server (EWMH: _NET_ACTIVE_WINDOW, _NET_CLIENT_LIST_STACKING, _NET_WM_PID).
· Knopfnamen und Passwort-Felder kommen über AT-SPI aus einem Hilfsprozess (live_atspi.py, System-Python mit „gi“).
  Hängt ein Programm, wird nur der Hilfsprozess neu gestartet – die Live-Steuerung wartet höchstens kurz.
Unter Wayland liefert X11 nichts Verlässliches; dann bleibt alles leer und live.py fragt vorsichtiger nach.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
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


def _atom(d, name: str):
    return d.intern_atom(name)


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


def _describe(d, wid: int) -> Win:
    if not wid:
        return Win()
    win = d.create_resource_object("window", wid)
    title = _text(_prop(d, win, "_NET_WM_NAME", _atom(d, "UTF8_STRING"))) or _text(_prop(d, win, "WM_NAME"))
    pid = _prop(d, win, "_NET_WM_PID")
    try:
        cls = win.get_wm_class() or ()
    except Exception:
        cls = ()
    pid = int(pid[0]) if pid is not None and len(pid) else 0
    return Win(wid, title, _program(pid), " ".join(c for c in cls if c).lower(), pid)


def active() -> Win:
    """Das Fenster, in das gerade getippt würde."""
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        return Win()
    d = _display()
    try:
        v = _prop(d, d.screen().root, "_NET_ACTIVE_WINDOW")
        return _describe(d, int(v[0]) if v is not None and len(v) else 0)
    except Exception:
        swallowed()
        return Win()
    finally:
        d.close()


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


def at(x: int, y: int) -> Win:
    """Das oberste sichtbare Programmfenster an dieser Stelle."""
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        return Win()
    d = _display()
    try:
        root = d.screen().root
        stack = _prop(d, root, "_NET_CLIENT_LIST_STACKING")
        if stack is None:
            return Win()
        current = _prop(d, root, "_NET_CURRENT_DESKTOP")
        for wid in reversed(list(stack)):  # oben zuerst
            win = d.create_resource_object("window", int(wid))
            try:
                if win.get_attributes().map_state != 2 or _hidden(d, win):  # 2 = IsViewable
                    continue
                desk = _prop(d, win, "_NET_WM_DESKTOP")
                if current is not None and desk is not None and len(desk) and int(desk[0]) not in (int(current[0]), 0xFFFFFFFF):
                    continue
                wx, wy, ww, wh = _frame_rect(d, win, root)
            except Exception:
                continue
            if wx <= x < wx + ww and wy <= y < wy + wh:
                return _describe(d, int(wid))
        return Win()
    except Exception:
        swallowed()
        return Win()
    finally:
        d.close()


def _no_shadow(d, win, rect):
    """Fenster mit eigenem Rahmen (GTK) zählen ihren durchsichtigen Schatten mit – abziehen."""
    ext = _prop(d, win, "_GTK_FRAME_EXTENTS")
    if ext is None or len(ext) != 4:
        return rect
    left, right, top, bottom = (int(e) for e in ext)
    return rect[0] + left, rect[1] + top, rect[2] - left - right, rect[3] - top - bottom


def popups() -> list[tuple[Win, tuple[int, int, int, int]]]:
    """Menüs, Aufklapplisten und Hinweise: Sie liegen über allem und stehen nicht in der Fensterliste."""
    d = _display()
    try:
        root, out = d.screen().root, []
        for win in root.query_tree().children:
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
    finally:
        d.close()


def bars() -> list[tuple[int, int, int, int]]:
    """Leisten am Bildschirmrand: alles, was nicht zur Arbeitsfläche gehört."""
    d = _display()
    try:
        s = d.screen()
        area = _prop(d, s.root, "_NET_WORKAREA")
        if area is None or len(area) < 4:
            return []
        x, y, w, h = (int(v) for v in list(area)[:4])
        big_w, big_h = s.width_in_pixels, s.height_in_pixels
        rects = [(0, 0, big_w, y), (0, y + h, big_w, big_h - y - h), (0, 0, x, big_h), (x + w, 0, big_w - x - w, big_h)]
        return [r for r in rects if r[2] > 0 and r[3] > 0]
    finally:
        d.close()


def windows() -> list[tuple[Win, tuple[int, int, int, int]]]:
    """Alle nicht minimierten Fenster dieser Arbeitsfläche mit ihrer Fläche (x, y, Breite, Höhe), das oberste zuerst.
    Wirft einen Fehler, wenn das nicht geht (Wayland): Wer hier fragt, will es sicher wissen."""
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        raise OSError("unter Wayland nicht möglich")
    d = _display()
    try:
        root = d.screen().root
        stack = _prop(d, root, "_NET_CLIENT_LIST_STACKING")
        if stack is None:
            raise OSError("Fensterverwaltung meldet keine Fenster")
        current, out = _prop(d, root, "_NET_CURRENT_DESKTOP"), []
        for wid in reversed(list(stack)):
            win = d.create_resource_object("window", int(wid))
            try:
                if win.get_attributes().map_state != 2 or _hidden(d, win):
                    continue
                desk = _prop(d, win, "_NET_WM_DESKTOP")
                if current is not None and desk is not None and len(desk) and int(desk[0]) not in (int(current[0]), 0xFFFFFFFF):
                    continue
                out.append((_describe(d, int(wid)), _no_shadow(d, win, _frame_rect(d, win, root))))
            except Exception:
                continue  # gerade geschlossen
        return out
    finally:
        d.close()


def alle() -> list[tuple[Win, bool]]:
    """Wirklich alle Programmfenster, auch minimierte und auf anderen Arbeitsflächen → (Fenster, minimiert?), das zuletzt benutzte zuerst."""
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        raise OSError("Fenster lassen sich unter Wayland nicht auflisten")
    d = _display()
    try:
        root, out = d.screen().root, []
        for wid in reversed(list(_prop(d, root, "_NET_CLIENT_LIST_STACKING") or [])):
            win = d.create_resource_object("window", int(wid))
            try:
                art = list(_prop(d, win, "_NET_WM_WINDOW_TYPE") or [])
                if art and art[0] in (_atom(d, "_NET_WM_WINDOW_TYPE_DESKTOP"), _atom(d, "_NET_WM_WINDOW_TYPE_DOCK")):
                    continue  # Schreibtisch und Leisten
                out.append((_describe(d, int(wid)), _hidden(d, win)))
            except Exception:
                continue  # gerade geschlossen
        return out
    finally:
        d.close()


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


def _client_message(d, wid: int, kind: str, data: list[int]):
    from Xlib import X
    from Xlib.protocol import event
    root = d.screen().root
    ev = event.ClientMessage(window=d.create_resource_object("window", wid), client_type=_atom(d, kind), data=(32, (data + [0] * 5)[:5]))
    root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.sync()  # nicht flush(): Wird die Verbindung danach sofort geschlossen, ging der Befehl manchmal verloren


def to_front(wid: int) -> None:
    if not wid:
        return
    d = _display()
    try:
        from Xlib import X
        _client_message(d, wid, "_NET_ACTIVE_WINDOW", [2, X.CurrentTime, 0])  # 2 = Anfrage von einem Werkzeug wie einem Pager
    except Exception:
        swallowed()
    finally:
        d.close()


def minimize(wid: int) -> None:
    if not wid:
        return
    d = _display()
    try:
        _client_message(d, wid, "WM_CHANGE_STATE", [3])  # 3 = IconicState (ICCCM)
    except Exception:
        swallowed()
    finally:
        d.close()


def close(wid: int) -> None:
    """Höflich schließen, wie ein Klick auf das X: Das Programm fragt selbst, ob noch gespeichert werden soll."""
    if not wid:
        return
    d = _display()
    try:
        from Xlib import X
        _client_message(d, wid, "_NET_CLOSE_WINDOW", [X.CurrentTime, 2])
    except Exception:
        swallowed()
    finally:
        d.close()


def maximize(wid: int) -> None:
    if not wid:
        return
    d = _display()
    try:
        _client_message(d, wid, "_NET_WM_STATE", [1, _atom(d, "_NET_WM_STATE_MAXIMIZED_VERT"), _atom(d, "_NET_WM_STATE_MAXIMIZED_HORZ"), 2])  # 1 = einschalten
    except Exception:
        swallowed()
    finally:
        d.close()


def mouse_button(down: bool, button: int = 1) -> None:
    from Xlib import X
    from Xlib.ext import xtest
    d = _display()
    try:
        xtest.fake_input(d, X.ButtonPress if down else X.ButtonRelease, button)
        d.sync()
    finally:
        d.close()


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
        self.broken = False   # kein Python mit AT-SPI vorhanden → nicht immer wieder versuchen

    def _start(self) -> bool:
        if self.proc and self.proc.poll() is None:
            return True
        if self.broken:
            return False
        if self.python is None:
            self.python = _python_with_gi()
            if not self.python:
                self.broken = True
                return False
        try:
            self.proc = subprocess.Popen([self.python, "-I", str(HELPER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        except Exception:
            swallowed()
            self.broken = True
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
        self.broken = True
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

    def put(self, marks: list[dict]):
        self.q.put(marks)

    def close(self):
        self.q.put(None)
        self.t.join(2)

    def _run(self):
        try:
            self._loop()
        except Exception:
            swallowed()

    @staticmethod
    def pictures(marks: list[dict], size: tuple[int, int]) -> list:
        """[(x, y, Bild)] – Nummern klein an der Ecke des Elements, Hinweise groß darunter."""
        from PIL import Image, ImageDraw, ImageFont

        def font(px):
            try:
                return ImageFont.truetype("DejaVuSans-Bold.ttf", px)
            except OSError:
                return ImageFont.load_default(px)
        out = []
        for m in marks:
            text = str(m.get("n") or m.get("text") or "")[:60]
            f = font(12 if m.get("n") else 17)
            w, h = round(f.getlength(text)) + (8 if m.get("n") else 28), 18 if m.get("n") else 36
            im = Image.new("RGB", (w, h), (16, 24, 34))
            d = ImageDraw.Draw(im)
            d.rectangle((0, 0, w - 1, h - 1), outline=(31, 178, 208), width=1 if m.get("n") else 2)
            d.text((w / 2, h / 2), text, font=f, fill="white", anchor="mm")
            x, y = (m["x"], m["y"]) if m.get("n") else (m["x"] - w // 2, m["y"] + 22)
            out.append((max(0, min(int(x), size[0] - w)), max(0, min(int(y), size[1] - h)), im))
            if not m.get("n"):
                dot = Image.new("RGB", (14, 14), (229, 72, 77))
                out.append((int(m["x"]) - 7, int(m["y"]) - 7, dot))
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
                    pics = self.pictures(got, (s.width_in_pixels, s.height_in_pixels))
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
