"""Schnittplatz mit echtem ffmpeg: Jeder Schritt wird gerechnet und das Ergebnis nachgemessen."""
import asyncio
import subprocess

import pytest
from PIL import Image

from flexano import schnitt
from flexano.features import ffmpeg_exe

pytestmark = pytest.mark.skipif(not ffmpeg_exe(), reason="ffmpeg fehlt")


def run(c):
    return asyncio.run(c)


def ff(*a):
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", *map(str, a)], check=True, timeout=60)


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    d = tmp_path_factory.mktemp("schnitt")
    # Video: 2 s rot, dann 2 s blau, mit Ton. Daran sieht man, welche Stelle übrig bleibt.
    ff("-f", "lavfi", "-i", "color=red:s=320x180:r=25:d=2", "-f", "lavfi", "-i", "color=blue:s=320x180:r=25:d=2", "-f", "lavfi", "-i", "sine=440:d=4", "-filter_complex", "[0][1]concat[v]",
       "-map", "[v]", "-map", "2:a", "-pix_fmt", "yuv420p", "-c:a", "aac", d / "film.mp4")
    ff("-f", "lavfi", "-i", "color=green:s=200x200:r=30:d=2", "-pix_fmt", "yuv420p", d / "stumm.mp4")
    ff("-f", "lavfi", "-i", "sine=330:d=3", d / "lied.mp3")
    ff("-f", "lavfi", "-i", "sine=660:d=5", "-ac", "2", d / "ton.wav")
    ff("-display_rotation", "90", "-i", d / "film.mp4", "-c", "copy", d / "handy.mp4")
    bild = Image.new("RGBA", (100, 60), (255, 0, 0, 255))
    bild.paste((0, 0, 0, 0), (0, 0, 50, 60))  # linke Hälfte durchsichtig
    bild.save(d / "logo.png")
    foto = Image.new("RGB", (400, 200), "white")
    foto.paste("black", (0, 0, 100, 200))
    exif = Image.Exif()
    exif[0x0112] = 6  # Handyfoto: gehört um 90° gedreht
    foto.save(d / "foto.jpg", exif=exif)
    bilder = [Image.new("RGB", (80, 40), c) for c in ("red", "lime", "blue", "white")]
    bilder[0].save(d / "bunt.gif", save_all=True, append_images=bilder[1:], duration=250, loop=0)
    return d


def mach(d, datei, *ops, ordner=None):
    ziel = ordner or d / f"aus{len(list(d.iterdir()))}"
    ziel.mkdir(exist_ok=True)
    f = run(schnitt.bearbeiten(d / datei, list(ops), ziel))
    return f, run(schnitt.sonde(f))


def bild_bei(f, sek, px=(.5, .5)):
    p = f.with_suffix(".probe.png")
    ff("-ss", sek, "-i", f, "-frames:v", "1", p)
    with Image.open(p) as im:
        return im.convert("RGB").getpixel((int(im.width * px[0]), int(im.height * px[1])))


def punkte(im, art="RGB"):
    roh, n = im.convert(art).tobytes(), len(art)
    return [tuple(roh[i:i + n]) for i in range(0, len(roh), n)]


def ungefaehr(a, b, wie=40):
    return all(abs(x - y) <= wie for x, y in zip(a, b))


ROT, BLAU, GRUEN = (254, 0, 0), (0, 0, 254), (0, 128, 0)


def test_sonde_erkennt_alles(d):
    s = run(schnitt.sonde(d / "film.mp4"))
    assert (s.art, s.breite, s.hoehe, s.fps, s.bild, s.ton) == ("video", 320, 180, 25, True, True) and abs(s.dauer - 4) < .1
    assert (run(schnitt.sonde(d / "handy.mp4")).breite, run(schnitt.sonde(d / "handy.mp4")).hoehe) == (180, 320)  # liegt quer, wird hochkant gezeigt
    s = run(schnitt.sonde(d / "foto.jpg"))
    assert (s.art, s.breite, s.hoehe) == ("image", 200, 400)
    s = run(schnitt.sonde(d / "bunt.gif"))
    assert s.art == "video" and abs(s.dauer - 1) < .01 and s.fps == 4
    assert run(schnitt.sonde(d / "lied.mp3")).ton and not run(schnitt.sonde(d / "lied.mp3")).bild


