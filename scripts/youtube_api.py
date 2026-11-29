"""YouTube upload for the MV pipeline: Google OAuth (installed-app / loopback + PKCE) and the Data API v3
resumable upload. Everything is stored in <repo>/.youtube/ (git-ignored):

    client_secret.json   the OAuth client you download from Google Cloud Console (Desktop app or Web app)
    token.json           access + refresh token after you sign in

Setup (once): Google Cloud Console -> new project -> enable "YouTube Data API v3" -> OAuth consent screen
(External, add yourself as a test user) -> Credentials -> Create OAuth client ID -> "Desktop app" -> download
the JSON as .youtube/client_secret.json. (A "Web application" client also works if you add the redirect URI
http://127.0.0.1:8700/api/youtube/callback to it.)

Platform limits worth knowing (2026):
  * uploads from an API project that has not passed YouTube's API audit are locked to PRIVATE, whatever
    privacyStatus you ask for. Make them public in YouTube Studio, or get the project audited.
  * while the consent screen is in "Testing", Google expires the refresh token after 7 days: sign in again.
  * videos.insert has its own small daily quota (about 100 uploads/day on a default project).

    python scripts/youtube_api.py status
    python scripts/youtube_api.py login                 # opens the consent page, waits on 127.0.0.1:8701
    python scripts/youtube_api.py upload --video output/mv.mp4 --meta publish/meta.json [--thumb thumb.jpg]
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / ".youtube"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
# upload + thumbnails.set need youtube.upload; readonly is only for showing which channel is signed in
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
REDIRECTS = ["http://127.0.0.1:8700/api/youtube/callback", "http://127.0.0.1:8701/"]
CHUNK = 8 * 1024 * 1024          # resumable upload chunk (multiple of 256 KiB)
_lock = threading.Lock()
_pending = {}                     # state -> (verifier, redirect_uri)


class YTError(Exception):
    def __init__(self, msg, data=None):
        super().__init__(msg)
        self.data = data or {}


def _read(name):
    f = STORE / name
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def _write(name, data):
    STORE.mkdir(exist_ok=True)
    tmp = STORE / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(STORE / name)


def client():
    """(client_id, client_secret, kind) from .youtube/client_secret.json, or None."""
    c = _read("client_secret.json")
    if not c:
        return None
    kind = "installed" if "installed" in c else "web" if "web" in c else None
    if not kind or not c[kind].get("client_id"):
        return None
    return c[kind]["client_id"], c[kind].get("client_secret", ""), kind


def save_client(data):
    """Store a client_secret.json the user picked in the web page (validated, nothing else kept)."""
    kind = "installed" if "installed" in data else "web" if "web" in data else None
    if not kind or not isinstance(data[kind], dict) or not data[kind].get("client_id"):
        raise YTError("this is not an OAuth client file: download it from Google Cloud Console -> Credentials "
                      "-> OAuth 2.0 Client IDs (type Desktop app)")
    c = data[kind]
    if not str(c["client_id"]).endswith(".apps.googleusercontent.com"):
        raise YTError("the client_id does not look like a Google OAuth client")
    _write("client_secret.json", {kind: {k: c[k] for k in ("client_id", "client_secret", "project_id",
                                                             "redirect_uris") if k in c}})
    logout()


# ------------------------------------------------------------------ OAuth
def login_url(redirect_uri=REDIRECTS[0]):
    c = client()
    if not c:
        raise YTError("no OAuth client yet: add .youtube/client_secret.json first", {"reason": "no_client"})
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    _pending[state] = (verifier, redirect_uri)
    q = {"response_type": "code", "client_id": c[0], "redirect_uri": redirect_uri, "scope": SCOPES,
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
         "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}
    return AUTH + "?" + urllib.parse.urlencode(q)


def _save_tokens(tok):
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 3600)) - 60
    old = _read("token.json") or {}
    if "refresh_token" not in tok and "refresh_token" in old:
        tok["refresh_token"] = old["refresh_token"]
    tok.setdefault("created", old.get("created", time.time()))
    _write("token.json", tok)


def finish_login(code, state):
    if state not in _pending:
        raise YTError("unknown or expired sign-in attempt; start the sign-in again")
    verifier, redirect_uri = _pending.pop(state)
    cid, secret, _ = client()
    r = httpx.post(TOKEN, data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                                "client_id": cid, "client_secret": secret, "code_verifier": verifier}, timeout=30)
    if r.status_code >= 300:
        raise YTError(f"token exchange failed: {r.status_code} {r.text[:300]}")
    tok = r.json()
    tok["created"] = time.time()
    _save_tokens(tok)
    _read_channel(force=True)


def logout():
    for n in ("token.json", "channel.json"):
        f = STORE / n
        if f.exists():
            f.unlink()


def signed_in():
    return bool(_read("token.json"))


def _access_token():
    with _lock:
        tok = _read("token.json")
        if not tok:
            raise YTError("not signed in to YouTube", {"reason": "not_signed_in"})
        if time.time() < tok.get("expires_at", 0):
            return tok["access_token"]
        if not tok.get("refresh_token") or not client():
            raise YTError("YouTube sign-in expired; sign in again", {"reason": "not_signed_in"})
        cid, secret, _ = client()
        r = httpx.post(TOKEN, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                    "client_id": cid, "client_secret": secret}, timeout=30)
        if r.status_code >= 300:   # invalid_grant: revoked, or 7-day expiry of a "Testing" consent screen
            raise YTError(f"YouTube sign-in expired ({r.status_code}); sign in again", {"reason": "not_signed_in"})
        _save_tokens(r.json())
        return _read("token.json")["access_token"]


def _headers():
    return {"Authorization": f"Bearer {_access_token()}"}


def _err(r):
    try:
        e = r.json()["error"]
        reason = (e.get("errors") or [{}])[0].get("reason", "")
        return YTError(f"YouTube API {r.status_code}: {e.get('message', '')}", {"reason": reason, "status": r.status_code})
    except Exception:
        return YTError(f"YouTube API {r.status_code}: {r.text[:300]}", {"status": r.status_code})


def _read_channel(force=False):
    ch = _read("channel.json")
    if ch and not force:
        return ch
    r = httpx.get(f"{API}/channels", params={"part": "snippet", "mine": "true"}, headers=_headers(), timeout=30)
    if r.status_code >= 300:
        raise _err(r)
    items = r.json().get("items") or []
    ch = {"id": items[0]["id"], "title": items[0]["snippet"]["title"]} if items else {"id": None, "title": None}
    _write("channel.json", ch)
    return ch


def status():
    """{client, signed_in, channel, error} for the web page."""
    out = {"client": bool(client()), "signed_in": signed_in(), "channel": None}
    if out["signed_in"]:
        try:
            out["channel"] = _read_channel()
            _access_token()
        except YTError as e:
            out["error"] = str(e)
            if e.data.get("reason") == "not_signed_in":
                out["signed_in"] = False
    return out


# ------------------------------------------------------------------ upload
def video_body(meta):
    """videos.insert body from our meta dict; trims to YouTube's limits."""
    tags, total = [], 0
    for t in meta.get("tags") or []:
        t = str(t).replace("<", "").replace(">", "").strip()[:100]
        if t and total + len(t) + 2 <= 480:      # tags limit is 500 chars incl. separators/quotes
            tags.append(t)
            total += len(t) + 2
    title = " ".join(str(meta.get("title") or "Untitled MV").replace("<", "").replace(">", "").split())[:100]
    snippet = {"title": title, "description": str(meta.get("description") or "").replace("<", "").replace(">", "")[:5000],
               "tags": tags, "categoryId": str(meta.get("category") or "10")}         # 10 = Music
    if meta.get("language"):
        snippet["defaultLanguage"] = snippet["defaultAudioLanguage"] = meta["language"]
    st = {"privacyStatus": meta.get("privacy") if meta.get("privacy") in ("private", "unlisted", "public") else "private",
          "selfDeclaredMadeForKids": bool(meta.get("made_for_kids", False)),
          "containsSyntheticMedia": True,           # altered/synthetic content disclosure: every frame is AI-made
          "embeddable": True, "license": "youtube"}
    if meta.get("publish_at") and st["privacyStatus"] == "private":
        st["publishAt"] = meta["publish_at"]       # scheduled publish (ISO 8601), video must be private until then
    return {"snippet": snippet, "status": st}


