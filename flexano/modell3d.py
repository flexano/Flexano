"""3D-Werkstatt: 3D-Modelle erstellen lassen – mit JEDER KI.

So geht's ohne spezielle 3D-KI: Die KI schreibt einen Bauplan (kurzes JavaScript mit Grundformen, Drehkörpern, Schrift,
Extrusionen …). Flexano baut ihn in einem unsichtbaren Browser ohne Internet zusammen, prüft, ob etwas in der Luft hängt, lässt
vier Ansichten von einem Bild-Modell prüfen, bessert nach und speichert GLB (Ansehen/AR), STL (3D-Druck) und OBJ. Jede Version
wird gesichert. Optional: Meshy (echte KI-3D-Modelle, z. B. Figuren/Tiere) mit eigenem Schlüssel im Tresor.
"""
from __future__ import annotations
from .fehler import swallowed

import asyncio
import base64
import json
import posixpath
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

from . import ablage, probelauf, schutz, store, versionen
from .config import settings
from .i18n import t as _t
from .tools import S, tool

WEB = Path(__file__).parent / "web"
EXT3D = (".glb", ".gltf", ".obj", ".stl", ".ply", ".fbx", ".3mf", ".dae")
HTTP_TRANSPORT = None  # nur für Tests (Meshy)
GEBAUT = {"modell.glb", "modell.stl", "modell.obj", "vorschau.png", "ansichten.png", "bauplan.js"}  # das hat Flexano gemacht, der Rest gehört dem Nutzer


def root() -> Path:
    d = Path(settings.get("tools.workdir") or (Path.home() / "Flexano")).expanduser() / "3D-Modelle"
    d.mkdir(parents=True, exist_ok=True)
    return d


def mdir(name: str) -> Path:
    return root() / versionen.kurzname(name)


def meta(d: Path) -> dict:
    return ablage.read_json(d / "modell.json", {}, dict)


def all_models() -> list[dict]:
    out = []
    for d in root().iterdir():
        if not (d / "modell.json").is_file():
            continue
        m, da = meta(d), {f.name for f in d.iterdir()}
        s = m.get("stats") or {}
        out.append({"name": d.name, "title": m.get("title") or d.name, "request": m.get("request", ""), "updated": m.get("updated", 0),
                    "size": s.get("size"), "triangles": s.get("triangles"), "source": m.get("source", "code"), "versions": len(versionen.liste(d)),
                    "path": str(d), "files": [f for f in ("modell.glb", "modell.stl", "modell.obj") if f in da], "preview": "vorschau.png" in da})
    return sorted(out, key=lambda m: -m["updated"])


def versions(name: str) -> list[str]:
    return versionen.liste(mdir(name))


def rollback(name: str) -> str:
    d = mdir(name)
    m = meta(d)
    return versionen.zurueck(d, "modell3d", "modell.json", m.get("title") or d.name, lambda rel: rel in GEBAUT or rel in m.get("attached", []))


# ------------------------------------------------------------------ Werkbank (unsichtbarer Browser)
async def bench(task: dict, files: dict[str, Path] | None = None) -> dict:
    """task: {"code": …} oder {"file": name}, "export": ["glb","stl","obj"]. files: Dateien, die H.load/„file“ lesen darf.
    → {"ok", "error", "stats", "schwebt", "preview" (vier Ansichten), "bild", "files"}; „browser“: False = hier geht es gar nicht."""
    task = {**task, "texte": {"vorne": _t("vorne"), "rechts": _t("rechts"), "oben": _t("oben"), "schraeg": _t("schräg"), "dreiecke": _t("Dreiecke")}}
    wege = {"/vendor/": WEB / "vendor", "/bank.html": WEB / "modell3d.html", **{f"/work/{n}": p for n, p in (files or {}).items()}}
    try:
        async with probelauf.offen(wege, webgl=True) as buehne:
            page = await buehne.seite()
            logs: list[str] = []
            page.on("console", lambda m: logs.append(m.text) if m.type == "error" else None)
            await page.goto(buehne.adresse + "bank.html", wait_until="load", timeout=30000)
            await page.wait_for_function("window.ready === true", timeout=30000)
            res = await asyncio.wait_for(page.evaluate("t => window.flex(t)", task), 120)
            if not res.get("ok") and not res.get("error"):
                res["error"] = " | ".join(logs[:3]) or _t("Unbekannter Fehler")
            return res
    except probelauf.KeinBrowser as e:
        return {"ok": False, "browser": False, "error": str(e)}
    except asyncio.TimeoutError:
        return {"ok": False, "error": _t("Der Bauplan lief über 2 Minuten (Endlosschleife oder viel zu fein?).")}
    except Exception as e:
        return {"ok": False, "error": f"3D-Werkbank: {str(e)[:300]}"}


