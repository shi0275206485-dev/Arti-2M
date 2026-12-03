"""Local LLM backend: Unsloth Studio (Windows, llama.cpp under the hood) or Ollama (macOS) via their HTTP APIs.

Backends (cfg["backend"]): "unsloth" (default on Windows) talks to Studio's OpenAI-compatible API plus its
undocumented /v1/load, /v1/unload, /v1/status; "ollama" (default on macOS, Apple Silicon) uses Ollama's native API:
/api/chat with `format` = JSON schema, `options.num_ctx`, base64 `images`; loads with an empty /api/generate and
unloads with keep_alive 0; /api/ps says what is loaded. Everything below the backend switch is shared.

brain._call() routes each task (song / cover / concept / design / pick / qc) either to Claude or here, as chosen
on the settings page. Studio runs on the same 16GB GPU as ComfyUI and YuE2, so the model is loaded only when a
local task needs it and unloaded again before ComfyUI / YuE2 start (engine calls release()); Studio's
/v1/load and /v1/unload routes do this without restarting Studio.

Config: .llm/unsloth.json (local only, git-ignored; holds the Studio API key created under Settings -> API).

Autostart: when the server is not running, ensure_loaded() starts it detached so it outlives the web server.
Studio: `<studio>/bin/unsloth.cmd studio --api-only -H <host> -p <port>` (as the desktop app does), output in
logs/unsloth_studio.log. Ollama: `ollama serve` with OLLAMA_HOST=<host>:<port>, output in logs/ollama.log.
The launcher is cfg["launch"] or found under the usual install folders / on PATH.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG_FILE = ROOT / ".llm" / "unsloth.json"
TASKS = ["song", "cover", "concept", "design", "pick", "qc", "publish"]
BACKENDS = {"unsloth": {"name": "Unsloth Studio", "url": "http://127.0.0.1:8888"},
            "ollama": {"name": "Ollama", "url": "http://127.0.0.1:11434"}}
DEFAULT_BACKEND = "ollama" if sys.platform == "darwin" else "unsloth"
OLLAMA_KEEP = "30m"   # Ollama unloads an idle model after this (Studio keeps it until release())
DEFAULT = {"backend": DEFAULT_BACKEND, "base_url": "", "api_key": "", "model": "", "gguf_variant": "",
           "thinking": False, "unload_for_gpu": True, "context": 32768, "tasks": {t: "local" for t in TASKS},   # local first (saves Claude tokens)
           "autostart": True, "launch": ""}
LAUNCH_CANDIDATES = [r"G:\Unsloth\studio\bin\unsloth.cmd",
                     os.path.expandvars(r"%LOCALAPPDATA%\Unsloth\studio\bin\unsloth.cmd"),
                     os.path.expanduser(r"~\.unsloth\studio\bin\unsloth.cmd")]
OLLAMA_CANDIDATES = ["/opt/homebrew/bin/ollama", "/usr/local/bin/ollama",
                     "/Applications/Ollama.app/Contents/Resources/ollama",
                     os.path.expanduser("~/Applications/Ollama.app/Contents/Resources/ollama")]
STUDIO_LOG = ROOT / "logs" / "unsloth_studio.log"
OLLAMA_LOG = ROOT / "logs" / "ollama.log"

BEFORE_LOAD = None    # set by the engine: frees the GPU (stops ComfyUI) before a model is loaded
LOG = print           # set by the engine to the running job's log
_lock = threading.RLock()


class Unavailable(RuntimeError):
    """Server not running / key rejected / model failed to load: brain falls back to Claude if it can."""


class NotRunning(Unavailable):
    """Nothing listens on the server's port (autostart can fix this)."""


# ---------------------------------------------------------------- config
def load_cfg():
    cfg = json.loads(json.dumps(DEFAULT))
    if CFG_FILE.exists():
        try:
            saved = json.loads(CFG_FILE.read_text(encoding="utf-8"))
            cfg.update({k: v for k, v in saved.items() if k in DEFAULT and k != "tasks"})
            cfg["tasks"].update({k: v for k, v in (saved.get("tasks") or {}).items() if k in TASKS})
        except Exception:
            pass
    if cfg["backend"] not in BACKENDS:
        cfg["backend"] = DEFAULT_BACKEND
    cfg["base_url"] = cfg["base_url"] or BACKENDS[cfg["backend"]]["url"]
    return cfg


def name(cfg=None):
    return BACKENDS[(cfg or load_cfg())["backend"]]["name"]


