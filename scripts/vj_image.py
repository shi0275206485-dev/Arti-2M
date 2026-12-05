"""Base picture for a VJ image layer, with the project's t2i workflow (Qwen Image by default) through ComfyUI.

Usage (in a project directory, ComfyUI running):
    python scripts/vj_image.py --prompt "..." --out shots/vj_images/<key>.png [--width 1344 --height 768] [--seed 7]

The picture is shown as a mosaic of glowing tiles in Blender, so the prompt asks for a luminous subject on pure
black (black tiles are dropped).
"""
import argparse
import shutil
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, wait  # noqa: E402
from wf_bindings import fill, load_role  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = ("glowing and luminous, vivid saturated colours, high contrast, centered subject filling most of the frame, "
          "isolated on a pure black background, clean image with no text, no letters, no logo, no watermark, "
          "no border")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--host", default="127.0.0.1:8188")
    args = ap.parse_args()

    wf, b = load_role("t2i", root="." if Path("workflows").is_dir() else ROOT)
    wf = fill(wf, b, {"prompt": f"{args.prompt.rstrip('. ')}. {SUFFIX}.", "seed": args.seed, "width": args.width,
                      "height": args.height, "output": "ai-mv/vj"})
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, str(uuid.uuid4()))), out.parent,
                             f"{out.stem}_raw")
    if not saved:
        raise SystemExit("ComfyUI returned no image")
    shutil.move(str(saved[0]), out)
    print(f"vj image: {out.as_posix()} ({time.time() - t0:.0f}s, seed {args.seed})")


if __name__ == "__main__":
    main()
