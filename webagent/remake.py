"""Video remakes: the user uploads a video and gets it back redrawn - in another art style, or with a person
replaced by a character from the cast library. The work is done by scripts/v2v.py (see its docstring).

remakes/<id>/remake.json  {id, title, t, mode style|replace, engine ltx|scail, style, style_text, cast_id, target,
                          start, end, status, msg, stage, keys: [k], key: k, prompt, outputs: [{file, t, ...}]}
remakes/<id>/source.<ext>  the upload as it came;  prep/  keys/  segs/  out/  (written by v2v.py)

status: queued / running (stage prep | keys | render) / pick (choose a keyframe) / ready (press render) / done /
error. Deleting moves the folder to trash/remakes/.

Two ways:
- style (engine ltx): Qwen edit redraws the first frame in the chosen style (3 keyframes, the user picks one), then
  LTX-2.3 + IC-LoRA animates it chunk by chunk, following the source's depth (motion, layout, camera).
- replace, engine scail (default): Wan SCAIL-2 tracks the person (SAM3, `target` words) and redraws only them as the
  cast character; the rest of the frame is the source. engine ltx: Qwen edit swaps the person into the first frame
  (with a style if one is chosen) and LTX redraws the whole video from it, like style.
"""
import json
import re
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REMAKES = ROOT / "remakes"
TRASH = ROOT / "trash" / "remakes"
ID_RE = re.compile(r"[\w-]{1,80}")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")
MAX_SECONDS = 60          # longer uploads are cut to their first minute (or the chosen range)
MODES = ("style", "replace")
ENGINES = ("scail", "ltx")

# restyle presets: how Qwen redraws the keyframe, and the look words for the video prompt
STYLES = {
    "anime": ("动漫", "a high-quality anime illustration with cel shading and clean line art",
              "anime style, cel shading, clean line art"),
    "3d": ("3D 动画", "a 3D animated feature film still, stylized characters, soft global illumination",
           "3D animated film style, stylized characters, soft global illumination"),
    "watercolor": ("水彩", "a watercolor painting with soft ink outlines and paper texture",
                   "watercolor painting animation, soft ink outlines, paper texture"),
    "oil": ("油画", "an impressionist oil painting with thick visible brush strokes",
            "oil painting animation, thick visible brush strokes"),
    "clay": ("黏土动画", "a claymation stop-motion scene, everything sculpted from plasticine",
             "claymation stop-motion style, plasticine textures"),
    "sketch": ("铅笔素描", "a black and white pencil sketch with cross-hatching on white paper",
               "pencil sketch animation, graphite lines, cross-hatching"),
    "ukiyoe": ("浮世绘", "a Japanese ukiyo-e woodblock print with flat colours and bold outlines",
               "ukiyo-e woodblock print style, flat colours, bold outlines"),
    "cyberpunk": ("赛博朋克", "a cyberpunk night scene with neon cyan and magenta light and wet reflective surfaces",
                  "cyberpunk neon look, cyan and magenta light, wet reflections"),
    "pixel": ("像素风", "detailed 16-bit pixel art", "16-bit pixel art animation"),
    "photo": ("写实电影", "a photorealistic cinematic film still, natural skin and materials",
              "photorealistic cinematic film, natural skin and materials"),
}
KEEP = ("Keep the exact composition, camera angle and framing, every person's pose, gesture, facial expression "
        "and position, and every object in the same place")


def _dir(rid):
    if not ID_RE.fullmatch(rid or ""):
        raise ValueError("bad remake id")
    return REMAKES / rid


def get(rid):
    f = _dir(rid) / "remake.json"
    if not f.exists():
        return None
    r = json.loads(f.read_text(encoding="utf-8"))
    d = _dir(rid)
    meta = d / "prep" / "meta.json"
    r["meta"] = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else None
    r["keys"] = sorted(int(p.stem[3:]) for p in (d / "keys").glob("key*.png") if p.stem[3:].isdigit())
    r["outputs"] = [o for o in r.get("outputs", []) if (d / o["file"]).exists()]
    return r


def _write(r):
    r = {k: v for k, v in r.items() if k not in ("meta",)}
    f = _dir(r["id"]) / "remake.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)
    return get(r["id"])


def list_remakes():
    out = []
    if REMAKES.exists():
        for d in REMAKES.iterdir():
            try:
                r = get(d.name)
            except (ValueError, json.JSONDecodeError):
                continue
            if r:
                out.append(r)
    return sorted(out, key=lambda r: -r.get("t", 0))


