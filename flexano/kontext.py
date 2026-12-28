"""Was passt in eine Anfrage? Größe schätzen und ein Gespräch so kürzen, dass das Wichtige übrig bleibt.

Gratis-Zugänge erlauben oft nur wenige tausend Tokens pro Minute. Eine zu lange Anfrage lehnt der Anbieter ganz ab, deshalb wird vorher
gekürzt: zuerst alte Werkzeug-Ergebnisse, dann der ältere Verlauf, dann Hinweise, die gerade nicht nötig sind. Die Frage des Nutzers bleibt immer ganz.

Gekürzt wird nur eine Kopie. Nachrichten können dafür Hinweise tragen, die nie an den Anbieter gehen:
  alt   = True            aus dem früheren Verlauf (nicht Teil der laufenden Aufgabe)
  parts = [(rang, text)]  die Abschnitte der Anweisung; Rang 0 bleibt immer, höhere Ränge fallen zuerst weg
"""
from __future__ import annotations

import json

BILD = 1100          # Tokens je Bild (grob, je nach Anbieter 250–1600)
JE_NACHRICHT = 5     # Verpackung um jede Nachricht
MEHR = "more_tools"  # dieses Werkzeug bleibt beim Kürzen immer dabei (siehe werkzeugwahl.py)


def tokens(text: str) -> int:
    """Geschätzte Tokens. Gemessen: etwa 4,5–5 Zeichen je Token bei deutschem Text mit Werkzeug-Beschreibungen, hier etwas vorsichtiger."""
    return int(len((text or "").encode("utf-8", "ignore")) / 4.2) + 1


def _nachricht(m: dict) -> int:
    n = JE_NACHRICHT + tokens(str(m.get("content") or ""))
    if m.get("tool_calls"):
        n += tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    return n + BILD * len(m.get("images") or [])


def _werkzeug(t) -> int:
    return 8 + tokens(json.dumps(t.schema(), ensure_ascii=False))


def gewicht(messages: list, tools: list | None = None) -> int:
    """So viele Tokens hat die Anfrage ungefähr."""
    return sum(_nachricht(m) for m in messages) + sum(_werkzeug(t) for t in tools or [])


def zeichen(messages: list) -> int:
    return sum(len(str(m.get("content") or "")) + (len(json.dumps(m["tool_calls"], ensure_ascii=False)) if m.get("tool_calls") else 0) for m in messages)


def mitte_raus(text: str, n: int, hinweis: str = " … [gekürzt] … ") -> str:
    """Anfang und Ende behalten – dort steht meist das Wichtige."""
    if len(text) <= n:
        return text
    kopf = int(n * .65)
    return text[:kopf].rstrip() + hinweis + text[-(n - kopf):].lstrip()


# ------------------------------------------------------------------ die einzelnen Kürzungen (ändern msgs, nie die Nachrichten darin)
def _runden(msgs: list, behalten: int) -> int:
    """Stelle, an der die letzten `behalten` Werkzeug-Runden beginnen."""
    starts = [i for i, m in enumerate(msgs) if m["role"] == "assistant" and m.get("tool_calls")]
    return starts[-behalten] if len(starts) >= behalten else (starts[0] if starts else len(msgs))


def _kurz_args(calls: list, n: int) -> list:
    out = []
    for c in calls:
        args = c.get("arguments")
        if isinstance(args, dict) and any(isinstance(v, str) and len(v) > n for v in args.values()):
            c = {**c, "arguments": {k: mitte_raus(v, n, " … [hier gekürzt, beim Aufruf vollständig] … ") if isinstance(v, str) else v for k, v in args.items()}}
        out.append(c)
    return out


def _ergebnisse(msgs: list, bis: int, n: int) -> None:
    """Werkzeug-Ergebnisse (und lange Angaben in Aufrufen) vor der Stelle `bis` kürzen."""
    for i, m in enumerate(msgs[:bis]):
        if m["role"] == "tool" and len(m.get("content") or "") > n:
            msgs[i] = {**m, "content": mitte_raus(m["content"], n)}
        elif m.get("tool_calls"):
            calls = _kurz_args(m["tool_calls"], n)
            if calls != m["tool_calls"]:
                msgs[i] = {**m, "tool_calls": calls}


