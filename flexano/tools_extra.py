"""Weitere Werkzeuge (werden von tools.py geladen)."""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import re
import time
from datetime import datetime

from . import features, providers, store, zeit
from .i18n import t as _t
from .tools import S, _cut, _int, _limit, _path, tool

# ------------------------------------------------------------------ Bilder
@tool("look_at_image", "vision", "Schaut sich ein Bild an (Datei, z. B. ein Screenshot) und beschreibt es. Mit question gezielt fragen.",
      {"path": S("Bilddatei"), "question": S("Worauf achten? (optional)")}, ["path"])
async def t_look(a, ctx):
    p = _path(a["path"])
    if not p.is_file():
        from . import dateien
        return dateien.fehlt(p) if not p.exists() else f"{p} ist kein Bild, sondern ein Ordner."
    return await features.describe_images([await asyncio.to_thread(features.image_from_file, str(p))], str(a.get("question") or ""))


def _melder(ctx):
    """Zwischenstände („Bild 2 von 4 …“) als Statuszeile im Chat zeigen."""
    async def melden(text: str):
        await ctx.emit({"type": "status", "text": text})
    return melden


@tool("image_generate", "image_generate", "Malt ein Bild nach Beschreibung und speichert es (Galerie). Anbieter automatisch (Pollinations, NVIDIA …; geht einer nicht, übernimmt der nächste). "
      "Beschreibung am besten auf Englisch und detailliert. Mehrere Bilder: nacheinander aufrufen.",
      {"prompt": S("Bildbeschreibung"), "width": S("Breite (Standard 1024)", "integer"), "height": S("Höhe (Standard 1024)", "integer"),
       "provider": S("auto, pollinations, nvidia, gemini, openai oder text_ki (die Text-KI zeichnet selbst als SVG) – nur angeben, wenn der Nutzer es so will")}, ["prompt"])
async def t_img(a, ctx):
    from . import media
    try:
        r = await media.image(a["prompt"], _int(a.get("width"), 1024, 64, 4096), _int(a.get("height"), 1024, 64, 4096), a.get("provider") or "", _melder(ctx))
    except Exception as e:
        return f"Bild konnte nicht erstellt werden: {e}"
    await ctx.emit({"type": "image", "path": r["path"]})
    return f"Bild gespeichert: {r['path']} (über {r['provider']}). Der Nutzer sieht es im Chat und in der Galerie."


@tool("music_create", "media", "Erstellt Musik/ein Lied nach Beschreibung (Stimmung, Stil, Instrumente) und zeigt es an. Anbieter automatisch: "
      "Pollinations (mit Key: echte KI-Musik), sonst schreibt die Text-KI die Noten und Flexano spielt sie selbst (ohne Gesang).",
      {"prompt": S("Beschreibung, z. B. 'fröhlicher Sommer-Pop mit Gitarre'"), "seconds": S("Länge in Sekunden (Standard 30, höchstens 180)", "integer"),
       "provider": S("auto, pollinations_key, gemini (Lyria) oder lokal (Text-KI komponiert) – nur angeben, wenn der Nutzer es so will")}, ["prompt"])
async def t_music(a, ctx):
    from . import media, viewer
    await ctx.emit({"type": "status", "text": _t("Erstelle Musik …")})
    try:
        r = await media.music(a["prompt"], _int(a.get("seconds"), 30, 3, 180), a.get("provider") or "", _melder(ctx))
    except Exception as e:
        return f"Musik konnte nicht erstellt werden: {e}"
    await viewer.show({"path": r["path"], "title": "🎵 " + (r.get("title") or a["prompt"][:60])}, ctx)
    return f"Musik gespeichert: {r['path']} (über {r['provider']}). Wird in der Anzeige/Galerie abgespielt."


@tool("video_create", "media", "Erstellt ein kurzes Video nach Beschreibung und zeigt es an. Anbieter automatisch: Pollinations (mit Key: echte KI-Videos "
      "wie Veo/Wan/Seedance), sonst selbst gemacht: lokal (KI-Bilder mit Kamerafahrten, Untertiteln und Musik) oder text_ki (programmierte Animation, "
      "gut für Erklärvideos, Schrift, Formen, Diagramme).",
      {"prompt": S("Beschreibung des Videos"), "seconds": S("Länge in Sekunden (Standard 8)", "integer"), "provider": S("auto, pollinations_key, lokal (Bilder mit Kamerafahrten) oder text_ki (Animation). Weglassen, wenn nichts davon besser passt")}, ["prompt"])
async def t_video(a, ctx):
    from . import media, viewer
    await ctx.emit({"type": "status", "text": _t("Erstelle Video … (kann einige Minuten dauern)")})
    try:
        r = await media.video(a["prompt"], _int(a.get("seconds"), 8, 2, 120), a.get("provider") or "", _melder(ctx))
    except Exception as e:
        return f"Video konnte nicht erstellt werden: {e}"
    await viewer.show({"path": r["path"], "title": "🎬 " + a["prompt"][:60]}, ctx)
    return f"Video gespeichert: {r['path']} (über {r['provider']}). Wird in der Anzeige/Galerie abgespielt."


