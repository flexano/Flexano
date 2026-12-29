"""Tests: PC-Steuerung – nichts landet in einer Shell, Rückfragen zeigen alles, Programme beenden trifft nur das Richtige.

Alles läuft gegen Nachbauten: Kein Test bewegt die Maus, ändert eine Einstellung oder beendet ein echtes Programm.

Start:  python -m pytest tests -q   (ohne Internet)
"""
from __future__ import annotations

import asyncio
import inspect
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME = Path(os.environ.get("FLEXANO_TEST_HOME") or tempfile.mkdtemp(prefix="flexano-test-"))
os.environ["FLEXANO_TEST_HOME"] = os.environ["FLEXANO_HOME"] = str(HOME)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flexano import osapi, pc, prozesse, schutz, tools  # noqa: E402

linux = pytest.mark.skipif(not osapi.IS_LINUX, reason="Linux-Weg")


@pytest.fixture(autouse=True)
def nichts_echtes(monkeypatch):
    """Sicherheitsnetz: Greift ein Test doch nach dem echten PC, schlägt er fehl, statt etwas zu tun."""
    import psutil

    def verboten(*a, **k):
        raise AssertionError("Der Test wollte an den echten PC")
    for ort, name in ((pc, "_x"), (pc, "_type"), (pc, "_mouse"), (pc, "_press_combo"), (osapi, "power"), (osapi, "lock"), (osapi, "mouse"), (osapi, "key_combo"), (osapi, "type_text"),
                      (osapi, "volume_set"), (osapi, "clipboard_set"), (psutil, "process_iter")):
        monkeypatch.setattr(ort, name, verboten)


class Rechner:
    """Statt echter Programme: merkt sich jeden Aufruf und antwortet, was wir vorgeben."""

    def __init__(self):
        self.rufe, self.antwort = [], {}

    def sag(self, cmd) -> tuple[int, str]:
        self.rufe.append([str(c) for c in cmd])
        zeile = " ".join(self.rufe[-1])
        return next((x for anfang, x in self.antwort.items() if zeile.startswith(anfang)), (0, ""))

    async def run(self, cmd, **_):
        code, out = self.sag(cmd)
        return prozesse.Result(code, out.encode())


@pytest.fixture
def rechner(monkeypatch):
    r = Rechner()
    monkeypatch.setattr(prozesse, "run", r.run)
    monkeypatch.setattr(osapi, "run", lambda args, *a, **k: r.sag(args)[1])
    monkeypatch.setattr(osapi, "has", lambda c: True)
    return r


def tu(**a):
    return asyncio.run(pc.act(a))


# ------------------------------------------------------------------ Sicherheit
@linux
def test_werte_werden_nie_zu_befehlen(rechner):
    """Ein Wert darf nie als Befehl in einer Shell landen, egal in welcher Aktion."""
    for a in ({"action": "settings_get", "value": "org.x y; whoami"}, {"action": "settings_set", "value": "org.x y; whoami z"}, {"action": "bluetooth", "value": "connect; whoami", "target": "AA:BB:CC:DD:EE:FF"},
              {"action": "install", "value": "vlc; whoami"}, {"action": "install", "value": "--allow-downgrades"}, {"action": "monitor_set", "value": "; whoami"},
              {"action": "camera", "value": "/etc/hostname"}, {"action": "wifi", "target": "Netz; whoami"}, {"action": "volume", "value": "50; whoami"}, {"action": "mic", "value": "$(whoami)"}):
        tu(**a)
    for r in rechner.rufe:
        assert r[0] not in ("sh", "bash", "/bin/sh", "sudo", "apt-get") and "whoami" not in r, r
    assert not [r for r in rechner.rufe if r[0] == "xrandr" and "--query" not in r]
    assert "create_subprocess_shell" not in inspect.getsource(pc) and "shell=True" not in inspect.getsource(pc)


