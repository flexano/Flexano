"""E-Mail lesen (IMAP) und schreiben (SMTP) – für den Kanal „E-Mail“ und das Postfach des Assistenten.

Geladen wird immer erst der Kopf einer Mail, der Rest nur, wenn sie wirklich gebraucht wird. Verschlüsselte Verbindungen prüfen das Zertifikat
des Servers (Python tut das bei IMAP nicht von selbst), damit niemand unterwegs das Passwort abfangen kann.
"""
from __future__ import annotations

import email
import email.header
import email.message
import email.policy
import email.utils
import imaplib
import mimetypes
import re
import smtplib
import ssl
import time

from . import kanaltext, store
from .config import settings
from .fehler import swallowed
from .i18n import t as _t

GRENZE = 20_000_000  # größere Anhänge bleiben im Postfach
_LOKAL = ("localhost", "127.0.0.1", "::1")


def conf() -> dict:
    return settings.get("channels.email") or {}


def _tls(host: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if host.lower() in _LOKAL or conf().get("tls_check", True) is False:  # z. B. Proton Bridge auf diesem PC: eigenes Zertifikat, aber der Weg verlässt ihn nie
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


def _klar(e: Exception, host: str) -> Exception:
    """Aus den Meldungen der Mail-Bibliotheken einen Satz machen, mit dem man etwas anfangen kann."""
    text = str(e)
    if isinstance(e, ssl.SSLCertVerificationError):
        return RuntimeError(_t("Das Zertifikat des Mailservers {host} ist nicht gültig – stimmt die Adresse? ({fehler})", host=host, fehler=e.verify_message))
    if isinstance(e, (smtplib.SMTPAuthenticationError,)) or re.search(r"AUTHENTICATIONFAILED|authentication failed|invalid credentials|login failed|bad username", text, re.I):
        return RuntimeError(_t("Der Mailserver {host} lehnt das Passwort ab. Bei Gmail, GMX, Web.de, iCloud und anderen braucht es oft ein eigenes App-Passwort.", host=host))
    if isinstance(e, (TimeoutError, ConnectionError, OSError)) and not isinstance(e, ssl.SSLError):
        return RuntimeError(_t("Der Mailserver {host} ist nicht erreichbar ({fehler})", host=host, fehler=text or type(e).__name__))
    return e


# ------------------------------------------------------------------ Lesen
class Postfach:
    """`with Postfach() as p:` – angemeldet im Posteingang. nur_lesen: nichts wird als gelesen markiert."""

    def __init__(self, nur_lesen: bool = False):
        c = conf()
        self.host, self.port, self.nur_lesen = c["imap_host"], int(c.get("imap_port") or 993), nur_lesen
        self.adresse = c["address"].lower()

    def __enter__(self) -> "Postfach":
        try:
            self.m = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=_tls(self.host), timeout=40)
            self.m.login(conf()["address"], settings.secret("email_password"))
            ok, was = self.m.select("INBOX", readonly=self.nur_lesen)
        except Exception as e:
            self._zu()
            raise _klar(e, self.host) from None
        if ok != "OK":
            self._zu()
            raise RuntimeError(f"INBOX: {was}")
        return self

    def __exit__(self, *_):
        self._zu()

    def _zu(self):
        try:
            self.m.logout()
        except Exception:  # Verbindung war gar nicht da oder ist schon weg
            pass

    def suche(self, *was: str) -> list[str]:
        """IDs passender Mails, die neueste zuletzt."""
        ok, d = self.m.uid("search", None, *was)
        return sorted((x.decode() for x in (d[0] or b"").split()), key=int) if ok == "OK" and d else []

    def _hole(self, uid: str, teil: str):
        ok, d = self.m.uid("fetch", uid, f"({teil})")
        roh = next((x[1] for x in d or [] if isinstance(x, tuple)), None)
        return email.message_from_bytes(roh) if ok == "OK" and roh is not None else None

    def kopf(self, uid: str):
        return self._hole(uid, "BODY.PEEK[HEADER]")

    def ganz(self, uid: str):
        return self._hole(uid, "BODY.PEEK[]")

    def gelesen(self, uid: str):
        self.m.uid("store", uid, "+FLAGS", r"(\Seen)")


