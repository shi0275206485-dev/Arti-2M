"""MV Agent web server. Run:  .venv\\Scripts\\python -m webagent  (then open http://127.0.0.1:8700)"""
import json
import re
import shutil
import sys
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse

from . import brain, cast, design, engine, llm_local, models, montage, publish, remake, studio, vj, workflows

sys.path.insert(0, str(engine.SCRIPTS))
import spotify_genres  # noqa: E402
import suno_api  # noqa: E402
import youtube_api  # noqa: E402

app = FastAPI(title="MV Agent")
ENGINE = engine.Engine()
STATIC = Path(__file__).parent / "static"


def proj(pid):
    p = engine.Project(pid)
    if not p.path.exists():
        raise HTTPException(404, "no such project")
    return p


TRASH = engine.ROOT / "trash"


def to_trash(kind, d, name):
    """Deleting a song / MV project moves its folder to trash/<kind>/<id>_<time>/ (recoverable by moving it back);
    nothing generated is erased."""
    dest = TRASH / kind / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(d), str(dest))
    except OSError as e:   # e.g. a file still open (audio playing in another program)
        raise HTTPException(409, f"could not move the folder (a file may be in use): {e}")
    return dest.relative_to(engine.ROOT).as_posix()


def jobs_for(target):
    jobs = ([ENGINE.current] if ENGINE.current else []) + ENGINE.queued()
    return [j for j in jobs if j[0] == target]


@app.get("/", response_class=HTMLResponse)
def index():   # no-cache: the browser revalidates, so an updated page never runs stale scripts
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str):
    f = (STATIC / name).resolve()
    if f.parent != STATIC.resolve() or not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
def status():
    cfg, claude = llm_local.load_cfg(), brain.status()   # polled every few seconds: read the config once
    ready = {t: (cfg["tasks"].get(t) == "local" and bool(cfg["model"])) or claude["ok"] for t in llm_local.TASKS}
    return {"claude": claude, "current": ENGINE.current, "queue": ENGINE.queued(),
            "llm": {"model": cfg["model"], "tasks": cfg["tasks"], "ready": ready}}


@app.post("/api/key")
def set_key(key: str = Body(..., embed=True)):
    brain.set_api_key(key.strip())   # kept in memory only, never written to disk
    return brain.status()


@app.post("/api/cancel")
def cancel(soft: bool = Body(False, embed=True)):
    ENGINE.cancel(soft)
    return {"ok": True}


@app.get("/api/projects")
def projects():
    return engine.list_projects()


@app.post("/api/projects")
def create(title: str = Body(...), brief: str = Body(""), mode: str = Body("review"),
           music_source: str | None = Body(None), song_id: str | None = Body(None), cast_ids: list[str] | None = Body(None),
           vmode: str = Body("stage"), style: str | None = Body(None), aspect: str = Body("16:9"), rng: str = Body("full", alias="range"),
           hero: str | None = Body(None), vjkind: str | None = Body(None), vjcast: str | None = Body(None),
           vjcasts: list[str] | None = Body(None), vjleads: int = Body(1), vjscenes: int = Body(1), montage_n: int = Body(0),
           pacing: str = Body("beat"), i2v: str | None = Body(None)):
    if mode not in ("review", "auto"):
        raise HTTPException(400, "mode must be review or auto")
    opts = _check_opts({"vmode": vmode, "style": style or None, "aspect": aspect, "range": rng,
                        "pacing": pacing if vmode in ("stage", "story", "visualizer", "lyric") else "beat"})
    if vmode in ("visualizer", "vj") and cast_ids:
        raise HTTPException(400, "a visualizer has no people: don't pick cast members")
    if hero:   # VJ: the lead 3D model, the subject of every part of the video
        if vmode != "vj" or not models.get(hero):
            raise HTTPException(400, "unknown lead model")
        opts["hero"] = hero
    if vjkind:   # VJ: "lightshow" = one pseudo-3D room lit by the music; "portrait" = the pulse portrait
        if vmode != "vj" or vjkind not in (vj.LIGHTSHOW, vj.PORTRAIT):
            raise HTTPException(400, "unknown VJ kind")
        opts["vjkind"] = vjkind
        opts.pop("hero", None)
        if vjkind == vj.LIGHTSHOW:   # 1 = one room that changes materials; more = that many different places
            opts["vjscenes"] = min(len(vj.OWN_KEYS) + 1, max(1, int(vjscenes or 1)))
        if vjkind == vj.PORTRAIT:   # leads from the cast library (faces / shapes kept), the rest drawn from the idea
            picks = list(dict.fromkeys((vjcasts or []) + ([vjcast] if vjcast else [])))
            if len(picks) > vj.MAX_LEADS:
                raise HTTPException(400, f"at most {vj.MAX_LEADS} leads")
            for c in picks:
                if not _cast_ok(c):
                    raise HTTPException(400, "unknown cast member")
            if picks:
                opts["vjcasts"] = picks
            opts["vjleads"] = max(len(picks), min(vj.MAX_LEADS, max(1, int(vjleads or 1))))
    if song_id:
        if not song_obj(song_id).has_audio():
            raise HTTPException(400, "that song has no audio yet")
        music_source = "library"
    music_source = music_source or "yue2"
    if music_source not in engine.MUSIC_SOURCES or (music_source == "library" and not song_id):
        raise HTTPException(400, "unknown music source")
    if not song_id and not brief.strip():
        raise HTTPException(400, "a brief is required when no song is chosen")
    cast_ids = list(dict.fromkeys(cast_ids or []))
    if vmode == "montage":   # character montage: cast members are some of its characters, the rest are written
        if len(cast_ids) > montage.MAX_CHARS:
            raise HTTPException(400, f"at most {montage.MAX_CHARS} characters")
        n = int(montage_n or montage.DEFAULT_N)
        opts["montage_n"] = max(len(cast_ids), min(montage.MAX_CHARS, n if n in montage.COUNTS else montage.DEFAULT_N))
    elif len(cast_ids) > 2:
        raise HTTPException(400, "an MV has at most 2 members")
    try:
        chosen = [cast.member(c) for c in cast_ids]
    except ValueError as e:
        raise HTTPException(400, str(e))
    if len({m["name"] for m in chosen}) != len(chosen):
        raise HTTPException(400, "two cast members have the same name")
    if i2v and not i2v.startswith("builtin:"):   # video model picked at creation (else the built-in default)
        try:
            if workflows.entry(i2v)["role"] != "i2v":
                raise KeyError(i2v)
        except KeyError:
            raise HTTPException(400, "unknown video model")
    p = engine.create_project(title, brief, mode, music_source, song_id, cast_ids, opts)
    if i2v and not i2v.startswith("builtin:"):
        workflows.set_project_role(p.dir, "i2v", i2v)
        p.log(f"workflow: i2v -> {workflows.entry(i2v)['name']}")
    ENGINE.submit(p.id, "concept")
    return {"id": p.id}


def _check_opts(o):
    if o.get("vmode", "stage") not in engine.VMODES:
        raise HTTPException(400, "unknown video mode")
    if o.get("aspect", "16:9") not in engine.ASPECTS:
        raise HTTPException(400, "unknown aspect ratio")
    if o.get("pacing", "beat") not in engine.PACINGS:
        raise HTTPException(400, "unknown shot pacing")
    if o.get("style") and o["style"] not in {s["id"] for s in engine.mv_styles()}:
        raise HTTPException(400, "unknown style preset")
    r = o.get("range", "full")
    if not (r in engine.RANGES or (isinstance(r, dict) and isinstance(r.get("bars"), list) and len(r["bars"]) == 2
                                   and all(isinstance(x, int) for x in r["bars"]))):
        raise HTTPException(400, "unknown song range")
    return o


@app.get("/api/mv_styles")
def mv_styles():
    return engine.mv_styles()


@app.post("/api/projects/{pid}/opts")
def set_opts(pid: str, rng: str | dict | None = Body(None, alias="range"), aspect: str | None = Body(None),
             pacing: str | None = Body(None)):
    """Change the song range / aspect ratio / shot pacing of an existing MV; the page then redoes the shot design."""
    p = proj(pid)
    if jobs_for(pid):
        raise HTTPException(409, "this MV has a job running or queued: wait until it finishes")
    new = {k: v for k, v in {"range": rng, "aspect": aspect, "pacing": pacing}.items() if v is not None}
    _check_opts(new)
    p.update(lambda s: s.__setitem__("opts", {**engine.DEFAULT_OPTS, **(s.get("opts") or {}), **new}))
    return {"opts": ENGINE.opts(p)}


