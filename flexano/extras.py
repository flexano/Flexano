"""Extra-Funktionen: Bereiche, die nicht jeder braucht (3D-Werkstatt, Fernseher, GitHub …) – mit Schalter an/aus.

Aus heißt: kein Punkt im Menü, und die KI bekommt die Werkzeuge dazu nicht (weniger Ballast = schneller und treffsicherer).
Gelöscht wird dabei nie etwas. Neue Installationen starten schlank; wer etwas schon benutzt, behält es automatisch.
Einstellung: extras.<id> = true/false (null = noch nicht entschieden → beim ersten Mal automatisch bestimmt).
"""
from __future__ import annotations

from pathlib import Path

from .config import DATA, settings
from .fehler import swallowed
from .tools import S, TOOLS, tool

# id = Name der Seite im Dashboard. „tools“ leer = nur der Menü-Punkt, die Funktion selbst gehört zum Kern.
EXTRAS: dict[str, dict] = {
    "projekte": {"title": "Projekte", "desc": "Webseiten, Spiele und kleine Programme bauen lassen",
                 "tools": ("project_build", "project_list", "project_run", "project_export", "project_rollback", "project_publish")},
    "gallery": {"title": "Galerie & Medien", "desc": "Musik und Videos erstellen, eigene Medien bearbeiten",
                "tools": ("music_create", "video_create", "media_edit", "media_info")},
    "werkstatt3d": {"title": "3D-Werkstatt", "desc": "3D-Modelle beschreiben und bauen lassen, auch für den 3D-Drucker",
                    "tools": ("model3d_create", "model3d_list", "model3d_convert", "model3d_rollback")},
    "tv": {"title": "Fernseher", "desc": "Fire TV und Android TV steuern, „Mach Netflix an“", "tools": ("adb",)},
    "github": {"title": "GitHub", "desc": "Issues, Pull-Requests und rote Builds im Blick", "tools": ("github",)},
    "agents": {"title": "Team", "desc": "Eigene Agenten mit festen Rollen anlegen", "tools": ("agent_list", "agent_create")},
    "live": {"title": "Live-Steuerung", "desc": "Sag, was du willst, und schau zu, wie Flexano deinen Bildschirm bedient oder dir zeigt, wo du klicken musst",
             "tools": ("live_control",)},
    "plan": {"title": "Plan & Regeln", "desc": "Arbeitsplan, den Flexano selbstständig abarbeitet", "tools": ()},
    "browser": {"title": "Browser", "desc": "Flexano live beim Surfen zusehen und eingreifen", "tools": ()},
    "show": {"title": "Anzeige", "desc": "Alles, was Flexano dir gezeigt hat, an einem Ort", "tools": ()},
}
_BY_TOOL = {t: k for k, v in EXTRAS.items() for t in v["tools"]}


def _has(folder: Path, pattern: str) -> bool:
    return folder.is_dir() and next(folder.glob(pattern), None) is not None


def _in_use(key: str) -> bool:
    """Wird das schon benutzt? Dann bleibt es nach dem Update an (es soll nichts verschwinden)."""
    work = Path(settings.get("tools.workdir")).expanduser()
    if key == "projekte":
        return _has(work / "Projekte", "*/projekt.json")
    if key == "gallery":
        from .media import gallery
        return bool(gallery())
    if key == "werkstatt3d":
        return _has(work / "3D-Modelle", "*/modell.json")
    if key == "tv":
        return bool(settings.get("tv.device"))
    if key == "github":
        return bool(settings.secret("github_token"))
    if key == "agents":
        from .store import AGENTS_DIR, DEFAULT_AGENTS, agents_all
        return AGENTS_DIR.is_dir() and any(a.get("name") not in DEFAULT_AGENTS for a in agents_all(create_defaults=False))
    if key == "plan":
        from .plan import PLAN, RULES
        return bool(settings.get("plan.enabled")) or any(f.exists() and f.read_text("utf-8").strip() for f in (RULES, PLAN))
    if key == "show":
        from .viewer import FILE
        return FILE.exists()
    if key == "browser":
        return (DATA / "browser-profile").exists()
    return False


def enabled(key: str) -> bool:
    if key not in EXTRAS:
        return True
    v = settings.get(f"extras.{key}")
    if v is None:
        try:
            v = _in_use(key)
        except Exception:
            swallowed()
            v = True  # im Zweifel nichts wegnehmen
        settings.set(f"extras.{key}", v)
    return bool(v)


def set_enabled(key: str, on: bool) -> None:
    if key not in EXTRAS:
        raise KeyError(key)
    settings.set(f"extras.{key}", bool(on))


def status() -> dict[str, bool]:
    return {k: enabled(k) for k in EXTRAS}


def listing() -> list[dict]:
    return [{"id": k, "title": v["title"], "desc": v["desc"], "enabled": enabled(k)} for k, v in EXTRAS.items()]


def is_extra(name: str) -> bool:
    return name in _BY_TOOL


def tool_off(name: str) -> str:
    """Gehört das Werkzeug zu einer ausgeschalteten Extra-Funktion? Dann deren Name, sonst ''."""
    key = _BY_TOOL.get(name)
    return key if key and not enabled(key) else ""


def off_message(name: str) -> str:
    key = tool_off(name)
    return (f"„{EXTRAS[key]['title']}“ ist eine Extra-Funktion und gerade ausgeschaltet. Einschalten: Werkzeug extra_feature mit id={key} "
            "(der Nutzer wird gefragt) – oder der Nutzer macht es selbst unter Einstellungen → Extra-Funktionen.") if key else ""


def for_prompt() -> str:
    """Kurzer Hinweis für die KI, was es noch gäbe."""
    off = [f"{k} ({v['desc']})" for k, v in EXTRAS.items() if v["tools"] and not enabled(k)]
    return ("- Ausgeschaltete Extra-Funktionen: " + "; ".join(off) + ". Braucht der Nutzer eine davon wirklich → `extra_feature` mit der id "
            "(er wird gefragt). Sonst nicht erwähnen.") if off else ""


@tool("extra_feature", "ask", "Schaltet eine ausgeschaltete Extra-Funktion von Flexano ein (der Nutzer wird vorher gefragt). "
                              "Nur, wenn der Nutzer gerade etwas will, das sie braucht. Danach stehen ihre Werkzeuge sofort bereit.",
      {"id": S("Welche Extra-Funktion", enum=list(EXTRAS))}, ["id"],
      lambda a: f"Extra-Funktion einschalten: {EXTRAS.get(str(a.get('id')), {}).get('title', a.get('id'))}")
async def t_extra_feature(a, ctx):
    key = str(a["id"])
    if key not in EXTRAS:
        return "Gibt es nicht. Möglich: " + ", ".join(EXTRAS)
    if enabled(key):
        return f"„{EXTRAS[key]['title']}“ ist schon an."
    set_enabled(key, True)
    ctx.stats["tools_changed"] = True  # die laufende Aufgabe bekommt die neuen Werkzeuge gleich dazu
    await ctx.emit({"type": "extras", "status": status()})
    return f"„{EXTRAS[key]['title']}“ ist jetzt an (auch im Menü). Mach mit der Aufgabe weiter."


TOOLS["extra_feature"].force_ask = True
