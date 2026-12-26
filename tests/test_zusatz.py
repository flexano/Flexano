"""Wissensbasis, Rückgängig, Aufgabenliste, eigene Werkzeuge, Anhänge."""
import asyncio
import base64
import io
import json
import os
import tempfile
import zipfile
from datetime import date, timedelta

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import features as F  # noqa: E402
from flexano import store  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.tools import Ctx, active_tools, run_tool  # noqa: E402


@pytest.fixture
def wd(tmp_path):
    alt = settings.get("tools.workdir")
    settings.set("tools.workdir", str(tmp_path))
    yield tmp_path
    settings.set("tools.workdir", alt)


def use(tool, /, **args):
    async def emit(ev):
        pass

    async def yes(*a, **k):
        return True
    return asyncio.run(run_tool(tool, args, Ctx(emit=emit, approve=yes)))[0]


# ------------------------------------------------------------------ Wissensbasis
@pytest.fixture
def wissen():
    yield
    for d in F.knowledge_list():
        F.knowledge_delete(d["id"])


def test_wissen_findet_beugungen_und_fuellwoerter_stoeren_nicht(wd, wissen):
    (wd / "vertrag.txt").write_text("Die Kündigungsfrist beträgt drei Monate zum Quartalsende.\n" * 3, "utf-8")
    (wd / "rezept.txt").write_text("Der Kuchen und die Sahne, das ist der Anfang. Der Ofen ist heiß.\n" * 3, "utf-8")
    assert "aufgenommen" in use("knowledge_add", path="vertrag.txt")
    assert "aufgenommen" in use("knowledge_add", path="rezept.txt")
    hits = F.knowledge_search("Wie ist das mit den Kündigungsfristen?")
    assert hits and hits[0]["name"] == "vertrag.txt" and all(h["name"] == "vertrag.txt" for h in hits)
    assert F.knowledge_search("der die das") == [] and F.knowledge_search('"; DROP TABLE kdocs; --') == []


def test_wissen_doppelt_und_gleicher_name(wd, wissen):
    a, b = wd / "a", wd / "b"
    a.mkdir(), b.mkdir()
    (a / "README.md").write_text("Erste Anleitung über Drachen", "utf-8")
    (b / "README.md").write_text("Zweite Anleitung über Vulkane", "utf-8")
    F.knowledge_add(a / "README.md")
    assert "schon in der Wissensbasis" in F.knowledge_add(a / "README.md")
    assert "bleibt daneben bestehen" in F.knowledge_add(b / "README.md")  # nie still ersetzen
    assert len(F.knowledge_list()) == 2 and F.knowledge_search("Drachen") and F.knowledge_search("Vulkane")


def test_wissen_ganz_oder_gar_nicht(wd, wissen, monkeypatch):
    (wd / "x.txt").write_text("Inhalt über Leuchttürme", "utf-8")
    with pytest.raises(Exception):
        store.many(("INSERT INTO kdocs VALUES(?,?,?,?,?)", [("halb", "halb", "", 0, 1)]), ("INSERT INTO gibtsnicht VALUES(?)", [(1,)]))
    assert not store.q("SELECT 1 FROM kdocs WHERE id='halb'")
    (wd / "bild.bin").write_bytes(b"\0\1\2" * 50)
    assert "Kein Text" in F.knowledge_add(wd / "bild.bin") and not F.knowledge_list()


def test_abschnitte_verlieren_nichts():
    text = "\n\n".join(f"Absatz {i}: " + "wort " * (i % 60) + "." for i in range(200))
    parts = F._chunks(text)
    assert all(len(p) <= 1200 for p in parts) and all(any(f"Absatz {i}:" in p for p in parts) for i in range(200))
    assert F._chunks("a" * 5000) and sum(map(len, F._chunks("a" * 5000))) >= 5000 and F._chunks("") == []


# ------------------------------------------------------------------ Rückgängig
def test_rueckgaengig_nur_mit_echter_nummer(wd):
    p = wd / "text.txt"
    p.write_text("alt", "utf-8")
    F.checkpoint(p, "Probe")
    F.checkpoint(p, "Probe 2")  # sofort danach: eigener Punkt, nicht derselbe
    ids = [c["id"] for c in F.checkpoints_list(20) if c["path"] == str(p)]
    assert len(ids) == 2
    p.write_text("neu", "utf-8")
    for bad in ("../../etc", "", "..", "12/../..", "abc"):
        assert "nicht gefunden" in F.checkpoint_restore(bad)
    assert "Wiederhergestellt" in F.checkpoint_restore(ids[-1]) and p.read_text("utf-8") == "alt"


# ------------------------------------------------------------------ Aufgabenliste
@pytest.fixture
def liste():
    vorher = {t["id"] for t in F.todos()}
    yield
    for t in F.todos():
        if t["id"] not in vorher:
            F.todo_delete(t["id"])


