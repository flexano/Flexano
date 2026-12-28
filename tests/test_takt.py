"""Wiederholungen: verstehen, ausrechnen, in Worten sagen – und nie aus „jeden …“ einen einmaligen Termin machen."""
import os
import tempfile
from datetime import datetime

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import scheduler, takt as T  # noqa: E402

JETZT = datetime(2026, 12, 25, 14, 30)  # ein Freitag

FAELLE = [
    ("täglich um 8", "0 8 * * *"), ("jeden Tag 8:30 Uhr", "30 8 * * *"), ("jeden Morgen", "0 8 * * *"), ("jeden Abend", "0 19 * * *"),
    ("jeden Morgen um 7", "0 7 * * *"), ("jeden Montag 7 Uhr", "0 7 * * 1"), ("montags und freitags um 18 Uhr", "0 18 * * 1,5"), ("werktags 7:30", "30 7 * * 1-5"),
    ("Mo-Fr 7 Uhr", "0 7 * * 1-5"), ("jedes Wochenende um 10 Uhr", "0 10 * * 0,6"), ("Mo, Mi und Fr um 9 Uhr", "0 9 * * 1,3,5"), ("jeden Sonntag", "0 8 * * 0"),
    ("alle 30 Minuten", "every 30m"), ("alle 2 Stunden", "every 2h"), ("alle zwei Tage", "every 2d"), ("alle 90 Minuten", "every 90m"), ("stündlich", "0 * * * *"),
    ("jede Stunde", "0 * * * *"), ("monatlich am 15. um 9 Uhr", "0 9 15 * *"), ("am 1. jedes Monats", "0 8 1 * *"), ("jährlich am 24.12. um 18 Uhr", "0 18 24 12 *"),
    ("wöchentlich", "0 8 * * 1"), ("morgen um 8", None), ("Montag 7 Uhr", None), ("in 20 Minuten", None), ("", None), ("täglich 8 und 20 Uhr", "0 8,20 * * *"),
    ("täglich um 8 und um 20 Uhr", "0 8,20 * * *"), ("täglich um 8, 12 und 18 Uhr", "0 8,12,18 * * *"), ("jeden Tag um 7:30 und 19:30", "30 7,19 * * *"),
    ("täglich um 8 und um 20:30 Uhr", None), ("morgens und abends täglich", "0 8,19 * * *"), ("jeden Abend um 8 und 10", "0 20,22 * * *"),
    ("jeden zweiten Tag um 9", "every 2d at 09:00 from 2026-12-26"), ("alle 2 Tage um 16 Uhr", "every 2d at 16:00 from 2026-12-25"),
    ("alle 2 Wochen montags um 9", "every 14d at 09:00 from 2026-12-28"), ("jeden zweiten Montag um 9", "every 14d at 09:00 from 2026-12-28"),
    ("jeden zweiten Montag im Monat um 9", "0 9 * * 1#2"), ("jeden ersten Montag im Monat um 9 Uhr", "0 9 * * 1#1"),
    ("am letzten Freitag im Monat um 17 Uhr", "0 17 * * 5#L"), ("am letzten Tag des Monats um 18 Uhr", "0 18 L * *"), ("jeden 1. und 15. um 9", "0 9 1,15 * *"),
    ("am 1. und 15. jedes Monats", "0 8 1,15 * *"), ("jeden Tag außer Sonntag um 8", "0 8 * * 1,2,3,4,5,6"), ("täglich außer am Wochenende um 7", "0 7 * * 1-5"),
    ("werktags außer freitags um 7", "0 7 * * 1,2,3,4"), ("von Montag bis Donnerstag um 6", None), ("jeden Montag bis Donnerstag um 6", "0 6 * * 1,2,3,4"),
    ("montags bis donnerstags um 6 Uhr", "0 6 * * 1,2,3,4"), ("Di-Sa 10 Uhr", "0 10 * * 2,3,4,5,6"), ("jeden Tag um 8 bis Freitag", None),
    ("täglich um 8 für 2 Wochen", None), ("dreimal täglich", None), ("3 mal am Tag", None), ("täglich außer an Feiertagen um 8", None),
    ("jeden Montag ab 4. Januar um 9", "every 7d at 09:00 from 2027-01-04"), ("ab morgen täglich um 8", "every 1d at 08:00 from 2026-12-26"),
    ("ab nächster Woche jeden Dienstag um 9", "every 7d at 09:00 from 2027-01-05"), ("alle 2 Stunden von 8 bis 20 Uhr", "0 8-20/2 * * *"),
    ("werktags alle 30 Minuten zwischen 9 und 17 Uhr", "*/30 9-16 * * 1-5"), ("stündlich von 8 bis 18 Uhr", "0 8-18 * * *"), ("werktags stündlich", "0 * * * 1-5"),
    ("alle 45 Minuten zwischen 9 und 17 Uhr", None), ("alle 2 Stunden und 30 Minuten", "every 150m"), ("jede halbe Stunde", "every 30m"),
    ("alle 3 Monate am 1. um 9", "0 9 1 3,6,9,12 *"), ("vierteljährlich am 15.", "0 8 15 3,6,9,12 *"), ("alle 14 Tage", "every 14d"),
    ("alle 14 Tage um 9", "every 14d at 09:00 from 2026-12-26"), ("werktags um 7 und am Wochenende um 9", None), ("täglich um 8, sonntags um 10", None),
    ("jeden 24.12. um 18 Uhr", "0 18 24 12 *"), ("jede Nacht", "0 22 * * *"), ("jede Nacht um 3", "0 3 * * *"), ("daily at 8", "0 8 * * *"),
    ("every Monday 18:30", "30 18 * * 1"), ("weekdays at 7", "0 7 * * 1-5"), ("every weekday at 7am", "0 7 * * 1-5"), ("every day at 6pm", "0 18 * * *"),
    ("on the 1st of every month at 9", "0 9 1 * *"), ("every month on the 15th at 9", "0 9 15 * *"), ("every other day at 9", "every 2d at 09:00 from 2026-12-26"),
    ("every second monday at 9", "every 14d at 09:00 from 2026-12-28"), ("first monday of the month at 9", "0 9 * * 1#1"), ("every 2 hours", "every 2h"),
    ("every 30 minutes", "every 30m"), ("every evening at 9", "0 21 * * *"), ("mondays and fridays at 6 pm", "0 18 * * 1,5"), ("every week", "0 8 * * 1"),
    ("every 2 hours from 8 to 20", "0 8-20/2 * * *"), ("every day at 8am and 8pm", "0 8,20 * * *"), ("jeden Freitag um halb fünf", "30 4 * * 5"),
    ("jeden Mittag", "0 12 * * *"), ("jede Woche mittwochs um 14 Uhr", "0 14 * * 3"), ("immer sonntags 18 Uhr", "0 18 * * 0"), ("am Wochenende um 10", "0 10 * * 0,6"),
    ("jeden Mo um 9", "0 9 * * 1"), ("jede Woche", "0 8 * * 1"), ("zweiwöchentlich dienstags um 10", "every 14d at 10:00 from 2026-12-29"),
    ("jährlich am 3. Januar", "0 8 3 1 *"), ("every year on december 24 at 6pm", "0 18 24 12 *"), ("alle 6 Stunden", "every 6h"),
    ("alle 12 Stunden ab 8 Uhr", "0 8-23/12 * * *"), ("alle 2 Stunden ab 8 Uhr", "0 8-23/2 * * *"), ("alle 30 Minuten ab 8 Uhr", "*/30 8-23 * * *"),
    ("täglich ab 8 Uhr", "0 8 * * *"), ("täglich von 8 bis 20 Uhr", None), ("stündlich um Minute 15", "15 * * * *"),
    ("am 15. im März und September um 9", "0 9 15 3,9 *"), ("Montag und Mittwoch um 9", "0 9 * * 1,3"), ("jeden Montag und jeden Donnerstag um 18 Uhr", "0 18 * * 1,4"),
    ("every monday starting january 4 at 9", "every 7d at 09:00 from 2027-01-04"), ("jeden Tag um 8 Uhr morgens", "0 8 * * *"), ("jeden Abend 20:15", "15 20 * * *"),
    ("jeden Samstag Vormittag", "0 10 * * 6"), ("freitags abends", "0 19 * * 5"), ("jeden Dienstagabend um 8", "0 20 * * 2"), ("jeden Montagmorgen", "0 8 * * 1"),
    ("alle 3 Stunden von 0 bis 24 Uhr", "0 0-23/3 * * *"), ("mo bis fr um 6:45", "45 6 * * 1-5"), ("samstags und sonntags um 9 Uhr", "0 9 * * 0,6"),
    ("jeden Tag um viertel nach acht", "15 8 * * *"), ("täglich um 24 Uhr", "0 0 * * *"), ("jeden dritten Tag um 8", "every 3d at 08:00 from 2026-12-26"),
    ("jede zweite Woche montags 8 Uhr", "every 14d at 08:00 from 2026-12-28"), ("alle vier Wochen freitags um 15 Uhr", "every 28d at 15:00 from 2026-12-25"),
]


