"""Websuche und Seitenleser: Reihenfolge der Dienste, Pausen, Unpassendes erkennen, gesperrte Adressen."""
import asyncio
import json
import os
import tempfile

import httpx
import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import providers, suche  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.tools import TOOLS  # noqa: E402

BING = '<li class="b_algo"><h2><a href="{u}">{t}</a></h2><p>{s}</p></li>'


@pytest.fixture
def netz(monkeypatch):
    """Ein kleines Internet: answers[host] = Funktion(request) → Antwort. calls merkt sich, wer gefragt wurde."""
    calls, answers = [], {}

    def handler(req):
        calls.append(req.url.host)
        fn = answers.get(req.url.host)
        return fn(req) if fn else httpx.Response(503, text="aus")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    monkeypatch.setattr(providers, "http", lambda: client)
    suche.PAUSED.clear()
    suche._CACHE.clear()
    suche._PAGES.clear()

    async def mcp(name, tool, args):
        calls.append(name)
        fn = answers.get(name)
        if not fn:
            raise RuntimeError("aus")
        return fn(args)
    monkeypatch.setattr(suche, "_mcp_call", mcp)
    yield calls, answers
    suche.PAUSED.clear()


def such(q, **kw):
    return asyncio.run(suche.search(q, **kw))


def you(args):
    return {"text": "", "data": {"results": {"web": [
        {"title": "Pizzeria <b>Roma</b> Freiburg", "url": "https://roma.example/", "description": "Beste Pizza", "snippets": ["Beste Pizza", "Offen bis 23 Uhr"], "page_age": "2026-12-20T10:00:00"},
        {"title": "Doppelt", "url": "https://roma.example/#karte", "description": "x"}, {"title": "Mist", "url": "javascript:alert(1)", "description": "x"}]}}}


def test_gratis_dienst_zuerst(netz):
    calls, answers = netz
    answers["you"] = you
    hits, name, _ = such("beste Pizzeria Freiburg")
    assert name == "You.com" and [h.url for h in hits] == ["https://roma.example/"] and hits[0].title == "Pizzeria Roma Freiburg"
    assert hits[0].text == "Beste Pizza … Offen bis 23 Uhr" and "20.12.2026" in suche.as_text(hits)
    such("beste pizzeria  freiburg")
    assert calls == ["you"]  # gleiche Frage → nicht noch einmal gesucht


def test_limit_heisst_pause_und_naechster(netz):
    calls, answers = netz

    def voll(args):
        raise suche.Pause("Gratis-Limit erreicht", 3600)
    answers["you"] = voll
    answers["exa"] = lambda a: {"text": "Title: Roma Freiburg\nURL: https://r.example\nPublished: 2026-12-01T00:00:00Z\nAuthor: N/A\nHighlights:\n# Roma\n\nPizzeria [Link](https://x) in Freiburg\n\n---\n\nTitle: Zwei\nURL: https://z.example\nPublished: N/A\nAuthor: N/A\nHighlights:\nzwei", "data": None}
    hits, name, _ = such("Pizzeria Freiburg")
    assert name == "Exa" and hits[0].date == "2026-12-01" and hits[0].text == "Roma Pizzeria Link in Freiburg" and len(hits) == 2
    such("andere Frage Freiburg")
    assert calls == ["you", "exa", "exa"]  # You.com wird jetzt ausgelassen


def test_unpassende_treffer_werden_verworfen(netz):
    calls, answers = netz
    answers["www.bing.com"] = lambda r: httpx.Response(200, text="".join(BING.format(u=f"https://s{i}.example", t="Beste Schule", s="Schulranking") for i in range(5)))
    answers["html.duckduckgo.com"] = lambda r: httpx.Response(202, text="<title>DuckDuckGo</title> bots use DuckDuckGo too")
    answers["de.wikipedia.org"] = lambda r: httpx.Response(200, json={"query": {"search": [{"title": "Pizza", "snippet": "Pizza ist <span>rund</span>"}]}})
    hits, name, errors = such("beste Pizzeria Freiburg")
    assert name == "Wikipedia" and hits[0].url.endswith("/wiki/Pizza") and hits[0].text == "Pizza ist rund"
    assert any("passen nicht" in e for e in errors) and any("sperrt automatische Anfragen" in e for e in errors)
    assert "ddg" in suche.PAUSED and "bing" not in suche.PAUSED


