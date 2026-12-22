"""Redraw an uploaded video: new art style (LTX-2.3 + IC-LoRA depth control) or a different person
(Wan 2.1 SCAIL-2 character replacement). Run inside the remake's folder (remakes/<id>/).

    python scripts/v2v.py prep --src source.mp4 --mode style|replace [--start 0] [--end 0]
        -> prep/src.mp4 (sized, 24 fps, no audio), prep/audio.m4a, prep/first.png, prep/meta.json
    python scripts/v2v.py key --prompt-file key_prompt.txt [--ref ref.png] [--n 3] [--seed-base 10]
        -> keys/key<k>.png: the first frame redrawn by Qwen edit (style; with --ref also the person replaced)
    python scripts/v2v.py style --key keys/key0.png --prompt-file prompt.txt [--seg 121] [--seed 42]
    python scripts/v2v.py replace --ref ref.png --target "person" --prompt-file prompt.txt [--ref-target human]
        -> segs/<run>/seg<i>.mp4 (resumable: finished chunks are kept), out/<run>.mp4 with the original audio

style: every chunk is LTX-2.3 image-to-video whose first frame is the previous chunk's last frame (the
keyframe for the first one) and whose motion/layout follows the source chunk's MoGe depth (IC-LoRA union
control). replace: SCAIL-2 keeps the source frame and redraws only the tracked person (SAM3, text prompt)
as the reference character, 81-frame chunks that overlap by 5 frames.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1:8188"
FPS = 24
LONG = {"style": 1280, "replace": 896}   # long side; LTX at its usual 1280, SCAIL at its trained 896x512
SCAIL_LEN, SCAIL_PREV = 81, 5


def run(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed: {r.stderr[-800:]}")
    return r.stdout


def probe(path):
    j = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]))
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    w, h = int(v["width"]), int(v["height"])
    rot = int((v.get("tags") or {}).get("rotate", 0) or 0)
    for sd in v.get("side_data_list") or []:
        rot = int(sd.get("rotation", rot) or rot)
    if abs(rot) % 180 == 90:
        w, h = h, w
    return {"w": w, "h": h, "dur": float(j["format"].get("duration") or v.get("duration") or 0),
            "audio": any(s["codec_type"] == "audio" for s in j["streams"])}


def size_for(w, h, mode):
    long = LONG[mode]
    r = min(w, h) / max(w, h)
    short = max(384, int(round(long * r / 32)) * 32)
    return (long, short) if w >= h else (short, long)


def frames(path):
    out = run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
               "stream=nb_read_frames", "-of", "csv=p=0", path])
    return int(out.strip().split(",")[0])


def stopped():
    f = os.environ.get("MV_STOP_FILE")
    return bool(f and Path(f).exists())


def cmd_prep(a):
    info = probe(a.src)
    W, H = size_for(info["w"], info["h"], a.mode)
    out = Path("prep")
    out.mkdir(exist_ok=True)
    trim = ["-ss", str(a.start)] if a.start else []
    end = a.end if a.end and a.end > a.start else info["dur"]
    dur = ["-t", f"{end - (a.start or 0):.3f}"]
    vf = f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1"
    run(["ffmpeg", "-y", "-v", "error", *trim, "-i", a.src, *dur, "-an", "-vf", vf, "-c:v", "libx264",
         "-crf", "14", "-preset", "fast", "-pix_fmt", "yuv420p", out / "src.mp4"])
    if info["audio"]:
        run(["ffmpeg", "-y", "-v", "error", *trim, "-i", a.src, *dur, "-vn", "-c:a", "aac", "-b:a", "192k",
             out / "audio.m4a"])
    elif (out / "audio.m4a").exists():
        (out / "audio.m4a").unlink()
    run(["ffmpeg", "-y", "-v", "error", "-i", out / "src.mp4", "-frames:v", "1", out / "first.png"])
    n = frames(out / "src.mp4")
    meta = {"mode": a.mode, "w": W, "h": H, "fps": FPS, "frames": n, "seconds": round(n / FPS, 2),
            "audio": info["audio"], "src_w": info["w"], "src_h": info["h"], "start": a.start, "end": end}
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(f"prep: {info['w']}x{info['h']} -> {W}x{H}, {n} frames ({meta['seconds']}s), audio={info['audio']}",
          flush=True)


def cmd_key(a):
    """Keyframe candidates: Qwen edit of the first source frame (1 image: restyle; 2 images: + the person)."""
    from wf_bindings import DEFAULTS, fill
    meta = json.loads(Path("prep/meta.json").read_text(encoding="utf-8"))
    role = "edit2" if a.ref else "edit1"
    base = json.loads((ROOT / DEFAULTS[role]["file"]).read_text(encoding="utf-8"))
    b = DEFAULTS[role]
    prompt = Path(a.prompt_file).read_text(encoding="utf-8").strip()
    print(f"key prompt: {prompt}", flush=True)
    out = Path("keys")
    out.mkdir(exist_ok=True)
    client = str(uuid.uuid4())
    vals = {"prompt": prompt, "width": meta["w"], "height": meta["h"], "output": "ai-mv/v2v_key",
            "image1": upload(HOST, "prep/first.png")}
    if a.ref:
        vals["image2"] = upload(HOST, a.ref)
    for i in range(a.n):
        if stopped():
            sys.exit(3)
        k = a.start + i
        wf = fill(json.loads(json.dumps(base)), b, {**vals, "seed": a.seed_base + i})
        saved = download_outputs(HOST, wait(HOST, submit(HOST, wf, client)), out, "_tmp")
        dest = out / f"key{k}.png"
        dest.unlink(missing_ok=True)
        saved[0].rename(dest)
        print(f"key{k} -> {dest}", flush=True)


def cut(src, a, n, dest, pad_to=None):
    """Frames [a, a+n) of src -> dest; pad_to repeats the last frame up to that many frames."""
    vf = f"trim=start_frame={a}:end_frame={a + n},setpts=PTS-STARTPTS"
    if pad_to and pad_to > n:
        vf += f",tpad=stop_mode=clone:stop={pad_to - n}"
    run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", vf, "-r", str(FPS), "-c:v", "libx264", "-crf", "12",
         "-preset", "fast", "-pix_fmt", "yuv420p", "-an", dest])


def last_frame(video, dest):
    run(["ffmpeg", "-y", "-v", "error", "-sseof", "-0.2", "-i", video, "-update", "1", "-frames:v", "1", dest])


def finish(parts, skip_first, total, run_id):
    """Concatenate the chunks (dropping each later chunk's overlap), trim to the source length, add the audio."""
    out = Path("out")
    out.mkdir(exist_ok=True)
    lst = Path("segs") / run_id / "list.txt"
    trimmed = []
    for i, p in enumerate(parts):
        if i and skip_first:
            t = p.with_name(p.stem + "_t.mp4")
            run(["ffmpeg", "-y", "-v", "error", "-i", p, "-vf", f"trim=start_frame={skip_first},setpts=PTS-STARTPTS",
                 "-c:v", "libx264", "-crf", "14", "-preset", "fast", "-pix_fmt", "yuv420p", "-an", t])
            p = t
        trimmed.append(p)
    lst.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in trimmed), encoding="utf-8")
    video = Path("segs") / run_id / "joined.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-frames:v", str(total),
         "-r", str(FPS), "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p", video])
    dest = out / f"{run_id}.mp4"
    if Path("prep/audio.m4a").exists():
        run(["ffmpeg", "-y", "-v", "error", "-i", video, "-i", "prep/audio.m4a", "-map", "0:v", "-map", "1:a",
             "-c:v", "copy", "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-shortest", dest])   # apad: never cut video
    else:
        shutil.copy(video, dest)
    print(f"done -> {dest}", flush=True)
    return dest


