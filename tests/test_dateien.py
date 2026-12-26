"""Dateien lesen, ändern, finden – auch so, wie ein schwaches Modell danach fragt."""
import asyncio
import os
import sys
import tempfile
import time

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import dateien as D  # noqa: E402
from flexano import store  # noqa: E402
from flexano.config import settings  # noqa: E402
from flexano.tools import TOOLS, Ctx, access_check, deletes, run_tool  # noqa: E402


@pytest.fixture
def wd(tmp_path, monkeypatch):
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


# ------------------------------------------------------------------ Lesen
def test_lange_datei_in_teilen(wd):
    (wd / "lang.txt").write_text("\n".join(f"Zeile {i} " + "x" * 40 for i in range(1, 1001)), "utf-8")
    out = use("read_file", path="lang.txt")
    assert "(Zeilen 1-" in out and "von 1000)" in out and "Zeile 1 x" in out
    weiter = int(out.rsplit("start_line=", 1)[1])
    zweiter = use("read_file", path="lang.txt", start_line=str(weiter))  # Modelle schicken Zahlen gern als Text
    assert f"{weiter:5}| Zeile {weiter} x" in zweiter and all(line in ("",) or line[:5].strip().isdigit() or line.startswith(("…", str(wd))) for line in zweiter.split("\n"))
    assert "(Zeilen 991-1000 von 1000)" in use("read_file", path="lang.txt", start_line=-10)
    assert "hat nur 1000 Zeilen" in use("read_file", path="lang.txt", start_line=5000)


def test_riesige_zeile_und_binaeres(wd):
    (wd / "min.js").write_text("a" * 300_000 + "\nende\n", "utf-8")
    out = use("read_file", path="min.js")
    assert "Zeichen]" in out and "ende" in out and len(out) < 7000
    (wd / "b.bin").write_bytes(b"\x00\x01\x02" * 100)
    assert "keine Textdatei" in use("read_file", path="b.bin")
    (wd / "leer.txt").write_text("")
    assert "ist leer" in use("read_file", path="leer.txt")
    (wd / "foto.PNG").write_bytes(b"\x89PNG")
    assert "look_at_image" in use("read_file", path="foto.PNG")


@pytest.mark.skipif(sys.platform == "win32", reason="nur Linux/macOS")
def test_geraete_blockieren_nicht(wd):
    os.mkfifo(wd / "rohr")
    t = time.monotonic()
    assert "keine gewöhnliche Datei" in use("read_file", path="rohr")
    assert "keine gewöhnliche Datei" in use("read_file", path="/dev/zero") and time.monotonic() - t < 2


def test_kodierungen(wd):
    (wd / "alt.txt").write_bytes("Größe: 5 €\r\nMüller\r\n".encode("cp1252"))
    assert "Größe: 5 €" in use("read_file", path="alt.txt")
    (wd / "u16.txt").write_text("Grüße", "utf-16")
    assert "Grüße" in use("read_file", path="u16.txt")
    assert use("edit_file", path="alt.txt", old="Müller", new="Meier").startswith("Geändert")
    assert (wd / "alt.txt").read_bytes() == "Größe: 5 €\r\nMeier\r\n".encode("cp1252")  # Kodierung und Zeilenenden bleiben
    use("edit_file", path="alt.txt", old="Meier", new="Мир")
    assert (wd / "alt.txt").read_bytes().decode("utf-8") == "Größe: 5 €\r\nМир\r\n"


def test_fehlt_mit_vorschlag(wd):
    (wd / "Rechnung_2026.txt").write_text("x")
    assert "Rechnung_2026.txt" in use("read_file", path="rechnung-2026.txt")
    assert "Den Ordner gibt es nicht" in use("read_file", path="gibts/nicht.txt")
    assert "Rechnung_2026.txt" in use("read_file", path=".")  # Ordner → gleich der Inhalt


# ------------------------------------------------------------------ Schreiben und Ändern
def test_schreiben(wd):
    assert use("write_file", path="neu/a.txt", content="eins\nzwei\n").startswith("Angelegt") and (wd / "neu/a.txt").read_text() == "eins\nzwei\n"
    assert use("write_file", path="daten.json", content={"a": [1, "ä"]}).startswith("Angelegt") and '"ä"' in (wd / "daten.json").read_text("utf-8")
    assert "ist ein Ordner" in use("write_file", path="neu", content="x")
    assert "Python-Fehler in Zeile 2" in use("write_file", path="k.py", content="a = 1\nb = (\n")
    assert "Kein gültiges JSON" in use("write_file", path="k.json", content='{"a": 1,}')
    assert "⚠️" not in use("write_file", path="gut.py", content="a = 1\n")