def entziffere(wert) -> str:
    """Kopfzeile wie „=?utf-8?q?Gr=C3=BC=C3=9Fe?=“ → Text. Kaputte Zeichensätze machen nichts kaputt."""
    try:
        teile = email.header.decode_header(wert if isinstance(wert, email.header.Header) else str(wert or ""))  # Header: rohe Umlaute ohne Kodierung
    except Exception:
        return " ".join(str(wert or "").split())
    out = []
    for roh, satz in teile:
        if isinstance(roh, bytes):
            try:
                roh = roh.decode(satz or "utf-8", "replace")
            except LookupError:
                roh = roh.decode("utf-8", "replace")
        out.append(roh)
    return " ".join("".join(out).split())


def absender(msg) -> tuple[str, str]:
    """→ (Name, Adresse in Kleinbuchstaben)"""
    name, adresse = email.utils.parseaddr(str(msg.get("From", "")))
    return entziffere(name), adresse.lower()


def _teil(part) -> str:
    roh = part.get_payload(decode=True) or b""
    try:
        return roh.decode(part.get_content_charset() or "utf-8", "replace")
    except LookupError:
        return roh.decode("utf-8", "replace")


def _ist_anhang(part) -> bool:
    return "attachment" in str(part.get("Content-Disposition", "")).lower() or bool(part.get_filename())


def text(msg) -> str:
    """Der lesbare Text einer Mail: die Textfassung, sonst die HTML-Fassung in Text umgewandelt."""
    html = ""
    for part in msg.walk():
        if part.is_multipart() or _ist_anhang(part):
            continue
        art = part.get_content_type()
        if art == "text/plain" and (t := _teil(part)).strip():
            return t
        if art == "text/html" and not html:
            html = _teil(part)
    if html:
        from .webtext import html_to_text
        return html_to_text(html)[1]
    return ""


def anhaenge(msg, hoechstens: int = 8) -> list[tuple[str, bytes]]:
    out = []
    for part in msg.walk():
        if part.is_multipart() or not _ist_anhang(part) or len(out) >= hoechstens:
            continue
        roh = part.get_payload(decode=True) or b""
        if part.get("Content-ID") and "attachment" not in str(part.get("Content-Disposition", "")).lower() and len(roh) < 30_000:
            continue  # kleine Logos aus der Unterschrift
        if roh and len(roh) <= GRENZE:
            out.append((entziffere(part.get_filename()) or "anhang", roh))
    return out


_ZITATKOPF = re.compile(r"^(?:Am|On|Le|El|Il) .{5,120}(?:schrieb|wrote|écrit|escribió|scritto)\b.{0,80}:\s*$|^-{2,}\s*(?:Ursprüngliche|Weitergeleitete|Original|Forwarded) (?:Nachricht|Message)\s*-{2,}$|"
                       r"^_{10,}\s*$|^(?:Von|From): .+", re.I)


def ohne_zitat(t: str) -> str:
    """Nur das Neue einer Antwort, ohne den angehängten alten Text."""
    out, zeilen = [], t.replace("\r\n", "\n").split("\n")
    for i, z in enumerate(zeilen):
        zeile = z.strip()
        zusammen = f"{zeile} {zeilen[i + 1].strip()}" if i + 1 < len(zeilen) else zeile  # lange Kopfzeilen sind oft umgebrochen
        if z.startswith(">") or _ZITATKOPF.match(zeile) and (not zeile.lower().startswith(("von:", "from:")) or i and re.search(
                r"^(?:Gesendet|Sent|Datum|Date|An|To|Betreff|Subject): ", "\n".join(zeilen[i + 1:i + 5]), re.M | re.I)):
            break
        if re.match(r"(?:Am|On) ", zeile) and _ZITATKOPF.match(zusammen) and not _ZITATKOPF.match(zeilen[i + 1].strip()):
            break
        out.append(z)
    return "\n".join(out).strip()


def von_selbst(msg) -> bool:
    """Abwesenheitsnotiz, Rundmail oder eine Mail von Flexano selbst? Darauf nie antworten – sonst schreiben sich zwei Automaten endlos."""
    auto = str(msg.get("Auto-Submitted", "no")).split(";")[0].strip().lower()
    return bool(auto not in ("", "no") or msg.get("X-Flexano") or msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("List-Unsubscribe") or msg.get("List-Id")
                or str(msg.get("Precedence", "")).strip().lower() in ("bulk", "junk", "list", "auto_reply"))


