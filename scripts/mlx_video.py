"""LTX-2.3 on Apple Silicon through MLX (dgrauet/ltx-2-mlx), used by gen_videos.py instead of ComfyUI.

The distilled pipeline (half-res 8 steps, 2x upsample, 3 refine steps) runs a 4.3 s 1280x704 clip in about
11.5 min on an M5 / 32 GB, vs about 17 min for the GGUF Q4 workflow in ComfyUI. Same model, same prompts.

    plain i2v              -> ltx-2-mlx generate --distilled --image frame
    lipsync / quiet i2v    -> ltx-2-mlx a2v --distilled --image frame --audio slice  (input audio kept frozen)

Backend choice (backend()): MV_VIDEO_BACKEND=mlx|comfy; default "mlx" on macOS when the runtime and both
models are installed and the project does not swap in its own video workflows (workflows/bindings.json).
Paths: MLX_LTX_DIR (~/AI-Music/ltx-2-mlx), MLX_LTX_MODEL (~/AI-Music/models/mlx/ltx-2.3-mlx-q4),
MLX_GEMMA (~/AI-Music/models/mlx/gemma-3-12b-it-4bit).
"""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

_base = Path("~/AI-Music").expanduser()
RUNTIME = Path(os.environ.get("MLX_LTX_DIR") or _base / "ltx-2-mlx").expanduser()
CLI = RUNTIME / ".venv" / "bin" / "ltx-2-mlx"
MODEL = Path(os.environ.get("MLX_LTX_MODEL") or _base / "models/mlx/ltx-2.3-mlx-q4").expanduser()
GEMMA = Path(os.environ.get("MLX_GEMMA") or _base / "models/mlx/gemma-3-12b-it-4bit").expanduser()
FPS = 24


def available():
    return sys.platform == "darwin" and CLI.exists() and (MODEL / "config.json").exists() and GEMMA.exists()


def backend(root="."):
    """'mlx' or 'comfy' for the video stage of the project in `root`."""
    env = os.environ.get("MV_VIDEO_BACKEND", "").lower()
    if env in ("mlx", "comfy"):
        return env if env == "comfy" or available() else "comfy"
    bf = Path(root) / "workflows" / "bindings.json"
    custom = bf.exists() and any(k in json.loads(bf.read_text(encoding="utf-8")) for k in ("i2v", "lipsync"))
    return "mlx" if available() and not custom else "comfy"


def frames_for(seconds):
    """LTX frame count: 8k+1 frames covering `seconds` at 24 fps (same rounding as the ComfyUI workflow)."""
    n = math.ceil(seconds * FPS)
    return math.ceil((n - 1) / 8) * 8 + 1


def size(width, height):
    """Both sides a multiple of 64 (the half-res stage works on 32 px latent tiles): 1280x720 -> 1280x704."""
    return width // 64 * 64, height // 64 * 64


def render(image, prompt, seconds, seed, width, height, out, audio=None, log=print):
    """Render one clip to `out` (.mp4). `audio`: wav slice that drives the clip (a2v) and is kept as its sound."""
    w, h = size(width, height)
    image, out = Path(image).resolve(), Path(out).resolve()   # the CLI runs in the runtime's folder
    frames = frames_for(seconds)
    padded = None
    if audio:
        # frames round up to 8k+1, so the clip can be longer than the shot's audio slice (7.2 s shot -> 177 frames
        # = 7.38 s) and a2v refuses audio shorter than the clip: pad the slice with silence past the clip's end
        padded = out.with_name(out.stem + "_audio.wav")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(Path(audio).resolve()),
                        "-af", f"apad=whole_dur={frames / FPS + 0.5:.3f}", str(padded)], check=True)
    cmd = [str(CLI), "a2v" if audio else "generate", "--distilled",
           "--model", str(MODEL), "--gemma", str(GEMMA),
           "-p", prompt, "--image", str(image), "0", "1.0",
           "-W", str(w), "-H", str(h), "-f", str(frames), "--frame-rate", str(FPS),
           "--seed", str(seed), "-o", str(out)]
    if audio:
        cmd += ["--audio", str(padded)]
    p = subprocess.Popen(cmd, cwd=RUNTIME, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace")
    tail = []
    for line in p.stdout:   # tqdm redraws with \r: keep only the stage lines
        for part in line.replace("\r", "\n").splitlines():
            part = part.strip()
            if part.startswith("[") and "] done in" in part or part.startswith(("Error", "Traceback")):
                log("    mlx " + part)
            if part:
                tail = (tail + [part])[-15:]
    p.wait()
    if padded:
        padded.unlink(missing_ok=True)
    if p.returncode != 0 or not out.exists():
        raise RuntimeError(f"ltx-2-mlx exited with {p.returncode}:\n" + "\n".join(tail))
    return out