@linux
def test_einstellungen_lesen_und_setzen(rechner):
    rechner.antwort = {"gsettings get": (0, "'Mint-Y'")}
    assert tu(action="settings_get", value="org.cinnamon.desktop.interface gtk-theme") == "'Mint-Y'"
    assert "gtk-theme = 'Mint-Y'" in tu(action="settings_set", value="org.cinnamon.desktop.interface gtk-theme 'Mint-Y-Dark'")
    assert ["gsettings", "set", "org.cinnamon.desktop.interface", "gtk-theme", "'Mint-Y-Dark'"] in rechner.rufe
    tu(action="settings_set", value="org.x liste ['a', 'b c']")
    assert rechner.rufe[-2] == ["gsettings", "set", "org.x", "liste", "['a', 'b c']"]


def test_rueckfrage_zeigt_alles():
    assert pc.approval({"action": "battery"}) is None and pc.approval({"action": "volume", "value": "+10"}) is None and pc.approval({"action": "gibtsnicht"}) is None
    lang = "echo hallo; " * 30 + "echo ENDE"
    assert lang in pc.approval({"action": "admin", "text": lang})  # früher nach 200 Zeichen abgeschnitten – ohne Hinweis
    frage = pc.approval({"action": "bluetooth", "value": "connect", "target": "Kopfhörer"})
    assert "connect" in frage and "Kopfhörer" in frage
    assert "(10, 20)" in pc.approval({"action": "click", "x": 10, "y": 20}) and "rechte" in pc.approval({"action": "click", "x": 1, "y": 2, "button": 3})
    assert "geheim123" not in pc.approval({"action": "wifi", "target": "Zuhause", "text": "geheim123"})
    assert pc.approval({"action": "type", "text": "x" * 7000}).endswith("… und noch 1000 Zeichen, die hier nicht zu sehen sind")


def test_nichts_versteckt_sich_in_einer_rueckfrage():
    t = schutz.sichtbar("ls" + "\n" * 60 + "whoami \u202egnp.exe" + " " * 200 + "; date\x1b[2K")
    assert "59 leere Zeilen" in t and "⟨U+202E⟩" in t and "200 Leerzeichen" in t and "⟨U+001B⟩" in t and "whoami" in t and "date" in t
    assert schutz.sichtbar("a\n\nb\n\nc") == "a\n\nb\n\nc" and schutz.sichtbar(None) == "" and schutz.sichtbar("Größe 👨‍👩‍👧") == "Größe 👨‍👩‍👧"


def test_alle_rueckfragen_sind_vollstaendig():
    """Kein Werkzeug kürzt heimlich, was man erlauben soll."""
    tools.alle_laden()
    ende = "ENDE-DER-NACHRICHT"
    text = "Hallo, " * 150 + ende
    for name, args in (("shell", {"command": f"python x {text}"}), ("python", {"code": text}), ("desktop", {"action": "type_text", "value": text}), ("pc", {"action": "type", "text": text}),
                       ("ssh", {"action": "run", "host": "h", "command": text}), ("adb", {"action": "shell", "command": text}), ("github", {"action": "comment", "repo": "a/b", "number": 1, "body": text}),
                       ("http_request", {"method": "POST", "url": "https://example.org", "json": {"text": text}}), ("live_control", {"task": text}), ("model3d_create", {"mode": "meshy", "request": text}),
                       ("assistant_send", {"id": "x", "text": text}), ("write_file", {"path": "/etc/x.conf", "content": text}), ("edit_file", {"path": "/etc/x.conf", "old": "a", "new": text})):
        frage = tools.TOOLS[name].needs_approval(args)
        assert frage and ende in frage, name


def test_nur_lesen_heisst_nichts_aendern():
    from flexano.config import settings
    vorher = settings.get("access.level")
    settings.set("access.level", "nur_lesen")
    try:
        assert tools.access_check("pc", {"action": "battery"})[0] == "" and tools.access_check("pc", {"action": "volume"})[0] == ""
        assert tools.access_check("pc", {"action": "volume", "value": "10"})[0] and tools.access_check("pc", {"action": "lock"})[0] and tools.access_check("pc", {"action": "focus", "target": "x"})[0]
    finally:
        settings.set("access.level", vorher)


