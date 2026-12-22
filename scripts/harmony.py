"""Harmony -> colour: chords per half bar, harmonic events, and a colour curve for the finished cut.

    python scripts/harmony.py [--beats analysis/beats.json] [--out analysis/harmony.json] [--ass debug.ass]

Chords come from the score (beats.json bars[].chord, YuE2 / ACE songs) or, without one, are estimated from the
audio: chroma of the harmonic stems (Demucs bass + other + guitar + piano; the mix's harmonic part when there are
no stems), matched against the 24 major/minor triads per half bar, bass note weighted for the root, smoothed
with a Viterbi pass that charges for every change.

Colour rules (pop songs loop 3-4 chords, so one colour per chord would flash every bar):
  - each section has a base white balance from how much of it sits on major vs minor chords (cooler = minor);
  - every chord has its own colour by its job in the key (split-toned into shadows and midtones: tonic minor
    deep blue, iv teal, bVI violet, bVII rose, a major tonic gold...), gliding over a beat on each change, plus
    a small warm/cool breath;
  - harmonic events get a visible move: a chord outside the loop (rare in this song) turns the hue a little
    toward its side of the circle of fifths and lifts it; a quieter section running into a chorus drains colour
    over its last 2 bars, and the chorus downbeat blooms;
  - a section whose key centre moves gets a new base over one bar.
Output keys are targets [t, temperature K, saturation, brightness, hue deg, ease s]; `sendcmd()` turns them into
an ffmpeg sendcmd script for colortemperature@hm / eq@hm / hue@hm (scripts/assemble.py --harmony).
"""
import argparse
import json
import math
import re
from pathlib import Path

import numpy as np

NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
FLAT = {"Db": 1, "D#": 3, "Gb": 6, "G#": 8, "A#": 10, "Cb": 11, "E#": 5, "Fb": 4, "B#": 0}
MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
SR, HOP = 22050, 1024
STEM_DIRS = ["stems/htdemucs_6s/song", "stems/htdemucs/song"]
HARMONIC_STEMS = ("bass", "other", "guitar", "piano")


def chord_name(root, q):
    return None if root is None else NAMES[root] + ("m" if q == "min" else "")


def parse_chord(sym):
    """Score chord symbol -> (root, 'maj'|'min'); sus/7/add colourings fold onto the triad."""
    m = re.match(r"([A-G])([#b]?)(.*)", sym or "")
    if not m:
        return None, None
    name = m.group(1) + m.group(2)
    root = NAMES.index(name) if name in NAMES else FLAT.get(name)
    rest = m.group(3)
    q = "min" if re.match(r"m(?!aj)|min|dim", rest) else "maj"
    return root, q


# ---------------------------------------------------------------- audio chord estimation

def load_harmonic(root):
    import librosa
    for d in STEM_DIRS:
        d = Path(root) / d
        files = [d / f"{s}.wav" for s in HARMONIC_STEMS if (d / f"{s}.wav").exists()]
        if files:
            ys = [librosa.load(str(f), sr=SR, mono=True)[0] for f in files]
            n = min(len(y) for y in ys)
            bass = d / "bass.wav"
            yb = librosa.load(str(bass), sr=SR, mono=True)[0][:n] if bass.exists() else None
            return sum(y[:n] for y in ys), yb, "stems"
    beats = json.loads((Path(root) / "analysis/beats.json").read_text(encoding="utf-8"))
    y = librosa.load(str(Path(root) / beats["audio"]), sr=SR, mono=True)[0]
    return librosa.effects.harmonic(y), None, "mix"


def templates():
    out = []
    for r in range(12):
        for q, iv in (("maj", (0, 4, 7)), ("min", (0, 3, 7))):
            t = np.zeros(12)
            for k, w in zip(iv, (1.0, 0.8, 0.9)):
                t[(r + k) % 12] = w
            out.append((r, q, t / np.linalg.norm(t)))
    return out


