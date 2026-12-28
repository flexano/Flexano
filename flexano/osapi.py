"""Betriebssystem-Baustein: alles, was sich zwischen Linux, Windows und macOS unterscheidet, an EINER Stelle.

Andere Module fragen hier nach („öffne diese Datei“, „Lautstärke 40 %“, „Bildschirm sperren“) statt selbst
Linux-Befehle aufzurufen. Was es auf einem System nicht gibt, meldet eine klare Fehlermeldung (Unsupported).
"""
from __future__ import annotations
from .fehler import swallowed

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
NAME = "Windows" if IS_WIN else "macOS" if IS_MAC else "Linux"


class Unsupported(RuntimeError):
    """Diese Funktion gibt es auf diesem Betriebssystem (noch) nicht."""


def nope(what: str):
    raise Unsupported(f"{what} geht auf {NAME} noch nicht.")


def has(cmd: str) -> bool:
    return bool(shutil.which(cmd))


def libreoffice() -> str:
    """Programmdatei von LibreOffice („“ = nicht installiert)."""
    for name in ("soffice", "libreoffice"):
        if p := shutil.which(name):
            return p
    for p in (Path(os.environ.get("PROGRAMFILES") or "C:/Program Files") / "LibreOffice/program/soffice.exe", Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")):
        if p.is_file():
            return str(p)
    return ""


def run(args, timeout: float = 20, input: str | None = None) -> str:
    """Programm ohne Shell starten, Ausgabe zurück (Fehler → RuntimeError mit Meldung). Unter Linux antwortet es auf Englisch, damit wir es sicher lesen können."""
    env = {**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": "en"} if IS_LINUX else None
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input, encoding="utf-8", errors="replace", env=env,
                       **hidden())
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or f"Fehlercode {p.returncode}").strip()[:400])
    return (p.stdout or "").strip()


def ps(script: str, timeout: float = 25) -> str:
    """PowerShell-Befehl (nur Windows)."""
    return run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script], timeout)


def osa(script: str, timeout: float = 20) -> str:
    """AppleScript (nur macOS)."""
    return run(["osascript", "-e", script], timeout)


def hidden() -> dict:
    """Unter Windows kein schwarzes Konsolenfenster aufblitzen lassen."""
    return {"creationflags": 0x08000000} if IS_WIN else {}  # CREATE_NO_WINDOW


def detach() -> dict:
    """Prozess vom Terminal lösen (läuft weiter, wenn das Fenster zugeht)."""
    if IS_WIN:
        # NEW_PROCESS_GROUP | NO_WINDOW: eigene, unsichtbare Konsole. NICHT DETACHED_PROCESS – sonst bekommt das echte
        # Python hinter dem venv-Starter (Scripts\python.exe startet ein zweites python.exe) von Windows ein neues,
        # SICHTBARES Konsolenfenster, und seine Ausgaben (Fehlermeldungen) gehen verloren.
        return {"creationflags": 0x00000200 | 0x08000000}
    return {"start_new_session": True}


def describe() -> str:
    """Für die KI: auf welchem System sie läuft und welche Shell sie bekommt."""
    if IS_WIN:
        return f"Betriebssystem: Windows {platform.release()} · Befehle laufen in PowerShell (nicht bash)"
    if IS_MAC:
        return f"Betriebssystem: macOS {platform.mac_ver()[0]} · Befehle laufen in zsh/sh (BSD-Werkzeuge, brew statt apt)"
    return "Betriebssystem: Linux · Befehle laufen in bash/sh"


def shell_cmd(cmd: str) -> list[str]:
    """Wie ein Shell-Befehl der KI ausgeführt wird."""
    if IS_WIN:
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd]
    return ["/bin/sh", "-c", cmd]