# ------------------------------------------------------------------ Wissensbasis
@tool("knowledge_search", "knowledge", "Durchsucht die Wissensbasis (Dokumente, PDFs, Notizen, die der Nutzer hochgeladen hat).",
      {"query": S("Suchbegriffe"), "k": S("Anzahl Treffer (Standard 5)", "integer")}, ["query"])
async def t_ksearch(a, ctx):
    hits = features.knowledge_search(a["query"], _int(a.get("k"), 5, 1, 30))
    if not hits:
        return "Nichts in der Wissensbasis gefunden."
    return _cut("\n\n".join(f"### Aus „{h['name']}“\n{h['content']}" for h in hits), 9000)


@tool("knowledge_add", "knowledge", "Nimmt eine Datei (txt, md, pdf, docx, html, csv …) in die Wissensbasis auf, damit du sie später durchsuchen kannst.",
      {"path": S("Datei")}, ["path"])
async def t_kadd(a, ctx):
    p = _path(a["path"])
    if not p.is_file():
        from . import dateien
        return dateien.fehlt(p) if not p.exists() else f"{p} ist ein Ordner – nimm die Dateien darin einzeln auf."
    return await asyncio.to_thread(features.knowledge_add, p)


# ------------------------------------------------------------------ Rückgängig
@tool("undo", "undo", "Macht Dateiänderungen rückgängig, auch ein ganzes Aufräumen mit organize_files. Ohne id: zeigt die letzten Änderungen. Mit id: stellt diesen Stand wieder her.",
      {"id": S("ID aus der Liste (optional)")})
async def t_undo(a, ctx):
    from . import ordnen
    kid = str(a.get("id") or "").strip()
    if kid.startswith("auf-"):
        return await asyncio.to_thread(ordnen.zurueck, kid)
    if kid:
        return features.checkpoint_restore(kid)
    zeilen = [(c["ts"], f"{c['id']}: {c['path']}") for c in features.checkpoints_list(15)]
    zeilen += [(v["ts"], f"{v['id']}: Aufgeräumt in {', '.join(v['wo'])} ({v['titel']})") for v in ordnen.verlauf(10) if not v["zurueck"]]
    return "\n".join(f"- {text} ({time.strftime('%d.%m. %H:%M', time.localtime(ts))})" for ts, text in sorted(zeilen, reverse=True)) or "Noch nichts, was sich zurücknehmen ließe."


# ------------------------------------------------------------------ Eigene Werkzeuge
@tool("tool_create", "plugins",
      "Baut dir ein NEUES eigenes Werkzeug in Python, wenn dir eins fehlt (z. B. für eine Webseite, ein Dateiformat, eine Berechnung). "
      "code muss eine Funktion `def run(args):` enthalten, die einen Text zurückgibt; args ist ein dict. Nur Standardbibliothek oder "
      "installierte Pakete benutzen. Das Werkzeug heißt danach plugin_<name>.",
      {"name": S("kurzer_name"), "description": S("Was das Werkzeug macht"),
       "parameters": {"type": "object", "description": "JSON-Schema der Argumente, z. B. {\"stadt\": {\"type\": \"string\", \"description\": \"…\"}}"},
       "required": {"type": "array", "items": {"type": "string"}, "description": "Pflicht-Argumente"},
       "code": S("Python-Code mit def run(args): ...")}, ["name", "description", "code"])
async def t_tool_create(a, ctx):
    params = a.get("parameters") or {}
    if isinstance(params, str):
        params = providers.repair_json(params) or {}
    r = features.plugin_create(a["name"], a["description"], params, a.get("required") or [], a["code"])
    await ctx.emit({"type": "learned", "what": "werkzeug", "text": r})
    return r


@tool("tool_list", "plugins", "Zeigt deine selbstgebauten Werkzeuge.", {})
async def t_tool_list(a, ctx):
    ps = features.plugins_all()
    return "\n".join(f"- plugin_{p['name']}: {p.get('description', '')} {'(wartet auf Freigabe)' if not p['approved'] else ''}" for p in ps) or "Noch keine."


def plugin_tools():
    from .tools import Tool
    out = []
    for p in features.plugins_all():
        if not p.get("approved") or p.get("error"):
            continue

        async def fn(args, ctx, _n=p["name"]):
            return await features.plugin_run(_n, args)

        props = p.get("parameters") or {}
        if "properties" in props and props.get("type") == "object":
            schema = {"type": "object", "properties": props["properties"], "required": props.get("required", p.get("required", []))}
        else:
            schema = {"type": "object", "properties": props, "required": p.get("required", [])}
        out.append(Tool(f"plugin_{p['name']}", "plugin", p.get("description", "")[:500], schema, fn, None))
    return out


# ------------------------------------------------------------------ Aufgabenliste
@tool("todo", "todo", "Die Aufgabenliste des Nutzers. action: add (text, due), list (offene, mit all=true auch erledigte), done (id), start (id), edit (id, text und/oder due), "
      "note (id, text), delete (id). Statt id geht auch ein Teil des Textes.",
      {"action": S("add|list|done|start|edit|note|delete", enum=["add", "list", "done", "start", "edit", "note", "delete"]),
       "text": S("Text"), "id": S("Nummer der Aufgabe (oder ein Teil ihres Textes)"), "due": S("Fällig: '24.12.', 'morgen', 'nächster Freitag' oder JJJJ-MM-TT"),
       "all": S("true = auch erledigte zeigen", "boolean")}, ["action"])
