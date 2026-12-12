"""Pseudo-3D lead picture for the VJ "pulse portrait" (like an audio-reactive Wallpaper Engine scene): one vivid,
glowing picture of the lead on pure black, turned into a depth mesh so a small camera move shows real parallax.

Usage (in a project directory, ComfyUI running):
    python scripts/vj_portrait.py --prompt "..." --dir shots/vj_portraits/<key> [--seed 7] [--width 1664 --height 928]
    python scripts/vj_portrait.py --prompt "..." --dir ... --ref shots/refs/NOVA.png   # the lead from a reference

--ref: a character's reference picture (the cast library / a member): Qwen edit restyles it into the glowing look on
black, so the lead keeps its face / shape. Without it the picture is text-to-image.

Writes <dir>/image.png, <dir>/image_hi.jpg (4x RealESRGAN, the texture), <dir>/mesh.glb (MoGe-2 depth mesh) and
<dir>/meta.json, like scripts/vj_backdrop.py (same layout, so the same loader works). Blender keys out the black
(the background is never drawn), so the picture must be on pure black.
"""
import argparse
import json
import shutil
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from vj_backdrop import texture_and_mesh  # noqa: E402
from wf_bindings import fill, load_role  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = ("the subject alone in the centre of the frame, filling about two thirds of the picture height, vivid saturated "
          "neon colours, glowing edges and rim light, luminous details made of light, high contrast, crisp, on a pure "
          "flat black background, nothing else in the picture, no floor, no shadow on the ground, no frame, no text, "
          "no letters, no watermark")
EDIT_SUFFIX = ("Keep the same character, face, hairstyle, outfit and pose. Restyle it as a glowing neon illustration: "
               "vivid saturated colours, luminous rim light and glowing edges. Replace the whole background with pure "
               "flat black, nothing else in the picture, no text.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--ref", help="the lead's reference picture: restyle it (Qwen edit) instead of text-to-image")
    ap.add_argument("--width", type=int, default=1664)
    ap.add_argument("--height", type=int, default=928)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--host", default="127.0.0.1:8188")
    args = ap.parse_args()

    d = Path(args.dir)
    d.mkdir(parents=True, exist_ok=True)
    img = d / "image.png"
    t0 = time.time()
    root = "." if Path("workflows").is_dir() else ROOT
    if not img.exists():
        if args.ref:
            wf, b = load_role("edit1", root=root)
            vals = {"prompt": f"{args.prompt.rstrip('. ')}. {EDIT_SUFFIX}", "seed": args.seed,
                    "width": args.width, "height": args.height, "image1": upload(args.host, args.ref),
                    "use_size": True, "output": "ai-mv/portrait"}
        else:
            wf, b = load_role("t2i", root=root)
            vals = {"prompt": f"{args.prompt.rstrip('. ')}, {SUFFIX}.", "seed": args.seed,
                    "width": args.width, "height": args.height, "output": "ai-mv/portrait"}
        wf = fill(wf, b, vals)
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, str(uuid.uuid4()))), d, "image_raw")
        if not saved:
            raise SystemExit("ComfyUI returned no image")
        shutil.move(str(saved[0]), img)
        (d / "prompt.txt").write_text(args.prompt, encoding="utf-8")
        print(f"portrait image: {img.as_posix()} ({time.time() - t0:.0f}s)", flush=True)
    texture_and_mesh(args.host, d, img, t0)
    meta = d / "meta.json"
    m = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    meta.write_text(json.dumps({**m, "kind": "portrait", "prompt": args.prompt, "ref": args.ref or None}),
                    encoding="utf-8")


if __name__ == "__main__":
    main()
