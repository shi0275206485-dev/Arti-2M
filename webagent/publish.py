"""Publishing a finished MV (YouTube first): listing text, thumbnail, a vertical Shorts cut, upload.

Runs in its own thread per project, not on the GPU worker: ffmpeg + HTTP only, so it can run while another MV
renders. The local LLM is only used for the listing text when the GPU worker is idle (loading it would stop
ComfyUI mid-render); otherwise Claude (if a key is set) or a plain template writes it.

State: st["publish"] = {"meta": {...}, "shorts_meta": {...}, "assets": {"thumb", "shorts", "video",
"shorts_window"}, "uploads": [{"platform", "kind", "id", "url", "privacy", "requested", "file", "t"}],
"job": {"kind", "status", "msg", "t"}}. Files go to <project>/publish/.
"""
import json
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import brain, engine, llm_local

sys.path.insert(0, str(engine.SCRIPTS))
import youtube_api  # noqa: E402

_running = {}            # pid -> Thread
_guard = threading.Lock()
SHORTS_MAX = 59.0        # seconds; Shorts may be up to 3 min, but a chorus-length clip works best


def busy(pid):
    t = _running.get(pid)
    return bool(t and t.is_alive())


def state(p):
    return p.load().get("publish") or {}


def _set(p, **kw):
    def f(st):
        pub = st.setdefault("publish", {})
        pub.update(kw)
    p.update(f)


def _job(p, kind, status, msg=""):
    _set(p, job={"kind": kind, "status": status, "msg": msg, "t": time.time()})


def start(p, kind, fn):
    """Run fn(p) in a background thread with job status + log; refuses a second job on the same project."""
    with _guard:
        if busy(p.id):
            raise RuntimeError("a publishing job for this MV is already running")

        def run():
            _job(p, kind, "running")
            try:
                msg = fn(p) or ""
                _job(p, kind, "done", msg)
            except youtube_api.YTError as e:
                p.log(f"publish/{kind}: {e}")
                _job(p, kind, "error", str(e)[:500])
            except Exception as e:
                p.log(f"publish/{kind}: ERROR {e}\n{traceback.format_exc()}")
                _job(p, kind, "error", str(e)[:500])
        t = threading.Thread(target=run, daemon=True)
        _running[p.id] = t
        t.start()


# ------------------------------------------------------------------ rights
def rights(p):
    """Where the song came from and what that means for monetizing it. Shown next to the upload button."""
    st = p.load()
    cur = (st.get("music") or {}).get("current") or {}
    src = cur.get("source") or (st.get("music") or {}).get("source") or "yue2"
    if src == "library":
        ss = p.jload("analysis/song_source.json") or {}
        src = cur.get("engine") or ss.get("source") or ss.get("engine") or "yue2"
    notes = {
        # Chinese source text, translated by the page (i18n.js)
        "yue2": ("ok", "本机 YuE2（开源模型）生成，你是创作者"),
        "suno": ("warn", "Suno 歌曲：只有在 Pro/Premier 付费期间生成的歌才能商用获利；免费套餐生成的歌只能非商用（升级不追溯）"),
        "upload": ("warn", "上传的音频：只有你拥有版权时才能获利（可能被 Content ID 认领）"),
    }
    level, note = notes.get(src, ("warn", "歌曲来源未知：请确认你拥有版权"))
    return {"source": src, "level": level, "note": note}


# ------------------------------------------------------------------ prepare: listing + thumbnail + Shorts
def _ffmpeg(args, p):
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + [str(a) for a in args],
                       cwd=p.dir, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + (r.stderr or "").strip()[-400:])


def _duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def _final_offset(eng, p):
    """Song time at second 0 of the final cut (a chorus-only MV starts mid-song)."""
    a = eng.time_args(p)
    return float(a[1]) if a else 0.0


