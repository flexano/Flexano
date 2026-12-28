"""Bilder, Musik und Videos erstellen – mit mehreren Anbietern und automatischer Auswahl.

Reihenfolge je Medienart einstellbar (media.image / media.music / media.video). „auto“ probiert der Reihe nach, was mit den
vorhandenen Keys geht. Wer gerade nicht kann (Limit, gesperrt, abgeschaltet), wird eine Weile übersprungen. Am Ende stehen Wege,
die immer gehen: Die Text-KI zeichnet oder komponiert, Flexano spielt die Noten und schneidet das Video selbst.
"""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import base64
import io
import math
import random
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import ablage, klang, providers
from .config import settings
from .i18n import reply_language, t as _t
from .providers import ProviderError

KIND_DIR = {"image": "bilder", "music": "musik", "video": "videos"}
ORDER = {
    "image": ["pollinations", "nvidia", "pollinations_key", "gemini", "openai", "text_ki"],
    "music": ["pollinations_key", "gemini", "lokal"],
    "video": ["pollinations_key", "lokal", "text_ki"],
}
LABEL = {"pollinations": "Pollinations", "pollinations_key": "Pollinations mit Key", "nvidia": "NVIDIA FLUX", "gemini": "Google Gemini / Lyria",
         "openai": "OpenAI", "lokal": "Lokal (auf deinem PC)", "text_ki": "Text-KI (jedes Modell)"}
LABEL_KIND = {("music", "lokal"): "Text-KI komponiert (jedes Modell, lokal)", ("video", "lokal"): "Diashow aus KI-Bildern + Musik",
              ("image", "text_ki"): "Text-KI zeichnet (SVG, jedes Modell)", ("video", "text_ki"): "Text-KI animiert (jedes Modell)"}
KOSTET = {("image", "gemini"), ("image", "openai"), ("music", "gemini")}  # nie von allein: nur wenn so eingestellt oder ausdrücklich gewünscht
GRATIS_PAUSE = 45      # Pollinations ohne Key: ein Bild alle 45 Sekunden
GRATIS_FLAECHE = 768 * 768


# ------------------------------------------------------------------ Ablegen
def media_dir(kind: str) -> Path:
    d = Path(settings.get("tools.workdir")) / "medien" / KIND_DIR[kind]
    d.mkdir(parents=True, exist_ok=True)
    return d


def ablegen(kind: str, titel: str, endung: str, inhalt: bytes | Path, ordner: Path | None = None) -> Path:
    """Fertige Datei in die Galerie legen. Nichts wird überschrieben, und halbfertige Dateien tauchen dort nie auf."""
    slug = re.sub(r"[\W_]+", "-", titel.lower())[:40].strip("-") or kind
    ziel = ablage.freier_platz(ordner or media_dir(kind), f"{time.strftime('%Y%m%d-%H%M%S')}_{slug}.{endung.lstrip('.')}")
    try:
        if isinstance(inhalt, bytes):
            ablage.write_bytes(ziel, inhalt)
        else:
            shutil.move(str(inhalt), ziel)
    except BaseException:
        ziel.unlink(missing_ok=True)
        raise
    return ziel


