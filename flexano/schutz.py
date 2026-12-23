"""Schutz vor Befehlen, die ohne Nachfrage zu viel könnten – und vor dem Auslesen von Flexanos eigenen Geheimnissen.

Zwei Aufgaben:
• auto_ok(): Darf ein Shell-Befehl ohne Nachfrage laufen? Nur, wenn er vollständig verstanden wird und jedes Programm
  darin freigegeben ist. Alles Unklare (Umleitungen, Variablen, Klammern, Hintergrund-„&“ …) heißt: nachfragen.
• private_path() / touches_private(): Liegt eine Datei bzw. zielt ein Befehl auf Schlüssel, Tresor, Anmeldungen & Co.?
Dazu kommt scrub(): Bekannte Schlüssel werden aus Werkzeug-Ergebnissen entfernt, bevor die KI sie sieht.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from . import osapi
from .config import DATA, WORKSPACE, settings

# Diese Namen sind überall tabu (auch Sicherungskopien wie secrets.json.bak)
PROTECTED = ("secrets.json", "vault.json", "vault.key", "sessions.json", "notizen.json", "projekte.key")
# Im Datenordner zusätzlich privat: Dashboard-Passwort, Zertifikate, Browser-Cookies, Gespräche, Protokolle …
PRIVATE_DATA = {"secrets.json", "vault.json", "vault.key", "sessions.json", "settings.json", "tls", "browser-profile",
                "app-fenster", "voice_id", "updates", "logs"}
# Zugangsdaten anderer Programme
_FOREIGN = re.compile(r"(?:^|[\\/])(?:\.ssh[\\/](?!config$|known_hosts|[^\\/]*\.pub$)[^\\/]+|\.gnupg(?:[\\/]|$)|\.aws[\\/]credentials|"
                      r"\.git-credentials|\.netrc|id_(?:rsa|ed25519|ecdsa))$", re.I)

_SEP = re.compile(r"&&|\|\||;|\||\r\n|\n|\r")
# Zeichen, mit denen sich weitere Befehle, Umleitungen oder Variablen verstecken lassen
_TRICKY = re.compile(r"[`$(){}<>&\x00]")
# freigegebene Programme, die mit bestimmten Angaben doch verändern oder andere Programme starten
_BAD_ARGS = {"find": re.compile(r"^-(?:delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)$", re.I),
             "date": re.compile(r"^(?:-s.*|--set.*|\d{8,}.*)$", re.I)}
# „Immer erlauben“ merkt sich diese nie: Sie löschen oder starten beliebige andere Befehle
NEVER_REMEMBER = {"sudo", "su", "doas", "runas", "rm", "rmdir", "rd", "del", "erase", "unlink", "shred", "remove-item", "ri", "dd", "mkfs", "format",
                  "sh", "bash", "zsh", "dash", "fish", "cmd", "powershell", "pwsh", "eval", "exec", "env", "xargs", "nohup",
                  "invoke-expression", "iex", "start-process"}


def split_commands(cmd: str) -> list[str]:
    """Einzelbefehle einer Zeile – getrennt durch &&, ||, ;, | und Zeilenumbrüche."""
    return [p.strip() for p in _SEP.split(cmd or "") if p.strip()]


def words(part: str) -> list[str]:
    """Wörter eines Befehls. Wirft ValueError bei offenen Anführungszeichen (dann lieber nachfragen)."""
    if osapi.IS_WIN:  # Rückstriche gehören dort zum Pfad
        return [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in shlex.split(part, posix=False)]
    return shlex.split(part)


def program(word: str) -> str:
    """„/usr/bin/LS“ → „ls“, unter Windows auch „ls.exe“ → „ls“ """
    name = re.split(r"[\\/]", word)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|com)$", "", name) if osapi.IS_WIN else name


def auto_ok(cmd: str, allow) -> bool:
    """True nur, wenn der Befehl sicher ohne Nachfrage laufen darf."""
    parts = split_commands(cmd)
    if not parts:
        return False
    allowed = {str(a).lower() for a in allow or []}
    for p in parts:
        if _TRICKY.search(p):
            return False
        try:
            w = words(p)
        except ValueError:
            return False
        # Nur der reine Name zählt: „./ls“ oder „/tmp/cat“ könnte ein ganz anderes Programm sein
        if not w or re.search(r"[\\/]", w[0]) or program(w[0]) not in allowed:
            return False
        bad = _BAD_ARGS.get(program(w[0]))
        if bad and any(bad.match(x) for x in w[1:]):
            return False
    return True


# ------------------------------------------------------------------ Private Dateien
def private_path(p: Path) -> bool:
    """Schlüssel, Tresor, Anmeldungen, Browser-Cookies … – darf die KI nie lesen oder ändern."""
    low = p.name.lower()
    if any(x in low for x in PROTECTED) or _FOREIGN.search(str(p)):
        return True
    d = DATA.resolve()
    if d == p or d in p.parents:
        rel = [x.lower() for x in p.relative_to(d).parts]
        if rel and _in(WORKSPACE.resolve(), p):
            return False
        return bool(rel) and (rel[0] in PRIVATE_DATA or rel[0].startswith(("settings.json", "flexano.db")) or rel[-1].endswith((".key", ".pem")))
    return False


def _in(base: Path, p: Path) -> bool:
    return base == p or base in p.parents


def names_protected(text: str) -> bool:
    """Steht im Befehl/Code der Name einer geschützten Datei?"""
    low = (text or "").lower()
    return any(x in low for x in PROTECTED)


def _expand(w: str) -> str:
    return os.path.expandvars(os.path.expanduser(w))


def touches_private(cmd: str, cwd: Path) -> bool:
    """Zielt ein Shell-Befehl auf Flexanos Datenordner (außerhalb des Arbeitsordners) oder fremde Zugangsdaten?
    Erkennt auch Platzhalter („cat ../*.json“) und Suchen von weiter oben („grep -r key ~“)."""
    data = DATA.resolve()
    works = {WORKSPACE.resolve(), Path(settings.get("tools.workdir") or WORKSPACE).expanduser().resolve()}  # eigener und Standard-Arbeitsordner
    works = {w for w in works if not _in(w, data)}  # ein zu weit gefasster Arbeitsordner (z. B. das ganze Benutzerverzeichnis) hebt den Schutz nicht auf
    here = cwd
    for part in split_commands(cmd):
        try:
            w = words(part)
        except ValueError:
            w = part.split()
        if not w:
            continue
        prog, args = program(w[0]), w[1:]
        deep = prog in ("find", "tree", "du") or any(re.match(r"^(?:-[a-z]*r[a-z]*|--recursive|--dereference-recursive)$", a, re.I) for a in args)
        targets = []
        for a in args:
            for x in re.split(r"[=,]", a):  # --file=…, PowerShell-Listen a,b
                x = x.strip("\"'")
                if x and not x.startswith("-"):
                    targets.append(x)
        if prog in ("cd", "set-location", "pushd") and targets:
            here = _resolve(here, targets[0])
        if deep:
            targets.append(".")
        for x in targets:
            glob = re.search(r"[*?\[]", x)
            p = _resolve(here, x[:glob.start()].rpartition("/")[0] or x[:glob.start()].rpartition("\\")[0] or "." if glob else x)
            if private_path(p):
                return True
            if _in(data, p) and not any(_in(w, p) for w in works) and (glob or deep or p == data):
                return True  # alles im Datenordner einsammeln
            if deep and _in(p, data) and p != data:
                return True  # Suche von weiter oben läuft durch den Datenordner
    return False


def _resolve(base: Path, x: str) -> Path:
    try:
        p = Path(_expand(x))
        return (p if p.is_absolute() else base / p).resolve()
    except (OSError, ValueError, RuntimeError):
        return base


# ------------------------------------------------------------------ Schlüssel aus Ergebnissen entfernen
def _known_secrets() -> list[tuple[str, str]]:
    out = []
    for name, v in dict(settings.secrets).items():
        for x in v if isinstance(v, list) else [v]:
            if isinstance(x, str) and len(x) >= 12 and not x.startswith(("http://", "https://")):
                out.append((name, x))
    pw = settings.get("server.password") or ""
    if len(pw) >= 12:
        out.append(("dashboard-passwort", pw))
    try:
        key = (DATA / "vault.key").read_text("utf-8").strip()
        if len(key) >= 12:
            out.append(("tresor-schluessel", key))
    except (OSError, UnicodeDecodeError):
        pass
    return sorted(out, key=lambda t: -len(t[1]))


def scrub(text: str) -> str:
    """Bekannte Schlüssel aus einem Werkzeug-Ergebnis entfernen (zweites Netz, falls doch etwas durchrutscht)."""
    if not text:
        return text
    for name, v in _known_secrets():
        if v in text:
            text = text.replace(v, f"[geheim: {name}]")
    return text