# ------------------------------------------------------------------ Ist der Absender echt?
def _pruefzeile(msg) -> str:
    res = msg.get_all("Authentication-Results") or []
    return re.sub(r"\s+", " ", str(res[0])).strip().lower() if res else ""


def pruefer(msg) -> str:
    """Welcher Server hat die oberste Prüfzeile geschrieben? (letzte zwei Teile seines Namens; „-“ = ohne Namen, so macht es Microsoft)"""
    z = _pruefzeile(msg)
    if not z:
        return ""
    kopf = z.split(";")[0].split(" ")[0]
    return "-" if "=" in kopf else ".".join(kopf.rstrip(".").split(".")[-2:])


def echt(msg, sender: str) -> bool:
    """Stammt die Mail wirklich vom Absender? Die „Von“-Zeile kann jeder fälschen – deshalb zählt das Prüfergebnis,
    das DEIN Mailserver oben in die Mail schreibt (Authentication-Results: dmarc=pass bzw. dkim=pass für die Absender-Domain).
    Nur die oberste Prüfzeile zählt: Weiter unten kann ein Angreifer eigene einschmuggeln."""
    if not conf().get("require_auth", True):
        return True
    top = _pruefzeile(msg)
    if not top or "@" not in sender:
        return False
    dom = sender.rsplit("@", 1)[1].lower()

    def same(d: str) -> bool:
        d = d.strip().lstrip("@").lower()
        return bool(d) and (d == dom or dom.endswith("." + d) or d.endswith("." + dom))
    return any(same(m.group(1)) for rx in (r"dmarc=pass[^;]*?header\.from=([\w.\-]+)", r"dkim=pass[^;]*?header\.(?:d|i)=@?([\w.\-]+)") for m in re.finditer(rx, top))


_PRUEFER: dict[str, tuple[float, str | None]] = {}  # Postfach → (wann nachgesehen, wessen Prüfzeilen gelten)
_ANDERE_NAMEN = {"gmail.com": "google.com", "googlemail.com": "google.com", "office365.com": "-", "outlook.com": "-", "me.com": "icloud.com"}


def eigener_pruefer(p: Postfach) -> str:
    """Wessen Prüfzeile gilt? Schreibt dein Mailserver gar keine, könnte ein Fälscher seine eigene obenauf legen. Was dein Server schreibt,
    steht dagegen in fast allen Mails des Postfachs – danach richtet sich Flexano. Bei einem fast leeren Postfach zählt der Name des Servers."""
    alt = _PRUEFER.get(p.adresse)
    if alt and time.time() - alt[0] < 86400:
        return alt[1] or ""
    namen = [pruefer(k) for u in p.suche("ALL")[-12:] if (k := p.kopf(u)) is not None]
    haeufig = max(set(namen), key=namen.count) if namen else ""
    if len(namen) >= 5 and namen.count(haeufig) > len(namen) * .5:
        wer = haeufig
    else:
        eigen = ".".join(p.host.lower().split(".")[-2:])
        wer = _ANDERE_NAMEN.get(eigen, eigen)
    _PRUEFER[p.adresse] = (time.time(), wer)
    return wer


# ------------------------------------------------------------------ Schreiben
def sende(to: str, subject: str, inhalt: str, in_reply_to: str = "", automatisch: bool = False, dateien: list | None = None) -> None:
    """automatisch: Antwort von Flexano selbst – schön formatiert und so gekennzeichnet, dass Abwesenheitsnotizen nicht darauf reagieren.
    Sonst geht der Text genau so hinaus, wie der Nutzer ihn freigegeben hat."""
    c = conf()
    msg = email.message.EmailMessage(policy=email.policy.SMTP)
    msg["From"] = email.utils.formataddr((settings.get("general.name") or "Flexano", c["address"])) if automatisch else c["address"]
    msg["To"], msg["Subject"] = " ".join(to.split()), " ".join((subject or "").split())
    msg["Date"], msg["Message-ID"] = email.utils.formatdate(localtime=True), email.utils.make_msgid(domain=c["address"].rsplit("@", 1)[-1])
    if in_reply_to:
        msg["In-Reply-To"] = msg["References"] = " ".join(in_reply_to.split())
    if automatisch:
        msg["Auto-Submitted"], msg["X-Flexano"] = "auto-replied" if in_reply_to else "auto-generated", "1"
        msg.set_content(kanaltext.schlicht(inhalt)[0])
        msg.add_alternative(f'<div style="font-family:sans-serif;font-size:15px;line-height:1.5">{kanaltext.web(inhalt)}</div>', subtype="html")
    else:
        msg.set_content(inhalt)
    for name, daten in dateien or []:
        art, _, unterart = (mimetypes.guess_type(name)[0] or "application/octet-stream").partition("/")
        msg.add_attachment(daten, maintype=art, subtype=unterart, filename=name)
    host, port = c["smtp_host"], int(c.get("smtp_port") or 465)
    try:
        if port == 465:
            s = smtplib.SMTP_SSL(host, port, context=_tls(host), timeout=40)
        else:
            s = smtplib.SMTP(host, port, timeout=40)
            s.starttls(context=_tls(host))
        with s:
            s.login(c["address"], settings.secret("email_password"))
            s.send_message(msg)
    except Exception as e:
        raise _klar(e, host) from None


