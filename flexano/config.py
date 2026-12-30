"""Einstellungen und API-Keys.

Deine Daten liegen getrennt vom Programm in ~/.flexano (änderbar mit FLEXANO_HOME):
  settings.json  = alle Einstellungen (im Dashboard änderbar)
  secrets.json   = API-Keys und Tokens (nur für dich lesbar, chmod 600)
  skills/, memory/, workspace/, flexano.db … = Gelerntes, Gedächtnis, Arbeitsordner, Chats
So kann man das Programm aktualisieren oder neu installieren, ohne dass etwas verloren geht.
"""
from __future__ import annotations
from .fehler import swallowed

import copy
import json
import os
import threading
import time
from pathlib import Path

from . import ablage, i18n as _i18n

ROOT = Path(__file__).resolve().parent.parent  # Programm-Ordner
PKG = Path(__file__).resolve().parent


def _langer_name(p: Path) -> Path:
    """Windows kürzt Ordnernamen manchmal ab (C:\\Users\\MAXMUS~1). Nur mit dem vollen Namen passen später alle Vergleiche."""
    if os.name != "nt" or "~" not in str(p):
        return p
    import ctypes
    for da in (p, *p.parents):  # den Datenordner selbst gibt es beim ersten Start noch nicht
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetLongPathNameW(str(da), buf, len(buf)):
            return Path(buf.value) / p.relative_to(da)
    return p


DATA = _langer_name(Path(os.environ.get("FLEXANO_HOME") or (Path.home() / ".flexano")).expanduser())
SKILLS_DIR = Path(os.environ.get("FLEXANO_SKILLS") or (DATA / "skills")).expanduser()
WORKSPACE = DATA / "workspace"
SETTINGS_FILE = DATA / "settings.json"
SECRETS_FILE = DATA / "secrets.json"


def pip_args() -> list[str]:
    """Pakete installieren: requirements.txt, dazu feste, geprüfte Versionen aus constraints.txt (falls vorhanden)."""
    args = ["-r", str(ROOT / "requirements.txt")]
    if (ROOT / "constraints.txt").exists():
        args += ["-c", str(ROOT / "constraints.txt")]
    return args


def _move_old_data():
    """Früher lagen die Daten im Programm-Ordner (data/, skills/). Einmalig nach ~/.flexano umziehen."""
    import shutil
    old, old_sk = ROOT / "data", ROOT / "skills"
    if os.environ.get("FLEXANO_HOME") or old.is_symlink() or not (old / "settings.json").exists() or (DATA / "settings.json").exists():
        return
    DATA.parent.mkdir(parents=True, exist_ok=True)
    if DATA.exists() and not any(DATA.iterdir()):
        DATA.rmdir()
    shutil.move(str(old), str(DATA))
    if old_sk.is_dir() and not old_sk.is_symlink():
        (DATA / "skills").mkdir(exist_ok=True)
        for p in old_sk.iterdir():
            if not (DATA / "skills" / p.name).exists():
                shutil.move(str(p), str(DATA / "skills" / p.name))
        shutil.rmtree(old_sk, ignore_errors=True)
    # alte Pfade in den Einstellungen anpassen
    try:
        f = DATA / "settings.json"
        f.write_text(f.read_text().replace(str(old), str(DATA)))
    except Exception:
        swallowed()
    print(f"  📦 Deine Daten sind umgezogen: {old} → {DATA}")


def _say(msg: str) -> None:
    """Hinweis ausgeben – auch in Konsolen ohne UTF-8 (sonst bricht der Start an einem Emoji ab)."""
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"))
        except Exception:
            swallowed()


def _adopt_old_name():
    """Flexano hieß früher FlexPlus (Daten in ~/.flexplus). Einmalig eine KOPIE nach ~/.flexano anlegen –
    der alte Ordner bleibt unangetastet, falls die alte Version noch installiert ist."""
    import shutil
    old = Path.home() / ".flexplus"
    if os.environ.get("FLEXANO_HOME") or not (old / "settings.json").exists() or (DATA / "settings.json").exists():
        return
    try:
        if DATA.exists() and not any(DATA.iterdir()):
            DATA.rmdir()
        shutil.copytree(old, DATA, symlinks=True, ignore=shutil.ignore_patterns("*.pid", "logs"))
        for p in DATA.glob("flexplus.db*"):
            p.rename(p.with_name(p.name.replace("flexplus", "flexano", 1)))
        f = DATA / "settings.json"
        data = json.loads(f.read_text(encoding="utf-8") or "{}")
        if (data.get("general") or {}).get("name") == "FlexPlus":
            data["general"]["name"] = "Flexano"
        txt = json.dumps(data, ensure_ascii=False, indent=2).replace(json.dumps(str(old))[1:-1], json.dumps(str(DATA))[1:-1])
        f.write_text(txt, encoding="utf-8")
        _say(f"  📦 Deine FlexPlus-Daten wurden übernommen: {old} → {DATA} (das Original bleibt, wie es ist)")
    except Exception as e:  # lieber leer starten als gar nicht
        _say(f"  ⚠️ Alte FlexPlus-Daten konnten nicht übernommen werden ({e}). Sie liegen unverändert in {old}.")


_adopt_old_name()
_move_old_data()
for d in (DATA, SKILLS_DIR, WORKSPACE, DATA / "memory", DATA / "agents", DATA / "logs"):
    d.mkdir(parents=True, exist_ok=True)
try:
    DATA.chmod(0o700)  # nur du darfst rein
except Exception:
    swallowed()
if not any(SKILLS_DIR.rglob("SKILL.md")) and (PKG / "starter_skills").is_dir():  # Start-Skills mitliefern
    import shutil as _sh
    for _p in (PKG / "starter_skills").iterdir():
        if _p.is_dir() and not (SKILLS_DIR / _p.name).exists():
            _sh.copytree(_p, SKILLS_DIR / _p.name)

