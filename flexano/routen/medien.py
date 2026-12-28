"""Server-Bereich: Medien, Galerie, lokale Modelle und 3D-Werkstatt.

Wird am Ende von server.py geladen und hängt seine Routen an dieselbe App.
"""
from __future__ import annotations

# ruff: noqa: F401  (gemeinsame Namen aus dem Server)
from ..fehler import nebenbei
from .. import local as local_mod
from .. import media as media_mod
from .. import modell3d, papierkorb
from ..server import (  # noqa: E402
    FileResponse,
    HTTPException,
    Path,
    _t,
    app,
    asyncio,
    settings,
)
from .. import server as _srv  # noqa: E402
from ..tools import _int  # noqa: E402


async def broadcast(ev):  # beim Aufruf nachschlagen (Tests können server.broadcast ersetzen)
    await _srv.broadcast(ev)


# ------------------------------------------------------------------ Medien & Galerie
@app.get("/api/media")
async def media_list(kind: str = ""):
    return {"items": await asyncio.to_thread(media_mod.gallery, kind), "providers": {k: media_mod.available(k) for k in media_mod.ORDER},
            "settings": settings.get("media") or {}}


@app.post("/api/media/create")
async def media_create(body: dict):
    kind, prompt, wer = str(body.get("kind") or "image"), str(body.get("prompt") or "").strip(), str(body.get("provider") or "")
    if not prompt:
        raise HTTPException(400, _t("Beschreibung fehlt"))

    async def melden(text: str):
        await broadcast({"type": "media_status", "kind": kind, "text": text})
    try:
        if kind == "music":
            r = await media_mod.music(prompt, _int(body.get("seconds"), 30, 3, 180), wer, melden)
        elif kind == "video":
            r = await media_mod.video(prompt, _int(body.get("seconds"), 8, 2, 120), wer, melden)
        else:
            r = await media_mod.image(prompt, _int(body.get("width"), 1024, 64, 4096), _int(body.get("height"), 1024, 64, 4096), wer, melden)
    except Exception as e:
        raise HTTPException(400, str(e)[:600])
    await broadcast({"type": "media_done", "kind": kind, **r})
    return r


@app.delete("/api/media")
async def media_delete(path: str):
    p = Path(path).resolve()
    root = (Path(settings.get("tools.workdir")) ).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(400, _t("Nur Dateien aus dem Arbeitsordner"))
    return {"ok": True, "papierkorb": await asyncio.to_thread(papierkorb.weg, p, "datei")}


# ------------------------------------------------------------------ Lokale Modelle


@app.get("/api/local")
async def local_status():
    return await local_mod.status()


@app.post("/api/local/pull")
async def local_pull(body: dict):
    name = local_mod.name_pruefen(body.get("name", ""))
    nebenbei(local_mod.pull(name, broadcast))
    return {"ok": True, "name": name}


@app.post("/api/local/stop")
async def local_stop(body: dict):
    return {"ok": local_mod.pull_stop(str(body.get("name") or ""))}


@app.post("/api/local/use")
async def local_use(body: dict):
    return local_mod.use(body.get("ref", ""), body.get("role", "local"))


@app.delete("/api/local/{name:path}")
async def local_delete(name: str):
    return {"ok": await local_mod.delete(name)}



# ------------------------------------------------------------------ 3D-Werkstatt
@app.get("/api/modelle3d")
async def modelle3d_liste():
    return {"items": await asyncio.to_thread(modell3d.all_models), "meshy": bool(modell3d.meshy_key())}


@app.get("/api/modelle3d/{name}/datei/{fmt}")
async def modell3d_datei(name: str, fmt: str):
    f = {"glb": "modell.glb", "stl": "modell.stl", "obj": "modell.obj", "png": "vorschau.png"}.get(fmt)
    p = modell3d.mdir(name) / (f or "-")
    if not f or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, filename=None if fmt == "png" else f"{modell3d.mdir(name).name}.{fmt}",
                        headers={"Cache-Control": "no-cache"})


@app.post("/api/modelle3d/{name}/{action}")
async def modell3d_aktion(name: str, action: str):
    d = modell3d.mdir(name)
    if not (d / "modell.json").exists():
        raise HTTPException(404)
    if action == "zeigen":
        from .. import viewer
        await viewer.show({"path": str(d / "modell.glb"), "title": modell3d.meta(d).get("title") or d.name})
        return {"ok": True}
    if action == "zurueck":
        return {"text": await asyncio.to_thread(modell3d.rollback, d.name)}
    if action == "ordner":
        from .. import apps
        return {"text": str(await apps.tool({"action": "open", "path": str(d)}))}
    raise HTTPException(400)


@app.delete("/api/modelle3d/{name}")
async def modell3d_loeschen(name: str):
    d = modell3d.mdir(name)
    if not (d / "modell.json").exists():
        raise HTTPException(404)
    return {"ok": True, "papierkorb": await asyncio.to_thread(papierkorb.weg, d, "modell3d", modell3d.meta(d).get("title") or d.name)}
