"""Generate a song with ACE Music V1 Flash (local, https://acemusic.ai) instead of YuE2.

ACE Music runs as its own local service (acemusic.exe, a Rust program with its own uv-managed Python env;
paths in config/ace_music.json). This script starts the service when it is not running, sends one song
(POST /api/sessions: caption = style, lyrics with [Verse]/[Chorus] tags, seed, optional duration/bpm, abc=true
so the model writes its ABC score first), waits, downloads the WAV and stops the service again (the GPU is
shared with ComfyUI / the local LLM) unless --keep.

Each run lands in music/ace_<id>_<time>/ (request.json, result.json, audio.wav, score.abc when the model wrote
one, events.json) and is promoted to audio/song.wav + analysis/score.abc like gen_music.py does. The score is
in YuE2's ABC layout (V: Vocal / V: Ins, % verse markers), so analyze_audio.py uses it as is (tested: 140/140
beats matched; Whisper put the sung lines within 0.12 bars of it). --no-score: audio-only analysis instead.

  python scripts/ace_music.py --root . --id my_song --style "synth pop, female vocal, 118 BPM" \
      --lyrics-file lyrics.txt --seed 42 [--duration 150] [--bpm 118] [--key "A minor"] [--timesig 3]
      [--takes 2] [--creativity low|normal|high] [--instrumental] [--no-score] [--keep]
  python scripts/ace_music.py promote --root . --run music/ace_my_song_..._t2   # make another take current
  python scripts/ace_music.py stop      # stop the service
ACE Music is licensed under the ACE Music v1 Flash Community License Agreement (TimeDomain, Inc.).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = REPO / "config" / "ace_music.json"


def cfg():
    c = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    c.setdefault("port", 23765)
    return c


def env(c):
    e = dict(os.environ)
    for key, name in (("uv", "ACEMUSIC_UV"), ("runtime_dir", "ACEMUSIC_RUNTIME_DIR"), ("uv_cache_dir", "UV_CACHE_DIR")):
        if c.get(key):
            e[name] = c[key]
    e["ACEMUSIC_HOST"] = f"http://127.0.0.1:{c['port']}"
    return e


def api(c, path, body=None, timeout=30, raw=False):
    url = f"http://127.0.0.1:{c['port']}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read()
    except urllib.error.HTTPError as e:   # ACE answers {"error": "..."}: show it
        raise RuntimeError(f"ACE {e.code} on {path}: {e.read()[:300].decode('utf-8', 'replace')}") from None
    return b if raw else json.loads(b or b"{}")


def running(c):
    try:
        return api(c, "/api/identity", timeout=3).get("service") == "acemusic"
    except (urllib.error.URLError, OSError, ValueError):
        return False


def start(c):
    if running(c):
        return False
    print("[ace] starting the ACE Music service (models load in about a minute)...", flush=True)
    cmd = [c["exe"], "service", "start", "--port", str(c["port"])]
    for key in ("models", "out"):
        if c.get(key):
            Path(c[key]).mkdir(parents=True, exist_ok=True)
            cmd += [f"--{key}", c[key]]
    t0 = time.time()
    r = subprocess.run(cmd, env=env(c))
    if r.returncode != 0 or not running(c):
        raise SystemExit(f"[ace] the service did not start (exit {r.returncode}); see ~/.config/acemusic/service.log")
    print(f"[ace] service ready in {time.time() - t0:.0f}s", flush=True)
    return True


def stop(c):
    if not running(c):
        return
    subprocess.run([c["exe"], "service", "stop"], env=env(c))
    for _ in range(30):
        if not running(c):
            break
        time.sleep(1)
    print("[ace] service stopped", flush=True)


# creativity -> temperature of the plan and score stages (ACE's defaults: plan 1.0, abc 0.7; music stays 1.0)
CREATIVITY = {"low": (0.85, 0.55), "normal": (1.0, 0.7), "high": (1.15, 0.9)}
SAMPLING = {"plan": {"temperature": 1.0, "top_k": 30, "top_p": 0.9, "penalty": 1.0, "window": 0},
            "abc": {"temperature": 0.7, "top_k": 30, "top_p": 0.9, "penalty": 1.005, "window": 100},
            "music": {"temperature": 1.0, "top_k": 100, "top_p": 0.95, "penalty": 1.2, "window": 50}}


def generate(c, req, run_dirs):
    """One request; with batch > 1 ACE makes several takes (seeds seed, seed+1, ...), one run dir each."""
    s = api(c, "/api/sessions", req)
    ids = s.get("batch") or [s["id"]]
    print(f"[ace] {len(ids)} take(s) started (seed {s.get('options', {}).get('seed')})", flush=True)
    t0 = time.time()
    events = {i: [] for i in ids}
    since = {i: 0 for i in ids}
    status = {i: "" for i in ids}
    logged = set()
    while True:
        for k, sid in enumerate(ids):
            if status[sid] in ("complete", "failed", "stopped"):
                continue
            try:
                r = api(c, f"/api/sessions/{sid}/events?since={since[sid]}")
            except RuntimeError:   # a queued take has no event log yet (ACE answers 400 "file not found")
                r = {"events": [], "status": api(c, f"/api/sessions/{sid}")["status"]}
            for e in r.get("events", []):
                since[sid] = max(since[sid], e.get("seq", since[sid]))
                events[sid].append(e)
                kind = e.get("event")
                tag = f"[ace] take {k + 1}:" if len(ids) > 1 else "[ace]"
                if kind == "metadata":
                    m = e.get("metadata") or {}
                    print(f"{tag} plan {json.dumps({x: m.get(x) for x in ('bpm', 'keyscale', 'timesignature', 'duration', 'language')})}", flush=True)
                elif kind in ("warning", "error"):
                    print(f"{tag} {kind}: {e.get('message') or e}", flush=True)
                elif kind == "stage_end" and (sid, e.get("stage")) not in logged:
                    logged.add((sid, e.get("stage")))
                    print(f"{tag} {e.get('stage') or ''} done ({time.time() - t0:.0f}s)", flush=True)
            st = r.get("status") or api(c, f"/api/sessions/{sid}")["status"]
            if st != status[sid] and st in ("complete", "failed", "stopped"):
                print(f"[ace] take {k + 1} {st} ({time.time() - t0:.0f}s)", flush=True)
            status[sid] = st
        if all(v in ("complete", "failed", "stopped") for v in status.values()):
            break
        if time.time() - t0 > 3600:
            for sid in ids:
                api(c, f"/api/sessions/{sid}/stop", {})
            raise SystemExit("[ace] gave up after an hour")
        time.sleep(2)
    takes = []
    for k, sid in enumerate(ids):
        run_dir = run_dirs[k]
        run_dir.mkdir(parents=True, exist_ok=True)
        ev = events[sid]
        (run_dir / "events.json").write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
        info = api(c, f"/api/sessions/{sid}")
        res = {"session": sid, "seed": (info.get("options") or {}).get("seed"), "status": status[sid],
               "seconds": round(time.time() - t0, 1), "options": info.get("options"), "song": info.get("song"),
               "metadata": next((e.get("metadata") for e in reversed(ev) if e.get("event") == "metadata"), {})}
        if status[sid] == "complete":
            (run_dir / "audio.wav").write_bytes(api(c, f"/api/sessions/{sid}/wav", raw=True, timeout=300))
            # each "abc" event carries the whole score so far ("abc_final" when revised): the last one wins
            abc = next((e.get("text") or e.get("abc") for e in reversed(ev)
                        if e.get("event") in ("abc_final", "abc")), None)
            if abc:
                (run_dir / "score.abc").write_text(abc, encoding="utf-8")
        (run_dir / "request.json").write_text(json.dumps(dict(req, seed=res["seed"], batch=1), ensure_ascii=False,
                                                         indent=2), encoding="utf-8")
        (run_dir / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        takes.append(res)
    return takes


def audio_seconds(f):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(f)], capture_output=True, text=True).stdout.strip() or 0)


def score_seconds(path):
    """How long the score's notes last (seconds), or None when it can't be parsed."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from abc_score import parse_score
        sc = parse_score(Path(path).read_text(encoding="utf-8"))
        return sc["last_end_beat"] * 60.0 / sc["tempo_bpm"]
    except Exception:
        return None