# --------------------------------------------------------------------------
# Anbieter. Alle außer "anthropic" sprechen das OpenAI-kompatible Format.
# free=True heißt: es gibt einen kostenlosen Zugang (mit Limits).
# --------------------------------------------------------------------------
PROVIDERS = {
    "nvidia":      {"label": "NVIDIA NIM (Nemotron)", "kind": "openai", "base_url": "https://integrate.api.nvidia.com/v1", "free": True,  "key_url": "https://build.nvidia.com"},
    "openrouter":  {"label": "OpenRouter",            "kind": "openai", "base_url": "https://openrouter.ai/api/v1",        "free": True,  "key_url": "https://openrouter.ai/keys"},
    "huggingface": {"label": "Hugging Face",          "kind": "openai", "base_url": "https://router.huggingface.co/v1",    "free": True,  "key_url": "https://huggingface.co/settings/tokens"},
    "groq":        {"label": "Groq",                  "kind": "openai", "base_url": "https://api.groq.com/openai/v1",      "free": True,  "key_url": "https://console.groq.com/keys"},
    "gemini":      {"label": "Google Gemini",         "kind": "openai", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "free": True, "key_url": "https://aistudio.google.com/apikey"},
    "cerebras":    {"label": "Cerebras",              "kind": "openai", "base_url": "https://api.cerebras.ai/v1",          "free": True,  "key_url": "https://cloud.cerebras.ai"},
    "mistral":     {"label": "Mistral",               "kind": "openai", "base_url": "https://api.mistral.ai/v1",           "free": True,  "key_url": "https://console.mistral.ai/api-keys"},
    "github":      {"label": "GitHub Models",         "kind": "openai", "base_url": "https://models.github.ai/inference",  "free": True,  "key_url": "https://github.com/settings/tokens"},
    "together":    {"label": "Together AI",           "kind": "openai", "base_url": "https://api.together.xyz/v1",         "free": False, "key_url": "https://api.together.ai/settings/api-keys"},
    "deepseek":    {"label": "DeepSeek",              "kind": "openai", "base_url": "https://api.deepseek.com/v1",         "free": False, "key_url": "https://platform.deepseek.com/api_keys"},
    "xai":         {"label": "xAI (Grok)",            "kind": "openai", "base_url": "https://api.x.ai/v1",                 "free": False, "key_url": "https://console.x.ai"},
    "openai":      {"label": "OpenAI (ChatGPT)",      "kind": "openai", "base_url": "https://api.openai.com/v1",           "free": False, "key_url": "https://platform.openai.com/api-keys"},
    "anthropic":   {"label": "Anthropic (Claude)",    "kind": "anthropic", "base_url": "https://api.anthropic.com",        "free": False, "key_url": "https://console.anthropic.com/settings/keys"},
    "sambanova":   {"label": "SambaNova",             "kind": "openai", "base_url": "https://api.sambanova.ai/v1",         "free": True,  "key_url": "https://cloud.sambanova.ai/apis"},
    "cohere":      {"label": "Cohere",                "kind": "openai", "base_url": "https://api.cohere.ai/compatibility/v1", "free": True, "key_url": "https://dashboard.cohere.com/api-keys"},
    "chutes":      {"label": "Chutes",                "kind": "openai", "base_url": "https://llm.chutes.ai/v1",            "free": True,  "key_url": "https://chutes.ai/app/api"},
    "pollinations": {"label": "Pollinations (ohne Key)", "kind": "openai", "base_url": "https://text.pollinations.ai/openai", "free": True, "key_url": "https://pollinations.ai", "no_key": True},
    "llm7":        {"label": "LLM7",       "kind": "openai", "base_url": "https://api.llm7.io/v1",              "free": True,  "key_url": "https://llm7.io"},
    "fireworks":   {"label": "Fireworks AI",          "kind": "openai", "base_url": "https://api.fireworks.ai/inference/v1", "free": False, "key_url": "https://fireworks.ai/account/api-keys"},
    "deepinfra":   {"label": "DeepInfra",             "kind": "openai", "base_url": "https://api.deepinfra.com/v1/openai", "free": False, "key_url": "https://deepinfra.com/dash/api_keys"},
    "nebius":      {"label": "Nebius AI Studio",      "kind": "openai", "base_url": "https://api.studio.nebius.com/v1",    "free": False, "key_url": "https://studio.nebius.com"},
    "hyperbolic":  {"label": "Hyperbolic",            "kind": "openai", "base_url": "https://api.hyperbolic.xyz/v1",       "free": False, "key_url": "https://app.hyperbolic.xyz/settings"},
    "novita":      {"label": "Novita AI",             "kind": "openai", "base_url": "https://api.novita.ai/v3/openai",     "free": False, "key_url": "https://novita.ai/settings/key-management"},
    "perplexity":  {"label": "Perplexity",            "kind": "openai", "base_url": "https://api.perplexity.ai",           "free": False, "key_url": "https://www.perplexity.ai/settings/api"},
    "moonshot":    {"label": "Moonshot (Kimi)",       "kind": "openai", "base_url": "https://api.moonshot.ai/v1",          "free": False, "key_url": "https://platform.moonshot.ai/console/api-keys"},
    "zai":         {"label": "Z.ai (GLM)",            "kind": "openai", "base_url": "https://api.z.ai/api/paas/v4",        "free": False, "key_url": "https://z.ai/manage-apikey/apikey-list"},
    "qwen":        {"label": "Alibaba Qwen",          "kind": "openai", "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "free": False, "key_url": "https://bailian.console.alibabacloud.com"},
    "minimax":     {"label": "MiniMax",               "kind": "openai", "base_url": "https://api.minimax.io/v1",           "free": False, "key_url": "https://www.minimax.io/platform"},
    "venice":      {"label": "Venice AI",             "kind": "openai", "base_url": "https://api.venice.ai/api/v1",        "free": False, "key_url": "https://venice.ai/settings/api"},
    "nous":        {"label": "Nous Portal (Hermes)",  "kind": "openai", "base_url": "https://inference-api.nousresearch.com/v1", "free": False, "key_url": "https://portal.nousresearch.com"},
    "ollama":      {"label": "Ollama (lokal)",        "kind": "openai", "base_url": "http://localhost:11434/v1",           "free": True,  "key_url": "", "no_key": True},
    "lmstudio":    {"label": "LM Studio (lokal)",     "kind": "openai", "base_url": "http://localhost:1234/v1",            "free": True,  "key_url": "", "no_key": True},
    "llamacpp":    {"label": "llama.cpp (lokal)",     "kind": "openai", "base_url": "http://localhost:8080/v1",            "free": True,  "key_url": "", "no_key": True},
    "vllm":        {"label": "vLLM (lokal)",          "kind": "openai", "base_url": "http://localhost:8000/v1",            "free": True,  "key_url": "", "no_key": True},
    "jan":         {"label": "Jan (lokal)",           "kind": "openai", "base_url": "http://localhost:1337/v1",            "free": True,  "key_url": "", "no_key": True},
}

# Ungefähre Preise in US-Dollar pro 1 Mio. Tokens (rein, raus) – für den Budget-Wächter. Im Dashboard änderbar.
DEFAULT_PRICES = {
    "anthropic:claude-fable-5-2": [8, 40], "anthropic:claude-fable-5-1": [10, 50], "anthropic:claude-opus-5-6": [4, 20], "anthropic:claude-opus-5-5": [4, 20],
    "anthropic:claude-opus-5": [5, 25], "anthropic:claude-sonnet-5-6": [2, 10], "anthropic:claude-sonnet-5-5": [2, 10], "anthropic:claude-haiku-5-5": [0.1, 0.5],
    "openai:*": [2, 10], "xai:*": [2, 10], "deepseek:*": [0.3, 1.2], "*": [1, 4],
}

DEFAULTS: dict = {
    "general": {
        "name": "Flexano",
        "user_name": "",
        "language": "auto",
        "ui_language": "auto",
        "window": "programm",
        "timezone": "Europe/Berlin",
        "persona": (
            "Du bist Flexano, ein persönlicher KI-Assistent auf dem Computer deines Nutzers. "
            "Antworte direkt und kurz, ohne Floskeln. Wenn du etwas nicht weißt, sag es. "
            "Erledige Aufgaben selbst mit deinen Werkzeugen, statt nur zu erklären, wie es geht."
        ),
    },
    # Der Regler: 0 = nur Gratis, 1 = Gratis + Notfall-Premium,
    # 2 = Premium plant, Gratis arbeitet, 3 = nur Premium
    "regler": {"level": 0},
    "models": {
        "fallback_mode": "beides", "fallback_cost": "nur_gratis", "local_only": False, "vision_mode": "automatisch", "local": [], "local_ctx": 0,
        # Jede Rolle ist eine Liste: das erste Modell zuerst, die anderen als Ersatz
        # (z. B. wenn ein Gratis-Modell gerade am Limit ist).
        "free_main": ["nvidia:nvidia/nemotron-3-ultra-550b-a55b", "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free",
                      "nvidia:mistralai/mistral-large-4-1t-a52b", "groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b", "gemini:gemini-3.5-flash"],
        "free_fast": ["nvidia:nvidia/nemotron-3.5-bolt-e4b", "groq:qwen/qwen3.8-27b", "openrouter:nvidia/nemotron-3.5-lightning:free",
                      "gemini:gemini-3.1-flash-lite"],
        # Prüfer am besten aus einer anderen Modell-Familie – sieht andere Fehler
        "free_checker": ["groq:openai/gpt-oss-120b", "nvidia:mistralai/mistral-large-4-1t-a52b", "gemini:gemini-3.5-flash",
                         "nvidia:nvidia/nemotron-3-ultra-550b-a55b"],
        "premium": ["anthropic:claude-opus-5-6", "openai:gpt-6.1-sol"],
        "vision": ["openrouter:nvidia/nemotron-3.5-super-vl:free", "gemini:gemini-3.5-flash", "groq:qwen/qwen3.8-27b"],
        # Modell je nach Art der Aufgabe (leer = normales Hauptmodell)
        "routes": {"code": [], "research": [], "chat": [], "pc": [], "creative": []},
        "speech_to_text": "groq:whisper-large-v3-turbo",
        "max_tokens": 8192,
        "temperature_free": 0.3,
        "anthropic_effort": "medium",
        "request_timeout": 90,
    },
    "boost": {
        # Tricks, damit schwache Modelle wie starke arbeiten
        "enabled": True,
        "triage": True,
        "plan": True,
        "verify_steps": True,
        "max_step_retries": 2,
        "final_check": True,
        "self_consistency": 1,
        "council": 0,
        "max_task_minutes": 8,
        "tool_mode": "auto",
        "pick_tools": True,
        "inject_skills": 3,
        "max_steps_per_task": 12,
        "max_tool_rounds": 10,
        "strength": "stark",
        "checker": "normal",
        "context_chars": 60000,
        "tool_result_chars": 6000,
    },
    "learning": {
        "auto_skills": True,
        "skill_min_tool_calls": 3,
        "auto_memory": True,
        "memory_char_limit": 4000,
        "user_char_limit": 2500,
        "learn_from_mistakes": True,
        "mode": "alles",
        "remember_user": True,
        "remember_env": True,
    },
    "agents": {"max_parallel": 3, "max_depth": 2, "allow_create": True},
    "budget": {"enabled": True, "daily_usd": 1.0, "monthly_usd": 15.0, "prices": DEFAULT_PRICES},
    "nightshift": {"enabled": True, "mode": "nachts", "time": "03:30", "idle_minutes": 30, "pause_minutes": 120, "learn_from_day": True, "dream": True, "last_dream": 0,
                   "consolidate_memory": True, "improve_skills": True, "scout_models": True, "last_run": "", "last_ts": 0, "last_checkpoints": []},
    "security": {"injection_guard": True, "plugins_need_approval": True, "taint_guard": True, "keyring": False},
    "channels": {
        "notify": ["telegram", "ntfy"],
        "pending": [],
        "discord": {"enabled": False, "allowed": [], "respond_in_servers": "mention"},
        "slack": {"enabled": False, "allowed": []},
        "matrix": {"enabled": False, "homeserver": "https://matrix.org", "user_id": "", "allowed": []},
        "email": {"enabled": False, "address": "", "imap_host": "", "imap_port": 993, "smtp_host": "", "smtp_port": 465,
                  "allowed": [], "interval": 60, "require_auth": True, "tls_check": True},
        "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": "", "listen": True},
        "signal": {"enabled": False, "api_url": "http://localhost:8080", "number": "", "allowed": []},
    },
    "tools": {
        "enabled": ["shell", "read_file", "write_file", "edit_file", "list_dir", "python", "web_search",
                    "web_fetch", "calculator", "memory", "skills", "session_search", "delegate",
                    "agents", "schedule", "telegram_send", "desktop", "now", "vision", "knowledge", "undo",
                    "plugins", "todo", "triggers", "notify", "weather", "wikipedia", "image_generate", "plugin",
                    "browser", "show", "apps", "ask", "vault", "calendar", "media", "intents", "system"],
        "approval": "ask",
        "approval_timeout": 300,
        "auto_allow": ["ls", "cat", "pwd", "echo", "date", "whoami", "head", "tail", "grep", "find", "wc", "df", "free", "uname"],
        "always_tools": [],
        "blocked": ["rm -rf /", "mkfs", ":(){", "dd if=/dev/zero of=/dev/sd", "shutdown", "reboot"],
        "workdir": str(WORKSPACE),
        "shell_timeout": 120,
        "web_search_engine": "gratis", "web_reader": "direkt",
    },
    "mcp": {"servers": []},
    "telegram": {"enabled": False, "allowed_users": [], "pending": [], "notify_chat": None, "voice": True},
    "scheduler": {"enabled": True},
    "server": {"host": "127.0.0.1", "port": 8765, "password": ""},
    "providers": {k: {"enabled": True, "base_url": v["base_url"]} for k, v in PROVIDERS.items()},
    "custom_providers": {},
    "extensions": {},
    "devkit": {"editor": "auto", "editor_cmd": ""},
    "sync": {"hermes": {"enabled": False, "path": "", "interval": 30, "items": ["memory", "user", "skills"], "last": 0},
             "openclaw": {"enabled": False, "path": "", "interval": 30, "items": ["memory", "user", "skills"], "last": 0}},
    "extensions_enabled": [],
    "chat": {"checklist": True, "progress": "normal", "progress_channels": False, "autosend_queued": True, "voice_autosend": False,
             "show_details": False, "enter_sends": True, "show_model": True, "live": True},
    "appearance": {"theme": "auto", "dark_from": "19:00", "dark_until": "07:00", "place": "", "accent": "#1fb3cf", "accent2": "#2f6f95", "radius": 18, "density": "normal", "font_size": 14,
                   "icons": "lines", "sidebar": "full", "animations": True, "glass": True, "font": "Inter", "simple": True},
    "calendar": {"remind_target": "dashboard", "week_start": 1},
    "faehigkeiten": {"mode": "fragen"},
    "memory": {"level": 3},
    "update": {"repo": "", "channel": "stabil", "check": True, "auto": False},
    "backup": {"auto": "wöchentlich"},
    "setup": {"done": False},
    "push": {"done": "weg", "need": True, "min_seconds": 15, "pc": True, "phone": True},
    "voice": {"tts": "browser", "stt": "cloud", "local_stt_model": "base", "language": _i18n.system_lang(), "wake_words": ["Flexano"], "wake_enabled": False,
              "followup_seconds": 8, "mic_off_minutes": 10, "voice_edge": "de-DE-KatjaNeural", "voice_gemini": "Kore", "voice_openai": "nova", "voice_piper": "de_DE-thorsten-medium",
              "voice_browser": "", "rate": "+0%", "style": "", "speak_answers": True, "gemini_model": "gemini-3.8-flash-tts", "sensitivity": 0.5, "barge_in": True, "barge_check": "sofort", "speaker_lock": False, "speaker_threshold": 0.5, "channel_reply": "wenn_sprache", "call_model": "schnell"},
    "media": {"image": "auto", "music": "auto", "video": "auto", "pollinations_music_model": "elevenlabs/music-v2", "pollinations_video_model": "alibaba/wan-2.2-fast",
              "gemini_image_model": "gemini-3.1-flash-image", "gemini_music_model": "lyria-3-clip-preview"},
    "access": {"scope": "lesen_ueberall", "paths": [], "level": "nachfragen", "smart_approval": True, "sudo_secret": "Admin-Passwort",
               "full_hours": 24, "full_since": 0},
    "vault": {"confirm": True},
    # Extra-Funktionen (extras.py): null = noch nicht entschieden → an, wenn sie schon benutzt wird, sonst aus
    "extras": {"projekte": None, "gallery": None, "werkstatt3d": None, "tv": None, "github": None, "agents": None, "live": None, "plan": None,
               "browser": None, "show": None},
    "live": {"brain": "lokal", "mouse": True, "mic_after": "an", "voice_wait": 1, "models": [], "confirm": "wichtig", "max_minutes": 10, "max_steps": 80, "width": 1280, "refine": "auto", "precise": [], "blocked": [], "assistant": True,
             "text_models": ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b"],
             "head_models": ["groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b", "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"], "names": {}},
    "browser": {"path": "", "visible": False, "idle_minutes": 20, "confirm_words": True, "cookies_ablehnen": True},
    "show": {"to_telegram": True},
    "ask": {"timeout": 600},
    "plan": {"enabled": False, "source": "lokal", "app": "", "where": "", "interval": 30, "notify": "kritisch", "target": "", "check_off": False,
             "quiet_from": 22, "quiet_to": 7, "last": 0, "last_hash": ""},
    "helper": {"enabled": False, "interval": 60, "quiet_from": 22, "quiet_to": 7, "target": "dashboard", "last": 0},
}

