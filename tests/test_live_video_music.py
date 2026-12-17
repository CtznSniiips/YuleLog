"""A live channel as video, music from Subsonic on top, overlay always on:
the case where three independently paced inputs meet in the encoder."""

import fakes
from test_server import live_ts  # noqa: F401 - fixture
from test_subsonic_channel import tones


def test_live_video_with_music_and_overlay(tmp_path, live_ts):  # noqa: F811
    _p, live = fakes.paced(live_ts, 20)
    _s, url = fakes.subsonic()
    import json
    import os
    import subprocess
    import sys
    import time
    SRC = os.path.join(os.path.dirname(__file__), "..", "src")
    cfg = {
        "name": "Live+Music",
        "output": {"width": 1280, "height": 720, "fps": 25, "video_kbps": 1500, "audio_kbps": 128,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "live", "url": f"{live}/live.ts"},
        "audio": {"kind": "subsonic", "subsonic": {"url": url, "username": "steve", "password": "pw",
                                                   "mode": "playlists", "playlists": ["p1"], "shuffle": False}},
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.2},
        "overlay": {"mode": "always", "position": "bottom_left", "size": "medium", "art": True, "progress": True},
    }
    out = tmp_path / "lv.ts"
    t0 = time.monotonic()
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "lv.log", "w"))
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(15)
        p.terminate()
        p.wait(10)
    wall = time.monotonic() - t0
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(out)], capture_output=True, text=True).stdout.strip())
    log = (tmp_path / "lv.log").read_text()
    assert 9 < dur <= wall + 1, (dur, wall, log)        # real time, not faster, not stalled
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    import numpy as np
    seq = tones(np.frombuffer(pcm, dtype="<i2").astype(float))
    assert 440 in seq and 660 in seq, seq
    subprocess.run(["ffmpeg", "-loglevel", "error", "-sseof", "-2", "-i", str(out), "-frames:v", "1", "-y",
                    "/tmp/live_music_check.png"], check=True)
