"""Tests: Team-Vorlagen, Architekt und Werkzeug-Namen in Agenten-Profilen.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import store, team, tools  # noqa: E402

tools.alle_laden()


@pytest.fixture(autouse=True)
def leer():
    vorher = {a["name"] for a in store.agents_all()}
    yield
    for a in store.agents_all():
        if a["name"] not in vorher:
            store.agent_delete(a["name"])


@pytest.mark.parametrize("a", [*store.DEFAULT_AGENTS.values(), *[a for t in team.TEMPLATES.values() for a in t["agents"]]], ids=lambda a: a["name"])
def test_vorlagen_nennen_nur_echte_werkzeuge(a):
    assert not set(a["tools"]) - set(tools.TOOLS)


def test_gruppen_werden_zu_einzelnen_werkzeugen():
    assert tools.namen(["schedule", "now", "notify", "gibtsnicht", "now"]) == (["schedule_create", "schedule_list", "schedule_delete", "now", "notify_user", "call_user"], ["gibtsnicht"])
    assert tools.namen(None) == ([], []) and tools.namen("now") == (["now"], [])


def test_vorlage_anlegen_und_planer_kann_planen():
    log = team.apply_template("alltag")
    assert len(log) == 3 and "schedule_create" in {t.name for t in tools.active_tools(store.agent_get("planer")["tools"])}
    assert all("gibt es schon" in z for z in team.apply_template("alltag")) and team.apply_template("quatsch") == ["Vorlage unbekannt"]


def test_plan_des_architekten_wird_geprueft():
    store.agent_save({"name": "alt", "description": "x", "tools": ["schedule"]})
    p = team._clean_plan({"summary": "s", "agents": [{"name": "Chef Neu", "action": "neu", "tools": ["now"], "model": "gibts:nicht"},
                                                    {"name": "alt", "action": "ändern", "parent": "chef-neu", "tools": ["schedule", "erfunden"]},
                                                    {"name": "waise", "parent": "niemand", "tools": "kaputt"}, "quatsch", {"name": ""}], "remove": ["alt", 5]}, store.agents_all(), [], [])
    a = {x["name"]: x for x in p["agents"]}
    assert set(a) == {"chef-neu", "alt", "waise"} and a["chef-neu"]["model"] == "" and "delegate" in a["chef-neu"]["tools"]
    assert a["alt"]["tools"] == ["schedule_create", "schedule_list", "schedule_delete"] and a["alt"]["parent"] == "chef-neu" and a["waise"]["parent"] == "" and p["remove"] == []
    team.apply_plan(p, only=["chef-neu", "alt"])
    assert store.agent_get("alt")["parent"] == "chef-neu" and not store.agent_get("waise")


def test_agent_mit_erfundenen_werkzeugen():
    async def emit(ev):
        pass

    def ruf(**a):
        return asyncio.run(tools.TOOLS["agent_create"].fn({"name": "probe-agent", "description": "d", "prompt": "p", **a}, tools.Ctx(emit=emit, approve=None)))
    assert "gibt es nicht: suchmaschine" in ruf(tools=["suchmaschine"]) and not store.agent_get("probe-agent")
    assert "weggelassen: suchmaschine" in ruf(tools=["web_search", "suchmaschine"]) and store.agent_get("probe-agent")["tools"] == ["web_search"]