def _bildart(daten: bytes) -> str:
    """„jpg“, „png“, „webp“ – oder „“, wenn es kein Bild ist oder nur eine leere Fläche (so liefern manche Anbieter gesperrte Motive)."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(daten)) as im:
            tief, hoch = im.convert("L").resize((64, 64)).getextrema()
            return {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(im.format or "", "png") if hoch - tief >= 5 else ""
    except Exception:
        return ""


# ------------------------------------------------------------------ Wer kann, wer ist dran?
_PAUSEN: dict[tuple, tuple[float, str]] = {}  # (Art, Anbieter) → (wieder ab, warum)
_SPERRZEIT = {"limit": 60, "tag": 3600, "guthaben": 3600, "key": 600, "weg": 86400, "gesperrt": 900, "zeit": 120, "stoerung": 60}


def _key(p: str) -> str:
    ks = settings.api_keys(p)
    return ks[0] if ks else ""


def available(kind: str) -> list[dict]:
    out = []
    for p in ORDER[kind]:
        ok = True if p in ("pollinations", "lokal", "text_ki") else bool(_key({"pollinations_key": "pollinations"}.get(p, p)))
        note = {"gemini": _t("braucht bei Google ein Konto mit Abrechnung"), "pollinations_key": _t("Key auf enter.pollinations.ai"),
                "lokal": _t("einfach, aber immer verfügbar"), "openai": _t("kostet Geld"), "nvidia": _t("Key auf build.nvidia.com")}.get(p, "")
        out.append({"id": p, "label": _t(LABEL_KIND.get((kind, p), LABEL[p])), "ready": ok, "note": note})
    return out


def _order(kind: str, provider: str = "") -> list[str]:
    """Reihenfolge für diesen Auftrag. provider: nur dieser. Bezahltes nimmt „auto“ nur, wenn auch sonst Bezahltes einspringen darf."""
    if provider and provider != "auto":
        if provider not in ORDER[kind]:
            raise RuntimeError(_t("„{p}“ gibt es dafür nicht. Möglich: {liste}", p=provider[:40], liste=", ".join(ORDER[kind])))
        return [provider]
    pref = settings.get(f"media.{kind}") or "auto"
    bereit = [x["id"] for x in available(kind) if x["ready"]]
    if (settings.get("models.fallback_cost") or "nur_gratis") == "nur_gratis":
        bereit = [p for p in bereit if (kind, p) not in KOSTET or p == pref]
    jetzt = time.time()
    frei = [p for p in bereit if _PAUSEN.get((kind, p), (0,))[0] <= jetzt]
    if kind == "image" and "nvidia" in frei and _frei_ab - jetzt > 3:  # der Gratis-Dienst macht gerade Pause → nicht warten
        frei.remove("nvidia")
        frei.insert(0, "nvidia")
    if pref != "auto" and pref in bereit:
        frei = [pref, *(p for p in frei if p != pref)]
    return frei or bereit


async def _reihum(kind: str, provider: str, wege: dict, was: str) -> dict:
    """Die Anbieter der Reihe nach fragen → erstes Ergebnis. wege: Anbieter → Funktion ohne Angaben."""
    fehler = []
    for p in _order(kind, provider):
        try:
            r = await wege[p]()
            _PAUSEN.pop((kind, p), None)
            return {"provider": _t(LABEL_KIND.get((kind, p), LABEL[p])), **r}
        except Exception as e:
            art = getattr(e, "kind", "") or ("zeit" if isinstance(e, asyncio.TimeoutError) or "Timeout" in type(e).__name__ else "")
            if art in _SPERRZEIT:
                _PAUSEN[(kind, p)] = (time.time() + min(3600 * 24, getattr(e, "retry_in", None) or _SPERRZEIT[art]), art)
            swallowed()
            warum = _t("hat das Motiv gesperrt") if art == "gesperrt" else providers.grund(e) if art and art != "fehler" else str(e)[:160] or type(e).__name__
            fehler.append(f"{LABEL.get(p, p)}: {warum}")
    hinweis = ""
    if provider in ("", "auto") and any((kind, x["id"]) in KOSTET and x["ready"] for x in available(kind)) and (settings.get("models.fallback_cost") or "nur_gratis") == "nur_gratis":
        hinweis = " " + _t("Kostenpflichtige Anbieter mit Key nehme ich nur, wenn du sie in der Galerie unter „Wer erstellt?“ auswählst.")
    raise RuntimeError(was + " – " + " | ".join(fehler) + hinweis)


def _pruefe(r, art: str = "") -> None:
    """Wirft mit dem Grund, wenn der Anbieter nicht geliefert hat, was er sollte."""
    typ = r.headers.get("content-type", "")
    if r.status_code == 200 and typ.startswith(art):
        return
    text = r.text[:600] if not typ.startswith(("image", "audio", "video")) else typ
    try:
        d = r.json()
        e = d.get("error") or d.get("detail") or d.get("message") or d
        text = str(e.get("message") or e) if isinstance(e, dict) else str(e)
    except Exception:
        pass
    e = ProviderError(f"{r.status_code}: {text[:300]}")
    if r.status_code == 429 and str(r.headers.get("retry-after") or "").strip().isdigit():
        e.retry_in = float(r.headers["retry-after"])
    raise e


# ------------------------------------------------------------------ Bilder
_frei_ab = 0.0  # ab dann nimmt der Gratis-Bilddienst das nächste Bild an


async def _sagen(melden, text: str):
    if melden:
        await melden(text)


async def _bild_gratis(prompt: str, w: int, h: int, melden=None) -> bytes:
    """Pollinations ohne Key: ein Bild alle 45 Sekunden, höchstens 768×768 Bildpunkte Fläche."""
    global _frei_ab
    f = min(1.0, math.sqrt(GRATIS_FLAECHE / (w * h)))
    b, hh = (max(64, int(x * f) // 8 * 8) for x in (w, h))
    url = f"https://image.pollinations.ai/prompt/{quote(prompt[:1500], safe='')}?width={b}&height={hh}&nologo=true&seed={random.randint(1, 10**6)}"
    for versuch in range(2):
        start = max(time.time(), _frei_ab)
        _frei_ab = start + GRATIS_PAUSE  # Platz sofort belegen: Zwei Bilder gleichzeitig stellen sich hintereinander an
        warte = start - time.time()
        if warte > 1:
            await _sagen(melden, _t("Der Gratis-Bilddienst macht nach jedem Bild kurz Pause – weiter in {n} Sekunden …", n=math.ceil(warte)))
            await asyncio.sleep(warte)
        r = await providers.http().get(url, timeout=120)
        if r.status_code != 429 or versuch:
            break
        nach = str(r.headers.get("retry-after") or "")
        _frei_ab = time.time() + min(90.0, float(nach) if nach.isdigit() else GRATIS_PAUSE)
    _pruefe(r, "image")
    return r.content


async def _pollinations(weg: str, art: str, melden=None) -> bytes:
    """Mit Key: Auftrag abgeben, warten, abholen. So bricht auch bei minutenlangen Videos keine Verbindung ab."""
    basis, kopf = "https://gen.pollinations.ai", {"Authorization": f"Bearer {_key('pollinations')}", "Prefer": "respond-async"}
    r = await providers.http().get(basis + weg, headers=kopf, timeout=180)
    if r.status_code == 202:
        nr, ende = r.json().get("id"), time.time() + 900
        while True:
            await asyncio.sleep(4)
            j = await providers.http().get(f"{basis}/v1/jobs/{nr}", headers=kopf, timeout=30)
            stand = j.json() if j.status_code == 200 else {}
            if stand.get("status") == "succeeded":
                break
            if stand.get("status") == "failed":
                raise ProviderError(_t("Der Anbieter konnte den Auftrag nicht ausführen: {e}", e=str(stand.get("error") or "?")[:200]), kind="fehler")
            if time.time() > ende:
                raise ProviderError(_t("Der Anbieter braucht zu lange."), kind="zeit")
        r = await providers.http().get(f"{basis}/v1/jobs/{nr}/result", headers=kopf, timeout=300, follow_redirects=True)
    _pruefe(r, art)
    return r.content


async def _bild_pollinations(prompt: str, w: int, h: int) -> bytes:
    modell = settings.get("media.pollinations_image_model") or ""
    return await _pollinations(f"/image/{quote(prompt[:1500], safe='')}?width={w}&height={h}&nologo=true&seed={random.randint(1, 10**6)}"
                               + (f"&model={quote(modell, safe=',/')}" if modell else ""), "image")


_NVIDIA = ((672, 1568), (688, 1504), (720, 1456), (752, 1392), (800, 1328), (832, 1248), (880, 1184), (944, 1104), (1024, 1024))
NVIDIA_MODELLE = ("flux.2-klein-4b", "flux-3-image-klein")


async def _bild_nvidia(prompt: str, w: int, h: int) -> bytes:
    form = math.log(w / h)
    b, hh = min((*_NVIDIA, *((y, x) for x, y in _NVIDIA)), key=lambda g: abs(math.log(g[0] / g[1]) - form))
    r = None
    for modell in dict.fromkeys((settings.get("media.nvidia_image_model") or NVIDIA_MODELLE[0], *NVIDIA_MODELLE)):
        r = await providers.http().post(f"https://ai.api.nvidia.com/v1/genai/black-forest-labs/{modell}", timeout=120,
                                        headers={"Authorization": f"Bearer {_key('nvidia')}", "Accept": "application/json"},
                                        json={"prompt": prompt[:4000], "width": b, "height": hh, "steps": 4})
        if r.status_code not in (404, 410):  # dieses Modell gibt es dort nicht mehr → das nächste
            break
    _pruefe(r)
    bild = (r.json().get("artifacts") or [{}])[0]
    if bild.get("finishReason") not in (None, "", "SUCCESS"):
        raise ProviderError("NVIDIA: " + str(bild["finishReason"]), kind="gesperrt")
    return base64.b64decode(bild["base64"])


async def gemini(modell: str, teile: list, modal: list, extra: dict | None = None) -> tuple[bytes, str]:
    """Google: Bild oder Ton erzeugen → (Daten, Art). Der Key steht im Kopf der Anfrage, nie in der Adresse."""
    kopf, wunsch = {"x-goog-api-key": _key("gemini")}, {"responseModalities": modal, **(extra or {})}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modell}:generateContent"
    r = await providers.http().post(url, headers=kopf, json={"contents": [{"parts": teile}], "generationConfig": wunsch}, timeout=200)
    if r.status_code == 400 and extra:  # ältere Modelle kennen die Zusatzangaben nicht
        r = await providers.http().post(url, headers=kopf, json={"contents": [{"parts": teile}], "generationConfig": {"responseModalities": modal}}, timeout=200)
    _pruefe(r)
    antwort = (r.json().get("candidates") or [{}])[0]
    for p in (antwort.get("content") or {}).get("parts") or []:
        if d := p.get("inlineData"):
            return base64.b64decode(d["data"]), d.get("mimeType") or ""
    raise ProviderError("Google: " + str(antwort.get("finishReason") or "?"), kind="gesperrt" if antwort.get("finishReason") else "fehler")


def _form(w: int, h: int, formen: dict) -> str:
    """Welches angebotene Format kommt dem gewünschten am nächsten?"""
    return min(formen, key=lambda n: abs(math.log(formen[n]) - math.log(w / h)))


async def _bild_gemini(prompt: str, w: int, h: int) -> bytes:
    form = _form(w, h, {"1:1": 1, "3:2": 1.5, "2:3": 2 / 3, "4:3": 4 / 3, "3:4": .75, "16:9": 16 / 9, "9:16": 9 / 16, "21:9": 21 / 9})
    return (await gemini(settings.get("media.gemini_image_model") or "gemini-3.1-flash-image", [{"text": prompt}], ["IMAGE", "TEXT"], {"imageConfig": {"aspectRatio": form}}))[0]


OPENAI_BILD = ("gpt-image-2.5-flare", "gpt-image-2.6-flare")


async def openai_bild(weg: str, **anfrage) -> bytes:
    """weg: generations oder edits. Fehlt das eingestellte Modell inzwischen, übernimmt das nächste."""
    r = None
    for modell in dict.fromkeys((settings.get("media.openai_image_model") or OPENAI_BILD[0], *OPENAI_BILD)):
        felder = {k: ({**v, "model": modell} if k in ("json", "data") else v) for k, v in anfrage.items()}
        r = await providers.http().post(f"https://api.openai.com/v1/images/{weg}", headers={"Authorization": f"Bearer {_key('openai')}"}, timeout=300, **felder)
        if r.status_code not in (400, 404) or not re.search(r"model.{0,40}(not found|does not exist|deprecated|retired|shut ?down)", r.text, re.I):
            break
    _pruefe(r)
    return base64.b64decode(r.json()["data"][0]["b64_json"])


async def _bild_openai(prompt: str, w: int, h: int) -> bytes:
    return await openai_bild("generations", json={"prompt": prompt, "quality": "medium", "size": _form(w, h, {"1024x1024": 1, "1536x1024": 1.5, "1024x1536": 2 / 3})})


async def image(prompt: str, width: int = 1024, height: int = 1024, provider: str = "", melden=None) -> dict:
    prompt, w, h = (prompt or "").strip(), max(64, min(4096, int(width))), max(64, min(4096, int(height)))

    def mit(fn, *extra):
        async def weg():
            daten = await fn(prompt, w, h, *extra)
            endung = await asyncio.to_thread(_bildart, daten)
            if not endung:
                raise ProviderError(_t("lieferte nur ein leeres Bild"), kind="gesperrt")
            return {"path": str(await asyncio.to_thread(ablegen, "image", prompt, endung, daten))}
        return weg

    async def zeichnen():
        from .studio import svg_image
        await _sagen(melden, _t("Die Text-KI zeichnet das Bild …"))
        return {"path": str(await svg_image(prompt, w, h))}
    return await _reihum("image", provider, {"pollinations": mit(_bild_gratis, melden), "pollinations_key": mit(_bild_pollinations), "nvidia": mit(_bild_nvidia),
                                             "gemini": mit(_bild_gemini), "openai": mit(_bild_openai), "text_ki": zeichnen}, _t("Kein Bild-Anbieter hat geklappt"))


# ------------------------------------------------------------------ Musik
_KOMPONIEREN = """Du bist Komponist. Schreibe ein eingängiges Musikstück als JSON. Bass, Begleitung und Schlagzeug spielt das Programm
passend zum Stil dazu – von dir kommen Tempo, Stil, Klang, Akkorde und vor allem eine schöne Melodie.
- stil: {stile}
- lead (spielt die Melodie): {lead}
- parts: 2 oder 3 Teile (A = Strophe, B = Refrain …) mit je 4 oder 8 Takten.
  chords: ein Akkord je Takt mit Leerzeichen, z. B. "Am F C G" (auch Am7, Dsus4, Cmaj7).
  melody: Note:Schläge mit Leerzeichen, z. B. "E4:1 G4:0.5 A4:0.5 C5:2". R = Pause. Je Takt zusammen genau 4 Schläge (Walzer: 3).
  Töne zwischen G3 und C6, auf betonten Schlägen Töne aus dem Akkord. Ein kleines Motiv wiederholen und abwandeln, der Refrain liegt höher.
