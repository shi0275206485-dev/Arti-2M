"""Pseudo-3D backdrop for the VJ light show: one picture of an empty hall / stage, turned into a depth mesh.

Usage (in a project directory, ComfyUI running):
    python scripts/vj_backdrop.py --prompt "..." --dir shots/vj_backdrops/<key> [--seed 7] [--width 1664 --height 928]
    python scripts/vj_backdrop.py --prompt "<the same room, other materials>" --dir <variant dir>         --base shots/vj_backdrops/<key>/image.png [--strength 0.9]

--base: a variant of a room for another part of the song (verse / chorus / bridge ...): image-to-image from the base
picture at --strength (denoise), with the variant's full description, so the layout and viewpoint stay and the
materials change. Qwen's edit model keeps the layout too but over-sharpens fine detail like trusses into an HDR look
(and makes floors glossy); 0.9 keeps the layout (cuts happen in the light show's black gaps, and each variant has its
own depth mesh and lighting rig, so a small shift does not matter).

Writes <dir>/image.png (t2i), <dir>/image_hi.jpg (the picture upscaled 4x with RealESRGAN: the texture Blender puts
on the mesh, so push-ins and close framings stay sharp) and <dir>/mesh.glb (MoGe-2: a 3D point for every pixel,
triangulated, camera at the origin looking down -Z in glTF), then <dir>/meta.json {"version"}. Blender lights the mesh
in the dark, so the picture is asked for evenly and flatly lit (it is the surface colour, not the lighting). Existing
files of the current version are kept; an older backdrop (version 1: no upscaled texture, a point every 2 pixels, which
looked soft and stair-stepped at the edges in the video) gets the missing parts on the next run, with the same picture.
"""
import argparse
import json
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import DEFAULTS, fill, load_role  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = ("wide symmetrical view from the audience straight at the back wall, eye level, the whole room visible: floor, "
          "back wall, side walls and ceiling structure, evenly and flatly lit by soft overcast daylight, no stage "
          "lights switched on, no light beams, no lens flare, no fog, empty, no people, no crowd, realistic "
          "architectural photograph, sharp details, no text, no letters, no watermark")
# an outdoor place (its description says so): the sky is cut out (sky.png) and Blender puts a night sky / sunrise there
OUTDOOR = re.compile(r"\b(outdoors?|open[- ]air|open sky)\b", re.I)
SUFFIX_OUT = ("wide symmetrical view straight ahead at eye level, outdoors, clear open ground in front, evenly and flatly lit "
              "by soft overcast daylight, plain uniform pale grey sky without clouds, no sun, no lamps switched on, no light "
              "beams, no lens flare, no fog, empty, no people, no crowd, realistic photograph, sharp details, no text, "
              "no letters, no signs, no watermark")
MOGE_MODEL = "moge_2_vitl_normal_fp16.safetensors"
UPSCALE_MODEL = "RealESRGAN_x4plus.safetensors"
SAM_MODEL = "sam3.1_multiplex_fp16.safetensors"
VERSION = 3   # keep in step with webagent/vj.py BACKDROP_VERSION


def moge_wf(image_name):
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "LoadMoGeModel", "inputs": {"model_name": MOGE_MODEL}},
        "3": {"class_type": "MoGeInference", "inputs": {"moge_model": ["2", 0], "image": ["1", 0],
                                                         "resolution_level": 9, "fov_x_degrees": 0.0,
                                                         "batch_size": 1, "force_projection": True,
                                                         "apply_mask": False, "refine_steps": 3}},
        "4": {"class_type": "MoGePointMapToMesh", "inputs": {"moge_geometry": ["3", 0], "batch_index": 0,
                                                              "decimation": 1, "discontinuity_threshold": 0.0,
                                                              "texture": True}},
        "5": {"class_type": "SaveGLB", "inputs": {"mesh": ["4", 0], "filename_prefix": "ai-mv/backdrop"}},
    }


