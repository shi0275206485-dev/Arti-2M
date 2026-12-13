"""Publishing a finished MV (YouTube first): listing text, thumbnail, a vertical Shorts cut, upload.

Runs in its own thread per project, not on the GPU worker: ffmpeg + HTTP only, so it can run while another MV
renders. The local LLM is only used for the listing text when the GPU worker is idle (loading it would stop
ComfyUI mid-render); otherwise Claude (if a key is set) or a plain template writes it.

State: st["publish"] = {"meta": {...}, "shorts_meta": {...}, "assets": {"thumb", "shorts", "video",
"shorts_window"}, "uploads": [{"platform", "kind", "id", "url", "privacy", "requested", "file", "t"}],
"job": {"kind", "status", "msg", "t"}, "pf": {<platform>: {"meta", "assets"}}, "vertical": {...}}.
YouTube keeps its original top-level keys (meta/shorts_meta/assets); the other platforms (PLATFORMS) live under
"pf" and are published by hand (no open upload API for individuals): listing text in that platform's style and
limits, a cover in its aspect, the shared vertical chorus cut, and the link recorded afterwards.
Files go to <project>/publish/.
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
        "ace": ("ok", "本机 ACE Music V1 Flash 生成：许可证不主张对生成音乐的权利，可以商用（公司年收入超过 50 万美元需通知 ACE Music；不能模仿真实歌手的声音）"),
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


def make_cover(p, src, w, h, out):
    _ffmpeg(["-i", src, "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
             "-frames:v", "1", "-q:v", "2", out], p)
    return out


def make_shorts(p, video, a, b, aspect, out="publish/shorts.mp4"):
    """1080x1920 vertical cut. 9:16 MVs are just trimmed; 16:9 / 1:1 sit centred on a blurred, darkened copy of
    themselves (nothing is cropped away)."""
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


def _song_ctx(eng, p):
    st = p.load()
    c = st.get("concept") or {}
    song = eng.library_song(p) or {}
    visuals = "; ".join(x for x in [c.get("stage_plate", ""), ", ".join(c.get("subjects") or []),
                                    ", ".join(m.get("look", "")[:120] for m in c.get("members") or [])] if x)
    return {"title": c.get("title") or st["title"], "style": c.get("style") or "", "lyrics": c.get("lyrics") or "",
            "brief": st.get("brief", ""), "visuals": visuals, "instrumental": bool(song.get("instrumental"))}


def _model_ok(eng):
    """Loading the local model would stop ComfyUI under a running render: Claude only then (or fail)."""
    local_ok = not (llm_local.uses_local("publish") and eng.current is not None)
    if not local_ok and not brain.status()["ok"]:
        raise RuntimeError("the GPU is busy rendering and there is no Claude key")
    return local_ok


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


# ------------------------------------------------------------------ other platforms (manual publishing)
# Limits are what the creator pages enforce as far as we know; the page shows them as counters, the user has the
# final say. tags[2]: "hash" = #话题 written into the description text (copied as "#a #b"), "list" = a separate
# tag field (Bilibili). "videos": which files the platform takes, first = preferred. Strings shown on the page
# are Chinese source text (translated by i18n.js).
PLATFORMS = {
    "wechat": {
        "name": "微信视频号",
        "upload_url": "https://channels.weixin.qq.com/platform/post/create", "upload_label": "视频号助手",
        "title": ["短标题", 16], "description": ["描述", 1000], "tags": ["话题", 5, "hash"],
        "cover": [1080, 1440], "videos": ["vertical", "final"],
        "style": "WeChat Channels (视频号). People reach it through friends' likes and WeChat search, so the text "
                 "reads like a sincere personal post, not an ad. title = the 短标题 field: 6-16 Chinese characters, "
                 "a phrase that names the song and its feeling. description: 60-300 characters: one hook line, "
                 "one or two lines about the song and the visuals, optionally 2-4 lyric lines, then the #话题 on "
                 "the last line.",
        "steps": ["打开视频号助手，点「发表视频」上传（竖屏片段更适合信息流，完整 MV 也可以发）。",
                  "粘贴描述（话题已在描述末尾）和短标题；封面选「上传封面」用下面的 3:4 封面。",
                  "在「声明」里选择「内容由 AI 生成」（AI 生成内容必须标注）。",
                  "不要在描述里放外站链接或「全网同名」引流，可能被限流。"],
        "record_hint": "视频号助手或视频号里「复制链接」得到的链接",
    },
    "douyin": {
        "name": "抖音",
        "upload_url": "https://creator.douyin.com/creator-micro/content/upload", "upload_label": "抖音创作者中心",
        "title": ["作品标题", 30], "description": ["作品简介", 1000], "tags": ["话题", 5, "hash"],
        "cover": [1080, 1440], "videos": ["vertical", "final"],
        "style": "Douyin (抖音). Fast and punchy; the first line decides whether people stay. title: <=30 "
                 "characters, a hook that makes people wait for the chorus. description: 40-200 characters, "
                 "conversational, may end with a question that invites comments, then the #话题.",
        "steps": ["打开抖音创作者中心上传竖屏片段（抖音以竖屏为主，完整 MV 横屏也能发）。",
                  "粘贴标题和简介（话题在简介末尾），封面用下面的 3:4 封面或在页面里选帧。",
                  "在「作品声明」里选择「内容由 AI 生成」。"],
        "record_hint": "https://www.douyin.com/video/... 或 v.douyin.com 分享链接",
    },
    "bilibili": {
        "name": "B站",
        "upload_url": "https://member.bilibili.com/platform/upload/video/frame", "upload_label": "B站创作中心",
        "title": ["标题", 80], "description": ["简介", 2000], "tags": ["标签", 10, "list"],
        "cover": [1920, 1200], "videos": ["final", "vertical"],
        "style": "Bilibili (B站). Viewers like the making-of: an original song plus a full MV made with local "
                 "open-source AI models on a laptop GPU is interesting in itself. title: <=80 characters, e.g. "
                 "【AI原创MV】<song> | <hook>. description: 200-800 characters: what the song is about, the visual "
                 "story, a short note on how it was made (AI tools), a lyric excerpt if any. tags: 6-10 search "
                 "tags, each <=20 characters (e.g. 原创音乐, AI音乐, MV, the genre).",
        "steps": ["打开 B站创作中心投稿完整 MV（横屏）；分区选音乐区（原创音乐 / MV）。",
                  "类型选「自制」；粘贴标题、简介，逐个添加标签；封面用下面的 16:10 封面。",
                  "在「创作声明」里选择「作品含 AI 生成内容」。",
                  "竖屏片段可以另发为竖屏视频或动态。"],
        "record_hint": "https://www.bilibili.com/video/BV...",
    },
    "xiaohongshu": {
        "name": "小红书",
        "upload_url": "https://creator.xiaohongshu.com/publish/publish", "upload_label": "小红书创作服务平台",
        "title": ["标题", 20], "description": ["正文", 1000], "tags": ["话题", 8, "hash"],
        "cover": [1080, 1440], "videos": ["vertical", "final"],
        "style": "Xiaohongshu (小红书). Note style, first person, warm; a few emoji are fine (not spammy). title: "
                 "<=20 characters, curiosity or feeling. description: 100-400 characters in short lines: the "
                 "story or mood, how it was made, what to listen for, then the #话题 on the last line.",
        "steps": ["打开小红书创作服务平台，选「上传视频」发竖屏片段（完整 MV 也可以）。",
                  "粘贴标题和正文（话题在正文末尾），封面用下面的 3:4 封面。",
                  "在「内容类型声明」里选择「笔记含 AI 合成内容」。",
                  "正文里不要放外站链接和二维码。"],
        "record_hint": "https://www.xiaohongshu.com/explore/... 或 xhslink.com 分享链接",
    },
}


def public_specs():
    keep = ("name", "upload_url", "upload_label", "title", "description", "tags", "cover", "videos", "steps",
            "record_hint")
    return {k: {x: v[x] for x in keep} for k, v in PLATFORMS.items()}


def _set_pf(p, pf, **kw):
    p.update(lambda st: st.setdefault("publish", {}).setdefault("pf", {}).setdefault(pf, {}).update(kw))


def _cut(text, n):
    """Shorten to n characters without splitting a Latin word ("The Wind Learnin" -> "The Wind")."""
    if len(text) <= n:
        return text
    cut = text[:n]
    if text[n].isascii() and text[n].isalnum() and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.-|｜")


def clean_pf_meta(pf, m):
    spec = PLATFORMS[pf]
    n = 20 if spec["tags"][2] == "list" else 30
    tags = [str(t).strip().lstrip("#").strip()[:n] for t in (m.get("tags") or [])]
    return {"title": _cut(str(m.get("title") or "").strip(), spec["title"][1]),
            "description": str(m.get("description") or "")[:spec["description"][1]],
            "tags": list(dict.fromkeys(t for t in tags if t))[:spec["tags"][1]]}


def template_pf_meta(pf, ctx):
    lines = [l for l in ctx["lyrics"].splitlines() if l.strip() and not l.strip().startswith("[")][:4]
    tags = ["AI音乐", "原创音乐", "MV", "AI创作", "音乐"]
    desc = (f"{ctx['title']}｜AI 原创音乐 MV\n"
            + ("\n".join(lines) + "\n" if lines and not ctx["instrumental"] else "")
            + "词曲与画面由 AI 工具生成。")
    if PLATFORMS[pf]["tags"][2] == "hash":
        desc += "\n" + " ".join("#" + t for t in tags[:PLATFORMS[pf]["tags"][1]])
    return {"title": ctx["title"], "description": desc, "tags": tags}


def vertical_cut(eng, p, final):
    """The vertical chorus cut shared by the non-YouTube platforms; re-cut only when the final cut changed."""
    v = (p.load().get("publish") or {}).get("vertical") or {}
    if v.get("final") == final and v.get("file") and (p.dir / v["file"]).exists():
        return v
    a, b = shorts_window(eng, p, _duration(p.dir / final))
    p.log(f"publish: vertical cut {a:.1f}-{b:.1f}s of {final}")
    v = {"file": make_shorts(p, final, a, b, eng.opts(p)["aspect"], "publish/vertical.mp4"),
         "final": final, "window": [a, b], "t": time.time()}
    _set(p, vertical=v)
    return v


def prepare_platform(eng, p, pf, regen_text=True):
    if pf not in PLATFORMS:
        raise RuntimeError(f"unknown platform {pf}")
    spec = PLATFORMS[pf]
    st = p.load()
    final = st.get("final")
    if not final or not (p.dir / final).exists():
        raise RuntimeError("no final cut yet: assemble the MV first")
    (p.dir / "publish").mkdir(exist_ok=True)
    cur = ((st.get("publish") or {}).get("pf") or {}).get(pf) or {}
    if regen_text or not cur.get("meta"):
        ctx = _song_ctx(eng, p)
        try:
            m = brain.platform_meta(spec, ctx, _model_ok(eng))
            p.log(f"publish: {pf} text written")
        except Exception as e:
            p.log(f"publish: could not write the {pf} text with the model ({e}); using a simple template")
            m = template_pf_meta(pf, ctx)
        _set_pf(p, pf, meta=clean_pf_meta(pf, m))
    src = thumb_source(p)
    w, h = spec["cover"]
    cover = make_cover(p, src, w, h, f"publish/{pf}_cover.jpg") if src else None
    v = vertical_cut(eng, p, final)
    _set_pf(p, pf, assets={"cover": cover, "cover_src": src, "vertical": v["file"], "window": v["window"],
                           "video": final, "t": time.time()})
    return "ready"