@app.get("/api/projects/{pid}")
def project(pid: str, log_lines: int = 200):
    p = proj(pid)
    st = p.load()
    shots = p.jload("shots/shots.json", [])
    fidx = p.jload("shots/frames/index.json", {})
    cidx = p.jload("clips/index.json", {})
    for s in shots:
        s["frame_file"] = fidx.get(s["id"], {}).get("chosen")
        s["clip_file"] = cidx.get(s["id"], {}).get("chosen")
        s["frame_versions"] = [v["file"] for v in fidx.get(s["id"], {}).get("versions", [])]
        s["clip_versions"] = [v["file"] for v in cidx.get(s["id"], {}).get("versions", [])]
        s["edit"] = {k: v for k, v in st["overrides"].get(s["id"], {}).items() if k in engine.SHOT_EDIT_KEYS}
        s["qc_frame"] = st["qc"]["frames"].get(s["id"])
        s["qc_clip"] = st["qc"]["clips"].get(s["id"])
    refs = {}
    members = (p.jload("shots/members.json") or {}).get("members", {})
    in_cast = {(c.get("from", {}).get("project"), c["name"]): c["id"] for c in cast.list_cast()}
    for name, m in members.items():
        refs[name] = {"cands": sorted(f.name for f in (p.dir / "shots/refs").glob(f"{name}_cand*.png")),
                      "chosen": st["refs"].get(name),
                      "cast_id": m.get("cast_id") or in_cast.get((pid, name))}
    rows = {r["first_bar"]: r for r in p.jload("shots/design_rows.json", [])}
    for s in shots:   # start/end state chain from the shot design (older designs have none)
        r = rows.get(s["bars"][0]) or {}
        s["prev_state"], s["end_state"] = r.get("prev_state"), r.get("end_state")
    log = (p.dir / "agent.log")
    tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-log_lines:] if log.exists() else []
    is_vj = ENGINE.is_vj(p)
    return {"state": st, "shots": shots, "refs": refs, "log": tail,
            "labels": engine.VJ_LABELS if is_vj else engine.LABELS,
            "vj": {"plan": p.jload("shots/vj_plan.json"), "templates": vj.TEMPLATES, "cameras": list(vj.CAMERAS),
                   "hero_envs": list(vj.HERO_ENVS), "hero_motions": list(vj.HERO_MOTIONS), "materials": list(vj.MATERIALS),
                   "hero_acts": list(vj.HERO_ACTS), "trail_shapes": list(vj.TRAIL_SHAPES), "room_labels": vj.ROOM_LABELS,
                   "own_scenes": list(vj.OWN_KEYS), "room_every": list(vj.ROOM_EVERY),
                   "light": _vj_light(p),
                   "portrait_desc": vj.PORTRAIT_DESC, "max_leads": vj.MAX_LEADS, "switch_bars": list(vj.SWITCH_BARS), "lead_layouts": list(vj.LEAD_LAYOUTS), "orbit_n": list(vj.ORBIT_N),
                   "hero": ENGINE.vj_hero(p) if is_vj else None, "busy": bool(jobs_for(pid)),
                   "sections": [{k: x.get(k) for k in ("index", "name", "start", "end")}
                                for x in (p.jload("analysis/beats.json") or {}).get("sections", [])],
                   "bars": [[b["index"], b["start"], b["section_index"]]
                            for b in (p.jload("analysis/beats.json") or {}).get("bars", [])]} if is_vj else None,
            "montage": {"cuts": len(p.jload("shots/montage.json", []) or []), "counts": list(montage.COUNTS),
                        "accents": list(montage.ACCENTS), "clip": montage.CLIP_SECONDS,
                        "range": ENGINE.bar_range(p) if (p.dir / "analysis/beats.json").exists() else None,
                        "seconds": round(sum(e["seconds"] for e in p.jload("shots/montage.json", []) or []), 1),
                        "bars": _montage_bars(p), **_montage_cut_info(p)}
            if ENGINE.is_montage(p) else None,
            "stages": engine.STAGES,
            "has_audio": (p.dir / "audio/song.wav").exists(),
            "plate": (p.dir / "shots/plates/stage.png").exists(),
            "plates": [f"shots/plates/{k}.png" for k in ENGINE.locations(p) if (p.dir / f"shots/plates/{k}.png").exists()]
            if st.get("concept") else [],
            "opts": ENGINE.opts(p), "post": ENGINE.post(p),
            "sections": [dict({k: x.get(k) for k in ("index", "name", "start", "end")},
                              rounds=engine.Engine.split_phrases(sum(1 for b in (p.jload("analysis/beats.json") or {}).get("bars", [])
                                                                     if b.get("section_index") == x.get("index") and b["end"] - b["start"] > 0.2)))
                         for x in (p.jload("analysis/beats.json") or {}).get("sections", [])]}


@app.post("/api/projects/{pid}/delete")
def project_delete(pid: str):
    if not re.fullmatch(r"[\w-]{1,80}", pid):
        raise HTTPException(400, "bad project id")
    p = proj(pid)
    if jobs_for(pid):
        raise HTTPException(409, "this MV has a job running or queued: stop it first")
    return {"ok": True, "trash": to_trash("projects", p.dir, pid)}


@app.post("/api/projects/{pid}/approve/{stage}")
def approve(pid: str, stage: str):
    proj(pid)
    ENGINE.approve(pid, stage)
    return {"ok": True}


@app.post("/api/projects/{pid}/run/{stage}")
def run(pid: str, stage: str):
    proj(pid)
    if stage not in engine.STAGES:
        raise HTTPException(400, "unknown stage")
    ENGINE.submit(pid, stage)
    return {"ok": True}


@app.post("/api/projects/{pid}/mode")
def mode(pid: str, mode: str = Body(..., embed=True)):
    p = proj(pid)
    p.update(lambda s: s.__setitem__("mode", mode))
    return {"ok": True}


ACTIONS = {"regen_music", "regen_concept", "regen_refs", "regen_design", "regen_frame", "regen_clip", "assemble",
           "suno_download", "use_song", "animatic", "qc"}


# ---------- storyboard editor (board)
def _board_ctx(p):
    st = p.load()
    if not st.get("concept") or not (p.dir / "shots/design_rows.json").exists():
        raise HTTPException(409, "no storyboard yet: run the shot design step first")
    lights = {l["key"]: l["description"] for l in st["concept"]["lights"]}
    members = (p.jload("shots/members.json") or {}).get("members", {})
    return st, lights, members


@app.get("/api/projects/{pid}/board")
def board(pid: str):
    p = proj(pid)
    st, lights, members = _board_ctx(p)
    beats = p.jload("analysis/beats.json")
    lyr = design.bar_lyrics(beats, p.dir)
    shots = {tuple(s["bars"]): s for s in p.jload("shots/shots.json", [])}
    fidx, cidx = p.jload("shots/frames/index.json", {}), p.jload("clips/index.json", {})
    rows = p.jload("shots/design_rows.json", [])
    for r in rows:
        s = shots.get((r["first_bar"], r["last_bar"])) or {}
        r["sid"] = s.get("id")
        r["frame_file"] = fidx.get(s.get("id"), {}).get("chosen")
        r["clip_file"] = cidx.get(s.get("id"), {}).get("chosen")
    secs = beats["sections"]
    locs = ENGINE.locations(p)
    return {"rows": rows, "lights": lights, "members": list(members), "opts": ENGINE.opts(p),
            "locations": locs if len(locs) > 1 else {}, "range": ENGINE.bar_range(p, beats),
            "bars": [{"i": b["index"], "start": round(b["start"], 3), "end": round(b["end"], 3),
                      "section": secs[b["section_index"]]["name"], "vocal": b["vocal"],
                      "energy": round(b["energy"], 2), "lyric": lyr.get(b["index"], "")} for b in beats["bars"]],
            "proposal": st.get("board_proposal"), "animatic": st.get("animatic"),
            "busy": bool(jobs_for(pid))}


@app.post("/api/projects/{pid}/board")
def board_save(pid: str, rows: list[dict] = Body(..., embed=True)):
    p = proj(pid)
    st, lights, members = _board_ctx(p)
    locs = list(ENGINE.locations(p))
    locs = locs if len(locs) > 1 else None
    try:
        clean = [design.clean_board_row(r, lights, members, locs) for r in rows]
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, str(e))
    beats = p.jload("analysis/beats.json")
    fixed, errors = design.validate(clean, beats, list(members), ENGINE.bar_range(p, beats), locs)
    if errors:
        raise HTTPException(400, "; ".join(errors[:8]))
    ENGINE.submit(pid, "apply_board", rows=clean)
    return {"ok": True, "changed": len(design.diff_rows(p.jload("shots/design_rows.json", []), fixed))}


@app.post("/api/projects/{pid}/montage")
def montage_save(pid: str, characters: list = Body(..., embed=True)):
    """Character montage: save the edited character list; changed characters get new frames / clips."""
    p = proj(pid)
    if not ENGINE.is_montage(p):
        raise HTTPException(400, "not a character montage")
    if not (p.dir / "analysis/beats.json").exists():
        raise HTTPException(400, "analyse the song first")
    chars = montage.clean_chars(characters)
    if not chars:
        raise HTTPException(400, "the montage needs at least one character")
    for c in chars:
        if c.get("cast") and not _cast_ok(c["cast"]):
            raise HTTPException(400, "unknown cast member")
    ENGINE.submit(pid, "montage_save", characters=chars)
    return {"ok": True}


def _montage_bars(p):
    beats = p.jload("analysis/beats.json") or {}
    names = {s["index"]: s["name"] for s in beats.get("sections", [])}
    return [[b["index"], round(b["start"], 2), names.get(b.get("section_index"), "")] for b in beats.get("bars", [])]


def _montage_cut_info(p):
    """Per-section cut settings and the current cut, for the page's cut editor."""
    beats = p.jload("analysis/beats.json")
    if not beats:
        return {}
    cut = (p.load().get("montage") or {}).get("cut") or {}
    keys = {s["id"]: s.get("key") for s in ENGINE.shots(p)}
    return {"plan": montage.section_plan(beats, ENGINE.bar_range(p, beats), cut),
            "timeline": [[keys.get(e["id"]) or e["id"], e["start"], e["seconds"], bool(e.get("hold"))]
                         for e in p.jload("shots/montage.json", []) or []],
            "every": list(montage.EVERY)}


@app.post("/api/projects/{pid}/montage/cut")
def montage_cut(pid: str, sections: dict = Body(..., embed=True)):
    """Character montage: per-section cut density / speed-up / pinned character. Only the cut is redone (a few
    seconds, no GPU), so it runs here instead of waiting in the GPU queue; the final cut goes back to pending."""
    p = proj(pid)
    if not ENGINE.is_montage(p):
        raise HTTPException(400, "not a character montage")
    if jobs_for(pid):
        raise HTTPException(409, "this MV has a job running or queued: wait until it finishes")
    beats = p.jload("analysis/beats.json")
    if not beats:
        raise HTTPException(400, "analyse the song first")
    cut = montage.clean_cut(sections, beats["sections"])
    keys = {s.get("key") for s in ENGINE.shots(p)}
    for v in cut.values():
        if v.get("pin") and v["pin"] not in keys:
            raise HTTPException(400, "unknown character")
    p.update(lambda st: st.__setitem__("montage", {**(st.get("montage") or {}), "cut": cut}))
    ENGINE.task_montage_recut(p)
    return {"ok": True, "cuts": len(p.jload("shots/montage.json", []) or [])}


