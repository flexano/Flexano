"""Flexanos eigener Browser.

Ein getrenntes Browser-Profil (browser-profile im Datenordner), das nur Flexano benutzt. Die KI liest Seiten als
nummerierte Liste von Bedienelementen und klickt/tippt über diese Nummern – auch in eingebetteten Rahmen. Im Dashboard
sieht man den Browser live und kann selbst eingreifen (z. B. zum Einloggen).

Regeln:
• Kaufen, Senden, Löschen & Co. fragt vorher – per Klick wie mit Enter – und zeigt, was ausgefüllt ist. Kaufen fragt immer.
• Flexanos eigenes Dashboard und geschützte Dateien sind tabu; den eigenen Anschluss erreicht dieser Browser gar nicht erst.
• Passwörter kommen nur aus dem Tresor und nur auf die Seite, für die nachgefragt wurde.
• Arbeiten mehrere Aufgaben gleichzeitig, bekommt jede ihren eigenen Tab.
Was auf der Seite selbst läuft, steht in browser_js.py.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, unquote, urlsplit
from weakref import WeakKeyDictionary

from . import ablage, browser_js as js, i18n, schutz, store
from .config import DATA, settings
from .fehler import nebenbei, swallowed
from .i18n import t as _t

PROFILE = DATA / "browser-profile"
CANDIDATES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave-browser", "microsoft-edge", "microsoft-edge-stable"]
# Wo es um Geld geht, wird immer gefragt …
KAUFEN = re.compile(r"kaufen|bestell|bezahl|zahlungspflichtig|\bzahlen\b|checkout|\bbuy\b|\border\b|\bpay\b|spende|donate|abonnieren|subscribe|überweis|transfer|"
                    r"\b(?:jetzt|verbindlich|kostenpflichtig) buchen\b|\bbook now\b", re.I)
# … bei allem, was andere sehen oder was weg ist, je nach Einstellung
HEIKEL = re.compile(r"absenden|senden|\bsend\b|submit|löschen|delete|entfernen|bestätigen|confirm|veröffentlich|publish|posten|\bpost\b", re.I)
HEIKLE_KNOEPFE = re.compile(r"abschicken|verschicken|einreichen|kündig|registrier|konto (?:erstellen|anlegen|eröffnen)|create account|sign ?up|unterschreib|"
                            r"\bbuchen\b|reservier|hochladen|\bupload\b|\bremove\b|\breply\b|\bshare\b", re.I)
_TASTEN = {"enter": "Enter", "return": "Enter", "eingabe": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab", "leertaste": "Space", "space": "Space",
           "entf": "Delete", "delete": "Delete", "rücktaste": "Backspace", "backspace": "Backspace", "pagedown": "PageDown", "bild ab": "PageDown", "pageup": "PageUp",
           "bild auf": "PageUp", "home": "Home", "pos1": "Home", "end": "End", "ende": "End", "strg": "Control", "ctrl": "Control", "control": "Control", "alt": "Alt",
           "shift": "Shift", "umschalt": "Shift", "up": "ArrowUp", "hoch": "ArrowUp", "down": "ArrowDown", "runter": "ArrowDown", "left": "ArrowLeft",
           "links": "ArrowLeft", "right": "ArrowRight", "rechts": "ArrowRight"}
NUR_TRESOR = ("Passwörter nur aus dem Tresor: schreibe {{tresor:NAME}} statt des Passworts (secret_list zeigt die Namen; fehlt es, frag mit secret_request). "
              "Oder der Nutzer tippt es selbst im Dashboard unter „Browser“.")


class Weg(RuntimeError):
    """Das Element mit dieser Nummer gibt es nicht mehr."""


class _B:
    def __init__(self):
        self.pw = self.ctx = self.watcher = None
        self.cur = 0
        self.last_use = 0.0
        self.log: list = []
        self.start = asyncio.Lock()
        self.laedt: set = set()             # laufende Downloads
        self.leeren()

    def leeren(self):
        self.schloss = WeakKeyDictionary()  # Tab → Lock: Auf einem Tab passiert immer nur eine Sache
        self.anfragen = WeakKeyDictionary() # Tab → {Anfrage: seit wann}
        self.wo = WeakKeyDictionary()       # Tab → {Nummer: Rahmen}
        self.neues = WeakKeyDictionary()    # Tab → was seit der letzten Antwort passiert ist
        self.frage = WeakKeyDictionary()    # Tab → letzte Rückfrage der Seite („Wirklich löschen?“)
        self.ok = WeakKeyDictionary()       # Tab → bis wann die nächste Rückfrage mit OK beantwortet werden darf


B = _B()


# ------------------------------------------------------------------ Welcher Browser?
def find_browser() -> str | None:
    p = (settings.get("browser.path") or "").strip()
    if p:
        return shutil.which(p) or (p if Path(p).exists() else None)
    return next((w for c in CANDIDATES if (w := shutil.which(c))), None) or next((str(f) for f in _fixed_paths() if f.exists()), None)


def _fixed_paths() -> list[Path]:
    """Windows/macOS: Browser liegen nicht im PATH."""
    if sys.platform == "darwin":
        return [Path(f"{base}/{app}.app/Contents/MacOS/{app}") for base in ("/Applications", str(Path.home() / "Applications"))
                for app in ("Google Chrome", "Chromium", "Brave Browser", "Microsoft Edge")]
    if sys.platform == "win32":
        roots = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rel = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        return [Path(r) / x for r in roots if r for x in rel]
    return []


# ------------------------------------------------------------------ Starten und Schließen
async def _starten():
    async with B.start:
        if B.ctx:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise RuntimeError(_t("Die Browser-Steuerung ist nicht installiert (Paket „playwright“ fehlt).")) from e
        exe = find_browser()
        if not exe and (settings.get("browser.path") or "").strip():
            raise RuntimeError(_t("Das eingestellte Browser-Programm gibt es nicht: {pfad}", pfad=settings.get("browser.path")))
        PROFILE.mkdir(parents=True, exist_ok=True)
        B.leeren()
        B.pw = await async_playwright().start()
        try:
            B.ctx = await _oeffne_programm(exe)
        except BaseException:
            pw, B.pw = B.pw, None
            await pw.stop()
            raise
        B.ctx.on("page", _neuer_tab)
        B.ctx.on("close", _zu)
        for p in B.ctx.pages:
            _einrichten(p)
        B.cur = 0
        _note("Browser gestartet")
        if not B.watcher or B.watcher.done():
            B.watcher = nebenbei(_aufpassen(), dauernd=True)


async def _oeffne_programm(exe: str | None):
    # Den eigenen Anschluss gibt es für diesen Browser nicht – auch nicht über Umwege wie Rahmen, Weiterleitungen oder Skripte einer Seite
    zu = ", ".join(f"MAP *:{port} ~NOTFOUND" for port in sorted(schutz.own_ports()))
    kw = dict(headless=not settings.get("browser.visible"), viewport={"width": 1280, "height": 800}, locale="en-US" if i18n.current() == "en" else "de-DE",
              accept_downloads=True, args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check", f"--host-resolver-rules={zu}"])
    fehler = None
    for programm in (exe, None) if exe else (None,):  # zur Not das Chromium, das Flexano selbst geladen hat
        for _ in range(2):
            try:
                return await B.pw.chromium.launch_persistent_context(str(PROFILE), **kw, **({"executable_path": programm} if programm else {}))
            except Exception as e:
                fehler = fehler or e
                if not re.search(r"ProcessSingleton|SingletonLock|in use", str(e)) or not await asyncio.to_thread(_reste_beenden):
                    break
    if not exe:
        raise RuntimeError(_t("Kein Browser gefunden. Installiere Chrome/Chromium oder klicke im Dashboard unter „Browser“ auf „Browser einrichten“.")) from fehler
    raise RuntimeError(_t("Der Browser startet nicht: {e}", e=str(fehler).strip().splitlines()[0][:200])) from fehler


def _reste_beenden() -> bool:
    """Von einem Absturz ist noch ein Browser mit genau diesem Profil übrig: beenden, sonst startet kein neuer."""
    import psutil
    ziel, reste = f"--user-data-dir={PROFILE}", []
    for p in psutil.process_iter(["cmdline"]):
        if ziel in (p.info["cmdline"] or []):
            reste.append(p)
    for p in reste:
        try:
            p.terminate()
        except psutil.Error:
            swallowed()
    for p in psutil.wait_procs(reste, timeout=4)[1]:
        try:
            p.kill()
        except psutil.Error:
            swallowed()
    schloss = PROFILE / "SingletonLock"
    da = schloss.is_symlink() or schloss.exists()
    schloss.unlink(missing_ok=True)
    return bool(reste) or da


def _zu(*_):
    """Der Browser ist weg – geschlossen, abgestürzt oder das Fenster wurde zugemacht."""
    if B.ctx:
        B.ctx = None
        B.leeren()
        _note("Browser geschlossen")
        nebenbei(_push(leer=True))
        pw, B.pw = B.pw, None
        if pw:
            nebenbei(pw.stop())


async def close():
    ctx, pw = B.ctx, B.pw
    B.ctx = B.pw = None
    if not ctx:
        return
    B.leeren()
    for ende in (ctx.close, *([pw.stop] if pw else [])):
        try:
            await ende()
        except Exception:
            swallowed()
    _note("Browser geschlossen")
    await _push(leer=True)


async def _aufpassen():
    """Schließt den Browser, wenn ihn eine Weile niemand benutzt."""
    while B.ctx:
        await asyncio.sleep(60)
        minuten = settings.get("browser.idle_minutes", 20) or 0
        if B.ctx and minuten and time.time() - B.last_use > minuten * 60:
            await close()


# ------------------------------------------------------------------ Tabs
def _pages() -> list:
    return [p for p in B.ctx.pages if not p.is_closed()] if B.ctx else []


def page():
    """Der Tab, der im Dashboard zu sehen ist."""
    pages = _pages()
    if not pages:
        return None
    B.cur = max(0, min(B.cur, len(pages) - 1))
    return pages[B.cur]


def seite_von(ctx):
    """In welchem Tab arbeitet diese Aufgabe?"""
    p = getattr(ctx, "_seite", None)
    return p if p is not None and not p.is_closed() else page()


def _andere(ctx) -> list:
    """Tabs, in denen gerade andere Aufgaben arbeiten."""
    from .agent import ACTIVE_RUNS
    return [p for r in ACTIVE_RUNS.values() if r.get("ctx") is not ctx and (p := getattr(r.get("ctx"), "_seite", None)) is not None and not p.is_closed()]


def _nach_vorn(p):
    pages = _pages()
    if p in pages:
        B.cur = pages.index(p)


async def _seite(ctx=None, neu: bool = False):
    await _starten()
    B.last_use = time.time()
    p = None if neu else seite_von(ctx)
    if p is not None and ctx is not None and getattr(ctx, "_seite", None) is not p and p in _andere(ctx):
        p = None  # da arbeitet gerade jemand anders
    if p is None:
        p = await B.ctx.new_page()
        _einrichten(p)
    if ctx is not None:
        ctx._seite = p
    _nach_vorn(p)
    return p


def _einrichten(p):
    if p in B.anfragen:
        return
    offen = B.anfragen[p] = {}
    B.schloss[p] = asyncio.Lock()

    def los(r):
        if r.resource_type in ("document", "xhr", "fetch"):
            offen[r] = time.monotonic()
    p.on("request", los)
    p.on("requestfinished", lambda r: offen.pop(r, None))
    p.on("requestfailed", lambda r: offen.pop(r, None))
    p.on("download", _download)
    p.on("dialog", lambda d: nebenbei(_dialog(p, d)))


def _neuer_tab(p):
    """Die Seite hat selbst einen Tab geöffnet (Link mit neuem Fenster): Die Aufgabe geht dort weiter."""
    _einrichten(p)

    async def zuordnen():
        von = await p.opener()
        if von is None:
            return
        from .agent import ACTIVE_RUNS
        for r in ACTIVE_RUNS.values():
            if getattr(r.get("ctx"), "_seite", None) is von:
                r["ctx"]._seite = p
        if (jetzt := AKTIV.get(von)) is not None:
            jetzt._seite = p
        _melden(p, "Das hat sich in einem neuen Tab geöffnet.")
        _nach_vorn(p)
    nebenbei(zuordnen())


AKTIV: WeakKeyDictionary = WeakKeyDictionary()  # Tab → Aufgabe, die dort gerade etwas tut


def _note(text: str):
    B.log.append({"ts": time.time(), "text": text[:200]})
    B.log = B.log[-60:]


def _melden(p, text: str, hinweis: str = ""):
    """Ins Protokoll – und für die nächste Antwort an die KI vormerken, dort mit Hinweis, wie es weitergeht."""
    B.neues.setdefault(p, []).append(f"{text} {hinweis}".strip())
    _note(text)


# ------------------------------------------------------------------ Downloads und Rückfragen der Seite
def _download(d):
    async def holen():
        ziel = await asyncio.to_thread(ablage.freier_platz, Path(settings.get("tools.workdir")) / "downloads", d.suggested_filename)
        try:
            await d.save_as(ziel)
        except Exception as e:
            ziel.unlink(missing_ok=True)
            return _melden(d.page, f"Der Download von „{d.suggested_filename}“ hat nicht geklappt: {str(e).splitlines()[0][:150]}")
        _melden(d.page, f"Datei geladen: {ziel} ({ziel.stat().st_size / 1024:.0f} KB)")
    t = nebenbei(holen())
    B.laedt.add(t)
    t.add_done_callback(B.laedt.discard)


async def _dialog(p, d):
    """„Wirklich löschen?“ – ohne ausdrückliches OK heißt die Antwort Abbrechen."""
    text = schutz.sichtbar(d.message, 500)
    if d.type == "beforeunload":
        return await d.accept()
    if settings.get("browser.visible") and not B.schloss[p].locked():
        return  # der Nutzer bedient das Fenster gerade selbst und antwortet auch selbst
    if d.type == "alert":
        await d.accept()
        return _melden(p, f"Hinweis der Seite: „{text}“")
    if time.time() < B.ok.pop(p, 0):
        await d.accept(d.default_value) if d.type == "prompt" else await d.accept()
        return _melden(p, f"Die Seite fragte: „{text}“ – mit OK beantwortet.")
    B.frage[p] = text
    await d.dismiss()
    _melden(p, f"Die Seite fragte: „{text}“ – „Abbrechen“ gewählt.", "Soll es wirklich passieren, klick noch einmal mit ok=true (dann wird der Nutzer gefragt).")


# ------------------------------------------------------------------ Was ist erlaubt?
def _datei_aus(teile) -> Path:
    """Welche Datei meint eine file-Adresse? Unter Windows gehören Laufwerk und Rechnername dazu (file:///C:/…, file://C:\\…, file://rechner/ordner)."""
    if sys.platform != "win32":
        return Path(unquote(teile.path)).resolve()
    ort, rest = unquote(teile.netloc), unquote(teile.path).replace("\\", "/")
    if re.match(r"[A-Za-z][:|]", ort):
        rest = ort.replace("\\", "/") + rest
    elif ort and ort.lower() != "localhost":
        rest = f"//{ort}{rest}"
    rest = re.sub(r"^/*([A-Za-z])[:|]", r"\1:", rest)
    return Path(rest).resolve()


def _gesperrt(url: str) -> str:
    """Warum die KI diese Seite nicht benutzen darf ("" = sie darf)."""
    if url in ("", "about:blank", "about:srcdoc") or url.startswith("chrome-error:"):
        return ""
    teile = urlsplit(url)
    if teile.scheme == "file":
        p = _datei_aus(teile)
        if p == DATA.resolve() or schutz.private_path(p):
            return "Diese Datei ist geschützt."
        from .tools import access_check
        nein, grund = access_check("show", {"path": str(p)})
        return nein or grund
    if teile.scheme not in ("http", "https"):
        return "Solche Adressen öffne ich nicht – nur Webseiten."
    return "Das ist Flexano selbst. Einstellungen und Rückfragen dort gehören dem Nutzer." if schutz.own_address(url) else ""


async def _tabu(url: str) -> str:
    return await asyncio.to_thread(_gesperrt, url)


def _host(rahmen) -> str:
    while rahmen is not None and not (h := urlsplit(rahmen.url).hostname):  # eingebetteter Text ohne eigene Adresse gehört zur Seite darüber
        rahmen = rahmen.parent_frame
    return (h or "").lower() if rahmen is not None else ""


async def _fragen(p, ctx, frage: str, kaufen: bool) -> bool:
    """Den Nutzer fragen. Solange er überlegt, kann er sich die Seite im Dashboard selbst ansehen."""
    from . import vault
    schloss = B.schloss.get(p)
    if schloss is not None:
        schloss.release()
    try:
        return await ctx.approve("browser", vault.scrub(frage), {"seite": urlsplit(p.url).hostname or "", "kaufen": kaufen})
    finally:
        if schloss is not None:
            await schloss.acquire()


async def _darf(p, el, ctx, ok: bool = False, was: str = "") -> str:
    """Kaufen, Senden, Löschen & Co.: vorher fragen → "" (los) oder warum nicht."""
    i = await el.evaluate(js.VERRAT)
    kaufen = bool(KAUFEN.search(i["alles"])) or (i["zahlung"] and not i["link"])
    if not (kaufen or ok or was or HEIKEL.search(i["alles"]) or (not i["link"] and HEIKLE_KNOEPFE.search(i["alles"]))):
        return ""
    if not settings.get("browser.confirm_words", True):
        return ""
    mode = settings.get("tools.approval", "ask")
    if mode == "deny":
        return "Abgelehnt: solche Klicks sind in den Einstellungen verboten."
    immer = settings.get("tools.always_tools") or []
    if not kaufen and (mode != "ask" or "browser" in immer or f"browser:{urlsplit(p.url).hostname or ''}" in immer):
        return ""
    if not getattr(ctx, "approve", None):
        return "Dafür ist eine Erlaubnis nötig, hier kann aber niemand gefragt werden."
    knopf = schutz.sichtbar(i["name"] or i["alles"], 200)
    zeilen = [_t("Im Browser eine Nachricht abschicken") if was else _t("Im Browser auf „{knopf}“ klicken", knopf=knopf), _t("Seite: {seite}", seite=schutz.sichtbar(p.url, 500))]
    if ok and B.frage.get(p):
        zeilen.append(_t("Die Seite fragt dann nach: „{frage}“ – das bestätige ich mit OK.", frage=B.frage[p]))
    if i["felder"] and not i["link"]:
        zeilen += ["", _t("Ausgefüllt:"), *(schutz.sichtbar(f"{k}: {v}") for k, v in i["felder"])]
    adresse = p.url
    if not await _fragen(p, ctx, "\n".join(zeilen), kaufen):
        return "Der Nutzer hat diesen Klick NICHT erlaubt."
    try:
        jetzt = await asyncio.wait_for(el.evaluate(js.VERRAT), 3)
    except Exception:
        jetzt = {}
    if p.url != adresse or jetzt.get("alles") != i["alles"] or jetzt.get("felder") != i["felder"]:
        return "Die Seite hat sich verändert, während der Nutzer überlegt hat. Sieh sie dir neu an (snapshot) und frag noch einmal."
    return ""


async def _vor_taste(p, el, ctx) -> str:
    """Enter und Leertaste lösen Knöpfe aus und schicken Formulare oder Nachrichten ab – dann gilt dasselbe wie beim Klick."""
    h = await el.evaluate_handle(js.ENTER)
    art = await h.evaluate("x => x.art")
    if art not in ("knopf", "nachricht"):
        return ""
    ziel = (await h.get_property("knopf")).as_element()
    return await _darf(p, ziel, ctx, was="nachricht" if art == "nachricht" else "") if ziel else ""


# ------------------------------------------------------------------ Seite lesen
async def _ruhig(p, hoechstens: float = 6.0):
    """Warten, bis die Seite fertig reagiert hat: keine frischen Anfragen mehr offen, und nichts bewegt sich."""
    ende = time.monotonic() + hoechstens
    await asyncio.sleep(0.15)  # ein Klick löst seine Anfrage nicht sofort aus
    while time.monotonic() < ende and not p.is_closed():
        if any(time.monotonic() - t < 4 for t in list(B.anfragen.get(p, {}).values())):  # was länger offen bleibt, ist eine Dauerverbindung
            await asyncio.sleep(0.1)
            continue
        try:
            await p.wait_for_load_state("domcontentloaded", timeout=5000)
            await asyncio.wait_for(p.evaluate(js.RUHE), 3)
        except Exception:
            await asyncio.sleep(0.15)  # mitten im Seitenwechsel
            continue
        if not any(time.monotonic() - t < 4 for t in list(B.anfragen.get(p, {}).values())):
            return


async def _cookies_weg(p) -> str:
    """Cookie-Hinweis ablehnen, wo es einen Knopf dafür gibt."""
    if not settings.get("browser.cookies_ablehnen", True):
        return ""
    for _ in range(4):
        kommt = False
        for f in p.frames[:15]:
            try:
                r = await asyncio.wait_for(f.evaluate(js.COOKIES), 3)
            except Exception:
                continue
            if r and r != "kommt":
                _melden(p, f"Cookie-Hinweis abgelehnt („{r}“).")
                await _ruhig(p, 3)
                return r
            kommt = kommt or r == "kommt"
        if not kommt:
            return ""
        await asyncio.sleep(0.4)
    return ""


async def _rahmen(p, ziele: bool = False) -> list[tuple]:
    """Alle sichtbaren Rahmen der Seite lesen und die Elemente durchnummerieren → [(Rahmen, Inhalt)]"""
    wo, start, aus = {}, 0, []
    for f in p.frames[:30]:
        haupt = f == p.main_frame
        try:
            if not haupt:
                kasten = await asyncio.wait_for((await f.frame_element()).bounding_box(), 2)
                if not kasten or kasten["width"] < 60 or kasten["height"] < 25 or f.url.startswith("chrome-error:") or (f.url.startswith(("http", "file")) and await _tabu(f.url)):
                    continue
            d = await asyncio.wait_for(f.evaluate(js.SEITE, {"start": start, "ziele": ziele, "zeichen": 2500 if haupt else 800}), 8)
        except Exception as e:
            if haupt:
                aus.append((f, {"n": start, "fenster": None, "vorn": [], "hier": [f"(Die Seite ist noch nicht bereit: {str(e).splitlines()[0][:120]})"], "fern": [], "text": "", "stand": None}))
            continue
        wo.update({n: f for n in range(start + 1, d["n"] + 1)})
        start = d["n"]
        aus.append((f, d))
        if start > 700:
            break
    B.wo[p] = wo
    return aus


def _kuerzen(zeilen: list, hoechstens: int) -> list:
    return zeilen if len(zeilen) <= hoechstens else zeilen[:hoechstens] + [f"… und {len(zeilen) - hoechstens} weitere – mit find (text) gezielt suchen"]


async def snapshot(p, suche: str = "") -> str:
    """Die Seite als Text für die KI: was es zu bedienen gibt und was dasteht. Mit suche: nur, was dazu passt."""
    from .features import untrusted
    if grund := await _tabu(p.url):  # auch über einen Link oder eine Weiterleitung dorthin
        await _gehe(p, "about:blank")
        return grund
    gelesen = await _rahmen(p, bool(suche))
    haupt = gelesen[0][1]
    zeilen, fern = [], []
    for f, d in gelesen:
        block = list(d["hier"])
        if d["fenster"] is not None:
            block = [f"— Fenster im Vordergrund: „{d['fenster']}“ —" if d["fenster"] else "— Fenster im Vordergrund —", *d["vorn"], *(["— dahinter —", *block] if block else [])]
        if f is not gelesen[0][0] and block:
            block = [f"— eingebettet von {_host(f) or 'dieser Seite'} —", *block]
        zeilen += block
        fern += d["fern"]
    text = haupt["text"]
    if len(text) < 300:  # die Seite steckt in einem Rahmen
        text = "\n\n".join([text, *(d["text"] for _, d in gelesen[1:] if d["text"])]).strip()
    if suche:
        woerter = suche.lower().split()
        zeilen = _kuerzen([z for z in zeilen + fern if all(w in z.lower() for w in woerter)], 60)
        stellen = _stellen(await _ganzer_text(p), suche)
        inhalt = f"Suche nach „{suche}“\n\nBedienelemente:\n" + ("\n".join(zeilen) or "(keins passt)") + "\n\nIm Text:\n" + ("\n".join(stellen) or "(kommt nicht vor)")
    else:
        zeilen = _kuerzen(zeilen, 130)
        if fern:
            zeilen += ["— weiter oben oder unten auf der Seite (direkt anklickbar) —", *_kuerzen(fern, 60)]
        inhalt = "Bedienelemente (Nummer für click/type/fill benutzen):\n" + ("\n".join(zeilen) or "(keine)") + "\n\nSeitentext" + \
                 (f" (zu sehen: {haupt['stand'][0]}–{haupt['stand'][1]} % der Seite)" if haupt["stand"] else "") + ":\n" + (text or "(leer)")
    try:
        titel = await p.title()
    except Exception:
        titel = ""
    tabs = _pages()
    kopf = [f"🌐 {p.url}"] + [f"ℹ️ {x}" for x in B.neues.pop(p, [])]
    if len(tabs) > 1 and p in tabs:
        kopf.append(f"Tab {tabs.index(p) + 1} von {len(tabs)}")
    return "\n".join(kopf) + "\n\n" + untrusted(f"Titel: {titel}\n\n{inhalt}", "Webseite")


async def _ganzer_text(p) -> str:
    teile = []
    for f in p.frames[:15]:
        try:
            if f == p.main_frame or not (f.url.startswith(("http", "file")) and await _tabu(f.url)):
                teile.append(await asyncio.wait_for(f.evaluate(js.TEXT), 5))
        except Exception:
            continue
    return "\n\n".join(t for t in teile if t)


def _stellen(text: str, suche: str, rand: int = 150, hoechstens: int = 5) -> list[str]:
    aus, bis = [], -1
    for m in re.finditer(re.escape(suche.strip()), text, re.I):
        if m.start() < bis:
            continue
        a, bis = max(0, m.start() - rand), m.end() + rand
        aus.append("- … " + re.sub(r"\s+", " ", text[a:bis]).strip() + " …")
        if len(aus) == hoechstens:
            break
    return aus


async def _antwort(ctx, warten: bool = True) -> str:
    """Abwarten, was die Aktion ausgelöst hat, und die Seite neu lesen."""
    p = ctx._seite
    if warten:
        await _ruhig(p)
    if B.laedt:
        _, offen = await asyncio.wait(set(B.laedt), timeout=20)
        if offen:
            _melden(p, "Ein Download läuft noch – mit wait (seconds) abwarten.")
    if ctx._seite.is_closed():
        ctx._seite = await _seite(None)
    return await snapshot(ctx._seite)


# ------------------------------------------------------------------ Aktionen der KI
AKTIONEN: dict = {}
OHNE_PRUEFUNG = {"open", "navigate", "goto", "tabs", "tab", "close_tab", "back"}  # dürfen auch von einer gesperrten Seite weg


def aktion(*namen):
    def deco(fn):
        for n in namen:
            AKTIONEN[n] = fn
        return fn
    return deco


async def act(a: dict, ctx=None) -> str:
    """Eine Browser-Aktion ausführen (von der KI)."""
    ctx = ctx if ctx is not None else SimpleNamespace(approve=None)
    name = str(a.get("action") or ("open" if a.get("url") else "snapshot")).strip().lower()
    if name == "close":
        return await _schliessen(ctx)
    fn = AKTIONEN.get(name)
    if not fn:
        return f"Die Aktion „{name}“ gibt es nicht. Möglich: {', '.join(AKTIONEN)}, close."
    p = await _seite(ctx, neu=bool(a.get("new_tab")) and name in ("open", "navigate", "goto") and bool(_pages()) and page().url != "about:blank")
    async with B.schloss[p]:
        AKTIV[p] = ctx
        try:
            if name not in OHNE_PRUEFUNG and (grund := await _tabu(p.url)):
                return grund
            return await fn(p, a, ctx)
        except Weg as e:
            return f"{e}\n\n" + await _antwort(ctx)
        finally:
            AKTIV.pop(p, None)
            B.ok.pop(p, None)
            nebenbei(_push())


async def _schliessen(ctx) -> str:
    if (p := getattr(ctx, "_seite", None)) is not None and _andere(ctx):
        await p.close()
        return "Tab geschlossen (im Browser arbeitet noch eine andere Aufgabe)."
    await close()
    return "Browser geschlossen."


async def _el(p, ref):
    """Element [N] → (Element, Rahmen)"""
    try:
        n = int(str(ref).strip(" []"))
    except ValueError:
        raise Weg(f"„{ref}“ ist keine Elementnummer.") from None
    f = B.wo.get(p, {}).get(n)
    if f is not None and not f.is_detached():
        el = f.locator(f'[data-fp="{n}"]')
        if await el.count():
            return el.first, f
    raise Weg(f"Element [{n}] gibt es nicht (mehr). So sieht die Seite jetzt aus – nimm die neue Nummer:")


_NETZ = {"ERR_NAME_NOT_RESOLVED": "Diese Adresse gibt es nicht (oder das Internet ist weg).", "ERR_INTERNET_DISCONNECTED": "Es gibt gerade keine Internetverbindung.",
         "ERR_CONNECTION_REFUSED": "Dort antwortet niemand (Verbindung abgelehnt).", "ERR_CONNECTION_TIMED_OUT": "Dort antwortet niemand (Zeitüberschreitung).",
         "ERR_CERT": "Das Sicherheitszertifikat der Seite ist ungültig – deshalb öffne ich sie nicht.", "ERR_TOO_MANY_REDIRECTS": "Die Seite leitet endlos im Kreis weiter.",
         "ERR_CONNECTION_RESET": "Die Verbindung wurde unterbrochen.", "ERR_FILE_NOT_FOUND": "Diese Datei gibt es nicht."}


async def _gehe(p, url: str) -> str:
    """Adresse laden → "" oder warum nicht."""
    for versuch in (0, 1):
        try:
            r = await p.goto(url, timeout=30000, wait_until="domcontentloaded")
            if r and r.status >= 400:
                _melden(p, f"Die Seite antwortet mit Fehler {r.status}.")
            return ""
        except Exception as e:
            t = str(e)
            if "interrupted by another navigation" in t and not versuch:
                await asyncio.sleep(0.4)
                continue
            if "Download is starting" in t:  # PDF, ZIP …: kommt als Datei
                await asyncio.sleep(0.2)
                return ""
            if "Timeout" in t:
                _melden(p, "Die Seite lädt sehr langsam – das ist der Stand bisher.")
                return ""
            await asyncio.sleep(0.3)  # Chrome lädt jetzt noch seine Fehlerseite – die käme dem nächsten Aufruf in die Quere
            return next((text for k, text in _NETZ.items() if k in t), t.splitlines()[0].replace("Page.goto: ", "")[:200])
    return ""


@aktion("open", "navigate", "goto")
async def _oeffnen(p, a, ctx):
    url = str(a.get("url") or a.get("text") or "").strip()
    if not url:
        return "url fehlt."
    offen = not re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", url, re.I)  # ohne „https://“ angegeben („localhost:3000“ ist ein Rechner, keine Art von Adresse)
    if offen:
        url = ("http://" if re.match(r"(?:localhost|127\.|\[::1\]|192\.168\.|10\.)", url) else "https://") + url
    if grund := await _tabu(url):
        return grund
    _note(f"öffnet {url}")
    fehler = await _gehe(p, url)
    if fehler and offen and url.startswith("https://"):  # Router, Drucker & Co. können oft nur http
        if not await _gehe(p, "http://" + url[8:]):
            fehler = ""
    if fehler:
        return f"Konnte {url} nicht öffnen: {fehler}"
    await _ruhig(p)
    await _cookies_weg(p)
    return await _antwort(ctx, warten=False)


@aktion("snapshot")
async def _ansehen(p, a, ctx):
    return await snapshot(p)


@aktion("find")
async def _finden(p, a, ctx):
    suche = str(a.get("text") or a.get("query") or "").strip()
    return await snapshot(p, suche) if suche else "text fehlt: Wonach soll ich suchen?"


@aktion("text")
async def _lesen(p, a, ctx):
    from .features import untrusted
    t, n = await _ganzer_text(p), int(a.get("max_chars") or 15000)
    return f"🌐 {p.url}\n" + untrusted(t[:n] + (f"\n… (gekürzt, insgesamt {len(t)} Zeichen – mit find gezielt suchen)" if len(t) > n else ""), "Webseite")


@aktion("click")
async def _klicken(p, a, ctx):
    el, _f = await _el(p, a.get("ref"))
    ok = str(a.get("ok") or "").lower() in ("true", "1", "ja")
    if nein := await _darf(p, el, ctx, ok=ok):
        return nein
    _note(f"klickt [{a.get('ref')}] {(await el.evaluate(js.VERRAT))['name'][:60]}")
    if (await el.evaluate(js.FELDART))["art"] == "file":
        return "Das ist eine Datei-Auswahl – dafür gibt es upload (ref, path)."
    if ok:
        B.ok[p] = time.time() + 10
    if not await el.is_visible():  # versteckte Kästchen: das Schild daneben anklicken
        await el.evaluate("e => ((e.labels && e.labels[0]) || e).click()")
        return await _antwort(ctx)
    for versuch in (0, 1):
        try:
            await el.click(timeout=3500 if versuch else 2500)
            break
        except Exception as e:
            t = str(e)
            if "intercepts pointer events" in t:
                if not versuch:  # ein Cookie-Hinweis, oder es verschwindet gleich von selbst
                    await _cookies_weg(p)
                    continue
                m = re.search(r"<(.{3,160}?)>.{0,80}intercepts pointer events", t, re.S)
                _melden(p, "Der Klick kam nicht durch, etwas liegt davor" + (f": <{m.group(1)}>" if m else "") + ". Schließ das zuerst.")
                break
            if "Timeout" in t:
                _melden(p, "Das Element ließ sich nicht anklicken (gesperrt oder in Bewegung).")
                break
            raise
    return await _antwort(ctx)


async def _setzen(el, f, wert, a) -> str:
    """Ein Feld ausfüllen → "" oder was nicht ging."""
    i = await el.evaluate(js.FELDART)
    text = "" if wert is None else str(wert)
    if a.get("_from_vault") and _host(f) != (a.get("_vault_host") or ""):
        return f"Das Feld gehört zu {_host(f) or 'einer anderen Seite'}, nicht zu {a.get('_vault_host') or 'dieser Seite'} – dort trage ich kein Geheimnis ein."
    if i["zu"]:
        return "Das Feld ist gesperrt."
    if i["art"] == "password" and not a.get("_from_vault"):
        return NUR_TRESOR
    if i["art"] == "file":
        return "Das ist eine Datei-Auswahl – dafür gibt es upload (ref, path)."
    if i["tag"] == "SELECT":
        for wie in ({"label": text}, {"value": text}, {"label": next((o for o in i["optionen"] if text.lower() in o.lower()), text)}):
            try:
                await el.select_option(**wie, timeout=1500)
                return ""
            except Exception:
                continue
        return f"„{text}“ steht nicht zur Auswahl. Möglich: {', '.join(i['optionen'])}"
    if i["art"] in ("checkbox", "radio"):
        an = text.strip().lower() not in ("", "false", "0", "nein", "no", "off", "aus")
        if await el.is_checked() != an:
            await el.evaluate("e => ((e.labels && e.labels[0]) || e).click()")
        return "" if await el.is_checked() == an else "Das Kästchen ließ sich nicht umschalten."
    try:
        await el.fill(text, timeout=5000)
    except Exception as e:
        if i["art"] in ("date", "time", "datetime-local", "month", "week", "number", "color"):
            return f"„{text}“ passt nicht in dieses Feld ({i['art']}; Datum als JJJJ-MM-TT, Uhrzeit als HH:MM)."
        try:
            await el.click(timeout=3000)
            await el.press_sequentially(text, delay=15)
        except Exception:
            return f"Das Feld nimmt nichts an: {str(e).splitlines()[0][:120]}"
    return ""


async def _danach(p, el, a, ctx) -> str:
    """Nach dem Ausfüllen: Enter drücken, wenn gewünscht."""
    if str(a.get("enter") or "").lower() not in ("true", "1", "ja"):
        return ""
    if nein := await _vor_taste(p, el, ctx):
        return nein + " Der Text steht im Feld, abgeschickt ist nichts."
    await el.press("Enter")
    return ""


@aktion("type")
async def _tippen(p, a, ctx):
    el, f = await _el(p, a.get("ref"))
    _note(f"tippt in [{a.get('ref')}]" + (" (Geheimnis aus dem Tresor)" if a.get("_from_vault") else ""))
    return await _setzen(el, f, a.get("text"), a) or await _danach(p, el, a, ctx) or await _antwort(ctx)


@aktion("fill")
async def _ausfuellen(p, a, ctx):
    felder = a.get("fields")
    if isinstance(felder, str):
        try:
            felder = json.loads(felder)
        except ValueError:
            felder = None
    if not isinstance(felder, dict) or not felder:
        return "fields fehlt: {\"Nummer\": \"Inhalt\", …}, z. B. {\"3\": \"Max\", \"4\": \"Muster\"}"
    _note(f"füllt {len(felder)} Felder aus" + (" (mit Geheimnis aus dem Tresor)" if a.get("_from_vault") else ""))
    el, gut = None, 0
    for ref, wert in felder.items():
        el, f = await _el(p, ref)
        if fehler := await _setzen(el, f, wert, a):
            _melden(p, f"Feld [{ref}]: {fehler}")
        else:
            gut += 1
    if gut == len(felder) and (nein := await _danach(p, el, a, ctx)):
        return nein
    return await _antwort(ctx)


@aktion("select")
async def _waehlen(p, a, ctx):
    el, f = await _el(p, a.get("ref"))
    if (await el.evaluate(js.FELDART))["tag"] != "SELECT":
        return "Das ist kein einfaches Auswahlfeld. Öffne es mit click, dann stehen die Möglichkeiten in der Liste."
    return await _setzen(el, f, a.get("text") if a.get("text") is not None else a.get("value"), a) or await _antwort(ctx)


@aktion("press")
async def _druecken(p, a, ctx):
    roh = str(a.get("key") or a.get("text") or "Enter").strip()
    taste = "+".join(_TASTEN.get(t.strip().lower(), t.strip() if len(t.strip()) > 1 else t.strip().lower()) for t in (roh.split("+") if len(roh) > 1 else [roh]))
    if taste.split("+")[-1] in ("Enter", "NumpadEnter", "Space"):
        el = await _fokus(p)
        if el is not None and (nein := await _vor_taste(p, el, ctx)):
            return nein
    try:
        await p.keyboard.press(taste)
    except Exception as e:
        if "Unknown key" in str(e):
            return f"Die Taste „{roh}“ kenne ich nicht. Beispiele: Enter, Escape, Tab, PageDown, ArrowDown, Control+A."
        raise
    return await _antwort(ctx)


async def _fokus(p):
    """Element mit dem Tastatur-Fokus – auch in einem eingebetteten Rahmen."""
    f = p.main_frame
    for _ in range(5):
        el = (await f.evaluate_handle(js.FOKUS)).as_element()
        innen = await el.content_frame() if el is not None else None
        if innen is None:
            return el
        f = innen
    return None


@aktion("scroll")
async def _scrollen(p, a, ctx):
    wohin = str(a.get("direction") or "down").lower()
    dy = {"up": -650, "hoch": -650, "top": -10**7, "bottom": 10**7}.get(wohin, 650)
    if not await p.evaluate(js.ROLLEN, dy):
        _melden(p, "Weiter geht es in diese Richtung nicht.")
    return await _antwort(ctx)


@aktion("back", "forward", "reload")
async def _verlauf(p, a, ctx):
    fn = {"back": p.go_back, "forward": p.go_forward}.get(str(a.get("action")).lower(), p.reload)
    try:
        if await fn(timeout=15000, wait_until="domcontentloaded") is None and fn != p.reload:
            _melden(p, "In diese Richtung gibt es keine weitere Seite.")
    except Exception:
        swallowed()
    return await _antwort(ctx)


@aktion("hover")
async def _zeigen(p, a, ctx):
    el, _f = await _el(p, a.get("ref"))
    await el.hover(timeout=5000)
    return await _antwort(ctx)


@aktion("wait")
async def _warten(p, a, ctx):
    try:
        sekunden = max(0.0, min(60.0, float(a.get("seconds") or 0)))
    except (TypeError, ValueError):
        sekunden = 0
    if text := str(a.get("text") or "").strip():
        try:
            await p.get_by_text(text).first.wait_for(timeout=(sekunden or 20) * 1000)
        except Exception:
            _melden(p, f"„{text}“ ist nicht erschienen.")
    else:
        await asyncio.sleep(sekunden or 2)
    return await _antwort(ctx)


@aktion("look")
async def _betrachten(p, a, ctx):
    from .features import describe_images, untrusted
    bild = await p.screenshot(type="jpeg", quality=80, full_page=bool(a.get("full_page")), timeout=15000)
    text = await describe_images([{"data": base64.b64encode(bild).decode(), "mime": "image/jpeg"}], str(a.get("text") or ""))
    return f"🌐 {p.url}\nSo sieht die Seite aus:\n" + untrusted(text, "Webseite")


@aktion("screenshot")
async def _fotografieren(p, a, ctx):
    from . import viewer
    f = await asyncio.to_thread(ablage.freier_platz, Path(settings.get("tools.workdir")) / "browser", f"{_dateiname(p)}.png")
    await p.screenshot(path=str(f), full_page=bool(a.get("full_page")), timeout=20000)
    await viewer.show({"path": str(f), "title": f"Browser: {(await p.title())[:60]}"}, ctx)
    return f"Bildschirmfoto gespeichert und dem Nutzer gezeigt: {f}"


@aktion("pdf")
async def _als_pdf(p, a, ctx):
    from . import viewer
    f = await asyncio.to_thread(ablage.freier_platz, Path(settings.get("tools.workdir")) / "browser", f"{_dateiname(p)}.pdf")
    try:
        await p.pdf(path=str(f), print_background=True, format="A4")
    except Exception as e:
        f.unlink(missing_ok=True)
        return f"Als PDF speichern ging nicht (geht nur, wenn das Browser-Fenster unsichtbar ist): {str(e).splitlines()[0][:150]}"
    await viewer.show({"path": str(f), "title": (await p.title())[:60] or f.name}, ctx)
    return f"Seite als PDF gespeichert und dem Nutzer gezeigt: {f}"


def _dateiname(p) -> str:
    return re.sub(r"[^\w.-]+", "-", (urlsplit(p.url).hostname or "seite").removeprefix("www.")) + time.strftime("-%Y%m%d-%H%M%S")


@aktion("upload")
async def _hochladen(p, a, ctx):
    from .tools import _path, access_check
    el, f = await _el(p, a.get("ref"))
    dateien = []
    for x in a["path"] if isinstance(a.get("path"), list) else [a.get("path")]:
        if not x:
            return "path fehlt: Welche Datei soll ich hochladen?"
        d = _path(str(x))
        nein, grund = access_check("show", {"path": str(d)})
        if nein or grund:
            return nein or grund
        if not d.is_file():
            return f"Datei nicht gefunden: {d}"
        dateien.append(d)
    if settings.get("tools.approval", "ask") == "deny":
        return "Abgelehnt: Hochladen ist in den Einstellungen verboten."
    if settings.get("tools.approval", "ask") == "ask":
        liste = "\n".join(f"{d} ({d.stat().st_size / 1024:.0f} KB)" for d in dateien)
        if not getattr(ctx, "approve", None) or not await _fragen(p, ctx, _t("Datei auf eine Webseite hochladen:\n{dateien}\nSeite: {seite}", dateien=schutz.sichtbar(liste), seite=schutz.sichtbar(p.url, 500)), True):
            return "Der Nutzer hat das Hochladen NICHT erlaubt."
    pfade = [str(d) for d in dateien]
    _note(f"lädt hoch: {', '.join(d.name for d in dateien)}")
    if (await el.evaluate(js.FELDART))["art"] == "file":
        await el.set_input_files(pfade)
    else:  # ein Knopf, der die Datei-Auswahl erst öffnet
        try:
            async with p.expect_file_chooser(timeout=6000) as wahl:
                await el.click(timeout=5000)
            await (await wahl.value).set_files(pfade)
        except Exception:
            return "Dieser Knopf öffnet keine Datei-Auswahl. Such in der Liste nach „Datei-Auswahl“."
    return await _antwort(ctx)


@aktion("tabs")
async def _tabliste(p, a, ctx):
    return "\n".join(f"{'→' if x is ctx._seite else ' '} [{i + 1}] {x.url}" for i, x in enumerate(_pages())) or "Keine Tabs."


@aktion("tab")
async def _tab(p, a, ctx):
    pages = _pages()
    try:
        ziel = pages[int(a.get("ref") or 1) - 1]
    except (ValueError, IndexError):
        return f"Tab {a.get('ref')} gibt es nicht. Offen sind {len(pages)}."
    if ziel in _andere(ctx):
        return "In diesem Tab arbeitet gerade eine andere Aufgabe."
    ctx._seite = ziel
    _nach_vorn(ziel)
    await ziel.bring_to_front()
    return await _antwort(ctx)


@aktion("close_tab")
async def _tab_zu(p, a, ctx):
    if len(_pages()) < 2:
        return "Das ist der letzte Tab."
    await p.close()
    ctx._seite = next((x for x in reversed(_pages()) if x not in _andere(ctx)), None)
    if ctx._seite is None:
        return "Tab geschlossen."
    _nach_vorn(ctx._seite)
    return await snapshot(ctx._seite)


# ------------------------------------------------------------------ Dashboard: zusehen und selbst eingreifen
def status() -> dict:
    return {"running": bool(B.ctx), "browser": find_browser() or "", "visible": bool(settings.get("browser.visible")),
            "tabs": [{"i": i, "url": p.url, "active": i == B.cur} for i, p in enumerate(_pages())], "log": B.log[-30:]}


async def frame(quality: int = 60) -> bytes | None:
    p = page()
    if not p:
        return None
    try:
        return await p.screenshot(type="jpeg", quality=quality, timeout=5000)
    except Exception:
        return None


async def _push(leer: bool = False):
    """Aktuelles Bild ans Dashboard schicken – wenn gerade jemand hinschaut."""
    from . import push
    if not leer and not push.watching():
        return
    try:
        from .server import broadcast
        bild = None if leer else await frame(55)
        p = None if leer else page()
        await broadcast({"type": "browser_frame", "img": base64.b64encode(bild).decode() if bild else "", "url": p.url if p else "", "tabs": status()["tabs"]})
    except Exception:
        swallowed()


async def user_input(b: dict) -> dict:
    """Eingriffe vom Dashboard – das ist der Nutzer selbst."""
    k = b.get("kind")
    if k == "close":
        await close()
        return status()
    p = await _seite()
    frage = ""
    async with B.schloss[p]:
        if b.get("ok"):
            B.ok[p] = time.time() + 10
        try:
            if k == "goto":
                url = str(b.get("url") or "").strip()
                if url and not re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", url, re.I):
                    url = ("https://" + url) if re.search(r"\.|^localhost", url) and " " not in url else "https://duckduckgo.com/?q=" + quote(url)
                if fehler := await _gehe(p, url):
                    _note(fehler)
            elif k == "click":
                await p.mouse.click(float(b["x"]), float(b["y"]))
            elif k == "type":
                await p.keyboard.type(str(b.get("text") or ""), delay=10)
            elif k == "key":
                await p.keyboard.press(str(b.get("key") or "Enter"))
            elif k == "scroll":
                await p.mouse.wheel(0, float(b.get("dy", 500)))
            elif k in ("back", "forward", "reload"):
                await {"back": p.go_back, "forward": p.go_forward, "reload": p.reload}[k](timeout=15000, wait_until="domcontentloaded")
            elif k == "newtab":
                await _seite(neu=True)
            elif k == "tab":
                B.cur = int(b.get("i", 0))
            elif k == "closetab" and len(_pages()) > 1:
                await p.close()
                B.cur = max(0, B.cur - 1)
            await asyncio.sleep(0.4)
            frage = B.frage.pop(p, "")
        except Exception as e:
            _note(_t("Fehler: {e}", e=str(e).splitlines()[0][:120]))
        finally:
            B.ok.pop(p, None)
    await _push()
    return {**status(), "frage": frage}


async def setup() -> str:
    """Lädt einen eigenen Chromium herunter, falls kein Browser installiert ist."""
    from . import prozesse
    r = await prozesse.run([sys.executable, "-m", "playwright", "install", "chromium"], timeout=1800)
    store.log("Browser einrichten: " + r.out[-300:], "info")
    return _t("Fertig.") if r.code == 0 else _t("Hat nicht geklappt: {e}", e=r.out.strip()[-300:])
