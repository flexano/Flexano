"""Server-Bereich: Doktor und Entwickler-API.

Wird am Ende von server.py geladen und hängt seine Routen an dieselbe App.
"""
from __future__ import annotations

# ruff: noqa: F401  (gemeinsame Namen aus dem Server)
import os
import shutil

from .. import team
from ..server import (  # noqa: E402
    File,
    FileResponse,
    HTMLResponse,
    HTTPException,
    JSONResponse,
    Path,
    Request,
    SKILLS_DIR,
    UploadFile,
    _Resp,
    _t,
    _time,
    agent_mod,
    app,
    asyncio,
    devkit,
    doctor,
    extensions,
    featurebau,
    features,
    json,
    migrate,
    settings,
    store,
)


# ---- Doktor
@app.get("/api/doctor")
async def doctor_last():
    return doctor.LAST


@app.post("/api/doctor/run")
async def doctor_run(body: dict | None = None):
    b = body or {}
    return await doctor.run(fix=b.get("fix", True), live=True, test_models=bool(b.get("thorough")))


@app.post("/api/doctor/explain")
async def doctor_explain():
    if not doctor.LAST["findings"]:
        await doctor.run(fix=True, live=True)
    try:
        return {"text": await doctor.explain()}
    except Exception as e:
        return {"text": f"Die KI-Erklärung geht gerade nicht ({e}). Die Liste unten zeigt trotzdem alle Probleme."}


# ================================================================== Erweiterungen & Werkstatt


@app.get("/api/extensions")
async def ext_list():
    return extensions.all_info()


@app.post("/api/extensions/new")
async def ext_new(body: dict):
    from ..ext_templates import TEMPLATES
    name = extensions.slug(body.get("name") or "meine-erweiterung")
    if (extensions.EXT_DIR / name).exists():
        raise HTTPException(400, _t("Gibt es schon"))
    tpl = TEMPLATES.get(body.get("template") or "leer", TEMPLATES["leer"])
    files = {k: v.replace("{{name}}", name) for k, v in tpl.items()}
    if body.get("files"):
        files.update(body["files"])
    extensions.save_files(name, files)
    return {"name": name}


MAIN_FILES = ("extension.json", "main.py", "page.html", "README.md")


@app.get("/api/extensions/{name}/files")
async def ext_files(name: str):
    d = extensions.EXT_DIR / extensions.slug(name)
    return {f.name: f.read_text("utf-8", "replace") for f in sorted(d.iterdir()) if f.is_file() and f.name in MAIN_FILES} if d.exists() else {}


@app.post("/api/extensions/{name}/files")
async def ext_save(name: str, body: dict):
    files = body.get("files") or {}
    if "main.py" in files:
        err = extensions.check_code(files["main.py"])
        if err:
            raise HTTPException(400, err)
    if "extension.json" in files:
        try:
            if not isinstance(json.loads(files["extension.json"]), dict):
                raise ValueError(_t("muss mit { beginnen"))
        except ValueError as e:
            raise HTTPException(400, f"extension.json: {e}")
    n = extensions.slug(name)
    if any(files.get(f) is not None and files[f] != alt for f, alt in featurebau._current(n).items()):
        featurebau.backup(n)  # auch deine eigenen Änderungen lassen sich mit „Vorige Version“ zurücknehmen
    n = extensions.save_files(n, files)
    info = await extensions.load(n) if extensions.enabled(n) else {}
    return {"name": n, "error": info.get("error", ""), "trace": info.get("trace", "")}


@app.post("/api/extensions/{name}/enable")
async def ext_enable(name: str, body: dict):
    name = extensions.slug(name)
    try:
        await extensions.set_enabled(name, bool(body.get("on")))
    except ValueError as e:
        return {"ok": False, "error": str(e), "trace": "", "provides": []}
    i = extensions.LOADED.get(name, {})
    return {"error": i.get("error", ""), "trace": i.get("trace", "")}


@app.post("/api/extensions/{name}/zurueck")
async def ext_rollback(name: str):
    return {"text": await featurebau.rollback(extensions.slug(name))}


@app.post("/api/extensions/{name}/reload")
async def ext_reload(name: str):
    name = extensions.slug(name)
    if not extensions.enabled(name):
        raise HTTPException(400, _t("Die Erweiterung ist ausgeschaltet."))
    i = await extensions.load(name)
    return {"error": i.get("error", ""), "trace": i.get("trace", ""), "provides": i.get("provides", [])}


@app.delete("/api/extensions/{name}")
async def ext_delete(name: str):
    return {"ok": True, "papierkorb": await extensions.delete(name)}


