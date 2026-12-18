"""Small fake servers for exercising the YuleLog engine without real services."""

import json
import os
import subprocess
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw

MEDIA = os.environ.get("YULELOG_TEST_MEDIA", "/tmp/yulelog-test-media")

SONGS = [
    {"id": "s1", "title": "Silver Bells (Test Tone)", "artist": "The Sine Waves", "album": "Holiday Hz",
     "year": 2026, "coverArt": "c1", "duration": 6, "genre": "Holiday", "userRating": 5, "freq": 440},
    {"id": "s2", "title": "Jingle Bell Square", "artist": "Oscillator Choir", "album": "Holiday Hz",
     "year": 2025, "coverArt": "c2", "duration": 6, "genre": "Holiday", "userRating": 3, "freq": 660},
    {"id": "s3", "title": "A Very Long Song Title That Will Certainly Need An Ellipsis Somewhere",
     "artist": "Feedback Loop", "album": "Noise Floor", "year": 1999, "coverArt": None, "duration": 6,
     "genre": "Rock", "userRating": 0, "freq": 880},
]


def make_media():
    os.makedirs(MEDIA, exist_ok=True)
    for s in SONGS:
        path = os.path.join(MEDIA, f"{s['id']}.flac")
        if not os.path.exists(path):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"sine=frequency={s['freq']}:duration={s['duration']}:sample_rate=44100",
                            "-ac", "2", "-y", path], check=True)
    for cid, color in (("c1", (180, 30, 40)), ("c2", (30, 120, 60))):
        path = os.path.join(MEDIA, f"{cid}.png")
        if not os.path.exists(path):
            im = Image.new("RGB", (600, 600), color)
            d = ImageDraw.Draw(im)
            d.ellipse((150, 150, 450, 450), fill=(240, 220, 180))
            im.save(path)


class _Subsonic(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, body):
        data = json.dumps({"subsonic-response": {"status": "ok", "version": "1.16.1", **body}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        ep = url.path.rsplit("/", 1)[-1]
        self.server.calls.append((ep, q))
        if q.get("u") != "steve" or not q.get("t"):
            return self._json({"status": "failed", "error": {"code": 40, "message": "Wrong username or password"}})
        songs = [{k: v for k, v in s.items() if k != "freq"} for s in SONGS]
        if ep == "ping":
            return self._json({"type": "fake"})
        if ep == "getPlaylists":
            return self._json({"playlists": {"playlist": [{"id": "p1", "name": "Christmas", "songCount": 2}]}})
        if ep == "getPlaylist":
            return self._json({"playlist": {"id": "p1", "entry": songs[:2]}})
        if ep == "getGenres":
            return self._json({"genres": {"genre": [{"value": "Holiday", "songCount": 2}, {"value": "Rock", "songCount": 1}]}})
        if ep == "getSongsByGenre":
            return self._json({"songsByGenre": {"song": [s for s in songs if s["genre"] == q.get("genre")]}})
        if ep == "getRandomSongs":
            return self._json({"randomSongs": {"song": songs}})
        if ep == "getStarred2":
            return self._json({"starred2": {"song": songs[:1]}})
        if ep in ("scrobble",):
            return self._json({})
        if ep in ("stream", "getCoverArt"):
            name = f"{q['id']}.flac" if ep == "stream" else f"{q['id']}.png"
            path = os.path.join(MEDIA, name)
            if not os.path.exists(path):
                self.send_response(404)
                self.end_headers()
                return
            data = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/flac" if ep == "stream" else "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json({"status": "failed", "error": {"code": 0, "message": f"unknown {ep}"}})


class _Static(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = self.server.routes.get(urllib.parse.urlsplit(self.path).path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        ctype = "application/json" if isinstance(body, (dict, list)) else "application/octet-stream"
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(handler, **attrs):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    for k, v in attrs.items():
        setattr(srv, k, v)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def subsonic():
    make_media()
    return serve(_Subsonic, calls=[])


def static(routes):
    return serve(_Static, routes=routes)


class _Paced(BaseHTTPRequestHandler):
    """Serves a file at roughly real time, like a live channel."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        import time as _t
        data = self.server.payload
        _t.sleep(getattr(self.server, "delay", 0))      # slow-starting channel
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.end_headers()
        burst = getattr(self.server, "burst", 0)
        if burst:       # like Dispatcharr's proxy: big blocks every few seconds
            step = (len(data) // self.server.seconds * burst) // 188 * 188
            pause = burst
        else:
            step = max(188, (len(data) // self.server.seconds // 10) // 188 * 188)
            pause = 0.1
        try:
            for i in range(0, len(data), step):
                self.wfile.write(data[i:i + step])
                self.wfile.flush()
                _t.sleep(pause)
        except (BrokenPipeError, ConnectionResetError):
            pass


def paced(payload, seconds, delay=0, burst=0):
    return serve(_Paced, payload=payload, seconds=seconds, delay=delay, burst=burst)


def grab_frame(ts_path, dest, from_end=1.5):
    """Save one frame from near the end of a recorded MPEG-TS. Seeks after
    decoding from the start (-ss after -i), which works on a stream that was
    cut off mid-packet, unlike -sseof on some ffmpeg builds."""
    import subprocess
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(ts_path)], capture_output=True, text=True).stdout.strip()
    at = max(0.0, float(dur or 0) - from_end)
    res = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(ts_path), "-ss", f"{at:.2f}",
                          "-frames:v", "1", "-y", str(dest)], capture_output=True, text=True)
    assert os.path.isfile(dest), f"no frame at {at:.2f}s of {dur}s: {res.stderr[-500:]}"
    return dest


def dispatcharr_fs(root, data_dir=None):
    """Stand-in for Dispatcharr's context["dispatcharr"] directory helpers
    (apps/plugins/filesystem.py): watched directories under ``root``, and a
    remove_directory that only removes trees inside them or the data dir."""
    import shutil
    roots = {name: os.path.join(str(root), name) for name in ("logos", "m3u", "epg")}
    removed = []

    def ensure_directory(name):
        os.makedirs(roots[name], exist_ok=True)
        return roots[name]

    def remove_directory(path):
        path = os.path.abspath(path)
        allowed = list(roots.values()) + ([os.path.abspath(data_dir)] if data_dir else [])
        if path in allowed or not any(os.path.commonpath((r, path)) == r for r in allowed):
            raise ValueError(f"not removable: {path}")
        removed.append(path)
        shutil.rmtree(path)

    return {"directories": roots, "ensure_directory": ensure_directory,
            "remove_directory": remove_directory, "removed": removed}
