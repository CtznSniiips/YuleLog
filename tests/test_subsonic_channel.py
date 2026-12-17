"""Navidrome/Subsonic channel through a full worker: gapless playback,
crossfade, overlay, scrobbling."""

import json
import os
import subprocess
import sys
import time

import numpy as np

import fakes

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


def run_worker(tmp_path, audio, seconds, overlay=None):
    cfg = {
        "name": "Subsonic Test",
        "output": {"width": 1280, "height": 720, "fps": 24, "video_kbps": 1500, "audio_kbps": 160,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "file", "path": os.path.join(SRC, "assets/videos/fireplace_stone.mp4")},
        "audio": audio,
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.0},
        "overlay": overlay or {"mode": "always", "position": "bottom_left", "size": "medium", "art": True,
                               "progress": True},
    }
    out = tmp_path / "sub.ts"
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "sub.log", "w"))
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(seconds)
        p.terminate()
        p.wait(10)
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    return out, np.frombuffer(pcm, dtype="<i2").astype(float)


def tones(a, step=0.5):
    out = []
    n = int(8000 * step)
    for i in range(0, len(a) - n, n):
        seg = a[i:i + n]
        rms = np.sqrt((seg ** 2).mean())
        f = np.argmax(np.abs(np.fft.rfft(seg))) * 8000 / n if rms > 300 else 0
        out.append(round(f / 10) * 10)
    return out


def test_playlist_plays_gaplessly_and_scrobbles(tmp_path):
    srv, url = fakes.subsonic()
    audio = {"kind": "subsonic", "subsonic": {"url": url, "username": "steve", "password": "pw",
                                              "mode": "playlists", "playlists": ["p1"], "shuffle": False,
                                              "scrobble": True, "label": "Navidrome"}}
    out, a = run_worker(tmp_path, audio, 16)
    seq = tones(a)
    start = next(i for i, f in enumerate(seq) if f)
    body = seq[start:start + 24]                     # 12 s = two 6 s songs
    assert 0 not in body, f"gap in playback: {seq}"
    assert body[:10] == [440] * 10 and body[13:23] == [660] * 10, seq
    calls = [c for c, q in srv.calls if c == "scrobble"]
    assert len(calls) >= 3   # now-playing x2 + one submission
    frame = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", "9", "-i", str(out), "-frames:v", "1", "-y",
                    str(frame)], check=True)
    from PIL import Image
    im = Image.open(frame).convert("RGB")
    greens = sum(1 for x in range(60, 170, 3) for y in range(560, 660, 3)
                 if (lambda p: p[1] > 100 and p[0] < 80)(im.getpixel((x, y))))
    assert greens > 30, "album art of the second song should be on screen"


def test_genre_filter_and_rating(tmp_path):
    _srv, url = fakes.subsonic()
    audio = {"kind": "subsonic", "subsonic": {"url": url, "username": "steve", "password": "pw",
                                              "mode": "genres", "genres": ["Holiday"], "min_rating": 4}}
    _out, a = run_worker(tmp_path, audio, 10, overlay={"mode": "off"})
    seq = [f for f in tones(a) if f]
    assert seq and set(seq) == {440}, seq          # only the 5-star Holiday song qualifies