def test_aendern_genau_und_grosszuegig(wd):
    f = wd / "p.py"
    f.write_text("def a():\n    x = 1\n    return x\n\n\ndef b():\n\treturn 2\n", "utf-8")
    assert "Zeile 2" in use("edit_file", path="p.py", old="x = 1", new="x = 10")
    assert "    x = 10\n" in f.read_text()
    # Einrückung vergessen: bekommt die der Datei
    out = use("edit_file", path="p.py", old="x = 10\nreturn x", new="x = 11\nif x:\n    return x")
    assert "trotzdem eindeutig" in out and "    x = 11\n    if x:\n        return x\n" in f.read_text()
    # Zeilennummern aus read_file mitkopiert
    use("edit_file", path="p.py", old="    8| \treturn 2", new="    8| \treturn 3")
    assert "\treturn 3\n" in f.read_text()
    # nur der ersten Zeile fehlt die Einrückung
    use("edit_file", path="p.py", old="if x:\n        return x", new="if x:\n        return x + 1")
    assert "    if x:\n        return x + 1\n" in f.read_text()


def test_aendern_mehrdeutig_und_daneben(wd):
    f = wd / "t.txt"
    f.write_text("Apfel\nBirne\nApfel\nKirschkuchen mit Sahne\n", "utf-8")
    assert "2-mal vor (Zeilen 1, 3)" in use("edit_file", path="t.txt", old="Apfel", new="Pflaume")
    assert "2 Stellen" in use("edit_file", path="t.txt", old="Apfel", new="Pflaume", all="true") and f.read_text().count("Pflaume") == 2
    out = use("edit_file", path="t.txt", old="Kirschkuchen mit Sahna", new="x")
    assert "Am ähnlichsten" in out and "    4| Kirschkuchen mit Sahne" in out
    assert "old ist leer" in use("edit_file", path="t.txt", old="", new="x") and "gleich" in use("edit_file", path="t.txt", old="Birne", new="Birne")
    use("edit_file", path="t.txt", old="Birne\n", new="")
    assert f.read_text() == "Pflaume\nPflaume\nKirschkuchen mit Sahne\n"


def test_rechte_der_datei_bleiben(wd):
    f = wd / "s.sh"
    f.write_text("echo 1\n")
    f.chmod(0o755)
    use("edit_file", path="s.sh", old="1", new="2")
    assert sys.platform == "win32" or f.stat().st_mode & 0o777 == 0o755


# ------------------------------------------------------------------ Ordner und Suche
def test_ordner(wd):
    (wd / "Unter").mkdir()
    (wd / "a.txt").write_text("x" * 2500)
    if sys.platform != "win32":
        (wd / "kaputt").symlink_to(wd / "weg")
        assert "Verknüpfung ins Leere" in use("list_dir")
    out = use("list_dir")
    assert out.index("📁 Unter") < out.index("📄 a.txt") and "2,5 KB" in out


def test_suche(wd):
    (wd / "Doku").mkdir()
    (wd / "Doku" / "Rechnung_Müller_2026.txt").write_text("Betrag: 12 Euro\nKündigungsfrist: drei Monate\n", "utf-8")
    (wd / "Doku" / "brief.txt").write_text("Die Frist zur Kündigung ist vorbei.\n", "utf-8")
    (wd / "node_modules").mkdir()
    (wd / "node_modules" / "rechnung.txt").write_text("Kündigungsfrist")
    (wd / ".geheim").mkdir()
    (wd / ".geheim" / "rechnung.txt").write_text("x")
    out = use("search_files", name="mueller rechnung")
    assert "Rechnung_Müller_2026.txt" in out and "node_modules" not in out and ".geheim" not in out
    assert "Zeile 2: Kündigungsfrist: drei Monate" in use("search_files", query="kündigungsfrist")
    assert "brief.txt" in use("search_files", query="kündigung frist") or "alle Wörter" in use("search_files", query="kündigung frist")
    assert "Rechnung_Müller" in use("search_files", name="*.txt", query=r"\d+ Euro", regex=True)
    assert "Nichts gefunden" in use("search_files", name="gibtsnicht") and "ungültig" in use("search_files", query="(", regex="true")
    assert "Gib name" in use("search_files")


