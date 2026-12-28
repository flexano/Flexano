"""Tests: Umzug & Sync mit Hermes und OpenClaw (nachgebaute Ordner) und die Frage „Ist das derselbe Merksatz?“.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import migrate, store  # noqa: E402
from flexano.abgleich import zusammenfuehren  # noqa: E402
from flexano.config import SKILLS_DIR, settings  # noqa: E402
from flexano.store import sagt_dasselbe  # noqa: E402


@pytest.fixture
def hermes(tmp_path):
    base = tmp_path / "hermes"
    (base / "memories").mkdir(parents=True)
    for t in store.MEM_FILES:
        store.mem_write(t, "")
    store.ARCHIVE.unlink(missing_ok=True)
    migrate.STAND.unlink(missing_ok=True)
    settings.set("sync.hermes", {"enabled": True, "path": str(base), "interval": 30, "items": ["memory", "user", "skills"], "last": 0})
    skills = {p for p in SKILLS_DIR.iterdir()}
    yield base
    settings.set("sync.hermes", {"enabled": False, "path": "", "interval": 30, "items": ["memory", "user", "skills"], "last": 0})
    for t in store.MEM_FILES:
        store.mem_write(t, "")
    for p in set(SKILLS_DIR.iterdir()) - skills:
        shutil.rmtree(p, ignore_errors=True)
    migrate.STAND.unlink(missing_ok=True)


def schreibe(base, tgt, *eintraege):
    (base / "memories" / f"{'MEMORY' if tgt == 'memory' else 'USER'}.md").write_text("\n§\n".join(eintraege), "utf-8")


def dort(base, tgt="memory"):
    return migrate._read_entries(base / "memories" / f"{'MEMORY' if tgt == 'memory' else 'USER'}.md", "hermes")


@pytest.mark.parametrize("neu,alt,gleich", [
    ("Fabian wohnt seit 2019 im dritten Stock in Hamburg", "Fabian wohnt seit 2019 im dritten Stock in Berlin", False),
    ("Der Nutzer mag Pizza", "Der Nutzer mag Pizza sehr gern", True), ("Mag keine Pizza", "Mag Pizza", False),
    ("Hausnummer 14", "Hausnummer 12", False), ("Hat einen Hund und eine Katze", "Hat einen Hund", False),
    ("Hat einen Hund", "Hat einen Hund und eine Katze", True), ("Schwester heißt Maria", "Schwester heißt Marie", False),
    ("Freund heißt Paula", "Freund heißt Paul", False), ("Mag große Wohnungen", "Mag große Wohnung", True), ("ok", "OK", True), ("", "x", False),
])
def test_derselbe_merksatz(neu, alt, gleich):
    assert sagt_dasselbe(neu, alt) is gleich


def test_neue_angabe_wird_gemerkt_und_die_alte_genannt(hermes):
    assert store.mem_add("user", "Fabian wohnt seit 2019 im dritten Stock in Berlin").startswith("Gemerkt")
    r = store.mem_add("user", "Fabian wohnt seit 2019 im dritten Stock in Hamburg")
    assert r.startswith("Gemerkt") and "Berlin" in r and "replace" in r
    assert store.mem_add("user", "Wohnt im dritten Stock in Hamburg") == "Steht schon drin."


def test_import_laesst_paragrafen_ganz_und_nimmt_nur_neues(hermes):
    schreibe(hermes, "memory", "Kündigungsfrist nach § 573c BGB beachten", "Server läuft auf Port 8765", "Lektion: Erst messen")
    store.mem_add("memory", "Der Server läuft auf Port 8765")
    log = migrate.import_from("hermes", ["memory"])
    assert store.mem_entries("memory") == ["Der Server läuft auf Port 8765", "Kündigungsfrist nach § 573c BGB beachten"] and "1 neue" in log[0]


def test_zeitplaene_kommen_ausgeschaltet_und_verstanden_an(hermes):
    (hermes / "cron").mkdir()
    (hermes / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "a", "name": "Früh", "prompt": "Wetter", "schedule": {"kind": "cron", "expr": "0 7 * * 1-5"}},
        {"id": "b", "name": "Oft", "prompt": "Schau nach", "schedule": {"kind": "interval", "minutes": 90}},
        {"id": "c", "name": "Kaputt", "prompt": "x", "schedule": {"kind": "cron", "expr": "quatsch"}}]}), "utf-8")
    vorher = {j["id"] for j in store.jobs_all()}
    migrate.import_from("hermes", ["jobs"])
    neu = [j for j in store.jobs_all() if j["id"] not in vorher]
    assert {(j["name"], j["schedule"], bool(j["enabled"])) for j in neu} == {("Früh (Hermes)", "0 7 * * 1-5", False), ("Oft (Hermes)", "every 90m", False)}
    for j in neu:
        store.job_delete(j["id"])


def test_neues_geht_in_beide_richtungen(hermes):
    schreibe(hermes, "memory", "Hermes weiß etwas")
    schreibe(hermes, "user", "Mag Tee")
    store.mem_add("memory", "Flexano weiß etwas anderes")
    store.mem_add("lessons", "Erst messen, dann ändern")
    migrate.sync("hermes")
    assert set(store.mem_entries("memory")) == {"Hermes weiß etwas", "Flexano weiß etwas anderes"} and store.mem_entries("user") == ["Mag Tee"]
    assert set(dort(hermes)) == {"Hermes weiß etwas", "Flexano weiß etwas anderes", "Lektion: Erst messen, dann ändern"}
    vorher = [store.mem_read(t) for t in store.MEM_FILES], dort(hermes)
    migrate.sync("hermes")
    assert ([store.mem_read(t) for t in store.MEM_FILES], dort(hermes)) == vorher  # zweimal abgleichen ändert nichts mehr
    assert store.mem_entries("lessons") == ["Erst messen, dann ändern"]


def test_geloeschtes_kommt_nicht_zurueck(hermes):
    schreibe(hermes, "memory", "Alpha gilt", "Beta gilt", "Gamma gilt", "Delta gilt")
    migrate.sync("hermes")
    store.mem_remove("memory", "Alpha")                      # hier gelöscht
    schreibe(hermes, "memory", *[e for e in dort(hermes) if e != "Beta gilt"], "Epsilon gilt")  # dort gelöscht und ergänzt
    migrate.sync("hermes")
    assert set(store.mem_entries("memory")) == set(dort(hermes)) == {"Gamma gilt", "Delta gilt", "Epsilon gilt"}


def test_geaendertes_ersetzt_die_alte_fassung(hermes):
    schreibe(hermes, "user", "Wohnt in Berlin", "Mag Tee", "Hat ein Rad")
    migrate.sync("hermes")
    store.mem_replace("user", "Berlin", "Wohnt in Hamburg")
    migrate.sync("hermes")
    assert set(dort(hermes, "user")) == set(store.mem_entries("user")) == {"Wohnt in Hamburg", "Mag Tee", "Hat ein Rad"}


def test_verschwundene_datei_loescht_hier_nichts(hermes):
    schreibe(hermes, "memory", *[f"Merksatz {w} steht fest" for w in ("eins", "zwei", "drei", "vier")])
    migrate.sync("hermes")
    (hermes / "memories" / "MEMORY.md").unlink()
    log = migrate.sync("hermes")
    assert len(store.mem_entries("memory")) == 4 == len(dort(hermes)) and any("vorsichtshalber" in z for z in log)


def test_ausgelagertes_bleibt_drueben(hermes):
    schreibe(hermes, "memory", "Alt und selten gebraucht", "Neu und wichtig", "Noch etwas")
    migrate.sync("hermes")
    store._archive("memory", ["Alt und selten gebraucht"])
    store.mem_remove("memory", "Alt und selten")
    migrate.sync("hermes")
    assert "Alt und selten gebraucht" in dort(hermes) and "Alt und selten gebraucht" not in store.mem_entries("memory")


def test_ohne_gemeinsamen_stand_wird_nichts_geloescht():
    e = zusammenfuehren(None, ["a gilt hier"], ["b gilt dort"])
    assert set(e["hier"]) == set(e["dort"]) == {"a gilt hier", "b gilt dort"} and not e["hier_weg"] and not e["dort_weg"]


def skill(ordner, name, text):
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test\n---\n{text}\n", "utf-8")
    return ordner / "SKILL.md"


def test_skills_neuer_gewinnt_und_geloeschte_bleiben_weg(hermes):
    skill(hermes / "skills" / "web" / "abc-hermes", "abc-hermes", "von Hermes")
    meiner = skill(SKILLS_DIR / "abc-flexano", "abc-flexano", "von Flexano")
    migrate.sync("hermes")
    namen = {s["name"] for s in store.skills_all()}
    drueben = hermes / "skills" / "flexano" / "abc-flexano" / "SKILL.md"
    assert "abc-hermes" in namen and "von Flexano" in drueben.read_text("utf-8")
    drueben.write_text(meiner.read_text("utf-8").replace("von Flexano", "drüben verbessert"), "utf-8")
    os.utime(drueben, (time.time() + 60, time.time() + 60))
    migrate.sync("hermes")
    assert "drüben verbessert" in meiner.read_text("utf-8")
    shutil.rmtree(SKILLS_DIR / "von-hermes" / "abc-hermes")
    migrate.sync("hermes")
    assert "abc-hermes" not in {s["name"] for s in store.skills_all()} and (hermes / "skills" / "web" / "abc-hermes" / "SKILL.md").exists()


def test_openclaw_listen_und_sicherungen(tmp_path):
    ws = tmp_path / "oc" / "workspace"
    ws.mkdir(parents=True)
    (ws / "MEMORY.md").write_text("# Erinnerungen\n\n- Mag Kaffee\n- Hat zwei Kinder\n\nEin Absatz\nüber zwei Zeilen\n", "utf-8")
    assert migrate._read_entries(ws / "MEMORY.md", "openclaw") == ["Mag Kaffee", "Hat zwei Kinder", "Ein Absatz über zwei Zeilen"]
    for i in range(14):
        (ws / f"MEMORY.md.flexano-sicherung-202001{i + 10}-000000").write_text("alt", "utf-8")
    migrate._write_entries(ws / "MEMORY.md", ["Neu"], "openclaw", "Erinnerungen")
    assert (ws / "MEMORY.md").read_text("utf-8") == "# Erinnerungen\n\n- Neu\n"
    sicher = sorted(ws.glob("*.flexano-sicherung-*"))
    assert len(sicher) == 10 and "Mag Kaffee" in sicher[-1].read_text("utf-8")
    migrate._write_entries(ws / "MEMORY.md", ["Neuer"], "openclaw", "Erinnerungen")
    assert len(list(ws.glob("*.flexano-sicherung-*"))) == 10
