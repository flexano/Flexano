"""Kreativ-Studio: Wer erstellt (Text-KI oder Spezial-KI), Bilder/Videos mit JEDER Text-KI, Bearbeiten von Bildern, Musik und Videos.

• Text-KI zeichnet Bilder (SVG → PNG) und programmiert Animationen (→ MP4) – geht mit Nemotron, Claude, Llama … genauso.
• Spezial-KIs (Pollinations, Gemini/Lyria, NVIDIA, OpenAI, Meshy) bleiben wählbar – als Standard oder nur für einen Auftrag.
• media_edit: schneiden, kürzen, Tempo, Musik drunter, zusammenfügen, Text, Logo, Filter, GIF, Collage … (rechnet schnitt.py)
  und KI-Bildbearbeitung.
"""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import base64
import contextvars
import io
import json
import math
import re
import tempfile
import time
from pathlib import Path

from . import probelauf, schnitt, store
from .config import settings
from .i18n import t as _t
from .tools import S, tool

CREATOR: contextvars.ContextVar[str] = contextvars.ContextVar("creator", default="")  # einmalig gewähltes Text-Modell
FORCE: contextvars.ContextVar[dict] = contextvars.ContextVar("force", default={})  # [provider=…] [mode=…] [model=…] aus der Nachricht


def directives(text: str) -> dict:
    """„Erstelle ein Bild [provider=text_ki] [model=…]: …“ → {"provider": "text_ki", "model": "…"} (vom „+“-Menü gesetzt)."""
    return {k.lower(): v.strip() for k, v in re.findall(r"\[(provider|mode|model)=([^\]\s]{1,80})\]", text or "", re.I)}


# ================================================================== Wer erstellt?
def creator_models() -> list[str]:
    """Text-Modell für Baupläne (3D, Spiele, SVG-Bilder, Animationen, Musik): einmalig > Einstellung > automatisch (Code-Route)."""
    from .agent import _usable
    from .devkit import _models
    first = [m for m in (CREATOR.get(), settings.get("media.text_model") or "") if m]
    return list(dict.fromkeys(_usable(first) + _models()))


def all_text_models() -> list[str]:
    from .agent import _usable
    refs = []
    for k in ("free_main", "free_fast", "premium", "local", "vision"):
        refs += settings.get(f"models.{k}") or []
    for v in (settings.get("models.routes") or {}).values():
        refs += v or []
    return list(dict.fromkeys(_usable(refs)))


def engines() -> dict:
    from . import media, modell3d
    out = {k: media.available(k) for k in media.ORDER}
    out["model3d"] = [{"id": "code", "label": _t("Text-KI baut nach Bauplan (jede KI)"), "ready": True, "note": ""},
                      {"id": "meshy", "label": _t("Meshy (Spezial-KI für 3D)"), "ready": bool(modell3d.meshy_key()), "note": _t("Schlüssel „Meshy“ im Tresor")}]
    return out


async def _ask(system: str, user: str) -> str:
    from . import devkit
    return await devkit._ask(system, user, "kreativ")


# ================================================================== Bilder: Text-KI zeichnet SVG
SVG_RULES = """Du bist Illustrator. Zeichne das gewünschte Bild als EIN vollständiges SVG (viewBox="0 0 {w} {h}", width="{w}" height="{h}").
Nutze Verläufe (linearGradient/radialGradient), Formen, Pfade, Schatten (filter), Ebenen von hinten nach vorne, stimmige Farben.
Detailreich und schön – wie eine gute Vektor-Illustration. Text nur, wenn gewünscht (font-family="Arial, sans-serif").
Keine externen Bilder/Schriften/Skripte. Antworte NUR mit dem SVG in EINEM ```svg Block."""