@app.post("/api/projects/{pid}/montage/opts")
def montage_opts(pid: str, rng: str | dict | None = Body(None, alias="range"), aspect: str | None = Body(None)):
    """Character montage: new song range (only the cut changes) and / or aspect ratio (pictures made again)."""
    p = proj(pid)
    if not ENGINE.is_montage(p):
        raise HTTPException(400, "not a character montage")
    if jobs_for(pid):
        raise HTTPException(409, "this MV has a job running or queued: wait until it finishes")
    new = {k: v for k, v in {"range": rng, "aspect": aspect}.items() if v is not None}
    _check_opts(new)
    reframe = "aspect" in new and new["aspect"] != ENGINE.opts(p)["aspect"]
    p.update(lambda s: s.__setitem__("opts", {**engine.DEFAULT_OPTS, **(s.get("opts") or {}), **new}))
    ENGINE.submit(pid, "montage_recut", reframe=reframe)
    return {"opts": ENGINE.opts(p), "reframe": reframe}


def _vj_light(p):
    """What the page needs for the light show's lighting settings, and how many light pictures are still to paint."""
    sp = p.jload("shots/vj.json") or {}
    missing, total = vj.light_pictures(sp, p.dir) if sp.get("sections") else (0, 0)
    return {"defaults": vj.LIGHT_DEFAULT, "symbols": list(vj.LIGHT_SYMBOLS), "layouts": list(vj.LIGHT_LAYOUTS),
            "missing": missing, "total": total, "paint_s": vj.LIGHT_PAINT_S}


@app.post("/api/projects/{pid}/vj")
def vj_save(pid: str, plan: dict = Body(..., embed=True)):
    """VJ mode: save the edited plan (rows over the bar grid); preview / render / cut become out of date."""
    p = proj(pid)
    if not ENGINE.is_vj(p):
        raise HTTPException(400, "not a VJ project")
    beats = p.jload("analysis/beats.json")
    if not beats:
        raise HTTPException(400, "analyse the song first")
    rows = plan.get("rows")
    if not isinstance(rows, list) or not rows or len(rows) > 200:
        raise HTTPException(400, "the plan needs rows")
    try:
        rows = [vj.clean_row(r) for r in rows]
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(400, f"bad row: {e}")
    ENGINE.submit(pid, "vj_save", plan={"idea": str(plan.get("idea") or "")[:500], "hero": vj.clean_hero(plan.get("hero")),
                                        "background": plan.get("background"), "rows": rows,
                                        **({"kind": plan["kind"]} if plan.get("kind") in (vj.LIGHTSHOW, vj.PORTRAIT) else {}),
                                        **({"portraits": [x for x in plan["portraits"] if isinstance(x, dict)][:vj.MAX_LEADS]}
                                           if isinstance(plan.get("portraits"), list) else {}),
                                        **({"backdrop": bd} if (bd := vj.clean_backdrop(plan.get("backdrop"))) else {}),
                                        **({"lighting": li} if (li := vj.clean_light(plan.get("lighting"))) else {})})
    return {"ok": True}


@app.post("/api/projects/{pid}/vj/light_try")
def vj_light_try(pid: str, bar: int = Body(...), lighting: dict = Body(...), light: dict | None = Body(None)):
    """8 seconds of the light show from `bar` with these settings (saved or not); light: that part's own ones."""
    p = proj(pid)
    plan = p.jload("shots/vj_plan.json") if ENGINE.is_vj(p) else None
    if not plan or plan.get("kind") != vj.LIGHTSHOW:
        raise HTTPException(400, "no light show plan yet")
    row = next((r for r in plan["rows"] if r["first_bar"] <= bar <= r["last_bar"]), None)
    if not row or row["template"] != vj.LIGHTSHOW:
        raise HTTPException(400, "that part is not a light show scene")
    lighting = vj.clean_light(lighting)
    if lighting["engine"] == "mesh":
        raise HTTPException(400, "samples work with the painted lights only")
    ENGINE.submit(pid, "vj_light_try", bar=bar, lighting=lighting, row_light=vj.clean_light(light, row=True))
    return {"ok": True}


@app.post("/api/projects/{pid}/vj/chat")
def vj_chat(pid: str, message: str = Body(..., embed=True)):
    p = proj(pid)
    if not ENGINE.is_vj(p) or not p.jload("shots/vj_plan.json"):
        raise HTTPException(400, "no VJ plan yet")
    message = message.strip()[:2000]
    if not message:
        raise HTTPException(400, "empty request")
    if not brain.ready("design"):
        raise HTTPException(400, "no model for the design task (settings)")
    ENGINE.submit(pid, "vj_revise", message=message)
    return {"ok": True}


@app.post("/api/projects/{pid}/vj/backdrop")
def vj_backdrop(pid: str, prompt: str = Body(""), idea: str = Body(""), room: str = Body(""),
                add: bool = Body(False), remove: bool = Body(False)):
    """A new room for the light show: the prompt as written, or (idea) the model writes one from the user's words.
    With room (verse / chorus / ... / s2-s6): only that part's variant of the room, or that scene. add: one more
    scene (prompt and idea may be empty); remove: drop the scene `room`."""
    p = proj(pid)
    if not ENGINE.is_vj(p) or not p.jload("shots/vj_plan.json"):
        raise HTTPException(400, "no VJ plan yet")
    prompt, idea = (prompt or "").strip()[:800], (idea or "").strip()[:1000]
    vs = (p.jload("shots/vj_plan.json").get("backdrop") or {}).get("variants") or {}
    if add and all(k in vs for k in vj.OWN_KEYS):
        raise HTTPException(400, f"at most {len(vj.OWN_KEYS) + 1} scenes")
    if remove and (room not in vj.OWN_KEYS or room not in vs):
        raise HTTPException(400, "only an added scene can be removed")
    if not prompt and not idea and not add and not remove:
        raise HTTPException(400, "write the room prompt or an idea")
    if room and not vj.ROOM_KEY.match(room):
        raise HTTPException(400, "bad room")
    ENGINE.submit(pid, "vj_backdrop", prompt=prompt or None, idea=idea or None, room=room or None, add=add,
                  remove=remove)
    return {"ok": True}


def _cast_ok(cid):
    try:
        return bool(cast.get(cid)) and cast.ref_path(cid).exists()
    except ValueError:
        return False


@app.post("/api/projects/{pid}/vj/portrait")
def vj_portrait(pid: str, key: str = Body(""), prompt: str = Body(""), idea: str = Body(""),
                cast_id: str | None = Body(None), reseed: bool = Body(False), remove: bool = Body(False)):
    """One pulse-portrait lead (key a-d; no key = add a new one): the prompt as written, the model's from the user's
    words, another cast member ("" = none), the same prompt with the next seed (reseed), or remove it."""
    p = proj(pid)
    plan = p.jload("shots/vj_plan.json") if ENGINE.is_vj(p) else None
    if not plan:
        raise HTTPException(400, "no VJ plan yet")
    leads = vj.clean_leads(plan)
    if key and key not in {x["key"] for x in leads}:
        raise HTTPException(400, "unknown lead")
    if not key and len(leads) >= vj.MAX_LEADS:
        raise HTTPException(400, f"at most {vj.MAX_LEADS} leads")
    if remove and (not key or len(leads) < 2):
        raise HTTPException(400, "the last lead cannot be removed")
    prompt, idea = (prompt or "").strip()[:800], (idea or "").strip()[:1000]
    if cast_id and not _cast_ok(cast_id):
        raise HTTPException(400, "unknown cast member")
    if key and not (prompt or idea or reseed or remove or cast_id is not None):
        raise HTTPException(400, "write the lead prompt or an idea")
    ENGINE.submit(pid, "vj_portrait", key=key or None, prompt=prompt or None, idea=idea or None, cast_id=cast_id,
                  reseed=reseed, remove=remove)
    return {"ok": True}


@app.post("/api/projects/{pid}/vj/props")
def vj_props(pid: str, props: list = Body([], embed=True)):
    """The light show's moving object ([{text: "bell", motion: swing|sway|pulse}], empty = nothing moves)."""
    p = proj(pid)
    plan = p.jload("shots/vj_plan.json") if ENGINE.is_vj(p) else None
    if not plan or not (plan.get("backdrop") or {}).get("prompt"):
        raise HTTPException(400, "no light show room yet")
    ENGINE.submit(pid, "vj_props", props=vj.clean_props(props))
    return {"ok": True}


@app.post("/api/projects/{pid}/vj/scene")
def vj_scene(pid: str, idea: str = Body(...), message: str = Body("")):
    """Rebuild one custom scene (the model composes it again, optionally changed as asked) with new test frames."""
    p = proj(pid)
    plan = p.jload("shots/vj_plan.json")
    if not ENGINE.is_vj(p) or not plan:
        raise HTTPException(400, "no VJ plan yet")
    if not any(r.get("custom_idea") == idea for r in plan.get("rows") or []):
        raise HTTPException(400, "no custom row with this idea: save the plan first")
    if not brain.ready("design"):
        raise HTTPException(400, "no model for the design task (settings)")
    ENGINE.submit(pid, "vj_scene", idea=idea, message=(message or "").strip()[:1000] or None)
    return {"ok": True}


