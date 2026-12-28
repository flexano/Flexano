"""Bildschirm, Maus und Tastatur für die Live-Steuerung (live.py) – die Schicht direkt am Betriebssystem.

Windows und Linux (X11) sagen uns unabhängig von der KI, wie der Knopf unter der Maus wirklich heißt, ob ein Feld ein
Passwort-Feld ist und welches Fenster vorne ist (Linux: live_linux.py, Knopfnamen über AT-SPI). Nur unter Windows wird
direkt auf den Bildschirm gezeichnet; macOS und Linux zeigen die Markierungen im Dashboard-Bild.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
import math
import os
import queue
import tempfile
import threading
import time
from dataclasses import dataclass

from . import osapi
from .fehler import swallowed

WIN = osapi.IS_WIN


class TakenOver(Exception):
    """Der Mensch hat die Maus genommen, während Flexano sie bewegen wollte – dann wird nicht geklickt."""


@dataclass
class Element:
    """Was an einer Stelle des Bildschirms wirklich liegt. known=False: Das System konnte es nicht sagen."""
    name: str = ""
    window: str = ""
    program: str = ""
    password: bool = False
    known: bool = False
    wm_class: str = ""   # Linux: Fensterklasse (z. B. „gnome-terminal-server gnome-terminal“, bei Flexano „flexano flexano“)
    control: str = ""    # Name des Bedienelements an dieser Stelle (Knopf, Link, Feld …)
    role: str = ""       # seine Art – leer: Dort liegt nichts, was sich bedienen lässt


# ================================================================== Windows
if WIN:
    from ctypes import wintypes as W

    U, G, K = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("kernel32")
    OLE, OLEAUT = ctypes.WinDLL("ole32"), ctypes.WinDLL("oleaut32")
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    U.WindowFromPoint.argtypes, U.WindowFromPoint.restype = [W.POINT], W.HWND
    U.GetAncestor.argtypes, U.GetAncestor.restype = [W.HWND, W.UINT], W.HWND
    U.GetForegroundWindow.restype = W.HWND
    U.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    U.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    U.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    U.SetForegroundWindow.argtypes = [W.HWND]
    U.IsWindow.argtypes = [W.HWND]
    U.DefWindowProcW.argtypes, U.DefWindowProcW.restype = [W.HWND, W.UINT, W.WPARAM, W.LPARAM], LRESULT
    U.GetAsyncKeyState.restype = ctypes.c_short
    U.GetDC.argtypes, U.GetDC.restype = [W.HWND], W.HDC
    U.ReleaseDC.argtypes = [W.HWND, W.HDC]
    U.DestroyWindow.argtypes = [W.HWND]
    G.CreateCompatibleDC.argtypes, G.CreateCompatibleDC.restype = [W.HDC], W.HDC
    G.SelectObject.argtypes, G.SelectObject.restype = [W.HDC, W.HGDIOBJ], W.HGDIOBJ
    G.DeleteObject.argtypes, G.DeleteDC.argtypes = [W.HGDIOBJ], [W.HDC]
    OLEAUT.SysFreeString.argtypes = [ctypes.c_void_p]

    def _title(h) -> str:
        b = ctypes.create_unicode_buffer(400)
        U.GetWindowTextW(h, b, 400)
        return b.value

    def _program(h) -> str:
        pid = W.DWORD()
        U.GetWindowThreadProcessId(h, ctypes.byref(pid))
        try:
            import psutil
            return psutil.Process(pid.value).name().lower()
        except Exception:
            return ""

    class _Guid(ctypes.Structure):
        _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]

    def _guid(s: str) -> _Guid:
        g = _Guid()
        OLE.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
        return g

    def _com(ptr, index: int, *types):
        """Methode Nr. index einer COM-Schnittstelle."""
        table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])

    _UIA = threading.local()

    def _uia():
        if not getattr(_UIA, "ptr", None):
            OLE.CoInitializeEx(None, 0)
            p = ctypes.c_void_p()
            clsid, iid = _guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}"), _guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")
            if OLE.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(p)) or not p.value:
                raise OSError("UI-Automation nicht verfügbar")
            _UIA.ptr = p
        return _UIA.ptr

    def _describe(el: ctypes.c_void_p) -> tuple[str, bool]:
        s, pw = ctypes.c_void_p(), W.BOOL()
        _com(el, 23, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(s))       # CurrentName
        name = ctypes.wstring_at(s.value) if s.value else ""
        if s.value:
            OLEAUT.SysFreeString(s)
        ok = _com(el, 35, ctypes.POINTER(W.BOOL))(el, ctypes.byref(pw)) == 0      # CurrentIsPassword
        _com(el, 2)(el)                                                            # Release
        return name, bool(ok and pw.value)

    def _uia_at(x: int, y: int) -> tuple[str, bool]:
        p, el = _uia(), ctypes.c_void_p()
        if _com(p, 7, W.POINT, ctypes.POINTER(ctypes.c_void_p))(p, W.POINT(x, y), ctypes.byref(el)) or not el.value:
            raise OSError("kein Element")
        return _describe(el)

    def _uia_focus() -> tuple[str, bool]:
        p, el = _uia(), ctypes.c_void_p()
        if _com(p, 8, ctypes.POINTER(ctypes.c_void_p))(p, ctypes.byref(el)) or not el.value:
            raise OSError("kein Fokus")
        return _describe(el)


    # ---- Liste für Stufe 2 – UNGETESTET auf echtem Windows
    _UIA_KINDS = {50000: "push button", 50002: "check box", 50003: "combo box", 50004: "entry", 50005: "link", 50007: "list item", 50011: "menu item",
                  50013: "radio button", 50015: "slider", 50016: "spin button", 50019: "page tab", 50024: "tree item", 50029: "table cell", 50031: "push button"}
    _UIA_LIST = {"token": 0, "items": []}

    def _uia_item(el) -> dict | None:
        """Beschreibt ein Element, ohne es freizugeben. Feldinhalte (Wert) werden nicht gelesen."""
        kind, off, on, foc, r = ctypes.c_int(), W.BOOL(), W.BOOL(), W.BOOL(), W.RECT()
        if _com(el, 21, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(kind)) or kind.value not in _UIA_KINDS:
            return None
        if _com(el, 38, ctypes.POINTER(W.BOOL))(el, ctypes.byref(off)) or off.value or _com(el, 43, ctypes.POINTER(W.RECT))(el, ctypes.byref(r)):
            return None
        if r.right - r.left < 4 or r.bottom - r.top < 4:
            return None
        _com(el, 28, ctypes.POINTER(W.BOOL))(el, ctypes.byref(on))
        _com(el, 26, ctypes.POINTER(W.BOOL))(el, ctypes.byref(foc))
        _com(el, 1)(el)  # AddRef: _describe gibt am Ende einmal frei
        name, pw = _describe(el)
        return {"name": name[:300], "role": "password text" if pw else _UIA_KINDS[kind.value], "password": pw,
                "states": (["focused"] if foc.value else []) + ([] if on.value else ["disabled"]), "rect": (r.left, r.top, r.right - r.left, r.bottom - r.top)}

    def _uia_role_at(x: int, y: int) -> str:
        p, el, kind = _uia(), ctypes.c_void_p(), ctypes.c_int()
        if _com(p, 7, W.POINT, ctypes.POINTER(ctypes.c_void_p))(p, W.POINT(x, y), ctypes.byref(el)) or not el.value:
            return ""
        _com(el, 21, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(kind))
        _com(el, 2)(el)
        return _UIA_KINDS.get(kind.value, "")

    def _uia_list(h) -> dict:
        p, root, cond, arr, n = _uia(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()
        ptr = ctypes.POINTER(ctypes.c_void_p)
        for old in _UIA_LIST["items"]:
            _com(old, 2)(old)
        _UIA_LIST["items"] = []
        if _com(p, 6, W.HWND, ptr)(p, h, ctypes.byref(root)) or not root.value:
            raise OSError("kein Fenster")
        _com(p, 18, ptr)(p, ctypes.byref(cond))
        if _com(root, 6, ctypes.c_int, ctypes.c_void_p, ptr)(root, 4, cond, ctypes.byref(arr)) or not arr.value:
            raise OSError("keine Liste")
        _com(arr, 3, ctypes.POINTER(ctypes.c_int))(arr, ctypes.byref(n))
        items, unnamed = [], 0
        for i in range(min(n.value, 2000)):
            el = ctypes.c_void_p()
            if _com(arr, 4, ctypes.c_int, ptr)(arr, i, ctypes.byref(el)) or not el.value:
                continue
            d = _uia_item(el)
            if d and (d["name"] or d["role"] in ("entry", "password text")):
                items.append({"i": len(items) + 1, **d})
                _UIA_LIST["items"].append(el)
            else:
                unnamed += bool(d)
                _com(el, 2)(el)
        for x in (arr, cond, root):
            _com(x, 2)(x)
        _UIA_LIST["token"] += 1
        return {"token": _UIA_LIST["token"], "items": items, "unnamed": unnamed}

    def _uia_check(token: int, i: int) -> dict | None:
        if token != _UIA_LIST["token"] or not 1 <= i <= len(_UIA_LIST["items"]):
            return None
        d = _uia_item(_UIA_LIST["items"][i - 1])
        if not d:
            return None
        x, y = d["rect"][0] + d["rect"][2] // 2, d["rect"][1] + d["rect"][3] // 2
        name, _ = _uia_at(x, y)
        return {**d, "x": x, "y": y} if not name or not d["name"] or name in d["name"] or d["name"] in name else None


_ASK = concurrent.futures.ThreadPoolExecutor(1, "live-element")


def _ask(fn, *a, timeout: float = 1.2):
    """Hängende Programme dürfen uns nicht mit anhalten."""
    global _ASK
    try:
        return _ASK.submit(fn, *a).result(timeout)
    except concurrent.futures.TimeoutError:
        _ASK = concurrent.futures.ThreadPoolExecutor(1, "live-element")
        return None
    except Exception:
        return None


# ================================================================== Der Schreibtisch
class Desk:
    def __init__(self):
        self.area = (0, 0, 0, 0)     # links, oben, Breite, Höhe des zuletzt aufgenommenen Bildschirms (Maus-Einheiten)
        self.expected = None         # wo die Maus nach unserer letzten Bewegung stehen muss
        self.last_input = 0.0        # wann wir zuletzt selbst geklickt/getippt haben
        self.overlay = None
        self.own_esc = False         # wir drücken gerade selbst Esc
        self.moving = False          # Flexano bewegt die Maus gerade selbst (dann vergleicht der Wächter nicht)
        self._conn, self._hold, self._owner = None, False, 0  # Linux: Verbindung während einer Mausbewegung
        self.atspi = None            # Linux: Hilfsprozess für Knopfnamen (live_linux.Atspi)
        if WIN:
            try:  # echte Pixel, auch bei 125 % Skalierung – sonst klickt man daneben
                ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
            except Exception:
                swallowed()

    # ---------------------------------------------------------------- sehen
    def _monitor(self, screens: list[dict]) -> dict:
        """Der Bildschirm, auf dem das vordere Fenster (zum größten Teil) liegt, sonst der Hauptbildschirm."""
        main = next((m for m in screens if m["left"] == 0 and m["top"] == 0), screens[0])
        if len(screens) < 2:
            return main
        try:
            front = self.window()
            x, y, w, h = next(r for win, r in self.windows() if win.id == front)
        except Exception:
            return main  # kein Fenster vorne, oder das System sagt es nicht

        def shared(m):
            return max(0, min(x + w, m["left"] + m["width"]) - max(x, m["left"])) * max(0, min(y + h, m["top"] + m["height"]) - max(y, m["top"]))
        best = max(screens, key=shared)
        return best if shared(best) else main

    def capture(self):
        """Der Bildschirm, um den es geht, als Pillow-Bild (wird nirgends gespeichert)."""
        from PIL import Image
        try:
            import mss
            with mss.mss() as s:
                m = self._monitor(s.monitors[1:] or s.monitors)
                self.area = (m["left"], m["top"], m["width"], m["height"])
                shot = s.grab(m)
                return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception:
            if not osapi.IS_LINUX:
                raise
        fd, path = tempfile.mkstemp(suffix=".png")  # Wayland: nur über das System-Werkzeug
        os.close(fd)
        try:
            osapi.screenshot(path)
            with Image.open(path) as im:
                im = im.convert("RGB")
            self.area = (0, 0, *im.size)
            return im
        finally:
            os.unlink(path)

    def cursor(self) -> tuple[int, int]:
        if WIN:
            p = W.POINT()
            U.GetCursorPos(ctypes.byref(p))
            return p.x, p.y
        if osapi.IS_LINUX:
            if self._hold and threading.get_ident() == self._owner:
                p = self._link().screen().root.query_pointer()
                return p.root_x, p.root_y
            from .live_linux import maus
            return maus()
        from pynput import mouse
        x, y = mouse.Controller().position
        return int(x), int(y)

    def taken_over(self) -> bool:
        """Hat der Mensch die Maus bewegt? Während Flexanos eigener Bewegung nicht fragen: Unter Linux dauert ein Schritt
        einige Millisekunden, und die Maus hängt kurz hinter dem Ziel her. Geprüft wird dann am Ende der Bewegung (_go)."""
        if not self.expected or self.moving:
            return False
        return self._off()

    def _off(self) -> bool:
        x, y = self.cursor()
        return math.hypot(x - self.expected[0], y - self.expected[1]) > 30

    def esc(self) -> bool:
        """Wurde Esc gedrückt? (Einzelne Abfrage – es wird nichts mitgelesen.)"""
        try:
            if WIN:
                down = bool(U.GetAsyncKeyState(0x1B) & 0x8001)  # immer abfragen: das löscht auch die Notiz „wurde gedrückt“
                return down and not self.own_esc
            if osapi.IS_MAC:
                import Quartz
                return bool(Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateHIDSystemState, 53))
            from .live_linux import gedrueckt
            return gedrueckt("Escape") and not self.own_esc
        except Exception:
            return False

    # ---------------------------------------------------------------- nachsehen, was da ist
    def _ax(self):
        if self.atspi is None:
            from .live_linux import Atspi
            self.atspi = Atspi()
        return self.atspi

    def _linux(self, w, got) -> Element:
        got = got or {}
        return Element(got.get("name", ""), w.title, w.program, bool(got.get("password")), bool(got),
                       w.wm_class, got.get("control", ""), got.get("control_role", ""))

    def element(self, x: int, y: int) -> Element:
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.at(x, y)
            if not w.id:  # Leiste, Startmenü, Schreibtisch
                w = live_linux.shell()
            return self._linux(w, self._ax().ask(op="at", x=int(x), y=int(y), pid=w.pid, title=w.title) if w.pid else None)
        if not WIN:
            return Element()
        h = U.GetAncestor(U.WindowFromPoint(W.POINT(x, y)), 2)
        got = _ask(_uia_at, x, y)
        role = (_ask(_uia_role_at, x, y) or "") if got else ""
        return Element(got[0] if got else "", _title(h), _program(h), bool(got and got[1]), got is not None, control=got[0] if role else "", role=role)

    def focus(self) -> Element:
        """Fenster und Feld, in das gerade getippt würde."""
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.active()
            return self._linux(w, self._ax().ask(op="focus", pid=w.pid, title=w.title) if w.id else None)
        if not WIN:
            return Element()
        h = U.GetForegroundWindow()
        got = _ask(_uia_focus)
        return Element(got[0] if got else "", _title(h), _program(h), bool(got and got[1]), got is not None)

    def controls(self) -> dict | None:
        """Sichtbare Knöpfe und Felder des vorderen Fensters: {"win", "token", "items": [{i, name, role, password, states, rect}], "unnamed"} – oder None."""
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.active()
            got = self._ax().ask(timeout=3.0, op="list", pid=w.pid, title=w.title) if w.id and w.pid else None
            return {**got, "win": w} if got else None
        if WIN:
            from .live_linux import Win
            h = U.GetForegroundWindow()
            got = _ask(_uia_list, h, timeout=3.0)
            return {**got, "win": Win(h, _title(h), _program(h))} if got else None
        return None

    def text(self) -> str:
        """Sichtbarer Text des vorderen Fensters – leer, wenn das Programm ihn nicht hergibt. Unter Windows nur die Namen seiner Elemente."""
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.active()
            got = self._ax().ask(timeout=4.0, op="read", pid=w.pid, title=w.title) if w.id and w.pid else None
            return str((got or {}).get("text") or "")
        got = self.controls()
        return "\n".join(i["name"] for i in got["items"] if i["name"] and not i["password"])[:6000] if got else ""

    def holds(self, *texts: str) -> bool | None:
        """Steht im aktiven Feld wirklich einer dieser eben getippten Texte? None: nicht festzustellen."""
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.active()
            got = self._ax().ask(timeout=3.0, op="holds", pid=w.pid, title=w.title, texts=list(texts)) if w.id and w.pid else None
            return bool(got.get("right")) if got else None
        return None

    def mine(self, text: str) -> tuple[str, bool, bool]:
        """Steht im aktiven Feld noch, was Flexano dort getippt hat? („all“, „part“ = jetzt markiert, „empty“, „other“ oder leer = nicht festzustellen; einzeilig? steht direkt vor der Schreibmarke ein Zeichen, das kein Leerzeichen ist?)"""
        if osapi.IS_LINUX:
            from . import live_linux
            w = live_linux.active()
            got = self._ax().ask(timeout=3.0, op="mine", pid=w.pid, title=w.title, text=text) if w.id and w.pid else None
            return (str(got.get("where") or ""), bool(got.get("single")), bool(got.get("joined"))) if got else ("", False, False)
        return "", False, False

    def control(self, listing: dict, i: int) -> dict | None:
        """Element i aus dieser Liste direkt vor dem Klick nochmal prüfen: gleicher Name, gleiche Art, sichtbar, nichts darüber.
        {"name", "role", "password", "x", "y"} – oder None, dann wird nicht geklickt."""
        old = next((o for o in listing["items"] if o["i"] == i), None)
        if old is None:
            return None
        if osapi.IS_LINUX:
            from . import live_linux
            got = self._ax().ask(op="check", token=listing["token"], i=i)
            if not got:
                return None
            if not got.get("hit"):  # offene Menüs sind eigene Fenster ganz oben, die Barrierefreiheit findet sie über die Stelle nicht
                def inside(r):
                    return r[0] <= got["x"] < r[0] + r[2] and r[1] <= got["y"] < r[1] + r[3]
                if "menu item" not in got["role"] or not any(w.pid == listing["win"].pid and inside(r) for w, r in live_linux.popups()):
                    return None
            w = live_linux.at(got["x"], got["y"])  # ein anderes Programm darüber?
            if w.id and w.id != listing["win"].id and w.pid != listing["win"].pid:
                return None
        elif WIN:
            got = _ask(_uia_check, listing["token"], i)
        else:
            return None
        return got if got and got["name"] == old["name"] and got["role"] == old["role"] else None

    def window(self):
        if osapi.IS_LINUX:
            from . import live_linux
            return live_linux.active().id or None
        return U.GetForegroundWindow() if WIN else None

    def windows(self) -> list:
        """Alle sichtbaren (nicht minimierten) Fenster als [(Win, (x, y, Breite, Höhe))], das oberste zuerst. Fehler, wenn das System es nicht sagt."""
        from .live_linux import Win
        if osapi.IS_LINUX:
            from . import live_linux
            return live_linux.windows()
        if not WIN:
            raise OSError("hier nicht möglich")
        out = []  # UNGETESTET auf echtem Windows

        def each(h, _):
            r = W.RECT()
            if U.IsWindowVisible(W.HWND(h)) and not U.IsIconic(W.HWND(h)) and U.GetWindowRect(W.HWND(h), ctypes.byref(r)) and r.right > r.left and _title(h):
                out.append((Win(h, _title(h), _program(h)), (r.left, r.top, r.right - r.left, r.bottom - r.top)))
            return True
        U.EnumWindows(ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)(each), 0)
        return out

    def popups(self) -> list:
        """Offene Menüs und Aufklapplisten wie windows(). Unter Windows stehen sie schon dort."""
        if osapi.IS_LINUX:
            from . import live_linux
            return live_linux.popups()
        return []

    def bars(self) -> list:
        """Leisten am Bildschirmrand als (x, y, Breite, Höhe)."""
        if osapi.IS_LINUX:
            from . import live_linux
            return live_linux.bars()
        if not WIN:
            return []
        out = []  # UNGETESTET auf echtem Windows
        for cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            h, r = U.FindWindowW(cls, None), W.RECT()
            if h and U.GetWindowRect(W.HWND(h), ctypes.byref(r)):
                out.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return out

    def to_front(self, h) -> None:
        if osapi.IS_LINUX and h:
            from . import live_linux
            live_linux.to_front(h)
        elif WIN and h and U.IsWindow(h):
            U.ShowWindow(h, 9) if U.IsIconic(W.HWND(h)) else None
            U.SetForegroundWindow(h)

    def minimize(self, h) -> None:
        if osapi.IS_LINUX and h:
            from . import live_linux
            live_linux.minimize(h)
        elif WIN and h:
            U.ShowWindow(h, 6)

    def close(self, h) -> None:
        """Wie ein Klick auf das X – das Programm fragt selbst nach, wenn etwas nicht gespeichert ist."""
        if osapi.IS_LINUX and h:
            from . import live_linux
            live_linux.close(h)
        elif WIN and h:
            U.PostMessageW(W.HWND(h), 0x0010, 0, 0)  # WM_CLOSE, UNGETESTET auf echtem Windows

    def maximize(self, h) -> None:
        if osapi.IS_LINUX and h:
            from . import live_linux
            live_linux.maximize(h)
        elif WIN and h:
            U.ShowWindow(h, 3)

    def half(self, h, side: str) -> None:
        """Auf die linke oder rechte Hälfte des Bildschirms legen (side: left/right)"""
        if osapi.IS_LINUX and h:
            from . import live_linux
            live_linux.half(h, side)
        elif WIN and h:  # UNGETESTET auf echtem Windows
            U.ShowWindow(h, 9)
            info = (ctypes.c_long * 10)(40)  # MONITORINFO: Größe, ganzer Bildschirm, Platz ohne Taskleiste, Art
            U.MonitorFromWindow.restype = W.HANDLE
            if not U.GetMonitorInfoW(W.HANDLE(U.MonitorFromWindow(W.HWND(h), 2)), ctypes.byref(info)):
                return
            left, top, right, bottom = info[5:9]
            full, seen = W.RECT(), W.RECT()  # Windows rechnet einen unsichtbaren Rand mit, sonst bliebe zwischen den Fenstern eine Lücke
            U.GetWindowRect(W.HWND(h), ctypes.byref(full))
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(W.HWND(h), 9, ctypes.byref(seen), ctypes.sizeof(seen)):
                seen = full
            wide = (right - left) // 2
            x, w = (left, wide) if side == "left" else (left + wide, right - left - wide)
            dl, dr, db = seen.left - full.left, full.right - seen.right, full.bottom - seen.bottom
            U.SetWindowPos(W.HWND(h), None, x - dl, top, w + dl + dr, bottom - top + db, 0x0014)  # ohne nach vorne zu holen

    # ---------------------------------------------------------------- handeln
    def _go(self, x: int, y: int, steps: int = 6, pause: float = 0.012):
        """Maus sichtbar gleiten lassen (kurz), damit man folgen kann. Steht die Maus vorher oder nachher nicht dort, wo Flexano
        sie hingesetzt hat, hat der Mensch eingegriffen: TakenOver, und es wird nicht geklickt."""
        if self.expected and self._off():
            raise TakenOver(f"erwartet {self.expected}, Maus bei {self.cursor()}")
        self.moving = True
        try:
            self._owner, self._hold = threading.get_ident(), True  # eine Verbindung für die ganze Bewegung – eine neue pro Schritt kostete eine halbe Sekunde je Klick
            x0, y0 = self.cursor()
            for i in range(1, steps + 1):
                if i > 1 and self._off():
                    raise TakenOver(f"erwartet {self.expected}, Maus bei {self.cursor()}")
                p = (round(x0 + (x - x0) * i / steps), round(y0 + (y - y0) * i / steps))
                self._mouse("move", *p)
                self.expected = p
                time.sleep(pause)
            if self._off():
                raise TakenOver(f"erwartet {self.expected}, Maus bei {self.cursor()}")
        finally:
            self.moving = self._hold = False
            d, self._conn = self._conn, None
            if d is not None:
                d.close()

    def _link(self):
        """X11-Verbindung der laufenden Bewegung."""
        if self._conn is None:
            from .pc import _x
            self._conn = _x()
        return self._conn

    def _mouse(self, action, x=None, y=None, button="left", amount=3):
        self.last_input = time.time()
        if osapi.IS_LINUX:
            if action == "move" and self._hold:
                from Xlib import X
                from Xlib.ext import xtest
                d = self._link()
                xtest.fake_input(d, X.MotionNotify, x=int(x), y=int(y))
                return d.sync()
            from .pc import _mouse
            if action in ("scroll", "scroll_up"):
                action, amount = "scroll", amount if action == "scroll_up" else -amount
            return _mouse(action, x, y, {"left": 1, "middle": 2, "right": 3}[button], amount)
        return osapi.mouse(action, x, y, button, amount)

    def click(self, x: int, y: int, button="left", double=False):
        self._go(x, y)
        self._mouse("double" if double else "click", x, y, button)

    def drag(self, x: int, y: int, x2: int, y2: int):
        self._go(x, y)
        if osapi.IS_LINUX:
            from .live_linux import mouse_button
            self.last_input = time.time()
            mouse_button(True)
            try:  # langsam und in kleinen Schritten, sonst beginnt das Ziehen in Browsern und Dateimanagern gar nicht erst
                time.sleep(0.12)
                self._go(x + 6, y + 6, 3, 0.03)
                self._go(x2, y2, 20, 0.02)
                self._go(x2 + 2, y2 + 2, 2, 0.05)  # kurz über dem Ziel wackeln: das Ziel merkt, dass etwas darüber ist
                self._go(x2, y2, 2, 0.05)
                time.sleep(0.25)
            finally:
                mouse_button(False)
                self.last_input = time.time()
            return
        from pynput import mouse
        c = mouse.Controller()
        c.press(mouse.Button.left)
        try:
            time.sleep(0.06)
            self._go(x2, y2)
            time.sleep(0.06)
        finally:
            c.release(mouse.Button.left)

    def scroll(self, x: int, y: int, amount: int):
        self._go(x, y)
        self._mouse("scroll_up" if amount < 0 else "scroll", x, y, "left", abs(amount))

    def press(self, listing: dict, i: int) -> bool:
        """Element i auslösen (Feld: Fokus setzen), ohne die Maus zu bewegen. False: Das Programm kann das nicht."""
        if not osapi.IS_LINUX:  # Windows: noch nicht gebaut
            return False
        self.last_input = time.time()
        ok = bool(self._ax().ask(op="press", token=listing["token"], i=i))
        self.last_input = time.time()
        return ok

    def type(self, text: str):
        self.last_input = time.time()
        if osapi.IS_LINUX:
            from .pc import _type
            _type(text)
        else:
            osapi.type_text(text)
        self.last_input = time.time()

    def key(self, combo: str):
        self.last_input = time.time()
        self.own_esc = "esc" in combo.lower()  # unser eigenes Esc ist kein Stopp
        try:
            if osapi.IS_LINUX:
                from .pc import _press_combo
                _press_combo(combo)
            else:
                osapi.key_combo(combo)
            if self.own_esc:
                time.sleep(0.05)
                self.esc()
        finally:
            self.own_esc = False
        self.last_input = time.time()

    # ---------------------------------------------------------------- zeichnen
    def show(self, status: str = "", marks: list[dict] | None = None):
        """Rahmen, Status und Markierungen über allem. Klicks gehen hindurch; auf Bildschirmfotos ist es unsichtbar."""
        if osapi.IS_LINUX:  # unter Linux nur, solange es etwas zu zeigen gibt: Die Schilder wären sonst auf jedem Bild für die KI mit drauf
            if not marks and self.overlay is None:
                return
            try:
                from .live_linux import Signs
                if self.overlay is None:
                    self.overlay = Signs()
                self.overlay.put(marks or [], status)
            except Exception:
                swallowed()
            return
        if not WIN:
            return
        try:
            if self.overlay is None:
                self.overlay = Overlay()
            self.overlay.put(self.area, status, marks or [])
        except Exception:
            swallowed()

    def hide(self):
        if self.atspi is not None:
            self.atspi.close()
        if self.overlay:
            self.overlay.close()
            self.overlay = None


# ================================================================== Zeichnen auf dem Bildschirm (Windows)
def draw(size: tuple[int, int], status: str, marks: list[dict]):
    """Das durchsichtige Bild, das über den Bildschirm gelegt wird."""
    from PIL import Image, ImageDraw, ImageFont
    w, h = size
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    unit = max(1.0, h / 1080)

    def font(px):
        for name in ("segoeuib.ttf", "DejaVuSans-Bold.ttf"):
            try:
                return ImageFont.truetype(name, round(px * unit))
            except OSError:
                continue
        return ImageFont.load_default(round(px * unit))

    acc = (31, 178, 208)
    if status:
        for i in range(round(7 * unit)):
            d.rectangle((i, i, w - 1 - i, h - 1 - i), outline=(*acc, max(0, 230 - i * 30)))
        f = font(15)
        tw = d.textlength(status, font=f)
        x0, y0, pad = (w - tw) / 2, 14 * unit, 16 * unit
        d.rounded_rectangle((x0 - pad, y0, x0 + tw + pad, y0 + 34 * unit), 17 * unit, fill=(16, 24, 34, 240), outline=(*acc, 255), width=round(1.5 * unit))
        d.text((w / 2, y0 + 17 * unit), status, font=f, fill=(255, 255, 255, 255), anchor="mm")
    for n, m in enumerate(marks, 1):
        if m.get("n"):  # Nummernschild
            d.rectangle((m["x"], m["y"], m["x"] + 26 * unit, m["y"] + 18 * unit), fill=(16, 24, 34, 255), outline=(*acc, 255))
            d.text((m["x"] + 13 * unit, m["y"] + 9 * unit), str(m["n"]), font=font(12), fill=(255, 255, 255, 255), anchor="mm")
            continue
        x, y, r = m["x"], m["y"], 30 * unit
        d.ellipse((x - r, y - r, x + r, y + r), outline=(255, 255, 255, 255), width=round(8 * unit))
        d.ellipse((x - r, y - r, x + r, y + r), outline=(*acc, 255), width=round(5 * unit))
        text = (f"{n}. " if len(marks) > 1 else "") + str(m.get("text") or "")[:90]
        if text.strip():
            f = font(17)
            tw = d.textlength(text, font=f)
            bx = min(max(x - tw / 2, 24 * unit), w - tw - 24 * unit)
            by = y + r + 12 * unit if y + r + 60 * unit < h else y - r - 50 * unit
            d.rounded_rectangle((bx - 14 * unit, by, bx + tw + 14 * unit, by + 38 * unit), 12 * unit, fill=(16, 24, 34, 245), outline=(*acc, 255), width=round(2 * unit))
            d.text((bx + tw / 2, by + 19 * unit), text, font=f, fill=(255, 255, 255, 255), anchor="mm")
    return im


class Overlay:
    """Ein durchklickbares Fenster in einem eigenen Thread."""
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.error = ""
        self.t = threading.Thread(target=self._run, name="live-overlay", daemon=True)
        self.t.start()

    def put(self, area, status, marks):
        self.q.put((area, status, [{**m, "x": m["x"] - area[0], "y": m["y"] - area[1]} for m in marks]))

    def close(self):
        self.q.put(None)
        self.t.join(2)

    def _run(self):
        try:
            self._loop()
        except Exception as e:
            self.error = str(e)
            swallowed()

    def _loop(self):
        class WC(ctypes.Structure):
            _fields_ = [("style", W.UINT), ("proc", WNDPROC), ("a", ctypes.c_int), ("b", ctypes.c_int), ("inst", W.HINSTANCE), ("icon", W.HICON),
                        ("cur", W.HANDLE), ("bg", W.HBRUSH), ("menu", W.LPCWSTR), ("name", W.LPCWSTR)]
        proc = WNDPROC(lambda h, m, w, l: U.DefWindowProcW(h, m, w, l))
        name = f"FlexanoLive{id(self)}"
        wc = WC(proc=proc, name=name)
        U.RegisterClassW(ctypes.byref(wc))
        U.CreateWindowExW.restype = W.HWND
        # durchsichtig, durchklickbar, immer oben, nicht in der Taskleiste, nimmt nie den Fokus
        hwnd = W.HWND(U.CreateWindowExW(0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000, name, "Flexano Live", 0x80000000, 0, 0, 1, 1, None, None, None, None))
        if not hwnd.value:
            raise OSError("Overlay-Fenster ging nicht auf")
        if os.environ.get("FLEXANO_LIVE_SICHTBAR") != "1":  # (nur für Test-Fotos sichtbar)
            U.SetWindowDisplayAffinity(hwnd, 0x11)  # für Bildschirmfotos unsichtbar, sonst sähe die KI ihre eigenen Pfeile
        U.ShowWindow(hwnd, 8)
        msg = W.MSG()
        try:
            while True:
                while U.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    U.TranslateMessage(ctypes.byref(msg))
                    U.DispatchMessageW(ctypes.byref(msg))
                try:
                    job = self.q.get(timeout=0.05)
                    while not self.q.empty():
                        job = self.q.get_nowait() if job is not None else job
                        if job is None:
                            break
                except queue.Empty:
                    continue
                if job is None:
                    return
                self._paint(hwnd, *job)
        finally:
            U.DestroyWindow(hwnd)

    def _paint(self, hwnd, area, status, marks):
        from PIL import Image, ImageChops
        left, top, w, h = area
        if not w or not h:
            return
        r, g, b, a = (draw((w, h), status, marks) if isinstance(status, str) else status).split()  # status: Text oder fertiges Bild
        data = Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a), ImageChops.multiply(r, a), a)).tobytes()

        class BI(ctypes.Structure):
            _fields_ = [("size", W.DWORD), ("w", W.LONG), ("h", W.LONG), ("planes", W.WORD), ("bits", W.WORD), ("comp", W.DWORD), ("img", W.DWORD),
                        ("xp", W.LONG), ("yp", W.LONG), ("used", W.DWORD), ("imp", W.DWORD), ("colors", W.DWORD * 3)]

        class BLEND(ctypes.Structure):
            _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_byte)]
        bi = BI(size=40, w=w, h=-h, planes=1, bits=32)
        screen, bits = U.GetDC(None), ctypes.c_void_p()
        dc = G.CreateCompatibleDC(screen)
        G.CreateDIBSection.argtypes = [W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD]
        G.CreateDIBSection.restype = W.HBITMAP
        bmp = G.CreateDIBSection(screen, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        try:
            ctypes.memmove(bits, data, len(data))
            old = G.SelectObject(dc, bmp)
            U.UpdateLayeredWindow.argtypes = [W.HWND, W.HDC, ctypes.c_void_p, ctypes.c_void_p, W.HDC, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, W.DWORD]
            U.UpdateLayeredWindow(hwnd, screen, ctypes.byref(W.POINT(left, top)), ctypes.byref(W.SIZE(w, h)), dc, ctypes.byref(W.POINT(0, 0)), 0,
                                  ctypes.byref(BLEND(0, 0, 255, 1)), 2)
            G.SelectObject(dc, old)
        finally:
            G.DeleteObject(bmp)
            G.DeleteDC(dc)
            U.ReleaseDC(None, screen)
