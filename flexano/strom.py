"""Laufende Aufträge im Chat: Alles, was Flexano dabei meldet, bleibt hier liegen, bis die Seite es abgeholt hat.

Die Arbeit hängt nicht an der Verbindung. Wird das Handy gesperrt, fällt das WLAN aus oder lädt die Seite neu, läuft sie weiter –
und die Seite holt sich den Rest ab der Stelle, an der sie unterbrochen wurde. Auch ein zweites Gerät kann so mitlesen."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import AsyncIterator

LIEGEN = 15 * 60          # so lange lässt sich eine fertige Antwort noch nachholen …
LIEGEN_INKOGNITO = 120    # … und so lange, wenn nichts davon übrig bleiben soll
STILLE = 15               # spätestens dann ein Lebenszeichen, sonst trennen manche Netze die Verbindung

STROEME: dict[str, "Strom"] = {}   # Gespräch → sein neuester Auftrag


class Strom:
    def __init__(self, sitzung: str, frage: str = "", inkognito: bool = False, bilder: int = 0, nummer: str = ""):
        self.id, self.sitzung, self.frage, self.inkognito, self.start = nummer or uuid.uuid4().hex[:16], sitzung, frage, inkognito, time.time()
        self.ereignisse: list[dict] = [{"type": "session", "session": sitzung, "lauf": self.id, "frage": frage, "bilder": bilder, "start": self.start}]
        self.fertig = 0.0
        self._warten: set[asyncio.Event] = set()
        aufraeumen()
        STROEME[sitzung] = self

    def melden(self, ev: dict) -> None:
        if self.fertig:
            return
        self.ereignisse.append(ev)
        if ev.get("type") == "final" and not ev.get("depth"):
            self.fertig = time.time()
        for w in self._warten:
            w.set()

    async def lesen(self, ab: int = 0) -> AsyncIterator[str]:
        """Alles ab Nummer `ab`, danach live weiter bis zur fertigen Antwort. Jede Meldung trägt die Nummer, ab der es weiterginge."""
        n, w = max(0, ab), asyncio.Event()
        self._warten.add(w)
        try:
            while True:
                w.clear()
                neu, n = self.ereignisse[n:], max(n, len(self.ereignisse))
                for nr, ev in zusammenfassen(neu, n - len(neu)):
                    yield f"id: {nr}\ndata: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
                if n < len(self.ereignisse):
                    continue
                if self.fertig:
                    return
                try:
                    await asyncio.wait_for(w.wait(), STILLE)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            self._warten.discard(w)


def zusammenfassen(ereignisse: list[dict], ab: int = 0) -> list[tuple[int, dict]]:
    """Die vielen kleinen Textstücke einer Antwort zu einem verbinden (beim Nachholen kommen sonst Tausende). → (Nummer danach, Meldung)"""
    out: list[tuple[int, dict]] = []
    for i, ev in enumerate(ereignisse, ab + 1):
        davor = out[-1][1] if out else {}
        if ev.get("type") == "delta" == davor.get("type") and not ev.get("reset") and ev.get("depth") == davor.get("depth"):
            out[-1] = (i, {**davor, "text": (davor.get("text") or "") + (ev.get("text") or "")})
        else:
            out.append((i, ev))
    return out


def aufraeumen() -> None:
    jetzt = time.time()
    for k in [k for k, s in STROEME.items() if s.fertig and jetzt - s.fertig > (LIEGEN_INKOGNITO if s.inkognito else LIEGEN)]:
        del STROEME[k]


def suche(sitzung: str, lauf: str = "", nur_laufend: bool = False) -> Strom | None:
    """Der neueste Auftrag dieses Gesprächs. Mit `lauf` genau der, den die Seite schon halb gelesen (oder gerade losgeschickt) hat."""
    aufraeumen()
    s = STROEME.get(sitzung) if sitzung else next((x for x in STROEME.values() if lauf and x.id == lauf), None)
    return s if s and lauf in ("", s.id) and not (nur_laufend and s.fertig) else None


def laufende() -> list[dict]:
    """Wo gerade gearbeitet wird (für die Gesprächsliste)."""
    return [{"session": s.sitzung, "start": s.start} for s in STROEME.values() if not s.fertig and not s.inkognito]
