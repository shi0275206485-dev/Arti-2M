"""VJ mode (Blender EEVEE abstract visuals): the plan the model writes, its validation, and the spec file that
scripts/blender_vj.py renders.

A plan is rows over the bar grid: {first_bar, last_bar, template, palette [hex], intensity, speed, camera}. The
template "custom" is a scene the model composed for the user's idea ({custom_idea, scene: {desc, camera, layers}},
see SCENE_*; an "image" layer is a picture made from its image_prompt with the t2i workflow). It is turned into
shots/vj.json: sections in seconds covering the whole song (the intro before bar 1 joins the first
row, the tail after the last bar joins the last one), so the render has no gaps.

Lead model (plan["hero"] = a model id from the library, chosen when the VJ is created): the model is the subject
of the whole video. Rows use the template "hero" {env, material, hero_motion}: the lead in the centre, lit and
reflective, with an environment from HERO_ENVS around it. The scene is built here in code (hero_scene, no model
call), so the lead is in every frame; only its surroundings, material, motion and colours follow the song.
"""
import re

from . import models

TEMPLATES = {   # name: what it looks like (energy it suits)
    "particles": "nebula of thousands of glowing points around a bright core; breathes with the bass, bursts on kicks "
                 "(calm - medium)",
    "orbit": "wireframe core throbbing on kicks inside tilted spinning rings, with a band of satellites (calm - medium)",
    "helix": "DNA double helix of glowing points twisting through space, rungs light up with the vocals "
             "(calm - medium)",
    "terrain": "synthwave: wireframe mountains rolling toward the camera under a striped retro sun; peaks rise with "
               "the bass (medium; retro / 80s / driving songs)",
    "cubes": "cloud of spinning solid and wireframe cubes; random cubes pop on the beats (medium - high)",
    "spectrum": "radial equalizer: a ring of bars around a glowing disc, bass at the top, hi-hats at the bottom "
                "(medium - high; clear beats)",
    "tunnel": "flight through a tunnel of neon rings (round, square or hexagonal); speeds up on kicks (high)",
    "grid": "floor of LED blocks seen from above at an angle; ripples leave the centre on every kick (high)",
    "lasers": "laser show: beam fans from the bottom of the frame, a new formation every bar, blinking on the beats "
              "(high; drops, EDM)",
    "warp": "hyperspace jump: light streaks rushing at the camera, bursts forward on kicks (high; builds and drops)",
    "trail": "spectrum history sculpture: each moment's spectrum is a ring of grey blocks (one block per frequency "
             "band), older rings recede and twist, so the song grows a stepped tunnel / ribbon over a black LED "
             "floor; the inside glows in the palette when the music gets loud. shape: triangle / square / circle "
             "tunnel or a flat twisting ribbon; camera push looks down inside the tunnel (medium - high; clean, "
             "minimal, architectural)",
}
TRAIL_SHAPES = ("triangle", "ribbon", "circle", "square")
CUSTOM = "custom"   # template of a row whose scene the model composed from layers
HERO = "hero"       # template of a row built around the lead model (plan["hero"])
HERO_ENVS = {   # what surrounds the lead (energy it suits)
    "nebula": "a cloud of glowing dust around it that bursts outward on kicks (calm - medium)",
    "halo": "a big wireframe ring turning around it, with a little dust (calm - medium)",
    "rings": "small neon rings tumbling around it (calm - medium)",
    "sun": "a big striped retro sun behind it, with dust (medium; retro / synthwave)",
    "cubes": "glowing cubes tumbling around it (medium)",
    "spectrum": "a radial equalizer: a ring of bars around it pulsing with bass, vocals and hi-hats (medium - high)",
    "warp": "light streaks rushing past it at warp speed, faster on kicks (high; builds and drops)",
    "lasers": "laser fans rising behind it, a new formation every bar (high; drops)",
    "crown": "a ring of smaller glowing copies of the model circling around it (high; the climax)",
    "trail": "a tunnel of grey blocks behind it built from the song's spectrum history, twisting away into the "
             "dark over a flickering LED floor; glows inside when loud (medium - high)",
}
HERO_MOTIONS = {"spin": "sways left and right, facing the camera", "float": "hovers and bobs gently",
                "breathe": "slowly grows and shrinks", "still": "stands still (only the music hits move it)",
                "tumble": "turns all the way round (shows its back)"}
