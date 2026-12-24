"""Downloads and YouTube links, and optimizing them."""

import json
import os
import subprocess
import threading
import time

import fakes
import pytest
import yulelog
from yulelog import config, videos

FAKE_YT_DLP = '''
import json, os, shutil, sys, time
here, args = os.path.dirname(os.path.abspath(__file__)), sys.argv[1:]
with open(os.path.join(here, "calls"), "a") as fh:
    fh.write(json.dumps(args) + "\\n")
say = json.load(open(os.path.join(here, "say.json")))
if say.get("error") or (say.get("no_sections") and "--download-sections" in args):
    sys.exit(print("ERROR: [youtube] abc: " + (say.get("error") or "HTTP Error 403: Forbidden")) or 1)
if "--skip-download" in args:
    print(json.dumps(say["info"]))
else:
    out = args[args.index("-o") + 1].replace("%(ext)s", "f1.mp4.part")
    with open(out, "wb") as fh:
        fh.write(b"x" * 5_000_000)
    time.sleep(1.5)
    os.remove(out)
    shutil.copy(os.path.join(here, "source.mkv"), args[args.index("-o") + 1].replace("%(ext)s", "mkv"))
'''


def make(path, secs=8, size="320x180", fps=30, extra=()):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={fps}:d={secs}",
                    "-f", "lavfi", "-i", f"sine=d={secs}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
                    "-c:a", "aac", *extra, str(path)], check=True)
    return path


def frame(path, at_end):
    seek = ["-sseof", "-0.5"] if at_end else []
    out = subprocess.run(["ffmpeg", "-v", "error", *seek, "-i", str(path), "-vf", "scale=80:45,format=gray", "-an",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    return out[-3600:] if at_end else out[:3600]


def diff(a, b):
    assert len(a) == len(b) == 3600
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


@pytest.fixture
def lib(tmp_path):
    (tmp_path / "videos").mkdir()
    return tmp_path


def run(action, tmp, **settings):
    seen = []
    result = yulelog.Plugin().run(action, {}, {"settings": settings, "data_dir": str(tmp),
                                               "report_progress": lambda p, m=None: seen.append((p, m))})
    assert not (tmp / "video-work").exists()
    assert not [f for _, _, fs in os.walk(tmp) for f in fs if f.endswith(".part")]
    return result, seen


@pytest.mark.parametrize("codec, name", [("h264", "h264"), ("h265", "hevc")])
def test_optimize_shrinks_and_loops(lib, codec, name):
    src = make(lib / "fire.mkv", size="1280x720", fps=60, extra=("-vf", "fade=in:d=8"))
    _srv, base = fakes.static({"/fire.mkv": src.read_bytes()})
    result, seen = run("download_video", lib, video_download_url=f"{base}/fire.mkv", opt_codec=codec, opt_resolution="720")
    assert result["status"] == "ok" and "Reload Video List" in result["message"], result
    out = lib / "videos" / f"fire (720p {videos.LABELS[codec]}).mp4"
    assert out.stat().st_size < src.stat().st_size
    streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)],
                                        capture_output=True, text=True).stdout)["streams"]
    v, a = streams
    assert (v["codec_name"], v["width"], v["height"], v["avg_frame_rate"], v["pix_fmt"]) == (name, 1280, 720, "30/1", "yuv420p")
    assert float(v["duration"]) == pytest.approx(6, abs=0.15) and abs(float(a["duration"]) - float(v["duration"])) < 0.1
    assert diff(frame(out, True), frame(out, False)) < 6 < diff(frame(src, True), frame(src, False))
    assert all(0 <= p <= 100 for p, _ in seen)


def test_cuts_length_sound_and_no_loop(lib):
    make(lib / "videos" / "fire.mp4", secs=70, size="160x90")
    opt = dict(videos.options({"opt_loop": False, "opt_sound": False, "opt_skip_start": 5, "opt_skip_end": 3}), length=20)
    name, summary = videos.optimize(str(lib / "videos" / "fire.mp4"), str(lib / "videos"), "fire", opt, str(lib), lambda *a: None)
    info = videos.probe(str(lib / "videos" / name))
    assert info["duration"] == pytest.approx(20, abs=0.15) and not info["audio"] and "0:20" in summary
    with pytest.raises(ValueError, match="nothing is left"):
        videos.plan({"duration": 9, "fps": 30}, dict(opt, skip_start=8))


