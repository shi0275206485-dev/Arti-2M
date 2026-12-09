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
MOGE_MODEL = "moge_2_vitl_normal_fp16.safetensors"
UPSCALE_MODEL = "RealESRGAN_x4plus.safetensors"
VERSION = 2   # keep in step with webagent/vj.py BACKDROP_VERSION


def moge_wf(image_name):
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "LoadMoGeModel", "inputs": {"model_name": MOGE_MODEL}},
        "3": {"class_type": "MoGeInference", "inputs": {"moge_model": ["2", 0], "image": ["1", 0],
                                                         "resolution_level": 9, "fov_x_degrees": 0.0,
                                                         "batch_size": 1, "force_projection": True,
                                                         "apply_mask": False, "refine_steps": 3}},
        "4": {"class_type": "MoGePointMapToMesh", "inputs": {"moge_geometry": ["3", 0], "batch_index": 0,
                                                              "decimation": 1, "discontinuity_threshold": 0.04,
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
        wf = fill(wf, b, {"prompt": f"{args.prompt.rstrip('. ')}. {SUFFIX}{extra}.", "seed": args.seed,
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

    meta = d / "meta.json"
    try:
        version = json.loads(meta.read_text(encoding="utf-8")).get("version", 1)
    except (OSError, ValueError):
        version = 1
    name = upload(args.host, str(img))
    hi = d / "image_hi.jpg"
    if not hi.exists():
        t1 = time.time()
        saved = download_outputs(args.host, wait(args.host, submit(args.host, upscale_wf(name), str(uuid.uuid4())),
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
    outs = wait(args.host, submit(args.host, moge_wf(name), str(uuid.uuid4())), timeout=1800)
    files = [f for v in (outs.get("5") or {}).values() if isinstance(v, list)
             for f in v if isinstance(f, dict) and f.get("filename")]
    if not files:
        raise SystemExit(f"ComfyUI returned no mesh: {json.dumps(outs.get('5'))[:300]}")
    f = files[0]
    r = requests.get(f"http://{args.host}/view", params={"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                         "type": f.get("type", "output")}, timeout=300)
    r.raise_for_status()
    (d / "mesh.glb").write_bytes(r.content)
    print(f"backdrop mesh: {(d / 'mesh.glb').as_posix()} ({len(r.content) // 2 ** 20} MB, {time.time() - t0:.0f}s)")
    meta.write_text(json.dumps({"version": VERSION}), encoding="utf-8")


if __name__ == "__main__":
    main()