def _bild(text) -> bytes:
    kopf, _, daten = str(text or "").partition(",")
    return base64.b64decode(daten) if kopf == "data:image/png;base64" else b""


def save_outputs(d: Path, res: dict):
    files = res.get("files") or {}
    for name, daten in (("modell.glb", base64.b64decode(files.get("glb") or "")), ("modell.stl", base64.b64decode(files.get("stl") or "")),
                        ("modell.obj", (files.get("obj") or "").encode()), ("ansichten.png", _bild(res.get("preview"))),
                        ("vorschau.png", _bild(res.get("bild")) or _bild(res.get("preview")))):
        if daten:
            ablage.write_bytes(d / name, daten)


# ------------------------------------------------------------------ Bauplan von der KI
RULES = """Du entwirfst ein 3D-Modell als Bauplan in JavaScript (three.js). Dein Code ist der KÖRPER einer async-Funktion mit
den Variablen THREE, scene und H (Helfer). Einheit: MILLIMETER. Das Modell steht auf dem Boden (unterste Kante y = 0),
mittig bei x = 0, z = 0. y zeigt nach oben, z nach vorn zum Betrachter. Winkel in GRAD.
Helfer (color = "#rrggbb", pos = [x,y,z], rot = [rx,ry,rz] in Grad, o = Optionen). Bei box, cylinder, sphere, cone, torus und
text ist pos der MITTELPUNKT – ein 40 hoher Kasten auf dem Boden hat also y = 20:
- H.box(breite, höhe, tiefe, color, pos, rot, {r: rundung})
- H.cylinder(radiusOben, radiusUnten, höhe, color, pos, rot, {seg, open})  → steht aufrecht; liegend mit rot [90,0,0] oder [0,0,90]
- H.sphere(r, color, pos, rot)          - H.cone(r, höhe, color, pos, rot)
- H.torus(r, rohrRadius, color, pos, rot, {arc: grad})  → Ring in der XY-Ebene; flach auf dem Boden mit rot [90,0,0]
- H.text("Text", höhe, tiefe, color, pos, rot, {bold: false, font, bend})  → erhabene Schrift, von vorn lesbar; höhe = Großbuchstaben.
  Liegend auf einer Platte (von oben lesbar): rot [-90,0,0]. Um eine Tasse oder Dose gebogen: {bend: radius}, pos z = radius.
  H.textSize("Text", höhe) → [breite, höhe] für passende Schilder
- H.lathe([[radius, höhe], …], color, pos, rot)  → Drehkörper (Vase, Tasse, Flasche, Figur-Rumpf …), Punkte von unten nach oben;
  hohl wird er, wenn der Umriss außen hoch- und innen wieder hinunterläuft
- H.extrude([[x,y], …], tiefe, color, pos, rot, {holes: [[[x,y],…]], bevel})  → Umriss aus der XY-Ebene um tiefe nach vorn (+z) ziehen
  (Halter, Schild, Logo, Platte mit Löchern); pos ist hier der Nullpunkt des Umrisses, nicht seine Mitte
- H.circle(r, n, cx, cy) → Punkte eines Kreises (z. B. für Löcher)
- H.tube([[x,y,z], …], radius, color, {closed})  → Rohr/Kabel/Griff entlang einer Kurve
- H.parametric((u, v) => [x, y, z], color)       → freie Fläche
- H.group(pos, rot) → Gruppe; Teile mit {parent: gruppe} hineinlegen
- await H.load("datei.glb", pos, rot, scale) → angehängtes Modell in echter Größe einbauen (nur wenn genannt)
- Material: H.mat(color, {metal: 0..1, rough: 0..1, opacity}) – oder einfach color.
Regeln: Realistische Proportionen und echte Maße (z. B. Tasse ~ 80 mm Ø, 95 mm hoch). Genug Details, damit man das Objekt
sofort erkennt. Löcher und Aussparungen gehen nur über extrude (holes) und lathe – ein Körper schneidet nichts aus einem anderen heraus.
Teile, die zusammengehören, müssen sich 0,5–1 mm überlappen, nichts schwebt. Für 3D-Druck: Wände ≥ 1,5 mm, wenig Überhang. Keine
Texturen/Bilder laden, kein fetch, kein DOM. Höchstens ~300 Teile. Maße als Konstanten oben, daraus alles andere ausrechnen.
Beispiel (Tasse mit Name):
const R = 40, HOCH = 95, WAND = 3;
H.lathe([[0, 0], [R - 4, 0], [R, 5], [R, HOCH], [R - WAND, HOCH], [R - WAND, 6], [0, 6]], "#2f6fed");
H.tube([[R - 1, HOCH - 18, 0], [R + 24, HOCH - 22, 0], [R + 26, 40, 0], [R - 1, 24, 0]], 5, "#2f6fed");
H.text("Anna", 12, 3, "#ffffff", [0, 50, R], [0, 0, 0], {bend: R});
Antworte mit einer Zeile TITEL: <kurzer Name> und dann NUR dem Code in EINEM ```javascript Block."""


