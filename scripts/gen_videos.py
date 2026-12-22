"""Animate each shot's chosen first frame with LTX through ComfyUI (built-in: i2v LTX-2.5, lip sync LTX-2.3).

Usage:
    python scripts/gen_videos.py [--only s011,s012 | --range s001-s013] [--width 1280 --height 720]
                                 [--seed-offset 0] [--vocals stems/htdemucs/song/vocals.wav]

video.mode "lipsync" -> the lipsync role (built-in workflows/ltx23_ia2v_api.json): the shot's slice of the vocal
stem drives the mouth (audio latent is kept, not regenerated). "i2v" -> the i2v role (built-in ltx25_i2v_api.json).
LTX-2.3 makes sound and picture together: with an empty audio latent (plain i2v) it often invents a
singing voice and the person's mouth sings along, even on instrumental bars. So i2v shots WITH people
go through the ia2v workflow too, fed the shot's slice of the instrumental (all Demucs stems except
vocals): the model hears music without a voice and keeps the mouth still (wf_bindings.quiet_role: LTX-2.5 ia2v
while i2v is the built-in 2.5, so they match the other non-sung shots). --no-real-audio turns it off;
it is also skipped when the i2v role is not an LTX joint-audio workflow (e.g. MiniMax H3).
First frames come from shots/frames/index.json ("chosen"). Each shot is generated
gen_seconds long (slot + handle). Output never overwrites: clips/<id>_v<offset>_<time>.mp4;
clips/index.json records versions and the chosen one.
End frames (gen_frames.py --end): a shot whose index entry has an up-to-date "end" (made from the chosen first frame)
renders with the role's end-frame workflow (wf_bindings.end_variant: LTX-2.5 + LTXVAddGuide on the last frame,
--end-strength) and END_TAIL seconds longer: the last ~1s settles almost frozen on the end pose, the assembly
cuts it off (it fills the slot from the start of the clip). Roles without an end variant ignore end frames.
"""
import argparse
import atexit
import shutil
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import end_variant, fill, load_role, quiet_role  # noqa: E402

WF = {"i2v": "workflows/ltx23_i2v_api.json", "lipsync": "workflows/ltx23_ia2v_api.json"}
WHO = {"NOVA": "the woman with the silver-white bob and black techwear jacket",
       "ECHO": "the woman with long black-and-magenta hair in a white fiber-optic outfit"}
STYLE = "Cinematic cyberpunk K-pop music video shot, realistic motion, film grain."
# Web-agent projects: per-project member descriptions (members.json "video_desc") and style (env)
_mj = Path("shots/members.json")
NOUN, NATURE = {}, {}   # members.json noun + cast category: animals / creatures / objects have no "woman" wording
if _mj.exists():
    for _name, _m in json.loads(_mj.read_text(encoding="utf-8")).get("members", {}).items():
        if _m.get("video_desc"):
            WHO[_name] = _m["video_desc"]
        NOUN[_name] = _m.get("noun") or "woman"
        _cat = _m.get("category")
        NATURE[_name] = ("object" if _cat == "object" else "creature" if _cat in ("animal", "creature", "other")
                         else "person")
STYLE = os.environ.get("MV_VIDEO_STYLE", STYLE)
END_TAIL = 1.0   # extra seconds rendered for end-frame shots (the frozen settle at the end is cut off)


def video_prompt(s):
    text = s["frame"]["prompt"]
    for i, m in enumerate(s["members"]):
        text = text.replace(f"the woman from image {i + 1}", WHO[m]).replace(f"the man from image {i + 1}", WHO[m])
        text = text.replace(f"the {NOUN.get(m, 'woman')} from image {i + 1}", WHO[m])
    text = text[0].upper() + text[1:]
    motion = s["video"]["prompt"]
    lip = ""
    if s["video"]["mode"] == "lipsync":
        lip = f" {WHO[s['lipsync']].capitalize()} is singing along to the vocals with clear, accurate mouth movements."
    elif s["members"]:
        lip = " " + " ".join(f"{WHO[m].capitalize()} keeps the mouth closed, silent, not singing or speaking."
                             for m in s["members"] if NATURE.get(m, "person") != "object").rstrip()
    elif s.get("figure"):   # montage character
        lip = " The figure keeps its mouth closed, silent, not singing or speaking."
    style = style_for(s["members"])
    if not s["members"] and not s.get("figure"):   # an empty shot: words like "hair" make the video model add a person
        style = re.sub(r"\s*\b(gentle |flowing |moving )?hair( and| movement)?\b", "", style).replace("  ", " ")
    return f"{text}. Action: {motion}.{lip} {style}"