@app.post("/api/projects/{pid}/board/chat")
def board_chat(pid: str, message: str = Body(..., embed=True)):
    p = proj(pid)
    _board_ctx(p)
    message = message.strip()[:2000]
    if not message:
        raise HTTPException(400, "empty request")
    if not brain.ready("design"):
        raise HTTPException(409, "no model for the shot design: set a Claude key or choose the local model")
    ENGINE.submit(pid, "board_chat", message=message)
    return {"ok": True}


@app.post("/api/projects/{pid}/choose")
def choose_version(pid: str, kind: str = Body(...), sid: str = Body(...), file: str = Body(...)):
    """Pick which generated version of a first frame / clip a shot uses (every version is kept)."""
    p = proj(pid)
    rel = {"frames": "shots/frames/index.json", "clips": "clips/index.json"}.get(kind)
    if not rel:
        raise HTTPException(400, "kind must be frames or clips")
    if jobs_for(pid):   # gen_frames/gen_videos/board_apply rewrite index.json from their own copy
        raise HTTPException(409, "this MV has a job running or queued: wait until it finishes")
    with p.lock:
        idx = p.jload(rel, {})
        if sid not in idx or file not in [v["file"] for v in idx[sid].get("versions", [])]:
            raise HTTPException(400, "unknown shot or version")
        idx[sid]["chosen"] = file
        (p.dir / rel).write_text(json.dumps(idx, indent=1, ensure_ascii=False), encoding="utf-8")
    p.update(lambda s: s["qc"][kind].pop(sid, None))   # the QC result was for the other version
    return {"ok": True}


@app.post("/api/projects/{pid}/shot_edit")
def shot_edit(pid: str, sid: str = Body(...), offset: float | None = Body(None), trans: str | None = Body(None)):
    """Per-shot editing for the cut: start offset into the clip (seconds) and the transition into the shot."""
    p = proj(pid)
    if trans is not None and trans not in ("cut", "flash", "dip", "fade", "slant"):
        raise HTTPException(400, "unknown transition")

    def f(s):
        e = s["overrides"].setdefault(sid, {})
        if offset is not None:
            e["offset"] = max(0.0, min(float(offset), 5.0))
        if trans is not None:
            e["trans"] = trans
    p.update(f)
    return {"ok": True}


@app.post("/api/projects/{pid}/post")
def set_post(pid: str, post: dict = Body(..., embed=True)):
    """Post-production settings used by the next cut (captions, music-driven effects, grade, upscale)."""
    p = proj(pid)
    cap, fx = post.get("captions") or {}, post.get("fx") or {}
    clean = {"captions": {"on": bool(cap.get("on")), "style": cap.get("style", "classic")},
             "fx": {"pulse": max(0.0, min(float(fx.get("pulse") or 0), 1.0)),
                    "punch": max(0.0, min(float(fx.get("punch") or 0), 1.0)), "where": fx.get("where", "all")},
             "grade": post.get("grade", "none"), "harmony": post.get("harmony", "off"),
             "harmony_motion": post.get("harmony_motion", "off"), "upscale": (post.get("upscale") if post.get("upscale") in ("off", "1080", "2k", "2k_hq")
                         else "1080" if post.get("upscale") is True else "off"),
             "mirror": post.get("mirror", "off"), "split": post.get("split", "off"), "slant": post.get("slant", "off"),
             "title": {"on": bool((post.get("title") or {}).get("on")),
                       "text": str((post.get("title") or {}).get("text") or "")[:80],
                       "lines": [str(x)[:120] for x in ((post.get("title") or {}).get("lines") or [])][:3],
                       "when": (post.get("title") or {}).get("when") or "always"},
             "split_secs": sorted({int(i) for i in (post.get("split_secs") or []) if str(i).isdigit()}),
             "split_times": max(0, min(int(post.get("split_times") or 0), 32)),
             "split_n": {str(int(k)): max(0, min(int(v or 0), 32)) for k, v in (post.get("split_n") or {}).items()
                         if str(k).isdigit()}}
    if clean["captions"]["style"] not in ("classic", "bold", "minimal") or clean["fx"]["where"] not in \
            ("all", "chorus", "high") or clean["grade"] not in ("none", "warm", "cool", "tealorange", "bw", "silver",
                                                                 "vintage", "contrast") \
            or clean["harmony"] not in engine.HARMONY or clean["harmony_motion"] not in engine.HARMONY or clean["mirror"] not in engine.MIRRORS or clean["split"] not in engine.SPLITS \
            or clean["slant"] not in engine.SLANTS or clean["title"]["when"] not in ("always", "start"):
        raise HTTPException(400, "unknown post-production option")
    p.update(lambda s: s.__setitem__("post", clean))
    return {"post": clean}


@app.post("/api/projects/{pid}/board/discard")
def board_discard(pid: str):
    p = proj(pid)
    p.update(lambda s: s.pop("board_proposal", None))
    return {"ok": True}


@app.post("/api/projects/{pid}/action")
def action(pid: str, task: str = Body(...), sid: str | None = Body(None), prompt: str | None = Body(None),
           motion: str | None = Body(None), clip_id: str | None = Body(None), confirm: bool = Body(False),
           song_id: str | None = Body(None)):
    proj(pid)
    if task not in ACTIONS:
        raise HTTPException(400, "unknown action")
    if task == "use_song" and not song_obj(song_id).has_audio():
        raise HTTPException(400, "that song has no audio yet")
    if task == "suno_download" and not re.fullmatch(r"[0-9a-fA-F-]{8,64}", clip_id or ""):
        raise HTTPException(400, "bad clip id")
    kw = {k: v for k, v in {"sid": sid, "prompt": prompt, "motion": motion, "clip_id": clip_id,
                            "confirm": confirm, "song_id": song_id}.items() if v}
    if task == "qc":
        kw = {"kind": "frames" if sid == "frames" else "clips"}
    ENGINE.submit(pid, task, **kw)
    return {"ok": True}


@app.post("/api/projects/{pid}/concept")
def edit_concept(pid: str, concept: dict = Body(..., embed=True)):
    p = proj(pid)
    p.update(lambda s: s.__setitem__("concept", concept))
    ENGINE.write_concept_files(p)
    return {"ok": True}


@app.post("/api/projects/{pid}/pick_ref")
def pick_ref(pid: str, name: str = Body(...), k: int = Body(...)):
    p = proj(pid)
    ENGINE.pick_ref(p, name, k)
    return {"ok": True}


# ---------- local LLM (Unsloth Studio) instead of Claude, per task

@app.get("/api/llm")
def llm_get():
    return {"config": llm_local.public_cfg(), "status": llm_local.status(), "tasks": llm_local.TASKS}


