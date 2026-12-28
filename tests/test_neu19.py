"""Tests 1.9.1: Fernseher-Schnellbefehle, Projekte veröffentlichen (GitHub Pages / Netlify), Notizen ↔ Notion.
Alles ohne Internet: GitHub, Netlify und Notion werden nachgebildet.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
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


def test_github_pages(projekt, monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        p = req.url.path
        if p == "/user":
            return httpx.Response(200, json={"login": "testnutzer"})
        if p == "/repos/testnutzer/flexano-hallo-welt" and req.method == "GET":
            return httpx.Response(404)
        if p == "/user/repos":
            assert json.loads(req.content)["private"] is False
            return httpx.Response(201, json={})
        if "/contents/" in p and req.method == "GET":
            return httpx.Response(404)
        if "/contents/" in p and req.method == "PUT":
            assert base64.b64decode(json.loads(req.content)["content"]) == b"<h1>Hallo</h1>"
            return httpx.Response(201, json={})
        if p.endswith("/pages") and req.method == "GET":
            return httpx.Response(404)
        if p.endswith("/pages"):
            return httpx.Response(201, json={})
        return httpx.Response(500)
    projekte.HTTP_TRANSPORT = httpx.MockTransport(handler)
    monkeypatch.setattr(projekte, "_token", lambda kind: "ghp_test")
    res = run(TOOLS["project_publish"].fn({"name": "hallo-welt", "where": "github"}, ctx()))
    assert "https://testnutzer.github.io/flexano-hallo-welt/" in res
    assert ("PUT", "/repos/testnutzer/flexano-hallo-welt/contents/index.html") in seen
    assert projekte.meta(projekt)["online"]["github"].startswith("https://testnutzer.github.io")
    assert "projekt.json" not in str(seen)  # interne Dateien bleiben privat


def test_netlify(projekt, monkeypatch):
    def handler(req: httpx.Request):
        assert req.headers["content-type"] == "application/zip"
        return httpx.Response(201, json={"id": "site123", "ssl_url": "https://hallo-welt-1.netlify.app"})
    projekte.HTTP_TRANSPORT = httpx.MockTransport(handler)
    monkeypatch.setattr(projekte, "_token", lambda kind: "nfp_test")
    assert "netlify.app" in run(TOOLS["project_publish"].fn({"name": "hallo-welt", "where": "netlify"}, ctx()))
    assert projekte.meta(projekt)["online"]["netlify_site"] == "site123"