# Erklärungen für das Dashboard (Feld -> (Bezeichnung, Hilfe, Typ, Optionen))
SCHEMA = {
    "general.name": ("Name des Assistenten", "", "text", None),
    "general.user_name": ("Dein Name", "", "text", None),
    "general.window": ("Dashboard öffnen als", "", "select", ["programm", "browser"]),
    "general.ui_language": ("Sprache der Oberfläche", "Automatisch = wie dein Browser bzw. dein Computer.", "select", ["auto", *_i18n.LANGS]),
    "general.language": ("Antwortsprache", "auto = er antwortet in der Sprache, in der du schreibst. Oder fest, z. B. Deutsch oder English.", "text", None),
    "general.timezone": ("Zeitzone", "", "text", None),
    "general.persona": ("Persönlichkeit", "So verhält er sich: Ton, Art zu arbeiten, Regeln.", "textarea", None),
    "regler.level": ("Regler", "0 = Standard-Modelle · 1 = Standard + Premium im Notfall · 2 = Premium plant, Standard arbeitet · 3 = nur Premium", "range", [0, 3]),
    "models.max_tokens": ("Max. Antwortlänge (Tokens)", "", "number", None),
    "models.temperature_free": ("Kreativität Standard-Modelle", "0 = genau, 1 = kreativ", "number", None),
    "models.anthropic_effort": ("Claude-Denktiefe", "Mehr = gründlicher, aber langsamer und teurer.", "select", ["low", "medium", "high", "xhigh", "max"]),
    "models.request_timeout": ("Zeitlimit pro Anfrage (Sek.)", "", "number", None),
    "models.local_ctx": ("Gesprächslänge für Ollama (Tokens)", "Wie viel ein lokales Modell auf einmal im Blick hat. 0 = passend zu deinem PC (4096 bis 32768). Mehr braucht mehr Arbeitsspeicher und dauert länger.", "number", None),
    "models.speech_to_text": ("Bevorzugte Spracherkennung", "Wird zuerst probiert (z. B. groq:whisper-large-v3-turbo). Leer oder „auto“ = Flexano wählt selbst aus allen eingerichteten Anbietern; fällt einer aus, springt der nächste ein.", "text", None),
    "boost.enabled": ("Schlau-Booster an", "Schwache Modelle arbeiten in kleinen, geprüften Schritten.", "bool", None),
    "boost.triage": ("Einfache Fragen direkt beantworten", "Spart Zeit bei Smalltalk.", "bool", None),
    "boost.plan": ("Aufgaben in Schritte zerlegen", "", "bool", None),
    "boost.verify_steps": ("Schritte prüfen", "Ein Prüfer schaut sich Schritte an, bei denen etwas auffällt – bei „Streng“ und „Ultra“ jeden.", "bool", None),
    "boost.max_step_retries": ("Wiederholungen pro Schritt", "", "number", None),
    "boost.final_check": ("Endergebnis prüfen", "", "bool", None),
    "boost.self_consistency": ("Antwort-Varianten", "Mehrere Antworten erzeugen und die beste nehmen (1 = aus).", "number", None),
    "boost.tool_mode": ("Werkzeug-Modus", "Wie die KI ihre Werkzeuge aufruft. Automatisch passt fast immer.", "select", ["auto", "native", "json"]),
    "boost.pick_tools": ("Nur passende Werkzeuge mitgeben", "Viel schneller und sparsamer. Fehlt eins, holt Flexano es sich selbst dazu.", "bool", None),
    "boost.inject_skills": ("Passende Skills mitgeben", "Wie viele passende Skills automatisch in die Anweisung kommen.", "number", None),
    "boost.max_steps_per_task": ("Max. Schritte pro Aufgabe", "", "number", None),
    "boost.max_tool_rounds": ("Max. Werkzeug-Runden pro Schritt", "", "number", None),
    "boost.context_chars": ("Kontext-Größe (Zeichen)", "Ältere Nachrichten werden darüber hinaus zusammengefasst.", "number", None),
    "boost.tool_result_chars": ("Max. Länge Werkzeug-Ergebnis", "", "number", None),
    "learning.auto_skills": ("Skills selbst anlegen", "Nach schwierigen Aufgaben schreibt er sich eine Anleitung.", "bool", None),
    "learning.skill_min_tool_calls": ("Ab wie vielen Werkzeug-Aufrufen lernen", "", "number", None),
    "learning.auto_memory": ("Selbst merken", "Merkt sich wichtige Fakten über dich.", "bool", None),
    "learning.learn_from_mistakes": ("Aus Fehlern lernen", "Notiert, was schiefging, damit es nicht wieder passiert.", "bool", None),
    "learning.memory_char_limit": ("Gedächtnis-Größe (Zeichen)", "", "number", None),
    "learning.user_char_limit": ("Nutzerprofil-Größe (Zeichen)", "", "number", None),
    "agents.max_parallel": ("Sub-Agenten gleichzeitig", "", "number", None),
    "agents.max_depth": ("Sub-Agenten-Tiefe", "Wie oft Sub-Agenten selbst Sub-Agenten starten dürfen.", "number", None),
    "agents.allow_create": ("Darf neue Agenten erfinden", "", "bool", None),
    "tools.approval": ("Gefährliche Befehle", "", "select", ["ask", "auto", "deny"]),
    "tools.approval_timeout": ("Wartezeit auf Erlaubnis (Sek.)", "", "number", None),
    "tools.workdir": ("Arbeitsordner", "Hier arbeitet er standardmäßig.", "text", None),
    "tools.shell_timeout": ("Befehls-Zeitlimit (Sek.)", "", "number", None),
    "tools.web_search_engine": ("Websuche", "Ohne Konto läuft die Suche über You.com und Exa, danach Bing & Co. Diese Dienste sehen nur den Suchbegriff. Alle anderen brauchen einen eigenen Key.", "select", ["gratis", "brave", "tavily", "exa", "serper", "perplexity", "firecrawl", "searxng"]),
    "tools.web_reader": ("Webseiten lesen über", "Ein Lese-Dienst kommt mit mehr Seiten zurecht, sieht dafür aber die Adressen.", "select", ["direkt", "auto", "jina", "firecrawl"]),
    "telegram.enabled": ("Telegram an", "", "bool", None),
    "telegram.voice": ("Sprachnachrichten verstehen", "", "bool", None),
    "scheduler.enabled": ("Zeitplan-Aufgaben an", "", "bool", None),
    "server.host": ("Dashboard-Adresse", "127.0.0.1 = nur dieser PC · 0.0.0.0 = ganzes Heimnetz (dann Passwort setzen!)", "text", None),
    "server.port": ("Dashboard-Port", "Neustart nötig.", "number", None),
    "server.password": ("Dashboard-Passwort", "Leer = kein Passwort.", "password", None),
    "server.allowed_hosts": ("Weitere Adressen ohne Login", "Nur nötig, wenn du Flexano am eigenen PC unter einem eigenen Namen öffnest (z. B. flexano.meinpc). Mehrere mit Komma trennen. localhost, IP-Adressen und *.local gehen immer.", "text", None),
}

