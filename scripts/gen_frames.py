"""Generate the first frame of each shot with Qwen Image 2.1 through ComfyUI.

Usage:
    python scripts/gen_frames.py [--shots shots/shots.json] [--only s001,s002 | --range s001-s013]
                                 [--seed-offset 0] [--width 1344 --height 768]

frame.mode picks the workflow: t2i (no member), edit1 (one reference), edit2 (two refs).
Member reference images come from shots.json (frame.refs). Seeds are fixed per shot
(1000 + shot number + seed offset) so a frame can be reproduced; use --seed-offset for
a new variant. Output files never overwrite: shots/frames/<id>_v<offset>_<time>.png.
Writes shots/frames/index.json mapping shot id -> chosen frame (latest unless pinned).

--end: end frames instead (for LTX end-frame anchoring, gen_videos.py). shots/end_frames.json maps shot id -> the
pose the shot ends in (the storyboard's end_state, names already replaced); each end frame is a Qwen edit of the
shot's chosen first frame that keeps camera, framing, set, people and accessories and changes only the pose.
Stored in the index entry as "end": {versions, chosen, from (the first frame it was made from), text}; an end frame
whose first frame or text changed is made again, an up-to-date one is skipped (--force redoes it).
"""
import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import fill, load_role  # noqa: E402

WORKFLOWS = {"t2i": "workflows/qwen21_t2i_api.json",
             "edit1": "workflows/qwen21_edit_api.json",
             "edit2": "workflows/qwen21_edit2_api.json",
             "edit3": "workflows/qwen21_edit3_api.json"}
STYLE = ("cinematic cyberpunk K-pop music video still, anamorphic lens, shallow depth of field, "
         "film grain, photorealistic, no text, no watermark")
# keyed by number of MEMBERS (member refs come first; a location plate, if any, comes last)
KEEP = {1: "Keep her face, hairstyle and outfit exactly the same as in image 1.",
        2: "Keep both women's faces, hairstyles and outfits exactly the same as in images 1 and 2."}
PLATE_STYLE = ("cinematic establishing plate, empty set with no people in the foreground, anamorphic lens, "
               "film grain, photorealistic, no text, no watermark")
# Web-agent projects override the look per project
STYLE = os.environ.get("MV_FRAME_STYLE", STYLE)
if os.environ.get("MV_KEEP_NEUTRAL"):
    KEEP = {1: "Keep the face, hairstyle and outfit of the person in image 1 exactly the same.",
            2: "Keep both people's faces, hairstyles and outfits exactly the same as in images 1 and 2."}
# members.json "category" (cast library): animals / creatures / objects keep their body, not a face and hairstyle
MEMBERS = {}
if Path("shots/members.json").exists():
    MEMBERS = json.loads(Path("shots/members.json").read_text(encoding="utf-8")).get("members", {})


SIDE_RE = re.compile(r"\bside profile\b|\bprofile view\b|\bfrom the side\b", re.I)
BACK_RE = re.compile(r"\bfrom behind\b|\bbacks? to the camera\b|\bback view\b", re.I)


def view_ref(ref, prompt):
    """Side-profile / from-behind shots use the member's side or back view (cast library, gen_views.py) when the
    project has one: shots/refs/<name>.png -> <name>_side.png / <name>_back.png."""
    p = Path(ref)
    view = "back" if BACK_RE.search(prompt) else "side" if SIDE_RE.search(prompt) else None
    alt = p.with_name(f"{p.stem}_{view}{p.suffix}") if view else None
    return str(alt) if alt and alt.exists() else ref


def keep_text(names):
    nh = [MEMBERS.get(n, {}).get("category") in ("animal", "creature", "object", "other") for n in names]
    if not any(nh):
        return KEEP.get(len(names), "")
    out = []
    for i, (n, other) in enumerate(zip(names, nh), 1):
        if other:
            noun = MEMBERS[n].get("noun") or "character"
            out.append(f"Keep the {noun} in image {i} exactly the same: same species and body shape, proportions, "
                       f"colours, markings and accessories.")
        else:
            out.append(f"Keep the face, hairstyle and outfit of the person in image {i} exactly the same.")
    return " ".join(out)


