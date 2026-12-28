"""Anfragen passend kürzen: Das Wichtige bleibt, das Unwichtige fällt zuerst weg."""
import asyncio

from flexano import kontext as K
from flexano.tools import Tool


def werkzeug(name, n=400):
    async def fn(a, ctx):
        return ""
    return Tool(name, "x", "b" * n, {"type": "object", "properties": {}}, fn)


def kopf(*teile):
    return {"role": "system", "content": "\n\n".join(t for _, t in teile), "parts": list(teile)}


FRAGE = {"role": "user", "content": "Wie heißt die Hauptstadt von Peru?"}


def test_was_passt_bleibt_wie_es_ist():
    msgs = [kopf((0, "Du bist Flexano.")), FRAGE]
    assert K.passend(msgs, [], 1000) == (msgs, [])


def test_alte_ergebnisse_gehen_vor_dem_verlauf():
    lang = "Zeile " * 2000
    msgs = [kopf((0, "Regeln")), {"role": "user", "content": "früher", "alt": True}, FRAGE,
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "a", "arguments": {}}]}, {"role": "tool", "content": lang, "name": "a", "tool_call_id": "1"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "2", "name": "b", "arguments": {}}]}, {"role": "tool", "content": "kurz", "name": "b", "tool_call_id": "2"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "3", "name": "c", "arguments": {}}]}, {"role": "tool", "content": "auch kurz", "name": "c", "tool_call_id": "3"}]
    out, _ = K.passend(msgs, [], 900)
    assert len(out[4]["content"]) < 800 and "[gekürzt]" in out[4]["content"] and out[1]["content"] == "früher"
    assert msgs[4]["content"] == lang  # das Original bleibt unangetastet
    assert K.gewicht(out) <= 900


def test_frage_und_wichtigste_regeln_bleiben_immer():
    msgs = [kopf((0, "Sicherheitsregel"), (3, "Lektionen " * 400), (2, "Skills " * 400), (1, "Über den Nutzer")),
            *({"role": "user" if i % 2 == 0 else "assistant", "content": f"alt {i} " + "x" * 600, "alt": True} for i in range(30)), FRAGE]
    out, _ = K.passend(msgs, [], 1200)
    assert "Sicherheitsregel" in out[0]["content"] and "Lektionen" not in out[0]["content"] and out[-1] == FRAGE
    assert K.gewicht(out) <= 1200 and any("alt 29" in m["content"] for m in out)


def test_unwichtige_werkzeuge_fallen_zuletzt_weg_und_nachladen_bleibt():
    tools = [werkzeug(f"w{i}") for i in range(12)] + [werkzeug(K.MEHR)]
    _, da = K.passend([kopf((0, "x")), FRAGE], tools, 900)
    n = [t.name for t in da]
    assert n[:5] == ["w0", "w1", "w2", "w3", "w4"] and K.MEHR in n and "w11" not in n and len(tools) == 13


def test_zu_grosse_frage_geht_nicht():
    assert K.passend([kopf((0, "x")), {"role": "user", "content": "x" * 40000}], [], 1000) is None


def test_gedanken_von_claude_nur_solange_nichts_geaendert_wurde():
    msgs = [{"role": "assistant", "content": "a", "raw": [1], "raw_model": "m"}, FRAGE]
    assert K.ohne_original(msgs) == [{"role": "assistant", "content": "a"}, FRAGE] and msgs[0]["raw"] == [1]


def _lang(runden):
    msgs = [kopf((0, "Regeln")), FRAGE]
    for i in range(runden):
        msgs += [{"role": "assistant", "content": f"Ich suche {i}", "tool_calls": [{"id": str(i), "name": "web_search", "arguments": {"query": f"q{i}"}}]},
                 {"role": "tool", "content": f"Treffer {i} " + "t" * 3000, "name": "web_search", "tool_call_id": str(i)}]
    return msgs


def test_verdichten_kuerzt_erst_und_fasst_nur_notfalls_zusammen():
    gefragt = []

    async def zusammen(text):
        gefragt.append(text)
        return "Bisher: nichts gefunden."
    out, kurz = asyncio.run(K.verdichten(_lang(6), 16000, zusammen))
    assert not kurz and not gefragt and K.zeichen(out) < 16000 and out[-1]["content"].endswith("t" * 3000)
    out, kurz = asyncio.run(K.verdichten(_lang(30), 9000, zusammen))
    assert kurz and len(gefragt) == 1 and out[1] == FRAGE and out[2]["content"].endswith("Bisher: nichts gefunden.")
    rollen = [m["role"] for m in out[3:]]
    assert rollen == ["assistant", "tool", "assistant", "tool"]  # Aufruf und Ergebnis bleiben immer zusammen


def test_verdichten_ohne_modell_behaelt_das_ende():
    async def geht_nicht(text):
        return ""
    out, kurz = asyncio.run(K.verdichten(_lang(30), 9000, geht_nicht))
    assert kurz and "Treffer 27" in out[2]["content"]


def test_bilder_zaehlen_mit():
    assert K.gewicht([{**FRAGE, "images": [{"data": "x"}]}]) - K.gewicht([FRAGE]) == K.BILD