SCHEMA.update({
    "voice.tts": ("Stimme (Sprachausgabe)", "Piper spricht ohne Internet. Gemini, Mistral, ElevenLabs, Deepgram und OpenAI klingen natürlicher, brauchen aber einen Key. Microsoft Edge ist inoffiziell: nur für privat und auf eigenes Risiko.", "select", ["browser", "piper", "gemini", "mistral", "elevenlabs", "deepgram", "openai", "edge"]),
    "voice.stt": ("Spracherkennung", "Im Internet hört zum Beispiel Groq Whisper zu. Auf diesem PC geht nichts ins Internet.", "select", ["cloud", "lokal"]),
    "voice.barge_check": ("Beim Dazwischenreden", "„Sofort“: Flexano verstummt sofort, sobald du redest. „Erst prüfen“: Flexano spricht leiser weiter und prüft in ca. 1 Sekunde, ob du ihn meinst – redest du mit jemand anderem, macht es einfach weiter. Mit Weckwort oder „Stopp“ reagiert es immer sofort.", "select", ["sofort", "pruefen"]),
    "appearance.theme": ("Hell oder dunkel", "Wie der PC = folgt der Einstellung deines Computers · Nach Uhrzeit = dunkel in der eingestellten Zeit · Nach Sonne = dunkel nach Sonnenuntergang an deinem Ort · oder fest hell/dunkel.", "select", ["auto", "zeit", "sonne", "light", "dark"]),
    "appearance.dark_from": ("Dunkel ab (Uhrzeit)", "Für „Nach Uhrzeit“, z. B. 19:00.", "text", None),
    "appearance.dark_until": ("Dunkel bis (Uhrzeit)", "Für „Nach Uhrzeit“, z. B. 07:00.", "text", None),
    "appearance.place": ("Ort für Sonnenzeiten", "Für „Nach Sonne“, z. B. Berlin.", "text", None),
    "voice.fast_models": ("Schnelle Modelle fürs Sprechen", "Werden im Modus „Schnell“ zuerst probiert (Anbieter:Modell, mit Komma). Leer = automatisch: große Modelle auf sehr schneller Hardware (Groq, Cerebras), dann die Schnell-Modelle.", "list", None),
    "voice.call_model": ("Beim Sprechen & Telefonieren", "Schnell = ein kleines, flottes Modell antwortet sofort; schwere Aufgaben macht das große im Hintergrund, und Flexano sagt dir das Ergebnis. Gründlich dauert länger.", "select", ["schnell", "gruendlich"]),
    "voice.channel_reply": ("Antwort als Sprachnachricht (Telegram & Co.)", "Die Antwort kommt zusätzlich immer als Text.", "select", ["wenn_sprache", "immer", "nie"]),
    "voice.speaker_lock": ("Nur auf meine Stimme hören", "Flexano reagiert nur auf deine Stimme – andere Leute oder der Fernseher werden ignoriert. Vorher einmal unter „Sprechen“ die Stimme einlernen (ca. 20 Sekunden). Läuft komplett auf deinem PC.", "bool", None),
    "voice.speaker_threshold": ("Stimmerkennung: Strenge", "0,3 = locker (erkennt dich auch bei schlechtem Mikro) · 0,5 = normal · 0,7 = streng (andere kommen sicher nicht durch).", "number", None),
    "voice.barge_in": ("Dazwischenreden erlaubt", "Redest du dazwischen, hört Flexano sofort auf zu sprechen; während es arbeitet, wird deine Ergänzung gleich eingebaut; „Stopp“ bricht ab.", "bool", None),
    "voice.speak_answers": ("Antworten im Sprechmodus vorlesen", "", "bool", None),
    "voice.followup_seconds": ("Nachfragen ohne Weckwort (Sekunden)", "So lange kannst du nach einer Antwort einfach weiterreden.", "number", None),
    "voice.mic_off_minutes": ("Mikrofon ausschalten nach (Minuten ohne Sprache)", "Hört Flexano so lange nichts Gesprochenes, geht das Mikrofon von selbst aus (1 bis 120, 0 = nie). Das Weckwort-Zuhören bleibt an, bis du es ausschaltest.", "number", None),
    "voice.local_stt_model": ("Lokales Erkennungsmodell", "Für schwache PCs: Mittel.", "select", ["base", "tiny", "small"]),
    "media.image": ("Bilder erstellen mit", "Automatisch = die beste Möglichkeit, die gerade geht.", "select", ["auto", "pollinations", "pollinations_key", "nvidia", "gemini", "openai", "text_ki"]),
    "media.music": ("Musik erstellen mit", "Automatisch = Pollinations, wenn ein Key da ist, sonst auf diesem PC komponiert.", "select", ["auto", "pollinations_key", "gemini", "lokal"]),
    "media.video": ("Videos erstellen mit", "Automatisch = Pollinations, wenn ein Key da ist, sonst aus Bildern und Musik oder als Animation.", "select", ["auto", "pollinations_key", "lokal", "text_ki"]),
    "boost.checker": ("Prüfer-Strenge", "Aus = keine Kontrolle, am schnellsten · Locker = nur grobe Fehler werden zurückgeschickt (schneller, weniger Tokens) · Normal = ausgewogen · Streng = jeder Schritt wird genau geprüft und notfalls mehrfach wiederholt (dauert länger, braucht deutlich mehr Tokens, dafür am zuverlässigsten).", "select", ["aus", "locker", "normal", "streng"]),
    "models.fallback_mode": ("Ersatz-Modelle (Fallback)", "Eigene = nur die Modelle, die du unter den Rollen einträgst · Automatisch = Flexano sucht selbst die besten funktionierenden Modelle (nach Modell-Scout-Test) · Beides = erst deine, dann automatisch weitere.", "select", ["beides", "eigene", "automatisch"]),
    "models.fallback_cost": ("Ersatz-Modelle: Auswahl", "Nur Standard = Ersatz nur aus den Standard-Modellen · Standard zuerst = Premium nur als letzte Rettung · Auch Premium = einfach die besten (Budget-Wächter gilt weiter).", "select", ["nur_gratis", "gratis_zuerst", "alle"]),
    "models.local_only": ("Nur lokal (offline & privat)", "Es werden NUR Modelle auf deinem PC benutzt (Ollama, LM Studio, llama.cpp). Nichts verlässt den Rechner. Langsamer, braucht einen starken PC.", "bool", None),
    "models.vision_mode": ("Bilder verstehen", "Automatisch = kann das Hauptmodell selbst sehen, bekommt es das Bild direkt, sonst beschreibt es ein Bild-Modell · Beschreiben = immer erst vom Bild-Modell beschreiben lassen (geht mit jedem Textmodell) · Direkt = Bild immer direkt ans Hauptmodell.", "select", ["automatisch", "beschreiben", "direkt"]),
    "learning.mode": ("Was lernt Flexano?", "Alles = Skills, Fakten über dich, Notizen und Lektionen · Nur Skills = nur Anleitungen für Aufgaben, nichts Persönliches · Nichts = lernt gar nichts dazu.", "select", ["alles", "nur_skills", "nichts"]),
    "learning.remember_user": ("Sich Dinge über dich merken", "Name, Vorlieben, Projekte, Geräte, Gewohnheiten.", "bool", None),
    "learning.remember_env": ("Sich Dinge über den PC merken", "Betriebssystem, Programme, wichtige Ordner.", "bool", None),
    "access.scope": ("Wo darf Flexano arbeiten?", "Überall lesen = darf überall schauen, verändern nur im Arbeitsordner (sonst Nachfrage) · Arbeitsordner = nur in seinem eigenen Ordner · Ausgewählte Ordner = nur in den Ordnern, die du freigibst · Ganzer PC = überall.", "select", ["lesen_ueberall", "arbeitsordner", "ordner", "ganzer_pc"]),
    "access.level": ("Wie viel darf Flexano?", "Voll = alles ohne Nachfrage (nur für Profis) · Klug = harmlose Dinge selbst, Riskantes fragen · Nachfragen = bei allem Verändernden fragen · Nur lesen = schauen, nichts verändern · Aus = keine Datei- und PC-Werkzeuge.", "select", ["nachfragen", "ohne_loeschen", "klug", "voll", "nur_lesen", "aus"]),
    "access.full_hours": ("„Voll“ automatisch beenden nach (Stunden)", "Danach stellt Flexano selbst auf „Klug“ zurück und sagt Bescheid. 0 = nie (nicht empfohlen).", "number", None),
    "boost.strength": ("Stärke", "Schnell = flott & sparsam · Medium · Stark = gründlich · Ultra = alles an (Rat der Modelle, Doppelprüfung) · Eigene = genau deine Booster-Einstellungen.", "select", ["schnell", "medium", "stark", "ultra", "eigene"]),
    "update.repo": ("GitHub-Repository für Updates", "z. B. „deinname/Flexano“. Leer = wird aus der Git-Adresse gelesen.", "text", None),
    "update.channel": ("Update-Kanal", "", "select", ["stabil", "neueste"]),
    "update.check": ("Täglich nach Updates schauen", "Gibt Bescheid, wenn eine neue Version da ist.", "bool", None),
    "update.auto": ("Updates automatisch einspielen", "Spielt neue Versionen von selbst ein (vorher immer ein Backup, deine Daten bleiben) und startet neu.", "bool", None),
    "memory.level": ("Gedächtnis", "Wie viel sich Flexano merkt: 0 = nichts · 1 = nur wenn du „merk dir“ sagst · 2 = wichtige Dinge über dich · 3 = viel, auch Pläne und frühere Gespräche · 4 = alles. Höher = längerer Gesprächsverlauf und frühere Chats werden mit einbezogen.", "range", [0, 4]),
    "faehigkeiten.mode": ("Fähigkeiten-Check", "Prüft einmal am Tag, ob deine KI-Modelle für alles reichen (Telefonieren, Bilder, Hören …), und richtet auf Wunsch ein, was mit deinen Keys geht.", "select", ["auto", "fragen", "aus"]),
    "push.done": ("Push, wenn eine Antwort fertig ist", "Im Chat kannst du mit der Glocke auch einzeln eine Push anfordern.", "select", ["weg", "immer", "aus"]),
    "push.need": ("Push, wenn Flexano dich braucht", "Wenn es auf deine Erlaubnis oder eine Antwort wartet und du gerade nicht hinschaust.", "bool", None),
    "push.min_seconds": ("Erst ab … Sekunden Arbeit", "Kurze Antworten melden sich nicht extra.", "number", None),
    "push.pc": ("Am PC melden", "Meldung im Browser – oder als System-Meldung, wenn das Dashboard zu ist.", "bool", None),
    "push.phone": ("Aufs Handy schicken", "Über die eingerichteten Kanäle (z. B. ntfy oder Telegram, siehe „Kanäle“).", "bool", None),
    "calendar.remind_target": ("Kalender-Erinnerungen über", "", "ziel", None),
    "vault.confirm": ("Tresor: vor dem ersten Benutzen fragen", "Flexano fragt pro Gespräch einmal, bevor es ein Geheimnis in einem Werkzeug benutzt.", "bool", None),
    "chat.checklist": ("Checkliste im Chat", "Zeigt bei größeren Aufgaben die Schritte mit Häkchen: was erledigt ist, woran Flexano gerade arbeitet, was noch kommt.", "bool", None),
    "chat.progress": ("Zwischennachrichten", "Flexano schreibt zwischendurch kurz, was es gerade geschafft hat.", "select", ["aus", "kurz", "normal"]),
    "chat.progress_channels": ("Zwischennachrichten auch auf Telegram & Co.", "", "bool", None),
    "chat.autosend_queued": ("Nachgereichte Nachrichten automatisch senden", "Was du während der Arbeit schreibst und Flexano nicht mehr einbauen konnte, wird danach automatisch abgeschickt.", "bool", None),
    "chat.voice_autosend": ("Spracheingabe sofort senden", "Nach dem Sprechen direkt abschicken statt erst ins Textfeld.", "bool", None),
    "chat.live": ("Live-Ansicht von Terminal & PC", "Während Flexano arbeitet, siehst du wie in einem Terminal, welche Befehle es ausführt (mit Ausgabe) und was es am PC macht. Befehle mit Admin-Rechten sind markiert.", "bool", None),
    "chat.show_model": ("Modell bei jeder Antwort zeigen", "Klein unter jeder Antwort steht, welches KI-Modell geantwortet hat (und wie viele Helfer beim Planen und Prüfen mitgemacht haben). Während der Arbeit siehst du, mit welchem Modell Flexano gerade denkt.", "bool", None),
    "chat.show_details": ("Arbeitsschritte ausgeklappt zeigen", "Die technischen Details (Werkzeuge, Prüfer) gleich offen anzeigen.", "bool", None),
    "live.confirm": ("Live-Steuerung: Wann fragen?", "Wichtig sind Senden, Kaufen, Löschen, Installieren, Zustimmen und Ähnliches.", "select", ["wichtig", "jeder"]),
    "live.assistant": ("Live-Steuerung: Assistent hilft mit", "Wetter, Erinnerungen, Termine, Notizen und Nachschlagen erledigt Flexanos Assistent wie im Chat, mit den Modellen und dem Gedächtnis von dort. Maus und Tastatur bekommt er dabei nicht.", "bool", None),
    "live.text_models": ("Live-Steuerung: Textmodelle", "Sie bekommen die Namen sichtbarer Knöpfe und Felder statt eines Bildes (Anbieter:Modell, mit Komma). Leer = immer das Bild-Modell.", "list", None),
    "live.blocked": ("Live-Steuerung: gesperrte Programme", "Aus diesen Programmen geht weder Bild noch Knopfliste an einen KI-Anbieter (Namen mit Komma). Passwort-Manager sind immer gesperrt.", "list", None),
    "live.max_minutes": ("Live-Steuerung: höchstens (Minuten)", "Danach hört Flexano von selbst auf. Auch Pausen zählen mit.", "number", None),
    "live.max_steps": ("Live-Steuerung: höchstens (Schritte)", "Schutz vor Endlosschleifen und hohen Kosten.", "number", None),
    "live.refine": ("Live-Steuerung: zweiter Blick", "Vor dem Klick einen vergrößerten Ausschnitt ansehen: trifft besser, ist etwas langsamer. Nötig ist das bei Modellen, die nicht genau genug treffen.", "select", ["auto", "an", "aus"]),
    "live.width": ("Live-Steuerung: Bildbreite", "Mehr Bildpunkte = trifft kleine Knöpfe besser, ist aber langsamer und teurer (üblich: 1280).", "number", None),
    "browser.path": ("Browser-Programm", "Leer = automatisch (Chrome, Chromium, Brave, Edge). Flexano nutzt ein EIGENES Profil – dein normaler Browser bleibt unberührt.", "text", None),
    "browser.visible": ("Browser-Fenster sichtbar", "An = Flexano öffnet ein echtes Fenster auf dem Bildschirm. Aus = unsichtbar, live im Dashboard unter „Browser“.", "bool", None),
    "browser.idle_minutes": ("Browser schließen nach (Minuten)", "Ungenutzter Browser wird geschlossen, um Speicher zu sparen.", "number", None),
    "browser.confirm_words": ("Vor Kaufen/Senden/Löschen fragen", "Knöpfe wie „Kaufen“, „Bestellen“, „Senden“, „Löschen“ brauchen deine Erlaubnis – auch wenn Flexano sie mit Enter auslöst. Kaufen und Bezahlen fragt jedes Mal.", "bool", None),
    "browser.cookies_ablehnen": ("Cookie-Hinweise ablehnen", "Flexano klickt auf Webseiten selbst auf „Ablehnen“ oder „Nur notwendige“, wenn es so einen Knopf gibt. Zugestimmt wird nie von allein.", "bool", None),
    "show.to_telegram": ("Gezeigte Dateien auch in den Chat", "Wenn du über Telegram, Discord, E-Mail oder einen anderen Kanal fragst, schickt Flexano gezeigte Dateien dorthin.", "bool", None),
    "ask.timeout": ("Rückfrage-Wartezeit (Sekunden)", "So lange wartet Flexano auf deine Antwort, danach entscheidet es selbst sinnvoll.", "number", None),
    "helper.enabled": ("Mithilfe (Aufpasser) an", "Flexano schaut regelmäßig deine Aufpass-Liste durch und meldet sich nur, wenn etwas wichtig ist.", "bool", None),
    "helper.interval": ("Mithilfe alle … Minuten", "", "number", None),
    "helper.quiet_from": ("Ruhezeit ab (Uhr)", "In der Ruhezeit meldet sich die Mithilfe nicht.", "number", None),
    "helper.quiet_to": ("Ruhezeit bis (Uhr)", "", "number", None),
    "helper.target": ("Mithilfe meldet sich über", "", "ziel", None),
    "boost.max_task_minutes": ("Zeitbremse (Minuten)", "Nach dieser Zeit fasst Flexano zusammen, was es hat (0 = keine Grenze).", "number", None),
    "boost.council": ("Rat der Modelle", "Wie viele VERSCHIEDENE Modelle bei großen Aufgaben antworten; ein Richter vereint das Beste (0 = aus).", "number", None),
    "budget.enabled": ("Budget-Wächter an", "Stoppt Premium-Modelle, wenn das Limit erreicht ist (dann nur noch Standard-Modelle).", "bool", None),
    "budget.daily_usd": ("Premium-Limit pro Tag ($)", "", "number", None),
    "budget.monthly_usd": ("Premium-Limit pro Monat ($)", "", "number", None),
    "backup.auto": ("Automatisch sichern", "Legt von selbst eine Sicherung an (ohne Schlüssel, die letzten vier bleiben).", "select", ["wöchentlich", "täglich", "aus"]),
    "nightshift.enabled": ("Schlafen an", "Flexano „schläft“: geht die Gespräche durch, merkt sich Wichtiges, räumt das Gedächtnis auf, verbessert Skills.", "bool", None),
    "nightshift.mode": ("Wann schlafen?", "", "select", ["nachts", "pause", "knopf"]),
    "nightshift.time": ("Uhrzeit (nachts)", "z. B. 03:30 – der PC muss dann an sein. War er aus, schläft Flexano beim nächsten ruhigen Moment.", "text", None),
    "nightshift.idle_minutes": ("Nur wenn so lange unbenutzt (Minuten)", "Nachts: Flexano wartet, bis du so lange nichts geschrieben hast – damit es dich nie bei der Arbeit stört.", "number", None),
    "nightshift.pause_minutes": ("Pause bis zum Schlafen (Minuten)", "Bei „Wenn ich länger weg bin“: so lange ohne Nachricht, dann schläft Flexano (höchstens alle 12 Stunden).", "number", None),
    "nightshift.learn_from_day": ("Aus den Gesprächen lernen", "Im Schlaf die Gespräche seit dem letzten Mal durchgehen und Wichtiges ins Gedächtnis übernehmen (richtet sich nach deiner Gedächtnis-Stufe).", "bool", None),
    "nightshift.dream": ("Träumen (Vorschläge)", "Einmal pro Woche sucht Flexano im Schlaf nach wiederkehrenden Wünschen und schlägt dir vor, sie zu automatisieren – du entscheidest.", "bool", None),
    "nightshift.consolidate_memory": ("Gedächtnis aufräumen", "", "bool", None),
    "nightshift.improve_skills": ("Skills verbessern", "", "bool", None),
    "nightshift.scout_models": ("Neue Modelle suchen", "", "bool", None),
    "security.injection_guard": ("Schutz vor fremden Anweisungen", "Text aus dem Internet/E-Mails wird als reine Daten markiert.", "bool", None),
    "security.taint_guard": ("Nach fremden Inhalten nachfragen", "Hat Flexano gerade Webseiten o. Ä. gelesen, fragt es vor Programmen/Python-Code immer nach – auch im Modus „Voll“.", "bool", None),
    "security.keyring": ("Tresor-Schlüssel im Schlüsselbund", "Legt den Schlüssel des Tresors in den Schlüsselbund des Betriebssystems statt in eine Datei (Windows-Anmeldeinformationen, macOS-Schlüsselbund, Linux Secret Service). Umzug passiert automatisch.", "bool", None),
    "security.plugins_need_approval": ("Eigene Werkzeuge nur mit Erlaubnis", "Neue, von Flexano geschriebene Werkzeuge musst du freigeben.", "bool", None),
})

