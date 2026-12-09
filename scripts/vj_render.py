"""Render the VJ spec (shots/vj.json) with Blender EEVEE and encode it to a video.

Usage (in a project / pipeline directory):
    python scripts/vj_render.py [--spec shots/vj.json] [--curves analysis/vj_curves.json] \
        [--out clips/vj/vj.mp4] [--width 1920 --height 1080] [--samples 16] [--start 0 --end 30] \
        [--preview] [--audio audio/song.wav] [--blender <blender.exe>]

--preview renders 640x360 (or the matching size for portrait / square) with 6 samples and muxes the song in, for
checking the look and timing quickly. The final render has no audio (assemble.py adds the song, captions, grade).

Frames go to clips/vj/frames_<key>/ (key = spec + size + range) and are kept until the video is encoded: a run
that was stopped resumes from the frames already there. The stop file named by MV_STOP_FILE stops the render
(the frames done so far are kept).

--stills <dir>: test frames only. Each section of the spec renders its "stills" times (seconds) to
<dir>/<id>_<k>.jpg at preview size (used to check custom scenes); --out is ignored.

Blender is found from --blender, the BLENDER_EXE environment variable, .blender/config.json {"exe": ...},
common install folders, or PATH.
"""
import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Blender only prints an exception raised in a frame handler and goes on rendering: the picture then shows the
# scene un-animated (a camera at the origin, inside the model). Treat that line as a failure.
HANDLER_ERR = "Error in bpy.app.handlers"


def check_handler(text, what):
    if HANDLER_ERR in text:
        i = text.index(HANDLER_ERR)
        raise SystemExit(f"{what}: the frame update failed in Blender:\n{text[i:i + 1500]}")
ROOT = HERE.parent


def find_blender(explicit=None):
    cands = [explicit, os.environ.get("BLENDER_EXE")]
    cfg = ROOT / ".blender" / "config.json"
    if cfg.exists():
        try:
            cands.append(json.loads(cfg.read_text(encoding="utf-8")).get("exe"))
        except Exception:
            pass
    for pat in ("D:/Blender*/blender.exe", "C:/Program Files/Blender Foundation/Blender*/blender.exe",
                "E:/Blender*/blender.exe", "G:/Blender*/blender.exe"):
        cands += sorted(glob.glob(pat), reverse=True)
    cands.append(shutil.which("blender"))
    for c in cands:
        if c and Path(c).exists():
            return str(Path(c))
    return None


def preview_size(w, h):
    s = 360 / min(w, h)
    return int(round(w * s / 2) * 2), int(round(h * s / 2) * 2)