def shorts_window(eng, p, dur):
    """(start, end) in the final cut's time: the first chorus (or the loudest section), cut at a bar line,
    at most SHORTS_MAX seconds. A cut that is already short enough is used whole."""
    if dur <= SHORTS_MAX + 1:
        return 0.0, dur
    beats = p.jload("analysis/beats.json") or {}
    off = _final_offset(eng, p)
    secs = [s for s in beats.get("sections", []) if s["end"] > off + 1 and s["start"] < off + dur - 1]
    pick = next((s for s in secs if "chorus" in s["name"].lower() and "pre" not in s["name"].lower()), None)
    pick = pick or max(secs, key=lambda s: s.get("mean_energy", 0), default=None)
    a = max(0.0, (pick["start"] - off) if pick else 0.0)
    ends = [b["end"] - off for b in beats.get("bars", []) if a + 8 <= b["end"] - off <= a + SHORTS_MAX]
    b = max(ends) if ends else min(dur, a + SHORTS_MAX)
    return round(a, 3), round(min(b, dur), 3)


def thumb_source(p):
    """The chosen first frame of the most telling shot: chorus first, people (close) before empty shots."""
    shots = p.jload("shots/shots.json", [])
    fidx = p.jload("shots/frames/index.json", {})
    best, score = None, -1
    order = {"close-up": 3, "medium close-up": 3, "medium": 2, "wide": 1}
    for i, s in enumerate(shots):
        f = fidx.get(s["id"], {}).get("chosen")
        if not f or not (p.dir / f).exists():
            continue
        sc = (10 if "chorus" in (s.get("section") or "").lower() else 0) + (4 if s.get("members") else 0) \
            + order.get(s.get("shot"), 0) + (1 if s.get("lipsync") else 0) - i * 0.001
        if sc > score:
            best, score = f, sc
    if best:
        return best
    plate = next(iter(sorted((p.dir / "shots/plates").glob("*.png"))), None)
    return plate.relative_to(p.dir).as_posix() if plate else None


def make_thumb(p, src):
    out = "publish/thumb.jpg"
    _ffmpeg(["-i", src, "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
             "-frames:v", "1", "-q:v", "2", out], p)
    return out


def make_shorts(p, video, a, b, aspect):
    """1080x1920 vertical cut. 9:16 MVs are just trimmed; 16:9 / 1:1 sit centred on a blurred, darkened copy of
    themselves (nothing is cropped away)."""
    out = "publish/shorts.mp4"
    d = b - a
    fade = f"afade=t=in:d=0.3,afade=t=out:st={max(0, d - 0.8):.3f}:d=0.8"
    if aspect == "9:16":
        vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1"
        fc = ["-vf", vf]
    else:
        fc = ["-filter_complex",
              "[0:v]split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
              "boxblur=24:2,eq=brightness=-0.12[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]",
              "-map", "[v]", "-map", "0:a?"]
    _ffmpeg(["-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", video] + fc +
            ["-af", fade, "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
             "-r", "30", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out], p)
    return out


def template_meta(title, style, lyrics, instrumental):
    lines = [l for l in (lyrics or "").splitlines() if l.strip() and not l.strip().startswith("[")][:6]
    desc = (f"{title} - an original AI music video.\n{style}\n\n"
            + ("Lyrics (excerpt):\n" + "\n".join(lines) + "\n\n" if lines and not instrumental else "")
            + "Music and visuals created with AI tools.\n\n#AIMusic #MusicVideo #AIVideo")
    words = [w.strip(" ,.") for w in (style or "").replace(";", ",").split(",") if 0 < len(w.strip(" ,.")) <= 30][:8]
    return {"title": f"{title} (AI Music Video)"[:100], "description": desc,
            "tags": words + ["AI music video", "AI music", "music video"],
            "shorts_title": f"{title} #Shorts"[:100], "language": ""}