# So heißen die Auswahlmöglichkeiten im Dashboard (Feld -> Wert -> Bezeichnung)
OPTIONEN = {
    "general.window": {"programm": "Eigenes Programm-Fenster", "browser": "Tab im Browser"},
    "models.anthropic_effort": {"low": "Niedrig", "medium": "Mittel", "high": "Hoch", "xhigh": "Sehr hoch", "max": "Maximal"},
    "boost.tool_mode": {"auto": "Automatisch erkennen", "native": "Werkzeuge des Anbieters", "json": "Als Text (für sehr schwache Modelle)"},
    "tools.approval": {"ask": "Fragen", "auto": "Immer erlauben", "deny": "Nie erlauben"},
    "tools.web_search_engine": {"gratis": "Ohne Konto (You.com, Exa, Bing …)", "brave": "Brave Search", "tavily": "Tavily", "exa": "Exa (mit eigenem Key)", "serper": "Serper (Google)", "perplexity": "Perplexity (Antwort mit Quellen)", "firecrawl": "Firecrawl", "searxng": "SearXNG (eigener Server)"},
    "tools.web_reader": {"direkt": "Flexano selbst", "auto": "Erst selbst, bei schwierigen Seiten Jina", "jina": "Immer über Jina", "firecrawl": "Immer über Firecrawl"},
    "voice.tts": {"browser": "Im Browser (sofort)", "piper": "Piper (auf diesem PC)", "gemini": "Google Gemini", "mistral": "Mistral", "elevenlabs": "ElevenLabs", "deepgram": "Deepgram", "openai": "OpenAI (bis 5. Januar 2027)", "edge": "Microsoft Edge (inoffiziell)"},
    "voice.stt": {"cloud": "Im Internet (schnell)", "lokal": "Auf diesem PC"},
    "voice.barge_check": {"sofort": "Sofort reagieren", "pruefen": "Erst prüfen, ob ich gemeint bin"},
    "appearance.theme": {"auto": "Wie der PC", "zeit": "Nach Uhrzeit", "sonne": "Nach Sonne", "light": "Hell", "dark": "Dunkel"},
    "voice.call_model": {"schnell": "Schnell (großes Modell im Hintergrund)", "gruendlich": "Gründlich (großes Modell antwortet)"},
    "voice.channel_reply": {"wenn_sprache": "Wenn ich selbst spreche", "immer": "Immer", "nie": "Nie"},
    "voice.local_stt_model": {"tiny": "Klein (sehr schnell, ungenauer)", "base": "Mittel (gut)", "small": "Groß (genauer, langsamer)"},
    "media.image": {"auto": "Automatisch", "pollinations": "Pollinations (ohne Key)", "pollinations_key": "Pollinations (mit Key)", "nvidia": "NVIDIA", "gemini": "Google Gemini", "openai": "OpenAI", "text_ki": "Text-KI zeichnet selbst"},
    "media.music": {"auto": "Automatisch", "pollinations_key": "Pollinations (mit Key)", "gemini": "Google Gemini", "lokal": "Auf diesem PC komponiert"},
    "media.video": {"auto": "Automatisch", "pollinations_key": "Pollinations (echte KI-Videos, mit Key)", "lokal": "Aus Bildern und Musik (auf diesem PC)", "text_ki": "Animation von der Text-KI"},
    "boost.checker": {"aus": "Aus", "locker": "Locker", "normal": "Normal", "streng": "Streng"},
    "models.fallback_mode": {"beides": "Beides", "eigene": "Eigene", "automatisch": "Automatisch"},
    "models.fallback_cost": {"nur_gratis": "Nur Standard", "gratis_zuerst": "Standard zuerst", "alle": "Auch Premium"},
    "models.vision_mode": {"automatisch": "Automatisch", "beschreiben": "Beschreiben", "direkt": "Direkt"},
    "learning.mode": {"alles": "Alles", "nur_skills": "Nur Skills", "nichts": "Nichts"},
    "access.scope": {"lesen_ueberall": "Überall lesen", "arbeitsordner": "Arbeitsordner", "ordner": "Ausgewählte Ordner", "ganzer_pc": "Ganzer PC"},
    "access.level": {"nachfragen": "Nachfragen", "ohne_loeschen": "Bearbeiten, nichts löschen", "klug": "Klug", "voll": "Voll", "nur_lesen": "Nur lesen", "aus": "Aus"},
    "boost.strength": {"schnell": "Schnell", "medium": "Medium", "stark": "Stark", "ultra": "Ultra", "eigene": "Eigene"},
    "update.channel": {"stabil": "Nur fertige Versionen", "neueste": "Jede Änderung sofort (für Tester)"},
    "faehigkeiten.mode": {"auto": "Prüfen und selbst einrichten", "fragen": "Prüfen und Bescheid geben", "aus": "Aus"},
    "push.done": {"weg": "Nur wenn ich nicht hinschaue", "immer": "Immer", "aus": "Aus"},
    "chat.progress": {"aus": "Aus", "kurz": "Kurz", "normal": "Normal"},
    "live.confirm": {"wichtig": "Vor Wichtigem", "jeder": "Vor jedem Klick und Tippen"},
    "live.refine": {"auto": "Wenn nötig", "an": "Immer", "aus": "Nie"},
    "backup.auto": {"wöchentlich": "Jede Woche", "täglich": "Jeden Tag", "aus": "Aus"},
    "nightshift.mode": {"nachts": "Nachts zur Uhrzeit", "pause": "Wenn ich länger weg bin", "knopf": "Nur auf Knopfdruck"},
}

