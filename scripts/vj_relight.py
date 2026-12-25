"""Relit light-show scenes: the same picture painted under several lights, instead of lamps on a depth mesh.

Usage (in a project directory, ComfyUI running):
    python scripts/vj_relight.py [--spec shots/vj.json] [--only <key,key>] [--states left,up]

The old light show (blender_vj.LightShow) lights a depth mesh pulled out of one photo: soft shapes, no real shadows,
smeared edges as soon as the camera moves. Here every scene of the plan gets one picture per light state, painted by
the t2i model: the flat daylight picture is darkened and roughly pre-lit from that side (crude()), then repainted
from it at denoise 0.85, so layout stays within a pixel or so while the model makes real shadows, rims and glow.
(Qwen's edit model does not work for this: over-sharpened, and every light looks the same.)

Writes shots/vj_backdrops/<key>/lights/<palette hash>/<state>.png; existing ones are kept (safe to stop and rerun).
scripts/vj_lightmix.py blends them to the beat. MV_STOP_FILE: stop before the next picture.
"""
import argparse
import colorsys
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import DEFAULTS, fill  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATES = ("left", "right", "up", "back", "cross", "moon")
DENOISE = 0.85
# no "lamp" / "floodlight" anywhere: naming the lamp puts one in the picture
TAIL = (" Deep night, black sky, wide symmetrical view at eye level, empty, no people, thin haze, the sources of the "
        "light are out of view, the far background and horizon are unlit and black, real cast shadows, vivid "
        "saturated coloured light, cinematic night photograph shot on a full-frame camera, natural fine detail, "
        "no text.")
INDOOR_TAIL = (" A dark unlit interior at night, wide symmetrical view, empty, no people, thin haze, the sources of the light "
               "are out of view, the far corners are black, real cast shadows, vivid saturated coloured light, cinematic "
               "photograph shot on a full-frame camera, natural fine detail, no text.")
DAWN_TAIL = (" Wide symmetrical view at eye level, empty, no people, clear sky, real cast shadows, cinematic "
             "photograph shot on a full-frame camera, natural fine detail, no text.")


def colour_name(h):
    r, g, b = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    hue, sat, _ = colorsys.rgb_to_hsv(r, g, b)
    if sat < 0.15:
        return "white"
    for lim, name in ((12, "red"), (42, "orange"), (70, "amber"), (165, "green"), (195, "cyan"), (255, "blue"),
                      (290, "violet"), (335, "magenta"), (361, "red")):
        if hue * 360 <= lim:
            return name


def lin(h):
    return np.array([int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]) ** 2.2


def pal3(palette):
    """The three colours the lights use (a plan row may have two to four)."""
    return (list(palette) * 2)[:3]


def pal_key(palette):
    return hashlib.sha1("|".join(pal3(palette)).encode()).hexdigest()[:8]


def lights_dir(section):
    return Path(section["backdrop"]) / "lights" / pal_key(section["palette"])


def states_of(section):
    return STATES + (("dawn",) if section.get("dawn") else ())


def state_text(state, palette):
    a, b, c = [colour_name(x) for x in pal3(palette)]
    return {
        "left": f" Hard {a} light falls in from the far left and rakes across the scene, right-facing sides fall into "
                f"black shadow, long shadows over the ground; a weak {b} fill from the right.",
        "right": f" Hard {b} light falls in from the far right and rakes across the scene, left-facing sides fall into "
                 f"black shadow, long shadows over the ground; a weak {c} fill from the left.",
        "up": f" The lower half of the main structure is washed evenly in bright {a} light that fades out towards its top, "
              f"the foreground almost black, the things at both sides faintly {b}.",
        "back": f" Lit only from behind: strong {b} light behind the main structure glows through thin haze, bright rims "
                f"along every outline, the front sides are dark silhouettes, long shadows reach over the ground towards "
                f"the viewer.",
        "cross": f" Hard {a} light falls in from the far left and hard {b} light from the far right; they meet on the "
                 f"main structure, half {a} and half {b}, with deep black shadows between.",
        "moon": " Lit only by faint cold blue moonlight from high above, very dark but every shape readable, soft shadows.",
        "dawn": " Sunrise: the golden sun has just come up on the horizon behind, warm orange and pink sky, golden rims "
                "along every outline, long soft shadows towards the viewer.",
    }[state]


