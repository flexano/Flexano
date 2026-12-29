"""Zeitplan und Kalender: verstehen, wiederholen, nichts doppelt und nichts verlieren."""
import asyncio
import os
import tempfile
import time
from datetime import datetime

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import kalender, scheduler as Z, store  # noqa: E402
from flexano.config import settings  # noqa: E402

JETZT = datetime(2026, 12, 25, 14, 30).timestamp()  # Freitag


def wann(s, after=JETZT):
    t = Z.next_run(s, after)
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else None


@pytest.mark.parametrize("plan,soll", [
    ("0 8 * * *", "2026-12-26 08:00"), ("*/15 * * * *", "2026-12-25 14:45"), ("30 14 * * *", "2026-12-26 14:30"), ("0 9 * * mon-fri", "2026-12-28 09:00"),
    ("0 9 * * mo,mi", "2026-12-28 09:00"), ("0 0 1 jan *", "2027-01-01 00:00"), ("0 12 29 2 *", "2028-02-29 12:00"), ("0 8 13 * 5", "2027-01-01 08:00"),  # wie cron: 13. ODER Freitag
    ("0 9 * * 7", "2026-12-27 09:00"), ("@daily", "2026-12-26 00:00"), ("5/20 14 * * *", "2026-12-25 14:45"), ("0 22 * * fr-mo", "2026-12-25 22:00"),
    ("every 30m", "2026-12-25 15:00"), ("alle 2 stunden", "2026-12-25 16:30"), ("every 1d", "2026-12-26 14:30"), ("at 2026-12-26 09:00", "2026-12-26 09:00"),
    ("at 2020-01-01 09:00", None), ("0 0 31 2 *", None), ("every 0m", None), ("61 * * * *", None), ("*/0 * * * *", None), ("quatsch", None), ("", None),
])
def test_naechster_lauf(plan, soll):
    t = time.monotonic()
    assert wann(plan) == soll
    assert time.monotonic() - t < 0.5  # auch unmögliche Pläne halten Flexano nicht auf


@pytest.mark.parametrize("text,plan", [
    ("täglich um 8", "0 8 * * *"), ("0 8 * * *", "0 8 * * *"), ("jeden Montag 18:30", "30 18 * * 1"), ("morgen um 9", "at 2026-12-26 09:00"),
    ("in 20 Minuten", "at 2026-12-25 14:50"), ("24.12.2027 09:00", "at 2027-12-24 09:00"), ("at 2026-12-26 09:00", "at 2026-12-26 09:00"), ("wann du willst", ""),
])
def test_verstehen(text, plan):
    assert Z.verstehen(text, JETZT)[0] == plan


def test_vorbei_ist_nicht_unverstanden():
    assert Z.verstehen("01.01.2020 10:00", JETZT) == ("at 2020-01-01 10:00", None)


@pytest.fixture
def job(monkeypatch):
    started = []

    async def lauf(job, emit=None):
        started.append(job["id"])
    monkeypatch.setattr(Z, "run_job", lauf)
    ids = []

    def make(schedule, next_run):
        ids.append(store.job_save({"name": "Probe", "schedule": schedule, "prompt": "x", "next_run": next_run}))
        return lambda: next(j for j in store.jobs_all() if j["id"] == ids[-1])
    yield make, started
    for i in ids:
        store.job_delete(i)


def due(j, now):
    async def go():
        Z._due(j(), now, None)
        await asyncio.sleep(0.01)
    asyncio.run(go())


def test_takt_wandert_nicht_und_verpasstes_kommt_einmal(job):
    make, started = job
    j = make("every 30m", JETZT)
    due(j, JETZT + 15)  # der Takt schaut nur alle 20 Sekunden nach
    assert len(started) == 1 and j()["next_run"] == JETZT + 1800
    due(j, JETZT + 10 * 3600)  # der PC war zehn Stunden aus
    assert len(started) == 2 and JETZT + 10 * 3600 < j()["next_run"] <= JETZT + 10 * 3600 + 1800


def test_einmaliges_und_unmoegliches_schaltet_sich_aus(job):
    make, started = job
    j = make("at 2026-12-25 14:30", JETZT)
    due(j, JETZT + 5)
    assert started and not j()["enabled"]
    k = make("0 0 31 2 *", None)
    due(k, JETZT)
    assert not k()["enabled"] and len(started) == 1


def test_pause_verliert_einmaliges_nicht(job):
    make, started = job
    ev = kalender.save({"title": "Urlaub", "start": JETZT - 3600, "end": JETZT + 3600, "pause_auto": True, "kind": "urlaub"})
    try:
        j = make("at 2026-12-25 14:30", JETZT)
        due(j, JETZT + 5)
        assert not started and j()["enabled"] and j()["next_run"] == JETZT + 3660
        due(j, JETZT + 3700)
        assert started
    finally:
        kalender.delete(ev["id"])