SECRET_NAMES = {
    **{f"{k}_api_key": f"{v['label']} API-Key" for k, v in PROVIDERS.items() if not v.get("no_key")},
    "github_token": "GitHub-Token (nur nötig, wenn das Repository privat ist)",
    "elevenlabs_api_key": "ElevenLabs API-Key (Stimmen & Spracherkennung)",
    "deepgram_api_key": "Deepgram API-Key (Stimmen & Spracherkennung)",
    "telegram_bot_token": "Telegram Bot-Token (von @BotFather)",
    "discord_bot_token": "Discord Bot-Token",
    "slack_bot_token": "Slack Bot-Token (xoxb-…)",
    "slack_app_token": "Slack App-Token (xapp-…)",
    "matrix_access_token": "Matrix Access-Token",
    "email_password": "E-Mail-Passwort (App-Passwort)",
    "ntfy_token": "ntfy Zugangs-Token (optional)",
    "webhook_secret": "Webhook-Geheimwort",
    "dev_token": "Entwickler-Schlüssel",
    "brave_api_key": "Brave Search API-Key",
    "tavily_api_key": "Tavily API-Key",
    "exa_api_key": "Exa API-Key (KI-Suche)",
    "serper_api_key": "Serper API-Key (Google-Suche)",
    "firecrawl_api_key": "Firecrawl API-Key (Suchen & Webseiten lesen)",
    "jina_api_key": "Jina API-Key (Webseiten lesen – optional)",
    "searxng_url": "SearXNG-Adresse",
}