HERO_ACTS = {   # what the lead itself does (needs the model's eyes / mouth marked in the library)
    "mouth": "its jaw opens and closes with the singing and snaps on the kick (needs a mouth)",
    "eyes": "laser beams shoot from its eyes, its eyes blaze on the hits (needs eyes)",
    "nod": "its head dips on every kick, like headbanging",
    "glitch": "slices of it jump sideways on strong kicks (digital glitch)",
}
HERO_FALLBACK = {"nebula": "particles", "halo": "orbit", "rings": "orbit", "sun": "terrain", "cubes": "cubes",
                 "spectrum": "spectrum", "warp": "warp", "lasers": "lasers", "crown": "orbit",
                 "trail": "trail"}   # lead deleted
TPL_TO_ENV = {"particles": "nebula", "orbit": "halo", "helix": "rings", "terrain": "sun", "cubes": "cubes",
              "spectrum": "spectrum", "tunnel": "warp", "grid": "cubes", "lasers": "lasers", "warp": "warp",
              "trail": "trail", "custom": "nebula"}

# ---- custom scenes: layers of elements (what), laid out (where), moving (how), bound to the music (react)
ELEMENTS = {
    "model": "a 3D model from the library (field model = its id), really lit: palette-coloured rim lights, "
             "reflections, shadows. layout single = one big copy in the centre; ring = copies in a circle facing "
             "the camera (a crown around a centre piece); line / grid; cloud / sphere = scattered copies turned "
             "every way. count 1-24 copies. Models have a front: motion spin swings a single model +-45 degrees, tumble turns it fully. material: original (its own textures), chrome, dark_metal, glossy "
             "(palette colour), neon_rim (dark metal with glowing palette edges), glow (flat neon). Not together "
             "with terrain (terrain is dropped)",
    "points": "thousands of small glowing dots (count 300-12000)",
    "cubes": "small glowing solid cubes (count 20-2500)",
    "streaks": "short light streaks pointing along the depth axis, like stars at warp speed (count 200-5000)",
    "rings": "neon rings / tori (count 3-48); with layout tunnel they line a tunnel the camera flies through",
    "wire": "one big wireframe object (shape icosa / sphere / cube / torus; count ignored), size scales it",
    "beams": "laser beams fanning up from the bottom of the frame, a new formation every bar (count 4-24)",
    "terrain": "synthwave wireframe mountains rolling toward the camera (layout / count ignored; camera is fixed "
               "low over the ground)",
    "sun": "big striped retro sun: at the horizon behind a terrain, else a glowing disc behind the scene",
    "bars": "equalizer bars (count 24-160): layout ring = radial around the centre, line = a row of bars",
    "trail": "spectrum history tunnel of grey blocks (Polyfjord style): one ring of blocks per moment, a block per "
             "frequency band, older rings recede along the depth axis and twist; glows inside when loud. shape "
             "triangle / square / circle / ribbon (count / layout / motion ignored; it sits behind the centre)",
    "floor": "black floor of square LED tiles flickering with the hi-hats and kicks, below everything "
             "(count / layout / motion ignored)",
    "image": "a picture made from image_prompt, shown as a mosaic of thousands of glowing tiles with depth from "
             "brightness; it assembles at the section start, explodes on kicks, ripples (count = tiles "
             "3000-20000). Use it for concrete subjects geometry can't draw: an animal, a city, a face, a flower",
}
LAYOUTS = {"single": "one item in the centre (models)", "sphere": "filled ball", "shell": "hollow sphere surface", "cloud": "soft gaussian cloud",
           "helix": "double helix", "spiral": "spiral galaxy, flat (seen from above)", "ring": "circle facing the "
           "camera", "grid": "flat square floor", "wave": "wall of points facing the camera",
           "tunnel": "long tube along the view axis", "line": "horizontal line"}
MOTIONS = {"spin": "turns around the vertical axis", "tumble": "turns on two axes", "scroll": "flows toward the "
           "camera (endless)", "float": "gentle wave / drift", "breathe": "slowly grows and shrinks", "still": "static"}