def test_eigener_key_zuerst_und_abgelehnter_key(netz):
    calls, answers = netz
    answers["you"] = you
    settings.set("tools.web_search_engine", "brave")
    settings.set_secret("brave_api_key", "test-brave")
    try:
        answers["api.search.brave.com"] = lambda r: httpx.Response(200, json={"web": {"results": [{"title": "B", "url": "https://b.example", "description": "Freiburg Pizzeria"}]}})
        assert such("Pizzeria Freiburg")[1] == "Brave" and "you" not in calls
        answers["api.search.brave.com"] = lambda r: httpx.Response(401)
        hits, name, errors = such("Pizzeria Freiburg Mitte")
        assert name == "You.com" and any("Key abgelehnt" in e for e in errors)
    finally:
        settings.set("tools.web_search_engine", "gratis")
        settings.set_secret("brave_api_key", "")


def test_nichts_gefunden_sagt_warum(netz):
    out = asyncio.run(TOOLS["web_search"].fn({"query": "xyz"}, None))
    assert out.startswith("Keine Ergebnisse.") and "Wikipedia" in out


def hol(url, **kw):
    return asyncio.run(TOOLS["web_fetch"].fn({"url": url, **kw}, None))


def test_seite_lesen_mit_teilen_links_und_stichwort(netz):
    _, answers = netz
    text = "".join(f"<p>Absatz {i} über Gärten und Bäume.</p>" for i in range(400))
    answers["g.example"] = lambda r: httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                                                    text=f"<title>Garten</title><body>{text}<p>Der Apfelbaum blüht im Mai.</p><a href='/mehr'>Mehr lesen</a></body>")
    out = hol("g.example", max_chars=2000)
    assert "# Garten" in out and "Absatz 0" in out and "weiter mit page=2" in out and "DATEN" in out
    assert "Absatz 0 " not in hol("https://g.example", max_chars=2000, page="2")
    found = hol("https://g.example", find="apfelbaum")
    assert "blüht im Mai" in found and "Absatz 10 " not in found
    assert "kommt auf der Seite nicht vor" in hol("https://g.example", find="Rakete")
    assert "- Mehr lesen: https://g.example/mehr" in hol("https://g.example", links=True)


def test_eigene_schnittstelle_auch_ueber_umwege_gesperrt(netz):
    calls, answers = netz
    port = settings.get("server.port") or 8765
    answers["umweg.example"] = lambda r: httpx.Response(302, headers={"location": f"http://127.0.0.1:{port}/api/settings"})
    assert hol("https://umweg.example/").startswith("Blockiert") and "127.0.0.1" not in calls
    for u in (f"http://localhost:{port}/api", f"http://127.1:{port}/", f"http://[::1]:{port}/", f"http://0.0.0.0:{port}", f"localhost:{port}/api"):
        assert hol(u).startswith("Blockiert"), u
    answers["datei.example"] = lambda r: httpx.Response(302, headers={"location": "file:///etc/passwd"})
    assert hol("https://datei.example").startswith("Blockiert") and "keine Webadresse" in hol("file:///etc/passwd")


def test_dokumente_json_und_fehlerseiten(netz):
    _, answers = netz
    answers["d.example"] = lambda r: httpx.Response(200, headers={"content-type": "application/json"}, content=json.dumps({"a": "ä"}).encode())
    assert '"a": "ä"' in hol("https://d.example/x")
    answers["w.example"] = lambda r: httpx.Response(404, headers={"content-type": "text/html"}, text="<title>Weg</title><p>Seite nicht gefunden</p>")
    assert "HTTP 404" in hol("https://w.example")
    answers["b.example"] = lambda r: httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG....")
    assert "kein Text" in hol("https://b.example/x.png")
    answers["s.example"] = lambda r: httpx.Response(200, headers={"content-type": "text/html"}, text="<div id=app></div><script>1</script>")
    assert "Browser" in hol("https://s.example")