def test_suche_in_dokumenten_und_ohne_geheimes(wd):
    import zipfile
    with zipfile.ZipFile(wd / "Vertrag.docx", "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Mietvertrag Wohnung</w:t></w:r></w:p></w:body></w:document>')
    (wd / "secrets.json").write_text('{"key": "Mietvertrag"}')
    out = use("search_files", query="Mietvertrag")
    assert "Vertrag.docx" in out and "secrets.json" not in out
    assert "Mietvertrag Wohnung" in use("read_file", path="Vertrag.docx")
    assert "Word-Dokument" in use("edit_file", path="Vertrag.docx", old="Miet", new="Kauf")


def test_suche_hoert_auf_wenn_gestoppt(wd):
    import threading
    stop = threading.Event()
    stop.set()
    assert D.suchen(wd, "x", stop=stop)[2] == "abgebrochen"


# ------------------------------------------------------------------ Shell, Python, Rechnen, Zeit
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")  # das Hintergrund-Programm überlebt die kurze Test-Schleife
@pytest.mark.skipif(sys.platform == "win32", reason="nur Linux/macOS")
def test_shell(wd):
    assert use("shell", command="echo hallo; exit 3") == "[Exit-Code 3]\nhallo"
    assert "keine Ausgabe" in use("shell", command="true") and "Den Ordner gibt es nicht" in use("shell", command="ls", cwd="weg/da")
    t = time.monotonic()
    out = use("shell", command="echo an; sleep 30 & echo aus")
    assert time.monotonic() - t < 5 and "im hintergrund" in out.lower()
    t = time.monotonic()
    out = use("shell", command="echo los; sleep 30; echo fertig", timeout="1")
    assert time.monotonic() - t < 6 and "Zeitlimit" in out and "los" in out and "fertig" not in out
    assert use("shell", command=r"printf '10%%\r50%%\r100%%\n\033[31mrot\033[0m'") == "[Exit-Code 0]\n100%\nrot"


def test_python(wd):
    (wd / "helfer.py").write_text("WERT = 42\n")
    assert use("python", code="import helfer\nhelfer.WERT") == "[Exit-Code 0]\n42"
    assert use("python", code="```python\nprint('ä')\n```") == "[Exit-Code 0]\nä"
    out = use("python", code="def f():\n    return 1/0\nf()")
    assert "ZeroDivisionError" in out and "_start" not in out and "return 1/0" in out
    (wd / "json.py").write_text("raise SystemExit('untergeschoben')")
    assert "[Exit-Code 0]" in use("python", code="import json\nprint(json.dumps(1))")
    assert not list(wd.glob(".flexano_run*"))


def test_rechnen_und_zeit():
    assert "8" in use("calculator", expression="2^3") and "3" in use("calculator", expression="log(8;2)")
    out = use("now", date="24.12.2026")
    assert "Donnerstag, 24. Dezember 2026" in out and "KW 52" in out and "Jetzt:" in out
    assert "verstehe ich nicht" in use("now", date="irgendwann")


# ------------------------------------------------------------------ Zeitplan
def test_zeitplan_in_worten():
    out = use("schedule_create", name="Test A", schedule="jeden Montag um 7", prompt="x")
    assert "montags um 07:00" in out
    assert "schon geplant" in use("schedule_create", name="test a", schedule="jeden Montag um 7 Uhr", prompt="x")
    assert "nicht verstanden" in use("schedule_create", name="B", schedule="wann du magst", prompt="x")
    assert "schon vorbei" in use("schedule_create", name="B", schedule="01.01.2020 10:00", prompt="x")
    assert "montags um 07:00" in use("schedule_list")
    assert "gibt es nicht" in use("schedule_delete", id="quatsch") and "Gelöscht: Test A" in use("schedule_delete", id="Test A")
    assert not [j for j in store.jobs_all() if j["name"] == "Test A"]


# ------------------------------------------------------------------ Schutz
@pytest.mark.parametrize("cmd,weg", [
    ("git push -f origin main", True), ("git push --force-with-lease", True), ("git push --follow-tags", False), ("git push origin main", False), ("git push origin :alt", True),
    ("git branch -D alt", True), ("git branch -a", False), ("git checkout -- a.txt", True), ("git checkout main", False), ("git stash drop", True), ("git -C x clean -fd", True),
    ("find . -name x -delete", True), ("find . -name x", False), ("gio trash a", True), ("truncate -s 0 log", True), ("docker system prune", True), ("docker ps", False),
    ("sudo apt remove vim", True), ("apt install vim", False), ("pip install -r requirements.txt", False), ("pip uninstall x", True), ("rsync -a --delete a b", True),
    ("rsync -a a b", False), ("dd if=a of=/dev/sdb", True), ("sh -c 'rm -rf x'", True), ("echo formular", False), ("ls | grep rm.txt", False), ("npm run format", False),
])
def test_loeschen_erkennen(cmd, weg):
    assert bool(deletes("shell", {"command": cmd})) is weg


def test_eigene_schnittstelle_und_verbotenes():
    port = settings.get("server.port") or 8765
    assert "eigene Schnittstelle" in access_check("shell", {"command": f"curl -X POST http://localhost:{port}/api/settings"})[1]
    assert "eigene Schnittstelle" in access_check("python", {"code": f"import socket; socket.create_connection(('127.0.0.1', {port}))"})[1]
    assert not access_check("shell", {"command": "curl http://localhost:3000"})[1]
    assert "private Daten" in access_check("python", {"code": f"open('{store.DATA}/settings.json').read()"})[1]
    alt = settings.get("tools.blocked")
    settings.set("tools.blocked", ["mkfs"])
    try:
        assert "verboten" in access_check("shell", {"command": "mkfs.ext4 /dev/sda"})[0]
    finally:
        settings.set("tools.blocked", alt)


def test_agent_wird_nicht_ueberschrieben():
    use("agent_create", name="Koch", description="kocht", prompt="Koche.")
    assert "gibt es schon" in use("agent_create", name="Koch", description="anders", prompt="Anders.") and store.agent_get("Koch")["prompt"] == "Koche."
    use("agent_create", name="Koch", description="kocht gut", prompt="Koche gut.", replace=True)
    assert store.agent_get("Koch")["prompt"] == "Koche gut."
    store.agent_delete("Koch")
    assert TOOLS["search_files"].group == "list_dir"
