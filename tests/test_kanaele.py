"""Kanäle: gemeinsamer Ablauf (Freigabe, Erlaubnis, Fragen, Anhänge, Gespräche) und jeder Dienst mit nachgebauter Gegenstelle."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from flexano import agent, befehle, channels, providers, speech, store, telegram, viewer
from flexano.config import settings


def run(c):
    return asyncio.run(c)


async def bis(wahr, sek=3.0):
    ende = time.time() + sek
    while not wahr():
        assert time.time() < ende, "nichts passiert"
        await asyncio.sleep(.005)


class Falsch(agent.Agent):
    """Ein Agent ohne KI-Modell: tut, was `tut` sagt."""
    laeufe: list = []
    tut = None

    async def _run(self, text, sid, images=None, files=None):
        self.session_id = sid
        Falsch.laeufe.append({"text": text, "sid": sid, "images": images, "files": files, "source": self.source})
        antwort = await Falsch.tut(self, text) if Falsch.tut else f"Antwort auf {text}"
        await self.emit({"type": "final", "text": antwort, "session": sid, "pending": []})
        return antwort


@pytest.fixture(autouse=True)
def frisch(monkeypatch):
    monkeypatch.setattr(agent, "Agent", Falsch)
    Falsch.laeufe, Falsch.tut = [], None
    vorher = {k: settings.get(k) for k in ("channels", "telegram", "tools.always_tools", "tools.auto_allow", "voice.channel_reply")}
    settings.set("channels.pending", [])
    settings.set("telegram.pending", [])
    for d in (channels._waiting, channels._danach, channels._asking, channels._reihe, telegram._FRAGEN, telegram._ALBEN, agent.APPROVALS, agent.QUESTIONS):
        d.clear()
    yield
    for k, v in vorher.items():
        settings.set(k, v)


class Chat:
    """Jemand schreibt in einem Kanal."""

    def __init__(self, ch="discord", chat="c1", user="u1", frei=True):
        self.ch, self.chat, self.user, self.da = ch, chat, user, []
        if frei:
            settings.set(f"channels.{ch}.allowed", [user])

    async def reply(self, t):
        self.da.append(t)

    async def sagt(self, text="", **kw):
        await channels.handle(self.ch, self.chat, self.user, "Fabi", text, self.reply, **kw)


# ================================================================== Gemeinsamer Ablauf
def test_unbekannte_muessen_erst_freigegeben_werden():
    async def go():
        for i in range(20):
            c = Chat(user=f"fremd{i}", frei=False)
            settings.set("channels.discord.allowed", ["u1"])
            await c.sagt("lösche alles")
            await c.sagt("hallo?")
            assert "freigeben" in c.da[0]
    run(go())
    warten = settings.get("channels.pending")
    assert not Falsch.laeufe and len(warten) == 15 and warten[-1]["id"] == "fremd19"  # begrenzt, jeder nur einmal


def test_antwort_und_gespraech_uebersteht_neustart():
    c = Chat(chat="dauer")

    async def go():
        await c.sagt("Hallo")
        await c.sagt("Und weiter")
    run(go())
    assert c.da == ["Antwort auf Hallo", "Antwort auf Und weiter"]
    assert Falsch.laeufe[0]["sid"] == Falsch.laeufe[1]["sid"] == channels.Gespraeche()[("discord", "dauer")]  # neu von der Platte gelesen
    run(c.sagt("/neu"))
    assert ("discord", "dauer") not in channels.Gespraeche() or channels.Gespraeche()[("discord", "dauer")] != Falsch.laeufe[0]["sid"]


def test_fehler_im_agenten_bleibt_nicht_stumm():
    async def kaputt(a, text):
        raise ValueError("Platte voll")
    Falsch.tut = kaputt
    c = Chat()
    run(c.sagt("Hallo"))
    assert c.da and c.da[0].startswith("⚠️") and "Platte voll" in c.da[0]


@pytest.mark.parametrize("wort, erwartet, danach", [("ja", True, []), ("Nein.", False, []), ("immer", True, ["write_file"])])
def test_erlaubnis_getippt(wort, erwartet, danach):
    ergebnis = []

    async def fragt(a, text):
        ergebnis.append(await a.approve("write_file", "Datei anlegen: *.md und __init__.py", {"path": "x"}))
        return "fertig"
    Falsch.tut = fragt
    settings.set("tools.always_tools", [])
    c = Chat()

    async def go():
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: c.da)
        assert "*.md und __init__.py" in c.da[0] and "immer" in c.da[0]  # genau so, wie es ausgeführt wird
        await c.sagt(wort)
        await lauf
    run(go())
    assert ergebnis == [erwartet] and settings.get("tools.always_tools") == danach and c.da[-1] == "fertig"
    assert len(Falsch.laeufe) == 1  # das „ja“ war keine neue Nachricht


def test_ja_ohne_offene_frage_ist_eine_normale_nachricht():
    c = Chat()
    channels._waiting[("discord", "c1")] = "laengst-vorbei"
    run(c.sagt("ja"))
    assert Falsch.laeufe[0]["text"] == "ja"


def test_mehrere_erlaubnisse_nacheinander():
    async def fragt(a, text):
        return str(await asyncio.gather(a.approve("shell", "rm a", {"command": "rm a"}), a.approve("shell", "rm b", {"command": "rm b"})))
    Falsch.tut = fragt
    c = Chat()

    async def go():
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: c.da)
        await asyncio.sleep(.05)
        assert len(c.da) == 1 and "rm a" in c.da[0]  # die zweite wartet
        await c.sagt("ja")
        await bis(lambda: any("rm b" in t for t in c.da))
        await c.sagt("nein")
        await lauf
    run(go())
    assert c.da[-1] == "[True, False]"


def test_zu_langes_nur_im_dashboard():
    ergebnis = []

    async def fragt(a, text):
        ergebnis.append(await a.approve("shell", "x" * 20_000 + "; rm -rf ~", {"command": "x"}))
        return "ok"
    Falsch.tut = fragt
    c = Chat()

    async def go():
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: c.da)
        assert "Dashboard" in c.da[0] and "xxxx" not in c.da[0]
        await c.sagt("ja")  # blind erlauben geht nicht
        assert not lauf.done() and not ergebnis
        await c.sagt("nein")
        await lauf
    run(go())
    assert ergebnis == [False]


def test_gesprochenes_ja_erlaubt_nichts(monkeypatch):
    gehoert = ["Ja.", "nein"]

    async def tr(*a):
        return gehoert.pop(0)
    monkeypatch.setattr(speech, "transcribe", tr)
    ergebnis = []

    async def fragt(a, text):
        ergebnis.append(await a.approve("shell", "rm a", {"command": "rm a"}))
        return "ok"
    Falsch.tut = fragt
    c = Chat()

    async def go():
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: c.da)
        await c.sagt(audio=(b"x", "a.ogg"))
        assert not ergebnis and "tippen" in c.da[-1]
        await c.sagt(audio=(b"x", "a.ogg"))
        await lauf
    run(go())
    assert ergebnis == [False]


def test_frage_mit_nummer_und_geheimnis():
    async def fragt(a, text):
        farbe = await a.ask("Welche Farbe?", ["Rot", "Blau"])
        return farbe + " / " + str(await a.ask("Passwort?", secret={"name": "Shop"}))
    Falsch.tut = fragt
    c = Chat()

    async def go():
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: c.da)
        assert "1. Rot" in c.da[0]
        await c.sagt("2")
        await bis(lambda: any("Passwort" in t for t in c.da))
        assert "selbst löschen" in c.da[-1]
        await c.sagt("hunter2")
        await lauf
    run(go())
    assert c.da[-1] == "Blau / Gespeichert als {{tresor:Shop}}" and "hunter2" not in str(c.da)


def test_nachricht_waehrend_der_arbeit(monkeypatch):
    halt = {}

    async def arbeitet(a, text):
        a.ctx = agent.Ctx(emit=a.emit, approve=a.approve, session_id=a.session_id)
        agent.ACTIVE_RUNS["r1"] = {"session": a.session_id, "ctx": a.ctx, "started": time.time()}
        try:
            await halt["ereignis"].wait()
            return "mit " + ", ".join(a.ctx.inbox)
        finally:
            agent.ACTIVE_RUNS.pop("r1")
    c = Chat()

    async def go():
        halt["ereignis"] = asyncio.Event()
        Falsch.tut = arbeitet
        lauf = asyncio.create_task(c.sagt("mach"))
        await bis(lambda: "r1" in agent.ACTIVE_RUNS)
        await c.sagt("aber in Blau")
        Falsch.tut = None
        anhang = asyncio.create_task(c.sagt("und das hier", files=[("a.txt", b"1")]))  # Anhänge kommen danach dran
        await bis(lambda: any("gleich dran" in t for t in c.da))
        halt["ereignis"].set()
        await asyncio.gather(lauf, anhang)
    run(go())
    assert "mit aber in Blau" in c.da and [x["text"] for x in Falsch.laeufe] == ["mach", "und das hier"]


def test_anhaenge_ueberschreiben_sich_nicht():
    c = Chat()
    run(c.sagt("da", files=[("Foto.jpg", b"eins"), ("Foto.jpg", b"zwei"), ("../../boese.sh", b"drei")]))
    pfade = [Path(f["path"]) for f in Falsch.laeufe[0]["files"]]
    assert [p.read_bytes() for p in pfade] == [b"eins", b"zwei", b"drei"] and len({p.parent for p in pfade}) == 1 and pfade[2].name == "boese.sh"


def test_befehl_und_unbekannter_befehl():
    c = Chat()
    run(c.sagt("/hilfe"))
    run(c.sagt("/gibtsnicht"))
    assert not Falsch.laeufe and "/" in c.da[0] and "kenne ich nicht" in c.da[1]


def test_untergeordnete_agenten_schweigen_aber_duerfen_fragen():
    async def tut(a, text):
        plan = {"type": "plan", "steps": [{"goal": "Schritt"}]}
        await a.emit_cb({**plan, "depth": 1})
        await a.emit_cb(plan)
        return "ok"
    Falsch.tut = tut
    c = Chat()
    run(c.sagt("mach"))
    assert sum("Schritt" in t for t in c.da) == 1


def test_datei_kommt_in_den_chat(tmp_path):
    bild = tmp_path / "bild.png"
    bild.write_bytes(b"\x89PNG")
    geschickt = []

    async def schicke(p, text):
        geschickt.append((p, text))

    async def tut(a, text):
        return await viewer.show({"path": str(bild), "title": "Mein Bild"}, agent.Ctx(emit=a.emit, approve=a.approve, session_id=a.session_id, source=a.source))
    Falsch.tut = tut
    c = Chat()
    run(c.sagt("zeig", schicke=schicke))
    assert geschickt == [(bild, "Mein Bild")] and "in den Chat geschickt" in c.da[-1]
    assert run(channels.datei_schicken(str(bild))) is False  # außerhalb eines Chats


# ================================================================== Verbindung zu Diensten
class Netz:
    """Nachgebautes Internet: Antworten der Reihe nach."""

    def __init__(self, *antworten):
        self.antworten, self.rufe = list(antworten), []

    async def request(self, methode, url, **kw):
        self.rufe.append((methode, url, kw))
        a = self.antworten.pop(0) if self.antworten else httpx.Response(200, json={"ok": True, "result": {}})
        if isinstance(a, Exception):
            raise a
        a.request = httpx.Request(methode, url)
        return a

    async def post(self, url, **kw):
        return await self.request("POST", url, **kw)

    async def get(self, url, **kw):
        return await self.request("GET", url, **kw)


@pytest.fixture
def netz(monkeypatch):
    n, pausen, schlaf = Netz(), [], asyncio.sleep

    async def kurz(s, *a):
        pausen.append(s)
        await schlaf(0)
    monkeypatch.setattr(providers, "http", lambda *a, **k: n)
    monkeypatch.setattr(asyncio, "sleep", kurz)
    monkeypatch.setattr(settings, "secret", lambda n, *a, **k: "geheim-" + n)
    n.pausen = pausen
    return n


def test_anfrage_wartet_und_meldet_fehler(netz):
    netz.antworten = [httpx.Response(429, json={"retry_after": 3}), httpx.ConnectError("x"), httpx.Response(200, json={})]
    assert run(channels.anfrage("Discord", "GET", "https://x")).status_code == 200 and netz.pausen[0] == pytest.approx(3.2)
    netz.antworten = [httpx.Response(403, text="Missing Access")]
    with pytest.raises(RuntimeError, match="Discord meldet 403: Missing Access"):
        run(channels.anfrage("Discord", "GET", "https://x"))
    netz.antworten = [httpx.ConnectError("x")] * 4
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        run(channels.anfrage("Discord", "GET", "https://x"))


def gefangen(monkeypatch):
    """Statt der Bearbeitung nur festhalten, was ankäme."""
    da = []

    async def handle(ch, chat, user, name, text, reply, **kw):
        da.append({"ch": ch, "chat": chat, "user": user, "text": text, "reply": reply, **kw})
    monkeypatch.setattr(channels, "handle", handle)
    return da


def test_discord(netz, monkeypatch, tmp_path):
    da = gefangen(monkeypatch)
    settings.set("channels.discord", {**channels.conf("discord"), "allowed": ["7"], "respond_in_servers": "mention"})
    ich, wer = {"id": "99"}, {"id": "7", "username": "fabi"}
    n = {"author": wer, "channel_id": "5", "content": "<@99> hallo", "mentions": [{"id": "99"}], "guild_id": "1",
         "attachments": [{"filename": "a.txt", "url": "https://cdn/a.txt", "content_type": "text/plain"}]}
    netz.antworten = [httpx.Response(200, content=b"INHALT")]
    run(channels._discord_nachricht(n, ich))
    run(channels._discord_nachricht({**n, "mentions": []}, ich))              # nicht gemeint
    run(channels._discord_nachricht({**n, "author": {**wer, "bot": True}}, ich))
    assert len(da) == 1 and da[0]["text"] == "hallo" and da[0]["files"] == [("a.txt", b"INHALT")] and da[0]["audio"] is None
    netz.rufe.clear()
    run(da[0]["reply"]("**Hi** @everyone"))
    methode, url, kw = netz.rufe[0]
    assert url.endswith("/channels/5/messages") and kw["json"]["content"].startswith("**Hi**") and kw["json"]["allowed_mentions"] == {"parse": []}
    datei = tmp_path / "x.pdf"
    datei.write_bytes(b"%PDF")
    run(da[0]["schicke"](datei, "Rechnung"))
    assert netz.rufe[-1][2]["files"]["files[0]"] == ("x.pdf", b"%PDF") and json.loads(netz.rufe[-1][2]["data"]["payload_json"])["content"] == "Rechnung"


def test_discord_fremde_laden_nichts_herunter(netz, monkeypatch):
    da = gefangen(monkeypatch)
    settings.set("channels.discord.allowed", [])
    run(channels._discord_nachricht({"author": {"id": "8"}, "channel_id": "5", "content": "x", "attachments": [{"filename": "a", "url": "https://boese/a"}]}, {"id": "99"}))
    assert not netz.rufe and da[0]["files"] == []


def test_slack(netz, monkeypatch):
    da = gefangen(monkeypatch)
    settings.set("channels.slack.allowed", ["U1"])
    netz.antworten = [httpx.Response(200, content=b"PNG")]
    run(channels._slack_nachricht({"channel": "D1", "user": "U1", "text": "<@U9> schau", "files": [{"name": "b.png", "url_private": "https://files.slack.com/b.png"}]}, "xoxb"))
    assert da[0]["text"] == "schau" and da[0]["files"] == [("b.png", b"PNG")] and netz.rufe[0][2]["headers"] == {"Authorization": "Bearer xoxb"}
    netz.antworten = [httpx.Response(200, json={"ok": False, "error": "not_in_channel"})]
    with pytest.raises(RuntimeError, match="not_in_channel"):  # früher ging das still verloren
        run(da[0]["reply"]("Hi"))


def test_matrix(netz, monkeypatch, tmp_path):
    da = gefangen(monkeypatch)
    settings.set("channels.matrix", {**channels.conf("matrix"), "homeserver": "https://m.example/", "allowed": ["@fabi:m.example"]})
    netz.antworten = [httpx.Response(200, content=b"JPG")]
    ev = {"sender": "@fabi:m.example", "content": {"msgtype": "m.image", "body": "foto.jpg", "url": "mxc://m.example/abc"}}
    run(channels._matrix_nachricht("!r:m.example", ev, "@bot:m.example"))
    assert da[0]["files"] == [("foto.jpg", b"JPG")] and da[0]["text"] == "" and netz.rufe[0][1] == "https://m.example/_matrix/client/v1/media/download/m.example/abc"
    run(da[0]["reply"]("**Hi**"))
    sendung = netz.rufe[-1][2]["json"]
    assert sendung["body"] == "Hi" and "<b>Hi</b>" in sendung["formatted_body"].replace("strong", "b")
    netz.antworten = [httpx.Response(200, json={"content_uri": "mxc://m/1"})]
    bild = tmp_path / "Grüße.png"
    bild.write_bytes(b"x")
    run(da[0]["schicke"](bild, ""))
    assert netz.rufe[-1][2]["json"]["msgtype"] == "m.image" and netz.rufe[-1][2]["json"]["url"] == "mxc://m/1"


def test_ntfy_und_signal(netz, monkeypatch):
    da = gefangen(monkeypatch)
    settings.set("channels.ntfy.topic", "geheimes-thema")
    run(channels._ntfy_nachricht("geheimes-thema", {"message": "Licht an"}))
    run(da[0]["reply"]("**Ist an** ✅"))
    assert netz.rufe[-1][1] == "https://ntfy.sh/geheimes-thema" and netz.rufe[-1][2]["content"].decode() == "Ist an ✅"
    assert channels._ntfy_headers("Grüße")["Title"].isascii()
    settings.set("channels.signal", {**channels.conf("signal"), "api_url": "http://localhost:8080", "number": "+49", "allowed": ["+491"]})
    netz.antworten = [httpx.Response(200, content=b"OGG")]
    run(channels._signal_nachricht("http://localhost:8080", "+49", {"sourceNumber": "+491"}, {"attachments": [{"id": "1", "contentType": "audio/aac", "voiceNote": True}]}))
    assert da[1]["audio"] == (b"OGG", "datei.aac") and da[1]["files"] == []


def test_melden_sagt_was_ankam(netz, monkeypatch):
    settings.set("channels.notify", ["ntfy", "slack"])
    settings.set("channels.ntfy", {**channels.conf("ntfy"), "enabled": True, "topic": "t"})
    settings.set("channels.slack", {**channels.conf("slack"), "enabled": False})
    assert run(channels.notify("Hallo")).endswith("ntfy")
    netz.antworten = [httpx.Response(500, text="kaputt")]
    assert "kaputt" in run(channels.notify("Hallo", "ntfy"))


# ================================================================== Telegram
@pytest.fixture
def tg(monkeypatch):
    """Telegram-Gegenstelle: merkt sich alles, was gesendet wird."""
    da = []

    async def ruf(method, timeout=70, **kw):
        p = kw.get("json") or kw.get("data") or {}
        da.append((method, p, kw.get("files")))
        fehler = da_fehler.get(method)
        if fehler:
            raise fehler.pop(0) if isinstance(fehler, list) else fehler
        return {"message_id": len(da), "file_path": "photos/a.jpg"}
    da_fehler: dict = {}
    monkeypatch.setattr(telegram, "_ruf", ruf)
    monkeypatch.setattr(telegram, "_token", lambda: "123:TOKEN")
    settings.set("telegram", {**settings.get("telegram"), "enabled": True, "allowed_users": [7], "notify_chat": 70})
    telegram.status.update(bot="@flexbot")

    class T:
        rufe, fehler = da, da_fehler

        @staticmethod
        def texte(method="sendMessage"):
            return [p["text"] for m, p, _ in da if m == method]

        @staticmethod
        def nachricht(text="", **kw):
            return {"message_id": 1, "chat": {"id": 70}, "from": {"id": 7, "first_name": "Fabi"}, **({"text": text} if text else {}), **kw}
    return T


def test_telegram_token_steht_nie_in_fehlern(netz, monkeypatch):
    monkeypatch.setattr(telegram, "_token", lambda: "123:GEHEIM")
    for antwort in (httpx.ConnectError("https://api.telegram.org/bot123:GEHEIM/getMe"), httpx.ReadTimeout("bot123:GEHEIM"), httpx.Response(502, text="<html>"),
                    httpx.Response(400, json={"ok": False, "description": "Bad Request", "error_code": 400})):
        netz.antworten = [antwort] * 4 if isinstance(antwort, httpx.ConnectError) else [antwort]
        with pytest.raises(telegram.TelegramFehler) as e:
            run(telegram.api("getMe"))
        assert "GEHEIM" not in str(e.value) and e.value.__cause__ is None and (e.value.__context__ is None or e.value.__suppress_context__)
    netz.antworten = [httpx.Response(429, json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}}), httpx.Response(200, json={"ok": True, "result": 5})]
    assert run(telegram.api("getMe")) == 5 and netz.pausen[-1] == 7.5


def test_telegram_nachricht_und_schlichte_ausweichfassung(tg):
    run(telegram._handle(tg.nachricht("@flexbot Hallo **du**")))
    assert Falsch.laeufe[0]["text"] == "Hallo **du**" and tg.texte()[-1] == "Antwort auf Hallo <b>du</b>"
    tg.fehler["sendMessage"] = [telegram.TelegramFehler("Bad Request: can't parse entities", 400)]
    run(telegram.send(70, "**fett**"))
    assert tg.texte()[-2:] == ["<b>fett</b>", "fett"]


def test_telegram_unbekannte(tg):
    run(telegram._handle({**tg.nachricht("Hallo"), "from": {"id": 8, "first_name": "Wer"}}))
    assert not Falsch.laeufe and settings.get("telegram.pending")[-1]["id"] == 8 and "freigeben" in tg.texte()[0]


def test_telegram_erlaubnis_mit_knopf(tg):
    ergebnis = []

    async def fragt(a, text):
        ergebnis.append(await a.approve("shell", "rm <b>*.txt</b> && ls", {"command": "rm *.txt"}))
        return "fertig"
    Falsch.tut = fragt

    async def go():
        lauf = asyncio.create_task(telegram._handle(tg.nachricht("mach")))
        await bis(lambda: telegram._FRAGEN)
        text, tasten = next((p["text"], p["reply_markup"]["inline_keyboard"]) for m, p, _ in tg.rufe if "reply_markup" in p)
        assert "<pre>rm &lt;b&gt;*.txt&lt;/b&gt; &amp;&amp; ls</pre>" in text  # Zeichen für Zeichen
        erlauben = tasten[0][0]["callback_data"]
        await telegram._knopf({"id": "1", "from": {"id": 8}, "data": erlauben, "message": {"chat": {"id": 70}}})  # Fremder
        assert not ergebnis
        await telegram._knopf({"id": "2", "from": {"id": 7}, "data": erlauben, "message": {"chat": {"id": 70}}})
        await lauf
        await bis(lambda: "editMessageText" in [m for m, *_ in tg.rufe])
    run(go())
    assert ergebnis == [True] and "Erlaubt." in tg.texte("editMessageText")[0] and not telegram._FRAGEN


def test_telegram_getipptes_ja_nur_bei_einer_offenen_frage(tg):
    async def fragt(a, text):
        return str(await asyncio.gather(a.approve("shell", "rm a", {"command": "rm a"}), a.approve("shell", "rm b", {"command": "rm b"})))
    Falsch.tut = fragt

    async def go():
        lauf = asyncio.create_task(telegram._handle(tg.nachricht("mach")))
        await bis(lambda: len(telegram._FRAGEN) == 2)
        await telegram._handle(tg.nachricht("ja"))
        assert "mehrere Fragen" in tg.texte()[-1] and len(agent.APPROVALS) == 2
        agent.resolve_approval(next(iter(agent.APPROVALS)), False)
        await bis(lambda: len(telegram._FRAGEN) == 1)
        await telegram._handle(tg.nachricht("ja"))
        await lauf
    run(go())
    assert sorted(tg.texte()[-1].strip("[]").split(", ")) == ["False", "True"]


def test_telegram_fragt_nach_wenn_am_pc_niemand_antwortet(tg, monkeypatch):
    pausen, schlaf = [], asyncio.sleep

    async def kurz(s, *a):
        pausen.append(s)
        await schlaf(0)
    monkeypatch.setattr(telegram.asyncio, "sleep", kurz)

    async def go():
        fut = asyncio.get_running_loop().create_future()
        agent.APPROVALS["a9"] = {"id": "a9", "tool": "shell", "reason": "ls", "args": {}, "future": fut, "always": "immer"}
        await telegram.ask_approval("a9", "shell", "ls", "immer", "dashboard")
        assert pausen and telegram._FRAGEN["a9"][0] == 70 and ("telegram", "70") not in channels._waiting  # „ja“ zählt nur für Fragen aus diesem Chat
        agent.APPROVALS.clear()
        anzahl = len(tg.rufe)
        await telegram.ask_approval("weg", "shell", "ls", "immer", "dashboard")  # schon am PC beantwortet
        assert len(tg.rufe) == anzahl
    run(go())


def test_telegram_geheimnis_wird_geloescht(tg):
    async def fragt(a, text):
        return str(await a.ask("Passwort?", secret={"name": "Bank"}))
    Falsch.tut = fragt

    async def go():
        lauf = asyncio.create_task(telegram._handle(tg.nachricht("mach")))
        await bis(lambda: telegram._FRAGEN)
        await telegram._handle({**tg.nachricht("geheim123"), "message_id": 55})
        await lauf
        await asyncio.sleep(.02)
    run(go())
    assert ("deleteMessage", {"chat_id": 70, "message_id": 55}) in [(m, p) for m, p, _ in tg.rufe] and "geheim123" not in str(tg.rufe) and len(Falsch.laeufe) == 1


def test_telegram_album_ist_eine_nachricht(tg, monkeypatch):
    async def laden(datei, name):
        return b"BILD" + datei["file_id"].encode()
    monkeypatch.setattr(telegram, "_laden", laden)

    async def go():
        for i in range(3):
            telegram._annehmen({"message": {**tg.nachricht(), "message_id": i, "media_group_id": "g", "photo": [{"file_id": "klein"}, {"file_id": str(i)}],
                                            **({"caption": "Was ist das?"} if i == 0 else {})}})
        await bis(lambda: Falsch.laeufe, 5)
    run(go())
    assert len(Falsch.laeufe) == 1 and Falsch.laeufe[0]["text"] == "Was ist das?" and [Path(f["path"]).read_bytes() for f in Falsch.laeufe[0]["files"]] == [b"BILD0", b"BILD1", b"BILD2"]


def test_telegram_zu_grosse_datei_und_zitat(tg):
    run(telegram._handle(tg.nachricht("", caption="schau", document={"file_id": "1", "file_name": "film.mkv", "file_size": 90_000_000})))
    assert "20 MB" in tg.texte()[0] and Falsch.laeufe[0]["text"] == "schau"
    run(telegram._handle(tg.nachricht("Mach das kürzer", reply_to_message={"text": "Ein langer Text"})))
    assert "Ein langer Text" in Falsch.laeufe[1]["text"] and Falsch.laeufe[1]["text"].endswith("Mach das kürzer")


def test_telegram_entwurf_wird_zur_antwort(tg, monkeypatch):
    monkeypatch.setattr(telegram.Entwurf, "TAKT", .02)

    async def schreibt(a, text):
        for i in range(6):
            await a.emit({"type": "delta", "text": f"Satz Nummer {i} mit etwas Text. "})
            await asyncio.sleep(.02)
        return "Das ist die fertige Antwort."
    Falsch.tut = schreibt
    run(telegram._handle(tg.nachricht("erzähl")))
    assert len(tg.texte()) == 1 and "Satz Nummer 0" in tg.texte()[0] and tg.texte("editMessageText")[-1] == "Das ist die fertige Antwort."  # eine einzige Nachricht


def test_telegram_plan_bleibt_stehen(tg, monkeypatch):
    monkeypatch.setattr(telegram.Entwurf, "TAKT", .01)

    async def plant(a, text):
        await a.emit({"type": "plan", "steps": [{"goal": "Suchen"}, {"goal": "Schreiben"}]})
        await asyncio.sleep(.03)
        await a.emit({"type": "step", "index": 0, "state": "end", "ok": True})
        await asyncio.sleep(.03)
        return "Ergebnis"
    Falsch.tut = plant
    run(telegram._handle(tg.nachricht("mach")))
    assert "▢ Suchen" in tg.texte()[0] and tg.texte()[-1] == "Ergebnis" and "Fertig" in tg.texte("editMessageText")[-1]


def test_telegram_schnelle_antwort_ohne_entwurf(tg):
    async def schnell(a, text):
        await a.emit({"type": "delta", "text": "x" * 100})
        return "Hallo!"
    Falsch.tut = schnell
    run(telegram._handle(tg.nachricht("hi")))
    assert tg.texte() == ["Hallo!"] and not tg.texte("editMessageText")


def test_telegram_wartet_auf_internet(tg, monkeypatch):
    schlaf = asyncio.sleep

    async def kurz(s, *a):
        await schlaf(0)
    monkeypatch.setattr(telegram.asyncio, "sleep", kurz)
    tg.fehler["getMe"] = [telegram.TelegramFehler("nicht erreichbar")] * 3
    ruf = telegram._ruf

    async def zaehlt(method, *a, **k):
        if method == "getMe" and not tg.fehler["getMe"]:
            return {"username": "neu"}
        return await ruf(method, *a, **k)
    monkeypatch.setattr(telegram, "_ruf", zaehlt)
    assert run(telegram._verbinden()) and telegram.status["bot"] == "@neu" and telegram.status["running"] and not telegram.status["error"]
    tg.fehler["getMe"] = [telegram.TelegramFehler("Unauthorized", 401)]
    assert run(telegram._verbinden()) is False and "BotFather" in telegram.status["error"]


def test_telegram_weitergeleitetes_an_den_assistenten(tg, monkeypatch):
    from flexano import assistent
    vorher = settings.get("assistent")
    settings.set("assistent", {**assistent.DEFAULT, "enabled": True, "telegram_forward": True})

    async def analyze(mid, hint=""):
        return {**assistent.get(mid), "analyse": {"kurz": "Essen?", "entwuerfe": []}}
    monkeypatch.setattr(assistent, "analyze", analyze)
    try:
        run(telegram._handle(tg.nachricht("Kommst du?", forward_origin={"type": "hidden_user", "sender_user_name": "Lisa"})))
    finally:
        settings.set("assistent", vorher)
    assert not Falsch.laeufe and "Lisa" in tg.texte()[-1]


def test_jeder_befehl_hat_eine_beschreibung():
    assert all(d and len(d) <= 256 for _, d, _ in befehle.COMMANDS) and store