@pytest.mark.parametrize("codec", ["h264", "h265"])
def test_hardware_arguments(codec):
    opt = videos.options({"opt_encoder": "hardware", "opt_codec": codec, "video_encoder": "h264_vaapi"})
    assert opt["hardware"] and opt["channel_encoder"] == "vaapi" and not videos.options({})["hardware"]
    info = {"duration": 100, "fps": 30, "width": 1920, "height": 1080, "index": 0, "audio": True, "kbps": 20000}
    family = {"h264": "h264", "h265": "hevc"}[codec]
    known = {}
    for kind, modes in videos.HARDWARE.items():
        for mode in modes:
            p = videos.plan(info, opt, (kind, mode))
            assert f"{family}_{kind}" in p["out"] and p["out"][1] == "[hw]" and p["graph"].endswith("[hw]")
            assert "-crf" not in p["out"] and "-pix_fmt" not in p["out"]
            assert ("hwupload" in p["graph"]) == (kind == "vaapi") == bool(p["before"])
            # every private option is one this FFmpeg's encoder knows
            text = known.setdefault(kind, subprocess.run(["ffmpeg", "-hide_banner", "-h", f"encoder={family}_{kind}"],
                                                         capture_output=True, text=True).stdout)
            if "AVOptions" in text:
                for name in {"-rc", "-cq", "-qp", "-rc_mode", "-preset"} & set(p["out"]):
                    assert f"  {name} " in text, (kind, name)


def test_hardware_falls_back_to_the_cpu(lib, monkeypatch):
    source = make(lib / "src.mp4")
    _srv, base = fakes.static({"/fire.mp4": source.read_bytes()})
    go = lambda: run("download_video", lib, video_download_url=f"{base}/fire.mp4", opt_encoder="hardware",  # noqa: E731
                     video_encoder="h264_qsv")[0]
    tried = []
    real = videos.hardware_args
    monkeypatch.setattr(videos, "hardware_args", lambda kind, mode, *a: tried.append((kind, mode)) or real(kind, mode, *a))
    result = go()                                       # there is no GPU where the tests run
    assert result["status"] == "ok" and "on the CPU because" in result["message"], result
    assert tried[0] == ("qsv", "bitrate") and len(tried) == 6
    # stands in for a working chip
    monkeypatch.setattr(videos, "hardware_args", lambda *a: ["-c:v", "libx264", "-preset", "ultrafast"])
    result = go()
    assert "converted with Intel Quick Sync" in result["message"], result
    # passes the check, then fails on the real video
    calls = []
    monkeypatch.setattr(videos, "hardware_args", lambda *a: calls.append(1) or (
        ["-c:v", "libx264"] if len(calls) == 1 else ["-c:v", "nonsense"]))
    result = go()
    assert len(calls) == 2 and "on the CPU because" in result["message"], result
    assert len(config.library_videos(str(lib))) == 3


def test_plan_sizes():
    opt = videos.options({})
    info = {"duration": 100, "fps": 30, "width": 3840, "height": 2160, "index": 0, "audio": True, "kbps": 20000}
    assert opt["length"] == 3600 and opt["codec"] == "h264"
    p = videos.plan(info, opt)
    assert (p["width"], p["height"]) == (1920, 1080) and "4500k" in p["out"]
    assert "900k" in videos.plan(dict(info, kbps=900), opt)["out"]                  # never bigger than the original
    small = videos.plan(dict(info, width=641, height=361), opt)
    assert (small["width"], small["height"]) == (640, 360)
    assert videos.plan(dict(info, width=1080, height=1920), dict(opt, height=720))["height"] == 1280
    assert videos.plan(info, dict(opt, height=0))["height"] == 2160


def test_download_that_is_not_a_video_is_kept_with_a_warning(lib):
    (lib / "videos" / "mine.mp4").write_bytes(b"mine")
    _srv, base = fakes.static({"/fire.mp4": b"not a video"})
    result, _ = run("download_video", lib, video_download_url=f"{base}/fire.mp4")
    assert result["status"] == "partial" and "optimizing it failed" in result["message"]
    assert (lib / "videos" / "fire.mp4").read_bytes() == b"not a video"
    assert (lib / "videos" / "mine.mp4").read_bytes() == b"mine"