def estimate(root, beats):
    """[(t0, t1, root|None, q|None)] per half bar, Viterbi-smoothed."""
    import librosa
    y, yb, src = load_harmonic(root)
    ch = librosa.feature.chroma_cqt(y=y, sr=SR, hop_length=HOP, bins_per_octave=36)
    bch = (librosa.feature.chroma_cqt(y=yb, sr=SR, hop_length=HOP, fmin=librosa.note_to_hz("C1"), n_octaves=3)
           if yb is not None else None)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    segs = []
    for b in beats["bars"]:
        mid = (b["start"] + b["end"]) / 2
        segs += [(b["start"], mid), (mid, b["end"])]
    T = templates()
    em, quiet = [], []
    loud = np.percentile(rms, 90) + 1e-9
    for a, c in segs:
        f0, f1 = librosa.time_to_frames([a, c], sr=SR, hop_length=HOP)
        f1 = max(f1, f0 + 1)
        v = np.median(ch[:, f0:f1], axis=1)
        v = v / (np.linalg.norm(v) + 1e-9)
        bv = None
        if bch is not None:
            bv = bch[:, f0:f1].mean(axis=1)
            bv = bv / (bv.max() + 1e-9)
        sc = []
        for r, q, t in T:
            s = float(v @ t)
            if bv is not None:
                s += 0.25 * bv[r]
            sc.append(s)
        em.append(sc)
        quiet.append(float(rms[f0:f1].mean()) < 0.06 * loud)
    em = np.array(em) * 8.0
    # Viterbi: stay free, change costs; the score's half bars mostly keep a chord for a bar or more
    pen = 1.6
    n, k = em.shape
    cost = em[0].copy()
    back = np.zeros((n, k), dtype=int)
    for i in range(1, n):
        best = int(np.argmax(cost))
        stay = cost
        move = cost[best] - pen
        back[i] = np.where(stay >= move, np.arange(k), best)
        cost = np.maximum(stay, move) + em[i]
    path = [int(np.argmax(cost))]
    for i in range(n - 1, 0, -1):
        path.append(back[i][path[-1]])
    path.reverse()
    out = []
    for (a, c), j, qt in zip(segs, path, quiet):
        r, q, _ = T[j]
        out.append((a, c, None, None) if qt else (a, c, r, q))
    return out, src, ch.mean(axis=1)


def from_score(beats):
    out = []
    for b in beats["bars"]:
        r, q = parse_chord(b.get("chord"))
        mid = (b["start"] + b["end"]) / 2
        out += [(b["start"], mid, r, q), (mid, b["end"], r, q)]
    return out


def detect_key(chroma):
    best = (-2.0, 0, "major")
    for t in range(12):
        for mode, prof in (("major", MAJ), ("minor", MIN)):
            best = max(best, (float(np.corrcoef(np.roll(prof, t), chroma)[0, 1]), t, mode))
    return best[1], best[2]


def key_from_chords(halves):
    ch = np.zeros(12)
    for a, c, r, q in halves:
        if r is None:
            continue
        for k in ((0, 4, 7) if q == "maj" else (0, 3, 7)):
            ch[(r + k) % 12] += c - a
        ch[r] += (c - a) * 0.5
    return detect_key(ch)


# ---------------------------------------------------------------- colour plan

def fifths_side(root, tonic):
    """-6..+6: how far the chord's root sits from the tonic on the circle of fifths (+ = sharp side)."""
    d = (root - tonic) * 7 % 12
    return d - 12 if d > 6 else d


# chord colour by its job in the key: semitones above the tonic -> hue (degrees), per quality. Picked to read
# as a palette, not a rainbow: minor chords sit in blues/teals/violets, major ones in golds/roses/violets.
HUE_MIN = {0: 220, 5: 188, 7: 205, 2: 235, 3: 250, 8: 268, 10: 245, 9: 200, 4: 230}
HUE_MAJ = {0: 45, 3: 22, 8: 285, 10: 330, 5: 32, 7: 40, 2: 50, 9: 15}


