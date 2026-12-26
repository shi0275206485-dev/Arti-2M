"""Turn Claude's shot rows into a shots/shot_design.py that scripts/build_shots.py understands.

The prompt templates carry the rules learned on the RESCUE production (stage v2): members stand ON
the stage, close-ups keep hands out of frame, mediums keep arms relaxed, no microphones, no dancing.
"""
import importlib.util
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CU = ", framed from the chest up, hands out of frame, no microphone, mouth clearly visible"
MED = ", framed from the waist up, arms relaxed, empty hands, no microphone, mouth clearly visible"
MED2 = ", framed from the waist up, arms relaxed, empty hands, no microphones, faces clearly visible and sharp"
HANDS_CU = ", hands stay out of frame"
HANDS_MED = ", arms stay relaxed with very little hand movement, no dancing"
# non-human members (cast categories animal / creature / object / other): no hands, mouths or "person" wording
NH_CU = ", close framing on its head, sharp detail"
NH_CU_OBJ = ", close framing on it, sharp detail"
NH_MED = ", the whole {n} clearly visible in the frame, sharp detail"
NH_DUO = ", framed so both are fully visible and sharp"


# props / combat: the hand and stand-still rules of the singing-on-stage template fight a shot where someone holds a
# sword or walks (Over the Ridge: "empty hands" next to "holding the cyan blade", "mouth clearly visible" on a
# full-face helmet - QC failed the helmet; "very little hand movement" under a sword fight)
HELD = re.compile(r"\b(hold|holds|holding|held|grip\w*|wield\w*|blade|sword|staff|spear|weapon\w*|hilt|gun|rifle|"
                  r"shield|bow|axe|knife|dagger|touch\w*|palm|fist|strik\w*|swing\w*|parr\w*|block\w*|pistol|handgun|"
                  r"launcher|cola|bottle|cup|"
                  r"fight\w*|clash\w*)\b", re.I)
MOVES = re.compile(r"\b(walk\w*|step\w*|strik\w*|swing\w*|spin\w*|leap\w*|jump\w*|run\w*|fight\w*|push\w*|"
                   r"circl\w*|lung\w*|charg\w*|climb\w*|kneel\w*|rise\w*|rises|dodg\w*|retreat\w*|back\w* away)\b",
                   re.I)
FACE_HIDDEN = re.compile(r"\b(full[- ]face helmet|helmet|visor|mask\w*|hood covering)\b", re.I)
# a fight: the duo template's "faces still turned toward the camera" / "clear space between them" / "waist up" made
# Over the Ridge's sword fights look like two people posing and slapping at each other (user: "像小学生互殴")
FIGHT = re.compile(r"\b(fight\w*|strik\w*|swing\w*|slash\w*|parr\w*|clash\w*|duel\w*|lung\w*|thrust\w*|"
                   r"attack\w*|jab\w*|trad\w* blows|combat|sparr\w*|cut\w*|guard\w*|knocks? the)\b", re.I)
# "fast, full swings" made the second version flail (user: "打斗不要乱挥", 转圈, weapons changing shape, one-handed)
FIGHT_FRAME = (", both hands gripping the weapon, a disciplined fighting stance, weight low, legs in a wide stance, "
               "each weapon keeps its exact shape and colour")
FIGHT_MOTION = (", disciplined two-handed sword fighting like a martial arts duel, both hands stay on the weapons the "
                "whole time, every move is clear and controlled: strike, block, return to guard, no wild flailing, no "
                "spinning around, each weapon keeps its exact shape, length and colour, sparks only where the weapons meet")
# a solo fight shot with "duel / block" wording grew a third figure (Over the Ridge s019) and fast cuts smeared or
# morphed the weapon (s009 blade doubled, s012 staff turned into a glowing blob): alone, slow, one solid weapon
SOLO_FIGHT_MOTION = (", a slow, deliberate solo weapon form, alone in the frame the whole time, both hands stay on the "
                     "weapon, every move is clear and controlled, no wild flailing, no spinning around, the weapon "
                     "stays one solid straight shape with the same length and colour in every frame, crisp and sharp")


# gunfights (Cyber City Nights): the sword wording ("two-handed sword fighting", "sparks where the weapons meet") is
# wrong for guns; only a member who holds a gun gets the gun stance (a bystander hit by gunfire does not)
GUN = re.compile(r"\b(handgun|pistol|rifle|machine gun|minigun|gun|rocket launcher|launcher|bazooka)s?\b", re.I)
GUN_FRAME = ", the gun held firmly and aimed, a steady shooting stance, each gun keeps its exact shape"
# holding a gun is not shooting it: drawing / reloading shots must not get muzzle flashes (user: take cover and draw
# first, then fire)
GUN_HOLD = ", the gun held firmly in hand, each gun keeps its exact shape"
GUN_HOLD_MOTION = ", the gun stays firmly in hand and keeps its exact shape"
SHOOT = re.compile(r"\b(fir(e|es|ed|ing)|shoot\w*|shots?|crossfire)\b", re.I)
GUN_MOTION = (", a controlled cinematic gunfight: the guns stay firmly in hand and keep their exact shape, bright "
              "muzzle flashes and glowing tracer rounds, sparks where the bullets hit, no wild flailing, no spinning "
              "around")
# a rocket launcher fires one rocket, not a stream: GUN_MOTION's "muzzle flashes and tracer rounds" made LTX fire the
# launcher again and again (Cyber City s030, user: "can a rocket launcher fire continuously?")
LAUNCHER = re.compile(r"\b(rocket launcher|launcher|bazooka)s?\b", re.I)
ROCKET_MOTION = (", one single rocket fired only once, a heavy recoil and a cloud of backblast smoke, then the "
                 "launcher stays still and keeps its exact shape")
# someone who is not a member but must be in the frame (the little girl running past): the solo lock names them
EXTRA = re.compile(r"\b(little girl|little boy|young girl|young boy|small child|child|kid|bystander|passer-?by)\b",
                   re.I)


# living things in a shot without members (the dancing animals of Jingle Bells Club)
CROWD = re.compile(r"\b(crowd|animals?|cats?|dogs?|rabbits?|fox(es)?|bears?|penguins?|birds?|horses?|deer|"
                   r"reindeer|dancers?|creatures?)\b", re.I)


# people far behind the member (a beach: surfers and swimmers on the sea): "X is the only person in the frame" would
# contradict them, and "only the scenery moves" would freeze them in an insert
FAR = re.compile(r"\b(surfers?|swimmers?|bathers?|paddle ?boarders?|kayakers?)\b", re.I)


def far_people(r):
    """"surfers and swimmers" named in the action, or ""."""
    found = dict.fromkeys(m.group(1).lower() for m in FAR.finditer(r.get("action") or ""))
    return " and ".join(found)


def armed(r):
    return bool(GUN.search(" ".join([r.get("action") or "", r.get("motion") or ""])))


