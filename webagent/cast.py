"""Reusable cast library: members whose reference portrait was confirmed in one MV can star in later MVs.

cast/<id>/cast.json  {id, name, category, noun, look, signature_color, video_desc, created, from: {project, title},
                      used_in: [pid]}
cast/<id>/ref.png    the confirmed reference portrait (identity anchor for every Qwen edit)

A project that uses cast members keeps their name, look and portrait exactly (the concept is designed around them and
the refs stage copies the portrait instead of generating candidates), so the same faces appear in every video.

Characters can also be made on their own (cast page, no MV needed): create_draft() stores the description,
the GPU job (engine.cast_gen) has the model write the look and renders 4 candidate portraits into
cast/<id>/shots/refs/char_cand<k>.png, the user picks one (pick()) and the entry becomes a normal cast member.
Drafts carry "status" (queued / running / pick / error); finished members have none.

Side and back views: cast/<id>/views/{side,back}_cand<k>.png edited from ref.png (scripts/gen_views.py, engine
cast_views), the chosen ones copied to ref_side.png / ref_back.png ("views": {"side": k, "back": k},
"view_status" while a job is queued/running/error). An MV copies them next to the portrait (<name>_side.png ...)
and gen_frames.py uses them for side-profile and from-behind shots.

category groups the library (human / cartoon / animal / creature / object / other). Old entries without one get a
guess from the noun; the user can change it on the cast page.
"""
import json
import re
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAST = ROOT / "cast"
FIELDS = ("name", "noun", "look", "signature_color", "video_desc")
ID_RE = re.compile(r"[\w-]{1,80}")
CATEGORIES = ("human", "cartoon", "animal", "creature", "object", "other")
ANIMALS = {"cat", "dog", "fox", "wolf", "bear", "rabbit", "bunny", "bird", "owl", "eagle", "tiger", "lion", "panda",
           "monkey", "horse", "deer", "mouse", "hamster", "penguin", "duck", "frog", "fish", "dolphin", "shark",
           "whale", "snake", "turtle", "squirrel", "koala", "otter", "raccoon", "sheep", "cow", "pig", "puppy",
           "kitten", "animal"}
CREATURES = {"dragon", "robot", "android", "alien", "monster", "spirit", "ghost", "fairy", "elf", "demon",
             "angel", "unicorn", "creature", "cyborg", "golem", "phoenix"}
CARTOON_STYLES = {"anime"}


# how the reference portrait is drawn; {look}/{signature_color} are filled by scripts/gen_refs.py
RENDERS = {
    "photo": "sharp focus, photorealistic, 85mm lens",
    "anime": "high-quality anime illustration, cel shading, clean line art, vibrant colors",
    "3d": "3D animated feature film character render, soft global illumination, stylized proportions",
}
FRAMING = {   # by category: people show head and shoulders, everything else the whole character
    "human": "Character reference portrait of {look}. Front-facing, head and shoulders, looking straight at the "
             "camera, neutral expression",
    "cartoon": "Character reference portrait of {look}. Front-facing, head and upper body, looking straight at the "
               "camera, friendly neutral expression",
    "animal": "Character reference image of {look}. Front view of the whole animal, centered and fully visible, "
              "looking at the camera",
    "creature": "Character reference image of {look}. Front view of the whole character, centered and fully "
                "visible, looking at the camera",
    "object": "Character reference image of {look}. Front view of the whole character, centered and fully "
              "visible",
    "other": "Character reference image of {look}. Front view, the whole character centered and fully visible",
}
DEFAULT_RENDER = {"cartoon": "anime"}
# a character drawn from the user's own picture (cast/<id>/source.png): "orig" keeps that picture's art style,
# the other renders restyle it; the picture itself (squared) is offered as candidate 0
ORIG = "orig"
ORIG_RENDER = "the same art style and rendering as image 1"
KEEP = {   # what must not change when the picture is redrawn as a reference portrait
    "person": "same face, facial features, skin tone, hairstyle, hair colour, outfit and accessories",
    "other": "same species, body shape, proportions, colours, markings, outfit and accessories",
}
EDIT_FRAMING = {
    "human": "Front-facing, head and shoulders, looking straight at the camera, neutral expression",
    "cartoon": "Front-facing, head and upper body, looking straight at the camera, friendly neutral expression",
    "object": "Front view of the whole character, centered and fully visible",
}