def test_aufgaben_in_worten(liste):
    assert "fällig" in use("todo", action="add", text="Steuer machen", due="morgen")
    t = next(t for t in F.todos() if t["text"] == "Steuer machen")
    assert t["due"] == (date.today() + timedelta(days=1)).isoformat()
    assert "verstehe ich nicht" in use("todo", action="add", text="x", due="irgendwann mal")
    assert "fehlt der Text" in use("todo", action="add", text="  ")
    assert "Steuer machen" in use("todo", action="list") and "morgen" in use("todo", action="list")
    assert "Erledigt: Steuer machen" in use("todo", action="done", id="steuer")
    out = use("todo", action="list")
    assert "Steuer machen" not in out and "1 erledigte nicht gezeigt" in out and "Steuer machen" in use("todo", action="list", all=True)


def test_aufgaben_mehrdeutig_und_unbekannt(liste):
    use("todo", action="add", text="Mama anrufen")
    use("todo", action="add", text="Papa anrufen")
    out = use("todo", action="done", id="anrufen")
    assert "mehrere" in out and "Mama" in out and "Papa" in out
    assert "gibt es nicht" in use("todo", action="delete", id=999999)
    assert len([t for t in F.todos() if "anrufen" in t["text"] and t["status"] == "offen"]) == 2


# ------------------------------------------------------------------ Eigene Werkzeuge
@pytest.fixture
def werkzeuge():
    yield
    for p in F.PDIR.glob("probe*"):
        p.unlink()


def test_werkzeug_mit_wahrheitswerten_und_anfuehrungszeichen(werkzeuge):
    params = {"laut": {"type": "boolean", "default": True}, "wer": {"type": "string", "default": None}}
    text = 'Sagt "hallo" \\ """ und \n mehr'
    msg = F.plugin_create("probe_eins", text, params, ["wer"], "```python\ndef run(args):\n    return ('HALLO ' if args.get('laut') else 'hallo ') + args['wer']\n```", by_agent=False)
    assert "sofort einsatzbereit" in msg, msg
    p = next(p for p in F.plugins_all() if p["name"] == "probe_eins")
    assert p["description"] == text and p["parameters"] == params and p["required"] == ["wer"] and not p.get("error")
    assert asyncio.run(F.plugin_run("probe_eins", {"wer": "Ä" * 200_000, "laut": True})).endswith("Ä")  # große Eingaben passen nicht in die Befehlszeile


def test_neue_fassung_laesst_die_alte_gelten_bis_zur_freigabe(werkzeuge):
    F.plugin_create("probe_zwei", "alt", {}, [], "def run(args): return 'alt'", by_agent=False)
    assert "fehlerhaft" in F.plugin_create("probe_zwei", "kaputt", {}, [], "def run(args): return (", by_agent=True)
    assert asyncio.run(F.plugin_run("probe_zwei", {})) == "alt"
    assert "bisherige Fassung" in F.plugin_create("probe_zwei", "neu", {}, [], "async def run(args): return 'neu'", by_agent=True)
    assert asyncio.run(F.plugin_run("probe_zwei", {})) == "alt"
    F.plugin_approve("probe_zwei.py.pending", True)
    assert asyncio.run(F.plugin_run("probe_zwei", {})) == "neu"


def test_abgestuerztes_werkzeug_sagt_warum(werkzeuge):
    F.plugin_create("probe_drei", "kaputt", {}, [], "def run(args): return 1/0", by_agent=False)
    assert any(t.name == "plugin_probe_drei" for t in active_tools())
    out = use("plugin_probe_drei")
    assert "abgestürzt" in out and "ZeroDivisionError" in out
    assert "nicht gefunden" in asyncio.run(F.plugin_run("../../x", {}))


# ------------------------------------------------------------------ Bilder und Anhänge
def test_bilder_werden_klein_und_richtig_herum(tmp_path):
    from PIL import Image
    im = Image.new("RGB", (4000, 3000), "red")
    ex = im.getexif()
    ex[274] = 6  # Handyfoto, hochkant aufgenommen
    im.save(tmp_path / "foto.jpg", exif=ex)
    r = F.image_from_file(str(tmp_path / "foto.jpg"))
    out = Image.open(io.BytesIO(base64.b64decode(r["data"])))
    assert r["mime"] == "image/jpeg" and out.size == (1200, 1600)
    Image.new("RGBA", (50, 40), (0, 0, 0, 0)).save(tmp_path / "klein.png")
    r = F.image_from_file(str(tmp_path / "klein.png"))
    assert base64.b64decode(r["data"]) == (tmp_path / "klein.png").read_bytes()  # kleine Bilder bleiben, wie sie sind
    (tmp_path / "kaputt.png").write_bytes(b"kein bild")
    assert F.image_from_file(str(tmp_path / "kaputt.png"))["mime"] == "image/png"