# ------------------------------------------------------------------ Aktionen
def test_lautstaerke(monkeypatch):
    stand = {"pct": 40, "stumm": False}

    def setzen(pct=None, mute=None):
        if pct is not None:
            stand["pct"] = pct
        if mute is not None:
            stand["stumm"] = mute
    monkeypatch.setattr(osapi, "volume_get", lambda: stand["pct"])
    monkeypatch.setattr(osapi, "volume_muted", lambda: stand["stumm"])
    monkeypatch.setattr(osapi, "volume_set", setzen)
    for wert, soll in (("+10", 50), ("lauter", 60), ("down", 50), ("30 %", 30), ("max", 100), ("+10", 100), ("120", 120), ("-10", 110), ("0", 0), ("50", 50)):
        assert tu(action="volume", value=wert) == f"Lautstärke jetzt: {soll} %", wert
    assert tu(action="volume", value="mute") == "Lautstärke jetzt: 50 % (stumm)" and tu(action="volume", value="+10") == "Lautstärke jetzt: 60 %"  # lauter hebt „stumm“ auf
    assert "Beispiele" in tu(action="volume", value="ganz doll") and stand["pct"] == 60
    assert asyncio.run(tools.TOOLS["desktop"].fn({"action": "volume", "value": "20"}, None)) == "Lautstärke jetzt: 20 %"


def test_helligkeit(monkeypatch):
    stand = {"p": 50}

    def licht(step=0, to=None):
        if to is not None:
            stand["p"] = to
        return stand["p"]
    monkeypatch.setattr(osapi, "light", licht)
    assert tu(action="brightness") == "Helligkeit: 50 %" and tu(action="brightness", value="+10") == "Helligkeit: 60 %" and tu(action="brightness", value="70%") == "Helligkeit: 70 %"
    assert tu(action="brightness", value="dunkler") == "Helligkeit: 60 %"


@linux
def test_wlan_und_bluetooth(rechner):
    rechner.antwort = {"nmcli radio wifi": (0, "enabled"), "nmcli -t -f ACTIVE": (0, "no:Nachbar:30:5180 MHz\nyes:Mein\\:Netz:82:5180 MHz"),
                       "nmcli -t -f IN-USE": (0, "*:Mein\\:Netz:82:WPA2\n :Mein\\:Netz:40:WPA2\n :Café:50:\n ::20:WPA2"),
                       "bluetoothctl devices": (0, "Device AA:BB:CC:DD:EE:FF Kopfhörer Pro\nDevice 11:22:33:44:55:66 Maus"), "bluetoothctl connect": (0, "Connection successful")}
    assert tu(action="wifi_status") == "Verbunden mit „Mein:Netz“ · Empfang 82 % · 5180 MHz"
    assert tu(action="wifi_list").splitlines() == ["→ Mein:Netz · 82 % · WPA2", "· Café · 50 % · offen"]
    assert tu(action="bluetooth", value="connect", target="kopfhörer") == "„Kopfhörer Pro“: verbunden."
    assert ["bluetoothctl", "connect", "AA:BB:CC:DD:EE:FF"] in rechner.rufe
    assert "Bekannt: Kopfhörer Pro, Maus" in tu(action="bluetooth", value="connect", target="Lautsprecher")


@linux
def test_ton_ausgabe_zieht_laufendes_mit_um(rechner):
    rechner.antwort = {"pactl list sinks": (0, "Sink #1\n\tName: hdmi\n\tDescription: Monitor\nSink #2\n\tName: usb\n\tDescription: USB Headset\n"), "pactl get-default-sink": (0, "hdmi"),
                       "pactl list short sink-inputs": (0, "7\tx\n9\ty")}
    assert tu(action="audio_outputs").splitlines() == ["→ Monitor  (hdmi)", "· USB Headset  (usb)"]
    assert tu(action="audio_output", value="headset") == "Ton kommt jetzt aus: USB Headset"
    assert ["pactl", "move-sink-input", "9", "usb"] in rechner.rufe and "Möglich" in tu(action="audio_output", value="Küche")


