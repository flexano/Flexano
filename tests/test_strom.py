"""Laufende Aufträge: Die Seite kann nach einer Unterbrechung weiterlesen, Inkognito steht nur im Arbeitsspeicher."""
import asyncio
import json

import pytest

from fastapi.testclient import TestClient
from flexano import agent, server, store, strom
from flexano.config import settings
from test_agent import modell  # noqa: F401


def lies(stuecke):
    """SSE-Text → [(Nummer, Meldung)]"""
    out = []
    for s in "".join(stuecke).split("\n\n"):
        if s.startswith("id: "):
            nr, daten = s.split("\n")
            out.append((int(nr[4:]), json.loads(daten[6:])))
    return out


async def alles(s, ab=0):
    return lies([x async for x in s.lesen(ab)])


@pytest.fixture(autouse=True)
def leer():
    strom.STROEME.clear()
    agent.INKOGNITO.clear()
    yield
    strom.STROEME.clear()
    agent.INKOGNITO.clear()


def test_liest_alles_und_endet_mit_der_antwort():
    async def los():
        s = strom.Strom("a", "Hallo?")
        leser = asyncio.create_task(alles(s))
        await asyncio.sleep(0)
        s.melden({"type": "status", "text": "denkt"})
        await asyncio.sleep(0)
        s.melden({"type": "final", "text": "Teil eines Helfers", "depth": 1})
        s.melden({"type": "final", "text": "Fertig."})
        s.melden({"type": "final", "text": ""})  # zählt nicht mehr
        return await asyncio.wait_for(leser, 2)
    evs = asyncio.run(los())
    assert [e["type"] for _, e in evs] == ["session", "status", "final", "final"] and evs[-1][1]["text"] == "Fertig." and evs[0][1]["frage"] == "Hallo?"
    assert [n for n, _ in evs] == [1, 2, 3, 4]


def test_weiterlesen_ab_der_unterbrochenen_stelle():
    async def los():
        s = strom.Strom("a")
        for x in ("Das ", "ist ", "die ", "Antwort"):
            s.melden({"type": "delta", "text": x})
        ganz = lies([await anext(g := s.lesen(0)), await anext(g)])
        await g.aclose()  # Handy gesperrt
        s.melden({"type": "delta", "text": "."})
        s.melden({"type": "final", "text": "Das ist die Antwort."})
        return ganz, await alles(s, ganz[-1][0]), s
    ganz, rest, s = asyncio.run(los())
    assert ganz[1] == (5, {"type": "delta", "text": "Das ist die Antwort"}), "viele kleine Stücke kommen als eines"
    assert [e for _, e in rest] == [{"type": "delta", "text": "."}, {"type": "final", "text": "Das ist die Antwort."}]
    assert not s._warten


def test_zusammenfassen_laesst_neuanfang_und_helfer_getrennt():
    evs = [{"type": "delta", "text": "a"}, {"type": "delta", "text": "b"}, {"type": "delta", "reset": True, "text": ""}, {"type": "delta", "text": "c"},
           {"type": "delta", "text": "x", "depth": 1}, {"type": "status", "text": "s"}, {"type": "delta", "text": "d"}]
    assert strom.zusammenfassen(evs, 10) == [(12, {"type": "delta", "text": "ab"}), (14, {"type": "delta", "reset": True, "text": "c"}),
                                              (15, {"type": "delta", "text": "x", "depth": 1}), (16, {"type": "status", "text": "s"}), (17, {"type": "delta", "text": "d"})]
    assert evs[0] == {"type": "delta", "text": "a"}  # das Original bleibt, andere lesen noch daraus


def test_fertiges_bleibt_eine_weile_liegen(monkeypatch):
    s, geheim, offen = strom.Strom("a"), strom.Strom("b", inkognito=True), strom.Strom("c")
    for x in (s, geheim):
        x.melden({"type": "final", "text": "ok"})
    assert strom.suche("a") is s and strom.suche("b") is geheim and [x["session"] for x in strom.laufende()] == ["c"]
    jetzt = strom.time.time()
    monkeypatch.setattr(strom.time, "time", lambda: jetzt + 5 * 60)
    assert strom.suche("a") is s and strom.suche("b") is None, "von Inkognito bleibt nichts liegen"
    monkeypatch.setattr(strom.time, "time", lambda: jetzt + 60 * 60)
    assert strom.suche("a") is None and strom.suche("c") is offen


def test_neuer_auftrag_ersetzt_den_alten():
    strom.Strom("a", "eins").melden({"type": "final", "text": "ok"})
    neu = strom.Strom("a", "zwei")
    assert strom.suche("a") is neu is strom.suche("a", neu.id) and strom.suche("a", "alt") is None


# ------------------------------------------------------------------ über die Schnittstelle
@pytest.fixture
def client(modell):  # noqa: F811
    settings.set("server.password", "")
    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c:
        yield c


def chat(client, text, **mehr):
    r = client.post("/api/chat", json={"message": text, **mehr})
    assert r.status_code == 200
    return [e for _, e in lies([r.text])]


def test_antwort_nachholen(client, modell):  # noqa: F811
    modell.antworten = ["Es sind zwölf Äpfel in der Kiste."]
    evs = chat(client, "Wie viele Äpfel sind in der Kiste?")
    sid, lauf = evs[0]["session"], evs[0]["lauf"]
    r = client.get(f"/api/chat/strom?session_id={sid}&ab=1&lauf={lauf}")
    nach = [e for _, e in lies([r.text])]
    assert nach[-1]["type"] == "final" and nach[-1]["text"] == "Es sind zwölf Äpfel in der Kiste." and "session" not in [e["type"] for e in nach]
    assert client.get(f"/api/chat/strom?session_id={sid}&lauf=anderer").status_code == 404 and client.get("/api/chat/strom?session_id=gibtsnicht").status_code == 404
    assert client.get("/api/chat/laufend").json() == []