def upscale_wf(image_name):
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": UPSCALE_MODEL}},
        "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": "ai-mv/backdrop_hi"}},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--width", type=int, default=1664)
    ap.add_argument("--height", type=int, default=928)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--host", default="127.0.0.1:8188")
    ap.add_argument("--base", help="the base room's picture: make this room as a variant of it (image-to-image)")
    ap.add_argument("--strength", type=float, default=0.9)
    ap.add_argument("--prop", help="an object in the picture that moves (e.g. 'bell'): cut out with SAM3, the room "
                                   "behind it filled in (<dir>/props/<slug>/)")
    args = ap.parse_args()

    d = Path(args.dir)
    d.mkdir(parents=True, exist_ok=True)
    img = d / "image.png"
    t0 = time.time()
    if not img.exists():
        if args.base:   # the built-in graph: its node ids are wired below
            b = DEFAULTS["t2i"]
            wf = json.loads((ROOT / b["file"]).read_text(encoding="utf-8"))
        else:
            wf, b = load_role("t2i", root="." if Path("workflows").is_dir() else ROOT)
        extra = ", all surfaces matte, no reflections" if args.base else ""
        wf = fill(wf, b, {"prompt": f"{args.prompt.rstrip('. ')}. {SUFFIX_OUT if OUTDOOR.search(args.prompt) else SUFFIX}{extra}.", "seed": args.seed,
                          "width": args.width, "height": args.height, "output": "ai-mv/backdrop"})
        if args.base:   # image-to-image from the base room (the t2i graph's VAE / sampler, the base as the latent)
            wf["970"] = {"class_type": "LoadImage", "inputs": {"image": upload(args.host, args.base)}}
            wf["971"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["970", 0], "vae": ["454", 0]}}
            wf["458"]["inputs"]["latent_image"] = ["971", 0]
            wf["458"]["inputs"]["denoise"] = args.strength
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, str(uuid.uuid4()))), d, "image_raw")
        if not saved:
            raise SystemExit("ComfyUI returned no image")
        shutil.move(str(saved[0]), img)
        (d / "prompt.txt").write_text(args.prompt, encoding="utf-8")
        print(f"backdrop image: {img.as_posix()} ({time.time() - t0:.0f}s)", flush=True)

    if OUTDOOR.search(args.prompt) and not (d / "sky.png").exists():
        make_sky(args.host, d, img)
    texture_and_mesh(args.host, d, img, t0)
    if args.prop:
        try:
            make_prop(args.host, d, img, args.prop, args.seed)
        except SystemExit as e:   # this room has no such object: it stays still (noted, not retried every time)
            pd = d / "props" / prop_slug(args.prop)
            pd.mkdir(parents=True, exist_ok=True)
            (pd / "meta.json").write_text(json.dumps({"version": VERSION, "text": args.prop, "missing": str(e)}),
                                          encoding="utf-8")
            print(f"prop '{args.prop}': not made ({e}); this room stays still", flush=True)


def fetch_file(host, outs, node, dest):
    files = [f for v in (outs.get(node) or {}).values() if isinstance(v, list)
             for f in v if isinstance(f, dict) and f.get("filename")]
    if not files:
        raise SystemExit(f"ComfyUI returned nothing from node {node}: {json.dumps(outs.get(node))[:300]}")
    f = files[0]
    r = requests.get(f"http://{host}/view", params={"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                    "type": f.get("type", "output")}, timeout=300)
    r.raise_for_status()
    Path(dest).write_bytes(r.content)
    return len(r.content)


def texture_and_mesh(host, d, img, t0=None):
    """<d>/image_hi.jpg (4x texture) and <d>/mesh.glb (MoGe depth mesh) for <d>/image.png, if missing or old."""
    t0 = t0 or time.time()
    meta = d / "meta.json"
    try:
        old = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    version = old.get("version", 1)
    name = upload(host, str(img))
    hi = d / "image_hi.jpg"
    if not hi.exists():
        t1 = time.time()
        saved = download_outputs(host, wait(host, submit(host, upscale_wf(name), str(uuid.uuid4())),
                                            timeout=900), d, "image_hi_raw")
        if not saved:
            raise SystemExit("ComfyUI returned no upscaled image")
        from PIL import Image
        with Image.open(saved[0]) as im:
            im.convert("RGB").save(hi, quality=94)
            size = im.size
        Path(saved[0]).unlink()
        print(f"backdrop texture: {hi.as_posix()} {size[0]}x{size[1]} ({time.time() - t1:.0f}s)", flush=True)
    if version >= VERSION and (d / "mesh.glb").exists():
        return
    outs = wait(host, submit(host, moge_wf(name), str(uuid.uuid4())), timeout=1800)
    n = fetch_file(host, outs, "5", d / "mesh.glb")
    print(f"backdrop mesh: {(d / 'mesh.glb').as_posix()} ({n // 2 ** 20} MB, {time.time() - t0:.0f}s)", flush=True)
    meta.write_text(json.dumps({**old, "version": VERSION}), encoding="utf-8")


def prop_slug(text):
    import re
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:24] or "object"


def sam_mask(host, img, text, tmp):
    """SAM3: where <text> is in the picture (a bool array), or None."""
    import numpy as np
    from PIL import Image
    wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": upload(host, str(img))}},
        "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": SAM_MODEL}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 1], "text": text}},
        "4": {"class_type": "SAM3_Detect", "inputs": {"model": ["2", 0], "image": ["1", 0], "conditioning": ["3", 0],
                                                      "threshold": 0.4, "refine_iterations": 2,
                                                      "individual_masks": False}},
        "5": {"class_type": "MaskToImage", "inputs": {"mask": ["4", 0]}},
        "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": "ai-mv/prop_mask"}},
    }
    fetch_file(host, wait(host, submit(host, wf, str(uuid.uuid4())), timeout=900), "6", tmp)
    m = np.asarray(Image.open(tmp).convert("L")) > 127
    Path(tmp).unlink()
    return m if m.sum() >= 200 else None