CURVES = {"kick": "kick drum hits", "beat": "every beat", "bass": "bass energy", "vocal": "singing",
          "high": "hi-hats / cymbals", "level": "overall loudness"}
TARGETS = {"size": "item size", "glow": "brightness", "radius": "pushes items outward (burst)",
           "speed": "speeds the motion up", "height": "vertical waves / terrain height / image depth",
           "jitter": "random shaking"}
SHAPES = ("icosa", "sphere", "cube", "torus")
MATERIALS = ("original", "chrome", "dark_metal", "glossy", "neon_rim", "glow")
COLORS = ("all", "first", "second", "last")
SCENE_CAMERAS = ("orbit", "push", "drift", "front", "fly")   # front: flat things / images; fly: through a tunnel
IMG_PATH = re.compile(r"^shots/vj_images/[0-9a-f]{12}\.png$")


def _num(x, lo, hi, d):
    try:
        return round(max(lo, min(hi, float(x))), 3)
    except (TypeError, ValueError):
        return d


def clean_scene(sc):
    """A valid scene from what the model (or the page) sent; raises ValueError when no layer is usable."""
    layers, has_img = [], False
    for L in (sc.get("layers") or [])[:4]:
        el = L.get("element")
        if el not in ELEMENTS or (el == "image" and (has_img or not str(L.get("image_prompt") or "").strip())):
            continue
        if el == "model" and not models.get(str(L.get("model") or "")):
            continue   # not in the library (deleted, or made up by the model)
        has_img |= el == "image"
        react = [{"curve": r["curve"], "target": r["target"], "amount": _num(r.get("amount"), 0, 1, 0.5)}
                 for r in (L.get("react") or [])[:3] if isinstance(r, dict)
                 and r.get("curve") in CURVES and r.get("target") in TARGETS]
        x = {"element": el, "layout": L.get("layout") if L.get("layout") in LAYOUTS else "cloud",
             "shape": (L.get("shape") if L.get("shape") in TRAIL_SHAPES else "circle") if el == "trail" else
                      (L.get("shape") if L.get("shape") in SHAPES else "icosa"),
             "count": int(_num(L.get("count"), 1, 20000, 3000)), "size": _num(L.get("size"), 0.2, 3, 1),
             "spread": _num(L.get("spread"), 0.3, 3, 1),
             "motion": L.get("motion") if L.get("motion") in MOTIONS else "spin",
             "motion_speed": _num(L.get("motion_speed"), 0, 2, 0.6),
             "color": L.get("color") if L.get("color") in COLORS else "all", "glow": _num(L.get("glow"), 0, 1, 0.6),
             "react": react, "image_prompt": str(L.get("image_prompt") or "").strip()[:500] if el == "image" else ""}
        if el == "image" and IMG_PATH.match(str(L.get("image") or "")):
            x["image"] = L["image"]
        if el == "model":
            x["model"] = L["model"]
            x["material"] = L.get("material") if L.get("material") in MATERIALS else "original"
            if x["layout"] not in ("single", "ring", "line", "grid", "cloud", "sphere", "shell"):
                x["layout"] = "single"
        elif x["layout"] == "single":
            x["layout"] = "cloud"
        layers.append(x)
    if any(L["element"] == "model" for L in layers):   # terrain fixes a low camera over the ground: models fall out
        layers = [L for L in layers if L["element"] != "terrain"]
    if not layers:
        raise ValueError("the scene has no usable layer")
    return {"desc": str(sc.get("desc") or "")[:400],
            "camera": sc.get("camera") if sc.get("camera") in SCENE_CAMERAS else "orbit", "layers": layers}


def scene_vocab():
    """The building blocks as text for the model."""
    d = lambda m: "\n".join(f"  - {k}: {v}" for k, v in m.items())   # noqa: E731
    return (f"Elements:\n{d(ELEMENTS)}\nLayouts:\n{d(LAYOUTS)}\nMotions:\n{d(MOTIONS)}\n"
            f"Curves (music):\n{d(CURVES)}\nTargets:\n{d(TARGETS)}\nWire shapes: {', '.join(SHAPES)}\n"
            f"Trail shapes: {', '.join(TRAIL_SHAPES)}\nLayer colour: all (the row's whole palette), first, second, last\nScene cameras: orbit (circles), "
            f"push (moves closer), drift (sways), front (faces flat things and images), fly (through a tunnel)" + chr(10) +
            f"Model materials: {', '.join(MATERIALS)}" + chr(10) + models.vocab())


