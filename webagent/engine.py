"""Project state + a single GPU worker that runs pipeline stages one at a time.

A project is a self-contained copy of the pipeline layout under projects/<id>/ (audio/, analysis/, stems/,
shots/, clips/, output/, workflows/); the repo's scripts/ are run with that folder as the working directory.
Only one job runs at a time (YuE2 and ComfyUI share the GPU, and two gen processes clobber index.json).
"""
import contextlib
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import psutil

from . import brain, cast, design, llm_local, models, montage, remake, studio, vj

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PROJECTS = ROOT / "projects"
PY = sys.executable

STAGES = ["concept", "music", "analysis", "refs", "design", "frames", "videos", "assemble"]
# stages after which a "review" project pauses for the user
CHECKPOINTS = {"concept", "music", "refs", "design", "frames", "videos"}
LABELS = {"concept": "Concept & lyrics", "music": "Song", "analysis": "Beat / section analysis",
          "refs": "Member reference portraits", "design": "Shot design", "frames": "First frames + QC",
          "videos": "Video clips + QC", "assemble": "Final cut"}
VJ_LABELS = {**LABELS, "refs": "Members (none in VJ mode)", "design": "VJ plan", "frames": "Preview (skipped)",
             "videos": "Blender render"}
MAX_QC_RETRIES = 1        # one automatic redo; a shot that still fails is left for the user (a new seed rarely helps)
# Measured, not asked: over 1877 finished clips the vision model called moving clips "a static image" and passed a
# white-out. Median brightness 0-255 (the only clips over 200 were white-outs) and mean change between 2 fps frames
# (the calmest real clip had 0.66).
QC_WHITE, QC_BLACK, QC_STILL = 200, 4, 0.3
QC_GIVE_UP = 3            # consecutive QC errors after which the round stops (the model is unavailable)
# Free RAM (GB) wanted before a ComfyUI session starts (machine has 32GB; LTX leaves ~4GB free while rendering,
# MiniMax H3 needs ~20GB: a library entry may set "min_free_ram_gb"). Below this the job pauses (needs user)
# instead of running into Claude Code / Windows killing processes when memory runs out.
RAM_FRAMES_GB = 10
SIDE_JOBS = ("song:", "cast:", "model:", "remake:")   # queue targets that are not MV projects
RAM_VIDEOS_GB = 16
RAM_LOW_GB = 2.5     # logged once per run when free RAM falls below this while a script runs
# Creation options (project st["opts"]): video mode, style preset, aspect ratio, part of the song.
VMODES = ("stage", "story", "visualizer", "lyric", "vj", "montage")   # lyric = stage visuals + karaoke captions on;
# montage = character montage (webagent/montage.py): many characters cut on the beat with slanted panels;
# vj = abstract audio-reactive visuals rendered by Blender EEVEE (webagent/vj.py, scripts/blender_vj.py): no ComfyUI
# frame (Qwen) / video (LTX) / output sizes per aspect ratio; 16:9 = the scripts' own defaults (no arguments)
ASPECTS = {"16:9": None,
           "9:16": {"frame": (768, 1344), "video": (704, 1280), "out": (720, 1280)},
           "1:1": {"frame": (1024, 1024), "video": (960, 960), "out": (1080, 1080)}}
RANGES = ("full", "chorus", "first45")
DEFAULT_OPTS = {"vmode": "stage", "style": None, "aspect": "16:9", "range": "full", "endframe": "long",
                "pacing": "beat"}
# Shot pacing (opts["pacing"]): beat = 1-2 bar shots cut to the music (the original design); script = long takes
# cut by the story, LONG_MIN_S..LONG_MAX_S each. Long takes rely on end frames (END_MIN_S below). The cap is set
# by VRAM, not by quality: a clip is generated slot + 0.3 s handle + 1 s end tail long, and past ~16 s generated
# the full-resolution second pass no longer fits (its first step alone took 5-7 min; 16 s slots = 17.3 s -> ~600 s
# per clip, 15 s -> ~270 s, 16 s -> ~350 s), so 14 s slots (15.3 s generated).
PACINGS = ("beat", "script")
LONG_MIN_S, LONG_MAX_S = 7.0, 14.0
# End frames (2026-12): shots at least this long (with members and an end_state) get an end frame that LTX-2.5 is
# anchored to. Long shots drift (15 s: medium shot pushed into a big close-up, necks bent); an end frame edited from
# the first frame (same camera, new pose) holds the framing. opts["endframe"]: long (default) / all / off.
END_MIN_S = 7.0
END_SEEDS = 3   # end-frame seeds tried per round until the framing matches the first frame
# end pose that did not change from the first frame (the storyboard often repeats the action): a fixed, clearly
# visible change is added. The local model's own suggestions were too weak ("leaning their heads together").
END_CHANGE = {1: "now looking down with eyes closed and a soft smile",
              2: "now resting their heads together, eyes closed, smiling softly"}
# the same for helmeted / masked people and shots with weapons or props (Over the Ridge: a smile on a full-face helmet)
END_CHANGE_ACTION = {1: "now standing still with the head turned to one side and the arms lowered",
                     2: "now standing a step apart, both turned toward each other, arms lowered"}


FACE_MODEL = Path("E:/models/face_detection/face_detection_yunet_2023mar.onnx")   # OpenCV zoo YuNet, 230 KB


def faces(path):
    """Face boxes as (cx, cy, h) in image fractions, left to right; None without OpenCV / the YuNet model.
    YuNet, not the Haar cascade: Haar misses tilted / eyes-closed faces, which are exactly the end poses we ask for."""
    try:
        import cv2
    except ImportError:
        return None
    im = cv2.imread(str(path))
    if im is None or not FACE_MODEL.exists():
        return None
    H, W = im.shape[:2]
    det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (W, H), 0.6)
    _, r = det.detect(im)
    r = [] if r is None else sorted(r.tolist(), key=lambda x: x[0])
    return [((x + w / 2) / W, (y + h / 2) / H, h / H) for x, y, w, h, *_ in r]


def same_framing(first, end):
    """'' when the end frame keeps the first frame's framing, else the problem. The edit model redraws a bigger pose
    change as a wider shot (s050: waist-up -> knees); the local vision model did not notice. Compares the faces' mean
    size (camera distance) and mean position; one face moving alone is the pose change itself (heads together)."""
    a, b = faces(first), faces(end)
    if not a or b is None:
        return ""   # no OpenCV / model, or no detectable face (e.g. a creature): nothing to compare
    if len(b) != len(a):
        return f"{len(a)} faces in the first frame, {len(b)} in the end frame"
    mean = lambda fs, i: sum(f[i] for f in fs) / len(fs)
    ratio = mean(b, 2) / mean(a, 2)
    if not 0.88 <= ratio <= 1.15:
        return f"faces {round(100 * (ratio - 1)):+d}% in size (the shot got {'closer' if ratio > 1 else 'wider'})"
    if abs(mean(b, 0) - mean(a, 0)) > 0.08 or abs(mean(b, 1) - mean(a, 1)) > 0.06:
        return "the people moved in the frame (camera or position changed)"
    return ""   # no OpenCV / no detectable face (e.g. a creature): nothing to compare
    if len(b) != len(a):
        return f"{len(a)} faces in the first frame, {len(b)} in the end frame"
    for (x0, y0, h0), (x1, y1, h1) in zip(a, b):
        if abs(h1 / h0 - 1) > 0.15:
            return f"a face is {round(100 * (h1 / h0 - 1))}% {'larger' if h1 > h0 else 'smaller'} (camera moved)"
        if abs(x1 - x0) > 0.06 or abs(y1 - y0) > 0.06:
            return "a face moved in the frame (camera or position changed)"
    return ""
STYLES_FILE = ROOT / "data" / "mv_styles.json"
# post-production (st["post"]): captions, music-driven effects, colour grade, upscale; per-shot offset/transition
# live in st["overrides"][sid] next to the prompt overrides
DEFAULT_POST = {"captions": {"on": False, "style": "classic"}, "fx": {"pulse": 0.0, "punch": 0.0, "where": "all"},
                "grade": "none", "harmony": "off", "harmony_motion": "off", "upscale": False, "mirror": "off", "split": "off", "slant": "off",
                "title": {"on": False, "text": "", "lines": [], "when": "always"}}
HARMONY = {"off": 0.0, "light": 0.55, "strong": 1.0}   # chord colour / camera breath (scripts/harmony.py): strength
SLANTS = ("off", "loud", "all")   # slanted panel transitions at the cuts: off / choruses and loud sections / every cut
SPLITS = ("off", "loud", "all", "pick")   # split screen 1 -> 4 -> 9 -> 4 -> 1 per 4 bars: off / loud sections /
# everywhere / the sections ticked on the page (post["split_secs"], section indexes)
MIRRORS = ("off", "lr", "quad", "auto")   # mirror / kaleidoscope in the cut; auto: lr in verses, quad in choruses
UPSCALE = {"16:9": "1920x1080", "9:16": "1080x1920", "1:1": None}   # 1:1 is already 1080x1080
UPSCALE_2K = {"16:9": "2560x1440", "9:16": "1440x2560", "1:1": "1440x1440"}   # AI (RealESRGAN) per clip, then cut at 2K
UPSCALES = ("off", "1080", "2k", "2k_hq")   # 2k_hq: SeedVR2 per clip (~6.5 min/clip, far more detail than RealESRGAN)
RAM_SEEDVR2_GB = 8
SHOT_EDIT_KEYS = ("offset", "trans")


def mv_styles():
    return json.loads(STYLES_FILE.read_text(encoding="utf-8")) if STYLES_FILE.exists() else []


CHUNK_BUDGET = 400   # seconds of estimated LTX time per ComfyUI session (it leaks RAM per clip)


STOP_FILE = ".stop_after_shot"   # gen_frames / gen_videos finish the shot they are on, then exit (soft stop)


def positive_fix(fix):
    """Drop negated parts ("no people", "without hands") of a QC fix: LTX at cfg=1 ignores negations and
    the word itself pulls the thing into the video."""
    parts = [x.strip() for x in fix.split(",")]
    return ", ".join(x for x in parts if x and not re.match(r"(no|not|without|never|avoid)\b", x, re.I))


def measure_clip(clip):
    """Major defects that can be measured: [(kind, text, prompt fix)]. Empty when ffmpeg cannot read the clip."""
    w, h = 160, 90
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-an", "-vf", f"fps=2,scale={w}:{h},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (w * h)
    if n < 2:
        return []
    import numpy as np
    a = np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, -1).astype(np.int16)
    light, move = float(np.median(a.mean(1))), float(np.abs(np.diff(a, axis=0)).mean())
    out = []
    if light >= QC_WHITE:
        out.append(("white", f"画面大部分时间过曝发白（亮度 {light:.0f}/255）",
                    "soft dim light, deep rich colours, the scene stays clearly visible"))
    elif light <= QC_BLACK:
        out.append(("black", f"画面几乎全黑（亮度 {light:.0f}/255）", "the scene is clearly lit"))
    if move < QC_STILL:
        out.append(("still", f"画面完全静止（变化 {move:.2f}）", "clear continuous motion"))
    return out


class Cancelled(Exception):
    pass


def ace_release(log=None):
    """Stop the ACE Music service if a song job left it running (a cancelled job kills only the client script)."""
    if not (ROOT / "config" / "ace_music.json").exists():
        return
    r = subprocess.run([PY, SCRIPTS / "ace_music.py", "status"], capture_output=True, text=True)
    if r.stdout.strip() == "running":
        if log:
            log("stopping the ACE Music service to free the GPU")
        subprocess.run([PY, SCRIPTS / "ace_music.py", "stop"], capture_output=True, text=True)


class NeedsUser(Exception):
    """The stage can't go on without the user (sign in, approve a download credit, upload a file)."""


MUSIC_SOURCES = ("library", "yue2", "suno", "upload")   # library = a song from the music studio


_PROJECT_LOCKS = {}
_PROJECT_LOCKS_GUARD = threading.Lock()


class Project:
    def __init__(self, pid):
        self.id = pid
        self.dir = PROJECTS / pid
        self.path = self.dir / "project.json"
        # one lock per project id, shared by every Project object (each request makes a new one): otherwise
        # a page edit and the engine thread can load/save project.json at the same time and lose an update
        with _PROJECT_LOCKS_GUARD:
            self.lock = _PROJECT_LOCKS.setdefault(pid, threading.RLock())

    # -------- state
    def load(self):
        with self.lock:
            return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, st):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    def update(self, fn):
        with self.lock:
            st = self.load()
            fn(st)
            self.save(st)
            return st

    def set_stage(self, stage, status, msg=""):
        def f(st):
            st["stages"][stage] = {"status": status, "msg": msg, "t": time.time()}
        self.update(f)

    def log(self, text):
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        with open(self.dir / "agent.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def rel(self, p):
        return Path(p).as_posix()

    def jload(self, rel, default=None):
        p = self.dir / rel
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    def jsave(self, rel, data):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def create_project(title, brief, mode, music_source="yue2", song_id=None, cast_ids=None, opts=None):
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:24] or "mv"
    pid = f"{slug}_{time.strftime('%Y%m%d_%H%M%S')}"
    d = PROJECTS / pid
    for sub in ("audio", "analysis", "shots/refs", "shots/plates", "shots/frames", "clips", "output", "music"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "workflows", d / "workflows", ignore=shutil.ignore_patterns("video_*.json", "library.json", "user"))
    st = {"id": pid, "title": title, "brief": brief, "mode": mode, "created": time.time(),
          "stages": {s: {"status": "pending", "msg": ""} for s in STAGES},
          "concept": None, "music": {"seed": 42, "runs": [], "source": music_source, "song_id": song_id}, "overrides": {}, "qc": {"frames": {}, "clips": {}},
          "refs": {}, "error": None, "cast": list(cast_ids or []), "opts": {**DEFAULT_OPTS, **(opts or {})},
          "post": json.loads(json.dumps(DEFAULT_POST))}
    if st["opts"]["vmode"] == "lyric":
        st["post"]["captions"]["on"] = True
    if st["opts"]["vmode"] == "montage":   # the look of the reference edits: slanted panels at every cut
        st["post"]["slant"] = "all"
        st["post"]["grade"] = "silver"
    if st["opts"]["vmode"] == "vj":   # Blender VJ: image style presets do not apply (picture comes from the plan)
        st["opts"]["style"] = None
    style = next((x for x in mv_styles() if x["id"] == st["opts"].get("style")), None)
    for k, v in ((style or {}).get("post") or {}).items():   # a style can bring its own finishing (VJ: mirror)
        if isinstance(v, dict) and isinstance(st["post"].get(k), dict):
            st["post"][k].update(v)
        else:
            st["post"][k] = v
    p = Project(pid)
    p.dir.mkdir(parents=True, exist_ok=True)
    p.save(st)
    p.log(f"project created ({mode} mode)")
    return p


def latest_cut(pdir):
    """The newest finished cut (output/*.mp4), or None."""
    cuts = [f for f in Path(pdir).glob("output/*.mp4") if f.stat().st_size > 0]
    return max(cuts, key=lambda f: f.stat().st_mtime) if cuts else None


def _dark(img):
    from PIL import Image, ImageStat
    with Image.open(img) as im:
        return sum(ImageStat.Stat(im.convert("L")).mean) < 14


def banner_source(pdir, video=True):
    """What the library card shows: the newest cut, else the first chosen first frame. (path, mtime) or None."""
    cut = latest_cut(pdir) if video else None
    if cut:
        return cut, cut.stat().st_mtime
    try:
        idx = json.loads((Path(pdir) / "shots/frames/index.json").read_text(encoding="utf-8"))
        for sid in sorted(idx):
            f = Path(pdir) / (idx[sid].get("chosen") or "")
            if idx[sid].get("chosen") and f.is_file():
                return f, f.stat().st_mtime
    except Exception:
        pass
    return None


def banner(pdir):
    """output/banner.jpg (640 wide), made again when its source is newer. From a cut: the most typical frame
    (ffmpeg thumbnail) in the 3 s after the first chorus / loud section starts, or a third of the way in."""
    src = banner_source(pdir)
    if not src:
        return None
    f, t = src
    out = Path(pdir) / "output/banner.jpg"
    if out.is_file() and out.stat().st_mtime >= t:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    if f.suffix.lower() == ".mp4":
        dur = 0.0
        try:
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                        "default=nw=1:nk=1", str(f)], capture_output=True, text=True).stdout)
        except ValueError:
            pass
        at = dur / 3
        try:
            secs = json.loads((Path(pdir) / "analysis/beats.json").read_text(encoding="utf-8"))["sections"]
            loud = [x for x in secs if "chorus" in x["name"].lower() and "pre" not in x["name"].lower()] \
                or [x for x in secs if x.get("mean_energy", 0) >= 0.6]
            if loud and loud[0]["start"] + 2 < dur:   # song time; a cut that starts later (chorus range) uses 1/3
                at = loud[0]["start"] + 1.0
        except Exception:
            pass
        r = None
        for a in (at, dur / 2, dur * 2 / 3, dur / 4):   # skip a dark frame (an intro, a black gap in a light show)
            a = max(0.0, min(a, dur - 3.5)) if dur > 4 else 0.0
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.2f}", "-i", str(f), "-t", "3",
                                "-vf", "thumbnail=72,scale=640:-2", "-frames:v", "1", "-q:v", "4", str(out)],
                               capture_output=True)
            if r.returncode == 0 and out.is_file() and not _dark(out):
                return out
        still = next((x for x in [banner_source(pdir, video=False)] if x), None)
        if still:
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(still[0]), "-vf", "scale=640:-2",
                                "-q:v", "4", str(out)], capture_output=True)
    else:
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-vf", "scale=640:-2", "-q:v", "4",
                            str(out)], capture_output=True)
    return out if r.returncode == 0 and out.is_file() else None


def list_projects():
    """Newest first: the time of the newest cut, or when the project was created if it has none yet."""
    out = []
    for d in PROJECTS.glob("*/project.json"):
        try:
            st = json.loads(d.read_text(encoding="utf-8"))
            src = banner_source(d.parent)
            cut = latest_cut(d.parent)
            out.append({"id": st["id"], "title": st["title"], "mode": st["mode"],
                        "vmode": (st.get("opts") or {}).get("vmode", "stage"),
                        "stages": {k: v["status"] for k, v in st["stages"].items()},
                        "t": cut.stat().st_mtime if cut else st.get("created") or d.stat().st_mtime,
                        "banner": int(src[1]) if src else None})
        except Exception:
            pass
    out.sort(key=lambda x: x["t"], reverse=True)
    return out