@app.post("/api/llm")
def llm_save(config: dict = Body(..., embed=True)):
    try:
        return {"config": llm_local.save_cfg(config)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/llm/models")
def llm_models():
    try:
        return llm_local.models()
    except RuntimeError as e:
        raise HTTPException(502, str(e))


def _gpu_free():
    if ENGINE.current:
        raise HTTPException(409, "a GPU job is running: try again when the queue is idle")


@app.post("/api/llm/test")
def llm_test():
    _gpu_free()   # loading the model stops ComfyUI
    try:
        return llm_local.test()
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.post("/api/llm/unload")
def llm_unload():
    _gpu_free()
    cfg = llm_local.load_cfg()
    try:
        return llm_local._req("/v1/unload", {"model_path": cfg["model"], "force_cancel_active": True}, timeout=120)
    except RuntimeError as e:
        raise HTTPException(502, str(e))


# ---------- video remakes: an uploaded video redrawn in another style / with a cast member (webagent/remake.py)

def _remake(rid):
    try:
        r = remake.get(rid)
    except ValueError:
        raise HTTPException(400, "bad remake id")
    if not r:
        raise HTTPException(404, "no such remake")
    return r


def _remake_idle(rid):
    if jobs_for(f"remake:{rid}"):
        raise HTTPException(409, "this video already has a job in the GPU queue")


@app.get("/api/remakes")
def remake_list():
    return {"remakes": remake.list_remakes(),
            "styles": [{"id": k, "name": v[0]} for k, v in remake.STYLES.items()],
            "max_seconds": remake.MAX_SECONDS}


@app.get("/api/remakes/{rid}")
def remake_one(rid: str):
    r = _remake(rid)
    r["log"] = remake.log_tail(rid)
    r["busy"] = bool(jobs_for(f"remake:{rid}"))
    return r


@app.post("/api/remakes/new")
async def remake_new(request: Request, name: str = "video.mp4", title: str = "", mode: str = "style",
                     style: str = "", style_text: str = "", engine_: str = Query("scail", alias="engine"),
                     cast_id: str = "", target: str = "", start: float = 0, end: float = 0):
    """The video file is the request body. Saved as remakes/<id>/source.<ext>, then the prep job is queued."""
    ext = Path(name).suffix.lower()
    if ext not in remake.VIDEO_EXT:
        raise HTTPException(400, "upload a video file (mp4 / mov / webm / mkv / m4v / avi)")
    if mode == "replace" and not _cast_ok(cast_id):
        raise HTTPException(400, "pick a character from the cast library")
    r = remake.create(title or Path(name).stem, ext, {"mode": mode, "style": style, "style_text": style_text,
                                                       "engine": engine_, "cast_id": cast_id, "target": target,
                                                       "start": start, "end": end})
    size = 0
    try:
        with open(remake.source_path(r), "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 2 * 1024 ** 3:
                    raise HTTPException(413, "video too large (2 GB max)")
                f.write(chunk)
        if not size:
            raise HTTPException(400, "no video")
    except BaseException:
        remake.delete(r["id"])
        raise
    ENGINE.submit(f"remake:{r['id']}", "prep")
    return r


@app.post("/api/remakes/{rid}/edit")
def remake_edit(rid: str, opts: dict = Body(...)):
    """Change style / character / range / prompt. A new range or engine re-preps; a new look makes new keyframes."""
    r = _remake(rid)
    _remake_idle(rid)
    o = remake.clean_opts({**r, **{k: v for k, v in opts.items() if k != "prompt"}})
    if o["mode"] == "replace" and not _cast_ok(o["cast_id"]):
        raise HTTPException(400, "pick a character from the cast library")
    reprep = (o["start"], o["end"], o["engine"]) != (r["start"], r["end"], r["engine"])
    relook = any(o[k] != r.get(k) for k in ("style", "style_text", "cast_id", "target", "mode"))
    j = remake.Job(rid)
    prompt = (opts.get("prompt") or "").strip()[:2000] if "prompt" in opts else r.get("prompt", "")
    if relook and "prompt" not in opts:
        prompt = ""   # written again from the new look
    j.set(**o, prompt=prompt)
    if reprep:
        j.set(status="queued", msg="", stage="prep")
        ENGINE.submit(f"remake:{rid}", "prep")
    elif relook and o["engine"] == "ltx":
        j.set(status="queued", msg="", stage="keys")
        ENGINE.submit(f"remake:{rid}", "keys")
    elif relook and o["engine"] == "scail":
        j.set(status="queued", msg="", stage="prep")
        ENGINE.submit(f"remake:{rid}", "prep")
    return remake.get(rid)


@app.post("/api/remakes/{rid}/keys")
def remake_keys(rid: str, more: bool = Body(False, embed=True)):
    r = _remake(rid)
    _remake_idle(rid)
    if r["engine"] != "ltx" or not r.get("meta"):
        raise HTTPException(400, "no keyframes for this video")
    remake.Job(rid).set(status="queued", msg="", stage="keys")
    ENGINE.submit(f"remake:{rid}", "keys", more=more)
    return {"ok": True}


@app.post("/api/remakes/{rid}/pick")
def remake_pick(rid: str, k: int = Body(..., embed=True)):
    r = _remake(rid)
    _remake_idle(rid)
    if k not in r["keys"]:
        raise HTTPException(400, "no such keyframe")
    return remake.Job(rid).set(key=k, status="ready" if r["status"] in ("pick", "ready", "done", "error") else r["status"])


@app.post("/api/remakes/{rid}/render")
def remake_render(rid: str):
    r = _remake(rid)
    _remake_idle(rid)
    if not r.get("meta"):
        raise HTTPException(400, "the video is not prepared yet")
    if r["engine"] == "ltx" and r.get("key") is None:
        raise HTTPException(400, "pick a keyframe first")
    remake.Job(rid).set(status="queued", msg="", stage="render")
    ENGINE.submit(f"remake:{rid}", "render")
    return {"ok": True}


@app.post("/api/remakes/{rid}/delete")
def remake_delete(rid: str):
    _remake(rid)
    _remake_idle(rid)
    remake.delete(rid)
    return {"ok": True}


@app.get("/remakefiles/{rid}/{path:path}")
def remake_file(rid: str, path: str):
    _remake(rid)
    d = remake._dir(rid).resolve()
    f = (d / path).resolve()
    if d not in f.parents or not f.is_file() or f.suffix.lower() not in (".png", ".jpg", ".mp4", ".m4a"):
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


# ---------- cast library (members reused across MVs)

@app.get("/api/cast")
def cast_list(drafts: bool = False):
    return cast.list_cast(drafts)


# ---- making a character on its own (no MV needed): describe -> the model writes the look -> 4 portraits -> pick
def _draft(cid):
    try:
        c = cast.get(cid)
    except ValueError:
        raise HTTPException(400, "bad cast id")
    if not c:
        raise HTTPException(404, "no such character")
    return c


@app.post("/api/cast/new")
def cast_new(desc: str = Body(""), category: str = Body("human"), render: str | None = Body(None),
             name: str = Body("")):
    if not desc.strip():
        raise HTTPException(400, "describe the character first")
    try:
        c = cast.create_draft(desc[:2000], category, render, name[:40])
    except ValueError as e:
        raise HTTPException(400, str(e))
    ENGINE.submit(f"cast:{c['id']}", "gen")
    return c


@app.post("/api/cast/new_image")
async def cast_new_image(request: Request, category: str = "human", render: str = "orig", name: str = "",
                         desc: str = ""):
    """A character designed from the user's own picture (raw image bytes in the body): the model describes it,
    Qwen edit redraws it as 3 reference portraits, and the picture itself is candidate 0."""
    import io
    buf, size = io.BytesIO(), 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 25 * 1024 * 1024:
            raise HTTPException(413, "picture too large (25 MB max)")
        buf.write(chunk)
    if not size:
        raise HTTPException(400, "no picture")
    buf.seek(0)
    try:
        c = cast.create_draft(desc[:2000], category, render, name[:40], image=buf)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ENGINE.submit(f"cast:{c['id']}", "gen")
    return c


@app.post("/api/cast/{cid}/regen")
def cast_regen(cid: str, new_look: bool = Body(False), name: str | None = Body(None), look: str | None = Body(None),
               render: str | None = Body(None), desc: str | None = Body(None)):
    """Portraits again: with the edited look (look=...), or with a new look written from the description."""
    c = _draft(cid)
    if not c.get("status"):
        raise HTTPException(400, "this character is already finished")
    if jobs_for(f"cast:{cid}"):
        raise HTTPException(409, "this character is already being made")
    cast.edit_draft(cid, name=name, look=look, render=render, desc=desc)
    cast.Draft(cid).set(status="queued", msg="")
    ENGINE.submit(f"cast:{cid}", "gen", new_look=new_look)
    return {"ok": True}


@app.post("/api/cast/{cid}/pick")
def cast_pick(cid: str, k: int = Body(..., embed=True), name: str | None = Body(None)):
    c = _draft(cid)
    if jobs_for(f"cast:{cid}"):
        raise HTTPException(409, "wait until the portraits are ready")
    if name is not None:
        cast.edit_draft(cid, name=name)
    if any(x["name"] == (name or c.get("name")) for x in cast.list_cast()):
        raise HTTPException(400, "the cast already has a character with this name")
    try:
        c = cast.pick(cid, k)
    except ValueError as e:
        raise HTTPException(400, str(e))
    cast.clear_views(cid)
    cast.Draft(cid).set(view_status="queued")
    ENGINE.submit(f"cast:{cid}", "views")   # side + back views right away (about 2 minutes on the GPU)
    return c


@app.post("/api/cast/{cid}/views")
def cast_views(cid: str):
    """(Re)make the side and back views of a finished member."""
    c = _draft(cid)
    if c.get("status") or not cast.ref_path(cid).exists():
        raise HTTPException(400, "pick a portrait first")
    if jobs_for(f"cast:{cid}"):
        raise HTTPException(409, "this character already has a job in the GPU queue")
    cast.Draft(cid).set(view_status="queued", view_msg="")
    ENGINE.submit(f"cast:{cid}", "views")
    return {"ok": True}


@app.post("/api/cast/{cid}/view")
def cast_choose_view(cid: str, view: str = Body(...), k: int = Body(...)):
    _draft(cid)
    if jobs_for(f"cast:{cid}"):
        raise HTTPException(409, "wait until the views are ready")
    try:
        return cast.choose_view(cid, view, k)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/castfiles/{cid}/view/{view}/{k}.png")
def cast_view_file(cid: str, view: str, k: int):
    try:
        f = cast.view_cand_path(cid, view, k)
    except ValueError:
        raise HTTPException(400, "bad cast id or view")
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/castfiles/{cid}/cand/{k}.png")
def cast_cand(cid: str, k: int):
    try:
        f = cast.cand_path(cid, k)
    except ValueError:
        raise HTTPException(400, "bad cast id")
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/api/cast/categories")
def cast_categories():
    return list(cast.CATEGORIES)


@app.post("/api/cast/save")
def cast_save(pid: str = Body(...), name: str = Body(...)):
    """Save a project member with a chosen reference portrait to the cast library."""
    p = proj(pid)
    st = p.load()
    m = next((m for m in (st.get("concept") or {}).get("members", []) if m["name"] == name), None)
    ref = p.dir / f"shots/refs/{name}.png"
    if not m or not st["refs"].get(name) or not ref.exists():
        raise HTTPException(400, "choose a reference portrait for this member first")
    m = dict(m)
    m.update({k: v for k, v in ((p.jload("shots/members.json") or {}).get("members", {}).get(name) or {}).items()
              if k in cast.FIELDS})   # the edited look in members.json wins
    m["name"] = name
    c = cast.save_from_project(pid, st["title"], m, ref, style=(st.get("opts") or {}).get("style"))
    if not any(cast.view_path(c["id"], v).exists() for v in cast.VIEW_NAMES) and not jobs_for(f"cast:{c['id']}"):
        cast.Draft(c["id"]).set(view_status="queued", view_msg="")
        ENGINE.submit(f"cast:{c['id']}", "views")   # side + back views for side-profile / from-behind shots
    return c


@app.post("/api/cast/{cid}/category")
def cast_category(cid: str, category: str = Body(..., embed=True)):
    try:
        return cast.set_category(cid, category)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/cast/{cid}/delete")
def cast_delete(cid: str):
    try:
        d = cast.ref_path(cid).parent
    except ValueError:
        raise HTTPException(400, "bad cast id")
    if not (d / "cast.json").exists():
        raise HTTPException(404, "no such cast member")
    if jobs_for(f"cast:{cid}"):
        raise HTTPException(409, "this character is being made; wait or stop the task first")
    return {"ok": True, "trash": to_trash("cast", d, cid)}


@app.get("/castfiles/{cid}/ref.png")
def cast_ref(cid: str):
    try:
        f = cast.ref_path(cid)
    except ValueError:
        raise HTTPException(400, "bad cast id")
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


# ---------- ComfyUI workflows (library + per-project choice)

@app.get("/api/workflows")
def wf_library():
    return {"roles": workflows.roles(), "library": workflows.library()}


@app.post("/api/workflows/inspect")
def wf_inspect(role: str = Body(...), workflow: dict = Body(...)):
    if role not in workflows.wb.ROLES:
        raise HTTPException(400, "unknown role")
    return workflows.inspect(workflow, role)


@app.get("/api/workflows/{lib_id}")
def wf_get(lib_id: str):
    try:
        e = workflows.entry(lib_id)
    except KeyError:
        raise HTTPException(404, "no such workflow")
    return {"entry": e, **workflows.inspect(workflows.workflow_of(e), e["role"])}


@app.post("/api/workflows/save")
def wf_save(name: str = Body(...), role: str = Body(...), bind: dict = Body(...), workflow: dict | None = Body(None),
            fixed: dict | None = Body(None), fps: float = Body(24), frame_multiple: int = Body(1), id: str | None = Body(None)):
    if workflow is None:
        if not id or id.startswith("builtin:"):
            raise HTTPException(400, "workflow JSON required")
        workflow = workflows.workflow_of(workflows.entry(id))
    try:
        return workflows.save(name, role, workflow, bind, fixed, fps, frame_multiple,
                              None if (id or "").startswith("builtin:") else id)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/workflows/remove")
def wf_remove(id: str = Body(..., embed=True)):
    if id.startswith("builtin:"):
        raise HTTPException(400, "built-in workflows cannot be removed")
    workflows.remove(id)
    return {"ok": True}


@app.get("/api/projects/{pid}/workflows")
def wf_project(pid: str):
    return workflows.project_selection(proj(pid).dir)


@app.post("/api/projects/{pid}/workflows")
def wf_project_set(pid: str, role: str = Body(...), id: str = Body(...)):
    p = proj(pid)
    try:
        workflows.set_project_role(p.dir, role, id)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    p.log(f"workflow: {role} -> {workflows.entry(id)['name']}")
    return workflows.project_selection(p.dir)


# ---------- 3D model library (VJ custom scenes)

@app.get("/api/vj/models")
def vj_models():
    return models.list_models(drafts=True)


@app.post("/api/vj/models/generate")
def vj_model_generate(idea: str = Body(...), name: str = Body("")):
    """A 3D model from a sentence: 4 candidate pictures first (about 2 minutes), then the user picks one."""
    if not idea.strip():
        raise HTTPException(400, "describe the model first")
    m = models.create_draft(idea, name)
    ENGINE.submit(f"model:{m['id']}", "images")
    return m


def _model_draft(mid):
    m = models.get(mid, drafts=True)
    if not m or not m.get("status"):
        raise HTTPException(404, "no such model draft")
    if jobs_for(f"model:{mid}"):
        raise HTTPException(409, "this model is already being made")
    return m


@app.post("/api/vj/models/{mid}/regen")
def vj_model_regen(mid: str, prompt: str | None = Body(None), idea: str | None = Body(None)):
    """New candidate pictures: with the edited picture prompt, or a new prompt written from the (edited) idea."""
    _model_draft(mid)
    d = models.Draft(mid)
    if idea is not None and idea.strip():
        d.set(idea=idea.strip()[:1000], prompt="")
    elif prompt is not None and prompt.strip():
        d.set(prompt=prompt.strip()[:1500])
    d.set(status="queued", msg="")
    ENGINE.submit(f"model:{mid}", "images")
    return {"ok": True}


@app.post("/api/vj/models/{mid}/pick")
def vj_model_pick(mid: str, k: int = Body(..., embed=True)):
    """Turn candidate k into a 3D model with TRELLIS 2 (8-11 minutes on the GPU)."""
    _model_draft(mid)
    if not models.cand_path(mid, k).is_file():
        raise HTTPException(400, "no such picture")
    models.Draft(mid).set(status="queued", stage="mesh", msg="", picked=k)
    ENGINE.submit(f"model:{mid}", "mesh", k=k)
    return {"ok": True}


@app.get("/modelfiles/{mid}/cand/{k}.png")
def vj_model_cand(mid: str, k: int):
    if not models.get(mid, drafts=True) or not models.cand_path(mid, k).is_file():
        raise HTTPException(404)
    return FileResponse(models.cand_path(mid, k), headers={"Cache-Control": "no-cache"})


@app.post("/api/vj/models/upload")
async def vj_model_upload(request: Request, name: str = "model.glb"):
    ext = Path(name).suffix.lower()
    if ext not in models.EXT or ext == ".gltf":
        raise HTTPException(400, f"unsupported model type {ext or '(none)'}: use .glb, .fbx, .obj, .stl or .ply")
    tmp = models.MODELS / f"_upload_{time.strftime('%Y%m%d_%H%M%S')}{ext}"
    models.MODELS.mkdir(exist_ok=True)
    size = 0
    with open(tmp, "wb") as fh:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 500 * 1024 * 1024:
                fh.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, "file too large (500 MB max)")
            fh.write(chunk)
    m = models.add_file(name, tmp)
    models.thumbnail_async(m["id"])
    ENGINE.submit(f"model:{m['id']}", "rig")   # eyes / mouth for the lead's performance in VJ
    return m


@app.post("/api/vj/models/{mid}")
def vj_model_edit(mid: str, name: str = Body(None), desc: str = Body(None), yaw: int = Body(None)):
    old = models.get(mid, drafts=True)
    if not old:
        raise HTTPException(404, "no such model")
    m = models.update(mid, name, desc, yaw)
    if yaw is not None and yaw % 360 != old.get("yaw", 0):
        models.thumbnail_async(mid)
        if not old.get("status") and not jobs_for(f"model:{mid}"):
            ENGINE.submit(f"model:{mid}", "rig")   # the marks were made on the old front view
    return m


@app.post("/api/vj/models/{mid}/rig")
def vj_model_rig(mid: str, rig: dict | None = Body(None), auto: bool = Body(False)):
    """Eyes / mouth of a model: auto = the vision model marks them again (GPU queue); rig = marks set on the page
    ({eyes: [[x, y], ...], mouth: [x, y] | null}, fractions of the front view)."""
    m = models.get(mid)
    if not m:
        raise HTTPException(404, "no such model")
    if auto:
        if jobs_for(f"model:{mid}"):
            raise HTTPException(409, "this model is busy")
        models.Draft(mid).set(rig_status="queued", rig_msg="")
        ENGINE.submit(f"model:{mid}", "rig")
        return {"ok": True}
    if rig is None:
        raise HTTPException(400, "send rig or auto")
    return models.set_rig(mid, {**rig, "auto": False})


@app.get("/modelfiles/{mid}/front.jpg")
def vj_model_front(mid: str):
    if not models.get(mid) or not models.front_path(mid).is_file():
        raise HTTPException(404)
    return FileResponse(models.front_path(mid), headers={"Cache-Control": "no-cache"})


@app.post("/api/vj/models/{mid}/delete")
def vj_model_delete(mid: str):
    if jobs_for(f"model:{mid}"):
        raise HTTPException(409, "this model is being made: stop the job first")
    try:
        models.delete(mid)
    except KeyError:
        raise HTTPException(404, "no such model")
    return {"ok": True}


@app.get("/modelfiles/{mid}/thumb.jpg")
def vj_model_thumb(mid: str):
    if not models.get(mid) or not (models.MODELS / mid / "thumb.jpg").is_file():
        raise HTTPException(404)
    return FileResponse(models.MODELS / mid / "thumb.jpg", headers={"Cache-Control": "no-cache"})


@app.get("/api/projects/{pid}/banner.jpg")
def project_banner(pid: str):
    """The library card picture: a frame of the newest cut (made on first request, cached in output/banner.jpg)."""
    p = proj(pid)
    f = engine.banner(p.dir)
    if not f:
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/files/{pid}/{path:path}")
def files(pid: str, path: str):
    p = proj(pid)
    f = (p.dir / path).resolve()
    if p.dir.resolve() not in f.parents or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)