- order: Reihenfolge der Teile.
Format: {{"title": "…", "bpm": 100, "stil": "pop", "lead": "piano", "parts": {{"A": {{"chords": "…", "melody": "…"}}, "B": {{…}}}}, "order": ["A", "A", "B", "A"]}}"""


async def _komponieren(wunsch: str) -> dict:
    """Noten von der Text-KI. Geht das nicht, denkt sich Flexano selbst etwas Passendes aus – Musik gibt es also immer."""
    try:
        from .agent import ask_json
        from .studio import creator_models
        stueck = await ask_json(creator_models(), _KOMPONIEREN.format(stile=", ".join(klang.STILE), lead=", ".join(klang.LEAD)), wunsch,
                                lambda ev: asyncio.sleep(0), "komponieren", {"parts": {}, "melody": []})
        if klang.spielbar(stueck):
            return stueck
    except Exception:
        swallowed()
    return {**klang.ausdenken(wunsch), "ohne_ki": True}


async def _spielen(stueck: dict, sekunden: float, ordner: Path) -> Path:
    """Noten → fertige Musikdatei: spielen, etwas Raumklang dazu, am Ende ausblenden."""
    from .features import ffmpeg_exe
    from .schnitt import _ffmpeg
    wav = ordner / "stueck.wav"
    await asyncio.to_thread(klang.synth, stueck, wav, sekunden)
    if not ffmpeg_exe():
        return wav
    aus = min(2.5, sekunden / 4)
    mp3 = ordner / "stueck.mp3"
    await _ffmpeg("-i", str(wav), "-t", f"{sekunden:.2f}", "-af", f"highpass=f=28,aecho=0.9:0.6:31|53|83:0.17|0.12|0.08,acompressor=threshold=-16dB:ratio=2:attack=20:release=250:makeup=1.4,"
                  f"alimiter=limit=0.95,afade=t=out:st={sekunden - aus:.2f}:d={aus:.2f}", "-b:a", "192k", str(mp3), timeout=300)
    return mp3


async def music(prompt: str, seconds: int = 30, provider: str = "", melden=None) -> dict:
    prompt, sek = (prompt or "").strip(), max(3, min(klang.LAENGSTE, int(seconds)))

    async def pollinations():
        modell = settings.get("media.pollinations_music_model") or "elevenlabs/music-v2"
        daten = await _pollinations(f"/audio/{quote(prompt[:1500], safe='')}?model={quote(modell, safe='')}&duration={sek}", "audio", melden)
        return {"path": str(ablegen("music", prompt, "mp3", daten))}

    async def google():
        daten, art = await gemini(settings.get("media.gemini_music_model") or "lyria-3-clip-preview", [{"text": prompt}], ["AUDIO"])
        return {"path": str(ablegen("music", prompt, "mp3" if "mpeg" in art or "mp3" in art else "wav", daten))}

    async def selbst():
        stueck = await _komponieren(prompt)
        titel = str(stueck.get("title") or "")[:80]
        with tempfile.TemporaryDirectory(prefix="flexano-musik-") as d:
            await _sagen(melden, _t("Spiele das Stück ein …"))
            f = await _spielen(stueck, sek, Path(d))
            fertig = {"path": str(ablegen("music", titel or prompt, f.suffix, f)), "title": titel}
        return {**fertig, "provider": _t("Flexano selbst (ohne KI)")} if stueck.get("ohne_ki") else fertig
    return await _reihum("music", provider, {"pollinations_key": pollinations, "gemini": google, "lokal": selbst}, _t("Keine Musik-Erzeugung hat geklappt"))


async def mit_musik(video: Path, wunsch: str, sekunden: float, ordner: Path) -> Path:
    """Selbst gespielte Musik unter ein stummes Video legen. Klappt das nicht, bleibt es eben stumm."""
    from .schnitt import _ffmpeg
    try:
        ton = await _spielen(await _komponieren(wunsch), sekunden, ordner)
        ziel = ordner / "mit-musik.mp4"
        await _ffmpeg("-i", str(video), "-i", str(ton), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{sekunden:.2f}",
                      "-movflags", "+faststart", str(ziel), timeout=300)
        return ziel
    except Exception:
        swallowed()
        return video


# ------------------------------------------------------------------ Videos
_FAHRTEN = (("1+0.15*on/{n}", "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"), ("1.15", "(iw-iw/zoom)*on/{n}", "(ih-ih/zoom)/2"),
            ("1.15-0.15*on/{n}", "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"), ("1.15", "(iw-iw/zoom)*(1-on/{n})", "(ih-ih/zoom)/2"))


async def _szenen(prompt: str, anzahl: int) -> dict:
    sonst = {"scenes": [{"image": f"{prompt}, {blick}", "caption": ""} for blick in ("wide establishing shot", "close-up detail", "different angle, golden light", "from above", "final scene")[:anzahl]],
             "music": prompt}
    try:
        from .agent import ask_json
        from .studio import creator_models
        plan = await ask_json(creator_models(), f"Plane ein kurzes Video aus genau {anzahl} Standbildern, die zusammen eine kleine Geschichte erzählen. Für jede Szene eine detaillierte "
                              "englische Bildbeschreibung (gleicher Stil, gleiche Figuren und Orte in allen Szenen, kein Text im Bild) und eine kurze Bildunterschrift "
                              f"mit höchstens 8 Wörtern. Für die Bildunterschrift gilt: {reply_language()} Dazu eine Musik-Stimmung in wenigen Worten.\n"
                              'Format: {"scenes": [{"image": "…", "caption": "…"}], "music": "…"}', prompt, lambda ev: asyncio.sleep(0), "video planen", {"scenes": [], "music": ""})
        gut = [s for s in plan.get("scenes") or [] if isinstance(s, dict) and s.get("image")][:anzahl]
        return {"scenes": gut, "music": plan.get("music") or prompt} if gut else sonst
    except Exception:
        swallowed()
        return sonst


async def _diashow(prompt: str, sekunden: int, melden=None) -> Path:
    """Video aus KI-Bildern: ruhige Kamerafahrten, weiche Übergänge, Bildunterschriften und Musik."""
    from .schnitt import _ffmpeg, textbild
    sekunden = max(4, min(120, int(sekunden)))
    plan = await _szenen(prompt, max(2, min(6, round(sekunden / 4))))
    bilder = []
    for i, s in enumerate(plan["scenes"], 1):
        async def weiter(text, i=i):
            await _sagen(melden, _t("Bild {i} von {n}:", i=i, n=len(plan["scenes"])) + " " + text)
        await weiter(_t("wird gemalt …"))
        try:
            bilder.append(((await image(str(s["image"]), 1280, 720, melden=weiter))["path"], str(s.get("caption") or "")[:120]))
        except Exception:
            swallowed()
    if not bilder:
        raise RuntimeError(_t("Für das Video ließ sich kein Bild erstellen."))
    n, wechsel = len(bilder), .8 if len(bilder) > 1 else 0.0
    je = (sekunden + (n - 1) * wechsel) / n
    takte = round(je * 30)
    with tempfile.TemporaryDirectory(prefix="flexano-video-") as d:
        ordner, ein, graph = Path(d), [], []
        for i, (bild, titel) in enumerate(bilder):
            ein += ["-i", bild]
            z, x, y = (t.format(n=takte) for t in _FAHRTEN[i % len(_FAHRTEN)])
            # vierfach vergrößern, bevor die Kamera fährt: sonst ruckelt das Bild von Bildpunkt zu Bildpunkt
            graph.append(f"[{i}:v]scale=5120:2880:force_original_aspect_ratio=increase:flags=lanczos,crop=5120:2880,zoompan=z='{z}':x='{x}':y='{y}':d={takte}:s=1280x720:fps=30,"
                         f"setsar=1,format=yuv420p,settb=AVTB[b{i}]")
        for i, (_, titel) in enumerate(bilder):
            if titel.strip():
                f, nr = ordner / f"titel{i}.png", len(ein) // 2
                (await asyncio.to_thread(textbild, titel, 1280, 720, "unten", "klein")).save(f)
                ein += ["-i", str(f)]
                graph += [f"[{nr}:v]format=rgba,loop=loop=-1:size=1,fps=30,trim=0:{je:.3f},fade=t=in:st=0.6:d=0.5:alpha=1,fade=t=out:st={je - 1.1:.3f}:d=0.5:alpha=1[t{i}]",
                          f"[b{i}][t{i}]overlay=0:0:shortest=0:eof_action=pass,format=yuv420p,settb=AVTB[s{i}]"]
            else:
                graph.append(f"[b{i}]null[s{i}]")
        spur = "s0"
        for i in range(1, n):
            graph.append(f"[{spur}][s{i}]xfade=transition=fade:duration={wechsel}:offset={i * (je - wechsel):.3f}[x{i}]")
            spur = f"x{i}"
        graph.append(f"[{spur}]fade=t=in:st=0:d=0.4,fade=t=out:st={sekunden - .6:.2f}:d=0.6[aus]")
        await _sagen(melden, _t("Schneide das Video zusammen …"))
        stumm = ordner / "stumm.mp4"
        await _ffmpeg(*ein, "-filter_complex", ";".join(graph), "-map", "[aus]", "-t", str(sekunden), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", str(stumm))
        return ablegen("video", prompt, "mp4", await mit_musik(stumm, str(plan["music"]), sekunden, ordner))


async def video(prompt: str, seconds: int = 8, provider: str = "", melden=None) -> dict:
    prompt = (prompt or "").strip()

    async def pollinations():
        modell = settings.get("media.pollinations_video_model") or "alibaba/wan-2.2-fast"
        daten = await _pollinations(f"/video/{quote(prompt[:1500], safe='')}?model={quote(modell, safe='')}&duration={max(2, min(int(seconds), 10))}", "video", melden)
        return {"path": str(ablegen("video", prompt, "mp4", daten))}

    async def bilder():
        return {"path": str(await _diashow(prompt, seconds, melden))}

    async def animieren():
        from .studio import anim_video
        return {"path": str(await anim_video(prompt, seconds, melden=melden))}
    return await _reihum("video", provider, {"pollinations_key": pollinations, "lokal": bilder, "text_ki": animieren}, _t("Keine Video-Erzeugung hat geklappt"))


# ------------------------------------------------------------------ Galerie
_ENDUNG = {"image": (".jpg", ".jpeg", ".png", ".webp", ".gif"), "music": (".mp3", ".wav", ".ogg", ".m4a", ".flac", ".opus"), "video": (".mp4", ".webm", ".mov", ".mkv")}


def gallery(kind: str = "") -> list[dict]:
    work, out = Path(settings.get("tools.workdir")), {}
    for k in ([kind] if kind in KIND_DIR else list(KIND_DIR)):
        for d in [media_dir(k), work / "medien" / "bearbeitet"] + ([work / "bilder"] if k == "image" else []):
            for f in d.iterdir() if d.is_dir() else ():
                try:
                    s = f.stat()
                except OSError:  # gerade gelöscht
                    continue
                if f.suffix.lower() in _ENDUNG[k] and s.st_size and ".tmp." not in f.name and not f.name.startswith("."):
                    out[str(f)] = {"kind": k, "path": str(f), "name": f.name, "size": s.st_size, "ts": s.st_mtime}
    return sorted(out.values(), key=lambda x: -x["ts"])