def chord_tint(root, q, tonic):
    """Unit split-tone vector (r, g, b offsets summing to 0) for the chord's colour."""
    iv = (root - tonic) % 12
    h = math.radians((HUE_MIN.get(iv, 225) if q == "min" else HUE_MAJ.get(iv, 35)))
    return [round(math.cos(h), 3), round(math.cos(h - 2 * math.pi / 3), 3), round(math.cos(h - 4 * math.pi / 3), 3)]


def plan(beats, halves, key):
    tonic, mode = key
    secs = beats["sections"]
    bars = beats["bars"]
    beat_s = 60.0 / beats["tempo_bpm"]
    ease = min(0.5, beat_s)          # chord colours glide over a beat
    # how common each chord is over the song (by time)
    tot, freq = 0.0, {}
    for a, c, r, q in halves:
        if r is not None:
            freq[(r, q)] = freq.get((r, q), 0) + (c - a)
            tot += c - a
    freq = {k: v / max(tot, 1e-9) for k, v in freq.items()}
    rare = {k for k, v in freq.items() if v < 0.06}
    keys, events, sec_info, envs = [], [], [], []
    loud = lambda s: s["name"] in ("chorus", "drop", "hook") or s.get("mean_energy", 0) >= 0.6
    prev_base = None
    for si, s in enumerate(secs):
        hs = [h for h in halves if s["start"] - 1e-3 <= h[0] < s["end"] - 1e-3]
        dur_maj = sum(c - a for a, c, r, q in hs if r is not None and q == "maj")
        dur_min = sum(c - a for a, c, r, q in hs if r is not None and q == "min")
        bright = dur_maj / (dur_maj + dur_min) if dur_maj + dur_min else 0.5
        base_t = 6500 + (0.5 - bright) * 2 * 1500          # 5000 (all major, warm) .. 8000 (all minor, cool)
        base_s = 1.12 if loud(s) else 0.95
        info = {"index": si, "name": s["name"], "major_share": round(bright, 2), "temperature": round(base_t)}
        if hs and any(h[2] is not None for h in hs):
            k2 = key_from_chords(hs)
            info["centre"] = f"{NAMES[k2[0]]} {k2[1]}"
        sec_info.append(info)
        bar_s = 60.0 / beats["tempo_bpm"] * beats.get("beats_per_bar", 4)
        # section base, crossfaded over one bar when it moves a lot
        cross = bar_s if prev_base is not None and abs(base_t - prev_base) > 500 else ease * 2
        if prev_base is not None and abs(base_t - prev_base) > 500:
            events.append({"t": round(s["start"], 3), "kind": "shift",
                           "label": "warmer" if base_t < prev_base else "cooler"})
        prev_base = base_t
        # runs of the same chord: a rare chord only counts as an event when it holds a bar or more (a half-bar
        # oddity is as likely an estimation slip as a real borrowed chord)
        runs = []
        for a, c, r, q in hs:
            if runs and runs[-1][2:] == [r, q]:
                runs[-1][1] = c
            else:
                runs.append([a, c, r, q])
        for a, c, r, q in runs:
            temp, sat, bri, hue, tint = base_t, base_s, 0.0, 0.0, [0.0, 0.0, 0.0]
            if r is not None:
                temp += -300 if q == "maj" else 300                 # breathing inside the loop
                tint = chord_tint(r, q, tonic)
                if (r, q) in rare and c - a >= bar_s * 0.95:
                    # sharp side of the key (a major tonic in a minor song, a raised chord): a lift, warmer and
                    # brighter; flat side (borrowed darker chords): cooler with a touch of magenta. A plain hue turn
                    # on a warm picture goes green, so the lift uses white balance only.
                    if fifths_side(r, tonic) >= 0:
                        temp -= 1300
                        bri += 0.07
                        sat += 0.15
                        kind = "lift"
                    else:
                        temp += 900
                        hue = -10.0
                        sat += 0.12
                        kind = "shade"
                    events.append({"t": round(a, 3), "kind": kind, "label": chord_name(r, q)})
            keys.append([round(a, 3), round(temp), round(sat, 3), round(bri, 3), hue, *tint,
                         round(cross if a == runs[0][0] else ease, 3)])
        # build into a chorus: drain the last 2 bars of a quieter section, bloom on the downbeat (envelopes laid
        # over the chord colour, so neither a chord change nor a key at the same time can cut them off)
        nxt = secs[si + 1] if si + 1 < len(secs) else None
        if nxt and loud(nxt) and not loud(s):
            t_build = max(s["start"], nxt["start"] - 2 * bar_s)
            envs.append([round(t_build, 3), round(nxt["start"], 3), "drain"])
            envs.append([round(nxt["start"], 3), round(nxt["start"] + bar_s, 3), "bloom"])
            events.append({"t": round(nxt["start"], 3), "kind": "bloom", "label": "into " + nxt["name"]})
    keys.sort(key=lambda k: k[0])
    return keys, envs, events, sec_info, freq


