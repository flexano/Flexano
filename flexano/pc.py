"""Der komplette PC: Geräte, Ton, Helligkeit, WLAN, Bluetooth, Fenster, Programme, Maus & Tastatur, Bildschirm ansehen,
Kamera, Mikrofon, Drucker, Energie, Systemeinstellungen, Software installieren, Admin-Befehle (sudo über den Tresor).

Jede Aktion ist eine kleine Funktion mit @aktion("name", frage="…"). Mit `frage` wird vorher gefragt, ohne geht es sofort.
Werte aus einer Anweisung landen nie in einer Befehlszeile: Programme starten ohne Shell und bekommen sie als eigene Angabe.
"""
from __future__ import annotations
from .fehler import nebenbei, swallowed

import asyncio
import base64
import json
import os
import re
import shlex
import shutil
import time
from pathlib import Path

from . import ablage, osapi, prozesse, schutz
from .config import settings
from .i18n import t as _t

LINUX, MAC, WIN = osapi.IS_LINUX, osapi.IS_MAC, osapi.IS_WIN
AKTIONEN: dict[str, tuple] = {}   # Name → (Funktion, was die Rückfrage sagt)
_AN, _AUS = ("on", "an", "ein", "1", "true", "unmute", "ton"), ("off", "aus", "0", "false", "mute", "stumm")


def aktion(*namen: str, frage: str = ""):
    def merken(fn):
        for n in namen:
            AKTIONEN[n] = (fn, frage)
        return fn
    return merken


class Hinweis(Exception):
    """Das geht so nicht – der Text sagt der KI, was stattdessen geht."""


