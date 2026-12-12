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


def timeline(beats, rng, ids, t_from=None, t_to=None):
    """The cut: a new character every bar in choruses / loud parts, every 2 bars elsewhere (cut at every section
    start). Characters go round in a new order each round, never the same one twice in a row; every appearance of a
    character starts its clip at another point."""
    bars = [b for b in beats["bars"] if b["end"] - b["start"] > 0.2
            and (not rng or rng[0] <= b["index"] <= rng[1])]
    if not bars or not ids:
        return []
    secs = {s["index"]: s for s in beats["sections"]}
    slots, run, cur = [], [], None
    for b in bars:
        sec = secs.get(b.get("section_index"))
        step = 1 if sec and _loud(sec) else 2
        if run and (b.get("section_index") != cur or len(run) >= step
                    or b["end"] - run[0]["start"] > CLIP_SECONDS - 0.2):   # slow songs: never past the clip
            slots.append((run[0]["start"], run[-1]["end"], cur))
            run = []
        run.append(b)
        cur = b.get("section_index")
    if run:
        slots.append((run[0]["start"], run[-1]["end"], cur))
    a0 = bars[0]["start"] if t_from is None else t_from
    a1 = bars[-1]["end"] if t_to is None else t_to
    slots[0] = (min(a0, slots[0][0]), slots[0][1], slots[0][2])   # the intro before the first bar
    slots[-1] = (slots[-1][0], max(a1, slots[-1][1]), slots[-1][2])
    order, out, seen, prev = [], [], {}, None
    n = len(ids)
    for k, (a, b, si) in enumerate(slots):
        if not order:   # a new round: a fixed shuffle per round, not starting with the last one shown
            r = k // n
            order = sorted(ids, key=lambda x: hashlib.md5(f"{r}|{x}".encode()).hexdigest())
            if n > 1 and order[0] == prev:
                order.append(order.pop(0))
        sid = order.pop(0)
        cnt = seen.get(sid, 0)
        seen[sid] = cnt + 1
        dur = b - a
        spare = max(0.0, CLIP_SECONDS - dur)
        off = round((cnt * 1.37) % (spare + 1e-6), 3) if spare > 0.05 else 0.0
        out.append({"id": sid, "start": round(a, 3), "end": round(b, 3), "seconds": round(dur, 3),
                    "offset": off, "section": (secs.get(si) or {}).get("name", "")})
        prev = sid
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
