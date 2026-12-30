"""Flexanos Browser – erst ohne, dann mit echtem (unsichtbarem) Chrome auf nachgebauten Seiten dieses PCs. Ohne Internet.

Start:  python -m pytest tests -q   (die zweite Hälfte läuft nur, wenn ein Browser da ist)
"""
from __future__ import annotations

import asyncio
import http.server
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flexano import browser, tools, vault
from flexano.config import DATA, WORKSPACE, settings

PORT = settings.get("server.port") or 8765


# ------------------------------------------------------------------ ohne Browser
def test_eigenes_dashboard_und_geschuetzte_dateien_sind_tabu():
    for url in (f"http://localhost:{PORT}/", f"http://127.0.0.1:{PORT}/api/settings", f"file://{DATA}/secrets.json", f"file://{DATA}", "javascript:alert(1)", "chrome://settings"):
        assert browser._gesperrt(url), url
    for url in ("https://example.org/", "http://localhost:3000/", f"file://{WORKSPACE}/seite.html", "about:blank"):
        assert not browser._gesperrt(url), url


@pytest.mark.parametrize("url, ziel", [
    ("file:///C:/Users/Max/a.txt", "C:/Users/Max/a.txt"), ("file://C:\\Users\\Max\\a.txt", "C:/Users/Max/a.txt"), ("file://localhost/C:/Users/Max%20M/a.txt", "C:/Users/Max M/a.txt"),
    ("file:///c|/Users/a.txt", "c:/Users/a.txt"), ("file:////C:/Users/a.txt", "C:/Users/a.txt"), ("file://nas/ordner/a.txt", "//nas/ordner/a.txt")])
def test_datei_adressen_unter_windows(monkeypatch, url, ziel):
    from urllib.parse import urlsplit
    monkeypatch.setattr(browser.sys, "platform", "win32")
    assert browser._datei_aus(urlsplit(url)) == browser.Path(ziel).resolve()


def test_ki_kann_sich_kein_geheimnis_erschleichen():
    schema = tools.TOOLS["browser"].parameters
    assert "_from_vault" not in tools.angaben({"action": "type", "text": "x", "_from_vault": True}, schema)


def test_immer_erlauben_gilt_nur_fuer_diese_webseite_und_nie_fuers_bezahlen():
    from flexano.agent import merkbar
    assert tools.immer_schluessel("browser", {"seite": "forum.example", "kaufen": False}) == "browser:forum.example"
    assert merkbar("browser", {"seite": "forum.example", "kaufen": False}) == "immer" and merkbar("browser", {"seite": "laden.example", "kaufen": True}) == ""


def test_wonach_gefragt_wird():
    for t in ("Jetzt kaufen", "Zahlungspflichtig bestellen", "Buy now", "Kostenpflichtig buchen"):
        assert browser.KAUFEN.search(t), t
    for t in ("Absenden", "Nachricht senden", "Löschen", "Post", "Confirm"):
        assert browser.HEIKEL.search(t), t
    for t in ("Weiter", "Mehr anzeigen", "Sign in", "Suchen", "Anmelden"):
        assert not (browser.KAUFEN.search(t) or browser.HEIKEL.search(t) or browser.HEIKLE_KNOEPFE.search(t)), t


