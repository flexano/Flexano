"""E-Mail: Lesen, Prüfen, Antworten – mit einem nachgebauten Postfach, ohne Internet."""
from __future__ import annotations

import email
import email.message
import ssl

import pytest

from flexano import assistent, channels, epost
from flexano.config import settings

ECHT = "Authentication-Results: mx.example.org; dkim=pass header.d=firma.example; dmarc=pass header.from=firma.example\n"


def roh(kopf: str, text: str = "Hallo", auth: str = ECHT) -> bytes:
    return (auth + kopf + "\n\n" + text).encode("utf-8")


class Imap:
    """So viel IMAP, wie Flexano benutzt."""
    mails: dict[int, dict] = {}
    geladen: list = []
    kaputt = ""

    def __init__(self, host, port, ssl_context=None, timeout=None):
        assert isinstance(ssl_context, ssl.SSLContext) and timeout
        if Imap.kaputt == "verbindung":
            raise ConnectionRefusedError("Connection refused")
        self.ctx = ssl_context
        Imap.letzte = self

    def login(self, wer, was):
        if Imap.kaputt == "passwort":
            import imaplib
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")

    def select(self, ordner, readonly=False):
        self.nur_lesen = readonly
        return "OK", [b"3"]

    def logout(self):
        self.zu = True

    def uid(self, was, *a):
        if was == "search":
            krit = [x for x in a if x]
            ids = [n for n, m in Imap.mails.items() if not ("UNSEEN" in krit and m.get("gelesen"))]
            if "FROM" in krit:
                wer = krit[krit.index("FROM") + 1].strip('"')
                ids = [n for n in ids if wer in email.message_from_bytes(Imap.mails[n]["roh"]).get("From", "").lower()]
            return "OK", [" ".join(map(str, ids)).encode()]
        if was == "fetch":
            n, teil = int(a[0]), a[1]
            assert "PEEK" in teil  # sonst gilt die Mail schon als gelesen
            daten = Imap.mails[n]["roh"]
            Imap.geladen.append((n, "kopf" if "HEADER" in teil else "ganz"))
            return "OK", [(b"x", daten.split(b"\n\n")[0] + b"\n\n" if "HEADER" in teil else daten), b")"]
        assert was == "store" and not self.nur_lesen
        Imap.mails[int(a[0])]["gelesen"] = True
        return "OK", [b""]


@pytest.fixture(autouse=True)
def postfach(monkeypatch):
    monkeypatch.setattr(epost.imaplib, "IMAP4_SSL", Imap)
    monkeypatch.setattr(settings, "secret", lambda n, *a, **k: "pw" if n == "email_password" else "")
    vorher = settings.get("channels.email")
    settings.set("channels.email", {"enabled": True, "address": "Ich@example.org", "imap_host": "imap.example.org", "imap_port": 993, "smtp_host": "smtp.example.org",
                                    "smtp_port": 465, "allowed": ["Chef@firma.example"], "interval": 60, "require_auth": True})
    Imap.mails, Imap.geladen, Imap.kaputt = {}, [], ""
    epost._STAND.clear()
    epost._PRUEFER.clear()
    yield
    settings.set("channels.email", vorher)


def mails(*liste):
    Imap.mails = {i + 1: {"roh": m} for i, m in enumerate(liste)}


# ------------------------------------------------------------------ Lesen
@pytest.mark.parametrize("text, neu", [
    ("Ja, passt.\n\nAm Mo., 28. Dez. 2026 um 10:00 schrieb Flexano <f@x.de>:\n> alter Text", "Ja, passt."),
    ("Ja, passt.\n\nAm Montag, dem 28. Dezember 2026 um 10:00 Uhr schrieb Flexano\n<f@example.org>:\n\n> alt", "Ja, passt."),
    ("Yes\r\n\r\nOn Mon, Dec 28, 2026 at 10:00 AM Flexano <f@x.de> wrote:\r\n> old", "Yes"),
    ("Gut.\n\n-----Ursprüngliche Nachricht-----\nVon: Flexano", "Gut."),
    ("Gut.\n\nVon: Flexano <f@x.de>\nGesendet: Montag, 28. Dezember 2026 10:00\nAn: Fabi\nBetreff: Re: Test\n\nalt", "Gut."),
    ("Neu\n________________________________\nFrom: A", "Neu"),
    # Nichts davon ist ein Zitat – es darf nicht verschwinden
    ("Am Montag schrieb ich dir schon.\nKannst du das prüfen?", "Am Montag schrieb ich dir schon.\nKannst du das prüfen?"),
    ("Von: Berlin\nNach: Hamburg\nSuch mir bitte einen Zug.", "Von: Berlin\nNach: Hamburg\nSuch mir bitte einen Zug."),
    ("Bitte buchen:\nVon: Berlin\nNach: Hamburg\num 10 Uhr", "Bitte buchen:\nVon: Berlin\nNach: Hamburg\num 10 Uhr"),
    ("1 > 0 stimmt\nAm Ende", "1 > 0 stimmt\nAm Ende"),
])
def test_ohne_zitat(text, neu):
    assert epost.ohne_zitat(text) == neu