@pytest.mark.parametrize("ops,dauer,stellen", [
    ([{"op": "trim", "start": 1, "end": 3}], 2, {.5: ROT, 1.5: BLAU}),
    ([{"op": "trim", "start": "0:03"}], 1, {.3: BLAU}),
    ([{"op": "kürzen", "start": -1}], 1, {.3: BLAU}),
    ([{"op": "trim", "end": -2.5}], 1.5, {1.2: ROT}),
    ([{"op": "trim", "start": 1, "end": 4}, {"op": "trim", "start": 1, "duration": 1}], 1, {.3: BLAU}),
    ([{"op": "cut", "start": 1, "end": 3}], 2, {.5: ROT, 1.5: BLAU}),
    ([{"op": "cut", "start": 0, "end": 2}], 2, {.2: BLAU}),
    ([{"op": "speed", "factor": 2}], 2, {.5: ROT, 1.5: BLAU}),
    ([{"op": "speed", "factor": "0,5"}], 8, {3: ROT, 5: BLAU}),
    ([{"op": "reverse"}], 4, {.5: BLAU, 3.5: ROT}),
    ([{"op": "loop", "times": 2}], 8, {.5: ROT, 4.5: ROT, 7.5: BLAU}),
    ([{"op": "trim", "end": 3}, {"op": "loop", "times": 2}, {"op": "reverse"}], 6, {.5: BLAU, 2.5: ROT, 3.5: BLAU}),
])
def test_zeit(d, ops, dauer, stellen):
    f, s = mach(d, "film.mp4", *ops)
    assert abs(s.dauer - dauer) < .12 and s.ton and (s.breite, s.hoehe) == (320, 180)
    for t, c in stellen.items():
        assert ungefaehr(bild_bei(f, t), c), (t, bild_bei(f, t))


def test_lange_stuecke_rueckwaerts_in_teilen(d, monkeypatch):
    """Rückwärts braucht alles auf einmal im Speicher – längere Videos werden deshalb stückweise umgedreht."""
    monkeypatch.setattr(schnitt, "AUF_EINMAL", 3_000_000)
    f, s = mach(d, "film.mp4", {"op": "reverse"})
    assert abs(s.dauer - 4) < .15 and ungefaehr(bild_bei(f, .5), BLAU) and ungefaehr(bild_bei(f, 3.5), ROT)


@pytest.mark.parametrize("ops,groesse", [
    ([{"op": "resize", "width": 160}], (160, 90)),
    ([{"op": "resize", "factor": "50%"}], (160, 90)),
    ([{"op": "resize", "width": "50 %"}], (160, 90)),
    ([{"op": "crop", "aspect": "1:1"}], (180, 180)),
    ([{"op": "zuschneiden", "aspect": "hochkant"}], (100, 180)),
    ([{"op": "crop", "w": 100, "h": 50, "x": 10, "y": 20}], (100, 50)),
    ([{"op": "rotate", "deg": 90}], (180, 320)),
    ([{"op": "rotate", "deg": 45}], (354, 354)),
    ([{"op": "border", "size": 10, "color": "grün"}], (340, 200)),
    ([{"op": "flip"}, {"op": "filter", "name": "sepia, vignette"}, {"op": "filter", "name": "pixel"}], (320, 180)),
    ([{"op": "stabilize"}], (320, 180)),
])
def test_bild_im_video(d, ops, groesse):
    _, s = mach(d, "film.mp4", *ops)
    assert (s.breite, s.hoehe) == groesse and s.ton and abs(s.dauer - 4) < .12


def test_unberuehrtes_bild_wird_uebernommen(d):
    """Nur der Ton ändert sich → das Bild wird nicht neu komprimiert, also auch nicht schlechter."""
    f, s = mach(d, "film.mp4", {"op": "volume", "factor": .5}, {"op": "music", "file": str(d / "lied.mp3")})
    assert s.ton and abs(s.dauer - 4) < .12

    def bilddaten(p):
        return subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-i", str(p), "-map", "0:v", "-c", "copy", "-f", "h264", "-"], capture_output=True, timeout=30).stdout
    assert bilddaten(f) == bilddaten(d / "film.mp4") != b""


def lautstaerke(f, ab=0.0, sek=1.0):
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-ss", str(ab), "-t", str(sek), "-i", str(f), "-vn", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=30)
    return float(r.stderr.split("mean_volume:")[1].split("dB")[0])