def test_derselbe_auftrag_laeuft_nicht_doppelt(monkeypatch):
    n = []

    async def lang(job, emit=None, versuch=None):
        n.append(1)
        await asyncio.sleep(0.05)
        return "ok"
    monkeypatch.setattr(Z, "_run_job", lang)

    async def go():
        return await asyncio.gather(Z.run_job({"id": "a", "name": "A"}), Z.run_job({"id": "a", "name": "A"}))
    assert asyncio.run(go()) == ["ok", ""] and len(n) == 1 and not Z.RUNNING


# ------------------------------------------------------------------ Kalender
@pytest.fixture
def termin():
    ids = []

    def make(**ev):
        e = kalender.save(ev)
        ids.append(e["id"])
        return e
    yield make
    for i in ids:
        kalender.delete(i)


def tage(a, b, eid):
    return [datetime.fromtimestamp(e["start"]).strftime("%d.%m.%Y") for e in kalender.between(kalender._ts(a), kalender._ts(b)) if e["id"] == eid]


def test_monatsende_und_schalttag_fallen_nicht_aus(termin):
    e = termin(title="Miete", start="2026-01-31 09:00", repeat="monthly")
    assert tage("2026-02-01", "2026-06-01", e["id"]) == ["28.02.2026", "31.03.2026", "30.04.2026", "31.05.2026"]
    g = termin(title="Geburtstag", start="2024-02-29", all_day=True, repeat="yearly", kind="geburtstag")
    assert tage("2026-01-01", "2028-12-31", g["id"]) == ["28.02.2026", "28.02.2027", "29.02.2028"]


def test_alte_taegliche_termine_laufen_weiter(termin):
    e = termin(title="Tabletten", start="2015-01-01 08:00", repeat="daily")
    assert tage("2026-12-24", "2026-12-26", e["id"]) == ["24.12.2026", "25.12.2026"]


def test_datum_wie_gesprochen(termin):
    e = termin(title="Zahnarzt", start="24.11.2031 um 14 Uhr", end="15:30")
    assert datetime.fromtimestamp(e["start"]).strftime("%d.%m.%Y %H:%M") == "24.11.2031 14:00" and e["end"] - e["start"] == 5400
    with pytest.raises(ValueError, match="nicht verstanden"):
        kalender.save({"title": "x", "start": "irgendwann"})


def test_erinnerung_eine_woche_vorher(termin, monkeypatch):
    from flexano import channels
    sent = []

    async def deliver(title, text, *a):
        sent.append(text)
    monkeypatch.setattr(channels, "deliver", deliver)
    settings.set("_cal_reminded", [])
    termin(title="Prüfung", start=time.time() + 6.9 * 86400, remind_min=7 * 24 * 60)
    termin(title="Später", start=time.time() + 8 * 86400, remind_min=7 * 24 * 60)
    asyncio.run(kalender.remind_loop_tick(None))
    asyncio.run(kalender.remind_loop_tick(None))
    assert len(sent) == 1 and "Prüfung" in sent[0] and "Minuten" not in sent[0]


def test_kalender_zeigt_haeufige_aufgaben_an_jedem_tag_und_nichts_erfundenes(job):
    from datetime import datetime, timedelta
    from flexano import kalender
    make, _ = job
    jetzt = time.time()
    vorher = {x["id"] for x in kalender.jobs_between(0, jetzt + 400 * 86400)}
    make("every 5m", jetzt + 60)
    zwei = make("every 2h", jetzt + 600)
    ab = datetime.combine(datetime.now().date() - timedelta(days=10), datetime.min.time())
    alle = [x for x in kalender.jobs_between(ab.timestamp(), ab.timestamp() + 42 * 86400) if x["id"] not in vorher]
    assert min(x["start"] for x in alle) >= jetzt  # beide liefen noch nie: in der Vergangenheit steht nichts
    tage = {}
    for x in alle:
        tage.setdefault((x["job"], datetime.fromtimestamp(x["start"]).date()), []).append(x["start"])
    assert max(len(v) for v in tage.values()) <= kalender.JE_TAG
    assert len({t for _, t in tage}) >= 31  # auch in vier Wochen noch jeden Tag
    j = zwei()
    spaet = [x["start"] for x in kalender.jobs_between(jetzt + 30 * 86400, jetzt + 31 * 86400) if x["job"] == j["id"]]
    assert spaet and all(abs((t - j["next_run"]) % 7200) < 1e-3 or abs((t - j["next_run"]) % 7200 - 7200) < 1e-3 for t in spaet)  # weiter im Takt
    store.q("UPDATE jobs SET last_run=? WHERE id=?", (jetzt - 3600, j["id"]))
    assert [x["start"] for x in kalender.jobs_between(jetzt - 86400, jetzt) if x["job"] == j["id"]] == [jetzt - 3600]
