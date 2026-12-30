"""Programme starten, ohne dass etwas hängen bleibt oder übrig bleibt."""
import asyncio
import os
import sys
import tempfile
import time

import pytest

os.environ.setdefault("FLEXANO_HOME", tempfile.mkdtemp())
from flexano import prozesse as P  # noqa: E402

pytestmark = [pytest.mark.skipif(sys.platform == "win32", reason="Shell-Beispiele für Linux/macOS"),
              pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")]


def weg(pid: int) -> bool:
    import psutil
    for _ in range(40):
        try:
            if psutil.Process(pid).status() == "zombie":
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    return False


def sh(cmd, **kw):
    return P.run(["/bin/sh", "-c", cmd], **kw)


def test_ausgabe_code_eingabe():
    r = asyncio.run(sh("cat; echo fehler >&2; exit 4", stdin="grüße\n".encode()))
    assert (r.code, r.out) == (4, "grüße\nfehler\n") and not r.timed_out and not r.background


def test_zeitlimit_beendet_die_ganze_familie():
    t = time.monotonic()
    r = asyncio.run(sh("sleep 60 & echo $!; wait", timeout=0.5))
    assert r.timed_out and r.code is None and time.monotonic() - t < 4 and weg(int(r.out.split()[0]))


def test_stopp_beendet_auch_was_sich_geloest_hat(tmp_path):
    f = tmp_path / "pid"

    async def go():
        task = asyncio.create_task(sh(f"(trap '' TERM; '{sys.executable}' -c 'import os, time; os.setsid(); time.sleep(60)' & echo $! > {f}; wait)", timeout=60))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if f.exists() and f.read_text().strip():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    assert weg(int(f.read_text()))


def test_hintergrund_haelt_nicht_auf():
    t = time.monotonic()
    r = asyncio.run(sh("sleep 20 & echo $!"))
    assert time.monotonic() - t < 3 and r.code == 0 and r.background
    os.kill(int(r.out), 9)


def test_riesige_ausgabe_bleibt_klein():
    r = asyncio.run(sh("echo anfang; head -c 5000000 /dev/zero | tr '\\0' x; echo; echo ende", keep=20_000))
    assert r.out.startswith("anfang") and r.out.rstrip().endswith("ende") and len(r.data) < 30_000 and r.dropped > 4_900_000


def test_programm_fehlt():
    with pytest.raises(FileNotFoundError):
        asyncio.run(P.run(["gibt-es-nicht-xyz"]))


def test_sauber():
    assert P.sauber("\x1b[1;32mgrün\x1b[0m \x1b]0;Titel\x07da") == "grün da"
    assert P.sauber("  0%\r 50%\r100%\nfertig\r\n") == "100%\nfertig\n"
    assert P.sauber("N\x08NA\x08AME") == "NAME"