async def t_todo(a, ctx):
    act, text, due = a.get("action"), str(a.get("text") or "").strip(), ""
    if str(a.get("due") or "").strip():
        d = zeit.tag(a["due"])
        if d is None:
            return f"Das Datum „{a['due']}“ verstehe ich nicht. Beispiele: 24.12., morgen, nächster Freitag."
        due = d.isoformat()
    if act == "add":
        if not text:
            return "Es fehlt der Text der Aufgabe."
        tid = features.todo_add(text, due)
        return f"Auf die Liste gesetzt (Nr. {tid}){f', fällig {zeit.lang(d)}' if due else ''}."
    if act in ("done", "start", "delete", "note", "edit"):
        want = str(a.get("id") if a.get("id") not in (None, "") else text if act not in ("note", "edit") else "").strip().lstrip("#")
        if not want:
            return "id fehlt."
        items = features.todos()
        hit = [t for t in items if str(t["id"]) == want] or [t for t in items if want.lower() in t["text"].lower() and (t["status"] != "erledigt" or act == "delete")]
        if len(hit) != 1:
            return ("Das passt auf mehrere Aufgaben – nimm die Nummer:\n" if hit else "Diese Aufgabe gibt es nicht. Offen sind:\n") + _todo_lines(hit or [t for t in items if t["status"] != "erledigt"])
        t = hit[0]
        if act == "delete":
            features.todo_delete(t["id"])
        elif act == "note":
            features.todo_set(t["id"], note=text)
        elif act == "edit":
            new = {k: v for k, v in (("text", text), ("due", due)) if v}
            if not new:
                return "Gib text oder due an."
            features.todo_set(t["id"], **new)
        else:
            features.todo_set(t["id"], status="erledigt" if act == "done" else "in_arbeit")
        return {"delete": "Gelöscht", "done": "Erledigt", "start": "Angefangen"}.get(act, "Geändert") + f": {t['text']}"
    items = features.todos()
    done = sum(t["status"] == "erledigt" for t in items)
    if str(a.get("all")).lower() not in ("true", "1", "ja"):
        items = [t for t in items if t["status"] != "erledigt"]
    return (_todo_lines(items) or "Nichts offen.") + (f"\n({done} erledigte nicht gezeigt)" if done and not any(t["status"] == "erledigt" for t in items) else "")


def _todo_lines(items: list[dict]) -> str:
    def due(t):
        d = zeit.tag(t["due"]) if t.get("due") else None
        return f" (fällig {d:%d.%m.%Y}, {zeit.abstand(d)})" if d else f" (fällig {t['due']})" if t.get("due") else ""
    return "\n".join(f"{t['id']}. [{t['status']}] {t['text']}{due(t)}" + (f" – {t['note']}" if t.get("note") else "") for t in items)


