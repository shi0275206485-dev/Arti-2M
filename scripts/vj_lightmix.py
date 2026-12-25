"""Light show from relit pictures (vj_relight.py): blend each scene's light states to the beat.

Usage (in a project directory):
    python scripts/vj_lightmix.py --out clips/vj/relight.mp4 [--spec shots/vj.json] [--jobs 3] [--size 1920x1080]
    python scripts/vj_lightmix.py --start 40 --end 48 --size 960x540 --audio audio/song.wav --out x.mp4     a sample
    python scripts/vj_lightmix.py --stills <dir> [--every 1.8]      test frames instead of a video

How the light plays is in the spec: "lighting" (all parts) and a section's "light" (this part only), see DEFAULTS.
Finished sections are kept in clips/vj/parts/ under a hash of everything they depend on, so a stopped render resumes
and a changed part renders alone. MV_STOP_FILE: stop before the next section.

Per beat one light state (loud sections; quiet ones hold a state for a bar and breathe), over a constant faint
moonlight; attack on the beat, decay to a floor. The states come from the same picture, so they add up in linear light
without ghosting. Depth (the backdrop's MoGe mesh) only shifts pixels a little for parallax, places the drifting haze
and keeps the searchlight beams behind the skyline: no mesh is drawn, so nothing smears. Every frame depends on
its number only; sections render in parallel processes and are joined without re-encoding.
"""
import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vj_relight import colour_name, lights_dir, pal3, states_of  # noqa: E402

FPS = 24
VERSION = 1   # raise when the picture changes: kept sections are rendered again
DEFAULTS = {
    "engine": "dark",    # dark: near black, hits on single places; full: the whole place lit, changing every beat
    "base": 0.03,        # dark: what stays visible between the hits (0 = black)
    "rate": "normal",    # hits per bar: slow 4 / normal 8 / fast 16 in loud parts, half of that in quiet ones
    "fade": "normal",    # how fast a hit dies away: short / normal / long
    "gobo": 0.5,         # share of the bars that draw with symbols
    "bright": 1.0,       # of the symbols
    "beams": 1.0,        # of the visible light shafts
    "spin": True,        # symbols turn slowly
    "flash": True,       # loud parts: the first hit of a bar lights the whole place
    "symbols": [],       # names from SYMBOLS (empty = all)
    "layouts": [],       # names from GOBOS (empty = all)
}
RATES = {"slow": 0.5, "normal": 1, "fast": 2}
FADES = {"short": 1.6, "normal": 1.0, "long": 0.5}
MOVING = ("left", "right", "up", "cross", "back")
LUMA = np.array([0.07, 0.72, 0.21], np.float32)   # BGR


def h(*a):
    return zlib.crc32(repr(a).encode())


def rgb(x):
    return np.array([int(x[i:i + 2], 16) / 255 for i in (5, 3, 1)], np.float32) ** 2.2   # BGR, linear


def depth_of(mesh, w, hgt):
    """Depth per picture pixel from the MoGe mesh (one vertex per pixel)."""
    f = Path(mesh).read_bytes()
    n = struct.unpack("<I", f[12:16])[0]
    j = json.loads(f[20:20 + n])
    o, v, prim = 28 + n, j["bufferViews"], j["meshes"][0]["primitives"][0]["attributes"]

    def arr(name, k):
        a = j["accessors"][prim[name]]
        return np.frombuffer(f, np.float32, a["count"] * k, o + v[a["bufferView"]]["byteOffset"]).reshape(-1, k)
    pos, uv = arr("POSITION", 3), arr("TEXCOORD_0", 2)
    z = np.full((hgt, w), np.nan, np.float32)
    z[np.clip((uv[:, 1] * hgt).astype(int), 0, hgt - 1), np.clip((uv[:, 0] * w).astype(int), 0, w - 1)] = -pos[:, 2]
    return np.nan_to_num(z, nan=1e4)