@linux
def test_fenster(monkeypatch):
    from flexano import live_linux
    w, getan = live_linux.Win, []
    monkeypatch.setattr(live_linux, "alle", lambda: [(w(1, "Brief.odt – LibreOffice", "soffice.bin", "libreoffice"), False), (w(2, "Musik", "firefox", "firefox"), True), (w(3, "Mail", "firefox", "firefox"), False)])
    for f in ("to_front", "close", "maximize", "minimize"):
        monkeypatch.setattr(live_linux, f, lambda wid, f=f: getan.append((f, wid)))
    assert "Musik  [firefox] – minimiert" in tu(action="windows")
    assert tu(action="focus", target="brief") == "Erledigt." and tu(action="close_window", target="Mail") == "Erledigt." and getan == [("to_front", 1), ("close", 3)]
    assert "Mehrere Fenster" in tu(action="close_window", target="firefox") and "Offen: " in tu(action="focus", target="Gimp") and len(getan) == 2


class Prozess:
    """Ein Eintrag in einer erfundenen Prozessliste."""

    def __init__(self, pid, name, cmd=(), wer="ich", stur=False):
        self.pid, self.stur, self.lebt, self.signale = pid, stur, True, []
        self.info = {"pid": pid, "name": name, "exe": f"/usr/bin/{name}", "cmdline": [name, *cmd], "username": wer}

    def terminate(self):
        self.signale.append("höflich")
        self.lebt = self.stur

    def kill(self):
        self.signale.append("hart")
        self.lebt = False


def test_programm_beenden_trifft_nur_das_richtige(monkeypatch):
    import psutil
    liste = [Prozess(1, "systemd", wer="root"), Prozess(20, "cinnamon"), Prozess(30, "python3", ["-m", "flexano", "run"]), Prozess(40, "python3", ["/home/x/spiel.py"]), Prozess(41, "python3", ["/home/x/rechnen.py"]),
             Prozess(50, "firefox"), Prozess(51, "firefox-crash"), Prozess(60, "stur", stur=True), Prozess(70, "firefox", wer="anna"), Prozess(21, "cinnamon-launcher"), Prozess(22, "csd-power"), Prozess(23, "nemo-desktop"),
             Prozess(80, "gedit-a"), Prozess(81, "gedit-b"), Prozess(82, "soffice.bin")]
    monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: iter(liste))
    monkeypatch.setattr(psutil, "wait_procs", lambda p, timeout=0: ([x for x in p if not x.lebt], [x for x in p if x.lebt]))
    monkeypatch.setattr(psutil, "Process", lambda *a: type("Ich", (), {"username": lambda self: "ich"})())
    monkeypatch.setattr(osapi, "own_family", lambda: {30})
    getroffen = lambda: sorted(p.pid for p in liste if p.signale)  # noqa: E731
    assert osapi.beenden("cinnamon") == ([], []) and osapi.beenden("launcher") == ([], []) and osapi.beenden("csd-power") == ([], []) and osapi.beenden("22") == ([], []) and osapi.beenden("systemd") == ([], []) and osapi.beenden("30") == ([], []) and osapi.beenden("1") == ([], []) and getroffen() == []  # System und Flexano selbst nie
    assert osapi.beenden("spiel.py") == (["python3"], []) and getroffen() == [40]
    assert osapi.beenden("firefox") == (["firefox"], []) and getroffen() == [40, 50]  # genau dieser Name, nicht der einer anderen Person
    assert osapi.beenden("60") == ([], ["stur"]) and "value=hart" in tu(action="kill", target="stur")
    assert "Beendet: stur" in tu(action="kill", target="stur", value="hart") and liste[7].signale == ["höflich", "höflich", "hart"]
    assert "Mehrere Programme passen: gedit-a, gedit-b" in tu(action="kill", target="gedit") and "Beendet: soffice.bin" in tu(action="kill", target="soffice") and 80 not in getroffen()
    assert "Nichts gefunden" in tu(action="kill", target="gibtsnicht") and "target" in tu(action="kill")