async def generate(request: str, current: str = "", error: str = "", attached: list[str] | None = None) -> tuple[str, str]:
    from .devkit import _ask
    user = f"WUNSCH: {request}"
    if attached:
        user += "\nAngehängte Modelle (mit await H.load(name) benutzbar): " + ", ".join(attached)
    if current:
        user += f"\n\nBISHERIGER BAUPLAN (ändere nur, was nötig ist, gib aber den ganzen Code zurück):\n```javascript\n{current}\n```"
    if error:
        user += f"\n\nPROBLEM BEIM BAUEN/ANSEHEN – bitte beheben:\n{error[:2500]}"
    out = await _ask(RULES, user) or ""
    title = (re.search(r"TITEL:\s*\**(.+?)\**\s*$", out, re.M) or [None, ""])[1].strip()[:60]
    blocks = re.findall(r"```(?:javascript|js)?[ \t]*\n(.*?)\n[ \t]*```", out, re.S)
    if not blocks and re.search(r"\b(?:H\.\w+|scene\.add)\(", out):  # ohne Rahmen geantwortet, oder am Ende abgeschnitten
        blocks = [re.sub(r"^\s*(?:TITEL:.*|```\w*)\s*$", "", out, flags=re.M)]
    return title, (max(blocks, key=len) if blocks else "").strip()


async def look(preview: str, request: str) -> str:
    """Bild-Modell prüft die vier Ansichten. '' = passt (oder kein Bild-Modell)."""
    if not preview.startswith("data:image/png;base64,"):
        return ""
    try:
        from . import features
        txt = await features.describe_images([{"mime": "image/png", "data": preview.split(",", 1)[1]}],
                                             f"Das sind vier Ansichten (vorne, rechts, oben, schräg) eines gerade gebauten 3D-Modells. Gewünscht war: "
                                             f"„{versionen.kuerzen(request, 700)}“. Antworte NUR mit OK, wenn man das Gewünschte klar erkennt und nichts falsch schwebt "
                                             "oder verdreht ist. Sonst nenne kurz und konkret, was falsch ist oder fehlt.")
    except Exception:
        return ""
    t = (txt or "").strip()
    return "" if not t or re.match(r"\W*OK\b", t, re.I) or t.startswith("(") else t[:700]