def test_text_aus_html_und_kaputten_zeichensaetzen():
    m = email.message_from_bytes(b"Content-Type: text/html; charset=gibtsnicht\n\n<style>p{color:red}</style><p>Gr&uuml;&szlig;e</p><p>Zeile zwei</p><script>x()</script>")
    t = epost.text(m)
    assert "Grüße" in t and "Zeile zwei" in t and "color" not in t and "x()" not in t
    assert epost.text(email.message_from_bytes("Content-Type: text/plain; charset=latin-1\n\nMüller".encode("latin-1"))) == "Müller"
    assert epost.entziffere("=?utf-8?q?Gr=C3=BC=C3=9Fe?=") == "Grüße" and epost.entziffere("=?gibtsnicht?q?a?=") == "a" and epost.entziffere(None) == ""


def test_textfassung_geht_vor_und_anhaenge():
    m = email.message.EmailMessage()
    m.set_content("Der Text")
    m.add_alternative("<p>HTML</p>", subtype="html")
    m.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="Rechnung März.pdf")
    m.add_attachment("a;b\n1;2".encode(), maintype="text", subtype="plain", filename="liste.csv")
    m.add_attachment(b"x" * 100, maintype="image", subtype="png", filename="logo.png", disposition="inline", cid="<l1>")
    fertig = email.message_from_bytes(m.as_bytes())
    assert epost.text(fertig).strip() == "Der Text"
    assert epost.anhaenge(fertig) == [("Rechnung März.pdf", b"%PDF"), ("liste.csv", b"a;b\n1;2")]  # Logo aus der Unterschrift zählt nicht


@pytest.mark.parametrize("kopf, auto", [("Auto-Submitted: auto-replied", True), ("Auto-Submitted: no", False), ("Precedence: bulk", True), ("X-Flexano: 1", True),
                                        ("List-Unsubscribe: <x>", True), ("Subject: Hallo", False)])
def test_automatische_mails(kopf, auto):
    assert epost.von_selbst(email.message_from_string(kopf + "\n\n")) is auto


# ------------------------------------------------------------------ Aufträge
def test_auftrag_nur_von_freigegebenen_mit_echtem_absender():
    mails(roh("From: Chef <chef@firma.example>\nSubject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=\nMessage-ID: <1@x>", "Mach das bitte\n\n> alt"),
          roh("From: chef@firma.example\nSubject: Falsch", auth=""),                                                  # gar nicht geprüft
          roh("From: xchef@firma.example\nSubject: Anderer"),                                                          # nur ähnlich
          roh("From: chef@firma.example\nSubject: Abwesend\nAuto-Submitted: auto-replied"))
    out = epost.auftraege()
    assert [m for m in out if not m.get("pending")] == [{"from": "chef@firma.example", "subject": "Grüße", "text": "Mach das bitte", "id": "<1@x>", "files": []}]
    assert [m["from"] for m in out if m.get("pending")] == ["xchef@firma.example"]  # darf um Freigabe bitten
    assert Imap.mails[1]["gelesen"] and Imap.mails[2]["gelesen"] and Imap.mails[4]["gelesen"] and not Imap.mails[3].get("gelesen")
    assert [n for n, teil in Imap.geladen if teil == "ganz"] == [1]  # vom Rest nur der Kopf
    assert epost.auftraege() == []  # nichts doppelt, niemand fragt zweimal


def test_gefaelschte_pruefzeile_eines_fremden_servers():
    # Der eigene Server schreibt in alle Mails „mx.example.org“. Eine Mail, deren oberste Zeile von woanders stammt, ist verdächtig.
    normal = [roh(f"From: a{i}@firma.example\nSubject: s") for i in range(6)]
    mails(*normal, roh("From: chef@firma.example\nSubject: böse", auth="Authentication-Results: boese.example.com; dmarc=pass header.from=firma.example\n"))
    assert not [m for m in epost.auftraege() if not m.get("pending")]
    settings.set("channels.email.require_auth", False)
    Imap.mails[7].pop("gelesen")
    assert [m["subject"] for m in epost.auftraege() if not m.get("pending")] == ["böse"]  # ausdrücklich ausgeschaltet