def symbols(n=512):
    """The gobo shapes (what is cut into the light): name -> n x n mask, the shape about 0.8 of it."""
    out, c, R = {}, n / 2, n * 0.40
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    x, y = (xx - c) / R, (yy - c) / R
    rad, th = np.hypot(x, y), np.arctan2(y, x)

    def poly(pts, line=0):
        m = np.zeros((n, n), np.uint8)
        q = np.array([[c + R * a, c + R * b] for a, b in pts], np.int32)
        if line:
            cv2.polylines(m, [q], True, 255, line, cv2.LINE_AA)
        else:
            cv2.fillPoly(m, [q], 255, cv2.LINE_AA)
        return m / 255.0

    def ngon(k, r=1.0):
        return [(r * np.sin(2 * np.pi * i / k), -r * np.cos(2 * np.pi * i / k)) for i in range(k)]

    def star(k, inner):
        return [((1 if i % 2 == 0 else inner) * np.sin(np.pi * i / k),
                 -(1 if i % 2 == 0 else inner) * np.cos(np.pi * i / k)) for i in range(2 * k)]
    w = int(n * 0.045)
    out["circle"] = rad < 0.95
    out["star"] = poly(star(5, 0.40))
    out["pentagon"] = poly(ngon(5), w)
    out["ring"] = np.abs(rad - 0.84) < 0.10
    out["triangle"] = poly(ngon(3), w)
    out["heart"] = ((1.18 * x) ** 2 + (-1.18 * y + 0.12) ** 2 - 0.72) ** 3 - (1.18 * x) ** 2 * (-1.18 * y + 0.12) ** 3 < 0
    out["hexagon"] = poly(ngon(6), w)
    out["bolt"] = poly([(0.18, -1), (-0.55, 0.12), (-0.08, 0.12), (-0.22, 1), (0.55, -0.22), (0.08, -0.22)])
    out["target"] = (rad < 0.22) | (np.abs(rad - 0.52) < 0.09) | (np.abs(rad - 0.88) < 0.08)
    out["diamond"] = poly([(0, -1), (0.68, 0), (0, 1), (-0.68, 0)], w)
    out["moon"] = (rad < 0.95) & (np.hypot(x - 0.42, y + 0.10) > 0.78)
    out["pentagram"] = poly([ngon(5)[i] for i in (0, 2, 4, 1, 3)], w)
    out["plus"] = ((np.abs(x) < 0.27) & (np.abs(y) < 0.9)) | ((np.abs(y) < 0.27) & (np.abs(x) < 0.9))
    out["sun"] = (rad < 0.42) | ((rad > 0.55) & (rad < 1.0) & (np.cos(10 * th) > 0.45))
    out["cross"] = ((np.abs(x + y) < 0.32) | (np.abs(x - y) < 0.32)) & (rad < 0.98)
    out["spiral"] = (np.cos(th - rad * 9.5) > 0.35) & (rad < 0.98)
    out["dots"] = (np.hypot((x * 2.6 + 0.5) % 1 - 0.5, (y * 2.6 + 0.5) % 1 - 0.5) < 0.27) & (rad < 1.05)
    note = (((x + 0.42) / 0.36) ** 2 + ((y - 0.66) / 0.26) ** 2 < 1) | (((x - 0.48) / 0.36) ** 2 + ((y - 0.52) / 0.26) ** 2 < 1)
    out["note"] = np.maximum(note, poly([(-0.18, -0.74), (0.84, -0.92), (0.84, 0.52), (0.72, 0.52), (0.72, -0.56),
                                         (-0.06, -0.42), (-0.06, 0.66), (-0.18, 0.66)]))
    return {k: cv2.GaussianBlur(np.asarray(m, np.float32), (0, 0), 2.2) for k, m in out.items()}


SYMBOLS = symbols()