async def build(request: str, name: str = "", emit=None, rounds: int = 3, attached: dict[str, Path] | None = None) -> dict:
    """Entwerfen → bauen → ansehen → nachbessern. Geht eine Nachbesserung schief, bleibt der letzte gute Stand."""
    from .providers import ProviderError
    say = emit or (lambda ev: asyncio.sleep(0))
    alt = mdir(name) if name and (mdir(name) / "modell.json").exists() else None
    m = meta(alt) if alt else {}
    teile = {a: alt / a for a in m.get("attached", []) if (alt / a).is_file()} if alt else {}
    code = (alt / "bauplan.js").read_text("utf-8") if alt and (alt / "bauplan.js").is_file() else ""
    auftrag = versionen.mit_aenderung(m.get("request", ""), request) if alt else request
    hinweis = ""
    if alt and not code and (alt / "modell.glb").is_file():  # z. B. von Meshy: Das fertige Modell bleibt die Grundlage
        teile["original.glb"] = alt / "modell.glb"
        hinweis = "\nDas bisherige Modell ist „original.glb“: mit await H.load(\"original.glb\") einbauen und nur die Änderung dazubauen."
    teile |= attached or {}
    gut, title, error, angesehen, gemeldet = None, m.get("title", ""), "", 0, False
    for r in range(1, rounds + 1):
        await say({"type": "status", "text": "🧊 " + (_t("3D-Werkstatt: Runde {n} – entwerfe …", n=r) if r == 1 and not alt else _t("3D-Werkstatt: Runde {n} – bessere nach …", n=r))})
        try:
            t, neu = await generate(auftrag + hinweis, code, error, [n for n in teile if n.lower().endswith(EXT3D)])
        except ProviderError:
            if gut:
                break  # kein Modell mehr frei: lieber den guten Stand abliefern als gar nichts
            raise
        title = title or t
        if not neu:
            error = "Es kam kein Code zurück. Antworte mit TITEL und EINEM ```javascript Block."
            continue
        code = neu
        await say({"type": "status", "text": "🧊 " + _t("3D-Werkstatt: baue und schaue es mir an …")})
        res = await bench({"code": code, "export": ["glb", "stl", "obj"]}, teile)
        if res.get("browser") is False:
            return {"ok": False, "error": res["error"]}
        if not res.get("ok"):
            error = res.get("error") or "Unbekannter Fehler"
            continue
        gut, error = (code, res), ""
        if r == rounds:
            break
        if res.get("schwebt") and not gemeldet:
            gemeldet = True
            error = ("Diese Teile berühren nichts und hängen in der Luft (Maße in mm, x / y / z): " + "; ".join(res["schwebt"]) +
                     ". Verbinde sie mit dem Rest oder setz sie ab. Soll etwas wirklich frei schweben (Wolke, Planet), lass es so.")
        elif angesehen < 2 and settings.get("modell3d.vision_check", True):
            angesehen += 1
            if problem := await look(res.get("preview", ""), auftrag):
                error = "Beim Ansehen der vier Ansichten aufgefallen: " + problem
        if not error:
            break
    if not gut:
        return {"ok": False, "error": error or _t("Nichts gebaut.")}
    code, res = gut
    title = title or request[:40]
    d = await asyncio.to_thread(_speichern, alt, name or title, title, auftrag, "code", res, teile, code)
    return {"ok": True, "name": d.name, "title": title, "path": str(d), "stats": res.get("stats"), "changed": bool(alt), "remaining": error}


def _speichern(alt: Path | None, name: str, title: str, auftrag: str, quelle: str, res: dict, teile: dict[str, Path], code: str = "") -> Path:
    """Modell ablegen: in seinen Ordner (die bisherige Fassung wird vorher gesichert) oder in einen neuen."""
    d = alt or versionen.freier_ordner(root(), versionen.kurzname(name))
    m = meta(d)
    if alt:
        versionen.sichern(d)
    for a, p in teile.items():  # angehängte Teile mitspeichern, damit der Bauplan auch später läuft
        if (d / a) != p:
            (d / a).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, d / a)
    if code:
        ablage.write_text(d / "bauplan.js", code)
    else:
        (d / "bauplan.js").unlink(missing_ok=True)
    save_outputs(d, res)
    now = time.time()
    ablage.write_json(d / "modell.json", {"title": title, "request": auftrag, "source": quelle, "stats": res.get("stats"), "created": m.get("created", now),
                                          "updated": now, "attached": sorted(set(m.get("attached", [])) | set(teile))})
    store.log(f"3D-Modell „{title}“ {'geändert' if alt else 'gebaut'}" + (" (Meshy)" if quelle == "meshy" else ""))
    return d


# ------------------------------------------------------------------ Optional: Meshy (echte KI-3D-Modelle)
MESHY = "https://api.meshy.ai/openapi/v2"


def meshy_key() -> str:
    from . import vault
    return vault._value("Meshy") or settings.secret("meshy_api_key") or ""


def _meshy_fehler(status: int, j: dict) -> str:
    code, text = str(j.get("code") or ""), str(j.get("message") or "")[:200]
    if status == 401 or code.startswith("api_key"):
        return _t("Der Meshy-Schlüssel ist ungültig. Bitte im Tresor neu eintragen.")
    if code == "plan_upgrade_required":
        return _t("Meshy lässt sich von anderen Programmen nur mit einem bezahlten Meshy-Konto nutzen (ab „Pro“).")
    if status == 402:
        return _t("Dein Meshy-Guthaben reicht dafür nicht.")
    if status == 429:
        return _t("Meshy nimmt gerade keine weiteren Aufträge an. Bitte später noch einmal versuchen.")
    if code.startswith("moderation"):
        return _t("Meshy lehnt diesen Wunsch ab: {text}", text=text)
    return _t("Meshy meldet einen Fehler ({status}): {text}", status=status, text=text or code or "?")


