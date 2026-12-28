"""Fernzugriff: das Dashboard vom Handy aus benutzen – im Heimnetz oder über einen sicheren Tunnel von überall."""
from __future__ import annotations
from .fehler import nebenbei, swallowed

import asyncio
import os
import platform
import sys
import re
import secrets
import socket
import time
from pathlib import Path

from .config import DATA, settings
from . import ablage, neustart, osapi, providers, store
from .i18n import t as _t

BIN = DATA / "bin"
STATE = {"proc": None, "url": "", "started": 0, "error": "", "gewollt": False}
GUELTIG = 825  # Tage; mehr erlauben Browser nicht
PAUSEN = (3, 10, 30, 120, 300, 600)  # Sekunden bis zum nächsten Versuch, wenn der Tunnel abreißt
WORDS = ["sonne", "wolke", "baum", "fluss", "berg", "stern", "apfel", "kater", "vogel", "blume", "regen", "wind", "insel", "licht", "garten", "fuchs"]


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def vpn_ip() -> str:
    """IP im privaten Netz (Tailscale nutzt 100.64.0.0/10) – Verbindung Handy↔PC direkt und Ende-zu-Ende verschlüsselt,
    ohne dass Flexano im Internet erreichbar ist."""
    import ipaddress
    try:
        import psutil
        cgnat = ipaddress.ip_network("100.64.0.0/10")
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family == socket.AF_INET:
                    try:
                        if ipaddress.ip_address(a.address) in cgnat:
                            return a.address
                    except ValueError:
                        pass
    except Exception:
        swallowed()
    return ""


def tls_files() -> tuple[str, str]:
    """Eigenes Zertifikat fürs WLAN (https), damit Mikrofon & Kamera auch auf dem Handy gehen.
    Wird bei neuer WLAN-Adresse und kurz vor dem Ablauf automatisch neu erstellt. Der Browser warnt einmal (selbst ausgestellt) – danach geht es."""
    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    d = DATA / "tls"
    d.mkdir(parents=True, exist_ok=True)
    crt, key, mark = d / "flexano.crt", d / "flexano.key", d / "fuer-ip.txt"
    ip, vip = lan_ip(), vpn_ip()
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        if key.exists() and mark.read_text().strip() == f"{ip}|{vip}" and x509.load_pem_x509_certificate(crt.read_bytes()).not_valid_after_utc > now + datetime.timedelta(days=30):
            return str(crt), str(key)
    except (OSError, ValueError):
        pass  # fehlt oder beschädigt → neu
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Flexano {ip}")])
    alt = [x509.DNSName("localhost"), x509.DNSName(socket.gethostname()), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    for a in (ip, vip):
        try:
            if a:
                alt.append(x509.IPAddress(ipaddress.ip_address(a)))
        except ValueError:
            pass
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=GUELTIG))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False).sign(k, hashes.SHA256()))
    ablage.write_bytes(key, k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), private=True)
    ablage.write_bytes(crt, cert.public_bytes(serialization.Encoding.PEM))
    ablage.write_text(mark, f"{ip}|{vip}")
    return str(crt), str(key)


ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # ohne leicht verwechselbare Zeichen (l/1, o/0, i)


def strong_password() -> str:
    """4 Blöcke à 5 Zeichen (≈ 99 Bit) – praktisch nicht zu erraten, aber noch abtippbar."""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4))


def weak_password(pw: str) -> bool:
    if len(pw) < 12:
        return True
    parts = pw.split("-")  # alte automatische Passwörter: 3 Wörter aus 16 + Zahl
    return len(parts) == 4 and all(p in WORDS for p in parts[:3]) and parts[3].isdigit()


def ensure_password() -> str:
    pw = settings.get("server.password") or ""
    if not pw:
        pw = strong_password()
        settings.set("server.password", pw)
    return pw


def qr_svg(text: str) -> str:
    try:
        import segno
        return segno.make(text, error="m").svg_inline(scale=5, dark="#1f2a33", light="#ffffff")
    except Exception:
        return ""


