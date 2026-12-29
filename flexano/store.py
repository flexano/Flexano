"""Alles, was gespeichert wird: Verlauf, Gedächtnis, Skills, Agenten, Zeitplan, Statistik."""
from __future__ import annotations
from .fehler import swallowed

import json
import math
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

import yaml

from .config import DATA, SKILLS_DIR, settings
from . import ablage, providers

DB_FILE = DATA / "flexano.db"
_db_lock = threading.RLock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_FILE, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


_db = _conn()
with _db_lock:
    _db.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, title TEXT, source TEXT, created REAL, updated REAL, agent TEXT);
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, data TEXT, ts REAL);
    CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id);
    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, session_id UNINDEXED, msg_id UNINDEXED);
    CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY AUTOINCREMENT, model TEXT, tin INTEGER, tout INTEGER, seconds REAL, ts REAL);
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, name TEXT, schedule TEXT, prompt TEXT, deliver TEXT, enabled INTEGER, last_run REAL, next_run REAL, last_result TEXT, agent TEXT);
    CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT, level TEXT, msg TEXT, ts REAL);
    """)
    _db.commit()


def q(sql: str, args=(), one=False):
    with _db_lock:
        try:
            cur = _db.execute(sql, args)
            rows = cur.fetchall()
            _db.commit()
        except Exception:
            _db.rollback()  # sonst bliebe die Datenbank für andere (Terminal-Befehl) gesperrt
            raise
    rows = [dict(r) for r in rows]
    return (rows[0] if rows else None) if one else rows


def insert(sql: str, args=()) -> int:
    """Einfügen → Nummer des neuen Eintrags (nicht „die höchste“: die könnte inzwischen jemand anderem gehören)."""
    with _db_lock:
        try:
            cur = _db.execute(sql, args)
            _db.commit()
            return cur.lastrowid
        except Exception:
            _db.rollback()
            raise


def many(*steps) -> None:
    """Mehrere Änderungen ganz oder gar nicht: many((sql, zeilen), …) – viel schneller als einzeln."""
    with _db_lock:
        try:
            for sql, rows in steps:
                _db.executemany(sql, rows)
            _db.commit()
        except Exception:
            _db.rollback()
            raise


def log(msg: str, level: str = "info"):
    q("INSERT INTO logs(level,msg,ts) VALUES(?,?,?)", (level, str(msg)[:4000], time.time()))
    q("DELETE FROM logs WHERE id < (SELECT MAX(id) - 3000 FROM logs)")


# ------------------------------------------------------------------ Statistik
for _col, _def in (("key_no", "INTEGER DEFAULT 0"), ("ok", "INTEGER DEFAULT 1"), ("err", "TEXT DEFAULT ''"), ("source", "TEXT DEFAULT ''")):
    try:
        q(f"ALTER TABLE usage ADD COLUMN {_col} {_def}")
    except Exception:
        pass  # Spalte gibt es schon
q("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts)")


def _usage(model, tin, tout, secs, key_no=0, ok=1, err=""):
    q("INSERT INTO usage(model,tin,tout,seconds,ts,key_no,ok,err) VALUES(?,?,?,?,?,?,?,?)",
      (model, tin or 0, tout or 0, secs, time.time(), key_no or 0, 1 if ok else 0, (err or "")[:40]))


providers.set_usage_callback(_usage)


def usage_summary(days: int = 30):
    since = time.time() - days * 86400
    return q("""SELECT model, COUNT(*) calls, SUM(tin) tin, SUM(tout) tout, ROUND(AVG(seconds),1) avg_s
                FROM usage WHERE ts > ? AND ok = 1 GROUP BY model ORDER BY calls DESC""", (since,))


# ------------------------------------------------------------------ Sitzungen / Verlauf
for _col, _def in (("pinned", "INTEGER DEFAULT 0"), ("archived", "INTEGER DEFAULT 0"), ("project", "TEXT DEFAULT ''"),
                   ("summary", "TEXT DEFAULT ''"), ("summary_at", "REAL DEFAULT 0"), ("early_summary", "TEXT DEFAULT ''"), ("early_upto", "INTEGER DEFAULT 0")):
    try:
        q(f"ALTER TABLE sessions ADD COLUMN {_col} {_def}")
    except Exception:
        pass
q("""CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT, icon TEXT, color TEXT, notes TEXT, folder TEXT,
     pinned INTEGER DEFAULT 0, created REAL, updated REAL)""")


def new_session(title="Neues Gespräch", source="dashboard", agent="", project="") -> str:
    sid = uuid.uuid4().hex[:12]
    now = time.time()
    q("INSERT INTO sessions(id,title,source,created,updated,agent,project) VALUES(?,?,?,?,?,?,?)", (sid, title, source, now, now, agent, project or ""))
    return sid


def ensure_session(sid: str | None, source="dashboard", project="") -> str:
    if sid and q("SELECT id FROM sessions WHERE id=?", (sid,), one=True):
        return sid
    return new_session(source=source, project=project)


def session_update(sid: str, **f):
    allowed = {k: v for k, v in f.items() if k in ("title", "pinned", "archived", "project", "summary", "summary_at", "early_summary", "early_upto")}
    for k, v in allowed.items():
        if k == "title":
            v = str(v)[:80]
        if k in ("pinned", "archived"):
            v = 1 if v else 0
        q(f"UPDATE sessions SET {k}=? WHERE id=?", (v, sid))
    if "project" in allowed and allowed["project"]:
        q("UPDATE projects SET updated=? WHERE id=?", (time.time(), allowed["project"]))


def session_get(sid: str) -> dict | None:
    return q("SELECT * FROM sessions WHERE id=?", (sid,), one=True)


# ------------------------------------------------------------------ Projekte
def projects_all() -> list[dict]:
    rows = q("SELECT * FROM projects ORDER BY pinned DESC, updated DESC")
    for r in rows:
        r["chats"] = q("SELECT COUNT(*) n FROM sessions WHERE project=? AND archived=0", (r["id"],), one=True)["n"]
    return rows


def project_get(pid: str) -> dict | None:
    return q("SELECT * FROM projects WHERE id=?", (pid,), one=True)


def project_save(p: dict) -> dict:
    pid = p.get("id") or uuid.uuid4().hex[:10]
    now = time.time()
    if project_get(pid):
        for k in ("name", "icon", "color", "notes", "folder", "pinned"):
            if k in p:
                q(f"UPDATE projects SET {k}=?, updated=? WHERE id=?", (p[k], now, pid))
    else:
        q("INSERT INTO projects(id,name,icon,color,notes,folder,pinned,created,updated) VALUES(?,?,?,?,?,?,?,?,?)",
          (pid, (p.get("name") or "Neues Projekt")[:80], p.get("icon") or "folder", p.get("color") or "", p.get("notes") or "", p.get("folder") or "",
           1 if p.get("pinned") else 0, now, now))
    return project_get(pid)


def project_delete(pid: str, with_chats: bool = False):
    if with_chats:
        for s in q("SELECT id FROM sessions WHERE project=?", (pid,)):
            delete_session(s["id"])
    else:
        q("UPDATE sessions SET project='' WHERE project=?", (pid,))
    q("DELETE FROM projects WHERE id=?", (pid,))


def project_context(pid: str, exclude_sid: str = "") -> str:
    """Wissen eines Projekts für die KI: Projekt-Notizen + Zusammenfassungen aller Chats darin."""
    p = project_get(pid)
    if not p:
        return ""
    parts = [f"## Projekt „{p['name']}“ – dieser Chat gehört dazu. Nutze das gesammelte Wissen des Projekts."]
    if p.get("notes"):
        parts.append("Projekt-Notizen/Anweisungen:\n" + p["notes"][:4000])
    if p.get("folder"):
        parts.append(f"Projekt-Ordner: {p['folder']}")
    chats = q("SELECT id, title, summary, updated FROM sessions WHERE project=? AND id != ? ORDER BY updated DESC LIMIT 12", (pid, exclude_sid or ""))
    lines = []
    for c in chats:
        summ = c["summary"] or ""
        if not summ:  # noch keine Zusammenfassung: die letzten Nachrichten als Notlösung
            msgs = [m for m in get_messages(c["id"]) if m["role"] in ("user", "assistant")][-4:]
            summ = " / ".join(f"{m['role']}: {m['content'][:220]}" for m in msgs)
        lines.append(f"### Chat „{c['title']}“\n{summ[:1200]}")
    if lines:
        parts.append("Wissen aus den anderen Chats dieses Projekts:\n" + "\n\n".join(lines))
    return "\n\n".join(parts)[:12000]


def add_message(sid: str, msg: dict):
    data = {k: v for k, v in msg.items() if k not in ("role", "content")}
    with _db_lock:
        cur = _db.execute("INSERT INTO messages(session_id,role,content,data,ts) VALUES(?,?,?,?,?)",
                          (sid, msg["role"], msg.get("content") or "", json.dumps(data, ensure_ascii=False), time.time()))
        if msg["role"] in ("user", "assistant") and msg.get("content"):
            _db.execute("INSERT INTO messages_fts(content,session_id,msg_id) VALUES(?,?,?)", (msg["content"], sid, cur.lastrowid))
        _db.execute("UPDATE sessions SET updated=? WHERE id=?", (time.time(), sid))
        _db.commit()


def get_messages(sid: str) -> list:
    out = []
    for r in q("SELECT role, content, data FROM messages WHERE session_id=? ORDER BY id", (sid,)):
        m = {"role": r["role"], "content": r["content"]}
        m.update(json.loads(r["data"] or "{}"))
        out.append(m)
    return out


def list_sessions(limit=100, archived: bool = False, project: str | None = None):
    sql, args = "SELECT * FROM sessions WHERE archived=?", [1 if archived else 0]
    if project is not None:
        sql += " AND project=?"
        args.append(project)
    return q(sql + " ORDER BY pinned DESC, updated DESC LIMIT ?", (*args, limit))


def rename_session(sid, title):
    q("UPDATE sessions SET title=? WHERE id=?", (title[:80], sid))


def delete_session(sid):
    q("DELETE FROM messages WHERE session_id=?", (sid,))
    q("DELETE FROM messages_fts WHERE session_id=?", (sid,))
    q("DELETE FROM sessions WHERE id=?", (sid,))


def gespraech_weg(sid: str) -> str:
    """Ein Gespräch löschen: Es liegt danach noch 30 Tage im Papierkorb. Gibt die Nummer zum Zurückholen zurück ('' = es war leer)."""
    s, zeilen = session_get(sid), q("SELECT role, content, data, ts FROM messages WHERE session_id=? ORDER BY id", (sid,))
    kid = ""
    if s and zeilen:
        from . import papierkorb
        p = DATA / "gespraeche" / f"{sid}.json"
        ablage.write_json(p, {"sitzung": s, "nachrichten": zeilen}, private=True)
        kid = papierkorb.weg(p, "gespraech", s.get("title") or "")
    delete_session(sid)
    return kid


def gespraech_zurueck(d: dict) -> str:
    """Ein Gespräch aus dem Papierkorb wieder in die Datenbank legen."""
    s = dict(d["sitzung"])
    if session_get(s["id"]):
        s["id"] = uuid.uuid4().hex[:12]
    spalten = [c for c in (r["name"] for r in q("PRAGMA table_info(sessions)")) if c in s]
    with _db_lock:
        _db.execute(f"INSERT INTO sessions({','.join(spalten)}) VALUES({','.join('?' * len(spalten))})", [s[c] for c in spalten])
        for m in d["nachrichten"]:
            cur = _db.execute("INSERT INTO messages(session_id,role,content,data,ts) VALUES(?,?,?,?,?)", (s["id"], m["role"], m["content"], m["data"], m["ts"]))
            if m["role"] in ("user", "assistant") and m["content"]:
                _db.execute("INSERT INTO messages_fts(content,session_id,msg_id) VALUES(?,?,?)", (m["content"], s["id"], cur.lastrowid))
        _db.commit()
    return s["id"]


def search_sessions(query: str, limit=10):
    terms = [t for t in re.findall(r"\w+", query) if len(t) > 1]
    if not terms:
        return []
    fts = " OR ".join(f'"{t}"' for t in terms)
    try:
        return q("""SELECT f.session_id, s.title, snippet(messages_fts, 0, '[', ']', '…', 20) snip
                    FROM messages_fts f LEFT JOIN sessions s ON s.id=f.session_id
                    WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?""", (fts, limit))
    except sqlite3.OperationalError:
        return []


STOP = set("""aber alle allem allen aller alles also auch auf aus bei bin bis bist da damit dann das dass dein deine dem den der des
dich die dies diese dir doch dort du durch ein eine einem einen einer eines er es etwas euch für gibt hab habe haben hat hatte hier ich
ihr im in ist ja jetzt kann kannst kein keine man mal mein meine mich mir mit muss nach nicht nichts noch nun nur ob oder schon sein
sich sie sind so soll über um und uns unter vom von vor war was weil welche wenn wer wie wieder will wir wird wo zu zum zur bitte
gerne danke mach machen sag sagen zeig wie warum heute morgen""".split())


def recall(query: str, exclude_sid: str = "", limit: int = 3) -> list[dict]:
    """Passende Stellen aus FRÜHEREN Gesprächen (für das Gedächtnis ab Stufe 3)."""
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) >= 4 and t not in STOP][:8]
    if not terms:
        return []
    fts = " OR ".join(f'"{t}"' for t in terms)
    try:
        rows = q("""SELECT f.session_id, s.title, s.updated, snippet(messages_fts, 0, '', '', '…', 28) snip
                    FROM messages_fts f JOIN sessions s ON s.id=f.session_id
                    WHERE messages_fts MATCH ? AND f.session_id != ? AND s.archived = 0 ORDER BY rank LIMIT ?""", (fts, exclude_sid, limit * 3))
    except Exception:
        return []
    out, seen = [], set()
    for r in rows:
        if r["session_id"] in seen:
            continue
        seen.add(r["session_id"])
        out.append(r)
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ Gedächtnis (wie Hermes: MEMORY.md + USER.md)
MEM_FILES = {"memory": DATA / "memory" / "MEMORY.md", "user": DATA / "memory" / "USER.md",
             "lessons": DATA / "memory" / "LESSONS.md"}
SEP = "\n§\n"
ARCHIVE = DATA / "memory" / "ARCHIV.md"  # was aus Platzgründen herausfällt, geht nicht verloren
_SEP_LINE = re.compile(r"(?m)^[ \t]*§[ \t]*$")  # nur eine Zeile allein mit „§“ trennt – „§ 573c BGB“ gehört zum Text


def mem_read(target: str) -> str:
    p = MEM_FILES[target]
    return p.read_text("utf-8", "replace") if p.exists() else ""


def mem_entries(target: str) -> list[str]:
    return [e.strip() for e in _SEP_LINE.split(mem_read(target)) if e.strip()]


def mem_write(target: str, text: str):
    ablage.write_text(MEM_FILES[target], text)


def _mem_clean(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", _SEP_LINE.sub("", str(text or ""))).strip()


_NOT = re.compile(r"\b(nicht|kein\w*|nie|niemals|nichts|ohne|weder)\b")


def _facts(e: str) -> tuple[frozenset, bool]:
    """Woran zwei fast gleiche Sätze sich trotzdem unterscheiden: Zahlen („Hausnummer 12“/„14“) und Verneinung („mag Pizza“/„mag keine Pizza“)."""
    low = e.lower()
    return frozenset(re.findall(r"\d+(?:[.,:]\d+)*", low)), bool(_NOT.search(low))


# Wörter, die an der Aussage nichts ändern – fehlt nur so eins, ist es derselbe Merksatz
_FUELL = set("""der die das den dem des ein eine einen einem einer und oder auch sehr gern gerne immer meist meistens oft ist sind war hat haben wird
nutzer nutzers user benutzer the and his her their very also always usually mostly often has have was are is ihm ihn ihr sein seine seinen seiner
mit von vom für auf aus bei beim zum zur als wie dass name heißt lebt wohnt derzeit aktuell momentan zurzeit currently""".split())


def sagt_dasselbe(neu: str, alt: str) -> bool:
    """Steht alles, was `neu` sagt, schon in `alt`? Andere Zahlen, eine Verneinung oder ein neues Wort („Berlin“/„Hamburg“)
    machen eine neue Aussage daraus; Füllwörter und Beugungen („Wohnung“/„Wohnungen“) nicht."""
    a, b = set(_tok(neu)), set(_tok(alt))
    if not a or not b:
        return " ".join(neu.lower().split()) == " ".join(alt.lower().split())
    (nn, nno), (an, ano) = _facts(neu), _facts(alt)
    if nno != ano or not nn <= an:
        return False
    return all(any(_gebeugt(w, x) for x in b) for w in a - b - _FUELL)


def _gebeugt(a: str, b: str) -> bool:
    """Dasselbe Wort mit anderer Endung? „Wohnung/Wohnungen“ ja – „Paul/Paula“ und „Maria/Marie“ nein."""
    kurz, lang = sorted((a, b), key=len)
    return len(kurz) >= 4 and lang.startswith(kurz) and lang[len(kurz):] in ("e", "n", "en", "er", "es", "s", "em", "ern", "t", "st", "ed", "ing")


def mem_limit(target):
    """Wie viel ins Gedächtnis passt – wächst mit dem Gedächtnis-Regler."""
    base = settings.get("learning.user_char_limit" if target == "user" else "learning.memory_char_limit", 4000)
    try:
        lvl = int(settings.get("memory.level", 2))
    except Exception:
        lvl = 2
    by_level = {"user": [1500, 2500, 4000, 7000, 12000], "memory": [2000, 4000, 6000, 9000, 14000]}.get(target)
    return max(base, by_level[lvl]) if by_level else base


def mem_add(target: str, content: str) -> str:
    content = _mem_clean(content)
    if not content:
        return "Nichts zum Merken angegeben."
    with ablage.lock(MEM_FILES[target]):
        entries = mem_entries(target)
        new_words, close = set(_tok(content)), ""
        for e in entries:
            if content.lower() == e.lower() or sagt_dasselbe(content, e):
                return "Steht schon drin."
            if new_words and len(new_words & set(_tok(e))) / len(new_words) >= 0.7:
                close = e  # fast gleich, aber mit neuer Angabe: merken und auf die alte hinweisen
        entries.append(content)
        dropped = []
        while len(SEP.join(entries)) > mem_limit(target) and len(entries) > 1:  # zu groß → die ältesten wandern ins Archiv
            dropped.append(entries.pop(0))
        if dropped:
            _archive(target, dropped)
        mem_write(target, SEP.join(entries))
    if close:
        return f"Gemerkt. Fast gleich steht schon drin: „{close[:200]}“ – ist das überholt, nimm action=replace."
    return "Gemerkt."


def _archive(target: str, entries: list[str]):
    try:
        with open(ARCHIVE, "a", encoding="utf-8") as f:
            f.write("".join(f"- {time.strftime('%d.%m.%Y')} · {target}: {' '.join(e.split())}\n" for e in entries))
    except OSError:
        swallowed()


def mem_replace(target: str, old: str, new: str) -> str:
    old, new = str(old or "").strip().lower(), _mem_clean(new)
    if not old:
        return "Welchen Eintrag? old fehlt."
    if not new:
        return "new fehlt – zum Löschen action=remove nehmen."
    with ablage.lock(MEM_FILES[target]):
        entries = mem_entries(target)
        for i, e in enumerate(entries):
            if old in e.lower():
                entries[i] = new
                mem_write(target, SEP.join(entries))
                return "Ersetzt."
    return "Eintrag nicht gefunden."


def mem_remove(target: str, old: str) -> str:
    old = str(old or "").strip().lower()
    if not old:  # „“ steckt in jedem Eintrag – das hätte das ganze Gedächtnis gelöscht
        return "Welchen Eintrag? old fehlt."
    with ablage.lock(MEM_FILES[target]):
        entries = mem_entries(target)
        keep = [e for e in entries if old not in e.lower()]
        if len(keep) == len(entries):
            return "Eintrag nicht gefunden."
        mem_write(target, SEP.join(keep))
    return f"{len(entries) - len(keep)} Eintrag/Einträge entfernt."


# ------------------------------------------------------------------ Skills (SKILL.md, kompatibel mit Hermes/OpenClaw/agentskills.io)
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _parse_skill(path: Path) -> dict | None:
    try:
        txt = path.read_text("utf-8")
    except Exception:
        return None
    meta, body = {}, txt
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", txt, re.S)
    if m:
        try:
            meta = yaml.safe_load(m.group(1))
        except Exception:
            swallowed()
        if not isinstance(meta, dict):  # ein kaputter Kopf darf nicht alle Skills lahmlegen
            meta = {}
        body = m.group(2)
    name = str(meta.get("name") or path.parent.name)
    return {"name": name, "description": str(meta.get("description", "")).strip(), "body": body.strip(),
            "path": str(path), "dir": path.parent.name, "meta": meta, "text": txt,
            "enabled": not (path.parent / ".disabled").exists(),
            "created_by": ((meta.get("metadata") or {}).get("flexano") or (meta.get("metadata") or {}).get("nova") or {}).get("created_by", "") if isinstance(meta.get("metadata"), dict) else ""}


_SKILL_CACHE: dict[str, tuple] = {}  # Pfad → (Stand der Datei, geparster Skill): wird vor jeder Antwort gebraucht


def skills_all() -> list[dict]:
    out = []
    for p in sorted(SKILLS_DIR.rglob("SKILL.md")):
        try:
            st = p.stat()
        except OSError:
            continue
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _SKILL_CACHE.get(str(p))
        if not hit or hit[0] != stamp:
            hit = _SKILL_CACHE[str(p)] = (stamp, _parse_skill(p))
        if hit[1]:
            out.append({**hit[1], "enabled": not (p.parent / ".disabled").exists()})
    return out


def skill_get(name: str) -> dict | None:
    for s in skills_all():
        if s["name"] == name or s["dir"] == name:
            return s
    return None


def _slug(name: str) -> str:
    """Name → sicherer Datei- und Ordnername (leer, wenn nichts Brauchbares übrig bleibt)."""
    s = str(name or "").lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"\.{2,}", ".", re.sub(r"[^a-z0-9._-]+", "-", s))  # nie „..“: das wäre der Ordner darüber
    return s[:64].strip("-.")


def skill_save(name: str, description: str, body: str, created_by: str = "flexano", tags: list | None = None) -> str:
    slug = _slug(name)
    if not slug or not description.strip() or not body.strip():
        return "Name, Beschreibung und Inhalt sind nötig."
    existing = skill_get(slug)
    d = Path(existing["path"]).parent if existing else SKILLS_DIR / slug
    d.mkdir(parents=True, exist_ok=True)
    meta = {"name": slug, "description": description.strip()[:300], "version": "1.0.0",
            "metadata": {"flexano": {"created_by": created_by, "updated": time.strftime("%Y-%m-%d %H:%M"), "tags": tags or []}}}
    if existing and isinstance(existing["meta"].get("version"), str):
        try:
            a, b, c = existing["meta"]["version"].split(".")
            meta["version"] = f"{a}.{int(b) + 1}.0"
        except Exception:
            swallowed()
    text = "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + "---\n\n" + body.strip() + "\n"
    ablage.write_text(d / "SKILL.md", text)
    return ("Skill aktualisiert: " if existing else "Skill angelegt: ") + slug


def skill_save_raw(name: str, text: str) -> str:
    s = skill_get(name)  # auch Skills in Unterordnern (z. B. importierte) an ihrer Stelle ändern statt ein Doppel anzulegen
    d = Path(s["path"]).parent if s else SKILLS_DIR / (_slug(name) or "skill")
    ablage.write_text(d / "SKILL.md", text)
    return "Gespeichert."


def skill_weg(name: str) -> str | None:
    """Skill in den Papierkorb legen. Gibt die Nummer zum Zurückholen zurück (None = diesen Skill gibt es nicht)."""
    from . import papierkorb
    s = skill_get(name)
    if not s:
        return None
    d = Path(s["path"]).parent
    allein = d.resolve() != SKILLS_DIR.resolve() and not any(p != Path(s["path"]) for p in d.rglob("SKILL.md"))
    return papierkorb.weg(d if allein else s["path"], "skill", s["name"])  # liegt er direkt im Skill-Ordner oder über anderen Skills → nur diese eine Datei


def skill_delete(name: str) -> str:
    return "Skill nicht gefunden." if skill_weg(name) is None else "Skill gelöscht (liegt noch 30 Tage im Papierkorb, Seite „Sicherung & Papierkorb“)."


def skill_toggle(name: str, enabled: bool):
    s = skill_get(name)
    if s:
        flag = Path(s["path"]).parent / ".disabled"
        if enabled:
            flag.unlink(missing_ok=True)
        else:
            flag.touch()


def skills_import(src: str) -> int:
    """Skills aus einem Ordner übernehmen (z. B. Hermes- oder OpenClaw-skills)."""
    n = 0
    for p in Path(src).expanduser().rglob("SKILL.md"):
        target = SKILLS_DIR / "importiert" / (_slug(p.parent.name) or "skill")
        if target.exists():
            continue
        shutil.copytree(p.parent, target, ignore=shutil.ignore_patterns("*.pyc", "__pycache__", "node_modules"))
        (target / ".disabled").touch()  # erst mal aus – du schaltest sie im Dashboard ein
        n += 1
    return n


def _tok(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-zäöüß0-9]+", s.lower()) if len(w) > 2]


def skills_relevant(text: str, k: int = 3) -> list[dict]:
    """Einfache BM25-Suche: welche Skills passen zur Aufgabe?"""
    skills = [s for s in skills_all() if s["enabled"]]
    if not skills or k <= 0:
        return []
    docs = [_tok(s["name"].replace("-", " ") + " " + s["description"] + " " + s["description"] + " " + s["body"][:1500]) for s in skills]
    qt = set(_tok(text))
    if not qt:
        return []
    N = len(docs)
    avg = sum(len(d) for d in docs) / max(N, 1)
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for s, d in zip(skills, docs):
        tf = Counter(d)
        score, hits = 0.0, 0
        name_terms = set(_tok(s["name"].replace("-", " ")))
        for t in qt:
            if t in tf:
                hits += 1
                idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d) / avg))
                if t in name_terms:
                    score += 0.5
        if hits >= min(2, len(qt)) and score > 0.3:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _, s in scored[:k]]


# ------------------------------------------------------------------ Agenten-Profile
AGENTS_DIR = DATA / "agents"

DEFAULT_AGENTS = {
    "forscher": {"name": "forscher", "role": "Recherche", "icon": "🔎", "parent": "", "description": "Recherchiert im Internet und fasst Quellen zusammen.",
                 "prompt": "Du bist ein gründlicher Rechercheur. Suche mehrere Quellen, vergleiche sie und nenne die Links.",
                 "tools": ["web_search", "web_fetch", "write_file", "read_file", "now"], "model": "", "regler": None},
    "programmierer": {"name": "programmierer", "role": "Programmieren", "icon": "💻", "parent": "", "description": "Schreibt, testet und repariert Code.",
                      "prompt": "Du bist ein sorgfältiger Programmierer. Schreibe Code in Dateien, führe ihn aus und teste ihn, bevor du fertig meldest.",
                      "tools": ["shell", "read_file", "write_file", "edit_file", "list_dir", "python", "web_search", "web_fetch"], "model": "", "regler": None},
    "pruefer": {"name": "pruefer", "role": "Qualitätskontrolle", "icon": "🔍", "parent": "", "description": "Prüft Ergebnisse kritisch auf Fehler.",
                "prompt": "Du bist ein strenger Prüfer. Suche Fehler, Lücken und falsche Behauptungen. Sei konkret.",
                "tools": ["read_file", "list_dir", "web_search", "web_fetch", "python"], "model": "", "regler": None},
}


def agents_all(create_defaults: bool = True) -> list[dict]:
    if create_defaults and not any(AGENTS_DIR.glob("*.json")):
        for a in DEFAULT_AGENTS.values():
            agent_save(a)
    out = []
    for p in sorted(AGENTS_DIR.glob("*.json")):
        try:
            a = json.loads(p.read_text("utf-8"))
            a.setdefault("name", p.stem)
            d = DEFAULT_AGENTS.get(a["name"], {})
            a.setdefault("parent", "")
            if not a.get("role"):
                a["role"] = d.get("role", "")
            if not a.get("icon") or (a["icon"] == "🤖" and d.get("icon")):
                a["icon"] = d.get("icon", "🤖")
            out.append(a)
        except Exception:
            swallowed()
    return out


def agent_get(name: str) -> dict | None:
    p = AGENTS_DIR / f"{_slug(name)}.json"
    if not _slug(name) or not p.exists():
        return None
    try:
        a = json.loads(p.read_text("utf-8"))
        a.setdefault("name", p.stem)
    except Exception:
        swallowed()
        return None
    d = DEFAULT_AGENTS.get(a.get("name", ""), {})  # wie in agents_all: fehlende Angaben aus den Standard-Agenten
    a.setdefault("parent", "")
    if not a.get("role"):
        a["role"] = d.get("role", "")
    if not a.get("icon") or (a["icon"] == "🤖" and d.get("icon")):
        a["icon"] = d.get("icon", "🤖")
    return a


def _parent_chain(name: str, agents: dict) -> list[str]:
    chain, cur = [], agents.get(name, {}).get("parent", "")
    while cur and cur not in chain and cur in agents:
        chain.append(cur)
        cur = agents[cur].get("parent", "")
    return chain


def agent_save(a: dict, old_name: str = "") -> str:
    """Speichert ein Agenten-Profil. parent = Vorgesetzter (leer = direkt unter Flexano)."""
    name = _slug(a.get("name", ""))
    if not name:
        return "Name fehlt."
    agents = {x["name"]: x for x in agents_all(create_defaults=False)}
    parent = _slug(a.get("parent") or "") if a.get("parent") else ""
    if parent == name:
        return "Ein Agent kann nicht sein eigener Vorgesetzter sein."
    if parent and parent not in agents and parent != _slug(old_name or ""):
        return f"Vorgesetzter „{parent}“ existiert nicht."
    # Kreis verhindern: der neue Vorgesetzte darf nicht unter diesem Agenten stehen
    test = dict(agents)
    test[name] = {"parent": parent}
    if name in _parent_chain(parent, test) if parent else False:
        return "Das würde einen Kreis ergeben (Vorgesetzter steht unter diesem Agenten)."
    out = {"name": name, "role": a.get("role", ""), "icon": a.get("icon") or "🤖", "parent": parent,
           "description": a.get("description", ""), "prompt": a.get("prompt", ""),
           "tools": a.get("tools") or [], "model": a.get("model", ""), "regler": a.get("regler")}
    ablage.write_json(AGENTS_DIR / f"{name}.json", out, indent=2)
    old = _slug(old_name or "")
    if old and old != name:  # umbenannt: alte Datei weg, Untergebene umhängen
        (AGENTS_DIR / f"{old}.json").unlink(missing_ok=True)
        for x in agents.values():
            if x.get("parent") == old:
                x["parent"] = name
                ablage.write_json(AGENTS_DIR / f"{x['name']}.json", x, indent=2)
    return f"Agent '{name}' gespeichert."


def agent_children(name: str) -> list[dict]:
    return [a for a in agents_all() if (a.get("parent") or "") == (name or "")]


def agent_delete(name: str) -> str:
    """Legt einen Agenten in den Papierkorb (gibt die Nummer zum Zurückholen zurück); seine Untergebenen rücken eine Ebene nach oben."""
    from . import papierkorb
    a = agent_get(name)
    if not a:
        return ""
    for c in agent_children(a["name"]):
        c["parent"] = a.get("parent", "")
        ablage.write_json(AGENTS_DIR / f"{c['name']}.json", c, indent=2)
    return papierkorb.weg(AGENTS_DIR / f"{a['name']}.json", "agent", f"{a.get('icon') or ''} {a['name']}".strip())


# ------------------------------------------------------------------ Zeitplan-Aufgaben
for _col, _def in (("only_changes", "INTEGER DEFAULT 0"),  # nur melden, wenn sich etwas geändert hat
                   ("remind", "INTEGER DEFAULT 0"),        # reine Erinnerung: der Text kommt genau so, ganz ohne KI
                   ("last_error", "TEXT DEFAULT ''"),      # warum es beim letzten Mal nicht ging ("" = ging)
                   ("last_sid", "TEXT DEFAULT ''"),        # das Gespräch dazu, zum Nachlesen
                   ("fremd", "TEXT DEFAULT ''")):          # angelegt, nachdem fremder Text gelesen wurde (woher)
    try:
        q(f"ALTER TABLE jobs ADD COLUMN {_col} {_def}")
    except Exception:
        pass


# Automatische Aufträge, die gerade nicht gingen und noch einmal drankommen (siehe automatisch.py)
q("CREATE TABLE IF NOT EXISTS nachholen(id TEXT PRIMARY KEY, art TEXT, ref TEXT, daten TEXT, seit REAL, ab REAL, versuche INTEGER)")


def jobs_all():
    return q("SELECT * FROM jobs ORDER BY name")


def job_get(jid: str) -> dict | None:
    return q("SELECT * FROM jobs WHERE id=?", (str(jid),), one=True)


def job_save(job: dict) -> str:
    """Neu anlegen oder (mit id) ändern. Beim Ändern bleibt stehen, was nicht angegeben ist."""
    jid = job.get("id") or uuid.uuid4().hex[:8]
    job = {"name": "Aufgabe", "deliver": "dashboard", "enabled": True, "agent": "", "only_changes": 0, "remind": 0, "fremd": "", "next_run": None, **(job_get(jid) or {}),
           **{k: v for k, v in job.items() if v is not None or k == "next_run"}}
    q("""INSERT INTO jobs(id,name,schedule,prompt,deliver,enabled,last_run,next_run,last_result,agent,only_changes,remind,fremd)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, schedule=excluded.schedule,
         prompt=excluded.prompt, deliver=excluded.deliver, enabled=excluded.enabled, next_run=excluded.next_run, agent=excluded.agent,
         only_changes=excluded.only_changes, remind=excluded.remind, fremd=excluded.fremd""",
      (jid, job["name"], job["schedule"], job["prompt"], job["deliver"] or "dashboard", 1 if job["enabled"] else 0, None, job["next_run"], "", job["agent"] or "",
       1 if job["only_changes"] else 0, 1 if job["remind"] else 0, job["fremd"] or ""))
    return jid


def job_delete(jid: str):
    q("DELETE FROM jobs WHERE id=?", (jid,))
    q("DELETE FROM nachholen WHERE art='job' AND ref=?", (jid,))
