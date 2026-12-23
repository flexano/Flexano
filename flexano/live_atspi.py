"""Hilfsprozess für die Live-Steuerung unter Linux: fragt über AT-SPI (Barrierefreiheit), wie ein Knopf heißt und ob ein Feld
ein Passwort-Feld ist – unabhängig davon, was die KI behauptet.

Läuft mit dem System-Python (dort gibt es „gi“), nicht in Flexanos eigener Umgebung, und wird von live_linux.py gestartet:
    python3 -I live_atspi.py
Pro Zeile eine Anfrage als JSON auf stdin, pro Zeile eine Antwort auf stdout:
    {"id": 1, "op": "at", "x": 100, "y": 200, "pid": 1234, "title": "…"}   → Element an dieser Stelle
    {"id": 2, "op": "focus", "pid": 1234, "title": "…"}                     → Feld mit dem Tastatur-Fokus
Antwort: {"id": …, "ok": true, "name": "…", "role": "…", "password": false}  oder  {"id": …, "ok": false}
Nur Standardbibliothek und gi – keine Flexano-Module, damit das Skript für sich allein läuft.
"""
import json
import os
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

PASSWORD_ROLES = {Atspi.Role.PASSWORD_TEXT}
TEXT_ROLES = {Atspi.Role.ENTRY, Atspi.Role.TEXT, Atspi.Role.PASSWORD_TEXT, Atspi.Role.EDITBAR}
LAST_FOCUS = {"acc": None, "pid": 0, "t": 0.0}
MAX_NODES = 3000


def _pid(acc) -> int:
    try:
        return acc.get_process_id()
    except Exception:
        return 0


def _has(acc, state) -> bool:
    try:
        return acc.get_state_set().contains(state)
    except Exception:
        return False


def _role(acc):
    try:
        return acc.get_role()
    except Exception:
        return None


def _describe(acc) -> dict:
    role = _role(acc)
    name = ""
    try:
        name = acc.get_name() or ""
        if not name and role in TEXT_ROLES:
            name = acc.get_description() or ""
    except Exception:
        pass
    if not name:  # Knöpfe ohne eigenen Namen: Text des ersten Kindes (z. B. Beschriftung in einem Link)
        try:
            for i in range(min(acc.get_child_count(), 3)):
                c = acc.get_child_at_index(i)
                if c is not None and (c.get_name() or ""):
                    name = c.get_name()
                    break
        except Exception:
            pass
    password = role in PASSWORD_ROLES
    if not password and role in TEXT_ROLES:
        try:  # manche Programme melden Passwort-Felder nur über das Attribut „input-type“ oder „text-input-type“
            attrs = acc.get_attributes() or {}
            password = any("password" in str(v).lower() for k, v in attrs.items() if "type" in str(k).lower())
        except Exception:
            pass
    try:
        role_name = acc.get_role_name() or ""
    except Exception:
        role_name = ""
    return {"ok": True, "name": name[:300], "role": role_name, "password": bool(password)}


def _apps(pid: int):
    desk = Atspi.get_desktop(0)
    found = []
    for i in range(desk.get_child_count()):
        try:
            app = desk.get_child_at_index(i)
        except Exception:
            continue
        if app is not None and (not pid or _pid(app) == pid):
            found.append(app)
    return found


def _frames(pid: int, title: str):
    """Fenster des Programms, das passendste (gleicher Titel, aktiv) zuerst."""
    out = []
    for app in _apps(pid):
        try:
            n = app.get_child_count()
        except Exception:
            continue
        for j in range(n):
            try:
                f = app.get_child_at_index(j)
            except Exception:
                continue
            if f is None:
                continue
            try:
                fname = f.get_name() or ""
            except Exception:
                fname = ""
            score = (fname == title and bool(title)) * 2 + _has(f, Atspi.StateType.ACTIVE)
            out.append((score, f))
    out.sort(key=lambda p: -p[0])
    return [f for _, f in out]


def _contains(acc, x: int, y: int) -> bool:
    try:
        r = acc.get_extents(Atspi.CoordType.SCREEN)
        return r.width > 0 and r.height > 0 and r.x <= x < r.x + r.width and r.y <= y < r.y + r.height
    except Exception:
        return False


