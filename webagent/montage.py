"""Character montage (MV type "montage", 人物快剪): many different characters cut on the beat, joined by slanted
panel transitions (reference: AI character edits - a new centred, symmetrical hero shot every bar or so).

GPU work is per CHARACTER, not per cut: each character is one "shot" in shots/shots.json (s001..: one first frame,
one ~5 s LTX clip), and shots/montage.json is the cut - one entry per bar slot {id, start, end, seconds, offset}
that plays a slice of that character's clip (each appearance starts at another point of the clip).
assemble.py --shots shots/montage.json uses the entry's offset."""
import hashlib

CLIP_SECONDS = 5.0
COUNTS = (4, 6, 8, 10, 12)
DEFAULT_N = 8
MAX_CHARS = 16
ACCENTS = ("crimson red", "gold", "electric blue", "hot pink", "emerald green", "amber orange", "violet",
           "cyan")
# the reference look: monochrome chrome / marble, one accent colour, light shafts, ultra detailed CGI
FRAME_STYLE = ("ultra detailed cinematic CGI render, monochrome silver chrome, white marble and black palette, "
               "volumetric light shafts, dramatic rim light, high contrast, sharp focus, 8k, no text, no watermark")
VIDEO_STYLE = "Slow cinematic motion, subtle camera push-in, the figure stays centred in the frame, fine particles drift."
FRAMING = ("centred symmetrical composition, the figure in the middle of the frame facing the camera, "
           "head and upper body filling most of the frame, dark background")


def accent_for(i):
    return ACCENTS[i % len(ACCENTS)]


def clean_chars(chars):
    """[{name, prompt, motion, accent, cast?}] from the page / the model: trimmed, at most MAX_CHARS, no empties."""
    out = []
    for c in chars or []:
        if not isinstance(c, dict) or not str(c.get("prompt") or "").strip():
            continue
        x = {"name": str(c.get("name") or f"#{len(out) + 1}").strip()[:40],
             "prompt": str(c["prompt"]).strip()[:700],
             "motion": str(c.get("motion") or "").strip()[:300] or "hair and light drift gently, a slow breath",
             "accent": str(c.get("accent") or accent_for(len(out))).strip()[:30]}
        if c.get("cast"):
            x["cast"] = str(c["cast"])
        out.append(x)
    return out[:MAX_CHARS]


def char_key(c):
    """Content key of a character: an unchanged character keeps its frame and clip when the list is edited."""
    return hashlib.sha1(f"{c.get('cast') or ''}|{c['prompt']}|{c['accent']}".encode("utf-8")).hexdigest()[:12]


def shot_for(i, c, start=0.0):
    sid = f"s{i + 1:03d}"
    if c.get("cast"):   # cast library character: drawn from its reference picture (image 1)
        frame = {"mode": "edit1", "refs": [f"shots/refs/{sid}_cast.png"],
                 "prompt": f"The character from image 1, {c['prompt']}, {c['accent']} accent light, {FRAMING}. "
                           f"Keep the face, hair, body and outfit of the character in image 1 exactly the same"}
    else:
        frame = {"mode": "t2i", "refs": [], "prompt": f"{c['prompt']}, {c['accent']} accent light, {FRAMING}"}
    return {"id": sid, "section": "montage", "delivery": "", "bars": [0, 0], "start": round(start, 3),
            "end": round(start + CLIP_SECONDS, 3), "seconds": CLIP_SECONDS, "gen_seconds": CLIP_SECONDS,
            "lyrics": [], "members": [], "lipsync": None, "shot": c["name"], "location": "", "figure": True,
            "key": char_key(c), "frame": frame, "video": {"mode": "i2v", "prompt": c["motion"]}}


def _loud(sec):
    n = sec["name"].lower().replace("-", "")
    return ("chorus" in n and "pre" not in n) or "drop" in n or sec.get("mean_energy", 0) >= 0.6


# per-section cut density (人物快剪「剪切密度」): how long one character stays on screen
EVERY = {"beat": ("beat", 1), "2beat": ("beat", 2), "bar": ("bar", 1), "2bar": ("bar", 2), "4bar": ("bar", 4)}
RAMPS = ("auto", "on", "off")


def default_every(sec):
    return "bar" if _loud(sec) else "2bar"


def default_ramp(sec, nxt):
    """Auto: speed up into a loud section from a quieter one (the build into a chorus / drop)."""
    return bool(nxt) and _loud(nxt) and not _loud(sec)