def upload(video, meta, thumb=None, progress=print):
    """Resumable upload; returns {"id", "url", "privacy", "thumb"}. Resumes interrupted chunks in-process."""
    video = Path(video)
    size = video.stat().st_size
    body = video_body(meta)
    r = httpx.post(f"{UPLOAD}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                   headers={**_headers(), "Content-Type": "application/json; charset=UTF-8",
                            "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"},
                   json=body, timeout=60)
    if r.status_code >= 300:
        raise _err(r)
    session = r.headers["Location"]
    sent, tries, result = 0, 0, None
    with open(video, "rb") as fh:
        while result is None:
            fh.seek(sent)
            chunk = fh.read(CHUNK)
            end = sent + len(chunk) - 1
            try:
                r = httpx.put(session, content=chunk, timeout=300,
                              headers={**_headers(), "Content-Length": str(len(chunk)),
                                       "Content-Range": f"bytes {sent}-{end}/{size}"})
            except httpx.HTTPError as e:
                r, err = None, e
            if r is not None and r.status_code in (200, 201):
                result = r.json()
                break
            if r is not None and r.status_code == 308:
                rng = r.headers.get("Range")
                sent = int(rng.split("-")[1]) + 1 if rng else 0
                tries = 0
                progress(f"uploaded {sent / size * 100:.0f}% ({sent // 1048576} / {size // 1048576} MB)")
                continue
            if r is not None and r.status_code < 500 and r.status_code != 429:
                raise _err(r)
            tries += 1
            if tries > 6:
                raise YTError(f"upload kept failing: {r.status_code if r is not None else err}")
            time.sleep(min(60, 2 ** tries))
            q = httpx.put(session, headers={**_headers(), "Content-Range": f"bytes */{size}"}, timeout=60)
            if q.status_code in (200, 201):
                result = q.json()
            elif q.status_code == 308:
                rng = q.headers.get("Range")
                sent = int(rng.split("-")[1]) + 1 if rng else 0
    vid = result["id"]
    out = {"id": vid, "url": f"https://youtu.be/{vid}", "privacy": result.get("status", {}).get("privacyStatus"),
           "requested": body["status"]["privacyStatus"], "thumb": None}
    if thumb and Path(thumb).exists():
        out["thumb"] = set_thumbnail(vid, thumb)
    return out