_lock = threading.RLock()


# Vom Anbieter abgeschaltete Modelle → Ersatz. Wird beim Start auf gespeicherte Einstellungen angewendet (also auch nach einem
# Update); Wechsel, die Flexano selbst gefunden hat (modellwechsel.py), stehen zusätzlich in models.retired.
RETIRED = {
    "groq:meta-llama/llama-4-scout-17b-16e-instruct": "groq:qwen/qwen3.8-27b",  # bei Groq seit 17.07.2026 abgeschaltet
}


def upgrade(data: dict) -> None:
    """Einstellungen aus älteren Fassungen auf den heutigen Stand bringen."""
    retire_models(data)
    tools = data.get("tools") or {}
    if tools.get("web_search_engine") == "duckduckgo":  # heißt jetzt „gratis“: mehrere Dienste ohne Key, der beste zuerst
        tools["web_search_engine"] = "gratis"


def retire_models(data: dict) -> bool:
    """Abgeschaltete Modelle in allen Rollen ersetzen. True = etwas geändert."""
    models = data.get("models") or {}
    table = {**(models.get("retired") or {}), **RETIRED}
    if not table:
        return False

    def new(ref):
        seen = set()
        while ref in table and ref not in seen:
            seen.add(ref)
            ref = table[ref]
        return ref

    def fix(v):
        if isinstance(v, str):
            return new(v)
        if isinstance(v, list):
            out = []
            for r in v:
                r = new(r) if isinstance(r, str) else r
                if r not in out:
                    out.append(r)
            return out
        return v
    changed = False
    holders = [(models, k) for k in ("free_main", "free_fast", "free_checker", "premium", "vision", "speech_to_text", "local")]
    holders += [(models.get("routes") or {}, k) for k in (models.get("routes") or {})]
    holders += [(data.get("live") or {}, k) for k in ("models", "text_models", "head_models")]
    for d, k in holders:
        if k in d:
            v = fix(d[k])
            if v != d[k]:
                d[k] = v
                changed = True
    return changed


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


