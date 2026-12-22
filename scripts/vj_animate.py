"""Animate a VJ image-layer picture with the project's i2v workflow (LTX by default) through ComfyUI.

Usage (in a project directory, ComfyUI running):
    python scripts/vj_animate.py --image shots/vj_images/<key>.png --prompt "the dragon breathes fire..." \
        --out shots/vj_videos/<key>_<k> [--seconds 10] [--seed 11] [--width 1280 --height 720]

Writes <out>/clip.mp4 and its frames <out>/0001.jpg... (Blender loads one frame per rendered frame, so the
render stays stateless and resumable) and <out>/meta.json {frames, fps, size}. The picture is on pure black, so
the motion prompt keeps the background black and the camera still; the loop is made in Blender (crossfade).
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import fill, load_role  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = ("Static locked-off camera, the framing never changes. The background stays pure black. "
          "Continuous, steady motion from the first frame to the last.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", required=True)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--host", default="127.0.0.1:8188")
    args = ap.parse_args()

    wf, b = load_role("i2v", root="." if Path("workflows").is_dir() else ROOT)
    wf = fill(wf, b, {"image": upload(args.host, args.image), "prompt": f"{args.prompt.rstrip('. ')}. {SUFFIX}",
                      "seconds": args.seconds, "seed": args.seed, "width": args.width, "height": args.height,
                      "output": "ai-mv/vj_anim"})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.jpg"):
        f.unlink()
    t0 = time.time()
    saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, str(uuid.uuid4())), timeout=3600),
                             out, "raw")
    vids = [f for f in saved if f.suffix.lower() in (".mp4", ".webm", ".mov")]
    if not vids:
        raise SystemExit("ComfyUI returned no video")
    clip = out / "clip.mp4"
    shutil.move(str(vids[0]), clip)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-q:v", "2", str(out / "%04d.jpg")], check=True)
    frames = sorted(out.glob("*.jpg"))
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,r_frame_rate", "-of", "json", str(clip)],
                           capture_output=True, text=True, check=True)
    st = json.loads(probe.stdout)["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    (out / "meta.json").write_text(json.dumps({"frames": len(frames), "fps": float(num) / float(den),
                                               "size": [st["width"], st["height"]], "prompt": args.prompt,
                                               "seed": args.seed, "image": args.image}, indent=1), encoding="utf-8")
    print(f"vj animate: {out.as_posix()} ({len(frames)} frames, {time.time() - t0:.0f}s, seed {args.seed})")


if __name__ == "__main__":
    main()