@app.post("/api/extensions/{name}/settings")
async def ext_settings(name: str, body: dict):
    settings.set(f"extensions.{extensions.slug(name)}", body.get("data") or {})
    return {"ok": True}


@app.post("/api/extensions/{name}/open")
async def ext_open(name: str):
    return {"msg": await asyncio.to_thread(devkit.open_folder, extensions.EXT_DIR / extensions.slug(name))}


@app.get("/api/extensions/{name}/export")
async def ext_export(name: str):
    n = extensions.slug(name)
    return _Resp(extensions.export_zip(n), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="flexano-erweiterung-{n}.zip"'})


@app.post("/api/extensions/import")
async def ext_import(file: UploadFile = File(...)):
    if (file.size or 0) > 20_000_000:
        raise HTTPException(400, _t("Die Datei ist zu groß."))
    return {"name": extensions.import_zip(await file.read())}


@app.api_route("/api/ext/{name}/{route}", methods=["GET", "POST"])
async def ext_route(name: str, route: str, request: Request):
    body = {}
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
    else:
        body = dict(request.query_params)
    try:
        return JSONResponse(await extensions.route(name, route, body))
    except extensions.NichtGefunden as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"{type(e).__name__}: {e}")


@app.get("/ext/{name}/page")
async def ext_page(name: str):
    p = extensions.EXT_DIR / extensions.slug(name) / "page.html"
    if not p.exists():
        raise HTTPException(404)
    return HTMLResponse(p.read_text("utf-8"), headers={"Cache-Control": "no-store"})


@app.post("/api/devkit/generate")
async def dev_generate(body: dict):
    try:
        return await devkit.generate(body.get("kind", "tool"), body.get("description", ""), body.get("current"), body.get("error", ""))
    except Exception as e:
        raise HTTPException(500, _t("Die KI konnte gerade nichts erzeugen: {e}", e=e))


@app.post("/api/devkit/tool/save")
async def dev_tool_save(body: dict):
    r = devkit.save_tool_file(body.get("code", ""))
    if not r["ok"]:
        raise HTTPException(400, r["error"])
    return r


@app.post("/api/devkit/open")
async def dev_open(body: dict):
    target = {"plugins": features.PDIR, "extensions": extensions.EXT_DIR, "skills": SKILLS_DIR}.get(body.get("what"), extensions.EXT_DIR)
    return {"msg": await asyncio.to_thread(devkit.open_folder, target)}


@app.get("/api/skillgallery")
async def skills_gallery(path: str):
    base = Path(path).expanduser()
    if not base.is_dir():
        raise HTTPException(400, _t("Ordner gibt es nicht"))

    def suchen() -> list[dict]:
        have, out, ende = {s["name"] for s in store.skills_all()}, [], _time.time() + 20
        for ort, ordner, dateien in os.walk(base):  # ohne versteckte Ordner und Paket-Ablagen; ein riesiger Ordner hält nichts auf
            ordner[:] = sorted(o for o in ordner if not o.startswith(".") and o not in ("node_modules", "__pycache__", "venv", "site-packages"))
            if "SKILL.md" in dateien and (s := store._parse_skill(p := Path(ort) / "SKILL.md")):
                out.append({"path": str(p.parent), "name": s["name"], "description": s["description"][:300],
                            "category": p.parent.parent.name if p.parent.parent != base else "", "installed": s["name"] in have})
            if len(out) >= 800 or _time.time() > ende:
                break
        return out
    return await asyncio.to_thread(suchen)


@app.post("/api/skillgallery/import")
async def skills_gallery_import(body: dict):
    def kopieren() -> int:
        n = 0
        for src in map(Path, body.get("paths") or []):
            dest = SKILLS_DIR / "importiert" / (store._slug(src.name) or "skill")
            if (src / "SKILL.md").exists() and not dest.exists():
                shutil.copytree(src, dest, ignore=shutil.ignore_patterns("*.pyc", "__pycache__", "node_modules", ".git"), ignore_dangling_symlinks=True)
                n += 1
        return n
    return {"count": await asyncio.to_thread(kopieren)}



# ================================================================== Entwickeln mit jedem Werkzeug
@app.get("/api/devkit/info")
async def dev_info():
    from ..remote import lan_ip
    return {"editors": await asyncio.to_thread(devkit.detect_editors), "editor": settings.get("devkit.editor") or "auto", "editor_cmd": settings.get("devkit.editor_cmd") or "",
            "dev_token_set": bool(settings.secret("dev_token")), "root": str(Path(__file__).resolve().parent.parent.parent),
            "ext_dir": str(extensions.EXT_DIR), "port": settings.get("server.port"), "host": settings.get("server.host"), "ip": lan_ip()}