def is_ollama(cfg=None):
    return (cfg or load_cfg())["backend"] == "ollama"


def save_cfg(new):
    cfg = load_cfg()
    if new.get("backend") in BACKENDS:
        cfg["backend"] = new["backend"]
    for k in ("base_url", "model", "gguf_variant"):
        if k in new:
            cfg[k] = str(new[k] or "").strip()
    url = cfg["base_url"].rstrip("/")
    url = url[:-3] if url.endswith("/v1") else url
    if not url or url in (b["url"] for b in BACKENDS.values()):   # empty or another backend's default port
        url = BACKENDS[cfg["backend"]]["url"]
    cfg["base_url"] = url
    if new.get("api_key"):            # empty = keep the stored key
        key = new["api_key"].strip()
        # HTTP headers are latin-1: a key pasted with other text (seen: Chinese characters) crashed every request
        if not key.isascii() or any(c.isspace() for c in key):
            raise ValueError("the API key must be the key alone (letters, digits, - and _), with no spaces or "
                             "other text; copy it again from the server's settings")
        cfg["api_key"] = key
    if "launch" in new:
        cfg["launch"] = str(new["launch"] or "").strip().strip('"')
    for k in ("thinking", "unload_for_gpu", "autostart"):
        if k in new:
            cfg[k] = bool(new[k])
    if new.get("context"):
        cfg["context"] = max(4096, min(262144, int(new["context"])))
    for t, v in (new.get("tasks") or {}).items():
        if t in TASKS and v in ("claude", "local"):
            cfg["tasks"][t] = v
    CFG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CFG_FILE.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return public_cfg(cfg)


def public_cfg(cfg=None):
    cfg = dict(cfg or load_cfg())
    cfg["has_key"] = bool(cfg.pop("api_key"))
    cfg["name"] = name(cfg)
    cfg["backends"] = {k: v["name"] for k, v in BACKENDS.items()}
    return cfg


def uses_local(task):
    cfg = load_cfg()
    return cfg["tasks"].get(task) == "local" and bool(cfg["model"])


def any_local():
    cfg = load_cfg()
    return bool(cfg["model"]) and "local" in cfg["tasks"].values()


