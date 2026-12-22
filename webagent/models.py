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
    try:
        fit_projection(mid, log)
    except Exception as e:   # the model still works, only without its picture projected on
        log(f"model {mid}: projection fit failed ({e})")


def fit_projection(mid, log=print):
    """Where the picture a generated model was made from (source.png) lies on its front view: TRELLIS bakes a
    de-lit colour texture, so the picture's glow lines, highlights and exact colours are lost; Blender projects the
    picture back onto the front of the model (blender_vj.project_source). model.json `proj` {s, cf, cs, yaw}:
    source fraction = cs + (front fraction - cf) * s. Found by searching scale / offset for the best match of the
    two silhouettes and their edges (the picture is a perspective view, the front view orthographic, so the
    bounding boxes alone are a few percent off). Only for the yaw it was fitted at; a poor match stores nothing."""
    import numpy as np
    from PIL import Image
    from scipy import ndimage
    d = MODELS / mid
    m = get(mid, drafts=True)
    src, fr = d / "source.png", front_path(mid)
    if not m or not m.get("generated") or not src.exists() or not fr.exists():
        return None
    N = 160
    A = np.asarray(Image.open(src).convert("L").resize((N, N), Image.BILINEAR), float) / 255
    F = np.asarray(Image.open(fr).convert("L").resize((N, N), Image.BILINEAR), float) / 255
    mA = (A > 0.05).astype(float)
    mF = (F > np.median(np.concatenate([F[:3].ravel(), F[-3:].ravel()])) + 0.04).astype(float)
    if mA.sum() < 50 or mF.sum() < 50 or mA.mean() > 0.7:   # not an object on black
        return None
    eA = np.hypot(*np.gradient(ndimage.gaussian_filter(A, 1)))
    eF = np.hypot(*np.gradient(ndimage.gaussian_filter(F, 1)))

    def centre(mk):
        ys, xs = np.nonzero(mk)
        return np.array([(xs.min() + xs.max() + 1) / 2, (ys.min() + ys.max() + 1) / 2]) / N,             max(xs.max() - xs.min() + 1, ys.max() - ys.min() + 1) / N
    cA, sA = centre(mA)
    cF, sF = centre(mF)
    yy, xx = np.mgrid[0:N, 0:N]
    u, v = (xx + 0.5) / N, (yy + 0.5) / N

    def score(s, ox, oy):
        sx, sy = cA[0] + ox + (u - cF[0]) * s, cA[1] + oy + (v - cF[1]) * s
        co = [sy * N - 0.5, sx * N - 0.5]
        wm = ndimage.map_coordinates(mA, co, order=1, cval=0)
        we = ndimage.map_coordinates(eA, co, order=1, cval=0)
        iou = (wm * mF).sum() / max(((wm + mF) > 0.5).sum(), 1)
        a, b = we - we.mean(), eF - eF.mean()
        ncc = (a * b).sum() / max(np.sqrt((a * a).sum() * (b * b).sum()), 1e-9)
        return iou + 0.5 * ncc
    best = (-1, sA / sF, 0.0, 0.0)
    for step, span in ((0.02, 6), (0.005, 4)):   # coarse, then fine around the best
        s0, ox0, oy0 = best[1:]
        for s in s0 * (1 + np.arange(-span, span + 1) * step):
            for ox in ox0 + np.arange(-span, span + 1) * step:
                for oy in oy0 + np.arange(-span, span + 1) * step:
                    sc = score(s, ox, oy)
                    if sc > best[0]:
                        best = (sc, s, ox, oy)
    sc, s, ox, oy = best
    log(f"model {mid}: picture projection fit {sc:.2f} (scale {s:.3f}, offset {ox:+.3f} {oy:+.3f})")
    proj = None if sc < 0.5 else {"s": round(float(s), 4), "cf": [round(float(x), 4) for x in cF],
                                   "cs": [round(float(cA[0] + ox), 4), round(float(cA[1] + oy), 4)],
                                   "yaw": m.get("yaw", 0), "fit": round(float(sc), 3)}
    m["proj"] = proj
    _write(m)
    return proj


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
        m["proj"] = None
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
