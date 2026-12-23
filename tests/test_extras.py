"""Tests: Extra-Funktionen – Schalter, Werkzeuge der KI, automatische Erkennung beim Update."""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from flexano import extras, server
from flexano.agent import build_system
from flexano.config import DEFAULTS, settings
from flexano.tools import TOOLS, Ctx, active_tools, run_tool


def client():
    return TestClient(server.app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))


def ctx(ok=True):
    asked, events = [], []

    async def emit(ev):
        events.append(ev)

    async def approve(tool, reason, args=None):
        asked.append(reason)
        return ok
    c = Ctx(emit=emit, approve=approve, source="test")
    c.asked, c.events = asked, events
    return c


def names():
    return {t.name for t in active_tools()}


def test_alle_werkzeuge_gibt_es_wirklich():
    for v in extras.EXTRAS.values():
        assert set(v["tools"]) <= set(TOOLS)
    assert set(DEFAULTS["extras"]) == set(extras.EXTRAS)


@pytest.mark.parametrize("key", [k for k, v in extras.EXTRAS.items() if v["tools"]])
def test_aus_nimmt_der_ki_die_werkzeuge_weg(key):
    tools = set(extras.EXTRAS[key]["tools"])
    assert tools <= names()
    extras.set_enabled(key, False)
    assert not tools & names()
    res, err = asyncio.run(run_tool(sorted(tools)[0], {}, ctx()))
    assert err and "ausgeschaltet" in res and key in res


def test_neue_installation_startet_schlank_und_benutztes_bleibt():
    for k in extras.EXTRAS:
        settings.set(f"extras.{k}", None)
    old = settings.get("tv.device")
    settings.set("tv.device", "192.168.1.20")
    try:
        st = extras.status()
        assert st["tv"] is True  # wird schon benutzt
        assert settings.get("extras.tv") is True  # Entscheidung ist gemerkt
        settings.set("tv.device", "")
        assert extras.enabled("tv") is True  # und bleibt
    finally:
        settings.set("tv.device", old)


def test_erkennung_ohne_daten_ist_aus(tmp_path):
    old = settings.get("tools.workdir")
    settings.set("tools.workdir", str(tmp_path))
    try:
        for k in ("projekte", "werkstatt3d"):
            settings.set(f"extras.{k}", None)
            assert extras.enabled(k) is False
        (tmp_path / "Projekte" / "spiel").mkdir(parents=True)
        (tmp_path / "Projekte" / "spiel" / "projekt.json").write_text("{}")
        settings.set("extras.projekte", None)
        assert extras.enabled("projekte") is True
    finally:
        settings.set("tools.workdir", old)


def test_ki_fragt_vor_dem_einschalten():
    extras.set_enabled("werkstatt3d", False)
    old = settings.get("access.level")
    settings.set("access.level", "voll")  # selbst bei „Voll“ entscheidet der Nutzer
    try:
        c = ctx(False)
        asyncio.run(run_tool("extra_feature", {"id": "werkstatt3d"}, c))
        assert c.asked and not extras.enabled("werkstatt3d")
        c = ctx(True)
        res, err = asyncio.run(run_tool("extra_feature", {"id": "werkstatt3d"}, c))
        assert not err and extras.enabled("werkstatt3d") and c.stats["tools_changed"]
        assert any(e["type"] == "extras" and e["status"]["werkstatt3d"] for e in c.events)
    finally:
        settings.set("access.level", old)


def test_hinweis_fuer_die_ki():
    assert "Ausgeschaltete Extra" not in build_system("x", None, False, active_tools())
    extras.set_enabled("tv", False)
    s = build_system("x", None, False, active_tools())
    assert "Ausgeschaltete Extra" in s and "tv (" in s and "→ `adb`" not in s


def test_api():
    c = client()
    r = c.post("/api/extras", json={"id": "github", "enabled": False})
    assert r.status_code == 200 and r.json()["status"]["github"] is False
    assert c.get("/api/state").json()["extras"]["github"] is False
    assert {x["id"] for x in c.get("/api/extras").json()["items"]} == set(extras.EXTRAS)
    assert c.post("/api/extras", json={"id": "gibtsnicht", "enabled": True}).status_code == 404


def test_pyproject_ist_gueltig():
    tomllib = pytest.importorskip("tomllib")
    from pathlib import Path
    p = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text("utf-8"))["project"]
    assert p["dynamic"] == ["version", "dependencies"] and "dynamic" not in p["urls"]