def edit_prompt(category, render, noun, look, color):
    """Qwen edit1 prompt: the character in the user's picture (image 1) redrawn as a clean reference portrait."""
    person = category in ("human", "cartoon")
    frame = EDIT_FRAMING.get(category) or f"Front view of the whole {noun or 'character'}, centered and fully " \
                                            f"visible, looking at the camera"
    style = ORIG_RENDER if render == ORIG else RENDERS.get(render, RENDERS["photo"])
    return (f"Character reference portrait of the same {noun or 'character'} as in image 1: {look.strip().rstrip('.')}. {frame}. Keep "
            f"the character identical to image 1: {KEEP['person' if person else 'other']}. Only this one "
            f"character, nothing else from image 1's background. Even soft studio lighting with a subtle "
            f"{color or 'neutral'} rim light, plain dark grey background, {style}, sharp focus, no text, no watermark.")


def source_path(cid):
    return _dir(cid) / "source.png"


def save_source(cid, raw):
    """The uploaded picture -> source.png (RGB, at most 2048 px, metadata dropped) and candidate 0 (the picture
    padded to a square on the portraits' dark grey, 1024 px)."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(raw))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (58, 58, 58, 255))
        im = Image.alpha_composite(bg, im)
    im = im.convert("RGB")
    im.thumbnail((2048, 2048))
    d = _dir(cid)
    d.mkdir(parents=True, exist_ok=True)
    im.save(d / "source.png")
    side = max(im.size)
    sq = Image.new("RGB", (side, side), (58, 58, 58))
    sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
    cand_path(cid, 0).parent.mkdir(parents=True, exist_ok=True)
    sq.resize((1024, 1024), Image.LANCZOS).save(cand_path(cid, 0))


def sheet_prompt(category, render):
    return (f"{FRAMING.get(category, FRAMING['other'])}, even soft studio lighting with a subtle {{signature_color}} "
            f"rim light, plain dark grey background, {RENDERS.get(render, RENDERS['photo'])}, no text, no watermark.")


def guess_category(member, style=None):
    """human / animal / creature from the member's noun and look, cartoon for an anime-style human."""
    words = set(re.findall(r"[a-z]+", f"{member.get('noun', '')} {member.get('look', '')[:60]}".lower()))
    noun = set(re.findall(r"[a-z]+", (member.get("noun") or "").lower()))
    if noun & ANIMALS or (not noun and words & ANIMALS):
        return "animal"
    if noun & CREATURES or (not noun and words & CREATURES):
        return "creature"
    if words & {"cartoon", "chibi", "anime", "mascot"} or style in CARTOON_STYLES:
        return "cartoon"
    return "human"


def _dir(cid):
    if not ID_RE.fullmatch(cid or ""):
        raise ValueError("bad cast id")
    return CAST / cid