def _verlauf(msgs: list, behalten: int, n: int) -> None:
    """Vom früheren Verlauf nur die letzten Nachrichten, und die gekürzt."""
    alt = [i for i, m in enumerate(msgs) if m.get("alt")]
    weg = set(alt[:-behalten] if behalten else alt)
    msgs[:] = [({**m, "content": mitte_raus(m.get("content") or "", n)} if m.get("alt") else m) for i, m in enumerate(msgs) if i not in weg]


def _abschnitte(msgs: list, rang: int) -> None:
    """Abschnitte der Anweisung ab diesem Rang weglassen."""
    parts = msgs[0].get("parts") if msgs else None
    if parts and any(r >= rang for r, _ in parts):
        rest = [(r, t) for r, t in parts if r < rang]
        msgs[0] = {**msgs[0], "parts": rest, "content": "\n\n".join(t for _, t in rest)}


def passend(messages: list, tools: list | None, limit: int) -> tuple[list, list] | None:
    """Die Anfrage auf höchstens `limit` Tokens bringen. Gibt (Nachrichten, Werkzeuge) zurück oder None, wenn das nicht geht.
    Werkzeuge müssen nach Wichtigkeit sortiert sein, die unwichtigsten fallen zuerst weg."""
    tools = list(tools or [])
    if gewicht(messages, tools) <= limit:
        return messages, tools
    msgs = list(messages)

    def werkzeuge():
        zuviel = gewicht(msgs, tools) - limit
        for t in reversed([t for t in tools if t.name != MEHR][5:]):
            if zuviel <= 0:
                break
            tools.remove(t)
            zuviel -= _werkzeug(t)

    for schritt in (lambda: _ergebnisse(msgs, _runden(msgs, 2), 700), lambda: _verlauf(msgs, 8, 700), lambda: _abschnitte(msgs, 3), lambda: _verlauf(msgs, 4, 400),
                    lambda: _abschnitte(msgs, 2), lambda: _ergebnisse(msgs, _runden(msgs, 1), 500), werkzeuge, lambda: _ergebnisse(msgs, len(msgs), 2500),
                    lambda: _verlauf(msgs, 2, 200), lambda: _abschnitte(msgs, 1), lambda: _ergebnisse(msgs, len(msgs), 1000)):
        schritt()
        if gewicht(msgs, tools) <= limit:
            return ohne_original(msgs), tools
    return None


def ohne_original(msgs: list) -> list:
    """Originalblöcke (Gedanken von Claude) gelten nur, solange davor nichts geändert wurde – nach dem Kürzen also nicht mehr."""
    return [{k: v for k, v in m.items() if k not in ("raw", "raw_model")} if m.get("raw") else m for m in msgs]


# ------------------------------------------------------------------ lange Aufgaben: dauerhaft verdichten
async def verdichten(messages: list, limit: int, zusammenfassen) -> tuple[list, bool]:
    """Wird das Gespräch länger als `limit` Zeichen, ältere Teile kürzen und nur wenn das nicht reicht, zusammenfassen lassen.
    zusammenfassen(text) → Zusammenfassung (oder "" wenn es nicht klappt). Gibt (Nachrichten, zusammengefasst?) zurück."""
    if zeichen(messages) <= limit or len(messages) < 6:
        return messages, False
    msgs = list(messages)
    for schritt in (lambda: _ergebnisse(msgs, _runden(msgs, 3), 900), lambda: _verlauf(msgs, 12, 1200), lambda: _ergebnisse(msgs, _runden(msgs, 2), 500)):
        schritt()
        if zeichen(msgs) <= limit * .8:  # etwas Luft, damit nicht nach jeder Runde neu gekürzt wird
            return ohne_original(msgs), False
    # Immer noch zu lang: alles vor den letzten Runden zusammenfassen – der Auftrag selbst bleibt wörtlich
    schnitt = _runden(msgs, 2)
    auftrag = next((i for i, m in enumerate(msgs) if m["role"] == "user" and not m.get("alt")), None)
    alt = [m for i, m in enumerate(msgs[1:schnitt], 1) if i != auftrag]
    if len(alt) < 2:
        return ohne_original(msgs), False
    text = "\n".join(f"{m.get('name') or m['role']}: {mitte_raus(str(m.get('content') or ''), 1500)}" for m in alt)
    kurz = (await zusammenfassen(text[-30000:])) or text[-4000:]
    kopf = [msgs[0]] + ([msgs[auftrag]] if auftrag is not None and auftrag < schnitt else [])
    return ohne_original(kopf + [{"role": "user", "content": "[Zusammenfassung des bisherigen Verlaufs]\n" + kurz}] + msgs[schnitt:]), True
