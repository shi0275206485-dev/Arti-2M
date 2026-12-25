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
import hashlib
import json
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
    "lightshow": "club light show in a pseudo-3D room: one picture of an empty venue (the plan's backdrop) turned "
                 "into a depth mesh, black until hidden fixtures light parts of it - colour stripes up the back wall, "
                 "pools on the floor, pillars raked one by one, a spot on the centrepiece, colour floods, windows "
                 "glowing - firing on the beat in chases / mirrors / alternations, few at a time when quiet, two "
                 "banks when loud, white strobes on the build, everything on the drop; the camera cuts between "
                 "framings in short blackouts (any energy: it follows the music by itself)",
}
LIGHTSHOW = "lightshow"
BACKDROP_DIR = re.compile(r"^shots/vj_backdrops/[0-9a-f]{12}$")
DEFAULT_BACKDROP = ("Huge abandoned industrial warehouse concert hall, black steel roof trusses, a row of tall factory "
                    "windows with steel grid frames across the back wall, rough concrete pillars along both side walls, "
                    "a low wide stage platform with a DJ desk in the middle, above it on the back wall a large "
                    "geometric triangle emblem with an eye shape, worn concrete floor")
PRESET_SCENES = (
    "Vast gothic cathedral nave of pale limestone seen straight down the aisle, rows of tall ribbed pillars and pointed "
    "arches along both sides, a huge round rose window frame on the back wall above a wide stone altar platform, ribbed "
    "vaulted ceiling, clear pale stone floor",
    "Abandoned underground metro station hall seen along its axis, white tiled barrel vault with steel ribs, square tiled "
    "columns along both sides, a large round clock frame on the back wall above a raised platform, clear concrete floor",
    "Overgrown Victorian greenhouse hall, white cast-iron arches and glass panels overhead, tall iron columns with ivy "
    "along both sides, a big stone fountain sculpture in front of the back wall, clear pale paved floor",
    "Futuristic spacecraft hangar, light grey faceted wall panels and angular ribs along both sides, a giant round "
    "airlock door with concentric rings on the back wall, raised platform, ribbed ceiling, clear matte deck floor",
    "Ancient temple hall carved from pale sandstone, massive carved columns along both sides, wide steps leading to a "
    "colossal seated stone statue against the back wall, stone beam ceiling, clear sandstone floor",
)
# club palettes for the light show: quiet sections use the first, loud ones the second (two colours + white)
# the light show changes room per part of the song: one variant of the base room per kind of part (all choruses in
# the same one), intro / outro in the base room itself. The keys are the rows' "room" values.
ROOM_LABELS = {"verse": "主歌", "prechorus": "导歌", "chorus": "副歌", "bridge": "桥段 / 间奏", "drop": "drop"}
ROOM_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
MAX_ROOMS = 6
# scenes of their own (variants with "own": another place, drawn from its own description, not the base room redrawn):
# up to 31 besides the base room (outdoor places too: the description says "outdoor"). A part can switch between several rooms every room_every bars (rows "rooms")
OWN_KEYS = tuple(f"s{i}" for i in range(2, 33))
ROOM_EVERY = (2, 4, 8, 16)
# when the model is not there: materials per kind of part (the model writes the whole room instead)
ROOM_MATERIALS = {
    "verse": "built of warm pale sandstone: sand-coloured carved stone blocks and slabs on every wall, pillar and "
             "centrepiece, a matte sandstone floor, pale timber beams overhead",
    "prechorus": "clad in pale corrugated metal and perforated steel panels, a matte light concrete floor with painted "
                 "lines, pale grey steel overhead",
    "chorus": "clad in white ceramic and pale blue: small white square tiles on the walls, pale blue painted steel "
              "pillars, the centrepiece in white frosted glass panels in a thin blue frame, a matte light-grey floor",
    "bridge": "overgrown and quiet: pale weathered stone with moss and ivy climbing the walls and pillars, sand and "
              "small plants on the floor",
    "drop": "clad in bright white faceted panels and ribbed white plaster, the centrepiece in polished white stone, a "
            "matte white floor",
}
SHOW_PALETTES = [(["#ff1a2e", "#2b6bff", "#ffffff"], ["#2b6bff", "#ff1a2e", "#ffffff"]),
                 (["#7a00ff", "#ff2bd6", "#ffffff"], ["#ff2bd6", "#00e5ff", "#ffffff"]),
                 (["#ff5a00", "#ffd400", "#ffffff"], ["#ff1a2e", "#ffd400", "#ffffff"]),
                 (["#00b3ff", "#00ffa3", "#ffffff"], ["#00e5ff", "#1a00ff", "#ffffff"])]