def test_direct_link(lib):
    source = make(lib / "src.mp4")
    _srv, base = fakes.static({"/My%20fire.mp4": source.read_bytes()})
    result, _ = run("download_video", lib, video_download_url=f"{base}/My%20fire.mp4")
    assert result["status"] == "ok" and config.library_videos(str(lib)) == ["My fire (180p H.264).mp4"], result
    run("download_video", lib, video_download_url=f"{base}/My%20fire.mp4", opt_after_download=False)
    run("download_video", lib, video_download_url=f"{base}/My%20fire.mp4", opt_after_download=False)
    assert config.library_videos(str(lib))[1:] == ["My fire 2.mp4", "My fire.mp4"]
    assert run("download_video", lib, video_download_url="file:///etc/passwd")[0]["status"] == "error"


@pytest.fixture
def youtube(lib, monkeypatch):
    vendor = lib / "vendor"
    vendor.mkdir()
    (vendor / "yt-dlp").write_text(FAKE_YT_DLP)
    make(vendor / "source.mkv")
    monkeypatch.setattr(videos, "VENDOR", str(vendor))

    def go(url="https://youtu.be/L_LUpnjgPso?list=RDabc&si=x", settings=None, **say):
        (vendor / "calls").write_text("")
        say.setdefault("info", {"id": "abc", "title": "Cozy: Fire / 10 \"hours\"", "duration": 8, "live_status": "not_live",
                                "uploader": "Steve", "filesize_approx": 1e7, "license": "Creative Commons Attribution"})
        (vendor / "say.json").write_text(json.dumps(say))
        result, seen = run("download_video", lib, video_download_url=url, **(settings or {}))
        return result, [json.loads(x) for x in (vendor / "calls").read_text().splitlines()], seen
    return go


def test_youtube(youtube, lib):
    result, calls, seen = youtube()
    assert result["status"] == "ok", result
    assert config.library_videos(str(lib)) == ["Cozy Fire 10 hours (180p H.264).mp4"]
    assert "By Steve, license: Creative Commons" in result["message"]
    for args in calls:
        assert args[-2:] == ["--", "https://www.youtube.com/watch?v=L_LUpnjgPso"] and "--no-playlist" in args
        assert args[args.index("--use-extractors") + 1] == "youtube" and "--ignore-config" in args
    assert "--download-sections" not in calls[1] and any(p == 20 and m == "Downloading: 5 MB of about 10 MB" for p, m in seen), seen


def test_long_youtube_video_fetches_only_the_part(youtube):
    long = {"id": "abc", "title": "Fire", "duration": 36000}
    result, calls, _ = youtube(info=long, settings={"opt_skip_start": 30})
    assert calls[1][calls[1].index("--download-sections") + 1] == "*30-3635" and result["status"] == "ok", result
    assert "0:05" in result["message"] or "0:06" in result["message"]               # the skip was not applied twice
    result, calls, _ = youtube(info=long, no_sections=True)
    assert result["status"] == "error" and len(calls) == 2 and "over 3 hours" in result["message"]
    result, calls, _ = youtube(info=dict(long, duration=9000), no_sections=True)
    assert result["status"] == "ok" and len(calls) == 3                             # fetched whole instead
    result, calls, _ = youtube(info=long, settings={"opt_after_download": False, "download_minutes": "25", "opt_skip_start": 9})
    assert calls[1][calls[1].index("--download-sections") + 1] == "*0-1505" and result["status"] == "ok"


def test_entire_youtube_video(youtube):
    long = {"id": "abc", "title": "Fire", "duration": 36000, "filesize_approx": 1000}
    for value in (0, "0"):
        result, calls, _ = youtube(info=long, settings={"download_minutes": value})
        assert result["status"] == "ok" and len(calls) == 2 and "--download-sections" not in calls[1], result
    result, calls, _ = youtube(info=dict(long, filesize_approx=1e15), settings={"download_minutes": 0})
    assert "ot enough free disk space" in result["message"] and len(calls) == 1


@pytest.mark.parametrize("convert", [True, False])
def test_download_limit_on_a_direct_link(lib, convert):
    source = make(lib / "src.mp4", secs=90, size="160x90", extra=("-g", "30"))
    _srv, base = fakes.static({"/fire.mp4": source.read_bytes()})
    for minutes, secs in ((1, 60), (0, 88 if convert else 90)):
        result, _ = run("download_video", lib, video_download_url=f"{base}/fire.mp4", opt_after_download=convert,
                        download_minutes=minutes)
        name = result["message"].split("'")[1]
        assert videos.probe(str(lib / "videos" / name))["duration"] == pytest.approx(secs, abs=0.3), result