def _json(r) -> dict:
    try:
        j = r.json()
    except ValueError:
        j = None
    return j if isinstance(j, dict) else {"message": r.text[:200]}


async def _meshy_modell(auftrag: str, say) -> bytes:
    """Auftrag an Meshy geben und auf das fertige GLB warten. Wirft RuntimeError mit einem Satz für den Nutzer."""
    import httpx
    takt = 0 if HTTP_TRANSPORT else 5
    async with httpx.AsyncClient(timeout=60, follow_redirects=True, **({"transport": HTTP_TRANSPORT} if HTTP_TRANSPORT else {})) as c:
        kopf = {"Authorization": f"Bearer {meshy_key()}"}
        r = await c.post(f"{MESHY}/text-to-3d", headers=kopf, json={"prompt": auftrag[:800], "ai_model": "latest", "should_texture": True, "texture_model": "meshy-7",
                                                                    "target_formats": ["glb"], "auto_size": True})
        j = _json(r)
        nummer = j.get("id") or j.get("result")
        if r.status_code >= 400 or not nummer:
            raise RuntimeError(_meshy_fehler(r.status_code, j))
        for i in range(180):  # bis zu 15 Minuten
            await asyncio.sleep(takt)
            try:
                r = await c.get(f"{MESHY}/tasks/{nummer}", headers=kopf)
            except httpx.TransportError:
                continue  # kurz kein Netz: Meshy arbeitet trotzdem weiter
            j = _json(r)
            if r.status_code in (401, 402, 403, 404):
                raise RuntimeError(_meshy_fehler(r.status_code, j))
            if r.status_code >= 400:
                continue
            status = j.get("status")
            if status == "SUCCEEDED":
                url = str(((j.get("output") or {}).get("model_urls") or {}).get("glb") or "")
                break
            if status in ("FAILED", "CANCELED"):
                f = j.get("task_error") if isinstance(j.get("task_error"), dict) else {}
                raise RuntimeError(_meshy_fehler(r.status_code, {"code": f.get("code"), "message": f.get("message") or str(status)}))
            if i % 4 == 0:
                await say({"type": "status", "text": "🧊 " + _t("Meshy arbeitet: {n} %", n=j.get("progress") or 0)})
        else:
            raise RuntimeError(_t("Meshy hat nach 15 Minuten nicht geliefert."))
        r = await c.get(url) if url.startswith("https://") else None  # fertige Adresse eines anderen Servers – der Schlüssel geht nicht mit
        if r is None or r.status_code != 200 or r.content[:4] != b"glTF":
            raise RuntimeError(_t("Das fertige Modell ließ sich bei Meshy nicht abholen."))
        return r.content


async def meshy(request: str, name: str = "", emit=None) -> dict:
    alt = mdir(name) if name and (mdir(name) / "modell.json").exists() else None
    m = meta(alt) if alt else {}
    auftrag = versionen.mit_aenderung(m.get("request", ""), request) if alt else request
    try:
        glb = await _meshy_modell(auftrag, emit or (lambda ev: asyncio.sleep(0)))
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    with tempfile.TemporaryDirectory(prefix="flexano-meshy-") as tmp:
        f = Path(tmp) / "meshy.glb"
        f.write_bytes(glb)
        res = await bench({"file": "meshy.glb", "export": ["stl", "obj"]}, {"meshy.glb": f})
    res["files"] = {**(res.get("files") or {}), "glb": base64.b64encode(glb).decode()}
    title = m.get("title") or request.strip().splitlines()[0][:60]
    d = await asyncio.to_thread(_speichern, alt, name or title, title, auftrag, "meshy", res, {})
    return {"ok": True, "name": d.name, "title": title, "path": str(d), "stats": res.get("stats"), "changed": bool(alt), "remaining": ""}