async def _svg_malen(svg: str, w: int, h: int) -> bytes:
    """SVG → PNG im unsichtbaren Browser. ValueError: Das SVG ist kaputt."""
    with tempfile.TemporaryDirectory(prefix="flexano-bild-") as d:
        (Path(d) / "bild.svg").write_text(svg, "utf-8")
        (Path(d) / "s.html").write_text(f'<body style="margin:0;background:#fff"><img id="i" src="bild.svg" width="{w}" height="{h}">', "utf-8")
        async with probelauf.offen(Path(d)) as buehne:
            fehler = None
            for _ in range(3):  # der unsichtbare Browser verweigert selten ein Bildschirmfoto → frische Seite, nochmal
                seite = await buehne.seite(w, h)
                await seite.goto(buehne.adresse + "s.html", wait_until="load")
                if not await seite.evaluate("document.getElementById('i').naturalWidth > 0"):
                    raise ValueError("Das SVG ist kaputt und lässt sich nicht anzeigen.")
                try:
                    return await seite.screenshot(type="png", animations="disabled")
                except Exception as e:
                    fehler = e
                    await asyncio.sleep(0.4)
            raise RuntimeError(_t("Das Bild ließ sich nicht aufnehmen: {e}", e=str(fehler)[:200]))


async def svg_image(prompt: str, w: int = 1024, h: int = 1024) -> Path:
    from . import ablage, media
    w, h = max(64, min(2048, int(w))), max(64, min(2048, int(h)))
    err = ""
    for _ in range(3):
        txt = await _ask(SVG_RULES.format(w=w, h=h), f"BILD: {prompt}" + (f"\n\nLetzter Versuch war fehlerhaft: {err}" if err else ""))
        m = re.search(r"(<svg[\s\S]*</svg>)", txt or "", re.I)
        if not m:
            err = "Kein vollständiges SVG gefunden (es muss mit </svg> enden)."
            continue
        svg = re.sub(r"<script[\s\S]*?</script>", "", m[1], flags=re.I)
        if "xmlns=" not in svg[:400]:
            svg = svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
        try:
            png = await _svg_malen(svg, w, h)
        except ValueError as e:
            err = str(e)
            continue
        out = await asyncio.to_thread(media.ablegen, "image", prompt, "png", png)
        ablage.write_text(out.with_suffix(".svg"), svg)
        return out
    raise RuntimeError(_t("Die Text-KI konnte das Bild nicht zeichnen: {e}", e=err))


# ================================================================== Video: Text-KI programmiert eine Animation, Flexano nimmt sie auf
ANIM_RULES = """Du bist Motion-Designer. Programmiere das gewünschte Video als Animation in EINER HTML-Datei mit <canvas> 1280×720
(oder CSS/SVG-Animation), Dauer genau {s} Sekunden, startet sofort von selbst und läuft flüssig (requestAnimationFrame, Zeit
über performance.now()). Szenen, Kamerafahrten, Text-Einblendungen, Partikel, Übergänge – lebendig und schön, keine leere Fläche.
Keine externen Dateien, Bilder, Schriften oder Bibliotheken (Schrift: Arial, sans-serif). Kein Ton.
Antworte NUR mit dem HTML in EINEM ```html Block."""

