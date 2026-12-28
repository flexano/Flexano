"""Aufträge, bei denen niemand davor sitzt: Zeitplan, Auslöser und Mithilfe.

Anders als im Chat fragt hier keiner noch einmal nach. Deshalb gilt:
- Sind gerade alle Modelle am Limit oder ist das Internet weg, wird der Auftrag nachgeholt – auch nach einem Neustart. Bescheid gibt es einmal, nicht bei jedem Versuch.
  Hat er aber schon etwas verändert (eine Mail verschickt, eine Datei geschrieben), fängt er nicht von selbst noch einmal von vorn an.
- Gibt es nichts zu sagen, bleibt es still: Antwortet das Modell nur mit dem vereinbarten Wort, kommt keine Meldung, und das Gespräch verschwindet wieder.
- Es laufen höchstens zwei gleichzeitig. Um 7 Uhr fünf Aufträge auf einmal würden sich nur gegenseitig ins Limit treiben.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field

from . import store
from .fehler import nebenbei
from .i18n import t as _t
from .providers import ProviderError

QUELLEN = ("zeitplan", "auslöser", "helper", "plan")  # Läufe, die nicht der Nutzer selbst angestoßen hat
GLEICHZEITIG = 2
WARTEN = (600, 1800, 3600, 7200, 14400, 14400, 28800)  # so viele Sekunden bis zum nächsten Versuch – nach gut einem Tag ist Schluss
_GEHT_VORBEI = {"limit", "tag", "verbindung", "stoerung", "zeit", "fehler"}  # „fehler“: verschiedene Gründe bei verschiedenen Modellen


@dataclass
class Auftrag:
    art: str                    # „job“ oder „trigger“ – wer ihn später nachholt, siehe HANDWERKER
    ref: str                    # die ID dazu
    titel: str                  # so heißt das Gespräch und die Meldung: „⏰ Morgen-Briefing“
    text: str                   # was die KI tun soll
    source: str
    ziel: str = "dashboard"     # wohin das Ergebnis geht
    worum: str = ""             # der Auftrag in den Worten des Nutzers (für die Meldung, falls es nicht klappt)
    profil: dict | None = None
    still: tuple = ()           # antwortet das Modell nur so, gibt es nichts zu melden
    fremd: str = ""             # von dort stammt fremder Text im Auftrag („Webseite example.org“)
    naechster: float | None = None  # läuft von selbst bald wieder → dann nichts nachholen
    notfalls: str = ""          # geht es mit der KI nicht, lieber sofort diesen Text zustellen (Erinnerungen müssen pünktlich sein)
    leise: bool = False         # darauf wartet niemand (Mithilfe): Ein Fehler steht nur im Protokoll und in der Anzeige
    daten: dict = field(default_factory=dict)  # was man braucht, um ihn später noch einmal zu starten


@dataclass
class Ergebnis:
    text: str
    sid: str = ""
    still: bool = False
    fehler: str = ""            # warum es nicht geklappt hat (wie ProviderError.kind)
    frei_in: float | None = None
    halb: bool = False          # bis zum Fehler wurde schon etwas verändert

    @property
    def ok(self) -> bool:
        return not self.fehler


_PLATZ: tuple | None = None


def _platz() -> asyncio.Semaphore:
    global _PLATZ
    loop = asyncio.get_running_loop()
    if _PLATZ is None or _PLATZ[0] is not loop:
        _PLATZ = (loop, asyncio.Semaphore(GLEICHZEITIG))
    return _PLATZ[1]


def nur_das_wort(text: str, woerter: tuple) -> bool:
    """„NICHTS.“ und „UNVERÄNDERT – der Preis liegt weiter bei 199 €“ ja, „Nichts vergessen: Zahnarzt um 15 Uhr!“ nein."""
    t = re.sub(r"[*_`„“\"»«#]", "", text or "").strip()
    return any(re.match(rf"{re.escape(w)}\s*(?:$|[.!–—-])", t, re.I) for w in woerter) and len(t) < 300


async def _arbeiten(a: Auftrag, broadcast) -> Ergebnis:
    from .agent import Agent
    sid = store.new_session(title=a.titel, source=a.source, agent=(a.profil or {}).get("name", ""))

    async def emit(ev):
        if broadcast and ev.get("type") in ("learned", "approval"):
            await broadcast(ev)
    ag = Agent(emit, source=a.source, profile=a.profil)
    ag.fremd = a.fremd
    try:
        text = str(await ag.run(a.text, sid) or "").strip()
        err = getattr(ag, "fehler", None)
    except Exception as e:
        text, err = f"⚠️ {e or type(e).__name__}", e
    if err is None and text and nur_das_wort(text, a.still):
        store.delete_session(sid)
        return Ergebnis(text, still=True)
    if err is None:
        return Ergebnis(text, sid)
    store.log(f"{a.titel}: {type(err).__name__}: {err}", "warn" if isinstance(err, ProviderError) else "error")
    halb = bool(getattr(ag, "ctx", None) and ag.ctx.stats.get("veraendert"))
    return Ergebnis(text, sid, fehler=getattr(err, "kind", "") or "intern", frei_in=getattr(err, "retry_in", None), halb=halb)


async def ausfuehren(a: Auftrag, broadcast=None) -> Ergebnis:
    """Nur ausführen, nichts zustellen – für alle, die das Ergebnis selbst auswerten (Arbeitsplan)."""
    async with _platz():
        return await _arbeiten(a, broadcast)


def _wieder(e: Ergebnis, versuche: int) -> float | None:
    """Wann lohnt sich ein neuer Versuch? None = gar nicht."""
    if e.fehler not in _GEHT_VORBEI or e.halb or versuche >= len(WARTEN):
        return None
    if e.frei_in is not None:  # der Anbieter sagt es selbst
        return time.time() + min(max(e.frei_in + 30, 120), 8 * 3600)
    return time.time() + WARTEN[versuche]


async def erledigen(a: Auftrag, broadcast=None, versuch: dict | None = None) -> Ergebnis:
    """Den Auftrag ausführen und das Ergebnis zustellen. versuch: der Eintrag aus `nachholen`, wenn es nicht das erste Mal ist."""
    from . import channels
    e = await ausfuehren(a, broadcast)
    if e.ok:
        if versuch:
            store.q("DELETE FROM nachholen WHERE id=?", (versuch["id"],))
        if not e.still:
            await channels.deliver(a.titel, e.text, a.ziel, e.sid, broadcast)
        return e
    if a.notfalls:
        store.delete_session(e.sid)
        await channels.deliver(a.titel, a.notfalls, a.ziel, "", broadcast)
        return Ergebnis(a.notfalls)
    n = versuch["versuche"] if versuch else 0
    ab = _wieder(e, n)
    grund = e.text.removeprefix("⚠️").strip()
    if ab and a.naechster and a.naechster <= ab + 60:  # läuft ohnehin gleich wieder
        if versuch:
            store.q("DELETE FROM nachholen WHERE id=?", (versuch["id"],))
        store.delete_session(e.sid)
        e.sid = ""
        store.log(f"{a.titel}: dieser Lauf fällt aus, der nächste ist {time.strftime('%d.%m. %H:%M', time.localtime(a.naechster))}", "warn")
        return e
    if ab:
        store.delete_session(e.sid)
        e.sid = ""
        if versuch:
            store.q("UPDATE nachholen SET ab=?, versuche=? WHERE id=?", (ab, n + 1, versuch["id"]))
        else:
            store.q("INSERT INTO nachholen(id,art,ref,daten,seit,ab,versuche) VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex[:10], a.art, a.ref, json.dumps(a.daten, ensure_ascii=False), time.time(), ab, 1))
            await channels.deliver("⏳ " + _t("Kommt später:") + " " + a.titel, grund + "\n\n" + _t("Ich versuche es ab {zeit} Uhr noch einmal.", zeit=time.strftime("%H:%M", time.localtime(ab))),
                                   a.ziel, "", broadcast)
        return e
    if versuch:
        store.q("DELETE FROM nachholen WHERE id=?", (versuch["id"],))
    if a.leise and not e.halb:
        store.delete_session(e.sid)
        e.sid = ""
        return e
    if e.halb:
        grund += "\n\n" + _t("Ein Teil war schon erledigt, deshalb fange ich nicht von selbst noch einmal an. Wie weit ich war, steht im Gespräch.")
    if a.worum:
        grund += f"\n\n{_t('Der Auftrag war:')} {a.worum[:1500]}"
    await channels.deliver("⚠️ " + _t("Hat nicht geklappt:") + " " + a.titel, grund, a.ziel, e.sid, broadcast)
    return e


# ------------------------------------------------------------------ Nachholen
HANDWERKER: dict = {}  # Art → async fn(ref, daten, broadcast, versuch): führt den Auftrag noch einmal aus. Gibt es ihn nicht mehr, wirft sie LookupError.


def offen() -> dict[tuple[str, str], float]:
    """(Art, ID) → wann es weitergeht. Für die Anzeige."""
    return {(r["art"], r["ref"]): r["ab"] for r in store.q("SELECT art, ref, MIN(ab) ab FROM nachholen GROUP BY art, ref")}


def vergessen(art: str, ref: str) -> None:
    """Auftrag gelöscht oder geändert: Altes nicht mehr nachholen."""
    store.q("DELETE FROM nachholen WHERE art=? AND ref=?", (art, ref))


async def nachholen(broadcast) -> None:
    """Was ist wieder dran? (alle paar Sekunden aus der Automatik)"""
    for r in store.q("SELECT * FROM nachholen WHERE ab<=? ORDER BY ab", (time.time(),)):
        # Erst einmal eine Stunde weiterschieben: Geht der PC mitten in der Arbeit aus, ist der Auftrag trotzdem nicht weg
        store.q("UPDATE nachholen SET ab=? WHERE id=?", (time.time() + 3600, r["id"]))
        nebenbei(_noch_einmal(r, broadcast))


async def _noch_einmal(r: dict, broadcast) -> None:
    fn = HANDWERKER.get(r["art"])
    try:
        if fn is None:
            raise LookupError(r["art"])
        await fn(r["ref"], json.loads(r["daten"] or "{}"), broadcast, r)
    except (LookupError, ValueError):
        store.q("DELETE FROM nachholen WHERE id=?", (r["id"],))
