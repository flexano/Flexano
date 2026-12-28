"""Tests: Abgleich mit Notion. Ein nachgebautes Notion mit Unterpunkten, Einfügen an einer Stelle und Anfragen-Limit.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import notion, notizen  # noqa: E402
from flexano.config import settings  # noqa: E402

START = "11111111-1111-1111-1111-111111111111"


def run(c):
    return asyncio.run(c)


class Fake:
    """Notion im Kleinen: Seiten und Blöcke mit denselben Regeln (höchstens 100 je Anfrage, zwei Ebenen, „after“)."""
    def __init__(self, position=True):
        self.seiten, self.bloecke, self.kinder, self.n = {}, {}, {START: []}, 0
        self.position, self.limit, self.anfragen, self.uhr = position, 0, [], "2020-01-01T00:00:00.000Z"

    def neu(self, x: dict, tief: int = 0) -> str:
        assert tief <= 2, "zu tief verschachtelt"
        self.n += 1
        bid, art = f"b{self.n}", x["type"]
        inhalt = {k: v for k, v in x[art].items() if k != "children"}
        self.bloecke[bid] = {"id": bid, "type": art, art: self._rt(inhalt)}
        self.kinder[bid] = [self.neu(k, tief + 1) for k in x[art].get("children") or []]
        return bid

    @staticmethod
    def _rt(inhalt):
        if "rich_text" in inhalt:
            for r in inhalt["rich_text"]:
                assert len(r["text"]["content"]) <= 2000
            return {**inhalt, "rich_text": [{"plain_text": r["text"]["content"], "annotations": r.get("annotations") or {}, "href": (r["text"].get("link") or {}).get("url")} for r in inhalt["rich_text"]]}
        return inhalt

    def weg(self, bid):
        for k in self.kinder.pop(bid, []):
            self.weg(k)
        self.bloecke.pop(bid, None)
        for v in self.kinder.values():
            if bid in v:
                v.remove(bid)

    def seite(self, titel, bloecke=(), eltern=START):
        self.n += 1
        pid = f"{self.n:08d}-0000-0000-0000-000000000000"
        self.seiten[pid] = {"id": pid, "titel": titel, "edited": self.uhr}
        self.kinder[pid] = [self.neu(b) for b in bloecke]
        self.bloecke[pid] = {"id": pid, "type": "child_page", "child_page": {"title": titel}}
        self.kinder[eltern].append(pid)
        return pid

    def handler(self, req: httpx.Request):
        p, m = req.url.path.replace("/v1", "", 1), req.method
        body = json.loads(req.content) if req.content else {}
        self.anfragen.append((m, p))
        if self.limit:
            self.limit -= 1
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"message": "rate limited"})
        teile = p.strip("/").split("/")
        if p == "/pages" and m == "POST":
            assert len(body.get("children", [])) <= 100
            return httpx.Response(200, json={"id": self.seite(body["properties"]["title"]["title"][0]["text"]["content"], body.get("children", []))})
        if teile[0] == "pages":
            pg = self.seiten.get(teile[1])
            if not pg:
                return httpx.Response(404, json={"message": "Could not find page"})
            if m == "PATCH":
                pg["titel"] = body["properties"]["title"]["title"][0]["text"]["content"]
            return httpx.Response(200, json={"id": teile[1], "last_edited_time": pg["edited"], "in_trash": pg.get("weg", False),
                                             "properties": {"title": {"type": "title", "title": [{"plain_text": pg["titel"]}]}}})
        bid = teile[1]
        if bid not in self.kinder:
            return httpx.Response(404, json={"message": "Could not find block"})
        if len(teile) == 3:
            if m == "GET":
                ks, ab = self.kinder[bid], int(req.url.params.get("start_cursor") or 0)
                teil = [{**self.bloecke[k], "has_children": bool(self.kinder.get(k))} for k in ks[ab:ab + 100]]
                mehr = ab + 100 < len(ks)
                return httpx.Response(200, json={"results": teil, "has_more": mehr, "next_cursor": str(ab + 100) if mehr else None})
            assert len(body["children"]) <= 100
            if "position" in body and not self.position:
                return httpx.Response(400, json={"message": "body.position should be not present"})
            ks = self.kinder[bid]
            if "after" in body:
                if body["after"] not in ks:
                    return httpx.Response(400, json={"message": "after ist kein Kind"})
                an = ks.index(body["after"]) + 1
            else:
                an = 0 if body.get("position", {}).get("type") == "start" else len(ks)
            neue = [self.neu(x) for x in body["children"]]
            ks[an:an] = neue
            return httpx.Response(200, json={"results": [self.bloecke[k] for k in (ks[an:] if "after" in body else neue)]})
        if m == "DELETE":
            self.weg(bid)
            return httpx.Response(200, json={})
        if m == "PATCH":
            art = self.bloecke[bid]["type"]
            assert art in body, f"{art} fehlt in {body}"
            self.bloecke[bid][art] = {**self.bloecke[bid][art], **self._rt(body[art])}
            return httpx.Response(200, json=self.bloecke[bid])
        return httpx.Response(500)

    def text(self, pid):
        async def lesen():
            n = notion.Notion("x")
            try:
                return notion._text((await n.lesen(pid))[0])
            finally:
                await n.close()
        return run(lesen())

    def zeit(self, pid, wann="2099-01-01T00:00:00.000Z"):
        self.seiten[pid]["edited"] = wann


@pytest.fixture(params=[True, False], ids=["position", "ohne position"])
def nn(monkeypatch, request):
    f = Fake(request.param)
    monkeypatch.setattr(notion, "HTTP_TRANSPORT", httpx.MockTransport(f.handler))
    monkeypatch.setattr(notion, "token", lambda: "secret_test")
    settings.set("notizen.notion", {"enabled": True, "parent": "https://www.notion.so/Flexano-" + START.replace("-", "")})
    notizen._store([])
    yield f
    settings.set("notizen.notion", {})
    notizen._store([])


def note(nid):
    return next(n for n in notizen.all_notes() if n["id"] == nid)


def P(text, art="paragraph", **mehr):
    return {"type": art, art: {"rich_text": [{"type": "text", "text": {"content": text}}], **mehr}}


@pytest.mark.parametrize("link,seite", [
    ("https://www.notion.so/Meine-Seite-0123456789abcdef0123456789abcdef?pvs=4", "01234567-89ab-cdef-0123-456789abcdef"),
    ("https://www.notion.so/team/0123456789abcdef0123456789abcdef?v=ffffffffffffffffffffffffffffffff", "01234567-89ab-cdef-0123-456789abcdef"),
    ("https://www.notion.so/team/ffffffffffffffffffffffffffffffff?v=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee&p=0123456789abcdef0123456789abcdef&pm=s", "01234567-89ab-cdef-0123-456789abcdef"),
    ("https://www.notion.so/Seite-0123456789abcdef0123456789abcdef#ffffffffffffffffffffffffffffffff", "01234567-89ab-cdef-0123-456789abcdef"),
    ("01234567-89ab-cdef-0123-456789abcdef", "01234567-89ab-cdef-0123-456789abcdef"),
    ("https://www.notion.so/ohne", ""), ("", ""),
])
def test_link_lesen(link, seite):
    assert notion.page_id(link) == seite


def test_in_beide_richtungen(nn):
    a = notizen.save({"title": "Einkauf", "text": "# Heute\n- Milch\n- Brot", "ki": "bedarf"})
    notizen.save({"title": "Tagebuch", "text": "GEHEIM", "ki": "privat"})
    r = run(notion.abgleich())
    assert r["ok"] and r["up"] == 1  # privat bleibt daheim
    pid = note(a["id"])["notion_id"]
    assert nn.text(pid) == "# Heute\n- Milch\n- Brot" and "GEHEIM" not in json.dumps(nn.bloecke) + json.dumps(nn.seiten)
    # in Notion geändert → kommt zurück, die alte Fassung bleibt hier erhalten
    nn.weg(nn.kinder[pid][2])
    nn.kinder[pid].append(nn.neu(P("Eier", "bulleted_list_item")))
    nn.zeit(pid)
    assert run(notion.abgleich())["down"] == 1
    assert note(a["id"])["text"] == "# Heute\n- Milch\n- Eier" and notizen.fassungen(a["id"])[0]["text"] == "# Heute\n- Milch\n- Brot"
    # hier geändert → geht hoch
    notizen.save({"id": a["id"], "text": "Nur noch Kaffee"})
    assert run(notion.abgleich())["up"] == 1 and nn.text(pid) == "Nur noch Kaffee"
    assert run(notion.abgleich())["msg"].startswith("Notion: 0 hochgeladen, 0")  # danach ist Ruhe
    # neue Seite in Notion → neue Notiz
    nn.seite("Aus Notion", [P("Hallo")])
    assert run(notion.abgleich())["new"] == 1
    assert any(n["title"] == "Aus Notion" and n["text"] == "Hallo" and n["ki"] == "bedarf" for n in notizen.all_notes())


def test_lange_notiz_kommt_ganz_an_und_bleibt_ganz(nn):
    text = "\n".join(f"Zeile {i}" for i in range(260))
    a = notizen.save({"title": "Lang", "text": text})
    assert run(notion.abgleich())["up"] == 1
    pid = note(a["id"])["notion_id"]
    assert nn.text(pid) == text
    nn.zeit(pid)  # jemand hat in Notion nur hineingesehen/gespeichert
    assert run(notion.abgleich())["down"] == 0 and note(a["id"])["text"] == text


def test_nur_geaendertes_wird_angefasst(nn):
    """Bilder, Tabellen und unveränderte Zeilen (mit Fettdruck) bleiben in Notion, wie sie sind."""
    fett = {"type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": "Wichtig"}, "annotations": {"bold": True}}, {"type": "text", "text": {"content": ": Schlüssel mitnehmen"}}]}}
    bild = {"type": "image", "image": {"type": "external", "external": {"url": "https://x.y/z.png"}}}
    pid = nn.seite("Reise", [P("Packen", "heading_1"), fett, bild, P("Zahnbürste", "to_do", checked=False), P("Pass", "to_do", checked=True), P("Achtung", "callout"), P("Ende")])
    run(notion.abgleich())
    n = next(x for x in notizen.all_notes() if x["title"] == "Reise")
    assert n["text"] == "# Packen\n**Wichtig**: Schlüssel mitnehmen\n[ ] Zahnbürste\n[x] Pass\n> Achtung\nEnde"
    vorher = list(nn.kinder[pid])
    notizen.save({"id": n["id"], "text": "# Packen\n**Wichtig**: Schlüssel mitnehmen\n[x] Zahnbürste\n[ ] Ladekabel\n[x] Pass\n> Achtung, Flüssigkeiten!\nEnde"})
    nn.anfragen.clear()
    assert run(notion.abgleich())["ok"]
    nachher = nn.kinder[pid]
    assert [x for x in nachher if x in vorher] == vorher and len(nachher) == len(vorher) + 1  # alles noch da, nur eine Zeile dazu
    assert nn.text(pid) == note(n["id"])["text"]
    assert nn.bloecke[vorher[5]]["type"] == "callout" and nn.bloecke[vorher[2]]["type"] == "image"
    assert sum(m == "DELETE" for m, _ in nn.anfragen) == 0 and sum(m == "PATCH" for m, _ in nn.anfragen) == 3


def test_alles_geloescht_laesst_fremdes_stehen(nn):
    bild = {"type": "image", "image": {"external": {"url": "https://x.y/z.png"}}}
    liste = {"type": "toggle", "toggle": {"rich_text": [{"type": "text", "text": {"content": "Mit Bild"}}], "children": [bild]}}
    pid = nn.seite("S", [P("a"), bild, liste, P("b")])
    run(notion.abgleich())
    n = next(x for x in notizen.all_notes() if x["title"] == "S")
    assert n["text"] == "a\n▸ Mit Bild\nb"
    notizen.save({"id": n["id"], "text": "neu"})
    run(notion.abgleich())
    arten = [nn.bloecke[k]["type"] for k in nn.kinder[pid]]
    assert "image" in arten and "toggle" in arten and "neu" in nn.text(pid) and "\nb" not in nn.text(pid)


@pytest.mark.parametrize("alt,neu", [
    ("- A\n- B", "- A\n  - eins\n  - zwei\n- B"),
    ("- A\n  - eins\n- B\n  - y", "- A\n  - eins\n  - y"),
    ("- A\n  - x", "- A\n- B\n  - x"),
    ("a\nb\nc", "c\nb\na"),
    ("Ende", "Anfang\nMitte\nEnde"),
    ("- A\n  - x\n    - tief", "- A\n  - x\n    - tief\n    - tiefer\n- Schluss"),
    ("1. eins\n2. zwei", "1. eins\n2. anderthalb\n3. zwei"),
    ("a", "```python\nprint('hi')\n\nx = 1\n```\n\n---\n> Zitat\n▸ Auf"),
    ("", "Hallo\n\nWelt"),
    ("Hallo\n\nWelt", "Hallo\nWelt"),
    ("Adresse:\n  Weg 1\n  Berlin", "Adresse:\n  Weg 2\n  Berlin\n## Neu\nText mit [Link](https://a.b/c) und **fett** und `code`"),
])
def test_jede_aenderung_kommt_genau_so_an(nn, alt, neu):
    a = notizen.save({"title": "T", "text": alt})
    run(notion.abgleich())
    pid = note(a["id"])["notion_id"]
    assert nn.text(pid) == alt
    notizen.save({"id": a["id"], "text": neu})
    assert run(notion.abgleich())["ok"]
    assert nn.text(pid) == neu
    nn.zeit(pid)
    assert run(notion.abgleich())["down"] == 0 and note(a["id"])["text"] == neu  # und wird nicht zurückverändert


def test_andere_schreibweisen_bleiben_hier_stehen(nn):
    text = "* Stern\n- [ ] offen\n1) erstens\n1) zweitens\n***\n\tEingerückt"
    a = notizen.save({"title": "T", "text": text})
    run(notion.abgleich())
    pid = note(a["id"])["notion_id"]
    nn.zeit(pid)
    assert run(notion.abgleich())["down"] == 0 and note(a["id"])["text"] == text
    assert nn.text(pid) == "- Stern\n[ ] offen\n1. erstens\n2. zweitens\n---\nEingerückt"


def test_geloeschte_notiz_kommt_nicht_zurueck(nn):
    a = notizen.save({"title": "Weg damit", "text": "x"})
    run(notion.abgleich())
    pid = note(a["id"])["notion_id"]
    assert notizen.delete(a["id"])
    assert run(notion.abgleich())["new"] == 0 and not notizen.all_notes() and pid in nn.seiten  # in Notion bleibt die Seite
    items = notizen._alles()
    items[0]["weg"] = time.time() - 40 * 86400
    notizen._store(items)  # Papierkorb abgelaufen
    assert notizen.papierkorb() == [] and "x" not in json.dumps(notizen._alles()[0].get("text", ""))
    assert run(notion.abgleich())["new"] == 0 and not notizen.all_notes()


def test_beide_seiten_geaendert_verliert_nichts(nn):
    a = notizen.save({"title": "T", "text": "alt"})
    run(notion.abgleich())
    run(notion.abgleich())
    pid = note(a["id"])["notion_id"]
    nn.weg(nn.kinder[pid][0])
    nn.kinder[pid].append(nn.neu(P("aus Notion")))
    nn.zeit(pid)
    notizen.save({"id": a["id"], "text": "von hier"})
    assert run(notion.abgleich())["up"] == 1 and nn.text(pid) == "von hier" and note(a["id"])["text"] == "von hier"
    assert ("notion", "aus Notion") in [(f["von"], f["text"]) for f in notizen.fassungen(a["id"])]


def test_aenderung_waehrend_des_abgleichs_geht_nicht_unter(nn, monkeypatch):
    a = notizen.save({"title": "T", "text": "eins"})
    echt = notion.Notion.schreiben

    async def schreiben(self, pid, text):
        await echt(self, pid, text)
        notizen.save({"id": a["id"], "text": "drei"})
    run(notion.abgleich())
    notizen.save({"id": a["id"], "text": "zwei"})
    monkeypatch.setattr(notion.Notion, "schreiben", schreiben)
    run(notion.abgleich())
    assert note(a["id"])["dirty"]
    monkeypatch.setattr(notion.Notion, "schreiben", echt)
    run(notion.abgleich())
    assert nn.text(note(a["id"])["notion_id"]) == "drei" and not note(a["id"])["dirty"]


def test_eine_kaputte_seite_haelt_die_anderen_nicht_auf(nn):
    a = notizen.save({"title": "Weg", "text": "x"})
    run(notion.abgleich())
    pid = note(a["id"])["notion_id"]
    del nn.seiten[pid]
    nn.weg(pid)
    b = notizen.save({"title": "Neu", "text": "y"})
    r = run(notion.abgleich())
    assert not r["ok"] and r["up"] == 1 and note(b["id"])["notion_id"] and "Weg" in r["msg"]


def test_in_notion_geloescht_bleibt_hier(nn):
    a = notizen.save({"title": "T", "text": "x"})
    run(notion.abgleich())
    nn.seiten[note(a["id"])["notion_id"]]["weg"] = True
    assert run(notion.abgleich())["ok"]
    assert note(a["id"])["text"] == "x" and not note(a["id"])["notion"]


def test_zu_viele_anfragen_wird_abgewartet(nn, monkeypatch):
    pausen = []

    async def sleep(s):
        pausen.append(s)
    monkeypatch.setattr(notion.asyncio, "sleep", sleep)
    notizen.save({"title": "T", "text": "x"})
    nn.limit = 3
    assert run(notion.abgleich())["up"] == 1 and len(pausen) == 3 and len(nn.seiten) == 1
    nn.limit = 99
    r = run(notion.abgleich())
    assert not r["ok"] and "überlastet" in r["msg"]


def test_schluessel_falsch_und_nicht_eingerichtet(nn, monkeypatch):
    notizen.save({"title": "T", "text": "x"})
    monkeypatch.setattr(notion, "HTTP_TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(401, json={})))
    r = run(notion.abgleich())
    assert not r["ok"] and "ungültig" in r["msg"] and not notion.SYNC["running"]
    settings.set("notizen.notion", {})
    assert not run(notion.abgleich())["ok"] and not notion.faellig()


def test_privat_gemacht_geht_nicht_mehr_hinaus(nn):
    a = notizen.save({"title": "T", "text": "offen"})
    run(notion.abgleich())
    notizen.save({"id": a["id"], "ki": "privat", "text": "GEHEIM"})
    run(notion.abgleich())
    assert "GEHEIM" not in json.dumps(nn.bloecke)