# Die Zeit der Seite läuft nur weiter, wenn Flexano es sagt. So ist jedes einzelne Bild fertig gezeichnet, bevor es aufgenommen wird,
# und das Video ist flüssig und scharf – egal, wie schnell dieser PC ist.
_UHR = r"""(() => {
  let t = 0, nr = 0; const bilder = new Map(), wecker = new Map(), Zeit = Date, anfang = Zeit.now(), fehler = window.__fehler = [];
  const ruf = (f, ...a) => { try { typeof f === 'function' ? f(...a) : (0, eval)(f) } catch (e) { fehler.push(String(e && e.message || e)) } };
  window.addEventListener('error', e => fehler.push(e.message));
  window.requestAnimationFrame = f => { bilder.set(++nr, f); return nr }; window.cancelAnimationFrame = i => { bilder.delete(i) };
  const stellen = (f, ms, oft, a) => { wecker.set(++nr, { f, um: t + Math.max(0, +ms || 0), oft: oft ? Math.max(4, +ms || 4) : 0, a }); return nr };
  window.setTimeout = (f, ms, ...a) => stellen(f, ms, false, a); window.setInterval = (f, ms, ...a) => stellen(f, ms, true, a);
  window.clearTimeout = window.clearInterval = i => { wecker.delete(i) };
  Performance.prototype.now = () => t;
  window.Date = class extends Zeit { constructor(...a) { a.length ? super(...a) : super(anfang + t) } static now() { return anfang + t } };
  const weiter = ziel => {
    for (let i = 0; i < 5000; i++) {
      let n = null; for (const e of wecker) if (e[1].um <= ziel && (!n || e[1].um < n[1].um)) n = e;
      if (!n) break;
      t = Math.max(t, n[1].um); n[1].oft ? n[1].um += n[1].oft : wecker.delete(n[0]); ruf(n[1].f, ...n[1].a);
    }
    t = ziel; const jetzt = [...bilder.values()]; bilder.clear(); for (const f of jetzt) ruf(f, t);
    for (const a of document.getAnimations()) { if (a.__ab === undefined) { a.__ab = t; try { a.pause() } catch (e) {} } try { a.currentTime = t - a.__ab } catch (e) {} }
    for (const s of document.querySelectorAll('svg')) if (s.setCurrentTime) { s.pauseAnimations(); s.setCurrentTime(t / 1000) }
  };
  window.__weiter = (bis, schritte) => { for (let i = schritte - 1; i >= 0; i--) weiter(bis - i * 1000 / 60); return fehler.slice(0, 3) };
})()"""
_LAENGSTENS = 240  # so viele Sekunden darf die Aufnahme dauern – sonst weniger Bilder je Sekunde
_HAENGT = 30       # so lange darf ein einzelnes Bild brauchen, dann steckt die Seite in einer Endlosschleife