@pytest.mark.parametrize("text,soll", FAELLE)
def test_verstehen(text, soll):
    assert T.aus_text(text, JETZT) == soll
    if soll:
        assert T.naechster(soll, JETZT.timestamp())
        assert T.in_worten(soll) != soll and T.in_worten(soll, "en") != soll  # lässt sich auch in Worten sagen


@pytest.mark.parametrize("plan", sorted({s for _, s in FAELLE if s and not s.startswith("every 7d")} | {"0 9 * * 1#3", "0 9 1,15 * *", "0 18 L * *", "15 * * * *", "*/15 * * * *", "0 0 1 1 *"}))
@pytest.mark.parametrize("sprache", ["de", "en"])
def test_was_flexano_anzeigt_versteht_es_auch_selbst(plan, sprache):
    zurueck = T.aus_text(T.in_worten(plan, sprache), JETZT)
    assert zurueck == plan or T.naechster(zurueck, JETZT.timestamp()) == T.naechster(plan, JETZT.timestamp())


@pytest.mark.parametrize("text", ["täglich außer an Feiertagen um 8", "dreimal täglich", "täglich um 8 für 2 Wochen", "werktags um 7 und am Wochenende um 9", "jeden Tag um 8 bis Freitag"])
def test_unklares_wird_kein_einmaliger_termin(text):
    assert scheduler.verstehen(text, JETZT.timestamp()) == ("", None)