REPAIRS = ablage.REPAIRS  # was beim Laden automatisch repariert wurde (für den Doktor)


def _read_json(p: Path) -> dict:
    """Liest JSON. Ist die Datei kaputt, wird sie beiseitegelegt und die letzte gute Kopie (.bak) genommen."""
    return ablage.read_json(p, {})


def _write_json(p: Path, data: dict) -> None:
    ablage.write_json(p, data, private=True, backup=True, indent=2)  # auch die Einstellungen: darin steht das Zugangs-Passwort


class Settings:
    _stored = ""  # zuletzt gespeicherter Stand der Einstellungen (zum Vergleichen)

    def _mtimes(self):
        try:
            a = SETTINGS_FILE.stat().st_mtime_ns
        except Exception:
            a = 0
        try:
            b = SECRETS_FILE.stat().st_mtime_ns
        except Exception:
            b = 0
        return a, b

    def _fresh(self, force: bool = False):
        """Hat jemand anderes (Terminal-Befehl, Dashboard, zweiter Prozess) die Dateien geändert? Dann neu einlesen."""
        import time as _t
        now = _t.monotonic()
        if not force and now - getattr(self, "_chk", 0) < 1:
            return
        self._chk = now
        a, b = self._mtimes()
        old = self._mt
        if a != old[0]:
            self.data = _deep_merge(DEFAULTS, _read_json(SETTINGS_FILE))
            upgrade(self.data)  # z. B. eine zurückgespielte Sicherung mit alten Modellen
            self._stored = ""  # auf der Platte steht jetzt etwas anderes als zuletzt gespeichert
        if b != old[1]:
            self.secrets = _read_json(SECRETS_FILE)
        self._mt = (a, b)

    def __init__(self):
        self._mt = self._mtimes()  # vor dem Lesen: ändert jemand die Dateien gerade jetzt, wird gleich neu gelesen
        stored = _read_json(SETTINGS_FILE)
        self.data = _deep_merge(DEFAULTS, stored)
        self.secrets = _read_json(SECRETS_FILE)
        if self.secrets and any("secrets" in r for r in REPAIRS):
            _write_json(SECRETS_FILE, self.secrets)  # reparierte Keys gleich wieder sicher speichern
        # Neue Werkzeuge aus Updates einschalten (aber nichts, was du selbst ausgeschaltet hast)
        seen = set(self.data.get("_seen_tools") or [])
        if not seen:
            seen = {"shell", "read_file", "write_file", "edit_file", "list_dir", "python", "web_search", "web_fetch", "calculator",
                    "memory", "skills", "session_search", "delegate", "agents", "schedule", "telegram_send", "desktop", "now"}
        enabled = list(self.data["tools"]["enabled"])
        for t in DEFAULTS["tools"]["enabled"]:
            if t not in seen and t not in enabled:
                enabled.append(t)
        self.data["tools"]["enabled"] = enabled
        self.data["_seen_tools"] = sorted(seen | set(DEFAULTS["tools"]["enabled"]))
        upgrade(self.data)
        if self.data != stored:  # sonst würde jeder Terminal-Befehl die Datei neu schreiben und dabei Änderungen des Servers überholen
            self.save()

    def get(self, path: str, default=None):
        self._fresh()
        cur = self.data
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set(self, path: str, value) -> None:
        with _lock:
            self._fresh(force=True)
            parts = path.split(".")
            cur = self.data
            for p in parts[:-1]:
                cur = cur.setdefault(p, {})
            cur[parts[-1]] = value
            if path == "access.level":
                self.data.setdefault("access", {})["full_since"] = time.time() if value == "voll" else 0
            self.save()

    def update(self, new: dict) -> None:
        with _lock:
            self._fresh(force=True)
            before = (self.data.get("access") or {}).get("level")
            self.data = _deep_merge(self.data, new)
            acc = self.data.get("access") or {}
            if acc.get("level") != before and "level" in ((new or {}).get("access") or {}):
                acc["full_since"] = time.time() if acc.get("level") == "voll" else 0
            self.save()

    def replace_all(self, new: dict) -> None:
        with _lock:
            self.data = _deep_merge(DEFAULTS, new)
            upgrade(self.data)
            self.save()

    def save(self) -> None:
        with _lock:
            text = json.dumps(self.data, sort_keys=True, default=str)
            if text == self._stored and self._mtimes()[0] == self._mt[0]:
                return  # nichts geändert und niemand sonst hat geschrieben → Platte schonen
            _write_json(SETTINGS_FILE, self.data)
            self._mt, self._stored = self._mtimes(), text

    # ---- Secrets -------------------------------------------------------
    def secret(self, name: str) -> str:
        self._fresh()
        env = os.environ.get(name.upper())
        return env or self.secrets.get(name, "")

    def set_secret(self, name: str, value: str) -> None:
        with _lock:
            self._fresh(force=True)
            if value:
                self.secrets[name] = value.strip()
            else:
                self.secrets.pop(name, None)
            _write_json(SECRETS_FILE, self.secrets)
            self._mt = self._mtimes()

    # ---- Mehrere Keys pro Anbieter (Key-Rotation) ----------------------
    def api_keys(self, provider: str) -> list[str]:
        """Alle Keys eines Anbieters: erst der Haupt-Key, dann die zusätzlichen."""
        keys = [self.secret(f"{provider}_api_key")] + list(self.secrets.get(f"{provider}_api_key_extra") or [])  # secret() liest frisch ein
        out = []
        for k in keys:
            k = (k or "").strip()
            if k and k not in out:
                out.append(k)
        return out

    def add_api_key(self, provider: str, key: str) -> int:
        key = key.strip()
        with _lock:
            self._fresh(force=True)
            if not self.secrets.get(f"{provider}_api_key"):
                self.secrets[f"{provider}_api_key"] = key
            elif key not in self.api_keys(provider):
                self.secrets.setdefault(f"{provider}_api_key_extra", []).append(key)
            _write_json(SECRETS_FILE, self.secrets)
            self._mt = self._mtimes()
        return len(self.api_keys(provider))

    def remove_api_key(self, provider: str, index: int) -> None:
        with _lock:
            self._fresh(force=True)
            shown = self.api_keys(provider)
            if not 0 <= index < len(shown):
                return
            keys = []  # nur, was in der Datei steht: Ein Key aus der Umgebung gehört nicht hinein
            for k in [self.secrets.get(f"{provider}_api_key"), *(self.secrets.get(f"{provider}_api_key_extra") or [])]:
                k = (k or "").strip()
                if k and k != shown[index] and k not in keys:
                    keys.append(k)
            if keys:
                self.secrets[f"{provider}_api_key"] = keys[0]
            else:
                self.secrets.pop(f"{provider}_api_key", None)
            extra = keys[1:]
            if extra:
                self.secrets[f"{provider}_api_key_extra"] = extra
            else:
                self.secrets.pop(f"{provider}_api_key_extra", None)
            _write_json(SECRETS_FILE, self.secrets)
            self._mt = self._mtimes()

    def key_previews(self, provider: str) -> list[str]:
        return [(k[:4] + "…" + k[-4:]) if len(k) > 10 else "•••" for k in self.api_keys(provider)]

    def secrets_status(self) -> dict:
        out = {}
        names = dict(SECRET_NAMES)
        for cp in self.data.get("custom_providers", {}):
            names[f"{cp}_api_key"] = f"{cp} API-Key"
        for k, label in names.items():
            v = self.secret(k)
            out[k] = {"label": _i18n.t(label), "set": bool(v), "preview": (v[:4] + "…" + v[-4:]) if len(v) > 10 else ("•••" if v else "")}
        return out

    # ---- Anbieter ------------------------------------------------------
    def providers(self) -> dict:
        out = {}
        for k, meta in PROVIDERS.items():
            conf = self.data["providers"].get(k, {})
            out[k] = {**meta, **conf, "has_key": bool(self.secret(f"{k}_api_key")) or bool(meta.get("no_key")),
                      "key_count": len(self.api_keys(k))}
        for k, conf in self.data.get("custom_providers", {}).items():
            out[k] = {"label": conf.get("label", k), "kind": conf.get("kind", "openai"), "free": conf.get("free", True),
                      "key_url": "", "enabled": conf.get("enabled", True), "base_url": conf.get("base_url", ""),
                      "custom": True, "has_key": bool(self.secret(f"{k}_api_key")) or conf.get("no_key", False),
                      "no_key": conf.get("no_key", False)}
        return out

    def public(self) -> dict:
        d = copy.deepcopy(self.data)
        if d["server"].get("password"):
            d["server"]["password"] = "********"
        return d


settings = Settings()