def shooting(r):
    return bool(SHOOT.search(" ".join([r.get("action") or "", r.get("motion") or ""])))


def extra(r):
    m = EXTRA.search(r.get("action") or "")
    return m.group(1).lower() if m else ""


def _looks(r, members_info):
    return " ".join((members_info.get(m) or {}).get("look", "") for m in r.get("members") or [])


def handles_props(r, members_info):
    return bool(HELD.search(" ".join([r.get("action") or "", r.get("motion") or "", r.get("end_state") or "",
                                       _looks(r, members_info)])))


def fights(r):
    return armed(r) or bool(FIGHT.search(" ".join([r.get("action") or "", r.get("motion") or ""])))


def moves_around(r):
    return bool(MOVES.search(" ".join([r.get("action") or "", r.get("motion") or ""])))


def person_tail(r, members_info, close, duo=False):
    """Framing words for people: no "empty hands" when they hold something, no "mouth clearly visible" unless they
    sing (lip sync) and their face is not hidden under a helmet or mask."""
    held = handles_props(r, members_info)
    # a wide shot shows the whole body (it used to say "waist up" whatever the size)
    parts = ["framed from the chest up" if close else "the whole body visible from head to feet"
             if r.get("size") == "wide" else "framed from the waist up"]
    if not held:
        parts += ["hands out of frame"] if close else ["arms relaxed", "empty hands"]
    parts.append("no microphones" if duo else "no microphone")
    hidden = bool(FACE_HIDDEN.search(_looks(r, members_info)))
    if duo and not hidden:
        parts.append("faces clearly visible and sharp")
    elif not duo and r.get("lipsync") and not hidden:
        parts.append("mouth clearly visible")
    return ", " + ", ".join(parts)


def nature(m):
    """person / creature (has a face: animals, creatures) / object, from the member's cast category or noun."""
    m = m or {}
    cat = m.get("category")
    if cat in ("human", "cartoon") or (not cat and (m.get("noun") or "woman") in ("woman", "man")):
        return "person"
    return "object" if cat == "object" else "creature"


def can_lipsync(m):
    return nature(m) != "object"   # a thing without a mouth cannot be driven by the vocal

# ---- continuity rules adapted from Toonflow's episode-director method (github.com/HBAI-Ltd/Toonflow-app):
# * every cut must change something visible (subject, shot size by >= 2 steps, or camera-angle family), otherwise
#   two independently generated clips meet like a glitchy jump cut;
# * fixed world positions: the first concept member always stands on the audience's left; the screen side is
#   derived from the camera (a back view mirrors it) instead of being left to the model;
# * first-frame lock (gaze, who is the only person in frame) and only targeted "avoid" phrases for real risks.
SIZES = ["close-up", "medium close-up", "medium", "wide"]
ANGLE_FAMILY = {"front": "front", "three-quarter": "front", "side": "side", "low": "low", "high": "high"}
ANGLE_TEXT = {"front": "frontal camera at eye level", "three-quarter": "three-quarter view at eye level",
              "side": "side profile view", "low": "low-angle shot looking up from the stage edge",
              "high": "high-angle shot looking down"}
LIPSYNC_ANGLES = {"front", "three-quarter", "low"}   # audio-driven lip-sync needs a readable mouth


def subject(r):
    return r["kind"], tuple(sorted(r["members"]))


def cut_ok(a, b):
    """True when the cut a -> b changes the subject, the size by >= 2 steps or the camera-angle family."""
    if subject(a) != subject(b):
        return True
    if a["kind"] == "empty" and SequenceMatcher(None, a["action"].lower(), b["action"].lower()).ratio() < 0.6:
        return True   # no people: a different thing in the frame (city -> highway) is already a change of subject
    if abs(SIZES.index(a["size"]) - SIZES.index(b["size"])) >= 2:
        return True
    return ANGLE_FAMILY[a.get("angle", "front")] != ANGLE_FAMILY[b.get("angle", "front")]


def fix_cut(prev, r, long=False):
    """Make r contrast with prev by changing only HOW it is filmed, never what happens: solo shots switch between
    close-up and medium, otherwise the camera angle changes. Returns a note, or None if nothing fits."""
    if r["kind"] == "empty":   # the same view again: jump the shot size (empty shots keep the front angle)
        alt = "close-up" if SIZES.index(prev["size"]) >= 2 else "wide"
        r["size"] = alt
        return f"size -> {alt}"
    if r["kind"] == "solo" and not long:   # long takes never go to a close-up: change the angle instead
        alt = "medium" if SIZES.index(prev["size"]) <= 1 else "close-up"
        if abs(SIZES.index(alt) - SIZES.index(prev["size"])) >= 2:
            r["size"] = alt
            return f"size -> {alt}"
    fam = ANGLE_FAMILY[prev.get("angle", "front")]
    for ang in (["low", "front"] if r.get("lipsync") else ["side", "low", "front", "high"]):
        if ANGLE_FAMILY[ang] != fam and (r["kind"] in ("solo", "duo") or ang == "front"):
            r["angle"] = ang
            return f"angle -> {ang}"
    return None


def fix_cuts(rows, long=False):
    """Repair cuts that would read as jump cuts (see cut_ok). Changes rows in place, returns notes for the log.
    A rhyme shot (design.rhyme) keeps its framing: the shot before it changes instead when that does not break
    its own cut."""
    notes = []
    for i, (prev, r) in enumerate(zip(rows, rows[1:])):
        if not cut_ok(prev, r):
            if r.get("rhyme") and not prev.get("rhyme"):
                trial = dict(prev)
                what = fix_cut(r, trial, long)
                if what and cut_ok(trial, r) and (i == 0 or cut_ok(rows[i - 1], trial)):
                    prev.update(trial)
                    notes.append(f"bar {prev['first_bar']}: changed before rhyme at bar {r['first_bar']}: {what}")
                    continue
            what = fix_cut(prev, r, long)
            notes.append(f"bar {r['first_bar']}: same {r['kind']} {'/'.join(r['members'])} as the shot before at "
                         f"{prev['size']}: {what or 'could not fix'}")
    return notes


def state_chain(rows):
    """Toonflow-style state chain: for each row, the end_state of each member's latest earlier row (where the cut
    has to pick them up; one text when they were last seen together). Sets r["prev_state"] (None = first
    appearance / empty insert)."""
    last = {}   # member -> (row index, end_state)
    for i, r in enumerate(rows):
        seen = sorted({last[m] for m in r["members"] if m in last})
        r["prev_state"] = " / ".join(s for _, s in seen) or None
        if r.get("end_state"):
            for m in r["members"]:
                last[m] = (i, r["end_state"])
    return rows