class Scene:
    def __init__(self, sec, cv, size, light=None):
        self.o = {**DEFAULTS, **(light or {})}
        self.style = self.o["engine"]
        self.names = [k for k in SYMBOLS if k in self.o["symbols"]] or list(SYMBOLS)
        self.kinds = [k for k in self.GOBOS if k in self.o["layouts"]] or list(self.GOBOS)
        self.sec, self.cv, (self.W, self.H) = sec, cv, size
        b, d = Path(sec["backdrop"]), lights_dir(sec)
        self.key = b.name
        pic = cv2.imread(str(b / "image.png"))
        ph, pw = pic.shape[:2]
        self.SW, self.SH = int(self.W * 1.3), int(self.W * 1.3 * ph / pw)
        sky = cv2.imread(str(b / "sky.png"), 0) if (b / "sky.png").exists() else np.zeros((ph, pw), np.uint8)
        sky = cv2.resize(sky, (pw, ph)) > 127
        self.L = {n: self.load(d / f"{n}.png", n, sky) for n in states_of(sec)}
        z = depth_of(b / "mesh.glb", pw, ph)
        z[sky] = 1e4
        q = 1 / np.maximum(z, 1e-3)
        q = np.clip(q / np.percentile(q[~sky], 98), 0, 1)
        q = cv2.GaussianBlur(cv2.dilate(q, np.ones((13, 13))), (0, 0), 9)   # near things carry a margin with them
        self.q = cv2.resize(q, (self.W, self.H))
        self.hw = (self.SH // 4, self.SW // 4)
        qs = (self.hw[1], self.hw[0])
        # beams only where it is black in the painted pictures too (their skyline can differ by a few pixels)
        dark = cv2.GaussianBlur((self.L["cross"] @ LUMA + self.L["up"] @ LUMA), (0, 0), 2)
        dark = np.clip(1 - cv2.resize(dark, qs, interpolation=cv2.INTER_AREA) / 0.06, 0, 1)
        self.sky = cv2.resize(cv2.GaussianBlur(sky.astype(np.float32), (0, 0), 3), qs, interpolation=cv2.INTER_AREA) * dark
        self.far = cv2.resize(1 - q, qs)
        r = np.random.default_rng(3)
        self.noise = []
        for _ in range(2):
            n = np.tile(ndimage.gaussian_filter(r.random((90, 160)), 5, mode="wrap").astype(np.float32), (1, 2))
            n = cv2.resize(n, (2 * qs[0], qs[1]), interpolation=cv2.INTER_CUBIC)
            self.noise.append((n - n.min()) / (n.max() - n.min()))
        if self.style == "dark":   # what a white projector would show (gobos), and depth at half size to bend them
            m = np.max([self.L[k] @ LUMA for k in ("left", "right", "up", "cross")], axis=0)
            m = m / max(float(np.percentile(m[:int(self.SH * 0.7)], 96)), 0.02)
            self.white = np.clip(m, 0, 1.4)[..., None].astype(np.float32)
            self.qh = cv2.resize(q, (self.SW // 2, self.SH // 2)).astype(np.float32)
            yh, xh = np.mgrid[0:self.SH // 2, 0:self.SW // 2].astype(np.float32)
            self.xh, self.yh = xh / (self.SW // 2), yh / (self.SH // 2)
        self.pal = [rgb(x) * (np.array([1, 0.62, 1], np.float32) if colour_name(x) == "amber" else 1)
                    for x in pal3(sec["palette"])]
        self.gx, self.gy = np.meshgrid(np.linspace(-.5, .5, self.W, dtype=np.float32),
                                       np.linspace(-.5, .5, self.H, dtype=np.float32))
        ph_ = np.array(cv["phase"])
        self.starts = np.flatnonzero(np.diff(ph_, prepend=1) < -0.4)

    def load(self, path, state, sky):
        im = cv2.imread(str(path))
        if im is None:
            raise SystemExit(f"light picture missing: {path} (run vj_relight.py)")
        im = cv2.resize(im, (self.SW, self.SH), interpolation=cv2.INTER_LANCZOS4).astype(np.float32) / 255
        im = np.clip(im + 0.45 * (im - cv2.GaussianBlur(im, (0, 0), 1.6)), 0, 1) ** 2.2
        if state in ("right", "back", "cross") and colour_name(self.sec["palette"][1]) == "amber":
            im[..., 1] *= 0.70 if state == "back" else 0.82   # yellow light in the dark reads as olive: towards gold
        Y = (im @ LUMA)[..., None]
        if state == "dawn":
            return im * np.float32(0.55 / max(float(np.percentile(Y, 90)), 0.05))
        im = np.clip(Y + (im - Y) * 1.25, 0, None)
        p = max(float(np.percentile(Y[:int(self.SH * 0.72)], 98)), 0.02)
        im = im / p * np.clip(Y / p / 0.45, 0.12, 1) ** 0.45   # deeper blacks
        yy = np.linspace(0, 1, self.SH, dtype=np.float32)[:, None, None]
        im *= 1 - 0.74 * np.clip((yy - 0.58) / 0.22, 0, 1)    # the near ground stays below the structures
        if state == "moon":   # no painted moon / night sky in the constant layer
            m = cv2.dilate(sky.astype(np.float32), np.ones((5, 5)))
            im *= 1 - cv2.resize(cv2.GaussianBlur(m, (0, 0), 2), (self.SW, self.SH))[..., None]
        return (im * (0.07 if state == "moon" else 0.62)).astype(np.float32)

    def beams(self, t, c1, c2, a):
        hh, ww = self.hw
        y, x = np.mgrid[0:hh, 0:ww].astype(np.float32)
        x, y = x / ww, y / hh
        out = np.zeros((hh, ww, 3), np.float32)
        d = np.maximum(0.72 - y, 0)
        for i in range(7):
            ang = 0.45 * np.sin(t * 0.85 + i * 1.05) * (1 if i % 2 else -1)
            u = np.abs(x - (0.08 + 0.14 * i) - np.tan(ang) * d * hh / ww) / (0.003 + 0.016 * d)
            out += ((0.75 * np.exp(-u ** 2) + 0.25 * np.exp(-u / 1.6)) * np.exp(-1.7 * d) * (d > 0))[..., None] \
                * (c1 if i % 2 else c2)
        return out * self.sky[..., None] * np.float32(a)

    # dark style: where the hits of a bar land (screen x), one list per step; quiet bars use the first patterns
    PATTERNS = ([[.12], [.38], [.62], [.88]], [[.88], [.62], [.38], [.12]], [[.5], [.12, .88], [.5], [.3, .7]],
                [[.12, .88], [.3, .7], [.5], [.3, .7]], [[.2], [.8], [.5], ["back"]], [["back"], [.15], [.85], [.5]])
    # gobo bars: per step the projections (x, y, radius in picture heights, on the ground?)
    GOBOS = {"chase": [[(.16, .50, .19, 0)], [(.39, .42, .19, 0)], [(.61, .42, .19, 0)], [(.84, .50, .19, 0)]],
             "pair": [[(.22, .50, .22, 0), (.78, .50, .22, 0)], [(.5, .44, .30, 0)]] * 2,
             "big": [[(.5, .46, .40, 0)]] * 4,
             "row": [[(.12 + .19 * i, .48, .115, 0) for i in range(5)], [(.5, .84, .34, 1)]] * 2,
             "floor": [[(.24, .84, .26, 1)], [(.5, .84, .30, 1)], [(.76, .84, .26, 1)], [(.5, .44, .27, 0)]]}

    def project(self, name, cx, cy, r, ground, turn):
        """A symbol thrown on the scene (half size mask). The projector stands beside the camera, so depth shifts it:
        it breaks over edges and leans along the ground instead of lying flat on the picture."""
        asp = self.SW / self.SH
        qc = float(self.qh[int(min(cy, 0.99) * self.qh.shape[0]), int(np.clip(cx, 0, 0.999) * self.qh.shape[1])])
        dq = np.clip(self.qh - qc, -0.35, 0.35)
        x = (self.xh - cx - 0.05 * dq) * asp / r
        y = (self.yh - cy - (0 if ground else 0.02) * dq) / (r * (0.36 if ground else 1))
        co, si = np.cos(turn), np.sin(turn)
        u, v = (x * co + y * si) * 0.40 + 0.5, (y * co - x * si) * 0.40 + 0.5
        return cv2.remap(SYMBOLS[name], (u * 512).astype(np.float32), (v * 512).astype(np.float32), cv2.INTER_LINEAR, borderValue=0)

    def shaft(self, out, x0, x1, y1, w1, c, a):
        hh, ww = self.hw
        d = np.clip(self.ys / y1, 0, 1)
        u = np.abs(self.xs - (x0 + (x1 - x0) * d)) / (0.010 + w1 * d)
        out += (np.exp(-u ** 2) * (1 - 0.6 * d) * np.clip((1 - d) / 0.45, 0, 1) ** 1.5)[..., None] * c * np.float32(a)

    def dark(self, f, rel, b0, bf, loud):
        """Light out of the dark: black, and each step throws light on one or two places only (each place under the
        painting lit from its side) or a symbol (gobo), a sharp attack and a decay to nothing. Bar starts of loud
        sections light everything for a moment. Returns (light without the moon, soft shafts at quarter size)."""
        t = f / FPS
        hh, ww = self.hw
        acc = np.zeros((self.SH, self.SW, 3), np.float32)
        shafts = np.zeros((hh, ww, 3), np.float32)
        if not hasattr(self, "xs"):
            ys, xs = np.mgrid[0:hh, 0:ww].astype(np.float32)
            self.ys, self.xs = ys / hh, xs / ww
        x = np.linspace(0, 1, self.SW, dtype=np.float32)[None, :, None]
        o, names, first = self.o, self.names, h(self.key) % len(SYMBOLS)
        quiet = [k for k in ("big", "pair", "floor") if k in self.kinds] or self.kinds
        every = 5 if len(names) % 5 else 3 if len(names) % 3 else 7   # a step through the symbols that visits them all
        n = int((8 if loud else 4) * RATES[o["rate"]])
        fade, power = FADES[o["fade"]], 0.5 + 0.5 * self.sec.get("intensity", 1.0)
        for back in range((3 if loud else 2) + (n > 8) + (fade < 1)):   # this step and what is left of the ones before it
            pos = (f - b0) / bf * n
            k = int(pos) - back
            bar, st = (rel, k) if k >= 0 else (rel - 1, k + n)
            if bar < 0:
                continue
            g = bar + h(self.key, "g") % 4 + 1   # spread evenly: 0.5 = every other bar draws with symbols
            gobo = int((g + 1) * o["gobo"]) > int(g * o["gobo"])
            age = (pos - k) * bf / n / FPS
            hit = min(1.0, 0.6 + age * FPS * 0.4) * power
            gone = age * fade
            if loud and st == 0 and o["flash"]:   # the bar's first hit: the whole place for a moment
                acc += self.L["cross" if bar % 2 == 0 else "back"] * np.float32(1.4 * np.exp(-gone * 11) * hit)
                continue
            if gobo:
                kind = self.kinds[h(self.key, "k", bar) % len(self.kinds)] if loud else \
                       quiet[(bar // 2 + first) % len(quiet)]
                a = np.exp(-gone * (7.5 if loud else 2.6)) * hit
                step = st // 2 if loud and kind in ("big", "row", "pair") else st   # these hold for a beat
                if loud and kind in ("big", "row", "pair") and st % 2:
                    a *= 0.75
                nm = names[(first + every * bar + (step if loud else step // 2)) % len(names)]
                spots = self.GOBOS[kind][step % 4]
                if loud:
                    turn = 0.30 * np.sin(t * 1.3) if nm not in ("ring", "sun", "spiral", "target") else t * 1.5
                else:
                    turn = 0.22 * np.sin(t * 0.8) if nm not in ("ring", "sun", "spiral", "target") else t * 0.7
                turn *= o["spin"]
                for i, (cx, cy, r, ground) in enumerate(spots):
                    c = self.pal[(bar + step + i) % 3]
                    c = c / max(float(c @ LUMA), 0.16) * 0.20 + 0.03   # deep colours carry as far as the light ones
                    m = self.project(nm, cx, cy, r * (1 + 0.10 * min(age * 4, 1)), ground, turn * (1 if i % 2 == 0 else -1))
                    edge = cv2.GaussianBlur(m, (0, 0), 14)
                    m = cv2.resize(m, (self.SW, self.SH), interpolation=cv2.INTER_LINEAR)[..., None]
                    acc += (self.white * (9.0 if ground else 6.0) + 0.16) * m * c * np.float32(a * o["bright"])   # + a trace in the haze
                    shafts += cv2.resize(edge, (ww, hh), interpolation=cv2.INTER_AREA)[..., None] * c * np.float32(0.22 * a * o["bright"])
                    side = 0.16 * (1 if h(bar, step, i) % 2 else -1)
                    self.shaft(shafts, cx + side, cx, cy + 0.1, 0.36 * r, c, 0.55 * a)
                continue
            if loud and h(self.key, bar, st, "rest") % 5 == 0:   # a gap: it stays dark
                continue
            a = np.exp(-gone * (10.5 if loud else 3.6)) * hit
            for z in self.PATTERNS[h(self.key, "p", bar) % (6 if loud else 4)][st % 4]:
                if z == "back":
                    acc += self.L["back"] * np.float32(1.3 * a)
                    continue
                state = "left" if z < 0.35 else "right" if z > 0.65 else "up"
                m = np.exp(-(np.abs(x - z) / (0.15 if loud else 0.19)) ** 3)
                acc += self.L[state] * m * np.float32((1.9 if loud else 1.5) * a)
                self.shaft(shafts, z + 0.16 * (1 if h(bar, st) % 2 else -1), z, 0.72, 0.05,
                           self.pal[1 if state == "right" else 0], 0.30 * a)
        return acc, shafts * np.float32(o["beams"])

    def frame(self, f):
        cv, sec, t, W, H = self.cv, self.sec, f / FPS, self.W, self.H
        s0, e0 = round(sec["start"] * FPS), round(sec["end"] * FPS)
        loud = cv["loud"][min(f + 1, len(cv["loud"]) - 1)] > 0.5
        bar = max(1, int(np.searchsorted(self.starts, f, "right")))
        b0 = self.starts[bar - 1]
        bf = (self.starts[bar] - b0) if bar < len(self.starts) else 44
        beat = int(np.clip((f - b0) / bf * 4, 0, 3))
        age = ((f - b0) - beat * bf / 4) / FPS
        rel = max(0, bar - max(1, int(np.searchsorted(self.starts, s0 + 2, "right"))))
        order = sorted(MOVING, key=lambda n: h(self.key, rel // 2, n))
        if loud:
            seq = [order[0], order[1], order[0], order[2]] if rel % 2 == 0 else [order[1], order[2], order[3], order[2]]
            if rel == 0:
                seq[0] = "cross"
            w = {seq[beat]: 0.55 + 0.95 * np.exp(-age * 5)}
            if beat and seq[beat - 1] != seq[beat] and age < 0.3:
                w[seq[beat - 1]] = 0.8 * np.exp(-age * 14)
        else:   # one state a bar, breathing; the last one fades out under it
            order = sorted(MOVING, key=lambda n: h(self.key, n))
            u = (f - b0) / bf
            w = {order[rel % 5]: 0.42 + 0.38 * np.sin(np.pi * u) ** 2 + 0.25 * np.exp(-age * 4)}
            if rel and u < 0.2:
                w[order[(rel - 1) % 5]] = 0.42 * (1 - u / 0.2)
        day = 0.0
        if sec.get("dawn"):
            a, b = sec["dawn"]
            day = float(np.clip((t - a - 1.0) / (b - a - 3.0), 0, 1))
            day = day * day * (3 - 2 * day)
            w = {k: v * (1 - 0.8 * day) for k, v in w.items()}
        dark = self.style == "dark"
        tot = 0.05 if dark else sum(w.values())
        kick = 1 + cv["kick"][f] * (0.25 if loud else 0.10) + 0.25 * cv["snare"][f] * loud
        acc = self.L["moon"] * np.float32(1 - 0.5 * day)
        if dark:
            hits, shafts = self.dark(f, rel, b0, bf, loud)
            acc = acc * np.float32(self.o["base"] + (1 - self.o["base"]) * day) + hits * np.float32(max(0.0, 1 - 1.3 * day))
        else:
            for n, a in w.items():
                acc = acc + self.L[n] * np.float32(a * kick)
        if day:
            acc = acc + self.L["dawn"] * np.float32(day * (1 + 0.08 * cv["kick"][f]))
        if cv["drop"][f] > 0:
            acc = acc + self.L["cross"] * np.float32(1.2 * cv["drop"][f] ** 2)
        hh, ww = self.hw
        c1, c2 = self.pal[bar % 3], self.pal[(bar + 1) % 3]
        sh = int(t * 9) % ww
        n = self.noise[0][:hh, sh:sh + ww] * self.noise[1][:hh, ww - sh:2 * ww - sh]
        band = np.exp(-((np.linspace(0, 1, hh, dtype=np.float32)[:, None] - 0.62) / 0.16) ** 2)
        soft = (n * self.far * band)[..., None] * (c1 * 0.6 + c2 * 0.4) * np.float32(0.16 * tot)
        if dark:
            soft = soft + shafts * np.float32(1 - day)
        else:
            soft = soft + self.beams(t + bar * 2.1 * loud, c1, c2, (0.42 if loud else 0.15) * tot * (1 - day))
        soft = soft + 0.5 * cv2.GaussianBlur(cv2.resize(np.maximum(acc - 0.55, 0), (ww, hh),
                                                        interpolation=cv2.INTER_AREA), (0, 0), 9)
        acc = acc + cv2.resize(soft.astype(np.float32), (self.SW, self.SH), interpolation=cv2.INTER_LINEAR)
        # camera: a slow push and slide per shot; near things move a little more
        per = 2 if loud else 4
        shot, u = rel // per, np.clip((rel % per + (f - b0) / bf) / per, 0, 1)
        dirx = 1 if h(self.key, shot) % 2 else -1
        base = (1.03, 1.13, 1.06, 1.18)[(h(self.key, "z") + shot) % 4] if shot else 1.03
        zoom = base * (1 + 0.05 * u) * (1 + 0.012 * cv["kick"][f] * loud)
        cx = dirx * (u - 0.5)
        Z = zoom * (1 + 0.035 * self.q * u)
        fit = (W / H) / (self.SW / self.SH)   # crop the picture's height or width to the frame
        ax, ay = min(1, fit), min(1, 1 / fit)
        mx = (0.5 + ax * self.gx / Z - cx * (0.008 + 0.020 * self.q)) * self.SW
        my = (0.5 - 0.32 * (1 - 1 / zoom) + ay * self.gy / Z) * self.SH
        im = cv2.remap(acc, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
        if sec.get("cut_black"):
            im = im * np.float32(np.clip((e0 - f) / FPS / 0.10, 0, 1))
        if f > len(cv["kick"]) - 1 - FPS:   # the very end fades out
            im = im * np.float32(np.clip((len(cv["kick"]) - 1 - f) / FPS, 0, 1))
        im = np.maximum(im, 0)
        im = im * (1 + im / 6.0) / (1 + im)
        im = np.clip(im * 1.2, 0, 1) ** (1 / 2.2)
        im = im * 0.75 + 0.25 * im * im * (3 - 2 * im)
        im += np.random.default_rng(f).normal(0, 0.008, (H, W, 1)).astype(np.float32)   # grain: no banding in haze
        return (np.clip(im, 0, 1) * 255).astype(np.uint8)


def load(spec, curves):
    spec = json.loads(Path(spec).read_text(encoding="utf-8"))
    for x in spec["sections"]:
        x["light"] = {**DEFAULTS, **(spec.get("lighting") or {}), **(x.get("light") or {})}
    return spec["sections"], json.loads(Path(curves).read_text(encoding="utf-8"))


def part_key(sec, size, a, b, curves):
    """Everything a rendered section depends on: its spec, frames, light pictures and the music curves."""
    pics = [lights_dir(sec) / f"{n}.png" for n in states_of(sec)]
    pics += [Path(sec["backdrop"]) / n for n in ("image.png", "sky.png", "mesh.glb")]
    st = [(x.name, x.stat().st_size, x.stat().st_mtime_ns) for x in pics if x.exists()]
    light = sec["light"] if sec["light"]["engine"] == "dark" else {"engine": "full"}
    what = [VERSION, {k: v for k, v in sec.items() if k not in ("name", "speed", "camera", "light")}, light, size, a, b, st,
            hashlib.sha1(Path(curves).read_bytes()).hexdigest()]
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16]


def stopped():
    return bool(os.environ.get("MV_STOP_FILE")) and Path(os.environ["MV_STOP_FILE"]).exists()


def render(job):
    sec, curves, size, a, b, out = job
    if Path(out).exists():
        return "kept"
    if stopped():
        return None
    cv2.setNumThreads(5)
    cv = json.loads(Path(curves).read_text(encoding="utf-8"))
    scene, tmp = Scene(sec, cv, size, sec["light"]), Path(out).with_suffix(".part.mp4")
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s",
                          f"{size[0]}x{size[1]}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "15",
                          "-preset", "medium", "-threads", "4", "-pix_fmt", "yuv420p", "-video_track_timescale", "12288",
                          str(tmp)], stdin=subprocess.PIPE)
    for f in range(a, b):
        p.stdin.write(scene.frame(f).tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError(f"ffmpeg failed on {out}")
    os.replace(tmp, out)
    return f"{b - a} frames"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", default="shots/vj.json")
    ap.add_argument("--curves", default="analysis/vj_curves.json")
    ap.add_argument("--out", default="clips/vj/relight.mp4")
    ap.add_argument("--parts", default="clips/vj/parts", help="finished sections are kept here")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float)
    ap.add_argument("--audio", help="song to mux in (samples; the final cut gets its sound from assemble.py)")
    ap.add_argument("--stills", help="write test frames (jpg) here instead of a video")
    ap.add_argument("--every", type=float, default=1.8, help="seconds between test frames")
    ap.add_argument("--sections", help="section numbers, comma separated (test frames only)")
    ap.add_argument("--style", choices=("full", "dark"), help="instead of the spec's lighting engine")
    args = ap.parse_args()
    size = tuple(int(x) for x in args.size.split("x"))
    secs, cv = load(args.spec, args.curves)
    if args.style:
        for x in secs:
            x["light"]["engine"] = args.style
    total = min(round(secs[-1]["end"] * FPS), len(cv["kick"]))
    lo, hi = round(args.start * FPS), min(total, round(args.end * FPS) if args.end else total)
    cuts = [0] + [round(x["start"] * FPS) for x in secs[1:]] + [total]
    if args.stills:
        Path(args.stills).mkdir(parents=True, exist_ok=True)
        for i in [int(x) for x in args.sections.split(",")] if args.sections else range(len(secs)):
            sc = Scene(secs[i], cv, size, secs[i]["light"])
            for f in range(cuts[i] + 2, cuts[i + 1], max(1, round(args.every * FPS))):
                cv2.imwrite(str(Path(args.stills) / f"s{i:02d}_{f:05d}.jpg"), sc.frame(f), [cv2.IMWRITE_JPEG_QUALITY, 93])
        return
    out, parts = Path(args.out), Path(args.parts)
    parts.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    jobs = []
    for sec, a, b in zip(secs, cuts, cuts[1:]):
        a, b = max(a, lo), min(b, hi)
        n = max(1, round((b - a) / max(48, (hi - lo) / args.jobs))) if hi - lo <= 20 * FPS else 1   # samples: in parallel
        for x, y in zip(range(n), range(1, n + 1)):
            u, v = a + (b - a) * x // n, a + (b - a) * y // n
            if u < v:
                jobs.append((sec, args.curves, size, u, v, str(parts / f"{part_key(sec, size, u, v, args.curves)}.mp4")))
    if not jobs:
        raise SystemExit("nothing to render in this range")
    todo = sum(not Path(j[5]).exists() for j in jobs)
    print(f"light mix: {len(jobs)} sections, {todo} to render", flush=True)
    with ProcessPoolExecutor(max(1, min(args.jobs, todo))) as ex:
        for i, msg in enumerate(ex.map(render, jobs), 1):
            if msg is None:
                print("stopped before the next section", flush=True)
                raise SystemExit(0)
            print(f"section {i}/{len(jobs)}: {msg}", flush=True)
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{Path(j[5]).resolve().as_posix()}'\n" for j in jobs), encoding="utf-8")
    snd = ["-ss", f"{lo / FPS:.3f}", "-t", f"{(hi - lo) / FPS:.3f}", "-i", args.audio] if args.audio else []
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), *snd, "-c:v", "copy",
                        *(["-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "192k"] if snd else []),
                        "-movflags", "+faststart", str(out)])
    lst.unlink()
    if r.returncode:
        raise SystemExit("joining the sections failed")
    print(f"-> {out.as_posix()} ({hi - lo} frames)", flush=True)


if __name__ == "__main__":
    main()