def split_jobs(secs, fps, f_from, f_to, n):
    """[f_from, f_to) in up to n contiguous frame ranges, cut at section starts where one is near (a job starting
    mid-section renders its first frame with slightly less converged EEVEE shadows). Short renders stay one job:
    each job pays Blender's start-up and its sections' scene loading."""
    total = f_to - f_from
    n = max(1, min(n, total // 480))   # at least ~20s of frames per job
    if n == 1:
        return [(f_from, f_to)]
    starts = sorted({round(s["start"] * fps) for s in secs} & set(range(f_from + 1, f_to)))
    cuts, chunk = [], total / n
    for k in range(1, n):
        want = f_from + round(k * chunk)
        near = [c for c in starts if abs(c - want) <= 0.2 * chunk]
        cut = min(near, key=lambda c: abs(c - want)) if near else want
        if cut > (cuts[-1] if cuts else f_from) and cut < f_to:
            cuts.append(cut)
    edges = [f_from] + cuts + [f_to]
    return list(zip(edges, edges[1:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", default="shots/vj.json")
    ap.add_argument("--curves", default="analysis/vj_curves.json")
    ap.add_argument("--out", default="clips/vj/vj.mp4")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--start", type=float)
    ap.add_argument("--end", type=float)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--audio", default="audio/song.wav", help="muxed into --preview renders")
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("VJ_JOBS") or 3),
                    help="Blender processes rendering parts of the range at once (the GPU is idle while one "
                         "process updates the scene in Python; 3 jobs measured 1.37x faster at 1080p)")
    ap.add_argument("--blender")
    ap.add_argument("--stills", help="directory for test stills (see above)")
    ap.add_argument("--thumb", help="model file: render a thumbnail of it alone to --out (a .jpg)")
    ap.add_argument("--yaw", type=float, default=0.0, help="--thumb / --rig: turn the model (degrees)")
    ap.add_argument("--rig", help="model file: render its orthographic front view (for marking eyes / mouth) to --out")
    args = ap.parse_args()

    exe = find_blender(args.blender)
    if not exe:
        raise SystemExit("Blender not found: install it or set BLENDER_EXE / .blender/config.json {\"exe\": ...}")
    if args.rig:
        return rig(exe, args)
    if not Path(args.curves).exists():
        subprocess.run([sys.executable, str(HERE / "vj_curves.py"), "--out", args.curves], check=True)
    if args.thumb:
        return thumb(exe, args)
    if args.stills:
        return stills(exe, args)
    spec_text = Path(args.spec).read_text(encoding="utf-8")
    cv = json.loads(Path(args.curves).read_text(encoding="utf-8"))
    fps = cv["fps"]
    W, H, samples = args.width, args.height, args.samples
    if args.preview:
        (W, H), samples = preview_size(W, H), 6
    t_from = max(0.0, args.start or 0.0)
    t_to = min(args.end if args.end is not None else cv["duration"], cv["duration"])
    f_from, f_to = round(t_from * fps), round(t_to * fps)
    spec = json.loads(spec_text)
    secs = sorted(spec["sections"], key=lambda s: s["start"])
    if not secs or secs[0]["start"] > t_from + 1 / fps or secs[-1]["end"] < t_to - 1 / fps or any(
            b["start"] > a["end"] + 1 / fps for a, b in zip(secs, secs[1:])):
        raise SystemExit("vj spec: the sections must cover the whole render range without gaps")

    key = hashlib.sha1(json.dumps([spec_text, Path(args.curves).stat().st_mtime, W, H, samples, f_from, f_to])
                       .encode()).hexdigest()[:10]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = out.parent / f"frames_{key}"
    frames.mkdir(exist_ok=True)
    have = sorted(frames.glob("f_*.jpg"))
    if have:   # resume: the newest frame may be half written
        for newest in sorted(have, key=lambda p: p.stat().st_mtime)[-max(1, args.jobs):]:
            newest.unlink()
        print(f"vj: resuming, {len(have) - max(1, args.jobs)} frames already rendered", flush=True)
    # Blender skips frames whose file exists (use_overwrite off), so only the missing ones are rendered
    jobs = split_jobs(secs, fps, f_from, f_to, 1 if args.preview else args.jobs)
    print(f"vj: Blender {exe}\nvj: {W}x{H}, {samples} samples, {t_from:.1f}-{t_to:.1f}s ({f_to - f_from} frames)"
          + (f", {len(jobs)} parallel jobs" if len(jobs) > 1 else ""), flush=True)
    t0 = time.time()
    procs = []
    for k, (ja, jb) in enumerate(jobs):
        cmd = [exe, "-b", "--factory-startup", "-P", str(HERE / "blender_vj.py"), "--",
               "--spec", str(Path(args.spec).resolve()), "--curves", str(Path(args.curves).resolve()),
               "--frames", str(frames.resolve()), "--width", str(W), "--height", str(H), "--samples", str(samples),
               "--start", f"{ja / fps:.6f}", "--end", f"{jb / fps:.6f}", "--no-overwrite"]
        procs.append(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                      encoding="utf-8", errors="replace"))
    stop_file = os.environ.get("MV_STOP_FILE")
    stopped, bad, tails = [], [], [[] for _ in procs]
    lock = threading.Lock()

    def kill_all():
        for q in procs:
            if q.poll() is None:
                q.kill()

    def watch():
        while any(q.poll() is None for q in procs):
            if stop_file and Path(stop_file).exists():
                stopped.append(1)
                kill_all()
                return
            time.sleep(1)

    def read(k, proc):
        tag = f"[{k + 1}] " if len(procs) > 1 else ""
        for line in proc.stdout:
            line = line.rstrip()
            with lock:
                tails[k] = (tails[k] + [line])[-30:]
                if HANDLER_ERR in line and not bad:
                    bad.append(line)
                    kill_all()   # every later frame would be wrong too
                elif bad and len(bad) < 25:
                    bad.append(line)
                if line.startswith("vj:") or "Error" in line or "Traceback" in line:
                    print(tag + line, flush=True)

    threading.Thread(target=watch, daemon=True).start()
    readers = [threading.Thread(target=read, args=(k, q), daemon=True) for k, q in enumerate(procs)]
    for r in readers:
        r.start()
    rcs = [q.wait() for q in procs]
    for r in readers:
        r.join()
    if bad:
        bad_frames = sorted(frames.glob("f_*.jpg"), key=lambda q: q.stat().st_mtime)[-3 * len(procs):]
        for q in bad_frames:   # rendered after (or while) the update failed
            q.unlink(missing_ok=True)
        raise SystemExit("vj: the frame update failed in Blender:\n" + "\n".join(bad))
    if stopped:
        print(f"vj: stopped; {len(list(frames.glob('f_*.jpg')))} frames kept for resuming", flush=True)
        sys.exit(3)
    for k, rc in enumerate(rcs):
        if rc != 0:
            print("\n".join(tails[k]), flush=True)
            raise SystemExit(f"Blender exited with {rc}")
    if len(procs) > 1:
        print(f"vj: {f_to - f_from} frames in {time.time() - t0:.0f}s with {len(procs)} jobs", flush=True)
    missing = [f for f in range(f_from, f_to) if not (frames / f"f_{f:05d}.jpg").exists()]
    if missing:
        raise SystemExit(f"vj: {len(missing)} frames missing after the render (first {missing[0]})")
    enc = ["ffmpeg", "-y", "-v", "error", "-framerate", str(fps), "-start_number", str(f_from),
           "-i", str(frames / "f_%05d.jpg")]
    if args.preview and Path(args.audio).exists():
        enc += ["-ss", f"{t_from:.3f}", "-t", f"{t_to - t_from:.3f}", "-i", args.audio, "-map", "0:v", "-map", "1:a",
                "-c:a", "aac", "-b:a", "192k", "-shortest"]
    enc += ["-frames:v", str(f_to - f_from), "-c:v", "libx264", "-preset", "medium", "-crf", "16" if not args.preview else "26",
            "-pix_fmt", "yuv420p", str(out)]
    subprocess.run(enc, check=True)
    shutil.rmtree(frames, ignore_errors=True)
    print(f"vj: {f_to - f_from} frames, {W}x{H}, in {time.time() - t0:.0f}s -> {out}", flush=True)


def rig(exe, args):
    """Front view of a model for marking its eyes / mouth (orthographic, 768x768)."""
    cmd = [exe, "-b", "--factory-startup", "-P", str(HERE / "blender_vj.py"), "--", "--rig", args.rig,
           "--yaw", str(args.yaw), "--frames", str(Path(args.out).resolve()), "--width", "768",
           "--samples", "16", "--spec", "-", "--curves", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not Path(args.out).exists():
        print(chr(10).join((r.stdout + r.stderr).splitlines()[-20:]))
        raise SystemExit("front view failed")
    print(f"vj: front view -> {args.out}")


def thumb(exe, args):
    cmd = [exe, "-b", "--factory-startup", "-P", str(HERE / "blender_vj.py"), "--", "--thumb", args.thumb,
           "--yaw", str(args.yaw), "--frames", str(Path(args.out).resolve()), "--width", "512", "--height", "512",
           "--samples", "16", "--spec", "-", "--curves", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not Path(args.out).exists():
        print(chr(10).join((r.stdout + r.stderr).splitlines()[-20:]))
        raise SystemExit("thumbnail failed")
    check_handler(r.stdout + r.stderr, "thumbnail")
    print(f"vj: thumbnail -> {args.out}")


def stills(exe, args):
    W, H = preview_size(args.width, args.height)
    out = Path(args.stills)
    out.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-b", "--factory-startup", "-P", str(HERE / "blender_vj.py"), "--",
           "--spec", str(Path(args.spec).resolve()), "--curves", str(Path(args.curves).resolve()),
           "--frames", str(out.resolve()), "--width", str(W), "--height", str(H), "--samples", "8", "--stills"]
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    lines = (r.stdout + r.stderr).splitlines()
    for line in lines:
        if line.startswith("vj:") or "Error" in line:
            print(line, flush=True)
    if r.returncode != 0:
        print(chr(10).join(lines[-30:]), flush=True)
        raise SystemExit(f"Blender exited with {r.returncode}")
    check_handler(r.stdout + r.stderr, "stills")
    print(f"vj: stills in {time.time() - t0:.0f}s -> {out.as_posix()}", flush=True)


if __name__ == "__main__":
    main()