def clean_cut(cut, sections):
    """{section index (str): {every, ramp, pin}} from the page: known values only, defaults left out."""
    idx = {str(x["index"]) for x in sections}
    out = {}
    for k, v in (cut or {}).items():
        if str(k) not in idx or not isinstance(v, dict):
            continue
        x = {}
        if v.get("every") in EVERY:
            x["every"] = v["every"]
        if v.get("ramp") in ("on", "off"):
            x["ramp"] = v["ramp"]
        if v.get("pin"):
            x["pin"] = str(v["pin"])[:40]
        if x:
            out[str(k)] = x
    return out


def _beats_of(b, bpb, n):
    """Bar b split into pieces of n beats (evenly: the bar grid is fitted to the audio)."""
    step = (b["end"] - b["start"]) / bpb
    return [(b["start"] + i * step, b["start"] + min(bpb, i + n) * step) for i in range(0, bpb, n)]


def _section_slots(bars, every, ramp, bpb):
    """[(start, end)] for one section's bars: chunks of the density counted from the section start; with the ramp
    the end speeds up - 2 bars -> 1 bar -> every beat (from 1 bar: half bars -> beats)."""
    unit, k = EVERY[every]
    n = len(bars)
    tail = []
    if ramp and n >= 2:
        if unit == "bar" and k >= 2 and n >= 5:
            tail = [("bars", 2), ("bars", 1), ("beats", 1)]
        elif unit == "bar" and n >= 2:
            tail = [("beats", 2), ("beats", 1)]
        elif unit == "beat" and k >= 2:
            tail = [("beats", 1)]
    t_bars = sum(m if kind == "bars" else 1 for kind, m in tail)
    head, rest = bars[:n - t_bars], bars[n - t_bars:]
    out = []
    if unit == "bar":
        out += [(head[i]["start"], head[min(len(head), i + k) - 1]["end"]) for i in range(0, len(head), k)]
    else:
        for b in head:
            out += _beats_of(b, bpb, k)
    for kind, m in tail:
        if kind == "bars":
            out.append((rest[0]["start"], rest[m - 1]["end"]))
            rest = rest[m:]
        else:
            out += _beats_of(rest[0], bpb, m)
            rest = rest[1:]
    return out


