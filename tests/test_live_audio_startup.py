"""A live channel as the audio source that takes several seconds to start:
YuleLog must start streaming at once (Dispatcharr gives up after 8 s without
data) and bring the live audio in once it arrives."""

import json
import os
import subprocess
import sys
import threading
import time

import fakes
from test_server import live_ts  # noqa: F401 - fixture

BURST = int(os.environ.get("YL_BURST", "4"))
SRC = os.path.join(os.path.dirname(__file__), "..", "src")


def _run_worker(tmp_path, url, seconds):
    cfg = {
        "name": "Radio",
        "output": {"width": 640, "height": 360, "fps": 25, "video_kbps": 800, "audio_kbps": 128,
                   "encoder": "libx264", "preset": "ultrafast"},
        "video": {"kind": "file", "path": os.path.join(SRC, "assets/videos/fireplace_brick.mp4")},
        "audio": {"kind": "live", "url": url},
        "crackle": {"path": os.path.join(SRC, "assets/audio/crackle.m4a"), "volume": 0.0},
        "overlay": {"mode": "off"},
    }
    out = tmp_path / "radio.ts"
    first = {}
    t0 = time.monotonic()
    p = subprocess.Popen([sys.executable, os.path.join(SRC, "worker.py")], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=open(tmp_path / "radio.log", "w"))
    p.stdin.write(json.dumps(cfg).encode())
    p.stdin.close()

    def pump():
        with open(out, "wb") as fh:
            while True:
                chunk = p.stdout.read1(65536)
                if not chunk:
                    break
                first.setdefault("at", time.monotonic() - t0)
                fh.write(chunk)
    th = threading.Thread(target=pump, daemon=True)
    th.start()
    time.sleep(seconds)
    p.terminate()
    p.wait(10)
    th.join(5)
    log = (tmp_path / "radio.log").read_text()
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    import numpy as np
    return first, log, np.frombuffer(pcm, dtype="<i2").astype(float)


def test_slow_live_audio_does_not_delay_start(tmp_path, live_ts):  # noqa: F811
    _p, live = fakes.paced(live_ts, 20, delay=5)
    first, log, a = _run_worker(tmp_path, f"{live}/live.ts", 14)
    import numpy as np
    assert first.get("at", 99) < 4, (first, log)
    sec = 8000
    assert np.abs(a[:sec]).mean() < 50, "silence before the live audio arrives"
    tail = a[-3 * sec:]
    spec = np.abs(np.fft.rfft(tail))
    peak = np.argmax(spec[1:]) + 1
    assert abs(peak * sec / len(tail) - 523) < 5, "live audio (523 Hz) heard once it arrives"


def test_bursty_live_audio_plays_without_gaps(tmp_path, live_ts):  # noqa: F811
    """Dispatcharr delivers an audio channel in ~10 s blocks; YuleLog must
    buffer whole blocks instead of dropping most of each one."""
    import numpy as np
    _p, live = fakes.paced(live_ts, 20, burst=BURST)
    first, log, a = _run_worker(tmp_path, f"{live}/live.ts", 18)
    sec = 8000
    rms = np.array([np.sqrt((a[i:i + 800] ** 2).mean()) for i in range(0, len(a) - 800, 800)])
    loud = rms > 1000
    start = int(np.argmax(loud))
    end = len(loud) - int(np.argmax(loud[::-1]))       # the 20 s source runs out at the end
    played = loud[start:end]
    assert len(played) > 100, (len(played), log)        # over 10 s of the source heard
    gaps = int((~played).sum())
    # at most one short dropout while the buffer learns the block spacing
    assert log.count("ran dry") <= 1 and gaps <= 3, f"{gaps} silent 100 ms blocks inside live audio\n{log}"
    tone = a[(start + 10) * 800:(start + 40) * 800]
    spec = np.abs(np.fft.rfft(tone))
    assert abs((np.argmax(spec[1:]) + 1) * sec / len(tone) - 523) < 5
