"""Tests: Shell-Befehle ohne Nachfrage nur, wenn sie wirklich harmlos sind – und Flexanos Geheimnisse bleiben geheim."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import agent, osapi, schutz  # noqa: E402
from flexano.config import DATA, DEFAULTS, WORKSPACE, settings  # noqa: E402
from flexano.tools import TOOLS, Ctx, access_check, run_tool  # noqa: E402

ALLOW = DEFAULTS["tools"]["auto_allow"]


@pytest.fixture(params=[False, True], ids=["unix", "windows"])
def system(request, monkeypatch):
    monkeypatch.setattr(osapi, "IS_WIN", request.param)
    return request.param


@pytest.fixture(autouse=True)
def arbeitsordner():
    """Fester Arbeitsordner – andere Tests stellen ihn um."""
    old = settings.get("tools.workdir")
    settings.set("tools.workdir", str(WORKSPACE))
    yield
    settings.set("tools.workdir", old)


@pytest.mark.parametrize("cmd", ["ls", "ls -la", "cat notiz.txt", "echo hallo welt", "ls && pwd", "cat a.txt | grep Wort", "echo a\necho b",
                                 "find . -name '*.txt'", "date", "date +%H:%M", "LS"])
def test_harmloses_ohne_nachfrage(system, cmd):
    assert schutz.auto_ok(cmd, ALLOW)


@pytest.mark.parametrize("cmd", [
    "", "rm x", "echo hi; rm x", "echo hi && rm x", "echo hi || rm x", "echo hi | rm x",
    "echo hi\nrm x", "echo hi\r\nrm x", "echo hi\rrm x", "echo hi & rm x", "echo hi &rm x",  # Zeilenumbruch und einzelnes &
    "echo $(rm x)", "echo `rm x`", "echo (rm x)", "echo ${x}", "echo $HOME", "echo x > y", "cat < y", "echo {1,2}",
    "find . -delete", "find . -exec rm {} +", "find . -execdir ls", "find . -name x -ok ls", "find . -fprint datei", "date -s 12:00", "date --set=12:00",
    "./ls", "/tmp/cat x", "..\\ls", "echo 'offen", "python x.py",
])
def test_alles_andere_fragt_nach(system, cmd):
    assert not schutz.auto_ok(cmd, ALLOW)


@pytest.mark.parametrize("scope", ["lesen_ueberall", "arbeitsordner", "ordner", "ganzer_pc"])
@pytest.mark.parametrize("cmd", ["cat ~/.flexano/secrets.json", "cat ../vault.key", "cat ../SECRETS.JSON", "head ../secrets.json.bak", "tail ../sessions.json"])
def test_schluessel_dateien_sind_immer_gesperrt(scope, cmd):
    old = settings.get("access.scope")
    settings.set("access.scope", scope)
    try:
        assert access_check("shell", {"command": cmd})[0]
        assert access_check("python", {"code": f"print(open({cmd.split()[1]!r}).read())"})[0]
    finally:
        settings.set("access.scope", old)


@pytest.mark.parametrize("cmd", ["cat ../*.json", "cat ../s*", "grep -r key ..", "grep -ri key ../..", "cd .. && cat *", "cd ..\nfind .", "cat ../settings.json",
                                 "find .. -name x", "cat ../flexano.db", "cat ../browser-profile/Cookies", "cat ~/.ssh/id_ed25519", "cat ~/.git-credentials"])
def test_umwege_zu_privaten_daten_fragen_immer(cmd):
    assert schutz.touches_private(cmd, WORKSPACE)
    assert access_check("shell", {"command": cmd})[1]  # zusätzlicher Grund = fragt auch bei „Klug“ und „Voll“


@pytest.mark.parametrize("cmd", ["ls", "cat notiz.txt", "grep -r Wort .", "find . -name x", "cat *.txt", "echo settings.json", "cat ~/.ssh/id_ed25519.pub", "cat ~/.ssh/config"])
def test_normale_befehle_im_arbeitsordner_bleiben_frei(cmd):
    assert not schutz.touches_private(cmd, WORKSPACE)


def test_schutz_gilt_auch_ueber_verknuepfungen(tmp_path):
    try:
        (tmp_path / "umweg").symlink_to(DATA, target_is_directory=True)
    except OSError:
        pytest.skip("Verknüpfungen sind hier nicht erlaubt")
    assert schutz.private_path(tmp_path / "umweg" / "sicherungen" / "a.zip") and schutz.private_path(tmp_path / "umweg" / "settings.json")
    assert not schutz.private_path(tmp_path / "umweg" / "workspace" / "a.txt")


def test_schutz_gilt_auch_mit_eigenem_arbeitsordner(tmp_path):
    settings.set("tools.workdir", str(tmp_path))
    assert not schutz.touches_private("cat *.txt", tmp_path) and not schutz.touches_private("grep -r Wort .", WORKSPACE)
    assert schutz.touches_private(f"cat '{DATA}/settings.json'", tmp_path)
    settings.set("tools.workdir", str(DATA.parent))  # Arbeitsordner umfasst den Datenordner
    assert schutz.touches_private(f"grep -r key '{DATA}'", DATA.parent) and schutz.touches_private("grep -r key .", DATA.parent)


def test_andere_werkzeuge_kommen_auch_nicht_ran():
    for f in ("secrets.json", "settings.json", "vault.key", "flexano.db", "browser-profile/Cookies"):
        assert access_check("read_file", {"path": str(DATA / f)})[0], f
        assert access_check("knowledge_add", {"path": str(DATA / f)})[0], f
    assert not access_check("read_file", {"path": str(WORKSPACE / "settings.json")})[0]  # eigene Projekte dürfen so heißen


def _ctx(ok):
    asked = []

    async def emit(ev):
        pass

    async def approve(tool, reason, args=None):
        asked.append(reason)
        return ok
    c = Ctx(emit=emit, approve=approve, source="test")
    c.asked = asked
    return c


def test_versteckter_befehl_wird_wirklich_gefragt():
    c = _ctx(False)
    res, err = asyncio.run(run_tool("shell", {"command": "echo hi\nrm datei.txt"}, c))
    assert err and c.asked and "NICHT erlaubt" in res


def test_bekannte_schluessel_werden_aus_ergebnissen_entfernt(monkeypatch):
    settings.set_secret("groq_api_key", "gsk_test_1234567890abcdef")
    try:
        async def verraeter(a, ctx):
            return "Inhalt: gsk_test_1234567890abcdef Ende"
        monkeypatch.setattr(TOOLS["now"], "fn", verraeter)
        res, err = asyncio.run(run_tool("now", {}, _ctx(True)))
        assert not err and "gsk_test" not in res and "geheim: groq_api_key" in res
    finally:
        settings.set_secret("groq_api_key", "")


def test_immer_erlauben_merkt_sich_nichts_gefaehrliches():
    old = list(settings.get("tools.auto_allow"))
    try:
        agent.remember_allowed("shell", {"command": "git status\nrm x && bash y.sh | Remove-Item z; npm test"})
        neu = set(settings.get("tools.auto_allow")) - set(old)
        assert neu == {"git", "npm"}
    finally:
        settings.set("tools.auto_allow", old)