def make_plates(args, bases, client):
    """Generate missing location plates (empty sets) with t2i: shots/plates/<location>.png."""
    plates = Path(args.plates)
    locations = json.loads((plates / "locations.json").read_text(encoding="utf-8"))
    for loc, desc in locations.items():
        dest = plates / f"{loc}.png"
        if dest.exists():
            print(f"plate {loc}: exists")
            continue
        base, b = bases["t2i"]
        wf = fill(json.loads(json.dumps(base)), b, {
            "prompt": f"{desc}. {PLATE_STYLE}.", "seed": 500 + sorted(locations).index(loc) + args.seed_offset,
            "width": args.width, "height": args.height, "output": f"ai-mv/plate_{loc}"})
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, client)), plates, f"_{loc}_tmp")
        saved[0].rename(dest)
        print(f"plate {loc}: generated")


END_PROMPT = ("Edit image 1. Keep exactly the same camera position, lens, framing and distance{framing}, the same "
              "background, set and lighting. Keep every character identical: the same face, hair, outfit and every "
              "accessory, the same positions and the same size in the frame. Change only their pose and expression: "
              "{end}.")
FRAMING_RE = re.compile(r"\b(?:extreme |medium |)(?:close-up|medium|wide|full)(?: close-up)? shot\b|\bframed from the [a-z]+ up\b|"
                        r"\b(?:low|high|eye-level)-angle shot[^,.]*", re.I)


def framing_of(prompt):
    """The first frame's framing words (shot size, 'framed from the waist up', camera angle): without them the edit
    model drifts wider (s050: a waist-up medium shot came back as a knee-up wide shot)."""
    found = []
    for m in FRAMING_RE.finditer(prompt):
        t = m.group(0).strip().lower()
        if t not in found:
            found.append(t)
    return (": " + ", ".join(found)) if found else ""


def end_ok(entry, text):
    """The shot's end frame is up to date: made from the chosen first frame for this end pose."""
    e = (entry or {}).get("end") or {}
    return bool(e.get("chosen") and e.get("from") == entry.get("chosen") and e.get("text") == text
                and Path(e["chosen"]).exists())


def make_ends(args, shots, index, index_path, out, client):
    want = json.loads(Path(args.end_file).read_text(encoding="utf-8")) if Path(args.end_file).exists() else {}
    base, b = load_role("edit1")
    n = 0
    for i, s in enumerate(shots, 1):
        sid, text = s["id"], want.get(s["id"])
        if not text or sid not in index:
            continue
        stop = os.environ.get("MV_STOP_FILE")
        if stop and os.path.exists(stop):
            print("stop requested", flush=True)
            break
        entry = index[sid]
        if end_ok(entry, text) and not args.force:
            print(f"[{i}/{len(shots)}] {sid} end frame up to date")
            continue
        first = entry["chosen"]
        seed = 3000 + int(sid[1:]) + args.seed_offset
        values = {"prompt": END_PROMPT.format(end=text.strip().rstrip("."), framing=framing_of(s["frame"]["prompt"])),
                  "seed": seed, "width": args.width,
                  "height": args.height, "output": f"ai-mv/end_{sid}", "image1": upload(args.host, first)}
        wf = fill(json.loads(json.dumps(base)), b, values)
        t0 = time.time()
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, client)), out,
                                 f"{sid}_end_v{args.seed_offset}_{int(time.time())}")
        if not saved:
            raise SystemExit(f"{sid}: no end frame")
        e = entry.get("end") or {}
        e.setdefault("versions", []).append({"file": saved[0].as_posix(), "seed": seed, "text": text, "from": first})
        e.update(chosen=saved[0].as_posix(), text=text)
        e["from"] = first
        entry["end"] = e
        index_path.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
        n += 1
        print(f"[{i}/{len(shots)}] {sid} end frame {time.time() - t0:5.1f}s -> {saved[0].name}", flush=True)
    print(f"done: {n} end frames")