def style_for(members):
    """The project's style sentence(s) without the ones about members who are not in this shot: a concept whose
    video_style said "The mammoth swings its halberd ..." put the mammoth into every empty shot (Fight the Bass
    s001: "only cloud moving" + that sentence, 7 seeds, a mammoth walked in each time)."""
    absent = [m for m in WHO if m not in members]
    words = {w.lower() for m in absent for w in (m, NOUN.get(m, "")) if w and w not in ("woman", "man")}
    keep = [x for x in re.split(r"(?<=[.!?])\s+", STYLE.strip())
            if x and not any(re.search(rf"\b{re.escape(w)}s?\b", x.lower()) for w in words)]
    return " ".join(keep) or "Cinematic, realistic motion, film grain."


def cut_vocal(vocals, start, seconds, dest):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}",
                    "-i", str(vocals), "-ac", "2", "-ar", "48000", str(dest)], check=True)


def cut_instrumental(stems, start, seconds, dest):
    """Mix every non-vocal stem of the shot's slice (song minus voice)."""
    ins = [a for f in stems for a in ("-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(f))]
    mix = "".join(f"[{i}:a]" for i in range(len(stems))) + f"amix=inputs={len(stems)}:normalize=0[a]"
    subprocess.run(["ffmpeg", "-y", "-v", "error", *ins, "-filter_complex", mix, "-map", "[a]",
                    "-ac", "2", "-ar", "48000", str(dest)], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shots", default="shots/shots.json")
    ap.add_argument("--frames", default="shots/frames/index.json")
    ap.add_argument("--vocals", default="stems/htdemucs/song/vocals.wav")
    ap.add_argument("--host", default="127.0.0.1:8188")
    ap.add_argument("--out", default="clips")
    ap.add_argument("--only")
    ap.add_argument("--range")
    ap.add_argument("--seed-offset", type=int, default=0)
    ap.add_argument("--no-real-audio", action="store_true",
                    help="plain i2v for shots with people (lets LTX invent the soundtrack; mouths may move)")
    ap.add_argument("--end-strength", type=float, default=0.7,
                    help="end-frame guide strength (0.7 holds the framing; 0.5-0.6 drift mid-shot)")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()
    if not Path(args.vocals).exists():   # analyze_audio.py --stems writes the 6-stem model's folder
        alt = Path(str(args.vocals).replace("htdemucs/", "htdemucs_6s/"))
        if alt.exists():
            args.vocals = str(alt)

    shots = json.loads(Path(args.shots).read_text(encoding="utf-8"))
    if args.only:
        ids = set(args.only.split(","))
        shots = [s for s in shots if s["id"] in ids]
    elif args.range:
        a, b = args.range.split("-")
        shots = [s for s in shots if a <= s["id"] <= b]
    # one model at a time: all i2v shots, then all lipsync shots (i2v and lipsync may use different workflows,
    # e.g. MiniMax H3 + LTX; alternating would reload ~20-40GB of weights per shot)
    shots.sort(key=lambda s: s["video"]["mode"] != "i2v")
    frames = json.loads(Path(args.frames).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index_path = out / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    bases = {k: load_role(k) for k in WF}   # workflows/bindings.json may swap in other workflows
    bases["quiet"] = quiet_role()   # non-sung people shots: same model as the i2v shots when that is 2.5
    # i2v shots with people -> ia2v + instrumental (see module docstring)
    stems = sorted(f for f in Path(args.vocals).parent.glob("*.wav") if f.name != "vocals.wav")
    ltx_i2v = any(n.get("class_type") == "LTXVEmptyLatentAudio" for n in bases["i2v"][0].values())
    real_audio = not args.no_real_audio and ltx_i2v and bool(stems)
    ends = {}   # role -> (workflow, binding) with an end frame, or None
    client = str(uuid.uuid4())
    tmp = Path(tempfile.mkdtemp(prefix="aimv_vocal_"))
    atexit.register(shutil.rmtree, tmp, True)   # vocal / instrumental snippets: only needed during this run
    t_all = time.time()

    for i, s in enumerate(shots, 1):
        stop = os.environ.get("MV_STOP_FILE")
        if stop and os.path.exists(stop):
            print(f"stop requested: {len(shots) - i + 1} shots left for later", flush=True)
            shots = shots[:i - 1]
            break
        if s["id"] not in frames:
            print(f"[{i}/{len(shots)}] {s['id']}: no first frame yet, skipped")
            continue
        mode = s["video"]["mode"]
        # "figure": a montage character (no member, but a person): it also needs the instrumental, or LTX sings
        quiet = mode == "i2v" and real_audio and (bool(s["members"]) or bool(s.get("figure")))
        role = "quiet" if quiet else mode
        base, b = bases[role]
        fr = frames[s["id"]]
        end = (fr.get("end") or {}) if (fr.get("end") or {}).get("from") == fr["chosen"] else {}
        end = end.get("chosen") if end.get("chosen") and Path(end["chosen"]).exists() else None
        if end:
            if role not in ends:
                ends[role] = end_variant("lipsync" if role == "quiet" else role, b)
            if ends[role]:
                base, b = ends[role]
            else:
                end = None
        secs = float(s["gen_seconds"]) + (END_TAIL if end else 0)
        seed = 2000 + int(s["id"][1:]) + args.seed_offset
        values = {"image": upload(args.host, fr["chosen"]), "prompt": video_prompt(s),
                  "seconds": secs, "seed": seed, "width": args.width, "height": args.height,
                  "output": f"ai-mv/clip_{s['id']}"}
        if end:
            values.update(end_image=upload(args.host, end), end_strength=args.end_strength)
        if mode == "lipsync":
            clip = tmp / f"{s['id']}_vocal.wav"
            cut_vocal(args.vocals, s["start"], secs, clip)
            values["audio"] = upload(args.host, clip)
        elif quiet:
            clip = tmp / f"{s['id']}_inst.wav"
            cut_instrumental(stems, s["start"], secs, clip)
            values["audio"] = upload(args.host, clip)
        wf = fill(json.loads(json.dumps(base)), b, values)
        t0 = time.time()
        pid = submit(args.host, wf, client)
        saved = download_outputs(args.host, wait(args.host, pid, timeout=3600), out,
                                 f"{s['id']}_v{args.seed_offset}_{int(time.time())}")
        if not saved:
            raise SystemExit(f"{s['id']}: no output")
        dt = time.time() - t0
        entry = index.get(s["id"], {})
        entry.setdefault("versions", []).append({"file": saved[0].as_posix(), "seed": seed, "mode": mode,
                                                 "frame": fr["chosen"], "seconds": secs,
                                                 **({"end": end, "end_strength": args.end_strength} if end else {}),
                                                 "size": [args.width, args.height], "gen_time": round(dt, 1),
                                                 **({"audio": "instrumental"} if quiet else {})})
        if not entry.get("pinned"):
            entry["chosen"] = saved[0].as_posix()
        index[s["id"]] = entry
        index_path.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"[{i}/{len(shots)}] {s['id']} {mode + ('+ins' if quiet else '') + ('+end' if end else ''):<7} {secs:.2f}s clip in {dt:6.1f}s -> {saved[0].name}",
              flush=True)
    print(f"done: {len(shots)} clips in {time.time() - t_all:.0f}s")


if __name__ == "__main__":
    main()
