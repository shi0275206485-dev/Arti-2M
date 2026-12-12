"""AI-upscale a video clip frame by frame with RealESRGAN x4 (spandrel), then resize to the target size.

Runs with ComfyUI's Python (torch + spandrel are there; `python scripts/upscale_video.py` re-launches itself with it).
Frames stream ffmpeg -> GPU -> ffmpeg, so memory stays flat. ComfyUI must not be holding the GPU.

  python scripts/upscale_video.py in.mp4 out.mp4 --size 2560x1440 [--model E:/models/upscale_models/RealESRGAN_x4plus.safetensors]
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

COMFY_PY = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
MODEL = r"E:\models\upscale_models\RealESRGAN_x4plus.safetensors"


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout.strip().split(",")
    num, den = out[2].split("/")
    return int(out[0]), int(out[1]), out[2], int(num) / int(den)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--size", default="2560x1440")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--crf", default="16")
    ap.add_argument("--half", action="store_true", help="run the x4 model on a half-size input (about 4x faster)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N frames (speed tests)")
    args = ap.parse_args()

    try:
        import spandrel  # noqa: F401
        import torch
    except ImportError:
        if COMFY_PY.exists() and Path(sys.executable).resolve() != COMFY_PY.resolve():
            sys.exit(subprocess.call([str(COMFY_PY), __file__, *sys.argv[1:]]))
        raise
    import torch.nn.functional as F
    from spandrel import ModelLoader

    tw, th = (int(v) for v in args.size.lower().split("x"))
    w, h, rate, _ = probe(args.src)
    torch.backends.cudnn.benchmark = True
    model = ModelLoader().load_from_file(args.model).model.cuda().eval().half().to(memory_format=torch.channels_last)

    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", args.src, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{tw}x{th}",
                            "-r", rate, "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", args.crf,
                            "-pix_fmt", "yuv420p", args.dst], stdin=subprocess.PIPE)
    n, size = 0, w * h * 3
    t0 = time.time()
    with torch.inference_mode():
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            x = torch.frombuffer(bytearray(buf), dtype=torch.uint8).cuda().view(h, w, 3)
            x = (x.permute(2, 0, 1).unsqueeze(0).half() / 255.0).contiguous(memory_format=torch.channels_last)
            if args.half:
                x = F.interpolate(x, scale_factor=0.5, mode="bicubic", antialias=True, align_corners=False)
            y = model(x)
            y = F.interpolate(y.float(), size=(th, tw), mode="bicubic", antialias=True, align_corners=False)
            y = (y.clamp(0, 1) * 255).round().byte()[0].permute(1, 2, 0).contiguous().cpu().numpy()
            enc.stdin.write(y.tobytes())
            n += 1
            if args.limit and n >= args.limit:
                break
    enc.stdin.close()
    enc.wait()
    dec.kill()   # --limit leaves the decoder blocked on a full pipe
    dec.wait()
    dt = time.time() - t0
    print(f"upscaled {n} frames {w}x{h} -> {tw}x{th} in {dt:.1f}s ({dt / max(n, 1):.2f}s/frame)")
    if enc.returncode:
        sys.exit(enc.returncode)


if __name__ == "__main__":
    main()