# ---------- song source: local YuE2 / Suno / uploaded file

@app.post("/api/projects/{pid}/music_source")
def music_source(pid: str, source: str = Body(..., embed=True)):
    p = proj(pid)
    if source not in engine.MUSIC_SOURCES:
        raise HTTPException(400, "unknown music source")
    p.update(lambda s: s["music"].__setitem__("source", source))
    p.log(f"music: source -> {source}")
    return {"ok": True}


AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"}


@app.post("/api/projects/{pid}/upload_audio")
async def upload_audio(pid: str, request: Request, name: str = "song.mp3"):
    p = proj(pid)
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if ext not in AUDIO_EXT:
        raise HTTPException(400, f"unsupported audio type {ext or '(none)'}")
    safe = (re.sub(r"[^\w.-]+", "_", stem).strip("._") or "song")[:60] + ext
    d = p.dir / "music" / f"upload_{time.strftime('%Y%m%d_%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    size = 0
    with open(d / safe, "wb") as fh:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 300 * 1024 * 1024:
                raise HTTPException(413, "file too large (300 MB max)")
            fh.write(chunk)
    rel = (d / safe).relative_to(p.dir).as_posix()
    p.log(f"music: uploaded {name} ({size // 1024} KB)")
    ENGINE.submit(pid, "import_audio", path=rel)
    return {"ok": True, "path": rel}


_suno_cache = {"t": 0, "data": None}


@app.get("/api/suno")
def suno_status(refresh: bool = False):
    if not suno_api.signed_in():
        return {"signed_in": False}
    if refresh or time.time() - _suno_cache["t"] > 30 or not _suno_cache["data"]:
        try:
            u = suno_api.call("account-usage")
            a = u.get("suno_account", {})
            _suno_cache["data"] = {"plan": (a.get("plan") or {}).get("name"), "credits": a.get("credits_remaining"),
                                   "download_credits": a.get("download_credits_remaining"),
                                   "models": u.get("allowed_models")}
            _suno_cache["t"] = time.time()
        except suno_api.SunoError as e:
            if e.data.get("reason") == "not_signed_in":
                return {"signed_in": False, "error": str(e)}
            return {"signed_in": True, "error": str(e)}
    return dict(_suno_cache["data"], signed_in=True)


