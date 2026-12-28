"""Bilder, Musik und Videos: Auswahl der Anbieter, Ausweichen bei Fehlern und das eingebaute Tonstudio. Nichts geht ins Internet."""
import asyncio
import base64
import io
import json
import random
import time
import wave
from pathlib import Path

import httpx
import pytest
from PIL import Image

from flexano import klang, media, providers, schnitt, studio, tools, tools_extra  # noqa: F401
from flexano.config import settings
from flexano.features import ffmpeg_exe

braucht_ff = pytest.mark.skipif(not ffmpeg_exe(), reason="ffmpeg fehlt")


def run(c):
    return asyncio.run(c)


def bild(farbe="orange", art="JPEG", groesse=(64, 64)) -> bytes:
    im = Image.new("RGB", groesse, "white")
    im.paste(farbe, (0, 0, groesse[0] // 2, groesse[1]))
    puffer = io.BytesIO()
    im.save(puffer, art)
    return puffer.getvalue()


SCHWARZ = io.BytesIO()
Image.new("RGB", (64, 64)).save(SCHWARZ, "PNG")


def antwort(status=200, inhalt=b"", art="image/jpeg", kopf=None):
    if isinstance(inhalt, (dict, list)):
        inhalt, art = json.dumps(inhalt).encode(), "application/json"
    return httpx.Response(status, content=inhalt, headers={"content-type": art, **(kopf or {})}, request=httpx.Request("GET", "http://x"))


@pytest.fixture
def netz(monkeypatch):
    """Statt des Internets: Antworten der Reihe nach, je nach Adresse. Merkt sich alle Anfragen."""
    class Netz:
        anfragen, antworten, schluessel = [], {}, set()

        async def _hole(self, art, url, **kw):
            self.anfragen.append((art, url, kw))
            for teil, a in self.antworten.items():
                if teil in url:
                    r = a.pop(0) if isinstance(a, list) and len(a) > 1 else a[0] if isinstance(a, list) else a
                    if isinstance(r, Exception):
                        raise r
                    return r
            raise httpx.ConnectError("kein Netz")

        async def get(self, url, **kw):
            return await self._hole("GET", url, **kw)

        async def post(self, url, **kw):
            return await self._hole("POST", url, **kw)
    n = Netz()
    n.anfragen, n.antworten = [], {}
    monkeypatch.setattr(providers, "http", lambda: n)
    monkeypatch.setattr(type(settings), "api_keys", lambda self, p: ["geheim-" + p] if p in n.schluessel else [])
    monkeypatch.setattr(media, "_PAUSEN", {})
    monkeypatch.setattr(media, "_frei_ab", 0.0)
    schlaf = asyncio.sleep
    monkeypatch.setattr(media.asyncio, "sleep", lambda s: schlaf(0))
    n.schluessel = set()
    return n


# ------------------------------------------------------------------ Bilder
def test_gratis_bild_haelt_sich_an_die_grenzen(netz):
    netz.antworten = {"image.pollinations.ai": antwort(200, bild())}
    r = run(media.image("Ein Fuchs / im Wald?", 1600, 900))
    url = netz.anfragen[0][1]
    b, h = (int(url.split(k)[1].split("&")[0]) for k in ("width=", "height="))
    assert b * h <= 768 * 768 and abs(b / h - 16 / 9) < .05 and b % 8 == h % 8 == 0
    assert "Fuchs%20%2F%20im" in url and r["path"].endswith(".jpg") and r["provider"] == "Pollinations"


def test_zwei_gratis_bilder_stellen_sich_an(netz, monkeypatch):
    """Der Dienst nimmt nur alle 45 Sekunden ein Bild an: Das zweite wartet, statt abgewiesen zu werden."""
    gewartet, gesagt = [], []
    schlaf = asyncio.sleep
    monkeypatch.setattr(media.asyncio, "sleep", lambda s: (gewartet.append(s), schlaf(0))[1])
    netz.antworten = {"image.pollinations.ai": antwort(200, bild())}

    async def zwei():
        async def melden(t):
            gesagt.append(t)
        await asyncio.gather(media.image("a", melden=melden), media.image("b", melden=melden))
    run(zwei())
    assert len(gewartet) == 1 and 40 < gewartet[0] <= 45 and "Pause" in gesagt[0]


def test_nvidia_springt_ein_wenn_der_gratisdienst_pause_macht(netz):
    netz.schluessel = {"nvidia"}
    netz.antworten = {"image.pollinations.ai": antwort(200, bild()), "ai.api.nvidia.com": antwort(200, {"artifacts": [{"base64": base64.b64encode(bild("red")).decode(), "finishReason": "SUCCESS"}]})}
    assert run(media.image("a"))["provider"] == "Pollinations"
    assert run(media.image("b", 1920, 1080))["provider"] == "NVIDIA FLUX"
    _, _, kw = netz.anfragen[-1]
    assert kw["json"] == {"prompt": "b", "width": 1392, "height": 752, "steps": 4} and "geheim" not in netz.anfragen[-1][1]


def test_gesperrtes_oder_schwarzes_bild_zaehlt_nicht(netz):
    """NVIDIA schickt bei gesperrten Motiven ein schwarzes Bild mit Status 200 – das darf nie in der Galerie landen."""
    netz.schluessel = {"nvidia"}
    for grund in ("CONTENT_FILTERED", "SUCCESS"):
        media._PAUSEN.clear()
        media._frei_ab = time.time() + 40  # NVIDIA ist zuerst dran
        netz.antworten = {"ai.api.nvidia.com": antwort(200, {"artifacts": [{"base64": base64.b64encode(SCHWARZ.getvalue()).decode(), "finishReason": grund}]}),
                          "image.pollinations.ai": antwort(200, bild())}
        assert run(media.image("Haus"))["provider"] == "Pollinations"
        assert media._PAUSEN[("image", "nvidia")][1] == "gesperrt"


def test_abgeschaltetes_modell_nimmt_das_naechste(netz):
    netz.schluessel = {"nvidia"}
    gut = antwort(200, {"artifacts": [{"base64": base64.b64encode(bild()).decode(), "finishReason": "SUCCESS"}]})
    netz.antworten = {"flux.2-klein": antwort(410, {"detail": "Gone"}), "flux-3-image": gut}
    assert run(media.image("a", provider="nvidia"))["provider"] == "NVIDIA FLUX" and len(netz.anfragen) == 2


def test_anbieter_am_limit_wird_eine_weile_uebersprungen(netz, monkeypatch):
    async def gezeichnet(prompt, w, h):
        f = media.media_dir("image") / "gezeichnet.png"
        f.write_bytes(bild(art="PNG"))
        return f
    monkeypatch.setattr(studio, "svg_image", gezeichnet)
    netz.antworten = {"image.pollinations.ai": antwort(429, {"error": "Queue full"}, kopf={"retry-after": "120"})}
    assert "SVG" in run(media.image("a"))["provider"]
    n = len(netz.anfragen)
    bis, grund = media._PAUSEN[("image", "pollinations")]
    assert n == 2 and grund == "limit" and 100 < bis - time.time() <= 120  # einmal warten und nochmal fragen, dann Pause
    run(media.image("b"))
    assert len(netz.anfragen) == n  # gar nicht erst gefragt
    with pytest.raises(RuntimeError, match="Limit"):
        run(media.image("c", provider="pollinations"))  # ausdrücklich gewünscht: trotzdem versuchen und den Grund nennen
    assert len(netz.anfragen) > n


def test_bezahltes_nie_von_allein(netz, monkeypatch):
    netz.schluessel = {"openai", "gemini"}

    async def kaputt(prompt, w, h):
        raise RuntimeError("kein Modell")
    monkeypatch.setattr(studio, "svg_image", kaputt)
    netz.antworten = {"image.pollinations.ai": antwort(500, b"weg", "text/plain"), "api.openai.com": antwort(200, {"data": [{"b64_json": base64.b64encode(bild(art="PNG")).decode()}]})}
    with pytest.raises(RuntimeError) as e:
        run(media.image("a", provider="auto"))
    assert "Wer erstellt?" in str(e.value) and not any("openai" in u or "google" in u for _, u, _ in netz.anfragen)
    r = run(media.image("a", 768, 1344, provider="openai"))  # selbst ausgewählt
    _, url, kw = netz.anfragen[-1]
    assert r["path"].endswith(".png") and kw["json"]["size"] == "1024x1536" and kw["json"]["model"] == media.OPENAI_BILD[0]
    settings.set("models.fallback_cost", "alle")
    try:
        assert "openai" in media._order("image")
    finally:
        settings.set("models.fallback_cost", "nur_gratis")
    settings.set("media.image", "openai")
    try:
        assert media._order("image")[0] == "openai"
    finally:
        settings.set("media.image", "auto")


def test_openai_modell_abgeschaltet(netz):
    netz.schluessel = {"openai"}
    netz.antworten = {"api.openai.com": [antwort(404, {"error": {"message": "The model `gpt-image-2.5-flare` does not exist"}}), antwort(200, {"data": [{"b64_json": base64.b64encode(bild()).decode()}]})]}
    run(media.image("a", provider="openai"))
    assert [kw["json"]["model"] for _, _, kw in netz.anfragen] == list(media.OPENAI_BILD)


def test_gemini_key_steht_nicht_in_der_adresse(netz):
    netz.schluessel = {"gemini"}
    teil = {"candidates": [{"content": {"parts": [{"text": "bitte"}, {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(bild(art="PNG")).decode()}}]}}]}
    netz.antworten = {"googleapis": [antwort(400, {"error": {"message": "Unknown name imageConfig"}}), antwort(200, teil)]}
    run(media.image("a", 1344, 768, provider="gemini"))
    (_, url, eins), (_, _, zwei) = netz.anfragen
    assert "geheim" not in url and eins["headers"]["x-goog-api-key"] == "geheim-gemini"
    assert eins["json"]["generationConfig"]["imageConfig"] == {"aspectRatio": "16:9"} and "imageConfig" not in zwei["json"]["generationConfig"]
    netz.antworten = {"googleapis": antwort(200, {"candidates": [{"finishReason": "IMAGE_SAFETY"}]})}
    with pytest.raises(RuntimeError, match="gesperrt"):
        run(media.image("a", provider="gemini"))


def test_pollinations_mit_key_wartet_auf_den_auftrag(netz):
    netz.schluessel = {"pollinations"}
    netz.antworten = {"/v1/jobs/77/result": antwort(200, b"ID3musik", "audio/mpeg"),
                      "/v1/jobs/77": [antwort(200, {"status": "pending"}), antwort(200, {"status": "succeeded"})],
                      "gen.pollinations.ai/audio": antwort(202, {"id": "77"})}
    r = run(media.music("Sommerlied", 20))
    assert open(r["path"], "rb").read() == b"ID3musik" and len(netz.anfragen) == 4
    assert netz.anfragen[0][2]["headers"]["Prefer"] == "respond-async" and "geheim" not in netz.anfragen[0][1]
    netz.antworten["/v1/jobs/77"] = antwort(200, {"status": "failed", "error": "out of credits"})
    with pytest.raises(RuntimeError, match="out of credits"):
        run(media.music("x", provider="pollinations_key"))


def test_unbekannter_anbieter_wird_erklaert():
    with pytest.raises(RuntimeError, match="text_ki"):
        run(media.image("a", provider="dalle"))


def test_nichts_wird_ueberschrieben(netz):
    netz.antworten = {"image.pollinations.ai": antwort(200, bild())}
    a, b = (run(media.image("Gleicher Titel"))["path"] for _ in range(2))
    assert a != b
    gefunden = {x["path"] for x in media.gallery("image")}
    assert {a, b} <= gefunden and all(x["kind"] == "image" for x in media.gallery("image"))


def test_werkzeug_meldet_zwischenstaende(netz):
    netz.antworten = {"image.pollinations.ai": antwort(200, bild())}
    media._frei_ab = time.time() + 30
    ereignisse = []

    class Ctx:
        async def emit(self, ev):
            ereignisse.append(ev)
    text = run(tools.TOOLS["image_generate"].fn({"prompt": "Haus", "width": "1024px"}, Ctx()))
    assert [e["type"] for e in ereignisse] == ["status", "image"] and "Pollinations" in text


# ------------------------------------------------------------------ Tonstudio
@pytest.mark.parametrize("stil", list(klang.STILE))
def test_jeder_stil_klingt(stil, tmp_path):
    song = {"bpm": 110, "stil": stil, "lead": "piano", "parts": {"A": {"chords": "C G Am F", "melody": "E4:1 G4:0.5 A4:0.5 R:2 " * 4}}, "order": ["A"]}
    assert klang.synth(song, tmp_path / "a.wav", 5) == 5
    with wave.open(str(tmp_path / "a.wav")) as w:
        assert (w.getnchannels(), w.getframerate(), w.getnframes()) == (2, klang.RATE, 5 * klang.RATE)
        roh = w.readframes(w.getnframes())
    from array import array
    werte = array("h", roh)
    assert max(map(abs, werte)) > 15000 and sum(1 for x in werte if abs(x) > 32500) < 50  # laut genug, aber nicht übersteuert


def test_noten_in_jeder_schreibweise():
    assert klang.note("A4") == 69 and klang.note("Bb3") == klang.note("A#3") == 58 and klang.note("fis4") == klang.note("F#4") and klang.note("R") is None
    assert klang.noten("C4:1 E4:0.5 | R") == [(["C4"], 1.0), (["E4"], .5), (["R"], 1.0)]
    assert klang.noten([{"n": "C4", "d": 2}, {"note": "E4", "beats": "0.5"}, ["G4", 1], "A4:1"]) == [(["C4"], 2.0), (["E4"], .5), (["G4"], 1.0), (["A4"], 1.0)]
    assert klang.akkord(["Am"]) == (9, 0, 3, 7) and klang.akkord(["Dm7b5"]) == (2, 0, 3, 7, 10) and klang.akkord(["G/B"]) == (7, 0, 4, 7)
    assert klang.akkord(["A3", "C4", "E4"]) == (9, 0, 3, 7) and klang.akkord(["Pause"]) is None


def test_ein_akkord_ist_ein_takt():
    _, lang = klang.ereignisse({"bpm": "120 BPM", "stil": "pop", "parts": {"A": {"chords": "C - G – Am | F"}}})
    assert abs(lang - (16 * .5 + .8)) < .01  # vier Akkorde = vier Takte = 16 Schläge
    assert klang.spielbar({"melody": [["C4", 1]]}) and not klang.spielbar({"parts": {"A": {"chords": "R", "melody": "Pause"}}}) and not klang.spielbar(None)


def test_alte_schreibweise_mit_schlagzeug(tmp_path):
    song = {"bpm": 120, "melody": [{"n": "C4", "d": 1}] * 4, "drums": [{"n": "k h", "d": .5}, {"n": "h", "d": .5}, {"n": "s h", "d": .5}, {"n": "h", "d": .5}] * 4}
    assert 4 < klang.synth(song, tmp_path / "a.wav") < 6
    assert klang.synth(song, tmp_path / "b.wav", 9) == 9  # wird wiederholt, bis die Länge stimmt


@pytest.mark.parametrize("wunsch,stil,lead", [("ruhige Musik zum Einschlafen", "ambient", "piano"), ("Techno für die Party", "electro", "synth"), ("ein Walzer mit Geige", "walzer", "streicher"),
                                              ("fröhlicher Song mit Gitarre", "pop", "gitarre"), ("", "pop", "piano")])
def test_ohne_ki_ausgedacht(wunsch, stil, lead):
    for start in range(8):
        s = klang.ausdenken(wunsch, random.Random(start))
        assert s["stil"] == stil and s["lead"] == lead and klang.spielbar(s) and 50 <= s["bpm"] <= 200
        takt = klang.STILE[stil].get("takt", 4)
        for t in s["parts"].values():
            assert sum(d for _, d in klang.noten(t["melody"])) == takt * len(t["chords"].split())  # Melodie und Akkorde sind gleich lang


@braucht_ff
def test_musik_gibt_es_auch_ohne_modell(netz, monkeypatch):
    async def kein_modell(*a, **k):
        return a[5]
    from flexano import agent
    monkeypatch.setattr(studio, "creator_models", lambda: ["test:modell"])
    monkeypatch.setattr(agent, "ask_json", kein_modell)
    r = run(media.music("Klavier", 6))
    s = run(schnitt.sonde(Path(r["path"])))
    assert r["path"].endswith(".mp3") and abs(s.dauer - 6) < .15 and "ohne KI" in r["provider"]

    async def modell(*a, **k):
        return {"title": "Regen", "bpm": 90, "stil": "ballade", "parts": {"A": {"chords": "Am F", "melody": "A4:4 C5:4"}}, "order": ["A"]}
    monkeypatch.setattr(agent, "ask_json", modell)
    r = run(media.music("Klavier", 5))
    assert r["title"] == "Regen" and "komponiert" in r["provider"] and "regen" in r["path"]


@braucht_ff
def test_diashow_hat_genau_die_gewuenschte_laenge(netz, monkeypatch):
    """Früher wurden aus 8 Sekunden fast 9 Minuten."""
    async def szenen(prompt, n):
        return {"scenes": [{"image": f"Szene {i}", "caption": "Es war einmal" if i == 0 else ""} for i in range(n)], "music": "ruhig"}

    async def ein_bild(prompt, w=0, h=0, provider="", melden=None):
        if prompt == "Szene 1":
            raise RuntimeError("gesperrt")  # ein Bild fehlt: das Video gibt es trotzdem
        return {"path": str(media.ablegen("image", prompt, "jpg", bild(random.Random(prompt).choice(["red", "blue", "green"]), groesse=(320, 320))))}

    async def noten(wunsch):
        return klang.ausdenken(wunsch, random.Random(1))
    monkeypatch.setattr(media, "_szenen", szenen)
    monkeypatch.setattr(media, "image", ein_bild)
    monkeypatch.setattr(media, "_komponieren", noten)
    gesagt = []

    async def melden(t):
        gesagt.append(t)
    f = run(media._diashow("Geschichte", 10, melden))
    s = run(schnitt.sonde(Path(f)))
    assert abs(s.dauer - 10) < .15 and (s.breite, s.hoehe) == (1280, 720) and s.ton
    assert gesagt[0].startswith("Bild 1 von") and "Schneide" in gesagt[-1]


# ------------------------------------------------------------------ Zugriffsschutz
def test_geschuetzte_dateien_auch_in_einzelnen_schritten():
    from flexano.config import DATA
    geheim = str(DATA / "secrets.json")
    for ops in ([{"op": "overlay", "file": geheim}], json.dumps([{"op": "concat", "files": ["a.mp4", geheim]}])):
        gesperrt, _ = tools.access_check("media_edit", {"path": "a.mp4", "ops": ops})
        assert "geschützt" in gesperrt
    assert tools.access_check("media_edit", {"path": "a.mp4", "ops": [{"op": "trim", "end": 3}]}) == ("", "")


def test_nur_arbeitsordner_gilt_auch_fuer_medien(tmp_path):
    settings.set("access.scope", "arbeitsordner")
    try:
        _, grund = tools.access_check("media_edit", {"path": "a.mp4", "ops": [{"op": "music", "file": str(tmp_path / "lied.mp3")}]})
        assert "lied.mp3" in grund and tools.access_check("look_at_image", {"path": str(tmp_path / "x.png")})[1]
        assert tools.access_check("look_at_image", {"path": "uploads/x.png"}) == ("", "")
    finally:
        settings.set("access.scope", "lesen_ueberall")
    assert tools.access_check("look_at_image", {"path": str(tmp_path / "x.png")}) == ("", "")