def make_sky(host, d, img):
    """<d>/sky.png: where the sky is (SAM3), grown 2 pixels so no pale fringe stays along roofs and trees; all black
    when there is none (a canyon, a forest)."""
    import numpy as np
    from PIL import Image
    from scipy import ndimage
    m = sam_mask(host, img, "sky", d / "sky_raw.png")
    if m is None:
        with Image.open(img) as im:
            m = np.zeros((im.size[1], im.size[0]), bool)
    else:
        m = ndimage.binary_dilation(m, iterations=2)
    Image.fromarray((m * 255).astype(np.uint8)).save(d / "sky.png")
    print(f"backdrop sky: {100 * m.mean():.0f}% of the picture", flush=True)


def match_tone(src, ed, region, grow):
    """The repainted area can come out a little lighter / darker than the wall round it. Per piece, shift it by
    the difference between a band just outside its edge (the original) and a band just inside (the repaint)."""
    import numpy as np
    from scipy import ndimage
    m = region > 0.5
    out = ed.copy()
    lab, n = ndimage.label(m)
    for k in range(1, n + 1):
        piece = lab == k
        outer = ndimage.binary_dilation(piece, iterations=grow) & ~m
        inner = piece & ~ndimage.binary_erosion(piece, iterations=grow)
        if outer.sum() < 50 or inner.sum() < 50:
            continue
        shift = src[outer].mean(axis=0) - ed[inner].mean(axis=0)
        out[piece] = np.clip(ed[piece] + shift, 0, 255)
    return out


