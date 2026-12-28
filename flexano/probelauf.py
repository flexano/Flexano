"""Selbst Gebautes in einem unsichtbaren Browser öffnen: Zeichnungen, Animationen, 3D-Baupläne und Projekte.

Was eine KI geschrieben hat, läuft hier abgeschottet: Ein kleiner Webserver liefert nur die genannten Ordner aus, Flexano selbst
ist nicht erreichbar, und ohne `internet=True` auch sonst nichts. Das gilt auch für neue Fenster, Rahmen und WebSockets der Seite.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import schutz
from .i18n import t as _t


class KeinBrowser(RuntimeError):
    """Auf diesem PC lässt sich kein Browser unsichtbar starten."""


class _Server(ThreadingHTTPServer):
    daemon_threads = True


def _liefere(wege: dict[str, Path], kopf: dict[str, str], html):
    """wege: Anfang der Adresse → Ordner oder einzelne Datei. Der längste passende Anfang gilt.
    kopf: zusätzliche Kopfzeilen. html(text) → text: Webseiten vor dem Ausliefern ergänzen."""
    wege = {k: Path(v).resolve() for k, v in sorted(wege.items(), key=lambda x: -len(x[0]))}

    class Ausgabe(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def translate_path(self, path):
            pfad = unquote(urlsplit(path).path)
            for anfang, ziel in wege.items():
                if pfad == anfang and ziel.is_file():
                    return str(ziel)
                if pfad.startswith(anfang) and ziel.is_dir():
                    f = (ziel / pfad[len(anfang):].lstrip("/")).resolve()
                    if f == ziel or ziel in f.parents:
                        return str(f) + ("/" if pfad.endswith("/") and f.is_dir() else "")
            return str(Path(__file__).parent / "gibt-es-nicht")

        def list_directory(self, path):
            self.send_error(404)

        def end_headers(self):
            for k, v in kopf.items():
                self.send_header(k, v)
            super().end_headers()

        def _fertig(self, daten: bytes, art: str):
            self.send_response(200)
            self.send_header("Content-Type", art)
            self.send_header("Content-Length", str(len(daten)))
            self.end_headers()
            self.wfile.write(daten)

        def do_GET(self):
            pfad = Path(self.translate_path(self.path))
            if urlsplit(self.path).path.endswith("/_speicher"):  # noch nichts gespeichert
                self._fertig(b"{}", "application/json")
            elif html and pfad.suffix.lower() in (".html", ".htm") and pfad.is_file():
                self._fertig(html(pfad.read_text("utf-8", "replace")).encode(), "text/html; charset=utf-8")
            else:
                super().do_GET()

        def guess_type(self, path):
            return "text/javascript" if str(path).endswith((".js", ".mjs")) else super().guess_type(path)  # Windows kennt .js oft nicht

        def do_POST(self):  # Spielstände speichern: im Probelauf einfach annehmen
            self.send_response(204)
            self.end_headers()
    return Ausgabe


class Buehne:
    """Ein offener unsichtbarer Browser samt Webserver. `adresse` endet mit „/“."""

    def __init__(self, browser, adresse: str, internet: bool):
        self.browser, self.adresse, self.internet = browser, adresse, internet

    async def seite(self, breite: int = 1280, hoehe: int = 720, skript: str = ""):
        """Neue leere Seite. skript läuft darin vor allem anderen."""
        ctx = await self.browser.new_context(viewport={"width": breite, "height": hoehe}, service_workers="block")
        await ctx.route("**/*", self._waechter)
        await ctx.route_web_socket("**/*", self._leitung)
        if skript:
            await ctx.add_init_script(skript)
        return await ctx.new_page()

    def _darf(self, url: str) -> bool:
        if url.startswith((self.adresse, "data:", "blob:", "about:")):
            return True
        return self.internet and not schutz.own_address(url)

    async def _waechter(self, route):
        await (route.continue_() if self._darf(route.request.url) else route.abort())

    async def _leitung(self, ws):
        if self._darf(ws.url.replace("ws", "http", 1)):
            ws.connect_to_server()
        else:
            await ws.close()


async def _starte(pw, argumente: list[str]):
    from .browser import find_browser
    fehler = None
    exe = find_browser()
    for programm in (exe, None) if exe else (None,):  # zur Not das Chromium, das Flexano selbst geladen hat
        try:
            return await pw.chromium.launch(headless=True, args=argumente, **({"executable_path": programm} if programm else {}))
        except Exception as e:
            fehler = fehler or e
    raise KeinBrowser(_t("Der unsichtbare Browser startet nicht: {e}", e=str(fehler).strip().splitlines()[0][:200])) from fehler


@contextlib.asynccontextmanager
async def offen(wege: dict[str, Path] | Path, *, internet: bool = False, webgl: bool = False, kopf: dict[str, str] | None = None, html=None):
    """`async with probelauf.offen(ordner) as buehne:` – danach ist alles wieder zu, auch bei Fehlern. kopf, html: siehe _liefere.
    webgl: 3D immer vom Prozessor rechnen lassen (gleiches Ergebnis auf jedem PC). Für 2D ist es ohne deutlich schneller."""
    try:
        from playwright.async_api import async_playwright
    except Exception as e:
        raise KeinBrowser(_t("Dafür braucht Flexano einen Browser (Playwright fehlt).")) from e
    srv = _Server(("127.0.0.1", 0), _liefere(wege if isinstance(wege, dict) else {"/": Path(wege)}, kopf or {}, html))
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    zu = ", ".join(f"MAP *:{port} ~NOTFOUND" for port in sorted(schutz.own_ports()))
    argumente = ["--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required", "--mute-audio", f"--host-resolver-rules={zu}",
                 *(["--use-angle=swiftshader", "--ignore-gpu-blocklist"] if webgl else [])]
    try:
        async with async_playwright() as pw:
            b = await _starte(pw, argumente)
            try:
                yield Buehne(b, f"http://127.0.0.1:{srv.server_address[1]}/", internet)
            finally:
                await b.close()
    finally:
        await asyncio.to_thread(srv.shutdown)
        srv.server_close()