CALM, MID, LOUD = (("particles", "orbit", "helix"), ("terrain", "cubes", "spectrum", "trail"),
                   ("tunnel", "grid", "lasers", "warp", "trail"))
CAMERAS = {"orbit": "circles the scene", "push": "slowly moves closer", "drift": "sways gently"}
PALETTES = [["#ff2bd6", "#00e5ff", "#ffd400"], ["#00e5ff", "#7a00ff", "#ff2bd6"],
            ["#1a00ff", "#00e5ff", "#ff2bd6"], ["#ff5a00", "#ffd400", "#ff2b6a"], ["#00ffa3", "#00b3ff", "#c8ff00"]]
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
VJ_SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}


def bars_text(beats, rng=None):
    """Section table for the model: bar range, seconds, energy, vocals, delivery."""
    bars = beats["bars"]
    lines = []
    for s in beats["sections"]:
        idx = [b for b in bars if b["section_index"] == s["index"]]
        if not idx:
            continue
        a, b = idx[0]["index"], idx[-1]["index"]
        if rng and (b < rng[0] or a > rng[1]):
            continue
        en = sum(x.get("energy", 0) for x in idx) / len(idx)
        voc = sum(1 for x in idx if x.get("vocal")) / len(idx)
        lines.append(f"bars {a}-{b}: {s['name']}, {idx[-1]['end'] - idx[0]['start']:.1f}s, energy {en:.2f}, "
                     f"{'vocals' if voc > 0.5 else 'mostly instrumental' if voc < 0.2 else 'some vocals'}")
    return "\n".join(lines)


def hero_scene(r, hero):
    """The scene of a lead-model row: the lead (single, centred, framed with room around it) + its environment."""
    env = r.get("env") if r.get("env") in HERO_ENVS else "nebula"
    lead = {"element": "model", "model": hero, "layout": "single", "count": 1, "size": 1, "spread": 1,
            "motion": r.get("hero_motion") if r.get("hero_motion") in HERO_MOTIONS else "spin", "motion_speed": 0.6,
            "material": r.get("material") if r.get("material") in MATERIALS else "original", "color": "all",
            "glow": 0.6, "frame_mul": 1.2, "lead": True, "acts": [a for a in (r.get("acts") or []) if a in HERO_ACTS], "react": [{"curve": "kick", "target": "size", "amount": 0.35},
                                                    {"curve": "bass", "target": "height", "amount": 0.15}]}
    def lay(el, **kw):
        return {"element": el, "layout": "cloud", "count": 1000, "size": 1, "spread": 1, "motion": "spin",
                "motion_speed": 0.5, "color": "all", "glow": 0.6, "react": [], **kw}
    dust = lay("points", layout="cloud", count=1500, spread=1.6, motion="float", glow=0.4,
               react=[{"curve": "high", "target": "glow", "amount": 0.4}])
    env_layers = {
        "nebula": [lay("points", layout="shell", count=5000, spread=1.5, motion_speed=0.3,
                       react=[{"curve": "kick", "target": "radius", "amount": 0.5},
                              {"curve": "vocal", "target": "glow", "amount": 0.4}])],
        "halo": [lay("wire", shape="torus", size=1.9, motion="tumble", motion_speed=0.3, glow=0.5,
                     react=[{"curve": "kick", "target": "size", "amount": 0.3}]), dust],
        "rings": [lay("rings", layout="shell", count=14, spread=1.05, size=0.9, motion="tumble",
                      react=[{"curve": "kick", "target": "size", "amount": 0.5}])],
        "sun": [lay("sun", size=0.9, motion="breathe", color="all",
                    react=[{"curve": "bass", "target": "size", "amount": 0.3}]), dust],
        "cubes": [lay("cubes", layout="cloud", count=400, spread=1.35, motion="tumble",
                      react=[{"curve": "kick", "target": "radius", "amount": 0.4},
                             {"curve": "beat", "target": "glow", "amount": 0.4}])],
        "spectrum": [lay("bars", layout="ring", count=96, spread=0.75, motion="spin", motion_speed=0.3,
                         react=[{"curve": "level", "target": "height", "amount": 0.4}])],
        "warp": [lay("streaks", layout="tunnel", count=2500, spread=1.6, motion="scroll", motion_speed=1.2,
                     react=[{"curve": "kick", "target": "speed", "amount": 0.6}])],
        "lasers": [lay("beams", count=12, y=8.0, react=[{"curve": "kick", "target": "size", "amount": 0.5}]), dust],
        "trail": [lay("trail", shape="circle", spread=1.0), lay("floor")],
        "crown": [dict(lead, acts=[], lead=False, count=8, layout="ring", size=0.45, spread=1.2, motion="spin", frame_mul=0.9,
                       material="neon_rim" if lead["material"] in ("original", "glossy") else "glow"),
                  dict(dust, count=800)],
    }[env]
    if env == "crown":
        lead["motion"] = "spin" if lead["motion"] == "tumble" else lead["motion"]
    return {"desc": f"lead model with {env}", "camera": r.get("camera") or "orbit", "layers": [lead] + env_layers}


