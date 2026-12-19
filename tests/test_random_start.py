"""Random start: the video begins at a random keyframe and then plays the
whole file in order (from there to the end, then from the start)."""

import json
import os
import random
import subprocess
import sys
import time

import pytest

from yulelog import config as c
from yulelog.engine import pipeline

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


def _numbered(path, secs, fps=10, gop=25):
    """A video whose frames are all different (testsrc draws a counter), with
    B-frames like real footage."""
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=160x120:r={fps}:d={secs}",
                    "-f", "lavfi", "-i", f"sine=d={secs}", "-c:v", "libx264", "-preset", "medium",
                    "-g", str(gop), "-c:a", "aac", "-shortest", "-y", str(path)], check=True)
    return path


def _frame_hashes(args):
    out = subprocess.run(["ffmpeg", "-v", "quiet", *args, "-map", "0:v", "-f", "framemd5", "-"],
                         capture_output=True, text=True).stdout
    return [line.split(",")[-1].strip() for line in out.splitlines() if line and not line.startswith("#")]


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    # an apostrophe in the name exercises the ffconcat quoting
    return _numbered(tmp_path_factory.mktemp("rs") / "Gryffindor's fire.mp4", 70)


def test_lap_starts_at_a_keyframe_and_plays_everything_in_order(video, tmp_path):
    lap, start = pipeline.random_lap(str(video), str(tmp_path), random.Random(7))
    assert start >= 1.0 and abs(start * 10 / 25 - round(start * 10 / 25)) < 1e-6      # on a keyframe (every 2.5 s)
    orig = _frame_hashes(["-i", str(video)])
    played = _frame_hashes(["-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", lap, "-t", str(70 * 2 + 5)])
    idx = [orig.index(h) if h in orig else -1 for h in played]
    assert idx[0] == round(start * 10)                                               # starts where it said
    jumps = [(a, b) for a, b in zip(idx, idx[1:]) if not (b == a + 1 or (a == len(orig) - 1 and b == 0))]
    # the only irregularity allowed: a few frames at the lap's seam (B-frame reordering), once per lap
    assert len(jumps) <= 2 * 2, jumps
    assert set(range(len(orig))) <= set(idx)                                        # nothing is skipped


def test_short_or_unreadable_files_are_left_alone(tmp_path):
    short = _numbered(tmp_path / "short.mp4", 20)
    assert pipeline.random_lap(str(short), str(tmp_path)) is None
    assert pipeline.random_lap(str(tmp_path / "missing.mp4"), str(tmp_path)) is None


def test_setting_reaches_the_worker():
    s = {"channel_count": "1"}
    assert c.CHANNEL_DEFAULTS["video_random"] is True
    cfg = c.build_worker_config(s, 1, code_dir=SRC, data_dir="", port=9393, token="t")
    assert cfg["video"]["random_start"] is True
    s["ch1_video_random"] = False
    assert c.build_worker_config(s, 1, code_dir=SRC, data_dir="", port=9393, token="t")["video"]["random_start"] is False


def _run_worker(tmp_path, video, random_start, secs=6):
    cfg = {"name": "Fire",
           "output": {"width": 320, "height": 240, "fps": 10, "video_kbps": 400, "audio_kbps": 96,
                      "encoder": "libx264", "preset": "ultrafast"},
           "video": {"kind": "file", "path": str(video), "random_start": random_start},
           "audio": {"kind": "video"},
           "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.0},
           "overlay": {"mode": "off"}}
    out = tmp_path / f"out-{random_start}.ts"
    with open(out, "wb") as fh:
        p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE, stdout=fh,
                             stderr=open(tmp_path / "w.log", "w"))
        p.stdin.write(json.dumps(cfg).encode())
        p.stdin.close()
        time.sleep(secs)
        p.terminate()
        p.wait(10)
    return out, (tmp_path / "w.log").read_text()


def test_worker_starts_somewhere_else_and_cleans_up(video, tmp_path):
    import glob
    import tempfile
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "yulelog-lap-*")))
    out, log = _run_worker(tmp_path, video, True)
    assert "starting the video at" in log, log[-1500:]
    assert set(glob.glob(os.path.join(tempfile.gettempdir(), "yulelog-lap-*"))) == before    # playlist removed
    # which source frame does the output start on? (closest picture: re-encoding changes the bytes)
    import re

    import numpy as np

    def gray(args):
        raw = subprocess.run(["ffmpeg", "-v", "quiet", *args, "-vf", "scale=80:60", "-pix_fmt", "gray",
                              "-f", "rawvideo", "-"], capture_output=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(-1, 60, 80).astype(int)
    src = gray(["-i", str(video)])
    first = gray(["-i", str(out), "-frames:v", "1"])[0]
    match = int(np.argmin([np.abs(f - first).mean() for f in src]))
    h, m, sec = map(int, re.search(r"starting the video at (\d+):(\d+):(\d+)", log).groups())
    assert match > 10 and abs(match / 10 - (h * 3600 + m * 60 + sec)) <= 1.5, (match, log[-500:])
    off, log = _run_worker(tmp_path, video, False, secs=4)
    assert "starting the video at" not in log
