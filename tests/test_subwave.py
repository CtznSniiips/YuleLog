"""SUB/WAVE: now-playing parsing, and a channel playing a fake station end to end."""

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from yulelog.engine.subwave import track_from_payload

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
API = "http://radio:7777/api"


def test_song_payload():
    t = track_from_payload({"nowPlaying": {"title": "Silent Night", "artist": "Bing", "album": "Merry",
                                           "year": 1942, "duration": 151.5, "subsonic_id": "ab c"},
                            "dj": {"name": "Frequency", "station": "Night FM"}}, API)
    assert (t.title, t.artist, t.album, t.year, t.duration) == ("Silent Night", "Bing", "Merry", "1942", 151.5)
    assert t.art_url == f"{API}/cover/ab%20c"
    assert t.source_label == "SUB/WAVE · Night FM"


def test_dj_talk_and_empty():
    t = track_from_payload({"nowPlaying": None, "dj": {"name": "Frequency", "avatar": "/api/persona-avatar/p1"},
                            "activeShow": {"name": "Late Show"}}, API)
    assert (t.title, t.artist) == ("Frequency", "Late Show")
    assert t.art_url == "http://radio:7777/api/persona-avatar/p1"
    assert track_from_payload({"nowPlaying": {}, "dj": {}}, API) is None
    assert track_from_payload("nope", API) is None


def _station(mp3, songs):
    """A fake SUB/WAVE: an Icecast-like MP3 stream (with a burst up front) and
    the controller API. ``songs`` advance every few seconds."""
    hits = {"cover": 0, "np": 0, "auth": None}
    t0 = time.monotonic()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/stream.mp3":
                hits["auth"] = self.headers.get("Authorization")
                if not hits["auth"]:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Icecast"')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.end_headers()
                rate = len(mp3) // 20                     # bytes per second of the 20 s file
                pos = rate * 3                            # 3 s burst, like Icecast
                try:
                    self.wfile.write(mp3[:pos])
                    while pos < len(mp3):
                        time.sleep(0.25)
                        self.wfile.write(mp3[pos:pos + rate // 4])
                        pos += rate // 4
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if self.path == "/api/now-playing":
                hits["np"] += 1
                i = min(len(songs) - 1, int((time.monotonic() - t0) // 5))
                body = json.dumps({"nowPlaying": songs[i], "dj": {"name": "Frequency"},
                                   "streamOnline": True}).encode()
                ctype = "application/json"
            elif self.path.startswith("/api/cover/"):
                hits["cover"] += 1
                from io import BytesIO

                from PIL import Image
                buf = BytesIO()
                Image.new("RGB", (64, 64), (30, 90, 200)).save(buf, "PNG")
                body, ctype = buf.getvalue(), "image/png"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", hits


def test_subwave_channel_plays_with_overlay(tmp_path):
    mp3 = tmp_path / "station.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100",
                    "-t", "20", "-c:a", "libmp3lame", "-b:a", "128k", "-y", str(mp3)], check=True)
    songs = [{"title": "First Song", "artist": "A", "subsonic_id": "s1"},
             {"title": "Second Song", "artist": "B", "subsonic_id": "s2"}]
    srv, base, hits = _station(mp3.read_bytes(), songs)
    host = base.split("//")[1]
    cfg = {
        "name": "Radio",
        "output": {"width": 640, "height": 360, "fps": 25, "video_kbps": 800, "audio_kbps": 128,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "file", "path": os.path.join(SRC, "assets/videos/fireplace_brick.mp4")},
        "audio": {"kind": "live", "url": f"http://listener:secret@{host}/stream.mp3"},
        "metadata": {"kind": "subwave", "api": f"{base}/api", "delay": 0, "label": "SUB/WAVE"},
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.0},
        "overlay": {"mode": "always", "position": "top_left", "size": "medium", "art": True, "progress": True},
    }
    out = tmp_path / "radio.ts"
    env = dict(os.environ, YULELOG_LOG_LEVEL="DEBUG")
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "radio.log", "w"), env=env)
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(14)
        p.terminate()
        p.wait(10)
    srv.shutdown()
    log = (tmp_path / "radio.log").read_text()
    assert hits["auth"] and hits["np"] >= 3 and hits["cover"] >= 1, (hits, log[-2000:])
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(pcm, dtype="<i2").astype(float)
    tail = a[-4 * 8000:]
    spec = np.abs(np.fft.rfft(tail))
    assert abs((np.argmax(spec[1:]) + 1) * 8000 / len(tail) - 660) < 5, log[-2000:]
    rms = np.array([np.sqrt((a[i:i + 800] ** 2).mean()) for i in range(0, len(a) - 800, 800)])
    loud = rms > 1000
    played = loud[int(np.argmax(loud)):]
    assert len(played) > 80 and (~played).sum() <= 2, (len(played), int((~played).sum()))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", "9", "-i", str(out), "-frames:v", "1", "-y",
                    str(tmp_path / "frame.png")], check=True)
    # the overlay panel (top left) differs from the bare fire
    from PIL import Image
    img = np.asarray(Image.open(tmp_path / "frame.png").convert("RGB")).astype(int)
    assert img[25:85, 30:330].std() > 10
