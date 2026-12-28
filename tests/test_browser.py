"""Flexanos Browser: was die KI dort nicht darf – ohne echten Browser."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from flexano import browser
from flexano.config import DATA, WORKSPACE, settings


class Seite:
    def __init__(self, url="https://laden.example/", enter=""):
        self.url, self.enter, self.taten = url, enter, []
        self.keyboard = SimpleNamespace(press=self._taste)

    async def _taste(self, k, **_):
        self.taten.append(k)

    press = _taste

    async def goto(self, url, **_):
        self.url = url

    async def evaluate(self, js, *_):
        return self.enter

    async def fill(self, text, **_):
        self.taten.append(text)

    async def get_attribute(self, name):
        return None


@pytest.fixture
def seite(monkeypatch):
    s = Seite()

    async def gib(*_):
        return s

    async def nichts(*_):
        pass
    monkeypatch.setattr(browser, "_page", gib)
    monkeypatch.setattr(browser, "_el", gib)
    monkeypatch.setattr(browser, "_settle", nichts)
    monkeypatch.setitem(settings.data["tools"], "approval", "ask")
    monkeypatch.setitem(settings.data["tools"], "always_tools", [])
    return s


def _tun(a, ja=None):
    fragen = []

    async def approve(tool, reason, args):
        fragen.append(reason)
        return ja
    return asyncio.run(browser._act(a, SimpleNamespace(approve=approve if ja is not None else None))), fragen


def test_eigenes_dashboard_und_geschuetzte_dateien_sind_tabu(seite):
    port = settings.get("server.port") or 8765
    for url in (f"http://localhost:{port}/", f"localhost:{port}", f"http://127.0.0.1:{port}/api/settings", f"file://{DATA}/secrets.json", f"file://{DATA}",
                "javascript:alert(1)", "chrome://settings"):
        res, _ = _tun({"action": "open", "url": url}, True)
        assert seite.url == "https://laden.example/" and ("Flexano selbst" in res or "geschützt" in res or "nur Webseiten" in res), url
    seite.url = f"http://localhost:{port}/"  # über einen Link dorthin geraten
    assert "Flexano selbst" in _tun({"action": "press", "key": "Enter"}, True)[0] and not seite.taten
    assert "Flexano selbst" in asyncio.run(browser.snapshot(seite)) and seite.url == "about:blank"


def test_andere_adressen_bleiben_offen():
    assert not browser._gesperrt("https://example.org/") and not browser._gesperrt("http://localhost:3000/") and not browser._gesperrt(f"file://{WORKSPACE}/seite.html")


def test_enter_fragt_wie_ein_klick(seite):
    seite.enter = "Nachricht senden"
    res, fragen = _tun({"action": "type", "ref": 1, "text": "Hallo Oma", "enter": True}, False)
    assert "NICHT erlaubt" in res and seite.taten == ["Hallo Oma"] and "Hallo Oma" in fragen[0] and "Nachricht senden" in fragen[0]
    assert "niemand gefragt" in _tun({"action": "press", "key": "Enter"})[0] and seite.taten == ["Hallo Oma"]
    seite.enter = ""  # Suchfeld
    _, fragen = _tun({"action": "press", "key": "Enter"}, False)
    assert not fragen and seite.taten[-1] == "Enter"