def at(x: int, y: int, pid: int, title: str) -> dict:
    for f in _frames(pid, title):
        if not _contains(f, x, y):
            continue
        acc, deepest = f, None
        for _ in range(60):  # Schritt für Schritt zum innersten Element an der Stelle
            try:
                child = acc.get_accessible_at_point(x, y, Atspi.CoordType.SCREEN)
            except Exception:
                child = None
            if child is None or child == acc:
                break
            acc = deepest = child
        if deepest is None:
            continue
        d = _describe(deepest)
        if not d["name"]:  # Name steckt oft eine Ebene höher (Knopf um ein Symbol herum)
            try:
                parent = deepest.get_parent()
                if parent is not None and parent != f:
                    d["name"] = _describe(parent)["name"]
            except Exception:
                pass
        return d
    return {"ok": False}


def _search_focus(root):
    """Element mit Tastatur-Fokus unterhalb von root: erst über die Collection-Schnittstelle (eine Anfrage), sonst Baum ablaufen."""
    try:
        states = Atspi.StateSet.new([Atspi.StateType.FOCUSED])
        rule = Atspi.MatchRule.new(states, Atspi.CollectionMatchType.ALL, None, Atspi.CollectionMatchType.ALL,
                                   [], Atspi.CollectionMatchType.ALL, [], Atspi.CollectionMatchType.ALL, False)
        coll = root.get_collection_iface() if hasattr(root, "get_collection_iface") else None
        if coll is not None:
            hits = coll.get_matches(rule, Atspi.CollectionSortOrder.CANONICAL, 1, True)
            if hits:
                return hits[0]
    except Exception:
        pass
    seen, todo, end = 0, [root], time.time() + 0.6
    while todo and seen < MAX_NODES and time.time() < end:
        acc = todo.pop()
        seen += 1
        if acc is not root and _has(acc, Atspi.StateType.FOCUSED):
            return acc
        try:
            n = acc.get_child_count()
        except Exception:
            continue
        if _has(acc, Atspi.StateType.MANAGES_DESCENDANTS) and n > 200:
            continue  # riesige Listen/Tabellen nicht einzeln abfragen
        for i in range(min(n, 400)):
            try:
                c = acc.get_child_at_index(i)
            except Exception:
                c = None
            if c is not None:
                todo.append(c)
    return None


def focus(pid: int, title: str) -> dict:
    acc = LAST_FOCUS["acc"]
    if acc is not None and LAST_FOCUS["pid"] == pid and _has(acc, Atspi.StateType.FOCUSED):
        return _describe(acc)
    for f in _frames(pid, title)[:3]:
        hit = _search_focus(f)
        if hit is not None:
            return _describe(hit)
    return {"ok": False}


def _on_focus(event):
    try:
        if event.detail1:
            LAST_FOCUS.update(acc=event.source, pid=_pid(event.source), t=time.time())
    except Exception:
        pass


def handle(req: dict) -> dict:
    op = req.get("op")
    pid, title = int(req.get("pid") or 0), str(req.get("title") or "")
    if op == "at":
        return at(int(req["x"]), int(req["y"]), pid, title)
    if op == "focus":
        return focus(pid, title)
    if op == "ping":
        return {"ok": True}
    return {"ok": False, "error": "unbekannt"}


def main():
    Atspi.init()
    try:
        Atspi.set_timeout(800, 3000)  # hängende Programme: nach 0,8 s aufgeben
    except Exception:
        pass
    listener = Atspi.EventListener.new(_on_focus)
    listener.register("object:state-changed:focused")
    loop = GLib.MainLoop()
    buf = bytearray()
    fd = sys.stdin.fileno()

    def readable(_fd, cond):
        chunk = os.read(fd, 65536) if cond & (GLib.IO_IN | GLib.IO_HUP) else b""  # erst lesen, was noch da ist
        if not chunk:
            loop.quit()
            return False
        buf.extend(chunk)
        while b"\n" in buf:
            line, _, rest = bytes(buf).partition(b"\n")
            buf[:] = rest
            if not line.strip():
                continue
            try:
                req = json.loads(line)
                out = handle(req)
            except Exception as e:
                req, out = {}, {"ok": False, "error": str(e)[:200]}
            out["id"] = req.get("id") if isinstance(req, dict) else None
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
        return True

    GLib.io_add_watch(fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, readable)
    sys.stdout.write(json.dumps({"id": 0, "ok": True, "ready": True}) + "\n")
    sys.stdout.flush()
    try:
        loop.run()
    finally:
        try:
            listener.deregister("object:state-changed:focused")
        except Exception:
            pass


if __name__ == "__main__":
    main()
