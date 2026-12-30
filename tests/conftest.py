"""Gemeinsame Test-Einstellungen: Die Tests prüfen deutsche Meldungen – unabhängig von der Systemsprache
(z. B. englisches Windows auf GitHub). Wer bewusst eine andere Sprache testen will, setzt FLEXANO_LANG selbst."""
import os
import tempfile

import pytest

os.environ.setdefault("FLEXANO_LANG", "de")
os.environ.setdefault("FLEXANO_TEST_HOME", tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_HOME"] = os.environ["FLEXANO_TEST_HOME"]  # nie der echte Datenordner
for _k in ("DISPLAY", "WAYLAND_DISPLAY"):  # nie der echte Bildschirm: Ein Test darf niemals die Maus des Nutzers bewegen
    os.environ.pop(_k, None)


@pytest.fixture(autouse=True)
def keine_echten_meldungen():
    """Nie echte Desktop-Meldungen: Sonst meldet jeder Testlauf dem Nutzer „Neues Handy gekoppelt“.
    Bleibt absichtlich ersetzt – Meldungen laufen im Hintergrund und können erst nach dem Test ankommen."""
    from flexano import osapi
    osapi.notify = lambda title, text="": True
    yield


@pytest.fixture(autouse=True)
def arbeitsordner_wie_vorher():
    """Ein Test, der den Arbeitsordner umstellt, darf die nächsten nicht beeinflussen."""
    from flexano.config import settings
    vorher = settings.get("tools.workdir")
    yield
    if settings.get("tools.workdir") != vorher:
        settings.set("tools.workdir", vorher)


@pytest.fixture(autouse=True)
def extras_an():
    """Die Tests prüfen auch 3D-Werkstatt, GitHub & Co. – die sind bei neuen Installationen sonst ausgeschaltet."""
    from flexano import extras
    for key in extras.EXTRAS:
        extras.set_enabled(key, True)
    yield