def _laeufe(plan, n=4, ab=JETZT):
    out, t = [], ab.timestamp()
    for _ in range(n):
        t = T.naechster(plan, t)
        out.append(datetime.fromtimestamp(t).strftime("%d.%m. %H:%M"))
    return out


def test_naechste_laeufe():
    assert _laeufe("every 14d at 09:00 from 2027-01-04") == ["04.01. 09:00", "18.01. 09:00", "01.02. 09:00", "15.02. 09:00"]
    assert _laeufe("every 2d at 09:00 from 2026-12-20") == ["26.12. 09:00", "28.12. 09:00", "30.12. 09:00", "01.01. 09:00"]
    assert _laeufe("0 9 * * 1#2") == ["11.01. 09:00", "08.02. 09:00", "08.03. 09:00", "12.04. 09:00"]
    assert _laeufe("0 17 * * 5#L", ab=datetime(2026, 12, 25, 18)) == ["29.01. 17:00", "26.02. 17:00", "26.03. 17:00", "30.04. 17:00"]
    assert _laeufe("0 18 L * *") == ["31.12. 18:00", "31.01. 18:00", "28.02. 18:00", "31.03. 18:00"]
    assert _laeufe("0 8,20 * * *", 3) == ["25.12. 20:00", "26.12. 08:00", "26.12. 20:00"]
    assert _laeufe("*/30 9-10 * * 1", 5) == ["28.12. 09:00", "28.12. 09:30", "28.12. 10:00", "28.12. 10:30", "04.01. 09:00"]


def test_zeitumstellung_verschiebt_nichts():
    assert _laeufe("every 1d", 3, datetime(2027, 3, 26, 9)) == ["27.03. 09:00", "28.03. 09:00", "29.03. 09:00"]
    assert _laeufe("every 2d at 07:30 from 2027-03-26", 3, datetime(2027, 3, 26, 9)) == ["28.03. 07:30", "30.03. 07:30", "01.04. 07:30"]


@pytest.mark.parametrize("plan", ["0 9 * * 1#6", "0 9 * * 1#0", "every 0d at 09:00 from 2027-01-01", "every 2d at 29:00 from 2027-01-01", "every 2d at 09:00 from 2027-13-01", "0 9 32 * *"])
def test_unsinn_laeuft_nie(plan):
    assert T.naechster(plan, JETZT.timestamp()) is None


@pytest.mark.parametrize("plan,de,en", [
    ("0 8 * * *", "täglich um 08:00", "daily at 08:00"), ("30 7 * * 1-5", "werktags um 07:30", "on weekdays at 07:30"),
    ("0 18 * * 1,5", "montags und freitags um 18:00", "on Mondays and Fridays at 18:00"), ("0 8 * * 0", "sonntags um 08:00", "on Sundays at 08:00"),
    ("0 6 * * 1-4", "montags bis donnerstags um 06:00", "Mondays to Thursdays at 06:00"), ("0 8 * * 1,2,3,4,5,6", "täglich außer sonntags um 08:00", "daily except Sundays at 08:00"),
    ("every 30m", "alle 30 Minuten", "every 30 minutes"), ("every 1h", "jede Stunde", "every hour"), ("every 1d", "jeden Tag", "every day"),
    ("at 2026-12-24 09:00", "einmal am 24.12.2026 um 09:00", "once on 2026-12-24 at 09:00"), ("0 * * * *", "jede volle Stunde", "every hour"),
    ("0 9 15 * *", "jeden Monat am 15. um 09:00", "every month on the 15th at 09:00"), ("0 9 1,22 * *", "jeden Monat am 1. und 22. um 09:00", "every month on the 1st and 22nd at 09:00"),
    ("0 18 24 12 *", "jedes Jahr am 24. Dezember um 18:00", "every year on December 24 at 18:00"), ("0 9 * * 1#2", "jeden zweiten Montag im Monat um 09:00", "every second Monday of the month at 09:00"),
    ("*/5 8-17 * * 1-5", "alle 5 Minuten von 08:00 bis 18:00, werktags", "every 5 minutes from 08:00 to 18:00, on weekdays"), ("@daily", "täglich um 00:00", "daily at 00:00"),
    ("0 8-20/2 * * *", "alle 2 Stunden von 08:00 bis 20:00", "every 2 hours from 08:00 to 20:00"), ("0 8 13 * 5", "0 8 13 * 5", "0 8 13 * 5"), ("Quatsch", "Quatsch", "Quatsch"), ("", "", ""),
    ("every 7d at 09:00 from 2099-01-05", "montags um 09:00 ab 05.01.2099", "on Mondays at 09:00 starting 2099-01-05"),
])
def test_in_worten(plan, de, en):
    assert (T.in_worten(plan), T.in_worten(plan, "en")) == (de, en)
