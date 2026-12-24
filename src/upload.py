"""Video upload page (optional, off by default).

Dispatcharr's plugin file fields only accept small config and image files, so
YuleLog serves its own page for videos of any size and format. It listens on
its own port (default 9394) and needs a Dispatcharr admin login. Uploads are
streamed straight to ``<plugin data>/videos``.
"""

import json
import logging
import os
import secrets
import shutil
import time
import urllib.parse
from http.cookies import SimpleCookie

from . import config as _config

logger = logging.getLogger(__name__)

COOKIE = "yulelog_session"
SESSION_SECS = 12 * 3600
CHUNK = 1024 * 1024
RESERVE_BYTES = 512 * 1024 * 1024        # leave this much disk free
MAX_FAILURES = 5
FAILURE_WINDOW = 300


def safe_name(name):
    name = os.path.basename(urllib.parse.unquote(str(name or ""))).strip()
    name = "".join(ch if ch.isalnum() or ch in " ._-()[]" else "_" for ch in name).strip(" .")
    if not name or name.startswith("."):
        return None
    return name[:180]


def _default_authenticate(username, password):
    """Return True for an active Dispatcharr admin."""
    from django.contrib.auth import authenticate
    user = authenticate(username=username, password=password)
    if user is None or not user.is_active:
        return False
    return bool(getattr(user, "is_superuser", False) or getattr(user, "user_level", 0) >= 10)