def anhaenge(*files):
    return asyncio.run(F.prepare_attachments([{"path": str(f), "name": f.name} for f in files], ""))


def test_viele_anhaenge_und_nichts_faellt_still_weg(wd):
    files = []
    for i in range(13):
        files.append(wd / f"notiz{i}.txt")
        files[-1].write_text(f"Inhalt Nummer {i}", "utf-8")
    text, images = anhaenge(*files, wd / "weg.txt")
    assert all(f"notiz{i}.txt" in text for i in range(13)) and "Inhalt Nummer 9" in text and "Noch nicht angesehen" in text
    assert "weg.txt ist nicht (mehr) da" in text and not images


def test_anhang_kuerzen_archiv_binaer_und_fremde_ordner(wd, tmp_path_factory):
    (wd / "lang.md").write_text("Zeile\n" * 20000, "utf-8")
    text, _ = anhaenge(wd / "lang.md")
    assert "gekürzt" in text and "read_file" in text and len(text) < 13_000
    with zipfile.ZipFile(wd / "a.zip", "w") as z:
        z.writestr("ordner/datei.txt", "x")
    (wd / "b.dat").write_bytes(bytes(range(256)) * 20)
    text, _ = anhaenge(wd / "a.zip", wd / "b.dat")
    assert "ordner/datei.txt" in text and "Kein Text" in text
    fremd = tmp_path_factory.mktemp("fremd") / "geheim.txt"
    fremd.write_text("geheim", "utf-8")
    text, _ = anhaenge(fremd)
    assert "geheim\n" not in text and "nicht (mehr) da" in text


def test_word_anhang_kommt_als_text(wd):
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_paragraph("Angebot über 1.234 Euro")
    d.save(wd / "angebot.docx")
    text, _ = anhaenge(wd / "angebot.docx")
    assert "Angebot über 1.234 Euro" in text


# ------------------------------------------------------------------ Wetter, Wikipedia, Kalender
class Netz:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def get(self, url, **kw):
        self.calls.append((url, kw))
        data = self.answers.pop(0)

        class R:
            def raise_for_status(self): pass
            def json(self): return data
        return R()


def test_wikipedia_sprache_kommt_nicht_in_die_adresse(monkeypatch):
    from flexano import providers
    net = Netz({"query": {"pages": {"1": {"index": 1, "title": "Turm", "extract": "Ein Turm ist hoch.", "fullurl": "https://de.wikipedia.org/wiki/Turm"},
                                    "2": {"index": 2, "title": "Turm (Schach)", "extract": "Figur"}}}})
    monkeypatch.setattr(providers, "http", lambda *a, **k: net)
    out = use("wikipedia", topic="Turm", lang="evil.example/x?")
    assert net.calls[0][0] == "https://de.wikipedia.org/w/api.php" and "Ein Turm ist hoch." in out and "Auch gefunden: Turm (Schach)" in out


def test_ort_mit_land(monkeypatch):
    from flexano import providers, tools_extra
    net = Netz({"results": [{"name": "Paris", "country": "Frankreich", "latitude": 1, "longitude": 1}, {"name": "Paris", "country": "Vereinigte Staaten", "admin1": "Texas", "latitude": 2, "longitude": 2}]})
    monkeypatch.setattr(providers, "http", lambda *a, **k: net)
    assert asyncio.run(tools_extra._place("Paris, Texas"))["latitude"] == 2 and net.calls[0][1]["params"]["name"] == "Paris"


def test_termin_verschieben_behaelt_die_dauer():
    from flexano import kalender
    out = use("calendar", action="add", title="Probe", start="2031-05-05 10:00", end="2031-05-05 11:30")
    eid = out.split("ID ")[1].split(")")[0]
    try:
        use("calendar", action="update", id=eid, start="2031-05-06 15:00")
        e = kalender.get(eid)
        assert e["end"] - e["start"] == 5400
        assert "Probe" in use("calendar", action="list", **{"from": "2031-05-01", "to": "2031-05-06"})  # der letzte Tag zählt mit
        assert "Gelöscht: " in use("calendar", action="delete", id=eid) and "nicht gefunden" in use("calendar", action="delete", id=eid)
    finally:
        kalender.delete(eid)
    assert "fehlt der Beginn" in use("calendar", action="add", title="Ohne Zeit")


def test_json_schema_der_neuen_werkzeuge_ist_gueltig():
    for t in active_tools():
        s = json.loads(json.dumps(t.parameters))
        assert s["type"] == "object" and set(s.get("required") or []) <= set(s["properties"]), t.name
