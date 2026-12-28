"""Bilder, Musik und Videos bearbeiten – alle Schritte in einem Durchgang.

Jeder Schritt hängt nur etwas an eine Kette von Filtern. Gerechnet wird erst am Ende und nur einmal: Das ist schneller, und das
Bild verliert nicht bei jedem Schritt etwas Qualität. Was kein Schritt anfasst, bleibt unverändert – kommt nur Musik unter ein
Video, wird das Bild Byte für Byte übernommen. Das Original wird nie verändert.
"""
from __future__ import annotations

import asyncio
import math
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import prozesse
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t

IMG = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
AUD = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus", ".wma"}
VID = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".wmv", ".mpg", ".mpeg", ".ts", ".3gp"}
ZIELE = {"image": (".png", ".jpg", ".webp", ".pdf", ".bmp", ".tif"), "audio": (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac"),
         "video": (".mp4", ".webm", ".mkv", ".mov", ".gif")}
AUF_EINMAL = 1_200_000_000  # so viele Bytes an rohen Bildern dürfen gleichzeitig im Speicher liegen (rückwärts abspielen)


def art(p: Path) -> str:
    e = Path(p).suffix.lower()
    return "image" if e in IMG else "audio" if e in AUD else "video" if e in VID else ""


# ------------------------------------------------------------------ Nachsehen, was in einer Datei steckt
@dataclass
class Sonde:
    art: str = ""
    dauer: float = 0.0
    breite: int = 0
    hoehe: int = 0
    fps: float = 0.0
    bild: bool = False
    ton: bool = False


def _exe() -> str:
    from .features import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError(_t("Zum Bearbeiten fehlt ffmpeg."))
    return exe


async def _ffmpeg(*teile, timeout: float = 1800) -> str:
    """ffmpeg ausführen → was es gemeldet hat. Wirft bei Fehlern."""
    r = await prozesse.run([_exe(), "-y", "-hide_banner", "-nostdin", "-loglevel", "error", *teile], timeout=timeout)
    if r.timed_out:
        raise RuntimeError(_t("Das Rechnen hat zu lange gedauert."))
    if r.code:
        zeilen = [z for z in r.out.splitlines() if z.strip() and "Conversion failed" not in z]
        raise RuntimeError((zeilen or ["ffmpeg"])[-1].split("] ")[-1][:300])
    return r.out


def _bilddatei(p: Path) -> Sonde:
    from PIL import Image
    with Image.open(p) as im:
        b, h = im.size
        if im.getexif().get(0x0112) in (5, 6, 7, 8):  # Handyfoto, das hochkant gehört
            b, h = h, b
        n = getattr(im, "n_frames", 1)
        if n > 1 and p.suffix.lower() == ".gif":
            ms = 0
            for i in range(n):
                im.seek(i)
                ms += im.info.get("duration") or 100
            return Sonde("video", ms / 1000, b, h, min(50, n / max(.01, ms / 1000)), True)
        return Sonde("image", 0, b, h, 0, True)


async def sonde(p: Path) -> Sonde:
    """Art, Länge, Bildgröße (so, wie man es sieht) und ob Ton dabei ist."""
    p = Path(p)
    a = art(p)
    if a == "image":
        try:
            return await asyncio.to_thread(_bilddatei, p)
        except Exception:
            swallowed()  # dann eben ffmpeg fragen
    r = await prozesse.run([_exe(), "-hide_banner", "-nostdin", "-i", str(p)], timeout=40)
    txt, s = r.out.split("At least one output file")[0], Sonde(a)
    if m := re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", txt):
        s.dauer = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    s.ton = bool(re.search(r"Stream #.*?: Audio:", txt))
    for z in txt.splitlines():
        if re.search(r"Stream #.*?: Video:", z) and "attached pic" not in z and (m := re.search(r"[ ,](\d+)x(\d+)[ ,\[]", z)):
            s.bild, s.breite, s.hoehe = True, int(m[1]), int(m[2])
            f = re.search(r"([\d.]+) fps", z) or re.search(r"([\d.]+) tbr", z)
            s.fps = min(120.0, float(f[1])) if f else 0.0
            break
    if (m := re.search(r"rotation of (-?[\d.]+) degrees", txt)) and round(abs(float(m[1]))) % 180 == 90:
        s.breite, s.hoehe = s.hoehe, s.breite  # Handyvideo: liegt quer in der Datei, wird aber hochkant gezeigt
    return s


# ------------------------------------------------------------------ Angaben verstehen
_FARBEN = {"weiss": "white", "schwarz": "black", "rot": "red", "blau": "blue", "gruen": "green", "gelb": "yellow", "lila": "purple", "violett": "violet", "rosa": "pink",
           "grau": "gray", "braun": "brown", "tuerkis": "turquoise", "silber": "silver", "hellblau": "lightblue", "dunkelblau": "darkblue", "hellgruen": "lightgreen",
           "dunkelgruen": "darkgreen", "beige": "beige"}


def _schlicht(x) -> str:
    return str(x or "").strip().lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")


def farbe(v, sonst: str = "white") -> tuple[int, int, int, int]:
    """„rot“, „red“, „#ff8800“, „#fff“ oder „black@0.5“ → (rot, grün, blau, Deckkraft)."""
    from PIL import ImageColor
    name, _, deck = _schlicht(v or sonst).partition("@")
    try:
        rgb = ImageColor.getrgb(_FARBEN.get(name, name))
        a = max(0.0, min(1.0, float(deck))) if deck else (rgb[3] / 255 if len(rgb) > 3 else 1.0)
    except ValueError:
        raise Eingabefehler(_t("Diese Farbe kenne ich nicht: „{f}“. Möglich sind Namen wie „rot“ oder Werte wie „#ff8800“.", f=str(v)[:40]))
    return (*rgb[:3], round(a * 255))


def _ff(c: tuple) -> str:
    return "0x{:02x}{:02x}{:02x}".format(*c[:3]) + (f"@{c[3] / 255:.3f}" if c[3] < 255 else "")


def zahl(o: dict, name: str, sonst=None, von: float = -1e9, bis: float = 1e9) -> float:
    """Zahl aus einem Schritt lesen, auch „1,5“, „50 %“ oder „2x“."""
    v = o.get(name)
    if v in (None, ""):
        if sonst is None:
            raise Eingabefehler(_t("Beim Schritt „{s}“ fehlt „{n}“.", s=o.get("op"), n=name))
        return sonst
    m = re.fullmatch(r"\s*(-?\d+(?:[.,]\d+)?)\s*(%|x|px|db|°|grad)?\s*", str(v), re.I)
    if not m:
        raise Eingabefehler(_t("„{n}“ muss eine Zahl sein, nicht „{v}“.", n=name, v=str(v)[:40]))
    z = float(m[1].replace(",", ".")) / (100 if m[2] == "%" else 1)
    return max(von, min(bis, z))


def zeit(v, sonst: float = 0.0) -> float:
    """12, „12,5“, „1:30“, „00:01:30“, „90s“ → Sekunden."""
    if v in (None, ""):
        return sonst
    if isinstance(v, (int, float)):
        return float(v)
    x = re.sub(r"\s*(?:s|sek\.?|sekunden?|sec|seconds?)$", "", str(v).strip().replace(",", "."), flags=re.I)
    if not re.fullmatch(r"-?\d+(?:\.\d+)?|(?:\d+:){1,2}\d+(?:\.\d+)?", x):
        raise Eingabefehler(_t("Diese Zeitangabe verstehe ich nicht: „{v}“ (richtig: 90 oder 1:30).", v=str(v)[:40]))
    return sum(float(p) * 60 ** i for i, p in enumerate(reversed(x.split(":"))))


def ort(pos, W: int, H: int, w: int, h: int, sonst: str = "unten") -> tuple[int, int]:
    """„oben-rechts“, „mitte“, „bottom left“ … → linke obere Ecke."""
    p = _schlicht(pos or sonst)
    rx, ry = round(W * .04), round(H * .05)
    x = rx if re.search(r"links|left", p) else W - w - rx if re.search(r"rechts|right", p) else (W - w) // 2
    y = ry if re.search(r"oben|top", p) else H - h - ry if re.search(r"unten|bottom", p) else (H - h) // 2
    return max(0, x), max(0, y)


# ------------------------------------------------------------------ Schrift
_SCHRIFTEN = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")


def _schrift(px: int):
    from PIL import ImageFont
    for f in _SCHRIFTEN:
        if Path(f).exists():
            return ImageFont.truetype(f, px)
    return ImageFont.load_default(px)


def _umbrechen(text: str, schrift, breite: float) -> list[str]:
    zeilen = []
    for absatz in text.replace("\r", "").split("\n"):
        zeile = ""
        for wort in absatz.split(" "):
            neu = f"{zeile} {wort}" if zeile else wort
            if schrift.getlength(neu) <= breite:
                zeile = neu
                continue
            if zeile:
                zeilen.append(zeile)
            while schrift.getlength(wort) > breite and len(wort) > 1:  # ein einzelnes Wort ist breiter als das Bild
                n = next(i for i in range(len(wort), 0, -1) if i == 1 or schrift.getlength(wort[:i]) <= breite)
                zeilen.append(wort[:n])
                wort = wort[n:]
            zeile = wort
        zeilen.append(zeile)
    return zeilen


def textbild(text: str, breite: int, hoehe: int, pos: str = "unten", groesse=None, schriftfarbe=None, kasten: bool = False):
    """Text als durchsichtiges Bild in voller Größe: umbrochen, mittig, mit dunklem Rand – überall gut lesbar."""
    from PIL import Image, ImageDraw
    anteil = {"klein": 24, "small": 24, "mittel": 15, "medium": 15, "gross": 9, "large": 9, "riesig": 6}.get(_schlicht(groesse))
    if m := re.fullmatch(r"h\s*/\s*(\d+(?:\.\d+)?)", str(groesse or "")):
        anteil = max(2.0, float(m[1]))
    px = round(hoehe / (anteil or 15)) if anteil or groesse in (None, "") else round(zahl({"op": "text", "size": groesse}, "size", None, 6, hoehe / 2))
    px, rgb = max(8, min(px, hoehe // 2)), farbe(schriftfarbe)
    bild = Image.new("RGBA", (breite, hoehe))
    z = ImageDraw.Draw(bild)
    while True:  # passt es nicht, wird die Schrift kleiner
        schrift = _schrift(px)
        zeilen = _umbrechen(str(text), schrift, breite * .9)
        hoch = round(px * 1.28)
        w, h = round(max(schrift.getlength(x) for x in zeilen)), hoch * len(zeilen)
        if h <= hoehe * .92 or px <= 8:
            break
        px = max(8, int(px * .88))
    x, y = ort(pos, breite, hoehe, w, h)
    if kasten:
        r = round(px * .45)
        z.rounded_rectangle((x - r, y - r * .6, x + w + r, y + h + r * .6), radius=r, fill=(0, 0, 0, 120))
    rand = max(1, round(px / 16))
    dunkel = (0, 0, 0, 190) if sum(rgb[:3]) > 330 else (255, 255, 255, 190)
    for i, zeile in enumerate(zeilen):
        versatz = 0 if re.search(r"links|left", _schlicht(pos)) else w - schrift.getlength(zeile) if re.search(r"rechts|right", _schlicht(pos)) else (w - schrift.getlength(zeile)) / 2
        z.text((x + versatz, y + i * hoch), zeile, font=schrift, fill=rgb, stroke_width=rand, stroke_fill=dunkel)
    return bild


# ------------------------------------------------------------------ Die Kette
class Kette:
    """Sammelt, was zu tun ist. v und a sind die Namen der aktuellen Bild- und Tonspur („0:v:0“ = noch unberührt, „“ = keine)."""

    def __init__(self, quelle: Path, s: Sonde, ordner: Path):
        self.ordner, self.nr, self.stufe = ordner, 0, ""
        self.endung = quelle.suffix.lower()
        if self.endung not in ZIELE.get(s.art, ()) and not (s.art == "image" and self.endung in (".jpeg", ".tiff")):
            self.endung = {"image": ".png", "audio": ".mp3", "video": ".mp4"}[s.art]
        self._neu(quelle, s)

    def _neu(self, quelle: Path, s: Sonde):
        self.quelle, self.art, self.dauer, self.b, self.h, self.fps = quelle, s.art, s.dauer, s.breite, s.hoehe, s.fps or 30.0
        self.ein, self.graph = [["-i", str(quelle)]], []
        self.v, self.a = "0:v:0" if s.bild and s.art != "audio" else "", "0:a:0" if s.ton else ""

    def name(self, kuerzel: str = "x") -> str:
        self.nr += 1
        return f"{kuerzel}{self.nr}"

    def vf(self, *filter_: str):
        if self.v:
            neu = self.name("v")
            self.graph.append(f"[{self.v}]{','.join(filter_)}[{neu}]")
            self.v = neu

    def af(self, *filter_: str):
        if self.a:
            neu = self.name("a")
            self.graph.append(f"[{self.a}]{','.join(filter_)}[{neu}]")
            self.a = neu

    def eingang(self, pfad, *optionen: str) -> int:
        self.ein.append([*optionen, "-i", str(pfad)])
        return len(self.ein) - 1

    def ton_noetig(self):
        if not self.a:
            raise Eingabefehler(_t("Diese Datei hat keinen Ton."))

    def laenge_noetig(self):
        if self.dauer <= 0:
            raise Eingabefehler(_t("Die Länge dieser Datei lässt sich nicht feststellen."))

    async def festhalten(self) -> Path:
        """Zwischenstand ausrechnen (praktisch verlustfrei) und damit weitermachen."""
        if self.art == "image":
            if self.graph:
                ziel = self.ordner / f"zwischen{self.name()}.png"
                await self._rechne(ziel, ["-frames:v", "1"])
                self._neu(ziel, Sonde("image", 0, self.b, self.h, 0, True))
            return self.quelle
        if self.graph or len(self.ein[0]) > 2:
            ziel = self.ordner / f"zwischen{self.name()}.mkv"
            await self._rechne(ziel, [*_FAST_VERLUSTFREI])
            self._neu(ziel, Sonde(self.art, self.dauer, self.b, self.h, self.fps, bool(self.v), bool(self.a)))
        return self.quelle

    async def _rechne(self, ziel: Path, optionen: list[str]):
        teile = [x for e in self.ein for x in e]
        if self.graph:
            teile += ["-filter_complex", ";".join(self.graph)]
        for spur in (self.v, self.a):
            if spur:
                teile += ["-map", spur if ":" in spur else f"[{spur}]"]
        await _ffmpeg(*teile, *optionen, str(ziel), timeout=max(1800, self.dauer * 4))
        if not ziel.exists() or not ziel.stat().st_size:
            raise RuntimeError(_t("Dabei kam nichts heraus."))

    async def fertig(self) -> Path:
        ziel = self.ordner / f"fertig{self.endung}"
        if self.art == "image":
            quelle = await self.festhalten()
            await asyncio.to_thread(_bild_speichern, quelle, ziel, self.stufe)
            return ziel
        gleich = self.endung == self.quelle.suffix.lower() and not self.stufe
        opt: list[str] = []
        if self.endung == ".gif":
            if self.graph or self.quelle.suffix.lower() != ".gif":
                self.vf("split[p0][p1];[p0]palettegen=stats_mode=diff[pal];[p1][pal]paletteuse=dither=sierra2_4a")
            self.a = ""
            opt = ["-loop", "0"]
        elif self.v:
            if self.v == "0:v:0" and gleich:
                opt += ["-c:v", "copy"]
            else:
                if self.stufe in ("mittel", "niedrig") and max(self.b, self.h) > (grenze := 1920 if self.stufe == "mittel" else 1280):
                    f = grenze / max(self.b, self.h)
                    self._groesse(round(self.b * f), round(self.h * f))
                if self.b % 2 or self.h % 2:  # das übliche Videoformat kennt nur gerade Maße
                    self.vf(f"crop={self.b // 2 * 2}:{self.h // 2 * 2}:0:0")
                crf = {"hoch": 23, "mittel": 27, "niedrig": 31}.get(self.stufe, 20)
                opt += ["-c:v", "libvpx-vp9", "-crf", str(crf + 11), "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1"] if self.endung == ".webm" else \
                    ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf)]
                opt += ["-pix_fmt", "yuv420p"]
            if self.endung in (".mp4", ".mov"):
                opt += ["-movflags", "+faststart"]  # startet beim Ansehen im Netz sofort
        if self.a:
            rate = {"hoch": "160k", "mittel": "112k", "niedrig": "72k"}.get(self.stufe, "192k")
            opt += ["-c:a", "copy"] if self.a == "0:a:0" and gleich else {
                ".mp3": ["-c:a", "libmp3lame", "-b:a", rate], ".wav": ["-c:a", "pcm_s16le"], ".flac": ["-c:a", "flac"], ".ogg": ["-c:a", "libvorbis", "-q:a", "5"],
                ".opus": ["-c:a", "libopus", "-b:a", "128k"], ".webm": ["-c:a", "libopus", "-b:a", "128k"]}.get(self.endung, ["-c:a", "aac", "-b:a", rate])
        if not self.v and not self.a:
            raise Eingabefehler(_t("Danach wäre nichts mehr übrig – weder Bild noch Ton."))
        await self._rechne(ziel, opt)
        return ziel

    def _groesse(self, b: int, h: int):
        self.b, self.h = max(2, b), max(2, h)
        self.vf(f"scale={self.b}:{self.h}:flags=lanczos", "setsar=1")


_FAST_VERLUSTFREI = ("-c:v", "libx264", "-preset", "ultrafast", "-crf", "6", "-pix_fmt", "yuv444p", "-c:a", "pcm_f32le")


def _bild_speichern(quelle: Path, ziel: Path, stufe: str = ""):
    from PIL import Image, ImageOps
    with Image.open(quelle) as im:
        im = ImageOps.exif_transpose(im)
        if stufe:
            im.thumbnail({"hoch": (2560, 2560), "mittel": (1920, 1920), "niedrig": (1280, 1280)}[stufe], Image.LANCZOS)
        q = {"hoch": 85, "mittel": 74, "niedrig": 58}.get(stufe, 93)
        durchsichtig = im.mode in ("RGBA", "LA") or "transparency" in im.info
        if ziel.suffix in (".jpg", ".jpeg", ".pdf", ".bmp"):
            if durchsichtig:
                im = im.convert("RGBA")
                weiss = Image.new("RGBA", im.size, "white")
                im = Image.alpha_composite(weiss, im)
            im = im.convert("RGB")
        elif im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGBA" if durchsichtig else "RGB")
        im.save(ziel, **({"quality": q} if ziel.suffix in (".jpg", ".jpeg", ".webp") else {"resolution": 150} if ziel.suffix == ".pdf" else {}))


# ------------------------------------------------------------------ Die Schritte
SCHRITTE: dict[str, tuple] = {}
_MEHRZAHL = {"image": "Bildern", "audio": "Musik", "video": "Videos"}


def schritt(*namen: str, fuer: tuple = ("image", "audio", "video")):
    def melden(fn):
        for n in namen:
            SCHRITTE[n] = (fn, fuer)
        return fn
    return melden


TON, BEWEGT, SICHTBAR = ("audio", "video"), ("audio", "video"), ("image", "video")


@schritt("trim", "kuerzen", "zuschneiden_zeit", fuer=BEWEGT)
def _trim(k: Kette, o: dict):
    a = zeit(o.get("start"))
    a = max(0.0, a + k.dauer if a < 0 else a)  # -10 = die letzten 10 Sekunden
    e = zeit(o.get("end"), a + zeit(o.get("duration")) if o.get("duration") else k.dauer or 1e6)
    if e < 0:
        e += k.dauer  # -5 = bis 5 Sekunden vor dem Ende
    e = min(e, k.dauer) if k.dauer else e
    if e - a < .05:
        raise Eingabefehler(_t("Beim Kürzen muss das Ende hinter dem Anfang liegen. Die Datei ist {n} Sekunden lang.", n=round(k.dauer, 1)))
    if not k.graph and len(k.ein) == 1 and len(k.ein[0]) == 2:  # direkt an die Stelle springen, statt alles davor zu lesen
        k.ein[0] = ["-ss", f"{a:.3f}", "-t", f"{e - a:.3f}", *k.ein[0]]
        k.vf("setpts=PTS-STARTPTS")
        k.af("asetpts=PTS-STARTPTS")
    else:
        k.vf(f"trim={a:.3f}:{e:.3f}", "setpts=PTS-STARTPTS")
        k.af(f"atrim={a:.3f}:{e:.3f}", "asetpts=PTS-STARTPTS")
    k.dauer = e - a


@schritt("cut", "herausschneiden", fuer=BEWEGT)
def _cut(k: Kette, o: dict):
    k.laenge_noetig()
    a, e = max(0.0, zeit(o.get("start"))), min(k.dauer, zeit(o.get("end"), k.dauer))
    if e <= a:
        raise Eingabefehler(_t("Beim Herausschneiden muss das Ende hinter dem Anfang liegen."))
    if a <= .02:
        return _trim(k, {"op": "trim", "start": e})
    if e >= k.dauer - .02:
        return _trim(k, {"op": "trim", "end": a})
    teile = ["", ""]
    for spur, vor, setz in (("v", "", "setpts"), ("a", "a", "asetpts")):
        jetzt = getattr(k, spur)
        if not jetzt:
            continue
        x, y, x2, y2 = (k.name() for _ in range(4))
        k.graph += [f"[{jetzt}]{vor}split[{x}][{y}]", f"[{x}]{vor}trim=0:{a:.3f},{setz}=PTS-STARTPTS[{x2}]", f"[{y}]{vor}trim={e:.3f}:{k.dauer:.3f},{setz}=PTS-STARTPTS[{y2}]"]
        teile[0] += f"[{x2}]"
        teile[1] += f"[{y2}]"
    nv, na = k.name("v") if k.v else "", k.name("a") if k.a else ""
    k.graph.append(f"{teile[0]}{teile[1]}concat=n=2:v={int(bool(nv))}:a={int(bool(na))}" + "".join(f"[{n}]" for n in (nv, na) if n))
    k.v, k.a, k.dauer = nv, na, k.dauer - (e - a)


def _atempo(f: float) -> str:
    teile = []
    while f > 2.0:
        teile.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        teile.append("atempo=0.5")
        f /= 0.5
    return ",".join([*teile, f"atempo={f:.5f}"])


@schritt("speed", "tempo", fuer=BEWEGT)
def _speed(k: Kette, o: dict):
    f = zahl(o, "factor", None, .1, 20)
    k.vf(f"setpts=(PTS-STARTPTS)/{f:.5f}", f"fps={min(60.0, k.fps):g}")
    k.af(_atempo(f))
    k.dauer /= f


@schritt("volume", "lautstaerke", fuer=TON)
def _volume(k: Kette, o: dict):
    k.ton_noetig()
    k.af(f"volume={zahl(o, 'db', 0, -60, 30):.2f}dB" if o.get("db") not in (None, "") else f"volume={zahl(o, 'factor', None, 0, 20):.3f}")


@schritt("normalize", "normalisieren", fuer=TON)
def _normalize(k: Kette, o: dict):
    k.ton_noetig()
    k.af("loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000")


@schritt("denoise", "rauschen", "entrauschen", fuer=TON)
def _denoise(k: Kette, o: dict):
    k.ton_noetig()
    k.af("highpass=f=70", "afftdn=nr=16:nf=-32:tn=1")


@schritt("bass", "hoehen", "treble", fuer=TON)
def _klang(k: Kette, o: dict):
    k.ton_noetig()
    k.af(f"{'bass' if _schlicht(o['op']) == 'bass' else 'treble'}=g={zahl(o, 'gain', 6, -20, 20):.1f}", "alimiter=limit=0.97")


@schritt("echo", "hall", fuer=TON)
def _hall(k: Kette, o: dict):
    k.ton_noetig()
    k.af("aecho=0.8:0.7:55|95|140:0.32|0.22|0.14")


@schritt("fade", "blenden", fuer=BEWEGT)
def _fade(k: Kette, o: dict):
    rein, raus = zahl(o, "in", 0, 0, 60), zahl(o, "out", 0, 0, 60)
    if raus:
        k.laenge_noetig()
    for f, vor in ((k.vf, ""), (k.af, "a")):
        if rein:
            f(f"{vor}fade=t=in:st=0:d={rein:.3f}")
        if raus:
            f(f"{vor}fade=t=out:st={max(0.0, k.dauer - raus):.3f}:d={raus:.3f}")


@schritt("mute", "stumm", fuer=("video",))
def _mute(k: Kette, o: dict):
    k.a = ""


@schritt("extract_audio", "ton", fuer=BEWEGT)
def _nur_ton(k: Kette, o: dict):
    k.ton_noetig()
    k.v, k.art, k.endung = "", "audio", k.endung if k.art == "audio" else ".mp3"


@schritt("pitch", "tonhoehe", fuer=TON)
def _pitch(k: Kette, o: dict):
    k.ton_noetig()
    r = 2 ** (zahl(o, "semitones", None, -24, 24) / 12)
    k.af("aresample=48000", f"asetrate={round(48000 * r)}", "aresample=48000", _atempo(1 / r))


@schritt("loop", "wiederholen", fuer=BEWEGT)
async def _loop(k: Kette, o: dict):
    n = int(zahl(o, "times", 2, 1, 50))
    await k.festhalten()
    k.ein[0] = ["-stream_loop", str(n - 1), *k.ein[0]]
    k.vf("null")
    k.af("anull")
    k.dauer *= n


@schritt("reverse", "rueckwaerts", fuer=BEWEGT)
async def _reverse(k: Kette, o: dict):
    k.laenge_noetig()
    roh = k.dauer * ((k.b * k.h * 1.5 * k.fps if k.v else 0) + (400_000 if k.a else 0))
    if roh <= AUF_EINMAL:
        k.vf("reverse")
        k.af("areverse")
        return
    # Rückwärts muss alles auf einmal im Speicher liegen → lange Stücke in Teilen umdrehen und verkehrt herum aneinanderhängen
    quelle, laenge = await k.festhalten(), max(.5, k.dauer * AUF_EINMAL / roh)
    n, liste = math.ceil(k.dauer / laenge), []
    for i in reversed(range(n)):
        ziel = k.ordner / f"teil{k.name()}.mkv"
        await _ffmpeg("-ss", f"{i * laenge:.4f}", "-t", f"{laenge:.4f}", "-i", str(quelle), *(["-vf", "reverse"] if k.v else []), *(["-af", "areverse"] if k.a else []),
                      *_FAST_VERLUSTFREI, str(ziel))
        liste.append(f"file '{ziel.name}'")
    (k.ordner / "teile.txt").write_text("\n".join(liste), "utf-8")
    ganz = k.ordner / f"rueckwaerts{k.name()}.mkv"
    await _ffmpeg("-f", "concat", "-safe", "0", "-i", str(k.ordner / "teile.txt"), "-c", "copy", str(ganz))
    k._neu(ganz, Sonde(k.art, k.dauer, k.b, k.h, k.fps, bool(k.v), bool(k.a)))


def _datei(wert, wofuer: str) -> Path:
    p = Path(str(wert or ""))
    if not wert or not p.is_file():
        raise Eingabefehler(_t("Für „{s}“ fehlt eine vorhandene Datei: {d}", s=wofuer, d=str(wert or "–")[:200]))
    return p


@schritt("music", "musik", fuer=BEWEGT)
async def _music(k: Kette, o: dict):
    k.laenge_noetig()
    f = _datei(o.get("file"), "music")
    if not (await sonde(f)).ton:
        raise Eingabefehler(_t("In der Musikdatei ist kein Ton."))
    n, ab = k.eingang(f, "-stream_loop", "-1"), min(max(0.0, zeit(o.get("start"))), k.dauer - .1)
    allein = bool(o.get("replace")) or not k.a
    lang, m = k.dauer - ab, k.name("a")
    laut, aus = zahl(o, "volume", 1.0 if allein else .3, 0, 10), min(2.0, lang / 3)
    k.graph.append(f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{lang:.3f},asetpts=PTS-STARTPTS,volume={laut:.3f},"
                   f"afade=t=out:st={lang - aus:.3f}:d={aus:.3f}" + (f",adelay={round(ab * 1000)}:all=1" if ab else "") + f"[{m}]")
    if allein:
        k.a = m
        return
    k.af("aresample=48000", "aformat=channel_layouts=stereo", "apad", f"atrim=0:{k.dauer:.3f}")
    if o.get("duck"):  # die Musik macht Platz, sobald jemand spricht
        a, b, leiser = k.name("a"), k.name("a"), k.name("a")
        k.graph += [f"[{k.a}]asplit[{a}][{b}]", f"[{m}][{b}]sidechaincompress=threshold=0.02:ratio=8:attack=120:release=900[{leiser}]"]
        k.a, m = a, leiser
    neu = k.name("a")
    k.graph.append(f"[{k.a}][{m}]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.97[{neu}]")
    k.a = neu


@schritt("concat", "zusammenfuegen", "collage", "anhaengen")
async def _concat(k: Kette, o: dict):
    dateien = o.get("files") or ([o["file"]] if o.get("file") else [])
    dateien = [_datei(x, "concat") for x in (dateien if isinstance(dateien, list) else [dateien])][:40]
    if not dateien:
        raise Eingabefehler(_t("Zum Zusammenfügen bitte die weiteren Dateien angeben (files)."))
    if k.art == "image":
        return await _collage(k, o, dateien)
    k.laenge_noetig()
    infos = [await sonde(f) for f in dateien]
    fremd = next((f.name for f, s in zip(dateien, infos) if (k.v and not s.bild) or (not k.v and not s.ton)), "")
    if fremd:
        raise Eingabefehler(_t("„{d}“ passt nicht dazu – anhängen lassen sich an Videos nur Videos und Bilder, an Musik nur Musik.", d=fremd))
    ton = bool(k.a) or any(s.ton for s in infos)
    b, h, fps = k.b // 2 * 2, k.h // 2 * 2, max(10, min(60, round(k.fps)))
    passend = f"scale={b}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,pad={b}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
    gleich = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS"

    def still(sek: float) -> str:
        n = k.name("a")
        k.graph.append(f"anullsrc=r=48000:cl=stereo:d={sek:.3f},aformat=sample_fmts=fltp[{n}]")
        return n
    if k.v:
        k.vf(passend)
        k.b, k.h, k.fps = b, h, fps
    k.af(gleich)
    teile = [(k.v, k.a or (still(k.dauer) if ton else ""), k.dauer)]
    for f, s in zip(dateien, infos):
        sek = s.dauer if s.art != "image" else zahl(o, "seconds", 3, .5, 60)
        n = k.eingang(f, *(("-loop", "1", "-framerate", str(fps), "-t", f"{sek:.3f}") if s.art == "image" else ()))
        v = a = ""
        if k.v:
            v = k.name("v")
            k.graph.append(f"[{n}:v:0]{passend}[{v}]")
        if ton:
            a = k.name("a") if s.ton else still(sek)
            if s.ton:
                k.graph.append(f"[{n}:a:0]{gleich}[{a}]")
        teile.append((v, a, sek))
    wechsel = _schlicht(o.get("transition"))
    if not wechsel:
        nv, na = k.name("v") if k.v else "", k.name("a") if ton else ""
        k.graph.append("".join(f"[{x}]" for v, a, _ in teile for x in (v, a) if x) + f"concat=n={len(teile)}:v={int(bool(nv))}:a={int(ton)}" + "".join(f"[{x}]" for x in (nv, na) if x))
        k.v, k.a, k.dauer = nv, na, sum(d for *_, d in teile)
        return
    wechsel = {"ueberblenden": "fade", "wischen": "wipeleft", "schieben": "slideleft", "kreis": "circleopen", "aufloesen": "dissolve"}.get(wechsel, wechsel)
    if wechsel not in ("fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight", "wipeup", "wipedown", "slideleft", "slideright", "slideup", "slidedown",
                       "circleopen", "circleclose", "smoothleft", "smoothright", "zoomin", "pixelize", "radial"):
        raise Eingabefehler(_t("Diesen Übergang kenne ich nicht. Möglich: ueberblenden, wischen, schieben, kreis, aufloesen."))
    v, a, gesamt = teile[0]
    for v2, a2, d in teile[1:]:
        x = min(zahl(o, "duration", .7, .1, 5), gesamt / 2, d / 2)
        if v:
            nv = k.name("v")
            k.graph.append(f"[{v}][{v2}]xfade=transition={wechsel}:duration={x:.3f}:offset={gesamt - x:.3f}[{nv}]")
            v = nv
        if a:
            na = k.name("a")
            k.graph.append(f"[{a}][{a2}]acrossfade=d={x:.3f}[{na}]")
            a = na
        gesamt += d - x
    k.v, k.a, k.dauer = v, a, gesamt


async def _collage(k: Kette, o: dict, dateien: list[Path]):
    """Mehrere Bilder zu einem: nebeneinander, untereinander oder als Raster."""
    await k.festhalten()
    lage, luecke = _schlicht(o.get("layout") or "nebeneinander"), int(zahl(o, "gap", 0, 0, 200))
    grund = farbe(o.get("color"), "white")
    ziel = k.ordner / f"collage{k.name()}.png"

    def bauen() -> tuple[int, int]:
        from PIL import Image, ImageOps
        bilder = []
        for p in (k.quelle, *dateien):
            with Image.open(p) as im:
                bilder.append(ImageOps.exif_transpose(im).convert("RGBA"))
        if lage.startswith(("raster", "grid")):
            sp = math.ceil(math.sqrt(len(bilder)))
            ze = math.ceil(len(bilder) / sp)
            zb, zh = min(1200, bilder[0].width), min(1200, bilder[0].height)
            bilder = [ImageOps.fit(b, (zb, zh), Image.LANCZOS) for b in bilder]
            groesse = (sp * zb + (sp + 1) * luecke, ze * zh + (ze + 1) * luecke)
            wo = [(luecke + i % sp * (zb + luecke), luecke + i // sp * (zh + luecke)) for i in range(len(bilder))]
        else:
            unter = lage.startswith("unter")
            mass = min(2160, max(b.width if unter else b.height for b in bilder))
            bilder = [b.resize((mass, max(1, round(b.height * mass / b.width))) if unter else (max(1, round(b.width * mass / b.height)), mass), Image.LANCZOS) for b in bilder]
            wo, p = [], luecke
            for b in bilder:
                wo.append((luecke, p) if unter else (p, luecke))
                p += (b.height if unter else b.width) + luecke
            groesse = (mass + 2 * luecke, p) if unter else (p, mass + 2 * luecke)
        if groesse[0] * groesse[1] > 120_000_000:
            raise Eingabefehler(_t("Die Collage würde riesig – bitte weniger oder kleinere Bilder nehmen."))
        alles = Image.new("RGBA", groesse, grund)
        for b, xy in zip(bilder, wo):
            alles.alpha_composite(b, xy)
        alles.save(ziel, compress_level=1)
        return groesse
    k.b, k.h = await asyncio.to_thread(bauen)
    k._neu(ziel, Sonde("image", 0, k.b, k.h, 0, True))


@schritt("resize", "groesse", fuer=SICHTBAR)
def _resize(k: Kette, o: dict):
    if f := next((o[n] for n in ("factor", "width", "height") if o.get(n) and (n == "factor" or str(o[n]).strip().endswith("%"))), None):
        f = zahl({"op": "resize", "factor": f}, "factor", 1, .01, 10)
        b, h = k.b * f, k.h * f
    else:
        b, h = zahl(o, "width", 0, 0), zahl(o, "height", 0, 0)
    if not b and not h:
        raise Eingabefehler(_t("Für die neue Größe bitte Breite oder Höhe angeben."))
    b, h = b or h * k.b / k.h, h or b * k.h / k.b
    if max(b, h) > 8192:
        raise Eingabefehler(_t("Größer als 8192 Pixel geht nicht."))
    k._groesse(round(b), round(h))


@schritt("crop", "zuschneiden", fuer=SICHTBAR)
def _crop(k: Kette, o: dict):
    if o.get("aspect"):
        m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*[:x/]\s*(\d+(?:[.,]\d+)?)\s*", {"quadrat": "1:1", "hochkant": "9:16", "quer": "16:9"}.get(_schlicht(o["aspect"]), str(o["aspect"])))
        if not m or not float(m[1].replace(",", ".")) or not float(m[2].replace(",", ".")):
            raise Eingabefehler(_t("Das Seitenverhältnis bitte so angeben: 16:9, 9:16 oder 1:1."))
        v = float(m[1].replace(",", ".")) / float(m[2].replace(",", "."))
        w, h = min(k.b, k.h * v), min(k.h, k.b / v)
    else:
        w, h = zahl(o, "w", zahl(o, "width", k.b), 1, k.b), zahl(o, "h", zahl(o, "height", k.h), 1, k.h)
    w, h = max(2, round(w)), max(2, round(h))
    if o.get("x") in (None, "") and o.get("y") in (None, ""):
        p = _schlicht(o.get("pos"))
        x = 0 if re.search("links|left", p) else k.b - w if re.search("rechts|right", p) else (k.b - w) // 2
        y = 0 if re.search("oben|top", p) else k.h - h if re.search("unten|bottom", p) else (k.h - h) // 2
    else:
        x, y = int(zahl(o, "x", 0, 0, k.b - w)), int(zahl(o, "y", 0, 0, k.h - h))
    k.vf(f"crop={w}:{h}:{x}:{y}")
    k.b, k.h = w, h


@schritt("rotate", "drehen", fuer=SICHTBAR)
def _rotate(k: Kette, o: dict):
    grad = zahl(o, "deg", 90) % 360
    if grad in (90, 180, 270):
        k.vf({90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[int(grad)])
        if grad != 180:
            k.b, k.h = k.h, k.b
    elif grad:
        r = math.radians(grad)
        b, h = (math.ceil((k.b * abs(math.cos(r)) + k.h * abs(math.sin(r))) / 2) * 2, math.ceil((k.b * abs(math.sin(r)) + k.h * abs(math.cos(r))) / 2) * 2)
        bild = k.art == "image"
        k.vf("format=rgba" if bild else "null", f"rotate={r:.6f}:ow={b}:oh={h}:c={_ff(farbe(o.get('color'), 'black@0' if bild else 'black'))}")
        k.b, k.h = b, h


@schritt("flip", "spiegeln", fuer=SICHTBAR)
def _flip(k: Kette, o: dict):
    k.vf("vflip" if _schlicht(o.get("dir") or "h").startswith(("v", "o", "u")) else "hflip")


FILTERS = {"grau": "hue=s=0", "schwarzweiss": "hue=s=0", "sepia": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131",
           "invertieren": "negate", "unscharf": "boxblur=6:1", "weich": "boxblur=2:1", "scharf": "unsharp=5:5:1.2", "vignette": "vignette=PI/4",
           "warm": "colorbalance=rs=.12:gs=.04:bs=-.1", "kalt": "colorbalance=rs=-.1:gs=0:bs=.12", "kraeftig": "eq=saturation=1.5:contrast=1.1",
           "blass": "eq=saturation=0.6", "hell": "eq=brightness=0.08", "dunkel": "eq=brightness=-0.08", "kontrast": "eq=contrast=1.3",
           "spiegeln": "hflip", "kopfueber": "vflip", "pixel": "", "film": "noise=alls=9:allf=t,eq=contrast=1.08:saturation=.88,vignette=PI/5"}


@schritt("filter", fuer=SICHTBAR)
def _filter(k: Kette, o: dict):
    namen = [x for x in re.split(r"[,+;\s]+", _schlicht(o.get("name"))) if x]
    if not namen or any(n not in FILTERS for n in namen):
        raise Eingabefehler(_t("Diesen Filter gibt es nicht. Möglich: {liste}", liste=", ".join(FILTERS)))
    alpha = ""
    if k.art == "image":  # durchsichtige Stellen bleiben durchsichtig: Die meisten Filter kennen nur Farben
        farbig, maske, alpha = k.name(), k.name(), k.name()
        k.graph += [f"[{k.v}]format=rgba,split[{farbig}][{maske}]", f"[{maske}]alphaextract[{alpha}]"]
        k.v = farbig
        k.vf("format=rgb24")
    for n in namen:
        k.vf(FILTERS[n] or f"scale={max(1, k.b // 14)}:{max(1, k.h // 14)}:flags=area,scale={k.b}:{k.h}:flags=neighbor")
        if alpha and n in ("spiegeln", "kopfueber"):
            k.graph.append(f"[{alpha}]{FILTERS[n]}[{alpha}{n[0]}]")
            alpha += n[0]
    if alpha:
        neu = k.name("v")
        k.graph.append(f"[{k.v}][{alpha}]alphamerge[{neu}]")
        k.v = neu


@schritt("stabilize", "stabilisieren", "entwackeln", fuer=("video",))
def _stabilize(k: Kette, o: dict):
    k.vf("deshake=rx=48:ry=48:edge=mirror")


_FEIN = {"image": ":format=rgb", "video": ""}  # bei Bildern volle Farbauflösung und Durchsichtigkeit behalten


def _drauf(k: Kette, bild, o: dict):
    """Ein fertiges durchsichtiges Bild über alles legen; mit start/end nur eine Zeit lang, dann sanft ein- und ausgeblendet."""
    p, neu = k.ordner / f"auf{k.name()}.png", k.name("v")
    bild.save(p, compress_level=1)
    if k.art == "video" and (o.get("start") not in (None, "") or o.get("end") not in (None, "")):
        a, e = max(0.0, zeit(o.get("start"))), min(k.dauer or 1e6, zeit(o.get("end"), k.dauer or 1e6))
        if e <= a:
            raise Eingabefehler(_t("Der Text muss später enden als er beginnt."))
        n, m, x = k.eingang(p, "-loop", "1", "-framerate", f"{k.fps:g}", "-t", f"{e:.3f}"), k.name(), min(.35, (e - a) / 3)
        k.graph += [f"[{n}:v:0]format=rgba,fade=t=in:st={a:.3f}:d={x:.3f}:alpha=1,fade=t=out:st={e - x:.3f}:d={x:.3f}:alpha=1[{m}]",
                    f"[{k.v}][{m}]overlay=0:0:enable='between(t,{a:.3f},{e:.3f})':eof_action=pass[{neu}]"]
    else:
        k.graph.append(f"[{k.v}][{k.eingang(p)}:v:0]overlay=0:0{_FEIN[k.art]}[{neu}]")
    k.v = neu


@schritt("text", "titel", "untertitel", fuer=SICHTBAR)
async def _text(k: Kette, o: dict):
    if not str(o.get("text") or "").strip():
        raise Eingabefehler(_t("Welcher Text soll drauf? („text“ fehlt)"))
    _drauf(k, await asyncio.to_thread(textbild, str(o["text"])[:1000], k.b, k.h, o.get("pos"), o.get("size"), o.get("color"), bool(o.get("box"))), o)


@schritt("overlay", "logo", "wasserzeichen", fuer=SICHTBAR)
async def _overlay(k: Kette, o: dict):
    f = _datei(o.get("file"), "overlay")
    s = await sonde(f)
    if not s.bild or not s.breite:
        raise Eingabefehler(_t("Zum Drüberlegen bitte ein Bild oder Video angeben."))
    b = max(2, round(k.b * zahl(o, "scale", .2, .01, 1)))
    h = max(2, round(b * s.hoehe / s.breite))
    if h > k.h:
        b, h = max(2, round(b * k.h / h)), k.h
    x, y = ort(o.get("pos"), k.b, k.h, b, h, "unten-rechts")
    n, m, neu, deck = k.eingang(f), k.name(), k.name("v"), zahl(o, "opacity", 1, 0, 1)
    k.graph += [f"[{n}:v:0]scale={b}:{h}:flags=lanczos,format=rgba" + (f",colorchannelmixer=aa={deck:.3f}" if deck < 1 else "") + f"[{m}]",
                f"[{k.v}][{m}]overlay={x}:{y}:eof_action={'repeat' if s.art == 'image' else 'pass'}{_FEIN[k.art]}[{neu}]"]
    k.v = neu


@schritt("border", "rahmen", fuer=SICHTBAR)
def _border(k: Kette, o: dict):
    s = int(zahl(o, "size", 20, 1, 1000))
    k.b, k.h = k.b + 2 * s, k.h + 2 * s
    k.vf(f"pad={k.b}:{k.h}:{s}:{s}:color={_ff(farbe(o.get('color')))}")


@schritt("gif", fuer=("video",))
def _gif(k: Kette, o: dict):
    b = int(zahl(o, "width", min(480, k.b), 16, 1280))
    k.fps = zahl(o, "fps", 12, 1, 30)
    k.vf(f"fps={k.fps:g}")
    k._groesse(b, round(b * k.h / k.b))
    k.a, k.endung = "", ".gif"


@schritt("frame", "standbild", fuer=("video",))
async def _frame(k: Kette, o: dict):
    t = min(max(0.0, zeit(o.get("time"))), max(0.0, k.dauer - .1)) if k.dauer else max(0.0, zeit(o.get("time")))
    if not k.graph and len(k.ein[0]) == 2:
        k.ein[0] = ["-ss", f"{t:.3f}", *k.ein[0]]
    else:
        k.vf(f"trim=start={t:.3f}", "setpts=PTS-STARTPTS")
    k.a, k.art, k.endung = "", "image", ".png"
    k.vf("null")
    await k.festhalten()


@schritt("compress", "verkleinern")
def _compress(k: Kette, o: dict):
    k.stufe = {"high": "hoch", "medium": "mittel", "low": "niedrig"}.get(_schlicht(o.get("quality")), _schlicht(o.get("quality")) or "mittel")
    if k.stufe not in ("hoch", "mittel", "niedrig"):
        raise Eingabefehler(_t("Qualität beim Verkleinern: hoch, mittel oder niedrig."))
    if k.art == "image" and k.endung not in (".jpg", ".jpeg", ".webp"):
        k.endung = ".webp" if k.endung == ".png" else ".jpg"  # in diesen Formaten werden Fotos wirklich klein
    elif k.endung in (".wav", ".flac"):
        k.endung = ".mp3"


@schritt("convert", "umwandeln")
async def _convert(k: Kette, o: dict):
    e = "." + _schlicht(o.get("format")).strip(". ")
    e = {".jpeg": ".jpg", ".tiff": ".tif", ".aac": ".m4a", ".m4v": ".mp4"}.get(e, e)
    if k.art == "video" and e in ZIELE["audio"]:
        _nur_ton(k, o)
    elif k.art == "video" and e in ZIELE["image"]:
        await _frame(k, {"op": "frame", "time": o.get("time")})
    if e not in ZIELE[k.art]:
        raise Eingabefehler(_t("Das lässt sich nicht in „{f}“ umwandeln. Möglich: {liste}", f=e.strip("."), liste=", ".join(x[1:] for x in ZIELE[k.art])))
    k.endung = e


# ------------------------------------------------------------------ Alles zusammen
async def bearbeiten(datei: Path, schritte: list, ordner: Path, ki=None) -> Path:
    """Schritte der Reihe nach anwenden → fertige Datei in `ordner`. ki(bild, schritt) → Bild: für den Schritt „ki“."""
    if not datei.is_file() or not art(datei):
        raise Eingabefehler(_t("Bitte eine vorhandene Bild-, Musik- oder Videodatei angeben."))
    if not isinstance(schritte, list) or not schritte:
        raise Eingabefehler(_t("Es sind keine Bearbeitungsschritte angegeben."))
    s = await sonde(datei)
    if not s.bild and not s.ton:
        raise Eingabefehler(_t("In dieser Datei ist weder Bild noch Ton – vielleicht ist sie beschädigt."))
    quelle = datei
    if s.art == "video" and not s.bild:
        s.art = "audio"
    elif s.art == "image":  # erst geraderücken (Handyfotos), dann rechnen – die Ausgabe schreibt am Ende _bild_speichern
        quelle = ordner / "bild.png"
        try:
            await asyncio.to_thread(_als_png, datei, quelle)
        except Exception:
            swallowed()
            quelle = datei
    k = Kette(quelle, s, ordner)
    if s.art == "image":
        k.endung = datei.suffix.lower() if datei.suffix.lower() in (*ZIELE["image"], ".jpeg", ".tiff") else ".png"
    for i, o in enumerate(schritte[:30], 1):
        if not isinstance(o, dict):
            raise Eingabefehler(_t("Schritt {n} ist keine gültige Angabe.", n=i))
        name = _schlicht(o.get("op")).replace("-", "_").replace(" ", "_")
        if name in ("ki", "ai"):
            if k.art != "image" or not ki:
                raise Eingabefehler(_t("KI-Bearbeitung geht nur bei Bildern."))
            neu = await ki(await k.festhalten(), o)
            eigen = ordner / f"ki{k.name()}.png"
            await asyncio.to_thread(_als_png, neu, eigen)
            k._neu(eigen, await sonde(eigen))
            continue
        fn, fuer = SCHRITTE.get(name, (None, ()))
        if not fn:
            raise Eingabefehler(_t("Den Schritt „{s}“ gibt es nicht.", s=str(o.get("op"))[:40]))
        if k.art not in fuer:
            raise Eingabefehler(_t("„{s}“ geht nicht bei {art}.", s=name, art=_t(_MEHRZAHL[k.art])))
        r = fn(k, {**o, "op": name})
        if asyncio.iscoroutine(r):
            await r
    fertig = await k.fertig()
    if k.stufe and len(schritte) == 1 and fertig.stat().st_size >= datei.stat().st_size:  # war schon kleiner, als wir es hinbekommen
        fertig = ordner / f"original{datei.suffix.lower()}"
        shutil.copyfile(datei, fertig)
    return fertig


def _als_png(quelle: Path, ziel: Path):
    from PIL import Image, ImageOps
    with Image.open(quelle) as im:
        im = ImageOps.exif_transpose(im)
        durchsichtig = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        im.convert("RGBA" if durchsichtig else "RGB").save(ziel, compress_level=1)
