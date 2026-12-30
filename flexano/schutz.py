"""Schutz vor Befehlen, die ohne Nachfrage zu viel könnten – und vor dem Auslesen von Flexanos eigenen Geheimnissen.

Zwei Aufgaben:
• auto_ok(): Darf ein Shell-Befehl ohne Nachfrage laufen? Nur, wenn er vollständig verstanden wird und jedes Programm
  darin freigegeben ist. Alles Unklare (Umleitungen, Variablen, Klammern, Hintergrund-„&“ …) heißt: nachfragen.
• private_path() / touches_private(): Liegt eine Datei bzw. zielt ein Befehl auf Schlüssel, Tresor, Anmeldungen & Co.?
Dazu kommt scrub(): Bekannte Schlüssel werden aus Werkzeug-Ergebnissen entfernt, bevor die KI sie sieht.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shlex
import socket
from pathlib import Path

from . import osapi
from .config import DATA, SECRET_NAMES, WORKSPACE, settings

# Diese Namen sind überall tabu (auch Sicherungskopien wie secrets.json.bak)
PROTECTED = ("secrets.json", "vault.json", "vault.key", "sessions.json", "notizen.json", "projekte.key")
# Im Datenordner zusätzlich privat: Dashboard-Passwort, Zertifikate, Browser-Cookies, Gespräche, Protokolle …
PRIVATE_DATA = {"secrets.json", "vault.json", "vault.key", "sessions.json", "settings.json", "tls", "browser-profile",
                "app-fenster", "voice_id", "updates", "logs", "sicherungen"}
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


# ------------------------------------------------------------------ Was in einer Rückfrage steht
_UNSICHTBAR = re.compile("[\x00-\x08\x0b-\x1f\x7f\u00ad\u200b\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]")


def sichtbar(text, grenze: int = 3000) -> str:
    """Text für eine Rückfrage: Wer etwas erlaubt, muss alles sehen – oder lesen, dass noch mehr kommt.
    Unsichtbare Zeichen und große Lücken, mit denen sich etwas verstecken ließe, stehen als Hinweis da."""
    t = str(text if text is not None else "").replace("\r\n", "\n")
    t = _UNSICHTBAR.sub(lambda m: f"⟨U+{ord(m.group()):04X}⟩", t)
    t = re.sub(r"\n(?:[ \t]*\n){4,}", lambda m: f"\n… {m.group().count(chr(10)) - 1} leere Zeilen …\n", t)
    t = re.sub(r"[ \t]{60,}", lambda m: f" … {len(m.group())} Leerzeichen … ", t)
    return t if len(t) <= grenze else t[:grenze] + f"\n… und noch {len(t) - grenze} Zeichen, die hier nicht zu sehen sind"


# ------------------------------------------------------------------ Private Dateien
def private_path(p: Path) -> bool:
    """Schlüssel, Tresor, Anmeldungen, Browser-Cookies … – darf die KI nie lesen oder ändern."""
    if _privat(p):
        return True
    try:
        echt = p.resolve()  # Verknüpfungen, „..“ und abgekürzte Windows-Namen
    except (OSError, RuntimeError, ValueError):
        return False
    return echt != p and _privat(echt)


def _privat(p: Path) -> bool:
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


def names_private(text: str) -> bool:
    """Nennt Programmcode Flexanos Datenordner (außer dem Arbeitsordner darin) oder fremde Zugangsdaten?"""
    t = (text or "").replace("\\\\", "/").replace("\\", "/")
    data = str(DATA).replace("\\", "/")
    home = re.escape(data) if data.rsplit("/", 1)[-1] != ".flexano" else rf"(?:{re.escape(data)}|\.flexano)"
    return bool(re.search(rf"{home}(?![\w-])(?!/+workspace\b)", t) or
                re.search(r"\.ssh/(?!config\b|known_hosts|[\w.-]*\.pub\b)[\w.-]+|\.gnupg\b|\.aws/credentials|\.git-credentials|\.netrc", t, re.I))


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


# ------------------------------------------------------------------ Flexanos eigene Schnittstelle
def own_address(url: str) -> bool:
    """Zeigt diese Adresse auf Flexano selbst? Die KI darf sich darüber nicht selbst Rechte geben oder Rückfragen beantworten."""
    from urllib.parse import urlparse
    try:
        u = urlparse(url if "://" in url else "http://" + url)
        port = u.port or (443 if u.scheme in ("https", "wss") else 80)
        host = (u.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if port not in own_ports() or not host:
        return False
    if host in ("localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local") or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:  # auch Schreibweisen wie „127.1“ oder „2130706433“ und Namen, die auf diesen PC zeigen
            try:
                ip = ipaddress.ip_address(socket.inet_aton(host))  # Windows löst solche Schreibweisen nicht als Namen auf, Browser aber schon
            except OSError:
                ip = ipaddress.ip_address(socket.gethostbyname(host))
        except (OSError, UnicodeError):
            return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback or ip.is_unspecified:
        return True
    try:
        import psutil
        return any(x.address.split("%")[0] == str(ip) for xs in psutil.net_if_addrs().values() for x in xs)
    except Exception:
        return False


def own_ports() -> set[int]:
    port = int(settings.get("server.port") or 8765)
    return {port, int(settings.get("remote.https_port") or port + 1)}


def calls_own_api(text: str) -> bool:
    """Spricht ein Befehl oder Code Flexanos eigene Schnittstelle an (curl localhost:8765 …)? Dann immer nachfragen."""
    ports = "|".join(str(p) for p in own_ports())
    return bool(re.search(rf"(?:localhost|127\.\d+(?:\.\d+){{0,2}}|0\.0\.0\.0|\[::1?\]|::1)[\"',:\s)]{{1,4}}(?:port\s*=\s*)?(?:{ports})\b", text or "", re.I))


# ------------------------------------------------------------------ Schlüssel aus Ergebnissen entfernen
def _known_secrets() -> list[tuple[str, str]]:
    out = []
    for name, v in dict(settings.secrets).items():
        for x in v if isinstance(v, list) else [v]:
            if isinstance(x, str) and len(x) >= 12 and not x.startswith(("http://", "https://")):
                out.append((name, x))
    for name in SECRET_NAMES:  # Keys dürfen auch als Umgebungsvariable gesetzt sein
        x = os.environ.get(name.upper(), "").strip()
        if len(x) >= 12 and not x.startswith(("http://", "https://")):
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
