"""VJ mode (Blender EEVEE abstract visuals): the plan the model writes, its validation, and the spec file that
scripts/blender_vj.py renders.

A plan is rows over the bar grid: {first_bar, last_bar, template, palette [hex], intensity, speed, camera}. It is
turned into shots/vj.json: sections in seconds covering the whole song (the intro before bar 1 joins the first
row, the tail after the last bar joins the last one), so the render has no gaps.
"""
import re

TEMPLATES = {   # name: what it looks like (energy it suits)
    "particles": "nebula of thousands of glowing points around a bright core; breathes with the bass, bursts on kicks "
                 "(calm - medium)",
    "orbit": "wireframe core throbbing on kicks inside tilted spinning rings, with a band of satellites (calm - medium)",
    "helix": "DNA double helix of glowing points twisting through space, rungs light up with the vocals "
             "(calm - medium)",
    "terrain": "synthwave: wireframe mountains rolling toward the camera under a striped retro sun; peaks rise with "
               "the bass (medium; retro / 80s / driving songs)",
    "cubes": "cloud of spinning solid and wireframe cubes; random cubes pop on the beats (medium - high)",
    "spectrum": "radial equalizer: a ring of bars around a glowing disc, bass at the top, hi-hats at the bottom "
                "(medium - high; clear beats)",
    "tunnel": "flight through a tunnel of neon rings (round, square or hexagonal); speeds up on kicks (high)",
    "grid": "floor of LED blocks seen from above at an angle; ripples leave the centre on every kick (high)",
    "lasers": "laser show: beam fans from the bottom of the frame, a new formation every bar, blinking on the beats "
              "(high; drops, EDM)",
    "warp": "hyperspace jump: light streaks rushing at the camera, bursts forward on kicks (high; builds and drops)",
}
CALM, MID, LOUD = ("particles", "orbit", "helix"), ("terrain", "cubes", "spectrum"), ("tunnel", "grid", "lasers", "warp")
CAMERAS = {"orbit": "circles the scene", "push": "slowly moves closer", "drift": "sways gently"}
PALETTES = [["#ff2bd6", "#00e5ff", "#ffd400"], ["#00e5ff", "#7a00ff", "#ff2bd6"],
            ["#1a00ff", "#00e5ff", "#ff2bd6"], ["#ff5a00", "#ffd400", "#ff2b6a"], ["#00ffa3", "#00b3ff", "#c8ff00"]]
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
VJ_SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}


def bars_text(beats, rng=None):
    """Section table for the model: bar range, seconds, energy, vocals, delivery."""
    bars = beats["bars"]
    lines = []
    for s in beats["sections"]:
        idx = [b for b in bars if b["section_index"] == s["index"]]
        if not idx:
            continue
        a, b = idx[0]["index"], idx[-1]["index"]
        if rng and (b < rng[0] or a > rng[1]):
            continue
        en = sum(x.get("energy", 0) for x in idx) / len(idx)
        voc = sum(1 for x in idx if x.get("vocal")) / len(idx)
        lines.append(f"bars {a}-{b}: {s['name']}, {idx[-1]['end'] - idx[0]['start']:.1f}s, energy {en:.2f}, "
                     f"{'vocals' if voc > 0.5 else 'mostly instrumental' if voc < 0.2 else 'some vocals'}")
    return "\n".join(lines)


def default_plan(beats, rng=None):
    """Plan without a model: one row per section, calm templates for quiet parts, fast ones for loud parts."""
    rows, k = [], 0
    for s in beats["sections"]:
        idx = [b["index"] for b in beats["bars"] if b["section_index"] == s["index"]]
        if not idx:
            continue
        e = s.get("mean_energy", 0.5)
        pool = LOUD if e >= 0.6 else MID if e >= 0.4 else CALM
        tpl = pool[k % len(pool)]
        rows.append({"first_bar": idx[0], "last_bar": idx[-1], "template": tpl, "palette": PALETTES[k % len(PALETTES)],
                     "intensity": round(min(1.0, 0.3 + e), 2), "speed": 1.3 if e >= 0.55 else 0.8,
                     "camera": ("orbit", "drift", "push")[k % 3]})
        k += 1
    return {"idea": "default plan from section energy", "background": "#05020c", "rows": clip_rows(rows, beats, rng)}


