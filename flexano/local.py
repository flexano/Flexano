"""Lokale KI-Modelle (Ollama, LM Studio, llama.cpp, Jan): erkennen, empfehlen, herunterladen, fest eintragen."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil

import httpx

from . import ollama, providers, store
from .config import settings
from .fehler import Eingabefehler, swallowed
from .i18n import t as _t

ENGINES = ("ollama", "lmstudio", "llamacpp", "jan")
ROLLEN = {"main": "free_main", "fallback": "free_main", "fast": "free_fast", "checker": "free_checker", "vision": "vision", "local": "local"}
PULLS: dict = {}                          # Modell → {"status", "pct", "gb", "fertig"}
_LADEN: dict[str, asyncio.Task] = {}      # was gerade geladen wird
_NAME = re.compile(r"[\w][\w.\-/]{0,150}(:[\w.\-]{1,80})?")


def hardware() -> dict:
    from . import osapi
    gpu = ""
    if shutil.which("nvidia-smi"):
        gpu = "NVIDIA"
    elif osapi.IS_MAC and platform.machine() == "arm64":
        gpu = "Apple Silicon"
    return {"ram_gb": round(osapi.ram_gb(), 1), "cpus": os.cpu_count() or 1, "gpu": gpu}


def recommend(ram: float) -> dict:
    """Was auf diesem PC gut läuft: (Name, Größe des Downloads in GB, wofür). Stand: Dezember 2026, Größen von ollama.com/library."""
    if ram < 4:
        return {"level": _t("sehr klein"), "models": [("qwen3.5:0.8b", 1.3, _t("winzig, sieht auch Bilder")), ("gemma3:1b", 0.8, _t("klein, ordentlich auf Deutsch"))],
                "hint": _t("Dein PC hat wenig Arbeitsspeicher. Lokale Modelle laufen, sind aber langsam und deutlich schwächer als Modelle im Internet. "
                           "Gut für einfache Fragen ohne Internet, für richtige Arbeit nimm lieber ein Modell im Internet.")}
    if ram < 12:
        return {"level": _t("klein"), "models": [("qwen3.5:4b", 3.4, _t("gute Wahl für alles, sieht auch Bilder")), ("qwen3.5:2b", 2.7, _t("schneller, sieht auch Bilder")),
                                                 ("granite4.1:3b", 2.1, _t("schnell, nur Text"))],
                "hint": _t("Kleine Modelle laufen flüssig. Für schwierige Aufgaben sind Modelle im Internet besser.")}
    if ram < 24:
        return {"level": _t("mittel"), "models": [("qwen3.5:4b", 3.4, _t("beste Mischung aus Tempo und Können, sieht auch Bilder")),
                                                  ("qwen3.5:9b", 6.6, _t("stärker, dafür langsamer, sieht auch Bilder")), ("ministral-3:8b", 6.0, _t("gut auf Deutsch, sieht auch Bilder"))],
                "hint": _t("Mittlere Modelle sind brauchbar für die meisten Alltagsaufgaben. Ohne Grafikkarte dauert eine Antwort trotzdem oft eine Minute und länger.")}
    return {"level": _t("groß"), "models": [("gpt-oss:20b", 14, _t("sehr stark, nur Text")), ("qwen3.5:27b", 17, _t("sehr stark, sieht auch Bilder")),
                                            ("ministral-3:14b", 9.1, _t("gut auf Deutsch, sieht auch Bilder"))],
            "hint": _t("Dein PC schafft auch große Modelle.")}


# ------------------------------------------------------------------ Was läuft?
def _adresse(name: str) -> str:
    return ((settings.providers().get(name) or {}).get("base_url") or "").rstrip("/").removesuffix("/v1")


async def _json(url: str) -> dict:
    try:
        r = await providers.http().get(url, timeout=httpx.Timeout(4, connect=1.5))
        d = r.json() if r.status_code == 200 else {}
        return d if isinstance(d, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}


async def _server(name: str) -> dict:
    out = {"running": False, "models": [], "installed": bool(shutil.which(name)) if name == "ollama" else None}
    base = _adresse(name)
    if name == "ollama":
        d = await _json(base + "/api/tags")
        if "models" in d:
            namen = [m for m in d["models"] or [] if m.get("name")]
            infos = await asyncio.gather(*(ollama.zeig(m["name"]) for m in namen))
            out.update(running=True, models=[{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1), "cloud": ollama.wolke(m["name"]),
                                              "kann": sorted(i.get("kann") or ()), "ctx": ollama.weite(m["name"])} for m, i in zip(namen, infos)])
        return out
    if name == "lmstudio" and "models" in (d := await _json(base + "/api/v1/models")):
        out["running"] = True
        for m in d["models"] or []:
            if m.get("type") != "llm" or not m.get("key"):
                continue
            kann = m.get("capabilities") or {}
            out["models"].append({"name": m["key"], "size_gb": round((m.get("size_bytes") or 0) / 1e9, 1), "ctx": _geladen(m),
                                  "kann": [x for x, da in (("tools", kann.get("trained_for_tool_use")), ("vision", kann.get("vision")), ("thinking", kann.get("reasoning"))) if da]})
        return out
    d = await _json(base + "/v1/models")
    if isinstance(d.get("data"), list):
        out.update(running=True, models=[{"name": m["id"], "size_gb": None, "kann": []} for m in d["data"] if isinstance(m, dict) and m.get("id")])
    return out


def _geladen(m: dict) -> int:
    """LM Studio: mit wie viel Platz ist das Modell gerade geladen?"""
    return max((int((i.get("config") or {}).get("context_length") or 0) for i in m.get("loaded_instances") or []), default=0)


async def lmstudio_fenster(model: str) -> int:
    """Wie viel passt in das geladene Modell? LM Studio kürzt zu lange Anfragen sonst selbst – mittendrin."""
    d = await _json(_adresse("lmstudio") + "/api/v1/models")
    return next((_geladen(m) for m in d.get("models") or [] if m.get("key") == model or any(i.get("id") == model for i in m.get("loaded_instances") or [])), 0)


async def status() -> dict:
    h = await asyncio.to_thread(hardware)
    server = await asyncio.gather(*(_server(n) for n in ENGINES))
    return {"engines": dict(zip(ENGINES, server)), "hardware": h, "recommend": recommend(h["ram_gb"]), "local_only": bool(settings.get("models.local_only")),
            "pulls": PULLS, "in_roles": {k: [m for m in (settings.get(f"models.{k}") or []) if m.split(":", 1)[0] in ENGINES] for k in dict.fromkeys(ROLLEN.values())}}


# ------------------------------------------------------------------ Herunterladen
def name_pruefen(name: str) -> str:
    name = str(name or "").strip().removeprefix("ollama run ").removeprefix("ollama pull ").strip()
    if not _NAME.fullmatch(name):
        raise Eingabefehler(_t("So heißt kein Modell. Beispiel: qwen3.5:4b (alle Namen stehen auf ollama.com/library)."))
    return name


async def pull(name: str, broadcast=None) -> None:
    name = name_pruefen(name)
    if name in _LADEN:
        return
    _LADEN[name] = asyncio.current_task()

    async def melde(status: str, pct: int = 0, **mehr) -> None:
        PULLS[name] = {"status": status, "pct": pct, **mehr}
        if broadcast:
            await broadcast({"type": "local_pull", "name": name, **PULLS[name]})
    await melde(_t("startet"))
    try:
        await _holen(name, melde)
        ollama.KENNT.pop(name, None)
        use(f"ollama:{name}", "local")
        await melde(_t("fertig"), 100, fertig=True)
    except asyncio.CancelledError:
        await melde(_t("angehalten – beim nächsten Mal geht es dort weiter"), PULLS[name]["pct"], fehler=True)
    except Exception as e:
        store.log(f"Modell {name} laden: {e}", "warn")
        await melde(_t("Fehler:") + " " + str(e)[:200], fehler=True)
    finally:
        _LADEN.pop(name, None)


async def _holen(name: str, melde) -> None:
    teile: dict[str, tuple] = {}
    zuletzt, fertig = -1, False
    async with providers.http().stream("POST", ollama.basis() + "/api/pull", json={"model": name, "name": name}, timeout=httpx.Timeout(300, connect=5)) as r:
        if r.status_code != 200:
            await r.aread()
            raise RuntimeError(_grund(r.text, name) or f"HTTP {r.status_code}")
        async for line in r.aiter_lines():
            try:
                d = json.loads(line) if line.strip() else {}
            except ValueError:
                continue
            if d.get("error"):
                raise RuntimeError(_grund(json.dumps(d), name))
            fertig = fertig or d.get("status") == "success"
            if not d.get("total"):
                continue
            if d.get("digest") not in teile:  # ein neues Stück: passt es überhaupt noch auf die Platte?
                frei = shutil.disk_usage(os.path.expanduser("~")).free if "localhost" in ollama.basis() or "127.0.0.1" in ollama.basis() else None
                if frei is not None and d["total"] - (d.get("completed") or 0) > frei - 1_000_000_000:
                    raise RuntimeError(_t("zu wenig Platz auf der Festplatte: {gb} GB nötig, {frei} GB frei", gb=_gb(d["total"]), frei=_gb(frei)))
            teile[d.get("digest")] = (d.get("completed") or 0, d["total"])
            da, alles = (sum(x) for x in zip(*teile.values()))
            pct = int(100 * da / alles)
            if pct != zuletzt:
                zuletzt = pct
                await melde(_t("lädt: {da} von {alles} GB", da=_gb(da), alles=_gb(alles)), pct)
    if not fertig:
        raise RuntimeError(_t("Die Verbindung brach ab. Beim nächsten Mal geht es dort weiter."))


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f}".replace(".", _t(","))


def _grund(text: str, name: str) -> str:
    try:
        text = str(json.loads(text).get("error") or "")
    except (ValueError, AttributeError):
        pass
    if re.search(r"file does not exist|not found|manifest", text, re.I):
        return _t("Ein Modell „{name}“ gibt es bei Ollama nicht.", name=name)
    if re.search(r"newer version of ollama|requires a newer", text, re.I):
        return _t("Dafür ist dein Ollama zu alt – installier es neu, dann geht es.")
    return text.strip()[:200]


def pull_stop(name: str) -> bool:
    t = _LADEN.get(name)
    return bool(t and t.cancel())


# ------------------------------------------------------------------ Eintragen und löschen
def use(ref: str, role: str) -> dict:
    """Lokales Modell fest eintragen (Hauptmodell, Ersatz, Schnellmodell, Bild-Modell oder Lokal-Liste)."""
    if ref.split(":", 1)[0] not in ENGINES or not ref.partition(":")[2]:
        raise Eingabefehler(_t("Das ist kein lokales Modell."))
    key = ROLLEN.get(role, "local")
    lst = [m for m in (settings.get(f"models.{key}") or []) if m != ref]
    lst = lst + [ref] if role == "fallback" else [ref] + lst
    settings.set(f"models.{key}", lst)
    if key != "local":
        settings.set("models.local", [ref] + [m for m in (settings.get("models.local") or []) if m != ref])
    store.log(f"Lokales Modell {ref} eingetragen als {role}")
    return {"ok": True, key: lst}


async def delete(name: str) -> bool:
    """Bei Ollama löschen und überall austragen. Klappt das Löschen nicht, bleibt auch die Einstellung, wie sie war."""
    name = name_pruefen(name)
    try:
        r = await providers.http().request("DELETE", ollama.basis() + "/api/delete", json={"model": name, "name": name}, timeout=30)
    except httpx.HTTPError:
        swallowed()
        raise Eingabefehler(_t("Ollama ist nicht erreichbar ({adresse}). Läuft es?", adresse=ollama.basis())) from None
    if r.status_code not in (200, 404):  # 404: ist schon weg
        raise Eingabefehler(_grund(r.text, name) or f"HTTP {r.status_code}")
    ollama.KENNT.pop(name, None)
    PULLS.pop(name, None)
    for key in dict.fromkeys(ROLLEN.values()):
        alt = settings.get(f"models.{key}") or []
        if f"ollama:{name}" in alt:
            settings.set(f"models.{key}", [m for m in alt if m != f"ollama:{name}"])
    store.log(f"Lokales Modell {name} gelöscht")
    return True