def status() -> dict:
    port = int(settings.get("server.port", 8765))
    lan = settings.get("server.host") == "0.0.0.0"
    url_lan = f"https://{lan_ip()}:{port + 1}" if lan else ""  # sicher (Mikrofon geht); http-Adresse bleibt zusätzlich
    running = _laeuft() and bool(STATE["url"])
    vip = vpn_ip()
    return {"lan": lan, "lan_url": url_lan, "lan_url_http": f"http://{lan_ip()}:{port}" if lan else "", "lan_qr": qr_svg(url_lan) if url_lan else "", "tunnel": running, "tunnel_url": STATE["url"] if running else "",
            "tunnel_qr": qr_svg(STATE["url"]) if running and STATE["url"] else "", "password_set": bool(settings.get("server.password")),
            "cloudflared": _cf().exists(), "error": STATE["error"], "tunnel_wartet": STATE["gewollt"] and not running,
            "vpn_ip": vip, "vpn_url": f"https://{vip}:{port + 1}" if lan and vip else ""}


def adresse() -> tuple[str, bool]:
    """Unter welcher Adresse erreicht ein anderes Gerät Flexano? → (Adresse, nur auf diesem PC?)"""
    port = int(settings.get("server.port", 8765))
    if _laeuft() and STATE["url"]:
        return STATE["url"].rstrip("/"), False
    lan = settings.get("server.host") == "0.0.0.0"
    return f"http://{lan_ip() if lan else '127.0.0.1'}:{port}", not lan


def set_lan(on: bool) -> dict:
    if on:
        ensure_password()
    settings.set("server.host", "0.0.0.0" if on else "127.0.0.1")
    # Neustart, damit die neue Adresse gilt (der Wächter startet sofort neu)
    neustart.bald()
    return {"restarting": True, "password": settings.get("server.password") if on else ""}


def _cf() -> "Path":
    """Pfad zum Tunnel-Programm (unter Windows mit .exe)."""
    return BIN / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")


def expected_sha256(release: dict, name: str) -> str:
    """Prüfsumme der Datei aus dem offiziellen Release (GitHub-„digest“ oder die Liste in den Release-Notizen)."""
    for a in release.get("assets") or []:
        if a.get("name") == name and str(a.get("digest") or "").startswith("sha256:"):
            return a["digest"].split(":", 1)[1].lower()
    m = re.search(re.escape(name) + r"\s*:\s*([0-9a-fA-F]{64})", release.get("body") or "")
    return m.group(1).lower() if m else ""


async def _download_cloudflared() -> None:
    import hashlib
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm"}.get(platform.machine().lower(), "amd64")
    name = {"win32": f"cloudflared-windows-{arch}.exe", "darwin": f"cloudflared-darwin-{arch}.tgz"}.get(sys.platform, f"cloudflared-linux-{arch}")
    BIN.mkdir(parents=True, exist_ok=True)
    rel = (await providers.http().get("https://api.github.com/repos/cloudflare/cloudflared/releases/latest", timeout=30,
                                      headers={"Accept": "application/vnd.github+json"})).json()
    want = expected_sha256(rel, name)
    if not want:
        raise RuntimeError("Prüfsumme für das Tunnel-Programm nicht gefunden – aus Sicherheitsgründen nicht installiert")
    url = next((a["browser_download_url"] for a in rel.get("assets") or [] if a.get("name") == name), "")
    if not url.startswith("https://github.com/cloudflare/cloudflared/releases/download/"):
        raise RuntimeError("Tunnel-Programm nicht im offiziellen Release gefunden")
    r = await providers.http().get(url, timeout=300, follow_redirects=True)
    if r.status_code != 200 or len(r.content) < 1_000_000:
        raise RuntimeError(f"Download fehlgeschlagen ({r.status_code})")
    if hashlib.sha256(r.content).hexdigest() != want:
        raise RuntimeError("Prüfsumme des Tunnel-Programms stimmt nicht – Datei verworfen")
    f = _cf()
    if name.endswith(".tgz"):  # macOS: Archiv mit einer Datei „cloudflared“
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(r.content)) as tf:
            m = next(x for x in tf.getmembers() if x.isfile() and x.name.endswith("cloudflared"))
            ablage.write_bytes(f, tf.extractfile(m).read())
    else:
        ablage.write_bytes(f, r.content)
    if sys.platform != "win32":
        os.chmod(f, 0o755)


