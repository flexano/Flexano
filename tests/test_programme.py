"""Programme starten, Dateien damit öffnen – und Anrufe, die über mehrere Wege klingeln. Startet nichts Echtes."""
from __future__ import annotations

import asyncio
import sys

import pytest

from flexano import apps, call, live_apps, osapi, tools
from flexano.config import settings
from flexano.live_apps import App


@pytest.fixture
def programme(monkeypatch):
    da = [App("gimp.desktop", "GIMP", ["GIMP"], ["Bildbearbeitung", "Image Editor"], "/x/gimp.desktop"), App("term.desktop", "Terminal", ["Terminal"], [], "/x/term.desktop", True),
          App("ff.desktop", "Firefox", ["Firefox"], ["Webbrowser"], "/x/ff.desktop"), App("chrome.desktop", "Google Chrome", ["Google Chrome"], ["Webbrowser"], "/x/chrome.desktop")]
    monkeypatch.setattr(apps, "liste", lambda neu=False: da)
    gestartet = []

    async def starten(app, dateien):
        gestartet.append((app.name if app else None, dateien))
        return "Geöffnet"
    monkeypatch.setattr(apps, "starten", starten)
    return gestartet


def _tu(**a):
    return asyncio.run(apps.tool(a))


def test_starten_nur_was_eindeutig_ist(programme):
    assert _tu(action="start", app="gimp") == "Geöffnet" and programme == [("GIMP", [])]
    assert "Da passen mehrere Programme: Firefox, Google Chrome" in _tu(action="start", app="Webbrowser") and len(programme) == 1
    assert "nicht installiert" in _tu(action="start", app="Photoshop") and "fehlt" in _tu(action="open") and "gibt es nicht" in _tu(action="tanzen", app="gimp")
    assert "Bildbearbeitung" in _tu(action="list", app="bild") and "Firefox" not in _tu(action="list", app="bild")


def test_heikles_startet_nur_mit_erlaubnis(programme, tmp_path):
    t = tools.TOOLS["open_with"].needs_approval
    assert "Terminal" in t({"action": "start", "app": "Terminal"}) and "Terminal" in t({"app": "terminal"}) and not t({"action": "start", "app": "gimp"})
    (tmp_path / "Rechnung.exe").write_bytes(b"MZ\x90\x00")
    (tmp_path / "bild.png").write_bytes(b"\x89PNG")
    (tmp_path / "ohne_endung").write_bytes(b"\x7fELF\x02")
    (tmp_path / "skript.py").write_text("print(1)")
    assert "ausgeführt" in t({"action": "open", "path": str(tmp_path / "Rechnung.exe")}) and "ausgeführt" in t({"path": str(tmp_path / "ohne_endung")})
    assert not t({"action": "open", "path": str(tmp_path / "bild.png")}) and not t({"action": "which", "path": str(tmp_path / "Rechnung.exe")})
    assert bool(t({"action": "open", "path": str(tmp_path / "skript.py")})) == osapi.IS_WIN  # woanders öffnet das nur ein Editor


def test_dateien_und_adressen(programme, tmp_path):
    f = tmp_path / "bild.png"
    f.write_bytes(b"\x89PNG")
    _tu(action="open", path=str(f))
    _tu(action="open", path="https://example.org/")
    assert programme == [(None, [str(f)]), (None, ["https://example.org/"])]
    assert "nicht gefunden" in _tu(action="open", path=str(tmp_path / "weg.png")) and "öffne ich nicht" in _tu(action="open", path="ms-settings:privacy") and len(programme) == 2


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="nur Linux: .desktop-Dateien")
def test_fuer_eine_datei_zaehlen_die_programme_die_sie_koennen(programme, monkeypatch, tmp_path):
    f = tmp_path / "seite.html"
    f.write_text("<p>hallo")
    antwort = {"info": "  standard::content-type: text/html\n", "mime": "Default application for “text/html”: chrome.desktop\nRegistered applications:\n\tchrome.desktop\n\tgimp.desktop\nRecommended applications:\n\tchrome.desktop\n"}
    monkeypatch.setattr(apps, "_gio", lambda *c: antwort[c[0]])
    r = apps.passende(str(f))
    assert r["default"] == "chrome.desktop" and [(a["name"], a["default"]) for a in r["apps"]] == [("Google Chrome", True), ("GIMP", False)]
    _tu(action="open", path=str(f), app="Webbrowser")
    assert programme == [("Google Chrome", [str(f)])]  # Firefox kann die Datei laut System nicht öffnen, also keine Rückfrage
    assert "(Standard)" in _tu(action="which", path=str(f))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="nur Linux: .desktop-Dateien")
def test_eigener_eintrag_ersetzt_den_vom_system(monkeypatch, tmp_path):
    eigen, system = tmp_path / "eigen/applications", tmp_path / "system/applications"
    for d in (eigen, system):
        d.mkdir(parents=True)
    kopf = "[Desktop Entry]\nType=Application\nExec=true\n"
    (system / "a.desktop").write_text(kopf + "Name=Alt\n")
    (eigen / "a.desktop").write_text(kopf + "Name=Neu\n")
    (system / "b.desktop").write_text(kopf + "Name=Versteckt\n")
    (eigen / "b.desktop").write_text(kopf + "Name=Versteckt\nHidden=true\n")
    monkeypatch.setattr(live_apps, "_dirs", lambda: [eigen, system])
    monkeypatch.setattr(live_apps, "_CACHE", {"ts": 0.0, "apps": []})
    assert [a["name"] for a in apps.uebersicht()] == ["Neu"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="nur Linux: gio")
def test_ohne_bildschirm_wird_nichts_gestartet(monkeypatch):
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(k, raising=False)
    assert "ohne Bildschirm" in asyncio.run(apps.starten(App("a.desktop", "A", file="/x"), []))


# ------------------------------------------------------------------ Anrufe
def test_anruf_klingelt_auch_wenn_ein_weg_klemmt(monkeypatch):
    from flexano import channels, push, telegram
    raus = []

    async def dashboard(ev):
        raus.append(("Dashboard", ev["url"]))

    async def kaputt(*a, **k):
        raise RuntimeError("kein Netz")

    async def notify(text, ch, *a, **k):
        raus.append((ch, text))
    monkeypatch.setattr(push, "BROADCAST", dashboard)
    monkeypatch.setattr(push, "watching", lambda: True)
    monkeypatch.setattr(telegram, "send_call_button", kaputt)
    monkeypatch.setattr(channels, "notify", notify)
    for k, v in {"telegram.enabled": True, "telegram.notify_chat": "1", "channels.notify": ["telegram", "ntfy"], "channels.ntfy.enabled": True}.items():
        monkeypatch.setitem(*_wo(k), v)
    r = asyncio.run(call.start("Kaffee ist fertig", ring=True))
    assert [w for w, _ in raus] == ["Dashboard", "ntfy"] and "Kaffee ist fertig" in raus[1][1] and r["url"] in raus[1][1]


def _wo(key):
    *weg, name = key.split(".")
    d = settings.data
    for w in weg:
        d = d.setdefault(w, {})
    return d, name


def test_anruf_link_gilt_nur_mit_seinem_schluessel_und_nicht_ewig(monkeypatch):
    r = asyncio.run(call.start("Test"))
    t = r["url"].split("t=")[1]
    assert call.check(r["id"], t)["reason"] == "Test" and "token" not in call.info(r["id"])
    for falsch in ("", "x", "schlüssel", None):
        assert call.check(r["id"], falsch) is None
    call.CALLS[r["id"]]["ts"] -= call.TTL + 1
    assert call.check(r["id"], t) is None
