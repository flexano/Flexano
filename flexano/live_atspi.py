"""Hilfsprozess für die Live-Steuerung unter Linux: fragt über AT-SPI (Barrierefreiheit), wie ein Knopf heißt und ob ein Feld
ein Passwort-Feld ist – unabhängig davon, was die KI behauptet.

Läuft mit dem System-Python (dort gibt es „gi“), nicht in Flexanos eigener Umgebung, und wird von live_linux.py gestartet:
    python3 -I live_atspi.py
Pro Zeile eine Anfrage als JSON auf stdin, pro Zeile eine Antwort auf stdout:
    {"id": 1, "op": "at", "x": 100, "y": 200, "pid": 1234, "title": "…"}   → Element an dieser Stelle
    {"id": 2, "op": "focus", "pid": 1234, "title": "…"}                     → Feld mit dem Tastatur-Fokus
    {"id": 3, "op": "list", "pid": 1234, "title": "…"}                      → alle sichtbaren Knöpfe und Felder des Fensters (ohne Feldinhalte)
    {"id": 4, "op": "check", "token": 7, "i": 12}                           → Element 12 aus Liste 7: noch da? wo? liegt etwas darüber?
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
        cur = deepest  # das Bedienelement an dieser Stelle: oft liegt innen nur eine Beschriftung oder ein Symbol
        for _ in range(6):
            if cur is None or cur == f:
                break
            if _role(cur) in CONTROLS:
                c = _item(cur)
                d.update(control=c["name"], control_role=c["role"])
                break
            try:
                cur = cur.get_parent()
            except Exception:
                break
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


CONTROLS = {n for n in ("PUSH_BUTTON", "TOGGLE_BUTTON", "CHECK_BOX", "RADIO_BUTTON", "LINK", "MENU", "MENU_ITEM", "CHECK_MENU_ITEM", "RADIO_MENU_ITEM",
                        "PAGE_TAB", "ENTRY", "TEXT", "PASSWORD_TEXT", "EDITBAR", "COMBO_BOX", "SLIDER", "SPIN_BUTTON", "LIST_ITEM", "TABLE_CELL",
                        "TREE_ITEM", "ICON", "SWITCH", "PUSH_BUTTON_MENU") if hasattr(Atspi.Role, n)}
CONTROLS = {getattr(Atspi.Role, n) for n in CONTROLS}
CLIPS = {Atspi.Role.SCROLL_PANE, Atspi.Role.VIEWPORT, Atspi.Role.DOCUMENT_WEB, Atspi.Role.DOCUMENT_FRAME}
LIST = {"token": 0, "items": []}


def _rect(acc):
    try:
        r = acc.get_extents(Atspi.CoordType.SCREEN)
        return (r.x, r.y, r.width, r.height)
    except Exception:
        return (0, 0, 0, 0)


def _cut(a, b):
    x, y = max(a[0], b[0]), max(a[1], b[1])
    return (x, y, min(a[0] + a[2], b[0] + b[2]) - x, min(a[1] + a[3], b[1] + b[3]) - y)


def _item(acc) -> dict:
    d = _describe(acc)
    role = _role(acc)
    if role in TEXT_ROLES:  # nie den Inhalt eines Felds nennen, auch wenn ein Programm ihn als Namen meldet
        try:
            n = acc.get_character_count()
            body = Atspi.Text.get_text(acc, 0, min(n, 400)).strip() if n > 0 else ""
            own = d["name"].strip()
            if own and body and (own in body or body in own):
                d["name"] = ""
            if not (acc.get_name() or "") and d["name"] and d["name"] != (acc.get_description() or ""):
                d["name"] = ""  # Name stammt von einem Kind, also womöglich aus dem Inhalt
        except Exception:
            d["name"] = ""
    elif not d["name"]:
        try:
            d["name"] = (acc.get_description() or "")[:300]  # Symbol-Knöpfe: Hinweistext
        except Exception:
            pass
    st = Atspi.StateType
    states = [n for n, s in (("checked", st.CHECKED), ("focused", st.FOCUSED), ("selected", st.SELECTED)) if _has(acc, s)]
    if not (_has(acc, st.SENSITIVE) or _has(acc, st.ENABLED)):
        states.append("disabled")
    return {**d, "states": states}


def listing(pid: int, title: str) -> dict:
    frames = _frames(pid, title)
    if not frames:
        return {"ok": False}
    roots = [frames[0]] + [f for f in frames[1:] if _role(f) in (Atspi.Role.WINDOW, Atspi.Role.POPUP_MENU) and _has(f, Atspi.StateType.SHOWING)]
    out, accs, unnamed, seen, partial, end = [], [], 0, 0, False, time.time() + 1.5
    todo = [(r, _rect(r)) for r in reversed(roots)]
    while todo:
        if seen >= MAX_NODES or time.time() > end:
            partial = True
            break
        acc, clip = todo.pop()
        seen += 1
        root = acc in roots
        if not root and not _has(acc, Atspi.StateType.SHOWING):
            continue
        role = _role(acc)
        if role in CLIPS:
            clip = _cut(clip, _rect(acc))
            if clip[2] <= 0 or clip[3] <= 0:
                continue
        if role in CONTROLS and not root:
            r = _cut(_rect(acc), clip)
            if r[2] >= 4 and r[3] >= 4:
                d = _item(acc)
                if d["name"] or role in TEXT_ROLES or role in PASSWORD_ROLES:
                    out.append({"i": len(out) + 1, "name": d["name"], "role": d["role"], "password": d["password"], "states": d["states"], "rect": r})
                    accs.append(acc)
                else:
                    unnamed += 1
        try:
            n = acc.get_child_count()
        except Exception:
            continue
        for i in reversed(range(min(n, 300))):
            try:
                c = acc.get_child_at_index(i)
            except Exception:
                c = None
            if c is not None:
                todo.append((c, clip))
    LIST.update(token=LIST["token"] + 1, items=accs, clips=[o["rect"] for o in out])
    return {"ok": True, "token": LIST["token"], "items": out, "unnamed": unnamed, "partial": partial}


def reading(pid: int, title: str, limit: int = 6000) -> dict:
    """Sichtbarer Text des vorderen Fensters in Lesereihenfolge. Passwort-Felder und einzeilige Eingabefelder bleiben außen vor."""
    frames = _frames(pid, title)
    if not frames:
        return {"ok": False}
    out, size, seen, end, todo = [], 0, 0, time.time() + 2.0, [(frames[0], _rect(frames[0]))]
    while todo and size < limit and seen < MAX_NODES * 2 and time.time() < end:
        acc, clip = todo.pop()
        seen += 1
        role = _role(acc)
        if seen > 1 and not _has(acc, Atspi.StateType.SHOWING):
            continue
        if role in PASSWORD_ROLES or role == Atspi.Role.ENTRY or role in TEXT_ROLES and _describe(acc)["password"]:
            continue
        if role in CLIPS:
            clip = _cut(clip, _rect(acc))
            if clip[2] <= 0 or clip[3] <= 0:
                continue
        if seen > 1:
            r = _cut(_rect(acc), clip)
            words = ""
            if r[2] >= 2 and r[3] >= 2:
                try:
                    n = acc.get_character_count() if acc.get_text_iface() is not None else 0
                    words = Atspi.Text.get_text(acc, 0, min(n, 2000)) if n > 0 else ""
                except Exception:
                    words = ""
                try:
                    words = words.replace("\ufffc", " ").strip() or ("" if role in TEXT_ROLES else (acc.get_name() or "").strip())
                except Exception:
                    words = ""
            words = " ".join(words.split())
            if words and not any(words in o for o in out[-6:]):
                out.append(words[:2000])
                size += len(words) + 1
        try:
            n = acc.get_child_count()
        except Exception:
            continue
        for i in reversed(range(min(n, 300))):
            try:
                c = acc.get_child_at_index(i)
            except Exception:
                c = None
            if c is not None:
                todo.append((c, clip))
    return {"ok": True, "text": "\n".join(out)[:limit]}


def _hit(acc, x: int, y: int) -> bool:
    """Liegt an dieser Stelle wirklich dieses Element (oder etwas in ihm), nicht z. B. ein Hinweis darüber?"""
    top, chain = acc, []
    for _ in range(80):
        try:
            p = top.get_parent()
        except Exception:
            break
        if p is None or _role(p) in (Atspi.Role.APPLICATION, Atspi.Role.DESKTOP_FRAME):
            break
        top = p
    cur = top
    for _ in range(80):
        try:
            c = cur.get_accessible_at_point(x, y, Atspi.CoordType.SCREEN)
        except Exception:
            c = None
        if c is None or c == cur:
            break
        cur = c
        chain.append(c)
    if acc in chain:
        return True
    for _ in range(8):  # innerstes Element nach oben: steckt es in unserem?
        if cur is None or cur == acc:
            return cur is not None
        try:
            cur = cur.get_parent()
        except Exception:
            return False
    return False


def check(token: int, i: int) -> dict:
    if token != LIST["token"] or not 1 <= i <= len(LIST["items"]):
        return {"ok": False}
    acc = LIST["items"][i - 1]
    if not _has(acc, Atspi.StateType.SHOWING) or _has(acc, Atspi.StateType.DEFUNCT):
        return {"ok": False}
    d, r, clip = _item(acc), _rect(acc), LIST["clips"][i - 1]
    if r[2] < 4 or r[3] < 4:
        return {"ok": False}
    cut = _cut(r, clip)  # teilweise verdeckt (Scrollbereich): Mitte des sichtbaren Teils
    if cut[2] >= 4 and cut[3] >= 4:
        r = cut
    x, y = r[0] + r[2] // 2, r[1] + r[3] // 2
    return {**d, "x": x, "y": y, "hit": _hit(acc, x, y)}


def press(token: int, i: int) -> dict:
    """Element auslösen, als wäre es angeklickt worden – über das Programm selbst, ohne Maus. Felder bekommen den Fokus."""
    if not check(token, i).get("ok"):
        return {"ok": False}
    acc = LIST["items"][i - 1]
    try:
        if _role(acc) in TEXT_ROLES or _role(acc) in PASSWORD_ROLES:
            return {"ok": bool(acc.get_component_iface().grab_focus())}
        act = acc.get_action_iface()
        names = [(act.get_action_name(n) or "").lower() for n in range(act.get_n_actions())]
        best = next((n for w in ("click", "press", "activate", "toggle", "jump", "select", "open") for n, x in enumerate(names) if w in x), 0 if names else None)
        return {"ok": best is not None and bool(act.do_action(best))}
    except Exception:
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
    if op == "list":
        return listing(pid, title)
    if op == "read":
        return reading(pid, title)
    if op == "check":
        return check(int(req["token"]), int(req["i"]))
    if op == "press":
        return press(int(req["token"]), int(req["i"]))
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
