"""Zeitangaben verstehen, wie man sie sagt."""
import os
import tempfile
from datetime import date, datetime, time, timedelta

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import zeit as Z  # noqa: E402

HEUTE = date(2026, 12, 25)              # ein Freitag
JETZT = datetime(2026, 12, 25, 14, 30)


@pytest.mark.parametrize("text,soll", [
    ("2026-12-24", date(2026, 12, 24)), ("24.12.2026", date(2026, 12, 24)), ("24.12.27", date(2027, 12, 24)), ("24.12.", date(2027, 12, 24)),
    ("31.12.", date(2026, 12, 31)), ("am 1.1.", date(2027, 1, 1)), ("3. März", date(2027, 3, 3)), ("3. März 2028", date(2028, 3, 3)),
    ("24 dez", date(2027, 12, 24)), ("December 31, 2026", date(2026, 12, 31)), ("29.2.", date(2028, 2, 29)),
    ("heute", HEUTE), ("morgen", date(2026, 12, 26)), ("Übermorgen", date(2026, 12, 27)), ("uebermorgen", date(2026, 12, 27)), ("gestern", date(2026, 12, 24)),
    ("vorgestern", date(2026, 12, 23)), ("Montag", date(2026, 12, 28)), ("am Freitag", HEUTE), ("nächsten Freitag", date(2027, 1, 1)),
    ("letzten Montag", date(2026, 12, 21)), ("Montag nächster Woche", date(2026, 12, 28)), ("Mi.", date(2026, 12, 30)), ("in 3 Tagen", date(2026, 12, 28)),
    ("in zwei Wochen", date(2027, 1, 8)), ("vor 10 Tagen", date(2026, 12, 15)), ("in einem Monat", date(2027, 1, 25)), ("in 2 Monaten", date(2027, 2, 25)),
    ("vor einem Jahr", date(2025, 12, 25)), ("nächste Woche", date(2027, 1, 1)), ("31.2.", None), ("99.99.2026", None), ("irgendwann", None), ("", None),
    ("so ein Quatsch", None), ("um 9 Uhr", None),
])
def test_tag(text, soll):
    assert Z.tag(text, HEUTE) == soll


@pytest.mark.parametrize("text,soll", [
    ("9:30", time(9, 30)), ("um 9.30 Uhr", time(9, 30)), ("9 Uhr", time(9)), ("9 Uhr 15", time(9, 15)), ("halb neun", time(8, 30)), ("viertel nach acht", time(8, 15)),
    ("Viertel vor neun", time(8, 45)), ("dreiviertel neun", time(8, 45)), ("viertel neun", time(8, 15)), ("zehn vor acht", time(7, 50)),
    ("fünf nach halb neun", time(8, 35)), ("8 Uhr abends", time(20)), ("halb acht abends", time(19, 30)), ("3 Uhr nachmittags", time(15)), ("2 Uhr nachts", time(2)),
    ("11 Uhr nachts", time(23)), ("um 8", time(8)), ("um acht", time(8)), ("mittags", time(12)), ("heute Abend", time(19)), ("morgen früh", time(8)),
    ("Mitternacht", time(0)), ("24:00", time(0)), ("6 pm", time(18)), ("25:00", None), ("24.12.2026", None), ("morgen", None), ("in 20 Minuten", None),
    ("um 5 Minuten", None), ("ein Uhr", time(1)),
])
def test_uhrzeit(text, soll):
    assert Z.uhrzeit(text) == soll


@pytest.mark.parametrize("text,soll", [
    ("morgen um halb neun", datetime(2026, 12, 26, 8, 30)), ("heute um 18 Uhr", datetime(2026, 12, 25, 18)), ("um 8 Uhr", datetime(2026, 12, 26, 8)),
    ("um 16:00", datetime(2026, 12, 25, 16)), ("2026-12-27 09:00", datetime(2026, 12, 27, 9)), ("2026-12-27T9:05", datetime(2026, 12, 27, 9, 5)),
    ("27.12.2026 9:00", datetime(2026, 12, 27, 9)), ("27.12. um 9 Uhr", datetime(2026, 12, 27, 9)), ("in 20 Minuten", datetime(2026, 12, 25, 14, 50)),
    ("in einer halben Stunde", datetime(2026, 12, 25, 15)), ("in anderthalb Stunden", datetime(2026, 12, 25, 16)), ("in 1 Stunde und 20 Minuten", datetime(2026, 12, 25, 15, 50)),
    ("in 3 Tagen um 9 Uhr", datetime(2026, 12, 28, 9)), ("in 3 Tagen", datetime(2026, 12, 28, 14, 30)), ("Montag 7 Uhr", datetime(2026, 12, 28, 7)),
    ("morgen", datetime(2026, 12, 26, 9)), ("heute Abend um 8", datetime(2026, 12, 25, 20)), ("in einer Viertelstunde", datetime(2026, 12, 25, 14, 45)),
    ("keine Ahnung", None), ("", None),
])
def test_zeitpunkt(text, soll):
    assert Z.zeitpunkt(text, JETZT) == soll