def default_hero_rows(beats, rng=None):
    """Lead-model plan without a model call: one row per section, the surroundings and finish by energy."""
    pools = {"calm": (("nebula", "dark_metal", "float"), ("halo", "original", "spin"), ("rings", "original", "breathe")),
             "mid": (("cubes", "original", "spin"), ("spectrum", "glossy", "spin"), ("sun", "chrome", "float")),
             "loud": (("warp", "chrome", "spin"), ("trail", "chrome", "float"), ("lasers", "neon_rim", "spin"),
                      ("crown", "chrome", "breathe"))}
    rows, k = [], 0
    for s in beats["sections"]:
        idx = [b["index"] for b in beats["bars"] if b["section_index"] == s["index"]]
        if not idx:
            continue
        e = s.get("mean_energy", 0.5)
        pool = pools["loud" if e >= 0.6 else "mid" if e >= 0.4 else "calm"]
        env, mat, mot = pool[k % len(pool)]
        voc = sum(1 for b in beats["bars"] if b["section_index"] == s["index"] and b.get("vocal")) > len(idx) / 3
        acts = ((["mouth"] if voc else []) + (["nod"] if e >= 0.4 else []) + (["eyes"] if e >= 0.6 else [])
                + (["glitch"] if env == "warp" else []))
        rows.append({"first_bar": idx[0], "last_bar": idx[-1], "template": HERO, "env": env, "material": mat,
                     "hero_motion": mot, "acts": acts, "palette": PALETTES[k % len(PALETTES)],
                     "intensity": round(min(1.0, 0.3 + e), 2), "speed": 1.3 if e >= 0.55 else 0.8,
                     "camera": ("drift", "orbit", "push")[k % 3]})
        k += 1
    return clip_rows(rows, beats, rng)


def default_plan(beats, rng=None, hero=None):
    """Plan without a model: one row per section, calm templates for quiet parts, fast ones for loud parts."""
    if hero:
        return {"idea": "default lead-model plan from section energy", "background": "#05020c", "hero": hero,
                "rows": default_hero_rows(beats, rng)}
    rows, k = [], 0
    for s in beats["sections"]:
        idx = [b["index"] for b in beats["bars"] if b["section_index"] == s["index"]]
        if not idx:
            continue
        e = s.get("mean_energy", 0.5)
        pool = LOUD if e >= 0.6 else MID if e >= 0.4 else CALM
        tpl = pool[k % len(pool)]
        rows.append({"first_bar": idx[0], "last_bar": idx[-1], "template": tpl, "palette": PALETTES[k % len(PALETTES)],
                     "intensity": round(min(1.0, 0.3 + e), 2), "speed": 1.3 if e >= 0.55 else 0.8,
                     "camera": ("orbit", "drift", "push")[k % 3]})
        k += 1
    return {"idea": "default plan from section energy", "background": "#05020c", "rows": clip_rows(rows, beats, rng)}


def clip_rows(rows, beats, rng):
    if not rng:
        return rows
    out = [dict(r, first_bar=max(r["first_bar"], rng[0]), last_bar=min(r["last_bar"], rng[1])) for r in rows]
    return [r for r in out if r["first_bar"] <= r["last_bar"]]


