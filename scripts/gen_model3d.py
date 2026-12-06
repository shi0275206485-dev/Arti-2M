"""3D models from a description: candidate pictures (Qwen Image t2i) -> textured GLB (TRELLIS 2 image-to-3D).

Usage (ComfyUI running):
    python scripts/gen_model3d.py images --prompt "a chrome cyborg skull" --out-dir cands [--n 4] [--seed-base 10]
    python scripts/gen_model3d.py mesh --image cands/cand1.png --out model.glb

images writes cand0.png .. cand<n-1>.png (1024x1024, one object, whole and centred on black, so TRELLIS sees all
of it). mesh runs workflows/trellis2_i23d_api.json (the ComfyUI template 3d_pixal3d_trellis2_image_to_model, switch
316 = TRELLIS.2; LoadImage 122; SaveGLB 400): about 8-11 minutes on a 16 GB card, a GLB of ~70 MB with a 4k
texture atlas. Models: python scripts/fetch_models.py 3d_pixal3d_trellis2_image_to_model (~14 GB).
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
from wf_bindings import fill, load_role  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MESH_WF = ROOT / "workflows" / "trellis2_i23d_api.json"
SUFFIX = ("a single object, the whole object fully visible and centred with some empty space around it, front "
          "view, isolated on a plain pure black background, soft even studio lighting from the front, sharp fine "
          "detail, clean surfaces, highly detailed 3D model render, no text, no letters, no logo, no watermark, no "
          "border, no ground, no shadow, no other objects")


def images(args):
    wf0, b = load_role("t2i", root=ROOT)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for k in range(args.n):
        t0 = time.time()
        wf = fill(json.loads(json.dumps(wf0)), b, {
            "prompt": f"{args.prompt.rstrip('. ')}. {SUFFIX}.", "seed": args.seed_base + k, "width": 1024,
            "height": 1024, "output": "ai-mv/model3d"})
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, str(uuid.uuid4()))), out,
                                 f"cand{k}_raw")
        if not saved:
            raise SystemExit("ComfyUI returned no image")
        shutil.move(str(saved[0]), out / f"cand{k}.png")
        print(f"candidate {k + 1}/{args.n}: {time.time() - t0:.0f}s", flush=True)


def mesh(args):
    wf = json.loads(MESH_WF.read_text(encoding="utf-8"))
    wf["122"]["inputs"]["image"] = upload(args.host, args.image)
    wf["316"]["inputs"]["value"] = True   # TRELLIS.2 (False = Pixal3D, untextured)
    t0 = time.time()
    print("image to 3D with TRELLIS 2 (about 8-11 minutes)...", flush=True)
    outs = wait(args.host, submit(args.host, wf, str(uuid.uuid4())), timeout=5400)
    files = [f for v in (outs.get("400") or {}).values() if isinstance(v, list)
             for f in v if isinstance(f, dict) and f.get("filename")]
    if not files:
        raise SystemExit(f"ComfyUI returned no model: {json.dumps(outs.get('400'))[:300]}")
    f = files[0]
    r = requests.get(f"http://{args.host}/view", params={"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                         "type": f.get("type", "output")}, timeout=300)
    r.raise_for_status()
    Path(args.out).write_bytes(r.content)
    print(f"model: {args.out} ({len(r.content) // 2 ** 20} MB, {time.time() - t0:.0f}s)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1:8188")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("images")
    a.add_argument("--prompt", required=True)
    a.add_argument("--out-dir", required=True)
    a.add_argument("--n", type=int, default=4)
    a.add_argument("--seed-base", type=int, default=10)
    m = sub.add_parser("mesh")
    m.add_argument("--image", required=True)
    m.add_argument("--out", required=True)
    for p in (a, m):
        p.add_argument("--host", default=argparse.SUPPRESS)
    args = ap.parse_args()
    (images if args.cmd == "images" else mesh)(args)


if __name__ == "__main__":
    main()