def _layout(r, members_info, back=False):
    """Screen sides from the fixed stage layout (first concept member on the audience's left)."""
    order = [m for m in members_info if m in r["members"]]
    if len(order) < 2:
        return ""
    left, right = (order[1], order[0]) if back else (order[0], order[1])
    return f", {{{left}}} on the left of the frame and {{{right}}} on the right"


def _gaze(r):
    if re.search(r"\b(look|looking|gaz|glanc|eyes|stare|staring|watch\w*)", r["action"], re.I):
        return ""   # the action already says where they look
    g = r.get("gaze", "camera")
    if r["kind"] == "duo" and fights(r):
        return ", eyes locked on each other, turned toward each other in fighting stances"
    if r["kind"] == "duo":
        return {"camera": ", both looking into the camera",
                "partner": ", glancing at each other with their faces still turned toward the camera",
                "crowd": ", both looking out at the crowd", "down": ", eyes lowered",
                "up": ", eyes raised to the lights"}[g]
    return {"camera": ", looking into the camera", "crowd": ", looking out at the crowd beyond the camera",
            "down": ", eyes lowered", "up": ", eyes raised toward the lights", "partner": ""}[g]


def _build_shots():
    spec = importlib.util.spec_from_file_location("build_shots", ROOT / "scripts" / "build_shots.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def bar_lyrics(beats, root=None):
    """bar -> lyric line, the same as shots.json: from the sung timing (analysis/lyrics_timing.json under the
    project dir `root`) when there is a good one, else spread evenly."""
    mod = _build_shots()
    timing = mod.load_timing(Path(root) / "analysis/beats.json") if root else None
    return mod.bar_lyrics(beats, timing)


def load_harmony(root):
    """analysis/harmony.json (scripts/harmony.py) as {"bars": {index: bar}, "motifs": [...]} or None."""
    f = Path(root) / "analysis/harmony.json" if root else None
    if not f or not f.exists():
        return None
    doc = json.loads(f.read_text(encoding="utf-8"))
    if "bars" not in doc:   # written before the per-bar harmony existed
        return None
    return {"bars": {b["i"]: b for b in doc["bars"]}, "motifs": doc.get("motifs") or []}


def rhyme_marks(harm):
    """bar index -> "RHYME A1" (motif A, first time) at the first bar of each motif occurrence."""
    out = {}
    for m in (harm or {}).get("motifs", []):
        for k, st in enumerate(m["starts"]):
            out[st] = f"RHYME {m['id']}{k + 1}"
    return out


def harmony_cell(hb, mark=None):
    """'=' when the chord holds from the bar before, the chord(s), tension / home, the rhyme mark."""
    if not hb or not hb["names"]:
        return mark or ""
    t = hb.get("tension")
    txt = ("" if hb["change"] else "= ") + "-".join(hb["names"])
    txt += " tension" if t is not None and t >= 0.55 else " home" if t == 0 else ""
    return txt + (f" {mark}" if mark else "")


def norm_line(t):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", (t or "").lower())).strip()


def load_imagery(root, beats):
    """analysis/imagery.json (engine.ensure_imagery: brain.lyric_images) with the bars where each picked line
    starts being sung (every occurrence): {"images": [{line, word, image, bars}], "motif": {...} | None}."""
    f = Path(root) / "analysis/imagery.json" if root else None
    if not f or not f.exists():
        return None
    doc = json.loads(f.read_text(encoding="utf-8"))

    def run_starts(lyr):   # normalised line -> first bars of each run of bars singing it
        out, prev = {}, None
        for i in sorted(lyr):
            n = norm_line(lyr[i])
            if n and (n != prev or i - 1 not in lyr):
                out.setdefault(n, []).append(i)
            prev = n
        return out
    sung = run_starts(bar_lyrics(beats, root))
    sheet = None   # lines Whisper did not find (it matched 15 of 24 in a test): where the sheet puts them

    lyr_f = Path(root) / "lyrics.txt"
    order = [norm_line(x) for x in (lyr_f.read_text(encoding="utf-8").splitlines() if lyr_f.exists() else [])
             if x.strip() and not re.match(r"^\s*[\[(]", x)]

    def between(key):
        """Last resort: the line's place in the lyrics sheet, between the nearest lines before and after it that
        were found (interpolated by line count; one bar)."""
        ks = [k for k, n in enumerate(order) if n == key or key in n]
        if not ks:
            return []
        k = ks[0]
        # anchors: lines written once in the sheet and found once (a repeated "Close to me" anchored a verse-2
        # line into the first chorus); no anchor on one side -> no place (a line Whisper never heard may not be
        # sung at all)
        first = lambda n: sung[n][0] if order.count(n) == 1 and len(sung.get(n, [])) == 1 else None
        before = next(((a, first(order[a])) for a in range(k - 1, -1, -1) if first(order[a]) is not None), None)
        after = next(((c, first(order[c])) for c in range(k + 1, len(order)) if first(order[c]) is not None
                      and (not before or first(order[c]) > before[1])), None)
        if before and after:
            return [round(before[1] + (after[1] - before[1]) * (k - before[0]) / (after[0] - before[0]))]
        return []

    def bars_of(item):
        nonlocal sheet
        key = norm_line(item.get("line"))
        hit = lambda st: sorted(b for n, bs in st.items() if key and (n == key or key in n) for b in bs)
        if hit(sung):
            return hit(sung)
        if sheet is None:
            sheet = run_starts(_build_shots().bar_lyrics(beats, None))
        return hit(sheet) or (between(key) if key else [])
    imgs = [dict(it, bars=bars_of(it)) for it in doc.get("images") or []]
    motif = dict(doc["motif"], bars=bars_of(doc["motif"])) if doc.get("motif") else None
    if motif:
        # the hook line often starts on the pickup, 1-2 bars before its chord progression comes back (a RHYME):
        # the motif belongs to that rhyme shot. Left on the bar before, the model filmed the rhyme's return as a
        # motif insert (Stay Close to Me: 3 of 4 rhymes became shadow inserts)
        rh = set(rhyme_marks(load_harmony(root)))
        motif["bars"] = sorted({next((b + d for d in (1, 2) if b + d in rh), b) for b in motif["bars"]})
    return {"images": [it for it in imgs if it["bars"]], "motif": motif if motif and motif["bars"] else None}


def imagery_marks(img):
    """bar -> 'MOTIF: <picture>' / 'IMAGE: <picture>' (the motif wins on a shared bar)."""
    out = {}
    for it in (img or {}).get("images", []):
        for b in it["bars"]:
            out[b] = f"IMAGE: {it['image']}"
    if (img or {}).get("motif"):
        for b in img["motif"]["bars"]:
            out[b] = f"MOTIF: {img['motif']['image']}"
    return out


_STOP = set("the a an and of in on at to with from into onto over under her his their its them they she he it is "
            "are as by for while each other one two both slowly softly gently behind front".split())


def imagery_coverage(rows, img):
    """Share of IMAGE / MOTIF bars whose shot names the picture (a content word of it, first 5 letters, in the
    shot's action or motion), and the misses as feedback lines."""
    marks = imagery_marks(img)
    if not marks:
        return 1.0, []
    hit, misses = 0, []
    for b, m in sorted(marks.items()):
        r = next((r for r in rows if r["first_bar"] <= b <= r["last_bar"]), None)
        if not r:
            continue
        words = [w[:5] for w in re.findall(r"[a-z]+", m.split(":", 1)[1].lower()) if w not in _STOP and len(w) > 3]
        text = f"{r.get('action', '')} {r.get('motion', '')}".lower()
        if any(w in text for w in words):
            hit += 1
        else:
            misses.append(f"bar {b} ({m}) is in the shot {r['first_bar']}-{r['last_bar']}, which does not show it")
    return hit / max(1, hit + len(misses)), misses


def bars_text(beats, rng=None, root=None):
    """The bar grid for the model; rng = (first_bar, last_bar) limits it to the part of the song being made.
    With analysis/harmony.json a harmony column is added (brain.HARMONY_DESIGN), with analysis/imagery.json a
    lyric-picture column (brain.IMAGERY_DESIGN)."""
    lyr = bar_lyrics(beats, root)
    harm = load_harmony(root)
    marks = rhyme_marks(harm)
    img = load_imagery(root, beats)
    pics = imagery_marks(img)
    secs = beats["sections"]
    lines = []
    for b in beats["bars"]:
        if rng and not rng[0] <= b["index"] <= rng[1]:
            continue
        s = secs[b["section_index"]]
        name = s["name"] + (f" ({s['delivery']})" if s.get("delivery") else "")
        line = f"{b['index']}\t{name}\t{'vocal' if b['vocal'] else '-'}\t{b['energy']:.2f}\t{lyr.get(b['index'], '')}"
        if harm:
            line += "\t" + harmony_cell(harm["bars"].get(b["index"]), marks.get(b["index"]))
        if img:
            line += "\t" + pics.get(b["index"], "")
        lines.append(line)
    return "\n".join(lines)


def harmonic_cuts(rows, beats, harm, lo=1, hi=None):
    """Cuts follow the harmony (the model is told, code makes sure): a cut that lands on a bar where the chord of
    the bar before holds on moves one bar to where the chord changes; every rhyme (returning progression) starts a
    shot - by moving a cut next to it, or splitting the shot there. Section starts and locked rows stay. lo / hi:
    shot length limits in bars (long takes). Rows must be sorted and contiguous; changed in place. Returns notes."""
    if not harm or not rows:
        return []
    hb, notes = harm["bars"], []
    sec_starts = {s["start_bar"] for s in beats["sections"]}
    must = set(rhyme_marks(harm))
    n = lambda r: r["last_bar"] - r["first_bar"] + 1
    good = lambda b: b in sec_starts or b in must or (hb.get(b) or {}).get("change", True)
    hi = hi or 10 ** 6

    def movable(a, b, to):
        """Can the cut between rows a and b move to bar `to`?"""
        if a.get("locked") or b.get("locked"):
            return False
        la, lb = to - a["first_bar"], b["last_bar"] - to + 1
        return lo <= la <= hi and lo <= lb <= hi

    for a, b in zip(rows, rows[1:]):
        cut = b["first_bar"]
        if good(cut):
            continue
        for to in sorted((cut - 1, cut + 1), key=lambda x: (x not in must, x)):
            if to in must or (hb.get(to) or {}).get("change"):
                if movable(a, b, to):
                    a["last_bar"], b["first_bar"] = to - 1, to
                    notes.append(f"cut at bar {cut} (chord held) -> bar {to} (chord change)")
                    break
    i = 0
    while i < len(rows):   # rhymes inside a shot: move the nearest cut onto them, or split there
        r = rows[i]
        inside = [m for m in sorted(must) if r["first_bar"] < m <= r["last_bar"]]
        if not inside or r.get("locked"):
            i += 1
            continue
        m = inside[0]
        if i > 0 and m - r["first_bar"] == 1 and movable(rows[i - 1], r, m):
            rows[i - 1]["last_bar"], r["first_bar"] = m - 1, m
            notes.append(f"cut moved to bar {m} (rhyme)")
            continue
        if i + 1 < len(rows) and r["last_bar"] + 1 - m == 1 and movable(r, rows[i + 1], m):
            r["last_bar"], rows[i + 1]["first_bar"] = m - 1, m
            notes.append(f"cut moved to bar {m} (rhyme)")
            continue
        if m - r["first_bar"] >= lo and r["last_bar"] - m + 1 >= lo:
            tail = dict(r, first_bar=m)
            if r.get("end_state"):
                tail["action"] = r["end_state"]
            r["last_bar"] = m - 1
            rows.insert(i + 1, tail)
            notes.append(f"shot {r['first_bar']}-{tail['last_bar']} split at bar {m} (rhyme)")
        i += 1
    return notes


def _pic_words(text):
    """Content words of a picture (first 5 letters), as imagery_coverage matches them."""
    return [w[:5] for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in _STOP and len(w) > 3]


def _shows(r, words):
    """Two content words of the picture in the shot (one is too loose: "warm" is in half the actions)."""
    text = f"{r.get('action', '')} {r.get('motion', '')}".lower()
    return sum(w in text for w in set(words)) >= min(2, len(set(words)))


def motif_check(rows, img, harm, beats):
    """Soft problems where the lyric motif meets the harmony rhyme (Stay Close to Me: the motif - two shadows on a
    wall - fell next to the returns of the chorus progression, the model filmed those returns as shadow inserts
    and the MV had 8 of them): more than one empty motif insert per section, a rhyme return whose kind / members
    differ from its first time. Feedback lines for the one redesign."""
    issues = []
    motif = (img or {}).get("motif")
    if motif:
        words = _pic_words(motif["image"])
        sec = {b["index"]: b["section_index"] for b in beats["bars"]}
        per = {}
        for r in rows:
            if not r["members"] and _shows(r, words):
                per.setdefault(sec.get(r["first_bar"]), []).append(r["first_bar"])
        extra = [b for bars in per.values() for b in bars[1:]]
        if extra:
            issues.append(f"{sum(map(len, per.values()))} empty inserts of the motif ({motif['image']}); only one "
                          f"per chorus: at bars {', '.join(map(str, extra))} show it inside a people shot instead "
                          f"(behind / around the members), the singers stay on screen")
    for m in (harm or {}).get("motifs", []):
        occ = [(st, next((r for r in rows if r["first_bar"] <= st <= r["last_bar"]), None)) for st in m["starts"]]
        ref = occ[0][1]
        if not ref:
            continue
        for k, (st, r) in enumerate(occ[1:], 2):
            if r and (r["kind"] != ref["kind"] or set(r["members"]) != set(ref["members"])):
                who = f"{ref['kind']} of {' and '.join(ref['members'])}" if ref["members"] else ref["kind"]
                issues.append(f"RHYME {m['id']}{k} (bar {st}) is {'an' if r['kind'][0] in 'aeiou' else 'a'} {r['kind']} shot, but {m['id']}1 (bar "
                              f"{ref['first_bar']}) is a {who}: a rhyme keeps the kind and members of its first "
                              f"time (put a MOTIF picture inside it)")
    return issues


def rhyme(rows, harm, beats=None):
    """Visual rhyme: every return of a motif is filmed like its first time - same size, angle and light (people
    shots never take a wide size from an empty insert; lip-sync keeps a readable angle). A return that came back
    as an empty insert while the first time has people (the lyric motif took it over) gets the first time's kind
    and members back, its picture kept behind them. Marks r["rhyme"] so fix_cuts changes the neighbour instead.
    Returns notes."""
    notes = []
    vocal = {b["index"] for b in (beats or {}).get("bars", []) if b.get("vocal")}
    for m in (harm or {}).get("motifs", []):
        occ = [next((r for r in rows if r["first_bar"] == st), None) for st in m["starts"]]
        occ = [r for r in occ if r]
        if len(occ) < 2:
            continue
        # the reference is A1 - or, when A1 itself came back as an insert while a return has people, that return
        ref = next((r for r in occ if r["members"]), occ[0]) if not occ[0]["members"] else occ[0]
        for k, r in enumerate(occ, 1):
            r["rhyme"] = f"{m['id']}{k}"
            if r is ref or r.get("locked"):
                continue
            ch = []
            if ref["members"] and not r["members"]:
                # the insert's picture without its camera words ("shown in a close-up view")
                pic = ", ".join(x for x in re.split(r"\s*,\s*", r.get("action") or "")
                                if x and not re.search(r"close-up|\bview\b|\bshot\b|camera|frame|zoom|wide", x))
                base = (ref.get("end_state") or ref["action"]).rstrip(" .")
                r.update(kind=ref["kind"], members=list(ref["members"]), size=ref["size"],
                         gaze=ref.get("gaze", "camera"), motion=ref.get("motion", ""),
                         action=f"{base}; behind them, {pic[0].lower() + pic[1:]}" if pic else base,
                         end_state=ref.get("end_state", ""))
                if ref.get("location"):
                    r["location"] = ref["location"]
                sung = any(b in vocal for b in range(r["first_bar"], r["last_bar"] + 1))
                r["lipsync"] = ref.get("lipsync") if sung and ref.get("lipsync") in r["members"] else None
                ch.append("kind and members (was an empty insert)")
            if r.get("light") != ref.get("light"):
                r["light"] = ref["light"]
                ch.append("light")
            people = lambda x: x["kind"] in ("solo", "duo")
            if people(r) == people(ref) and not (people(r) and ref["size"] == "wide") and r["size"] != ref["size"]:
                r["size"] = ref["size"]
                ch.append("size")
            ang = ref.get("angle", "front")
            if r.get("angle") != ang and (not r.get("lipsync") or ang in LIPSYNC_ANGLES) \
                    and (r["kind"] in ("solo", "duo") or ang == "front"):
                r["angle"] = ang
                ch.append("angle")
            notes.append(f"bar {r['first_bar']}: rhyme {m['id']}{k} of bar {ref['first_bar']}"
                         + (f" ({', '.join(ch)} copied)" if ch else ""))
    return notes


def _esc(text):
    return text.replace("{", "(").replace("}", ")")


def _placeholders(text, names):
    text = _esc(text)
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(n)}\b", "{" + n + "}", text)
    return text