# ------------------------------------------------------------------ Wetter (Open-Meteo, kostenlos, ohne Key)
WMO = {0: "klar", 1: "überwiegend klar", 2: "teils bewölkt", 3: "bedeckt", 45: "Nebel", 48: "Reifnebel", 51: "leichter Niesel",
       53: "Niesel", 55: "starker Niesel", 61: "leichter Regen", 63: "Regen", 65: "starker Regen", 66: "gefrierender Regen",
       71: "leichter Schnee", 73: "Schnee", 75: "starker Schnee", 77: "Schneegriesel", 80: "Regenschauer", 81: "Regenschauer",
       82: "heftige Schauer", 85: "Schneeschauer", 86: "Schneeschauer", 95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Gewitter mit Hagel"}


async def _place(name: str) -> dict | None:
    """Ort finden – auch „Freiburg, Deutschland“ oder „Paris, Texas“."""
    c = providers.http()
    first, _, region = str(name).partition(",")
    r = await c.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": first.strip(), "count": 10 if region else 1, "language": "de"}, timeout=15)
    r.raise_for_status()
    hits = r.json().get("results") or []
    want = region.strip().lower()
    return next((h for h in hits if want and any(want in str(h.get(k) or "").lower() for k in ("country", "admin1", "admin2", "country_code"))), hits[0] if hits else None)


@tool("weather", "weather", "Genaue Wettervorhersage für einen Ort (bis 14 Tage) aus echten Wetterdaten, für heute und morgen auch im Tagesverlauf. Besser als Websuche.",
      {"place": S("Ort, z. B. 'Freiburg' oder 'Paris, Texas'"), "days": S("Tage (Standard 3)", "integer")}, ["place"])
async def t_weather(a, ctx):
    c = providers.http()
    days = _int(a.get("days"), 3, 1, 14)
    try:
        loc = await _place(a["place"])
        if not loc:
            return f"Ort „{a['place']}“ nicht gefunden."
        r = await c.get("https://api.open-meteo.com/v1/forecast", timeout=15, params={
            "latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto", "forecast_days": days,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
            "hourly": "temperature_2m,precipitation_probability,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max,sunrise,sunset"})
        r.raise_for_status()
        w = r.json()
    except Exception as e:
        return f"Der Wetterdienst ist gerade nicht erreichbar ({str(e)[:120] or type(e).__name__})."
    cur, d, h = w["current"], w["daily"], w.get("hourly") or {}
    lines = [f"Wetter für {', '.join(x for x in (loc['name'], loc.get('admin1'), loc.get('country')) if x)} – Quelle: Open-Meteo",
             f"Jetzt: {cur['temperature_2m']} °C (gefühlt {cur['apparent_temperature']} °C), {WMO.get(cur['weather_code'], cur['weather_code'])}, "
             f"Wind {cur['wind_speed_10m']} km/h, Luftfeuchte {cur['relative_humidity_2m']} %"]
    for i, day in enumerate(d["time"]):
        dt = datetime.fromisoformat(day)
        lines.append(f"{zeit.TAGE[dt.weekday()]}, {dt:%d.%m.}: {WMO.get(d['weather_code'][i], d['weather_code'][i])}, {d['temperature_2m_min'][i]}–{d['temperature_2m_max'][i]} °C, "
                     f"Regen {d['precipitation_probability_max'][i]} % ({d['precipitation_sum'][i]} mm), Wind bis {d['wind_speed_10m_max'][i]} km/h, "
                     f"Sonne {d['sunrise'][i][-5:]}–{d['sunset'][i][-5:]}")
        if i < 2 and h.get("time"):  # Tagesverlauf: alle drei Stunden, nur was noch kommt
            steps = [(t[-5:], j) for j, t in enumerate(h["time"]) if t.startswith(day) and int(t[-5:-3]) % 3 == 0 and int(t[-5:-3]) >= 6 and t >= cur["time"][:13]]
            if steps:
                lines.append("  Verlauf: " + " · ".join(f"{t} {round(h['temperature_2m'][j])}° {WMO.get(h['weather_code'][j], '')}"
                                                        + (f" ({h['precipitation_probability'][j]} % Regen)" if h["precipitation_probability"][j] else "") for t, j in steps))
    return "\n".join(lines)


# ------------------------------------------------------------------ Wikipedia
@tool("wikipedia", "wikipedia", "Schlägt in Wikipedia nach (deutsch, sonst englisch): Einleitung des passenden Artikels, mit full=true der ganze Artikel.",
      {"topic": S("Thema"), "lang": S("Sprache, Standard de"), "full": S("true = ganzer Artikel (optional)", "boolean")}, ["topic"])
async def t_wiki(a, ctx):
    c = providers.http()
    lang = str(a.get("lang") or "de").lower()
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2,10})?", lang):  # landet in der Adresse
        lang = "de"
    full = str(a.get("full")).lower() in ("true", "1", "ja")
    err = ""
    for lg in dict.fromkeys((lang, "en")):
        try:
            r = await c.get(f"https://{lg}.wikipedia.org/w/api.php", headers={"User-Agent": "Flexano/2"}, timeout=15, params={
                "action": "query", "generator": "search", "gsrsearch": str(a["topic"])[:280], "gsrlimit": 1 if full else 4, "prop": "extracts|info", "inprop": "url",
                "explaintext": 1, **({} if full else {"exintro": 1, "exlimit": "max"}), "format": "json", "redirects": 1})
            r.raise_for_status()
            pages = sorted((r.json().get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
        except Exception as e:
            err = str(e)[:120] or type(e).__name__
            continue
        pages = [p for p in pages if p.get("extract")]
        if pages:
            p = next((p for p in pages if p["title"].lower() == str(a["topic"]).strip().lower()), pages[0])
            more = [q["title"] for q in pages if q is not p]
            return features.untrusted(f"# {p['title']}\n{_cut(p['extract'], _limit() * (3 if full else 1))}\nQuelle: {p.get('fullurl', '')}"
                                      + (f"\nAuch gefunden: {', '.join(more)}" if more else ""), "Wikipedia")
    return f"Wikipedia ist gerade nicht erreichbar ({err})." if err else "Kein Artikel gefunden."


# ------------------------------------------------------------------ Benachrichtigen (alle Kanäle)
@tool("notify_user", "notify", "Schickt dem Nutzer eine PUSH-NACHRICHT: am PC (Dashboard/System-Meldung) und aufs Handy über seine Kanäle "
      "(ntfy, Telegram, …). Nutze das, wenn der Nutzer sagt „schick mir eine Push/Nachricht, wenn …“ oder etwas Wichtiges passiert.",
      {"text": S("Nachricht (kurz)"), "title": S("Überschrift (optional)"), "channel": S("Nur dieser Kanal (optional)")}, ["text"])
async def t_notify(a, ctx):
    from . import channels, push
    if a.get("channel"):
        return await channels.notify(a["text"], a.get("channel"))
    where = await push.send(a.get("title") or "🔔 Flexano", a["text"], "manual")
    return ("Push geschickt an: " + where) if where else "Push konnte nirgends angezeigt werden (kein Dashboard offen, kein Handy-Kanal eingerichtet)."


@tool("call_user", "notify", "RUFT DEN NUTZER AN: klingelt am PC und auf dem Handy (Telegram, ntfy …); er nimmt mit einem Tipp an und ihr redet per Stimme. "
      "Nutze das, wenn der Nutzer sagt „ruf mich an (wenn …)“ oder bei etwas wirklich Dringendem. Sag im Grund kurz, worum es geht.",
      {"reason": S("Worum geht es? (wird beim Klingeln angezeigt und zur Begrüßung gesagt)")}, ["reason"])
async def t_call_user(a, ctx):
    from . import call
    r = await call.start(a["reason"], source="flexano", ring=True)
    return "Es klingelt beim Nutzer (PC und Handy)." + (f" Hinweis: {r['hint']}" if r.get("hint") else "") + \
        " Er nimmt über den Link an; das Gespräch läuft dann per Stimme auf der Anruf-Seite."


@tool("extension_create", "plugins",
      "Baut eine ERWEITERUNG für Flexano (mächtiger als tool_create): kann Werkzeuge, Hooks (Nachrichten/Antworten/Werkzeuge verändern), "
      "Hintergrund-Aufgaben, eigene Chat-Kanäle und eine eigene Dashboard-Seite mitbringen. Beschreibe genau, was sie können soll – "
      "der Code wird automatisch geschrieben. Der Nutzer muss die Erweiterung danach im Dashboard (Werkstatt) freigeben. "
      "MEIST BESSER: feature_build – das testet, bessert selbst nach und schaltet nach Rückfrage ohne Neustart ein.",
      {"name": S("kurzer-name"), "description": S("Was die Erweiterung genau tun soll")}, ["name", "description"])
async def t_ext_create(a, ctx):
    from . import devkit, extensions
    if (extensions.EXT_DIR / extensions.slug(a["name"])).exists():
        return f"Eine Erweiterung „{extensions.slug(a['name'])}“ gibt es schon. Zum Ändern nimm feature_build mit name={extensions.slug(a['name'])} – sonst wähle einen anderen Namen."
    await ctx.emit({"type": "status", "text": _t("Schreibe die Erweiterung …")})
    res = await devkit.generate("extension", a["description"])
    if not res.get("files", {}).get("main.py"):
        return "Die Erweiterung konnte nicht erzeugt werden: " + res.get("warning", "unbekannter Fehler")
    name = extensions.save_files(a["name"], res["files"], by_agent=True)
    await ctx.emit({"type": "learned", "what": "werkzeug", "text": f"Erweiterung „{name}“ gebaut – wartet auf Freigabe"})
    return (f"Erweiterung „{name}“ wurde gebaut ({', '.join(res['files'])})" + (f" – Hinweis: {res['warning']}" if res.get("warning") else "") +
            ". Der Nutzer muss sie im Dashboard unter „Werkstatt“ ansehen und einschalten.")


# ------------------------------------------------------------------ Eigener Browser
@tool("browser", "browser",
      "Flexanos EIGENER Browser (echtes Chrome, eigenes Profil) – für Seiten mit Klicks, Formularen, Logins, JavaScript. "
      "Ablauf: open (url) → du bekommst nummerierte Bedienelemente [N] und den Text → click (ref) / fill (mehrere Felder auf einmal: fields) / type (ref, text, enter) / select (ref, text) / "
      "press (key) / scroll (direction) / hover (ref) / back / find (text: sucht auf der ganzen Seite) / text (ganzer Text) / look (ansehen lassen) / screenshot und pdf (dem Nutzer zeigen) / "
      "upload (ref, path) / wait (seconds oder text) / tabs / tab (ref) / close_tab / close. Cookie-Hinweise lehnt er selbst ab. "
      "Für reines Lesen ist web_fetch schneller. Der Nutzer sieht alles live und kann eingreifen.",
      {"action": S("Aktion", enum=["open", "snapshot", "click", "fill", "type", "select", "press", "scroll", "hover", "back", "forward", "reload", "find", "text",
                                   "look", "screenshot", "pdf", "upload", "wait", "tabs", "tab", "close_tab", "close"]),
       "url": S("Adresse (bei open)"), "ref": S("Nummer des Elements [N] oder Tab-Nummer", t="integer"),
       "text": S("Text zum Tippen / Suchbegriff bei find / Frage bei look / Option bei select / worauf wait wartet"),
       "fields": {"type": "object", "description": "Bei fill: {\"Nummer\": \"Inhalt\"}, Kästchen mit true/false", "additionalProperties": {"type": ["string", "boolean", "number"]}},
       "enter": S("Danach Enter drücken (type, fill)", t="boolean"), "key": S("Taste bei press, z. B. Enter, Escape, Tab, Control+A"),
       "direction": S("up, down, top oder bottom (bei scroll)"), "path": S("Datei (bei upload)"), "seconds": S("Sekunden (bei wait)", t="number"),
       "ok": S("Bei click: die Rückfrage der Seite („Wirklich löschen?“) mit OK beantworten", t="boolean"),
       "new_tab": S("Im neuen Tab öffnen", t="boolean"), "full_page": S("Ganze Seite fotografieren", t="boolean")}, ["action"])
async def t_browser(a, ctx):
    from . import browser
    try:
        return await browser.act(a, ctx)
    except Exception as e:
        return f"Browser-Fehler: {str(e)[:300]}"


# ------------------------------------------------------------------ Anzeige
@tool("show", "show",
      "Zeigt dem Nutzer etwas im Dashboard (🖼️ Anzeige): Bilder, Videos, Audio, PDF, Word/Excel/PowerPoint, Tabellen (CSV), "
      "Markdown, Code, Ordner, Webseiten, eigenes HTML (z. B. Diagramm, Mini-App) und 3D-Modelle (GLB, GLTF, OBJ, STL, PLY, FBX, 3MF, DAE) zum Drehen. "
      "Schreibt der Nutzer über Telegram, Discord, E-Mail …, kommt die Datei auch dort an. Nutze es, wenn der Nutzer etwas SEHEN soll.",
      {"path": S("Datei oder Ordner (oder Link)"), "html": S("Eigenes HTML statt Datei"), "url": S("Webseite"),
       "title": S("Überschrift"), "note": S("Kurze Erklärung dazu")})
async def t_show(a, ctx):
    from . import viewer
    if not (a.get("path") or a.get("html") or a.get("url")):
        return "Gib path, url oder html an."
    try:
        return await viewer.show(a, ctx)
    except Exception as e:
        return f"Konnte nicht zeigen: {e}"


# ------------------------------------------------------------------ Jedes Programm
@tool("open_with", "apps",
      "Arbeitet mit allen installierten Programmen: open (Datei/Link mit Standard- oder bestimmtem Programm öffnen, z. B. app='GIMP'), "
      "which (welche Programme können diese Datei öffnen?), start (Programm starten), list (installierte Programme, app=Suchwort).",
      {"action": S("Aktion", enum=["open", "which", "start", "list"]), "path": S("Datei oder Link"), "app": S("Programmname (optional)")},
      approval=lambda a: _apps().heikel(a))
async def t_open_with(a, ctx):
    return await _apps().tool(a)


def _apps():
    from . import apps
    return apps


# ------------------------------------------------------------------ Rückfrage
@tool("ask_user", "ask",
      "Fragt den Nutzer und WARTET auf seine Antwort (Knöpfe im Dashboard und auf Telegram). Nur für Entscheidungen, die wirklich "
      "beim Nutzer liegen (Geschmack, Geld, Konto, mehrere gleich gute Wege, fehlende Angaben) – nicht für Kleinigkeiten, die du selbst "
      "sinnvoll entscheiden kannst. Gib wenn möglich 2–5 kurze Antwort-Möglichkeiten an.",
      {"question": S("Die Frage"), "options": {"type": "array", "items": {"type": "string"}, "description": "Antwort-Möglichkeiten (optional)"},
       "multi": S("Mehrere Antworten erlaubt", t="boolean")}, ["question"])
async def t_ask_user(a, ctx):
    if not ctx.ask:
        return "Rückfragen gehen hier nicht (Sub-Agent oder Automatik). Entscheide selbst sinnvoll und schreib dazu, was du angenommen hast."
    ans = await ctx.ask(a.get("question", ""), a.get("options") or [], bool(a.get("multi")))
    if ans is None:
        return "Keine Antwort bekommen. Entscheide selbst sinnvoll und sag dem Nutzer am Ende, was du angenommen hast."
    if not ans:
        return "Der Nutzer hat die Frage übersprungen – entscheide selbst sinnvoll."
    return f"Antwort des Nutzers: {ans}"


# ------------------------------------------------------------------ Tresor
@tool("secret_list", "vault", "Zeigt die NAMEN der Geheimnisse im Tresor (nie die Werte). Benutzen mit {{tresor:NAME}} in Werkzeug-Argumenten.", {})
async def t_secret_list(a, ctx):
    from . import vault
    items = vault.listing()
    if not items:
        return "Der Tresor ist leer. Mit secret_request kannst du den Nutzer um ein Geheimnis bitten."
    return "Im Tresor (benutzen mit {{tresor:NAME}}):\n" + "\n".join(f"- {x['name']} ({x.get('kind', '')})" + (f" – {x['note']}" if x.get("note") else "") for x in items)


@tool("secret_request", "vault",
      "Bittet den Nutzer, ein Geheimnis (Passwort, API-Key, Login) sicher in den Tresor zu legen. Im Dashboard verwandelt sich dafür das "
      "Eingabefeld in ein sicheres Feld. Du bekommst NIE den Wert, nur den Platzhalter {{tresor:NAME}} zum Benutzen.",
      {"name": S("Kurzer Name, z. B. 'Shop Passwort' oder 'OpenWeather API-Key'"), "why": S("Wofür du es brauchst (1 Satz)"),
       "kind": S("passwort, apikey, login oder sonstiges")}, ["name"])
async def t_secret_request(a, ctx):
    from . import vault
    name = (a.get("name") or "Geheimnis").strip()[:80]
    if vault._norm(name) in {vault._norm(n) for n in vault.names()} and not a.get("replace"):
        return f"Ist schon im Tresor. Benutze {{{{tresor:{name}}}}}."
    if not ctx.ask:
        return "Hier kann ich nicht nachfragen. Bitte den Nutzer, es im Dashboard unter „Tresor“ einzutragen."
    ans = await ctx.ask(f"🔐 Flexano braucht „{name}“" + (f" – {a['why']}" if a.get("why") else ""), [], False,
                        {"name": name, "kind": a.get("kind") or "passwort", "why": a.get("why") or ""})
    if not ans:
        return "Der Nutzer hat das Geheimnis nicht gegeben. Mach ohne weiter oder erkläre, was fehlt."
    return f"Der Nutzer hat es in den Tresor gelegt. Benutze jetzt {{{{tresor:{name}}}}} (der echte Wert wird automatisch eingesetzt)."


# ------------------------------------------------------------------ Kalender
async def _calendar_changed():
    """Offene Kalender-Seiten auffrischen."""
    try:
        from .server import broadcast
        await broadcast({"type": "calendar_changed"})
    except Exception:
        swallowed()


@tool("calendar", "calendar",
      "Kalender des Nutzers: list (Termine im Zeitraum, from/to oder days), add (title, start 'YYYY-MM-DD HH:MM', end, all_day, kind, notes, "
      "remind_min, repeat daily/weekly/monthly/yearly, pause_auto = Automatik pausieren z. B. bei Urlaub), update (id + Felder), delete (id), "
      "free (freie Zeiten an einem Tag: date). Trag Termine ein, die der Nutzer nennt.",
      {"action": S("Aktion", enum=["list", "add", "update", "delete", "free"]), "id": S("Eintrag-ID"), "title": S("Titel"),
       "start": S("Beginn 'YYYY-MM-DD HH:MM' oder in Worten: 'morgen um 9' (ganztägig: 'YYYY-MM-DD')"), "end": S("Ende"), "all_day": S("ganztägig", t="boolean"),
       "kind": S("termin, erinnerung, urlaub, fokus, geburtstag, aufgabe"), "notes": S("Notizen"), "remind_min": S("Minuten vorher erinnern", t="integer"),
       "repeat": S("daily, weekly, monthly, yearly"), "pause_auto": S("Automatik pausieren", t="boolean"), "days": S("Tage ab heute (bei list)", t="integer"),
       "from": S("von (bei list)"), "to": S("bis (bei list)"), "date": S("Tag (bei free)")}, ["action"])
async def t_calendar(a, ctx):
    from . import kalender as K
    from datetime import datetime as _dt
    act = a.get("action")
    try:
        if act == "add":
            if not a.get("start"):
                return "Es fehlt der Beginn (start), z. B. '2026-12-24 14:00' oder 'morgen um 9'."
            e = K.save({**{k: v for k, v in a.items() if k != "id"}, "source": "flexano"})
            await _calendar_changed()
            return f"Eingetragen (ID {e['id']}): {K.fmt(e)}"
        if act == "update":
            old = K.get(a.get("id", ""))
            if not old:
                return "Eintrag nicht gefunden."
            merged = {**old, **{k: v for k, v in a.items() if v not in (None, "") and k != "action"}}
            if a.get("start") and not a.get("end"):  # verschieben: die Dauer bleibt
                merged["end"] = K._ts(a["start"]) + (old["end"] - old["start"])
            e = K.save(merged)
            await _calendar_changed()
            return f"Geändert: {K.fmt(e)}"
        if act == "delete":
            old = K.get(a.get("id", ""))
            if not old:
                return "Eintrag nicht gefunden – mit list die ID nachsehen."
            K.delete(old["id"])
            await _calendar_changed()
            return f"Gelöscht: {K.fmt(old)}"
        if act == "free":
            day = a.get("date") or _dt.now().strftime("%Y-%m-%d")
            free = K.free_slots(day)
            return f"Frei am {zeit.lang(_dt.fromtimestamp(K._ts(day)).date())} (8–20 Uhr): " + (", ".join(f"{_dt.fromtimestamp(x).strftime('%H:%M')}–{_dt.fromtimestamp(y).strftime('%H:%M')}" for x, y in free) or "nichts frei")
        # list
        a0 = K._ts(a["from"]) if a.get("from") else time.time() - 3600
        a1 = K._ts(a["to"]) if a.get("to") else a0 + _int(a.get("days"), 7, 1, 3660) * 86400
        if a.get("to") and not zeit.uhrzeit(a["to"]):
            a1 += 86400 - 1  # „bis Freitag“ schließt den Freitag ein
        evs = K.between(a0, a1)
        jobs = K.jobs_between(a0, a1)[:20]
        out = ["Termine:"] + [f"- [{e['id']}] {K.fmt(e)}" for e in evs] if evs else ["Keine Termine in dem Zeitraum."]
        if jobs:
            out += ["Automatik:"] + [f"- {zeit.wann(j['start'])} · {j['title']}" for j in jobs]
        return "\n".join(out)
    except ValueError as e:
        return str(e)


# ------------------------------------------------------------------ Wenn-dann-Merker (wie „standing intents“ bei OpenClaw)
store.q("CREATE TABLE IF NOT EXISTS intents(id TEXT PRIMARY KEY, trigger TEXT, action TEXT, once INTEGER, created REAL, fired INTEGER DEFAULT 0, last REAL DEFAULT 0)")


def _kommt_vor(wort: str, text: str) -> bool:
    """Als Wort, nicht mitten in einem anderen: „Auto“ greift bei „Autos“, aber nicht bei „automatisch“. Lange Wörter auch am Anfang („Steuer“ → „Steuererklärung“)."""
    ende = r"\w*" if len(wort) >= 5 else r"\w{0,2}"
    return bool(re.search(rf"(?<!\w){re.escape(wort)}{ende}(?!\w)", text, re.I))


def intents_matching(text: str) -> list[dict]:
    out = []
    for it in store.q("SELECT * FROM intents"):
        if any(_kommt_vor(w.strip(), text or "") for w in it["trigger"].split(",") if w.strip()):
            out.append(it)
    return out


def intents_fired(ids: list):
    for i in ids:
        it = store.q("SELECT * FROM intents WHERE id=?", (i,), one=True)
        if not it:
            continue
        if it["once"]:
            store.q("DELETE FROM intents WHERE id=?", (i,))
        else:
            store.q("UPDATE intents SET fired=fired+1, last=? WHERE id=?", (time.time(), i))


@tool("intent", "intents",
      "Wenn-dann-Merker: merkt sich eine Aufgabe für einen bestimmten ANLASS (nicht für eine Uhrzeit – dafür calendar/schedule). "
      "z. B. 'Wenn ich Steuer erwähne, erinnere mich an den Beleg vom Zahnarzt'. action: add (trigger = Stichworte mit Komma, todo = was dann tun, once), list, delete (id).",
      {"action": S("add, list oder delete", enum=["add", "list", "delete"]), "trigger": S("Stichworte, bei denen es greift (Komma-getrennt)"),
       "todo": S("Was dann zu tun/zu sagen ist"), "once": S("Nur einmal (Standard ja)", t="boolean"), "id": S("ID zum Löschen")}, ["action"])
async def t_intent(a, ctx):
    import uuid as _u
    act = a.get("action")
    if act == "add":
        if not a.get("trigger") or not a.get("todo"):
            return "trigger und todo sind nötig."
        iid = _u.uuid4().hex[:8]
        store.q("INSERT INTO intents(id,trigger,action,once,created) VALUES(?,?,?,?,?)", (iid, a["trigger"][:200], a["todo"][:600], 0 if a.get("once") is False else 1, time.time()))
        return f"Gemerkt (ID {iid}): Wenn „{a['trigger']}“ vorkommt → {a['todo']}"
    if act == "delete":
        store.q("DELETE FROM intents WHERE id=?", (a.get("id", ""),))
        return "Gelöscht."
    rows = store.q("SELECT * FROM intents ORDER BY created DESC")
    return "\n".join(f"- [{r['id']}] wenn „{r['trigger']}“ → {r['action']}{' (einmalig)' if r['once'] else ''}" for r in rows) or "Keine Wenn-dann-Merker."


# ------------------------------------------------------------------ Der komplette PC
def _pc_approval(a):
    from . import pc
    return pc.approval(a)


@tool("pc", "system",
      "Steuert den kompletten PC wie ein Mitarbeiter: "
      "devices (alle Geräte & Systemzustand), battery, volume (value +10/-10/50/mute/unmute), mic (ebenso), audio_outputs, audio_output (value=Ausgang), "
      "brightness (value 70 oder +10/-10), wifi_status, wifi_list, wifi (value on/off/disconnect ODER target=SSID + text=Passwort/{{tresor:…}}), "
      "bluetooth_status, bluetooth_list, bluetooth (value on/off/connect/disconnect/pair/remove, target=Gerät), monitors, monitor_set (value=xrandr-Argumente), lock, "
      "power (value suspend/reboot/shutdown/logout/screen_off), windows, focus/close_window/maximize/minimize (target=Fenstertitel), processes, "
      "kill (target=genauer Name/PID; value=hart erzwingt), look (Bildschirm ansehen + Koordinaten, text=Frage), screenshot, click/double/move (x,y, button), scroll (value up/down, amount), "
      "type (text tippen, auch Umlaute), key (value z. B. ctrl+s, alt+tab, enter; mehrere mit Leerzeichen: ctrl+a delete), media (value play/next/prev), camera (Foto), record (value=Sekunden, Mikrofon → Text), "
      "printers, print (target=Datei, amount=Anzahl), settings_get/settings_set (gsettings, value='schema key wert'), install (value=Paket; Flatpak-IDs mit Punkten), "
      "admin (text=Befehl mit Admin-Rechten). Für Programme öffnen: open_with. Für Bedienen fremder Programme: erst look, dann click/type/key.",
      {"action": S("Aktion"), "value": S("Wert (je nach Aktion)"), "target": S("Ziel (Fenster, Gerät, SSID, Datei …)"), "text": S("Text / Frage / Befehl"),
       "x": S("x-Koordinate", t="integer"), "y": S("y-Koordinate", t="integer"), "button": S("Maustaste 1=links 3=rechts", t="integer"),
       "amount": S("Scroll-Schritte bzw. Anzahl Ausdrucke", t="integer")}, ["action"], _pc_approval)
async def t_pc(a, ctx):
    from . import pc
    return await pc.act(a, ctx)