# ------------------------------------------------------------------ Aufträge aus dem Posteingang
_STAND: dict[str, dict] = {}  # Postfach → bis zu welcher Mail nach neuen Absendern gesehen · Mails, an denen das Lesen scheiterte


def auftraege() -> list[dict]:
    """Ungelesene Mails von freigegebenen Absendern (werden als gelesen markiert). {"pending": True}: jemand Neues hat geschrieben."""
    erlaubt = {a.strip().lower() for a in conf().get("allowed") or [] if a.strip()}
    out = []
    with Postfach() as p:
        stand = _STAND.setdefault(p.adresse, {"uid": 0, "kaputt": set()})
        for adresse in sorted(erlaubt):
            wonach = ("FROM", '"' + adresse.replace("\\", "").replace('"', "") + '"') if adresse.isascii() else ()  # Umlaute kann diese Suche nicht
            for uid in p.suche("UNSEEN", *wonach)[-10 if wonach else -30:]:
                if uid in stand["kaputt"]:
                    continue
                try:
                    if (m := _auftrag(p, uid, adresse)) is not None:
                        out.append(m)
                except (imaplib.IMAP4.abort, OSError):
                    raise
                except Exception as e:  # eine kaputte Mail darf die anderen nicht aufhalten
                    swallowed()
                    stand["kaputt"].add(uid)
                    store.log(f"E-Mail von {adresse} nicht lesbar: {e}", "warn")
        out += _neue_absender(p, erlaubt, stand)
    return out


def _auftrag(p: Postfach, uid: str, adresse: str) -> dict | None:
    kopf = p.kopf(uid)
    if kopf is None or absender(kopf)[1] != adresse:  # FROM sucht auch Teilworte: „a@b.de“ findet „xa@b.de“
        return None
    if von_selbst(kopf):
        p.gelesen(uid)
        return None
    if not echt(kopf, adresse) or (conf().get("require_auth", True) and pruefer(kopf) != eigener_pruefer(p)):
        p.gelesen(uid)
        store.log(f"E-Mail angeblich von {adresse} ignoriert: Absender nicht bestätigt (DKIM/DMARC) – evtl. gefälscht", "warn")
        return None
    msg = p.ganz(uid)
    p.gelesen(uid)
    return {"from": adresse, "subject": entziffere(msg.get("Subject")), "text": ohne_zitat(text(msg)), "id": str(msg.get("Message-ID", "")), "files": anhaenge(msg)}


def _neue_absender(p: Postfach, erlaubt: set, stand: dict) -> list[dict]:
    """Wer Flexano zum ersten Mal schreibt, soll sich freigeben lassen können. Werbung und Rundmails zählen nicht."""
    uids = [u for u in p.suche("UNSEEN")[-20:] if int(u) > stand["uid"]]
    out = []
    for uid in uids:
        stand["uid"] = max(stand["uid"], int(uid))
        kopf = p.kopf(uid)
        name, adresse = absender(kopf) if kopf is not None else ("", "")
        if adresse and adresse not in erlaubt and adresse != p.adresse and not von_selbst(kopf) and echt(kopf, adresse) and not re.match(r"(?:no-?reply|do-?not-?reply|mailer-daemon|postmaster)\b", adresse):
            out.append({"from": adresse, "name": name, "pending": True})
    return out