def test_ton(d):
    normal = lautstaerke(d / "film.mp4")
    assert abs(lautstaerke(mach(d, "film.mp4", {"op": "volume", "db": -12})[0]) - (normal - 12)) < 1
    f, s = mach(d, "film.mp4", {"op": "mute"})
    assert not s.ton and s.bild
    f, s = mach(d, "film.mp4", {"op": "extract_audio"})
    assert f.suffix == ".mp3" and s.ton and not s.bild and abs(s.dauer - 4) < .15
    f, _ = mach(d, "film.mp4", {"op": "fade", "in": 1, "out": 1})
    assert lautstaerke(f, 0, .2) < normal - 10 and lautstaerke(f, 3.8, .2) < normal - 10 and abs(lautstaerke(f, 1.5, 1) - normal) < 1.5
    assert ungefaehr(bild_bei(f, 0), (0, 0, 0)) and ungefaehr(bild_bei(f, 1.5), ROT)
    for op in ({"op": "normalize"}, {"op": "denoise"}, {"op": "bass", "gain": 6}, {"op": "echo"}, {"op": "pitch", "semitones": 3}):
        f, s = mach(d, "ton.wav", op)
        assert f.suffix == ".wav" and abs(s.dauer - 5) < .2, op


def test_musik_unterlegen(d):
    """Kürzere Musik läuft weiter, am Ende blendet sie aus; Lautstärke gilt auch beim Ersetzen und bei stummen Videos."""
    f, s = mach(d, "stumm.mp4", {"op": "music", "file": str(d / "lied.mp3"), "volume": .5})
    assert s.ton and abs(s.dauer - 2) < .12
    leise, laut = lautstaerke(f, .2, .8), lautstaerke(mach(d, "stumm.mp4", {"op": "music", "file": str(d / "lied.mp3")})[0], .2, .8)
    assert abs((laut - leise) - 6) < 1.5
    f, s = mach(d, "film.mp4", {"op": "music", "file": str(d / "lied.mp3"), "replace": True})
    assert abs(s.dauer - 4) < .12 and lautstaerke(f, 3.85, .15) < lautstaerke(f, 1, 1) - 8  # ausgeblendet, aber vorher lief sie über ihre 3 s hinaus
    assert lautstaerke(f, 3.0, .3) > -50
    f, s = mach(d, "film.mp4", {"op": "music", "file": str(d / "lied.mp3"), "duck": True, "start": 1})
    assert s.ton and abs(s.dauer - 4) < .12
    f, s = mach(d, "ton.wav", {"op": "music", "file": str(d / "lied.mp3")})
    assert abs(s.dauer - 5) < .1


def test_zusammenfuegen(d):
    """Verschieden groß, mit und ohne Ton, und auch Bilder: alles passt danach zusammen."""
    f, s = mach(d, "film.mp4", {"op": "concat", "files": [str(d / "stumm.mp4"), str(d / "foto.jpg")], "seconds": 2})
    assert abs(s.dauer - 8) < .15 and (s.breite, s.hoehe) == (320, 180) and s.ton
    assert ungefaehr(bild_bei(f, 5), GRUEN) and ungefaehr(bild_bei(f, 5, (.02, .5)), (0, 0, 0)) and ungefaehr(bild_bei(f, 7), (254, 254, 254))
    assert lautstaerke(f, 4.5, 1) < -70 < lautstaerke(f, 1, 1)
    f, s = mach(d, "film.mp4", {"op": "concat", "files": str(d / "stumm.mp4"), "transition": "überblenden", "duration": 1})
    assert abs(s.dauer - 5) < .15 and ungefaehr(bild_bei(f, 4.5), GRUEN)
    f, s = mach(d, "lied.mp3", {"op": "concat", "files": [str(d / "ton.wav")]})
    assert f.suffix == ".mp3" and abs(s.dauer - 8) < .2
    f, s = mach(d, "lied.mp3", {"op": "concat", "files": [str(d / "ton.wav")], "transition": "fade"})
    assert abs(s.dauer - 7.3) < .2
    f, s = mach(d, "stumm.mp4", {"op": "concat", "files": [str(d / "stumm.mp4")]})
    assert not s.ton and abs(s.dauer - 4) < .12


def test_text_und_logo(d):
    f, _ = mach(d, "film.mp4", {"op": "text", "text": "Grüße: 100 % 'gut' \\ [ok];,", "pos": "mitte", "size": "riesig", "color": "gelb", "start": 1, "end": 2})
    p = f.with_suffix(".png")

    def gelb(sek):
        ff("-ss", sek, "-i", f, "-frames:v", "1", p)
        with Image.open(p) as im:
            return sum(1 for r, g, b in punkte(im) if r > 180 and g > 180 and b < 120)
    assert gelb(.5) == 0 and gelb(1.5) > 100 and gelb(3) == 0
    f, s = mach(d, "film.mp4", {"op": "overlay", "file": str(d / "logo.png"), "pos": "oben links", "scale": .5})
    assert ungefaehr(bild_bei(f, 3, (.12, .3)), BLAU) and ungefaehr(bild_bei(f, 3, (.45, .3)), ROT)  # links ist das Logo durchsichtig
    f, s = mach(d, "film.mp4", {"op": "overlay", "file": str(d / "stumm.mp4"), "pos": "mitte"})  # Bild im Bild
    assert ungefaehr(bild_bei(f, 1), GRUEN) and ungefaehr(bild_bei(f, 3), BLAU) and abs(s.dauer - 4) < .12