def crude(d, state, palette, dest):
    """The daylight picture darkened to night (black sky) with a painted light from the state's side."""
    im = np.asarray(Image.open(d / "image.png").convert("RGB")).astype(np.float32) / 255
    h, w = im.shape[:2]
    if (d / "sky.png").exists():
        sky = Image.open(d / "sky.png").convert("L").filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(3))
        sky = np.asarray(sky) / 255.0
    else:
        sky = np.zeros((h, w))
    x = np.linspace(0, 1, w)[None] * np.ones((h, 1))
    y = np.linspace(0, 1, h)[:, None] * np.ones((1, w))
    if (d / "keep.png").exists():   # pale thin things in front of the sky (ferris wheel spokes): a hand-made mask, lit as white
        keep = np.asarray(Image.open(d / "keep.png").convert("L").resize((w, h))).astype(np.float32) / 255
        sky, im = sky * (1 - keep), im * (1 - keep[..., None]) + 0.85 * keep[..., None]
    base = im ** 2.2
    ground = base[sky < 0.1]
    base = base / max(0.35, np.percentile(ground, 85) if len(ground) else 1.0)
    A, B, C = [lin(p) / max(lin(p) @ [0.21, 0.72, 0.07], 0.18) * 0.5 for p in pal3(palette)]

    def e(m, c):
        return m[..., None] * c

    if state == "left":
        light = e(1.3 * np.exp(-2.8 * x), A) + e(0.12 * np.exp(-3 * (1 - x)), B)
    elif state == "right":
        light = e(1.3 * np.exp(-2.8 * (1 - x)), B) + e(0.12 * np.exp(-3 * x), C)
    elif state == "up":
        light = e(1.4 * np.exp(-((x - 0.5) / 0.27) ** 2)
                  * np.where(y < 0.66, np.exp(-(0.66 - y) * 3.2), np.exp(-(y - 0.66) * 12)), A) + e(0.05 * abs(x - 0.5) * 2, B)
    elif state == "back":
        light = e(0.05 + 0.5 * np.exp(-((y - 0.68) / 0.07) ** 2) * np.exp(-((x - 0.5) / 0.5) ** 2), B)
    elif state == "cross":
        m = np.clip((x - 0.2) / 0.6, 0, 1)
        m = m * m * (3 - 2 * m)   # a soft change-over: a kink here comes out as a hard line on the ground
        light = e(0.9 * (1 - m), A) + e(0.9 * m, B)
    elif state == "dawn":
        light = e(0.16 + 0.3 * np.exp(-((y - 0.66) / 0.12) ** 2), np.array([1.0, 0.55, 0.28]))
    else:
        light = e(np.full((h, w), 0.07), np.array([0.3, 0.5, 1.0]))
    out = base * (1 - sky[..., None]) * light
    if state == "back":
        out += sky[..., None] * e(0.55 * np.exp(-(((x - 0.5) / 0.3) ** 2 + ((y - 0.5) / 0.3) ** 2)), B)
    if state == "dawn":
        g = np.clip(y / 0.62, 0, 1)[..., None]
        out += sky[..., None] * ((1 - g) * np.array([0.10, 0.10, 0.30]) + g * np.array([1.0, 0.38, 0.12]))
    Image.fromarray((out.clip(0, 1) ** (1 / 2.2) * 255).astype(np.uint8)).save(dest)
    return dest


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", default="shots/vj.json")
    ap.add_argument("--only", help="scene keys, comma separated")
    ap.add_argument("--states", help="light states, comma separated (default: all)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--redo", action="store_true", help="paint again (the old picture is kept as <state>_old<n>.png)")
    ap.add_argument("--host", default="127.0.0.1:8188")
    args = ap.parse_args()
    b = DEFAULTS["t2i"]   # its node ids are wired below
    graph = json.loads((ROOT / b["file"]).read_text(encoding="utf-8"))
    client, only = str(uuid.uuid4()), set(args.only.split(",")) if args.only else None
    jobs, seen = [], set()
    for sec in json.loads(Path(args.spec).read_text(encoding="utf-8"))["sections"]:
        if not sec.get("backdrop") or (only and Path(sec["backdrop"]).name not in only):
            continue
        for st in args.states.split(",") if args.states else states_of(sec):
            dest = lights_dir(sec) / f"{st}.png"
            if dest in seen or (dest.exists() and not args.redo):
                continue
            seen.add(dest)
            jobs.append((sec, st, dest))
    print(f"relight: {len(jobs)} pictures to paint", flush=True)
    for i, (sec, st, dest) in enumerate(jobs, 1):
        if os.environ.get("MV_STOP_FILE") and Path(os.environ["MV_STOP_FILE"]).exists():
            print("stopped before the next picture", flush=True)
            return
        t0, d = time.time(), Path(sec["backdrop"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        base = crude(d, st, sec["palette"], dest.parent / f"_{st}_crude.png")
        with Image.open(d / "image.png") as im:
            w, h = im.size
        text = (d / "prompt.txt").read_text(encoding="utf-8").strip().rstrip(".") + "."
        wf = fill(json.loads(json.dumps(graph)), b, {
            "prompt": text + state_text(st, sec["palette"]) + (DAWN_TAIL if st == "dawn" else TAIL if (d / "sky.png").exists() else INDOOR_TAIL),
            "seed": args.seed, "width": w, "height": h, "output": "ai-mv/relight"})
        wf["970"] = {"class_type": "LoadImage", "inputs": {"image": upload(args.host, str(base))}}
        wf["971"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["970", 0], "vae": ["454", 0]}}
        wf["458"]["inputs"]["latent_image"] = ["971", 0]
        wf["458"]["inputs"]["denoise"] = DENOISE
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, client)), dest.parent, f"_tmp_{st}")
        if not saved:
            raise SystemExit("ComfyUI returned no picture")
        if dest.exists():
            n = 1
            while dest.with_name(f"{st}_old{n}.png").exists():
                n += 1
            dest.rename(dest.with_name(f"{st}_old{n}.png"))
        shutil.move(str(saved[0]), dest)
        print(f"[{i}/{len(jobs)}] {d.name} {st} ({time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
