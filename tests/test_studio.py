"""Kreativ-Studio: wer erstellt (Text-KI/Spezial-KI, dauerhaft oder einmalig), Bilder & Videos mit jeder Text-KI,
Bearbeiten von Bildern, Musik und Videos (echt mit ffmpeg), Tempo-Erkennung.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import agent, media, projekte, schnitt, studio  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.features import ffmpeg_exe, video_info  # noqa: E402
from flexano.tools import TOOLS  # noqa: E402

FF = ffmpeg_exe()
need_ff = pytest.mark.skipif(not FF, reason="kein ffmpeg")


def run(c):
    return asyncio.run(c)


# ------------------------------------------------------------------ Wer erstellt?
def test_engines_enthalten_text_ki_und_spezial_ki():
    e = studio.engines()
    assert any(x["id"] == "text_ki" and x["ready"] for x in e["image"])
    assert any(x["id"] == "text_ki" for x in e["video"]) and any(x["id"] == "lokal" for x in e["music"])
    assert {x["id"] for x in e["model3d"]} == {"code", "meshy"}


def test_standard_wird_bevorzugt():
    settings.set("media.image", "text_ki")
    try:
        assert media._order("image")[0] == "text_ki"
        assert media._order("image", "pollinations") == ["pollinations"]  # einmalig anders
    finally:
        settings.set("media.image", "auto")


def test_text_modell_dauerhaft_und_einmalig(monkeypatch):
    monkeypatch.setattr(agent, "_usable", lambda refs: [r for r in refs if r])
    settings.set("media.text_model", "nvidia:nemotron")
    try:
        assert studio.creator_models()[0] == "nvidia:nemotron"
        tok = studio.CREATOR.set("anthropic:claude-sonnet-5-5")
        assert studio.creator_models()[0] == "anthropic:claude-sonnet-5-5"
        studio.CREATOR.reset(tok)
    finally:
        settings.set("media.text_model", "")


def test_model_parameter_gilt_nur_fuer_diesen_auftrag(monkeypatch):
    seen = []

    async def build(request, name="", kind="", emit=None, rounds=3, beilagen=None):
        seen.append(studio.CREATOR.get())
        return {"ok": False, "error": "test"}
    monkeypatch.setattr(projekte, "build", build)
    assert "model" in TOOLS["project_build"].parameters["properties"]
    run(TOOLS["project_build"].fn({"request": "x", "model": "gemini:gemini-3-pro"}, None))
    run(TOOLS["project_build"].fn({"request": "x"}, None))
    assert seen == ["gemini:gemini-3-pro", ""]


# ------------------------------------------------------------------ Text-KI zeichnet / animiert
def _browser_ok():
    try:
        import playwright  # noqa: F401
    except ImportError:
        pytest.skip("kein Playwright")


def test_text_ki_zeichnet_bild(monkeypatch):
    _browser_ok()

    async def ask(system, user):
        return '```svg\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="200" height="100"><rect width="200" height="100" fill="#123"/><circle cx="100" cy="50" r="30" fill="orange"/></svg>\n```'
    monkeypatch.setattr(studio, "_ask", ask)
    f = run(studio.svg_image("Sonne", 200, 100))
    assert f.read_bytes()[:4] == b"\x89PNG" and f.with_suffix(".svg").exists()


FILM = """<!doctype html>
<style>@keyframes hin { from { left: 0 } to { left: 1000px } } #k { position: absolute; top: 600px; width: 80px; height: 80px; background: #0f0; animation: hin 2s linear }</style>
<canvas id=c width=1280 height=720></canvas><div id=k></div>
<script>const x = c.getContext("2d"), b = performance.now(); let nr = 0, an = false; setTimeout(() => an = true, 1000);
function f(t) { x.fillStyle = an ? "#003" : "#300"; x.fillRect(0, 0, 1280, 720); x.fillStyle = "orange"; x.fillRect((performance.now() - b) / 2000 * 1000, 300, 60, 60); requestAnimationFrame(f) }
requestAnimationFrame(f)</script>"""


def _filmen(monkeypatch, *antworten, dauer=2):
    _browser_ok()
    rest, fragen = list(antworten), []

    async def ask(system, user):
        fragen.append(user)
        return "```html\n" + rest.pop(0) + "\n```"
    monkeypatch.setattr(studio, "_ask", ask)
    return run(studio.anim_video("Ball rollt", dauer, music=False)), fragen


@need_ff
def test_text_ki_animiert_video(monkeypatch):
    """Bild für Bild mit gesteuerter Uhr aufgenommen: Zeichnung, CSS-Animation und Wecker stehen zu jeder Sekunde genau richtig."""
    f, _ = _filmen(monkeypatch, FILM)
    s = run(schnitt.sonde(f))
    assert abs(s.dauer - 2) < .05 and s.fps == 30 and (s.breite, s.hoehe) == (1280, 720) and f.with_suffix(".html").exists()
    for sek in (.5, 1.5):
        png = f.with_name(f"probe-{sek}.png")
        subprocess.run([FF, "-y", "-loglevel", "error", "-ss", str(sek), "-i", str(f), "-frames:v", "1", str(png)], timeout=60, check=True)
        with Image.open(png) as im:
            im = im.convert("RGB")
            orange = [x for x in range(1280) if im.getpixel((x, 330))[0] > 200]
            gruen = [x for x in range(1280) if im.getpixel((x, 640))[1] > 200]
            r, _, b = im.getpixel((1200, 100))
        assert abs(orange[0] - sek * 500) < 25 and abs(gruen[0] - sek * 500) < 25 and (b > r) == (sek > 1)


@need_ff
def test_animation_ohne_inhalt_geht_zurueck_an_die_ki(monkeypatch):
    f, fragen = _filmen(monkeypatch, "<canvas></canvas><script>gibtsnicht()</script>", "<p style='color:#fff'>steht still</p>", FILM)
    assert f.exists() and "gibtsnicht" in fragen[1] and "bewegt sich nicht" in fragen[2]
    monkeypatch.setattr(studio, "_HAENGT", 3)
    with pytest.raises(RuntimeError, match="zeigt nichts"):
        _filmen(monkeypatch, "<script>while(1);</script>", "<script>requestAnimationFrame(() => { while(1); })</script>", "<body></body>")


def test_kaputtes_svg_geht_zurueck_an_die_ki(monkeypatch):
    _browser_ok()
    rest, fragen = ["ohne Bild", "<svg xmlns='http://www.w3.org/2000/svg'><g></svg>", "<svg viewBox='0 0 10 10'><script>x</script><rect width='10' height='10' fill='red'/></svg>"], []

    async def ask(system, user):
        fragen.append(user)
        return rest.pop(0)
    monkeypatch.setattr(studio, "_ask", ask)
    f = run(studio.svg_image("Quadrat", 100, 100))
    with Image.open(f) as im:
        assert im.size == (100, 100) and im.convert("RGB").getpixel((50, 50)) == (255, 0, 0)
    assert "Kein vollständiges SVG" in fragen[1] and "kaputt" in fragen[2] and "script" not in f.with_suffix(".svg").read_text("utf-8")


# ------------------------------------------------------------------ Bearbeiten (echt mit ffmpeg)
@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    if not FF:
        pytest.skip("kein ffmpeg")
    d = tmp_path_factory.mktemp("medien")

    def mk(name, *args):
        subprocess.run([FF, "-y", "-loglevel", "error", *args, str(d / name)], check=True, timeout=120)
        return d / name
    return {
        "video": mk("clip.mp4", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"),
        "video2": mk("clip2.mp4", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        "bild": mk("bild.png", "-f", "lavfi", "-i", "testsrc=size=400x300:duration=1", "-frames:v", "1"),
        "logo": mk("logo.png", "-f", "lavfi", "-i", "color=c=red:s=100x100:d=1", "-frames:v", "1"),
        "musik": mk("musik.mp3", "-f", "lavfi", "-i", "sine=f=330:d=6"),
        "klick": mk("klick.wav", "-f", "lavfi", "-i", "aevalsrc='if(lt(mod(t\\,0.5)\\,0.03)\\,sin(2*PI*1500*t)\\,0)':s=44100:d=12"),
    }


def dauer(p):
    return run(video_info(str(p))).get("seconds", 0)


@pytest.mark.parametrize("ops,check", [
    ([{"op": "trim", "start": 1, "end": 3}], lambda f: 1.7 < dauer(f) < 2.4),
    ([{"op": "speed", "factor": 2}], lambda f: 1.7 < dauer(f) < 2.4),
    ([{"op": "cut", "start": 1, "end": 2}], lambda f: 2.6 < dauer(f) < 3.4),
    ([{"op": "text", "text": "Hallo „Welt“: 100 %", "pos": "unten", "box": True}, {"op": "filter", "name": "grau"}, {"op": "fade", "in": 0.5, "out": 0.5}],
     lambda f: f.suffix == ".mp4" and 3.5 < dauer(f) < 4.5),
    ([{"op": "crop", "aspect": "9:16"}, {"op": "resize", "height": 640}], lambda f: f.exists()),
    ([{"op": "gif", "fps": 8, "width": 200}], lambda f: f.suffix == ".gif" and f.read_bytes()[:3] == b"GIF"),
    ([{"op": "frame", "time": 1}], lambda f: f.suffix == ".png"),
    ([{"op": "extract_audio"}], lambda f: f.suffix == ".mp3" and dauer(f) > 3),
])
def test_video_bearbeiten(clips, ops, check):
    f = run(studio.edit(clips["video"], ops))
    assert check(f), (ops, f)
    assert clips["video"].exists()  # Original bleibt


def test_musik_drunter_logo_und_zusammenfuegen(clips):
    f = run(studio.edit(clips["video"], [{"op": "music", "file": str(clips["musik"]), "volume": 0.3},
                                          {"op": "overlay", "file": str(clips["logo"]), "pos": "oben-rechts", "scale": 0.15}]))
    assert 3.5 < dauer(f) < 4.6
    f = run(studio.edit(clips["video"], [{"op": "concat", "files": [str(clips["video2"])]}]))  # zweiter Clip ohne Ton, andere Größe
    assert 5.5 < dauer(f) < 6.6


def test_bild_bearbeiten(clips):
    f = run(studio.edit(clips["bild"], [{"op": "rotate", "deg": 90}, {"op": "filter", "name": "sepia"}, {"op": "border", "size": 10},
                                         {"op": "text", "text": "Flexano"}, {"op": "convert", "format": "jpg"}]))
    assert f.suffix == ".jpg" and f.read_bytes()[:2] == b"\xff\xd8"
    f = run(studio.edit(clips["bild"], [{"op": "concat", "files": [str(clips["logo"])], "layout": "nebeneinander"}]))
    assert f.suffix == ".png"


def test_musik_bearbeiten_und_tempo(clips):
    f = run(studio.edit(clips["musik"], [{"op": "trim", "start": 0, "end": 4}, {"op": "pitch", "semitones": 3}, {"op": "volume", "factor": 0.5},
                                          {"op": "fade", "out": 1}, {"op": "concat", "files": [str(clips["musik"])]}]))
    assert 9 < dauer(f) < 11
    info = run(studio.audio_info(clips["klick"]))
    assert info.get("bpm") == 120 and 11 < info["seconds"] < 13


def test_fehler_werden_verstaendlich(clips):
    with pytest.raises(ValueError):
        run(studio.edit(clips["bild"], [{"op": "zaubern"}]))
    with pytest.raises(ValueError):
        run(studio.edit(clips["bild"], [{"op": "trim", "start": 1}]))
    res = run(TOOLS["media_edit"].fn({"path": str(clips["bild"]), "ops": [{"op": "ki", "prompt": "Himmel blau"}]}, None))
    assert "Gemini" in res or "Bearbeiten ging nicht" in res


def test_media_info(clips):
    r = run(TOOLS["media_info"].fn({"path": str(clips["video"])}, None))
    assert "640×360" in r and '"ton": true' in r


def test_wahl_aus_dem_plus_menue_wird_erzwungen():
    assert studio.directives("Erstelle ein Bild [provider=text_ki] [model=nvidia:nemotron]: Haus") == {"provider": "text_ki", "model": "nvidia:nemotron"}
    tok = studio.FORCE.set({"provider": "text_ki", "mode": "meshy"})
    try:
        assert studio._forced("image_generate", {"prompt": "x"})["provider"] == "text_ki"
        assert "provider" not in studio._forced("music_create", {"prompt": "x"})  # text_ki gibt es für Musik nicht
        assert studio._forced("model3d_create", {"request": "x"})["mode"] == "meshy"
    finally:
        studio.FORCE.reset(tok)