def test_kaputte_mail_haelt_andere_nicht_auf(monkeypatch):
    mails(roh("From: chef@firma.example\nSubject: kaputt"), roh("From: chef@firma.example\nSubject: gut"))
    echt = epost.text
    monkeypatch.setattr(epost, "text", lambda m: 1 / 0 if m["Subject"] == "kaputt" else echt(m))
    assert [m["subject"] for m in epost.auftraege() if not m.get("pending")] == ["gut"]


def test_adresse_mit_umlaut_stoert_nicht():
    settings.set("channels.email.allowed", ["jürgen@firma.example", "chef@firma.example"])
    mails(roh("From: chef@firma.example\nSubject: gut"))
    assert [m["subject"] for m in epost.auftraege() if not m.get("pending")] == ["gut"]


# ------------------------------------------------------------------ Verbindung
def test_klare_meldungen():
    Imap.kaputt = "passwort"
    with pytest.raises(RuntimeError, match="App-Passwort"):
        epost.auftraege()
    Imap.kaputt = "verbindung"
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        epost.auftraege()


def test_zertifikat_wird_geprueft():
    assert epost._tls("imap.example.org").verify_mode == ssl.CERT_REQUIRED and epost._tls("imap.example.org").check_hostname
    assert epost._tls("127.0.0.1").verify_mode == ssl.CERT_NONE  # eigener Mail-Dienst auf diesem PC
    settings.set("channels.email.tls_check", False)
    assert epost._tls("imap.example.org").verify_mode == ssl.CERT_NONE


# ------------------------------------------------------------------ Schreiben
class Smtp:
    raus: list = []

    def __init__(self, host, port, **kw):
        self.port = port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def starttls(self, context=None):
        assert context is not None

    def login(self, *a):
        pass

    def send_message(self, m):
        Smtp.raus.append(email.message_from_bytes(m.as_bytes()))


def test_senden(monkeypatch):
    monkeypatch.setattr(epost.smtplib, "SMTP_SSL", Smtp)
    monkeypatch.setattr(epost.smtplib, "SMTP", Smtp)
    Smtp.raus = []
    epost.sende("lisa@example.org\nBcc: x@y.z", "Re: Grüße\nX: y", "**Fertig**\n- eins", "<1@x>", True)
    m = Smtp.raus[0]
    assert m["To"] == "lisa@example.org Bcc: x@y.z" and m["Bcc"] is None and m["X"] is None  # nichts einschmuggeln
    assert epost.entziffere(m["Subject"]) == "Re: Grüße X: y" and m["In-Reply-To"] == "<1@x>" and m["Message-ID"] and epost.von_selbst(m)
    assert "**" not in epost.text(m) and "<b>Fertig</b>" in m.get_payload()[1].get_payload(decode=True).decode()
    settings.set("channels.email.smtp_port", 587)
    epost.sende("lisa@example.org", "Hallo", "Text mit **Sternen** bleibt so")
    assert epost.text(Smtp.raus[1]).strip() == "Text mit **Sternen** bleibt so" and not epost.von_selbst(Smtp.raus[1])


def test_alte_namen_bleiben():
    assert channels.mail_authentic is epost.echt and channels._mail_body is epost.text and channels._strip_quote is epost.ohne_zitat and channels._smtp_send is epost.sende


# ------------------------------------------------------------------ Posteingang des Assistenten
def test_assistent_liest_nur_und_laedt_nur_neues():
    mails(roh("From: Lisa <lisa@firma.example>\nSubject: Essen\nMessage-ID: <a@x>\nReply-To: privat@firma.example", "Morgen?"),
          roh("From: shop@firma.example\nSubject: Rabatt\nMessage-ID: <b@x>\nList-Unsubscribe: <u>"),
          roh("From: chef@firma.example\nSubject: Auftrag\nMessage-ID: <c@x>"),
          roh("From: ich@example.org\nSubject: selbst\nMessage-ID: <d@x>"))
    out = assistent._mail_fetch({"<b@x>"})
    assert out == [{"from": "Lisa <lisa@firma.example>", "subject": "Essen", "text": "Morgen?", "message_id": "<a@x>", "reply_to": "privat@firma.example", "list": False}]
    assert Imap.letzte.nur_lesen and [n for n, teil in Imap.geladen if teil == "ganz"] == [1] and not any(m.get("gelesen") for m in Imap.mails.values())
