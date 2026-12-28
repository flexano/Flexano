"""Tests für „Schlafen“ (Nachtschicht): wann Flexano schläft, Traum-Tagebuch und Rückgängig.

Start:  python -m pytest tests -q
Läuft mit einem leeren, eigenen Datenordner (FLEXANO_HOME) – deine echten Daten werden nicht angefasst.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

# ein gemeinsamer, leerer Test-Datenordner für alle Testdateien (nie dein echter Flexano-Ordner)
HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano.config import settings  # noqa: E402
from flexano import agent, schlafen, store  # noqa: E402

NACHT = datetime(2026, 11, 20, 4, 0)  # 04:00 – nach der Standard-Uhrzeit 03:30


@pytest.fixture(autouse=True)
def frisch():
    settings.set("nightshift.enabled", True)
    settings.set("nightshift.mode", "nachts")
    settings.set("nightshift.time", "03:30")
    settings.set("nightshift.idle_minutes", 30)
    settings.set("nightshift.last_run", "2026-11-19")
    settings.set("nightshift.last_ts", 0)
    settings.set("nightshift.last_checkpoints", [])
    schlafen.LETZTER.unlink(missing_ok=True)
    store.q("DELETE FROM messages")
    schlafen.SLEEP["running"] = False
    if schlafen.DIARY.exists():
        schlafen.DIARY.unlink()
    yield


def _schreiben(ts: float):
    sid = store.new_session(title="Test", source="dashboard")
    store.add_message(sid, {"role": "user", "content": "Hallo"})
    store.q("UPDATE messages SET ts=? WHERE session_id=?", (ts, sid))


def test_nachts_schlaeft_wenn_ruhig():
    _schreiben(NACHT.timestamp() - 3 * 3600)
    assert schlafen.sleep_due(NACHT)


def test_nachts_nicht_vor_der_uhrzeit():
    assert not schlafen.sleep_due(datetime(2026, 11, 20, 3, 0))


def test_nachts_nicht_zweimal_am_tag():
    settings.set("nightshift.last_run", "2026-11-20")
    assert not schlafen.sleep_due(NACHT)


def test_nachts_stoert_nicht_bei_der_arbeit():
    _schreiben(NACHT.timestamp() - 5 * 60)  # vor 5 Minuten noch geschrieben
    assert not schlafen.sleep_due(NACHT)


def test_automatische_laeufe_zaehlen_nicht_als_benutzung():
    sid = store.new_session(title="⏰ Job", source="zeitplan")
    store.add_message(sid, {"role": "user", "content": "geplant"})
    store.q("UPDATE messages SET ts=? WHERE session_id=?", (NACHT.timestamp() - 60, sid))
    assert schlafen.sleep_due(NACHT)


def test_erster_start_erst_ab_morgen():
    settings.set("nightshift.last_run", "")
    assert not schlafen.sleep_due(NACHT)
    assert settings.get("nightshift.last_run") == "2026-11-20"


def test_nur_auf_knopfdruck():
    settings.set("nightshift.mode", "knopf")
    assert not schlafen.sleep_due(NACHT)


def test_aus():
    settings.set("nightshift.enabled", False)
    assert not schlafen.sleep_due(NACHT)


def test_pause():
    settings.set("nightshift.mode", "pause")
    settings.set("nightshift.pause_minutes", 120)
    now = NACHT.timestamp()
    _schreiben(now - 3 * 3600)
    assert schlafen.sleep_due(NACHT)
    _schreiben(now - 10 * 60)  # kurze Pause → noch nicht
    assert not schlafen.sleep_due(NACHT)


def test_pause_nicht_ohne_neues_seit_letztem_schlaf():
    settings.set("nightshift.mode", "pause")
    now = NACHT.timestamp()
    _schreiben(now - 20 * 3600)
    settings.set("nightshift.last_ts", now - 19 * 3600)  # schon geschlafen, seitdem nichts los
    assert not schlafen.sleep_due(NACHT)


def _ki(monkeypatch, antwort):
    """Das Modell antwortet mit diesem JSON (oder None = kein Modell frei)."""
    fragen = []

    async def ask_json(models, system, user, emit, purpose, default):
        fragen.append((purpose, user))
        return default if antwort is None else antwort(purpose, user) if callable(antwort) else antwort
    monkeypatch.setattr(schlafen, "ask_json", ask_json)
    return fragen


def test_aufraeumen_tagebuch_und_rueckgaengig(monkeypatch):
    alt = ["Der Hund heißt Bello.", "Der Hund des Nutzers heißt Bello.", "Wohnt in Köln.", "Heute 12 °C."]
    store.mem_write("user", store.SEP.join(alt))
    _ki(monkeypatch, {"zusammen": [{"nr": [1, 2], "text": "Der Hund des Nutzers heißt Bello."}], "weg": [{"nr": 4, "grund": "Momentaufnahme"}]})
    changes: dict = {}
    assert "4 → 2" in asyncio.run(schlafen._consolidate("user", [], changes))
    neu = ["Der Hund des Nutzers heißt Bello.", "Wohnt in Köln."]
    assert store.mem_entries("user") == neu
    assert any("Heute 12 °C." in r for r in changes["removed"])

    schlafen._diary_write(NACHT.timestamp(), ["Über dich: Mag Pizza."], changes, [], ["test"])
    text = schlafen.diary_read()
    assert text.startswith("# Traum-Tagebuch")
    assert "Mag Pizza" in text and "Heute 12 °C." in text

    # zweiter Eintrag kommt oben drauf, der erste bleibt
    schlafen._diary_write(NACHT.timestamp() + 86400, [], {}, [], [])
    assert len(schlafen._diary_entries()) == 2
    assert "Ruhige Nacht" in schlafen._diary_entries()[0] and schlafen._diary_entries()[1].count("Mag Pizza") == 1

    # Rückgängig: der alte Stand ist wieder da – was seitdem dazukam oder gelöscht wurde, bleibt so
    schlafen.ablage.write_json(schlafen.LETZTER, {"ts": 1, "listen": {"user": {"vorher": alt, "nachher": neu}}})
    store.mem_write("user", store.SEP.join(["Der Hund des Nutzers heißt Bello.", "Fährt gern Rad."]))  # „Wohnt in Köln“ hat der Nutzer inzwischen selbst gelöscht
    schlafen.sleep_undo()
    assert store.mem_entries("user") == ["Der Hund heißt Bello.", "Der Hund des Nutzers heißt Bello.", "Heute 12 °C.", "Fährt gern Rad."]
    assert "rückgängig" in schlafen._diary_entries()[0]
    assert schlafen.sleep_undo().startswith("Es gibt keinen Schlaf")


@pytest.mark.parametrize("vorschlag,bleibt", [
    ({"zusammen": [{"nr": [1, 2], "text": "Mag Tee."}]}, 4),                                             # zu viel fehlt
    ({"zusammen": [{"nr": [1, 2], "text": "Der Zahnarzt Dr. Meier hat die Nummer 0221 99."}]}, 4),        # die neuere Nummer fehlt
    ({"zusammen": [{"nr": [1, 9], "text": "Der Zahnarzt Dr. Meier hat die Nummer 0221 55."}]}, 4),        # Nummer 9 gibt es nicht
    ({"zusammen": [{"nr": [1, 2], "text": "Zahnarzt Dr. Meier, neue Nummer 0221 55."}]}, 3),              # gut: das Neuere gilt
    ({"weg": [{"nr": 3, "grund": "doppelt"}]}, 4),                                                       # steht nirgends sonst
    ({"weg": [1, 2, 3, 4]}, 4),                                                                          # alles weg? Nein.
    ({"weg": [{"nr": "3", "grund": "Momentaufnahme"}]}, 3),
    ({"weg": "Unsinn", "zusammen": "auch"}, 4), ({}, 4)])
def test_aufraeumen_verliert_nichts(vorschlag, bleibt):
    da = ["Der Zahnarzt Dr. Meier hat die Nummer 0221 99.", "Zahnarzt Dr. Meier hat jetzt die Nummer 0221 55.", "Heute 12 Grad in Köln.", "Mag keinen Kaffee."]
    neu, _nein = schlafen.aufraeumen(da, vorschlag)
    assert len(neu) == bleibt and "Mag keinen Kaffee." in neu


def test_aufgeraeumtes_wird_nicht_jede_nacht_neu_gefragt(monkeypatch):
    store.mem_write("lessons", store.SEP.join(["Erst sichern, dann ändern.", "Bei Fehlern das Protokoll lesen.", "Links immer prüfen."]))
    fragen = _ki(monkeypatch, {})
    assert "aufgeräumt" in asyncio.run(schlafen._consolidate("lessons", []))
    assert "unverändert" in asyncio.run(schlafen._consolidate("lessons", []))
    assert len(fragen) == 1
    store.mem_add("lessons", "Große Dateien vorher ankündigen.")
    asyncio.run(schlafen._consolidate("lessons", []))
    assert len(fragen) == 2


def test_kein_modell_frei_dann_beim_naechsten_mal(monkeypatch):
    store.mem_write("lessons", store.SEP.join(["Eins ist wichtig.", "Zwei ist wichtiger.", "Drei am wichtigsten."]))
    _ki(monkeypatch, None)
    assert "beim nächsten Mal" in asyncio.run(schlafen._consolidate("lessons", []))
    assert asyncio.run(schlafen._learn_from_day([], 0)) in ([], None)
    _schreiben(NACHT.timestamp())
    store.q("UPDATE messages SET content='Ich heiße Alex und wohne in Bonn'")
    assert asyncio.run(schlafen._learn_from_day([], 0)) is None


def test_was_waehrenddessen_dazukommt_geht_nicht_verloren(monkeypatch):
    store.mem_write("lessons", store.SEP.join(["Eins ist wichtig.", "Zwei ist wichtiger.", "Drei am wichtigsten."]))

    def antwort(purpose, user):
        store.mem_add("lessons", "Kam gerade eben dazu und ist neu.")
        return {"weg": [{"nr": 1, "grund": "Momentaufnahme"}]}
    _ki(monkeypatch, antwort)
    assert "währenddessen" in asyncio.run(schlafen._consolidate("lessons", []))
    assert len(store.mem_entries("lessons")) == 4


def test_nur_persoenliches_wird_durchgegangen():
    sid = store.new_session(title="Test", source="dashboard")
    for rolle, text in (("user", "Wie wird das Wetter?"), ("assistant", "Sonnig."), ("user", "Ich heiße Alex und wohne in Bonn."), ("assistant", "Schön!"), ("user", "Was ist 2+2?")):
        store.add_message(sid, {"role": rolle, "content": text})
    t = schlafen._day_transcript(0)
    assert "Alex" in t and "Schön!" in t and "Wetter" not in t and "2+2" not in t


def _gespraeche() -> int:
    return store.q("SELECT COUNT(*) n FROM sessions", one=True)["n"]


def _nacht(monkeypatch, antwort):
    from flexano import automation, channels, doctor
    gesendet = []

    async def deliver(*a, **k):
        gesendet.append(a)

    async def doktor(**k):
        return {"findings": []}

    async def nichts():
        return []
    fragen = _ki(monkeypatch, antwort)
    monkeypatch.setattr(schlafen, "hintergrund_modelle", lambda: ["test:modell"])
    monkeypatch.setattr(channels, "deliver", deliver)
    monkeypatch.setattr(doctor, "run", doktor)
    monkeypatch.setattr(automation, "discover", nichts)
    settings.set("nightshift.last_dream", NACHT.timestamp() * 2)
    settings.set("nightshift.sauber", {})
    settings.set("nightshift.learned_ts", 0)
    return fragen, gesendet


def test_ruhige_nacht_macht_kein_gespraech_auf(monkeypatch):
    for t in ("user", "memory", "lessons"):
        store.mem_write(t, "")
    fragen, gesendet = _nacht(monkeypatch, {})
    vorher = _gespraeche()
    assert "Ruhige Nacht" in asyncio.run(schlafen.nightshift())
    assert not gesendet and not fragen and _gespraeche() == vorher
    assert "Ruhige Nacht" in schlafen.diary_read() and not schlafen.can_undo()


def test_nacht_lernt_raeumt_auf_und_laesst_sich_zuruecknehmen(monkeypatch):
    store.mem_write("user", store.SEP.join(["Mag Pizza sehr gern.", "Heute 12 Grad.", "Hat einen Hund namens Bello."]))
    store.mem_write("memory", "")
    store.mem_write("lessons", "")
    vorher = store.mem_entries("user")
    sid = store.new_session(title="Test", source="dashboard")
    store.add_message(sid, {"role": "user", "content": "Ich heiße Alex und wohne in Bonn."})

    def antwort(purpose, user):
        if "lernen" in purpose:
            return {"user": ["Heißt Alex und wohnt in Bonn."], "memory": []}
        return {"weg": [{"nr": 2, "grund": "Momentaufnahme"}]}
    _fragen, gesendet = _nacht(monkeypatch, antwort)
    text = asyncio.run(schlafen.nightshift())
    assert "Alex" in text and "12 Grad" in text and len(gesendet) == 1 and gesendet[0][3]  # mit Gespräch zum Nachlesen
    assert "Heute 12 Grad." not in store.mem_entries("user") and schlafen.can_undo()
    schlafen.sleep_undo()
    assert store.mem_entries("user") == vorher


def _viele_wetterfragen():
    for tag in range(6):
        _schreiben(NACHT.timestamp() - tag * 86400 - 3600)
    store.q("UPDATE messages SET content='Wie wird das Wetter heute?'")


def test_traeumen_macht_vorschlaege(monkeypatch):
    schlafen.ideas_save({"open": [], "dismissed": [], "accepted": []})
    _viele_wetterfragen()
    monkeypatch.setattr(schlafen.time, "time", lambda: NACHT.timestamp())

    def fake(purpose, user):
        assert "Wie wird das Wetter heute?" in user
        return {"ideas": [{"title": "Wetter am Morgen", "why": "Du fragst fast jeden Morgen nach dem Wetter.", "schedule": "0 7 * * *",
                           "prompt": "Schick mir das Wetter für heute."},
                          {"title": "Kaputt", "why": "x", "schedule": "das ist kein zeitplan", "prompt": "x"},
                          {"title": "", "why": "x", "schedule": "0 8 * * *", "prompt": "x"}]}
    _ki(monkeypatch, fake)
    new = asyncio.run(schlafen.dream([]))
    assert [i["title"] for i in new] == ["Wetter am Morgen"]  # ungültiger Zeitplan / ohne Namen fliegt raus
    # noch einmal: derselbe Vorschlag kommt nicht doppelt
    assert asyncio.run(schlafen.dream([])) == []


def test_vorschlag_annehmen_wird_zeitplan_ablehnen_kommt_nie_wieder():
    schlafen.ideas_save({"open": [{"id": "a1", "title": "Wetter am Morgen", "why": "…", "schedule": "0 7 * * *", "prompt": "Wetter!"},
                                    {"id": "b2", "title": "Nachrichten", "why": "…", "schedule": "0 8 * * *", "prompt": "News!"}],
                           "dismissed": [], "accepted": []})
    i = schlafen.idea_answer("a1", True)
    assert any(j["id"] == i["job"] and j["schedule"] == "0 7 * * *" for j in store.jobs_all())
    schlafen.idea_answer("b2", False)
    d = schlafen.ideas_load()
    assert d["open"] == [] and d["dismissed"][0]["title"] == "Nachrichten"
    with pytest.raises(KeyError):
        schlafen.idea_answer("b2", True)


def test_ohne_genug_gespraeche_kein_traum(monkeypatch):
    fragen = _ki(monkeypatch, {})
    assert asyncio.run(schlafen.dream([])) == [] and not fragen


def test_viele_sicherungspunkte_in_derselben_millisekunde(monkeypatch, tmp_path):
    from flexano import features
    monkeypatch.setattr(features.time, "time", lambda: 1_800_000_000.0)  # Uhr steht still
    f = tmp_path / "a.txt"
    f.write_text("x", "utf-8")
    for _ in range(3):
        features.checkpoint(f, "test")  # darf nicht abstürzen
    ids = [c["id"] for c in features.checkpoints_list(3)]
    assert len(set(ids)) == 3


# ------------------------------------------------------------------ Zeitpläne mit Gedächtnis
def _job_mit(monkeypatch, antwort, only=True, last="Preis: 199 €"):
    from flexano import scheduler, channels
    jid = store.job_save({"name": "Preis-Check", "schedule": "0 8 * * *", "prompt": "Preis prüfen", "only_changes": only})
    store.q("UPDATE jobs SET last_result=?, last_run=? WHERE id=?", (last, 1, jid))
    job = next(j for j in store.jobs_all() if j["id"] == jid)
    seen, sent = {}, []

    class FakeAgent:
        def __init__(self, *a, **k):
            pass

        async def run(self, task, sid):
            seen["task"] = task
            return antwort

    async def deliver(*a, **k):
        sent.append(a)
    monkeypatch.setattr(agent, "Agent", FakeAgent)
    monkeypatch.setattr(channels, "deliver", deliver)
    asyncio.run(scheduler.run_job(job))
    return jid, seen["task"], sent


def test_zeitplan_kennt_letztes_ergebnis(monkeypatch):
    jid, task, sent = _job_mit(monkeypatch, "Preis: 179 €", only=False)
    assert "Preis: 199 €" in task and sent
    assert next(j for j in store.jobs_all() if j["id"] == jid)["last_result"] == "Preis: 179 €"


def test_nur_bei_aenderung_bleibt_still(monkeypatch):
    jid, task, sent = _job_mit(monkeypatch, "UNVERÄNDERT")
    assert "UNVERÄNDERT" in task and not sent
    assert next(j for j in store.jobs_all() if j["id"] == jid)["last_result"] == "Preis: 199 €"  # Vergleich bleibt


def test_nur_bei_aenderung_meldet_aenderung(monkeypatch):
    jid, task, sent = _job_mit(monkeypatch, "Der Preis ist auf 149 € gefallen!")
    assert sent


def test_unsicheres_ergebnis_wird_nicht_uebernommen(monkeypatch):
    alt = [f"Fakt Nummer {i}." for i in range(10)]
    store.mem_write("memory", store.SEP.join(alt))
    _ki(monkeypatch, {"weg": list(range(1, 10))})  # würde 90 % löschen → zu riskant
    assert "unsicher" in asyncio.run(schlafen._consolidate("memory", []))
    assert store.mem_entries("memory") == alt


# ------------------------------------------------------------------ Skills glätten
def test_skill_wird_je_fassung_nur_einmal_geglaettet(monkeypatch):
    from flexano.providers import Reply
    text = "Schritt 1: Datei öffnen mit `pdftotext a.pdf`.\n" + "Schritt 2: Den Text durchsehen und die Summe suchen.\n" * 6
    store.skill_save("rechnung-lesen", "Liest Rechnungen", text, created_by="auto")
    fragen = []

    async def llm(models, msgs, tools, emit, purpose):
        if "pdftotext" in msgs[-1]["content"]:  # es gibt auch mitgelieferte Skills
            fragen.append(msgs[-1]["content"])
        return Reply(text=antwort)
    monkeypatch.setattr(schlafen, "llm", llm)
    settings.set("nightshift.skills_ok", [])
    monkeypatch.setattr(store, "skills_all", lambda alle=store.skills_all: [s for s in alle() if s["name"] == "rechnung-lesen"])
    antwort = "Kürzer, aber ohne den Befehl. " * 12
    assert asyncio.run(schlafen._improve_skills([])) == [] and "pdftotext" in store.skill_get("rechnung-lesen")["body"]
    assert asyncio.run(schlafen._improve_skills([])) == [] and len(fragen) == 1  # dieselbe Fassung nicht noch einmal
    store.skill_save("rechnung-lesen", "Liest Rechnungen", text + "Schritt 3: Zahlen vergleichen.", created_by="auto")
    antwort = "1. Öffne die Datei: `pdftotext a.pdf`\n" + "2. Sieh den Text durch und suche die Summe.\n" * 6 + "3. Vergleiche die Zahlen."
    assert asyncio.run(schlafen._improve_skills([])) == ["rechnung-lesen"] and len(fragen) == 2
    assert asyncio.run(schlafen._improve_skills([])) == [] and len(fragen) == 2
