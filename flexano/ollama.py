"""Gespräche mit Ollama – über dessen eigene Schnittstelle.

Warum nicht über die OpenAI-Schnittstelle, die Ollama auch hat: Dort lässt sich nicht sagen, wie viel Text auf einmal hineinpassen soll.
Dann gelten meist 4096 Tokens, und was darüber hinausgeht, schneidet Ollama still ab – samt Regeln und Werkzeugen. Hier geht die Größe
bei jeder Anfrage mit, und Flexano kürzt passend dazu selbst.
"""
from __future__ import annotations

import functools
import json
import re

import httpx

from . import kontext, providers
from .config import settings
from .fehler import swallowed
from .i18n import t as _t

WARTEN = 900                  # allein das Lesen einer langen Anfrage kostet ohne Grafikkarte Minuten
KENNT: dict[str, dict] = {}   # Modell → {"kann": {"tools", "vision" …}, "fenster": größte Länge, "denken": erlaubte Stufen}


def basis() -> str:
    """Adresse des Servers (kann auch ein anderer PC im Netz sein: Anbieter „ollama“ → Adresse)."""
    url = (settings.providers().get("ollama") or {}).get("base_url") or "http://localhost:11434"
    return url.rstrip("/").removesuffix("/v1")


def wolke(model: str) -> bool:
    """„gpt-oss:120b-cloud“: läuft gar nicht hier, sondern bei Ollama im Internet."""
    return bool(re.search(r"[:-]cloud$", model))


@functools.cache
def _vorgabe() -> int:
    """So viel, wie der PC gut schafft. Ohne Grafikkarte zählt vor allem die Rechenzeit, mit ihr der Speicher."""
    from .local import hardware
    h = hardware()
    if h["gpu"]:
        return 8192 if h["ram_gb"] < 12 else 16384 if h["ram_gb"] < 28 else 32768
    return 4096 if h["ram_gb"] < 6 else 8192 if h["ram_gb"] < 28 else 16384


def weite(model: str) -> int:
    """Wie viele Tokens (Frage und Antwort zusammen) bekommt das Modell? Bleibt gleich, solange es läuft: Bei jeder anderen Größe lädt
    Ollama das Modell neu. 0 = keine Grenze."""
    if wolke(model):
        return 0
    n = int(settings.get("models.local_ctx") or 0) or _vorgabe()
    return min(n, KENNT.get(model, {}).get("fenster") or n)


def _kopf(key: str = "") -> dict:
    return {"Authorization": f"Bearer {key}"} if key else {}


async def zeig(model: str, key: str = "") -> dict:
    """Was kann das Modell? (einmal gefragt, dann gemerkt)"""
    if model in KENNT:
        return KENNT[model]
    try:
        r = await providers.http().post(basis() + "/api/show", json={"model": model, "name": model}, headers=_kopf(key), timeout=httpx.Timeout(15, connect=4))
        d = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        swallowed()
        return {}
    if not isinstance(d, dict) or not d:
        return {}
    kann = set(d.get("capabilities") or ())
    stufen = (d.get("thinking") or {}).get("values") if isinstance(d.get("thinking"), dict) else None
    KENNT[model] = {"kann": kann, "denken": stufen if stufen is not None else [True, False] if "thinking" in kann else [],
                    "fenster": next((int(v) for k, v in (d.get("model_info") or {}).items() if k.endswith(".context_length") and isinstance(v, int)), 0)}
    return KENNT[model]


def _denken(stufen: list):
    """Wie gründlich nachgedacht wird. None = dem Modell überlassen."""
    eff = providers.EFFORT.get()
    if eff == "low":
        return False if False in stufen and len(stufen) > 1 else "low" if "low" in stufen else None
    if eff in ("high", "xhigh", "max"):
        return "high" if "high" in stufen else True if True in stufen else None
    return None


def _nachrichten(messages: list, mit_werkzeugen: bool) -> list:
    """Aus der üblichen Form in die von Ollama: Bilder daneben statt im Text, Angaben als Objekt, Ergebnisse mit dem Namen des Werkzeugs."""
    out, namen = [], {}
    for m in providers._to_openai_messages(messages, flatten_tools=not mit_werkzeugen):
        inhalt = m.get("content") or ""
        neu = {"role": m["role"], "content": inhalt}
        if isinstance(inhalt, list):
            neu["content"] = "\n".join(p["text"] for p in inhalt if p.get("type") == "text")
            neu["images"] = [p["image_url"]["url"].split(",", 1)[-1] for p in inhalt if p.get("type") == "image_url"]
        if m.get("tool_calls"):
            neu["tool_calls"] = []
            for i, c in enumerate(m["tool_calls"]):
                f = c["function"]
                namen[c["id"]] = f["name"]
                neu["tool_calls"].append({"type": "function", "function": {"index": i, "name": f["name"], "arguments": json.loads(f["arguments"])}})
        if m["role"] == "tool":
            neu["tool_name"] = namen.get(m.get("tool_call_id"), "")
        out.append(neu)
    return out