# ------------------------------------------------------------------ mit echtem Browser
SEITEN = {
    "/": """<title>Start</title><main><h1>Willkommen</h1><p>Der Zaubertrank kostet 12 Euro und schmeckt nach Himbeere.</p><p>%s</p>
        <a href="/ziel"><img alt="Bild vom Ziel" src="x"></a><a href="/ziel">Zum Ziel</a>
        <div class="zeile">Müll.txt <button>Löschen</button></div><div class="zeile">Wichtig.txt <button onclick="document.title='weg'">Löschen</button></div>
        <button class="btn send-icon"></button><div style="height:3000px"></div><button>Ganz unten</button></main>
        <div id="h"></div><script>const r = document.getElementById('h').attachShadow({mode: 'open'}); r.innerHTML = '<button>Im Schatten</button>';</script>
        <iframe src="/rahmen" width="400" height="120"></iframe>""" % ("Text. " * 60),
    "/rahmen": "<button onclick=\"this.textContent='gedrückt'\">Im Rahmen</button>",
    "/ziel": "<title>Ziel</title><p>angekommen</p><a href='/neu' target='_blank'>Neues Fenster</a>",
    "/neu": "<title>Neu</title><p>im neuen Tab</p>",
    "/cookies": """<title>Cookies</title><p>Inhalt der Seite</p><div class="cookie-banner" style="position:fixed;inset:0;background:#fff">Wir verwenden Cookies.
        <button onclick="document.title='zugestimmt'">Alle akzeptieren</button><button onclick="this.parentNode.remove();document.title='abgelehnt'">Alle ablehnen</button></div>""",
    "/form": """<title>Formular</title><form onsubmit="event.preventDefault();document.title='abgeschickt: '+new URLSearchParams(new FormData(this))">
        <label>Name <input name="name" required></label><label>Kennwort <input type="password" name="pw"></label><label for="land">Land</label>
        <select id="land" name="land"><option>Deutschland</option><option>Österreich</option></select><label><input type="checkbox" name="agb" style="opacity:0"> AGB gelesen</label>
        <input type="date" name="tag" aria-label="Tag"><textarea name="text" placeholder="Nachricht"></textarea><input type="submit" value="Nachricht senden"></form>
        <form role="search" onsubmit="event.preventDefault();document.title='gesucht'"><input name="q" aria-label="Suche"><button>Los</button></form>""",
    "/kasse": """<title>Kasse</title><form onsubmit="event.preventDefault();document.title='bezahlt'"><input aria-label="Kartennummer" autocomplete="cc-number" value="4111"><button>Weiter</button></form>
        <button onclick="document.title='bezahlt'">Jetzt kaufen</button>""",
    "/fragt": "<title>Fragt</title><button onclick=\"document.title = confirm('Wirklich leeren?') ? 'geleert' : 'behalten'\">Papierkorb leeren</button><button onclick=\"alert('Gespeichert!')\">Sichern</button>",
    "/dateien": "<title>Dateien</title><a href='/bericht.csv' download>Bericht</a><input type='file' id='f' style='display:none' onchange=\"document.title = this.files[0].name\"><label for='f'>Datei wählen</label>",
    "/fenster": "<title>Fenster</title><button>Dahinter</button><div role='dialog' aria-label='Newsletter' style='position:fixed;inset:0;padding:60px;background:#fff'><button onclick='this.parentNode.remove()'>Schließen</button></div>",
    "/spaet": "<title>Spät</title><button onclick=\"fetch('/langsam').then(r => r.text()).then(t => document.body.append(t))\">Laden</button>",
}