@app.get("/api/suno/login")
def suno_login():
    try:
        return {"url": suno_api.login_url(suno_api.REDIRECTS[0])}
    except suno_api.SunoError as e:
        raise HTTPException(502, str(e))


@app.get("/api/suno/callback", response_class=HTMLResponse)
def suno_callback(code: str = None, state: str = None, error: str = None):
    page = ("<!doctype html><meta charset=utf-8><body style='font:16px sans-serif;background:#0e0f14;color:#e6e7ee;"
            "padding:40px'><p>{}</p><script>setTimeout(()=>window.close(),1500)</script>")
    if error or not code:
        return page.format(f"Suno 登录未完成 / Suno sign-in not completed: {error or 'no code'}")
    try:
        suno_api.finish_login(code, state)
    except suno_api.SunoError as e:
        return page.format(f"Suno 登录失败 / Suno sign-in failed: {e}")
    _suno_cache["t"] = 0
    return page.format("已登录 Suno，可以关闭此页 / Signed in to Suno - you can close this tab.")


@app.post("/api/suno/logout")
def suno_logout():
    suno_api.logout()
    _suno_cache["data"] = None
    return {"ok": True}


# ---------- publishing (YouTube): sign-in, listing text, thumbnail, Shorts cut, upload
_CB_PAGE = ("<!doctype html><meta charset=utf-8><body style='font:16px sans-serif;background:#0e0f14;color:#e6e7ee;"
            "padding:40px'><p>{}</p><script>setTimeout(()=>window.close(),1500)</script>")


@app.get("/api/youtube")
def youtube_status():
    return youtube_api.status()


@app.post("/api/youtube/client")
def youtube_client(client: dict = Body(..., embed=True)):
    """The OAuth client file the user downloaded from Google Cloud Console (stored in .youtube/, git-ignored)."""
    try:
        youtube_api.save_client(client)
    except youtube_api.YTError as e:
        raise HTTPException(400, str(e))
    return youtube_api.status()


@app.get("/api/youtube/login")
def youtube_login():
    try:
        return {"url": youtube_api.login_url(youtube_api.REDIRECTS[0])}
    except youtube_api.YTError as e:
        raise HTTPException(400, str(e))


@app.get("/api/youtube/callback", response_class=HTMLResponse)
def youtube_callback(code: str = None, state: str = None, error: str = None):
    if error or not code:
        return _CB_PAGE.format(f"YouTube 登录未完成 / YouTube sign-in not completed: {error or 'no code'}")
    try:
        youtube_api.finish_login(code, state)
    except youtube_api.YTError as e:
        return _CB_PAGE.format(f"YouTube 登录失败 / YouTube sign-in failed: {e}")
    return _CB_PAGE.format("已登录 YouTube，可以关闭此页 / Signed in to YouTube - you can close this tab.")


@app.post("/api/youtube/logout")
def youtube_logout():
    youtube_api.logout()
    return {"ok": True}


@app.get("/api/projects/{pid}/publish")
def publish_get(pid: str):
    p = proj(pid)
    return {"publish": publish.state(p), "rights": publish.rights(p), "busy": publish.busy(pid),
            "final": p.load().get("final"), "aspect": ENGINE.opts(p)["aspect"], "platforms": publish.public_specs()}


@app.post("/api/projects/{pid}/publish/prepare")
def publish_prepare(pid: str, regen_text: bool = Body(True), platform: str = Body("youtube")):
    p = proj(pid)
    if not p.load().get("final"):
        raise HTTPException(400, "no final cut yet: assemble the MV first")
    if platform != "youtube" and platform not in publish.PLATFORMS:
        raise HTTPException(400, "unknown platform")
    try:
        if platform == "youtube":
            publish.start(p, "prepare", lambda p: publish.prepare(ENGINE, p, regen_text))
        else:
            publish.start(p, "prepare_" + platform, lambda p: publish.prepare_platform(ENGINE, p, platform, regen_text))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/projects/{pid}/publish/meta")
def publish_meta(pid: str, kind: str = Body("video"), meta: dict = Body(...), platform: str = Body("youtube")):
    p = proj(pid)
    if platform != "youtube":
        if platform not in publish.PLATFORMS:
            raise HTTPException(400, "unknown platform")
        clean = publish.clean_pf_meta(platform, meta)
        if not clean["title"] and not clean["description"]:
            raise HTTPException(400, "the text is empty")
        publish._set_pf(p, platform, meta=clean)
        return {"meta": clean}
    if kind not in ("video", "shorts"):
        raise HTTPException(400, "kind must be video or shorts")
    clean = {"title": str(meta.get("title") or "").strip()[:100],
             "description": str(meta.get("description") or "")[:5000],
             "tags": [str(t).strip().lstrip("#")[:100] for t in (meta.get("tags") or []) if str(t).strip()][:40],
             "language": str(meta.get("language") or "")[:20],
             "privacy": meta.get("privacy") if meta.get("privacy") in ("private", "unlisted", "public") else "private",
             "made_for_kids": bool(meta.get("made_for_kids", False))}
    if not clean["title"]:
        raise HTTPException(400, "the title is empty")
    key = "shorts_meta" if kind == "shorts" else "meta"
    p.update(lambda st: st.setdefault("publish", {}).__setitem__(key, clean))
    return {key: clean}


@app.post("/api/projects/{pid}/publish/record")
def publish_record(pid: str, kind: str = Body("video"), url: str = Body(...), platform: str = Body("youtube")):
    """Manual mode: the user uploaded on the platform themselves and pastes the link here."""
    p = proj(pid)
    if platform != "youtube":
        if platform not in publish.PLATFORMS or kind not in ("video", "vertical"):
            raise HTTPException(400, "unknown platform or kind")
        u = url.strip()
        if not re.fullmatch(r"https?://\S{4,500}", u):
            raise HTTPException(400, "paste the post link (starting with https://)")
        meta = ((p.load().get("publish") or {}).get("pf") or {}).get(platform, {}).get("meta") or {}
        rec = {"platform": platform, "kind": kind, "url": u, "manual": True, "title": meta.get("title"), "t": time.time()}
        p.update(lambda st: st.setdefault("publish", {}).setdefault("uploads", []).append(rec))
        p.log(f"publish: recorded {platform} post {u} ({kind})")
        return rec
    if kind not in ("video", "shorts"):
        raise HTTPException(400, "kind must be video or shorts")
    m = re.fullmatch(r"https://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([\w-]{11})\S*", url.strip())
    if not m:
        raise HTTPException(400, "paste a YouTube video link (youtu.be/..., youtube.com/watch?v=... or /shorts/...)")
    st = p.load()
    meta = (st.get("publish") or {}).get("shorts_meta" if kind == "shorts" else "meta") or {}
    rec = {"platform": "youtube", "kind": kind, "id": m.group(1), "url": f"https://youtu.be/{m.group(1)}",
           "manual": True, "title": meta.get("title"), "t": time.time()}
    p.update(lambda st: st.setdefault("publish", {}).setdefault("uploads", []).append(rec))
    p.log(f"publish: recorded manual upload {rec['url']} ({kind})")
    return rec


@app.post("/api/projects/{pid}/publish/upload")
def publish_upload(pid: str, kind: str = Body(...), confirm_rights: bool = Body(False)):
    """Started by the user's click on Upload (with the rights box ticked); nothing uploads on its own."""
    p = proj(pid)
    if kind not in ("video", "shorts"):
        raise HTTPException(400, "kind must be video or shorts")
    if not confirm_rights:
        raise HTTPException(400, "confirm that you own the rights to the music and the pictures first")
    if not youtube_api.signed_in():
        raise HTTPException(400, "sign in to YouTube first (Settings)")
    try:
        publish.start(p, "upload_" + kind, lambda p: publish.upload(p, kind))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


# ---------- music studio (song library, independent of MV projects)

def song_obj(sid):
    try:
        so = studio.Song(sid)
    except ValueError:
        raise HTTPException(400, "bad song id")
    if not so.exists():
        raise HTTPException(404, "no such song")
    return so


def song_busy(sid):
    jobs = ([ENGINE.current] if ENGINE.current else []) + ENGINE.queued()
    return any(j[0] == f"song:{sid}" for j in jobs)


# ---------------------------------------------------------------- music categories
# Built-in list (data/genres_builtin.json). Spotify's own categories were dropped from the UI: since Feb 2026 Spotify
# returns 403 on /browse/categories for Development Mode apps. scripts/spotify_genres.py still works from the CLI.


def genre_obj(gid):
    if not gid:
        return None
    g = next((c for c in spotify_genres.all_categories() if c["id"] == gid), None)
    if not g:
        raise HTTPException(400, "unknown category")
    return {k: g.get(k) for k in ("id", "name", "name_zh", "style", "source")}


@app.get("/api/genres")
def genres():
    return {"categories": spotify_genres.all_categories()}


@app.get("/api/song_options")
def song_options():
    return {"options": studio.OPTIONS, "yue": {k: list(v) for k, v in studio.YUE_CHOICES.items()},
            "yue_defaults": studio.YUE_DEFAULTS, "ace": studio.ACE_CHOICES, "ace_defaults": studio.ACE_DEFAULTS}


@app.get("/api/songs")
def songs():
    return studio.list_songs()