SCALE = {"major": {0, 2, 4, 5, 7, 9, 11}, "minor": {0, 2, 3, 5, 7, 8, 10}}   # natural minor; the raised 7th
# (leading tone) only belongs to the dominant chords V and vii - Ebm in G minor (Eb-Gb-Bb) is borrowed


def chord_tension(r, q, tonic, mode):
    """(tension 0..1, role) of a chord in the key: home 0, its relative 0.2, subdominant ~0.35, dominant ~0.75,
    out-of-key (borrowed) 0.8. A major tonic in a minor song is a lift (released, bright)."""
    if r is None:
        return None, None
    iv = (r - tonic) % 12
    tones = {(iv + k) % 12 for k in ((0, 4, 7) if q == "maj" else (0, 3, 7))}
    home_q = "maj" if mode == "major" else "min"
    if iv == 0:
        return (0.0, "home") if q == home_q else ((0.0, "lift") if q == "maj" else (0.6, "shade"))
    scale = SCALE[mode] | ({11} if mode == "minor" and iv in (7, 11) else set())
    if not tones <= scale:
        return 0.8, ("borrowed_sharp" if fifths_side(r, tonic) >= 0 else "borrowed_flat")
    if (mode == "major" and iv == 9) or (mode == "minor" and iv == 3):
        return 0.2, "relative"
    if iv == 7:
        return (0.8 if q == "maj" else 0.55), "dominant"
    if iv in (11, 10):
        return 0.6, "dominant"
    if iv in (5, 2):
        return (0.35 if iv == 5 else 0.45), "subdominant"
    return 0.3, "colour"


def cadences(beats, chords, tonic, mode):
    """Section ends that land home after tension (V-I, bVII-i, IV-I...): [t_from, t_boundary] of the last half beat,
    for a freeze frame."""
    out = []
    half_beat = 30.0 / beats["tempo_bpm"]
    for s in beats["sections"][1:]:
        b = s["start"]
        before = [c for c in chords if c["start"] < b - 1e-3 and c["name"]]
        if len(before) < 2 or before[-1]["end"] < b - 0.05:
            continue
        last, prev = before[-1], before[-2]
        if last.get("role") in ("home", "lift") and (prev.get("tension") or 0) >= 0.5:
            out.append([round(b - half_beat, 3), round(b, 3)])
    return out


def bar_harmony(beats, chords):
    """Per bar: the chord names in it, the main one (longest), whether the chord changes on its downbeat (False =
    the chord of the bar before holds on: a cut there splits one harmonic moment), and the most tension in it."""
    out, prev_last = [], None
    for b in beats["bars"]:
        inside = [c for c in chords if c["end"] > b["start"] + 1e-3 and c["start"] < b["end"] - 1e-3]
        names = []
        for c in inside:
            if not names or names[-1] != c["name"]:
                names.append(c["name"])
        main = max(inside, key=lambda c: min(c["end"], b["end"]) - max(c["start"], b["start"]))["name"] \
            if inside else None
        tn = [c["tension"] for c in inside if c.get("tension") is not None]
        out.append({"i": b["index"], "names": [n for n in names if n], "main": main,
                    "change": bool(names) and names[0] != prev_last, "tension": max(tn) if tn else None})
        prev_last = names[-1] if names else prev_last
    return out