def select(shots, only, rng):
    if only:
        ids = set(only.split(","))
        return [s for s in shots if s["id"] in ids]
    if rng:
        a, b = rng.split("-")
        return [s for s in shots if a <= s["id"] <= b]
    return shots


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shots", default="shots/shots.json")
    ap.add_argument("--host", default="127.0.0.1:8188")
    ap.add_argument("--out", default="shots/frames")
    ap.add_argument("--only")
    ap.add_argument("--range")
    ap.add_argument("--seed-offset", type=int, default=0)
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--plates", nargs="?", const="shots/plates", default=None,
                    help="generate missing location plates first (shots/plates/<loc>.png), then stop")
    ap.add_argument("--end", action="store_true", help="end frames for the shots listed in --end-file")
    ap.add_argument("--end-file", default="shots/end_frames.json")
    ap.add_argument("--force", action="store_true", help="--end: redo end frames that are up to date")
    args = ap.parse_args()
    if args.plates:
        bases = {"t2i": load_role("t2i")}
        make_plates(args, bases, str(uuid.uuid4()))
        return

    shots = select(json.loads(Path(args.shots).read_text(encoding="utf-8")), args.only, args.range)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index_path = out / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    client = str(uuid.uuid4())
    if args.end:
        return make_ends(args, shots, index, index_path, out, client)
    bases = {k: load_role(k) for k in WORKFLOWS}   # workflows/bindings.json may swap in other workflows
    t_all = time.time()

    for i, s in enumerate(shots, 1):
        stop = os.environ.get("MV_STOP_FILE")
        if stop and os.path.exists(stop):
            print(f"stop requested: {len(shots) - i + 1} shots left for later", flush=True)
            shots = shots[:i - 1]
            break
        f = s["frame"]
        base, b = bases[f["mode"]]
        prompt = f"{f['prompt']}. {keep_text(s['members'])} {STYLE}.".replace("..", ".")
        seed = 1000 + int(s["id"][1:]) + args.seed_offset
        values = {"prompt": prompt, "seed": seed, "width": args.width, "height": args.height,
                  "output": f"ai-mv/frame_{s['id']}"}
        for k, ref in enumerate(f["refs"], 1):
            if k <= len(s["members"]):   # member portraits come first, a location plate last
                alt = view_ref(ref, f["prompt"])
                if alt != ref:
                    print(f"  {s['id']}: using {Path(alt).name} for this angle", flush=True)
                ref = alt
            values[f"image{k}"] = upload(args.host, ref)
        # built-in edit workflows also get 468.switch=True (output size from 456) via the binding's "fixed"
        wf = fill(json.loads(json.dumps(base)), b, values)
        t0 = time.time()
        pid = submit(args.host, wf, client)
        saved = download_outputs(args.host, wait(args.host, pid), out,
                                 f"{s['id']}_v{args.seed_offset}_{int(time.time())}")
        if not saved:
            raise SystemExit(f"{s['id']}: no output")
        entry = index.get(s["id"], {})
        entry.setdefault("versions", []).append({"file": saved[0].as_posix(), "seed": seed, "prompt": prompt})
        if not entry.get("pinned"):
            entry["chosen"] = saved[0].as_posix()
        index[s["id"]] = entry
        index_path.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"[{i}/{len(shots)}] {s['id']} {f['mode']:<5} {time.time() - t0:5.1f}s -> {saved[0].name}", flush=True)
    print(f"done: {len(shots)} frames in {time.time() - t_all:.0f}s")


if __name__ == "__main__":
    main()