def make_prop(host, d, img, text, seed=7):
    """A moving object: <d>/props/<slug>/ with mask.png (SAM3: where the object is in the picture), image.png (the
    picture without it, its reflection and what holds it: inpainted in the masked area only, tone-matched),
    image_hi.jpg + mesh.glb of that empty room. Blender shows that room and the object cut from the full mesh, so the
    object can move with the wall behind it."""
    import numpy as np
    from PIL import Image, ImageFilter
    pd = d / "props" / prop_slug(text)
    pd.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if not (pd / "mask.png").exists():
        m = sam_mask(host, img, text, pd / "mask_raw.png")
        if m is None:
            raise SystemExit(f"SAM3 found no '{text}' in the picture")
        from scipy import ndimage
        lab, n = ndimage.label(m)   # the biggest piece only
        if n > 1:
            m = lab == (1 + int(np.argmax(ndimage.sum(m, lab, range(1, n + 1)))))
        Image.fromarray((m * 255).astype(np.uint8)).save(pd / "mask.png")
        ys, xs = np.nonzero(m)
        print(f"prop '{text}': mask {int(m.sum())} px, x {xs.min()}-{xs.max()}, y {ys.min()}-{ys.max()} "
              f"({time.time() - t0:.0f}s)", flush=True)
        # its reflection on a glossy floor: below it and about as wide (else none)
        r = sam_mask(host, img, f"reflection of the {text} on the floor", pd / "mask_raw.png")
        if r is not None:
            ry, rx = np.nonzero(r)
            over = min(xs.max(), rx.max()) - max(xs.min(), rx.min())
            if ry.min() > ys.min() + 0.5 * (ys.max() - ys.min()) and over > 0.5 * (xs.max() - xs.min()):
                Image.fromarray((r * 255).astype(np.uint8)).save(pd / "reflection.png")
                print(f"prop '{text}': its reflection, {int(r.sum())} px", flush=True)
    if not (pd / "support.done").exists():
        # what holds it (a post under a bell, a chain above a lamp): not part of what moves, so it is painted
        # out of the room too; only pieces that touch the object's top or bottom, within its width
        m = np.asarray(Image.open(pd / "mask.png").convert("L")) > 127
        ys, xs = np.nonzero(m)
        hgt = ys.max() - ys.min()
        r = sam_mask(host, img, f"pole, stand or chain holding the {text}", pd / "mask_raw.png")
        if r is not None:
            from scipy import ndimage
            lab, n = ndimage.label(r & ~m)
            keep = np.zeros_like(r)
            for k in range(1, n + 1):
                py, px = np.nonzero(lab == k)
                near = (abs(int(py.min()) - int(ys.max())) < 0.15 * hgt or abs(int(py.max()) - int(ys.min())) < 0.15 * hgt)
                inside = px.min() >= xs.min() - 0.2 * (xs.max() - xs.min()) and px.max() <= xs.max() + 0.2 * (xs.max() - xs.min())
                if near and inside and len(py) < 0.6 * m.sum():
                    keep |= lab == k
            if keep.any():
                Image.fromarray((keep * 255).astype(np.uint8)).save(pd / "support.png")
                print(f"prop '{text}': what holds it, {int(keep.sum())} px", flush=True)
        (pd / "support.done").write_text("", encoding="utf-8")
    if not (pd / "image.png").exists():
        src = Image.open(img).convert("RGB")
        W, H = src.size
        m = np.asarray(Image.open(pd / "mask.png").convert("L")) > 127
        for extra in ("reflection.png", "support.png"):
            if (pd / extra).exists():
                m |= np.asarray(Image.open(pd / extra).convert("L")) > 127
        grow = max(8, int(0.015 * W))
        # repaint a rectangle round each piece, not its outline: given the outline, the model paints wall panels
        # in that shape (a ghost of the object) and puts a post back under it
        from scipy import ndimage
        box = np.zeros_like(m)
        lab, n = ndimage.label(ndimage.binary_dilation(m, iterations=grow))
        for sl in ndimage.find_objects(lab):
            box[max(0, sl[0].start - grow):sl[0].stop + grow, max(0, sl[1].start - grow):sl[1].stop + grow] = True
        region = Image.fromarray((box * 255).astype(np.uint8))
        region.save(pd / "fill_mask.png")
        # inpainting: the picture's own latent with only the region re-noised (everything else stays in place;
        # an edit model re-frames and re-sharpens the whole picture, so it could not be pasted back)
        b = DEFAULTS["t2i"]
        wf = json.loads((ROOT / b["file"]).read_text(encoding="utf-8"))
        wf = fill(wf, b, {"prompt": f"An empty hall: nothing hangs or stands in the middle. The plain back wall and "
                                    f"the floor continue seamlessly with the same panels, tiles and materials as "
                                    f"around them. Evenly lit, realistic architectural photograph.",
                          "seed": seed, "width": W, "height": H, "output": "ai-mv/prop_plate"})
        wf["970"] = {"class_type": "LoadImage", "inputs": {"image": upload(host, str(img))}}
        wf["971"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["970", 0], "vae": ["454", 0]}}
        wf["973"] = {"class_type": "LoadImageMask", "inputs": {"image": upload(host, str(pd / "fill_mask.png")),
                                                               "channel": "red"}}
        wf["972"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["971", 0], "mask": ["973", 0]}}
        wf["458"]["inputs"]["latent_image"] = ["972", 0]
        wf["458"]["inputs"]["denoise"] = 1.0
        saved = download_outputs(host, wait(host, submit(host, wf, str(uuid.uuid4())), timeout=900), pd, "plate_raw")
        if not saved:
            raise SystemExit("ComfyUI returned no picture without the object")
        ed = Image.open(saved[0]).convert("RGB").resize((W, H), Image.LANCZOS)
        Path(saved[0]).unlink()
        alpha = np.asarray(region.filter(ImageFilter.GaussianBlur(grow / 3))).astype(np.float32)[..., None] / 255
        ed = match_tone(np.asarray(src).astype(np.float32), np.asarray(ed).astype(np.float32),
                        np.asarray(region).astype(np.float32) / 255, grow)
        out = (np.asarray(src) * (1 - alpha) + ed * alpha).clip(0, 255).astype(np.uint8)
        Image.fromarray(out).save(pd / "image.png")
        print(f"prop '{text}': the room without it ({time.time() - t0:.0f}s)", flush=True)
    texture_and_mesh(host, pd, pd / "image.png")
    meta = json.loads((pd / "meta.json").read_text(encoding="utf-8"))
    (pd / "meta.json").write_text(json.dumps({**meta, "text": text}), encoding="utf-8")


if __name__ == "__main__":
    main()