async def lauf(*cmd, timeout: float = 30, stdin: bytes | None = None) -> tuple[int, str]:
    """Programm ohne Shell starten → (Rückgabecode, Ausgabe auf Englisch)."""
    try:
        r = await prozesse.run([str(c) for c in cmd], timeout=timeout, stdin=stdin, env={**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": "en"})
    except FileNotFoundError:
        raise Hinweis(f"Das Programm „{cmd[0]}“ fehlt auf diesem PC." + (f" Installieren mit: sudo apt install {_PAKET.get(cmd[0], cmd[0])}" if LINUX else "")) from None
    return (124, "Zeitlimit überschritten") if r.timed_out else (r.code or 0, prozesse.sauber(r.out).strip())


_PAKET = {"nmcli": "network-manager", "bluetoothctl": "bluez", "pactl": "pulseaudio-utils", "xrandr": "x11-xserver-utils", "lp": "cups-client", "lpstat": "cups-client",
          "arecord": "alsa-utils", "gsettings": "libglib2.0-bin", "lsusb": "usbutils", "sudo": "sudo"}


async def _still(*cmd, timeout: float = 15) -> str:
    """Nur nachsehen: Was es nicht gibt oder nicht klappt, ist einfach leer."""
    try:
        code, out = await lauf(*cmd, timeout=timeout)
        return "" if code else out
    except Hinweis:
        return ""


def _zahl(v, was: str, standard: int | None = None) -> int:
    m = re.fullmatch(r"\s*([+-]?\d+)(?:[.,]\d+)?\s*(?:%|s|sek\w*|px)?\s*", str(v if v is not None else ""))
    if m:
        return int(m.group(1))
    if v in (None, "") and standard is not None:
        return standard
    raise Hinweis(f"{was}: „{v}“ ist keine Zahl.")


def _stufe(v: str, jetzt: int | None, was: str) -> int:
    """„+10“, „-10“, „50“, „lauter“, „max“ … → neuer Wert in Prozent"""
    v = v.lower().replace("%", "").replace(" ", "")
    v = {"up": "+10", "lauter": "+10", "heller": "+10", "hoch": "+10", "mehr": "+10", "down": "-10", "leiser": "-10", "dunkler": "-10", "runter": "-10", "weniger": "-10",
         "max": "100", "maximal": "100", "voll": "100", "min": "0", "minimal": "0", "halb": "50"}.get(v, v)
    if not re.fullmatch(r"[+-]?\d{1,3}", v):
        raise Hinweis(f"Wert für {was} verstehe ich nicht. Beispiele: +10, -10, 50, max.")
    if v[0] not in "+-":
        return int(v)
    jetzt = 50 if jetzt is None else jetzt
    return max(0, min(max(100, jetzt), jetzt + int(v)))  # schrittweise nie über 100 %


# ------------------------------------------------------------------ Fragen oder nicht?
def approval(a: dict) -> str | None:
    """Text der Rückfrage (None = geht ohne). Zeigt alles, was die Aktion bekommt."""
    act = str(a.get("action") or "status").strip().lower()
    frage = AKTIONEN.get(act, (None, ""))[1]
    if not frage:
        return None
    v, ziel, text = (str(a.get(k) if a.get(k) is not None else "").strip() for k in ("value", "target", "text"))
    if act in ("click", "double", "move"):
        ort = f"({a.get('x')}, {a.get('y')})" if a.get("x") is not None else _t("wo sie gerade ist")
        return _t(frage) + f" {ort}" + (_t(" (rechte Maustaste)") if _taste(a.get("button")) == 3 else "")
    if act == "wifi" and text:
        text = "•••"  # das WLAN-Passwort gehört nicht in eine Meldung, die auch aufs Handy geht
    teile = [x for x in (v, ziel, text) if x]
    if act == "print" and a.get("amount"):
        teile.append(_t("{n} Mal", n=a["amount"]))
    lang = len(teile) > 1 or any("\n" in x or len(x) > 80 for x in teile)
    return _t(frage) + ((":\n" if lang else ": ") + schutz.sichtbar("\n".join(teile), 6000) if teile else "")


def nur_ansehen(a: dict) -> bool:
    """Sieht diese Aktion nur nach, ohne etwas zu ändern? (Zugriffsstufe „Nur lesen“)"""
    act = str(a.get("action") or "status").strip().lower()
    return act in LESEN or (act in ("volume", "mic", "brightness") and not str(a.get("value") if a.get("value") is not None else "").strip())


LESEN = {"devices", "status", "battery", "audio_outputs", "wifi_status", "wifi_list", "bluetooth_status", "bluetooth_list", "windows", "processes", "look", "screenshot",
         "settings_get", "monitors", "printers"}


# ------------------------------------------------------------------ Admin (sudo) über den Tresor
def admin_secret_name() -> str:
    return settings.get("access.sudo_secret") or "Admin-Passwort"


def admin_password() -> str | None:
    from . import vault
    return vault._value(admin_secret_name())


async def admin(cmd: str, timeout: int = 900) -> str:
    pw = admin_password()
    if pw is None:
        return (f"Für Admin-Befehle brauche ich dein PC-Passwort. Bitte den Nutzer mit secret_request (name='{admin_secret_name()}', "
                "kind='passwort', why='für Installationen und Systemänderungen') darum – ich sehe es nie, es kommt in den Tresor.")
    cmd = re.sub(r"^\s*sudo\s+", "", cmd)
    # -k: immer nach dem Passwort fragen. Sonst läse bei einer noch gültigen Anmeldung der Befehl selbst das Passwort als Eingabe
    code, out = await lauf("sudo", "-k", "-S", "-p", "", "bash", "-c", cmd, stdin=(pw + "\n").encode(), timeout=timeout)
    from . import vault
    out = vault.scrub(out)
    if any(x in out.lower() for x in ("incorrect password", "falsches passwort", "sorry, try again")):
        return "Das Admin-Passwort im Tresor stimmt nicht. Bitte den Nutzer, es im Tresor zu ersetzen."
    return f"[Exit-Code {code}]\n{out[-6000:]}"


@aktion("admin", frage="Befehl mit Admin-Rechten ausführen")
async def _admin(a, v, ziel, ctx):
    if WIN:
        osapi.nope("Admin-Befehle (unter Windows bitte selbst „Als Administrator ausführen“)")
    cmd = str(a.get("text") or "").strip() or v
    return await admin(cmd) if cmd else "text: der Befehl fehlt."


# ------------------------------------------------------------------ Überblick
def _system() -> str:
    i = osapi.system_info()
    b = i.get("battery")
    name = i["system"]
    if LINUX:
        try:
            name = re.search(r'^PRETTY_NAME="?(.+?)"?$', Path("/etc/os-release").read_text(), re.M).group(1)
        except Exception:
            swallowed()
    return (f"## System\n{name} {i['version']} · {i['machine']} · Name: {i['name']}\n"
            f"CPU-Kerne: {i['cpus']} (Auslastung {i['cpu_percent']} %) · RAM: {i['ram_gb']} GB ({i['ram_used_percent']} % belegt)\n"
            f"Speicher: {i['disk_free_gb']} von {i['disk_gb']} GB frei\n"
            f"## Akku\n" + (f"{b['percent']} % · {'am Strom' if b['plugged'] else 'läuft auf Akku'}" if b else "kein Akku"))


def _waerme() -> str:
    import psutil
    heiss: dict[str, float] = {}
    for chip, werte in (psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}).items():
        name = next((n for vorne, n in (("coretemp", "Prozessor"), ("k10temp", "Prozessor"), ("zenpower", "Prozessor"), ("nvme", "SSD"), ("amdgpu", "Grafik"), ("nouveau", "Grafik"),
                                        ("iwlwifi", "WLAN"), ("pch", "Chipsatz"), ("acpitz", "Gerät")) if chip.startswith(vorne)), "")
        t = max((w.current for w in werte if w.current and 0 < w.current < 130), default=0)
        if t and name:
            heiss[name] = max(t, heiss.get(name, 0))
    return ", ".join(f"{n} {t:.0f} °C" for n, t in heiss.items())


def _kameras() -> str:
    namen = []
    for p in sorted(Path("/sys/class/video4linux").glob("video*/name")):
        try:
            namen.append(f"/dev/{p.parent.name}: {p.read_text().strip()}")
        except OSError:
            continue
    return "\n".join(namen)


@aktion("devices", "status")
async def _geraete(a, v, ziel, ctx):
    async def teil(titel, arbeit):
        try:
            text = (await arbeit).strip()[:1500]
        except Exception as e:
            text = f"– ({e})"
        return f"## {titel}\n{text}" if text else ""
    faden = asyncio.to_thread
    teile = [faden(_system)]
    if LINUX:
        teile += [teil("Temperaturen", faden(_waerme)), teil("Bildschirme", _bildschirme({}, "", "", ctx)), teil("Ton-Ausgänge", _ausgaenge({}, "", "", ctx)), teil("Mikrofone", _mikrofone()),
                  teil("Kameras", faden(_kameras)), teil("USB-Geräte", _ohne(_still("lsusb"), "root hub")), teil("Laufwerke", _still("lsblk", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,MODEL", "-e7")),
                  teil("Netzwerk", _netz()), teil("Bluetooth", _bt_status({}, "", "", ctx)), teil("Drucker", _drucker({}, "", "", ctx))]
    else:
        teile += [teil("Lautstärke", _lautstaerke({}, "", "", ctx)), teil("WLAN", faden(osapi.wifi_status)), teil("Drucker", _drucker({}, "", "", ctx)), teil("Bildschirme", _bildschirme({}, "", "", ctx))]
    return "\n\n".join(x for x in await asyncio.gather(*teile) if x)


async def _netz() -> str:
    zeilen = [_nm(z) for z in (await _still("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device")).splitlines()]
    return "\n".join(" · ".join(x for x in z if x) for z in zeilen if len(z) > 2 and z[1] not in ("loopback", "wifi-p2p"))


async def _ohne(arbeit, wort: str) -> str:
    return "\n".join(z for z in (await arbeit).splitlines() if wort not in z)


@aktion("battery")
async def _akku(a, v, ziel, ctx):
    b = await asyncio.to_thread(osapi.battery)
    if not b:
        return "Kein Akku gefunden."
    rest = f" · noch etwa {b['minuten'] // 60}:{b['minuten'] % 60:02d} Stunden" if b.get("minuten") and not b["plugged"] else ""
    return f"Akku: {b['percent']} % · {'am Strom' if b['plugged'] else 'läuft auf Akku'}{rest}"


# ------------------------------------------------------------------ Ton
async def lautstaerke(wert: str = "") -> str:
    """„+10“, „-10“, „50“, „lauter“, „mute“, „unmute“; leer = nur ansehen."""
    v, tun = str(wert or "").strip().lower(), asyncio.to_thread
    if v in _AUS[:2] + _AUS[4:]:
        await tun(osapi.volume_set, None, True)
    elif v in _AN[:3] + _AN[5:]:
        await tun(osapi.volume_set, None, False)
    elif v:
        neu = _stufe(v, await tun(osapi.volume_get), "die Lautstärke")
        await tun(osapi.volume_set, min(150, neu), False if neu else None)
    pct, stumm = await tun(osapi.volume_get), await tun(osapi.volume_muted)
    return f"Lautstärke jetzt: {'?' if pct is None else pct} %" + (" (stumm)" if stumm else "")


@aktion("volume")
async def _lautstaerke(a, v, ziel, ctx):
    return await lautstaerke(v)


@aktion("mic")
async def _mikrofon(a, v, ziel, ctx):
    v = v.lower()
    if WIN:
        osapi.nope("Mikrofon-Lautstärke")
    if MAC:
        laut = int(await asyncio.to_thread(osapi.osa, "input volume of (get volume settings)") or 0)
        if v:
            laut = 0 if v in _AUS else 75 if v in _AN else min(100, _stufe(v, laut, "das Mikrofon"))
            await asyncio.to_thread(osapi.osa, f"set volume input volume {laut}")
        return f"Mikrofon: {laut} %"
    quelle = "@DEFAULT_SOURCE@"

    async def stand() -> tuple[int | None, bool]:
        m = re.search(r"(\d+)%", (await lauf("pactl", "get-source-volume", quelle))[1])
        return int(m.group(1)) if m else None, "yes" in (await lauf("pactl", "get-source-mute", quelle))[1]
    if v in _AUS or v in _AN:
        await lauf("pactl", "set-source-mute", quelle, "1" if v in _AUS else "0")
    elif v:
        await lauf("pactl", "set-source-volume", quelle, f"{min(150, _stufe(v, (await stand())[0], 'das Mikrofon'))}%")
    pct, stumm = await stand()
    return f"Mikrofon: {'?' if pct is None else pct} %" + (" (stumm)" if stumm else "")


async def _pulse(art: str) -> list[tuple[str, str]]:
    """Ton-Geräte als (Name, Beschreibung). art: sinks oder sources"""
    _, out = await lauf("pactl", "list", art)
    return re.findall(r"^\s*Name: (.+)\n\s*Description: (.+)$", out, re.M)


@aktion("audio_outputs")
async def _ausgaenge(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Audio-Ausgänge auflisten – öffne dafür die Einstellungen")
    jetzt = (await lauf("pactl", "get-default-sink"))[1]
    return "\n".join(f"{'→' if n == jetzt else '·'} {b}  ({n})" for n, b in await _pulse("sinks")) or "keine Ton-Ausgänge"


async def _mikrofone() -> str:
    jetzt = (await lauf("pactl", "get-default-source"))[1]
    return "\n".join(f"{'→' if n == jetzt else '·'} {b}" for n, b in await _pulse("sources") if not n.endswith(".monitor"))


@aktion("audio_output", frage="Audio-Ausgabe wechseln")
async def _ausgang(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Audio-Ausgang wechseln – öffne dafür die Einstellungen")
    da, wunsch = await _pulse("sinks"), (v or ziel).lower()
    passt = [x for x in da if wunsch == x[0].lower()] or [x for x in da if wunsch and wunsch in f"{x[0]} {x[1]}".lower()]
    if len(passt) != 1:
        return ("Mehrere passen" if passt else "Diesen Ausgang gibt es nicht") + ". Möglich: " + "; ".join(f"{b} ({n})" for n, b in passt or da)
    code, out = await lauf("pactl", "set-default-sink", passt[0][0])
    if code:
        return f"Ging nicht: {out[:300]}"
    for z in (await _still("pactl", "list", "short", "sink-inputs")).splitlines():  # was gerade spielt, zieht mit um
        await _still("pactl", "move-sink-input", z.split("\t")[0], passt[0][0])
    return f"Ton kommt jetzt aus: {passt[0][1]}"


@aktion("media")
async def _medien(a, v, ziel, ctx):
    act = {"play": "play", "pause": "pause", "weiter": "next", "next": "next", "prev": "prev", "zurück": "prev", "previous": "prev", "stop": "stop", "stopp": "stop"}.get(v.lower(), "")
    try:
        if act in ("play", "pause", "next", "prev"):
            wer = await asyncio.to_thread(osapi.media, act)
            return f"Medien-Taste: {act} ({wer})" if wer else "Medien-Taste: Es läuft gerade nichts."
    except Exception:
        swallowed()
    await _tasten("stop" if act == "stop" else {"next": "next", "prev": "prev"}.get(act, "play"))
    return f"Medien-Taste: {act or 'play/pause'}"


# ------------------------------------------------------------------ Bildschirm
@aktion("brightness")
async def _helligkeit(a, v, ziel, ctx):
    jetzt = await asyncio.to_thread(osapi.light)
    if jetzt is not None:
        neu = await asyncio.to_thread(osapi.light, 0, max(1, min(100, _stufe(v, jetzt, "die Helligkeit")))) if v else jetzt
        return f"Helligkeit: {neu} %"
    if MAC and osapi.has("brightness") and v:
        neu = max(1, min(100, _stufe(v, 50, "die Helligkeit")))
        await lauf("brightness", str(neu / 100))
        return f"Helligkeit: {neu} %"
    if MAC:
        osapi.nope("Helligkeit (auf dem Mac: „brew install brightness“)")
    if LINUX and v:  # Bildschirm ohne eigene Regelung (Tisch-Monitor): das Bild abdunkeln
        neu = max(20, min(100, _stufe(v, 100, "die Helligkeit")))
        aus = re.findall(r"^(\S+) connected", (await lauf("xrandr", "--query"))[1], re.M)
        for name in aus:
            await lauf("xrandr", "--output", name, "--brightness", str(neu / 100))
        if aus:
            return f"Helligkeit: {neu} %"
    return "Dieser Bildschirm lässt sich nicht von hier aus heller oder dunkler stellen."


@aktion("monitors")
async def _bildschirme(a, v, ziel, ctx):
    if WIN:
        return await asyncio.to_thread(osapi.ps, "Get-CimInstance Win32_VideoController | ForEach-Object { \"$($_.Name): $($_.CurrentHorizontalResolution)x$($_.CurrentVerticalResolution)\" }")
    if MAC:
        daten = json.loads(await asyncio.to_thread(osapi.run, ["system_profiler", "-json", "SPDisplaysDataType"], 30))
        return "\n".join(f"{d.get('_name', '?')}: {d.get('_spdisplays_resolution', d.get('spdisplays_resolution', '?'))}"
                         for g in daten.get("SPDisplaysDataType", []) for d in g.get("spdisplays_ndrvs", [])) or "keine Angaben"
    return "\n".join(z.strip() for z in (await lauf("xrandr", "--query"))[1].splitlines() if " connected" in z or "*" in z)


@aktion("monitor_set", frage="Bildschirm-Einstellung ändern")
async def _bildschirm_setzen(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Bildschirm einstellen – öffne dafür die Einstellungen")
    try:
        args = shlex.split(v)
    except ValueError:
        args = []
    if not args or not args[0].startswith("--"):
        return "value: xrandr-Angaben, z. B. „--output HDMI-1 --auto --right-of eDP-1“. Namen zeigt monitors."
    code, out = await lauf("xrandr", *args)
    return f"Ging nicht: {out[:500]}" if code else "Bildschirm eingestellt.\n" + await _bildschirme(a, v, ziel, ctx)


@aktion("lock")
async def _sperren(a, v, ziel, ctx):
    await asyncio.to_thread(osapi.lock)
    return "Bildschirm gesperrt."


_ENERGIE = {"suspend": "sleep", "ruhezustand": "sleep", "standby": "sleep", "sleep": "sleep", "reboot": "restart", "neustart": "restart", "restart": "restart", "shutdown": "shutdown",
            "ausschalten": "shutdown", "herunterfahren": "shutdown", "logout": "logout", "abmelden": "logout", "screen_off": "screen_off", "bildschirm_aus": "screen_off"}


@aktion("power", frage="Energie (Ruhezustand, Neustart, Ausschalten)")
async def _energie(a, v, ziel, ctx):
    was = _ENERGIE.get(v.lower())
    if not was:
        return "value: suspend, reboot, shutdown, logout oder screen_off"

    async def gleich():
        await asyncio.sleep(3)  # erst antworten
        await asyncio.to_thread(osapi.power, was)
    nebenbei(gleich())
    return f"Wird in 3 Sekunden ausgeführt: {v}"


# ------------------------------------------------------------------ WLAN & Bluetooth
def _nm(zeile: str) -> list[str]:
    """Felder aus „nmcli -t“ („:“ trennt, „\\:“ gehört zum Namen)."""
    return [x.replace("\\:", ":").replace("\\\\", "\\") for x in re.split(r"(?<!\\):", zeile)]


@aktion("wifi_status")
async def _wlan_status(a, v, ziel, ctx):
    if not LINUX:
        return await asyncio.to_thread(osapi.wifi_status)
    if "disabled" in (await lauf("nmcli", "radio", "wifi"))[1]:
        return "WLAN ist ausgeschaltet."
    for z in (await lauf("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,FREQ", "dev", "wifi", "list", "--rescan", "no"))[1].splitlines():
        f = _nm(z)
        if len(f) >= 3 and f[0] == "yes":
            return f"Verbunden mit „{f[1]}“ · Empfang {f[2]} %" + (f" · {f[3]}" if len(f) > 3 else "")
    return "WLAN ist an, aber nicht verbunden."


@aktion("wifi_list")
async def _wlan_liste(a, v, ziel, ctx):
    if not LINUX:
        return await asyncio.to_thread(osapi.wifi_list)
    code, out = await lauf("nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "yes", timeout=30)
    netze: dict[str, str] = {}
    for z in out.splitlines() if not code else ():
        f = _nm(z)
        if len(f) >= 4 and f[1] and f[1] not in netze:  # das stärkste zuerst, jedes Netz einmal
            netze[f[1]] = f"{'→' if f[0].strip() == '*' else '·'} {f[1]} · {f[2]} %" + (f" · {f[3]}" if f[3] else " · offen")
    return "\n".join(list(netze.values())[:25]) or ("Kein WLAN gefunden." if not code else f"Ging nicht: {out[:300]}")


@aktion("wifi", frage="WLAN schalten oder verbinden")
async def _wlan(a, v, ziel, ctx):
    w = v.lower()
    if w in _AN or w in _AUS:
        await asyncio.to_thread(osapi.wifi_power, w in _AN)
        return f"WLAN ist jetzt {'an' if w in _AN else 'aus'}."
    if LINUX and w in ("disconnect", "trennen"):
        geraet = next((_nm(z)[0] for z in (await lauf("nmcli", "-t", "-f", "DEVICE,TYPE", "device"))[1].splitlines() if _nm(z)[-1] == "wifi"), "")
        code, out = await lauf("nmcli", "device", "disconnect", geraet) if geraet else (1, "kein WLAN-Gerät")
        return "WLAN getrennt." if not code else f"Ging nicht: {out[:300]}"
    netz = ziel or v
    if not netz:
        return "value: on, off oder disconnect – oder target: Name des WLANs (text: Passwort)."
    try:
        await asyncio.to_thread(osapi.wifi_connect, netz, str(a.get("text") or ""))
    except RuntimeError as e:
        grund = "Das Passwort fehlt oder stimmt nicht." if re.search(r"secrets? w|password|psk", str(e), re.I) else "Dieses WLAN ist nicht in Reichweite." if "No network" in str(e) else str(e)[:300]
        return f"Verbinden mit „{netz}“ ging nicht: {grund}"
    return f"Verbunden mit „{netz}“."


_MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", re.I)


async def _bt_geraete() -> list[tuple[str, str]]:
    return re.findall(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.+)$", (await lauf("bluetoothctl", "devices"))[1], re.M)


@aktion("bluetooth_status")
async def _bt_status(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Bluetooth steuern – öffne dafür die Einstellungen")
    an = "Powered: yes" in (await lauf("bluetoothctl", "show"))[1]
    da = re.findall(r"^Device \S+ (.+)$", (await lauf("bluetoothctl", "devices", "Connected"))[1], re.M) if an else []
    return ("Bluetooth ist an. Verbunden: " + (", ".join(da) or "nichts")) if an else "Bluetooth ist aus."


@aktion("bluetooth_list")
async def _bt_liste(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Bluetooth steuern – öffne dafür die Einstellungen")
    await _still("bluetoothctl", "--timeout", "8", "scan", "on", timeout=15)
    return "\n".join(f"· {name}  ({mac})" for mac, name in await _bt_geraete()) or "Keine Geräte gefunden (Bluetooth an? Gerät im Kopplungsmodus?)."


@aktion("bluetooth", frage="Bluetooth schalten oder verbinden")
async def _bt(a, v, ziel, ctx):
    if not LINUX:
        osapi.nope("Bluetooth steuern – öffne dafür die Einstellungen")
    w = v.lower()
    if not ziel and (w in _AN or w in _AUS):
        if w in _AN:
            await _still("rfkill", "unblock", "bluetooth")
        code, out = await lauf("bluetoothctl", "power", "on" if w in _AN else "off")
        return f"Bluetooth ist jetzt {'an' if w in _AN else 'aus'}." if not code else f"Ging nicht: {out[-300:]}"
    befehl = {"": "connect", "verbinden": "connect", "trennen": "disconnect", "koppeln": "pair", "entfernen": "remove", "vergessen": "remove"}.get(w, w)
    if befehl not in ("connect", "disconnect", "pair", "trust", "untrust", "remove"):
        return "value: on, off, connect, disconnect, pair oder remove (mit target: Name des Geräts)."
    if not ziel:
        return "target: Welches Gerät? Namen zeigt bluetooth_list."
    da = await _bt_geraete()
    passt = [(ziel, ziel)] if _MAC.fullmatch(ziel) else [g for g in da if g[1].lower() == ziel.lower()] or [g for g in da if ziel.lower() in g[1].lower()]
    if len(passt) != 1:
        return ("Mehrere Geräte passen" if passt else f"„{ziel}“ kenne ich nicht") + ". Bekannt: " + (", ".join(n for _m, n in passt or da) or "noch keins – bluetooth_list sucht.")
    mac, name = passt[0]
    for b in (("pair", "trust", "connect") if befehl == "pair" else (befehl,)):
        code, out = await lauf("bluetoothctl", b, mac, timeout=30)
        if code or "Failed" in out:
            return f"{b} mit „{name}“ ging nicht: {(out.splitlines() or ['keine Antwort'])[-1][:200]}"
    return f"„{name}“: " + {"connect": "verbunden", "pair": "gekoppelt und verbunden", "disconnect": "getrennt", "remove": "entfernt"}.get(befehl, "erledigt") + "."


# ------------------------------------------------------------------ Fenster & Programme
def _alle_fenster() -> list:
    from . import live_linux
    return live_linux.alle()


@aktion("windows")
async def _fenster(a, v, ziel, ctx):
    if not LINUX:
        return "\n".join(await asyncio.to_thread(osapi.windows)) or "keine Fenster"
    return "\n".join(f"· {w.title or '(ohne Titel)'}  [{w.program or w.wm_class}]" + (" – minimiert" if zu else "") for w, zu in await asyncio.to_thread(_alle_fenster)) or "keine Fenster offen"


def _fenster_finden(name: str):
    """Fenster zu einem Namen: erst genau, dann als Teil des Titels oder Programms. Mehrere → Liste."""
    n, da = name.lower().strip(), [w for w, _zu in _alle_fenster()]
    if not n:
        return [], da
    for passt in (lambda w: n == w.title.lower(), lambda w: n in w.title.lower(), lambda w: n in w.program or n in w.wm_class):
        if treffer := [w for w in da if passt(w)]:
            return treffer, da
    return [], da


@aktion("focus")
async def _nach_vorne(a, v, ziel, ctx):
    return await _mit_fenster("focus", ziel or v)


@aktion("close_window", frage="Fenster schließen")
async def _zumachen(a, v, ziel, ctx):
    return await _mit_fenster("close", ziel or v)


@aktion("maximize", frage="Fenster groß machen")
async def _gross(a, v, ziel, ctx):
    return await _mit_fenster("maximize", ziel or v)


@aktion("minimize", frage="Fenster minimieren")
async def _klein(a, v, ziel, ctx):
    return await _mit_fenster("minimize", ziel or v)


async def _mit_fenster(was: str, name: str) -> str:
    if not name:
        return "target: Titel des Fensters. Alle zeigt windows."
    if not LINUX:
        if was in ("maximize", "minimize"):
            osapi.nope("Fenster maximieren/minimieren")
        await asyncio.to_thread(osapi.window_focus if was == "focus" else osapi.window_close, name)
        return "Erledigt."
    from . import live_linux
    treffer, da = await asyncio.to_thread(_fenster_finden, name)
    if not treffer:
        return f"Kein Fenster „{name}“ gefunden. Offen: " + (", ".join(f"„{w.title}“" for w in da if w.title)[:600] or "nichts")
    if was == "close" and len({w.title for w in treffer}) > 1:
        return "Mehrere Fenster passen – welches? " + ", ".join(f"„{w.title}“" for w in treffer)[:600]
    await asyncio.to_thread({"focus": live_linux.to_front, "close": live_linux.close, "maximize": live_linux.maximize, "minimize": live_linux.minimize}[was], treffer[0].id)
    return "Erledigt."


@aktion("processes")
async def _programme(a, v, ziel, ctx):
    rows = await asyncio.to_thread(osapi.processes, 15)
    return "PID     CPU%   RAM%   Name\n" + "\n".join(f"{r['pid']:<8}{r['cpu']:<7}{r['mem']:<7}{r['name']}" for r in rows)


@aktion("kill", frage="Programm beenden")
async def _beenden(a, v, ziel, ctx):
    hart = v.lower() in ("hart", "force", "kill", "erzwingen") and bool(ziel)
    wen = ziel or v
    if not wen:
        return "target: Name oder Prozessnummer. Laufende zeigt processes."
    weg, zaeh = await asyncio.to_thread(osapi.beenden, wen, hart)
    if not weg and not zaeh:
        return f"Nichts gefunden, das „{wen}“ heißt (oder es gehört zum System)."
    return (f"Beendet: {', '.join(weg)}." if weg else "") + (f" Reagiert nicht: {', '.join(zaeh)} – mit value=hart erzwingen (Ungespeichertes geht dann verloren)." if zaeh else "")


# ------------------------------------------------------------------ Maus & Tastatur (Linux: XTEST, ohne Zusatzprogramme)
KEYS = {"enter": "Return", "return": "Return", "eingabe": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab", "space": "space", "leertaste": "space",
        "backspace": "BackSpace", "rücktaste": "BackSpace", "entf": "Delete", "delete": "Delete", "del": "Delete", "einfg": "Insert", "insert": "Insert",
        "up": "Up", "down": "Down", "left": "Left", "right": "Right", "hoch": "Up", "runter": "Down", "links": "Left", "rechts": "Right",
        "home": "Home", "pos1": "Home", "end": "End", "ende": "End", "pageup": "Prior", "bildauf": "Prior", "pagedown": "Next", "bildab": "Next",
        "ctrl": "Control_L", "control": "Control_L", "strg": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "umschalt": "Shift_L", "super": "Super_L", "win": "Super_L", "windows": "Super_L", "cmd": "Super_L",
        "meta": "Super_L", "altgr": "ISO_Level3_Shift", "menu": "Menu", "plus": "plus", "minus": "minus", "komma": "comma", "punkt": "period",
        "play": "XF86AudioPlay", "pause": "XF86AudioPlay", "playpause": "XF86AudioPlay", "next": "XF86AudioNext", "prev": "XF86AudioPrev", "stop": "XF86AudioStop",
        "mute": "XF86AudioMute", "volup": "XF86AudioRaiseVolume", "voldown": "XF86AudioLowerVolume", "print": "Print", "druck": "Print", **{f"f{i}": f"F{i}" for i in range(1, 13)}}


def _x():
    from Xlib import display
    return display.Display()


def folge(text: str) -> list[str]:
    """„ctrl + a entf“ → ["ctrl+a", "entf"]: mehrere Tastendrücke nacheinander."""
    t = re.sub(r"\+\s*\+", "+plus", (text or "").strip())
    return [x for x in re.split(r"[\s,;]+", re.sub(r"\s*\+\s*", "+", t)) if x]


def _press_combo(combo: str):
    from Xlib import X, XK
    from Xlib.ext import xtest
    d = _x()
    try:
        names = [KEYS.get(k.strip().lower(), k.strip()) for k in re.sub(r"\+\+$", "+plus", combo.replace(" ", "")).split("+") if k.strip()]
        if not names:
            raise ValueError("keine Taste angegeben")
        if any(len(n) == 1 and n.isupper() for n in names[-1:]):
            names = names[:-1] + ["Shift_L", names[-1].lower()]
        codes = []
        for n in names:
            ks = XK.string_to_keysym(n) or XK.string_to_keysym(n.lower()) or (ord(n) if len(n) == 1 and ord(n) < 0x100 else 0)
            kc = d.keysym_to_keycode(ks) if ks else 0
            if not kc:
                raise ValueError(f"Taste unbekannt: {n}")
            codes.append(kc)
        for c in codes:
            xtest.fake_input(d, X.KeyPress, c)
        for c in reversed(codes):
            xtest.fake_input(d, X.KeyRelease, c)
        d.sync()
    finally:
        d.close()


def _type(text: str):
    """Tippt beliebigen Text – unabhängig von der Tastaturbelegung: jedes Zeichen wird kurz auf eine freie Reserve-Taste gelegt."""
    from Xlib import X, XK
    from Xlib.ext import xtest
    d = _x()
    try:
        lo, hi = d.display.info.min_keycode, d.display.info.max_keycode
        mapping = d.get_keyboard_mapping(lo, hi - lo + 1)
        spare = next((lo + i for i in range(len(mapping) - 1, -1, -1) if not any(mapping[i])), 0)
        if not spare:
            raise RuntimeError("keine freie Taste zum Tippen gefunden")
        width = len(mapping[0])
        # Zeichen, die in allen Tastatur-Gruppen auf derselben Taste liegen, direkt tippen (schnell & zuverlässig)
        direct = {}
        for i, syms in enumerate(mapping):
            for idx in (0, 1):
                ks0 = syms[idx] if idx < len(syms) else 0
                if not ks0 or ks0 in direct:
                    continue
                others = [syms[j] for j in range(idx + 2, len(syms), 2) if j < 4]
                if all(o in (0, ks0) for o in others):
                    direct[ks0] = (lo + i, idx == 1)
        shift_kc = d.keysym_to_keycode(XK.string_to_keysym("Shift_L"))
        try:
            for ch in text.replace("\r\n", "\n"):
                if ch in "\n\t":
                    _press_combo("Return" if ch == "\n" else "Tab")
                    continue
                ks = XK.string_to_keysym(ch) if ch.isascii() and ch.isalnum() else 0
                if not ks:
                    ks = ord(ch) if ord(ch) < 0x100 else 0x01000000 | ord(ch)
                if ks in direct:
                    kc, sh = direct[ks]
                    if sh:
                        xtest.fake_input(d, X.KeyPress, shift_kc)
                    xtest.fake_input(d, X.KeyPress, kc)
                    xtest.fake_input(d, X.KeyRelease, kc)
                    if sh:
                        xtest.fake_input(d, X.KeyRelease, shift_kc)
                    d.sync()
                    time.sleep(0.015)
                    continue
                d.change_keyboard_mapping(spare, [(ks,) * width])
                d.sync()
                time.sleep(0.05)  # Programme wie Firefox brauchen kurz, um die neue Belegung zu übernehmen
                xtest.fake_input(d, X.KeyPress, spare)
                xtest.fake_input(d, X.KeyRelease, spare)
                d.sync()
                time.sleep(0.05)
        finally:
            d.change_keyboard_mapping(spare, [(0,) * width])
            d.sync()
    finally:
        d.close()


def _mouse(action: str, x=None, y=None, button: int = 1, amount: int = 3):
    from Xlib import X
    from Xlib.ext import xtest
    d = _x()
    try:
        if x is not None and y is not None:
            xtest.fake_input(d, X.MotionNotify, x=int(x), y=int(y))
            d.sync()
            time.sleep(0.05)
        if action in ("click", "double"):
            for _ in range(2 if action == "double" else 1):
                xtest.fake_input(d, X.ButtonPress, button)
                xtest.fake_input(d, X.ButtonRelease, button)
                d.sync()
                time.sleep(0.06)
        if action == "scroll":
            b = 4 if amount > 0 else 5
            for _ in range(abs(amount)):
                xtest.fake_input(d, X.ButtonPress, b)
                xtest.fake_input(d, X.ButtonRelease, b)
                d.sync()
        p = d.screen().root.query_pointer()
        return p.root_x, p.root_y
    finally:
        d.close()


def screen_size() -> tuple[int, int]:
    if not osapi.IS_LINUX:
        return osapi.screen_size()
    d = _x()
    try:
        s = d.screen()
        return s.width_in_pixels, s.height_in_pixels
    finally:
        d.close()


async def tippen(text: str) -> None:
    if LINUX and os.environ.get("WAYLAND_DISPLAY") and osapi.has("wtype"):
        await lauf("wtype", "--", text)
    else:
        await asyncio.to_thread(_type if LINUX else osapi.type_text, text)


async def _tasten(text: str) -> None:
    for i, combo in enumerate(folge(text)):
        if i:
            await asyncio.sleep(0.08)
        await asyncio.to_thread(_press_combo if LINUX else osapi.key_combo, combo)


def _taste(b) -> int:
    return {"left": 1, "links": 1, "middle": 2, "mitte": 2, "right": 3, "rechts": 3}.get(str(b or "").lower(), int(b) if str(b).isdigit() and 1 <= int(b) <= 3 else 1)


@aktion("click", frage="Mausklick bei")
async def _klick(a, v, ziel, ctx):
    return await _maus("click", a, v)


@aktion("double", frage="Doppelklick bei")
async def _doppelklick(a, v, ziel, ctx):
    return await _maus("double", a, v)


@aktion("move", frage="Maus bewegen nach")
async def _bewegen(a, v, ziel, ctx):
    return await _maus("move", a, v)


@aktion("scroll", frage="Scrollen")
async def _scrollen(a, v, ziel, ctx):
    return await _maus("scroll", a, v)


async def _maus(act: str, a: dict, v: str) -> str:
    x, y = (_zahl(a[k], f"{k}-Koordinate") if a.get(k) not in (None, "") else None for k in ("x", "y"))
    if act == "move" and None in (x, y):
        return "x und y fehlen."
    if x is not None and y is not None:
        b, h = await asyncio.to_thread(screen_size)
        if b and not (0 <= x < b and 0 <= y < h):
            return f"({x}, {y}) liegt außerhalb des Bildschirms ({b}×{h})."
    menge = max(1, min(50, abs(_zahl(a.get("amount"), "amount", 3))))
    runter = v.lower() in ("down", "runter", "unten", "") if act == "scroll" else False
    taste = _taste(a.get("button"))
    if LINUX:
        pos = await asyncio.to_thread(_mouse, act, x, y, taste, -menge if runter else menge)
    else:
        pos = await asyncio.to_thread(osapi.mouse, "scroll_up" if act == "scroll" and not runter else act, x, y, {1: "left", 2: "middle", 3: "right"}[taste], menge)
    return f"Maus bei {int(pos[0])},{int(pos[1])} – {act} ausgeführt."


@aktion("type", frage="Text tippen")
async def _text_tippen(a, v, ziel, ctx):
    text = str(a.get("text") or a.get("value") or "")
    if not text:
        return "text: Was soll ich tippen?"
    await tippen(text)
    return "Getippt."


@aktion("key", frage="Tasten drücken")
async def _taste_druecken(a, v, ziel, ctx):
    text = v or str(a.get("text") or "").strip()
    if not text:
        return "value: Welche Taste? Zum Beispiel ctrl+s, alt+tab oder enter."
    await _tasten(text)
    return f"Taste gedrückt: {text}"


# ------------------------------------------------------------------ Ansehen & aufnehmen
def _neue_datei(ordner: str, name: str) -> Path:
    f = ablage.freier_platz(Path(settings.get("tools.workdir")) / ordner, name)
    f.unlink()  # nur den Namen, die Datei legt das Programm an
    return f


async def screenshot() -> Path:
    """Ganzer Bildschirm als PNG, gesperrte Programme (z. B. der Passwort-Manager) sind geschwärzt."""
    f = _neue_datei("bildschirm", f"bildschirm_{int(time.time())}.png")
    if LINUX:
        for cmd in (["gnome-screenshot", "-f", str(f)], ["grim", str(f)], ["scrot", str(f)], ["import", "-window", "root", str(f)]):
            if shutil.which(cmd[0]):
                await lauf(*cmd, timeout=20)
                if f.exists():
                    break
    if not f.exists():
        await asyncio.to_thread(osapi.screenshot, str(f))
    if not f.exists():
        raise Hinweis("Kein Bildschirmfoto möglich (gnome-screenshot, grim oder scrot installieren).")
    from .live_privat import hide_in_file
    await asyncio.to_thread(hide_in_file, f)
    return f


async def _zeigen(f: Path, titel: str, ctx) -> None:
    try:
        from . import viewer
        await viewer.show({"path": str(f), "title": titel}, ctx)
    except Exception:
        swallowed()


@aktion("screenshot")
async def _foto(a, v, ziel, ctx):
    f = await screenshot()
    await _zeigen(f, "Bildschirm", ctx)
    w, h = await asyncio.to_thread(screen_size)
    return f"Bildschirmfoto: {f} ({w}x{h})"


@aktion("look")
async def _ansehen(a, v, ziel, ctx):
    f = await screenshot()
    w, h = await asyncio.to_thread(screen_size)
    from .features import describe_images
    frage = str(a.get("text") or v or "") + (f"\nDer Bildschirm ist {w}x{h} Pixel groß. Nenne für die wichtigen Fenster, Knöpfe und Felder ungefähre "
                                             "Mittelpunkt-Koordinaten als (x, y) in Pixeln, damit man sie anklicken kann.")
    text = await describe_images([{"mime": "image/png", "data": base64.b64encode(await asyncio.to_thread(f.read_bytes)).decode()}], frage)
    if text.startswith("("):  # kein Bild-Modell da oder keins hat geantwortet: wenigstens den Text lesen, hier auf dem PC
        from PIL import Image

        from . import live_lesen
        if gelesen := live_lesen.tidy(await asyncio.to_thread(lambda: live_lesen.recognize(Image.open(f).convert("L")))):
            return f"Bildschirm ({w}x{h}). Ein Bild-Modell war nicht erreichbar, das hier ist nur der gelesene Text (ohne Koordinaten):\n{gelesen}"
    return f"Bildschirm ({w}x{h}):\n{text}"


def _dshow(art: str) -> list[str]:
    """Windows: Namen der Kameras („video“) oder Mikrofone („audio“) für ffmpeg."""
    import subprocess
    from .features import ffmpeg_exe
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=20, **osapi.hidden())
    return re.findall(r'"([^"]+)"\s*\(' + art + r'\)', p.stderr)


@aktion("camera", frage="Foto mit der Kamera aufnehmen")
async def _kamera(a, v, ziel, ctx):
    from .features import ffmpeg_exe
    wahl = v or ziel
    if LINUX:
        geraet = f"/dev/video{wahl}" if wahl.isdigit() else wahl or "/dev/video0"
        if not re.fullmatch(r"/dev/video\d{1,3}", geraet) or not Path(geraet).exists():
            return "Diese Kamera gibt es nicht. " + (f"Vorhanden: {await asyncio.to_thread(_kameras)}" if any(Path("/dev").glob("video*")) else "Es ist keine angeschlossen.")
        quelle = ["-f", "v4l2", "-video_size", "1280x720", "-i", geraet]
    elif WIN:
        kameras = [wahl] if wahl else await asyncio.to_thread(_dshow, "video")
        if not kameras:
            return "Keine Kamera gefunden."
        quelle = ["-f", "dshow", "-i", f"video={kameras[0]}"]
    else:
        quelle = ["-f", "avfoundation", "-framerate", "30", "-i", wahl or "0"]
    f = _neue_datei("kamera", f"foto_{int(time.time())}.jpg")
    _, out = await lauf(ffmpeg_exe(), "-y", "-loglevel", "error", *quelle, "-frames:v", "1", str(f), timeout=25)
    if not f.exists():
        return "Die Kamera konnte kein Foto machen" + (" (benutzt sie gerade ein anderes Programm?)." if "busy" in out.lower() else "." if LINUX else " (Kamera-Zugriff in den Systemeinstellungen erlauben?).")
    await _zeigen(f, "Kamera-Foto", ctx)
    return f"Foto gespeichert und gezeigt: {f}"


@aktion("record", frage="Mit dem Mikrofon aufnehmen (Sekunden)")
async def _aufnehmen(a, v, ziel, ctx):
    from . import micanzeige, voice
    from .features import ffmpeg_exe
    sek = max(1, min(120, _zahl(v, "Sekunden", 5)))
    f = _neue_datei(".", f"aufnahme_{int(time.time())}.wav")
    if LINUX:
        cmd = ["arecord", "-q", "-d", str(sek), "-f", "S16_LE", "-r", "16000", "-c", "1", str(f)]
    else:
        mikros = await asyncio.to_thread(_dshow, "audio") if WIN else []
        if WIN and not mikros:
            return "Kein Mikrofon gefunden."
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", *(["-f", "dshow", "-i", f"audio={mikros[0]}"] if WIN else ["-f", "avfoundation", "-i", ":0"]), "-t", str(sek), "-ac", "1", "-ar", "16000", str(f)]
    async with micanzeige.waehrend("aufnahme"):  # solange das Mikrofon an ist, steht das Schild auf dem Bildschirm
        _, out = await lauf(*cmd, timeout=sek + 15)
    if not f.exists() or f.stat().st_size < 1000:
        return f"Die Aufnahme ging nicht: {out[:200] or 'kein Ton'}"
    try:
        text = await voice.stt(await asyncio.to_thread(f.read_bytes), f.name)
    except Exception as e:
        text = f"(Erkennung ging nicht: {e})"
    return f"Aufnahme {sek}s gespeichert: {f}\nErkannter Text: {text}"


# ------------------------------------------------------------------ Drucker, Einstellungen, Software
@aktion("printers")
async def _drucker(a, v, ziel, ctx):
    if WIN:
        return await asyncio.to_thread(osapi.ps, "Get-Printer | Select-Object Name,Default,PrinterStatus | Format-Table -AutoSize | Out-String -Width 200")
    return await _still("lpstat", "-p", "-d") or "Keine Drucker eingerichtet."


@aktion("print", frage="Drucken")
async def _drucken(a, v, ziel, ctx):
    from . import dateien
    from .tools import _path
    p = _path(ziel or v)
    if not p.is_file():
        return dateien.fehlt(p)
    if schutz.private_path(p):
        return "Diese Datei ist geschützt."
    mal = max(1, min(99, _zahl(a.get("amount"), "amount", 1)))
    if WIN:
        for _ in range(mal):
            await asyncio.to_thread(osapi.ps, "Start-Process -FilePath '" + str(p).replace("'", "''") + "' -Verb Print")
        return "An den Drucker geschickt."
    code, out = await lauf("lp", "-n", str(mal), "--", str(p))
    return f"An den Drucker geschickt ({out.split('(')[0].strip()})." if not code else f"Drucken ging nicht: {out[:300]}"


_SCHEMA = re.compile(r"[A-Za-z][\w.\-]*(?::/[\w./\-]*/)?")


@aktion("settings_get")
async def _einstellung_lesen(a, v, ziel, ctx):
    if WIN:
        osapi.nope("Systemeinstellungen lesen – öffne dafür die Einstellungen")
    teile = v.split()
    if MAC:
        return await asyncio.to_thread(osapi.run, ["defaults", "read", *[x for x in teile if not x.startswith("-")]])
    if not teile:
        return "\n".join([s for s in (await lauf("gsettings", "list-schemas"))[1].splitlines() if "cinnamon" in s or "gnome.desktop" in s][:60])
    if not _SCHEMA.fullmatch(teile[0]) or len(teile) > 2 or (len(teile) == 2 and not re.fullmatch(r"[a-z][a-z0-9-]*", teile[1])):
        return "value: „schema key“, zum Beispiel „org.cinnamon.desktop.interface gtk-theme“. Nur „schema“ zeigt alle Einträge darin."
    return (await lauf("gsettings", *(["get", *teile] if len(teile) == 2 else ["list-recursively", teile[0]])))[1]


@aktion("settings_set", frage="Systemeinstellung ändern")
async def _einstellung_setzen(a, v, ziel, ctx):
    if WIN:
        osapi.nope("Systemeinstellungen ändern – öffne dafür die Einstellungen")
    teile = v.split(None, 2)
    if MAC:
        return await asyncio.to_thread(osapi.run, ["defaults", "write", *shlex.split(v)]) or "Gesetzt."
    if len(teile) < 3 or not _SCHEMA.fullmatch(teile[0]) or not re.fullmatch(r"[a-z][a-z0-9-]*", teile[1]):
        return "value: „schema key wert“, zum Beispiel „org.cinnamon.desktop.interface gtk-theme 'Mint-Y-Dark'“."
    code, out = await lauf("gsettings", "set", *teile)
    return f"Ging nicht: {out[:300]}" if code else f"Gesetzt: {teile[1]} = {(await lauf('gsettings', 'get', *teile[:2]))[1]}"


@aktion("install", frage="Software installieren")
async def _installieren(a, v, ziel, ctx):
    namen = (v or ziel).replace(",", " ").split()
    if not namen:
        return "value: Name des Pakets."
    if schlecht := next((n for n in namen if not re.fullmatch(r"@?[A-Za-z0-9][\w.+:@/-]*", n)), ""):
        return f"„{schlecht}“ ist kein gültiger Paketname."
    if WIN:
        return "\n".join([await asyncio.to_thread(osapi.run, ["winget", "install", "-e", "--accept-package-agreements", "--accept-source-agreements", n], 900) for n in namen])
    if MAC:
        if not osapi.has("brew"):
            osapi.nope("Software installieren (Homebrew fehlt: https://brew.sh)")
        return await asyncio.to_thread(osapi.run, ["brew", "install", *namen], 900)
    if str(a.get("text") or "").lower() == "flatpak" or all(n.count(".") >= 2 for n in namen):
        code, out = await lauf("flatpak", "install", "-y", "--user", "flathub", *namen, timeout=900)
        return f"[Exit-Code {code}]\n{out[-3000:]}"
    for programm, befehl in (("apt-get", "DEBIAN_FRONTEND=noninteractive apt-get install -y --"), ("dnf", "dnf install -y"), ("pacman", "pacman -S --noconfirm --needed"), ("zypper", "zypper -n install")):
        if osapi.has(programm):
            return await admin(befehl + " " + " ".join(shlex.quote(n) for n in namen))
    osapi.nope("Software installieren")


# ------------------------------------------------------------------ Das Werkzeug
SAFE = {n for n, (_fn, frage) in AKTIONEN.items() if not frage}
_GEMEINT = {"type_text": "type", "typing": "type", "press": "key", "hotkey": "key", "doubleclick": "double", "double_click": "double", "close": "close_window", "info": "status", "list_windows": "windows",
            "shutdown": "power", "reboot": "power", "suspend": "power", "wlan": "wifi", "sperren": "lock", "lautstärke": "volume", "helligkeit": "brightness"}


async def act(a: dict, ctx=None) -> str:
    name = str(a.get("action") or "status").strip().lower()
    fn = AKTIONEN.get(name, (None,))[0]
    if fn is None:
        richtig = _GEMEINT.get(name, "")
        return f"Die Aktion „{name}“ gibt es nicht." + (f" Gemeint ist „{richtig}“." if richtig else " Möglich: " + ", ".join(AKTIONEN) + ". Programme und Webseiten öffnet open_with.")
    v, ziel = (str(a.get(k) if a.get(k) is not None else "").strip() for k in ("value", "target"))
    try:
        return await fn(a, v, ziel, ctx)
    except Hinweis as e:
        return str(e)
    except osapi.Unsupported as e:
        return f"⚠️ {e}"
    except Exception as e:
        swallowed()
        return f"Ging nicht: {str(e)[:300] or type(e).__name__}"
