"""Song covers in high resolution: AI-upscale existing cover art, and save covers under the size limit.

  python scripts/cover_hd.py songs/<id> [songs/<id2> ...] [--size 2048]     (ComfyUI must not hold the GPU)

For each song whose cover.png is smaller than 1440: RealESRGAN x4 (spandrel, with ComfyUI's Python like
upscale_video.py), then down to --size -> covers/<name>_<size>.png (the old file is kept), copied to cover.png,
plus cover_thumb.jpg for the library cards; song.json points at the new file (its
modification time is kept: the library is sorted by it).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SIZE = 2048
MIN_SIZE = 1440
MAX_BYTES = 9_500_000   # stay clearly under 10 MB
THUMB = 512


def save_cover(im, path, max_bytes=MAX_BYTES):
    """PNG under max_bytes: a very detailed picture is stepped down in size, never below MIN_SIZE
    (1440x1440 RGB is 6.2 MB even uncompressed, so that always fits)."""
    from PIL import Image
    im = im.convert("RGB")
    for side in (im.width, 1920, 1792, 1664, 1536, MIN_SIZE):
        if side > im.width:
            continue
        out = im if side == im.width else im.resize((side, side), Image.LANCZOS)
        out.save(path, optimize=True)
        if Path(path).stat().st_size <= max_bytes:
            break
    return out


def install(song, src, im):
    """covers/<file> -> the song's cover.png + cover_thumb.jpg."""
    from PIL import Image
    shutil.copyfile(src, song / "cover.png")
    im.convert("RGB").resize((THUMB, THUMB), Image.LANCZOS).save(song / "cover_thumb.jpg", quality=88)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("songs", nargs="+")
    ap.add_argument("--size", type=int, default=SIZE)
    args = ap.parse_args()
    from upscale_video import COMFY_PY, MODEL
    try:
        import spandrel  # noqa: F401
        import torch
    except ImportError:
        if COMFY_PY.exists() and Path(sys.executable).resolve() != COMFY_PY.resolve():
            sys.exit(subprocess.call([str(COMFY_PY), __file__, *sys.argv[1:]]))
        raise
    import numpy as np
    import torch.nn.functional as F
    from PIL import Image
    from spandrel import ModelLoader

    model = None
    for song in map(Path, args.songs):
        cur = song / "cover.png"
        if not cur.exists():
            continue
        with Image.open(cur) as f:
            im = f.convert("RGB")
        if im.width >= MIN_SIZE:
            print(f"{song.name}: already {im.width}x{im.height}")
            continue
        if model is None:
            model = ModelLoader().load_from_file(MODEL).model.cuda().eval().half()
        t0 = time.time()
        with torch.inference_mode():
            x = torch.from_numpy(np.array(im)).cuda().permute(2, 0, 1)[None].half() / 255
            y = F.interpolate(model(x).float(), size=(args.size, args.size), mode="bicubic", antialias=True,
                              align_corners=False)
            # the upscaler lifts blacks and shifts colours a little: put the original's broad tones back
            low = lambda v: F.interpolate(v, size=(32, 32), mode="area")
            y = y + F.interpolate(low(x.float()) - low(y), size=y.shape[-2:], mode="bicubic", align_corners=False)
            hd = Image.fromarray((y.clamp(0, 1) * 255).round().byte()[0].permute(1, 2, 0).cpu().numpy())
        doc = song / "song.json"
        st = json.loads(doc.read_text(encoding="utf-8")) if doc.exists() else {}
        old = (st.get("cover") or {}).get("file")
        (song / "covers").mkdir(exist_ok=True)
        if not old or not (song / old).exists():   # keep the original even when the history file is gone
            old = f"covers/cover_{time.strftime('%Y%m%d_%H%M%S')}.png"
            shutil.copyfile(cur, song / old)
        out = song / "covers" / f"{Path(old).stem}_{args.size}.png"
        hd = save_cover(hd, out)
        install(song, out, hd)
        if st:
            st = json.loads(doc.read_text(encoding="utf-8"))
            st["cover"] = {**(st.get("cover") or {}), "file": out.relative_to(song).as_posix(), "t": time.time()}
            mtime = doc.stat().st_mtime
            tmp = doc.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, doc)
            os.utime(doc, (mtime, mtime))
        print(f"{song.name}: {im.width} -> {hd.width}x{hd.height}, {out.stat().st_size / 1e6:.1f} MB "
              f"({time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