def find_motifs(bars, rare, max_n=4, max_motifs=3):
    """Chord progressions that come back (2-4 bars, starting on one of the song's rare chords and holding two
    different ones, so not the everyday loop), occurring 2+ times: the moments a viewer should recognise. [{id, chords, n, starts}].
    A template is the main chord of each bar somewhere in the song; another place matches when its first bar holds
    the same chord and every later bar a chord on the same root - estimated chords mix up major and minor on one
    root (the Stay Close chorus openings Ebm-Fm-G came out as Ebm Fm G / Ebm Ebm+Fm Fm+Gm / Ebm F G). Allowing a
    whole bar to differ instead matched the everyday loop all over the song."""
    seq = [b["main"] for b in bars]
    names = [set(b["names"]) for b in bars]
    idx = [b["i"] for b in bars]
    used, out = set(), []

    root = lambda n: n[:-1] if n.endswith("m") else n
    roots = [{root(n) for n in ns} for ns in names]

    def matches(g, i):
        return g[0] in names[i] and all(root(g[k]) in roots[i + k] for k in range(1, len(g)))

    while len(out) < max_motifs:
        best = None
        for n in range(max_n, 1, -1):
            tried = set()
            for t in range(len(seq) - n + 1):
                g = tuple(seq[t:t + n])
                # at least two different rare chords: one rare chord plus the everyday loop matches all over
                # the song once a bar may differ
                if g in tried or None in g or g[0] not in rare or len(set(g) & rare) < 2:
                    continue
                tried.add(g)
                occ = []
                for i in range(len(seq) - n + 1):
                    if any(j in used for j in range(i, i + n)) or (occ and i < occ[-1] + n):
                        continue
                    if matches(g, i):
                        occ.append(i)
                if len(occ) >= 2 and (best is None or len(occ) * n > len(best[1]) * len(best[0])):
                    best = (g, occ)
        if not best:
            break
        g, occ = best
        out.append({"id": "ABC"[len(out)], "chords": list(g), "n": len(g), "starts": [idx[i] for i in occ]})
        for i in occ:
            used.update(range(i, i + len(g)))
    return out


def score_key(path):
    """The score's own key (K:D, K:Gm, K:D#m) - a 4-chord loop alone can't tell D major from A major."""
    if not path.exists():
        return None
    m = re.search(r"^K:\s*([A-G][#b]?)(m(?!aj)|min)?", path.read_text(encoding="utf-8", errors="replace"), re.M)
    if not m:
        return None
    r, _ = parse_chord(m.group(1))
    return (r, "minor" if m.group(2) else "major") if r is not None else None


def build(root, beats_path, out_path):
    beats = json.loads(Path(beats_path).read_text(encoding="utf-8"))
    has_score = any(b.get("chord") for b in beats["bars"])
    if has_score:
        halves, src = from_score(beats), "score"
        key = score_key(Path(beats_path).with_name("score.abc")) or key_from_chords(halves)
    else:
        halves, src, chroma = estimate(root, beats)
        key = key_from_chords(halves)
    keys, envs, events, sec_info, freq = plan(beats, halves, key)
    chords = []
    for a, c, r, q in halves:
        n = chord_name(r, q)
        if chords and chords[-1]["name"] == n:
            chords[-1]["end"] = round(c, 3)
        else:
            tn, role = chord_tension(r, q, key[0], key[1])
            chords.append({"start": round(a, 3), "end": round(c, 3), "name": n, "tension": tn, "role": role})
    doc = {"source": src, "key": f"{NAMES[key[0]]} {key[1]}", "tempo_bpm": beats["tempo_bpm"],
           "chords": chords, "common": {chord_name(*k): round(v, 3) for k, v in
                                       sorted(freq.items(), key=lambda kv: -kv[1])},
           "sections": sec_info, "events": events, "freezes": cadences(beats, chords, key[0], key[1]),
           "bars": bar_harmony(beats, chords),
           "keys": keys, "envelopes": envs, "key_fields": ["t", "temperature", "saturation", "brightness", "hue", "tint_r", "tint_g", "tint_b", "ease"]}
    rare = {k for k, v in doc["common"].items() if v < 0.06}
    doc["motifs"] = find_motifs(doc["bars"], rare)
    if not doc["motifs"]:   # no returning progression with a rare chord: the choruses' first 2 bars rhyme instead
        starts = [s["start_bar"] for s in beats["sections"] if s["name"] in ("chorus", "drop", "hook")]
        if len(starts) >= 2:
            doc["motifs"] = [{"id": "A", "chords": [], "n": 2, "starts": starts, "hook": True}]
    Path(out_path).write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc


# ---------------------------------------------------------------- ffmpeg

NEUTRAL = (6500.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
TINT_SH, TINT_MID = 0.22, 0.11   # split-tone depth in shadows / midtones at full strength


# envelope deltas at full depth: (temperature, saturation, brightness, hue)
ENV = {"drain": (400.0, -0.32, -0.08, 0.0, 0.0, 0.0, 0.0), "bloom": (-600.0, 0.38, 0.11, 0.0, 0.0, 0.0, 0.0)}


def env_amount(kind, t, a, b):
    """0..1: drain ramps up (smoothstep) to the downbeat, bloom hits at once and decays over its bar."""
    if not a <= t < b:
        return 0.0
    x = (t - a) / max(b - a, 1e-3)
    if kind == "drain":
        return x * x * (3 - 2 * x)
    return (1 - x) ** 2


def curve(doc, strength=1.0, step=1 / 12):
    """[(t, temp, sat, bri, hue, tint r, g, b)] sampled every `step` s: each key eases (smoothstep) from the current value to
    its target over its ease time, envelopes add on top; strength scales every deviation from neutral."""
    keys = doc["keys"]
    if not keys:
        return []
    envs = doc.get("envelopes", [])
    end = max(c["end"] for c in doc["chords"]) if doc["chords"] else keys[-1][0] + 1
    out, cur, i = [], list(NEUTRAL), 0
    frm, to, t0, d = list(NEUTRAL), list(NEUTRAL), 0.0, 1e-3
    t = 0.0
    while t <= end + 1e-6:
        while i < len(keys) and keys[i][0] <= t + 1e-6:
            k = keys[i]
            frm, to, t0, d = list(cur), [float(x) for x in k[1:8]], k[0], max(k[8], 1e-3)
            i += 1
        x = min(1.0, max(0.0, (t - t0) / d))
        x = x * x * (3 - 2 * x)
        cur = [f + (g - f) * x for f, g in zip(frm, to)]
        v = list(cur)
        for a, b, kind in envs:
            amt = env_amount(kind, t, a, b)
            if amt:
                v = [x + dx * amt for x, dx in zip(v, ENV[kind])]
        out.append((t, *[n + (x - n) * strength for x, n in zip(v, NEUTRAL)]))
        t += step
    return out


MOTION = {"zoom": 0.12, "vignette": 0.85, "soft": 0.5, "glow": 0.55}   # depth of each at full strength


def motion_curve(doc, step=1 / 12):
    """[(t, zoom, vignette, soft, glow)] each 0..1 before strength. Tension (from the chord's job in the key, plus
    the 2-bar drain into a chorus) pushes the camera in and closes a vignette over about half a bar and lets go
    fast (a quarter second) - the breath. Borrowed flat chords go soft (a dreamy blur mix), a lift or a chorus
    bloom flares a glow that dies over a bar."""
    chords = doc["chords"]
    if not chords:
        return []
    bar_s = 240.0 / doc["tempo_bpm"]
    envs = doc.get("envelopes", [])
    lifts = [e["t"] for e in doc["events"] if e["kind"] in ("lift", "bloom")]
    end = chords[-1]["end"]
    out, ts, ss, i, t = [], 0.0, 0.0, 0, 0.0
    while t <= end + 1e-6:
        while i < len(chords) - 1 and chords[i]["end"] <= t:
            i += 1
        c = chords[i]
        target = c.get("tension") or 0.0
        soft_t = 1.0 if c.get("role") in ("borrowed_flat", "shade") else 0.0
        for a, b, kind in envs:
            amt = env_amount(kind, t, a, b)
            if kind == "drain" and amt:
                target = max(target, amt)
            if kind == "bloom" and amt:
                target = 0.0
        tau = bar_s * 0.45 if target > ts else 0.25
        ts += (target - ts) * min(1.0, step / tau)
        ss += (soft_t - ss) * min(1.0, step / 0.5)
        glow = max([(1 - (t - a) / bar_s) ** 2 for a in lifts if a <= t < a + bar_s] or [0.0])
        out.append((t, ts, ts, ss, glow))
        t += step
    return out


def sendcmd(doc, path, t_from=0.0, t_to=None, strength=1.0, motion=0.0, size=None):
    """Write an ffmpeg sendcmd script (times relative to the cut starting at t_from) for the colour (strength)
    and the camera breath (motion; size = (W, H) of the picture). Only changed values are sent."""
    rows = {}
    if strength > 0:
        for t, *v in curve(doc, strength):
            rows.setdefault(round(t, 3), {})["c"] = v
    if motion > 0 and size:
        for t, *v in motion_curve(doc):
            rows.setdefault(round(t, 3), {})["m"] = v
    W, H = size or (0, 0)
    lines, last_c, last_m = [], None, None
    for t in sorted(rows):
        if t < t_from - 0.1 or (t_to is not None and t > t_to + 0.1):
            continue
        cmds = []
        if "c" in rows[t]:
            temp, sat, bri, hue, tr, tg, tb = rows[t]["c"]
            v = (round(temp), round(sat, 3), round(bri, 3), round(hue, 1), round(tr, 3), round(tg, 3), round(tb, 3))
            if v != last_c:
                last_c = v
                sh = [round(x * TINT_SH, 3) for x in v[4:]]
                mid = [round(x * TINT_MID, 3) for x in v[4:]]
                cmds.append(f"colortemperature@hm temperature {v[0]}, eq@hm saturation {v[1]}, "
                            f"eq@hm brightness {v[2]}, hue@hm h {v[3]}, "
                            f"colorbalance@hm rs {sh[0]}, colorbalance@hm gs {sh[1]}, colorbalance@hm bs {sh[2]}, "
                            f"colorbalance@hm rm {mid[0]}, colorbalance@hm gm {mid[1]}, colorbalance@hm bm {mid[2]}")
        if "m" in rows[t]:
            zoom, vig, soft, glow = rows[t]["m"]
            z = 1 + MOTION["zoom"] * motion * zoom
            cw, ch = int(W / z) // 2 * 2, int(H / z) // 2 * 2
            v = (cw, ch, round(MOTION["vignette"] * motion * vig, 3), round(MOTION["soft"] * motion * soft, 3),
                 round(MOTION["glow"] * motion * glow, 3))
            if v != last_m:
                last_m = v
                # normal-mode blend: opacity is the weight of the first input (the clean picture)
                cmds.append(f"crop@hz w {v[0]}, crop@hz h {v[1]}, blend@hs all_opacity {round(1 - v[3], 3)}, "
                            f"blend@hg all_opacity {v[4]}, blend@hv all_opacity {round(1 - v[2], 3)}")
        if cmds:
            lines.append(f"{max(0.0, t - t_from):.3f} " + ", ".join(cmds) + ";")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def filter_escape(p):
    return Path(p).resolve().as_posix().replace(":", "\\:")


def ffmpeg_filter(cmd_path, colour=True, motion=False, size=None, freezes=(), t_from=0.0, fps=24):
    """The finishing chain. Motion: crop@hz (push in) -> scale back; a blurred copy mixed in (blend@hs, soft
    focus); a blurred copy screened on (blend@hg, glow; in RGB, screen on YUV chroma shifts colour); a vignetted
    copy mixed in (blend@hv: vignette's own angle can't take commands); freeze frames at cadences. Colour:
    colorbalance in float (8 bit with pl=1 bands dark gradients into blotches and blows out highlights)."""
    f = f"sendcmd=f='{filter_escape(cmd_path)}'"
    if motion and size:
        W, H = size
        f += (f",crop@hz=w={W}:h={H},scale={W}:{H}:flags=bicubic,format=gbrp,"
              "split[hxa][hxb];[hxb]gblur=sigma=9[hxc];[hxa][hxc]blend@hs=all_mode=normal:all_opacity=1,"
              "split[hxd][hxe];[hxe]gblur=sigma=24[hxf];[hxd][hxf]blend@hg=all_mode=screen:all_opacity=0,"
              "split[hxg][hxh];[hxh]vignette=angle=PI/3.4[hxi];[hxg][hxi]blend@hv=all_mode=normal:all_opacity=1")
        for k, (a, b) in enumerate(freezes):
            n0, n1 = round((a - t_from) * fps), round((b - t_from) * fps) - 1
            if n0 < 1 or n1 < n0:
                continue
            f += f",split[hxz{k}][hxy{k}];[hxz{k}][hxy{k}]freezeframes=first={n0}:last={n1}:replace={n0 - 1}"
    if colour:
        f += ",colortemperature@hm=pl=0.6,format=gbrpf32le,colorbalance@hm,format=yuv444p,eq@hm=eval=frame,hue@hm"
    return f


def debug_ass(doc, path, W=1280, H=720):
    """Overlay for test renders: current chord + section base, events flashed in."""
    def ts(t):
        h, r = divmod(max(t, 0), 3600)
        m, s = divmod(r, 60)
        return f"{int(h)}:{int(m):02d}:{s:05.2f}"
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
             "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV",
             "Style: C,Bahnschrift,46,&H00FFFFFF,&H00000000,&H80000000,1,3,0,1,40,40,36",
             "Style: E,Bahnschrift,40,&H0000E5FF,&H00000000,&H80000000,1,3,0,9,40,40,36", "",
             "[Events]", "Format: Layer, Start, End, Style, Text"]
    for c in doc["chords"]:
        if c["name"]:
            lines.append(f"Dialogue: 0,{ts(c['start'])},{ts(c['end'])},C,{c['name']}")
    for e in doc["events"]:
        lines.append(f"Dialogue: 0,{ts(e['t'])},{ts(e['t'] + 1.6)},E,{e['kind']}: {e['label']}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--beats", default="analysis/beats.json")
    ap.add_argument("--out", default="analysis/harmony.json")
    ap.add_argument("--ass", help="also write a debug overlay (chord names, events)")
    a = ap.parse_args()
    root = Path(a.root)
    doc = build(root, root / a.beats, root / a.out)
    print(f"[harmony] {doc['source']}: key {doc['key']}, {len(doc['chords'])} chord spans, "
          f"{len(doc['events'])} events -> {a.out}")
    print("  common:", ", ".join(f"{k} {v:.0%}" for k, v in list(doc["common"].items())[:8]))
    for s in doc["sections"]:
        print(f"  {s['name']:<9} major {s['major_share']:.0%}  base {s['temperature']}K  {s.get('centre', '')}")
    for e in doc["events"]:
        print(f"  {e['t']:7.2f}s {e['kind']}: {e['label']}")
    held = sum(1 for b in doc["bars"] if not b["change"])
    print(f"  harmonic rhythm: chord changes on {len(doc['bars']) - held} of {len(doc['bars'])} downbeats")
    for m in doc["motifs"]:
        print(f"  motif {m['id']}: {' '.join(m['chords']) or 'chorus opening'} at bars {m['starts']}")
    if a.ass:
        debug_ass(doc, a.ass)


if __name__ == "__main__":
    main()