TRAIL_SHAPES = ("triangle", "ribbon", "circle", "square")
# pulse portrait (VJ kind "portrait", like an audio-reactive desktop wallpaper): one vivid picture of the lead on black
# (scripts/vj_portrait.py: t2i, or Qwen edit of a cast reference) turned into a depth mesh; it breathes with the bass,
# flashes on kicks, shifts colour, with a rainbow halo, god rays and drifting stars. Not offered to the model's plans
# (it needs the plan's picture): only portrait plans use it.
PORTRAIT = "portrait"
PORTRAIT_DIR = re.compile(r"^shots/vj_portraits/[0-9a-f]{12}$")
PORTRAIT_DESC = ("pulse portrait: the lead as one glowing neon picture in pseudo-3D, floating on black; breathes with "
                 "the bass, flashes on kicks, colours drift (jump each bar when loud), rainbow halo, god rays, stars")
DEFAULT_PORTRAIT = ("Side profile bust of a futuristic DJ in a sleek rounded helmet with a dark visor and big "
                    "headphones, a high collared jacket, drawn as holographic line art of glowing particles and fine "
                    "light strands, gradient from electric blue to violet to hot pink")
MAX_LEADS = 4
LEAD_KEYS = "abcd"
SWITCH_BARS = (1, 2, 4, 8)   # a part with several leads changes lead every this many bars (on the bar line)
# how a part with several leads shows them: one at a time / two side by side (pairs take turns) / all of
# them together in the one picture, smaller / orbit: one lead (row "center") in the middle and `orbit_n`
# copies of the others (or of itself, when the part has one lead) circling round it
LEAD_LAYOUTS = ("solo", "duo", "grid", "orbit")
ORBIT_N = (1, 2, 3, 4, 5, 6, 8, 10, 12)
PORTRAIT_PALETTES = [["#7a00ff", "#ff2bd6", "#00e5ff"], ["#ff2bd6", "#00e5ff", "#ffffff"],
                     ["#ff5a00", "#ffd400", "#ff1a6e"], ["#00b3ff", "#00ffa3", "#7a00ff"]]