def create(title, ext, opts):
    """A new remake folder; the caller writes the upload to source_path() and queues the prep job."""
    ext = ext.lower() if ext.lower() in VIDEO_EXT else ".mp4"
    rid = time.strftime("rm_%Y%m%d_%H%M%S")
    while (REMAKES / rid).exists():
        rid += "x"
    d = REMAKES / rid
    d.mkdir(parents=True)
    r = {"id": rid, "title": (title or "").strip()[:60] or rid, "t": time.time(), "source": "source" + ext,
         "status": "queued", "msg": "", "stage": "prep", "outputs": [], **clean_opts(opts)}
    (d / "remake.json").write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")
    return r


def clean_opts(o):
    mode = o.get("mode") if o.get("mode") in MODES else "style"
    style = o.get("style") if o.get("style") in STYLES else ("" if mode == "replace" else "anime")
    r = {"mode": mode, "style": style, "style_text": (o.get("style_text") or "").strip()[:400],
         "engine": "ltx" if mode == "style" else (o.get("engine") if o.get("engine") in ENGINES else "scail"),
         "cast_id": o.get("cast_id") or "", "target": (o.get("target") or "").strip()[:120],
         "start": max(0.0, float(o.get("start") or 0)), "end": max(0.0, float(o.get("end") or 0))}
    if r["end"] and r["end"] <= r["start"]:
        r["end"] = 0.0
    if not r["end"] or r["end"] - r["start"] > MAX_SECONDS:
        r["end"] = r["start"] + MAX_SECONDS   # v2v.py prep stops at the end of the video anyway
    if mode == "style" and not (r["style"] or r["style_text"]):
        r["style"] = "anime"
    return r


def source_path(r):
    return _dir(r["id"]) / r["source"]


def look_words(r):
    """The style for prompts: the user's own words, else the preset's."""
    if r.get("style_text"):
        return r["style_text"], r["style_text"]
    if r.get("style") in STYLES:
        return STYLES[r["style"]][1], STYLES[r["style"]][2]
    return "", ""


def key_prompt(r, member=None):
    """Qwen edit prompt for the keyframe: image 1 = the first source frame, image 2 = the cast portrait."""
    edit_style, _ = look_words(r)
    if r["mode"] == "replace" and member:
        who = r.get("target") or "the main person"
        s = (f"Replace {who} in image 1 with the {member.get('noun') or 'character'} from image 2: "
             f"{(member.get('look') or '').strip().rstrip('.')}. The new character takes exactly the same pose, "
             f"gesture, position and size in the frame as {who} did; same face, hairstyle, outfit and colours as "
             f"image 2. Everything else in image 1 stays the same. ")
        if edit_style:
            s += f"Redraw the whole picture as {edit_style}. "
        return s + KEEP + ". No text, no watermark."
    return f"Redraw image 1 as {edit_style}. {KEEP}. Same lighting direction and time of day. No text, no watermark."


def video_prompt(r, desc, member=None):
    """LTX / SCAIL text prompt: the look + what happens in the source (desc, written by the vision model)."""
    _, words = look_words(r)
    who = ""
    if member and r["mode"] == "replace":
        who = f"The {member.get('noun') or 'character'} is {(member.get('look') or '').strip().rstrip('.')}. "
    s = " ".join(x for x in [(words[:1].upper() + words[1:] + ".") if words else "", who, desc.strip()] if x)
    return s.strip() or "A smooth natural video."


class Job:
    """Engine handle (like cast.Draft): .dir is the working dir of scripts, .log goes to remake.log."""

    def __init__(self, rid):
        self.id, self.dir = rid, _dir(rid)

    def load(self):
        return get(self.id)

    def set(self, **kw):
        r = self.load()
        r.update(kw)
        return _write(r)

    def log(self, msg):
        with open(self.dir / "remake.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")


def log_tail(rid, n=60):
    f = _dir(rid) / "remake.log"
    return "\n".join(f.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]) if f.exists() else ""


def delete(rid):
    d = _dir(rid)
    if not d.exists():
        return False
    TRASH.mkdir(parents=True, exist_ok=True)
    shutil.move(str(d), str(TRASH / f"{rid}_{time.strftime('%Y%m%d_%H%M%S')}"))
    return True