def timeline(beats, rng, ids, t_from=None, t_to=None, cut=None):
    """The cut. Per section (cut = {section index: {every, ramp, pin}}, missing = default): a new character every
    bar in choruses / loud parts, every 2 bars elsewhere; the ramp speeds the cuts up at the end of the section
    (default: into a loud section); a pinned character (its shot id) opens the section. Every section start is a
    cut. A slot longer than the ~5 s clip is split and the same character stays (it plays on in its clip, or starts
    it again: a jump cut, "hold"). Characters go round in a new order each round, never the same one twice in a row
    (a pin may break that); every appearance starts its clip at another point."""
    cut = cut or {}
    bars = [b for b in beats["bars"] if b["end"] - b["start"] > 0.2
            and (not rng or rng[0] <= b["index"] <= rng[1])]
    if not bars or not ids:
        return []
    bpb = int(beats.get("beats_per_bar") or 4)
    sections = beats["sections"]
    secs = {s["index"]: s for s in sections}
    nxt = {s["index"]: (sections[i + 1] if i + 1 < len(sections) else None) for i, s in enumerate(sections)}
    groups = []   # (section index, [bars]) in time order
    for b in bars:
        si = b.get("section_index")
        if not groups or groups[-1][0] != si:
            groups.append((si, []))
        groups[-1][1].append(b)
    slots = []   # [start, end, section index, pin, first of the section]
    for si, gb in groups:
        sec = secs.get(si) or {"name": "", "index": si}
        c = cut.get(str(si)) or {}
        every = c.get("every") or default_every(sec)
        ramp = c.get("ramp") == "on" or (c.get("ramp") != "off" and default_ramp(sec, nxt.get(si)))
        pin = c.get("pin") if c.get("pin") in ids else None
        for k, (a, e) in enumerate(_section_slots(gb, every, ramp, bpb)):
            slots.append([a, e, si, pin if k == 0 else None, k == 0])
    a0 = bars[0]["start"] if t_from is None else t_from
    a1 = bars[-1]["end"] if t_to is None else t_to
    slots[0][0] = min(a0, slots[0][0])   # the intro before the first bar
    slots[-1][1] = max(a1, slots[-1][1])
    pieces = []   # [start, end, section index, pin, hold]
    for a, e, si, pin, _ in slots:
        m = max(1, int(-(-(e - a) // (CLIP_SECONDS - 0.2))))   # slow songs / long holds: never past the clip
        for j in range(m):
            pieces.append([a + (e - a) * j / m, a + (e - a) * (j + 1) / m, si, pin if j == 0 else None, j > 0])
    order, out, seen, prev, r = [], [], {}, None, 0
    n = len(ids)
    for pi, (a, b, si, pin, hold) in enumerate(pieces):
        dur = b - a
        if hold and out:
            sid = prev
            p = out[-1]
            off = p["offset"] + p["seconds"]
            off = round(off, 3) if off + dur <= CLIP_SECONDS + 1e-6 else 0.0
        else:
            if not order:   # a new round: a fixed shuffle per round, not starting with the last one shown
                order = sorted(ids, key=lambda x: hashlib.md5(f"{r}|{x}".encode()).hexdigest())
                r += 1
                if n > 1 and order[0] == prev:
                    order.append(order.pop(0))
            if pin:
                sid = pin
                if sid in order:
                    order.remove(sid)
            else:
                if n > 1 and order[0] == prev and len(order) > 1:
                    order.append(order.pop(0))
                sid = order.pop(0)
            cnt = seen.get(sid, 0)
            seen[sid] = cnt + 1
            spare = max(0.0, CLIP_SECONDS - dur)
            off = round((cnt * 1.37) % (spare + 1e-6), 3) if spare > 0.05 else 0.0
            if pi + 1 < len(pieces) and pieces[pi + 1][4]:
                off = 0.0   # held on: start at the clip start so it plays on as far as it can
        e = {"id": sid, "start": round(a, 3), "end": round(b, 3), "seconds": round(dur, 3),
             "offset": off, "section": (secs.get(si) or {}).get("name", "")}
        if hold:
            e["hold"] = True
        out.append(e)
        prev = sid
    return out


def section_plan(beats, rng, cut):
    """For the page: the sections the cut covers, with their density / ramp (set or default) and pin."""
    sections = beats["sections"]
    used = {b.get("section_index") for b in beats["bars"] if not rng or rng[0] <= b["index"] <= rng[1]}
    out = []
    for i, s in enumerate(sections):
        if s["index"] not in used:
            continue
        c = (cut or {}).get(str(s["index"])) or {}
        nx = sections[i + 1] if i + 1 < len(sections) else None
        out.append({"index": s["index"], "name": s["name"], "start": round(s["start"], 2), "end": round(s["end"], 2),
                    "bars": s.get("n_bars"), "loud": _loud(s), "every": c.get("every") or "",
                    "default_every": default_every(s), "ramp": c.get("ramp") or "auto",
                    "default_ramp": default_ramp(s, nx), "pin": c.get("pin") or ""})
    return out


# used when the model cannot write the characters
DEFAULT_CAST = [
    {"name": "Throne Angel", "prompt": "a white marble angel statue seated on a carved throne, vast feathered wings "
     "spread wide, a cracked porcelain face with closed eyes, a thin halo ring of light above the head",
     "motion": "the wings flutter slowly, dust drifts through a light shaft", "accent": "gold"},
    {"name": "Wired Seraph", "prompt": "a cyborg angel of polished white plating, glowing red cables flowing from "
     "the spine like hair, a mechanical halo, hands folded in prayer", "motion": "the cables sway, the halo turns "
     "slowly, the eyes open", "accent": "crimson red"},
    {"name": "Glass Oracle", "prompt": "a woman in a mirrored mask surrounded by floating shards of crystal, chrome "
     "skin, a high collar of folded metal", "motion": "the crystal shards float and turn around her",
     "accent": "electric blue"},
    {"name": "Chrome Monk", "prompt": "a meditating chrome robot monk with a glowing halo, intricate engraved "
     "plates, smooth reflective head", "motion": "the halo pulses softly, light sweeps across the chrome",
     "accent": "violet"},
    {"name": "Crested Warrior", "prompt": "a beast-headed warrior in ornate silver armour with a tall red crest and "
     "many-eyed feathered wings, symmetrical pose", "motion": "the wings open slowly, feathers ripple",
     "accent": "crimson red"},
    {"name": "Signal Girl", "prompt": "a girl with large mechanical headphones, braided cables rising behind her "
     "like a crown, porcelain skin, silver jacket", "motion": "the cables sway, her hair drifts, a light beam "
     "sweeps past", "accent": "hot pink"},
    {"name": "Golden Saint", "prompt": "a golden-white saint statue inside a giant ring of light, flowing robes "
     "carved in marble, serene face", "motion": "the ring of light turns slowly, dust glitters",
     "accent": "gold"},
    {"name": "Masked Muse", "prompt": "a woman in an ornate filigree mask, shattered crystal blooming around her "
     "shoulders like a collar, silver hair", "motion": "the crystals drift outward, her hair moves in a slow "
     "breeze", "accent": "emerald green"},
]