def clean_row(r):
    pal = [c for c in (r.get("palette") or []) if isinstance(c, str) and HEX.match(c.strip())][:4]
    row = {"first_bar": int(r["first_bar"]), "last_bar": int(r["last_bar"]),
            "template": r.get("template") if r.get("template") in TEMPLATES or r.get("template") in (CUSTOM, HERO)
            else "particles",
            "palette": [c.strip().lower() for c in pal] if len(pal) >= 2 else PALETTES[0],
            "intensity": round(max(0.1, min(1.0, float(r.get("intensity", 0.6)))), 2),
            "speed": round(max(0.4, min(2.0, float(r.get("speed", 1.0)))), 2),
            "camera": r.get("camera") if r.get("camera") in CAMERAS else "orbit"}
    if row["template"] == "trail":
        row["shape"] = r.get("shape") if r.get("shape") in TRAIL_SHAPES else             TRAIL_SHAPES[row["first_bar"] // 8 % len(TRAIL_SHAPES)]
    if row["template"] == HERO:
        row["env"] = r.get("env") if r.get("env") in HERO_ENVS else TPL_TO_ENV.get(r.get("template"), "nebula")
        row["material"] = r.get("material") if r.get("material") in MATERIALS else "original"
        row["hero_motion"] = r.get("hero_motion") if r.get("hero_motion") in HERO_MOTIONS else "spin"
        row["acts"] = [a for a in dict.fromkeys(r.get("acts") or []) if a in HERO_ACTS]
    if row["template"] == CUSTOM:
        row["custom_idea"] = str(r.get("custom_idea") or "").strip()[:400]
        if isinstance(r.get("scene"), dict):
            try:
                row["scene"] = clean_scene(r["scene"])
            except ValueError:
                pass
        row["stills"] = [x for x in (r.get("stills") or []) if isinstance(x, str)
                         and re.match(r"^shots/vj_stills/[\w.-]+\.jpg$", x)][:3]
        if not row["custom_idea"] and not row.get("scene"):
            row["template"] = "particles"   # nothing to build the scene from
    return row


def clean_hero(h):
    return h if isinstance(h, str) and models.get(h) else None


def normalize(plan, beats, rng=None):
    """Valid rows that cover every bar of the range once, in order. Gaps are filled by stretching the row before
    (or after) them; overlaps are cut. Returns (plan, notes)."""
    lo, hi = rng or (beats["bars"][0]["index"], beats["bars"][-1]["index"])
    notes, rows = [], []
    for r in plan.get("rows") or []:
        try:
            rows.append(clean_row(r))
        except (KeyError, TypeError, ValueError):
            notes.append(f"dropped a bad row: {r}")
    rows = sorted((r for r in rows if r["last_bar"] >= lo and r["first_bar"] <= hi), key=lambda r: r["first_bar"])
    hero = clean_hero(plan.get("hero"))
    if not rows:
        notes.append("no usable rows: default plan")
        return default_plan(beats, rng, hero), notes
    out = []
    for r in rows:
        r["first_bar"], r["last_bar"] = max(r["first_bar"], lo), min(r["last_bar"], hi)
        if out and r["first_bar"] <= out[-1]["last_bar"]:
            r["first_bar"] = out[-1]["last_bar"] + 1
        if r["first_bar"] > r["last_bar"]:
            continue
        if out and r["first_bar"] > out[-1]["last_bar"] + 1:
            notes.append(f"gap bars {out[-1]['last_bar'] + 1}-{r['first_bar'] - 1}: filled by the row before")
            out[-1]["last_bar"] = r["first_bar"] - 1
        out.append(r)
    if out[0]["first_bar"] > lo:
        out[0]["first_bar"] = lo
    if out[-1]["last_bar"] < hi:
        out[-1]["last_bar"] = hi
    out = split_long(out, notes)
    bg = plan.get("background") if isinstance(plan.get("background"), str) and HEX.match(plan["background"]) \
        else "#05020c"
    return {"idea": plan.get("idea") or "", "background": bg, "hero": hero, "rows": out}, notes


LONG_ROW = 16   # bars; a longer row gets a camera change every 8 bars (same template and colours)
# a long lead-model row also changes the lead's surroundings every 8 bars, to one of the same energy
HERO_NEXT = {"warp": "lasers", "lasers": "spectrum", "spectrum": "trail", "trail": "warp", "crown": "lasers", "nebula": "halo",
             "halo": "rings", "rings": "nebula", "sun": "cubes", "cubes": "sun"}


TRAIL_NEXT = {"triangle": "ribbon", "ribbon": "square", "square": "circle", "circle": "triangle"}


def split_long(rows, notes):
    out = []
    for r in rows:
        a, cams = r["first_bar"], list(CAMERAS)
        k = cams.index(r["camera"])
        env = r.get("env")
        # lead rows: a new surrounding every 8 bars from 12 bars; trail rows: a new shape (and camera) the same way
        lim = 11 if r["template"] in (HERO, "trail") else LONG_ROW
        shape = r.get("shape")
        extra = lambda: ({"env": env} if r["template"] == HERO else {"shape": shape} if r["template"] == "trail" else {})  # noqa: E731
        while r["last_bar"] - a + 1 > lim:
            out.append(dict(r, first_bar=a, last_bar=a + 7, camera=cams[k % len(cams)], **extra()))
            a, k = a + 8, k + 1
            env = HERO_NEXT.get(env, env)
            shape = TRAIL_NEXT.get(shape, shape)
        out.append(dict(r, first_bar=a, camera=cams[k % len(cams)], **extra()))
        if a != r["first_bar"]:
            notes.append(f"bars {r['first_bar']}-{r['last_bar']}: camera" + (" and surroundings" if r["template"] == HERO
                                                                               else " and shape" if r["template"] == "trail"
                                                                               else "") + " change every 8 bars")
    return out


def spec(plan, beats, seed=7):
    """shots/vj.json: rows in seconds on the song timeline, from 0 to the end of the song."""
    bars = {b["index"]: b for b in beats["bars"]}
    secs = []
    for i, r in enumerate(plan["rows"]):
        a = bars[r["first_bar"]]["start"] if i else 0.0
        b = bars[r["last_bar"]]["end"] if i < len(plan["rows"]) - 1 else beats["duration"]
        secs.append({"start": round(a, 3), "end": round(b, 3), "name": f"bars {r['first_bar']}-{r['last_bar']}",
                     **{k: r[k] for k in ("template", "palette", "intensity", "speed", "camera")},
                     **({"shape": r["shape"]} if r.get("shape") else {})})
        if r["template"] == HERO:
            hero = clean_hero(plan.get("hero"))
            if hero:
                secs[-1].update(template=CUSTOM, scene=scene_for_render(hero_scene(r, hero), r["camera"]))
            else:   # the lead was deleted from the library
                secs[-1]["template"] = HERO_FALLBACK.get(r.get("env"), "particles")
        if r["template"] == CUSTOM:
            if r.get("scene"):
                secs[-1]["scene"] = scene_for_render(r["scene"], r["camera"])
            else:
                secs[-1]["template"] = "particles"
    for x, y in zip(secs, secs[1:]):   # contiguous
        y["start"] = x["end"]
    return {"seed": seed, "background": plan["background"], "sections": secs}


def scene_for_render(scene, row_camera):
    """The row's camera menu wins, except where the scene needs its own (front for images, fly for tunnels)."""
    layers = []
    for L in scene["layers"]:
        if L["element"] == "model":   # the library id -> the file Blender imports (and how to turn it)
            m = models.get(L.get("model", ""))
            L = dict(L, model_file=models.path(L["model"]) if m else None, yaw=(m or {}).get("yaw", 0))
            rig = (m or {}).get("rig") or {}
            # the jaw needs a marked mouth, the lasers marked eyes; nod / glitch work on any model
            acts = [a for a in L.get("acts") or [] if (a != "mouth" or rig.get("mouth")) and (a != "eyes" or rig.get("eyes"))]
            L["acts"] = acts
            if acts or L.get("lead"):   # the lead also moves its head and body (blender_vj rig_setup)
                L["rig"] = {"eyes": rig.get("eyes") or [], "mouth": rig.get("mouth")}
        layers.append(L)
    return dict(scene, layers=layers, camera=scene["camera"] if scene["camera"] in ("front", "fly") else row_camera)