def prepare(eng, p, regen_text=True):
    st = p.load()
    final = st.get("final")
    if not final or not (p.dir / final).exists():
        raise RuntimeError("no final cut yet: assemble the MV first")
    (p.dir / "publish").mkdir(exist_ok=True)
    c = st.get("concept") or {}
    song = eng.library_song(p) or {}
    instrumental = bool(song.get("instrumental"))
    pub = st.get("publish") or {}
    if regen_text or not pub.get("meta"):
        title, style, lyrics = c.get("title") or st["title"], c.get("style") or "", c.get("lyrics") or ""
        visuals = "; ".join(x for x in [c.get("stage_plate", ""), ", ".join(c.get("subjects") or []),
                                        ", ".join(m.get("look", "")[:120] for m in c.get("members") or [])] if x)
        # loading the local model would stop ComfyUI under a running render: use Claude / template then
        gpu_busy = eng.current is not None
        try:
            local_ok = not (llm_local.uses_local("publish") and gpu_busy)
            if not local_ok and not brain.status()["ok"]:
                raise RuntimeError("the GPU is busy rendering and there is no Claude key")
            m = brain.publish_meta(title, style, lyrics, st.get("brief", ""), visuals, instrumental, local_ok)
            p.log("publish: listing text written")
        except Exception as e:
            p.log(f"publish: could not write the listing with the model ({e}); using a simple template")
            m = template_meta(title, style, lyrics, instrumental)
        meta = {"title": m["title"], "description": m["description"], "tags": m["tags"],
                "language": m.get("language") or "", "privacy": "private", "made_for_kids": False}
        shorts_meta = dict(meta, title=m.get("shorts_title") or (m["title"][:90] + " #Shorts"))
        if "#shorts" not in shorts_meta["description"].lower():
            shorts_meta["description"] = shorts_meta["description"].rstrip() + " #Shorts"
        _set(p, meta=meta, shorts_meta=shorts_meta)
    src = thumb_source(p)
    thumb = make_thumb(p, src) if src else None
    dur = _duration(p.dir / final)
    a, b = shorts_window(eng, p, dur)
    p.log(f"publish: Shorts cut {a:.1f}-{b:.1f}s of {final}")
    shorts = make_shorts(p, final, a, b, eng.opts(p)["aspect"])
    _set(p, assets={"video": final, "thumb": thumb, "thumb_src": src, "shorts": shorts,
                    "shorts_window": [a, b], "t": time.time()})
    return "ready"


# ------------------------------------------------------------------ upload
def upload(p, kind):
    """kind: "video" (the full MV, landscape/whatever the project is) or "shorts" (the vertical cut)."""
    pub = state(p)
    assets = pub.get("assets") or {}
    meta = pub.get("shorts_meta" if kind == "shorts" else "meta")
    if not meta:
        raise RuntimeError("prepare the listing first")
    f = assets.get("shorts") if kind == "shorts" else (p.load().get("final") or assets.get("video"))
    if not f or not (p.dir / f).exists():
        raise RuntimeError(f"no {kind} file: prepare again")
    p.log(f"publish: uploading {f} to YouTube as '{meta['title']}' ({meta.get('privacy', 'private')})")
    last = [0.0]

    def progress(msg):
        if time.time() - last[0] > 5:
            last[0] = time.time()
            _job(p, "upload_" + kind, "running", msg)

    thumb = assets.get("thumb") if kind == "video" else None   # Shorts thumbnails can't be set via the API
    res = youtube_api.upload(p.dir / f, meta, p.dir / thumb if thumb else None, progress)
    rec = dict(res, platform="youtube", kind=kind, file=f, title=meta["title"], t=time.time())
    p.update(lambda st: st.setdefault("publish", {}).setdefault("uploads", []).append(rec))
    locked = res["privacy"] == "private" and res["requested"] != "private"
    p.log(f"publish: uploaded {res['url']} (privacy {res['privacy']}"
          + (", locked private: the API project is not audited yet - change it in YouTube Studio" if locked else "")
          + (f"; thumbnail: {res['thumb']}" if res.get("thumb") not in (None, True) else "") + ")")
    return res["url"] + (" (locked private)" if locked else "")
