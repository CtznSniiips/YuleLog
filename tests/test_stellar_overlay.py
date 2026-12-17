"""Channel audio + StellarTunerLog metadata through a full worker."""

import json
import os
import subprocess
import sys
import time

import fakes
from test_server import live_ts  # noqa: F401 - fixture

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


def test_sxm_overlay_from_feed(tmp_path, live_ts):  # noqa: F811
    feed = {"updated_utc": "2026-12-17T15:00:00Z", "poll_interval_seconds": 30, "stations": {
        "holly": {"id": "holly", "name": "Holly", "channel_number": 70, "artist": "Mariah Carey",
                  "title": "All I Want for Christmas Is You", "album": "Merry Christmas", "cut_type": "Song",
                  "artwork_url": None}}}
    _srv, base = fakes.static({"/nowplaying.json": feed, "/live.ts": live_ts})
    cfg = {
        "name": "Holly Fire",
        "output": {"width": 1280, "height": 720, "fps": 24, "video_kbps": 1500, "audio_kbps": 128,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "file", "path": os.path.join(SRC, "assets/videos/fireplace_stone.mp4")},
        "audio": {"kind": "live", "url": f"{base}/live.ts"},
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.15},
        "metadata": {"kind": "stellar", "feed_url": f"{base}/nowplaying.json", "channel_name": "SXM | Holly",
                     "override": "", "delay": 0},
        "overlay": {"mode": "track", "show_secs": 30, "position": "bottom_right", "size": "medium",
                    "art": True, "progress": True},
    }
    out = tmp_path / "sxm.ts"
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "sxm.log", "w"))
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(8)
        p.terminate()
        p.wait(10)
    log = (tmp_path / "sxm.log").read_text()
    assert "matched SiriusXM station 'Holly'" in log, log
    frame = "/tmp/sxm_overlay_check.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-sseof", "-1.5", "-i", str(out), "-frames:v", "1", "-y", frame],
                   check=True)
    from PIL import Image
    im = Image.open(frame).convert("RGB")
    # panel is drawn bottom right: darker than the fireplace's brick there
    px = im.getpixel((1100, 640))
    assert sum(px) < 120, px
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                            str(out)], capture_output=True, text=True).stdout
    assert "aac" in probe