def _motion(text, members_info):
    for n, m in sorted(members_info.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"\b{re.escape(n)}\b", m.get("video_desc") or f"the {m.get('noun', 'woman')}", text)
    return text


def _short(text, r, members_info):
    """Names -> "the woman" / "the man" when that is unambiguous in this shot (the motion already described them
    in full), else the full video_desc."""
    nouns = [members_info[n].get("noun", "woman") for n in r["members"] if n in members_info]
    if len(set(nouns)) < len(nouns):
        return _motion(text, members_info)
    for n in sorted(r["members"], key=len, reverse=True):
        if n in members_info:
            text = re.sub(rf"\b{re.escape(n)}\b", f"the {members_info[n].get('noun', 'woman')}", text)
    return _motion(text, members_info)


MAX_MODEL_BARS = 4   # longest shot a model-written design may have (the brief asks for 1-2 bars)


def fit_lengths(rows, hi):
    """Long-take designs: make every row at most `hi` bars without asking the model again (told to split one
    9-bar row, the local model cut the whole song into 1-3 bar shots). Extra bars move to a neighbour that has
    room; a row still too long is cut into equal pieces, each later piece starting from the pose the previous one
    ends in. rows must be sorted and contiguous. Returns (rows, notes)."""
    rows, notes = [dict(r) for r in rows], []
    n = lambda r: r["last_bar"] - r["first_bar"] + 1
    for i, r in enumerate(rows):
        if n(r) <= hi:
            continue
        if i + 1 < len(rows) and n(rows[i + 1]) < hi:   # give the last bars to the next shot
            k = min(n(r) - hi, hi - n(rows[i + 1]))
            r["last_bar"] -= k
            rows[i + 1]["first_bar"] -= k
            notes.append(f"bars {r['last_bar'] + 1}-{r['last_bar'] + k} moved to the next shot")
        if n(r) > hi and i > 0 and n(rows[i - 1]) < hi:  # and the first bars to the previous one
            k = min(n(r) - hi, hi - n(rows[i - 1]))
            r["first_bar"] += k
            rows[i - 1]["last_bar"] += k
            notes.append(f"bars {r['first_bar'] - k}-{r['first_bar'] - 1} moved to the shot before")
    out = []
    for r in rows:
        if n(r) <= hi:
            out.append(r)
            continue
        parts = -(-n(r) // hi)
        size, start = n(r) / parts, r["first_bar"]
        notes.append(f"bars {r['first_bar']}-{r['last_bar']} cut into {parts} shots")
        for j in range(parts):
            end = r["first_bar"] + round(size * (j + 1)) - 1
            piece = dict(r, first_bar=start, last_bar=end)
            if j and r.get("end_state"):
                piece["action"] = r["end_state"]
            out.append(piece)
            start = end + 1
    return out, notes


def long_take_fixes(rows, beats, members_info):
    """Rules of long takes the model does not keep reliably (local Gemma: 4 close-ups and 3 sung duo shots without
    lip-sync in one 14-shot design): people are never closer than medium close-up (a 16 s take drifts in by
    itself), and a people shot whose motion sings over vocal bars gets a lip-sync member (duos alternate who
    leads). Changes rows in place, returns notes."""
    vocal = {b["index"]: b["vocal"] for b in beats["bars"]}
    notes, last = [], None
    for r in rows:
        if r["members"] and r["size"] == "close-up":
            r["size"] = "medium close-up"
            notes.append(f"bar {r['first_bar']}: close-up -> medium close-up (long take)")
        if r.get("lipsync"):
            last = r["lipsync"]
            continue
        can = [m for m in r["members"] if can_lipsync(members_info.get(m))]
        sung = any(vocal.get(i) for i in range(r["first_bar"], r["last_bar"] + 1))
        if r["kind"] in ("solo", "duo") and can and sung and re.search(r"\bsing", r.get("motion") or "", re.I):
            r["lipsync"] = next((m for m in can if m != last), can[0]) if r["kind"] == "duo" else can[0]
            last = r["lipsync"]
            if r["angle"] not in LIPSYNC_ANGLES:
                r["angle"] = "three-quarter"
            notes.append(f"bar {r['first_bar']}: sung {r['kind']} shot -> lip-sync {r['lipsync']}")
    return notes


# labels of the bar grid (harmony / lyric-picture columns) that models echo into the action: "(MOTIF)",
# "(RHYME A1)", "RHYME A2:", "(IMAGE: ...)", "MOTIF:"
GRID_TAGS = re.compile(r"\s*[\[(](?:RHYME|MOTIF|IMAGE|LYRIC PICTURE)\b[^)\]]*[)\]]|\b(?:RHYME [A-C]\d*|MOTIF|IMAGE)\s*:\s*",
                       re.I)
# ...and as a bare upper-case word at the end of a clause: "two shadows on the back wall, MOTIF"
# or a bare rhyme label in front: "A1: IVE1 and IVE2 sitting..."
GRID_WORDS = re.compile(r"\s*[,;]?\s*\b(?:MOTIF|RHYME(?: [A-C]\d*)?)\b(?=\s*(?:[,;.]|$))|^\s*[A-C]\d\s*:\s*")


def _as_empty(r):
    """A row of a project without members (visualizer) as an empty shot. When the concept's subjects are characters
    (a reindeer in a jacket, a cat in a party hat) the local model casts them as members, three times in a row
    (Jingle Bells): keep them in the picture by naming them in the action instead of rejecting the design."""
    r = dict(r)
    text = (r.get("action") or "").lower()
    missing = [m for m in r["members"] if m.lower() not in text]
    if missing:
        r["action"] = " and ".join("the " + re.sub(r"^the ", "", m.lower()) for m in missing) + ", " + (r.get("action") or "")
    r.update(kind="empty", members=[], lipsync=None)
    return r


def validate(rows, beats, members, rng=None, locations=None):
    """Return (fixed_rows, errors). Small problems are fixed, structural ones reported.
    rng = (first_bar, last_bar): the rows must cover exactly these bars (default: the whole song).
    locations: location keys (story mode); every row gets a valid one."""
    vocal = {b["index"]: b["vocal"] for b in beats["bars"]}
    # bar numbers, not list positions: after a bar shift (align_fix) the first bars may be gone
    first, last = rng or (beats["bars"][0]["index"], beats["bars"][-1]["index"])
    errors, fixed = [], []
    rows = sorted(rows, key=lambda r: r["first_bar"])
    expect = first
    for r in rows:
        if r["first_bar"] != expect:
            errors.append(f"row starting at bar {r['first_bar']}: expected it to start at bar {expect} "
                          f"(gap or overlap)")
        if r["last_bar"] < r["first_bar"]:
            errors.append(f"row {r['first_bar']}: last_bar < first_bar")
        expect = r["last_bar"] + 1
        if not members:
            r = _as_empty(r)
        unknown = [m for m in r["members"] if m not in members]
        if unknown:
            errors.append(f"row {r['first_bar']}: unknown members {unknown}")
        need = {"solo": 1, "duo": 2, "stage_wide": 2, "back_view": 2, "empty": 0}[r["kind"]]
        if len(members) >= need and len(r["members"]) != need:
            errors.append(f"row {r['first_bar']}: kind {r['kind']} needs {need} members, got {r['members']}")
        r = dict(r)
        for k in ("action", "motion", "end_state"):   # grid labels the model copies in would reach the image prompts
            if r.get(k):
                r[k] = GRID_WORDS.sub("", GRID_TAGS.sub("", r[k])).strip()
        if r["kind"] in ("stage_wide", "back_view"):
            r["size"] = "wide"
        if r["lipsync"] and (r["lipsync"] not in r["members"] or r["kind"] in ("stage_wide", "back_view", "empty")):
            r["lipsync"] = None
        if r["lipsync"] and not any(vocal.get(i) for i in range(r["first_bar"], r["last_bar"] + 1)):
            r["lipsync"] = None
        r.setdefault("angle", "front")   # rows designed before angle/gaze existed
        r.setdefault("gaze", "camera")
        r["end_state"] = (r.get("end_state") or "").strip() if r["members"] else ""
        if r["kind"] in ("stage_wide", "back_view"):
            r["angle"] = "front"
        if r["lipsync"] and r["angle"] not in LIPSYNC_ANGLES:
            r["angle"] = "three-quarter"
        if r["kind"] != "duo" and r["gaze"] == "partner":
            r["gaze"] = "camera"
        if locations:
            if r.get("location") not in locations:
                r["location"] = fixed[-1]["location"] if fixed else locations[0]
        else:
            r.pop("location", None)
        fixed.append(r)
    if expect != last + 1:
        errors.append(f"rows end at bar {expect - 1}, but they must cover bars {first}..{last}")
    return fixed, errors


_FILLER = re.compile(r"\b(still|both|and|the|a|an|at|to|with|is|are|on|in|each|other|together|while)\b")
_GENERIC = re.compile(r"^(looking|looks|facing|smiling|smiles|standing|stands|gazing|staring)\b")


def _norm_action(r, members):
    t = (r.get("action") or "").lower()
    for m in members:
        t = re.sub(rf"\b{re.escape(m.lower())}('s)?\b", " ", t)
    t = _FILLER.sub(" ", re.sub(r"[^a-z' ]", " ", t))
    return " ".join(t.split())


def variety(rows, members, plate="", subjects=()):
    """Soft problems of a structurally valid design: generic or repeated actions, the stage never used.
    Returned as feedback for one redesign (the design is accepted if they persist)."""
    issues = []
    people = [r for r in rows if r["members"]]
    norm = {r["first_bar"]: _norm_action(r, members) for r in rows}
    generic = [r["first_bar"] for r in people if not r.get("lipsync")   # singing is the action of a lip-sync shot
               and (len(norm[r["first_bar"]].split()) < 5 or _GENERIC.match(norm[r["first_bar"]]))]
    if people and len(generic) > len(people) * 0.25:
        issues.append(f"{len(generic)} of {len(people)} people shots have no real action (rows starting at bars "
                      f"{', '.join(map(str, generic[:12]))}): give each a pose + place on the stage + expression, "
                      "not just 'looking at the camera' / 'smiling'")
    seen = {}
    for r in rows:
        seen.setdefault(norm[r["first_bar"]], []).append(r["first_bar"])
    rep = [bars for a, bars in seen.items() if a and len(bars) > 1]
    if rep:
        issues.append("repeated actions (same wording in rows starting at bars "
                      + "; ".join(", ".join(map(str, b)) for b in rep[:6]) + "): make each shot different")
    props = [w for w in ("car", "convertible", "stairs", "staircase", "railing", "platform", "bench", "piano",
                         "motorcycle", "sofa", "couch", "throne", "swing", "ladder", "booth", "table")
             if re.search(rf"\b{w}\b", plate.lower())]
    if props and people:
        used = [r for r in people if any(re.search(rf"\b{w}\b", (r.get("action") or "").lower()) for w in props)]
        if len(used) < max(2, len(people) // 5):
            issues.append(f"the stage has a {props[0]} but only {len(used)} of {len(people)} people shots use it: "
                          "let members lean on, sit on/in or stand beside it in about a third of the shots")
    if subjects and not people:   # visualizer: the brief's subjects (cars, ...) must actually be on screen
        from .brain import subject_words
        words = subject_words(subjects)
        shown = [r for r in rows if any(re.search(rf"\b{w}\b", (r.get("action") or "").lower()) for w in words)]
        if len(shown) < len(rows) / 2:
            issues.append(f"only {len(shown)} of {len(rows)} rows show the subjects ({'; '.join(subjects)}): name "
                          "one of them in the action of at least two thirds of the rows; light/particles only as "
                          "accents")
    return issues


def _angle(r, story=False):
    a = ANGLE_TEXT[r.get("angle", "front")]
    return a.replace(" from the stage edge", "") if story else a


STAGE_SOLO = "standing on the raised stage, the stage floor under {p} feet and the back wall close behind {o}"
STAGE_OBJ = "resting on the raised stage floor, the back wall close behind it"
STAGE_DUO = "both standing on the raised stage, the stage floor under their feet and the back wall close behind them"


def frame_prompt(r, lights, members_info, vmode="stage"):
    names = list(members_info)
    story = vmode == "story"
    light = lights.get(r["light"], r["light"])
    action = _placeholders(r["action"], r["members"])
    one = r["members"][0] if r["members"] else None
    nat = nature(members_info.get(one)) if one else "person"
    pron = "its" if nat != "person" else "his" if one and (members_info.get(one) or {}).get("noun") == "man" \
        else "her"
    k = r["kind"]
    if k == "solo":
        close = r["size"] in ("close-up", "medium close-up")
        if nat == "person":
            tail = person_tail(r, members_info, close)
        else:
            tail = (NH_CU_OBJ if nat == "object" else NH_CU) if close else \
                NH_MED.format(n=members_info[one].get("noun") or "character")
        if "{" + one + "}" not in action:
            action = "{" + one + "} " + action
        obj = {"her": "her", "his": "him", "its": "it"}[pron]
        where = ("in the location" if story else STAGE_OBJ if nat == "object" else STAGE_SOLO.format(p=pron, o=obj))
        gaze = "" if nat == "object" else _gaze(r)
        if fights(r):   # no "looking out at the crowd" in a sword fight: the opponent is just off screen
            gaze = (("" if "{" in gaze or not gaze else ", eyes fixed on an opponent just outside the frame") +
                    ((GUN_FRAME if shooting(r) else GUN_HOLD) if armed(r) else FIGHT_FRAME))
        x = extra(r)
        far = far_people(r)
        lock = (f"{{{one}}} is the only person in the foreground, the {far} far behind on the sea are tiny" if far else
                f"{{{one}}} and the {x} are the only two people in the frame" if x else
                f"{{{one}}} is the only {'person' if nat == 'person' else 'character'} in the frame")
        return f"{action}{gaze}, {_angle(r, story)}, {where}, {light}{tail}, {lock}"
    if k == "duo":
        a, b = r["members"][:2]
        people = all(nature(members_info.get(x)) == "person" for x in (a, b))
        if "{" + a + "}" not in action:
            action = "{" + a + "} and {" + b + "} " + action
        where = "both in the location" if story else STAGE_DUO
        fight = fights(r)
        tail = person_tail(r, members_info, False, duo=True) if people else NH_DUO
        if fight and r["size"] == "wide":
            tail = tail.replace("framed from the waist up", "both whole bodies visible from head to feet")
        ff = ((GUN_FRAME if shooting(r) else GUN_HOLD) if armed(r) else FIGHT_FRAME) if fight else ""
        return (f"{action}{_layout(r, members_info)}{_gaze(r)}{ff}, {_angle(r, story)}, "
                f"{where}, {light}{tail}, exactly two {'people' if people else 'characters'} in the frame, "
                + ("two separate bodies" if fight else "two separate bodies with clear space between them"))
    if k in ("stage_wide", "back_view") and len(r["members"]) < 2:   # one-member project (validate allows it)
        a = r["members"][0] if r["members"] else None
        who = f"{{{a}}}" if a else "the place"
        if k == "back_view":
            return (f"{who} seen from behind, looking into the {'location' if story else 'stage lights'}, "
                    f"back to the camera, {action}, {light}, {who} is the only person in the frame")
        return (f"Wide establishing shot of {who} {'in the location' if story else 'on the stage'}, {action}, "
                f"{light}, the whole place visible around {'them' if a else 'it'}"
                + (f", {who} is the only person in the frame" if a else ""))
    if k == "stage_wide" and story:
        a, b = r["members"][:2]
        return (f"Wide establishing shot of {{{a}}} and {{{b}}} in the location{_layout(r, members_info)}, {action}, "
                f"{light}, the whole place visible around them")
    if k == "back_view" and story:
        a, b = r["members"][:2]
        return (f"{{{a}}} and {{{b}}} seen from behind{_layout(r, members_info, True)}, looking into the location, "
                f"their backs to the camera, {action}, {light}")
    if k == "stage_wide":
        a, b = r["members"][:2]
        return (f"Wide shot from the crowd of {{{a}}} and {{{b}}} standing side by side on the raised stage"
                f"{_layout(r, members_info)}, {action}, "
                f"{light}, the stage floor and the back wall around them, silhouettes of the audience's heads at the "
                f"bottom of the frame")
    if k == "back_view":
        a, b = r["members"][:2]
        return (f"{{{a}}} and {{{b}}} seen from behind them at the back of the stage{_layout(r, members_info, True)}, "
                f"both facing a huge crowd below the stage, their backs to the camera, {action}, {light}")
    # empty insert: names of members may appear as small figures; keep them as plain text
    return _esc(r["action"]) + f", {_angle(r, story)}, {light}"


def motion_prompt(r, members_info, vmode="stage"):
    m = _motion(r["motion"], members_info)
    if r.get("end_state"):   # where the next shot of these members picks them up
        m = m.rstrip(" .") + ", the shot ends with " + _short(r["end_state"], r, members_info).rstrip(" .")
    k = r["kind"]
    nats = [nature(members_info.get(x)) for x in r["members"]]
    if fights(r) and k in ("solo", "duo"):
        if armed(r):
            fire = (ROCKET_MOTION if LAUNCHER.search(" ".join([r.get("action") or "", r.get("motion") or ""]))
                    else GUN_MOTION)
            m = m.rstrip(" .") + (fire if shooting(r) else GUN_HOLD_MOTION) + \
                ("" if k == "duo" or extra(r) else ", nobody else enters the frame")
        else:
            m = m.rstrip(" .") + (FIGHT_MOTION if k == "duo" else SOLO_FIGHT_MOTION)
    if k == "solo" and nats and nats[0] != "person":
        n = members_info.get(r["members"][0], {}).get("noun") or "character"
        return m + (", it moves all by itself" if nats[0] == "object" else f", natural {n} movement")
    act = handles_props(r, members_info) or moves_around(r)   # a sword fight / a walk: no stand-still rules
    if k == "solo":
        if act:
            return m + ", natural movement, the body stays in proportion"
        return m + (HANDS_CU if r["size"] in ("close-up", "medium close-up") else HANDS_MED)
    stay = "" if act else ", both stay in their places"
    if k == "duo" and any(x != "person" for x in nats):
        return m + stay + ", the two bodies stay separate"
    if k == "duo":
        return m + ("" if act else HANDS_MED) + stay + ", the two bodies stay separate"
    if k in ("stage_wide", "back_view"):
        return m + (", the two people stay in place, no dancing" if vmode == "story"
                    else ", the performers stand still on the stage, no dancing")
    if far_people(r):
        return m + f", the {far_people(r)} keep their size and shape and move naturally with the water, steady camera"
    # LTX runs at cfg=1 and ignores negations ("no people" tends to ADD people): say it positively
    return m + (", only the scenery and the objects already in the first frame move" if vmode != "stage"
                else ", steady bright light, everyone in the first frame stays in view, the camera stays still"
                if CROWD.search(r.get("action") or "")   # "the stage stays empty" made LTX remove the dancing animals
                else ", the stage stays empty, only the light and the set move")


def write_design(path, rows, locations, lights, members_info, vmode="stage"):
    """locations: {key: plate description}; a plain string = the single stage plate (key 'stage')."""
    if isinstance(locations, str):
        locations = {"stage": locations}
    first = next(iter(locations))
    lines = ['# Generated by the MV web agent (webagent/design.py). Same format as shots/shot_design.py.',
             f"LOCATIONS = {locations!r}", "DESIGN = {'all': ["]
    for r in rows:
        mem = tuple(r["members"])
        lip = r["lipsync"] if r["lipsync"] and can_lipsync(members_info.get(r["lipsync"])) else None
        lines.append(f" ({r['first_bar']}, {r['last_bar']}, {mem!r}, {lip!r}, {r['size']!r},")
        lines.append(f"  {frame_prompt(r, lights, members_info, vmode)!r},")
        lines.append(f"  {motion_prompt(r, members_info, vmode)!r}),")
    lines.append("]}")
    loc = {r["first_bar"]: r.get("location") if r.get("location") in locations else first for r in rows}
    lines.append(f"LOCATION_BY_BAR = {loc!r}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_rows(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- storyboard editor (board)
FRAME_FIELDS = ("first_bar", "last_bar", "kind", "members", "lipsync", "size", "angle", "gaze", "light", "action",
                "location")
CLIP_FIELDS = FRAME_FIELDS + ("motion", "end_state")


def frame_key(r):
    """Everything the first-frame prompt is made from: equal keys -> the old frame is still right."""
    return json.dumps([sorted(r.get(k) or []) if k == "members" else r.get(k) for k in FRAME_FIELDS],
                      ensure_ascii=False)


def clip_key(r):
    return json.dumps([frame_key(r)] + [r.get(k) for k in CLIP_FIELDS[len(FRAME_FIELDS):]], ensure_ascii=False)


def restore_locked(new_rows, old_rows):
    """Put locked rows back exactly as they were (a model revising the board may touch them): rows overlapping a
    locked row's bars are dropped, the locked row is inserted. Returns (rows, notes)."""
    notes = []
    out = [dict(r) for r in new_rows]
    for L in (r for r in old_rows if r.get("locked")):
        keep = [r for r in out if r["last_bar"] < L["first_bar"] or r["first_bar"] > L["last_bar"]]
        same = any(r for r in out if frame_key(r) == frame_key(L) and r.get("motion") == L.get("motion"))
        if not same:
            notes.append(f"bars {L['first_bar']}-{L['last_bar']} are locked: kept as they were")
        out = keep + [dict(L)]
    out.sort(key=lambda r: r["first_bar"])
    return out, notes


KINDS = ["solo", "duo", "stage_wide", "back_view", "empty"]
GAZES = ["camera", "partner", "crowd", "down", "up"]


def clean_board_row(r, lights, members, locations=None):
    """A row sent by the storyboard editor: coerce types, reject values the prompt templates don't know."""
    def s(k, n=600):
        return str(r.get(k) or "").strip()[:n]
    out = {"first_bar": int(r["first_bar"]), "last_bar": int(r["last_bar"]), "kind": s("kind"),
           "members": [str(m) for m in (r.get("members") or [])][:2], "lipsync": s("lipsync") or None,
           "size": s("size"), "angle": s("angle") or "front", "gaze": s("gaze") or "camera", "light": s("light"),
           "action": s("action"), "motion": s("motion"), "end_state": s("end_state")}
    if r.get("locked"):
        out["locked"] = True
    if locations:
        out["location"] = s("location") or locations[0]
        if out["location"] not in locations:
            raise ValueError(f"bar {out['first_bar']}: unknown location {out['location']!r}")
    bad = [f"{k}={out[k]!r}" for k, ok in (("kind", KINDS), ("size", SIZES), ("angle", list(ANGLE_TEXT)),
                                            ("gaze", GAZES), ("light", list(lights))) if out[k] not in ok]
    bad += [f"member {m!r}" for m in out["members"] if m not in members]
    if not out["action"]:
        bad.append("empty action")
    if out["kind"] != "empty" and not out["motion"]:
        bad.append("empty motion")
    if bad:
        raise ValueError(f"bar {out['first_bar']}: " + ", ".join(bad))
    if not out["motion"]:
        out["motion"] = "slow light changes"
    return out


def diff_rows(old, new):
    """Rows of `new` whose content differs from every row of `old` (by clip key): for the proposal view."""
    olds = {clip_key(r) for r in old}
    return [r["first_bar"] for r in new if clip_key(r) not in olds]