@app.post("/api/devkit/editor")
async def dev_editor(body: dict):
    settings.set("devkit.editor", body.get("editor") or "auto")
    settings.set("devkit.editor_cmd", body.get("editor_cmd") or "")
    return {"ok": True}


@app.post("/api/devkit/token")
async def dev_token(body: dict | None = None):
    import secrets as _s
    if (body or {}).get("delete"):
        settings.set_secret("dev_token", "")
        return {"ok": True}
    tok = "flexano-dev-" + _s.token_urlsafe(24)
    settings.set_secret("dev_token", tok)
    return {"token": tok}


@app.post("/api/devkit/link")
async def dev_link(body: dict):
    try:
        n = devkit.link_folder(body["path"], body.get("name", ""), body.get("template", "leer"))
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"name": n}


@app.get("/flexano-dev.py")
async def dev_script():
    """Das Entwickler-Werkzeug zum Herunterladen (auch auf andere Rechner)."""
    return FileResponse(Path(__file__).resolve().parent.parent.parent / "tools" / "flexano-dev.py", media_type="text/x-python", filename="flexano-dev.py")


# ---- Entwickler-API (für flexano-dev.py, MCP, andere Rechner, Online-IDEs) – mit Entwickler-Schlüssel
@app.get("/api/dev/extensions")
async def dapi_list():
    return [{k: v for k, v in x.items() if k not in ("trace",)} for x in extensions.all_info()]


@app.get("/api/dev/extensions/{name}")
async def dapi_get(name: str):
    return await ext_files(name)


@app.put("/api/dev/extensions/{name}")
async def dapi_put(name: str, body: dict):
    files = {k: v for k, v in (body.get("files") or {}).items() if k in MAIN_FILES}
    if "main.py" in files and extensions.check_code(files["main.py"]):
        return {"ok": False, "error": extensions.check_code(files["main.py"])}
    n = extensions.save_files(name, files)
    devkit.write_helpers(extensions.EXT_DIR / n)
    if body.get("enable"):
        await extensions.set_enabled(n, True)
    info = await extensions.load(n) if extensions.enabled(n) else {}
    return {"ok": not info.get("error"), "name": n, "enabled": extensions.enabled(n), "error": info.get("error", ""),
            "trace": info.get("trace", ""), "provides": info.get("provides", [])}


@app.post("/api/dev/extensions/{name}/enable")
async def dapi_enable(name: str, body: dict):
    try:
        await extensions.set_enabled(name, bool(body.get("on", True)))
    except ValueError as e:
        return {"ok": False, "error": str(e), "trace": "", "provides": []}
    i = extensions.LOADED.get(name, {})
    return {"ok": not i.get("error"), "error": i.get("error", ""), "trace": i.get("trace", ""), "provides": i.get("provides", [])}


@app.post("/api/dev/extensions/{name}/tool")
async def dapi_tool(name: str, body: dict):
    tool = next((t for t in extensions.tools() if t.name == body.get("tool") and t.group == f"ext:{name}"), None)
    if not tool:
        return {"ok": False, "error": _t("Werkzeug nicht gefunden (Erweiterung eingeschaltet?)")}
    from ..tools import Ctx
    async def _e(ev):
        pass
    try:
        return {"ok": True, "result": await tool.fn(body.get("args") or {}, Ctx(emit=_e, approve=None))}
    except Exception as e:
        import traceback as _tb
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": _tb.format_exc()[-2000:]}


@app.post("/api/dev/extensions/{name}/route")
async def dapi_route(name: str, body: dict):
    try:
        return {"ok": True, "result": await extensions.route(name, body.get("route", ""), body.get("body") or {})}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.get("/api/dev/logs")
