"""Automatischer Modellwechsel: Gibt es ein Modell beim Anbieter nicht mehr, nimmt Flexano sofort Ersatz und arbeitet weiter.

Ablauf (aus providers.chat heraus, gilt für alle Rollen):
1. Ist der Fehler wirklich „Modell gibt es nicht“ (404, „does not exist“, „decommissioned“ …)? Limits, Zeitüberschreitungen und
   Störungen beim Anbieter zählen nie – dann bleibt alles, wie es ist.
2. Erst die anderen eingetragenen Modelle derselben Rolle(n), dann die aktuelle Modellliste der Anbieter: Kandidat testen
   (Bild-Modelle mit einem kleinen Testbild, nicht nach dem Namen), dann den eigentlichen Auftrag damit erledigen.
3. Erst wenn der Ersatz funktioniert hat, wird das alte Modell in den Einstellungen ersetzt und der Wechsel gemerkt.
Von einem kostenlosen Modell wechselt Flexano nie ohne Nachfrage zu einem kostenpflichtigen – es sagt dann Bescheid.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import io
import re
import time

from .config import settings
from .fehler import swallowed

# Fehlertexte, die eindeutig „dieses Modell gibt es (hier) nicht“ heißen
GONE = re.compile(r"model[_ ]not[_ ]found|does not exist|decommission|no longer (available|supported|served)|has been (retired|removed|deprecated|shut ?down)"
                  r"|unknown model|invalid model|no such model|not a valid model|model .{0,120}not found|not found.{0,40}model|nicht mehr verfügbar", re.I)
# Fehler, bei denen nie gewechselt wird: Limit, Zeit, Verbindung, Störung beim Anbieter, falscher Key
PASSING = re.compile(r"^(429|402|408|409|5\d\d)\b|rate.?limit|quota|too many|per day|credits|zeitüberschreitung|timeout|timed out|verbindung fehlgeschlagen"
                     r"|überlastet|overloaded|unavailable|^(401|403)\b|api.?key|unauthori", re.I)

ROLES = ("free_main", "free_fast", "free_checker", "premium", "vision")
SWITCHED: dict[str, str] = {}             # alt → neu (in diesem Lauf)
DEAD: dict[str, float] = {}               # Modelle, die gerade „gibt es nicht“ gemeldet haben
SEARCH: dict[str, asyncio.Task] = {}    # laufende Suchen: altes Modell → Aufgabe
FAILED: dict[str, tuple] = {}            # vergebliche Suchen: altes Modell → (wann, Meldung)
BUSY: contextvars.ContextVar = contextvars.ContextVar("flexano_modellwechsel", default=False)  # kein Wechsel im Wechsel
NOTES: list = []                          # zuletzt gemeldete Wechsel (für Tests und das Dashboard)


def short(ref: str) -> str:
    return ref.split(":", 1)[-1].split("/")[-1]


def is_gone(msg: str) -> bool:
    """Sagt der Anbieter, dass es das Modell nicht gibt? Limits und kurze Störungen sind nie „weg“."""
    msg = (msg or "").strip()
    if PASSING.search(msg):
        return False
    return bool(GONE.search(msg)) or msg.startswith("404")


def current(ref: str) -> str:
    """Wurde das Modell in diesem Lauf schon ersetzt? Dann gleich den Ersatz nehmen."""
    seen = set()
    while ref in SWITCHED and ref not in seen:
        seen.add(ref)
        ref = SWITCHED[ref]
    return ref


# ------------------------------------------------------------------ Einstellungen
def _paths() -> list[str]:
    paths = [f"models.{r}" for r in ROLES] + ["live.models"]
    paths += [f"models.routes.{k}" for k in (settings.get("models.routes") or {})]
    return paths


def roles_of(ref: str) -> list[str]:
    out = []
    for p in _paths():
        v = settings.get(p)
        if v == ref or (isinstance(v, list) and ref in v):
            out.append(p)
    return out


def replace_everywhere(old: str, new: str) -> list[str]:
    """Altes Modell überall durch das neue ersetzen (steht das neue schon in der Liste, fällt das alte nur weg)."""
    changed = []
    for p in roles_of(old):
        v = settings.get(p)
        if isinstance(v, list):
            nv = []
            for r in v:
                r = new if r == old else r
                if r not in nv:
                    nv.append(r)
        else:
            nv = new
        settings.set(p, nv)
        changed.append(p)
    learned = dict(settings.get("models.retired") or {})
    learned[old] = new
    settings.set("models.retired", learned)  # auch für spätere Einstellungen/Sicherungen merken
    return changed


# ------------------------------------------------------------------ Kosten
def _free(ref: str) -> bool:
    try:
        from .features import is_free_model
        return is_free_model(ref)
    except Exception:
        return False


def allowed_cost(old: str, new: str) -> bool:
    """Nie still von kostenlos zu kostenpflichtig."""
    return _free(new) or not _free(old)


# ------------------------------------------------------------------ Tests
def test_image() -> tuple[dict, str]:
    """Kleines Testbild mit einer Zahl. Wer die Zahl liest, versteht Bilder."""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (320, 200), (255, 255, 255))
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("DejaVuSans-Bold.ttf", 110)
    except OSError:
        f = ImageFont.load_default(110)
    d.text((160, 100), "47", font=f, fill=(0, 0, 0), anchor="mm")
    b = io.BytesIO()
    im.save(b, "PNG")
    return {"mime": "image/png", "data": base64.b64encode(b.getvalue()).decode()}, "47"


async def vision_test(ref: str) -> bool:
    from . import providers
    pic, want = test_image()
    tok = BUSY.set(True)
    try:
        rep = await asyncio.wait_for(providers.chat(ref, [{"role": "user", "content": "Welche Zahl steht auf dem Bild? Antworte nur mit der Zahl.",
                                                           "images": [pic]}], max_tokens=600), 40)
        return want in (rep.text or "")
    except Exception:
        return False
    finally:
        BUSY.reset(tok)


async def text_test(ref: str) -> bool:
    from . import providers
    tok = BUSY.set(True)
    try:
        return bool((await asyncio.wait_for(providers.test(ref), 40)).get("ok"))
    except Exception:
        return False
    finally:
        BUSY.reset(tok)


# ------------------------------------------------------------------ Ersatz finden
def _usable(refs) -> list[str]:
    from .agent import _usable
    return _usable(refs)


def configured(old: str, vision: bool) -> list[str]:
    """Andere eingetragene Modelle – erst aus denselben Rollen, dann aus passenden anderen."""
    own = roles_of(old)
    if vision:
        more = ["models.vision", "live.models"]
    else:
        more = [f"models.{r}" for r in ("free_main", "free_fast", "free_checker", "premium")]
    out = []
    for p in own + [m for m in more if m not in own]:
        v = settings.get(p)
        for r in ([v] if isinstance(v, str) else v or []):
            if r and r != old and r not in out:
                out.append(current(r))
    return [r for r in _usable(out) if r != old and DEAD.get(r, 0) < time.time() - 600]


async def discover(old: str, vision: bool, needed_free: bool) -> list[str]:
    """Aktuelle Modelllisten holen (erst beim selben Anbieter) und passende Kandidaten nach Güte sortieren."""
    from . import einrichtung, providers
    provs = settings.providers()
    pname = old.split(":", 1)[0]
    keyed = [p for p, c in provs.items() if c.get("has_key") and c.get("enabled", True) and c.get("kind") in ("openai", "anthropic")]
    order = ([pname] if pname in keyed else []) + [p for p in keyed if p != pname]
    kind = "fast" if "models.free_fast" in roles_of(old) else "main"
    out = []
    for p in order:
        if needed_free and not provs[p].get("free") and p != "openrouter":
            continue
        try:
            ids = await asyncio.wait_for(providers.list_models(p), 20)
        except Exception:
            continue
        if p == "openrouter" and needed_free:
            ids = [i for i in ids if i.endswith(":free")]
        einrichtung.remember_list(p, ids)
        if vision:  # Name zuerst, dann die besten anderen – geprüft wird mit dem Testbild
            named = einrichtung.pick(ids, "vision")
            cands = named + [i for i in einrichtung.pick(ids, "main", 6) if i not in named]
        else:
            cands = einrichtung.pick(ids, kind)
        out += [f"{p}:{m}" for m in cands if f"{p}:{m}" != old]
    return [r for r in out if not needed_free or _free(r)]


def searching() -> bool:
    """Sucht Flexano gerade irgendwo Ersatz für ein verschwundenes Modell?"""
    return any(not t.done() for t in SEARCH.values())


async def recover(old: str, err: Exception, call) -> tuple[object, str]:
    """old gibt es nicht mehr. call(ref) erledigt den eigentlichen Auftrag mit einem anderen Modell.
    Die Suche läuft als eigene Aufgabe: Bricht der Auftrag ab (Esc, Stopp), sucht sie im Hintergrund weiter, und alle
    gleichzeitigen Aufträge warten auf dieselbe Suche. Gibt (Antwort, neues Modell) zurück oder wirft einen verständlichen Fehler."""
    from .providers import ProviderError
    if old in SWITCHED:  # anderer Auftrag hat schon Ersatz gefunden
        new = current(old)
        return await call(new), new
    failed = FAILED.get(old)
    if failed and time.time() - failed[0] < 600:  # gerade erst vergeblich gesucht
        raise ProviderError(failed[1], retryable=True) from err
    task = SEARCH.get(old)
    if task is None or task.done():
        DEAD[old] = time.time()
        if not await _really_gone(old, str(err)):
            raise err
        task = SEARCH.get(old)
        if old in SWITCHED:
            new = current(old)
            return await call(new), new
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(_search(old, bool(call.vision)), name=f"modellsuche {short(old)}")
            task.add_done_callback(lambda t: t.cancelled() or t.exception())  # Fehler gilt als abgeholt, auch wenn keiner mehr wartet
            SEARCH[old] = task
    new = await asyncio.shield(task)  # Abbruch beendet nur das Warten, nicht die Suche
    return await call(new), new


async def _search(old: str, vision: bool) -> str:
    """Ersatz finden und testen. Erst danach wird umgestellt."""
    from .providers import ProviderError
    tok = BUSY.set(True)
    paid_option = ""
    try:
        tried = set()
        for ref in configured(old, vision):
            if not allowed_cost(old, ref):
                paid_option = paid_option or ref
                continue
            tried.add(ref)
            if await (vision_test(ref) if vision else text_test(ref)):
                return _done(old, ref)
        for ref in (await discover(old, vision, needed_free=_free(old)))[:8]:
            if ref in tried:
                continue
            tried.add(ref)
            if await (vision_test(ref) if vision else text_test(ref)):
                return _done(old, ref)
    finally:
        BUSY.reset(tok)
    hint = (f" Kostenpflichtiger Ersatz wäre {short(paid_option)} – das stelle ich nur um, wenn du es willst (Modelle & Keys)."
            if paid_option else "")
    msg = f"Das Modell {short(old)} gibt es beim Anbieter nicht mehr, und ich habe keinen kostenlosen Ersatz gefunden.{hint}"
    FAILED[old] = (time.time(), msg)
    _note(msg, "warn")
    raise ProviderError(msg, retryable=True)


async def _really_gone(ref: str, msg: str) -> bool:
    """Nur ein nackter 404 ohne Erklärung? Dann in der Modellliste nachsehen – steht es dort, war es nur eine Störung."""
    if GONE.search(msg):
        return True
    from . import providers
    try:
        ids = await asyncio.wait_for(providers.list_models(ref.split(":", 1)[0]), 15)
    except Exception:
        return False  # Liste geht auch nicht → lieber nichts umstellen
    return ref.split(":", 1)[1] not in ids


def _done(old: str, new: str) -> str:
    SWITCHED[old] = new
    try:
        replace_everywhere(old, new)
    except Exception:
        swallowed()
    _note(f"Modell gewechselt: {short(old)} → {short(new)}")
    return new


def _note(text: str, level: str = "info"):
    NOTES.append(text)
    del NOTES[:-20]
    try:
        from . import store
        store.log(text, level)
    except Exception:
        swallowed()
    try:
        from . import push
        if push.BROADCAST:
            asyncio.get_running_loop().create_task(push.BROADCAST({"type": "push", "title": "Flexano", "text": text, "kind": level}))
    except Exception:
        swallowed()
