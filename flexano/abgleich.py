"""Zwei Listen von Merksätzen zusammenführen, die auf beiden Seiten verändert wurden (Flexano ↔ Hermes/OpenClaw).

Der Stand vom letzten Abgleich verrät, was auf einer Seite gelöscht wurde. Ohne ihn käme jeder gelöschte oder nachts
zusammengelegte Eintrag beim nächsten Mal von der anderen Seite zurück."""
from __future__ import annotations

from .store import sagt_dasselbe


def _norm(t: str) -> str:
    return " ".join(str(t).lower().split()).strip(" .")


def ohne_doppelte(*listen: list[str]) -> list[str]:
    """Alle Einträge der Reihe nach, ohne solche, die nichts Neues sagen."""
    out: list[str] = []
    for liste in listen:
        for e in liste:
            if e.strip() and not any(sagt_dasselbe(e, x) for x in out):
                out.append(e.strip())
    return out


def zusammenfuehren(basis: list[str] | None, hier: list[str], dort: list[str], archiv: str = "") -> dict:
    """basis = gemeinsamer Stand vom letzten Mal (None: noch nie abgeglichen). archiv = was Flexano nur aus Platzgründen ausgelagert hat.
    → {hier, dort, hier_neu, dort_neu, hier_weg, dort_weg, unsicher}"""
    h, d, b = {_norm(e) for e in hier}, {_norm(e) for e in dort}, basis or []
    ar = _norm(archiv)
    hier_geloescht = [e for e in b if _norm(e) not in h and _norm(e) in d and not (ar and _norm(e) in ar)]
    dort_geloescht = [e for e in b if _norm(e) not in d and _norm(e) in h]
    unsicher = False
    grenze = max(3, len(b) // 2)
    if len(hier_geloescht) > grenze or len(dort_geloescht) > grenze or (b and not dort) or (b and not hier):
        # Auf einmal fehlt die Hälfte oder alles: eher eine kaputte oder verschobene Datei als Absicht → nichts löschen
        unsicher, hier_geloescht, dort_geloescht = True, [], []
    weg_h, weg_d = {_norm(e) for e in dort_geloescht}, {_norm(e) for e in hier_geloescht}
    bleibt_h, bleibt_d = [e for e in hier if _norm(e) not in weg_h], [e for e in dort if _norm(e) not in weg_d]
    herein = [e for e in bleibt_d if _norm(e) not in h and not (ar and _norm(e) in ar)]
    hinaus = [e for e in bleibt_h if _norm(e) not in d]
    neu_h = bleibt_h + [e for i, e in enumerate(herein) if not any(sagt_dasselbe(e, x) for x in bleibt_h + herein[:i])]
    neu_d = bleibt_d + [e for i, e in enumerate(hinaus) if not any(sagt_dasselbe(e, x) for x in bleibt_d + hinaus[:i])]
    return {"hier": neu_h, "dort": neu_d, "hier_neu": len(neu_h) - len(bleibt_h), "dort_neu": len(neu_d) - len(bleibt_d),
            "hier_weg": len(hier) - len(bleibt_h), "dort_weg": len(dort) - len(bleibt_d), "unsicher": unsicher}