# ====================================================================== worker
class Engine:
    def __init__(self):
        self.q = queue.Queue()
        self.current = None          # (pid, task name)
        self.proc = None
        self.cancel_flag = False
        self.soft_stop = False       # "stop after this shot": the scripts see STOP_FILE, the engine stops after them
        # the local LLM (Unsloth Studio) and ComfyUI / YuE2 share the 16GB GPU: loading one evicts the other
        llm_local.BEFORE_LOAD = lambda: (subprocess.run([PY, SCRIPTS / "comfy_server.py", "stop"],
                                                        capture_output=True, text=True), ace_release())
        llm_local.idle_watch()       # unload the local model after 10 idle minutes (cfg idle_unload_min)
        self._reset_interrupted()
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def _reset_interrupted():
        """A stage still marked running when the server starts was cut off by the restart (its process died with
        the old server): show it as interrupted so the page offers to run / resume it, instead of spinning forever.
        Not while a server is up: a bare `import webagent.server` (a code check) marked a live render interrupted."""
        import socket
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 8700)) == 0:
                return
        for f in PROJECTS.glob("*/project.json"):
            try:
                p = Project(f.parent.name)
                running = [k for k, v in p.load()["stages"].items() if v.get("status") == "running"]
                if not running:
                    continue

                def fix(st):
                    for k in running:
                        st["stages"][k].update(status="error", msg="interrupted: the server was restarted")
                p.update(fix)
                p.log(f"server restarted: {', '.join(running)} was interrupted (run it again to continue)")
            except Exception:
                pass

    # -------- public
    def submit(self, pid, task, **kw):
        self.q.put((pid, task, kw))

    def queued(self):
        return [(p, t) for p, t, _ in list(self.q.queue)]

    def stopping(self):
        return self.cancel_flag or self.soft_stop

    def _stop_file(self, on):
        cur = self.current
        if not cur or cur[0].startswith(SIDE_JOBS):
            return
        f = PROJECTS / cur[0] / STOP_FILE
        if on:
            f.write_text("stop", encoding="utf-8")
        else:
            f.unlink(missing_ok=True)

    def cancel(self, soft=False):
        """soft: let the running shot finish (no wasted render), then stop; resume later with the stage's button."""
        if soft:
            self.soft_stop = True
            self._stop_file(True)
            return
        self.cancel_flag = True
        if self.proc and self.proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True)

    # -------- loop
    def _loop(self):
        while True:
            pid, task, kw = self.q.get()
            self.current = (pid, task)
            self.cancel_flag = False
            self.soft_stop = False
            self._stop_file(False)
            if pid.startswith("song:"):
                llm_local.LOG = studio.Song(pid[5:]).log
                self._song_job(pid[5:], task, kw)
                continue
            if pid.startswith("cast:"):
                self._cast_job(pid[5:], task, kw)
                continue
            if pid.startswith("model:"):
                self._model_job(pid[6:], task, kw)
                continue
            if pid.startswith("remake:"):
                self._remake_job(pid[7:], task, kw)
                continue
            p = Project(pid)
            llm_local.LOG = p.log   # local-LLM load/unload messages go to this job's log
            try:
                if task in STAGES:
                    self._run_stage(p, task)
                else:
                    getattr(self, "task_" + task)(p, **kw)
            except NeedsUser as e:
                p.log(f"{task}: waiting for you - {e}")
                if task in STAGES:
                    p.set_stage(task, "waiting", str(e))
            except Cancelled:
                p.log(f"{task}: {'stopped after the current shot' if self.soft_stop else 'cancelled'}")
                if task in STAGES:
                    p.set_stage(task, "error", "cancelled")
            except Exception as e:
                p.log(f"{task}: ERROR {e}\n{traceback.format_exc()}")
                if task in STAGES:
                    p.set_stage(task, "error", str(e)[:500])
            finally:
                self._stop_file(False)
                self.current = None
                self.proc = None

    def _cast_job(self, cid, task, kw):
        try:
            d = cast.Draft(cid)
            if not d.load():
                return   # deleted while queued
        except ValueError:
            return
        llm_local.LOG = d.log
        # a finished member's views job must not turn it back into a draft: its state lives in view_status
        fail = (lambda m: d.set(view_status="error", view_msg=m)) if task == "views" else \
            (lambda m: d.set(status="error", msg=m))
        try:
            getattr(self, "cast_" + task)(d, **kw)
        except Cancelled:
            d.log(f"{task}: cancelled")
            fail("cancelled")
        except Exception as e:
            d.log(f"{task}: ERROR {e}\n{traceback.format_exc()}")
            fail(str(e)[:500])
        finally:
            self.current = None
            self.proc = None

    def cast_gen(self, d, new_look=False):
        """A character on its own: the model writes the look (unless the user wrote it), then 4 portraits."""
        c = d.set(status="running", msg="")
        src = cast.source_path(d.id) if c.get("source") else None
        if src and not src.exists():
            src = None
        if new_look or not c.get("look"):
            try:
                r = brain.character(c["desc"], c["category"], c["render"], c.get("name", ""), image=src)
                c = d.set(**{k: r[k] for k in ("name", "noun", "look", "signature_color", "video_desc")})
                d.log(f"character: {c['name']} - {c['look']}")
            except Exception as e:   # no model available: the user's own words are the look
                if not c["desc"] and not src:
                    raise
                if not c["desc"]:   # only a picture: the edit keeps what it shows
                    c = d.set(desc=f"the {c['category']} character in the picture")
                d.log(f"character: LLM unavailable ({str(e)[:150]}); using your description as the look")
                c = d.set(look=c["desc"], name=c.get("name") or "Char", signature_color=c.get("signature_color") or "soft",
                          video_desc=c.get("video_desc") or f"the {c['category']} character")
        if src:   # from the user's picture: Qwen edit redraws it as portraits; candidate 0 is the picture itself
            (d.dir / "edit_prompt.txt").write_text(cast.edit_prompt(
                c["category"], c["render"], c.get("noun"), c["look"], c.get("signature_color")), encoding="utf-8")
            self._comfy_side_job(d, [SCRIPTS / "gen_char_from_image.py", "--image", "source.png", "--prompt-file",
                                     "edit_prompt.txt", "--n", "3", "--start", "1", "--seed-base", 10 + 7 * c["gens"],
                                     "--workflow", ROOT / "workflows/qwen21_edit_api.json"])
            d.set(status="pick", gens=c["gens"] + 1)
            d.log("portraits ready: pick one (the first is your own picture)")
            return
        (d.dir / "members.json").write_text(json.dumps({
            "members": {"char": {"look": c["look"], "signature_color": c.get("signature_color") or "neutral"}},
            "reference_sheet_prompt": cast.sheet_prompt(c["category"], c["render"])}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        self._comfy_side_job(d, [SCRIPTS / "gen_refs.py", "--members", "members.json", "--n", "4", "--only", "char",
                                 "--workflow", ROOT / "workflows/qwen21_t2i_api.json", "--seed-base", 10 + 7 * c["gens"]])
        d.set(status="pick", gens=c["gens"] + 1)
        d.log("portraits ready: pick one")

    # -------- video remakes (remakes/<id>/, see webagent/remake.py and scripts/v2v.py)
    def _remake_job(self, rid, task, kw):
        try:
            j = remake.Job(rid)
            if not j.load():
                return   # deleted while queued
        except ValueError:
            return
        llm_local.LOG = j.log
        try:
            getattr(self, "remake_" + task)(j, **kw)
        except Cancelled:
            j.log(f"{task}: cancelled")
            j.set(status="error", msg="cancelled")
        except Exception as e:
            j.log(f"{task}: ERROR {e}\n{traceback.format_exc()}")
            j.set(status="error", msg=str(e)[:500])
        finally:
            self.current = None
            self.proc = None

    def remake_member(self, r):
        if r["mode"] != "replace":
            return None
        m = cast.get(r.get("cast_id") or "") if r.get("cast_id") else None
        if not m or not cast.ref_path(m["id"]).exists():
            raise RuntimeError("pick a character from the cast library first")
        return m

    def remake_prep(self, j, keys=True):
        """Size the upload (prep/), then the keyframes to pick from (LTX), or straight to 'ready' (SCAIL)."""
        r = j.set(status="running", msg="", stage="prep")
        member = self.remake_member(r)
        self.sh(j, [SCRIPTS / "v2v.py", "prep", "--src", r["source"], "--mode",
                    "replace" if r["engine"] == "scail" else "style", "--start", r["start"], "--end", r["end"]])
        if r["engine"] == "scail":
            shutil.copy(cast.ref_path(member["id"]), j.dir / "ref.png")
            j.set(status="ready", stage="", key=None)
            j.log("ready: press render")
            return
        if keys:
            self.remake_keys(j)

    def remake_keys(self, j, more=False):
        """3 keyframes: the first source frame redrawn by Qwen edit (style, or the person swapped in)."""
        r = j.set(status="running", msg="", stage="keys")
        member = self.remake_member(r)
        (j.dir / "key_prompt.txt").write_text(remake.key_prompt(r, member), encoding="utf-8")
        args = [SCRIPTS / "v2v.py", "key", "--prompt-file", "key_prompt.txt", "--n", 3,
                "--start", len(r["keys"]) if more else 0, "--seed-base", 10 + 7 * r.get("key_gens", 0)]
        if member:
            shutil.copy(cast.ref_path(member["id"]), j.dir / "ref.png")
            args += ["--ref", "ref.png"]
        if not more:
            for f in (j.dir / "keys").glob("key*.png"):
                f.unlink()
        self.need_ram(j, RAM_FRAMES_GB, "keyframes")
        self._comfy_side_job(j, args)
        j.set(status="pick", stage="", key=None, key_gens=r.get("key_gens", 0) + 1)
        j.log("keyframes ready: pick one")

    def remake_render(self, j):
        r = j.set(status="running", msg="", stage="render")
        member = self.remake_member(r)
        meta = r.get("meta") or {}
        frames = [j.dir / "prep/first.png"]
        if meta.get("frames"):   # middle and last frame for the description
            n = meta["frames"]
            for k, at in (("third", n // 3), ("two_thirds", 2 * n // 3), ("last", n - 1)):
                f = j.dir / f"prep/{k}.png"
                if not f.exists():
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", j.dir / "prep/src.mp4", "-vf",
                                    f"select=eq(n\\,{at})", "-frames:v", "1", f], capture_output=True)
                if f.exists():
                    frames.append(f)
        if not r.get("prompt"):   # the user may have written / edited it
            who = (r.get("target") or "the main person") if member else ""
            try:
                desc = brain.remake_describe(frames, who)
            except Exception as e:
                j.log(f"description: model unavailable ({str(e)[:150]}); using the style words only")
                desc = ""
            r = j.set(prompt=remake.video_prompt(r, desc, member))
        j.log(f"prompt: {r['prompt']}")
        (j.dir / "prompt.txt").write_text(r["prompt"], encoding="utf-8")
        seed = 42 + 7 * r.get("render_gens", 0)
        if r["engine"] == "scail":
            args = [SCRIPTS / "v2v.py", "replace", "--ref", "ref.png", "--prompt-file", "prompt.txt",
                    "--target", r.get("target") or "person", "--seed", seed,
                    "--ref-target", "human" if (member.get("category") or "human") in ("human", "cartoon")
                    else (member.get("noun") or "character")]
        else:
            if r.get("key") is None:
                raise RuntimeError("pick a keyframe first")
            args = [SCRIPTS / "v2v.py", "style", "--key", f"keys/key{r['key']}.png", "--prompt-file", "prompt.txt",
                    "--seed", seed]
        self.need_ram(j, RAM_VIDEOS_GB, "video remake")
        before = {p.name for p in (j.dir / "out").glob("*.mp4")} if (j.dir / "out").exists() else set()
        t0 = time.time()
        self._comfy_side_job(j, args)
        new = [p for p in (j.dir / "out").glob("*.mp4") if p.name not in before] or \
            sorted((j.dir / "out").glob("*.mp4"), key=lambda p: p.stat().st_mtime)[-1:]
        outs = [o for o in r.get("outputs", []) if o["file"] != f"out/{new[0].name}"]
        outs.append({"file": f"out/{new[0].name}", "t": time.time(), "engine": r["engine"], "key": r.get("key"),
                     "prompt": r["prompt"], "secs": round(time.time() - t0)})
        j.set(status="done", stage="", outputs=outs, render_gens=r.get("render_gens", 0) + 1)
        j.log(f"done: out/{new[0].name} ({round(time.time() - t0)}s)")

    # -------- 3D models from a description (models/gen_*/, see webagent/models.py)
    def _model_job(self, mid, task, kw):
        try:
            d = models.Draft(mid)
            if not d.load():
                return   # deleted while queued
        except ValueError:
            return
        llm_local.LOG = d.log
        # finding the eyes / mouth of a finished model must not turn it back into a draft
        fail = (lambda m: d.set(rig_status="error", rig_msg=m)) if task == "rig" else \
            (lambda m: d.set(status="error", msg=m))
        try:
            getattr(self, "model_" + task)(d, **kw)
        except Cancelled:
            d.log(f"{task}: cancelled")
            fail("cancelled")
        except Exception as e:
            d.log(f"{task}: ERROR {e}\n{traceback.format_exc()}")
            fail(str(e)[:500])
        finally:
            self.current = None
            self.proc = None

    def model_images(self, d, new_prompt=False):
        """The model writes the picture prompt from the idea (unless the user edited it), then 4 candidates."""
        m = d.set(status="running", msg="", stage="images")
        if new_prompt or not m.get("prompt"):
            try:
                r = brain.model3d_prompt(m["idea"], m.get("name", ""))
                m = d.set(prompt=r["prompt"], desc=m.get("desc") or r["desc"], name=m.get("name") or r["name"])
                d.log(f"prompt: {m['prompt']}")
            except Exception as e:   # no model available: the user's own words are the prompt
                d.log(f"prompt: LLM unavailable ({str(e)[:150]}); using your description")
                m = d.set(prompt=m["idea"], name=m.get("name") or m["idea"][:20])
        self.need_ram(d, RAM_FRAMES_GB, "3D model pictures")
        self._comfy_side_job(d, [SCRIPTS / "gen_model3d.py", "images", "--prompt", m["prompt"], "--out-dir", "cands",
                                 "--n", models.N_CANDS, "--seed-base", 10 + 7 * m.get("gens", 0)])
        d.set(status="pick", stage="", gens=m.get("gens", 0) + 1)
        d.log("pictures ready: pick one")

    def model_mesh(self, d, k):
        """The picked picture -> textured GLB with TRELLIS 2 (8-11 minutes), then the thumbnail."""
        m = d.set(status="running", msg="", stage="mesh")
        shutil.copy(models.cand_path(d.id, k), d.dir / "source.png")
        self.need_ram(d, RAM_FRAMES_GB, "image to 3D")
        self._comfy_side_job(d, [SCRIPTS / "gen_model3d.py", "mesh", "--image", "source.png", "--out", "model.glb"])
        name = m.get("name") or "model"
        m = d.set(stage="", file="model.glb", name=name, desc=m.get("desc") or m.get("prompt", "")[:300])
        m.pop("status", None)   # usable from now on (scenes, vocab)
        models._write(m)
        d.log("model ready: rendering the thumbnail")
        models.thumbnail(d.id, log=d.log)
        self.model_rig(d)

    def model_rig(self, d):
        """Front view + the vision model marks the eyes and mouth (for the lead's jaw / eye lasers in VJ)."""
        m = d.set(rig_status="running", rig_msg="")
        models.render_front(d.id, log=d.log)
        r = brain.model_rig(models.front_path(d.id), m.get("desc") or m.get("name", ""))
        rig = {"eyes": [[r["left_eye"]["x"], r["left_eye"]["y"]], [r["right_eye"]["x"], r["right_eye"]["y"]]]
               if r.get("has_eyes") else [],
               "mouth": [r["mouth"]["x"], r["mouth"]["y"]] if r.get("has_mouth") else None, "auto": True}
        models.set_rig(d.id, rig)
        d.set(rig_status=None, rig_msg="")
        d.log(f"eyes / mouth: {models.get(d.id, drafts=True).get('rig')}")

    def _comfy_side_job(self, d, args):
        """A ComfyUI job outside an MV: start ComfyUI if needed and stop it again afterwards (unless an MV job
        is queued and will want it)."""
        was_running = subprocess.run([PY, SCRIPTS / "comfy_server.py", "status"], capture_output=True,
                                     text=True).stdout.startswith("running")
        self.ensure_comfy(d)
        try:
            self.sh(d, args)
        finally:
            if not was_running and not any(not j[0].startswith(SIDE_JOBS) for j in self.queued()):
                self.comfy(d, "stop")   # give the GPU/RAM back unless an MV job is waiting for ComfyUI

    def cast_views(self, d):
        """Side + back views edited from the confirmed portrait (2 candidates each; the first is chosen)."""
        c = d.set(view_status="running", view_msg="")
        if not cast.ref_path(d.id).exists():
            raise RuntimeError("pick a portrait first")
        n = c.get("view_gens", 0)
        self._comfy_side_job(d, [SCRIPTS / "gen_views.py", "--ref", "ref.png", "--noun", c.get("noun") or "woman",
                                 "--category", c.get("category") or "human", "--n", "2", "--seed-base", 30 + 7 * n,
                                 "--workflow", ROOT / "workflows/qwen21_edit_api.json"])
        for v in cast.VIEW_NAMES:
            cast.choose_view(d.id, v, 0)
        d.set(view_status=None, view_msg="", view_gens=n + 1)
        d.log("side and back views ready")

    def _song_job(self, sid, task, kw):
        s = studio.Song(sid)
        try:
            try:
                getattr(self, "song_" + task)(s, **kw)
            except Exception as e:
                if task != "cover" or isinstance(e, NeedsUser):
                    raise
                # cover art is optional: a failure must not turn a finished song into an error
                tb = "" if isinstance(e, Cancelled) else "\n" + traceback.format_exc()
                s.log(f"cover: ERROR {e}{tb}")
                s.set(cover_error=str(e)[:300])
        except NeedsUser as e:
            s.log(f"{task}: waiting for you - {e}")
            s.set(status="needs", msg=str(e))
        except Cancelled:
            s.log(f"{task}: cancelled")
            s.set(status="error", msg="cancelled")
        except Exception as e:
            s.log(f"{task}: ERROR {e}\n{traceback.format_exc()}")
            s.set(status="error", msg=str(e)[:500])
        finally:
            self.current = None
            self.proc = None

    def _run_stage(self, p, stage):
        p.set_stage(stage, "running")
        p.log(f"=== {LABELS[stage]} ===")
        getattr(self, "stage_" + stage)(p)
        self._complete(p, stage)

    def _complete(self, p, stage):
        st = p.load()
        if st["mode"] == "review" and stage in CHECKPOINTS and not (stage in ("refs", "frames") and self.is_vj(p)) \
                and not (stage == "refs" and self.is_montage(p)):   # montage: no members, nothing to pick
            p.set_stage(stage, "waiting", "waiting for your review")
            p.log(f"{stage}: ready for review")
        else:
            self._finish(p, stage)

    def _finish(self, p, stage):
        p.set_stage(stage, "done")
        i = STAGES.index(stage)
        if i + 1 < len(STAGES):
            self.submit(p.id, STAGES[i + 1])

    def approve(self, pid, stage):
        p = Project(pid)
        st = p.load()
        if st["stages"][stage]["status"] != "waiting":
            return
        if stage == "music" and (st["music"].get("needs") or not (p.dir / "audio/song.wav").exists()):
            return    # nothing usable yet (Suno download not approved / no upload)
        self._finish(p, stage)

    # -------- helpers
    def sh(self, p, args, env=None, check=True, capture=None):
        if self.stopping():
            raise Cancelled()
        cmd = [PY, "-u"] + [str(a) for a in args]
        p.log("$ " + Path(str(args[0])).name + " " + " ".join(str(a) for a in args[1:]))
        e = dict(os.environ, PYTHONIOENCODING="utf-8", MV_STOP_FILE=str(p.dir / STOP_FILE), **(env or {}))
        self.proc = subprocess.Popen(cmd, cwd=p.dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     env=e, text=True, encoding="utf-8", errors="replace")
        for line in self.proc.stdout:
            line = line.rstrip()
            if capture is not None:
                capture.append(line)
            if line and not line.startswith(("Exception ignored", "Traceback (most recent call last)", "  File ",
                                             "OSError: [WinError 6]", "    ")):
                p.log("  " + line)
        rc = self.proc.wait()
        self.proc = None
        if self.stopping():
            raise Cancelled()
        if check and rc != 0:
            raise RuntimeError(f"{Path(str(args[0])).name} exited with {rc}")
        return rc

    def comfy(self, p, action):
        llm_local.release(p.log)   # "start" (ComfyUI) and "stop" (before YuE2) both need the GPU free
        ace_release(p.log)
        args = [SCRIPTS / "comfy_server.py", action] + (["--cache-none"] if action == "start" else [])
        self.sh(p, args, check=(action == "start"))

    @staticmethod
    def free_ram_gb():
        return psutil.virtual_memory().available / 2 ** 30

    def need_ram(self, p, need, what):
        """Make sure about `need` GB of RAM is free before a heavy step: unload the local LLM and stop ComfyUI
        (it keeps models in RAM) if needed; if it is still short, pause the job for the user."""
        free = self.free_ram_gb()
        if free >= need:
            return
        p.log(f"memory: {free:.1f} GB free before {what} (want {need} GB); unloading the local LLM and ComfyUI")
        llm_local.release(p.log)
        r = subprocess.run([PY, SCRIPTS / "comfy_server.py", "status"], capture_output=True, text=True)
        if r.stdout.startswith("running"):
            self.comfy(p, "stop")
        time.sleep(3)
        free = self.free_ram_gb()
        p.log(f"memory: {free:.1f} GB free now")
        if free < need:
            raise NeedsUser(f"only {free:.1f} GB RAM free, {what} needs about {need} GB: close large programs "
                            "(browser tabs, games, other AI tools) and continue")

    @contextlib.contextmanager
    def ram_watch(self, p, what):
        """Log (once) when free RAM gets critically low while a script runs, so a killed process can be explained."""
        stop = threading.Event()

        def watch():
            low = None
            while not stop.wait(10):
                f = self.free_ram_gb()
                if f < RAM_LOW_GB and (low is None or f < low - 1):
                    p.log(f"memory WARNING: only {f:.1f} GB RAM free during {what}")
                    low = f
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()

    def ensure_comfy(self, p):
        llm_local.release(p.log)
        r = subprocess.run([PY, SCRIPTS / "comfy_server.py", "status"], capture_output=True, text=True)
        if not r.stdout.startswith("running"):   # "not running" also contains "running"
            self.comfy(p, "start")

    def style_env(self, p):
        c = p.load()["concept"] or {}
        env = {}
        if c.get("frame_style"):
            env["MV_FRAME_STYLE"] = c["frame_style"]
        if c.get("video_style"):
            env["MV_VIDEO_STYLE"] = c["video_style"]
        if any(m.get("noun") == "man" or m.get("category") not in (None, "", "human", "cartoon")
               for m in c.get("members", [])):
            env["MV_KEEP_NEUTRAL"] = "1"
        return env

    def members_info(self, p):
        return p.jload("shots/members.json")["members"]

    def ref_paths(self, p, names):
        return {n: p.dir / f"shots/refs/{n}.png" for n in names if (p.dir / f"shots/refs/{n}.png").exists()}

    # ================================================================ stages
    def stage_concept(self, p):
        st = p.load()
        if not st["concept"] and self.is_vj(p):
            self.vj_concept(p)
        if not st["concept"] and self.is_montage(p):
            self.montage_concept(p)
        if not st["concept"] and not self.is_vj(p) and not self.is_montage(p):
            song = self.library_song(p)
            p.log(f"asking {brain.who('concept')} for a concept" + (f" for the song '{song['title']}'..." if song else "..."))
            members = [cast.member(cid) for cid in st.get("cast") or []]
            if members:
                p.log(f"cast library: {', '.join(m['name'] for m in members)} star in this MV")
            o = self.opts(p)
            style = next((x for x in mv_styles() if x["id"] == o["style"]), None)
            if o["vmode"] != "stage" or style:
                p.log(f"options: {o['vmode']} mode" + (f", style {style['name_en']}" if style else "")
                      + f", {o['aspect']}, range {o['range']}")
            c = brain.concept(st["brief"], song, members, self.scene_mode(p), style)
            p.update(lambda s: s.__setitem__("concept", c))
            for m in members:
                cast.mark_used(m["cast_id"], p.id)
        self.write_concept_files(p)

    def write_concept_files(self, p):
        c = p.load()["concept"]
        (p.dir / "lyrics.txt").write_text(c["lyrics"], encoding="utf-8")
        members = {m["name"]: {"look": m["look"], "signature_color": m["signature_color"], "noun": m["noun"],
                               "category": m.get("category") or "human",
                               "video_desc": m["video_desc"], "reference_image": f"shots/refs/{m['name']}.png",
                               **({"cast_id": m["cast_id"]} if m.get("cast_id") else {})}
                   for m in c["members"]}
        (p.dir / "shots/members.json").write_text(json.dumps(
            {"song": c["title"], "members": members}, indent=1, ensure_ascii=False), encoding="utf-8")
        p.log(f"concept: {c['title']} | {c['style']} | members {', '.join(members)}")

    def stage_music(self, p):
        st = p.load()
        src = st["music"].get("source", "yue2")
        cur = st["music"].get("current") or {}
        if (src != "yue2" and cur.get("source") == src and not st["music"].get("force")
                and (p.dir / "audio/song.wav").exists()):
            p.log(f"music: keeping the {src} song you already have (use regenerate for a new one)")
            return
        p.update(lambda s: s["music"].pop("force", None))
        if src == "library":
            return self.import_song(p)
        if src == "suno":
            return self.music_suno(p)
        if src == "upload":
            p.update(lambda s: s["music"].__setitem__("needs", {"reason": "upload"}))
            raise NeedsUser("upload an audio file (mp3 / wav / flac ...)")
        self.comfy(p, "stop")   # YuE2 needs the whole GPU
        seed = st["music"]["seed"]
        # YuE2 wants a filename-safe id that starts/ends with an alphanumeric (titles are often CJK)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", st["concept"]["title"]).strip("_")[:20].strip("_") or "song"
        t0 = time.time() - 2
        rc = self.sh(p, [SCRIPTS / "gen_music.py", "--root", ".", "--id", slug, "--style", st["concept"]["style"],
                         "--lyrics-file", "lyrics.txt", "--seed", seed], check=False)
        # gen_music exits 1 both on failure and on truncation; only a song.wav written by THIS run counts
        # (otherwise an old song from a previous concept would silently be reused)
        song = p.dir / "audio/song.wav"
        if not song.exists() or song.stat().st_mtime < t0:
            raise RuntimeError("YuE2 produced no new audio (see the log above)")
        if rc == 1:
            p.log("WARNING: YuE2 truncated the song; consider a new seed or shorter lyrics")
        self._song_info(p, {"source": "yue2", "seed": seed, "truncated": rc == 1})

    # -------- Suno / uploaded song
    @staticmethod
    def _tagged(lines, tag):
        for line in reversed(lines):
            if line.startswith(tag + " "):
                return json.loads(line[len(tag) + 1:])
        return None

    def _suno_needs(self, p, lines):
        needs = self._tagged(lines, "SUNO_NEEDS") or {"reason": "unknown"}
        p.update(lambda s: s["music"].__setitem__("needs", needs))
        msg = {"not_signed_in": "sign in to Suno first",
               "requires_credit": "downloading this song uses 1 Suno download credit - approve it, "
                                  "or download it on suno.com and upload the file",
               }.get(needs["reason"], f"Suno download not possible ({needs['reason']}): download the song on "
                                      "suno.com yourself and upload the file")
        raise NeedsUser(msg)

    def music_suno(self, p):
        c = p.load()["concept"]
        lines = []
        rc = self.sh(p, [SCRIPTS / "suno_music.py", "--root", ".", "generate", "--style", c["style"],
                         "--lyrics-file", "lyrics.txt", "--title", c["title"]], check=False, capture=lines)
        run = self._tagged(lines, "SUNO_RUN")
        if run:
            p.update(lambda s: s["music"].__setitem__("suno", dict(run, chosen=None)))
        if rc == 3:
            self._suno_needs(p, lines)
        if rc != 0:
            raise RuntimeError("Suno generation failed (see the log above)")
        ok = [c for c in run["clips"] if c["status"] == "complete"] if run else []
        self._song_info(p, {"source": "suno", "clip_id": ok[0]["id"] if ok else None})

    def _song_info(self, p, info):
        info["t"] = time.time()

        def f(s):
            s["music"]["runs"].append(info)
            s["music"]["current"] = info
            s["music"]["needs"] = None
            if info.get("clip_id") and s["music"].get("suno"):
                s["music"]["suno"]["chosen"] = info["clip_id"]
        p.update(f)

    def _new_song(self, p, info):
        """A song arrived outside the music stage (Suno download, upload): everything after it starts over."""
        self._song_info(p, info)
        self._after_new_song(p)

    def _after_new_song(self, p):
        self._reset_from(p, "analysis")
        st = p.load()
        if all(st["stages"][s]["status"] == "done" for s in STAGES[:STAGES.index("music")]):
            self._complete(p, "music")
        else:   # concept not approved yet: the music stage will keep this song when it runs
            p.set_stage("music", "pending")

    def task_suno_download(self, p, clip_id, confirm=False):
        lines = []
        args = [SCRIPTS / "suno_music.py", "--root", ".", "download", clip_id] + (["--confirm"] if confirm else [])
        rc = self.sh(p, args, check=False, capture=lines)
        if rc == 3:
            try:
                self._suno_needs(p, lines)
            except NeedsUser as e:
                p.set_stage("music", "waiting", str(e))
                p.log(f"music: waiting for you - {e}")
            return
        if rc != 0:
            raise RuntimeError("Suno download failed (see the log above)")
        p.update(lambda s: s["music"].__setitem__("source", "suno"))
        self._new_song(p, {"source": "suno", "clip_id": clip_id})

    def task_import_audio(self, p, path):
        self.sh(p, [SCRIPTS / "suno_music.py", "--root", ".", "import", path])
        p.update(lambda s: s["music"].__setitem__("source", "upload"))
        self._new_song(p, {"source": "upload", "file": path})

    def stage_analysis(self, p):
        llm_local.release(p.log)   # Demucs (--stems, singer_id) needs the GPU too
        self.sh(p, [SCRIPTS / "analyze_audio.py", "audio/song.wav", "--stems"])
        b = p.jload("analysis/beats.json")
        if b.get("source") == "audio":   # no score: vocal bars come from the Demucs stem, which exists only now
            self.sh(p, [SCRIPTS / "analyze_audio.py", "audio/song.wav"])
            b = p.jload("analysis/beats.json")
        self.align_lyrics(p, b)
        b = p.jload("analysis/beats.json")
        p.log(f"analysis: {len(b['bars'])} bars, {len(b['sections'])} sections, {b['tempo_bpm']:.1f} BPM, "
              f"{b['duration']:.1f}s")
        for w in b.get("warnings", []):
            p.log(f"  analysis warning: {w}")

    def align_lyrics(self, p, beats):
        """Whisper the vocal stem and match it to the lyrics sheet (lyrics_align.py): captions and shot lyrics
        then follow what is actually sung. If the sung lines sit a whole number of bars away from the score grid
        (YuE2 rendered a different length than its score), store the shift and analyse again. Best effort."""
        song = self.library_song(p)
        stem = p.dir / "stems/htdemucs_6s/song/vocals.wav"
        timing = p.dir / "analysis/lyrics_timing.json"
        sheet = p.dir / "lyrics.txt"   # uploaded/Suno songs: no score, so no lyrics on the sections
        if (song and song.get("instrumental")) or not stem.exists() \
                or not (any(s.get("lyrics") for s in beats["sections"])
                        or (sheet.exists() and sheet.read_text(encoding="utf-8").strip())):
            timing.unlink(missing_ok=True)
            return
        try:
            self.sh(p, [SCRIPTS / "lyrics_align.py", "--write-fix"])
            if p.jload("analysis/lyrics_timing.json").get("bar_shift"):
                self.sh(p, [SCRIPTS / "analyze_audio.py", "audio/song.wav"])
                self.sh(p, [SCRIPTS / "lyrics_align.py"])
        except Cancelled:
            raise
        except Exception as e:
            timing.unlink(missing_ok=True)   # never leave timing from an older song behind
            p.log(f"analysis: lyric alignment skipped ({e}); captions will spread lines evenly")

    def stage_refs(self, p):
        info = self.members_info(p)
        new = []
        for name, m in info.items():
            src = m.get("cast_id") and cast.ref_path(m["cast_id"])
            if src and src.exists():   # cast library member: keep the confirmed face, generate nothing
                for old in (p.dir / "shots/refs").glob(f"{name}_cand*.png"):
                    old.unlink()
                shutil.copyfile(src, p.dir / f"shots/refs/{name}_cand0.png")
                for v in cast.VIEW_NAMES:   # side / back views for side-profile and from-behind shots
                    vs, dest = cast.view_path(m["cast_id"], v), p.dir / f"shots/refs/{name}_{v}.png"
                    if vs.exists():
                        shutil.copyfile(vs, dest)
                    else:
                        dest.unlink(missing_ok=True)
                self.pick_ref(p, name, 0, "from the cast library")
            else:
                new.append(name)
        if new:
            self.ensure_comfy(p)
            for name in new:
                self.sh(p, [SCRIPTS / "gen_refs.py", "--n", "4", "--only", name])
            self.auto_pick_refs(p, new)

    def auto_pick_refs(self, p, names=None):
        info = self.members_info(p)
        for name, m in info.items():
            if names is not None and name not in names:
                continue
            cands = sorted((p.dir / "shots/refs").glob(f"{name}_cand*.png"))
            best, reason = 0, "first candidate"
            try:
                r = brain.pick_reference(m["look"], cands)
                best, reason = max(0, min(r["best"], len(cands) - 1)), r["reason"]
            except Exception as e:
                p.log(f"refs: {brain.who('pick')} pick failed ({e}); using candidate 0")
            self.pick_ref(p, name, best, reason)

    def pick_ref(self, p, name, k, reason="chosen by you"):
        shutil.copyfile(p.dir / f"shots/refs/{name}_cand{k}.png", p.dir / f"shots/refs/{name}.png")
        p.update(lambda s: s["refs"].__setitem__(name, {"cand": k, "reason": reason}))
        p.log(f"refs: {name} -> candidate {k} ({reason})")

    def stage_design(self, p):
        if self.is_vj(p):
            return self.vj_design(p)
        if self.is_montage(p):
            return self.montage_design(p)
        st = p.load()
        c = st["concept"]
        beats = p.jload("analysis/beats.json")
        info = self.members_info(p)
        lights = {l["key"]: l["description"] for l in c["lights"]}
        rng, locs = self.bar_range(p, beats), self.locations(p)
        if rng:
            bi = {b["index"]: b for b in beats["bars"]}
            p.log(f"design: making bars {rng[0]}-{rng[1]} only ({bi[rng[0]]['start']:.1f}-{bi[rng[1]]['end']:.1f}s)")
        harm = design.load_harmony(p.dir) if self.ensure_harmony(p) else None
        self.ensure_imagery(p)
        img = design.load_imagery(p.dir, beats)
        text = design.bars_text(beats, rng, p.dir)
        song = self.library_song(p)
        ctx = self.design_context(p)
        pace = ctx["pacing"]
        if pace:
            p.log(f"design: long takes of {pace['lo']}-{pace['hi']} bars ({pace['lo_s']:.0f}-{pace['hi_s']:.0f} s)")
        feedback, rows, soft_retried, before_redo = None, None, False, None
        for attempt in range(3):
            p.log(f"asking {brain.who('design')} for the shot design (attempt {attempt + 1})...")
            t0 = time.time()
            raw = brain.design(text, info, lights, feedback, ctx)
            rows, errors = design.validate(raw, beats, list(info), rng, list(locs) if len(locs) > 1 else None)
            # the brief asks for 1-2 bar shots; a retry once came back as 15 shots of up to 14 bars (26 s, far
            # past what LTX renders). Only here, not in validate: the board editor may merge shots on purpose.
            # Long takes: rows over pace["hi"] bars (~16 s) are fixed in code (design.fit_lengths), not by asking
            # again - told to split one row, the local model cut the whole song into 1-3 bar shots.
            # Beat pacing: rows over MAX_MODEL_BARS are fixed the same way (a whole redesign for one 5-6 bar row
            # failed twice in a row and lost a good design)
            hi = pace["hi"] if pace else design.MAX_MODEL_BARS
            if not errors and any(r["last_bar"] - r["first_bar"] + 1 > hi for r in rows):
                rows, notes = design.fit_lengths(rows, hi)
                for note in notes:
                    p.log(f"design: shot longer than {hi} bars: {note}")
                rows, errors = design.validate(rows, beats, list(info), rng, list(locs) if len(locs) > 1 else None)
            p.log(f"design: {len(raw)} rows in {time.time() - t0:.0f}s")
            if not errors:
                # soft check (generic / repeated actions, stage props unused): one redesign, then accept
                soft = design.variety(rows, list(info), c.get("stage_plate") or "", c.get("subjects") or [])
                cov, misses = design.imagery_coverage(rows, img)
                if cov < 0.7:   # the lyric pictures (IMAGE / MOTIF bars) mostly not shown
                    soft.append(f"only {cov:.0%} of the lyric-picture bars show their picture: " + "; ".join(misses[:8]))
                elif img:
                    p.log(f"design: lyric pictures shown on {cov:.0%} of their bars")
                soft += design.motif_check(rows, img, harm, beats)   # motif inserts vs. the rhyme / singers
                if pace:   # long takes cut into beat-length shots again (local models fall back to 1-2 bars)
                    short = [r["first_bar"] for r in rows if r["last_bar"] - r["first_bar"] + 1 < pace["lo"]]
                    if len(short) > max(1, len(rows) // 3):
                        soft.append(f"{len(short)} of {len(rows)} rows are shorter than {pace['lo']} bars (rows "
                                    f"starting at bars {', '.join(map(str, short[:12]))}): this is a long-take video, "
                                    f"merge them into scene beats of {pace['lo']}-{pace['hi']} bars")
                if before_redo and not pace and self.redo_worse(rows, before_redo[0]):
                    # the redo once came back as 153 one-bar rows, each action copied over 3-4 bars (twice the
                    # shots, worse repeats): keep the first design
                    p.log(f"design: the redo is worse ({len(rows)} rows, mostly 1 bar) - keeping the first design "
                          f"({len(before_redo[0])} rows)")
                    rows, soft = before_redo
                if not soft or soft_retried or attempt == 2:
                    for s in soft:
                        p.log(f"design (accepted anyway): {s}")
                    break
                soft_retried, before_redo = True, (rows, soft)
                feedback = "\n".join(soft) + ("" if pace else
                    "\nKeep the cuts and shot lengths of your design (1-2 bars, up to 4 in calm parts): change "
                    "what the shots show, don't split shots into 1-bar copies.")
                p.log(f"design needs another pass, asking again: {feedback}")
                continue
            if before_redo:   # the redo broke a rule the first design kept: keep the first design
                p.log(f"design: the redo has errors ({'; '.join(errors[:3])}) - keeping the first design")
                rows = before_redo[0]
                for s_ in before_redo[1]:
                    p.log(f"design (accepted anyway): {s_}")
                break
            feedback = "\n".join(errors[:30])
            p.log(f"design problems: {feedback}")
        else:
            raise RuntimeError(f"{brain.who('design')} could not produce a valid design in 3 tries: "
                               + "; ".join(errors[:3]) + (f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""))
        if harm:   # cuts on chord changes, a cut at every rhyme (the model is told; local models drift)
            notes = design.harmonic_cuts(rows, beats, harm, pace["lo"] if pace else 1, pace["hi"] if pace else 4)
            for note in notes:
                p.log(f"design (harmony): {note}")
            if notes:
                rows, _ = design.validate(rows, beats, list(info), rng, list(locs) if len(locs) > 1 else None)
        if song and song.get("instrumental"):   # no vocals: never drive a mouth (audio-only "vocal" bars can be noise)
            for r in rows:
                r["lipsync"] = None
        elif pace:
            for note in design.long_take_fixes(rows, beats, info):
                p.log(f"design: {note}")
        for note in design.rhyme(rows, harm, beats):   # returns of a progression are filmed like its first time
            p.log(f"design (harmony): {note}")
        for note in design.fix_cuts(rows, bool(pace)):   # neighbouring shots must differ visibly (else they meet as a jump cut)
            p.log(f"design: {note}")
        design.state_chain(rows)   # where each shot has to pick its members up (used by the frame QC)
        (p.dir / "shots/design_rows.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        design.write_design(p.dir / "shots/shot_design.py", rows, locs, lights, info, self.scene_mode(p))
        p.update(lambda s: s.__setitem__("overrides", {}))
        self.build(p)
        self.make_plates(p)

    def make_plates(self, p):
        """One empty-set plate per location (stage mode: shots/plates/stage.png). gen_frames.py --plates skips
        existing plates, so a plate whose description (or aspect ratio) changed is set aside first (kept)."""
        want = {k: f"{d} [{self.opts(p)['aspect']}]" for k, d in self.locations(p).items()}
        for key, made in want.items():
            plate, made_from = p.dir / f"shots/plates/{key}.png", p.dir / f"shots/plates/{key}.prompt.txt"
            used = made_from.read_text(encoding="utf-8") if made_from.exists() else None
            if used is not None and not used.endswith("]"):   # written before the aspect ratio was recorded
                used += " [16:9]"
            if plate.exists() and used != made:
                plate.rename(plate.with_name(f"{key}_old_{time.strftime('%Y%m%d_%H%M%S')}.png"))
                p.log(f"design: plate '{key}' changed -> generating a new one (old one kept)")
        self.ensure_comfy(p)
        self.sh(p, [SCRIPTS / "gen_frames.py", "--plates"] + self.size_args(p, "frame"), env=self.style_env(p))
        for key, made in want.items():
            (p.dir / f"shots/plates/{key}.prompt.txt").write_text(made, encoding="utf-8")

    # -------- character montage (MV type "montage", webagent/montage.py)
    def is_montage(self, p):
        return self.opts(p)["vmode"] == "montage"

    def montage_concept(self, p):
        """Like the VJ concept: a library song as it is; the look is the montage's (or the chosen style preset's)
        frame style. No members: the characters are written in the design stage."""
        st, song = p.load(), self.library_song(p)
        if song:
            c = {"title": song.get("title") or st["title"], "style": song.get("style") or "",
                 "lyrics": song.get("lyrics") or ""}
        else:
            p.log(f"asking {brain.who('concept')} for title, style and lyrics (character montage)...")
            c = brain.concept(st["brief"], None, [], "visualizer", None)
        style = next((x for x in mv_styles() if x["id"] == self.opts(p).get("style")), None)
        c.update(members=[], stage_plate="", lights=[], locations=[], subjects=[], montage=True,
                 frame_style=(style or {}).get("frame_style") or montage.FRAME_STYLE,
                 video_style=(style or {}).get("video_style") or montage.VIDEO_STYLE)
        p.update(lambda s: s.__setitem__("concept", c))
        p.log(f"concept: character montage of '{c['title']}'; the characters are cast in the design step")

    def montage_design(self, p):
        """The characters (kept if the page already has them, else written by the model, cast library ones
        first) -> shots/shots.json (one shot per character) + shots/montage.json (the cut)."""
        st = p.load()
        chars = montage.clean_chars((st.get("montage") or {}).get("characters"))
        if not chars:
            o = self.opts(p)
            n = int(o.get("montage_n") or montage.DEFAULT_N)
            for cid in st.get("cast") or []:
                c = cast.get(cid)
                if c and cast.ref_path(cid).exists():
                    chars.append({"name": c.get("name") or cid, "prompt": c.get("look") or c.get("name") or "",
                                  "motion": "hair and light drift gently, a slow breath, the eyes look into the lens",
                                  "cast": cid})
            want = max(0, n - len(chars))
            if want:
                c = st["concept"] or {}
                p.log(f"asking {brain.who('concept')} for {want} montage characters...")
                try:
                    new = brain.montage_cast(st.get("brief") or "", {"title": c.get("title"), "style": c.get("style")},
                                             want, [x["prompt"] for x in chars], c.get("frame_style") or "")
                except Exception as e:
                    p.log(f"  the model could not write the characters ({str(e)[:200]}); using the default cast")
                    new = []
                chars += (new or montage.DEFAULT_CAST)[:want]
            chars = montage.clean_chars(chars)
        self.montage_write(p, chars)

    def montage_timeline(self, p, shots=None):
        """shots/montage.json from the bar grid and the page's per-section cut settings (st["montage"]["cut"];
        a pin names a character by its content key, mapped here to its current shot id)."""
        beats = p.jload("analysis/beats.json")
        shots = shots or self.shots(p)
        ids = [s["id"] for s in shots]
        by_key = {s.get("key"): s["id"] for s in shots if s.get("key")}
        cut = {}
        for k, v in ((p.load().get("montage") or {}).get("cut") or {}).items():
            v = dict(v)
            if v.get("pin"):
                v["pin"] = by_key.get(v["pin"])
            cut[k] = v
        ta = self.time_args(p)
        cut = montage.timeline(beats, self.bar_range(p, beats), ids,
                               float(ta[1]) if ta else 0.0, float(ta[3]) if ta else beats["duration"], cut)
        p.jsave("shots/montage.json", cut)
        return cut

    def montage_write(self, p, chars):
        """Write the characters as shots. An unchanged character (same picture prompt / accent / cast member) keeps
        its first frame, clip, QC and prompt fixes even if its position (id) changed; old indexes are backed up."""
        old = {s.get("key"): s["id"] for s in self.shots(p) if s.get("key")}
        shots = [montage.shot_for(i, c) for i, c in enumerate(chars)]
        for s, c in zip(shots, chars):
            if c.get("cast"):
                shutil.copyfile(cast.ref_path(c["cast"]), p.dir / s["frame"]["refs"][0])
        cut = self.montage_timeline(p, shots)
        first = {}
        for e in cut:
            first.setdefault(e["id"], e["start"])
        for s in shots:   # the clip is made with the music of the character's first appearance (instrumental)
            s["start"] = first.get(s["id"], 0.0)
            s["end"] = round(s["start"] + s["seconds"], 3)
        moved = {s["id"]: old.get(s["key"]) for s in shots}
        ts = time.strftime("%Y%m%d_%H%M%S")
        for rel in ("shots/frames/index.json", "clips/index.json"):
            idx = p.jload(rel, {})
            new = {sid: idx[o] for sid, o in moved.items() if o and o in idx}
            if idx and new != idx:
                p.jsave(rel.replace("index.json", f"index_old_{ts}.json"), idx)
            if idx or new:
                p.jsave(rel, new)

        def f(st):
            st["montage"] = {**(st.get("montage") or {}), "characters": chars}   # keeps the cut settings
            for kind in ("frames", "clips"):
                st["qc"][kind] = {sid: st["qc"][kind][o] for sid, o in moved.items() if o and o in st["qc"][kind]}
            st["overrides"] = {sid: st["overrides"][o] for sid, o in moved.items() if o and o in st["overrides"]}
        p.update(f)
        p.jsave("shots/shots.json", shots)
        self.apply_overrides(p)
        kept = sum(1 for o in moved.values() if o)
        p.log(f"montage: {len(shots)} characters ({kept} kept from before), {len(cut)} cuts")

    def task_montage_save(self, p, characters):
        """The page's edited character list: rewrite the shots and send frames / videos / cut back to pending."""
        chars = montage.clean_chars(characters)
        if not chars:
            raise RuntimeError("the montage needs at least one character")
        self.montage_write(p, chars)
        idx_f, idx_c = p.jload("shots/frames/index.json", {}), p.jload("clips/index.json", {})
        ids = [s["id"] for s in self.shots(p)]

        def f(st):
            if any(i not in idx_f for i in ids):
                st["stages"]["frames"] = {"status": "pending", "msg": ""}
            if any(i not in idx_c for i in ids):
                st["stages"]["videos"] = {"status": "pending", "msg": ""}
            st["stages"]["assemble"] = {"status": "pending", "msg": ""}
        p.update(f)

    def task_montage_recut(self, p, reframe=False):
        """After the page changed the song range (and maybe the aspect ratio): a new cut over the new bars. The
        characters keep their pictures and clips, unless the aspect ratio changed (then they are made again; the
        old indexes are kept as index_old_<time>.json)."""
        chars = montage.clean_chars((p.load().get("montage") or {}).get("characters"))
        if not chars:
            return self._rerun_from(p, "design")
        if reframe:
            ts = time.strftime("%Y%m%d_%H%M%S")
            for rel in ("shots/frames/index.json", "clips/index.json"):
                f0 = p.dir / rel
                if f0.exists():
                    f0.rename(f0.with_name(f"index_old_{ts}.json"))
            p.update(lambda st: st.__setitem__("qc", {"frames": {}, "clips": {}}))
        self.montage_write(p, chars)

        def f(st):
            for s in (("frames", "videos", "assemble") if reframe else ("assemble",)):
                st["stages"][s] = {"status": "pending", "msg": ""}
        p.update(f)

    # -------- VJ mode (Blender)
    def is_vj(self, p):
        return self.opts(p)["vmode"] == "vj"

    def vj_concept(self, p):
        """VJ: no members, stage or lights. A library song is used as it is (no model call); a song made in the
        project still needs title / style / lyrics, written like a visualizer concept."""
        st, song = p.load(), self.library_song(p)
        if song:
            c = {"title": song.get("title") or st["title"], "style": song.get("style") or "",
                 "lyrics": song.get("lyrics") or ""}
            p.log(f"concept: VJ mode, song '{c['title']}' as it is; the visuals are planned after the analysis")
        else:
            p.log(f"asking {brain.who('concept')} for title, style and lyrics (VJ mode)...")
            c = brain.concept(st["brief"], None, [], "visualizer", None)
        c.update(members=[], frame_style="", video_style="", stage_plate="", lights=[], vj=True)
        p.update(lambda s: s.__setitem__("concept", c))

    def vj_design(self, p, feedback=None):
        """Audio curves for Blender + the model's plan over the bar grid -> shots/vj_plan.json + shots/vj.json."""
        beats = p.jload("analysis/beats.json")
        self.ensure_harmony(p)   # tension / chord curves for Blender (vj_curves.harmony_curves)
        self.sh(p, [SCRIPTS / "vj_curves.py"])
        rng = self.bar_range(p, beats)
        ctx = self.vj_context(p)
        hero = self.vj_hero(p)
        if self.vj_kind(p) == vj.PORTRAIT and not feedback:   # glowing lead pictures: no model plan needed
            leads = vj.clean_leads(p.jload("shots/vj_plan.json") or {}) or self.vj_new_leads(p)
            plan = vj.portrait_plan(beats, rng, leads=leads,
                                    palette=sum(map(ord, p.dir.name)) % len(vj.PORTRAIT_PALETTES))
            return self.vj_write(p, plan, beats)
        if self.vj_kind(p) == vj.LIGHTSHOW and not feedback:   # one room, lit by the music: no model plan needed
            old = (p.jload("shots/vj_plan.json") or {}).get("backdrop") or {}
            prompt = old.get("prompt") or self.vj_backdrop_prompt(p)
            own = {k: v for k, v in (old.get("variants") or {}).items() if k in vj.OWN_KEYS}
            # places: the scenes the plan has; the first time, as many as picked at creation (opts vjscenes)
            n = 1 + len(own) if old.get("prompt") else int(self.opts(p).get("vjscenes") or 1)
            plan = vj.lightshow_plan(beats, rng, prompt, palette=sum(map(ord, p.dir.name)) % len(vj.SHOW_PALETTES),
                                     scenes=n)
            if (was := p.jload("shots/vj_plan.json") or {}).get("rows"):   # redesigned: the lighting stays as it was set
                plan.pop("lighting")
                if was.get("lighting"):
                    plan["lighting"] = was["lighting"]
            if own:   # keep the scenes made so far under their own keys (one may have been removed in between)
                ren = dict(zip(vj.OWN_KEYS, own))
                plan["backdrop"]["variants"] = {k: dict(v) for k, v in own.items()}
                for r in plan["rows"]:
                    r["room"] = ren.get(r["room"], r["room"])
                    if r.get("rooms"):
                        r["rooms"] = [ren.get(k, k) for k in r["rooms"]]
            if old.get("prompt") == prompt:   # same room: keep its picture and the variants' descriptions
                if old.get("dir"):
                    plan["backdrop"]["dir"] = old["dir"]
                if old.get("props"):
                    plan["backdrop"]["props"] = old["props"]
                for k, v in (plan["backdrop"].get("variants") or {}).items():
                    v.update({"prompt": x} if (x := ((old.get("variants") or {}).get(k) or {}).get("prompt")) else {})
            return self.vj_write(p, plan, beats)
        try:
            if hero:   # the lead model is the subject of every row
                m = models.get(hero)
                p.log(f"asking {brain.who('design')} for the VJ plan around the lead model '{m['name']}'...")
                rig = m.get("rig") or {}
                can = [a for a in vj.HERO_ACTS if (a != "mouth" or rig.get("mouth")) and (a != "eyes" or rig.get("eyes"))]
                plan = brain.vj_hero_design(vj.bars_text(beats, rng), ctx, m.get("desc") or m["name"], vj.HERO_ENVS,
                                            vj.HERO_MOTIONS, vj.CAMERAS, feedback, vj.HERO_ACTS, can)
                plan["rows"] = [dict(r, template=vj.HERO) for r in plan.get("rows") or []]
            else:
                p.log(f"asking {brain.who('design')} for the VJ plan...")
                if feedback and self.vj_kind(p) == vj.PORTRAIT:
                    feedback += (" This VJ is a pulse portrait of one lead: keep the template 'portrait' for every "
                                 "row; change palettes / intensity / speed / camera as asked.")
                if feedback and self.vj_kind(p) == vj.LIGHTSHOW:
                    feedback += (" This VJ is a light show in one room: keep the template 'lightshow' for every row "
                                 "unless the user asks for other visuals; change palettes / intensity as asked.")
                tpls = dict(vj.TEMPLATES, portrait=vj.PORTRAIT_DESC) if self.vj_kind(p) == vj.PORTRAIT else vj.TEMPLATES
                plan = brain.vj_design(vj.bars_text(beats, rng), ctx, tpls, vj.CAMERAS, feedback)
        except Exception as e:
            if feedback:
                raise
            p.log(f"design: VJ plan from the model failed ({e}); using the default plan from section energy")
            plan = vj.default_plan(beats, rng, hero)
        if hero:
            plan["hero"] = hero
        old = p.jload("shots/vj_plan.json") or {}   # a rewrite keeps the light show's room and kind
        for k in ("backdrop", "kind", "portraits", "lighting"):
            if old.get(k) and not plan.get(k):
                plan[k] = old[k]
        rooms = vj.bar_rooms(beats)   # light show rows from the model: each part in its own room
        was = {b: r for r in old.get("rows") or [] if r.get("template") == vj.LIGHTSHOW
               for b in range(r["first_bar"], r["last_bar"] + 1)}
        for r in plan.get("rows") or []:
            if isinstance(r, dict) and r.get("template") == vj.LIGHTSHOW and "room" not in r:
                o = was.get(r.get("first_bar"))   # the model does not write rooms: keep what these bars had
                r.update({k: o[k] for k in ("room", "rooms", "room_every", "prop_on", "light", "sky") if k in o} if o
                         else {"room": rooms.get(r.get("first_bar"), "")})
        self.vj_write(p, plan, beats)

    def vj_kind(self, p):
        """'lightshow' (one pseudo-3D room lit by the music), 'portrait' (the pulse portrait) or None (templates /
        custom scenes / lead model)."""
        plan = p.jload("shots/vj_plan.json") or {}
        return plan.get("kind") or self.opts(p).get("vjkind")

    def vj_new_leads(self, p):
        """The pulse portrait's leads when the VJ is planned the first time: one per cast member picked at creation
        (opts vjcasts; older projects vjcast), filled up to opts vjleads with leads drawn from the visual idea."""
        o = self.opts(p)
        casts = [c for c in (o.get("vjcasts") or ([o["vjcast"]] if o.get("vjcast") else []))][:vj.MAX_LEADS]
        n = max(len(casts), min(vj.MAX_LEADS, int(o.get("vjleads") or 1)))
        leads = []
        for i in range(n):
            x = self.vj_portrait_spec(p, cast_id=casts[i] if i < len(casts) else None,
                                      others=[y["prompt"] for y in leads])
            leads.append(dict(x, key=vj.LEAD_KEYS[i]))
        return leads

    def vj_portrait_spec(self, p, idea=None, cast_id=None, seed=7, others=()):
        """{prompt, cast, seed} of one pulse-portrait lead: the model writes the picture prompt from the user's idea
        (the project brief by default) and the cast member's look, if one is chosen; others = the other leads'
        prompts (a new lead differs from them in the same visual style)."""
        brief = idea if idea is not None else (p.load().get("brief") or "").strip()
        c = cast.get(cast_id) if cast_id else None
        if c and not cast.ref_path(cast_id).exists():
            c = None
        who = f"{c.get('name')}: {c.get('look')}" if c else None
        prompt = ""
        try:
            p.log(f"asking {brain.who('concept')} for a pulse portrait lead...")
            prompt = brain.vj_portrait_prompt(brief, self.vj_context(p), who, list(others)).strip()
        except Exception as e:
            p.log(f"  the lead prompt failed ({str(e)[:200]})")
        if not prompt:
            prompt = (f"{who}, drawn as glowing neon holographic line art, vivid blue violet pink gradient" if who
                      else (f"{brief}, " if brief else "") + vj.DEFAULT_PORTRAIT)[:800]
        p.log(f"  lead: {prompt}")
        out = {"prompt": prompt[:800], "seed": seed}
        if c:
            out["cast"] = cast_id
        return out

    def vj_portrait(self, p, plan):
        """Every pulse-portrait lead's picture + depth mesh (scripts/vj_portrait.py), shots/vj_portraits/<key>/,
        reused per prompt / cast member / seed / aspect. A failed lead drops out of its parts (a part left without
        leads falls back to particles)."""
        leads = plan.get("portraits") or []
        if not leads or not any(r["template"] == vj.PORTRAIT for r in plan["rows"]):
            return
        aspect = self.opts(p)["aspect"]
        w, h = {"9:16": (928, 1664), "1:1": (1328, 1328)}.get(aspect, (1664, 928))
        todo = []
        for pt in leads:
            if pt.get("cast") and not cast.ref_path(pt["cast"]).exists():
                p.log(f"pulse portrait: cast member {pt['cast']} has no portrait any more; drawing from the prompt")
                pt.pop("cast")
            pt["dir"] = vj.portrait_dir(pt["prompt"], aspect, pt.get("cast"), pt.get("seed", 7))
            if not vj.portrait_ready(p.dir / pt["dir"]):
                pt.pop("facing", None)   # a new picture: judged again
                todo.append(pt)
        if todo:
            self.vj_portrait_draw(p, todo, w, h)
        self.vj_portrait_facing(p, leads)

    def vj_portrait_facing(self, p, leads):
        """Which way each lead's picture looks (the model looks once; kept in the picture's meta.json): the
        render mirrors leads so two face each other."""
        for pt in leads:
            if not pt.get("dir"):
                continue
            mp = p.dir / pt["dir"] / "meta.json"
            meta = p.jload(f"{pt['dir']}/meta.json") or {}
            if "facing" not in meta:
                try:
                    meta["facing"] = brain.portrait_facing(p.dir / pt["dir"] / "image.png")
                    p.log(f"  lead {pt.get('key', '?').upper()} faces {meta['facing']}")
                except Exception as e:
                    p.log(f"  lead {pt.get('key', '?').upper()}: could not tell which way it faces ({str(e)[:120]})")
                    continue
                mp.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
            if meta.get("facing") in ("left", "right", "front"):
                pt["facing"] = meta["facing"]

    def vj_portrait_draw(self, p, todo, w, h):
        p.log(f"pulse portrait: drawing {len(todo)} lead(s) and their depth (about 2 minutes each)...")
        self.ensure_comfy(p)
        try:
            for pt in todo:
                cmd = [SCRIPTS / "vj_portrait.py", "--prompt", pt["prompt"], "--dir", pt["dir"], "--width", w,
                       "--height", h, "--seed", pt.get("seed", 7)]
                if pt.get("cast"):
                    cmd += ["--ref", str(cast.ref_path(pt["cast"]))]
                try:
                    self.sh(p, cmd)
                except (Cancelled, NeedsUser):
                    raise
                except Exception as e:
                    p.log(f"pulse portrait: lead {pt['key']} failed ({str(e)[:200]}); it is left out of its parts")
                    pt.pop("dir", None)
        finally:
            self.comfy(p, "stop")

    def task_vj_portrait(self, p, key=None, prompt=None, idea=None, cast_id=None, reseed=False, remove=False):
        """Change one pulse-portrait lead (key), or add one (no key): the prompt as written, the model's from the
        user's words (and / or a cast member), or the same prompt with another seed. remove: take it out."""
        plan = p.jload("shots/vj_plan.json")
        if not plan:
            raise NeedsUser("no VJ plan yet")
        leads = vj.clean_leads(plan)
        old = next((x for x in leads if x["key"] == key), None) if key else None
        if key and not old:
            raise NeedsUser(f"no lead {key}")
        if remove:
            if len(leads) < 2:
                raise NeedsUser("the last lead cannot be removed")
            leads.remove(old)
            p.log(f"pulse portrait: lead {key} removed")
        else:
            if not old and len(leads) >= vj.MAX_LEADS:
                raise NeedsUser(f"at most {vj.MAX_LEADS} leads")
            old = old or {}
            cid = old.get("cast") if cast_id is None else (cast_id or None)
            seed = old.get("seed", 7) + 1 if reseed else old.get("seed", 7)
            others = [x["prompt"] for x in leads if x is not old]
            if idea:                     # the model writes it from the user's words
                pt = self.vj_portrait_spec(p, idea, cid, seed, others)
            elif prompt:                 # as written
                pt = {"prompt": prompt.strip()[:800], "seed": seed}
            elif not old or cid != old.get("cast"):   # a new lead / another cast member: from the project's idea
                pt = self.vj_portrait_spec(p, None, cid, seed, others)
            else:                        # the same prompt again (another seed)
                pt = {"prompt": old["prompt"], "seed": seed}
            if cid:
                pt["cast"] = cid
            else:
                pt.pop("cast", None)
            if old:
                pt["key"] = key
                leads[leads.index(old)] = pt
            else:
                pt["key"] = next(k for k in vj.LEAD_KEYS if k not in {x["key"] for x in leads})
                leads.append(pt)
                p.log(f"pulse portrait: lead {pt['key']} added; it joins the loud parts")
                for r in plan.get("rows") or []:
                    if r.get("template") == vj.PORTRAIT and r.get("intensity", 0) >= 0.8:
                        r["leads"] = list(dict.fromkeys((r.get("leads") or [leads[0]["key"]]) + [pt["key"]]))
                        r.setdefault("switch", 2)
        plan["portraits"] = leads
        plan.pop("portrait", None)
        if not any(r.get("template") == vj.PORTRAIT for r in plan.get("rows") or []):
            for r in plan.get("rows") or []:
                r["template"] = vj.PORTRAIT
        plan["kind"] = vj.PORTRAIT
        self.vj_write(p, plan)
        self._vj_invalidate(p)

    def vj_backdrop_prompt(self, p, idea=None, others=()):
        """The picture prompt of a light show place; others = the show's other places (this one must differ)."""
        brief = idea or (p.load().get("brief") or "").strip()
        try:
            p.log(f"asking {brain.who('concept')} for the light show's room...")
            prompt = brain.vj_backdrop_prompt(brief, self.vj_context(p), others).strip()
            if prompt:
                p.log(f"  room: {prompt}")
                return prompt
        except Exception as e:
            p.log(f"  the room prompt failed ({str(e)[:200]}); using a preset")
        return vj.preset_scene(others)

    def vj_backdrop(self, p, plan):
        """The light show's rooms: the base room (t2i picture + MoGe depth mesh) and, for each kind of part the rows
        use (row "room": verse / chorus / ...), the same room in other materials (image-to-image from the base
        picture, its own mesh), plus the scenes of their own (variants "own": other places, each drawn from its own
        description; kept even while no part uses them). Folders shots/vj_backdrops/<key>/, reused per description and aspect."""
        bd = plan.get("backdrop")
        rows = [r for r in plan["rows"] if r["template"] == vj.LIGHTSHOW]
        if not bd or not rows:
            return
        aspect = self.opts(p)["aspect"]
        w, h = {"9:16": (928, 1664), "1:1": (1328, 1328)}.get(aspect, (1664, 928))
        d = vj.backdrop_dir(bd["prompt"], aspect)
        bd["dir"] = d
        have = bd.get("variants") or {}
        own = [k for k in vj.OWN_KEYS if k in have]
        used = own + list(dict.fromkeys(k for r in rows for k in vj.row_rooms(r)
                                        if k and k not in vj.OWN_KEYS))[:vj.MAX_ROOMS]
        vs = {k: have.get(k) or {} for k in used}
        if vs:
            bd["variants"] = vs
        else:
            bd.pop("variants", None)
        for k in own:
            if not vs[k].get("prompt"):
                vs[k]["prompt"] = self.vj_backdrop_prompt(
                    p, others=[bd["prompt"]] + [vs[x]["prompt"] for x in own if vs[x].get("prompt")])[:800]
        missing = [k for k in used if not vs[k].get("prompt")]
        if missing:   # the descriptions first: a local model needs the GPU, ComfyUI comes after
            got = {}
            try:
                p.log(f"asking {brain.who('concept')} how the room changes for: {', '.join(missing)}...")
                got = brain.vj_room_variants(bd["prompt"], missing, self.vj_context(p))
            except Exception as e:
                p.log(f"  the model failed ({str(e)[:200]}); using preset materials")
            for k in missing:
                vs[k]["prompt"] = (got.get(k) or vj.default_variant(k, bd["prompt"]))[:800]
                p.log(f"  {k}: {vs[k]['prompt']}")
        ready = lambda k, x: vj.backdrop_ready(x) and all(vj.prop_ready(x, pr["text"]) for pr in vj.room_props(plan, k))
        todo = [(None, d)] if not ready(None, p.dir / d) else []
        for k in used:
            vs[k]["dir"] = vj.backdrop_dir(vs[k]["prompt"], aspect) if k in own else vj.variant_dir(d, vs[k]["prompt"])
            if not ready(k, p.dir / vs[k]["dir"]):
                todo.append((k, vs[k]["dir"]))
        if not todo:
            return
        p.log(f"light show: {len(todo)} room(s) to draw / bring up to date (about 1 minute each)...")
        self.ensure_comfy(p)
        try:
            for k, vd in todo:
                what = "the base room" if k is None else f"scene {k[1:]}" if k in own else f"the room for the {k}"
                p.log(f"light show: {what}" + (" (bringing it up to date, same picture)"
                                                if (p.dir / vd / "image.png").exists() else ""))
                cmd = [SCRIPTS / "vj_backdrop.py", "--prompt", bd["prompt"] if k is None else vs[k]["prompt"],
                       "--dir", vd, "--width", w, "--height", h]
                if k is not None and k not in own:
                    if "dir" not in bd:
                        vs[k].pop("dir", None)
                        continue
                    cmd += ["--base", str(p.dir / d / "image.png")]
                for pr in vj.room_props(plan, k):   # the moving object: cut out (SAM3), the room behind it filled in
                    cmd += ["--prop", pr["text"]]
                    p.log(f"light show: '{pr['text']}' moves ({pr['motion']}) - cutting it out of {what}")
                try:
                    self.sh(p, cmd)
                except (Cancelled, NeedsUser):
                    raise
                except Exception as e:
                    if k is None:
                        p.log(f"light show: the room failed ({str(e)[:200]}); those parts fall back to lasers")
                        bd.pop("dir", None)
                    else:
                        p.log(f"light show: the {k} room failed ({str(e)[:200]}); that part stays in the base room")
                        vs[k].pop("dir", None)
        finally:
            self.comfy(p, "stop")

    def task_vj_backdrop(self, p, prompt=None, idea=None, room=None, add=False, remove=False):
        """A new room for the light show (the user's prompt, or the model's from the user's words); with room, only
        that part's variant of the room (or that scene) changes. add: one more scene, another place (without a
        prompt or idea the model invents it); remove: drop the scene `room`."""
        plan = p.jload("shots/vj_plan.json")
        if not plan:
            raise NeedsUser("no VJ plan yet")
        bd = plan.get("backdrop") or {}
        if add or remove or room in vj.OWN_KEYS:
            if not bd.get("prompt"):
                raise NeedsUser("no light show room yet")
            vs = bd.setdefault("variants", {})
            if remove:
                vs.pop(room, None)
                vj.drop_scene(plan["rows"], room)
                p.log(f"light show: scene {room[1:]} removed (its picture stays in the project folder)")
            else:
                if add:
                    room = next((k for k in vj.OWN_KEYS if k not in vs), None)
                    if not room:
                        raise NeedsUser(f"at most {len(vj.OWN_KEYS) + 1} scenes")
                if idea or not prompt:
                    others = [bd["prompt"]] + [v["prompt"] for k, v in vs.items()
                                               if k in vj.OWN_KEYS and k != room and v.get("prompt")]
                    prompt = self.vj_backdrop_prompt(p, idea, others)
                vs[room] = {"prompt": prompt.strip()[:800], "own": True}
                if add:
                    vj.join_scene(plan["rows"], room)
            plan["backdrop"] = bd
        elif room:
            if not bd.get("prompt"):
                raise NeedsUser("no light show room yet")
            if idea:
                try:
                    p.log(f"asking {brain.who('concept')} for the {room} room: {idea[:100]}")
                    got = brain.vj_room_variants(bd["prompt"], [room], self.vj_context(p), idea).get(room)
                    if not got:
                        p.log("  the model gave no description for this part; using the prompt in the box")
                    prompt = got or prompt
                except Exception as e:
                    if not prompt:
                        raise
                    p.log(f"  the model failed ({str(e)[:200]}); using the prompt as written")
            if not prompt:
                raise NeedsUser("write how the room looks in this part")
            bd.setdefault("variants", {})[room] = {"prompt": prompt.strip()[:800]}
            p.log(f"  {room}: {prompt}")
            plan["backdrop"] = bd
        else:
            if idea:
                try:
                    p.log(f"asking {brain.who('concept')} for the room: {idea[:100]}")
                    prompt = brain.vj_backdrop_prompt(idea, self.vj_context(p)).strip() or prompt
                    p.log(f"  room: {prompt}")
                except Exception as e:
                    if not prompt:
                        raise
                    p.log(f"  the model failed ({str(e)[:200]}); using the prompt as written")
            # a new base room: the variants described the old one, so they are written again for the new one; the
            # scenes of their own stay
            own = {k: v for k, v in (bd.get("variants") or {}).items() if k in vj.OWN_KEYS}
            plan["backdrop"] = {"prompt": prompt, **({"variants": own} if own else {}),
                                **({"props": bd["props"]} if bd.get("props") else {})}
        self.vj_write(p, plan)
        self._vj_invalidate(p)

    def task_vj_props(self, p, props=None):
        """The moving object of the light show's rooms (e.g. the bell swings): cut it out of every room, then the
        render shows it moving."""
        plan = p.jload("shots/vj_plan.json")
        if not plan or not (plan.get("backdrop") or {}).get("prompt"):
            raise NeedsUser("no light show room yet")
        plan["backdrop"]["props"] = vj.clean_props(props)
        if not plan["backdrop"]["props"]:
            plan["backdrop"].pop("props")
            p.log("light show: nothing in the room moves now")
        self.vj_write(p, plan)
        self._vj_invalidate(p)

    def vj_hero(self, p):
        """The lead model: the one in the saved plan (changed on the plan page), else the one picked at creation."""
        plan = p.jload("shots/vj_plan.json") or {}
        h = plan["hero"] if "hero" in plan else self.opts(p).get("hero")
        return vj.clean_hero(h)

    def vj_context(self, p):
        st, song = p.load(), self.library_song(p)
        return {"title": (st["concept"] or {}).get("title"), "style": (st["concept"] or {}).get("style"),
                "brief": st.get("brief"), "instrumental": bool(song and song.get("instrumental"))}

    def vj_write(self, p, plan, beats=None, redo=None, feedback=None):
        beats = beats or p.jload("analysis/beats.json")
        plan, notes = vj.normalize(plan, beats, self.bar_range(p, beats))
        for n in notes:
            p.log(f"  vj plan: {n}")
        self.vj_scenes(p, plan, beats, redo, feedback)
        self.vj_backdrop(p, plan)
        self.vj_portrait(p, plan)
        (p.dir / "shots").mkdir(exist_ok=True)
        (p.dir / "shots/vj_plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
        (p.dir / "shots/vj.json").write_text(json.dumps(vj.spec(plan, beats), indent=1), encoding="utf-8")
        p.log(f"vj plan: {len(plan['rows'])} parts" + (f" around the lead model {plan['hero']}" if plan.get("hero")
                                                       else "") + " - " + ", ".join(
            f"{r['first_bar']}-{r['last_bar']} {r.get('env') if r['template'] == vj.HERO else r['template']}"
            for r in plan["rows"]))
        for r in plan["rows"]:
            if r["template"] == vj.CUSTOM:
                p.log(f"  custom {r['first_bar']}-{r['last_bar']}: {r.get('custom_idea', '')[:100]}")
        if plan.get("idea"):
            p.log(f"  idea: {plan['idea']}")

    # custom scenes: the model composes layers for a row's custom_idea; image layers get a t2i picture; test
    # stills are rendered and the model looks at them once (and may correct the scene)
    def vj_scenes(self, p, plan, beats, redo=None, feedback=None):
        rows = [r for r in plan["rows"] if r["template"] == vj.CUSTOM]
        if not rows:
            return
        cache = p.jload("shots/vj_scenes.json") or {}   # custom_idea -> {scene, stills}
        vocab, ctx = vj.scene_vocab(), self.vj_context(p)
        for r in rows:
            r["custom_idea"] = r.get("custom_idea") or (r.get("scene") or {}).get("desc") or "abstract glowing shapes"
            if r.get("scene") and r["custom_idea"] not in cache:   # saved from the page: keep it
                cache[r["custom_idea"]] = {"scene": r["scene"], "stills": r.get("stills") or []}
        new = []
        for idea in dict.fromkeys(r["custom_idea"] for r in rows):
            if idea in cache and idea != redo:
                continue
            pal = next(r["palette"] for r in rows if r["custom_idea"] == idea)
            cur = (cache.get(idea) or {}).get("scene") if idea == redo else None
            try:
                p.log(f"vj scene: {brain.who('design')} builds '{idea[:90]}'...")
                sc = vj.clean_scene(brain.vj_scene(idea, ctx, pal, vocab, feedback if idea == redo else None, cur))
            except Exception as e:
                p.log(f"vj scene: failed ({str(e)[:200]})")
                continue
            cache[idea] = {"scene": sc, "stills": []}
            new.append(idea)
            p.log(f"  scene: {sc['desc']} [{', '.join(L['element'] for L in sc['layers'])}]")
        new += [i for i in dict.fromkeys(r["custom_idea"] for r in rows)   # kept scenes without test frames
                if i in cache and i not in new and not cache[i].get("stills")]
        if new:
            self.vj_images(p, [cache[i]["scene"] for i in new])
            self.vj_stills(p, plan, beats, cache, new)
            fixed = []
            for idea in new:
                c = cache[idea]
                stills = [p.dir / f for f in c["stills"] if (p.dir / f).exists()]
                img = next((p.dir / L["image"] for L in c["scene"]["layers"] if L.get("image")), None)
                if not stills:
                    continue
                try:
                    p.log(f"vj scene check: {brain.who('qc')} looks at the test frames of '{idea[:60]}'...")
                    r = brain.vj_scene_check(idea, c["scene"], stills, vocab, img)
                except Exception as e:
                    p.log(f"vj scene check: failed ({str(e)[:200]}); keeping the scene")
                    continue
                if r.get("ok"):
                    p.log("  looks right")
                    continue
                p.log(f"  problems: {r.get('problems')} -> corrected scene")
                try:
                    c["scene"] = vj.clean_scene(r["scene"])
                    fixed.append(idea)
                except (ValueError, KeyError, TypeError):
                    p.log("  the corrected scene was unusable; keeping the first one")
            if fixed:
                self.vj_images(p, [cache[i]["scene"] for i in fixed])
                self.vj_stills(p, plan, beats, cache, fixed)
        p.jsave("shots/vj_scenes.json", cache)
        for r in rows:
            c = cache.get(r["custom_idea"])
            if c:
                r["scene"], r["stills"] = c["scene"], c["stills"]
            else:
                p.log(f"  bars {r['first_bar']}-{r['last_bar']}: no scene for the custom idea, using particles")
                r["template"] = "particles"

    def vj_images(self, p, scenes):
        """Pictures for image layers (t2i, one per prompt and aspect, reused when they exist)."""
        aspect = self.opts(p)["aspect"]
        w, h = {"9:16": (768, 1344), "1:1": (1024, 1024)}.get(aspect, (1344, 768))
        todo, anims = [], []
        for sc in scenes:
            for L in sc["layers"]:
                if L["element"] != "image":
                    continue
                rel = f"shots/vj_images/{hashlib.sha1((L['image_prompt'] + aspect).encode()).hexdigest()[:12]}.png"
                if (p.dir / rel).exists():
                    L["image"] = rel
                else:
                    L.pop("image", None)
                    todo.append((L, rel))
                anims.append(L)
        anims = [L for L in anims if L.get("style") == "animate" and L.get("motion_prompt")]
        if not todo and all(self._vj_anim_ready(p, L, aspect) for L in anims):
            return
        self.ensure_comfy(p)
        for L, rel in todo:
            try:
                self.sh(p, [SCRIPTS / "vj_image.py", "--prompt", L["image_prompt"], "--out", rel,
                            "--width", w, "--height", h])
                L["image"] = rel
            except (Cancelled, NeedsUser):
                raise
            except Exception as e:
                p.log(f"vj image: failed ({str(e)[:200]}); the layer falls back to points")
        vw, vh = {"9:16": (720, 1280), "1:1": (960, 960)}.get(aspect, (1280, 720))
        for L in anims:   # the picture brought to life: LTX clips of it, looped in Blender
            if not L.get("image") or self._vj_anim_ready(p, L, aspect):
                continue
            done = []
            for seed, rel in zip(vj.ANIM_SEEDS, self._vj_anim_dirs(L, aspect)):
                if not (p.dir / rel / "meta.json").exists():
                    try:
                        self.sh(p, [SCRIPTS / "vj_animate.py", "--image", L["image"], "--prompt", L["motion_prompt"],
                                    "--out", rel, "--seed", seed, "--width", vw, "--height", vh])
                    except (Cancelled, NeedsUser):
                        raise
                    except Exception as e:
                        p.log(f"vj animate: failed ({str(e)[:200]})")
                        continue
                done.append(rel)
            if done:
                L["videos"] = done
            else:
                L.pop("videos", None)
                p.log("vj animate: no clip; the picture is shown still")
        self.comfy(p, "stop")

    @staticmethod
    def _vj_anim_dirs(L, aspect):
        key = hashlib.sha1(f"{L.get('image')}|{L.get('motion_prompt')}|{aspect}".encode()).hexdigest()[:12]
        return [f"shots/vj_videos/{key}_{k}" for k in range(len(vj.ANIM_SEEDS))]

    def _vj_anim_ready(self, p, L, aspect):
        dirs = [d for d in self._vj_anim_dirs(L, aspect) if (p.dir / d / "meta.json").exists()]
        if len(dirs) == len(vj.ANIM_SEEDS):
            L["videos"] = dirs
            return True
        return False

    def vj_stills(self, p, plan, beats, cache, ideas):
        """3 test frames per scene, at the first row that uses it: assembled, on the strongest kick, near the end."""
        bars = {b["index"]: b for b in beats["bars"]}
        cv = p.jload("analysis/vj_curves.json")
        fps, kick, secs = cv["fps"], cv["kick"], []
        for idea in ideas:
            r = next(x for x in plan["rows"] if x.get("custom_idea") == idea)
            a, b = bars[r["first_bar"]]["start"], bars[r["last_bar"]]["end"]
            f0, f1 = int((a + 2) * fps), int(b * fps)
            tk = (f0 + max(range(f1 - f0), key=lambda i: kick[f0 + i])) / fps if f1 - f0 > 12 else (a + b) / 2
            times = sorted({round(min(b - 0.05, a + 2.0), 3), round(tk, 3), round(a + 0.85 * (b - a), 3)})
            sc = cache[idea]["scene"]
            sid = hashlib.sha1(json.dumps([sc, r["palette"], r["camera"]]).encode()).hexdigest()[:10]
            secs.append({"start": a, "end": b, "id": sid, "template": vj.CUSTOM,
                         "scene": vj.scene_for_render(sc, r["camera"]), "stills": times,
                         **{k: r[k] for k in ("palette", "intensity", "speed", "camera")}})
            cache[idea]["stills"] = [f"shots/vj_stills/{sid}_{k}.jpg" for k in range(len(times))]
        p.jsave("shots/vj_test.json", {"seed": 7, "background": plan.get("background"), "sections": secs})
        self.comfy(p, "stop")   # the GPU for Blender
        w, h = vj.VJ_SIZES[self.opts(p)["aspect"]]
        try:
            self.sh(p, [SCRIPTS / "vj_render.py", "--spec", "shots/vj_test.json", "--stills", "shots/vj_stills",
                        "--width", w, "--height", h])
        except (Cancelled, NeedsUser):
            raise
        except Exception as e:
            p.log(f"vj stills: failed ({str(e)[:200]})")
        for idea in ideas:
            cache[idea]["stills"] = [f for f in cache[idea]["stills"] if (p.dir / f).exists()]

    def task_vj_scene(self, p, idea, message=None):
        """Rebuild one custom scene (optionally changed as the user asks), with new test stills."""
        plan = p.jload("shots/vj_plan.json")
        if not plan:
            raise NeedsUser("no VJ plan yet")
        self.vj_write(p, plan, redo=idea, feedback=message)
        self._vj_invalidate(p)

    def vj_render(self, p, preview):
        """Blender render of shots/vj.json: a low-res preview with the song, or the full-size picture."""
        plan = p.jload("shots/vj_plan.json") or {}
        bd = plan.get("backdrop") or {}
        dirs = [x.get("dir") for x in [bd, *(bd.get("variants") or {}).values()] if x.get("dir")]
        if not preview and any((p.dir / x / "image.png").exists() and not vj.backdrop_ready(p.dir / x) for x in dirs):
            # older rooms: same pictures, sharper texture and mesh (same folders); a failure changes the spec
            self.vj_backdrop(p, plan)
            beats = p.jload("analysis/beats.json")
            (p.dir / "shots/vj_plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
            (p.dir / "shots/vj.json").write_text(json.dumps(vj.spec(plan, beats), indent=1), encoding="utf-8")
        w, h = vj.VJ_SIZES[self.opts(p)["aspect"]]
        sp = p.jload("shots/vj.json") or {}
        if not preview and vj.relit(plan) and sp.get("sections"):
            if vj.relit_ok(sp):
                sp["lighting"] = vj.relit(plan)
                out = f"clips/vj/vj_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
                self.vj_lightmix(p, "shots/vj.json", sp, out, (w, h), self.time_args(p))
                p.update(lambda s: s.setdefault("vj", {}).__setitem__("render", out))
                return
            p.log("light show: some parts are not light show scenes (or a scene has no picture): rendering with "
                  "Blender instead of the painted lights")
        self.comfy(p, "stop")   # free the GPU (and the local LLM) for Blender
        out = f"clips/vj/{'preview' if preview else 'vj'}_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        self.sh(p, [SCRIPTS / "vj_render.py", "--out", out, "--width", w, "--height", h]
                + (["--preview"] if preview else []) + self.time_args(p))
        key = "preview" if preview else "render"
        p.update(lambda s: s.setdefault("vj", {}).__setitem__(key, out))

    def vj_lightmix(self, p, spec_file, spec, out, size, extra=()):
        """The light show from painted light pictures: paint the missing ones (ComfyUI), then blend them to the beat
        (CPU only). Both keep what is done, so a stopped job goes on from there."""
        if any((s.get("props") or []) for s in spec["sections"]):
            p.log("light show: objects do not move with painted lights (only with the Blender lighting)")
        missing, total = vj.light_pictures(spec, p.dir)
        if missing:
            p.log(f"light show: painting {missing} of {total} light pictures (about "
                  f"{max(1, round(missing * vj.LIGHT_PAINT_S / 60))} min)...")
            self.need_ram(p, RAM_FRAMES_GB, "light pictures")
            self.ensure_comfy(p)
            try:
                self.sh(p, [SCRIPTS / "vj_relight.py", "--spec", spec_file])
            finally:
                if not self.stopping():
                    self.comfy(p, "stop")
        self.need_ram(p, 6, "the light mix")
        jobs = max(1, min(4, int((self.free_ram_gb() - 3) / 2)))   # about 2 GB per process at full size
        self.sh(p, [SCRIPTS / "vj_lightmix.py", "--spec", spec_file, "--out", out, "--size", f"{size[0]}x{size[1]}",
                    "--jobs", jobs, *extra])
        if not (p.dir / out).exists():
            raise RuntimeError("the light mix wrote no video")

    def task_vj_light_try(self, p, bar, lighting, row_light=None):
        """A few seconds of the light show with the song, small, with settings that may not be saved yet."""
        plan, beats = p.jload("shots/vj_plan.json"), p.jload("analysis/beats.json")
        row = next(r for r in plan["rows"] if r["first_bar"] <= bar <= r["last_bar"])
        row.pop("light", None)
        if row_light:
            row["light"] = row_light
        plan["lighting"] = lighting
        sp = vj.spec(plan, beats)
        bars = {b["index"]: b for b in beats["bars"]}
        a = bars[bar]["start"]
        b = min(bars[row["last_bar"]]["end"], a + 8)
        sp["sections"] = [s for s in sp["sections"] if s["start"] < b and s["end"] > a]
        if not vj.relit_ok(sp):
            raise NeedsUser("this part has no scene picture yet: save the plan first")
        # the first section also covers what is before it, so the frame numbers stay those of the song
        w, h = vj.VJ_SIZES[self.opts(p)["aspect"]]
        (p.dir / "shots/vj_try.json").write_text(json.dumps(sp, indent=1), encoding="utf-8")
        out = f"clips/vj/try/try_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        self.vj_lightmix(p, "shots/vj_try.json", sp, out, (w // 2, h // 2),
                         ["--start", f"{a:.3f}", "--end", f"{b:.3f}", "--audio", "audio/song.wav"])
        p.update(lambda s: s.setdefault("vj", {}).__setitem__("light_try", {"file": out, "bar": bar}))
        p.log(f"light show sample: {out}")

    def vj_assemble(self, p):
        src = (p.load().get("vj") or {}).get("render")
        if not src or not (p.dir / src).exists():
            raise NeedsUser("the Blender render is missing: run the render step first")
        w, h = vj.VJ_SIZES[self.opts(p)["aspect"]]
        out = f"output/mv_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        self.sh(p, [SCRIPTS / "assemble.py", "--video", src, "--audio", "audio/song.wav", "--out", out,
                    "--width", w, "--height", h] + self.time_args(p) + self.post_args(p))
        p.update(lambda s: s.__setitem__("final", out))
        p.log(f"final cut: {out}")

    def task_vj_revise(self, p, message):
        """'Change the plan' in words: the model rewrites the whole plan; the user then previews it."""
        cur = p.jload("shots/vj_plan.json") or {}
        cur = dict(cur, rows=[{k: v for k, v in r.items() if k not in ("scene", "stills")}
                              for r in cur.get("rows") or []])
        self.vj_design(p, f"{message}\n\nCurrent plan:\n{json.dumps(cur, ensure_ascii=False)}")
        self._vj_invalidate(p)

    def task_vj_save(self, p, plan):
        old = p.jload("shots/vj_plan.json") or {}
        for k in ("kind", "backdrop", "portraits", "portrait", "lighting"):   # the page's plan may leave these out: keep the scene / leads
            if k in old and k not in plan:
                plan[k] = old[k]
        self.vj_write(p, plan)
        self._vj_invalidate(p)

    def _vj_invalidate(self, p):
        """A changed plan makes the preview / render / cut out of date (the files are kept)."""
        def f(s):
            for k in ("frames", "videos", "assemble"):
                if s["stages"][k]["status"] in ("done", "waiting"):
                    s["stages"][k].update(status="pending", msg="")
        p.update(f)

    # -------- creation options
    def opts(self, p):
        return {**DEFAULT_OPTS, **(p.load().get("opts") or {})}

    def scene_mode(self, p):
        """What the pictures are: stage / story / visualizer (a lyric video is a stage video with captions)."""
        v = self.opts(p)["vmode"]
        return "stage" if v == "lyric" else v

    def post(self, p):
        cfg = json.loads(json.dumps(DEFAULT_POST))
        for k, v in (p.load().get("post") or {}).items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
        return cfg

    def post_args(self, p, log=True):
        """Prepare the finishing inputs (fx hits, captions, per-shot edits) and return assemble.py arguments."""
        post, o, args = self.post(p), self.opts(p), []
        edits = {sid: {k: v for k, v in e.items() if k in SHOT_EDIT_KEYS}
                 for sid, e in p.load()["overrides"].items() if any(k in e for k in SHOT_EDIT_KEYS)}
        (p.dir / "shots/edits.json").write_text(json.dumps(edits, indent=1), encoding="utf-8")
        args += ["--edits", "shots/edits.json"]
        fx = post["fx"]
        if (fx.get("pulse") or 0) > 0 or (fx.get("punch") or 0) > 0:
            self.sh(p, [SCRIPTS / "beat_fx.py", "--pulse", fx.get("pulse") or 0, "--punch", fx.get("punch") or 0,
                        "--where", fx.get("where") or "all"])
            args += ["--fx", "analysis/fx.json"]
        up = self.upscale_size(p)
        if up and self.upscale_mode(p) == "1080":   # 2k: the clips are AI-upscaled and the cut is made at 2K
            args += ["--upscale", up]
        if post.get("grade") and post["grade"] != "none":
            args += ["--grade", post["grade"]]
        hc, hm = HARMONY.get(post.get("harmony"), 0), HARMONY.get(post.get("harmony_motion"), 0)
        if hc > 0 or hm > 0:
            args += self.harmony_args(p, hc, hm, log)
        if post.get("mirror") in MIRRORS[1:]:
            args += ["--mirror", self.mirror_spec(p, post["mirror"])]
        if post.get("split") in SPLITS[1:] and (post["split"] != "pick" or post.get("split_secs")):
            args += ["--split", self.split_spec(p, post["split"], post.get("split_secs"), post.get("split_times", 0),
                                                post.get("split_n"))]
        sl = self.slant_spec(p, post.get("slant") if post.get("slant") in SLANTS else "off", edits)
        if sl:
            args += ["--slant", sl]
        ttl = post.get("title") or {}
        if ttl.get("on"):   # poster overlay: wide-spaced title on top, up to 3 small lines (scripts/title_card.py)
            w, h = self.out_size(p, up)
            text = (ttl.get("text") or "").strip() or ((p.load().get("concept") or {}).get("title") or "")
            ta = self.time_args(p)
            dur = float(ta[3]) - float(ta[1]) if ta else p.jload("analysis/beats.json")["duration"]
            cmd = [SCRIPTS / "title_card.py", "--title", text, "--width", w, "--height", h, "--dur", round(dur, 3),
                   "--when", ttl.get("when") or "always", "--out", "output/title.ass"]
            for ln in (ttl.get("lines") or [])[:3]:
                if ln.strip():
                    cmd += ["--line", ln.strip()]
            if post["captions"].get("on"):
                cmd.append("--top-lines")
            self.sh(p, cmd)
            args += ["--overlay", "output/title.ass"]
        if post["captions"].get("on"):
            if (p.dir / "lyrics.txt").exists() and (p.dir / "lyrics.txt").read_text(encoding="utf-8").strip():
                w, h = self.out_size(p, up)
                self.sh(p, [SCRIPTS / "captions.py", "--style", post["captions"].get("style", "classic"),
                            "--width", w, "--height", h, "--out", "output/captions.ass"] + self.time_args(p))
                args += ["--captions", "output/captions.ass"]
            elif log:
                p.log("captions: the song has no lyrics, skipped")
        return args

    @staticmethod
    def redo_worse(rows, first):
        """A beat-paced redesign that fell apart: far more rows than the first try, or nearly all 1-bar rows."""
        ones = sum(r["first_bar"] == r["last_bar"] for r in rows) / max(1, len(rows))
        return len(rows) > 1.4 * len(first) or (ones > 0.85 and len(rows) > len(first))

    def ensure_imagery(self, p):
        """analysis/imagery.json: the lyric lines whose words become pictures (brain.lyric_images), made once per
        lyrics text (sha). Lines the model changed are dropped, a word not in its line is cleared. Never fails."""
        song = self.library_song(p)
        f, lyr_f = p.dir / "analysis/imagery.json", p.dir / "lyrics.txt"
        lyrics = lyr_f.read_text(encoding="utf-8") if lyr_f.exists() else ""
        if (song and song.get("instrumental")) or not lyrics.strip():
            f.unlink(missing_ok=True)
            return False
        sha = hashlib.sha256(lyrics.encode("utf-8")).hexdigest()[:16]
        if f.exists() and p.jload("analysis/imagery.json").get("lyrics_sha") == sha:
            return True
        c = p.load().get("concept") or {}
        try:
            r = brain.lyric_images(lyrics, c.get("title"), c.get("style"), p.load().get("brief") or "")
        except Exception as e:
            p.log(f"lyric pictures skipped: {e}")
            return False
        have = design.norm_line(lyrics)
        def ok(it):
            if not it or not design.norm_line(it.get("line")) or design.norm_line(it["line"]) not in have:
                return None
            if design.norm_line(it.get("word")) not in design.norm_line(it["line"]):
                it["word"] = ""
            return {k: (it.get(k) or "").strip() for k in ("line", "word", "image")}
        motif = ok(r.get("motif"))
        imgs = [x for x in (ok(it) for it in r.get("images") or []) if x
                and not (motif and design.norm_line(x["line"]) == design.norm_line(motif["line"]))][:8]
        doc = {"lyrics_sha": sha, "images": imgs, "motif": motif}
        f.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
        p.log(f"lyric pictures: {len(imgs)} lines" + (f", motif '{doc['motif']['image']}'" if doc["motif"] else "")
              + " (" + "; ".join(f"{x['word'] or x['line'][:20]} -> {x['image']}" for x in imgs[:4]) + ")")
        return True

    def ensure_harmony(self, p):
        """analysis/harmony.json (chords from the score, else estimated from the Demucs stems, ~20 s), made again
        when the beat grid or the script is newer. False when it can't be made (logged; never fails a stage)."""
        out, beats = p.dir / "analysis/harmony.json", p.dir / "analysis/beats.json"
        if not beats.exists():
            return False
        src = SCRIPTS / "harmony.py"
        if not out.exists() or out.stat().st_mtime < max(beats.stat().st_mtime, src.stat().st_mtime):
            try:
                self.sh(p, [src])
            except Exception as e:
                p.log(f"harmony analysis skipped: {e}")
                return False
        return True

    def harmony_args(self, p, strength, motion, log=True):
        """assemble.py arguments for the chord colour / camera breath (harmony.json made first if needed)."""
        if not self.ensure_harmony(p):
            return []
        if log:
            doc = p.jload("analysis/harmony.json")
            p.log(f"harmony colour: key {doc.get('key')}, {len(doc.get('events', []))} events ({doc.get('source')})")
        return ["--harmony", "analysis/harmony.json", "--harmony-strength", strength, "--harmony-motion", motion]

    def upscale_mode(self, p):
        """off / 1080 (plain lanczos of the cut) / 2k (RealESRGAN clips, cut at 2K) / 2k_hq (SeedVR2 clips, cut at 2K).
        Old projects store True = 1080."""
        u = self.post(p).get("upscale")
        if self.opts(p)["vmode"] == "vj":   # VJ: Blender renders at full size
            return "off"
        return {True: "1080", False: "off", None: "off"}.get(u, u if u in UPSCALES else "off")

    def upscale_size(self, p):
        m, a = self.upscale_mode(p), self.opts(p)["aspect"]
        return UPSCALE_2K.get(a) if m in ("2k", "2k_hq") else UPSCALE.get(a) if m == "1080" else None

    def upscale_clips(self, p, size, hq=False):
        """AI-upscale every chosen clip the cut uses: RealESRGAN (scripts/upscale_video.py, cached as
        clips/up/<name>_<size>.mp4) or with hq SeedVR2 through ComfyUI (scripts/upscale_seedvr2.py,
        clips/up/<name>_<size>_sv2.mp4). Returns a clips index whose chosen files point at the upscaled copies."""
        shots = p.jload(self.cut_file(p))
        ta = self.time_args(p)
        t0, t1 = (float(ta[1]), float(ta[3])) if ta else (0.0, 1e9)
        used = {x["id"] for x in shots if x["end"] > t0 + 1e-3 and x["start"] < t1 - 1e-3}
        idx = p.jload("clips/index.json") if (p.dir / "clips/index.json").exists() else {}
        (p.dir / "clips/up").mkdir(parents=True, exist_ok=True)
        todo = sorted(sid for sid in used if idx.get(sid, {}).get("chosen"))
        out = json.loads(json.dumps(idx))
        suffix = "_sv2" if hq else ""
        missing = [sid for sid in todo if not (p.dir / f"clips/up/{Path(idx[sid]['chosen']).stem}_{size}{suffix}.mp4").exists()]
        if hq and missing:
            p.log(f"SeedVR2 upscale: {len(missing)} of {len(todo)} clips to do, about {len(missing) * 6.5 / 60:.1f} h "
                  "(finished clips are kept, a stopped run continues where it left off)")
            self.need_ram(p, RAM_SEEDVR2_GB, "SeedVR2 upscaling")
            self.ensure_comfy(p)
        try:
            for k, sid in enumerate(todo):
                src = idx[sid]["chosen"]
                dst = f"clips/up/{Path(src).stem}_{size}{suffix}.mp4"
                if not (p.dir / dst).exists():
                    n = missing.index(sid) + 1
                    p.log(f"{'SeedVR2' if hq else 'AI'} upscale {n}/{len(missing)}: {src} -> {size}")
                    tmp = dst[:-4] + ".part.mp4"
                    if hq:
                        with self.ram_watch(p, "SeedVR2 upscaling"):
                            self.sh(p, [SCRIPTS / "upscale_seedvr2.py", src, tmp, "--size", size])
                    else:
                        self.sh(p, [SCRIPTS / "upscale_video.py", src, tmp, "--size", size, "--half"])
                    (p.dir / tmp).replace(p.dir / dst)
                out[sid]["chosen"] = dst
        finally:
            if hq and missing:
                self.comfy(p, "stop")
        (p.dir / "clips/index_up.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
        return "clips/index_up.json"

    def out_size(self, p, up=None):
        """Size of the finished cut (after the optional upscale)."""
        o = self.opts(p)
        if up:
            return tuple(int(x) for x in up.split("x"))
        return vj.VJ_SIZES[o["aspect"]] if o["vmode"] == "vj" else (ASPECTS[o["aspect"]] or {"out": (1280, 720)})["out"]

    SPLIT_PATTERN = (2, 3, 2, 1)   # grid per bar of each 4-bar phrase: 4 -> 9 -> 4 -> merged back to one

    @staticmethod
    def split_phrases(nbars):
        """How many 1 -> 4 -> 9 -> 4 -> 1 rounds fit in a section of nbars (its last bar stays whole)."""
        return max(0, -(-(nbars - 1) // 4))

    def split_spec(self, p, mode, secs=None, times=0, per=None):
        """analysis/split.json {keys: [[t, k]], dur}: in the chosen sections 4-bar phrases (from the section
        start) split into 2x2 on their first downbeat, 3x3 on the next, 2x2, and merge back on the fourth;
        the last bar of a section is always whole so the next section starts clean. How many rounds per
        section: `times` (0 = every phrase), or per section `per` {index: n} in pick mode; fewer rounds than
        phrases are spread evenly over the section."""
        beats = p.jload("analysis/beats.json")
        loud = lambda sec: (("chorus" in sec["name"].lower().replace("-", "") and "pre" not in sec["name"].lower())
                            or sec.get("mean_energy", 0) >= 0.6)
        keys, cur = [], 1
        for sec in beats["sections"]:
            on = mode == "all" or (sec["index"] in (secs or []) if mode == "pick" else loud(sec))
            bars = [b for b in beats["bars"] if b.get("section_index") == sec["index"] and b["end"] - b["start"] > 0.2]
            total = self.split_phrases(len(bars))
            want = int((per or {}).get(str(sec["index"]), 0) or 0) if mode == "pick" else int(times or 0)
            want = total if want <= 0 else min(want, total)
            chosen = {round(i * total / want + (total / want - 1) / 2) for i in range(want)} if want else set()
            for n, b in enumerate(bars):
                k = self.SPLIT_PATTERN[n % 4] if on and n < len(bars) - 1 and n // 4 in chosen else 1
                if k != cur:
                    keys.append([round(b["start"], 3), k])
                    cur = k
        if cur != 1:
            keys.append([round(beats["duration"], 3), 1])
        dur = min(0.25, 0.5 * 60.0 / max(60.0, beats.get("tempo_bpm") or 120))   # half a beat, at most 0.25 s
        p.jsave("analysis/split.json", {"keys": keys, "dur": round(dur, 3)})
        return "analysis/split.json"

    def slant_spec(self, p, mode, edits=None):
        """analysis/slant.json {cuts, dur, pre}: where the next shot comes in through slanted panels
        (scripts/slant_fx.py). MV: the shot starts in the chosen sections, plus shots whose own transition is
        "slant"; VJ (one rendered picture): bar lines, every 2 bars in loud sections and every 4 elsewhere, counted
        from the section start. None when there are none."""
        beats = p.jload("analysis/beats.json")
        loud = lambda sec: (("chorus" in sec["name"].lower().replace("-", "") and "pre" not in sec["name"].lower())
                            or sec.get("mean_energy", 0) >= 0.6)
        secs = beats["sections"]
        on = lambda t: mode == "all" or (mode == "loud" and any(s["start"] - 0.05 <= t < s["end"] - 0.05 and loud(s)
                                                                for s in secs))
        cuts = []
        if self.opts(p)["vmode"] == "vj":
            for sec in secs:
                if mode == "off" or (mode == "loud" and not loud(sec)):
                    continue
                bars = [b for b in beats["bars"] if b.get("section_index") == sec["index"]]
                step = 2 if loud(sec) else 4
                cuts += [b["start"] for n, b in enumerate(bars) if n % step == 0]
        elif (p.dir / self.cut_file(p)).exists():
            shots = p.jload(self.cut_file(p))
            beat = 60.0 / max(60.0, beats.get("tempo_bpm") or 120)
            gap = min(0.5, max(0.3, beat))
            for n, s in enumerate(shots):
                if s.get("hold") or (n and s["id"] == shots[n - 1]["id"]):
                    continue   # the same character plays on: no panel
                if s["seconds"] < 2 * gap - 0.05 or (n and shots[n - 1]["seconds"] < 2 * gap - 0.05):
                    continue   # beat-fast cuts (montage ramp): plain hard cuts, a panel would not fit
                if n and (("offset" not in s and (edits or {}).get(s["id"], {}).get("trans") == "slant")
                          or on(s["start"])):
                    cuts.append(s["start"])
        cuts = sorted({round(t, 3) for t in cuts if t > 0.3})
        if not cuts:
            return None
        beat = 60.0 / max(60.0, beats.get("tempo_bpm") or 120)
        p.jsave("analysis/slant.json", {"cuts": cuts, "dur": round(min(0.5, max(0.3, beat)), 3), "pre": 0.3})
        return "analysis/slant.json"

    def mirror_spec(self, p, mode):
        """analysis/mirror.json: [start, end, lr|quad] on the song timeline; auto = quad (kaleidoscope) in choruses
        and high-energy sections, lr (mirror) elsewhere."""
        beats = p.jload("analysis/beats.json")
        if mode == "auto":
            def loud(s):
                n = s["name"].lower().replace("-", "")
                return ("chorus" in n and "pre" not in n) or s.get("mean_energy", 0) >= 0.6
            ranges = [[s["start"], s["end"], "quad" if loud(s) else "lr"] for s in beats["sections"]]
            ranges[0][0], ranges[-1][1] = 0.0, max(ranges[-1][1], beats["duration"])
        else:
            ranges = [[0.0, beats["duration"], mode]]
        p.jsave("analysis/mirror.json", {"ranges": ranges})
        return "analysis/mirror.json"

    def size_args(self, p, kind, scale=1.0):
        """--width/--height for frames ("frame"), videos ("video") or the cut ("out"); 16:9 full size = defaults."""
        a = ASPECTS.get(self.opts(p)["aspect"])
        if a is None and scale == 1.0:
            return []
        w, h = (a or {"frame": (1344, 768), "video": (1280, 720), "out": (1280, 720)})[kind]
        return ["--width", int(w * scale) // 2 * 2, "--height", int(h * scale) // 2 * 2]

    def locations(self, p):
        """{key: plate description}: story mode has the concept's locations, the others one stage."""
        c = p.load()["concept"] or {}
        if self.opts(p)["vmode"] == "story" and c.get("locations"):
            return {l["key"]: l["description"] for l in c["locations"]}
        return {"stage": c.get("stage_plate", "")}

    def bar_range(self, p, beats=None):
        """(first_bar, last_bar) of the part of the song this MV covers, or None for the whole song."""
        r = self.opts(p)["range"]
        beats = beats or p.jload("analysis/beats.json")
        bars = beats["bars"]
        if isinstance(r, dict) and "bars" in r:
            lo, hi = bars[0]["index"], bars[-1]["index"]   # bar numbers (the first bars may be shifted away)
            a, b = (max(lo, min(int(x), hi)) for x in r["bars"])
            return (min(a, b), max(a, b))
        if r == "chorus":
            for sec in beats["sections"]:
                name = sec["name"].lower().replace("-", "")
                if "chorus" in name and "pre" not in name:
                    idx = [b["index"] for b in bars if b["section_index"] == sec["index"]]
                    if idx:
                        return (idx[0], idx[-1])
            return None
        if r == "first45":
            last = max((b["index"] for b in bars if b["end"] <= bars[0]["start"] + 45), default=bars[-1]["index"])
            return (bars[0]["index"], last)
        return None

    def range_args(self, p):
        rng = self.bar_range(p)
        return ["--bars", f"{rng[0]}-{rng[1]}"] if rng else []

    def time_args(self, p):
        rng = self.bar_range(p)
        if not rng:
            return []
        bars = {b["index"]: b for b in p.jload("analysis/beats.json")["bars"]}
        return ["--start", f"{bars[rng[0]]['start']:.3f}", "--end", f"{bars[rng[1]]['end']:.3f}"]

    def filler(self, p):
        return f"shots/plates/{next(iter(self.locations(p)))}.png"

    def design_context(self, p):
        st, song = p.load(), self.library_song(p)
        c = st["concept"] or {}
        return {"title": c.get("title"), "style": c.get("style"), "brief": st.get("brief"),
                "stage_plate": c.get("stage_plate"), "instrumental": bool(song and song.get("instrumental")),
                "subjects": c.get("subjects") or [],
                "vmode": self.scene_mode(p), "locations": c.get("locations") or [],
                "pacing": self.long_takes(p),
                # extra bar-grid columns (design.bars_text adds them when the files exist)
                "harmony": bool(design.load_harmony(p.dir)),
                "imagery": (p.dir / "analysis/imagery.json").exists()}

    def long_takes(self, p, beats=None):
        """Long-take pacing for the design prompt: {lo, hi (bars), lo_s, hi_s, bar_s}, or None for beat pacing."""
        if self.opts(p).get("pacing") != "script" or self.is_vj(p) or self.is_montage(p):
            return None
        beats = beats or p.jload("analysis/beats.json")
        rng = self.bar_range(p, beats)
        lens = sorted(b["end"] - b["start"] for b in beats["bars"] if not rng or rng[0] <= b["index"] <= rng[1])
        bar_s = lens[len(lens) // 2] if lens else 2.0
        hi = max(1, int(LONG_MAX_S / bar_s))
        lo = max(1, min(hi, round(LONG_MIN_S / bar_s)))
        return {"lo": lo, "hi": hi, "lo_s": lo * bar_s, "hi_s": hi * bar_s, "bar_s": bar_s}

    # -------- storyboard editor (board): edit rows, keep what is still valid
    def board_apply(self, p, rows, why):
        """Write an edited storyboard. Shots whose content did not change keep their first frame / clip / QC /
        prompt overrides even when their ids shift (ids are positional: s001, s002...); only changed shots have
        to be generated again. Old indexes are copied to index_old_<time>.json."""
        st = p.load()
        c, info = st["concept"], self.members_info(p)
        lights = {l["key"]: l["description"] for l in c["lights"]}
        beats = p.jload("analysis/beats.json")
        locs = self.locations(p)
        rows, errors = design.validate(rows, beats, list(info), self.bar_range(p, beats),
                                       list(locs) if len(locs) > 1 else None)
        if errors:
            raise RuntimeError("storyboard not valid: " + "; ".join(errors[:10]))
        song = self.library_song(p)
        if song and song.get("instrumental"):
            for r in rows:
                r["lipsync"] = None
        design.state_chain(rows)
        old_rows, old_shots = p.jload("shots/design_rows.json", []), self.shots(p)
        old_sid = {tuple(s["bars"]): s["id"] for s in old_shots}
        by_frame = {design.frame_key(r): old_sid.get((r["first_bar"], r["last_bar"])) for r in old_rows}
        by_clip = {design.clip_key(r): old_sid.get((r["first_bar"], r["last_bar"])) for r in old_rows}
        (p.dir / "shots/design_rows.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        design.write_design(p.dir / "shots/shot_design.py", rows, locs, lights, info, self.scene_mode(p))
        self.sh(p, [SCRIPTS / "build_shots.py"] + self.range_args(p))
        new_sid = {tuple(s["bars"]): s["id"] for s in self.shots(p)}
        fidx, cidx = p.jload("shots/frames/index.json", {}), p.jload("clips/index.json", {})
        ts = time.strftime("%Y%m%d_%H%M%S")
        for rel, idx in (("shots/frames/index.json", fidx), ("clips/index.json", cidx)):
            if idx:
                (p.dir / rel).with_name(f"index_old_{ts}.json").write_text(json.dumps(idx, indent=1), encoding="utf-8")
        nf, nc, nov, nqf, nqc = {}, {}, {}, {}, {}
        ov, qc = st["overrides"], st["qc"]
        for r in rows:
            sid, of, oc = new_sid[(r["first_bar"], r["last_bar"])], by_frame.get(design.frame_key(r)), \
                by_clip.get(design.clip_key(r))
            if of and of in fidx:
                nf[sid] = fidx[of]
                if of in qc["frames"]:
                    nqf[sid] = qc["frames"][of]
                if ov.get(of, {}).get("frame"):
                    nov.setdefault(sid, {})["frame"] = ov[of]["frame"]
                if oc and oc in cidx:
                    nc[sid] = cidx[oc]
                    if oc in qc["clips"]:
                        nqc[sid] = qc["clips"][oc]
                    if ov.get(oc, {}).get("motion"):
                        nov.setdefault(sid, {})["motion"] = ov[oc]["motion"]
                    for k in SHOT_EDIT_KEYS:
                        if k in ov.get(oc, {}):
                            nov.setdefault(sid, {})[k] = ov[oc][k]
        for rel, idx in (("shots/frames/index.json", nf), ("clips/index.json", nc)):
            (p.dir / rel).write_text(json.dumps(idx, indent=1, ensure_ascii=False), encoding="utf-8")
        n = len(rows)
        miss_f, miss_c = n - len(nf), n - len(nc)

        def f(s):
            s["overrides"], s["qc"] = nov, {"frames": nqf, "clips": nqc}
            S = s["stages"]
            for stage, miss in (("frames", miss_f), ("videos", miss_c), ("assemble", miss_c or miss_f)):
                if miss and S[stage]["status"] in ("done", "waiting", "error"):
                    S[stage] = {"status": "pending", "msg": ""}
            s.pop("board_proposal", None)
        p.update(f)
        self.apply_overrides(p)
        p.log(f"storyboard {why}: {n} shots; kept {len(nf)} first frames and {len(nc)} clips; "
              f"{miss_f} frames and {miss_c} clips to generate")

    def task_apply_board(self, p, rows):
        self.board_apply(p, rows, "edited")

    def task_board_chat(self, p, message):
        """The chat box of the storyboard editor: the model revises the board, the result is kept as a proposal the
        user compares and applies (or discards)."""
        rows = p.jload("shots/design_rows.json", [])
        c, info, beats = p.load()["concept"], self.members_info(p), p.jload("analysis/beats.json")
        lights = {l["key"]: l["description"] for l in c["lights"]}
        p.log(f"storyboard chat: {message!r} -> asking {brain.who('design')}...")
        t0, fb, notes, fixed, errors = time.time(), None, [], rows, []
        for attempt in range(2):
            req = message + (f"\n\nYour previous revision had problems, fix them:\n{fb}" if fb else "")
            rng, locs = self.bar_range(p, beats), self.locations(p)
            raw = brain.revise_design(rows, req, design.bars_text(beats, rng, p.dir), info, lights, self.design_context(p))
            raw, notes = design.restore_locked(raw, rows)
            fixed, errors = design.validate(raw, beats, list(info), rng, list(locs) if len(locs) > 1 else None)
            if not errors:
                break
            fb = "\n".join(errors[:20])
            p.log(f"storyboard chat: revision not valid ({fb}), asking again")
        changed = design.diff_rows(rows, fixed)
        p.update(lambda s: s.__setitem__("board_proposal", {
            "message": message, "rows": fixed, "errors": errors, "notes": notes, "changed": changed,
            "t": time.time()}))
        p.log(f"storyboard chat: proposal ready in {time.time() - t0:.0f}s, {len(changed)} shots changed"
              + (f", NOT VALID: {'; '.join(errors[:3])}" if errors else ""))

    def task_animatic(self, p):
        """Quick preview before the expensive video step: first-frame stills cut to the music (640x360)."""
        out = f"output/animatic_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        self.sh(p, [SCRIPTS / "assemble.py", "--shots", "shots/shots.json", "--audio", "audio/song.wav",
                    "--out", out, "--stills", "--filler", self.filler(p)] + self.size_args(p, "out", 0.5)
                + self.time_args(p))
        p.update(lambda s: s.__setitem__("animatic", out))
        p.log(f"animatic: {out}")

    def build(self, p):
        self.sh(p, [SCRIPTS / "build_shots.py"] + self.range_args(p))
        self.apply_overrides(p)

    def apply_overrides(self, p):
        ov = p.load()["overrides"]
        if not ov:
            return
        path = p.dir / "shots/shots.json"
        shots = json.loads(path.read_text(encoding="utf-8"))
        for s in shots:
            o = ov.get(s["id"], {})
            if o.get("frame"):
                s["frame"]["prompt"] = o["frame"]
            if o.get("motion"):
                s["video"]["prompt"] = o["motion"]
        path.write_text(json.dumps(shots, indent=1, ensure_ascii=False), encoding="utf-8")

    def shots(self, p):
        return p.jload("shots/shots.json", [])

    def cut_file(self, p):
        """The shot list the cut is made of: the montage plays its characters' clips on its own timeline."""
        return "shots/montage.json" if self.is_montage(p) else "shots/shots.json"

    # -------- frames
    def stage_frames(self, p):
        if self.is_vj(p):   # no low-res preview (2026-12): the plan is reviewed, then the full render runs directly
            p.log("frames: VJ goes straight from the plan to the full render (no low-res preview)")
            return
        self.need_ram(p, RAM_FRAMES_GB, "first frames")
        self.ensure_comfy(p)
        idx = p.jload("shots/frames/index.json", {})
        todo = [s["id"] for s in self.shots(p) if s["id"] not in idx]
        for i in range(0, len(todo), 8):
            with self.ram_watch(p, "first frames"):
                self.sh(p, [SCRIPTS / "gen_frames.py", "--only", ",".join(todo[i:i + 8])] + self.size_args(p, "frame"),
                        env=self.style_env(p))
        self.qc_loop(p, "frames")
        self.end_frames(p)

    def end_wanted(self, p):
        """shot id -> end pose text (names replaced) for the shots that get an end frame. A pose the end-frame check
        replaced (shots/end_overrides.json {sid: {orig, text}}) is used while the storyboard's text is unchanged."""
        mode = self.opts(p).get("endframe", "long")
        if mode == "off" or self.is_montage(p):
            return {}
        rows = {r["first_bar"]: r for r in p.jload("shots/design_rows.json", [])}
        mj = p.jload("shots/members.json", {}) if (p.dir / "shots/members.json").exists() else {}
        info = mj.get("members", {}) if isinstance(mj, dict) else {}
        ov = p.jload("shots/end_overrides.json", {}) if (p.dir / "shots/end_overrides.json").exists() else {}
        out = {}
        for s in self.shots(p):
            r = rows.get(s["bars"][0]) or {}
            if not s["members"] or not r.get("end_state") or (mode == "long" and s["seconds"] < END_MIN_S):
                continue
            text = design._short(r["end_state"], dict(r, members=s["members"]), info)
            o = ov.get(s["id"]) or {}
            out[s["id"]] = o["text"] if o.get("orig") == text and o.get("text") else text
        return out

    def end_capable(self, p):
        """Can this MV's video workflows take an end frame? People shots render with the lipsync role (sung
        or with the instrumental), so that is the one that matters (wf_bindings.end_variant)."""
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import wf_bindings as wb
        try:
            _, b = wb.load_role("lipsync", p.dir)
            return wb.end_variant("lipsync", b, p.dir) is not None
        except Exception:
            return False

    def end_frames(self, p):
        """Make the missing / out-of-date end frames (gen_frames.py --end) and check them: the first-frame QC
        (people, accessories), same_framing (face boxes: the edit model sometimes comes back wider, and the local
        vision model does not notice) and brain.end_pair_check's pose_changed (an end frame equal to the first frame
        makes LTX drift). A pose that did not change gets END_CHANGE added for the retry (kept in
        shots/end_overrides.json). One that still fails is dropped and its shot renders without an end frame."""
        want = self.end_wanted(p)
        if want and not self.end_capable(p):
            p.log(f"end frames: this MV's video workflow has no end-frame version (only the built-in LTX-2.5 "
                  f"has one; older MVs are fixed to LTX-2.3) - {len(want)} long shots render without end frames")
            return
        idx = p.jload("shots/frames/index.json", {})

        def stale():
            idx.update(p.jload("shots/frames/index.json", {}))
            e = lambda sid: (idx.get(sid) or {}).get("end") or {}
            return [sid for sid, text in want.items() if sid in idx and not (
                e(sid).get("chosen") and e(sid).get("from") == idx[sid].get("chosen") and e(sid).get("text") == text
                and (p.dir / e(sid)["chosen"]).exists())
                and e(sid).get("rejected") != {"from": idx[sid].get("chosen"), "text": text}]

        (p.dir / "shots/end_frames.json").write_text(json.dumps(want, indent=1, ensure_ascii=False), encoding="utf-8")
        todo = stale()
        if not todo:
            return
        p.log(f"end frames: {len(todo)} shots ({', '.join(todo)})")
        self.need_ram(p, RAM_FRAMES_GB, "end frames")
        shots = {s["id"]: s for s in self.shots(p)}
        mj = p.jload("shots/members.json", {}) if (p.dir / "shots/members.json").exists() else {}
        info = mj.get("members") or {}
        looks = {n: m.get("look") for n, m in info.items() if isinstance(m, dict)}
        for attempt in (0, 1):
            (p.dir / "shots/end_frames.json").write_text(json.dumps(want, indent=1, ensure_ascii=False),
                                                         encoding="utf-8")
            # framing first (face boxes, no model): the edit model often redraws a bigger pose change as a wider
            # shot; a new seed usually keeps it, so try up to END_SEEDS seeds before the slower model checks
            redraw, framing = list(todo), {}
            for k in range(END_SEEDS):
                self.ensure_comfy(p)
                self.sh(p, [SCRIPTS / "gen_frames.py", "--end", "--force", "--only", ",".join(redraw),
                            "--seed-offset", str(10 * attempt + k)] + self.size_args(p, "frame"), env=self.style_env(p))
                idx = p.jload("shots/frames/index.json", {})
                for sid in redraw:
                    e = (idx.get(sid) or {}).get("end") or {}
                    framing[sid] = same_framing(p.dir / idx[sid]["chosen"], p.dir / e["chosen"]) if e.get("chosen") else ""
                redraw = [sid for sid in redraw if framing[sid]]
                if redraw:
                    p.log(f"end frames: framing changed for {', '.join(redraw)} - new seed")
                if not redraw:
                    break
            if not brain.ready("qc"):
                return
            idx = p.jload("shots/frames/index.json", {})
            failed = []
            for sid in todo:
                if self.stopping():
                    raise Cancelled()
                e = (idx.get(sid) or {}).get("end") or {}
                if not e.get("chosen"):
                    continue
                if framing.get(sid):   # still wrong after END_SEEDS seeds: no need to ask the model
                    p.log(f"end frame QC {sid} FAIL: framing: {framing[sid]}")
                    failed.append(sid)
                    continue
                s = shots[sid]
                # the end pose replaces the first frame's pose / gaze; framing, set, people and outfits stay
                q = dict(s, prev_state=None, frame=dict(s["frame"], prompt=(
                    f"End pose of the shot: {want[sid]}. This pose and expression replace the ones below; framing, "
                    f"camera, set, people, outfits and accessories are as described: {s['frame']['prompt']}")))
                try:
                    r = brain.qc_frame(q, p.dir / e["chosen"], self.ref_paths(p, s["members"]), looks)
                    pair = brain.end_pair_check(p.dir / idx[sid]["chosen"], p.dir / e["chosen"], want[sid],
                                                s["video"]["prompt"])
                except Exception as ex:
                    p.log(f"end frame QC {sid}: error {ex} (kept unchecked)")
                    continue
                issues = list(r["issues"]) if not r["ok"] else []
                fr = framing.get(sid, "")
                if fr:
                    issues.append(f"framing: {fr}")
                if not pair.get("pose_changed") and attempt == 0:
                    issues.append(f"pose did not change (start: {pair.get('start_pose', '')[:120]})")
                    change = END_CHANGE.get(len(s["members"])) if all(
                        design.nature(info.get(m)) == "person" for m in s["members"]) else None
                    if change and (design.handles_props(s.get("row") or {"action": s["frame"]["prompt"]}, info)
                                   or any(design.FACE_HIDDEN.search((info.get(m) or {}).get("look", ""))
                                          for m in s["members"])):
                        change = END_CHANGE_ACTION.get(len(s["members"]))   # a helmet / a sword fight: no smiles
                    if change and "now " not in want[sid]:
                        ov = p.jload("shots/end_overrides.json", {}) if (p.dir / "shots/end_overrides.json").exists() else {}
                        orig = (ov.get(sid) or {}).get("orig") or want[sid]
                        want[sid] = f"{orig.strip().rstrip('.')}, {change}"
                        ov[sid] = {"orig": orig, "text": want[sid]}
                        (p.dir / "shots/end_overrides.json").write_text(json.dumps(ov, indent=1, ensure_ascii=False),
                                                                        encoding="utf-8")
                        issues.append(f"new end pose: {want[sid]}")
                if issues:
                    p.log(f"end frame QC {sid} FAIL: {'; '.join(issues)}")
                    failed.append(sid)
                else:
                    p.log(f"end frame QC {sid} ok: {pair.get('end_pose', '')[:120]}")
            if not failed:
                return
            todo = failed
        idx = p.jload("shots/frames/index.json", {})
        for sid in todo:   # still failing: no end frame for these shots (gen_videos.py renders them plainly)
            e = (idx.get(sid) or {}).get("end")
            if e:
                e["chosen"] = None
                e["rejected"] = {"from": idx[sid].get("chosen"), "text": want[sid]}   # not tried again
        (p.dir / "shots/frames/index.json").write_text(json.dumps(idx, indent=1, ensure_ascii=False), encoding="utf-8")
        p.log(f"end frames: {', '.join(todo)} failed the check twice - rendered without an end frame")

    def gen_frames(self, p, ids, offset):
        self.need_ram(p, RAM_FRAMES_GB, "first frames")
        self.ensure_comfy(p)
        self.sh(p, [SCRIPTS / "gen_frames.py", "--only", ",".join(ids), "--seed-offset", offset]
                + self.size_args(p, "frame"), env=self.style_env(p))

    # -------- videos
    def stage_videos(self, p):
        if self.is_vj(p):
            return self.vj_render(p, preview=False)
        cidx = p.jload("clips/index.json", {})
        todo = [s for s in self.shots(p) if s["id"] not in cidx]
        if todo:
            self.end_frames(p)   # a first frame chosen / redone since the frames step leaves its end frame stale
        self.render_clips(p, [s["id"] for s in todo], 0)
        self.qc_loop(p, "clips")

    def render_clips(self, p, ids, offset):
        """Render in chunks, restarting ComfyUI between chunks (it holds RAM per clip).
        Shots are grouped by role (i2v / lipsync) so a chunk never mixes two video models: when the roles use
        different workflows (e.g. MiniMax H3 + LTX) each model is loaded once per chunk instead of per shot."""
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import wf_bindings as wb
        sh = {s["id"]: s for s in self.shots(p)}
        chunks, ram = [], {}
        for role in ("i2v", "lipsync"):
            bf = p.dir / wb.BINDINGS_FILE
            b = (json.loads(bf.read_text(encoding="utf-8")).get(role) if bf.exists() else None) or wb.DEFAULTS[role]
            budget = b.get("chunk_budget", CHUNK_BUDGET)
            ram[role] = b.get("min_free_ram_gb", RAM_VIDEOS_GB)
            chunk, tot = [], 0
            for i in ids:
                if sh[i]["video"]["mode"] != role:
                    continue
                g = sh[i]["gen_seconds"]
                # long shots: 7 s 115 s, 10 s 165 s, 15 s 250-430 s on the 5080 laptop (LTX-2.5)
                e = b.get("est_seconds") or (75 if g < 3 else (95 if g < 4.5 else (115 if g < 7 else 25 * g)))
                if chunk and tot + e > budget:
                    chunks.append(chunk)
                    chunk, tot = [], 0
                chunk.append(i)
                tot += e
            if chunk:
                chunks.append(chunk)
        def nver():
            idx = p.jload("clips/index.json", {})
            return {i: len(idx.get(i, {}).get("versions", [])) for i in ids}

        for n, c in enumerate(chunks, 1):
            p.log(f"videos: chunk {n}/{len(chunks)} ({len(c)} clips, {self.free_ram_gb():.1f} GB RAM free)")
            before = nver()
            for attempt in (1, 2):
                self.comfy(p, "stop")
                self.need_ram(p, ram[sh[c[0]]["video"]["mode"]], f"video chunk {n}/{len(chunks)}")
                self.comfy(p, "start")
                try:
                    with self.ram_watch(p, f"video chunk {n}/{len(chunks)}"):
                        self.sh(p, [SCRIPTS / "gen_videos.py", "--only", ",".join(c), "--seed-offset", offset]
                                + self.size_args(p, "video"), env=self.style_env(p))
                    break
                except RuntimeError:
                    # ComfyUI under memory pressure fails mid-chunk (e.g. "HostBuffer.read_file_slice failed"
                    # while streaming LTX weights with <1 GB RAM free): restart it once and redo only the clips
                    # this chunk has not rendered yet
                    now = nver()
                    left = [i for i in c if now[i] == before[i]]
                    if attempt == 2 or not left or self.stopping():
                        raise
                    p.log(f"videos: chunk {n} failed ({self.free_ram_gb():.1f} GB RAM free); restarting ComfyUI "
                          f"and retrying {', '.join(left)}")
                    c = left

    # -------- QC
    def sample_clip(self, clip, seconds):
        tmp = Path(tempfile.mkdtemp(prefix="mvqc_"))
        out = []
        for label, f in (("3%", 0.03), ("27%", 0.27), ("50%", 0.5), ("73%", 0.73), ("95%", 0.95)):
            dest = tmp / f"{label[:-1]}.jpg"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{seconds * f:.2f}", "-i", str(clip),
                            "-frames:v", "1", "-vf", "scale=640:-2", str(dest)], check=False)
            if dest.exists():
                out.append((label, dest))
        return out

    def qc_one(self, p, kind, s):
        refs = self.ref_paths(p, s["members"])
        rows = {r["first_bar"]: r for r in p.jload("shots/design_rows.json", [])}
        s = dict(s, prev_state=(rows.get(s["bars"][0]) or {}).get("prev_state"))
        if kind == "frames":
            f = p.jload("shots/frames/index.json")[s["id"]]["chosen"]
            members = p.jload("shots/members.json").get("members", {}) if (p.dir / "shots/members.json").exists() else {}
            looks = {n: m.get("look") for n, m in members.items() if isinstance(m, dict)} if isinstance(members, dict) else {}
            subjects = [str(x) for x in (p.load().get("concept") or {}).get("subjects") or [] if x]
            return brain.qc_frame(s, p.dir / f, refs, looks, subjects)
        c = p.jload("clips/index.json")[s["id"]]["chosen"]
        frames = self.sample_clip(p.dir / c, s["seconds"])
        try:
            r = brain.qc_clip(s, frames, refs)
            for k, what, fix in measure_clip(p.dir / c):
                r = dict(r, ok=False, issues=r["issues"] + [what], kinds=r["kinds"] + [k],
                         fix=", ".join(x for x in (r["fix"], fix) if x))
            return r
        finally:
            if frames:
                shutil.rmtree(frames[0][1].parent, ignore_errors=True)

    def qc_loop(self, p, kind):
        if not brain.ready("qc"):
            p.log("QC skipped: no Claude API credentials and no local model chosen for QC")
            return
        shots = {s["id"]: s for s in self.shots(p)}
        checked = p.load()["qc"][kind]   # shots kept from an earlier storyboard keep their QC result
        pending = [sid for sid in shots if sid not in checked]
        if len(pending) < len(shots):
            p.log(f"QC {kind}: {len(shots) - len(pending)} shots already checked, {len(pending)} to check")
        index = "shots/frames/index.json" if kind == "frames" else "clips/index.json"

        def nver(sid):
            return len(p.jload(index, {}).get(sid, {}).get("versions", []))

        # failed shots queued for a re-render when the job was stopped: render them now (unless the new version
        # was already made before the stop), then check them again. Their fix is already in the prompt.
        redo = [sid for sid in shots if sid in checked and checked[sid].get("redo") is not None]
        first = 0
        if redo:
            first = 0 if pending else min(MAX_QC_RETRIES, min(checked[sid].get("attempt", 0) for sid in redo) + 1)
            need = [sid for sid in redo if nver(sid) <= checked[sid]["redo"]]
            p.log(f"QC {kind}: resuming {len(redo)} failed shots ({len(need)} still to re-render)")
            if need:
                off = 10 * (first or 1)
                if kind == "frames":
                    self.gen_frames(p, need, off)
                else:
                    self.render_clips(p, need, off)
            pending += redo
        for attempt in range(first, MAX_QC_RETRIES + 1):
            failed, errors, streak, gave_up = [], 0, 0, None
            for sid in pending:
                if self.stopping():
                    raise Cancelled()
                try:
                    r = self.qc_one(p, kind, shots[sid])
                except Exception as e:
                    p.log(f"QC {sid}: error {e}")
                    errors += 1
                    streak += 1
                    if streak >= QC_GIVE_UP:
                        # the model itself is unavailable (no local model running, no Claude credit, ...): trying
                        # every remaining shot only repeats the same error
                        gave_up = str(e)[:200]
                        break
                    continue
                streak = 0
                p.update(lambda st: st["qc"][kind].__setitem__(sid, dict(r, attempt=attempt)))
                if not r["ok"]:
                    p.log(f"QC {kind} {sid} FAIL: {'; '.join(r['issues'])} | fix: {r['fix']}")
                    failed.append((sid, r))
                elif r.get("minor"):
                    p.log(f"QC {kind} {sid} ok, notes: {'; '.join(r['minor'])}")
            if gave_up:
                checked_now = sum(1 for sid in pending if sid in p.load()["qc"][kind])
                p.log(f"QC {kind}: stopped after {QC_GIVE_UP} errors in a row - the QC model is not available ({gave_up}). "
                      f"{len(pending) - checked_now} shots stay unchecked and are checked on the next run: start "
                      "Unsloth Studio (local model) or add Claude API credit, then run this step again")
                if not failed:
                    break
            else:
                p.log(f"QC {kind} round {attempt + 1}: {len(pending) - len(failed) - errors}/{len(pending)} passed"
                      + (f", {errors} not checked (QC error; they stay unchecked and are retried next run)" if errors else ""))
            if not failed or attempt == MAX_QC_RETRIES:
                if failed:
                    p.log(f"QC {kind}: still not right after {MAX_QC_RETRIES} redo, please look at: "
                          + ", ".join(sid for sid, _ in failed))
                break
            # add the suggested fix to the prompt and re-render with a new seed; "redo" marks the shot so a stop
            # during the re-render resumes it instead of treating the failed result as final
            for sid, _ in failed:
                n = nver(sid)
                p.update(lambda st: st["qc"][kind][sid].__setitem__("redo", n))
            for sid, r in failed:
                r["fix"] = positive_fix(r.get("fix") or "")
                if r["fix"]:
                    key = "frame" if kind == "frames" else "motion"
                    base = shots[sid]["frame"]["prompt"] if kind == "frames" else shots[sid]["video"]["prompt"]
                    p.update(lambda st: st["overrides"].setdefault(sid, {}).__setitem__(key, f"{base}, {r['fix']}"))
            self.apply_overrides(p)
            shots = {s["id"]: s for s in self.shots(p)}
            ids = [sid for sid, _ in failed]
            if kind == "frames":
                self.gen_frames(p, ids, 10 * (attempt + 1))
            else:
                self.render_clips(p, ids, 10 * (attempt + 1))
            pending = ids

    def stage_assemble(self, p):
        self.comfy(p, "stop")
        if self.is_vj(p):
            return self.vj_assemble(p)
        out = f"output/mv_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        if self.is_montage(p):
            self.montage_timeline(p)
        size = self.size_args(p, "out")
        if self.upscale_mode(p) in ("2k", "2k_hq"):
            up = self.upscale_size(p)
            w, h = up.split("x")
            size = ["--width", w, "--height", h,
                    "--clips-index", self.upscale_clips(p, up, hq=self.upscale_mode(p) == "2k_hq")]
        self.sh(p, [SCRIPTS / "assemble.py", "--shots", self.cut_file(p), "--audio", "audio/song.wav",
                    "--out", out, "--filler", self.filler(p)] + size + self.time_args(p) + self.post_args(p))
        p.update(lambda s: s.__setitem__("final", out))
        p.log(f"final cut: {out}")

    # ================================================================ song library (music studio)
    def library_song(self, p):
        """The project's music-studio song state, or None for projects that make their own song."""
        m = p.load()["music"]
        if m.get("source") != "library" or not m.get("song_id"):
            return None
        return studio.Song(m["song_id"]).load()

    def import_song(self, p):
        """Copy the chosen library song into the project: audio, score (if YuE2 made one), source info, lyrics."""
        sid = p.load()["music"]["song_id"]
        s = studio.Song(sid)
        if not s.exists():
            raise RuntimeError(f"song {sid} is not in the library any more")
        ss = s.load()
        if not s.has_audio():
            raise NeedsUser(f"the song '{ss['title']}' has no audio yet - finish it in the music studio first")
        (p.dir / "audio").mkdir(exist_ok=True)
        shutil.copyfile(s.dir / "audio/song.wav", p.dir / "audio/song.wav")
        an = p.dir / "analysis"
        an.mkdir(exist_ok=True)
        old = an / "score.abc"
        if old.exists():
            old.rename(an / f"score_old_{time.strftime('%Y%m%d_%H%M%S')}.abc")
        for name in ("score.abc", "song_source.json"):
            if (s.dir / "analysis" / name).exists():
                shutil.copyfile(s.dir / "analysis" / name, an / name)
        (p.dir / "lyrics.txt").write_text(ss.get("lyrics") or "", encoding="utf-8")
        has_score = (an / "score.abc").exists()
        p.log(f"music: using library song '{ss['title']}' ({ss['engine']}, {ss.get('duration') or 0:.0f}s"
              f"{', with score' if has_score else ', no score: audio-only analysis'})")
        self._song_info(p, {"source": "library", "song_id": sid, "title": ss["title"], "engine": ss["engine"],
                            "instrumental": bool(ss.get("instrumental"))})

    def task_use_song(self, p, song_id):
        """Switch an MV project to another library song; the concept keeps its visuals, takes the new words."""
        ss = studio.Song(song_id).load()

        def f(st):
            st["music"]["source"] = "library"
            st["music"]["song_id"] = song_id
            if st.get("concept"):
                st["concept"].update(title=ss["title"] or st["concept"]["title"],
                                     style=ss["style"] or st["concept"]["style"], lyrics=ss.get("lyrics") or "")
        p.update(f)
        if p.load().get("concept"):
            self.write_concept_files(p)
        self.import_song(p)
        self._after_new_song(p)

    # song jobs (run on the same single worker: YuE2 needs the GPU)
    def song_draft(self, s):
        st = s.load()
        s.set(status="drafting", msg="")
        s.log(f"asking {brain.who('song')} to write the song...")
        r = brain.song_draft(st["brief"], {"suno": "Suno", "ace": "ACE Music"}.get(st["engine"], "YuE2"), st.get("instrumental"),
                             st.get("genre"), st.get("settings"))
        s.set(title=r["title"], style=r["style"], lyrics="" if r["instrumental"] else r["lyrics"],
              instrumental=r["instrumental"], settings=studio.clean_settings(r["settings"]), style_custom=False,
              status="draft")
        s.log(f"draft: {r['title']} | {r['style']}")

    def song_generate(self, s, new_seed=False):
        st = s.load()
        inst = bool(st.get("instrumental"))
        if not st["style"].strip() or not (inst or st["lyrics"].strip()):
            raise NeedsUser("write a style" + ("" if inst else " and lyrics") + " first (or let Claude draft them)")
        if new_seed:
            st = s.set(seed=st["seed"] + 1)
        s.set(status="generating", msg="", needs=None)
        (s.dir / "lyrics.txt").write_text(st["lyrics"], encoding="utf-8")
        if st["engine"] == "suno":
            lines = []
            # Suno makes 2 takes per call. Download nothing yet: the user listens on suno.com and picks one
            # (a download costs a Suno download credit; the Free plan has none, so then they import it by hand).
            rc = self.sh(s, [SCRIPTS / "suno_music.py", "--root", ".", "generate", "--no-download", "--style",
                             st["style"], "--title", st["title"] or "Untitled"]
                         + (["--instrumental"] if inst else ["--lyrics-file", "lyrics.txt"]),
                         check=False, capture=lines)
            run = self._tagged(lines, "SUNO_RUN")
            if run:
                s.set(suno=run)
            if rc == 3:
                return self._song_needs(s, lines)
            if rc != 0:
                raise RuntimeError("Suno generation failed (see the log)")
            s.set(status="needs", needs={"reason": "pick"}, msg="pick")
            s.log("Suno made 2 takes: listen to both on suno.com, then pick one on the song page")
            return
        self.comfy(s, "stop")   # YuE2 / ACE Music need the whole GPU
        slug = re.sub(r"[^A-Za-z0-9]+", "_", st["title"]).strip("_")[:20].strip("_") or "song"
        t0 = time.time() - 2
        if st["engine"] == "ace":   # ACE Music V1 Flash: its own local service, started and stopped per song
            bpm = (st.get("settings") or {}).get("bpm")
            lines = []
            ace = studio.clean_ace(st.get("ace"))
            self.sh(s, [SCRIPTS / "ace_music.py", "--root", ".", "--id", slug, "--style", st["style"],
                        "--seed", st["seed"]] + (["--bpm", bpm] if bpm else []) + studio.ace_flags(ace)
                    + (["--instrumental"] if inst else ["--lyrics-file", "lyrics.txt"]), capture=lines)
            song = s.dir / "audio/song.wav"
            if not song.exists() or song.stat().st_mtime < t0:
                raise RuntimeError("ACE Music produced no new audio (see the log)")
            run = self._tagged(lines, "ACE_RUN") or {}
            takes = run.get("takes") or []
            if ace["takes"] > 1:   # next generation starts after the seeds this one used
                s.set(seed=st["seed"] + ace["takes"] - 1)
            s.set(ace_takes=takes if len(takes) > 1 else None)
            if len(takes) > 1:
                s.log(f"{len(takes)} takes (seeds {', '.join(str(t['seed']) for t in takes)}): take 1 is current; "
                      "listen to the others on the song page")
            return self._song_ready(s, {"source": "ace", "seed": (takes[0]["seed"] if takes else st["seed"]),
                                        "run": run.get("run_dir")})
        rc = self.sh(s, [SCRIPTS / "gen_music.py", "--root", ".", "--id", slug, "--style", st["style"],
                         "--seed", st["seed"]] + (["--instrumental"] if inst else ["--lyrics-file", "lyrics.txt"])
                     + studio.yue_flags(st.get("yue"), inst),
                     check=False)
        song = s.dir / "audio/song.wav"
        if not song.exists() or song.stat().st_mtime < t0:
            raise RuntimeError("YuE2 produced no new audio (see the log)")
        if rc == 1:
            s.log("WARNING: YuE2 truncated the song; consider a new seed or shorter lyrics")
        self._song_ready(s, {"source": "yue2", "seed": st["seed"], "truncated": rc == 1})

    def song_ace_take(self, s, run_dir):
        """Make another take of the last ACE generation the current song (no GPU: copies its audio and score)."""
        takes = s.load().get("ace_takes") or []
        t = next((x for x in takes if x["run_dir"] == run_dir), None)
        if not t:
            raise ValueError("not a take of the last generation")
        r = subprocess.run([PY, SCRIPTS / "ace_music.py", "promote", "--root", ".", "--run", f"music/{run_dir}"],
                           cwd=s.dir, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise ValueError((r.stderr or r.stdout).strip()[-300:] or "promote failed")
        s.log(f"take with seed {t['seed']} is now the current song")
        self._song_ready(s, {"source": "ace", "seed": t["seed"], "run": run_dir})

    def _song_needs(self, s, lines):
        needs = self._tagged(lines, "SUNO_NEEDS") or {"reason": "unknown"}
        s.set(status="needs", needs=needs, msg=needs["reason"])
        s.log(f"waiting for you: {needs}")

    def _song_ready(self, s, info):
        info["t"] = time.time()
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(s.dir / "audio/song.wav")], capture_output=True, text=True).stdout.strip()

        def f(st):
            st.update(status="ready", msg="", needs=None, current=info, duration=float(dur or 0))
            st["runs"].append(info)
            if info.get("clip_id") and st.get("suno"):
                st["suno"]["chosen"] = info["clip_id"]
        st = s.update(f)
        s.log(f"song ready ({info['source']}, {float(dur or 0):.1f}s)")
        if not st.get("cover"):   # first finished take: make cover art (later takes keep it; the page can redo it)
            self.submit(f"song:{s.id}", "cover")

    def song_cover(self, s, prompt=None, new_seed=False):
        """Cover art: Claude turns title/style/lyrics into an image prompt (or the user's own prompt is used),
        then the t2i workflow renders a square image -> songs/<id>/cover.png (+ covers/ history)."""
        st = s.load()
        old = st.get("cover") or {}
        idea = ""
        if not prompt:
            try:
                r = brain.cover_prompt(st["title"], st["style"], st.get("lyrics") or "", st.get("instrumental"),
                                       st.get("genre"), st.get("brief") or "")
                prompt, idea = r["prompt"], r["idea"]
                s.log(f"cover idea: {idea}")
            except Exception as e:   # no Claude key / API trouble: a plain prompt from the song's own words
                s.log(f"cover: LLM unavailable ({str(e)[:120]}), using a simple prompt")
                prompt = (f"evocative atmospheric scene capturing the mood of this music: {st['style'] or 'a song'}; "
                          "one clear subject, cinematic lighting, bold colours")
        seed = (old.get("seed", 7) + 1) if (new_seed or old) else 7
        was_running = subprocess.run([PY, SCRIPTS / "comfy_server.py", "status"], capture_output=True,
                                     text=True).stdout.startswith("running")
        self.ensure_comfy(s)
        lines = []
        try:
            self.sh(s, [SCRIPTS / "gen_cover.py", "--prompt", prompt, "--seed", seed], capture=lines)
        finally:
            if not was_running and not any(not j[0].startswith("song:") for j in self.queued()):
                self.comfy(s, "stop")   # give the GPU/RAM back unless an MV job is waiting for ComfyUI
        f = next((ln.split(" ", 1)[1] for ln in lines if ln.startswith("COVER_FILE ")), None)
        s.update(lambda x: x.update(cover={"file": f, "prompt": prompt, "idea": idea, "seed": seed, "t": time.time()},
                                    cover_error=None))
        s.log("cover art ready")

    def song_suno_download(self, s, clip_id, confirm=False):
        lines = []
        rc = self.sh(s, [SCRIPTS / "suno_music.py", "--root", ".", "download", clip_id]
                     + (["--confirm"] if confirm else []), check=False, capture=lines)
        if rc == 3:
            return self._song_needs(s, lines)
        if rc != 0:
            raise RuntimeError("Suno download failed (see the log)")
        self._song_ready(s, {"source": "suno", "clip_id": clip_id})

    REMIX_DEFAULT_STYLE = ("club remix, punchy four-on-the-floor drums, deep sub bass, warm synth chords, "
                           "bright plucks, energetic, modern production")

    def song_remix(self, s, new_seed=False):
        """Sample remix (scripts/remix.py): vocal samples cut from the uploaded recording over a new YuE2 backing
        at the recording's tempo and key. The samples are cut once per source; a new seed only redoes the backing
        and the mix."""
        st = s.load()
        rx = st.get("remix") or {}
        if not rx.get("source"):
            raise NeedsUser("upload the recording to remix first")
        if new_seed:
            st = s.set(seed=st["seed"] + 1)
        s.set(status="generating", msg="", needs=None)
        suno = rx.get("via") == "suno"
        if not suno:
            self.comfy(s, "stop")   # Demucs and YuE2 want the GPU
        if not suno and (rx.get("prepped") != rx["source"] or not (s.dir / "remix/samples.json").exists()):
            s.log("remix: separating the recording and picking vocal samples (about 1 minute)...")
            lines = []
            self.sh(s, [SCRIPTS / "remix.py", "prep", "--source", rx["source"]], capture=lines)
            info = self._tagged(lines, "REMIX_INFO") or {}
            rx = s.update(lambda x: x["remix"].update(info=info, prepped=rx["source"]))["remix"]
        info = rx.get("info") or {}
        if not st["style"].strip():
            try:
                s.log(f"asking {brain.who('song')} for the backing's style...")
                r = brain.remix_style(st.get("brief") or "", st.get("genre"),
                                      dict(info, name=Path(rx["source"]).stem), suno=suno)
                style = r["style"].strip() or self.REMIX_DEFAULT_STYLE
                if r.get("title") and not st.get("title_custom"):
                    s.set(title=r["title"].strip()[:80])
            except Exception as e:
                s.log(f"  the model failed ({str(e)[:160]}); a default club style")
                style = (st.get("genre") or {}).get("style") or self.REMIX_DEFAULT_STYLE
            st = s.set(style=style)
            s.log(f"  backing style: {style}")
        if suno:   # Suno cover: the upload in the new style, its transcribed lyrics sung to keep the vocals
            lines = []
            rc = self.sh(s, [SCRIPTS / "suno_music.py", "--root", ".", "cover", rx["source"], "--style", st["style"],
                             "--title", st["title"] or "Remix"], check=False, capture=lines)
            run = self._tagged(lines, "SUNO_RUN")
            if run:
                s.set(suno=run)
            if rc == 3:
                return self._song_needs(s, lines)
            if rc != 0:
                why = next((l.strip() for l in reversed(lines) if "Suno could not" in l or "Suno's" in l), "")
                if "copyright" in why.lower():
                    raise RuntimeError("Suno refused the upload: it matched copyrighted music (Suno blocks covers of "
                                       "commercial recordings). Use audio you made or own, or the local sample remix.")
                raise RuntimeError(f"the Suno cover failed: {why}" if why else "the Suno cover failed (see the log)")
            s.set(status="needs", needs={"reason": "pick"}, msg="pick")
            s.log("Suno made the cover takes: listen on suno.com, then pick one on the song page")
            return
        tags = [t for t in (f"{info['bpm']:.0f} BPM" if info.get("bpm") else "", info.get("key") or "", "instrumental")
                if t and t.lower() not in st["style"].lower()]
        full = ", ".join([st["style"].strip().rstrip(",")] + tags)
        s.log(f"remix: the backing with YuE2 (about 2 minutes): {full}")
        t0 = time.time() - 2
        self.sh(s, [SCRIPTS / "gen_music.py", "--root", ".", "--id", "remix_backing", "--style", full,
                    "--seed", st["seed"], "--instrumental"] + studio.yue_flags(st.get("yue"), True), check=False)
        song = s.dir / "audio/song.wav"
        if not song.exists() or song.stat().st_mtime < t0:
            raise RuntimeError("YuE2 produced no backing (see the log)")
        self.sh(s, [SCRIPTS / "remix.py", "mix", "--backing", "audio/song.wav"])
        rep = s.dir / "remix/remix.json"
        if rep.exists():
            s.update(lambda x: x["remix"].update(report=json.loads(rep.read_text(encoding="utf-8"))))
        self._song_ready(s, {"source": "remix", "seed": st["seed"]})

    def song_import(self, s, path, clip_id=None):
        self.sh(s, [SCRIPTS / "suno_music.py", "--root", ".", "import", path])
        # clip_id: a Suno take the user downloaded on suno.com themselves (no download credit needed)
        self._song_ready(s, {"source": "suno", "clip_id": clip_id, "file": path, "manual": True} if clip_id
                         else {"source": "upload", "file": path})

    # ================================================================ user actions
    def task_regen_music(self, p):
        def f(s):
            s["music"]["seed"] += 1
            s["music"]["force"] = True
        p.update(f)
        self._rerun_from(p, "music")

    def task_regen_concept(self, p):
        p.update(lambda s: s.__setitem__("concept", None))
        self._rerun_from(p, "concept")

    def task_regen_refs(self, p):
        self._rerun_from(p, "refs")

    def task_regen_design(self, p):
        if self.is_montage(p):   # a new cast from the model
            p.update(lambda st: st.pop("montage", None))
        self._rerun_from(p, "design")

    def _rerun_from(self, p, stage):
        self._reset_from(p, stage)
        self._run_stage(p, stage)

    def _reset_from(self, p, stage):
        # anything up to the shot design changes the shots: start fresh indexes (files are kept)
        if STAGES.index(stage) <= STAGES.index("design"):
            ts = time.strftime("%Y%m%d_%H%M%S")
            for rel in ("shots/frames/index.json", "clips/index.json"):
                f0 = p.dir / rel
                if f0.exists():
                    f0.rename(f0.with_name(f"index_old_{ts}.json"))
            p.update(lambda st: st.__setitem__("qc", {"frames": {}, "clips": {}}))

        def f(st):
            for s in STAGES[STAGES.index(stage):]:
                st["stages"][s] = {"status": "pending", "msg": ""}
        p.update(f)

    def task_regen_frame(self, p, sid, prompt=None):
        if prompt:
            p.update(lambda st: st["overrides"].setdefault(sid, {}).__setitem__("frame", prompt))
            self.apply_overrides(p)
        n = len(p.jload("shots/frames/index.json", {}).get(sid, {}).get("versions", []))
        self.gen_frames(p, [sid], 100 + n)
        p.update(lambda st: st["qc"]["frames"].pop(sid, None))

    def task_regen_clip(self, p, sid, motion=None):
        if motion:
            p.update(lambda st: st["overrides"].setdefault(sid, {}).__setitem__("motion", motion))
            self.apply_overrides(p)
        n = len(p.jload("clips/index.json", {}).get(sid, {}).get("versions", []))
        self.render_clips(p, [sid], 100 + n)
        p.update(lambda st: st["qc"]["clips"].pop(sid, None))

    def task_qc(self, p, kind="clips"):
        """Check the shots that were never checked (e.g. the QC model was unavailable when the stage ran) on a stage
        that is already done. Failed shots are re-rendered as usual; when clips changed, the final cut is rebuilt."""
        if kind not in ("frames", "clips"):
            raise RuntimeError("kind must be frames or clips")
        index = "shots/frames/index.json" if kind == "frames" else "clips/index.json"
        before = {k: v.get("chosen") for k, v in p.jload(index, {}).items()}
        if kind == "clips":
            self.need_ram(p, RAM_FRAMES_GB, "clip QC")
        self.qc_loop(p, kind)
        changed = [k for k, v in p.jload(index, {}).items() if v.get("chosen") != before.get(k)]
        if not changed:
            return
        p.log(f"QC {kind}: {len(changed)} shots re-made ({', '.join(changed)})")
        if kind == "frames":
            p.log("QC frames: these shots have a new first frame; redo their video clips (shot popup) to use it")
        elif p.load().get("final"):
            self._rerun_from(p, "assemble")

    def task_assemble(self, p):
        self._rerun_from(p, "assemble")