def _fehler(status: int, text: str, model: str) -> providers.ProviderError:
    try:
        d = json.loads(text)
        text = str(d.get("error") or text) if isinstance(d, dict) else text
    except ValueError:
        pass
    if re.search(r"more system memory|insufficient memory|out of memory", text, re.I):
        return providers.ProviderError(_t("Für „{modell}“ reicht der freie Arbeitsspeicher gerade nicht – schließ andere Programme oder nimm ein kleineres Modell.", modell=model), kind="stoerung")
    if re.search(r"does not support tools", text, re.I):
        e = providers.ProviderError(f"Modell kann keine Werkzeuge: {text[:200]}", tools_unsupported=True, kind="fehler")
        e.for_good = True
        return e
    return providers.ProviderError(f"{status}: {text.strip()[:500]}", retryable=status == 404 or status >= 500)


async def chat(conf: dict, model: str, messages: list, tools: list | None, temperature: float | None, max_tokens: int | None, on_text=None) -> providers.Reply:
    info = await zeig(model, conf.get("key", ""))
    if tools and info.get("kann") and "tools" not in info["kann"]:
        raise _fehler(400, "does not support tools", model)
    platz, wunsch = weite(model), int(max_tokens or 8192)
    optionen: dict = {"num_predict": wunsch}
    if platz:
        frage = kontext.gewicht(messages) + (kontext.tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0)
        optionen = {"num_ctx": platz, "num_predict": max(256, min(wunsch, int(platz - 1.08 * frage - 60)))}
    if temperature is not None:
        optionen["temperature"] = temperature
    body = {"model": model, "messages": _nachrichten(messages, bool(tools)), "stream": True, "options": optionen}
    if tools:
        body["tools"] = [{"type": "function", "function": t} for t in tools]
    if (denken := _denken(info.get("denken") or [])) is not None:
        body["think"] = denken
    while True:
        try:
            data = await _senden(conf, body, model, on_text)
        except httpx.ConnectError as e:
            raise providers.ProviderError(_t("Ollama ist nicht erreichbar ({adresse}). Läuft es?", adresse=basis()), kind="verbindung") from e
        except httpx.TimeoutException as e:
            raise providers.ProviderError(f"Zeitüberschreitung: {model} antwortet nicht", retryable=True, kind="zeit") from e
        except httpx.HTTPError as e:
            raise providers.ProviderError(f"Verbindung fehlgeschlagen: {str(e) or type(e).__name__}", retryable=True, kind="verbindung") from e
        except providers.ProviderError as e:
            if "think" in body and re.search(r"think", str(e), re.I) and str(e).startswith("400"):  # kennt die Stufe nicht
                body.pop("think")
                info["denken"] = []
                continue
            raise
        return providers._antwort(data, model)


async def _senden(conf: dict, body: dict, model: str, on_text) -> dict:
    """Eine Anfrage; die Antwort kommt zeilenweise und wird zu derselben Form zusammengesetzt wie bei allen anderen."""
    text, gedanken, rufe, ende = [], [], [], None
    seh = providers.Mitlesen(on_text) if on_text else None
    async with providers.http().stream("POST", basis() + "/api/chat", json=body, headers=_kopf(conf.get("key", "")), timeout=httpx.Timeout(WARTEN, connect=5)) as r:
        if r.status_code != 200:
            await r.aread()
            raise _fehler(r.status_code, r.text, model)
        async for line in r.aiter_lines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("error"):  # mitten in der Antwort
                raise _fehler(500, json.dumps(d), model)
            m = d.get("message") or {}
            if m.get("content"):
                text.append(m["content"])
                if seh:
                    await seh.feed(m["content"])
            if m.get("thinking"):
                gedanken.append(m["thinking"])
            rufe += [{"function": {"name": (c.get("function") or {}).get("name"), "arguments": (c.get("function") or {}).get("arguments") or {}}} for c in m.get("tool_calls") or []]
            if d.get("done"):
                ende = d
    if ende is None:
        raise providers.ProviderError("Verbindung fehlgeschlagen: Die Antwort brach ab", retryable=True, kind="verbindung")
    if seh:
        await seh.ende()
    return {"choices": [{"message": {"content": "".join(text), "reasoning": "".join(gedanken), "tool_calls": rufe}, "finish_reason": ende.get("done_reason") or "stop"}],
            "usage": {"prompt_tokens": ende.get("prompt_eval_count") or 0, "completion_tokens": ende.get("eval_count") or 0}}