def test_bilder(d):
    f, s = mach(d, "foto.jpg", {"op": "flip", "dir": "v"})
    assert f.suffix == ".jpg" and (s.breite, s.hoehe) == (200, 400)  # erst geradegerückt, dann gespiegelt
    with Image.open(f) as im:
        assert ungefaehr(im.getpixel((100, 30)), (255, 255, 255)) and ungefaehr(im.getpixel((100, 370)), (0, 0, 0)) and not im.getexif().get(0x0112)
    f, s = mach(d, "logo.png", {"op": "filter", "name": "invertieren"}, {"op": "filter", "name": "spiegeln"})
    with Image.open(f) as im:
        assert im.mode == "RGBA" and im.getpixel((90, 30))[3] == 0 and ungefaehr(im.getpixel((10, 30)), (0, 255, 255, 255), 3)
    f, _ = mach(d, "logo.png", {"op": "text", "text": "Hi", "color": "#00ff00", "size": 40, "pos": "mitte"})
    with Image.open(f) as im:
        assert im.getpixel((2, 2))[3] == 0 and any(p[1] > 240 and p[0] < 20 and p[3] > 240 for p in punkte(im, "RGBA"))
    f, s = mach(d, "logo.png", {"op": "rotate", "deg": 30})
    with Image.open(f) as im:
        assert im.getpixel((1, 1))[3] == 0 and im.width > 100
    f, _ = mach(d, "logo.png", {"op": "convert", "format": "JPG"})
    with Image.open(f) as im:
        assert im.format == "JPEG" and ungefaehr(im.getpixel((5, 5)), (255, 255, 255))
    f, _ = mach(d, "foto.jpg", {"op": "convert", "format": ".pdf"})
    assert f.read_bytes().startswith(b"%PDF")


@pytest.mark.parametrize("wie,groesse", [("nebeneinander", (490, 400)), ("untereinander", (200, 580)), ("raster", (430, 830))])
def test_collage(d, wie, groesse):
    dateien = {"nebeneinander": ["bunt.gif"], "untereinander": ["bunt.gif"], "raster": ["logo.png", "logo.png"]}[wie]
    f, s = mach(d, "foto.jpg", {"op": "collage", "files": [str(d / x) for x in dateien], "layout": wie, "gap": 10})
    erwartet = {"nebeneinander": (200 + 800 + 30, 420), "untereinander": (220, 400 + 100 + 30), "raster": groesse}[wie]
    assert s.art == "image" and (s.breite, s.hoehe) == erwartet


def test_gif_und_standbild(d):
    f, s = mach(d, "film.mp4", {"op": "gif", "width": 160, "fps": 5})
    assert f.suffix == ".gif" and (s.breite, s.hoehe) == (160, 90) and abs(s.dauer - 4) < .2 and s.fps == 5
    f, s = mach(d, "bunt.gif", {"op": "resize", "width": 40})
    assert f.suffix == ".gif" and (s.breite, s.hoehe) == (40, 20) and abs(s.dauer - 1) < .05  # Zeichentrick-GIF bleibt eines
    f, s = mach(d, "bunt.gif", {"op": "convert", "format": "mp4"})
    assert f.suffix == ".mp4" and s.bild and abs(s.dauer - 1) < .3
    f, s = mach(d, "film.mp4", {"op": "frame", "time": 3}, {"op": "crop", "aspect": "1:1"}, {"op": "text", "text": "Ende"})
    assert f.suffix == ".png" and (s.art, s.breite, s.hoehe) == ("image", 180, 180) and ungefaehr(Image.open(f).convert("RGB").getpixel((5, 5)), BLAU)
    f, s = mach(d, "film.mp4", {"op": "frame", "time": 99})
    assert s.breite == 320