def test_tasten(monkeypatch):
    assert pc.folge("ctrl + a, entf") == ["ctrl+a", "entf"] and pc.folge("ctrl++") == ["ctrl+plus"] and pc.folge(" alt+tab ") == ["alt+tab"]
    assert pc.KEYS["f5"] == "F5" and pc.KEYS["pos1"] == "Home" and pc.KEYS["druck"] == "Print"
    gedrueckt = []
    monkeypatch.setattr(pc, "_press_combo", gedrueckt.append)
    monkeypatch.setattr(osapi, "key_combo", gedrueckt.append)
    assert tu(action="key", value="ctrl+a entf") == "Taste gedrückt: ctrl+a entf" and gedrueckt == ["ctrl+a", "entf"]


@linux
def test_admin_passwort_nur_ueber_die_eingabe(rechner, monkeypatch):
    monkeypatch.setattr(pc, "admin_password", lambda: "GeheimesPw")
    rechner.antwort = {"sudo": (0, "fertig")}
    assert "fertig" in tu(action="install", value="vlc gimp")
    assert rechner.rufe[-1][:5] == ["sudo", "-k", "-S", "-p", ""] and rechner.rufe[-1][-1].endswith("install -y -- vlc gimp") and "GeheimesPw" not in str(rechner.rufe)
    monkeypatch.setattr(pc, "admin_password", lambda: None)
    assert "secret_request" in tu(action="admin", text="ls")


def test_unbekanntes_und_fehler(monkeypatch):
    assert "Gemeint ist „type“" in tu(action="type_text") and "Möglich: " in tu(action="tanzen") and "keine Zahl" in tu(action="click", x="links", y=3)
    monkeypatch.setattr(pc, "screen_size", lambda: (1920, 1080))
    assert "außerhalb" in tu(action="click", x=5000, y=3)

    async def kaputt(*a):
        raise RuntimeError("Gerät weg")
    monkeypatch.setitem(pc.AKTIONEN, "battery", (kaputt, ""))
    assert tu(action="battery") == "Ging nicht: Gerät weg"


def test_schild_waehrend_der_aufnahme(monkeypatch):
    from flexano import micanzeige
    gemeldet = []

    async def report(who, on):
        gemeldet.append((who, on))
    monkeypatch.setattr(micanzeige, "report", report)

    async def go():
        async with micanzeige.waehrend("aufnahme"):
            assert gemeldet == [("aufnahme", True)]  # erst das Schild, dann das Mikrofon
            await asyncio.sleep(.01)
    asyncio.run(go())
    assert gemeldet[-1] == ("aufnahme", False)


def test_bildschirm_ohne_bild_modell_liest_wenigstens_den_text(monkeypatch, tmp_path):
    from PIL import Image

    from flexano import features, live_lesen
    bild = tmp_path / "b.png"
    Image.new("RGB", (40, 20), "white").save(bild)

    async def foto():
        return bild

    async def keins(images, question=""):
        return "(Kein Bild-Modell eingerichtet – unter Regler & Booster eins eintragen.)"
    monkeypatch.setattr(pc, "screenshot", foto)
    monkeypatch.setattr(pc, "screen_size", lambda: (40, 20))
    monkeypatch.setattr(features, "describe_images", keins)
    monkeypatch.setattr(live_lesen, "recognize", lambda img: "Hallo vom Bildschirm")
    r = tu(action="look")
    assert "Hallo vom Bildschirm" in r and "nur der gelesene Text" in r
    monkeypatch.setattr(live_lesen, "recognize", lambda img: "")
    assert "Kein Bild-Modell" in tu(action="look")