# ------------------------------------------------------------------ Angehängte 3D-Modelle (Chat)
# „map_Kd -s 1 1 1 -clamp on farben/holz.png“ → der Dateiname hinter allen Einstellungen
_TEXTUR = re.compile(r"^[ \t]*(?:map_\w+|bump|disp|norm)[ \t]+(?:-\w+(?:[ \t]+(?:-?[\d.]+|on|off|[rgbmlz]|sphere|cube_\w+)(?=[ \t]))+[ \t]+)*(.+?)[ \t\r]*$", re.M)


def _mit_nachbarn(path: Path) -> dict[str, Path]:
    """Die Datei samt dem, was sie aus ihrem eigenen Ordner braucht (Formen, Farben, Bilder), unter den Namen, nach denen sie fragt."""
    ordner, out = path.parent.resolve(), {"modell" + path.suffix.lower(): path}

    def dazu(rel: str) -> Path | None:
        rel = posixpath.normpath(unquote(rel.strip()).replace("\\", "/"))
        f = (ordner / rel).resolve()
        if ordner not in f.parents or not f.is_file():
            return None
        out[rel] = f
        return f
    try:
        if path.suffix.lower() == ".gltf":
            j = json.loads(path.read_text("utf-8"))
            for x in [*(j.get("buffers") or []), *(j.get("images") or [])]:
                if isinstance(x, dict) and x.get("uri") and not str(x["uri"]).startswith("data:"):
                    dazu(str(x["uri"]))
        elif path.suffix.lower() == ".obj":
            with open(path, encoding="utf-8", errors="replace") as f:
                kopf = f.read(200_000)
            lib = re.search(r"^mtllib\s+(.+?)\s*$", kopf, re.M)
            if lib and (mtl := dazu(lib[1])):
                for z in _TEXTUR.findall(mtl.read_text("utf-8", "replace")):
                    dazu(z)
    except (OSError, ValueError, AttributeError):
        swallowed()  # dann eben ohne Farben
    return out


async def inspect(path: Path) -> dict:
    """Angehängtes Modell ansehen: Maße, Dreiecke, vier Ansichten."""
    return await bench({"file": "modell" + path.suffix.lower(), "export": []}, await asyncio.to_thread(_mit_nachbarn, path))


async def convert(path: Path, fmt: str, ordner: Path) -> Path:
    """3D-Datei umwandeln. Die neue Datei bekommt einen freien Namen, es wird nichts überschrieben."""
    res = await bench({"file": "modell" + path.suffix.lower(), "export": [fmt]}, await asyncio.to_thread(_mit_nachbarn, path))
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or _t("Unbekannter Fehler"))
    data = (res.get("files") or {}).get(fmt)
    if not data:
        raise RuntimeError(_t("Es kam nichts heraus."))
    out = ablage.freier_platz(ordner, f"{path.stem}.{fmt}")
    await asyncio.to_thread(out.write_bytes, data.encode() if fmt == "obj" else base64.b64decode(data))
    return out


# ------------------------------------------------------------------ Werkzeuge für die KI
def _art(a) -> str:
    """code oder meshy: aus dem Auftrag, sonst wie eingestellt. Ist Meshy nur die Vorgabe und fehlt der Schlüssel, baut die Text-KI."""
    gewollt = str(a.get("mode") or "").strip().lower()
    if gewollt:
        return "meshy" if gewollt == "meshy" else "code"
    return "meshy" if settings.get("media.model3d") == "meshy" and meshy_key() else "code"


def _approval(a):
    if _art(a) == "meshy":
        return _t("Den Wunsch an Meshy (externer KI-3D-Dienst, kostet Meshy-Guthaben) schicken?") + "\n" + schutz.sichtbar(a.get("request"))
    return None


@tool("model3d_create", "plugins",
      "3D-WERKSTATT: erstellt oder ändert ein 3D-MODELL (Gegenstände, Möbel, Gebäude, Fahrzeuge, Ersatzteile, Halter, Figuren, "
      "Geschenke, Namensschilder mit Schrift, 3D-Druck-Teile …). Entwirft, baut, schaut sich vier Ansichten an, bessert nach und speichert "
      "GLB (Ansehen/AR), STL (3D-Druck) und OBJ – mit Vorschau zum Drehen. Ändern: name aus model3d_list. Angehängte Modelle: attach=Pfade. "
      "mode=meshy nur für sehr organische/realistische Dinge (Tiere, Menschen), wenn der Nutzer einen Meshy-Schlüssel hat.",
      {"request": S("Was gebaut/geändert werden soll – mit Maßen, wenn bekannt"), "name": S("Nur zum Ändern: Name des Modells"),
       "attach": {"type": "array", "items": {"type": "string"}, "description": "Pfade angehängter 3D-Dateien, die eingebaut werden sollen"},
       "mode": S("code (Standard, geht mit jeder KI) oder meshy")}, ["request"], _approval)