def clip_rows(rows, beats, rng):
    if not rng:
        return rows
    out = [dict(r, first_bar=max(r["first_bar"], rng[0]), last_bar=min(r["last_bar"], rng[1])) for r in rows]
    return [r for r in out if r["first_bar"] <= r["last_bar"]]


def clean_row(r):
    pal = [c for c in (r.get("palette") or []) if isinstance(c, str) and HEX.match(c.strip())][:4]
    return {"first_bar": int(r["first_bar"]), "last_bar": int(r["last_bar"]),
            "template": r.get("template") if r.get("template") in TEMPLATES else "particles",
            "palette": [c.strip().lower() for c in pal] if len(pal) >= 2 else PALETTES[0],
            "intensity": round(max(0.1, min(1.0, float(r.get("intensity", 0.6)))), 2),
            "speed": round(max(0.4, min(2.0, float(r.get("speed", 1.0)))), 2),
            "camera": r.get("camera") if r.get("camera") in CAMERAS else "orbit"}


def normalize(plan, beats, rng=None):
    """Valid rows that cover every bar of the range once, in order. Gaps are filled by stretching the row before
    (or after) them; overlaps are cut. Returns (plan, notes)."""
    lo, hi = rng or (beats["bars"][0]["index"], beats["bars"][-1]["index"])
    notes, rows = [], []
    for r in plan.get("rows") or []:
        try:
            rows.append(clean_row(r))
        except (KeyError, TypeError, ValueError):
            notes.append(f"dropped a bad row: {r}")
    rows = sorted((r for r in rows if r["last_bar"] >= lo and r["first_bar"] <= hi), key=lambda r: r["first_bar"])
    if not rows:
        notes.append("no usable rows: default plan")
        return default_plan(beats, rng), notes
    out = []
    for r in rows:
        r["first_bar"], r["last_bar"] = max(r["first_bar"], lo), min(r["last_bar"], hi)
        if out and r["first_bar"] <= out[-1]["last_bar"]:
            r["first_bar"] = out[-1]["last_bar"] + 1
        if r["first_bar"] > r["last_bar"]:
            continue
        if out and r["first_bar"] > out[-1]["last_bar"] + 1:
            notes.append(f"gap bars {out[-1]['last_bar'] + 1}-{r['first_bar'] - 1}: filled by the row before")
            out[-1]["last_bar"] = r["first_bar"] - 1
        out.append(r)
    if out[0]["first_bar"] > lo:
        out[0]["first_bar"] = lo
    if out[-1]["last_bar"] < hi:
        out[-1]["last_bar"] = hi
    out = split_long(out, notes)
    bg = plan.get("background") if isinstance(plan.get("background"), str) and HEX.match(plan["background"]) \
        else "#05020c"
    return {"idea": plan.get("idea") or "", "background": bg, "rows": out}, notes


LONG_ROW = 16   # bars; a longer row gets a camera change every 8 bars (same template and colours)


def split_long(rows, notes):
    out = []
    for r in rows:
        a, cams = r["first_bar"], list(CAMERAS)
        k = cams.index(r["camera"])
        while r["last_bar"] - a + 1 > LONG_ROW:
            out.append(dict(r, first_bar=a, last_bar=a + 7, camera=cams[k % len(cams)]))
            a, k = a + 8, k + 1
        out.append(dict(r, first_bar=a, camera=cams[k % len(cams)]))
        if a != r["first_bar"]:
            notes.append(f"bars {r['first_bar']}-{r['last_bar']}: camera changes every 8 bars")
    return out


def spec(plan, beats, seed=7):
    """shots/vj.json: rows in seconds on the song timeline, from 0 to the end of the song."""
    bars = {b["index"]: b for b in beats["bars"]}
    secs = []
    for i, r in enumerate(plan["rows"]):
        a = bars[r["first_bar"]]["start"] if i else 0.0
        b = bars[r["last_bar"]]["end"] if i < len(plan["rows"]) - 1 else beats["duration"]
        secs.append({"start": round(a, 3), "end": round(b, 3), "name": f"bars {r['first_bar']}-{r['last_bar']}",
                     **{k: r[k] for k in ("template", "palette", "intensity", "speed", "camera")}})
    for x, y in zip(secs, secs[1:]):   # contiguous
        y["start"] = x["end"]
    return {"seed": seed, "background": plan["background"], "sections": secs}