_SPERRE = asyncio.Lock()


def _laeuft() -> bool:
    return bool(STATE["proc"] and STATE["proc"].returncode is None)


async def start_tunnel() -> dict:
    """Tunnel einschalten. Reißt er später ab, baut Flexano ihn von selbst wieder auf."""
    STATE["gewollt"] = True
    if await _verbinden():
        settings.set("remote.tunnel_auto", True)  # nach einem Neustart automatisch wieder an
    else:
        STATE["gewollt"] = False
    return status()


async def _verbinden() -> bool:
    """Tunnel-Programm starten und auf die Adresse warten. Klappt es nicht, steht der Grund in STATE["error"]."""
    async with _SPERRE:
        if _laeuft():
            return True
        ensure_password()
        STATE.update(error="", url="")
        p = None
        try:
            if not _cf().exists():
                await _download_cloudflared()
            port = int(settings.get("server.port", 8765))
            p = await asyncio.create_subprocess_exec(str(_cf()), "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}",
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **osapi.hidden())
            STATE.update(proc=p, started=time.time())
            url = await asyncio.wait_for(_adresse_lesen(p), 45)
            if not url:
                raise RuntimeError(_t("Der Tunnel hat keine Adresse bekommen. Ist das Internet da?"))
            STATE["url"] = url
            store.log(f"Fernzugriff: Tunnel aktiv {url}")
            nebenbei(_tunnel_changed())
            nebenbei(_waechter(p))
            return True
        except asyncio.TimeoutError:
            STATE["error"] = _t("Der Tunnel antwortet nicht. Ist das Internet da?")
        except Exception as e:
            STATE["error"] = str(e)[:200]
        await _beenden(p)
        return False


async def _adresse_lesen(p) -> str:
    while line := await p.stdout.readline():
        if m := re.search(rb"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", line):
            return m.group().decode()
    return ""


async def _waechter(p) -> None:
    """Liest mit (sonst bliebe das Programm stehen). Endet es, obwohl der Tunnel an sein soll, wird er neu aufgebaut."""
    try:
        while await p.stdout.readline():
            pass
        await p.wait()
    except Exception:
        swallowed()
    if STATE["gewollt"] and STATE["proc"] is p:
        STATE.update(proc=None, url="")
        store.log("Fernzugriff: Tunnel abgerissen – wird neu aufgebaut", "warn")
        await _aufbauen()


async def _aufbauen() -> None:
    """Mit wachsenden Pausen versuchen, bis der Tunnel steht oder ihn jemand ausschaltet."""
    versuch = 0
    while STATE["gewollt"] and not _laeuft():
        await asyncio.sleep(PAUSEN[min(versuch, len(PAUSEN) - 1)])
        versuch += 1
        if STATE["gewollt"] and await _verbinden():
            return


async def _tunnel_changed():
    """Neue Tunnel-Adresse → Telegram-Menü (Mini-App) aktualisieren."""
    try:
        from . import telegram
        await telegram.register_menu()
    except Exception:
        swallowed()


async def autostart_tunnel():
    """Beim Start: War der Tunnel an, kommt er wieder – auch wenn das WLAN gerade erst hochfährt."""
    if settings.get("remote.tunnel_auto") and _cf().exists():
        STATE["gewollt"] = True
        await _aufbauen()


async def _beenden(p) -> None:
    if p and p.returncode is None:
        p.terminate()
        try:
            await asyncio.wait_for(p.wait(), 5)
        except asyncio.TimeoutError:
            p.kill()
    if STATE["proc"] is p:
        STATE.update(proc=None, url="")


async def stop_tunnel() -> dict:
    """Bewusst ausschalten: bleibt auch nach einem Neustart aus."""
    STATE.update(gewollt=False, error="")
    settings.set("remote.tunnel_auto", False)
    await _beenden(STATE["proc"])
    return status()


def zumachen() -> None:
    """Flexano endet: Tunnel mitnehmen, ohne ihn abzuschalten (beim nächsten Start kommt er wieder)."""
    STATE["gewollt"] = False
    if _laeuft():
        STATE["proc"].terminate()