async def t_model3d_create(a, ctx):
    from .tools import _path
    emit, wunsch, name = getattr(ctx, "emit", None), str(a["request"]), str(a.get("name") or "")
    if _art(a) == "meshy":
        if not meshy_key():
            return "Für Meshy fehlt der Schlüssel „Meshy“ im Tresor (meshy.ai → API). Bitte mit secret_request darum – oder ohne mode bauen."
        r = await meshy(wunsch, name, emit)
    else:
        att, mit = {}, a.get("attach") or []
        for p in [mit] if isinstance(mit, str) else mit:
            f = _path(str(p))
            if not f.is_file() or f.suffix.lower() not in EXT3D:
                return _t("„{name}“ ist keine 3D-Datei, die ich einbauen kann ({arten}).", name=str(p), arten=", ".join(EXT3D))
            for rel, q in _mit_nachbarn(f).items():
                att[re.sub(r"[^\w.-]", "_", f.name) if q == f else rel] = q
        r = await build(wunsch, name, emit, attached=att)
    if not r.get("ok"):
        return _t("Das 3D-Modell ließ sich nicht bauen: {grund}", grund=r.get("error"))
    s = r.get("stats") or {}
    size = " × ".join(str(x) for x in s.get("size") or []) or "?"
    try:
        from . import viewer
        await viewer.show({"path": str(Path(r["path"]) / "modell.glb"), "title": r["title"], "note": _t("{size} mm – zum Drehen", size=size)}, ctx)
    except Exception:
        swallowed()
    out = (f"✅ 3D-Modell „{r['title']}“ {'geändert' if r['changed'] else 'fertig'} (Name: {r['name']}). Maße (B×H×T): {size} mm, "
           f"{s.get('triangles', '?')} Dreiecke.\nDateien in {r['path']}: modell.glb (ansehen/AR), modell.stl (3D-Druck), modell.obj, vorschau.png")
    if r.get("remaining"):
        out += "\n⚠️ Noch nicht ganz perfekt: " + r["remaining"][:300]
    return out


@tool("model3d_list", "plugins", "Zeigt alle 3D-Modelle aus der 3D-Werkstatt (Name, Maße, Dateien).", {})
async def t_model3d_list(a, ctx):
    ms = await asyncio.to_thread(all_models)
    if not ms:
        return "Noch keine 3D-Modelle. Erstellen mit model3d_create."
    return "\n".join(f"- {m['name']}: „{m['title']}“ – {' × '.join(map(str, m['size'] or [])) or '?'} mm, {', '.join(m['files'])}" for m in ms)


@tool("model3d_convert", "plugins",
      "Wandelt eine 3D-Datei um (GLB, GLTF, OBJ, STL, PLY, FBX, 3MF, DAE → glb, stl oder obj), z. B. für den 3D-Drucker. Ergebnis im Arbeitsordner.",
      {"path": S("3D-Datei"), "format": S("glb, stl oder obj")}, ["path", "format"])
async def t_model3d_convert(a, ctx):
    from .tools import _path
    p = _path(str(a["path"]))
    fmt = str(a.get("format") or "").lower().strip(". ")
    if not p.is_file() or p.suffix.lower() not in EXT3D:
        return _t("Bitte eine vorhandene 3D-Datei angeben ({arten}).", arten=", ".join(EXT3D))
    if fmt not in ("glb", "stl", "obj"):
        return _t("Als Ziel geht glb, stl oder obj.")
    try:
        return "✅ " + _t("Umgewandelt: {datei}", datei=await convert(p, fmt, Path(settings.get("tools.workdir"))))
    except Exception as e:
        return _t("Umwandeln ging nicht: {e}", e=e)


@tool("model3d_rollback", "plugins", "Setzt ein 3D-Modell auf die vorige Version zurück.", {"name": S("Name des Modells")}, ["name"])
async def t_model3d_rollback(a, ctx):
    if not (mdir(str(a["name"])) / "modell.json").exists():
        return "Dieses 3D-Modell gibt es nicht (model3d_list)."
    return await asyncio.to_thread(rollback, str(a["name"]))