@app.post("/api/songs")
def song_create(brief: str = Body(""), engine_: str = Body("yue2", alias="engine"), title: str = Body(""),
                style: str = Body(""), lyrics: str = Body(""), instrumental: bool = Body(False),
                genre: str = Body(""), draft: bool | None = Body(None)):
    if engine_ not in studio.GEN_ENGINES:
        raise HTTPException(400, "engine must be yue2, ace or suno")
    g = genre_obj(genre)
    if draft is None:
        draft = bool(brief.strip()) and not lyrics.strip()
    if g and not draft and not style.strip():   # blank song: start from the category's style tags
        style = g.get("style") or ""
    so = studio.create_song(title, brief, engine_, style, lyrics, instrumental, g)
    if draft:   # otherwise a blank song for the user's own lyrics
        so.set(status="drafting")
        ENGINE.submit(f"song:{so.id}", "draft")
    return {"id": so.id}


@app.get("/api/songs/{sid}")
def song_get(sid: str, log_lines: int = 120):
    so = song_obj(sid)
    log = so.dir / "song.log"
    tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-log_lines:] if log.exists() else []
    used_by = [p["id"] for p in engine.list_projects()
               if (engine.Project(p["id"]).load()["music"].get("song_id") == sid)]
    jobs = ([ENGINE.current] if ENGINE.current else []) + ENGINE.queued()
    return {"state": so.load(), "has_audio": so.has_audio(), "log": tail, "busy": song_busy(sid),
            "cover_busy": (f"song:{sid}", "cover") in jobs, "has_cover": (so.dir / "cover.png").exists(),
            "used_by": used_by}


@app.post("/api/songs/{sid}")
def song_edit(sid: str, title: str | None = Body(None), style: str | None = Body(None), lyrics: str | None = Body(None),
              engine_: str | None = Body(None, alias="engine"), brief: str | None = Body(None), instrumental: bool | None = Body(None),
              genre: str | None = Body(None), settings: dict | None = Body(None), yue: dict | None = Body(None),
              style_custom: bool | None = Body(None), seed: int | None = Body(None), suno_pick: str | None = Body(None),
              remix_via: str | None = Body(None), ace: dict | None = Body(None), ace_take: str | None = Body(None)):
    so = song_obj(sid)
    if remix_via is not None:   # sample remix made locally, or a Suno cover; the style is written anew for it
        if remix_via not in ("local", "suno") or not so.load().get("remix"):
            raise HTTPException(400, "bad remix_via")
        if so.load()["remix"].get("via", "local") != remix_via:
            so.update(lambda st: (st["remix"].__setitem__("via", remix_via), st.__setitem__("style", "")))
    if suno_pick is not None:   # the Suno take the user chose (to download on suno.com and import)
        if suno_pick and not re.fullmatch(r"[0-9a-fA-F-]{8,64}", suno_pick):
            raise HTTPException(400, "bad clip id")
        so.update(lambda st: (st.get("suno") or {}).__setitem__("pick", suno_pick or None))
    if genre is not None:
        so.set(genre=genre_obj(genre))
    if settings is not None:
        so.set(settings=studio.clean_settings(settings))
    if yue is not None:
        so.set(yue=studio.clean_yue(yue))
    if ace is not None:
        so.set(ace=studio.clean_ace(ace))
    if ace_take is not None:   # another ACE take of the last generation becomes the current song (a file copy)
        if song_busy(sid):
            raise HTTPException(409, "this song has a job running or queued")
        try:
            ENGINE.song_ace_take(so, ace_take)
        except ValueError as e:
            raise HTTPException(400, str(e))
    if style_custom is not None:
        so.set(style_custom=style_custom)
    if seed is not None:
        if not 0 <= seed < 2**31:
            raise HTTPException(400, "seed must be 0 .. 2147483647")
        so.set(seed=seed)
    if engine_ is not None and engine_ not in studio.GEN_ENGINES:
        raise HTTPException(400, "engine must be yue2, ace or suno")
    kw = {k: v for k, v in {"title": title, "style": style, "lyrics": lyrics, "engine": engine_,
                            "brief": brief, "instrumental": instrumental}.items() if v is not None}
    so.set(**kw)
    return {"ok": True}


@app.post("/api/songs/{sid}/delete")
def song_delete(sid: str):
    so = song_obj(sid)
    if song_busy(sid):
        raise HTTPException(409, "this song has a job running or queued: stop it first")
    # MV projects keep their own copy of the audio/score, so they still work without the library song
    return {"ok": True, "trash": to_trash("songs", so.dir, sid)}


@app.post("/api/songs/{sid}/run")
def song_run(sid: str, task: str = Body(...), clip_id: str | None = Body(None), confirm: bool = Body(False),
             new_seed: bool = Body(False), prompt: str | None = Body(None)):
    so = song_obj(sid)
    if song_busy(sid):
        raise HTTPException(409, "this song already has a job running or queued")
    if task == "draft":
        st = so.load()
        if not st["brief"].strip() and not st.get("genre"):
            raise HTTPException(400, "the song has no brief or category")
        so.set(status="drafting", msg="")
        ENGINE.submit(f"song:{sid}", "draft")
    elif task == "generate":
        if so.load()["engine"] not in studio.GEN_ENGINES:
            raise HTTPException(400, "choose YuE2, ACE Music or Suno first")
        ENGINE.submit(f"song:{sid}", "generate", new_seed=new_seed)
    elif task == "cover":   # (re)make the cover art; prompt = the user's own image prompt (else Claude writes one)
        if prompt is not None and len(prompt) > 2000:
            raise HTTPException(400, "prompt too long")
        so.set(cover_error=None)
        ENGINE.submit(f"song:{sid}", "cover", prompt=(prompt or "").strip() or None)
    elif task == "remix":   # the remix feature was withdrawn (2026-12): its songs stay playable, nothing new is made
        raise HTTPException(410, "Remix has been withdrawn")
        if not (so.load().get("remix") or {}).get("source"):
            raise HTTPException(400, "this song is not a remix")
        so.set(status="generating", msg="")
        ENGINE.submit(f"song:{sid}", "remix", new_seed=new_seed)
    elif task == "suno_download":
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", clip_id or ""):
            raise HTTPException(400, "bad clip id")
        ENGINE.submit(f"song:{sid}", "suno_download", clip_id=clip_id, confirm=confirm)
    else:
        raise HTTPException(400, "unknown task")
    so.log(f"queued: {task}")
    return {"ok": True}


async def _save_upload(request, so, name):
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    safe = (re.sub(r"[^\w.-]+", "_", stem).strip("._") or "song")[:60] + ext
    d = so.dir / "music" / f"upload_{time.strftime('%Y%m%d_%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    size = 0
    with open(d / safe, "wb") as fh:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 300 * 1024 * 1024:
                raise HTTPException(413, "file too large (300 MB max)")
            fh.write(chunk)
    so.log(f"uploaded {name} ({size // 1024} KB)")
    return (d / safe).relative_to(so.dir).as_posix()


@app.post("/api/songs/{sid}/import")
async def song_import_into(sid: str, request: Request, name: str = "song.mp3", clip_id: str = None):
    """Audio for an existing song, e.g. the Suno take the user picked and downloaded on suno.com themselves."""
    so = song_obj(sid)
    if Path(name).suffix.lower() not in AUDIO_EXT:
        raise HTTPException(400, f"unsupported audio type {Path(name).suffix or '(none)'}")
    if clip_id and not re.fullmatch(r"[0-9a-fA-F-]{8,64}", clip_id):
        raise HTTPException(400, "bad clip id")
    if song_busy(sid):
        raise HTTPException(409, "this song already has a job running or queued")
    path = await _save_upload(request, so, name)
    so.set(status="generating", msg="", needs=None)
    ENGINE.submit(f"song:{sid}", "import", path=path, clip_id=clip_id)
    return {"ok": True}


@app.post("/api/song_import")
async def song_import(request: Request, name: str = "song.mp3", title: str = ""):
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if ext not in AUDIO_EXT:
        raise HTTPException(400, f"unsupported audio type {ext or '(none)'}")
    so = studio.create_song(title or stem, "", "upload")
    safe = (re.sub(r"[^\w.-]+", "_", stem).strip("._") or "song")[:60] + ext
    d = so.dir / "music" / f"upload_{time.strftime('%Y%m%d_%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    size = 0
    with open(d / safe, "wb") as fh:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 300 * 1024 * 1024:
                raise HTTPException(413, "file too large (300 MB max)")
            fh.write(chunk)
    so.set(status="generating", msg="")
    so.log(f"uploaded {name} ({size // 1024} KB)")
    ENGINE.submit(f"song:{so.id}", "import", path=(d / safe).relative_to(so.dir).as_posix())
    return {"id": so.id}


@app.post("/api/song_remix")
async def song_remix(request: Request, name: str = "song.mp3", brief: str = "", genre: str = "", via: str = "local"):
    """A sample remix of the uploaded recording: vocal samples cut from it over a new backing (scripts/remix.py).
    brief / genre: what the new backing should sound like (a model turns them into style tags)."""
    raise HTTPException(410, "Remix has been withdrawn")   # withdrawn 2026-12: the results were too poor
    if Path(name).suffix.lower() not in AUDIO_EXT:
        raise HTTPException(400, f"unsupported audio type {Path(name).suffix or '(none)'}")
    if via not in ("local", "suno"):
        raise HTTPException(400, "via must be local or suno")
    so = studio.create_song(f"{Path(name).stem} (Remix)"[:80], brief[:2000], "remix", genre=genre_obj(genre))
    path = await _save_upload(request, so, name)
    so.set(remix={"source": path, "via": via}, status="generating", msg="")
    ENGINE.submit(f"song:{so.id}", "remix")
    return {"id": so.id}


@app.get("/songfiles/{sid}/{path:path}")
def song_files(sid: str, path: str):
    so = song_obj(sid)
    f = (so.dir / path).resolve()
    if so.dir.resolve() not in f.parents or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)
