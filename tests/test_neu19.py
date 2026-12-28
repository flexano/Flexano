"""Tests 1.9.1: Fernseher-Schnellbefehle, Projekte veröffentlichen (GitHub Pages / Netlify), Notizen ↔ Notion.
Alles ohne Internet: GitHub, Netlify und Notion werden nachgebildet.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx
import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from flexano import grundlagen as g, projekte, server  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.tools import TOOLS, Ctx  # noqa: E402


def run(c):
    return asyncio.run(c)


def ctx():
    async def emit(ev):
        pass

    async def approve(*a, **k):
        return True
    return Ctx(emit=emit, approve=approve, source="test")


# ------------------------------------------------------------------ Fernseher
@pytest.fixture
def tv(monkeypatch):
    calls = []

    async def fake(*cmd, timeout=20, binary=False):
        calls.append(cmd)
        if "get-state" in cmd:
            return 0, "device"
        return 0, ""
    monkeypatch.setattr(g, "adb_path", lambda: "adb")
    monkeypatch.setattr(g, "_run", fake)

    async def erreichbar(ip, port, timeout=0.6):
        return True
    monkeypatch.setattr(g, "_port_open", erreichbar)
    settings.set("tv.device", "192.168.1.50:5555")
    yield calls
    settings.set("tv.device", "")


def test_mach_netflix_an(tv):
    ans = run(g.tv_quick("Mach Netflix an", ctx()))
    assert "Netflix" in ans and any("com.netflix.ninja" in c for c in tv)
    assert all(c[1:3] == ("-s", "192.168.1.50:5555") for c in tv if "shell" in c)  # Standard-Fernseher ohne IP


def test_fernseher_aus_und_lauter(tv):
    assert "aus" in run(g.tv_quick("Mach den Fernseher aus", ctx())).lower() and tv[-1][-1] == "223"
    assert "aus" in run(g.tv_quick("Fernseher aus", ctx())).lower()
    run(g.tv_quick("TV lauter", ctx()))
    assert tv[-1][-3:] == ("24", "24", "24")


def test_keine_schnellbefehle_fuer_normale_fragen(tv):
    for t in ("Wie viel kostet Netflix?", "Bau mir eine Webseite über Netflix", "Mach mir einen Kaffee"):
        assert run(g.tv_quick(t, ctx())) is None
    settings.set("tv.device", "")
    assert run(g.tv_quick("Mach Netflix an", ctx())) is None  # ohne Fernseher: normale KI


def test_fernseher_nicht_erreichbar_antwortet_sofort(tv, monkeypatch):
    async def weg(ip, port, timeout=0.6):
        return None
    monkeypatch.setattr(g, "_port_open", weg)
    assert "antwortet gerade nicht" in run(g.tv_quick("Mach Netflix an", ctx())) and not tv


def test_fernbedienung_nur_harmlose_aktionen(tv):
    c = TestClient(server.app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))
    assert c.post("/api/tv", json={"action": "shell", "command": "reboot"}).status_code == 400
    assert "✅" in c.post("/api/tv", json={"action": "key", "value": "home"}).json()["text"]


# ------------------------------------------------------------------ Veröffentlichen
@pytest.fixture
def projekt():
    d = projekte.pdir("hallo-welt")
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.html").write_text("<h1>Hallo</h1>", "utf-8")
    (d / "projekt.json").write_text(json.dumps({"title": "Hallo Welt", "kind": "web"}), "utf-8")
    yield d
    projekte.HTTP_TRANSPORT = None


def test_veroeffentlichen_fragt_immer():
    assert TOOLS["project_publish"].force_ask and "ÖFFENTLICH" in TOOLS["project_publish"].needs_approval({"name": "hallo-welt"})


def test_ohne_schluessel_kommt_anleitung(projekt, monkeypatch):
    monkeypatch.setattr(projekte, "_token", lambda kind: "")
    assert "secret_request" in run(TOOLS["project_publish"].fn({"name": "hallo-welt"}, ctx()))


class GitHub:
    """GitHub im Kleinen: ein Konto, Repositories mit einem Zweig, Commits, Pages."""

    def __init__(self):
        self.repos, self.pages, self.commits, self.neu, self.blobs, self.traege = {}, set(), [], [], {}, 0

    def __call__(self, req: httpx.Request):
        m, p, body = req.method, req.url.path, json.loads(req.content) if req.content else {}
        if p == "/user":
            return httpx.Response(200, json={"login": "testnutzer"})
        if p == "/user/repos":
            self.neu.append(body)
            self.repos[body["name"]], self.traege = {"README.md": b"# von GitHub"}, 2
            return httpx.Response(201, json={"default_branch": "main"})
        _, _, _, repo, *rest = p.split("/")
        if repo not in self.repos:
            return httpx.Response(404, json={"message": "Not Found"})
        dateien, wo = self.repos[repo], "/".join(rest)
        if not wo:
            return httpx.Response(200, json={"default_branch": "main"})
        if wo == "git/ref/heads/main":
            if self.traege:  # gleich nach dem Anlegen gibt es den Zweig noch nicht
                self.traege -= 1
                return httpx.Response(409, json={"message": "Git Repository is empty."})
            return httpx.Response(200, json={"object": {"sha": "c0"}})
        if wo == "git/commits/c0":
            return httpx.Response(200, json={"tree": {"sha": "t0"}})
        if wo == "git/trees/t0":
            return httpx.Response(200, json={"tree": [{"path": k, "mode": "100644", "sha": hashlib.sha1(b"blob %d\0" % len(v) + v).hexdigest()} for k, v in dateien.items()]})
        if wo == "git/blobs":
            sha = f"b{len(self.blobs)}"
            self.blobs[sha] = base64.b64decode(body["content"])
            return httpx.Response(201, json={"sha": sha})
        if wo == "git/trees":
            for e in body["tree"]:
                if e.get("sha") is None and "content" not in e:
                    del dateien[e["path"]]
                else:
                    dateien[e["path"]] = self.blobs[e["sha"]] if e.get("sha") else e["content"].encode()
            return httpx.Response(201, json={"sha": "t1"})
        if wo == "git/commits":
            self.commits.append(body["message"])
            return httpx.Response(201, json={"sha": "c1"})
        if wo == "git/refs/heads/main" and m == "PATCH":
            return httpx.Response(200, json={})
        if wo == "pages" and m == "GET":
            return httpx.Response(200, json={"html_url": "https://meine-domain.de/"}) if repo in self.pages else httpx.Response(404, json={"message": "Not Found"})
        if wo == "pages":
            self.pages.add(repo)
            return httpx.Response(201, json={})
        return httpx.Response(500)


@pytest.fixture
def github(monkeypatch):
    from flexano import github_hub
    g = GitHub()
    monkeypatch.setattr(github_hub, "HTTP_TRANSPORT", httpx.MockTransport(g))
    monkeypatch.setattr(github_hub, "token", lambda: "ghp_test")
    return g


def veroeffentlichen(**a):
    return run(TOOLS["project_publish"].fn({"name": "hallo-welt", **a}, ctx()))


def test_github_pages(projekt, github):
    (projekt / "bild.png").write_bytes(b"\x89PNG\0\xff")
    (projekt / "alt.html").write_text("alt", "utf-8")
    assert "https://testnutzer.github.io/flexano-hallo-welt/" in veroeffentlichen(where="github")
    drin = github.repos["flexano-hallo-welt"]
    assert github.neu[0]["private"] is False and drin["index.html"] == b"<h1>Hallo</h1>" and drin["bild.png"] == b"\x89PNG\0\xff"  # Bilder kommen mit
    assert "projekt.json" not in drin and "README.md" in drin and len(github.commits) == 1  # Internes bleibt privat, alles in einem Commit
    assert projekte.meta(projekt)["online"]["github"].startswith("https://testnutzer.github.io")
    # Noch einmal: nur was sich geändert hat, Gelöschtes verschwindet, Fremdes bleibt
    (projekt / "alt.html").unlink()
    (projekt / "index.html").write_text("<h1>Neu</h1>", "utf-8")
    assert "https://meine-domain.de/" in veroeffentlichen(where="github")
    assert drin["index.html"] == b"<h1>Neu</h1>" and "alt.html" not in drin and "README.md" in drin and len(github.commits) == 2 and len(github.neu) == 1
    veroeffentlichen(where="github")
    assert len(github.commits) == 2  # nichts geändert → kein leerer Commit


def test_keine_schluessel_ins_netz(projekt, github, monkeypatch):
    from flexano.config import settings
    monkeypatch.setitem(settings.secrets, "groq_api_key", "gsk_ganz-geheim-123456")
    (projekt / "app.js").write_text('const KEY = "gsk_ganz-geheim-123456";', "utf-8")
    res = veroeffentlichen()
    assert "app.js" in res and "Schlüssel" in res and "gsk_" not in res and not github.repos


def test_netlify(projekt, monkeypatch):
    (projekt / "bild.png").write_bytes(b"\x89PNG\0\xff")

    def handler(req: httpx.Request):
        assert req.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(req.content)) as z:
            assert {"index.html", "bild.png"} <= set(z.namelist()) and "projekt.json" not in z.namelist()
        return httpx.Response(201, json={"id": "site123", "ssl_url": "https://hallo-welt-1.netlify.app"})
    projekte.HTTP_TRANSPORT = httpx.MockTransport(handler)
    monkeypatch.setattr(projekte, "_token", lambda kind: "nfp_test")
    assert "netlify.app" in run(TOOLS["project_publish"].fn({"name": "hallo-welt", "where": "netlify"}, ctx()))
    assert projekte.meta(projekt)["online"]["netlify_site"] == "site123"
