"""Command-line compatibility with current ffmpeg. FFmpeg 9.1 (shipped with
Dispatcharr 0.35) made -thread_queue_size output-only, so an input carrying it
makes ffmpeg reject the whole command and every channel fails to start. (Since
ffmpeg 7 it did nothing on inputs anyway.)"""

import itertools

from yulelog.engine import overlay, pipeline

OUT = {"width": 1280, "height": 720, "fps": 30, "video_kbps": 3000, "audio_kbps": 128,
       "encoder": "libx264", "preset": "veryfast"}
VIDEOS = [{"kind": "file", "path": "/v/fire.mp4"},
          {"kind": "file", "path": "/v/fire.mp4", "lap": "/tmp/lap.ffconcat"},
          {"kind": "image", "path": "/v/still.png"},
          {"kind": "live", "url": "http://127.0.0.1:9393/internal/realsrc/1"},
          {"kind": "black"}]
AUDIOS = [{"kind": "pcm"}, {"kind": "live", "url": "http://127.0.0.1:9393/internal/realsrc/2"},
          {"kind": "video"}, {"kind": "crackle"}, {"kind": "none"}]


def _inputs(cmd):
    """Split an ffmpeg command into the option lists that precede each -i."""
    groups, cur = [], []
    args = cmd[1:]
    i = 0
    while i < len(args):
        if args[i] == "-i":
            groups.append((cur, args[i + 1]))
            cur = []
            i += 2
            continue
        if args[i] in ("-filter_complex", "-map"):
            break
        cur.append(args[i])
        i += 1
    return groups


def test_no_input_carries_thread_queue_size():
    geom = overlay.PanelGeometry(1280, 720, "top_left", "medium")
    checked = 0
    for video, audio, encoder in itertools.product(VIDEOS, AUDIOS, ["libx264", "h264_nvenc", "h264_vaapi"]):
        cfg = {"name": "t", "output": dict(OUT, encoder=encoder), "video": video, "audio": audio,
               "crackle": {"path": "/a/crackle.m4a", "volume": 0.15}, "overlay": {"mode": "track"}}
        try:
            cmd = pipeline.build_command(cfg, audio_fd=5 if audio["kind"] == "pcm" else None, overlay_fd=6,
                                         overlay_geom=geom, encoder=encoder)
        except (KeyError, ValueError):
            continue        # combination the worker never builds
        for opts, src in _inputs(cmd):
            assert "-thread_queue_size" not in opts, (src, opts)
        checked += 1
    assert checked >= 50
