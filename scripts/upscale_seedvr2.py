"""AI-upscale a video clip with SeedVR2 3B (int8) through ComfyUI, then fit it to the target size.

Much sharper than RealESRGAN (hair, eyes, skin, foliage get real detail) but ~8x slower:
a 4.3 s 1280x704 clip -> 2560x1408 takes ~6.5 min on the RTX 5080 laptop (almost all of it
in the tiled video VAE, the one-step sampler is ~1 s per chunk). ComfyUI must be running.

  python scripts/upscale_seedvr2.py in.mp4 out.mp4 --size 2560x1440 [--color lab] [--host 127.0.0.1:8188]
"""
import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402

WORKFLOW = Path(__file__).resolve().parent.parent / "workflows" / "seedvr2_3b_upscale_api.json"


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout.strip().split(",")
    return int(out[0]), int(out[1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--size", default="2560x1440")
    ap.add_argument("--color", default="lab", choices=["none", "lab", "wavelet", "adain"],
                    help="match colours to the original (SeedVR2 alone comes out warmer / more contrasty)")
    ap.add_argument("--chunk", type=int, default=21, help="pixel frames per temporal chunk (4n+1)")
    ap.add_argument("--crf", default="16")
    ap.add_argument("--host", default="127.0.0.1:8188")
    args = ap.parse_args()

    tw, th = (int(v) for v in args.size.lower().split("x"))
    w, h = probe(args.src)
    mult = math.ceil(max(tw / w, th / h) * 100) / 100   # cover the target, the fit below crops the rest
    if mult - math.floor(mult) <= 0.05 and mult >= 2:
        # 1280x704 -> 2560x1440 wants x2.05, which costs ~20% more time (480 s vs 394 s) than x2;
        # the last few percent are a plain lanczos stretch in the fit below
        mult = float(math.floor(mult))
    wf = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    wf["73"]["inputs"]["file"] = upload(args.host, args.src)
    wf["57"]["inputs"]["resize_type.multiplier"] = mult
    wf["59"]["inputs"]["color_correction_method"] = args.color
    wf["99"]["inputs"]["chunking_mode.frames_per_chunk"] = args.chunk
    wf["76"]["inputs"]["filename_prefix"] = f"video/seedvr2_{Path(args.src).stem}"

    t0 = time.time()
    outputs = wait(args.host, submit(args.host, wf, str(uuid.uuid4())), poll=3.0, timeout=7200)
    with tempfile.TemporaryDirectory() as tmp:
        saved = download_outputs(args.host, outputs, Path(tmp), "sv2")
        if not saved:
            raise RuntimeError("SeedVR2 produced no video")
        Path(args.dst).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(saved[0]), "-an", "-vf",
                        f"scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,crop={tw}:{th}",
                        "-c:v", "libx264", "-preset", "medium", "-crf", args.crf, "-pix_fmt", "yuv420p",
                        args.dst], check=True)
    print(f"SeedVR2 x{mult}: {w}x{h} -> {tw}x{th} in {time.time() - t0:.0f}s ({args.color} colour match)")


if __name__ == "__main__":
    main()