def test_zeitpunkt_mit_zeitzone():
    d = Z.zeitpunkt("2026-07-01T12:00:00Z")
    assert d.timestamp() == datetime.fromisoformat("2026-07-01T12:00:00+00:00").timestamp()


@pytest.mark.parametrize("text,soll", [
    ("20 Minuten", timedelta(minutes=20)), ("1,5 h", timedelta(minutes=90)), ("eine halbe Stunde", timedelta(minutes=30)), ("1h30", timedelta(minutes=90)),
    ("2 Tage", timedelta(days=2)), ("90 s", timedelta(seconds=90)), ("eine Dreiviertelstunde", timedelta(minutes=45)), ("bald", None),
])
def test_dauer(text, soll):
    assert Z.dauer(text) == soll


@pytest.mark.parametrize("text,soll", [
    ("täglich um 8", "0 8 * * *"), ("jeden Tag 8:30 Uhr", "30 8 * * *"), ("jeden Morgen", "0 8 * * *"), ("jeden Abend", "0 19 * * *"), ("jeden Morgen um 7", "0 7 * * *"),
    ("jeden Montag 7 Uhr", "0 7 * * 1"), ("montags und freitags um 18 Uhr", "0 18 * * 1,5"), ("werktags 7:30", "30 7 * * 1-5"), ("Mo-Fr 7 Uhr", "0 7 * * 1-5"),
    ("jedes Wochenende um 10 Uhr", "0 10 * * 0,6"), ("Mo, Mi und Fr um 9 Uhr", "0 9 * * 1,3,5"), ("jeden Sonntag", "0 8 * * 0"), ("alle 30 Minuten", "every 30m"),
    ("alle 2 Stunden", "every 2h"), ("alle zwei Tage", "every 2d"), ("alle 90 Minuten", "every 90m"), ("stündlich", "0 * * * *"), ("jede Stunde", "0 * * * *"),
    ("monatlich am 15. um 9 Uhr", "0 9 15 * *"), ("am 1. jedes Monats", "0 8 1 * *"), ("jährlich am 24.12. um 18 Uhr", "0 18 24 12 *"), ("wöchentlich", "0 8 * * 1"),
    ("morgen um 8", None), ("Montag 7 Uhr", None), ("in 20 Minuten", None), ("", None),
])
def test_wiederholung(text, soll):
    assert Z.wiederholung(text) == soll


def test_ausgabe():
    assert Z.lang(date(2026, 12, 24)) == "Donnerstag, 24. Dezember 2026"
    assert Z.abstand(date(2026, 12, 26), HEUTE) == "morgen" and Z.abstand(date(2027, 1, 14), HEUTE) == "in 20 Tagen (2 Wochen und 6 Tage)"
    assert Z.wann(datetime(2026, 12, 26, 8).timestamp(), JETZT.timestamp()) == "morgen 08:00"
    assert Z.wann(datetime(2027, 1, 4, 9).timestamp(), JETZT.timestamp()) == "Mo, 04.01.2027 09:00"
    for s, w in (("0 8 * * *", "täglich um 08:00"), ("30 7 * * 1-5", "werktags um 07:30"), ("0 18 * * 1,5", "montags und freitags um 18:00"), ("0 8 * * 0", "sonntags um 08:00"),
                 ("every 30m", "alle 30 Minuten"), ("every 1h", "jede Stunde"), ("every 1d", "jeden Tag"), ("at 2026-12-24 09:00", "einmal am 24.12.2026 um 09:00"),
                 ("0 * * * *", "jede volle Stunde"), ("0 9 15 * *", "jeden Monat am 15. um 09:00"), ("0 18 24 12 *", "jedes Jahr am 24. Dezember um 18:00"),
                 ("*/5 8-17 * * 1-5", "*/5 8-17 * * 1-5")):
        assert Z.plan_text(s) == w


def test_wiederholung_am_monatsende_faellt_nicht_aus():
    s = datetime(2026, 1, 31, 9).timestamp()
    assert [datetime.fromtimestamp(Z.plus(s, "monthly", n)).day for n in range(5)] == [31, 28, 31, 30, 31]
    s = datetime(2024, 2, 29).timestamp()
    assert [datetime.fromtimestamp(Z.plus(s, "yearly", n)).strftime("%d.%m.") for n in (0, 1, 4)] == ["29.02.", "28.02.", "29.02."]