def set_thumbnail(vid, path):
    """True, or the error text (custom thumbnails need a phone-verified channel; Shorts ignore them)."""
    data = Path(path).read_bytes()
    ctype = "image/png" if str(path).lower().endswith(".png") else "image/jpeg"
    r = httpx.post(f"{UPLOAD}/thumbnails/set", params={"videoId": vid, "uploadType": "media"},
                   headers={**_headers(), "Content-Type": ctype}, content=data, timeout=120)
    return True if r.status_code < 300 else str(_err(r))


# ------------------------------------------------------------------ CLI
def _cli_login():
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Done - you can close this tab.".encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 8701), H)
    url = login_url(REDIRECTS[1])
    print("Open this page to sign in:\n" + url)
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if "error" in got:
        sys.exit(f"sign-in not completed: {got['error']}")
    finish_login(got["code"], got["state"])
    print("signed in:", status())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "login", "logout", "upload"])
    ap.add_argument("--video")
    ap.add_argument("--meta", help="JSON: title, description, tags, privacy, language, category, publish_at")
    ap.add_argument("--thumb")
    a = ap.parse_args()
    try:
        if a.cmd == "status":
            print(json.dumps(status(), ensure_ascii=False))
        elif a.cmd == "login":
            _cli_login()
        elif a.cmd == "logout":
            logout()
        else:
            meta = json.loads(Path(a.meta).read_text(encoding="utf-8"))
            res = upload(a.video, meta, a.thumb)
            print("YT_RESULT " + json.dumps(res))
    except YTError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(3 if e.data.get("reason") in ("not_signed_in", "no_client") else 1)


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