def get(cid):
    f = _dir(cid) / "cast.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def _write(c):
    d = _dir(c["id"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "cast.json").write_text(json.dumps(c, indent=1, ensure_ascii=False), encoding="utf-8")


def ref_path(cid):
    return _dir(cid) / "ref.png"


def list_cast(drafts=False):
    """Finished members (with a confirmed portrait); drafts=True adds the characters still being made."""
    out = []
    for f in sorted(CAST.glob("*/cast.json")):
        try:
            c = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if c.get("status"):
            if drafts:
                c["cands"] = [int(x.stem.rsplit("cand", 1)[1]) for x in sorted(_cands(f.parent))]
                c["t"] = int(max([x.stat().st_mtime for x in _cands(f.parent)] or [c.get("created", 0)]))
                out.append(c)
            continue
        if (f.parent / "ref.png").exists():
            if c.get("category") not in CATEGORIES:
                c["category"] = guess_category(c)
            c["view_cands"] = view_cands(c["id"])
            c["vt"] = int(max([x.stat().st_mtime for x in (f.parent / "views").glob("*.png")] or [0]))
            c["t"] = int((f.parent / "ref.png").stat().st_mtime)
            out.append(c)
    return sorted(out, key=lambda c: -c.get("created", 0))


def save_from_project(pid, title, member, ref_png, style=None):
    """member: the concept's member dict. Saving the same member from the same project again updates that entry
    (keeping the category the user set)."""
    existing = next((c for c in list_cast() if c.get("from", {}).get("project") == pid
                     and c["name"] == member["name"]), None)
    if existing:
        c = existing
        c.pop("t", None)
    else:
        slug = re.sub(r"[^A-Za-z0-9]+", "_", member["name"]).strip("_")[:24] or "member"
        c = {"id": f"{slug}_{time.strftime('%Y%m%d_%H%M%S')}", "created": time.time(),
             "from": {"project": pid, "title": title}, "used_in": []}
    c.update({k: member.get(k, "") for k in FIELDS})
    if c.get("category") not in CATEGORIES:
        c["category"] = guess_category(member, style)
    _write(c)
    if existing and ref_path(c["id"]).exists() and ref_path(c["id"]).read_bytes() != Path(ref_png).read_bytes():
        clear_views(c["id"])   # a new portrait: the old views show someone else
    shutil.copyfile(ref_png, ref_path(c["id"]))
    return c


def _cands(d):
    return list((d / "shots/refs").glob("char_cand*.png"))


VIEW_NAMES = ("side", "back")


def view_cands(cid):
    d = _dir(cid) / "views"
    return {v: sorted(int(x.stem.rsplit("cand", 1)[1]) for x in d.glob(f"{v}_cand*.png")) for v in VIEW_NAMES}


def view_cand_path(cid, view, k):
    if view not in VIEW_NAMES:
        raise ValueError("view must be side or back")
    return _dir(cid) / f"views/{view}_cand{int(k)}.png"


def view_path(cid, view):
    if view not in VIEW_NAMES:
        raise ValueError("view must be side or back")
    return _dir(cid) / f"ref_{view}.png"


def choose_view(cid, view, k):
    src = view_cand_path(cid, view, k)
    if not src.exists():
        raise ValueError("no such view candidate")
    shutil.copyfile(src, view_path(cid, view))
    c = get(cid)
    c.setdefault("views", {})[view] = int(k)
    _write(c)
    return c


def clear_views(cid):
    """The portrait changed: the old side/back views no longer match it."""
    c = get(cid)
    for v in VIEW_NAMES:
        view_path(cid, v).unlink(missing_ok=True)
        for f in (_dir(cid) / "views").glob(f"{v}_cand*.png"):
            f.unlink()
    if c and c.get("views"):
        c["views"] = {}
        _write(c)


def cand_path(cid, k):
    return _dir(cid) / f"shots/refs/char_cand{int(k)}.png"


class Draft:
    """A character being made on its own; engine jobs use .dir (working dir) and .log like a project."""

    def __init__(self, cid):
        self.id, self.dir = cid, _dir(cid)

    def load(self):
        return get(self.id)

    def set(self, **kw):
        c = get(self.id)
        c.update(kw)
        _write(c)
        return c

    def log(self, msg):
        with open(self.dir / "cast.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")


def create_draft(desc, category, render=None, name="", image=None):
    """image: an uploaded picture (file object) to design the character from."""
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    if image is not None and render in (None, "", ORIG):
        render = ORIG
    else:
        render = render if render in RENDERS else DEFAULT_RENDER.get(category, "photo")
    c = {"id": f"char_{time.strftime('%Y%m%d_%H%M%S')}", "created": time.time(), "status": "queued", "msg": "",
         "desc": desc.strip(), "category": category, "render": render, "name": name.strip(), "noun": "",
         "look": "", "signature_color": "", "video_desc": "", "from": {"standalone": True}, "used_in": [],
         "gens": 0}
    if image is not None:
        try:
            save_source(c["id"], image)
        except Exception as e:
            shutil.rmtree(_dir(c["id"]), ignore_errors=True)
            raise ValueError(f"cannot read the picture: {e}")
        c["source"] = True
        c["orig_cand"] = 0
    _write(c)
    return c


def edit_draft(cid, **kw):
    c = get(cid)
    if not c:
        raise ValueError("no such character")
    for k in ("name", "look", "signature_color", "video_desc", "desc"):
        if isinstance(kw.get(k), str):
            c[k] = kw[k].strip()
    if kw.get("render") in RENDERS or (kw.get("render") == ORIG and c.get("source")):
        c["render"] = kw["render"]
    if kw.get("category") in CATEGORIES:
        c["category"] = kw["category"]
    _write(c)
    return c


def pick(cid, k):
    """Confirm candidate k as the portrait: the draft becomes a finished cast member."""
    c = get(cid)
    src = cand_path(cid, k)
    if not c or not src.exists():
        raise ValueError("no such candidate")
    if not c.get("name") or not c.get("look"):
        raise ValueError("the character needs a name and a look")
    shutil.copyfile(src, ref_path(cid))
    c.pop("status", None)
    c.pop("msg", None)
    c["cand"] = int(k)
    _write(c)
    return c


def set_category(cid, category):
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    c = get(cid)
    if not c:
        raise ValueError("no such cast member")
    c["category"] = category
    _write(c)
    return c


def mark_used(cid, pid):
    c = get(cid)
    if c and pid not in c.setdefault("used_in", []):
        c["used_in"].append(pid)
        _write(c)


def member(cid):
    """The concept member dict for a cast entry (what brain.concept and the pipeline expect)."""
    c = get(cid)
    if not c:
        raise ValueError(f"cast member {cid} no longer exists")
    return dict({k: c.get(k, "") for k in FIELDS}, cast_id=cid,
                category=c.get("category") if c.get("category") in CATEGORIES else guess_category(c))