# ------------------------------------------------------------------ Öffnen & Melden
def open_path(target: str):
    """Datei, Ordner oder Link mit dem Standardprogramm öffnen."""
    if IS_WIN:
        os.startfile(target)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def notify(title: str, text: str = "") -> bool:
    """Benachrichtigung auf dem Bildschirm. True = angezeigt."""
    try:
        if IS_WIN:
            t, m = title.replace("'", "''"), text.replace("'", "''")
            ps("[void][Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
               "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
               f"$n.ShowBalloonTip(8000,'{t}','{m}',[System.Windows.Forms.ToolTipIcon]::Info);Start-Sleep 9;$n.Dispose()", timeout=15)
        elif IS_MAC:
            osa(f'display notification {_q(text)} with title {_q(title)}')
        elif has("notify-send"):
            run(["notify-send", "-a", "Flexano", "-i", "dialog-information", title, text])
        else:
            return False
        return True
    except Exception:
        return False


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


# Terminal-Programme und wie sie einen Befehl annehmen; das vom Nutzer eingestellte zuerst
TERMINALS = [["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["konsole", "-e"], ["xfce4-terminal", "-x"], ["mate-terminal", "-x"], ["kitty"], ["alacritty", "-e"],
             ["xterm", "-e"]]


def open_terminal(cmd: list[str], cwd: str | None = None, env: dict | None = None):
    """Neues Terminal-Fenster mit einem Befehl öffnen."""
    if IS_WIN:
        subprocess.Popen(["cmd", "/c", "start", "Flexano", "cmd", "/k", *cmd], cwd=cwd, env=env)
    elif IS_MAC:
        line = " ".join(_sh_quote(c) for c in cmd)
        osa(f'tell application "Terminal" to do script {_q((f"cd {_sh_quote(cwd)}; " if cwd else "") + line)}')
    else:
        for t in TERMINALS:
            if has(t[0]):
                subprocess.Popen([*t, *cmd], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return
        nope("Ein Terminal öffnen")


def _sh_quote(s: str) -> str:
    import shlex
    return shlex.quote(str(s))


# ------------------------------------------------------------------ Zwischenablage
def clipboard_get() -> str:
    if IS_WIN:
        return ps("Get-Clipboard -Raw")
    if IS_MAC:
        return run(["pbpaste"])
    for args in _ablage_programme(["wl-paste", "-n"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "-ob"]):
        try:
            return run(args)
        except RuntimeError as e:
            if "not available" in str(e) or "Nothing is copied" in str(e) or "No suitable type" in str(e):
                return ""  # leer oder ein Bild
            raise
    nope("Zwischenablage lesen (xclip fehlt)")


def _ablage_programme(*moeglich: list[str]):
    """wl-… geht nur unter Wayland, auch wenn es unter X11 installiert ist."""
    return [a for a in moeglich if has(a[0]) and (not a[0].startswith("wl-") or os.environ.get("WAYLAND_DISPLAY"))]


def clipboard_set(text: str):
    if IS_WIN:
        run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"], input=text)
    elif IS_MAC:
        run(["pbcopy"], input=text)
    else:
        for args in _ablage_programme(["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
            # Diese Programme bleiben im Hintergrund, solange der Text gilt. Ihre Ausgabe nicht mitlesen, sonst wartet man mit
            p = subprocess.run(args, input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if p.returncode:
                raise RuntimeError(f"{args[0]} konnte den Text nicht kopieren")
            return
        nope("Zwischenablage schreiben (xclip fehlt)")


# ------------------------------------------------------------------ Bildschirmfoto
def screenshot(path: str) -> str:
    """Ganzer Bildschirm als PNG."""
    if IS_MAC:
        run(["screencapture", "-x", path])
        return path
    try:
        import mss  # Windows, macOS und Linux (X11)
        with mss.mss() as s:
            s.shot(mon=-1, output=path)
        return path
    except Exception:
        if not IS_LINUX:
            raise
    for args in (["gnome-screenshot", "-f", path], ["grim", path], ["scrot", "-o", path], ["import", "-window", "root", path]):
        if has(args[0]):
            run(args)
            return path
    nope("Bildschirmfoto (gnome-screenshot/scrot fehlt)")


# ------------------------------------------------------------------ Helligkeit und Medien (feste Aufrufe, nie mit Text vom Nutzer)
def _bus(dest: str, path: str, method: str, *args: str) -> str:
    return run(["gdbus", "call", "--session", "--timeout", "3", "--dest", dest, "--object-path", path, "--method", method, *args]) or ""


def light(step: int = 0, to: int | None = None) -> int | None:
    """Bildschirmhelligkeit um step ändern oder auf to setzen → neuer Wert in Prozent, None: geht hier nicht. Nie unter 10 %, sonst sieht man nichts mehr."""
    import re
    if IS_WIN:
        try:  # UNGETESTET auf echtem Windows
            now = int(ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness") or 0)
            new = max(10, min(100, to if to is not None else now + step))
            ps(f"Invoke-CimMethod -InputObject (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods) -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={new}}}")
            return new
        except Exception:
            return None
    if not IS_LINUX or not has("gdbus"):
        return None
    for d in ("cinnamon", "gnome"):
        dest, path, face = f"org.{d}.SettingsDaemon.Power", f"/org/{d}/SettingsDaemon/Power", f"org.{d}.SettingsDaemon.Power.Screen"
        try:
            now = re.search(r"uint32 (\d+)", _bus(dest, path, f"{face}.GetPercentage"))
            if not now or int(now.group(1)) > 100:
                continue
            new = max(10, min(100, to if to is not None else int(now.group(1)) + step))
            if new == int(now.group(1)):
                return new  # nichts zu tun – ein erneutes Setzen würde durch Rundung um einen Tick dunkler
            _bus(dest, path, f"{face}.SetPercentage", str(new))
            return new
        except Exception:
            continue
    return None


def media(act: str) -> str:
    """Musik oder Video steuern (play, pause, next, prev) → Name des Players, leer: Es läuft nichts."""
    import re
    if not IS_LINUX or not has("gdbus"):
        key_combo({"next": "next", "prev": "prev"}.get(act, "playpause"))
        return "Player"
    names = re.findall(r"org\.mpris\.MediaPlayer2\.[\w.\-]+", _bus("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames"))
    state = {}
    for n in dict.fromkeys(names):
        try:
            state[n] = _bus(n, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties.Get", "org.mpris.MediaPlayer2.Player", "PlaybackStatus")
        except Exception:
            continue
    order = [n for w in (("Paused", "Stopped") if act == "play" else ("Playing", "Paused")) for n, s in state.items() if w in s]
    if act == "pause":
        order = [n for n in order if "Playing" in state[n]]
    if not order:
        return ""
    _bus(order[0], "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player." + {"play": "Play", "pause": "Pause", "next": "Next", "prev": "Previous"}[act])
    return re.sub(r"\..*", "", order[0].removeprefix("org.mpris.MediaPlayer2.")).capitalize()


# ------------------------------------------------------------------ Lautstärke
def volume_get() -> int | None:
    try:
        if IS_WIN:
            return int(float(ps(_WIN_VOL + "[Audio]::Volume")) * 100)
        if IS_MAC:
            return int(osa("output volume of (get volume settings)"))
        if has("pactl") or has("amixer"):
            import re
            m = re.search(r"(\d+)%", run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"] if has("pactl") else ["amixer", "get", "Master"]))
            return int(m.group(1)) if m else None
    except Exception:
        return None
    return None


def volume_muted() -> bool:
    try:
        if IS_WIN:
            return ps(_WIN_VOL + "[Audio]::Mute").strip().lower() == "true"
        if IS_MAC:
            return osa("output muted of (get volume settings)").strip() == "true"
        if has("pactl"):
            return "yes" in run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
        return has("amixer") and "[off]" in run(["amixer", "get", "Master"])
    except Exception:
        return False


def volume_set(pct: int | None = None, mute: bool | None = None):
    if IS_WIN:
        s = _WIN_VOL
        if pct is not None:
            s += f"[Audio]::Volume = {max(0, min(100, pct)) / 100};"
        if mute is not None:
            s += f"[Audio]::Mute = ${str(mute).lower()};"
        ps(s)
    elif IS_MAC:
        if pct is not None:
            osa(f"set volume output volume {max(0, min(100, pct))}")
        if mute is not None:
            osa(f"set volume output muted {str(mute).lower()}")
    elif has("pactl"):
        if pct is not None:
            run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{max(0, min(150, pct))}%"])
        if mute is not None:
            run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if mute else "0"])
    elif has("amixer"):
        if pct is not None:
            run(["amixer", "-q", "set", "Master", f"{max(0, min(100, pct))}%"])
        if mute is not None:
            run(["amixer", "-q", "set", "Master", "mute" if mute else "unmute"])
    else:
        nope("Lautstärke ändern")


# Windows-Lautstärke über die Core-Audio-Schnittstelle (ohne Zusatzprogramm)
_WIN_VOL = r"""
Add-Type -Language CSharp -TypeDefinition @'
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume { int f(); int g(); int h(); int i();
 int SetMasterVolumeLevelScalar(float fLevel, System.Guid pguidEventContext); int j();
 int GetMasterVolumeLevelScalar(out float pfLevel); int k(); int l(); int m(); int n();
 int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, System.Guid pguidEventContext);
 int GetMute(out bool pbMute); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref System.Guid id, int clsCtx, int activationParams, out IAudioEndpointVolume aev); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public class Audio {
 static IAudioEndpointVolume Vol() { var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
  IMMDevice dev = null; Marshal.ThrowExceptionForHR(enumerator.GetDefaultAudioEndpoint(0, 1, out dev));
  IAudioEndpointVolume epv = null; var epvid = typeof(IAudioEndpointVolume).GUID;
  Marshal.ThrowExceptionForHR(dev.Activate(ref epvid, 23, 0, out epv)); return epv; }
 public static float Volume { get { float v = -1; Marshal.ThrowExceptionForHR(Vol().GetMasterVolumeLevelScalar(out v)); return v; }
  set { Marshal.ThrowExceptionForHR(Vol().SetMasterVolumeLevelScalar(value, System.Guid.Empty)); } }
 public static bool Mute { get { bool mute; Marshal.ThrowExceptionForHR(Vol().GetMute(out mute)); return mute; }
  set { Marshal.ThrowExceptionForHR(Vol().SetMute(value, System.Guid.Empty)); } }
}
'@
"""


# ------------------------------------------------------------------ Sperren & Strom
def lock():
    if IS_WIN:
        run(["rundll32.exe", "user32.dll,LockWorkStation"])
    elif IS_MAC:
        run(["pmset", "displaysleepnow"])
    else:
        cinnamon = "cinnamon" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        for args in sorted((["loginctl", "lock-session"], ["cinnamon-screensaver-command", "-l"], ["xdg-screensaver", "lock"]), key=lambda x: not (cinnamon and x[0].startswith("cinnamon"))):
            if has(args[0]):
                try:
                    run(args)
                    return
                except (RuntimeError, subprocess.TimeoutExpired):
                    continue
        nope("Bildschirm sperren")


def power(action: str):
    """action: sleep · restart · shutdown · logout · screen_off"""
    if IS_WIN:
        cmd = {"sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], "restart": ["shutdown", "/r", "/t", "5"],
               "shutdown": ["shutdown", "/s", "/t", "5"], "logout": ["shutdown", "/l"],
               "screen_off": ["powershell", "-NoProfile", "-Command",
                              "(Add-Type '[DllImport(\"user32.dll\")]public static extern int SendMessage(int h,int m,int w,int l);' -Name a -Pas)::SendMessage(-1,0x0112,0xF170,2)"]}
    elif IS_MAC:
        cmd = {"sleep": ["pmset", "sleepnow"], "screen_off": ["pmset", "displaysleepnow"],
               "restart": ["osascript", "-e", 'tell app "System Events" to restart'],
               "shutdown": ["osascript", "-e", 'tell app "System Events" to shut down'],
               "logout": ["osascript", "-e", 'tell app "System Events" to log out']}
    else:
        abmelden = next((c for c in (["cinnamon-session-quit", "--logout", "--no-prompt"], ["gnome-session-quit", "--logout", "--no-prompt"], ["xfce4-session-logout", "--logout"],
                                     ["mate-session-save", "--force-logout"]) if has(c[0])), ["loginctl", "terminate-user", os.environ.get("USER", "")])  # erst die höfliche Art der Oberfläche
        cmd = {"sleep": ["systemctl", "suspend"], "restart": ["systemctl", "reboot"], "shutdown": ["systemctl", "poweroff"],
               "logout": abmelden, "screen_off": ["xset", "dpms", "force", "off"]}
    if action not in cmd:
        nope(f"„{action}“")
    run(cmd[action])


# ------------------------------------------------------------------ Akku, Prozesse, Infos
def battery() -> dict | None:
    try:
        import psutil
        b = psutil.sensors_battery()
        return {"percent": round(b.percent), "plugged": bool(b.power_plugged), "minuten": int(b.secsleft // 60) if b.secsleft and b.secsleft > 0 else 0} if b else None
    except Exception:
        return None


def processes(limit: int = 25) -> list[dict]:
    import time

    import psutil
    rows = []
    for p in psutil.process_iter():  # die erste Messung ist immer 0 – einmal ansetzen, kurz warten, dann lesen
        try:
            p.cpu_percent()
        except psutil.Error:
            continue
    time.sleep(0.4)
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent", "username"]):
        i = p.info
        rows.append({"pid": i["pid"], "name": i["name"] or "", "cpu": round(i["cpu_percent"] or 0, 1),
                     "mem": round(i["memory_percent"] or 0, 1)})
    return sorted(rows, key=lambda r: (r["cpu"], r["mem"]), reverse=True)[:limit]


# Ohne diese läuft die Oberfläche oder die Anmeldung nicht mehr – die beendet Flexano nie
SYSTEM = {"systemd", "init", "xorg", "xwayland", "cinnamon", "cinnamon-session", "cinnamon-session-binary", "gnome-shell", "gnome-session-binary", "plasmashell", "kwin_x11", "kwin_wayland", "xfce4-session",
          "mate-session", "lightdm", "gdm3", "gdm-x-session", "sddm", "dbus-daemon", "dbus-broker", "pipewire", "wireplumber", "pulseaudio", "login", "sshd", "networkmanager",
          "explorer.exe", "winlogon.exe", "csrss.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "system", "launchd", "windowserver", "loginwindow", "finder", "dock"}


_SYSTEM_TEILE = ("cinnamon", "csd-", "gsd-", "gnome-session", "gnome-shell", "gnome-keyring", "systemd", "dbus-", "at-spi", "xdg-", "gvfs", "kwin", "plasma", "kded", "ksmserver", "polkit", "pipewire",
                 "ibus-", "xfce4-session", "xfce4-panel", "xfwm", "mate-session", "mate-panel", "marco", "muffin", "mutter", "nemo-desktop", "nm-applet", "gdm", "lightdm")


def gehoert_zum_system(name: str) -> bool:
    n = (name or "").lower()
    return n in SYSTEM or n.startswith(_SYSTEM_TEILE)


def beenden(ziel: str, hart: bool = False) -> tuple[list[str], list[str]]:
    """Programm nach Nummer oder Namen beenden → (beendet, reagiert nicht). Erst der genaue Name, dann ein Teil davon – der muss eindeutig sein.
    Nie das System selbst oder die Oberfläche, nie Flexano, nie Programme anderer Benutzer."""
    import psutil
    z, eigene, ich = str(ziel).strip().lower(), own_family(), psutil.Process().username()
    genau, teil = [], []
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline", "username"]):
        i = p.info
        name = (i["name"] or "").lower()
        if p.pid in eigene or gehoert_zum_system(name) or i["username"] != ich:
            continue
        cmd = i["cmdline"] or []
        skript = next((Path(c).name.lower() for c in cmd[1:3] if not c.startswith("-")), "") if name.startswith(("python", "node", "bash", "sh", "java", "electron")) else ""
        namen = {name, name.removesuffix(".exe"), Path(i["exe"] or "").name.lower(), skript}
        if z == str(p.pid) or z in namen:
            genau.append(p)
        elif len(z) > 2 and not z.isdigit() and any(z in n for n in namen if n):
            teil.append(p)
    if not genau and len(verschieden := sorted({p.info["name"] or "" for p in teil})) > 1:
        raise RuntimeError("Mehrere Programme passen: " + ", ".join(verschieden[:12]) + ". Bitte den genauen Namen angeben.")
    wen, name_von = genau or teil, {}
    for p in wen:
        try:
            name_von[p.pid] = p.info["name"] or str(p.pid)
            p.kill() if hart else p.terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            name_von.pop(p.pid, None)
    _weg, noch = psutil.wait_procs([p for p in wen if p.pid in name_von], timeout=4)
    zaeh = {p.pid for p in noch}
    return sorted({n for pid, n in name_von.items() if pid not in zaeh}), sorted({n for pid, n in name_von.items() if pid in zaeh})


def system_info() -> dict:
    import psutil
    vm, du = psutil.virtual_memory(), psutil.disk_usage(str(Path.home().anchor or "/"))
    return {"system": NAME, "version": platform.release() if not IS_MAC else platform.mac_ver()[0], "machine": platform.machine(),
            "name": platform.node(), "cpus": psutil.cpu_count(), "cpu_percent": psutil.cpu_percent(interval=0.3),
            "ram_gb": round(vm.total / 2**30, 1), "ram_used_percent": vm.percent,
            "disk_gb": round(du.total / 2**30), "disk_free_gb": round(du.free / 2**30), "battery": battery()}


def ram_gb() -> float:
    try:
        import psutil
        return round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal"):
                    return round(int(line.split()[1]) / 2**20, 1)
        except Exception:
            swallowed()
    return 0.0


# ------------------------------------------------------------------ WLAN
def wifi_status() -> str:
    if IS_WIN:
        return run(["netsh", "wlan", "show", "interfaces"])
    if IS_MAC:
        dev = _mac_wifi_dev()
        return run(["networksetup", "-getairportnetwork", dev]) + "\n" + run(["networksetup", "-getairportpower", dev])
    if has("nmcli"):
        return run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"])
    nope("WLAN-Status (nmcli fehlt)")


def wifi_list() -> str:
    if IS_WIN:
        return run(["netsh", "wlan", "show", "networks"])
    if IS_MAC:
        return run(["system_profiler", "SPAirPortDataType"], timeout=30)[:4000]
    if has("nmcli"):
        return run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list"])
    nope("WLAN-Liste")


def wifi_power(on: bool):
    if IS_WIN:
        ps(f"Get-NetAdapter | Where-Object {{$_.MediaType -like '*802.11*' -or $_.Name -like '*WLAN*' -or $_.Name -like '*Wi-Fi*'}} | "
           f"{'Enable' if on else 'Disable'}-NetAdapter -Confirm:$false")
    elif IS_MAC:
        run(["networksetup", "-setairportpower", _mac_wifi_dev(), "on" if on else "off"])
    else:
        run(["nmcli", "radio", "wifi", "on" if on else "off"])


def wifi_connect(ssid: str, password: str = ""):
    if IS_WIN:
        run(["netsh", "wlan", "connect", f"name={ssid}"])  # nur bekannte Netze
    elif IS_MAC:
        run(["networksetup", "-setairportnetwork", _mac_wifi_dev(), ssid] + ([password] if password else []))
    else:
        run(["nmcli", "dev", "wifi", "connect", ssid] + (["password", password] if password else []), timeout=40)


def _mac_wifi_dev() -> str:
    try:
        out = run(["networksetup", "-listallhardwareports"])
        lines = out.splitlines()
        for i, l in enumerate(lines):
            if "Wi-Fi" in l or "AirPort" in l:
                return lines[i + 1].split(":", 1)[1].strip()
    except Exception:
        swallowed()
    return "en0"


# ------------------------------------------------------------------ Fenster
def windows() -> list[str]:
    if IS_WIN:
        out = ps("Get-Process | Where-Object {$_.MainWindowTitle} | ForEach-Object { \"$($_.Id)`t$($_.ProcessName)`t$($_.MainWindowTitle)\" }")
        return [l for l in out.splitlines() if l.strip()]
    if IS_MAC:
        out = osa('tell application "System Events" to get name of every process whose background only is false')
        return [x.strip() for x in out.split(",") if x.strip()]
    if has("wmctrl"):
        return run(["wmctrl", "-lx"]).splitlines()
    nope("Fenster auflisten (wmctrl fehlt)")


def window_focus(name: str):
    if IS_WIN:
        n = name.replace("'", "''")
        ps("$p = Get-Process | Where-Object {$_.MainWindowTitle -like '*" + n + "*' -or $_.ProcessName -like '*" + n + "*'} | Select-Object -First 1;"
           "if(-not $p){throw 'Kein Fenster gefunden'};(New-Object -ComObject WScript.Shell).AppActivate($p.Id) | Out-Null")
    elif IS_MAC:
        osa(f'tell application {_q(name)} to activate')
    else:
        run(["wmctrl", "-a", name])


def window_close(name: str):
    if IS_WIN:
        n = name.replace("'", "''")
        ps("Get-Process | Where-Object {$_.MainWindowTitle -like '*" + n + "*'} | ForEach-Object { $_.CloseMainWindow() | Out-Null }")
    elif IS_MAC:
        osa(f'tell application {_q(name)} to quit')
    else:
        run(["wmctrl", "-c", name])


# ------------------------------------------------------------------ Tastatur & Maus (Windows/macOS über pynput)
def _pynput():
    try:
        from pynput import keyboard, mouse
        return keyboard, mouse
    except Exception:
        nope("Tastatur & Maus steuern (Paket „pynput“ fehlt – flexano doctor installiert es)")


_KEYS = {"ctrl": "ctrl", "strg": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "umschalt": "shift", "super": "cmd",
         "win": "cmd", "meta": "cmd", "cmd": "cmd", "enter": "enter", "return": "enter", "esc": "esc", "escape": "esc", "tab": "tab",
         "space": "space", "leertaste": "space", "backspace": "backspace", "delete": "delete", "entf": "delete", "up": "up",
         "down": "down", "left": "left", "right": "right", "home": "home", "end": "end", "pageup": "page_up", "pagedown": "page_down",
         **{f"f{i}": f"f{i}" for i in range(1, 13)}, "volumeup": "media_volume_up", "volumedown": "media_volume_down",
         "mute": "media_volume_mute", "playpause": "media_play_pause", "next": "media_next", "prev": "media_previous"}


def key_combo(combo: str):
    """z. B. „ctrl+c“, „alt+tab“, „enter“."""
    keyboard, _ = _pynput()
    kb = keyboard.Controller()
    keys = []
    for part in combo.replace(" ", "").lower().split("+"):
        name = _KEYS.get(part, part)
        keys.append(getattr(keyboard.Key, name) if hasattr(keyboard.Key, name) else part)
    for k in keys:
        kb.press(k)
    for k in reversed(keys):
        kb.release(k)


def type_text(text: str):
    keyboard, _ = _pynput()
    keyboard.Controller().type(text)


def mouse(action: str, x: int | None = None, y: int | None = None, button: str = "left", amount: int = 3):
    _, m = _pynput()
    c = m.Controller()
    if x is not None and y is not None:
        c.position = (int(x), int(y))
    b = {"left": m.Button.left, "right": m.Button.right, "middle": m.Button.middle}.get(button, m.Button.left)
    if action == "click":
        c.click(b)
    elif action == "double":
        c.click(b, 2)
    elif action == "scroll":
        c.scroll(0, -amount)
    elif action == "scroll_up":
        c.scroll(0, amount)
    return c.position


def screen_size() -> tuple[int, int]:
    try:
        import mss
        with mss.mss() as s:
            m = s.monitors[1]
            return m["width"], m["height"]
    except Exception:
        return (0, 0)


# ------------------------------------------------------------------ Autostart
def autostart_path() -> Path:
    if IS_WIN:
        return Path(os.environ.get("APPDATA", Path.home())) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Flexano.cmd"
    if IS_MAC:
        return Path.home() / "Library" / "LaunchAgents" / "app.flexano.plist"
    return Path.home() / ".config" / "autostart" / "flexano.desktop"


def autostart_on(start_cmd: list[str], icon: str = ""):
    """start_cmd = Befehl, der Flexano leise im Hintergrund startet."""
    p = autostart_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        line = " ".join(f'"{c}"' if " " in c else c for c in start_cmd)
        p.write_text(f"@echo off\r\nset FLEXANO_NO_BROWSER=1\r\nstart \"\" /min {line}\r\n", encoding="utf-8")
    elif IS_MAC:
        args = "".join(f"<string>{_xml(c)}</string>" for c in start_cmd)
        p.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>app.flexano</string>
<key>ProgramArguments</key><array>{args}</array>
<key>EnvironmentVariables</key><dict><key>FLEXANO_NO_BROWSER</key><string>1</string></dict>
<key>RunAtLoad</key><true/>
</dict></plist>
""", encoding="utf-8")
    else:
        line = " ".join(_sh_quote(c) for c in start_cmd)
        p.write_text(f"""[Desktop Entry]
Type=Application
Name=Flexano
Comment=Startet Flexano im Hintergrund nach der Anmeldung
Exec=env FLEXANO_NO_BROWSER=1 {line}
Icon={icon}
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=8
""", encoding="utf-8")


def _xml(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------ Eigene Prozesse finden (für start/stop)
def own_family() -> set[int]:
    """Dieser Prozess, seine Eltern und Kinder. Unter Windows startet die python.exe einer venv einen zweiten
    Python-Prozess mit derselben Befehlszeile – das ist KEIN doppeltes Flexano, sondern wir selbst."""
    out = {os.getpid()}
    try:
        import psutil
        me = psutil.Process()
        out |= {p.pid for p in me.parents()}
        out |= {p.pid for p in me.children(recursive=True)}
    except Exception:
        swallowed()
    return out


def flexano_pids(home: str) -> list[int]:
    """Alle Flexano-Server- und Wächter-Prozesse mit diesem FLEXANO_HOME (ohne uns selbst)."""
    try:
        import psutil
    except Exception:
        return _proc_pids(home) if IS_LINUX else []
    out, fam = [], own_family()
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
            if p.pid in fam or "flexano" not in cmd or "-m" not in cmd:
                continue
            rest = cmd[cmd.index("flexano") + 1:]
            rest = [r for r in rest if not r.startswith("-X")]
            if rest not in ([], ["run"], ["_waechter"]):
                continue
            try:
                env = p.environ()
            except Exception:
                env = None  # macOS erlaubt das oft nicht – dann gilt der Prozess als unserer, wenn die Daten-Kennung passt
            if env is None or env.get("FLEXANO_HOME", "") == home:
                out.append(p.pid)
        except Exception:
            swallowed()
    return out


def _proc_pids(home: str) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            cmd = [c.decode() for c in (d / "cmdline").read_bytes().split(b"\0") if c]
            if len(cmd) >= 3 and "-m" in cmd and "flexano" in cmd and cmd[cmd.index("flexano") + 1:] in ([], ["run"], ["_waechter"]):
                env = dict(e.split(b"=", 1) for e in (d / "environ").read_bytes().split(b"\0") if b"=" in e)
                if env.get(b"FLEXANO_HOME", b"").decode() == home:
                    out.append(int(d.name))
        except Exception:
            swallowed()
    return out


def terminate(pid: int, force: bool = False):
    try:
        import psutil
        p = psutil.Process(pid)
        p.kill() if force else p.terminate()
    except Exception:
        import signal
        try:
            os.kill(pid, signal.SIGTERM if not force or IS_WIN else signal.SIGKILL)
        except Exception:
            swallowed()


def chmod_private(path: Path, directory: bool = False):
    """Nur für den eigenen Benutzer lesbar (unter Windows ist der Benutzerordner das bereits)."""
    if IS_WIN:
        return
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except Exception:
        swallowed()