# ---------------------------------------------------------------- HTTP
def _req(path, body=None, timeout=30, method=None):
    cfg = load_cfg()
    if cfg["api_key"] and not cfg["api_key"].isascii():
        raise Unavailable(f"the saved {name(cfg)} API key contains non-ASCII characters; enter it again in Settings")
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(cfg["base_url"] + path, data=data, method=method or ("POST" if data else "GET"),
                               headers={"Content-Type": "application/json",
                                        **({"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {})})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        if e.code == 401:
            raise Unavailable(f"{name(cfg)} rejected the API key"
                              + ("" if is_ollama(cfg) else " (create one under Settings -> API)")) from None
        raise RuntimeError(f"{name(cfg)} {path}: HTTP {e.code} {detail}") from None
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise NotRunning(f"{name(cfg)} not reachable at {cfg['base_url']} ({getattr(e, 'reason', e)}); "
                         f"start {name(cfg)} first") from None


# ---------------------------------------------------------------- autostart
def _hostport(cfg):
    from urllib.parse import urlparse
    u = urlparse(cfg["base_url"])
    return u.hostname or "127.0.0.1", u.port or urlparse(BACKENDS[cfg["backend"]]["url"]).port


def _listening(cfg):
    try:
        with socket.create_connection(_hostport(cfg), timeout=1):
            return True
    except OSError:
        return False


def launcher(cfg=None):
    cfg = cfg or load_cfg()
    cands = ([shutil.which("ollama")] + OLLAMA_CANDIDATES) if is_ollama(cfg) else LAUNCH_CANDIDATES
    for c in ([cfg.get("launch")] if cfg.get("launch") else []) + cands:
        if c and Path(c).is_file():
            return c
    return None


def start_server(log=None, wait=180):
    """Start the backend's API server if nothing listens on its port. Returns True when it is up."""
    cfg, log = load_cfg(), log or LOG
    if _listening(cfg):
        return True
    exe = launcher(cfg)
    if is_ollama(cfg):
        if not exe:
            raise NotRunning("Ollama is not running and the ollama command was not found; install it "
                             "(brew install ollama) or set its path in Settings")
        host, port = _hostport(cfg)
        log(f"local LLM: Ollama is not running - starting it ({exe} serve on {host}:{port})")
        OLLAMA_LOG.parent.mkdir(exist_ok=True)
        with open(OLLAMA_LOG, "ab") as out:
            subprocess.Popen([exe, "serve"], stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             env={**os.environ, "OLLAMA_HOST": f"{host}:{port}"}, start_new_session=True,
                             close_fds=True)
        return _wait_up(cfg, log, wait, OLLAMA_LOG)
    if not exe:
        raise NotRunning("Unsloth Studio is not running and its launcher (studio\\bin\\unsloth.cmd) was not found; "
                         "start it yourself or set its path in Settings")
    host, port = _hostport(cfg)
    log(f"local LLM: Unsloth Studio is not running - starting it ({exe} studio --api-only -p {port})")
    STUDIO_LOG.parent.mkdir(exist_ok=True)
    flags = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    with open(STUDIO_LOG, "ab") as out:
        subprocess.Popen(["cmd", "/c", exe, "studio", "--api-only", "-H", host, "-p", str(port)],
                         stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                         cwd=str(Path(exe).parents[1]), close_fds=True)
    return _wait_up(cfg, log, wait, STUDIO_LOG)


start_studio = start_server   # old name


def _wait_up(cfg, log, wait, logfile):
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(1 if is_ollama(cfg) else 2)
        if _listening(cfg):
            if is_ollama(cfg):   # /api/version answers at once, /api/ps only after GPU discovery (~8s on first start)
                _req("/api/ps", timeout=max(10, wait - (time.time() - t0)))
            else:
                time.sleep(3)      # the port opens a moment before the routes answer
            log(f"local LLM: {name(cfg)} started ({time.time() - t0:.0f}s)")
            return True
    raise NotRunning(f"{name(cfg)} did not start within {wait}s (see {logfile})")


def status():
    cfg = load_cfg()
    out = {"configured": bool(cfg["model"]), "model": cfg["model"], "reachable": False, "loaded": False,
           "has_key": bool(cfg["api_key"]), "backend": cfg["backend"], "name": name(cfg),
           "needs_key": not is_ollama(cfg)}
    try:
        _req("/api/version" if is_ollama(cfg) else "/api/health", timeout=3)
        out["reachable"] = True
        st = _status(cfg, timeout=5)
        out["active"] = st.get("model_identifier") or st.get("active_model")
        out["loaded"] = _is_loaded(st, cfg["model"])
        out["ok"] = True
    except Exception as e:
        out["error"] = str(e)
        out["ok"] = False
    return out


def _ctx_ok(st, cfg):
    """A model loaded from Studio's own UI often has a small window (8192 shared by 4 slots); our prompts
    (beats + rules + images) need cfg['context'] in a single slot."""
    ctx = st.get("context_length") or 0
    slots = st.get("parallel_slots") or 1
    want = min(cfg["context"], st.get("native_context_length") or cfg["context"])
    return ctx // max(1, slots) >= want or ctx == 0


def _status(cfg, timeout=10):
    """Studio's /v1/status, or the same fields built from Ollama's /api/ps."""
    if not is_ollama(cfg):
        return _req("/v1/status", timeout=timeout)
    ps = _req("/api/ps", timeout=timeout).get("models") or []
    st = {"ollama": True, "loaded": [m.get("name") or m.get("model") for m in ps],
          "active_model": (ps[0].get("name") or ps[0].get("model")) if ps else None}
    for m in ps:
        if _same_ollama(m.get("name") or m.get("model"), cfg["model"]):
            st.update(model_identifier=m.get("name") or m.get("model"), context_length=m.get("context_length") or 0,
                      size=m.get("size"), size_vram=m.get("size_vram"))
    return st


def _same_ollama(a, b):
    tag = lambda n: n if ":" in n.split("/")[-1] else n + ":latest"    # "gemma3" is "gemma3:latest"
    return bool(a and b) and tag(a) == tag(b)


def _is_loaded(st, model):
    if st.get("ollama"):
        return any(_same_ollama(n, model) for n in st.get("loaded") or [])
    names = [st.get("model_identifier"), st.get("active_model")]
    for m in st.get("loaded") or []:
        names += [m.get(k) for k in ("model_identifier", "model", "id", "active_model")] if isinstance(m, dict) else [m]
    return bool(model) and any(n and (n == model or n.split(":")[0] == model.split(":")[0]) for n in names)


def models():
    """Model ids the server knows (loaded and downloaded)."""
    if is_ollama():
        loaded = _status(load_cfg()).get("loaded") or []
        return [{"id": m["name"], "loaded": m["name"] in loaded}
                for m in _req("/api/tags", timeout=10).get("models", []) if m.get("name")]
    r = _req("/v1/models", timeout=10)
    return [{"id": m.get("id"), "loaded": m.get("loaded")} for m in r.get("data", []) if m.get("id")]


# ---------------------------------------------------------------- load / unload (shares the GPU)
def ensure_loaded(log=None):
    cfg, log = load_cfg(), log or LOG
    with _lock:
        try:
            st = _status(cfg)
        except NotRunning:
            if not cfg.get("autostart", True):
                raise
            start_server(log)
            st = _status(cfg)
        loaded = _is_loaded(st, cfg["model"])
        if loaded and _ctx_ok(st, cfg):
            return
        if BEFORE_LOAD:
            BEFORE_LOAD()
        why = (f" (reloading: context {st.get('context_length')} / {st.get('parallel_slots') or 1} slots "
               f"< {cfg['context']})") if loaded else ""
        log(f"local LLM: loading {cfg['model']} in {name(cfg)}{why}...")
        t0 = time.time()
        if is_ollama(cfg):
            return _ollama_load(cfg, log, t0)
        body = {"model_path": cfg["model"], "max_seq_length": cfg["context"], "n_parallel": 1,
                "cache_type_kv": "q8_0", "force_reload": loaded, "force_cancel_active": True}
        if cfg["gguf_variant"]:
            body["gguf_variant"] = cfg["gguf_variant"]
        try:
            _req("/v1/load", body, timeout=1800)
        except Unavailable:
            raise
        except RuntimeError as e:
            raise Unavailable(f"Unsloth Studio could not load {cfg['model']}: {e}") from None
        for _ in range(600):   # the load call usually returns when ready; poll in case it returns early
            if _is_loaded(_status(cfg), cfg["model"]):
                break
            time.sleep(2)
        else:
            raise Unavailable(f"Unsloth Studio did not finish loading {cfg['model']}")
        st = _req("/v1/status", timeout=10)
        log(f"local LLM: {cfg['model']} ready ({time.time() - t0:.0f}s, context {st.get('context_length')}, "
            f"{st.get('offloaded_layers')}/{st.get('n_layers')} layers on GPU)")


def _ollama_load(cfg, log, t0):
    """An /api/generate without a prompt loads the model with this context and keeps it for OLLAMA_KEEP."""
    try:
        _req("/api/generate", {"model": cfg["model"], "keep_alive": OLLAMA_KEEP,
                               "options": {"num_ctx": cfg["context"]}}, timeout=1800)
    except Unavailable:
        raise
    except RuntimeError as e:
        hint = f" (download it first: ollama pull {cfg['model']})" if "not found" in str(e) else ""
        raise Unavailable(f"Ollama could not load {cfg['model']}: {e}{hint}") from None
    st = _status(cfg)
    if not _is_loaded(st, cfg["model"]):
        raise Unavailable(f"Ollama did not finish loading {cfg['model']}")
    gpu = (f", {st['size_vram'] / 2**30:.1f} of {st['size'] / 2**30:.1f} GiB on GPU"
           if st.get("size") and st.get("size_vram") is not None else "")
    log(f"local LLM: {cfg['model']} ready ({time.time() - t0:.0f}s, context {st.get('context_length') or cfg['context']}{gpu})")


def unload(log=None):
    """Unload the configured model now (settings page button)."""
    cfg = load_cfg()
    with _lock:
        if is_ollama(cfg):
            st = _status(cfg, timeout=5)
            for n in st.get("loaded") or []:
                if _same_ollama(n, cfg["model"]):
                    _req("/api/generate", {"model": n, "keep_alive": 0}, timeout=120)
            return {"ok": True}
        return _req("/v1/unload", {"model_path": cfg["model"], "force_cancel_active": True}, timeout=120)


def release(log=None):
    """Unload the local model so ComfyUI / YuE2 get the GPU. Cheap no-op when local models are not used."""
    cfg = load_cfg()
    if not (any_local() and cfg["unload_for_gpu"]):
        return
    log = log or LOG
    with _lock:
        try:
            st = _status(cfg, timeout=3)
        except Exception:
            return   # server not running: nothing to free
        if not _is_loaded(st, cfg["model"]):
            return
        try:
            if is_ollama(cfg):
                _req("/api/generate", {"model": st.get("model_identifier") or cfg["model"], "keep_alive": 0},
                     timeout=120)
            else:
                _req("/v1/unload", {"model_path": st.get("model_identifier") or cfg["model"],
                                    "force_cancel_active": True}, timeout=120)
            log(f"local LLM: unloaded {cfg['model']} (GPU needed by ComfyUI / YuE2)")
        except Exception as e:
            log(f"local LLM: unload failed ({e})")


# ---------------------------------------------------------------- chat
def _content(blocks):
    """Anthropic-style content blocks (text / base64 image) -> OpenAI chat content parts."""
    out = []
    for b in blocks:
        if b["type"] == "text":
            out.append({"type": "text", "text": b["text"]})
        elif b["type"] == "image":
            s = b["source"]
            out.append({"type": "image_url", "image_url": {"url": f"data:{s['media_type']};base64,{s['data']}"}})
    return out


def _parse(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
        if start < 0:
            raise RuntimeError(f"the local model did not return JSON: {text[:300]!r}") from None
        return json.JSONDecoder().raw_decode(text[start:])[0]


def _ollama_message(blocks):
    """Ollama takes one text plus a list of images per message: mark where each image was in the text."""
    text, images = [], []
    for b in blocks:
        if b["type"] == "text":
            text.append(b["text"])
        elif b["type"] == "image":
            images.append(b["source"]["data"])
            text.append(f"[image {len(images)}]")
    msg = {"role": "user", "content": "\n".join(text)}
    if images:
        msg["images"] = images
    return msg


def _ollama_chat(cfg, system, content, schema, max_tokens):
    body = {"model": cfg["model"], "stream": False, "format": schema, "keep_alive": OLLAMA_KEEP,
            "think": bool(cfg["thinking"]),
            "options": {"num_ctx": cfg["context"], "num_predict": max_tokens, "temperature": 0.7},
            "messages": [{"role": "system", "content": system}, _ollama_message(content)]}
    with _lock:
        try:
            r = _req("/api/chat", body, timeout=3600)
        except RuntimeError as e:
            if "does not support thinking" not in str(e) or body["think"]:
                raise
            body.pop("think")   # non-thinking model: "think": false is refused, leave it out
            r = _req("/api/chat", body, timeout=3600)
    msg = r.get("message") or {}
    if r.get("done_reason") == "length":
        think = len(msg.get("thinking") or "")
        raise RuntimeError(f"the local model's answer was cut off (prompt {r.get('prompt_eval_count')} + output "
                           f"{r.get('eval_count')} tokens, max_tokens {max_tokens}, context {cfg['context']}"
                           + (f", {think} chars spent thinking" if think else "") + ")")
    return _parse(msg.get("content"))


def chat_json(system, content, schema, max_tokens=8000, log=None):
    cfg = load_cfg()
    ensure_loaded(log)
    if is_ollama(cfg):
        return _ollama_chat(cfg, system, content, schema, max_tokens)
    body = {"model": cfg["model"], "stream": False, "max_tokens": max_tokens, "temperature": 0.7,
            "enable_thinking": cfg["thinking"], "enable_tools": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": _content(content)}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "schema": schema, "strict": True}}}
    with _lock:
        r = _req("/v1/chat/completions", body, timeout=3600)
    ch = (r.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    if ch.get("finish_reason") == "length":
        u = r.get("usage") or {}
        think = len(msg.get("reasoning_content") or "")
        raise RuntimeError(f"the local model's answer was cut off (prompt {u.get('prompt_tokens')} + output "
                           f"{u.get('completion_tokens')} tokens, max_tokens {max_tokens}, context {cfg['context']}"
                           + (f", {think} chars spent thinking" if think else "") + ")")
    return _parse(msg.get("content"))


def test():
    """Tiny structured request to check the whole path (load + JSON output)."""
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
              "required": ["ok", "word"], "additionalProperties": False}
    t0 = time.time()
    r = chat_json("Answer in JSON.", [{"type": "text", "text": "Return ok=true and one English word for 'music'."}],
                  schema, max_tokens=4000 if load_cfg()["thinking"] else 300)
    cfg = load_cfg()
    st = _status(cfg)
    out = {"answer": r, "seconds": round(time.time() - t0, 1), "context": st.get("context_length")}
    if is_ollama(cfg):
        if st.get("size"):
            out["gpu"] = f"{(st.get('size_vram') or 0) / 2**30:.1f}/{st['size'] / 2**30:.1f} GiB"
    else:
        out["gpu_layers"] = f"{st.get('offloaded_layers')}/{st.get('n_layers')}"
    return out
