"""3D model library for VJ custom scenes (models/<id>/ with the model file(s) + model.json + thumb.jpg).

model.json: {id, name, desc, file (relative to the folder), yaw (degrees, turns the model to face the camera),
added}. Folders dropped in by hand get a model.json on the next listing; a loose single-file model in models/
(.glb .fbx .stl .ply .obj) is moved into a folder of its own. Deleting moves the folder to trash/models/.
The thumbnail is a Blender render of the model alone (scripts/vj_render.py --thumb).

Generated models (described in a sentence): a draft folder gen_<time>/ whose model.json has `status`
(queued / running / pick / error) and no file yet. The engine (job target model:<id>) writes the image prompt,
renders 4 candidate pictures (cands/cand<k>.png), the user picks one (copied to source.png) and TRELLIS 2 turns it
into model.glb; then `status` is removed and the model is usable. Drafts are left out of scenes and vocab().

Performance (eyes / mouth): front.jpg is an orthographic front view (scripts/vj_render.py --rig); the vision model
marks the eyes and mouth on it -> model.json `rig` {"eyes": [[x, y], ...], "mouth": [x, y] | null, "auto": bool}
as fractions of the picture. The page can correct the marks. Turning the model (yaw) makes them stale: they are
dropped and found again.
"""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
TRASH = ROOT / "trash" / "models"
EXT = (".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply")
LOOSE = (".glb", ".fbx", ".stl", ".ply", ".obj")   # single-file formats that can be moved into a folder
_lock = threading.Lock()


def _slug(s):
    return (re.sub(r"[^\w-]+", "_", s.lower()).strip("_") or "model")[:40]


def _main_file(d):
    files = sorted((f for f in d.rglob("*") if f.suffix.lower() in EXT), key=lambda f: (len(f.parts), f.name))
    return files[0] if files else None


def _meta(d):
    f = d / "model.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    main = _main_file(d)
    if not main:
        return None
    m = {"id": d.name, "name": re.sub(r"[_-]+", " ", main.stem).strip() or d.name, "desc": "",
         "file": main.relative_to(d).as_posix(), "yaw": 0, "added": time.time()}
    f.write_text(json.dumps(m, indent=1, ensure_ascii=False), encoding="utf-8")
    return m


def list_models(drafts=False):
    MODELS.mkdir(exist_ok=True)
    with _lock:
        for f in MODELS.iterdir():   # loose files dropped into models/
            if f.is_file() and f.suffix.lower() in LOOSE:
                d = MODELS / _slug(f.stem)
                if d.exists():
                    d = MODELS / f"{_slug(f.stem)}_{time.strftime('%H%M%S')}"
                d.mkdir()
                shutil.move(str(f), d / f.name)
        out = []
        for d in sorted(MODELS.iterdir()):
            if d.is_dir():
                m = _meta(d)
                if m and (drafts or not m.get("status")):
                    m["thumb"] = (d / "thumb.jpg").exists()
                    m["front"] = (d / "front.jpg").exists()
                    out.append(m)
    return sorted(out, key=lambda m: m.get("added", 0))


def get(mid, drafts=False):
    d = MODELS / (mid or "_")
    if not re.fullmatch(r"[\w-]+", mid or "") or not d.is_dir():
        return None
    m = _meta(d)
    return m if m and (drafts or not m.get("status")) else None


def _write(m):
    m = {k: v for k, v in m.items() if k not in ("thumb", "front")}
    (MODELS / m["id"] / "model.json").write_text(json.dumps(m, indent=1, ensure_ascii=False), encoding="utf-8")
    return m


def path(mid):
    """Absolute path of the model file, or None."""
    m = get(mid)
    return str((MODELS / mid / m["file"]).resolve()) if m else None


def front_path(mid):
    return MODELS / mid / "front.jpg"


def render_front(mid, log=print):
    """The orthographic front view the eyes / mouth are marked on (a few seconds of Blender)."""
    m = get(mid)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "vj_render.py"), "--rig", path(mid),
                        "--yaw", str(m.get("yaw", 0)), "--out", str(front_path(mid))],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    if r.returncode != 0:
        raise RuntimeError(f"front view failed: {(r.stdout + r.stderr).strip()[-300:]}")


