"""GitHub direkt in Flexano – für dich (eigene Seite) und für die KI (EIN Werkzeug „github“ mit wenigen, starken Befehlen).

Ideen dahinter:
• Jeden GitHub-Link einfach in den Chat werfen → „open“ erkennt Repo/Issue/PR/Datei/Commit/Actions-Lauf und holt alles Wichtige.
• „overview“ = was liegt bei mir an (Review-Anfragen, zugewiesene Issues, eigene PRs mit CI, Benachrichtigungen) – ein Aufruf.
• „change“ = Dateien ändern → ein Commit auf neuem Branch → auf Wunsch gleich PR („Fixes #12“) – ohne Klonen.
• „ci“ = warum ist der Build rot? → fehlgeschlagene Schritte + die wichtigen Log-Zeilen.
Öffentliche Repos gehen ohne Anmeldung. Schlüssel: Tresor „GitHub“ (oder GitHub-CLI übernehmen).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

from . import prozesse, schutz, store
from .config import settings
from .fehler import swallowed
from .i18n import t as _t
from .tools import S, _int, tool

API = "https://api.github.com"
HTTP_TRANSPORT = None  # nur für Tests
WRITE = {"issue_create", "comment", "close", "reopen", "label", "review", "merge", "change", "rerun", "release_create", "create_repo"}
WATCH = {"last": 0.0, "seen": None}  # seen: bereits gemeldete Benachrichtigungen (None = noch nie nachgesehen)


class GHError(Exception):
    """GitHub hat abgelehnt. `status` ist die Nummer der Antwort (0 = kam gar nicht erst so weit)."""

    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ Verbindung
def token() -> str:
    from . import vault
    from .mcp import secret_key
    return (vault._value("GitHub") or settings.secret("github_token") or settings.secret(secret_key("github", "token")) or "").strip()


def gh_cli_token() -> str:
    """Token aus der GitHub-CLI („gh auth login“), falls installiert und angemeldet."""
    exe = shutil.which("gh")
    if not exe:
        return ""
    try:
        from . import osapi
        r = subprocess.run([exe, "auth", "token"], capture_output=True, text=True, timeout=15,
                           **({"creationflags": 0x08000000} if osapi.IS_WIN else {}))
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


async def _holen(method: str, url: str, headers: dict, **kw):
    """Eine Anfrage an GitHub. Läuft über die gemeinsame Verbindung – das spart bei der Übersicht zwanzigmal den Aufbau."""
    import httpx

    from . import providers
    t = token()
    kopf = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Flexano", **({"Authorization": f"Bearer {t}"} if t else {}), **headers}
    kw = {"timeout": 30, **kw}
    try:
        if HTTP_TRANSPORT:
            async with httpx.AsyncClient(transport=HTTP_TRANSPORT, follow_redirects=True) as c:
                return await c.request(method, url, headers=kopf, **kw)
        return await providers.http().request(method, url, headers=kopf, **kw)
    except httpx.TransportError as e:
        raise GHError(_t("GitHub ist gerade nicht erreichbar ({grund}).", grund=type(e).__name__)) from e


def _nachricht(r) -> str:
    """Was GitHub zum Fehler schreibt, samt Einzelheiten."""
    try:
        j = r.json()
        teile = [str(j.get("message") or "")] + [str((e.get("message") or e.get("code") or e) if isinstance(e, dict) else e) for e in j.get("errors") or []]
        return "; ".join(t for t in teile if t)[:300]
    except (ValueError, AttributeError, TypeError):
        return r.text[:200]


async def call(method: str, path: str, raw: bool = False, headers: dict | None = None, **kw):
    r = await _holen(method, API + path, headers or {}, **kw)
    s = r.status_code
    if s < 400:
        return r.text if raw else r.json() if r.content else {}
    if s == 401:
        text = _t("GitHub: Schlüssel ungültig oder abgelaufen – auf der GitHub-Seite neu verbinden.")
    elif s in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
        text = _t("GitHub: Abfrage-Limit erreicht.") if token() else _t("GitHub: Abfrage-Limit erreicht (ohne Anmeldung nur 60 pro Stunde – verbinde GitHub für 5000).")
    elif s == 429 or s == 403 and ("retry-after" in r.headers or "rate limit" in _nachricht(r).lower()):
        text = _t("GitHub bremst gerade, weil zu viel auf einmal kam. Bitte in einer Minute noch einmal versuchen.")
    elif s == 403:
        text = _t("GitHub: keine Berechtigung ({grund}) – braucht der Schlüssel mehr Rechte?", grund=_nachricht(r)[:150])
    elif s == 404:
        text = _t("GitHub: nicht gefunden.") if token() else _t("GitHub: nicht gefunden (oder privat – dann GitHub verbinden).")
    elif s == 422:
        text = _t("GitHub lehnt ab: {grund}", grund=_nachricht(r))
    else:
        text = _t("GitHub meldet einen Fehler ({status}): {grund}", status=s, grund=_nachricht(r))
    raise GHError(text, s)


def split_repo(repo: str) -> tuple[str, str]:
    p = parse_url(repo) if "github.com" in (repo or "") else {}
    if p.get("owner"):
        return p["owner"], p["repo"]
    m = re.fullmatch(r"\s*([\w.-]+)/([\w.-]+?)(?:\.git)?\s*", repo or "")
    if not m:
        raise GHError(_t("Repository bitte als „besitzer/name“ oder GitHub-Link angeben."))
    return m.group(1), m.group(2)


def parse_url(url: str) -> dict:
    """github.com/o/r[/issues/1|/pull/2|/blob/ref/path|/tree/ref/path|/commit/sha|/actions/runs/9|/releases]"""
    m = re.search(r"github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/(issues|pull|pulls|blob|tree|commit|actions/runs|releases)(?:/([^/?#]+))?(/[^?#]*)?)?(?:[?#].*)?$",
                  (url or "").strip())
    if not m:
        return {}
    o, r, kind, a, rest = m.groups()
    out = {"owner": o, "repo": r, "kind": "repo"}
    if kind in ("issues", "pull", "pulls") and a and a.isdigit():
        out.update(kind="issue" if kind == "issues" else "pr", number=int(a))
    elif kind in ("blob", "tree") and a:
        out.update(kind="file", ref=a, path=(rest or "").lstrip("/"))
    elif kind == "commit" and a:
        out.update(kind="commit", sha=a)
    elif kind == "actions/runs" and a and a.isdigit():
        out.update(kind="run", run=int(a))
    elif kind == "releases":
        out.update(kind="releases")
    return out


async def me() -> dict:
    if not token():
        return {}
    try:
        u = await call("GET", "/user")
        return {"login": u.get("login"), "name": u.get("name"), "avatar": u.get("avatar_url"), "url": u.get("html_url")}
    except GHError:
        return {}


# ------------------------------------------------------------------ Lesen
def _issue(i: dict) -> dict:
    return {"number": i.get("number"), "title": i.get("title"), "state": i.get("state"), "user": (i.get("user") or {}).get("login"),
            "labels": [l.get("name") for l in i.get("labels") or []], "comments": i.get("comments", 0), "url": i.get("html_url"),
            "updated": i.get("updated_at"), "pr": "pull_request" in i,
            "repo": "/".join((i.get("repository_url") or "").split("/")[-2:]) if i.get("repository_url") else ""}


async def overview() -> dict:
    if not token():
        raise GHError(_t("Für die Übersicht bitte GitHub verbinden (GitHub-Seite → Verbinden)."))

    async def s(q):
        try:
            return [_issue(i) for i in (await call("GET", "/search/issues", params={"q": q, "per_page": 15, "sort": "updated"}))["items"]]
        except GHError:
            return []
    reviews, assigned, mine, notes, repos = await asyncio.gather(
        s("is:open is:pr review-requested:@me archived:false"), s("is:open is:issue assignee:@me archived:false"),
        s("is:open is:pr author:@me archived:false"), notifications(), my_repos())

    async def ampel(p):  # CI-Status der eigenen PRs
        try:
            o, r = p["repo"].split("/")
            p["ci"] = await ci_state(o, r, (await call("GET", f"/repos/{o}/{r}/pulls/{p['number']}"))["head"]["sha"])
        except Exception:
            p["ci"] = ""
    await asyncio.gather(*(ampel(p) for p in mine[:8]))
    return {"reviews": reviews, "assigned": assigned, "mine": mine, "notifications": notes[:15], "repos": repos[:12]}


async def notifications(streng: bool = False) -> list:
    """Benachrichtigungen. streng: sagen, warum es nicht geht, statt einfach keine zu zeigen."""
    if not token():
        if streng:
            raise GHError(_t("Dafür bitte zuerst GitHub verbinden (GitHub-Seite → Verbinden)."))
        return []
    try:
        ns = await call("GET", "/notifications", params={"per_page": 30})
    except GHError as e:
        if streng:
            raise GHError(_t("Benachrichtigungen gibt GitHub nur mit einem klassischen Schlüssel heraus (Recht „notifications“)."), 403) if e.status == 403 else e
        return []
    return [{"id": n["id"], "reason": n.get("reason"), "title": (n.get("subject") or {}).get("title"), "type": (n.get("subject") or {}).get("type"),
             "repo": (n.get("repository") or {}).get("full_name"), "updated": n.get("updated_at"),
             "url": _html((n.get("subject") or {}).get("url") or "", (n.get("repository") or {}).get("html_url", ""))} for n in ns]


def _html(api_url: str, fallback: str) -> str:
    m = re.search(r"/repos/([^/]+/[^/]+)/(issues|pulls)/(\d+)", api_url or "")
    if m:
        return f"https://github.com/{m.group(1)}/{'pull' if m.group(2) == 'pulls' else 'issues'}/{m.group(3)}"
    return fallback


async def my_repos(q: str = "") -> list:
    if q:
        items = (await call("GET", "/search/repositories", params={"q": q, "per_page": 20}))["items"]
    elif token():
        items = await call("GET", "/user/repos", params={"sort": "pushed", "per_page": 40})
    else:
        return []
    return [{"full": r["full_name"], "desc": r.get("description") or "", "private": r.get("private"), "stars": r.get("stargazers_count"),
             "lang": r.get("language"), "pushed": r.get("pushed_at"), "issues": r.get("open_issues_count"), "url": r.get("html_url")} for r in items]


async def repo_info(o: str, r: str) -> dict:
    info, langs, commits, readme = await asyncio.gather(
        call("GET", f"/repos/{o}/{r}"), call("GET", f"/repos/{o}/{r}/languages"),
        call("GET", f"/repos/{o}/{r}/commits", params={"per_page": 6}),
        call("GET", f"/repos/{o}/{r}/readme", raw=True, headers={"Accept": "application/vnd.github.raw+json"}), return_exceptions=True)
    if isinstance(info, Exception):
        raise info
    try:
        top = await call("GET", f"/repos/{o}/{r}/contents", params={"ref": info.get("default_branch")})
    except GHError:
        top = []
    return {"full": info["full_name"], "desc": info.get("description") or "", "branch": info.get("default_branch"), "private": info.get("private"),
            "stars": info.get("stargazers_count"), "forks": info.get("forks_count"), "issues": info.get("open_issues_count"),
            "topics": info.get("topics") or [], "url": info.get("html_url"), "langs": list(langs)[:6] if isinstance(langs, dict) else [],
            "commits": [{"sha": c["sha"][:7], "msg": c["commit"]["message"].split("\n")[0][:100], "who": (c["commit"]["author"] or {}).get("name"),
                         "date": (c["commit"]["author"] or {}).get("date")} for c in commits] if isinstance(commits, list) else [],
            "files": [{"name": f["name"], "type": f["type"]} for f in top] if isinstance(top, list) else [],
            "readme": readme[:4000] if isinstance(readme, str) else ""}


async def read(o: str, r: str, path: str = "", ref: str = "") -> dict:
    wo, bei = f"/repos/{o}/{r}/contents/{quote(path.strip('/'))}", {"params": {"ref": ref}} if ref else {}
    j = await call("GET", wo, **bei)
    if isinstance(j, list):
        return {"dir": path or "/", "items": sorted(({"name": f["name"], "type": f["type"], "size": f.get("size", 0), "path": f["path"]} for f in j),
                                                    key=lambda x: (x["type"] != "dir", x["name"].lower()))}
    if j.get("encoding") == "base64" and j.get("content") is not None:
        data = base64.b64decode(j["content"])
        try:
            return {"file": j["path"], "size": j.get("size"), "text": data.decode("utf-8"), "sha": j.get("sha")}
        except UnicodeDecodeError:
            return {"file": j["path"], "size": j.get("size"), "binary": True, "url": j.get("html_url")}
    if j.get("encoding") == "none" and (j.get("size") or 0) < 5_000_000:  # über 1 MB schickt GitHub den Inhalt nur noch roh
        text = await call("GET", wo, raw=True, headers={"Accept": "application/vnd.github.raw+json"}, **bei)
        if "\0" not in text[:4000]:
            return {"file": j["path"], "size": j.get("size"), "text": text, "sha": j.get("sha")}
    return {"file": j.get("path"), "size": j.get("size"), "binary": True, "url": j.get("html_url"), "note": _t("zu groß zum Anzeigen")}


async def issues(o: str, r: str, state: str = "open", kind: str = "issue", labels: str = "") -> list:
    q = f"repo:{o}/{r} is:{'pr' if kind == 'pr' else 'issue'}" + ("" if state == "all" else f" is:{state or 'open'}") + \
        "".join(f' label:"{l.strip()}"' for l in labels.split(",") if l.strip())
    return [_issue(i) for i in (await call("GET", "/search/issues", params={"q": q, "per_page": 30, "sort": "updated"}))["items"]]


async def issue(o: str, r: str, n: int) -> dict:
    i, comments = await asyncio.gather(call("GET", f"/repos/{o}/{r}/issues/{n}"),
                                       call("GET", f"/repos/{o}/{r}/issues/{n}/comments", params={"per_page": 30}))
    d = _issue(i)
    d.update(body=(i.get("body") or "")[:6000], repo=f"{o}/{r}",
             thread=[{"user": (c.get("user") or {}).get("login"), "body": (c.get("body") or "")[:1500], "date": c.get("created_at")} for c in comments[-20:]])
    return d


async def ci_state(o: str, r: str, sha: str) -> str:
    """grün / rot / läuft / '' – aus Checks und Status zusammen."""
    try:
        cr, st = await asyncio.gather(call("GET", f"/repos/{o}/{r}/commits/{sha}/check-runs", params={"per_page": 50}),
                                      call("GET", f"/repos/{o}/{r}/commits/{sha}/status"))
    except GHError:
        return ""
    runs = cr.get("check_runs") or []
    concl = [c.get("conclusion") for c in runs]
    if any(c in ("failure", "timed_out", "cancelled", "action_required") for c in concl) or st.get("state") == "failure":
        return "rot"
    if any(c.get("status") != "completed" for c in runs) or (st.get("state") == "pending" and st.get("total_count")):
        return "läuft"
    return "grün" if runs or st.get("total_count") else ""


async def pr(o: str, r: str, n: int) -> dict:
    p, files, reviews, comments = await asyncio.gather(
        call("GET", f"/repos/{o}/{r}/pulls/{n}"), call("GET", f"/repos/{o}/{r}/pulls/{n}/files", params={"per_page": 100}),
        call("GET", f"/repos/{o}/{r}/pulls/{n}/reviews"), call("GET", f"/repos/{o}/{r}/issues/{n}/comments", params={"per_page": 20}))
    budget, fl = 30000, []
    for f in files:
        patch = f.get("patch") or ""
        take = patch[:max(0, min(len(patch), budget, 6000))]
        budget -= len(take)
        fl.append({"file": f["filename"], "status": f["status"], "add": f["additions"], "del": f["deletions"], "patch": take,
                   "cut": len(take) < len(patch)})
    return {"number": n, "title": p["title"], "state": "merged" if p.get("merged") else p["state"], "draft": p.get("draft"),
            "user": p["user"]["login"], "head": p["head"]["ref"], "base": p["base"]["ref"], "body": (p.get("body") or "")[:5000],
            "mergeable": p.get("mergeable"), "url": p["html_url"], "ci": await ci_state(o, r, p["head"]["sha"]),
            "files": fl, "reviews": [{"user": v["user"]["login"], "state": v["state"]} for v in reviews][-10:],
            "thread": [{"user": c["user"]["login"], "body": (c.get("body") or "")[:1200]} for c in comments][-10:]}


async def runs(o: str, r: str) -> list:
    j = await call("GET", f"/repos/{o}/{r}/actions/runs", params={"per_page": 15})
    return [{"id": x["id"], "name": x.get("name"), "title": x.get("display_title"), "status": x.get("status"), "result": x.get("conclusion"),
             "branch": x.get("head_branch"), "url": x.get("html_url"), "date": x.get("created_at")} for x in j.get("workflow_runs") or []]


_ERR = re.compile(r"error|fail|exception|traceback|assert|denied|not found|cannot|fatal|✗|❌", re.I)


async def ci_doctor(o: str, r: str, run_id: int = 0) -> dict:
    """Warum ist der Build rot? Fehlgeschlagene Jobs/Schritte + die wichtigen Log-Zeilen."""
    if not run_id:
        rs = [x for x in await runs(o, r) if x["result"] in ("failure", "timed_out", "cancelled")]
        if not rs:
            return {"ok": True, "text": _t("Kein fehlgeschlagener Lauf in letzter Zeit.") + " 🎉"}
        run_id = rs[0]["id"]
    run = await call("GET", f"/repos/{o}/{r}/actions/runs/{run_id}")
    jobs = (await call("GET", f"/repos/{o}/{r}/actions/runs/{run_id}/jobs", params={"per_page": 50})).get("jobs") or []
    out = []
    for jb in jobs:
        if jb.get("conclusion") not in ("failure", "timed_out", "cancelled"):
            continue
        steps = [s["name"] for s in jb.get("steps") or [] if s.get("conclusion") == "failure"]
        try:
            log = await call("GET", f"/repos/{o}/{r}/actions/jobs/{jb['id']}/logs", raw=True)
        except GHError as e:
            log = f"(Log nicht lesbar: {e})"
        lines = [re.sub(r"^\S+Z\s", "", l) for l in log.splitlines()]
        hits = [i for i, l in enumerate(lines) if _ERR.search(l)]
        pick = []
        for i in hits[-12:]:
            pick += lines[max(0, i - 2):i + 3]
        tail = "\n".join(dict.fromkeys(pick))[-5000:] or "\n".join(lines[-60:])[-5000:]
        out.append({"job": jb["name"], "steps": steps, "log": tail, "url": jb.get("html_url")})
    return {"ok": False, "run": run_id, "name": run.get("name"), "branch": run.get("head_branch"), "commit": (run.get("head_commit") or {}).get("message", "")[:120],
            "url": run.get("html_url"), "jobs": out}


async def releases(o: str, r: str) -> list:
    return [{"tag": x["tag_name"], "name": x.get("name"), "draft": x.get("draft"), "pre": x.get("prerelease"), "date": x.get("published_at"),
             "url": x.get("html_url"), "assets": [a["name"] for a in x.get("assets") or []]} for x in await call("GET", f"/repos/{o}/{r}/releases", params={"per_page": 10})]


async def search(q: str, kind: str = "code") -> list:
    kind = kind if kind in ("code", "issues", "repositories", "commits") else "code"
    items = (await call("GET", f"/search/{kind}", params={"q": q, "per_page": 20}))["items"]
    if kind == "code":
        return [{"repo": i["repository"]["full_name"], "path": i["path"], "url": i["html_url"]} for i in items]
    if kind == "issues":
        return [_issue(i) for i in items]
    if kind == "repositories":
        return [{"full": i["full_name"], "desc": i.get("description") or "", "stars": i.get("stargazers_count")} for i in items]
    return [{"repo": i["repository"]["full_name"], "sha": i["sha"][:7], "msg": i["commit"]["message"].split("\n")[0]} for i in items]


# ------------------------------------------------------------------ Schreiben
async def _stand(o: str, r: str, branch: str, warten: bool = False) -> str:
    """Letzter Commit eines Zweigs. warten: Das Repository ist gerade erst entstanden, da dauert es ein paar Sekunden."""
    for versuch in range(8):
        try:
            return (await call("GET", f"/repos/{o}/{r}/git/ref/heads/{quote(branch)}"))["object"]["sha"]
        except GHError as e:
            if not warten or e.status not in (404, 409) or versuch == 7:
                raise
            await asyncio.sleep(0 if HTTP_TRANSPORT else 1)
    raise AssertionError  # pragma: no cover


async def commit(o: str, r: str, branch: str, files: dict[str, str | bytes | None], message: str, von: str = "") -> str:
    """Mehrere Dateien in EINEM Commit schreiben (None = löschen) → Nummer des Commits, '' wenn alles schon so ist.
    von: Diesen Zweig als Anfang nehmen und `branch` neu anlegen."""
    kopf = await _stand(o, r, von or branch, warten=not von)
    baum = (await call("GET", f"/repos/{o}/{r}/git/commits/{kopf}"))["tree"]["sha"]
    try:
        da = {e["path"]: e for e in (await call("GET", f"/repos/{o}/{r}/git/trees/{baum}", params={"recursive": "1"})).get("tree") or []}
    except GHError:
        da = {}
    tree = []
    for path, inhalt in files.items():
        path = str(path).strip().strip("/")
        if not path or any(t in ("", ".", "..") for t in path.split("/")):
            raise GHError(_t("Ungültiger Pfad: {pfad}", pfad=path))
        alt = da.get(path) or {}
        if inhalt is None:
            if alt or not da:
                tree.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            continue
        roh = inhalt if isinstance(inhalt, bytes) else str(inhalt).encode()
        if alt.get("sha") == hashlib.sha1(b"blob %d\0" % len(roh) + roh).hexdigest():
            continue  # steht dort schon genau so
        eintrag = {"path": path, "mode": "100755" if alt.get("mode") == "100755" else "100644", "type": "blob"}  # Skripte bleiben ausführbar
        if isinstance(inhalt, bytes):
            eintrag["sha"] = (await call("POST", f"/repos/{o}/{r}/git/blobs", json={"content": base64.b64encode(roh).decode(), "encoding": "base64"}, timeout=180))["sha"]
        else:
            eintrag["content"] = str(inhalt)
        tree.append(eintrag)
    if not tree:
        return ""
    t = await call("POST", f"/repos/{o}/{r}/git/trees", json={"base_tree": baum, "tree": tree}, timeout=90)
    cm = await call("POST", f"/repos/{o}/{r}/git/commits", json={"message": message, "tree": t["sha"], "parents": [kopf]})
    if von:
        await call("POST", f"/repos/{o}/{r}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": cm["sha"]})
    else:
        await call("PATCH", f"/repos/{o}/{r}/git/refs/heads/{quote(branch)}", json={"sha": cm["sha"]})
    return cm["sha"]


async def change(o: str, r: str, files: dict, message: str, branch: str = "", base: str = "", open_pr: bool = True,
                 title: str = "", body: str = "", issue_no: int = 0) -> dict:
    """Mehrere Dateien in EINEM Commit ändern (Inhalt = None → Datei löschen), auf neuem Branch, optional PR."""
    if not files:
        raise GHError(_t("Keine Dateien angegeben."))
    base = base or (await call("GET", f"/repos/{o}/{r}"))["default_branch"]
    branch = branch or ("flexano/" + re.sub(r"[^\w-]+", "-", (title or message).lower())[:40].strip("-") + "-" + time.strftime("%m%d%H%M"))
    try:  # Branch gibt es schon? → darauf weiter committen
        await _stand(o, r, branch)
        von = ""
    except GHError as e:
        if e.status != 404:
            raise
        von = base
    sha = await commit(o, r, branch, files, message + (f"\n\nFixes #{issue_no}" if issue_no and not open_pr else ""), von)
    if not sha:
        raise GHError(_t("Auf GitHub steht schon genau das. Es gibt nichts zu ändern."))
    out = {"branch": branch, "commit": sha[:7], "commit_url": f"https://github.com/{o}/{r}/commit/{sha}", "pr": None}
    if open_pr and branch != base:
        try:
            p = await call("POST", f"/repos/{o}/{r}/pulls", json={"title": title or message.split("\n")[0][:120], "head": branch, "base": base,
                                                                  "body": (body or "") + (f"\n\nFixes #{issue_no}" if issue_no else "") + "\n\n— erstellt mit Flexano"})
            out["pr"] = {"number": p["number"], "url": p["html_url"]}
        except GHError as e:
            if "already exists" not in str(e):
                raise
    store.log(f"GitHub: {o}/{r} – {len(files)} Datei(en) auf {branch} committet" + (f", PR #{out['pr']['number']}" if out["pr"] else ""))
    return out


def _gehoert_zu(dest: Path, o: str, r: str) -> bool:
    """Liegt in diesem Ordner wirklich o/r – und nicht ein gleichnamiges Projekt von jemand anderem?"""
    git = dest / ".git" / "config"
    try:
        text = (git if git.is_file() else dest / ".flexano-herkunft").read_text("utf-8", "replace")
    except OSError:
        return False
    return bool(re.search(rf"(?:^|[/:]){re.escape(o)}/{re.escape(r)}(?:\.git)?/?\s*$", text, re.M | re.I))


async def clone(o: str, r: str, ref: str = "") -> str:
    ordner = Path(settings.get("tools.workdir") or Path.home()) / "GitHub"
    ordner.mkdir(parents=True, exist_ok=True)
    dest = ordner / r
    if dest.exists() and not _gehoert_zu(dest, o, r):
        dest = ordner / f"{o}-{r}"
    if dest.exists():
        return _t("{pfad} (war schon da)", pfad=dest)
    info = await call("GET", f"/repos/{o}/{r}")
    if (git := shutil.which("git")) and not info.get("private") and not HTTP_TRANSPORT and not ref.startswith("-"):
        res = await prozesse.run([git, "clone", "--depth", "50", *(["--branch", ref] if ref else []), f"https://github.com/{o}/{r}.git", str(dest)], timeout=600)
        if res.code == 0:
            return str(dest)
        shutil.rmtree(dest, ignore_errors=True)  # halb geladen; ref kann auch ein einzelner Commit sein → als Archiv holen
    z = await _holen("GET", f"{API}/repos/{o}/{r}/zipball/{quote(ref or info.get('default_branch') or '')}", {}, timeout=300)
    if z.status_code != 200:
        raise GHError(_t("Herunterladen ging nicht ({status}).", status=z.status_code), z.status_code)

    def auspacken():
        with tempfile.TemporaryDirectory(prefix=".laden-", dir=ordner) as tmp:
            with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
                zf.extractall(tmp)
            innen = next(p for p in Path(tmp).iterdir() if p.is_dir())
            (innen / ".flexano-herkunft").write_text(f"{o}/{r}\n", "utf-8")
            innen.rename(dest)
    await asyncio.to_thread(auspacken)
    return str(dest)


# ------------------------------------------------------------------ Wächter (Push bei Wichtigem)
async def watch(broadcast=None):
    if not token() or not settings.get("github.watch", True):
        return
    WATCH["last"] = time.time()
    wichtig = {"review_requested": "👀 " + _t("Review-Anfrage"), "mention": "💬 " + _t("Erwähnt"), "assign": "📌 " + _t("Zugewiesen"), "ci_activity": "🔴 " + _t("Build"),
               "security_alert": "🛡 " + _t("Sicherheit"), "team_mention": "💬 " + _t("Team erwähnt")}
    try:
        alle = await notifications(streng=True)
    except GHError:
        swallowed()  # kein Netz oder kein Recht: beim nächsten Mal wieder, ohne etwas für gesehen zu halten
        return
    bekannt, WATCH["seen"] = WATCH["seen"], {f"{n['id']}|{n['updated']}" for n in alle}
    if bekannt is None:  # beim Start nicht alles Alte melden
        return
    neu = [n for n in alle if n["reason"] in wichtig and f"{n['id']}|{n['updated']}" not in bekannt]
    if neu:
        from . import channels
        text = "\n".join(f"{wichtig[n['reason']]}: {n['title']} ({n['repo']})\n{n['url']}" for n in neu[:6])
        await channels.deliver("🐙 GitHub", text, settings.get("github.watch_target") or "dashboard", "", broadcast)


def watch_due() -> bool:
    return bool(token()) and settings.get("github.watch", True) and time.time() - WATCH["last"] > 60 * max(5, int(settings.get("github.watch_minutes") or 10))


# ------------------------------------------------------------------ Werkzeug für die KI: EIN Werkzeug, wenige Befehle
def _fmt_issue(i: dict) -> str:
    return (f"#{i['number']} {'[PR] ' if i.get('pr') else ''}{i['title']} – {i.get('user')}" + (f" [{', '.join(i['labels'])}]" if i.get("labels") else "")
            + (f" · {i['repo']}" if i.get("repo") else "") + (f" · CI {i['ci']}" if i.get("ci") else ""))


def _inhalte(files) -> str:
    """Was „change“ auf GitHub schreibt – Datei für Datei, damit man weiß, was man erlaubt."""
    if not isinstance(files, dict):
        return schutz.sichtbar(files, 2000)
    platz, zeilen, texte = 6000, [], []
    for pfad, inhalt in files.items():
        if inhalt is None:
            zeilen.append("🗑 " + _t("{datei} wird GELÖSCHT", datei=pfad))
            continue
        text = str(inhalt)
        zeilen.append(f"• {pfad} (" + _t("{n} Zeichen", n=len(text)) + ")")
        if platz > 200:
            texte.append(f"── {pfad} ──\n{schutz.sichtbar(text, platz)}")
            platz -= len(text)
    rest = [k for k, v in files.items() if v is not None][len(texte):]
    return "\n".join(zeilen) + ("\n\n" + "\n\n".join(texte) if texte else "") + ("\n\n" + _t("Nicht gezeigt: {liste}", liste=", ".join(rest)) if rest else "")


def _approval(a):
    act = str(a.get("action") or "").lower().strip()
    if act not in WRITE:
        return None
    n, name = a.get("number"), str(a.get("name") or "")
    if act == "change":
        zweig = f"„{a['branch']}“" if a.get("branch") else _t("neuer Zweig")
        was = _t("{n} Datei(en) schreiben auf {zweig}", n=len(a.get("files") or {}), zweig=zweig) + (" + " + _t("Pull Request öffnen") if a.get("pr", True) is not False else "")
        was += "\n" + _t("Nachricht: {text}", text=a.get("message") or a.get("title") or "–") + "\n\n" + _inhalte(a.get("files"))
    else:
        was = {"issue_create": _t("Issue anlegen: {titel}", titel=a.get("title")), "comment": _t("Kommentar zu #{n} schreiben", n=n),
               "close": _t("#{n} schließen", n=n), "reopen": _t("#{n} wieder öffnen", n=n), "label": _t("Labels an #{n}: {labels}", n=n, labels=a.get("labels")),
               "review": _t("PR #{n} bewerten: {art}", n=n, art=a.get("event") or "COMMENT"), "merge": _t("PR #{n} MERGEN ({art})", n=n, art=a.get("method") or "squash"),
               "rerun": _t("Fehlgeschlagene Jobs von Lauf {n} neu starten", n=a.get("run")),
               "release_create": _t("Release {tag} ÖFFENTLICH herausgeben", tag=a.get("tag")) + (f" „{name}“" if name else ""),
               "create_repo": _t("Repository „{name}“ anlegen ({art})", name=name, art=_t("privat") if a.get("private", True) is not False else _t("ÖFFENTLICH"))}[act]
    wo = a.get("repo") or a.get("url") or ""
    return f"GitHub {wo}: {was}" + (f"\n\n{schutz.sichtbar(a['body'], 4000)}" if a.get("body") else "")


@tool("github", "apps",
      "GITHUB – alles in einem Werkzeug. Wirf einfach Links rein: action=open url=<jeder GitHub-Link> (Repo, Issue, PR, Datei, Commit, "
      "Actions-Lauf) holt alles Wichtige. Weitere Aktionen: overview (was liegt bei mir an), repos (query), repo, read (path, ref), "
      "search (query, kind code/issues/repositories/commits), issues (state, labels, kind=pr für PRs), issue (number), pr (number: Diff, "
      "Checks, Reviews), ci (warum ist der Build rot? optional run), runs, releases, notifications, clone. Schreiben (fragt vorher): "
      "issue_create (title, body, labels), comment (number, body), close/reopen (number), label (number, labels), review (number, "
      "event APPROVE/COMMENT/REQUEST_CHANGES, body), merge (number, method), change (files={pfad: neuer Inhalt} → EIN Commit auf neuem "
      "Branch + PR; issue=Nr. für „Fixes #Nr“; pr=false nur Branch), rerun (run), release_create (tag, name, body), create_repo (name, private). "
      "Repo als „besitzer/name“ oder Link.",
      {"action": S("open | overview | repos | repo | read | search | issues | issue | pr | ci | runs | releases | notifications | clone | "
                   "issue_create | comment | close | reopen | label | review | merge | change | rerun | release_create | create_repo"),
       "url": S("GitHub-Link"), "repo": S("besitzer/name"), "number": S("Issue/PR-Nummer", "integer"), "path": S("Datei/Ordner"),
       "ref": S("Branch/Tag/Commit"), "query": S("Suche"), "kind": S("Art"), "state": S("open/closed/all"), "labels": S("Labels, Komma-getrennt"),
       "title": S("Titel"), "body": S("Text (Markdown)"), "event": S("APPROVE, COMMENT oder REQUEST_CHANGES"), "method": S("squash/merge/rebase"),
       "files": S("Für change: {\"pfad\": \"kompletter neuer Inhalt\"} – null löscht", "object"), "message": S("Commit-Nachricht"),
       "branch": S("Branch für change"), "base": S("Ziel-Branch (Standard: Haupt-Branch)"), "pr": S("Für change: PR öffnen (Standard ja)", "boolean"),
       "issue": S("Für change: Issue-Nummer, die damit erledigt ist", "integer"), "run": S("Actions-Lauf-ID", "integer"), "tag": S("Tag"),
       "name": S("Name"), "private": S("privat", "boolean")}, ["action"], _approval)
async def t_github(a, ctx):
    from .features import untrusted
    act = str(a.get("action") or "").lower().strip()
    try:
        text = await _aktion(act, a)
    except GHError as e:
        return str(e)
    except KeyError as e:
        return f"Unbekannte Art von Link/Aktion ({e})."
    return text if act in WRITE or act == "clone" else untrusted(text, "GitHub")  # Issues, Kommentare und Code schreiben andere Leute


async def _aktion(act: str, a: dict) -> str:
    if act == "open":
        p = parse_url(str(a.get("url") or a.get("repo") or ""))
        if not p:
            raise GHError(_t("Das ist kein GitHub-Link."))
        a = {**a, "repo": f"{p['owner']}/{p['repo']}", "number": p.get("number"), "path": p.get("path"), "ref": p.get("ref"), "run": p.get("run")}
        act = {"repo": "repo", "issue": "issue", "pr": "pr", "file": "read", "run": "ci", "releases": "releases", "commit": "commit"}[p["kind"]]
        if act == "commit":
            c = await call("GET", f"/repos/{p['owner']}/{p['repo']}/commits/{p['sha']}")
            files = "\n".join(f"- {f['filename']} (+{f['additions']}/-{f['deletions']})\n{(f.get('patch') or '')[:3000]}" for f in c.get("files") or [])
            return f"Commit {c['sha'][:7]} von {c['commit']['author']['name']}: {c['commit']['message']}\n{files[:20000]}"
    if act == "overview":
        ov = await overview()
        parts = []
        for key, label in (("reviews", "👀 Warten auf dein Review"), ("assigned", "📌 Dir zugewiesen"), ("mine", "🔀 Deine offenen PRs")):
            if ov[key]:
                parts.append(label + ":\n" + "\n".join("- " + _fmt_issue(i) for i in ov[key][:10]))
        if ov["notifications"]:
            parts.append("🔔 Benachrichtigungen:\n" + "\n".join(f"- [{n['reason']}] {n['title']} ({n['repo']})" for n in ov["notifications"][:10]))
        return "\n\n".join(parts) or "Nichts offen – alles erledigt. 🎉"
    if act == "notifications":
        ns = await notifications(streng=True)
        return "\n".join(f"- [{n['reason']}] {n['type']}: {n['title']} ({n['repo']}) {n['url']}" for n in ns) or "Keine Benachrichtigungen."
    if act == "repos":
        rs = await my_repos(str(a.get("query") or ""))
        return "\n".join(f"- {x['full']}{' 🔒' if x['private'] else ''} ⭐{x['stars']} {x['lang'] or ''} – {x['desc'][:100]}" for x in rs) or "Keine Repositories."
    if act == "search":
        res = await search(str(a.get("query") or ""), str(a.get("kind") or "code"))
        return "\n".join("- " + (_fmt_issue(x) if "number" in x else " ".join(str(v) for v in x.values())) for x in res) or "Nichts gefunden."
    if act == "create_repo":
        j = await call("POST", "/user/repos", json={"name": a.get("name"), "private": a.get("private", True) is not False, "description": a.get("body") or "",
                                                    "auto_init": True})
        return f"✅ Repository angelegt: {j['html_url']}"
    o, r = split_repo(str(a.get("repo") or a.get("url") or ""))
    n = _int(a.get("number"), 0, 0)
    if not n and act in ("issue", "pr", "comment", "close", "reopen", "label", "review", "merge"):
        raise GHError("Es fehlt number: die Nummer des Issues oder Pull Requests (steht in issues bzw. im Link).")
    if act == "rerun" and not _int(a.get("run"), 0, 0):
        raise GHError("Es fehlt run: die Nummer des Laufs (steht in runs).")
    if act == "repo":
        d = await repo_info(o, r)
        return (f"{d['full']}{' 🔒' if d['private'] else ''} – {d['desc']}\n⭐{d['stars']} · Forks {d['forks']} · offene Issues/PRs {d['issues']} · "
                f"Haupt-Branch {d['branch']} · Sprachen {', '.join(d['langs'])}\nDateien: {', '.join(f['name'] + ('/' if f['type'] == 'dir' else '') for f in d['files'])}\n"
                "Letzte Commits:\n" + "\n".join(f"- {c['sha']} {c['msg']} ({c['who']})" for c in d["commits"]) + f"\n\nREADME:\n{d['readme'][:3000]}")
    if act == "read":
        d = await read(o, r, str(a.get("path") or ""), str(a.get("ref") or ""))
        if "items" in d:
            return f"{o}/{r}/{d['dir']}:\n" + "\n".join(f"- {x['name']}{'/' if x['type'] == 'dir' else ''}" for x in d["items"])
        if d.get("binary"):
            return f"{d['file']}: Binärdatei/zu groß ({d.get('size')} Bytes) – {d.get('url')}"
        return f"{d['file']} ({d['size']} Bytes):\n{d['text'][:25000]}"
    if act == "issues":
        items = await issues(o, r, str(a.get("state") or "open"), str(a.get("kind") or "issue"), str(a.get("labels") or ""))
        return "\n".join("- " + _fmt_issue(i) for i in items) or "Keine."
    if act == "issue":
        d = await issue(o, r, n)
        return (f"{'PR' if d['pr'] else 'Issue'} #{n}: {d['title']} [{d['state']}] von {d['user']} {d['labels']}\n{d['url']}\n\n{d['body']}\n\n"
                + "\n\n".join(f"— {c['user']}: {c['body']}" for c in d["thread"]))
    if act == "pr":
        d = await pr(o, r, n)
        files = "\n\n".join(f"### {f['file']} ({f['status']}, +{f['add']}/-{f['del']})\n{f['patch']}" + (" …(gekürzt)" if f["cut"] else "") for f in d["files"])
        return (f"PR #{n}: {d['title']} [{d['state']}{', Entwurf' if d['draft'] else ''}] von {d['user']} · {d['head']} → {d['base']} · CI: {d['ci'] or '–'} · "
                f"mergebar: {d['mergeable']}\n{d['url']}\nReviews: {', '.join(v['user'] + '=' + v['state'] for v in d['reviews']) or 'keine'}\n\n{d['body']}\n\n"
                f"GEÄNDERTE DATEIEN:\n{files}")
    if act == "ci":
        d = await ci_doctor(o, r, _int(a.get("run"), 0, 0))
        if d.get("ok"):
            return d["text"]
        return (f"🔴 Lauf {d['run']} „{d['name']}“ auf {d['branch']} ({d['commit']})\n{d['url']}\n\n" +
                "\n\n".join(f"Job „{j['job']}“ – fehlgeschlagen bei: {', '.join(j['steps']) or '?'}\n```\n{j['log']}\n```" for j in d["jobs"]))
    if act == "runs":
        return "\n".join(f"- {x['id']} {x['name']}: {x['title']} [{x['status']}/{x['result'] or '…'}] {x['branch']}" for x in await runs(o, r)) or "Keine Läufe."
    if act == "releases":
        return "\n".join(f"- {x['tag']} {x['name'] or ''}{' (Entwurf)' if x['draft'] else ''} {x['date'] or ''} {x['assets']}" for x in await releases(o, r)) or "Keine Releases."
    if act == "clone":
        return "✅ Liegt jetzt in: " + await clone(o, r, str(a.get("ref") or ""))
    if act == "issue_create":
        labels = [l.strip() for l in str(a.get("labels") or "").split(",") if l.strip()]
        j = await call("POST", f"/repos/{o}/{r}/issues", json={"title": a.get("title"), "body": a.get("body") or "", **({"labels": labels} if labels else {})})
        return f"✅ Issue #{j['number']} angelegt: {j['html_url']}"
    if act == "comment":
        j = await call("POST", f"/repos/{o}/{r}/issues/{n}/comments", json={"body": a.get("body") or ""})
        return f"✅ Kommentiert: {j['html_url']}"
    if act in ("close", "reopen"):
        await call("PATCH", f"/repos/{o}/{r}/issues/{n}", json={"state": "closed" if act == "close" else "open"})
        return f"✅ #{n} {'geschlossen' if act == 'close' else 'wieder offen'}."
    if act == "label":
        await call("POST", f"/repos/{o}/{r}/issues/{n}/labels", json={"labels": [l.strip() for l in str(a.get("labels") or "").split(",") if l.strip()]})
        return f"✅ Labels an #{n} gesetzt."
    if act == "review":
        ev = str(a.get("event") or "COMMENT").upper()
        await call("POST", f"/repos/{o}/{r}/pulls/{n}/reviews", json={"event": ev, "body": a.get("body") or ""})
        return f"✅ Review für PR #{n} abgegeben ({ev})."
    if act == "merge":
        j = await call("PUT", f"/repos/{o}/{r}/pulls/{n}/merge", json={"merge_method": str(a.get("method") or "squash")})
        return f"✅ PR #{n} gemergt ({j.get('sha', '')[:7]})."
    if act == "change":
        files = a.get("files") or {}
        if not isinstance(files, dict):
            return "files muss ein Objekt {pfad: inhalt} sein."
        res = await change(o, r, files, str(a.get("message") or a.get("title") or "Änderung von Flexano"), str(a.get("branch") or ""),
                           str(a.get("base") or ""), a.get("pr", True) is not False, str(a.get("title") or ""), str(a.get("body") or ""), _int(a.get("issue"), 0, 0))
        return (f"✅ Commit {res['commit']} auf Branch „{res['branch']}“: {res['commit_url']}" +
                (f"\nPR #{res['pr']['number']}: {res['pr']['url']}" if res["pr"] else ""))
    if act == "rerun":
        await call("POST", f"/repos/{o}/{r}/actions/runs/{_int(a.get('run'), 0, 0)}/rerun-failed-jobs")
        return "✅ Fehlgeschlagene Jobs laufen neu."
    if act == "release_create":
        j = await call("POST", f"/repos/{o}/{r}/releases", json={"tag_name": a.get("tag"), "name": a.get("name") or a.get("tag"), "body": a.get("body") or "",
                                                                "generate_release_notes": not a.get("body")})
        return f"✅ Release veröffentlicht: {j['html_url']}"
    raise GHError("Unbekannte Aktion.")