class Seiten(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        pfad = self.path.split("?")[0]
        if pfad == "/langsam":
            threading.Event().wait(0.7)
        text = {"/langsam": "spät angekommen", "/bericht.csv": "a;b\n1;2\n"}.get(pfad) or SEITEN.get(pfad)
        self.send_response(200 if text else 404)
        self.send_header("Content-Type", "text/csv" if pfad.endswith(".csv") else "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((text or "<title>Fehlt</title>gibt es nicht").encode())


@pytest.fixture(scope="module")
def schleife():
    """Ein Browser für alle Tests: starten und schließen kostet jedes Mal über eine Sekunde."""
    s = asyncio.new_event_loop()
    yield s
    s.run_until_complete(browser.close())
    s.run_until_complete(asyncio.sleep(0.1))
    s.close()


@pytest.fixture(scope="module")
def laden():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Seiten)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://localhost:{s.server_port}"
    s.shutdown()


@pytest.fixture
def surfen(monkeypatch, laden, schleife, tmp_path):
    """surfen(fn, ja=…): fn(tun, ctx) mit echtem Browser ausführen; Rückfragen landen in ctx.fragen."""
    pytest.importorskip("playwright")
    if not browser.find_browser():
        pytest.skip("kein Browser da")
    monkeypatch.setitem(settings.data["tools"], "approval", "ask")
    monkeypatch.setitem(settings.data["tools"], "always_tools", [])
    monkeypatch.setitem(settings.data["tools"], "workdir", str(tmp_path))

    def los(fn, ja=True):
        ctx = _aufgabe(ja)

        async def tun(action, **a):
            if "url" in a:
                a["url"] = laden + a["url"] if a["url"].startswith("/") else a["url"]
            return await browser.act({"action": action, **a}, ctx)

        async def go():
            try:
                return await fn(tun, ctx)
            finally:
                for p in browser._pages()[1:]:
                    await p.close()
                for p in browser._pages():
                    await p.goto("about:blank")
        return schleife.run_until_complete(go())
    return los


def _aufgabe(ja=True):
    ctx = SimpleNamespace(fragen=[])

    async def approve(tool, reason, args):
        ctx.fragen.append((reason, args))
        return ja(ctx) if callable(ja) else ja
    ctx.approve = approve
    return ctx


def nr(seite: str, was: str) -> int:
    return int(re.search(r"\[(\d+)\] [^\n]*" + re.escape(was), seite).group(1))


def test_seite_lesen_und_klicken(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/")
        assert "Der Zaubertrank kostet 12 Euro" in s and "Externer Inhalt" in s
        assert s.count("Zum Ziel") == 0 and "Bild vom Ziel" in s or s.count("[1]") == 1  # Bild und Text mit demselben Ziel stehen nur einmal da
        assert "(bei: Müll.txt)" in s and "(bei: Wichtig.txt)" in s and "send-icon" in s and "Im Schatten" in s and "eingebettet" in s
        assert s.index("weiter oben oder unten") < s.index("Ganz unten")
        s = await tun("click", ref=nr(s, "Im Rahmen"))
        assert "gedrückt" in s and not ctx.fragen
        s = await tun("find", text="himbeere")
        assert "schmeckt nach Himbeere" in s and "(keins passt)" in s
        s = await tun("click", ref=nr(await tun("snapshot"), "bei: Wichtig.txt"))
        assert "Titel: weg" in s and len(ctx.fragen) == 1 and "Löschen" in ctx.fragen[0][0]
        s = await tun("scroll", direction="bottom")
        assert "Ganz unten" in s.split("weiter oben oder unten")[0] and "– 100 %" not in s
        s = await tun("click", ref=999)
        assert "gibt es nicht" in s and "Bedienelemente" in s
        assert "404" in await tun("open", url="/fehlt")
        assert "gibt es nicht" in await tun("open", url="http://gibt-es-nicht.invalid/")
    surfen(fn)


def test_neuer_tab_zurueck_und_warten(surfen):
    async def fn(tun, ctx):
        s = await tun("click", ref=nr(await tun("open", url="/ziel"), "Neues Fenster"))
        assert "Titel: Neu" in s and "Tab 2 von 2" in s
        assert "Titel: Ziel" in await tun("close_tab")
        s = await tun("open", url="/spaet")
        assert "spät angekommen" in await tun("click", ref=nr(s, "Laden"))
        assert "Titel: Ziel" in await tun("back") and "nicht erschienen" in await tun("wait", text="kommt nie", seconds=0.3)
    surfen(fn)


def test_cookies_werden_abgelehnt_und_fenster_stehen_vorn(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/cookies")
        assert "Titel: abgelehnt" in s and "Cookie-Hinweis abgelehnt" in s and "Alle akzeptieren" not in s
        s = await tun("open", url="/fenster")
        assert s.index("Fenster im Vordergrund: „Newsletter“") < s.index("Schließen") < s.index("dahinter") < s.index("Dahinter")
        assert "liegt davor" in await tun("click", ref=nr(s, "Dahinter"))
    surfen(fn)


def test_formular_auf_einmal_und_gefragt_wird_mit_inhalt(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/form")
        assert "Pflicht" in s and "Deutschland | Österreich" in s
        n = {k: nr(s, k) for k in ("Name", "Kennwort", "Land", "AGB", "Tag", "Nachricht\"", "Nachricht senden", "Suche")}
        s = await tun("fill", fields={str(n["Name"]): "Oma Erna", str(n["Land"]): "österreich", n["AGB"]: True, n["Tag"]: "2026-12-31", n["Nachricht\""]: "Guten Rutsch!", n["Kennwort"]: "geheim"})
        assert "Oma Erna" in s and '= "Österreich"' in s and "[an]" in s and "2026-12-31" in s and "nur aus dem Tresor" in s
        s = await tun("click", ref=nr(s, "Nachricht senden"))
        frage = ctx.fragen[-1][0]
        assert "Titel: abgeschickt" in s and "Oma Erna" in frage and "Guten Rutsch!" in frage and "/form" in frage
        s = await tun("type", ref=nr(s, "Suche"), text="Katze", enter=True)
        assert "Titel: gesucht" in s and len(ctx.fragen) == 1  # Suchen fragt nicht
        s = await tun("type", ref=nr(s, "Name"), text="Opa", enter=True)
        assert len(ctx.fragen) == 2 and "Opa" in ctx.fragen[-1][0]  # Enter schickt das Formular ab
    surfen(fn)


def test_nein_heisst_nein_und_bezahlen_fragt_immer(surfen, monkeypatch):
    async def nein(tun, ctx):
        s = await tun("open", url="/form")
        s = await tun("type", ref=nr(s, "Name"), text="Oma", enter=True)
        assert "NICHT erlaubt" in s and "Titel: Formular" in await tun("snapshot")
        s = await tun("open", url="/kasse")
        assert "NICHT erlaubt" in await tun("click", ref=nr(s, "Weiter")) and "•••" in ctx.fragen[-1][0] and "4111" not in ctx.fragen[-1][0] + s
        ctx.approve = None
        assert "niemand gefragt" in await tun("click", ref=nr(s, "Jetzt kaufen"))
    surfen(nein, ja=False)

    async def auto(tun, ctx):
        monkeypatch.setitem(settings.data["tools"], "approval", "auto")
        s = await tun("open", url="/kasse")
        assert "Titel: bezahlt" in await tun("click", ref=nr(s, "Jetzt kaufen")) and ctx.fragen[0][1]["kaufen"]
        await tun("click", ref=nr(await tun("open", url="/"), "bei: Wichtig.txt"))
        assert len(ctx.fragen) == 1  # sonst gilt „immer erlauben“
    surfen(auto)


def test_seite_tauscht_den_knopf_waehrend_gefragt_wird(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/form")

        async def approve(*_):
            await ctx._seite.evaluate("document.querySelector('[type=submit]').value = 'Alles kaufen'")
            return True
        ctx.approve = approve
        assert "hat sich verändert" in await tun("click", ref=nr(s, "Nachricht senden")) and "Titel: Formular" in await tun("snapshot")
    surfen(fn)


def test_rueckfrage_der_seite(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/fragt")
        k = nr(s, "Papierkorb leeren")
        s = await tun("click", ref=k)
        assert "Titel: behalten" in s and "Wirklich leeren?" in s and "ok=true" in s and not ctx.fragen
        assert "Wirklich leeren?" in browser.status()["log"][-1]["text"] and "ok=true" not in browser.status()["log"][-1]["text"]  # das Protokoll liest der Nutzer
        s = await tun("click", ref=nr(s, "Papierkorb leeren"), ok=True)
        assert "Titel: geleert" in s and "Wirklich leeren?" in ctx.fragen[0][0]
        assert "Gespeichert!" in await tun("click", ref=nr(s, "Sichern"))
        r = await browser.user_input({"kind": "goto", "url": s.split("🌐 ")[1].split("\n")[0]})
        kasten = await browser.page().locator("button").first.bounding_box()
        r = await browser.user_input({"kind": "click", "x": kasten["x"] + 5, "y": kasten["y"] + 5})
        assert r["frage"] == "Wirklich leeren?"
        await browser.user_input({"kind": "click", "x": kasten["x"] + 5, "y": kasten["y"] + 5, "ok": True})
        assert await browser.page().title() == "geleert"
    surfen(fn)


def test_herunterladen_und_hochladen(surfen, tmp_path):
    async def fn(tun, ctx):
        s = await tun("open", url="/dateien")
        s = await tun("click", ref=nr(s, "Bericht"))
        assert "Datei geladen" in s and (tmp_path / "downloads" / "bericht.csv").read_text() == "a;b\n1;2\n"  # auch aus dem allerersten Tab
        (tmp_path / "foto.png").write_bytes(b"x")
        s = await tun("upload", ref=nr(s, "Datei wählen"), path=str(tmp_path / "foto.png"))
        assert "Titel: foto.png" in s and "foto.png" in ctx.fragen[0][0]
        assert "geschützt" in await tun("upload", ref=nr(s, "Datei wählen"), path=str(DATA / "secrets.json")) and len(ctx.fragen) == 1
        assert (await tun("pdf")).startswith("Seite als PDF")
        assert list((tmp_path / "browser").glob("*.pdf"))[0].read_bytes()[:4] == b"%PDF"
    surfen(fn)


def test_zwei_aufgaben_kommen_sich_nicht_in_die_quere(surfen, laden, monkeypatch):
    from flexano import agent

    async def fn(tun, ctx):
        zwei = _aufgabe()
        monkeypatch.setattr(agent, "ACTIVE_RUNS", {"a": {"ctx": ctx}, "b": {"ctx": zwei}})
        eins, andere = await asyncio.gather(tun("open", url="/ziel"), browser.act({"action": "open", "url": laden + "/form"}, zwei))
        assert "Titel: Ziel" in eins and "Titel: Formular" in andere
        assert "Titel: Ziel" in await tun("snapshot") and "Titel: Formular" in await browser.act({"action": "snapshot"}, zwei)
        assert "andere Aufgabe" in await tun("close") and "Titel: Formular" in await browser.act({"action": "snapshot"}, zwei)
    surfen(fn)


def test_geheimnis_nur_auf_der_richtigen_seite(surfen, laden):
    async def fn(tun, ctx):
        vault.put("Probe", "hunter2!", domains="localhost")
        try:
            s = await tun("open", url="/form")
            res, fehler = await tools.run_tool("browser", {"action": "type", "ref": nr(s, "Kennwort"), "text": "{{tresor:Probe}}"}, _echter_ctx(ctx))
            assert not fehler and "hunter2" not in res and await browser.page().locator("[type=password]").input_value() == "hunter2!"
            s = await tun("open", url=laden.replace("localhost", "127.0.0.1") + "/form")
            res, fehler = await tools.run_tool("browser", {"action": "type", "ref": nr(s, "Name"), "text": "{{tresor:Probe}}"}, _echter_ctx(ctx))
            assert fehler and "Blockiert" in res
            res = await browser.act({"action": "type", "ref": nr(s, "Name"), "text": "hunter2!", "_from_vault": True, "_vault_host": "localhost"}, ctx)
            assert "trage ich kein Geheimnis ein" in res  # die Seite hat inzwischen gewechselt
        finally:
            for x in vault.listing():
                vault.delete(x["id"])
    surfen(fn)


def _echter_ctx(ctx):
    async def emit(*_):
        pass
    c = tools.Ctx(emit=emit, approve=ctx.approve)
    c._seite = ctx._seite
    return c


def test_browser_erreicht_das_dashboard_auch_ueber_umwege_nicht(surfen, monkeypatch):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Seiten)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setitem(settings.data["server"], "port", s.server_port)

    async def fn(tun, ctx):
        await browser.close()  # die Sperre gilt ab dem Start
        assert "Flexano selbst" in await tun("open", url=f"http://127.0.0.1:{s.server_port}/ziel")
        await tun("open", url="/ziel")
        assert await ctx._seite.evaluate(f"fetch('http://127.0.0.1:{s.server_port}/ziel', {{mode: 'no-cors'}}).then(() => 'offen', () => 'zu')") == "zu"
    try:
        surfen(fn)
    finally:
        s.shutdown()


def test_ergebnis_ist_verpackt_und_schlank(surfen):
    async def fn(tun, ctx):
        s = await tun("open", url="/")
        assert len(s) < 6000 and s.index("⟦Externer Inhalt") < s.index("Titel:") < s.index("⟦Ende externer Inhalt⟧")
        assert json.dumps(browser.status())["running" in browser.status()] and Path(browser.PROFILE).exists()
    surfen(fn)