def clean_rig(rig):
    """{eyes: up to 2 points, mouth: a point or None}; points are [x, y] fractions of the front view."""
    def pt(q):
        try:
            x, y = float(q[0]), float(q[1])
        except (TypeError, ValueError, IndexError, KeyError):
            return None
        return [round(x, 4), round(y, 4)] if 0 <= x <= 1 and 0 <= y <= 1 else None
    eyes = [e for e in (pt(q) for q in (rig.get("eyes") or [])[:2]) if e]
    return {"eyes": eyes, "mouth": pt(rig.get("mouth")) if rig.get("mouth") else None, "auto": bool(rig.get("auto"))}


def set_rig(mid, rig):
    m = get(mid, drafts=True)
    if not m:
        raise KeyError(mid)
    m["rig"] = clean_rig(rig) if rig is not None else None
    return _write(m)


def update(mid, name=None, desc=None, yaw=None):
    m = get(mid, drafts=True)
    if not m:
        raise KeyError(mid)
    if name is not None:
        m["name"] = str(name).strip()[:80] or m["name"]
    if desc is not None:
        m["desc"] = str(desc).strip()[:300]
    if yaw is not None and int(yaw) % 360 != m.get("yaw", 0):
        m["yaw"] = int(yaw) % 360
        m["rig"] = None   # the marks were made on the old front view
        front_path(mid).unlink(missing_ok=True)
    return _write(m)


def add_file(name, data_path):
    """Move an uploaded file into a new folder; returns the model's meta."""
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if ext not in EXT or ext == ".gltf":   # a .gltf needs its .bin / textures: upload a .glb instead
        raise ValueError(f"unsupported model type {ext or '(none)'}: use .glb, .fbx, .obj, .stl or .ply")
    d = MODELS / f"{_slug(stem)}_{time.strftime('%Y%m%d_%H%M%S')}"
    d.mkdir(parents=True)
    shutil.move(str(data_path), d / f"{_slug(stem)}{ext}")
    return _meta(d)


def delete(mid):
    if not get(mid, drafts=True):
        raise KeyError(mid)
    TRASH.mkdir(parents=True, exist_ok=True)
    shutil.move(str(MODELS / mid), TRASH / f"{mid}_{time.strftime('%Y%m%d_%H%M%S')}")


# ---------------------------------------------------------------- generated from a description
N_CANDS = 4


def create_draft(idea, name=""):
    MODELS.mkdir(exist_ok=True)
    mid = f"gen_{time.strftime('%Y%m%d_%H%M%S')}"
    (MODELS / mid).mkdir()
    return _write({"id": mid, "name": name.strip()[:80], "desc": "", "file": "", "yaw": 0, "added": time.time(),
                   "idea": idea.strip()[:1000], "prompt": "", "status": "queued", "msg": "", "gens": 0,
                   "generated": True})


def cand_path(mid, k):
    return MODELS / mid / "cands" / f"cand{int(k)}.png"


class Draft:
    """A model being generated; engine jobs use .dir (working dir) and .log like a project."""

    def __init__(self, mid):
        if not re.fullmatch(r"[\w-]+", mid or ""):
            raise ValueError("bad model id")
        self.id, self.dir = mid, MODELS / mid

    def load(self):
        return get(self.id, drafts=True)

    def set(self, **kw):
        m = self.load()
        m.update(kw)
        return _write(m)

    def log(self, msg):
        with open(self.dir / "model.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")


def thumbnail(mid, log=print):
    """Render models/<id>/thumb.jpg with Blender (a few seconds)."""
    m = get(mid)
    if not m:
        return
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "vj_render.py"), "--thumb", path(mid),
                        "--yaw", str(m.get("yaw", 0)), "--out", str(MODELS / mid / "thumb.jpg")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    if r.returncode != 0:
        log(f"model thumbnail {mid}: failed ({(r.stdout + r.stderr).strip()[-300:]})")


def thumbnail_async(mid):
    threading.Thread(target=thumbnail, args=(mid,), daemon=True).start()


def vocab():
    """The library as text for the model writing a scene."""
    ms = list_models()
    if not ms:
        return "Models in the library: none (do not use the element \"model\")."
    return "Models in the library (element \"model\", field model = id):\n" + "\n".join(
        f"  - {m['id']}: {m['name']}" + (f" - {m['desc']}" if m.get("desc") else "") for m in ms)