async def dapi_logs(n: int = 50):
    return [{"zeit": _time.strftime("%H:%M:%S", _time.localtime(l["ts"])), "level": l["level"], "text": l["msg"]}
            for l in reversed(store.q("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (min(n, 500),)))]


@app.post("/api/dev/ask")
async def dapi_ask(body: dict):
    sid = store.new_session(title="👩‍💻 " + (body.get("text") or "")[:40], source="entwickler")
    async def _e(ev):
        pass
    return {"answer": await agent_mod.Agent(_e, source="entwickler").run(body.get("text", ""), sid)}


@app.get("/api/dev/guide")
async def dapi_guide():
    return {"text": (extensions.EXT_DIR / "ANLEITUNG.md").read_text("utf-8")}


@app.post("/api/dev/generate")
async def dapi_generate(body: dict):
    return await dev_generate(body)



# ================================================================== Umzug & Sync (Hermes / OpenClaw)
@app.get("/api/migrate")
async def mig_state():
    return {"targets": migrate.detect(), "items": migrate.items_labels()}


@app.post("/api/migrate/{kind}/einstellungen")
async def mig_settings2(kind: str, body: dict):
    return await mig_settings(kind, body)


@app.post("/api/migrate/{kind}/{action}")
async def mig_run(kind: str, action: str, body: dict | None = None):
    if kind not in ("hermes", "openclaw") or action not in ("import", "export", "sync", "preview"):
        raise HTTPException(400, _t("Unbekannt"))
    b = body or {}
    if b.get("path") is not None:
        settings.set(f"sync.{kind}.path", b["path"])
    loop = asyncio.get_running_loop()
    if action == "preview":
        return migrate.preview(kind)
    if not migrate.paths(kind)["base"].exists() and action != "export":
        raise HTTPException(400, _t("Ordner nicht gefunden: {pfad}", pfad=migrate.paths(kind)["base"]))
    items = b.get("items") or ["memory", "user", "skills"]
    fn = {"import": migrate.import_from, "export": migrate.export_to}.get(action)
    log = await loop.run_in_executor(None, (lambda: fn(kind, items)) if fn else (lambda: migrate.sync(kind)))
    return {"log": log}


@app.post("/api/migrate/{kind}/settings")
async def mig_settings(kind: str, body: dict):
    cur = dict(settings.get(f"sync.{kind}") or {})
    cur.update({k: v for k, v in body.items() if k in ("enabled", "path", "interval", "items")})
    settings.set(f"sync.{kind}", cur)
    return {"ok": True}



# ================================================================== Team-Stammbaum
@app.get("/api/team")
async def team_state():
    from ..tools import TOOLS, namen
    return {"agents": [{**a, "tools": namen(a.get("tools"))[0]} for a in store.agents_all()], "stats": team.stats(), "models": team.model_catalog(),
            "templates": {k: v["label"] for k, v in team.TEMPLATES.items()},
            "root": {"name": settings.get("general.name"), "model": (settings.get("models.free_main") or [""])[0],
                     "premium": (settings.get("models.premium") or [""])[0], "level": settings.get("regler.level")},
            "tools": sorted(TOOLS)}


@app.post("/api/team/save")
async def team_save(body: dict):
    msg = store.agent_save(body.get("agent") or {}, body.get("old_name") or "")
    if not msg.startswith("Agent"):
        raise HTTPException(400, msg)
    return {"msg": msg}


@app.post("/api/team/move")
async def team_move(body: dict):
    a = store.agent_get(body["name"])
    if not a:
        raise HTTPException(404, _t("Agent nicht gefunden"))
    a["parent"] = body.get("parent") or ""
    msg = store.agent_save(a)
    if not msg.startswith("Agent"):
        raise HTTPException(400, msg)
    return {"msg": msg}


@app.delete("/api/team/{name}")
async def team_delete(name: str):
    return {"ok": True, "papierkorb": store.agent_delete(name)}


@app.post("/api/team/design")
async def team_design(body: dict):
    try:
        return await team.design(body.get("goal", ""))
    except Exception as e:
        raise HTTPException(500, _t("Der Team-Architekt konnte gerade nichts planen: {e}", e=e))


@app.post("/api/team/apply")
async def team_apply(body: dict):
    return {"log": team.apply_plan(body.get("plan") or {}, body.get("only"))}


@app.get("/api/team/automodels")
async def team_automodels(keep: int = 0):
    return team.auto_models(bool(keep))


@app.post("/api/team/automodels/apply")
async def team_automodels_apply(body: dict):
    n = 0
    for it in body.get("items") or []:
        a = store.agent_get(it["name"])
        if a:
            a["model"] = it.get("new", "")
            store.agent_save(a)
            n += 1
    return {"count": n}


@app.post("/api/team/template")
async def team_template(body: dict):
    return {"log": team.apply_template(body.get("key", ""))}


@app.get("/api/team/export")
async def team_export():
    from fastapi.responses import Response
    data = json.dumps({"flexano_team": 1, "agents": store.agents_all()}, ensure_ascii=False, indent=2)
    return Response(data, media_type="application/json", headers={"Content-Disposition": 'attachment; filename="flexano-team.json"'})


@app.post("/api/team/import")
async def team_import(body: dict):
    agents = [a for a in body.get("agents") or [] if isinstance(a, dict) and str(a.get("name") or "").strip()] if isinstance(body.get("agents"), list) else []
    if not agents:
        raise HTTPException(400, _t("Datei ist kein Flexano-Team"))
    names = {a.get("name") for a in agents}
    agents.sort(key=lambda a: 1 if a.get("parent") in names else 0)
    return {"log": [store.agent_save(a) for a in agents]}
