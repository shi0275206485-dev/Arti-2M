"""Split screen: the picture splits into 2x2 / 3x3 copies on the beat and merges back into one.

Spec (song timeline) {"keys": [[t, k], ...], "dur": s}: from time t the screen is a k x k grid; the change from the
previous grid takes `dur` seconds (eased): every tile of the larger grid moves between its own cell and the cell of
the smaller grid that holds its centre, so 1 -> 4 looks like the picture splitting apart and 4 -> 1 like the copies
flying back together.

    python scripts/split_fx.py in.mp4 out.mp4 --spec analysis/split.json [--t0 0] [--vf subtitles=...]

Frames go through numpy (decode -> tiles -> encode); the audio is copied. assemble.py --split calls apply().
"""
import argparse
import bisect
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image


def probe(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate", "-of", "json", str(src)],
                       capture_output=True, text=True, check=True)
    s = json.loads(r.stdout)["streams"][0]
    n, d = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(n) / float(d)


def cells(k, W, H):
    return [(j * W / k, i * H / k, W / k, H / k) for i in range(k) for j in range(k)]


def partner(cell, k, W, H):
    """The cell of the k x k grid that holds this cell's centre."""
    x, y, w, h = cell
    j = min(k - 1, int((x + w / 2) / (W / k)))
    i = min(k - 1, int((y + h / 2) / (H / k)))
    return (j * W / k, i * H / k, W / k, H / k)


def layout(k1, k2, p, W, H):
    """Tile rects (x, y, w, h) at progress p (0..1, eased) of the change k1 -> k2."""
    big, small = max(k1, k2), min(k1, k2)
    rects = []
    for c in cells(big, W, H):
        o = partner(c, small, W, H)
        a, b = (o, c) if k2 > k1 else (c, o)
        rects.append(tuple(a[n] + (b[n] - a[n]) * p for n in range(4)))
    return rects


def gap_px(k, H):
    return 0 if k <= 1 else max(2, round(H * 0.004))


def compose(frame, rects, gap):
    H, W = frame.shape[:2]
    out = np.zeros_like(frame)
    img, cache = Image.fromarray(frame), {}
    for x, y, w, h in rects:
        g = gap / 2
        x0, y0 = round(x + g), round(y + g)
        tw, th = round(x + w - g) - x0, round(y + h - g) - y0
        if tw < 2 or th < 2:
            continue
        if (tw, th) not in cache:
            cache[(tw, th)] = frame if (tw, th) == (W, H) else \
                np.asarray(img.resize((tw, th), Image.BILINEAR, reducing_gap=2.0))
        t = cache[(tw, th)]
        sx, sy = max(0, -x0), max(0, -y0)
        ex, ey = min(tw, W - x0), min(th, H - y0)
        if ex > sx and ey > sy:
            out[y0 + sy:y0 + ey, x0 + sx:x0 + ex] = t[sy:ey, sx:ex]
    return out


def state(keys, times, tt, dur):
    """(k1, k2, eased progress) at song time tt."""
    i = bisect.bisect_right(times, tt) - 1
    if i < 0:
        return 1, 1, 1.0
    k2 = keys[i][1]
    k1 = keys[i - 1][1] if i > 0 else 1
    p = min(1.0, max(0.0, (tt - keys[i][0]) / dur)) if dur > 0 else 1.0
    return k1, k2, 1 - (1 - p) ** 3


def apply(src, dst, spec, t0=0.0, vf=None, slant=None):
    """Split screen (spec) and/or slanted panel transitions (slant, scripts/slant_fx.py, applied first) in one
    decode / encode pass; either spec may be None."""
    sp = (json.loads(Path(spec).read_text(encoding="utf-8")) if not isinstance(spec, dict) else spec) if spec else {}
    keys = sorted([float(t), max(1, min(4, int(k)))] for t, k in sp.get("keys", []))
    times, dur = [k[0] for k in keys], float(sp.get("dur", 0.22))
    W, H, fps = probe(src)
    size = W * H * 3
    sl = None
    if slant:
        import slant_fx
        sl = slant_fx.Slant(slant, W, H, fps, t0)
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(src), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                            "-r", f"{fps:.6f}", "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?",
                            "-vf", ",".join(([vf] if vf else []) + ["format=yuv420p"]),
                            "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-c:a", "copy", str(dst)],
                           stdin=subprocess.PIPE)
    def frames():
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                return
            yield np.frombuffer(buf, np.uint8).reshape(H, W, 3)

    n = split = 0
    try:
        for fr in (sl.run(frames()) if sl else frames()):
            k1, k2, p = state(keys, times, t0 + n / fps, dur) if keys else (1, 1, 1.0)
            if k2 == 1 and (p >= 1 or k1 == 1):
                enc.stdin.write(np.ascontiguousarray(fr).tobytes())
            else:
                split += 1
                gap = gap_px(k1, H) + (gap_px(k2, H) - gap_px(k1, H)) * p
                enc.stdin.write(compose(fr, layout(k1, k2, p, W, H), gap).tobytes())
            n += 1
    finally:
        enc.stdin.close()
        dec.stdout.close()
        dec.wait()
        rc = enc.wait()
    if rc != 0:
        raise SystemExit(f"split screen: the encoder failed ({rc})")
    if keys:
        print(f"split screen: {split}/{n} frames split, {len(keys)} changes")
    if sl:
        print(f"slanted panels: {len(sl.cuts)} cuts, {sl.count} frames")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--t0", type=float, default=0.0, help="song time of the video's first frame")
    ap.add_argument("--vf", help="filters after the split (e.g. burned-in captions)")
    a = ap.parse_args()
    apply(a.src, a.dst, a.spec, a.t0, a.vf)


if __name__ == "__main__":
    main()