def test_youtube_refusals(youtube, lib):
    assert "Try again later" in youtube(error="Sign in to confirm you\u2019re not a bot")[0]["message"]
    assert "live stream" in youtube(info={"id": "abc", "live_status": "is_live"})[0]["message"]
    assert "single video" in youtube(info={})[0]["message"]
    assert config.library_videos(str(lib)) == []
    for url, yes in (("https://www.youtube.com/watch?v=a", True), ("https://youtu.be/a", True),
                     ("https://youtube.com.evil.example/a", False), ("https://example.com/youtube.com", False)):
        assert videos.is_youtube(url) is yes


def test_stop_and_one_download_at_a_time(lib):
    source = make(lib / "src.mp4", secs=60, size="1920x1080")
    _srv, base = fakes.static({"/fire.mp4": source.read_bytes()})
    assert "Nothing" in run("stop_download", lib)[0]["message"]
    got, stage = {}, []
    ctx = {"settings": {"video_download_url": f"{base}/fire.mp4", "opt_codec": "h265"}, "data_dir": str(lib),
           "report_progress": lambda p, m=None: stage.append(m)}
    t = threading.Thread(target=lambda: got.update(yulelog.Plugin().run("download_video", {}, ctx)))
    t.start()
    while not any("Optimizing" in m for m in stage):
        time.sleep(0.1)
    assert "another video" in yulelog.Plugin().run("download_video", {}, ctx)["message"].lower()
    assert "Stopping" in yulelog.Plugin().run("stop_download", {}, ctx)["message"]
    t.join(15)
    assert got["message"].startswith("Stopped") and os.listdir(lib / "videos") == []


def test_every_kind_of_youtube_link(youtube):
    vid = "L_LUpnjgPso"
    plain = f"https://www.youtube.com/watch?v={vid}"
    for url in (plain, f"{plain}&list=PLx123456&index=2", f"{plain}&list=RD{vid}&start_radio=1", f"{plain}&t=30s",
                f"https://youtu.be/{vid}?si=abc", f"https://youtu.be/{vid}?list=PLx", f"https://www.youtube.com/shorts/{vid}",
                f"https://www.youtube.com/live/{vid}?si=x", f"https://www.youtube.com/embed/{vid}",
                f"https://m.youtube.com/watch?app=desktop&v={vid}", f"https://music.youtube.com/watch?v={vid}&list=x"):
        assert videos.youtube_video(url) == plain, url
    for url in ("https://www.youtube.com/@somebody", "https://www.youtube.com/playlist?list=PLx123", "https://youtu.be/",
                "https://www.youtube.com/", "https://www.youtube.com/watch?v=--exec"):
        assert videos.youtube_video(url) is None, url
    result, calls, _ = youtube(url=f"  youtube.com/watch?v={vid}&list=PLx ")
    assert result["status"] == "ok" and calls[0][-1] == plain
    result, calls, _ = youtube(url="https://www.youtube.com/@somebody")
    assert "single video" in result["message"] and calls == []


def test_bundled_downloader_accepts_the_plain_link():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import yt_dlp; "
            "y = yt_dlp.YoutubeDL({'allowed_extractors': ['youtube'], 'quiet': True}); "
            "print([k for k, ie in y._ies.items() if ie.suitable(sys.argv[2])])")
    res = subprocess.run([videos._python(), "-c", code, os.path.join(videos.VENDOR, "yt-dlp"),
                          videos.youtube_video("https://youtu.be/L_LUpnjgPso?list=PLx")], capture_output=True, text=True)
    assert "Youtube" in res.stdout, res.stderr


def test_bundled_downloader_runs(tmp_path):
    engine = videos._javascript_engine()
    assert engine and os.access(engine, os.X_OK)
    res = subprocess.run([*videos._yt_dlp("-v", "notaurl")], capture_output=True, text=True, timeout=60)
    assert "JS runtimes: quickjs" in res.stderr and "yt_dlp_ejs" in res.stderr
    assert "isn't a link" in videos._youtube_error("ERROR: No suitable extractor found for URL notaurl")