def promote(root, run_dir, use_score=True):
    """Make one take the current song: audio/song.wav + analysis/score.abc + analysis/song_source.json."""
    run_dir = Path(run_dir).resolve()
    request = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    audio = root / "audio" / "song.wav"
    audio.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(run_dir / "audio.wav"), "-c:a", "pcm_s24le",
                    str(audio)], check=True)
    dur = audio_seconds(audio)
    an = root / "analysis"
    an.mkdir(exist_ok=True)
    score = an / "score.abc"
    if score.exists():   # keep the previous score (several promotes can land in the same second)
        old, n = an / f"score_old_{time.strftime('%Y%m%d_%H%M%S')}.abc", 1
        while old.exists():
            old, n = an / f"score_old_{time.strftime('%Y%m%d_%H%M%S')}_{n}.abc", n + 1
        score.rename(old)
    if use_score and (run_dir / "score.abc").exists():
        # a target length cuts the audio, not the score (30s take with a 68s score): then the score's bars and
        # sections are wrong for this audio, so leave it out and let the analysis go by the audio alone
        fit = score_seconds(run_dir / "score.abc")
        if fit is None or abs(fit - dur) <= max(6.0, 0.12 * dur):
            shutil.copyfile(run_dir / "score.abc", score)
        else:
            print(f"[ace] the score lasts {fit:.0f}s but the audio {dur:.0f}s: not using it (audio-only analysis)",
                  flush=True)
    (an / "song_source.json").write_text(json.dumps(
        {"run_dir": str(run_dir.relative_to(root)), "engine": "ace", "request": request, "audio_seconds": dur,
         "session": result.get("session")}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ace] promoted {run_dir.name} -> audio/song.wav ({dur:.1f}s)", flush=True)
    return dur


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="generate", choices=("generate", "promote", "start", "stop", "status"))
    ap.add_argument("--root", default=".", help="song/project folder (music/, audio/, analysis/)")
    ap.add_argument("--id", default="song")
    ap.add_argument("--style", help="caption: genre, instruments, vocal, mood, tempo")
    ap.add_argument("--lyrics-file")
    ap.add_argument("--instrumental", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--duration", type=float, help="seconds (the model decides when omitted; max 600)")
    ap.add_argument("--bpm", type=int)
    ap.add_argument("--key", help='e.g. "A minor", "B♭ major" (the model decides when omitted)')
    ap.add_argument("--timesig", type=int, choices=(3, 4, 6), help="beats per bar: 4 (4/4), 3 (3/4), 6 (6/8)")
    ap.add_argument("--takes", type=int, default=1, help="takes in one go (seeds seed, seed+1, ...), 1-4")
    ap.add_argument("--creativity", choices=tuple(CREATIVITY), default="normal")
    ap.add_argument("--run", help="promote: the take's run dir (music/ace_...)")
    ap.add_argument("--no-score", action="store_true", help="don't use the model's ABC score for the analysis")
    ap.add_argument("--keep", action="store_true", help="leave the service running afterwards")
    a = ap.parse_args()
    c = cfg()
    root = Path(a.root).resolve()
    if a.cmd == "status":
        print("running" if running(c) else "stopped")
        return 0
    if a.cmd == "start":
        start(c)
        return 0
    if a.cmd == "stop":
        stop(c)
        return 0
    if a.cmd == "promote":
        run = Path(a.run)
        promote(root, run if run.is_absolute() else root / run, not a.no_score)
        return 0
    if not a.style:
        raise SystemExit("--style is required")
    lyrics = "" if a.instrumental else Path(a.lyrics_file).read_text(encoding="utf-8") if a.lyrics_file else ""
    if not a.instrumental and not lyrics.strip():
        raise SystemExit("lyrics are required (or --instrumental)")
    caption = a.style.strip()
    if a.instrumental and "instrumental" not in caption.lower():
        caption = "Instrumental, " + caption
    if len(caption) + len(lyrics) > 4096:
        raise SystemExit("style + lyrics are longer than ACE Music's 4096 characters")
    req = {"caption": caption, "lyrics": "\n".join(ln.strip() for ln in lyrics.splitlines()).strip(),
           "seed": a.seed, "abc": True}
    if a.duration:
        req["duration"] = min(600, a.duration)
    if a.bpm:
        req["bpm"] = a.bpm
    if a.key:
        req["keyscale"] = a.key
    if a.timesig:
        req["timesignature"] = a.timesig
    takes = max(1, min(4, a.takes))
    if takes > 1:
        req["batch"] = takes
    if a.creativity != "normal":
        plan, abc = CREATIVITY[a.creativity]
        req["sampling"] = {k: dict(v) for k, v in SAMPLING.items()}
        req["sampling"]["plan"]["temperature"] = plan
        req["sampling"]["abc"]["temperature"] = abc
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = root / "music" / f"ace_{a.id}_{stamp}"
    run_dirs = [base] if takes == 1 else [base.with_name(f"{base.name}_t{k + 1}") for k in range(takes)]
    start(c)
    try:
        results = generate(c, req, run_dirs)
    finally:
        if not a.keep:   # the GPU is shared with ComfyUI / the local LLM
            stop(c)
    out = []
    for d, r in zip(run_dirs, results):
        if r["status"] == "complete":
            out.append({"run_dir": d.name, "seed": r["seed"], "seconds": audio_seconds(d / "audio.wav"),
                        "meta": {k: r["metadata"].get(k) for k in ("bpm", "keyscale", "timesignature")}})
    if not out:
        raise SystemExit("[ace] no take finished")
    promote(root, root / "music" / out[0]["run_dir"], not a.no_score)
    print(f"ACE_RUN {json.dumps({'takes': out, 'run_dir': out[0]['run_dir']}, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
