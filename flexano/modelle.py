"""Welche Modelle arbeiten – und ein Aufruf, der bei Problemen selbst ausweicht.

`roles()` sagt, wer was macht (Regler 0–3). `llm()` fragt die Modelle der Reihe nach, bis eins antwortet:
  - Was laut Anbieter gerade nicht geht, wird gar nicht erst versucht. Was vermutlich nicht geht, kommt zuletzt.
  - Zu lange Anfragen werden vorher passend gekürzt (kontext.py), statt abgelehnt zu werden.
  - Ein schnelles Modell, das in ein paar Sekunden wieder frei ist, ist besser als ein langsames sofort.
  - Geht gar nichts, steht in der Meldung, warum – und ab wann es wieder geht.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from contextvars import ContextVar

from . import anweisung, kontext, providers, store
from .config import settings
from .fehler import swallowed
from .i18n import t as _t
from .providers import EFFORT, FAST_FAIL, ProviderError, Reply, extract_json_objects, repair_json

NO_NATIVE_TOOLS: set[str] = set()   # Modelle, die keine Werkzeuge über die Schnittstelle können → als Text-JSON
USED: ContextVar = ContextVar("flexano_used_models", default=None)  # welche Modelle in diesem Durchgang wirklich geantwortet haben
is_local_ref = providers.is_local


# ------------------------------------------------------------------ Modelle je Rolle
def _usable(refs) -> list[str]:
    """Nur die, deren Anbieter eingeschaltet ist und einen Key hat."""
    if isinstance(refs, str):
        refs = [refs]
    out = []
    provs = settings.providers()
    for r in refs or []:
        if not r or ":" not in r:
            continue
        p = provs.get(r.split(":", 1)[0])
        if p and p.get("enabled", True) and p.get("has_key"):
            out.append(r)
    return out


def auto_fallbacks(exclude: list, kind: str = "main") -> list[str]:
    """Die besten funktionierenden Modelle, die Flexano selbst gefunden hat (Modell-Scout)."""
    try:
        from .features import budget_status, is_free_model
        from .team import model_catalog
        cost = settings.get("models.fallback_cost") or "nur_gratis"
        if cost != "nur_gratis" and budget_status()["over"]:
            cost = "nur_gratis"  # Budget aufgebraucht → nur noch Gratis
        cat = [{**c, "free": is_free_model(c["ref"])} for c in model_catalog() if c["ok"] and c["ref"] not in exclude]
    except Exception:
        swallowed()
        return []
    if cost == "nur_gratis":
        cat = [c for c in cat if c["free"]]

    def guete(c):
        return -(c["score"] if c["score"] is not None else (3 if not c["free"] else 2))

    def tempo(c):
        return c["seconds"] or 99
    cat.sort(key=lambda c: ((not c["free"]) if cost == "gratis_zuerst" else 0,  # bezahlte nur als letzte Rettung
                            *((tempo(c), guete(c)) if kind == "fast" else (guete(c), tempo(c)))))
    return [c["ref"] for c in cat][:6]


def _with_fallback(own: list, kind: str = "main") -> list:
    mode = settings.get("models.fallback_mode") or "beides"
    if mode == "eigene":
        return own
    auto = auto_fallbacks(own, kind)
    if mode == "automatisch":
        return (own[:1] + [a for a in auto if a not in own[:1]]) if own else auto
    return own + [a for a in auto if a not in own]


def roles(level: int, profile: dict | None = None) -> dict:
    """Wer macht was? → {"level", "note", "worker", "planner", "checker", "fast", "escalate"} (jeweils das beste Modell zuerst)."""
    free = _with_fallback(_usable(settings.get("models.free_main")))
    fast = _with_fallback(_usable(settings.get("models.free_fast")), "fast") or free
    checker = _with_fallback(_usable(settings.get("models.free_checker"))) or free
    prem = _usable(settings.get("models.premium"))
    note = ""
    lokal = [m for m in _usable(settings.get("models.local") or []) if is_local_ref(m)]
    if not free:  # sonst nichts eingerichtet: Dann arbeitet, was auf diesem PC läuft
        free = lokal
        fast, checker = fast or free, checker or free
    if settings.get("models.local_only"):
        free = [m for m in free if is_local_ref(m)] or lokal
        fast = [m for m in fast if is_local_ref(m)] or free
        checker = [m for m in checker if is_local_ref(m)] or free
        prem = []
        if not free:
            raise ProviderError("„Nur lokal“ ist an, aber kein lokales Modell gefunden. Starte Ollama (oder LM Studio) und trage unter "
                                "„Modelle & Keys“ → Lokal ein Modell ein – oder schalte „Nur lokal“ aus.")
        note = "Nur lokal: alles läuft auf deinem PC."
    if prem and level > 0:
        from .features import budget_status
        b = budget_status()
        if b["over"]:
            prem = []
            note = f"Premium-Budget erreicht (heute ${b['today']:.2f}, Monat ${b['month']:.2f}) – arbeite nur mit Standard-Modellen."
    if profile and profile.get("model"):
        custom = _usable([profile["model"]])
        if custom:
            free = custom + [m for m in free if m not in custom]
    if not free and prem and level < 3:
        note = "Kein Standard-Modell mit API-Key eingerichtet – nutze Premium."
        level = 3
    if not prem and level > 0:
        if not settings.get("models.local_only"):
            note = note or _t("Kein Premium-Modell mit API-Key eingerichtet – nutze nur Standard-Modelle.")
        level = 0
    if not free and not prem:
        raise ProviderError(_t("Noch kein Modell eingerichtet. Öffne das Dashboard → „Modelle & Keys“ und trage einen API-Key ein (z. B. von build.nvidia.com oder openrouter.ai)."))
    r = {"level": level, "note": note}
    if level == 0:
        r.update(worker=free, planner=free, checker=checker, fast=fast, escalate=[])
    elif level == 1:
        r.update(worker=free, planner=free, checker=checker, fast=fast, escalate=prem)
    elif level == 2:
        r.update(worker=free, planner=prem, checker=prem, fast=fast, escalate=prem)
    else:
        r.update(worker=prem, planner=prem, checker=prem, fast=prem, escalate=[])
    return r


def helfer(R: dict) -> list[str]:
    """Für Nebenarbeiten (merken, zusammenfassen): zuerst Modelle ohne Tageslimit – die knappen Anfragen gehören dem Nutzer.
    Modelle auf dem eigenen PC zuletzt, damit nicht nach jeder Antwort der Lüfter anläuft."""
    alle = dict.fromkeys((R.get("worker") or []) + (R.get("fast") or []))
    return sorted(alle, key=lambda r: (is_local_ref(r), providers.knapp(r), providers.sparen(r)))


def hintergrund_modelle() -> list[str]:
    """Dasselbe, wenn gerade keine Aufgabe läuft."""
    try:
        return helfer(roles(int(settings.get("regler.level", 0) or 0)))
    except ProviderError:
        return []


def _is_free_ref(ref: str) -> bool:
    return bool(settings.providers().get(ref.split(":", 1)[0], {}).get("free"))


def kurzname(ref: str) -> str:
    """groq:openai/gpt-oss-120b → gpt-oss-120b"""
    return ref.split(":", 1)[-1].split("/")[-1]


# ------------------------------------------------------------------ Werkzeug-Aufrufe als Text (für Modelle, die es nicht anders können)
def json_tool_instructions(tools: list) -> str:
    lines = ["## Werkzeuge",
             "Um ein Werkzeug zu benutzen, antworte NUR mit einem JSON-Block in genau dieser Form:",
             '```json\n{"tool": "werkzeugname", "args": {"parameter": "wert"}}\n```',
             "Du bekommst dann das Ergebnis. Mehrere Werkzeuge = mehrere Blöcke. "
             "Wenn du fertig bist, antworte normal OHNE JSON-Block.", "", "Verfügbare Werkzeuge:"]
    for t in tools:
        props = t.parameters.get("properties", {})
        req = set(t.parameters.get("required") or [])
        args = ", ".join(f"{k}{'' if k in req else '?'}: {'|'.join(map(str, v['enum'])) if v.get('enum') else v.get('type', 'string')}" for k, v in props.items())
        lines.append(f"- {t.name}({args}) – {t.description}")
    return "\n".join(lines)


XML_CALL = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|$)", re.S)
XML_PARAM = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", re.S)


def _aufruf(name: str, args: dict) -> dict:
    return {"id": "t_" + uuid.uuid4().hex[:10], "name": name, "arguments": args}


def parse_text_tool_calls(text: str, tool_names: set) -> list:
    """Werkzeug-Aufrufe finden, die ein Modell als Text geschrieben hat – in allen Formen, die gängige Modelle benutzen."""
    calls = []
    for name, body in XML_CALL.findall(text or ""):  # Qwen/Hermes: <function=name><parameter=x>wert</parameter></function>
        if name in tool_names:
            args = {}
            for k, v in XML_PARAM.findall(body):
                v = v.strip()
                try:
                    args[k] = json.loads(v) if v[:1] in "[{" or v in ("true", "false") or re.fullmatch(r"-?\d+(\.\d+)?", v) else v
                except ValueError:
                    args[k] = v
            if not args and body.strip()[:1] == "{":  # Llama: <function=name>{"x": "wert"}</function>
                args = repair_json(body.strip())
            calls.append(_aufruf(name, args if isinstance(args, dict) else {}))
    if calls:
        return calls
    for obj in extract_json_objects(text or ""):  # {"tool": …}, <tool_call>{"name": …}</tool_call>, {"function": {…}}
        if not isinstance(obj, dict):
            continue
        name = obj.get("tool") or obj.get("name") or obj.get("function") or obj.get("action")
        args = obj.get("args", obj.get("arguments", obj.get("parameters", obj.get("input", {}))))
        if isinstance(name, dict):  # {"function": {"name": …, "arguments": …}}
            args = name.get("arguments", {})
            name = name.get("name")
        if isinstance(args, str):
            args = repair_json(args) or {}
        if isinstance(name, str) and name in tool_names and isinstance(args, dict):
            calls.append(_aufruf(name, args))
    return calls


def _strip_json_blocks(text: str) -> str:
    return re.sub(r"```(?:json)?\s*\{.*?\}\s*```", "", text or "", flags=re.S).strip()


def junk_answer(text: str) -> bool:
    """True, wenn eine 'Antwort' eigentlich ein (kaputter) Werkzeug-Aufruf ist statt Text für den Nutzer."""
    s = (text or "").strip()
    if not s:
        return True
    if re.search(r"<tool_call>|<function=|<\|tool_call|<invoke |\[TOOL_CALLS\]", s):
        return True
    tool_json = "{" in s and re.search(r'"(query|tool|args|arguments|url|expression|command|path|name)"\s*:', s)
    rest = re.sub(r"```\w*|```", "", re.sub(r"\{[\s\S]*\}", "", s))
    words = re.findall(r"[A-Za-zÄÖÜäöüß]{3,}", rest)
    return bool(tool_json) and len(words) < 12


# ------------------------------------------------------------------ Ein Modell fragen
ANTWORT_PLATZ = 1000   # so viele Tokens rechnen Anbieter mit Minuten-Limit für die Antwort dazu
WARTEN_SCHNELL = 10    # so viele Sekunden auf ein schnelles Modell warten, statt ein langsames zu nehmen
WARTEN_ALLE = 45       # … und höchstens so viele, wenn gerade gar keins frei ist


def _passend(ref: str, messages: list, tools: list, hoechstens: int = 0) -> tuple[list, list]:
    grenze = providers.grenze(ref)
    platz = grenze - max(ANTWORT_PLATZ, grenze // 4 if providers.fenster(ref) else 0) if grenze else 0
    if hoechstens:
        platz = min(platz or hoechstens, hoechstens)
    if not platz:
        return messages, tools
    got = kontext.passend(messages, tools, platz)
    if got is None:
        raise ProviderError(_t("Anfrage zu lang für {modell} (höchstens {n} Tokens)", modell=kurzname(ref), n=grenze or hoechstens), kind="zu_gross")
    return got


async def _frage(ref: str, messages: list, tools: list, namen: set, zeige, patience: float | None, nur_text: bool = False) -> Reply:
    """Ein Modell fragen: passend kürzen, Werkzeuge notfalls als Text, bei leeren und kaputten Antworten einmal nachhaken."""
    if nur_text and (settings.providers().get(ref.split(":", 1)[0]) or {}).get("kind") != "anthropic":
        tools = []  # nur Claude braucht die Beschreibungen weiter, wenn im Verlauf Aufrufe stehen
    als_text = bool(tools) and not nur_text and (settings.get("boost.tool_mode", "auto") == "json" or ref in NO_NATIVE_TOOLS)
    temp = settings.get("models.temperature_free", 0.3) if _is_free_ref(ref) else None
    hoechstens, kleiner, effort = 0, 0, None
    await providers.vorbereiten(ref)
    try:
        for _ in range(4):
            grenze = providers.grenze(ref)
            msgs, tls = _passend(ref, messages, tools, hoechstens)
            if tls and als_text:
                msgs = [anweisung.dazu(msgs[0], json_tool_instructions(tls)), *msgs[1:]]
            extra = {k: v for k, v in (("on_text", zeige), ("patience", patience), ("nur_text", nur_text)) if v}
            try:
                rep = await providers.chat(ref, msgs, [t.schema() for t in tls] if tls and not als_text else None, temperature=temp, **extra)
            except ProviderError as e:
                if e.tools_unsupported and tls and not als_text:
                    als_text = True
                    if e.for_good:
                        NO_NATIVE_TOOLS.add(ref)
                        store.log(f"{ref}: keine Werkzeuge über die Schnittstelle → Text-JSON-Modus")
                elif e.kind == "zu_gross" and kleiner < 2:
                    kleiner += 1
                    if providers.grenze(ref) == grenze:  # steht nicht in der Meldung (oder unsere Schätzung war zu niedrig): herantasten
                        hoechstens = int(kontext.gewicht(msgs, tls) * .65)
                else:
                    raise
                if zeige:
                    await zeige(None)
                continue
            kaputt = rep.stop == "tool_use_failed"
            if nur_text:
                rep.tool_calls = []
            elif tls and not rep.tool_calls:
                rep.tool_calls = parse_text_tool_calls(rep.text, namen)
                if rep.tool_calls:
                    rep.raw = None  # Text-Aufrufe nicht als Original zurückgeben
                    if kaputt:
                        rep.text = ""
            if rep.tool_calls or (not kaputt and (rep.text.strip() or rep.raw)):
                return rep
            if zeige:
                await zeige(None)
            if kaputt and not als_text:
                als_text = True
            elif rep.cut and effort is None and EFFORT.get() != "low":  # die ganze Länge fürs Nachdenken verbraucht
                effort = EFFORT.set("low")
            else:
                break
        raise ProviderError(_t("Das Modell gab keine brauchbare Antwort"), kind="fehler")
    finally:
        if effort is not None:
            EFFORT.reset(effort)


# ------------------------------------------------------------------ … und wenn es nicht geht, das nächste
def _langsam(ref: str) -> bool:
    """Gratis-Zugänge mit Warteschlange und Modelle auf dem eigenen PC brauchen oft eine halbe Minute und mehr."""
    return ref.split(":", 1)[0] in ("nvidia", "huggingface") or ref.endswith(":free") or is_local_ref(ref)


def _bald_frei(models: list, hoechstens: float, nur_schnelle: bool = False) -> tuple[str, float] | None:
    """Welches Modell geht als erstes wieder – wenn es der Anbieter genau gesagt hat? → (Modell, Sekunden)"""
    now, frei = time.time(), []
    for ref in models:
        p = providers.pause(ref)
        if p and p.exact and p.until - now <= hoechstens and not (nur_schnelle and _langsam(ref)):
            frei.append((p.until - now, ref))
    return (min(frei)[1], max(0.0, min(frei)[0])) if frei else None


async def _durchgang(models: list, messages: list, tools: list, namen: set, emit, purpose: str, zeige, nur_text: bool = False) -> Reply:
    """Jedes Modell höchstens einmal. Wirft einen ProviderError, der alles zusammenfasst, wenn keins antwortet."""
    pausen = {r: providers.pause(r) for r in models}
    reihe = [r for r in models if not pausen[r]] + [r for r in models if pausen[r] and not pausen[r].exact]
    fehler: dict[str, ProviderError] = {r: ProviderError(p.text, kind=p.kind, retry_in=p.until - time.time()) for r, p in pausen.items() if p and p.exact}
    gesperrt: set[str] = set()  # Anbieter, bei denen gerade gar nichts geht
    gewartet = False
    while reihe:
        ref = reihe.pop(0)
        if ref.split(":", 1)[0] in gesperrt:
            continue
        if _langsam(ref) and not gewartet and not FAST_FAIL.get() and (bald := _bald_frei(models[:models.index(ref)], WARTEN_SCHNELL, True)):
            gewartet = True
            await emit({"type": "status", "text": _t("{model} ist in {n} Sekunden wieder frei – ich warte kurz", model=kurzname(bald[0]), n=round(bald[1]) + 1)})
            await asyncio.sleep(bald[1] + .2)
            reihe[:0] = [bald[0], ref]
            continue
        await emit({"type": "model", "model": ref, "purpose": purpose})
        try:
            rep = await _frage(ref, messages, tools, namen, zeige, (15 if FAST_FAIL.get() else 45) if reihe and zeige else None, nur_text)
        except ProviderError as e:
            if zeige:
                await zeige(None)
            neu = not (pausen.get(ref) or fehler.get(ref))
            fehler[ref] = e
            if e.kind in ("verbindung", "key"):
                gesperrt.add(ref.split(":", 1)[0])
            store.log(f"{ref} ({purpose}): {str(e)[:300]}", "warn")
            if neu and any(r.split(":", 1)[0] not in gesperrt for r in reihe):
                await emit({"type": "warn", "text": _t("{model}: {why} – nehme ein Ersatzmodell", model=kurzname(ref), why=providers.grund(e))})
            continue
        used = USED.get()
        if used is not None:
            used.append({"ref": ref, "purpose": purpose, "helper": False})
        return rep
    raise _zusammen(fehler)


def _zusammen(fehler: dict[str, ProviderError]) -> ProviderError:
    """Aus allen Fehlern eine Meldung machen, mit der man etwas anfangen kann."""
    if not fehler:
        return ProviderError(_t("Kein Modell verfügbar"))
    arten = {e.kind for e in fehler.values()}
    am_limit = arten <= {"limit", "tag", "guthaben"}
    if arten == {"verbindung"}:
        if all(is_local_ref(r) for r in fehler):
            return ProviderError(_t("Das lokale Modell ist nicht erreichbar. Läuft Ollama (oder LM Studio)?"), kind="verbindung")
        return ProviderError(_t("Keine Verbindung zu den KI-Anbietern – ist das Internet da? Frag danach einfach nochmal."), kind="verbindung")
    if arten == {"key"}:
        namen = ", ".join(dict.fromkeys((settings.providers().get(r.split(":", 1)[0]) or {}).get("label") or r.split(":", 1)[0] for r in fehler))
        return ProviderError(_t("Der API-Key wird abgelehnt ({provider}). Bitte unter „Modelle & Keys“ prüfen.", provider=namen), kind="key")
    if arten == {"zu_gross"}:
        return ProviderError(_t("Das ist zu lang für die eingestellten Modelle. Kürze die Nachricht oder teile sie auf."), kind="zu_gross")
    if am_limit:
        zeiten = [p.until for r in fehler if (p := providers.pause(r)) and p.exact]
        wann = ""
        if zeiten:
            t = min(zeiten)
            wann = " " + (_t("Das erste geht wieder um {time} Uhr.", time=time.strftime("%H:%M", time.localtime(t + 30))) if t - time.time() < 20 * 3600
                          else _t("Das erste geht morgen wieder."))
        return ProviderError(_t("Alle eingestellten Modelle sind gerade am Limit.") + wann + " "
                             + _t("Mit weiteren Anbietern unter „Modelle & Keys“ (z. B. Cerebras, SambaNova oder Mistral) hat Flexano mehr Ausweichmöglichkeiten."), kind="limit",
                             retry_in=max(0.0, min(zeiten) - time.time()) if zeiten else None)
    if len(fehler) == 1:
        ref, e = next(iter(fehler.items()))
        return ProviderError(f"{kurzname(ref)}: {str(e)[:300]}", kind=e.kind)
    return ProviderError(_t("Keins der Modelle hat geantwortet:") + " " + " · ".join(f"{kurzname(r)}: {providers.grund(e)}" for r, e in list(fehler.items())[:5]), kind="fehler")


async def llm(models: list[str], messages: list, tools: list | None, emit, purpose: str = "", json_hint: bool = False, *, on_text=None, alle: list | None = None,
              nur_text: bool = False) -> Reply:
    """Fragt die Modelle der Reihe nach, bis eins antwortet.
    on_text:  bekommt die Antwort schon beim Schreiben (None = bisher Gezeigtes verwerfen)
    alle:     auch diese Werkzeuge erkennen, obwohl sie dem Modell nicht beschrieben wurden
    nur_text: jetzt soll es antworten, nicht noch ein Werkzeug benutzen"""
    models = list(dict.fromkeys(models or []))
    tools = list(tools or [])
    namen = {t.name for t in [*tools, *(alle or [])]}
    for versuch in range(3):
        try:
            return await _durchgang(models, messages, tools, namen, emit, purpose, on_text, nur_text)
        except ProviderError as e:
            if FAST_FAIL.get() or versuch == 2:
                raise
            bald = _bald_frei(models, WARTEN_ALLE)
            if not bald and e.kind == "limit" and not versuch and not any((p := providers.pause(r)) and p.exact for r in models):
                bald = (models[0], 20.0)  # am Limit, aber niemand sagt wie lange
            if not bald:
                raise
            await emit({"type": "status", "text": _t("Alle Modelle sind gerade am Limit – in {n} Sekunden geht es weiter", n=round(bald[1]) + 1)})
            await asyncio.sleep(bald[1] + .3)
    raise ProviderError(_t("Kein Modell verfügbar"))  # pragma: no cover


async def ask_json(models: list, system: str, user: str, emit, purpose: str, default: dict) -> dict:
    """Fragt ein Modell nach JSON und repariert die Antwort. Zwei Versuche."""
    msgs = [{"role": "system", "content": system + "\n\nAntworte NUR mit gültigem JSON, ohne Erklärung."},
            {"role": "user", "content": user}]
    for _ in range(2):
        try:
            rep = await llm(models, msgs, None, emit, purpose)
        except ProviderError:
            return default
        used = USED.get()
        if used:
            used[-1]["helper"] = True  # Hilfsaufgabe (Plan, Prüfen …), nicht die Antwort selbst
        objs = [o for o in extract_json_objects(rep.text) if isinstance(o, dict)]
        if objs:
            return next((o for o in objs if set(o) & set(default)), objs[0])
        msgs.append({"role": "assistant", "content": rep.text})
        msgs.append({"role": "user", "content": "Das war kein gültiges JSON. Bitte NUR das JSON-Objekt."})
    return default
