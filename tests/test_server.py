"""Stream server end to end: Dispatcharr-style request -> worker -> MPEG-TS,
with a fake Dispatcharr channel behind /internal/realsrc."""

import os
import socket
import subprocess
import threading
import time
import urllib.request

import pytest

gevent = pytest.importorskip("gevent")

from yulelog import dispatcharr_proxy, server  # noqa: E402

LIVE = "/tmp/yulelog-test-media/live.ts"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def live_ts():
    os.makedirs(os.path.dirname(LIVE), exist_ok=True)
    if not os.path.exists(LIVE):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25",
                        "-f", "lavfi", "-i", "sine=frequency=523:sample_rate=48000", "-t", "20",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:a", "aac",
                        "-f", "mpegts", "-y", LIVE], check=True)
    return open(LIVE, "rb").read()


@pytest.fixture
def running(monkeypatch, live_ts, tmp_path):
    def fake_live(uuid):
        # ~real time: 20 s of TS spread over 20 s
        step = len(live_ts) // 200
        for i in range(0, len(live_ts), step):
            gevent.sleep(0.1)
            yield live_ts[i:i + step]

    monkeypatch.setattr(dispatcharr_proxy, "live_stream", fake_live)
    monkeypatch.setattr(dispatcharr_proxy, "resolve_channel_uuid", lambda v: f"uuid-{v}")
    monkeypatch.setattr(dispatcharr_proxy, "channel_names", lambda ids: {i: f"Chan {i}" for i in ids})
    port = _free_port()
    settings = {
        "channel_count": "2", "server_port": port, "output_resolution": "720p", "x264_preset": "ultrafast",
        "video_bitrate": 1500,
        "ch1_video": "channel", "ch1_video_channel": "5", "ch1_audio": "video", "ch1_sxm": "off",
        "ch2_audio": "crackle", "ch2_logo": str(tmp_path / "den.jpg"),
    }
    from PIL import Image
    Image.new("RGB", (64, 64), (200, 20, 20)).save(tmp_path / "den.jpg")
    srv = server.YuleLogServer(port, data_dir=str(tmp_path), get_settings=lambda: settings)
    stop = threading.Event()
    th = threading.Thread(target=srv.serve, args=(stop,), daemon=True)
    th.start()
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)
    yield srv, port
    stop.set()
    th.join(10)


def _grab(port, slot, seconds):
    resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/stream/{slot}", timeout=60)
    assert resp.status == 200
    data = bytearray()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        data += resp.read(188 * 100)
    resp.close()
    return bytes(data)


def _probe(data, tmp_path):
    path = tmp_path / "out.ts"
    path.write_bytes(data)
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return out


@pytest.mark.parametrize("slot", [1, 2])
def test_stream_serves_valid_ts_and_cleans_up(running, tmp_path, slot):
    srv, port = running
    data = _grab(port, slot, 6)
    assert len(data) > 188 * 500
    assert all(data[i] == 0x47 for i in range(0, 188 * 50, 188))
    probe = _probe(data, tmp_path)
    assert "h264,1280,720" in probe and "aac" in probe
    for _ in range(100):
        if not srv.active:
            break
        time.sleep(0.1)
    assert not srv.active, "worker should stop when the viewer goes away"


def test_misconfigured_channel_is_503(running, monkeypatch):
    srv, port = running
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/stream/7", timeout=10)
    assert err.value.code == 404


def test_logo_and_restart(running):
    srv, port = running
    assert urllib.request.urlopen(f"http://127.0.0.1:{port}/logo.png").read()[:4] == b"\x89PNG"
    custom = urllib.request.urlopen(f"http://127.0.0.1:{port}/logo/2?v=abc")
    assert custom.headers["Content-Type"] == "image/jpeg" and custom.read()[:2] == b"\xff\xd8"
    assert urllib.request.urlopen(f"http://127.0.0.1:{port}/logo/1?v=yulelog").read()[:4] == b"\x89PNG"
    req = urllib.request.Request(f"http://127.0.0.1:{port}/internal/restart", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    assert b'"count"' in urllib.request.urlopen(req).read()


def test_upload_page_starts_when_enabled(tmp_path):
    port, uport = _free_port(), _free_port()
    srv = server.YuleLogServer(port, data_dir=str(tmp_path),
                               get_settings=lambda: {"upload_enabled": True, "upload_port": uport})
    stop = threading.Event()
    th = threading.Thread(target=srv.serve, args=(stop,), daemon=True)
    th.start()
    try:
        for _ in range(50):
            try:
                page = urllib.request.urlopen(f"http://127.0.0.1:{uport}/", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        assert b"YuleLog videos" in page
    finally:
        stop.set()
        th.join(10)


def test_restart_while_streaming(monkeypatch, tmp_path):
    """A plugin update stops the service and starts a new one on the same port:
    the old one must stop quickly (Dispatcharr waits 5 s) and free the port."""
    port = _free_port()
    settings = {"channel_count": "2", "server_port": port, "x264_preset": "ultrafast", "video_bitrate": 1500,
                "ch1_audio": "crackle", "ch2_audio": "crackle"}
    srv = server.YuleLogServer(port, data_dir=str(tmp_path), get_settings=lambda: settings)
    stop = threading.Event()
    th = threading.Thread(target=srv.serve, args=(stop,), daemon=True)
    th.start()
    time.sleep(1)
    viewers = [urllib.request.urlopen(f"http://127.0.0.1:{port}/stream/{n}", timeout=60) for n in (1, 2)]
    for v in viewers:
        v.read(188 * 100)
    procs = [info["proc"] for info in srv.active.values()]
    assert len(procs) == 2
    t0 = time.monotonic()
    stop.set()
    th.join(10)
    assert not th.is_alive() and time.monotonic() - t0 < 5
    assert all(p.poll() is not None for p in procs)
    srv2 = server.YuleLogServer(port, data_dir=str(tmp_path), get_settings=lambda: settings)
    stop2 = threading.Event()
    th2 = threading.Thread(target=srv2.serve, args=(stop2,), daemon=True)
    th2.start()
    try:
        for _ in range(50):
            try:
                assert urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).status == 200
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("new server never came up")
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/stream/1", timeout=60).read(188 * 100)
    finally:
        stop2.set()
        th2.join(10)