CUSTOM = "custom"   # template of a row whose scene the model composed from layers
HERO = "hero"       # template of a row built around the lead model (plan["hero"])
HERO_ENVS = {   # what surrounds the lead (energy it suits)
    "stage": "nothing but darkness and a thin haze: the lead alone, lit only by stage lights whose look changes "
             "(silhouette, top light, side slashes, uplight, scanner); the framing cuts in the blackouts between "
             "shots (calm - high; the home scene the video keeps coming back to)",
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
HERO_FALLBACK = {"stage": "particles", "nebula": "particles", "halo": "orbit", "rings": "orbit", "sun": "terrain", "cubes": "cubes",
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
    "image": "a picture made from image_prompt for concrete subjects geometry can't draw (an animal, a city, a "
             "face, a flower). style animate = animated by a video model from motion_prompt and looped, whole and "
             "sharp, pulsing with the music; plate = the still picture, whole; mosaic = thousands of glowing tiles "
             "with depth from brightness that assemble at the section start and explode on kicks (count = tiles "
             "3000-20000; the subject is no longer sharp)",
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
VID_PATH = re.compile(r"^shots/vj_videos/[0-9a-f]{12}_\d+$")
# how an image layer shows its picture: tiles (blender_vj b_image), the whole still, or LTX loops of it
IMAGE_STYLES = ("mosaic", "plate", "animate")
ANIM_SEEDS = (11, 23)   # one clip per seed; sections take turns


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
        if el == "image":
            x["style"] = L.get("style") if L.get("style") in IMAGE_STYLES else "mosaic"
            if x["style"] == "animate":
                x["motion_prompt"] = str(L.get("motion_prompt") or "").strip()[:400]
                if not x["motion_prompt"]:
                    x["style"] = "plate"
                vids = [d for d in (L.get("videos") or []) if VID_PATH.match(str(d))]
                if vids:
                    x["videos"] = vids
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
    env = r.get("env") if r.get("env") in HERO_ENVS else "stage"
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
        "stage": [lay("points", layout="cloud", count=300, spread=1.8, size=0.45, motion="float", motion_speed=0.2, glow=0.0)],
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
    # the dark stage is a light show: light cues in the dark, blackouts between shots, the framing cuts in them
    # (the other surroundings glow themselves and keep the steady rim lighting: cue lighting loses the lead in them)
    sc = {"desc": f"lead model with {env}", "camera": r.get("camera") or "orbit", "layers": [lead] + env_layers}
    if env == "stage":
        sc.update(lights="show", haze=1.0)
    return sc


def default_hero_rows(beats, rng=None):
    """Lead-model plan without a model call: one row per section, the surroundings and finish by energy."""
    pools = {"calm": (("stage", "original", "float"), ("nebula", "dark_metal", "float"), ("stage", "dark_metal", "still")),
             "mid": (("stage", "original", "spin"), ("spectrum", "glossy", "spin"), ("stage", "chrome", "float")),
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


BACKDROP_VERSION = 3   # scripts/vj_backdrop.py VERSION: 2 = 4x upscaled texture + a mesh point for every pixel; 3 = no holes at depth edges


def backdrop_dir(prompt, aspect):
    return f"shots/vj_backdrops/{hashlib.sha1((prompt + '|' + aspect).encode()).hexdigest()[:12]}"


def backdrop_ready(path):
    """The room in <path> is complete and of the current version (an older one is brought up to date by running
    vj_backdrop.py again on it: same picture, new texture and mesh)."""
    try:
        meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return meta.get("version", 1) >= BACKDROP_VERSION and (path / "mesh.glb").exists()


PROP_MOTIONS = ("swing", "sway", "pulse")   # hanging pendulum / standing lean / squash on the kick


def prop_slug(text):
    """Folder name of a moving object (same rule as scripts/vj_backdrop.py)."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:24] or "object"


def clean_props(props):
    """[{text, motion}]: one object in the room that moves on its own (cut out with SAM3). One per room for now."""
    out = []
    for x in props if isinstance(props, list) else []:
        if not isinstance(x, dict):
            continue
        text = re.sub(r"\s+", " ", str(x.get("text") or "")).strip()[:40]
        if text and re.search(r"[a-zA-Z]", text):
            out.append({"text": text, "motion": x.get("motion") if x.get("motion") in PROP_MOTIONS else "swing"})
    return out[:1]


def room_props(plan, key):
    """The moving object in one room. A scene of its own has it only when its description names it: asked for a
    bell in an ice palace, SAM3 takes the snowflake (and the ice as its reflection) and the room is painted empty."""
    bd = plan.get("backdrop") or {}
    props = clean_props(bd.get("props"))
    if key not in OWN_KEYS:
        return props
    text = str(((bd.get("variants") or {}).get(key) or {}).get("prompt") or "").lower()
    return [x for x in props if re.search(r"\b" + re.escape(x["text"].lower().split()[-1].rstrip("s")), text)]


def prop_on(row):
    """Does the room's moving object move in this row? Set on the page; by default only in loud parts."""
    if isinstance(row.get("prop_on"), bool):
        return row["prop_on"]
    return row.get("room") in ("chorus", "drop") or float(row.get("intensity", 0)) >= 0.8


def prop_ready(path, text):
    try:
        meta = json.loads((path / "props" / prop_slug(text) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return meta.get("version", 1) >= BACKDROP_VERSION and (bool(meta.get("missing"))
                                                           or (path / "props" / prop_slug(text) / "mesh.glb").exists())


def room_key(section_name):
    """Which room a part of the song is in: '' (the base room) for intro / outro, otherwise its kind of part."""
    n = re.sub(r"[^a-z]+", " ", str(section_name or "").lower()).strip()
    if not n or any(w in n for w in ("intro", "outro", "ending", "end", "coda")):
        return ""
    if "pre" in n and "chorus" in n.replace(" ", "") or n.startswith("pre"):
        return "prechorus"
    for key, words in (("chorus", ("chorus", "hook", "refrain")), ("drop", ("drop",)),
                       ("bridge", ("bridge", "break", "interlude", "solo", "instrumental")), ("verse", ("verse", "rap"))):
        if any(w in n for w in words):
            return key
    return re.sub(r"[^a-z0-9]+", "_", n)[:24].strip("_") or ""


def bar_rooms(beats):
    """{bar index: room key of its section}."""
    names = {x["index"]: x.get("name") for x in beats["sections"]}
    return {b["index"]: room_key(names.get(b.get("section_index"))) for b in beats["bars"]}


def variant_dir(base_dir, prompt):
    """A variant's folder: from the base room and the variant's description (a new base room means new variants)."""
    return f"shots/vj_backdrops/{hashlib.sha1((base_dir + '|' + prompt).encode()).hexdigest()[:12]}"


def default_variant(key, base_prompt):
    """The variant's description without the model: the base layout with another set of materials."""
    mat = ROOM_MATERIALS.get(key) or ROOM_MATERIALS["drop"]
    return (f"The same room with the same layout and every structure in the same place, but {mat}. "
            f"The layout: {base_prompt}")[:800]


def clean_backdrop(b):
    """{prompt, dir, variants {room: {prompt, dir, own}}}: the picture prompt of the light show's room, where its
    picture / mesh are, the same room in other materials for other parts of the song, and (own) other places."""
    if not isinstance(b, dict):
        return None
    prompt = str(b.get("prompt") or "").strip()[:800]
    if not prompt:
        return None
    out = {"prompt": prompt}
    if isinstance(b.get("dir"), str) and BACKDROP_DIR.match(b["dir"]):
        out["dir"] = b["dir"]
    vs = {}
    for k, v in (b.get("variants") or {}).items() if isinstance(b.get("variants"), dict) else ():
        if not (isinstance(k, str) and ROOM_KEY.match(k) and isinstance(v, dict)) or k in vs \
                or (k not in OWN_KEYS and len([x for x in vs if x not in OWN_KEYS]) >= MAX_ROOMS):
            continue
        vp = str(v.get("prompt") or "").strip()[:800]
        vs[k] = {"prompt": vp} if vp else {}
        if k in OWN_KEYS:
            vs[k]["own"] = True
        if vp and isinstance(v.get("dir"), str) and BACKDROP_DIR.match(v["dir"]):
            vs[k]["dir"] = v["dir"]
    if vs:
        out["variants"] = vs
    props = clean_props(b.get("props"))
    if props:
        out["props"] = props
    return out


def room_dir(plan, room):
    """The backdrop folder for a row's room: its variant when that one is made, else the base room."""
    bd = plan.get("backdrop") or {}
    v = (bd.get("variants") or {}).get(room or "") or {}
    return v.get("dir") or bd.get("dir")


def preset_scene(others=()):
    """A light show place without the model: the warehouse hall, or a preset the show does not have yet."""
    return next((x for x in (DEFAULT_BACKDROP, *PRESET_SCENES) if x not in others), PRESET_SCENES[-1])


def row_rooms(row):
    """The rooms a light show row uses, in the order it switches through them."""
    return row.get("rooms") or [row.get("room") or ""]


def spread_scenes(rows, keys):
    """Which scene each part plays in when the light show has several places (keys, "" = the first): the same kind of
    part comes back to the same place, quiet parts stay in one, loud parts switch through all of them every 4 bars,
    starting in their own."""
    home = {}
    for r in rows:
        kind = r.get("room") or ""
        k = home.setdefault(kind, keys[len(home) % len(keys)])
        r["room"] = k
        r.pop("rooms", None)
        r.pop("room_every", None)
        if len(keys) > 1 and (kind in ("chorus", "drop") or r["intensity"] >= 0.8) and r["last_bar"] - r["first_bar"] >= 4:
            i = keys.index(k)
            r["rooms"], r["room_every"] = keys[i:] + keys[:i], 4
    return rows


def join_scene(rows, key):
    """A scene added later: the loud light show parts switch to it too (none loud: the last part)."""
    show = [r for r in rows if r["template"] == LIGHTSHOW]
    for r in [r for r in show if r.get("room") in ("chorus", "drop") or r["intensity"] >= 0.8] or show[-1:]:
        r["rooms"] = list(dict.fromkeys(row_rooms(r) + [key]))
        r.setdefault("room_every", 4)


def drop_scene(rows, key):
    for r in rows:
        if r["template"] == LIGHTSHOW:
            r["rooms"] = [k for k in row_rooms(r) if k != key] or [""]
            r["room"] = r["rooms"][0]


def scene_chunks(row, bars):
    """A row that switches rooms, cut at bar lines: [(first bar, last bar, room, first time it shows)]. A last
    piece of a single bar stays with the piece before it."""
    ks, every, a, out = row_rooms(row), row.get("room_every", 4), row["first_bar"], []
    while a <= row["last_bar"]:
        b = min(a + every - 1, row["last_bar"])
        if b == row["last_bar"] - 1:
            b = row["last_bar"]
        k = ks[len(out) % len(ks)]
        out.append((a, b, k, k not in [x[2] for x in out]))
        a = b + 1
    return out


def portrait_dir(prompt, aspect, ref=None, seed=7):
    key = f"{prompt}|{aspect}|{ref or ''}|{seed}"
    return f"shots/vj_portraits/{hashlib.sha1(key.encode()).hexdigest()[:12]}"


def portrait_ready(path):
    return all((path / f).exists() for f in ("image.png", "image_hi.jpg", "mesh.glb"))


def clean_portrait(x):
    """{prompt, cast (a cast library id: the lead's face / shape), seed, dir}: the pulse portrait's lead picture."""
    if not isinstance(x, dict):
        return None
    prompt = str(x.get("prompt") or "").strip()[:800]
    if not prompt:
        return None
    out = {"prompt": prompt, "seed": int(_num(x.get("seed"), 1, 10 ** 6, 7))}
    if isinstance(x.get("key"), str) and x["key"] in LEAD_KEYS:
        out["key"] = x["key"]
    if isinstance(x.get("cast"), str) and re.match(r"^[\w.-]{1,80}$", x["cast"]):
        out["cast"] = x["cast"]
    if isinstance(x.get("dir"), str) and PORTRAIT_DIR.match(x["dir"]):
        out["dir"] = x["dir"]
    if x.get("facing") in ("left", "right", "front"):   # which way the picture looks (the model judged it)
        out["facing"] = x["facing"]
    if x.get("flip") is True:   # the user's mirror switch
        out["flip"] = True
    return out


def clean_leads(plan):
    """The pulse portrait's leads [{key a-d, prompt, cast, seed, dir}], up to MAX_LEADS. Older plans had one
    plan["portrait"]: it becomes lead "a"."""
    src = plan.get("portraits")
    if not isinstance(src, list):
        src = [plan["portrait"]] if isinstance(plan.get("portrait"), dict) else []
    out = []
    for x in src:
        x = clean_portrait(x)
        if not x or len(out) >= MAX_LEADS:
            continue
        if x.get("key") in {y["key"] for y in out} or "key" not in x:
            x["key"] = next(k for k in LEAD_KEYS if k not in {y.get("key") for y in out})
        out.append(x)
    return out


def default_leads(rows, keys):
    """Which leads each part shows when the plan does not say: quiet parts take turns (one lead each), loud parts
    show them all together - two side by side, three or four smaller in a row (they move on every 2 bars)."""
    q = 0
    for r in rows:
        if r.get("leads"):
            continue
        if r["intensity"] >= 0.8 and len(keys) > 1:
            r["leads"], r["switch"] = list(keys), 2
            r["layout"] = "duo" if len(keys) == 2 else "grid"
        else:
            r["leads"] = [keys[q % len(keys)]]
            q += 1
    return rows


def portrait_plan(beats, rng=None, portrait=None, palette=0, leads=None):
    """Pulse-portrait plan without a model: one row per section; strength and colours by energy, the camera sways
    round the lead (orbit) in quiet parts and drifts in loud ones (the template cuts between framings there).
    leads: several leads [{prompt, cast, seed}] (portrait = one)."""
    leads = clean_leads({"portraits": leads or [portrait or {"prompt": DEFAULT_PORTRAIT, "seed": 7}]})
    rows = []
    for s in beats["sections"]:
        idx = [b["index"] for b in beats["bars"] if b["section_index"] == s["index"]]
        if not idx:
            continue
        e = s.get("mean_energy", 0.5)
        rows.append({"first_bar": idx[0], "last_bar": idx[-1], "template": PORTRAIT,
                     "palette": PORTRAIT_PALETTES[(palette + (1 if e >= 0.6 else 0)) % len(PORTRAIT_PALETTES)],
                     "intensity": round(min(1.0, 0.45 + 0.6 * e), 2), "speed": 1.0,
                     "camera": "drift" if e >= 0.6 else ("orbit", "push")[len(rows) % 2]})
    rows = default_leads(clip_rows(rows, beats, rng), [x["key"] for x in leads])
    return {"idea": "pulse portrait: the leads glowing in pseudo-3D, pulsing with the music", "background": "#000000",
            "kind": PORTRAIT, "portraits": leads, "rows": rows}


def lightshow_plan(beats, rng=None, prompt=None, palette=0, scenes=1):
    """Light-show plan without a model: one row per section; colours and strength by energy (the template itself reads
    quiet / loud / build / drop from the curves). Each row's room: the base room for intro / outro, a variant of it per
    kind of part otherwise (room_key). scenes > 1: that many different places instead (spread_scenes)."""
    calm, loud = SHOW_PALETTES[palette % len(SHOW_PALETTES)]
    rows = []
    for s in beats["sections"]:
        idx = [b["index"] for b in beats["bars"] if b["section_index"] == s["index"]]
        if not idx:
            continue
        e = s.get("mean_energy", 0.5)
        rows.append({"first_bar": idx[0], "last_bar": idx[-1], "template": LIGHTSHOW,
                     "palette": loud if e >= 0.6 else calm, "intensity": round(min(1.0, 0.45 + 0.6 * e), 2),
                     "speed": 1.0, "camera": "drift", "room": room_key(s.get("name"))})
    rows = clip_rows(rows, beats, rng)
    if scenes > 1:
        own = list(OWN_KEYS[:scenes - 1])
        return {"idea": f"light show in {len(own) + 1} places", "background": "#000000", "kind": LIGHTSHOW, "lighting": dict(LIGHT_DEFAULT),
                "backdrop": {"prompt": prompt or DEFAULT_BACKDROP, "variants": {k: {"own": True} for k in own}},
                "rows": spread_scenes(rows, [""] + own)}
    keys = list(dict.fromkeys(r["room"] for r in rows if r["room"]))[:MAX_ROOMS]
    for r in rows:
        if r["room"] not in keys:
            r["room"] = ""
    bd = {"prompt": prompt or DEFAULT_BACKDROP}
    if keys:
        bd["variants"] = {k: {} for k in keys}   # descriptions: the model (engine.vj_backdrop) or default_variant
    return {"idea": "light show: one room, transformed per part of the song", "background": "#000000",
            "kind": LIGHTSHOW, "lighting": dict(LIGHT_DEFAULT), "backdrop": bd, "rows": rows}


def clip_rows(rows, beats, rng):
    if not rng:
        return rows
    out = [dict(r, first_bar=max(r["first_bar"], rng[0]), last_bar=min(r["last_bar"], rng[1])) for r in rows]
    return [r for r in out if r["first_bar"] <= r["last_bar"]]


# light show lighting (scripts/vj_lightmix.py): "dark" / "full" blend painted light pictures of each scene
# (scripts/vj_relight.py), "mesh" is the older Blender render of the depth mesh (the only one that moves objects)
LIGHT_ENGINES = ("dark", "full", "mesh")
LIGHT_RATES = ("slow", "normal", "fast")
LIGHT_FADES = ("short", "normal", "long")
LIGHT_SYMBOLS = ("circle", "star", "pentagon", "ring", "triangle", "heart", "hexagon", "bolt", "target", "diamond", "moon",
                 "pentagram", "plus", "sun", "cross", "spiral", "dots", "note")
LIGHT_LAYOUTS = ("chase", "pair", "big", "row", "floor")
LIGHT_DEFAULT = {"engine": "dark", "base": 0.03, "rate": "normal", "fade": "normal", "gobo": 0.5, "bright": 1.0, "beams": 1.0,
                 "spin": True, "flash": True, "symbols": [], "layouts": []}
LIGHT_PAINT_S = 32   # seconds to paint one light picture


def clean_light(x, row=False):
    """Lighting settings with bad values dropped. row: only what one part may change (unset = like the whole show)."""
    if not isinstance(x, dict):
        return None
    out = {}
    for k, ok in (("engine", LIGHT_ENGINES), ("rate", LIGHT_RATES), ("fade", LIGHT_FADES)):
        if isinstance(x.get(k), str) and x[k] in ok:
            out[k] = x[k]
    for k, lo, hi in (("base", 0, 0.4), ("gobo", 0, 1), ("bright", 0.3, 2), ("beams", 0, 2)):
        v = x.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v:
            out[k] = round(max(lo, min(hi, float(v))), 2)
    for k in ("spin", "flash"):
        if isinstance(x.get(k), bool):
            out[k] = x[k]
    for k, ok in (("symbols", LIGHT_SYMBOLS), ("layouts", LIGHT_LAYOUTS)):
        if isinstance(x.get(k), list):
            got = [n for n in ok if n in x[k]]
            out[k] = [] if len(got) == len(ok) else got   # all = empty
    if row:
        out = {k: out[k] for k in ("rate", "gobo", "symbols") if k in out and (k != "symbols" or out[k])}
        return out or None
    return {**LIGHT_DEFAULT, **out}


def relit(plan):
    """The plan's lighting when it is drawn from painted light pictures, else None (Blender)."""
    li = clean_light(plan.get("lighting"))
    return li if li and li["engine"] != "mesh" and plan.get("kind") == LIGHTSHOW else None


def relit_ok(spec):
    """Whether every section is a light show scene with its picture (the mixer draws nothing else)."""
    return bool(spec["sections"]) and all(s["template"] == LIGHTSHOW and s.get("backdrop") for s in spec["sections"])


def light_pictures(spec, root):
    """(missing, all) light pictures of a spec; the same naming as scripts/vj_relight.py."""
    need = set()
    for s in spec["sections"]:
        if s.get("backdrop"):
            key = hashlib.sha1("|".join((list(s["palette"]) * 2)[:3]).encode()).hexdigest()[:8]
            for n in ("left", "right", "up", "back", "cross", "moon") + (("dawn",) if s.get("dawn") else ()):
                need.add(f"{s['backdrop']}/lights/{key}/{n}.png")
    return sum(not (root / x).exists() for x in need), len(need)


def clean_row(r):
    pal = [c for c in (r.get("palette") or []) if isinstance(c, str) and HEX.match(c.strip())][:4]
    row = {"first_bar": int(r["first_bar"]), "last_bar": int(r["last_bar"]),
            "template": r.get("template") if r.get("template") in TEMPLATES or r.get("template") in (CUSTOM, HERO, PORTRAIT)
            else "particles",
            "palette": [c.strip().lower() for c in pal] if len(pal) >= 2 else PALETTES[0],
            "intensity": round(max(0.1, min(1.0, float(r.get("intensity", 0.6)))), 2),
            "speed": round(max(0.4, min(2.0, float(r.get("speed", 1.0)))), 2),
            "camera": r.get("camera") if r.get("camera") in CAMERAS else "orbit"}
    if row["template"] == LIGHTSHOW:
        room = r.get("room")
        row["room"] = room if isinstance(room, str) and ROOM_KEY.match(room) else ""
        rs = list(dict.fromkeys(k for k in (r.get("rooms") or []) if isinstance(k, str) and (not k or ROOM_KEY.match(k)))) \
            if isinstance(r.get("rooms"), list) else []
        if len(rs) > 1:   # several rooms: the part switches to the next one every room_every bars
            row["rooms"], row["room"] = rs, rs[0]
            row["room_every"] = r["room_every"] if r.get("room_every") in ROOM_EVERY else 4
        elif rs:
            row["room"] = rs[0]
        if r.get("sky") == "dawn":   # outdoor scenes: the sun rises over this part (else a night sky)
            row["sky"] = "dawn"
        if (li := clean_light(r.get("light"), row=True)):   # this part's own lighting
            row["light"] = li
        if isinstance(r.get("prop_on"), bool):   # the moving object moves in this part (unset: loud parts only)
            row["prop_on"] = r["prop_on"]
    if row["template"] == PORTRAIT:
        lk = [k for k in dict.fromkeys(r.get("leads") or []) if isinstance(k, str) and k in LEAD_KEYS]
        if lk:
            row["leads"] = lk
        if r.get("switch") in SWITCH_BARS:
            row["switch"] = r["switch"]
        if r.get("layout") in LEAD_LAYOUTS:
            row["layout"] = r["layout"]
        if row.get("layout") == "orbit":
            if isinstance(r.get("center"), str) and r["center"] in LEAD_KEYS:
                row["center"] = r["center"]
            try:
                n = int(r.get("orbit_n") or 6)
            except (TypeError, ValueError):
                n = 6
            row["orbit_n"] = min(ORBIT_N, key=lambda x: abs(x - n))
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
    res = {"idea": plan.get("idea") or "", "background": bg, "hero": hero, "rows": out}
    if plan.get("kind") in (LIGHTSHOW, PORTRAIT):
        res["kind"] = plan["kind"]
    if plan.get("kind") == LIGHTSHOW and (li := clean_light(plan.get("lighting"))):   # none: older plans, Blender
        res["lighting"] = li
    leads = clean_leads(plan)
    if not leads and any(r["template"] == PORTRAIT for r in out):
        leads = clean_leads({"portraits": [{"prompt": DEFAULT_PORTRAIT, "seed": 7}]})
    if leads:
        res["portraits"] = leads
        keys = [x["key"] for x in leads]
        for r in out:   # each portrait part: leads that exist (a removed lead drops out of its parts)
            if r["template"] == PORTRAIT:
                r["leads"] = [k for k in r.get("leads") or [] if k in keys]
                if not r["leads"]:
                    r.pop("leads")
                    r.pop("switch", None)
        default_leads([r for r in out if r["template"] == PORTRAIT], keys)
        for r in out:
            if r["template"] != PORTRAIT:
                continue
            if r.get("layout") == "orbit":   # one lead in the middle (one of the part's), the rest circle it
                if r.get("center") not in r["leads"]:
                    r["center"] = r["leads"][0]
                r.setdefault("orbit_n", 6)
                r.pop("switch", None)
                continue
            r.pop("center", None)
            r.pop("orbit_n", None)
            if len(r["leads"]) > 1:
                r.setdefault("switch", 2)
                r.setdefault("layout", "solo")
            else:
                r.pop("switch", None)
                r.pop("layout", None)
    bd = clean_backdrop(plan.get("backdrop"))
    if bd or any(r["template"] == LIGHTSHOW for r in out):
        res["backdrop"] = bd or {"prompt": DEFAULT_BACKDROP}
        have = res["backdrop"].get("variants") or {}
        for r in out:   # a removed scene drops out of its parts
            if r["template"] == LIGHTSHOW:
                ks = [k for k in row_rooms(r) if k not in OWN_KEYS or k in have] or [""]
                r["room"] = ks[0]
                if len(ks) > 1:
                    r["rooms"] = ks
                else:
                    r.pop("rooms", None)
                    r.pop("room_every", None)
    return res, notes


LONG_ROW = 16   # bars; a longer row gets a camera change every 8 bars (same template and colours)
# a long lead-model row also changes the lead's surroundings every 8 bars, to one of the same energy
HERO_NEXT = {"warp": "lasers", "lasers": "spectrum", "spectrum": "trail", "trail": "warp", "crown": "lasers", "nebula": "halo",
             "halo": "rings", "rings": "nebula", "sun": "cubes", "cubes": "sun", "stage": "stage"}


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
        while r["template"] not in (LIGHTSHOW, PORTRAIT) and r["last_bar"] - a + 1 > lim:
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
        if r["template"] == LIGHTSHOW:
            d = room_dir(plan, r.get("room"))
            if d:
                secs[-1].update(backdrop=d, haze=1.0)
                if r.get("light"):
                    secs[-1]["light"] = r["light"]
                if r.get("sky") == "dawn":
                    secs[-1]["dawn"] = [secs[-1]["start"], secs[-1]["end"]]
                props = [{"slug": prop_slug(x["text"]), "motion": x["motion"], "on": prop_on(r)}
                         for x in room_props(plan, r.get("room"))]
                if props:
                    secs[-1]["props"] = props
            else:   # no room picture yet
                secs[-1]["template"] = "lasers"
            if d and r.get("rooms"):   # several rooms: one section per stay, cut on the bar line in a short blackout
                base, chunks = secs.pop(), scene_chunks(r, bars)
                for n, (ca, cb, k, new) in enumerate(chunks):
                    last = n == len(chunks) - 1
                    ps = [{"slug": prop_slug(x["text"]), "motion": x["motion"], "on": prop_on(r)}
                          for x in room_props(plan, k)]
                    secs.append(dict({x: y for x, y in base.items() if x != "props"}, **({"props": ps} if ps else {}),
                                     start=round(bars[ca]["start"], 3) if n else base["start"],
                                     end=base["end"] if last else round(bars[cb]["end"], 3), name=f"bars {ca}-{cb}",
                                     backdrop=room_dir(plan, k), bar_t=round(bars[r["first_bar"]]["start"], 3),
                                     enter=new, cut_black=not last))
        if r["template"] == PORTRAIT:
            pts = {x["key"]: x for x in plan.get("portraits") or []}
            ks = [k for k in r.get("leads") or [] if (pts.get(k) or {}).get("dir")]
            ds = [pts[k]["dir"] for k in ks]
            if ds:   # several: the part switches between them every `switch` bars
                # bars are counted from the part's first bar (the first part also covers the intro before it)
                secs[-1].update(backdrop=ds[0], leads=ds, switch=r.get("switch", 2), layout=r.get("layout", "solo"),
                                faces=[{"left": "l", "right": "r"}.get(pts[k].get("facing")) for k in ks],
                                flips=[bool(pts[k].get("flip")) for k in ks],
                                bar_t=round(bars[r["first_bar"]]["start"], 3))
                if r.get("layout") == "orbit":   # the centre lead's index in leads, and how many circle it
                    secs[-1].update(center=ks.index(r["center"]) if r.get("center") in ks else 0,
                                    orbit_n=r.get("orbit_n", 6))
            else:   # no lead picture yet
                secs[-1]["template"] = "particles"
        if r["template"] == CUSTOM:
            if r.get("scene"):
                secs[-1]["scene"] = scene_for_render(r["scene"], r["camera"])
            else:
                secs[-1]["template"] = "particles"
    for x, y in zip(secs, secs[1:]):   # contiguous
        y["start"] = x["end"]
    li = relit(plan)
    return {"seed": seed, "background": plan["background"], **({"lighting": li} if li else {}), "sections": secs}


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
