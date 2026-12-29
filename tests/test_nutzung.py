"""Nutzung: Was heute ans Limit stieß, steht auf der Übersicht."""
import time

from flexano import features, store


def test_limits_von_heute_zaehlen_getrennt():
    vorher = features.usage_report(7)["totals"]
    for ts in (time.time(), time.time() - 3 * 86400):
        store.q("INSERT INTO usage(ts, model, ok, err) VALUES(?,'probe:m',0,'tag')", (ts,))
    try:
        jetzt = features.usage_report(7)["totals"]
        assert jetzt["today_limits"] - vorher["today_limits"] == 1 and jetzt["limits"] - vorher["limits"] == 2
    finally:
        store.q("DELETE FROM usage WHERE model='probe:m'")