def run_id(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:10]


def render(wf, stem, dest_dir):
    saved = download_outputs(HOST, wait(HOST, submit(HOST, wf, str(uuid.uuid4())), timeout=7200), dest_dir, stem)
    vids = [p for p in saved if p.suffix in (".mp4", ".webm", ".mov")]
    if not vids:
        raise RuntimeError(f"no video from ComfyUI ({saved})")
    return vids[0]


def cmd_style(a):
    meta = json.loads(Path("prep/meta.json").read_text(encoding="utf-8"))
    prompt = Path(a.prompt_file).read_text(encoding="utf-8").strip()
    seg = max(9, (a.seg - 1) // 8 * 8 + 1)
    n = meta["frames"]
    key_sha = hashlib.sha1(Path(a.key).read_bytes()).hexdigest()[:8]
    rid = a.run or "style_" + run_id(key_sha, prompt, seg, a.seed, a.strength, n)
    d = Path("segs") / rid
    d.mkdir(parents=True, exist_ok=True)
    base = json.loads((ROOT / "workflows/ltx23_iclora_api.json").read_text(encoding="utf-8"))
    starts = list(range(0, max(1, n - 1), seg - 1)) or [0]
    if len(starts) > 1 and n - starts[-1] < 2:
        starts.pop()
    print(f"style: {n} frames in {len(starts)} chunks of {seg} ({rid})", flush=True)
    parts, first = [], Path(a.key)
    for i, s in enumerate(starts):
        part = d / f"seg{i:03d}.mp4"
        if not part.exists():
            if stopped():
                sys.exit(3)
            have = min(seg, n - s)
            need = max(9, (have - 1 + 7) // 8 * 8 + 1)   # 8k+1 frames, the tail padded with its last frame
            cut("prep/src.mp4", s, have, d / "src.mp4", pad_to=need)
            wf = json.loads(json.dumps(base))
            wf["10"]["inputs"]["file"] = upload(HOST, d / "src.mp4")
            wf["20"]["inputs"]["image"] = upload(HOST, first)
            wf["6"]["inputs"]["text"] = prompt
            wf["30"]["inputs"]["noise_seed"] = a.seed + i
            wf["24"]["inputs"]["strength"] = a.strength
            print(f"chunk {i + 1}/{len(starts)}: frames {s}-{s + have - 1}", flush=True)
            got = render(wf, "_tmp", d)
            if need > have:   # drop the padding
                run(["ffmpeg", "-y", "-v", "error", "-i", got, "-frames:v", str(have), "-c:v", "libx264", "-crf",
                     "12", "-preset", "fast", "-pix_fmt", "yuv420p", part])
                got.unlink()
            else:
                got.rename(part)
        parts.append(part)
        first = d / f"last{i:03d}.png"
        last_frame(part, first)
    finish(parts, 1, n, rid)


def cmd_replace(a):
    meta = json.loads(Path("prep/meta.json").read_text(encoding="utf-8"))
    prompt = Path(a.prompt_file).read_text(encoding="utf-8").strip()
    n = meta["frames"]
    ref_sha = hashlib.sha1(Path(a.ref).read_bytes()).hexdigest()[:8]
    rid = a.run or "replace_" + run_id(ref_sha, prompt, a.target, a.ref_target, a.seed, n)
    d = Path("segs") / rid
    d.mkdir(parents=True, exist_ok=True)
    first_wf = json.loads((ROOT / "workflows/scail2_replace_api.json").read_text(encoding="utf-8"))
    ext_wf = json.loads((ROOT / "workflows/scail2_replace_extend_api.json").read_text(encoding="utf-8"))
    step = SCAIL_LEN - SCAIL_PREV
    starts = [0] + list(range(step, max(1, n - SCAIL_PREV), step))
    print(f"replace: {n} frames in {len(starts)} chunks of {SCAIL_LEN} ({rid})", flush=True)
    ref = upload(HOST, a.ref)
    parts = []
    for i, s in enumerate(starts):
        part = d / f"seg{i:03d}.mp4"
        if not part.exists():
            if stopped():
                sys.exit(3)
            have = min(SCAIL_LEN, n - s)
            need = max(5, (have - 1 + 3) // 4 * 4 + 1)   # 4k+1 frames
            cut("prep/src.mp4", s, have, d / "src.mp4", pad_to=need)
            wf = json.loads(json.dumps(ext_wf if i else first_wf))
            wf["12"]["inputs"]["file"] = upload(HOST, d / "src.mp4")
            wf["10"]["inputs"]["image"] = ref
            wf["6"]["inputs"]["text"] = prompt
            wf["16"]["inputs"]["text"] = a.target
            wf["17"]["inputs"]["text"] = a.ref_target
            wf["24"]["inputs"]["noise_seed"] = a.seed + i
            if i:
                wf["30"]["inputs"]["file"] = upload(HOST, parts[-1])
            print(f"chunk {i + 1}/{len(starts)}: frames {s}-{s + have - 1}", flush=True)
            got = render(wf, "_tmp", d)
            keep = have - (SCAIL_PREV if i else 0)   # the extend graph already dropped the 5 overlap frames
            run(["ffmpeg", "-y", "-v", "error", "-i", got, "-frames:v", str(keep), "-c:v", "libx264", "-crf", "12",
                 "-preset", "fast", "-pix_fmt", "yuv420p", part])
            got.unlink()
        parts.append(part)
    finish(parts, 0, n, rid)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--src", required=True)
    p.add_argument("--mode", choices=list(LONG), default="style")
    p.add_argument("--start", type=float, default=0)
    p.add_argument("--end", type=float, default=0)
    p = sub.add_parser("key")
    p.add_argument("--prompt-file", required=True)
    p.add_argument("--ref")
    p.add_argument("--n", type=int, default=3)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--seed-base", type=int, default=10)
    p = sub.add_parser("style")
    p.add_argument("--key", required=True)
    p.add_argument("--prompt-file", required=True)
    p.add_argument("--seg", type=int, default=121)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--strength", type=float, default=1.0, help="depth guide strength")
    p.add_argument("--run")
    p = sub.add_parser("replace")
    p.add_argument("--ref", required=True)
    p.add_argument("--target", default="person", help="who to replace in the video (SAM3 text prompt)")
    p.add_argument("--ref-target", default="human", help="the character in the reference picture")
    p.add_argument("--prompt-file", required=True)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--run")
    a = ap.parse_args()
    {"prep": cmd_prep, "key": cmd_key, "style": cmd_style, "replace": cmd_replace}[a.cmd](a)


if __name__ == "__main__":
    main()
