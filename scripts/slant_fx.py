"""Slanted panel transition: at a cut the next shot comes in through 2-3 tilted strips that widen and slide into
place over the previous one (black slanted borders, a bright edge, the strips briefly offset like sliced glass).

Spec (song timeline) {"cuts": [t, ...], "dur": s, "pre": 0..1}: each cut's transition runs from t - pre*dur to
t + (1 - pre)*dur, so the main reveal lands on the beat. Before the cut the strips show the new shot's first frame
(held) over the old shot still playing; after it the new shot plays and the area outside the strips holds the old
shot's last frame. The cut itself (the timeline) does not move.

    python scripts/slant_fx.py in.mp4 out.mp4 --spec analysis/slant.json [--t0 0]

Runs on the finished cut with split_fx (one decode / encode for both): split_fx.apply(..., slant=spec).
"""
import argparse
import json
from collections import deque
from pathlib import Path

import numpy as np


def _hash(x):
    x = (int(x * 1000) * 2654435761) & 0xFFFFFFFF
    return ((x ^ (x >> 15)) * 2246822519 & 0xFFFFFFFF) / 0xFFFFFFFF


def ease(u):
    u = min(1.0, max(0.0, u))
    return 1 - (1 - u) ** 3


class Slant:
    """Per-frame processor with a short look-ahead (the new shot's first frame is needed before the cut)."""

    def __init__(self, spec, W, H, fps, t0=0.0):
        sp = json.loads(Path(spec).read_text(encoding="utf-8")) if not isinstance(spec, dict) else spec
        self.W, self.H, self.fps, self.t0 = W, H, fps, t0
        self.dur = float(sp.get("dur", 0.45))
        self.pre = float(sp.get("pre", 0.3))
        # cut -> frame index of its first new frame (video timeline)
        self.cuts = sorted({round((float(t) - t0) * fps) for t in sp.get("cuts", []) if float(t) - t0 > 0.05})
        self.npre = max(1, round(self.pre * self.dur * fps))
        self.npost = max(2, round((1 - self.pre) * self.dur * fps))
        y = (np.arange(H, dtype=np.float32)[:, None] - H / 2) / W
        x = np.arange(W, dtype=np.float32)[None, :] / W
        self.x, self.y = x, y
        self.count = 0

    def window(self, n):
        """(cut frame, progress 0..1) if frame n is inside a transition, else None."""
        for c in self.cuts:
            if c - self.npre <= n < c + self.npost:
                return c, (n - (c - self.npre)) / (self.npre + self.npost)
        return None

    def bands(self, c):
        """2-3 strips for this cut: (start delay, centre, drift, offset in px, width at full) and the slope."""
        r = [_hash(c * 7 + k) for k in range(12)]
        slope = (0.22 + 0.18 * r[0]) * (1 if r[1] < 0.5 else -1)
        k = 2 if r[2] < 0.4 else 3
        out = []
        for i in range(k):
            ctr = (i + 0.5) / k + (r[3 + i] - 0.5) * 0.25 / k
            out.append((0.12 * i * (0.7 + 0.6 * r[6 + i]),                    # stagger
                        ctr, (r[9 + i % 3] - 0.5) * 0.18,                       # drift
                        (1 if (i + (r[1] < 0.5)) % 2 else -1) * self.W * (0.08 + 0.08 * r[4 + i % 3]),
                        2.6 / k))
        return slope, out

    def compose(self, old, new, c, u):
        H, W = self.H, self.W
        slope, bands = self.bands(c)
        s = self.x + slope * self.y                         # position across the strips, 0..1 (+ slant overhang)
        out = (old.astype(np.float32) * (0.85 - 0.25 * ease(u))).astype(np.uint8)   # old dims as it is covered
        border = np.zeros((H, W), bool)
        for delay, ctr, drift, off, full in bands:
            v = ease((u - delay) / max(0.2, 1 - delay))
            if v <= 0:
                continue
            half = 0.5 * full * v
            cen = ctr + drift * (1 - v)
            d = np.abs(s - cen)
            inside = d < half
            shift = int(round(off * (1 - v) ** 2))
            src = np.roll(new, shift, axis=1) if shift else new
            if v < 1:                                       # the strip glows briefly as it opens
                g = 1 + 0.45 * (1 - v)
                src = np.minimum(255, src.astype(np.float32) * g).astype(np.uint8)
            out[inside] = src[inside]
            if v < 0.85:                                    # black slanted edge, thinning as the strip settles
                bw = 0.007 * (1 - v / 0.85) + 0.001
                border |= np.abs(d - half) < bw
        out[border] = 0
        return out

    def run(self, frames):
        """frames: iterator of HxWx3 uint8 arrays -> generator of processed frames (same count)."""
        buf = deque()
        held = {}                                           # cut -> (old last frame, new first frame)
        last = None
        it = iter(frames)
        n_in = n_out = 0
        done = False
        while True:
            while not done and len(buf) <= self.npre:
                try:
                    f = next(it)
                except StopIteration:
                    done = True
                    break
                if n_in in self.cuts:
                    held[n_in] = [last, f]
                last = f
                buf.append(f)
                n_in += 1
            if not buf:
                return
            f = buf.popleft()
            w = self.window(n_out)
            if w and w[0] in held and held[w[0]][0] is not None:
                c, u = w
                old_last, new_first = held[c]
                if n_out < c:
                    f = self.compose(f, new_first, c, u)
                else:
                    f = self.compose(old_last, f, c, u)
                self.count += 1
            n_out += 1
            yield f


def main():
    import subprocess
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--t0", type=float, default=0.0)
    a = ap.parse_args()
    import split_fx
    split_fx.apply(a.src, a.dst, None, a.t0, slant=a.spec)


if __name__ == "__main__":
    main()
