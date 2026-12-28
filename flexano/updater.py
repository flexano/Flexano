"""Updates direkt von GitHub – deine Daten bleiben, nur das Programm wird neu.

Zwei Wege, je nachdem, wie Flexano installiert wurde:
- Git-Kopie (git clone):     git fetch → auf die neue Version vorspulen (nur wenn nichts lokal verändert wurde)
- Download (ZIP/TAR):         neue Version herunterladen → Programm-Dateien austauschen
Vorher immer: automatisches Backup (Programm + Daten). Danach: Pakete aktualisieren, neu starten.
Deine Daten (~/.flexano: Einstellungen, Keys, Chats, Gedächtnis …) werden NIE angefasst.
Rückgängig: flexano update zurück  (oder im Dashboard)

Kanäle:  stabil = nur fertige Versionen (GitHub-Releases/Tags vX.Y.Z) · neueste = jede Änderung auf dem Haupt-Zweig
Sicherheit: Fertige Versionen aus dem offiziellen Repository werden nur eingespielt, wenn sie signiert sind und jede
Datei zur signierten Liste passt (siehe signatur.py). Der Kanal „neueste“ ist nicht signiert (nur für Tester).
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

from . import __version__, ablage, neustart
from .config import DATA, PKG, ROOT, pip_args, settings
from .fehler import swallowed
from .i18n import t as _t

STATE = DATA / "updates"
LAST = STATE / "letztes-update.json"
SPERRE = STATE / "laeuft.json"
KEEP = {".venv", "venv", ".git", "data", "skills"}  # im Programm-Ordner nie anfassen
CACHE: dict = {}
DEFAULT_REPO = "flexano/Flexano"  # offizielle Quelle für Updates
OLD_REPOS = ("fabianhxxx-alt/flexano",)  # frühere Adresse (Installationen bis 2.0.0) – gilt als offiziell
STAND: dict = {"laeuft": False, "zeilen": []}  # wie weit das laufende Update ist (für die Anzeige)
_NUR_EINS = threading.Lock()


# ------------------------------------------------------------------ Hilfen
def repo() -> str:
    """GitHub-Repository „besitzer/name“ – aus den Einstellungen, sonst aus der Git-Adresse."""
    r = (settings.get("update.repo") or "").strip().strip("/")
    if r:
        return _current(r.replace("https://github.com/", "").removesuffix(".git"))
    # ohne Git (Installation als ZIP) gibt es keine Git-Adresse – dann das Standard-Repository
    url = _git("remote", "get-url", "origin", check=False).strip() if is_git() else ""
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", url)
    return _current(m.group(1)) if m else DEFAULT_REPO


def _current(r: str) -> str:
    """Die frühere Adresse des Projekts zeigt auf die heutige – so bleiben ältere Installationen beim offiziellen, signierten Weg."""
    return DEFAULT_REPO if r.lower() in OLD_REPOS else r


def api() -> str:
    return (settings.get("update.api") or "https://api.github.com").rstrip("/")


def is_git() -> bool:
    return (ROOT / ".git").exists() and shutil.which("git") is not None


def _git(*args, check=True) -> str:
    # nie nach Name oder Passwort fragen: Niemand würde die Frage sehen, und Flexano hinge fest
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND") or "ssh -oBatchMode=yes", "LC_ALL": "C.UTF-8", "LANGUAGE": "C"}
    try:
        r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, env=env)
    except FileNotFoundError:  # Git ist nicht installiert
        if check:
            raise RuntimeError(_t("Git ist nicht installiert.")) from None
        return ""
    except subprocess.TimeoutExpired:
        if check:
            raise ConnectionError(args[0]) from None
        return ""
    if check and r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:400])
    return r.stdout


def _ver(v: str) -> tuple:
    nums = re.findall(r"\d+", (v or "").split("-")[0])
    return tuple(int(x) for x in (nums + ["0", "0", "0"])[:3])


def _version_aus(text: str) -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return m.group(1) if m else ""


def current_version() -> str:
    """Version aus der Datei lesen (nicht aus dem Speicher – nach einem Update kann sie neuer sein)."""
    try:
        return _version_aus((PKG / "__init__.py").read_text("utf-8")) or __version__
    except OSError:
        return __version__


def _http_json(url: str) -> dict | list:
    import httpx
    h = {"Accept": "application/vnd.github+json", "User-Agent": "Flexano-Updater"}
    if settings.secret("github_token"):
        h["Authorization"] = f"Bearer {settings.secret('github_token')}"
    r = httpx.get(url, headers=h, timeout=20, follow_redirects=True)
    if r.status_code == 404:
        raise FileNotFoundError(url)
    r.raise_for_status()
    return r.json()


# ------------------------------------------------------------------ Prüfen
def check(force: bool = False) -> dict:
    """Gibt es eine neue Version? (Ergebnis 30 Min. zwischengespeichert)"""
    if not force and CACHE.get("ts", 0) > time.time() - 1800:
        return CACHE["info"]
    channel = settings.get("update.channel") or "stabil"
    info = {"current": current_version(), "latest": "", "available": False, "notes": "", "mode": "git" if is_git() else "download",
            "channel": channel, "repo": repo(), "error": "", "checked": time.time(), "url": ""}
    try:
        if info["mode"] == "git":
            _check_git(info, channel)
        else:
            _check_download(info, channel)
    except Exception as e:
        info["error"] = _woran(e, info["repo"])
    CACHE.update(ts=time.time(), info=info)
    return info


def _woran(e: Exception, r: str) -> str:
    """Warum ließ sich nicht nachsehen? So, dass man etwas damit anfangen kann."""
    import httpx
    text = str(e)
    if isinstance(e, FileNotFoundError) or re.search(r"repository .*not found|could not read username|permission denied \(publickey", text, re.I):
        return _t("Das GitHub-Repository „{repo}“ ist nicht erreichbar (nicht gefunden oder nicht öffentlich). "
                  "Bei einem privaten Repository: GitHub-Token unter Einstellungen → Updates eintragen.", repo=r)
    code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 0
    if code in (403, 429):
        return _t("GitHub lässt gerade keine weiteren Anfragen zu – versuch es in einer Stunde noch einmal.")
    if code:
        return _t("GitHub hat gerade eine Störung (Fehler {code}).", code=code)
    if isinstance(e, (httpx.TransportError, ConnectionError)) or re.search(r"could not resolve host|unable to access|connection (timed out|refused|reset)|network is unreachable", text, re.I):
        return _t("GitHub ist gerade nicht erreichbar – hast du Internet?")
    return text[:300]


def official() -> bool:
    """Updates aus dem offiziellen Repository müssen signiert sein (eigene Forks dürfen unsigniert sein)."""
    return repo().lower() == DEFAULT_REPO.lower()


def _download(url: str) -> bytes:
    import httpx
    h = {"User-Agent": "Flexano-Updater", "Accept": "application/octet-stream"}
    if settings.secret("github_token"):
        h["Authorization"] = f"Bearer {settings.secret('github_token')}"
    r = httpx.get(url, headers=h, timeout=60, follow_redirects=True)
    r.raise_for_status()
    return r.content


def _signed_list(info: dict, tag: str, rel: dict | None = None) -> None:
    """Signierte Dateiliste des Releases laden und prüfen → info["expect"]. Fehlt sie beim offiziellen
    Repository, wird das Update gesperrt (info["error"])."""
    from . import signatur
    v = tag.lstrip("v")
    try:
        rel = rel or _http_json(f"{api()}/repos/{info['repo']}/releases/tags/{tag}")
        assets = {a.get("name"): a for a in (rel or {}).get("assets") or []}
    except Exception:
        assets = {}
    man, sig = assets.get(f"Flexano-{v}.manifest"), assets.get(f"Flexano-{v}.manifest.sig")
    if not (man and sig):
        if official():
            info.update(available=False, error=_t("Version {v} ist nicht signiert – aus Sicherheitsgründen wird sie nicht eingespielt.", v=v))
        return
    data, s = _download(man.get("url") or man["browser_download_url"]), _download(sig.get("url") or sig["browser_download_url"])
    if not signatur.verify(data, s):
        info.update(available=False, error=_t("Die Signatur von Version {v} ist ungültig – Update gesperrt. Bitte melde das im Projekt.", v=v))
        return
    info.update(expect=signatur.parse(data.decode("utf-8")), signed=True)


def _check_git(info: dict, channel: str):
    _git("fetch", "--tags", "--quiet", "origin")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD").strip()
    if channel == "neueste":
        up = f"origin/{branch if branch != 'HEAD' else 'main'}"
        behind = int(_git("rev-list", "--count", f"HEAD..{up}").strip() or 0)
        info.update(available=behind > 0, latest=_t("{current} + {n} Änderung(en)", current=info["current"], n=behind) if behind else info["current"], target=up,
                    notes=_git("log", "--pretty=format:• %s", f"HEAD..{up}", check=False)[:3000])
    else:
        tags = [t for t in _git("tag", "--list", "v*", "--sort=-v:refname").split() if re.match(r"v?\d+\.\d+", t)]
        if not tags:
            info["error"] = _t("Noch keine fertige Version (Tag vX.Y.Z) auf GitHub – Kanal „neueste“ wählen oder einen Release anlegen.")
            return
        info.update(latest=tags[0].lstrip("v"), target=tags[0], available=_ver(tags[0]) > _ver(info["current"]),
                    notes=_git("log", "--pretty=format:• %s", f"HEAD..{tags[0]}", check=False)[:3000])
        if info["available"]:
            _signed_list(info, tags[0])


def git_switch(target: str, prev_head: str) -> str:
    """Auf die neue Version wechseln. Normal: vorspulen. Passt der lokale Stand nicht (z. B. weil die Historie auf GitHub
    neu geschrieben wurde: „Diverging branches“), wird der alte Stand als Zweig aufgehoben und dann gewechselt –
    es geht nichts verloren. Gibt den Namen des Sicherungs-Zweigs zurück ('' = einfach vorgespult)."""
    try:
        _git("merge", "--ff-only", target)
        return ""
    except RuntimeError:
        pass
    keep = "flexano-vorher-" + time.strftime("%Y%m%d-%H%M%S")
    _git("branch", keep, prev_head)
    _git("reset", "--hard", target)
    return keep


def _check_download(info: dict, channel: str):
    r = info["repo"]
    if not r:
        info["error"] = _t("Kein GitHub-Repository eingestellt (Einstellungen → Updates → Repository, z. B. „name/Flexano“).")
        return
    if channel == "neueste":
        c = _http_json(f"{api()}/repos/{r}/commits/main")
        sha = c["sha"]
        info.update(latest=f"main@{sha[:7]}", available=sha != (last() or {}).get("sha", ""), url=f"{api()}/repos/{r}/tarball/{sha}", sha=sha,
                    notes=(c.get("commit") or {}).get("message", "")[:1500])
        return
    rel = None
    try:
        rel = _http_json(f"{api()}/repos/{r}/releases/latest")
        tag, notes, url = rel["tag_name"], rel.get("body") or "", rel.get("tarball_url") or f"{api()}/repos/{r}/tarball/{rel['tag_name']}"
    except FileNotFoundError:  # keine Releases → Tags
        tags = _http_json(f"{api()}/repos/{r}/tags")
        tags = [t for t in tags if re.match(r"v?\d+\.\d+", t["name"])]
        if not tags:
            info["error"] = _t("Auf GitHub gibt es noch keine fertige Version (Release oder Tag vX.Y.Z).")
            return
        tags.sort(key=lambda t: _ver(t["name"]), reverse=True)
        tag, notes, url = tags[0]["name"], "", tags[0].get("tarball_url") or f"{api()}/repos/{r}/tarball/{tags[0]['name']}"
    info.update(latest=tag.lstrip("v"), available=_ver(tag) > _ver(info["current"]), notes=notes[:3000], url=url, target=tag)
    if info["available"]:
        _signed_list(info, tag, rel if isinstance(rel, dict) else None)


# ------------------------------------------------------------------ Installieren
def _anderswo() -> bool:
    """Läuft gerade ein Update in einem anderen Flexano (Terminal ↔ Dashboard)?"""
    d = ablage.read_json(SPERRE, {}, dict)
    try:
        pid = int(d.get("pid") or 0)
        return pid > 0 and pid != os.getpid() and time.time() - float(d.get("ts") or 0) < 3600 and psutil.pid_exists(pid)
    except (TypeError, ValueError):
        return False


@contextmanager
def _allein():
    if not _NUR_EINS.acquire(blocking=False):
        raise RuntimeError(_t("Es läuft schon ein Update."))
    try:
        if _anderswo():
            raise RuntimeError(_t("Es läuft schon ein Update."))
        ablage.write_json(SPERRE, {"pid": os.getpid(), "ts": time.time()})
        STAND.update(laeuft=True, zeilen=[])
        try:
            yield
        finally:
            STAND["laeuft"] = False
            SPERRE.unlink(missing_ok=True)
    finally:
        _NUR_EINS.release()


def apply(log=print, info: dict | None = None) -> dict:
    """Update einspielen. Gibt {"ok", "from", "to"} zurück. Neustart macht der Aufrufer."""
    def sag(zeile: str) -> None:
        STAND["zeilen"].append(zeile.strip())
        log(zeile)
    with _allein():
        return _apply(sag, info)


def _apply(log, info: dict | None) -> dict:
    info = info or check(force=True)
    if info.get("error"):
        raise RuntimeError(info["error"])
    if not info.get("available"):
        return {"ok": True, "from": info["current"], "to": info["current"], "nothing": True}
    STATE.mkdir(parents=True, exist_ok=True)
    log(_t("1/4 Sicherung von Programm und Daten …"))
    backup = _backup()
    log(f"    → {backup}")
    before = current_version()
    rec = {"from": before, "time": time.time(), "mode": info["mode"], "backup": str(backup), "channel": info["channel"]}
    _neue_version(info, rec, log)
    rec["to"] = current_version()
    davor = last()  # das vorige Update merken (falls dieses scheitert)
    ablage.write_json(LAST, rec)  # ab hier kann „zurück“ immer helfen
    log(_t("3/4 Aktualisiere Pakete …"))
    if schief := _pakete():
        log("    ⚠️ " + _t("Pakete: {info}", info=schief))
    log(_t("4/4 Probelauf der neuen Version …"))
    ok, why = selftest()
    if not ok:  # neue Version lädt nicht → sofort zurück, der Nutzer merkt nichts Schlimmes
        log("    ✘ " + _t("Neue Version startet nicht ({why}) – gehe automatisch zurück auf {before}", why=why, before=before))
        try:
            _restore(rec)
        except Exception as e:
            raise RuntimeError(_t("Die neue Version {to} startet nicht ({why}), und zurück ging es auch nicht: {e}. Die Sicherung liegt hier: {backup}",
                                  to=rec["to"], why=why, e=str(e)[:200], backup=backup)) from e
        _pakete()
        if davor:
            ablage.write_json(LAST, davor)  # „zurück“ gilt wieder für das vorige, gute Update
        else:
            LAST.unlink(missing_ok=True)
        raise RuntimeError(_t("Die neue Version {to} ließ sich nicht starten – Flexano ist automatisch bei {before} geblieben. ({why})", to=rec["to"], before=before, why=why))
    # Die NEUE Version darf selbst aufräumen/umstellen (Migrationen) – auch wenn dieses alte Update-Programm sie nicht kennt
    if schief := _python("-m", "flexano", "_nach_update", before, zeit=300):
        log("    ⚠️ " + _t("Nach-Update-Schritt: {info}", info=schief))
    log("✔ " + _t("Fertig: {von} → {nach}", von=before, nach=rec["to"]))
    CACHE.clear()
    return {"ok": True, "from": before, "to": rec["to"]}


def _neue_version(info: dict, rec: dict, log) -> None:
    """Die Programm-Dateien austauschen. Trägt in `rec` ein, wie es wieder zurückgeht."""
    if info["mode"] != "git":
        log(_t("2/4 Lade die neue Version herunter …"))
        rec["old_copy"] = str(_replace_from_tarball(info["url"], log, **_soll(info)))
        rec["sha"] = info.get("sha", "")
        return
    log(_t("2/4 Hole die neue Version (git) …"))
    try:
        rec["prev_head"] = _git("rev-parse", "HEAD").strip()
        _pruefe_git(info)
        if _git("status", "--porcelain", "--untracked-files=no").strip():  # von Hand geändert → beiseitelegen statt abbrechen
            name = "flexano-update " + time.strftime("%Y-%m-%d %H:%M:%S")
            _git("stash", "push", "-m", name)
            rec["stashed"] = name
            log(_t("    Eigene Änderungen im Programm-Ordner beiseitegelegt (git stash) – nichts geht verloren."))
        if kept := git_switch(info["target"], rec["prev_head"]):
            rec["kept_branch"] = kept
            log(_t("    Alter Stand passte nicht zu GitHub – als Zweig „{b}“ aufgehoben, dann gewechselt.", b=kept))
        rec["new_head"] = _git("rev-parse", "HEAD").strip()
    except UpdateRefused:
        raise
    except Exception as e:  # Git klappt gar nicht → neue Version einfach als Paket laden (wie ohne Git)
        log("    ⚠️ " + _t("Git ging nicht ({why}) – lade die neue Version direkt herunter.", why=str(e)[:160]))
        rec["mode"] = "download"
        tgt = str(info.get("target") or "").replace("origin/", "")
        url = info.get("url") or f"{api()}/repos/{repo()}/tarball/{tgt or 'main'}"
        rec["old_copy"] = str(_replace_from_tarball(url, log, **_soll(info)))


def _python(*args, zeit: int = 300, env: dict | None = None) -> str:
    """Etwas mit Flexanos Python im Programm-Ordner ausführen → "" oder was schiefging (nur das Ende)"""
    try:
        r = subprocess.run([sys.executable, *args], cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=zeit,
                           env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1", **(env or {})})
    except subprocess.TimeoutExpired:
        return _t("nach {n} Minuten nicht fertig", n=max(1, round(zeit / 60)))
    except OSError as e:
        return str(e)[:200]
    return (r.stderr or r.stdout or f"Code {r.returncode}").strip()[-300:] if r.returncode else ""


def _pakete() -> str:
    """Pakete passend zur Version nachinstallieren. Geht das nicht (kein Internet), zeigt der Probelauf, ob die vorhandenen reichen."""
    return _python("-m", "pip", "install", "-q", "--disable-pip-version-check", *map(str, pip_args()), zeit=1800)


def selftest() -> tuple[bool, str]:
    """Lädt die (neue) Version in einem eigenen Prozess – ohne sie zu starten."""
    schief = _python("-c", "import flexano.server, flexano.cli, flexano.agent", zeit=180, env={"FLEXANO_SELFTEST": "1"})
    return not schief, (schief.splitlines() or [""])[-1][:200]


def _backup() -> Path:
    from . import cli
    return cli.alles_sichern(Path.home() / "Flexano-Backups")[0]


class UpdateRefused(RuntimeError):
    """Signatur/Dateien passen nicht – es wird nichts verändert."""


def _soll(info: dict) -> dict:
    """Was im Download stecken muss: genau die signierten Dateien und (bei fertigen Versionen) die angekündigte Version"""
    return {"expect": info.get("expect"), "version": info["latest"] if info.get("channel") != "neueste" else ""}


def _check_version(da: str, soll: str) -> None:
    if soll and _ver(da) != _ver(soll):
        raise UpdateRefused(_t("Angekündigt war Version {soll}, im Download steckt aber {da} – abgebrochen, nichts verändert.", soll=soll, da=da or "?"))


def _check_files(expected: dict, actual: dict) -> None:
    from . import signatur
    bad = signatur.differences(expected, actual)
    if bad:
        raise UpdateRefused(_t("Die heruntergeladene Version passt nicht zur Signatur ({was}) – abgebrochen, nichts verändert.",
                               was=", ".join(bad[:3])))


def _pruefe_git(info: dict) -> None:
    soll = _soll(info)
    _check_version(_version_aus(_git("show", f"{info['target']}:flexano/__init__.py")), soll["version"])
    if soll["expect"] is not None:
        _verify_git(info["target"], soll["expect"])


def _verify_git(target: str, expected: dict) -> None:
    from . import signatur
    # ohne Zeilenende-Umwandlung (Windows: core.autocrlf), damit die Dateien genau denen auf GitHub entsprechen
    r = subprocess.run(["git", "-C", str(ROOT), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", target],
                       capture_output=True, timeout=180)
    if r.returncode:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace")[:300])
    _check_files(expected, signatur.from_tar(r.stdout))


def _entpacken(data: bytes, ziel: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for m in t.getmembers():  # Sicherheit: nur echte Dateien und Ordner, nichts außerhalb des Ordners entpacken
            if m.name.startswith(("/", "\\")) or ":" in m.name or ".." in Path(m.name).parts or not (m.isfile() or m.isdir()):
                raise RuntimeError(_t("Unsicherer Eintrag im Download: {name}", name=m.name))
        t.extractall(ziel, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def _replace_from_tarball(url: str, log, expect: dict | None = None, version: str = "") -> Path:
    data = _download(url)
    tmp = Path(tempfile.mkdtemp(prefix="flexano-update-"))
    try:
        _entpacken(data, tmp)
        roots = [p for p in tmp.iterdir() if p.is_dir()]
        new = roots[0] if len(roots) == 1 else tmp
        if not (new / "flexano" / "__init__.py").exists():
            raise RuntimeError(_t("Der Download sieht nicht wie Flexano aus – abgebrochen, nichts verändert."))
        _check_version(_version_aus((new / "flexano" / "__init__.py").read_text("utf-8")), version)
        if expect is not None:
            from . import signatur
            _check_files(expect, signatur.from_dir(new))
            log("    " + _t("Signatur geprüft: alle Dateien echt."))
        # alte Version aufheben (für „zurück“), die letzten 2 behalten
        old = STATE / f"programm-{current_version()}-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copytree(ROOT, old, ignore=shutil.ignore_patterns(*KEEP, "__pycache__"))
        for p in sorted(STATE.glob("programm-*"), key=lambda p: p.stat().st_mtime)[:-2]:
            shutil.rmtree(p, ignore_errors=True)
        log("    " + _t("Tausche Programm-Dateien aus (deine Daten bleiben) …"))
        try:
            _sync(new, ROOT)
        except Exception as e:  # z. B. Festplatte voll → alten Stand zurück
            _sync(old, ROOT, exact=True)
            raise RuntimeError(_t("Austauschen ging nicht ({e}) – alter Stand wiederhergestellt.", e=e))
        return old
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _force(fn, path, _exc):
    """Windows: schreibgeschützte Dateien (z. B. in .git) trotzdem löschen."""
    os.chmod(path, 0o700)
    fn(path)


def _weg(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, onerror=_force)
    else:
        p.unlink(missing_ok=True)


def _sync(src: Path, dst: Path, exact: bool = False):
    """Programm-Dateien aus src nach dst. Eigene Dateien im Programm-Ordner bleiben liegen –
    nur bei exact=True (Rückgängig) wird der alte Stand genau wiederhergestellt."""
    neu = [p for p in src.iterdir() if p.name not in KEEP]
    for p in neu:  # erst alles daneben kopieren: Geht dabei etwas schief (Platte voll, Strom weg), läuft die alte Version noch
        daneben = dst / f"{p.name}.neu"
        _weg(daneben)
        if p.is_dir():
            shutil.copytree(p, daneben, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(p, daneben)
    for p in neu:  # … dann nur noch umbenennen
        ziel, daneben, alt = dst / p.name, dst / f"{p.name}.neu", dst / f"{p.name}.alt"
        if ziel.is_dir():
            _weg(alt)
            os.replace(ziel, alt)
        os.replace(daneben, ziel)
        _weg(alt)
    if exact:
        da = {p.name for p in neu} | KEEP
        for p in dst.iterdir():
            if p.name not in da:
                _weg(p)


# ------------------------------------------------------------------ Rückgängig
def last() -> dict | None:
    return ablage.read_json(LAST, {}, dict) or None


def _restore(rec: dict):
    if rec["mode"] == "git":
        _git("reset", "--hard", rec["prev_head"])
    else:
        old = Path(rec.get("old_copy") or "-")
        if not old.is_dir():
            raise RuntimeError(_t("Die alte Version ist nicht mehr da. Nimm die Sicherung:") + " " + rec.get("backup", ""))
        _sync(old, ROOT, exact=True)
    if isinstance(rec.get("stashed"), str):  # was beim Update beiseitegelegt wurde, gehört zum alten Stand
        try:
            platz = next((z.split(" ")[0] for z in _git("stash", "list", "--format=%gd %s").splitlines() if z.endswith(rec["stashed"])), "")
            if platz:
                _git("stash", "pop", platz)
        except RuntimeError:
            swallowed()  # bleibt im Stash liegen


def rollback(log=print) -> dict:
    with _allein():
        return _rollback(log)


def _rollback(log) -> dict:
    rec = last()
    if not rec:
        raise RuntimeError(_t("Es gibt kein Update, das man rückgängig machen könnte."))
    if rec["mode"] == "git":
        if _git("status", "--porcelain", "--untracked-files=no").strip():
            raise RuntimeError(_t("Im Programm-Ordner gibt es Änderungen von Hand – zuerst prüfen (git status)."))
        jetzt = _git("rev-parse", "HEAD").strip()
        if (rec["new_head"] != jetzt) if rec.get("new_head") else (rec.get("to") != current_version()):
            raise RuntimeError(_t("Seit diesem Update wurde das Programm noch einmal geändert (jetzt {version}) – automatisch zurück geht das nicht mehr.", version=current_version()))
    _restore(rec)
    _pakete()
    LAST.unlink(missing_ok=True)
    settings.set("_update_kaputt", rec.get("to") or "")  # nicht morgen von selbst wieder einspielen
    CACHE.clear()
    log(_t("Zurück auf Version {version}.", version=current_version()))
    return {"ok": True, "version": current_version()}


# ------------------------------------------------------------------ Automatik (einmal am Tag)
async def periodic(broadcast=None):
    import asyncio
    from . import push, store
    if not settings.get("update.check", True):
        return
    info = await asyncio.to_thread(check, True)
    if not info.get("available"):
        return
    if settings.get("_update_told") != info["latest"]:
        settings.set("_update_told", info["latest"])
        if broadcast:
            await broadcast({"type": "update", "latest": info["latest"], "current": info["current"], "notes": info["notes"][:600]})
        await push.send("⬆️ " + _t("Flexano-Update verfügbar"), _t("Version {neu} ist da (du hast {alt}). Einstellungen → Updates oder: flexano update", neu=info["latest"], alt=info["current"]), "info", phone=False)
    if settings.get("update.auto") and not info.get("error") and settings.get("_update_kaputt") != info["latest"] and await _ruhe():
        try:
            res = await asyncio.to_thread(apply, lambda m: store.log("Update: " + m), info)
            store.log(f"Automatisches Update {res['from']} → {res['to']} – starte neu")
            neustart.bald()
        except Exception as e:  # diese Version nicht jeden Tag aufs Neue versuchen
            settings.set("_update_kaputt", info["latest"])
            store.log(f"Automatisches Update ging nicht: {e}", "warn")
            await push.send("⬆️ " + _t("Update ging nicht"), str(e)[:300], "info", phone=False)


async def _ruhe(warten: float = 60, hoechstens: int = 240) -> bool:
    """Erst einspielen, wenn gerade nichts läuft: Der Neustart würde deine Aufgabe mittendrin abbrechen."""
    import asyncio
    from . import agent, live, micanzeige
    for _ in range(hoechstens):
        if not (agent.ACTIVE_RUNS or (live.LIVE and live.LIVE.state != "aus") or micanzeige.an()):
            return True
        await asyncio.sleep(warten)
    return False