def test_absturz_laesst_niemanden_warten(client, modell, monkeypatch):  # noqa: F811
    async def kaputt(self, *a, **k):
        raise RuntimeError("Platte voll")
    monkeypatch.setattr(agent.Agent, "run", kaputt)
    evs = chat(client, "Hallo")
    assert evs[-1] == {"type": "final", "text": "⚠️ Platte voll", "session": evs[0]["session"]}


def test_inkognito_kennt_die_letzte_nachricht_und_schreibt_nichts(client, modell):  # noqa: F811
    vorher = store.q("SELECT COUNT(*) n FROM messages", (), one=True)["n"], len(store.list_sessions(500))
    geschrieben = []
    modell.antworten = [lambda m, t: geschrieben.append(store.q("SELECT COUNT(*) n FROM messages", (), one=True)["n"]) or "Der Hund heißt Bello.", "Bello."]
    sid = chat(client, "Mein Hund heißt Bello.", incognito=True)[0]["session"]
    assert sid.startswith("inkognito-") and geschrieben == [vorher[0]], "auch während der Arbeit steht nichts in der Datenbank"
    assert chat(client, "Wie heißt mein Hund?", incognito=True, session_id=sid)[0]["session"] == sid
    verlauf = [m["content"] for m in modell.anfragen[-1]["messages"] if m["role"] in ("user", "assistant")]
    assert "Mein Hund heißt Bello." in verlauf[0] and "Der Hund heißt Bello." in verlauf[1]
    assert (store.q("SELECT COUNT(*) n FROM messages", (), one=True)["n"], len(store.list_sessions(500))) == vorher
    normal = chat(client, "Hallo", session_id=sid)[0]["session"]
    assert normal != sid, "ohne Inkognito geht es nicht im geheimen Gespräch weiter"
    client.delete(f"/api/sessions/{sid}")
    assert sid not in agent.INKOGNITO


def test_inkognito_verfaellt(monkeypatch):
    a = agent.inkognito_gespraech()
    assert agent.inkognito_gespraech(a) == a and agent.inkognito_gespraech("erfunden") != "erfunden"
    jetzt = agent.time.time()
    monkeypatch.setattr(agent.time, "time", lambda: jetzt + 3 * 3600)
    assert agent.inkognito_gespraech(a) != a


def test_dieselbe_nachricht_zweimal_arbeitet_nur_einmal(client, modell):  # noqa: F811
    """Bricht die Verbindung beim Senden ab, schickt die Seite dieselbe Nummer noch einmal."""
    modell.antworten += ["Eins.", "Zwei."]
    a, b = (lies([client.post("/api/chat", json={"message": "Hallo?", "lauf": "0123456789abcdef"}).text]) for _ in range(2))
    assert a[0][1]["lauf"] == b[0][1]["lauf"] == "0123456789abcdef" and a[-1][1]["text"] == b[-1][1]["text"]
    sid = a[0][1]["session"]
    assert [m["role"] for m in store.get_messages(sid)] == ["user", "assistant"]
    assert client.get("/api/chat/strom?session_id=&lauf=0123456789abcdef").status_code == 200, "auch ohne Gespräch zu finden"
    assert client.get(f"/api/chat/strom?session_id={sid}&laufend=1").status_code == 404, "schon fertig: Die Seite lädt dann das Gespräch"
    assert client.post("/api/chat", json={"message": "Hallo?", "lauf": "../x"}).status_code == 200


def test_geloeschtes_gespraech_kommt_aus_dem_papierkorb_zurueck(client):
    sid = store.new_session("Urlaub / Plan")
    store.add_message(sid, {"role": "user", "content": "Wohin im Sommer?"})
    store.add_message(sid, {"role": "assistant", "content": "Nach Dänemark.", "meta": {"model": "x"}})
    store.session_update(sid, pinned=1)
    kid = client.delete(f"/api/sessions/{sid}").json()["papierkorb"]
    assert kid and not store.session_get(sid) and not store.search_sessions("Dänemark")
    da = next(e for e in client.get("/api/papierkorb").json()["items"] if e["id"] == kid)
    assert da["was"] == "Gespräch" and da["titel"] == "Urlaub / Plan"
    assert client.post(f"/api/papierkorb/{kid}/zurueck").json()["ok"]
    s, m = store.session_get(sid), store.get_messages(sid)
    assert s["title"] == "Urlaub / Plan" and s["pinned"] and [x["content"] for x in m] == ["Wohin im Sommer?", "Nach Dänemark."] and m[1]["meta"] == {"model": "x"}
    assert store.search_sessions("Dänemark")[0]["session_id"] == sid
    store.delete_session(sid)
    assert client.delete(f"/api/sessions/{store.new_session('leer')}").json()["papierkorb"] == "", "ein leeres Gespräch ist kein Müll"


def test_im_gespraech_stehen_deine_worte_und_kleine_bilder(client, modell):  # noqa: F811
    import base64
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (900, 600), (200, 30, 30, 128)).save(buf, "PNG")
    modell.antworten += ["Ein rotes Bild.", "Ein rotes Bild."]
    evs = lies([client.post("/api/chat", json={"message": "Was ist das?", "images": [{"mime": "image/png", "data": base64.b64encode(buf.getvalue()).decode()}]}).text])
    m = next(x for x in store.get_messages(evs[0][1]["session"]) if x["role"] == "user")
    assert m["meta"]["text"] == "Was ist das?" and len(m["meta"]["bilder"]) == 1 and m["meta"]["bilder"][0].startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(m["meta"]["bilder"][0].split(",")[1]))) as klein:
        assert max(klein.size) == 320