async def _aufnehmen(html: str, sekunden: int, ordner: Path, melden=None) -> Path:
    """Animation Bild für Bild aufnehmen → stummes MP4. ValueError: Die Animation taugt nichts (Grund für die KI)."""
    seite_html = "<style>:where(html,body){margin:0;padding:0;overflow:hidden;background:#000}</style>\n" + html
    if m := re.match(r"\s*<!doctype[^>]*>", html, re.I):  # der Doctype muss ganz vorne bleiben
        seite_html = m[0] + seite_html.replace(m[0], "", 1)
    (ordner / "a.html").write_text(seite_html, "utf-8")
    async with probelauf.offen(ordner) as buehne:
        async def oeffnen():
            seite = await buehne.seite(1280, 720, _UHR)
            fehler: list[str] = []
            seite.on("pageerror", lambda e: fehler.append(str(e)))

            async def warte(was):
                try:
                    return await asyncio.wait_for(was, _HAENGT)
                except asyncio.TimeoutError:
                    raise ValueError("Die Seite hängt – darin ist eine Endlosschleife.") from None
            await warte(seite.goto(buehne.adresse + "a.html", wait_until="load", timeout=0))
            cdp = await warte(seite.context.new_cdp_session(seite))

            async def foto(ms: float, schritte: int, guete: int) -> bytes:
                fehler.extend(await warte(seite.evaluate("([bis, n]) => __weiter(bis, n)", [ms, schritte])))
                if fehler:
                    raise ValueError("JavaScript-Fehler: " + fehler[0][:300])
                return base64.b64decode((await warte(cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": guete, "optimizeForSpeed": True})))["data"])
            return seite, foto
        # Erst im Schnelldurchlauf nachsehen, ob sich überhaupt etwas bewegt – eine schlechte Animation geht so nach einer Sekunde zurück
        seite, foto = await oeffnen()
        await asyncio.to_thread(_pruefe_bilder, [await foto(k * sekunden * 1000 / 7, 12, 50) for k in range(1, 8)])
        await seite.context.close()
        fps, je_bild = 30, 0.0
        while True:
            seite, foto = await oeffnen()
            anzahl, beginn, gesagt = sekunden * fps, time.monotonic(), time.monotonic()
            for i in range(anzahl):
                (ordner / f"b{i:05d}.jpg").write_bytes(await foto((i + 1) * 1000 / fps, 60 // fps, 93))
                if i == 7:
                    je_bild = (time.monotonic() - beginn) / 8
                    if fps > 15 and je_bild * anzahl > _LAENGSTENS:
                        break
                if melden and time.monotonic() - gesagt > 3:
                    gesagt = time.monotonic()
                    await melden(_t("Nehme die Animation auf … {p} %", p=round(100 * i / anzahl)))
            else:
                break
            fps = 20 if fps == 30 and je_bild * sekunden * 20 <= _LAENGSTENS else 15  # zu aufwendig für diesen PC → etwas weniger Bilder
            await seite.context.close()
    ziel = ordner / "stumm.mp4"
    await schnitt._ffmpeg("-framerate", str(fps), "-i", str(ordner / "b%05d.jpg"), "-vf", "scale=in_range=full:out_range=tv,format=yuv420p", "-c:v", "libx264", "-preset", "medium",
                          "-crf", "18", "-movflags", "+faststart", str(ziel))
    return ziel


def _pruefe_bilder(bilder: list[bytes]):
    from PIL import Image, ImageChops
    klein = []
    for b in bilder:
        with Image.open(io.BytesIO(b)) as im:
            klein.append(im.convert("RGB").resize((64, 36)))
    if all(max(hoch - tief for tief, hoch in im.getextrema()) < 6 for im in klein):
        raise ValueError("Die Animation zeigt nichts an.")
    if all(max(hoch for _, hoch in ImageChops.difference(a, b).getextrema()) < 3 for a, b in zip(klein, klein[1:])):
        raise ValueError("Die Animation bewegt sich nicht – sie muss von selbst starten und die ganze Zeit laufen.")


async def anim_video(prompt: str, seconds: int = 8, music: bool = True, melden=None) -> Path:
    from . import ablage, media
    seconds = max(2, min(60, int(seconds)))
    err = ""
    for _ in range(3):
        if melden:
            await melden(_t("Die Text-KI programmiert die Animation …"))
        txt = await _ask(ANIM_RULES.format(s=seconds), f"VIDEO: {prompt}" + (f"\n\nLetzter Versuch war fehlerhaft: {err}" if err else ""))
        m = re.search(r"```(?:html)?\s*\n(.*?)\n```", txt or "", re.S) or re.search(r"(<(?:!doctype|html|canvas|svg|style)[\s\S]*)", txt or "", re.I)
        html = (m[1] if m else "").strip()
        if "<" not in html:
            err = "Kein HTML gefunden."
            continue
        with tempfile.TemporaryDirectory(prefix="flexano-film-") as d:
            try:
                film = await _aufnehmen(html, seconds, Path(d), melden)
            except ValueError as e:
                err = str(e)
                continue
            if music:
                film = await media.mit_musik(film, f"Hintergrundmusik passend zu: {prompt}", seconds, Path(d))
            out = media.ablegen("video", prompt, "mp4", film)
        ablage.write_text(out.with_suffix(".html"), html)
        return out
    raise RuntimeError(_t("Die Text-KI konnte das Video nicht erstellen: {e}", e=err))


# ================================================================== Musik verstehen (Tempo, Lautstärke, Länge)
def _tempo(roh: bytes) -> dict:
    import array
    pcm = array.array("h")
    pcm.frombytes(roh[: len(roh) // 2 * 2])
    hop = 80  # 100 Werte pro Sekunde
    env = [math.sqrt(sum(x * x for x in pcm[i:i + hop:4]) / 20) for i in range(0, len(pcm) - hop, hop)]
    peak, info = max(env) or 1, {}
    info["lautstaerke"] = round(20 * math.log10(max(1e-6, sum(env) / len(env) / 32768)), 1)
    onset = [max(0.0, b - a) / peak for a, b in zip(env, env[1:])]
    best, bpm = 0.0, 0
    for lag in range(30, 101):  # 60–200 BPM
        s = sum(a * b for a, b in zip(onset, onset[lag:]))
        if s > best:
            best, bpm = s, round(6000 / lag)
    if bpm:
        while bpm < 70:
            bpm *= 2
        while bpm > 180:
            bpm //= 2
        info["bpm"] = bpm
    return info


async def audio_info(path: Path) -> dict:
    """Länge, Lautstärke und geschätztes Tempo (BPM) – ohne Zusatzpakete."""
    from .features import _run, ffmpeg_exe
    if not ffmpeg_exe():
        return {}
    s = await schnitt.sonde(path)
    info = {"seconds": s.dauer} if s.dauer else {}
    if s.ton:
        _, roh = await _run(ffmpeg_exe(), "-v", "error", "-nostdin", "-i", str(path), "-t", "90", "-ac", "1", "-ar", "8000", "-f", "s16le", "-", timeout=120)
        if len(roh) >= 16000:
            info.update(await asyncio.to_thread(_tempo, bytes(roh)))
    return info


# ================================================================== KI-Bildbearbeitung (Gemini / OpenAI)
def _ki_dienst(gewuenscht: str = "") -> str:
    from . import media
    d = gewuenscht or settings.get("media.image_edit") or ("gemini" if media._key("gemini") else "openai")
    return d if d in ("gemini", "openai") and media._key(d) else ""


def _handlich(bild: Path) -> bytes:
    """Zum Verschicken: höchstens 2048 Pixel, ohne Aufnahmeort und andere Angaben aus der Kamera."""
    from PIL import Image, ImageOps
    with Image.open(bild) as im:
        im = ImageOps.exif_transpose(im)
        im.thumbnail((2048, 2048))
        puffer = io.BytesIO()
        im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(puffer, "PNG")
        return puffer.getvalue()


async def ai_image_edit(bild: Path, schritt: dict) -> Path:
    from . import media
    wunsch, dienst = str(schritt.get("prompt") or "").strip(), _ki_dienst(str(schritt.get("engine") or "").lower())
    if not wunsch:
        raise ValueError(_t("Was soll an dem Bild geändert werden? („prompt“ fehlt)"))
    if not dienst:
        raise RuntimeError(_t("Für KI-Bildbearbeitung („mach den Himmel blau“) braucht es einen Gemini- oder OpenAI-Schlüssel (Modelle & Keys). "
                              "Ohne Schlüssel gehen alle normalen Bearbeitungen (zuschneiden, Filter, Text, Logo …)."))
    daten = await asyncio.to_thread(_handlich, bild)
    if dienst == "gemini":
        neu, _ = await media.gemini(settings.get("media.gemini_image_model") or "gemini-3.1-flash-image",
                                    [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(daten).decode()}}, {"text": wunsch}], ["IMAGE", "TEXT"])
    else:
        neu = await media.openai_bild("edits", data={"prompt": wunsch}, files={"image": ("bild.png", daten, "image/png")})
    ziel = bild.with_name(f"antwort-{bild.stem}.png")
    ziel.write_bytes(neu)
    return ziel


# ================================================================== Bearbeiten
async def edit(path: Path, ops: list, name: str = "") -> Path:
    from . import media
    with tempfile.TemporaryDirectory(prefix="flexano-edit-") as d:
        fertig = await schnitt.bearbeiten(Path(path), ops, Path(d), ki=ai_image_edit)
        art = {"image": "image", "audio": "music"}.get(schnitt.art(fertig), "video")
        ordner = media.media_dir(art).parent / "bearbeitet"
        out = await asyncio.to_thread(media.ablegen, art, name or Path(path).stem, fertig.suffix, fertig, ordner)
    store.log(f"Medien bearbeitet: {Path(path).name} → {out.name} ({', '.join(str(o.get('op')) for o in ops[:8] if isinstance(o, dict))})")
    return out


# ================================================================== Werkzeuge
@tool("media_edit", "media",
      "BEARBEITET Bilder, Musik und Videos (auch vom Nutzer angehängte) – Original bleibt unverändert, Ergebnis wird gezeigt. "
      "ops = Liste von Schritten, nacheinander, am besten alle auf einmal, z. B. [{op:'trim',start:'0:10',end:'0:45'},{op:'fade',in:1,out:2}]. Schritte: "
      "trim(start,end) · cut(start,end: Stück herausschneiden) · speed(factor) · volume(factor) · normalize · denoise(Rauschen weg) · bass/treble(gain) · echo · "
      "fade(in,out) · mute · extract_audio · reverse · pitch(semitones) · loop(times) · "
      "music(file,volume,start,replace,duck: Musik unterlegen; duck = leiser, wenn gesprochen wird) · "
      "concat(files, transition ueberblenden/wischen/schieben/kreis: anhängen, auch Bilder an Videos; bei Bildern Collage mit layout nebeneinander/untereinander/raster, gap) · "
      "resize(width,height,factor) · crop(aspect '9:16'/'1:1' oder x,y,w,h) · rotate(deg) · flip(dir h/v) · stabilize · filter(name: " + ", ".join(schnitt.FILTERS) + ") · "
      "text(text,pos oben/mitte/unten/oben-links…,size klein/mittel/gross/Pixel,color,box,start,end) · overlay(file,pos,scale,opacity: Logo/Wasserzeichen/Bild im Bild) · "
      "border(size,color) · gif(fps,width) · frame(time: Standbild) · compress(quality hoch/mittel/niedrig) · convert(format, auch pdf für Bilder) · "
      "ki(prompt: KI-Bildbearbeitung wie „mach den Himmel blau“, braucht Gemini/OpenAI).",
      {"path": S("Datei (Bild, Musik oder Video)"), "ops": {"type": "array", "items": {"type": "object"}, "description": "Schritte"},
       "name": S("Name für das Ergebnis (optional)")}, ["path", "ops"])
async def t_media_edit(a, ctx):
    from .tools import _path
    src, ops = _path(str(a["path"])), a.get("ops") or []
    if isinstance(ops, str):
        from .providers import repair_json
        ops = repair_json(ops)
    if isinstance(ops, dict):
        ops = [ops]
    if not isinstance(ops, list) or not all(isinstance(o, dict) for o in ops):
        return 'ops muss eine Liste von Schritten sein, z. B. [{"op": "trim", "start": 0, "end": 30}].'
    ops = [{**o, **({"file": str(_path(str(o["file"])))} if o.get("file") else {}),
            **({"files": [str(_path(str(f))) for f in (o["files"] if isinstance(o["files"], list) else [o["files"]])]} if o.get("files") else {})} for o in ops]
    ki = next((o for o in ops if str(o.get("op")).lower() in ("ki", "ai")), None)
    if ki and (dienst := _ki_dienst(str(ki.get("engine") or "").lower())) and not settings.get("media.image_edit") and ctx is not None:
        wer = {"gemini": "Google", "openai": "OpenAI"}[dienst]
        if not (ctx.approve and await ctx.approve("media_edit", _t("„{d}“ zum Bearbeiten an {wer} schicken: {was}\nDas kostet dort je nach Konto ein paar Cent.",
                                                                    d=src.name, wer=wer, was=str(ki.get("prompt") or "")[:300]), a)):
            return "Der Nutzer möchte das Bild nicht verschicken. Biete normale Bearbeitungen an (Filter, zuschneiden, Text …)."
    if ctx is not None:
        await ctx.emit({"type": "status", "text": _t("Bearbeite „{n}“ …", n=src.name)})
    try:
        out = await edit(src, ops, str(a.get("name") or ""))
    except Exception as e:
        return f"Bearbeiten ging nicht: {e}"
    try:
        from . import viewer
        await viewer.show({"path": str(out), "title": _t("Bearbeitet: {n}", n=src.name)}, ctx)
    except Exception:
        swallowed()
    s = await schnitt.sonde(out)
    info = [f"{int(s.dauer // 60)}:{int(s.dauer % 60):02d} Min."] if s.dauer else []
    info += [f"{s.breite}×{s.hoehe}"] if s.bild and s.breite else []
    return f"✅ Fertig: {out} ({', '.join([*info, f'{out.stat().st_size / 1e6:.1f} MB'])})"


@tool("media_info", "media", "Infos zu einer Bild-, Musik- oder Videodatei: Länge, Größe, Tempo (BPM), Lautstärke, Tonspur.",
      {"path": S("Datei")}, ["path"])
async def t_media_info(a, ctx):
    from .tools import _path
    p = _path(str(a["path"]))
    if not p.is_file():
        from . import dateien
        return dateien.fehlt(p)
    k, s = schnitt.art(p), await schnitt.sonde(p)
    out = {"datei": p.name, "art": {"image": "Bild", "audio": "Musik/Audio", "video": "Video"}.get(k, "?"), "groesse_mb": round(p.stat().st_size / 1e6, 2)}
    if s.bild and s.breite:
        out["pixel"] = f"{s.breite}×{s.hoehe}"
    if k in ("audio", "video"):
        out.update(await audio_info(p))
        if k == "video":
            out.update({"ton": s.ton, "bilder_pro_sekunde": round(s.fps, 2)})
    return json.dumps(out, ensure_ascii=False)


# ================================================================== „model“ (einmalig anderes Text-Modell) für alle Kreativ-Werkzeuge
CREATIVE = ("model3d_create", "project_build", "image_generate", "music_create", "video_create", "feature_build")


KIND_OF = {"image_generate": "image", "music_create": "music", "video_create": "video"}


def _forced(name: str, a: dict) -> dict:
    """Was der Nutzer im „+“-Menü für DIESE Nachricht gewählt hat, gilt – auch wenn die KI es vergisst."""
    f = FORCE.get() or {}
    if not f:
        return a
    a = dict(a)
    if f.get("model"):
        a["model"] = f["model"]
    if name in KIND_OF and f.get("provider"):
        from . import media
        if f["provider"] in media.ORDER[KIND_OF[name]]:
            a["provider"] = f["provider"]
    if name == "model3d_create" and f.get("mode") in ("code", "meshy"):
        a["mode"] = f["mode"]
    return a


def _with_model():
    from .tools import TOOLS
    import importlib
    for m in ("tools_extra", "projekte", "modell3d", "featurebau"):  # Werkzeuge zuerst anmelden – egal, wer studio zuerst lädt
        try:
            importlib.import_module("." + m, __package__)
        except Exception:
            swallowed()
    for n in CREATIVE:
        t = TOOLS.get(n)
        if not t or getattr(t.fn, "_creator", False):
            continue
        t.parameters["properties"]["model"] = S("Nur auf ausdrücklichen Wunsch: anderes Text-Modell für diesen einen Auftrag, z. B. "
                                                "'anthropic:claude-sonnet-5-6' (Liste: Galerie & Medien → Wer erstellt?)")
        orig = t.fn

        async def fn(a, ctx, _orig=orig, _name=n):
            a = _forced(_name, a)
            tok = CREATOR.set(str(a.get("model") or "")) if a.get("model") else None
            try:
                return await _orig({k: v for k, v in a.items() if k != "model"}, ctx)
            finally:
                if tok:
                    CREATOR.reset(tok)
        fn._creator = True
        t.fn = fn


_with_model()