def test_verkleinern(d, tmp_path):
    import random
    rnd = random.Random(1)
    gross = Image.frombytes("RGB", (300, 200), bytes(rnd.randrange(256) for _ in range(300 * 200 * 3))).resize((2400, 1600))
    gross.save(d / "gross.png")
    f, s = mach(d, "gross.png", {"op": "compress", "quality": "mittel"})
    assert f.suffix == ".webp" and s.breite == 1920 and f.stat().st_size < (d / "gross.png").stat().st_size / 3
    f, s = mach(d, "ton.wav", {"op": "verkleinern"})
    assert f.suffix == ".mp3" and f.stat().st_size < (d / "ton.wav").stat().st_size / 3
    f, _ = mach(d, "film.mp4", {"op": "compress", "quality": "hoch"})
    assert f.stat().st_size <= (d / "film.mp4").stat().st_size  # nie größer als vorher
    f, s = mach(d, "handy.mp4", {"op": "compress", "quality": "low"})
    assert (s.breite, s.hoehe) == (180, 320)


@pytest.mark.parametrize("ziel", ["webm", "mkv", "mov", "wav", "ogg", "opus", "flac", "m4a", "jpg"])
def test_umwandeln(d, ziel):
    f, s = mach(d, "film.mp4", {"op": "convert", "format": ziel})
    assert f.suffix == f".{ziel}" and (s.bild or s.ton) and (ziel == "jpg" or abs(s.dauer - 4) < .2)


def test_alles_auf_einmal(d):
    f, s = mach(d, "handy.mp4", {"op": "trim", "start": .5, "end": 3.5}, {"op": "speed", "factor": 1.5}, {"op": "resize", "width": 90}, {"op": "text", "text": "Hallo", "box": True},
                {"op": "overlay", "file": str(d / "logo.png")}, {"op": "music", "file": str(d / "lied.mp3")}, {"op": "fade", "in": .3, "out": .3}, {"op": "border", "size": 5})
    assert (s.breite, s.hoehe) == (100, 170) and abs(s.dauer - 2) < .12 and s.ton


@pytest.mark.parametrize("datei,op,wort", [
    ("film.mp4", {"op": "trim", "start": 3, "end": 1}, "Ende"),
    ("film.mp4", {"op": "trim", "start": "bald"}, "Zeitangabe"),
    ("film.mp4", {"op": "zaubern"}, "zaubern"),
    ("film.mp4", {"op": "filter", "name": "unsinn"}, "sepia"),
    ("film.mp4", {"op": "border", "color": "red:x=1"}, "Farbe"),
    ("film.mp4", {"op": "speed", "factor": "schnell"}, "Zahl"),
    ("film.mp4", {"op": "speed"}, "factor"),
    ("film.mp4", {"op": "music", "file": "/gibt/es/nicht.mp3"}, "nicht.mp3"),
    ("film.mp4", {"op": "convert", "format": "exe"}, "exe"),
    ("film.mp4", {"op": "concat", "files": ["LIED"]}, "lied.mp3"),
    ("film.mp4", {"op": "concat", "files": []}, "files"),
    ("film.mp4", {"op": "ki", "prompt": "blau"}, "Bildern"),
    ("stumm.mp4", {"op": "volume", "factor": 2}, "keinen Ton"),
    ("stumm.mp4", {"op": "mute"}, None),
    ("lied.mp3", {"op": "crop", "aspect": "1:1"}, "Musik"),
    ("foto.jpg", {"op": "crop", "aspect": "breit"}, "16:9"),
    ("foto.jpg", {"op": "resize", "width": 20000}, "8192"),
    ("foto.jpg", {"op": "text", "text": " "}, "Text"),
])
def test_fehler_sind_verstaendlich(d, datei, op, wort):
    if op.get("files") == ["LIED"]:
        op = {**op, "files": [str(d / "lied.mp3")]}
    if wort is None:
        mach(d, datei, op)
        return
    with pytest.raises(schnitt.Eingabefehler) as e:
        mach(d, datei, op)
    assert wort in str(e.value)


def test_kaputte_datei(d):
    (d / "kaputt.mp4").write_bytes(b"kein video")
    with pytest.raises(schnitt.Eingabefehler):
        mach(d, "kaputt.mp4", {"op": "trim", "end": 1})


@pytest.mark.parametrize("wert,erwartet", [("1:30", 90), ("00:01:30,5", 90.5), (12, 12), ("12,5", 12.5), ("90s", 90), ("5 Sekunden", 5), ("", 0), (None, 0), ("-3", -3)])
def test_zeitangaben(wert, erwartet):
    assert schnitt.zeit(wert) == erwartet


def test_text_wird_umbrochen_und_passt():
    b = schnitt.textbild("Ein ziemlich langer Satz, der niemals in eine einzige Zeile passt, " * 3 + "Donaudampfschifffahrtsgesellschaftskapitänsmützenabzeichen", 320, 180, "mitte", "gross")
    x0, y0, x1, y1 = b.getbbox()
    assert b.size == (320, 180) and x0 > 2 and y0 > 2 and x1 < 318 and y1 < 178