class UploadApp:
    def __init__(self, data_dir, authenticate=None, on_change=None):
        self.data_dir = data_dir
        self.video_dir = _config.video_dir(data_dir)
        self.authenticate = authenticate or _default_authenticate
        self.on_change = on_change
        self.sessions = {}
        self.failures = {}

    # ------------------------------------------------------------ helpers
    def _session_ok(self, environ):
        cookie = SimpleCookie(environ.get("HTTP_COOKIE", ""))
        token = cookie[COOKIE].value if COOKIE in cookie else None
        expires = self.sessions.get(token)
        if not expires or expires < time.time():
            self.sessions.pop(token, None)
            return False
        return True

    @staticmethod
    def _reply(start_response, status, body, ctype="application/json", headers=()):
        data = body if isinstance(body, bytes) else (
            json.dumps(body).encode() if ctype == "application/json" else body.encode())
        start_response(status, [("Content-Type", ctype), ("Content-Length", str(len(data))),
                                ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"),
                                ("Referrer-Policy", "no-referrer"), *headers])
        return [data]

    def _blocked(self, ip):
        now = time.time()
        hits = [t for t in self.failures.get(ip, []) if now - t < FAILURE_WINDOW]
        self.failures[ip] = hits
        return len(hits) >= MAX_FAILURES

    def videos(self):
        out = []
        for name in _config.library_videos(self.data_dir):
            try:
                out.append({"name": name, "size": os.path.getsize(os.path.join(self.video_dir, name))})
            except OSError:
                pass
        return out

    # ------------------------------------------------------------ wsgi
    def __call__(self, environ, start_response):
        try:
            return self._route(environ, start_response)
        finally:
            try:
                from django.db import close_old_connections
                close_old_connections()
            except Exception:
                pass

    def _route(self, environ, start_response):
        path = environ.get("PATH_INFO", "/")
        method = environ.get("REQUEST_METHOD", "GET")
        ip = environ.get("REMOTE_ADDR", "")
        if path in ("/", "/index.html") and method == "GET":
            return self._reply(start_response, "200 OK", PAGE, "text/html; charset=utf-8")
        if path == "/api/login" and method == "POST":
            return self._login(environ, start_response, ip)
        if not path.startswith("/api/"):
            return self._reply(start_response, "404 Not Found", {"error": "not found"})
        if not self._session_ok(environ):
            return self._reply(start_response, "401 Unauthorized", {"error": "login required"})
        if method != "GET" and environ.get("HTTP_X_YULELOG") != "1":
            return self._reply(start_response, "403 Forbidden", {"error": "missing request header"})
        if path == "/api/videos" and method == "GET":
            return self._reply(start_response, "200 OK", {"videos": self.videos()})
        if path.startswith("/api/videos/"):
            try:                                    # WSGI hands over UTF-8 names as latin-1
                raw = path[len("/api/videos/"):].encode("latin-1").decode("utf-8")
            except UnicodeError:
                raw = path[len("/api/videos/"):]
            # Files in folders are listed but not deleted from here: a folder may be a
            # mounted share. Deleting needs the exact name, not a cleaned-up one.
            if method == "DELETE" and ("/" in raw or raw not in _config.library_videos(self.data_dir)):
                return self._reply(start_response, "404 Not Found", {"error": "no such uploaded video"})
            name = raw if method == "DELETE" else safe_name(raw)
            if not name:
                return self._reply(start_response, "400 Bad Request", {"error": "invalid file name"})
            if method == "PUT":
                return self._upload(environ, start_response, name)
            if method == "DELETE":
                try:
                    os.remove(os.path.join(self.video_dir, name))
                except FileNotFoundError:
                    return self._reply(start_response, "404 Not Found", {"error": "no such video"})
                except OSError as exc:
                    return self._reply(start_response, "500 Internal Server Error", {"error": str(exc)})
                self._changed()
                return self._reply(start_response, "200 OK", {"deleted": name})
        if path == "/api/logout" and method == "POST":
            cookie = SimpleCookie(environ.get("HTTP_COOKIE", ""))
            if COOKIE in cookie:
                self.sessions.pop(cookie[COOKIE].value, None)
            return self._reply(start_response, "200 OK", {"ok": True})
        return self._reply(start_response, "405 Method Not Allowed", {"error": "method not allowed"})

    def _login(self, environ, start_response, ip):
        if self._blocked(ip):
            return self._reply(start_response, "429 Too Many Requests", {"error": "too many attempts; wait a few minutes"})
        try:
            size = min(int(environ.get("CONTENT_LENGTH") or 0), 4096)
            body = json.loads(environ["wsgi.input"].read(size) or b"{}")
            ok = self.authenticate(str(body.get("username", "")), str(body.get("password", "")))
        except Exception:
            logger.exception("YuleLog upload login failed")
            ok = False
        if not ok:
            self.failures.setdefault(ip, []).append(time.time())
            return self._reply(start_response, "401 Unauthorized", {"error": "Dispatcharr admin login required"})
        token = secrets.token_urlsafe(32)
        self.sessions[token] = time.time() + SESSION_SECS
        cookie = f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECS}"
        return self._reply(start_response, "200 OK", {"ok": True}, headers=[("Set-Cookie", cookie)])

    def _upload(self, environ, start_response, name):
        try:
            length = int(environ.get("CONTENT_LENGTH") or -1)
        except ValueError:
            length = -1
        if length <= 0:
            return self._reply(start_response, "411 Length Required", {"error": "empty upload"})
        os.makedirs(self.video_dir, exist_ok=True)
        if shutil.disk_usage(self.video_dir).free < length + RESERVE_BYTES:
            return self._reply(start_response, "507 Insufficient Storage", {"error": "not enough free disk space"})
        dest = os.path.join(self.video_dir, name)
        tmp = dest + ".part"
        stream = environ["wsgi.input"]
        got = 0
        try:
            with open(tmp, "wb") as out:
                while got < length:
                    chunk = stream.read(min(CHUNK, length - got))
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
            if got != length:
                raise OSError(f"upload ended early ({got} of {length} bytes)")
            os.replace(tmp, dest)
        except Exception as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            logger.warning("YuleLog upload of %s failed: %s", name, exc)
            return self._reply(start_response, "500 Internal Server Error", {"error": str(exc)})
        logger.info("YuleLog video uploaded: %s (%s bytes)", name, got)
        self._changed()
        return self._reply(start_response, "200 OK", {"saved": name, "size": got})

    def _changed(self):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                logger.exception("video list refresh failed")


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>YuleLog videos</title>
<style>
:root{color-scheme:dark;--bg:#17110f;--card:#231916;--line:#3a2a24;--text:#f4ebe4;--dim:#b9a79c;--accent:#eaa64e}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--text)}
main{max-width:720px;margin:40px auto;padding:0 20px}h1{font-size:24px;margin:0 0 4px}p{color:var(--dim);margin:0 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin-bottom:16px}
input{width:100%;padding:10px;margin:0 0 10px;border-radius:8px;border:1px solid var(--line);background:#120d0b;color:var(--text)}
button{background:var(--accent);color:#1b120c;border:0;border-radius:8px;padding:10px 16px;font-weight:600;cursor:pointer}
button.ghost{background:transparent;color:var(--dim);border:1px solid var(--line)}
#drop{border:2px dashed var(--line);border-radius:12px;padding:36px;text-align:center;color:var(--dim);cursor:pointer}
#drop.over{border-color:var(--accent);color:var(--text)}
.row{display:flex;align-items:center;gap:12px;padding:8px 0;border-top:1px solid var(--line)}.row:first-child{border-top:0}
.row span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.size{color:var(--dim);flex:none!important}
progress{width:100%;height:10px;accent-color:var(--accent)}.err{color:#ff8a7a}.hidden{display:none}
</style></head><body><main>
<h1>YuleLog videos</h1><p>Upload fireplace videos of any size or format. They show up in each channel's
Video list after you click <b>Reload Video List</b> in YuleLog's settings. Videos in folders are listed here too, but
can only be deleted from the folder itself.</p>
<div id="login" class="card hidden"><form id="lf"><input id="u" placeholder="Dispatcharr admin username" autocomplete="username">
<input id="p" type="password" placeholder="Password" autocomplete="current-password"><button>Sign in</button>
<div id="lerr" class="err"></div></form></div>
<div id="app" class="hidden"><div class="card"><div id="drop">Drop video files here, or click to choose</div>
<input id="file" type="file" multiple class="hidden"><div id="status"></div></div>
<div class="card"><div id="list"></div></div><button class="ghost" id="out">Sign out</button></div>
</main><script>
const $=s=>document.querySelector(s);const H={'X-YuleLog':'1'};
const fmt=b=>b>1e9?(b/1e9).toFixed(2)+' GB':(b/1e6).toFixed(1)+' MB';
function esc(s){const d=document.createElement('div');d.textContent=s;return d.innerHTML}
const attr=s=>esc(s).replace(/"/g,'&quot;');
async function load(){const r=await fetch('api/videos');if(r.status==401){$('#login').classList.remove('hidden');$('#app').classList.add('hidden');return}
$('#login').classList.add('hidden');$('#app').classList.remove('hidden');const d=await r.json();
$('#list').innerHTML=d.videos.length?d.videos.map(v=>`<div class="row"><span>${esc(v.name)}</span><span class="size">${fmt(v.size)}</span>${v.name.includes('/')?'':`<button class="ghost" data-n="${attr(v.name)}">Delete</button>`}</div>`).join(''):'<p>No videos yet.</p>';
document.querySelectorAll('[data-n]').forEach(b=>b.onclick=async()=>{if(confirm('Delete '+b.dataset.n+'?')){await fetch('api/videos/'+encodeURIComponent(b.dataset.n),{method:'DELETE',headers:H});load()}})}
$('#lf').onsubmit=async e=>{e.preventDefault();const r=await fetch('api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:$('#u').value,password:$('#p').value})});
if(r.ok){$('#p').value='';load()}else{$('#lerr').textContent=(await r.json()).error}};
$('#out').onclick=async()=>{await fetch('api/logout',{method:'POST',headers:H});load()};
function send(f){return new Promise(res=>{const row=document.createElement('div');row.innerHTML=`<div>${esc(f.name)}</div><progress max="1" value="0"></progress><div class="msg"></div>`;$('#status').append(row);
const x=new XMLHttpRequest();x.open('PUT','api/videos/'+encodeURIComponent(f.name));x.setRequestHeader('X-YuleLog','1');
x.upload.onprogress=e=>{row.querySelector('progress').value=e.loaded/e.total;row.querySelector('.msg').textContent=fmt(e.loaded)+' of '+fmt(e.total)};
x.onload=()=>{row.querySelector('.msg').textContent=x.status==200?'Uploaded.':'Failed: '+(JSON.parse(x.responseText||'{}').error||x.status);res()};
x.onerror=()=>{row.querySelector('.msg').textContent='Upload failed (connection lost).';res()};x.send(f)})}
async function upload(files){for(const f of files){await send(f)}load()}
$('#drop').onclick=()=>$('#file').click();$('#file').onchange=e=>upload([...e.target.files]);
$('#drop').ondragover=e=>{e.preventDefault();$('#drop').classList.add('over')};$('#drop').ondragleave=()=>$('#drop').classList.remove('over');
$('#drop').ondrop=e=>{e.preventDefault();$('#drop').classList.remove('over');upload([...e.dataTransfer.files])};
load();
</script></body></html>"""

