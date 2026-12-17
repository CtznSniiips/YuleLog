"""Music Assistant channel end to end: fake MA JSON-RPC API + the real
aioslimproto server, driving a full YuleLog worker."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

aioslimproto = pytest.importorskip("aioslimproto")
np = pytest.importorskip("numpy")

import fakes  # noqa: E402

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


class MA:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.server = None
        self.calls = []
        self.media_base = None
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def start_slim(self, port):
        from aioslimproto import SlimServer

        async def _true(_c):
            return True

        async def go():
            self.server = SlimServer(cli_port=None, cli_port_json=None, control_port=port, initial_power=_true)
            await self.server.start()
        asyncio.run_coroutine_threadsafe(go(), self.loop).result(10)

    def handle(self, command, args):
        self.calls.append((command, args))
        players = self.server.players if self.server else []
        if command == "players/all":
            return [{"player_id": p.player_id, "name": p.name, "protocols": []} for p in players]
        if command == "player_queues/get_active_queue":
            return {"queue_id": args["player_id"], "items": 0}
        if command == "player_queues/play_media":
            client = self.server.get_player(args["queue_id"])
            self.player_name = client.name
            fut = asyncio.run_coroutine_threadsafe(
                client.play_url(f"{self.media_base}/s1.flac", mime_type="audio/flac"), self.loop)
            fut.result(10)
            return None
        if command == "players/get":
            return {"player_id": args["player_id"], "current_media": {
                "uri": "library://track/1", "title": "Silver Bells (Test Tone)", "artist": "The Sine Waves",
                "album": "Holiday Hz", "image_url": "/imageproxy?path=c1", "duration": 6}}
        return None


def make_api(ma):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            assert self.headers.get("Authorization") == "Bearer secret"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = json.dumps(ma.handle(body["command"], body.get("args") or {})).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        def do_GET(self):
            data = open(os.path.join(fakes.MEDIA, "c1.png"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return fakes.serve(H)


def test_music_assistant_channel(tmp_path):
    fakes.make_media()
    _m, media = fakes.static({f"/{n}.flac": open(os.path.join(fakes.MEDIA, f"{n}.flac"), "rb").read()
                              for n in ("s1",)})
    ma = MA()
    ma.media_base = media
    slim_port = 34832
    ma.start_slim(slim_port)
    _api, api_url = make_api(ma)
    cfg = {
        "name": "MA Test",
        "output": {"width": 1280, "height": 720, "fps": 24, "video_kbps": 1500, "audio_kbps": 128,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "file", "path": os.path.join(SRC, "assets/videos/fireplace_stone.mp4")},
        "audio": {"kind": "ma", "ma": {"url": api_url, "token": "secret", "slim_host": "127.0.0.1",
                                       "slim_port": slim_port, "mac": "02:79:6c:67:00:01",
                                       "player_name": "YuleLog · MA Test", "start_mode": "resume",
                                       "uris": ["library://playlist/1"], "shuffle": True}},
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.0},
        "overlay": {"mode": "always", "position": "top_right", "size": "small", "art": True, "progress": True},
    }
    out = tmp_path / "ma.ts"
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "ma.log", "w"))
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(14)
        p.terminate()
        p.wait(10)
    log = (tmp_path / "ma.log").read_text()
    commands = [c for c, _ in ma.calls]
    assert "player_queues/play_media" in commands, log
    play = dict(ma.calls)["player_queues/play_media"]
    assert play["media"] == ["library://playlist/1"] and play["option"] == "replace"
    assert dict(ma.calls)["player_queues/shuffle"]["shuffle_enabled"] is True
    assert ma.player_name == "YuleLog · MA Test"
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(pcm, dtype="<i2").astype(float)
    loud = [i / 8000 for i in range(0, len(a) - 4000, 4000) if np.sqrt((a[i:i + 4000] ** 2).mean()) > 1000]
    assert loud, f"no Music Assistant audio in the output\n{log}"
    seg = a[int(loud[0] * 8000) + 4000:int(loud[0] * 8000) + 8000]
    assert abs(np.argmax(np.abs(np.fft.rfft(seg))) * 8000 / len(seg) - 440) < 5
    frame = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-sseof", "-2", "-i", str(out), "-frames:v", "1",
                    "-y", str(frame)], check=True)
    from PIL import Image
    im = Image.open(frame).convert("RGB")
    # the panel (top right) is dark and its album art (red, c1.png) is visible
    reds = sum(1 for x in range(820, 1240, 4) for y in range(40, 160, 4)
               if (lambda p: p[0] > 150 and p[1] < 60)(im.getpixel((x, y))))
    assert reds > 20, "album art from Music Assistant should be on screen"
    im.save("/tmp/ma_overlay_check.png")
