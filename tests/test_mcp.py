"""Apps über MCP: lokale Programme starten, abstürzen lassen, neu starten – und nichts übrig lassen."""
import asyncio
import base64
import os
import sys
import tempfile
import textwrap
import time

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import mcp  # noqa: E402

APP = textwrap.dedent('''
    import json, os, subprocess, sys, time
    def out(m): print(json.dumps(m), flush=True)
    print("Hallo, ich plaudere auf der Standardausgabe", flush=True)
    child = subprocess.Popen(["sleep", "300"]) if "--kind" in sys.argv else None
    pong = []
    for line in sys.stdin:
        m = json.loads(line)
        i, name = m.get("id"), m.get("method")
        if name is None:
            pong.append(m)
            continue
        if name == "initialize":
            if "--kaputt" in sys.argv:
                print("Traceback ...\\nValueError: Der API-Key fehlt", file=sys.stderr, flush=True)
                sys.exit(1)
            out({"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": "2025-03-26", "capabilities": {}}})
        elif name == "tools/list":
            cur = (m.get("params") or {}).get("cursor")
            t = lambda n: {"name": n, "inputSchema": {"type": "object", "properties": {}}}
            out({"jsonrpc": "2.0", "id": i, "result": {"tools": [t("zweite.seite")]} if cur else {"tools": [t("echo"), t("absturz")], "nextCursor": "2"}})
        elif name == "tools/call":
            p = m["params"]
            if p["name"] == "absturz":
                print("RuntimeError: Speicher voll", file=sys.stderr, flush=True)
                os._exit(3)
            if p["name"] == "langsam":
                time.sleep(3)
            if p["name"] == "ping":   # eigene Frage mit derselben Nummer, bevor die Antwort kommt
                out({"jsonrpc": "2.0", "id": i, "method": "ping"})
                m2 = json.loads(sys.stdin.readline())
                out({"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": json.dumps(m2)}]}})
                continue
            if p["name"] == "fehler":
                out({"jsonrpc": "2.0", "id": i, "result": {"isError": True, "content": [{"type": "text", "text": "Lampe nicht gefunden"}]}})
                continue
            if p["name"] == "kind":
                out({"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": str(child.pid)}]}})
                continue
            out({"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": json.dumps(p["arguments"])}]}})
''')


@pytest.fixture
def app(tmp_path):
    f = tmp_path / "app.py"
    f.write_text(APP, "utf-8")
    return lambda *args: mcp.Server({"name": "probe", "command": sys.executable, "args": [str(f), *args]})


def text(res):
    return res["content"][0]["text"]


def test_werkzeuge_seitenweise_und_aufruf(app):
    async def go():
        s = app()
        await s.start()
        assert [t["name"] for t in s.tools] == ["echo", "absturz", "zweite.seite"] and s.version == "2025-03-26"
        assert text(await s.call("tools/call", {"name": "echo", "arguments": {"a": 1}})) == '{"a": 1}'
        assert '"result": {}' in text(await s.call("tools/call", {"name": "ping", "arguments": {}}))  # die App darf auch uns fragen
        await s.stop()
        assert not s.alive
    asyncio.run(go())


def test_absturz_sagt_warum_und_startet_neu(app):
    async def go():
        s = app()
        await s.start()
        t = time.monotonic()
        with pytest.raises(RuntimeError, match="Speicher voll"):
            await s.call("tools/call", {"name": "absturz", "arguments": {}})
        assert time.monotonic() - t < 5  # nicht erst nach zwei Minuten
        assert text(await s.call("tools/call", {"name": "echo", "arguments": {"b": 2}})) == '{"b": 2}'
        await s.stop()
    asyncio.run(go())


def test_startfehler_ist_verstaendlich(app):
    async def go():
        with pytest.raises(RuntimeError, match="Der API-Key fehlt"):
            await app("--kaputt").start()
    asyncio.run(go())


def test_keine_antwort_blockiert_nicht(app):
    async def go():
        s = app()
        await s.start()
        with pytest.raises(RuntimeError, match="keine Antwort"):
            await s.call("tools/call", {"name": "langsam", "arguments": {}}, timeout=0.3)
        assert not s._pending
        await s.stop()
    asyncio.run(go())


@pytest.mark.skipif(sys.platform == "win32", reason="Linux/macOS")
def test_stopp_beendet_auch_kinder(app):
    async def go():
        s = app("--kind")
        await s.start()
        pid = int(text(await s.call("tools/call", {"name": "kind", "arguments": {}})))
        await s.stop()
        await asyncio.sleep(0.2)
        import psutil
        try:
            assert psutil.Process(pid).status() == "zombie"
        except psutil.NoSuchProcess:
            pass  # so soll es sein
    asyncio.run(go())


def test_ergebnisse_fuer_die_ki(app, monkeypatch):
    shown = []

    class Ctx:
        async def emit(self, ev):
            shown.append(ev)

    class Fake:
        name, conf, kind = "lampen", {"name": "lampen", "title": "Lampen"}, "stdio"
        res = {}

        async def call(self, *a, **k):
            return self.res
    f = Fake()
    f.res = {"isError": True, "content": [{"type": "text", "text": "Lampe nicht gefunden"}]}
    with pytest.raises(RuntimeError, match="Lampe nicht gefunden"):
        asyncio.run(mcp._use(f, "x", {}, Ctx()))
    f.res = {"structuredContent": {"an": True}, "content": []}
    assert '"an": true' in asyncio.run(mcp._use(f, "x", {}, Ctx()))
    f.res = {"content": [{"type": "resource", "resource": {"uri": "a://b", "text": "Inhalt"}}, {"type": "image", "mimeType": "image/png", "data": base64.b64encode(b"bild").decode()}]}
    out = asyncio.run(mcp._use(f, "x", {}, Ctx()))
    assert "Inhalt" in out and shown[0]["type"] == "image" and open(shown[0]["path"], "rb").read() == b"bild"


def test_namen_bleiben_gueltig_und_eindeutig():
    a, b = mcp.full_name("s" * 40, "werkzeug_mit_langem_namen_eins"), mcp.full_name("s" * 40, "werkzeug_mit_langem_namen_zwei")
    assert a != b and len(a) == len(b) == 64
    assert mcp.full_name("lampen", "licht an/aus") == "mcp__lampen__licht_an_aus" and mcp.full_name("files", "read_file") == "mcp__files__read_file"
