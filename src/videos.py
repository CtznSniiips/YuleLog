"""Getting videos into the library: downloads and YouTube links, optimized on the way in.
Videos people add themselves are never changed.

Runs in Dispatcharr's background worker as one job at a time. Nothing here needs
Django. YouTube links use the bundled yt-dlp with the bundled QuickJS engine."""

import fcntl
import json
import logging
import math
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from contextlib import contextmanager

from . import config as _config

logger = logging.getLogger(__name__)

VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
MAX_DOWNLOAD_BYTES = 2 * 1024 ** 3
RESERVE_BYTES = 512 * 1024 ** 2
FULL_DOWNLOAD_MAX = 3 * 3600          # longest video fetched whole when only a part is wanted
BLEND_SECS = 2.0
YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")

# (constant quality, most kbps at 1080p); the limit scales with the picture size
QUALITY = {
    "h264": {"best": (20, 8000), "balanced": (23, 4500), "small": (26, 2500)},
    "h265": {"best": (22, 5000), "balanced": (25, 3000), "small": (28, 1700)},
}
LABELS = {"h264": "H.264", "h265": "H.265"}

# Hardware encoders, in the order they are tried, and the ways to ask each for a
# file: some chips lack one or the other.
HARDWARE = {"nvenc": ("quality", "bitrate"), "qsv": ("bitrate", "quality"), "vaapi": ("bitrate", "quality")}
HARDWARE_LABELS = {"nvenc": "NVIDIA NVENC", "qsv": "Intel Quick Sync", "vaapi": "VAAPI"}


class Stopped(Exception):
    pass


def is_youtube(url):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme in ("http", "https") and (parts.hostname or "").lower() in YOUTUBE_HOSTS


def youtube_video(url):
    """The plain link of the one video a YouTube link points at, or None. Links
    copied from a playlist or mix carry a list too, which yt-dlp treats as a playlist."""
    parts = urllib.parse.urlsplit(url)
    path = [p for p in parts.path.split("/") if p]
    found = (urllib.parse.parse_qs(parts.query).get("v") or [""])[0]
    if not found and path:
        if parts.hostname.lower() == "youtu.be":
            found = path[0]
        elif len(path) > 1 and path[0] in ("shorts", "live", "embed", "v"):
            found = path[1]
    return f"https://www.youtube.com/watch?v={found}" if re.fullmatch(r"[\w-]{11}", found, re.ASCII) else None


def options(settings):
    g = lambda key: _config.gget(settings, key)  # noqa: E731
    return {
        "height": _config._int(g("opt_resolution"), 0),
        "codec": g("opt_codec") if g("opt_codec") in QUALITY else "h264",
        "quality": g("opt_quality") if g("opt_quality") in QUALITY["h264"] else "balanced",
        "skip_start": max(0, _config._int(g("opt_skip_start"), 0)),
        "skip_end": max(0, _config._int(g("opt_skip_end"), 0)),
        "length": max(0, _config._int(g("download_minutes"), 60)) * 60,
        "sound": _config._bool(g("opt_sound"), True),
        "loop": _config._bool(g("opt_loop"), True),
        "fps": _config._int(g("output_fps"), 30) or 30,
        "hardware": g("opt_encoder") == "hardware",
        "channel_encoder": str(g("video_encoder")).rpartition("_")[2],
        "vaapi_device": str(g("vaapi_device") or "/dev/dri/renderD128"),
    }


# ------------------------------------------------------------------ one job at a time
def _lock_path(data_dir):
    return os.path.join(data_dir, ".video-job.lock")


def _stop_path(data_dir):
    return os.path.join(data_dir, ".video-job.stop")


@contextmanager
def job(data_dir):
    """Hold the job lock; yields an empty working folder."""
    os.makedirs(data_dir, exist_ok=True)
    work = os.path.join(data_dir, "video-work")
    with open(_lock_path(data_dir), "a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("another video is still being downloaded; wait for it, or click 'Stop Download'") from None
        shutil.rmtree(work, ignore_errors=True)         # left by a job that was cut off
        os.makedirs(work)
        try:
            os.remove(_stop_path(data_dir))
        except OSError:
            pass
        try:
            yield work
        finally:
            shutil.rmtree(work, ignore_errors=True)


def request_stop(data_dir):
    """Ask the running job to stop. False if nothing is running."""
    os.makedirs(data_dir, exist_ok=True)
    with open(_lock_path(data_dir), "a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except OSError:
            pass
    with open(_stop_path(data_dir), "w"):
        return True


def _run(cmd, data_dir, on_line, what, on_tick=None):
    """Run a program, hand its output to on_line, and stop it when asked to."""
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    nice = shutil.which("nice")
    proc = subprocess.Popen(([nice, "-n", "10"] if nice else []) + cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                            env=env, start_new_session=True)
    state = {"stopped": False, "done": False}

    def watch():
        while not state["done"]:
            if os.path.exists(_stop_path(data_dir)):
                state["stopped"] = True
                _kill(proc)
                return
            if on_tick:
                try:
                    on_tick()
                except Exception as exc:  # noqa: BLE001 - keep watching for a stop
                    logger.debug("progress update failed: %s", exc)
            time.sleep(1)
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    tail = deque(maxlen=30)
    try:
        for line in proc.stdout:
            line = line.strip()
            if line and not on_line(line):
                tail.append(line)
        code = proc.wait()
    except BaseException:
        _kill(proc)
        raise
    finally:
        state["done"] = True
    if state["stopped"]:
        raise Stopped()
    if code:
        logger.warning("YuleLog %s failed (%s): %s", what, code, " | ".join(tail))
        errors = [t for t in tail if "error" in t.lower()] or list(tail)
        raise RuntimeError((errors[-1] if errors else f"{what} failed")[:400])


def _kill(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(5)
            return
        except subprocess.TimeoutExpired:
            pass


# ------------------------------------------------------------------ files
def _bin(name):
    return os.environ.get(f"YULELOG_{name.upper()}") or shutil.which(name) or name


def clean_name(name, limit=120):
    name = "".join(ch if ch.isalnum() or ch in " ._-()[]" else " " for ch in str(name or ""))
    return re.sub(r"\s+", " ", name).strip(" .")[:limit].strip(" .")


def free_name(folder, stem, ext):
    """A file name that isn't taken: "Fire.mp4", "Fire 2.mp4", ..."""
    n, name = 1, f"{stem}{ext}"
    while os.path.exists(os.path.join(folder, name)):
        n += 1
        name = f"{stem} {n}{ext}"
    return name


def _need_space(folder, size):
    free = shutil.disk_usage(folder).free
    if free < size + RESERVE_BYTES:
        raise RuntimeError(f"not enough free disk space (about {_size(size)} needed, {_size(free)} free)")


def _size(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


def _clock(secs):
    secs = int(round(secs))
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def probe(path):
    """What Optimize needs to know about a file; ValueError if it isn't a video."""
    res = subprocess.run([_bin("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("this file has no video FFmpeg can read")

    def num(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    total = num((data.get("format") or {}).get("duration"))
    duration = num(video.get("duration")) or total
    if not duration:
        raise ValueError("FFmpeg can't tell how long this video is")
    a, _, b = str(video.get("avg_frame_rate") or "0/1").partition("/")
    size = os.path.getsize(path)
    audio = next((i for i, s in enumerate(s for s in streams if s.get("codec_type") == "audio")), None)
    return {"duration": min(duration, total or duration), "fps": num(a) / num(b) if num(b) else 0.0,
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0), "index": video["index"],
            "audio": audio is not None, "size": size,
            "kbps": (num(video.get("bit_rate")) or size * 8 / max(total, duration)) / 1000}


# ------------------------------------------------------------------ optimize
def hardware_args(kind, mode, codec, crf, limit, gop):
    """FFmpeg arguments for a hardware encoder."""
    out = ["-c:v", f"{'hevc' if codec == 'h265' else 'h264'}_{kind}", "-g", gop]
    cap = ["-maxrate", f"{limit}k", "-bufsize", f"{limit * 2}k"]
    level = str(crf + 2)                                # their scale runs a little richer than x264's
    if kind == "nvenc":
        out += ["-preset", "p5", "-rc", "vbr"] + (["-cq", level, "-b:v", "0"] if mode == "quality" else
                                                  ["-b:v", f"{limit * 7 // 10}k"]) + cap
    elif mode == "bitrate":
        out += (["-rc_mode", "VBR"] if kind == "vaapi" else []) + ["-b:v", f"{limit * 7 // 10}k"] + cap
    else:
        out += ["-rc_mode", "CQP", "-qp", level] if kind == "vaapi" else ["-global_quality", level]
    return out + (["-tag:v", "hvc1"] if codec == "h265" else [])


def _upload(kind):
    """What the picture has to go through before a hardware encoder takes it."""
    return "format=nv12,hwupload" if kind == "vaapi" else "format=nv12"


def find_hardware(opt, p):
    """The first (encoder, mode) that really works here, or None. The one chosen
    for the channels is tried first."""
    first = opt["channel_encoder"]
    for kind in sorted(HARDWARE, key=lambda k: k != first):
        for mode in HARDWARE[kind]:
            cmd = [_bin("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", *_device(kind, opt),
                   "-f", "lavfi", "-i", f"testsrc2=s={p['width']}x{p['height']}:r=30", "-frames:v", "15", "-vf", _upload(kind),
                   *hardware_args(kind, mode, opt["codec"], p["crf"], p["limit"], p["gop"]), "-f", "null", "-"]
            try:
                res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30)
                if res.returncode == 0:
                    return kind, mode
                why = (res.stderr.strip().splitlines() or ["no reason given"])[0]
            except (OSError, subprocess.TimeoutExpired) as exc:
                why = str(exc)
            logger.info("YuleLog can't convert with %s (%s): %s", HARDWARE_LABELS[kind], mode, why[:200])
    return None


def _device(kind, opt):
    return ["-vaapi_device", opt["vaapi_device"]] if kind == "vaapi" else []


def plan(info, opt, hardware=None):
    """Work out the cut, the size and the FFmpeg arguments (without file names).
    ``hardware`` is an (encoder, mode) from find_hardware, or None for the CPU."""
    start = opt["skip_start"]
    length = info["duration"] - start - opt["skip_end"]
    if length < 2:
        raise ValueError(f"nothing is left after skipping: the video is only {_clock(info['duration'])} long")
    if opt["length"]:
        length = min(length, opt["length"] + (BLEND_SECS if opt["loop"] else 0))
    fps = min(info["fps"] or opt["fps"], opt["fps"])
    length -= 2 / fps                                   # the last frames may not be where the header says
    blend = min(BLEND_SECS, length / 4) if opt["loop"] else 0
    out_length = length - blend
    height = info["height"]
    if opt["height"] and min(info["width"], info["height"]) > opt["height"]:
        # "1080p" is the short side, so upright videos aren't squeezed
        height = round(info["height"] * opt["height"] / min(info["width"], info["height"]))
    height -= height % 2
    width = round(info["width"] * height / max(1, info["height"]) / 2) * 2
    crf, cap = QUALITY[opt["codec"]][opt["quality"]]
    limit = cap * (width * height / (1920 * 1080)) ** 0.75
    limit = int(max(300, min(limit, info["kbps"] or limit)))        # never bigger than it was
    threads = max(1, (os.cpu_count() or 2) // 2)        # leave room for channels that are playing

    clean = f"yadif=deint=interlaced,fps={fps:.6g},scale={width}:{height},setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
    v, a = f"0:{info['index']}", "0:a:0"
    with_audio = info["audio"] and opt["sound"]
    if blend:
        # start a little way in, and finish by fading into the part that was
        # skipped: the last frame is then followed by the first one
        inputs = [("-ss", f"{start + blend:.3f}", "-t", f"{length - blend:.3f}"), ("-ss", f"{start:.3f}", "-t", f"{blend:.3f}")]
        graph = [f"[{v}]{clean}[v0]", f"[1:{info['index']}]{clean}[v1]",
                 f"[v0][v1]xfade=transition=fade:duration={blend:.3f}:offset={out_length - blend:.3f},format=yuv420p[v]"]
        if with_audio:
            tidy = "aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo"
            graph += [f"[{a}]{tidy},apad,atrim=0:{out_length:.3f}[a0]", f"[1:a:0]{tidy},apad,atrim=0:{blend:.3f}[a1]",
                      f"[a0][a1]acrossfade=d={blend:.3f}:c1=qsin:c2=qsin[a]"]
    else:
        inputs = [("-ss", f"{start:.3f}", "-t", f"{length:.3f}")]
        graph = [f"[{v}]{clean}[v]"]
        if with_audio:
            graph += [f"[{a}]aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo[a]"]
    gop = str(max(1, round(fps * 4)))                   # random start lands on a keyframe
    out = ["-map", "[v]"] + (["-map", "[a]", "-c:a", "aac", "-b:a", "160k"] if with_audio else ["-an"])
    before = []
    if hardware:
        before = _device(hardware[0], opt)
        graph.append(f"[v]{_upload(hardware[0])}[hw]")
        out[1] = "[hw]"
        out += hardware_args(*hardware, opt["codec"], crf, limit, gop)
    elif opt["codec"] == "h265":
        out += ["-pix_fmt", "yuv420p", "-crf", str(crf), "-c:v", "libx265", "-preset", "veryfast", "-tag:v", "hvc1", "-x265-params",
                f"log-level=error:pools={threads}:keyint={gop}:vbv-maxrate={limit}:vbv-bufsize={limit * 2}"]
    else:
        out += ["-pix_fmt", "yuv420p", "-crf", str(crf), "-c:v", "libx264", "-preset", "medium", "-threads", str(threads), "-g", gop,
                "-maxrate", f"{limit}k", "-bufsize", f"{limit * 2}k"]
    out += ["-map_metadata", "-1", "-movflags", "+faststart", "-f", "mp4"]
    return {"crf": crf, "limit": limit, "gop": gop, "before": before, "inputs": inputs, "graph": ";".join(graph), "out": out, "length": out_length, "width": width,
            "height": height, "max_bytes": int((limit + 160) * 1000 / 8 * out_length), "threads": threads}


def optimize(source, folder, stem, opt, data_dir, progress):
    """Convert ``source`` into ``folder``. Returns (file name, summary)."""
    if not opt["hardware"]:
        return _convert(source, folder, stem, opt, data_dir, progress, None, "")
    progress(0.0, "Optimizing: checking the hardware encoder")
    hardware = find_hardware(opt, plan(probe(source), opt))
    if hardware:
        try:
            return _convert(source, folder, stem, opt, data_dir, progress, hardware,
                            f", converted with {HARDWARE_LABELS[hardware[0]]}")
        except RuntimeError as exc:
            logger.warning("YuleLog hardware conversion failed, using the CPU: %s", exc)
    return _convert(source, folder, stem, opt, data_dir, progress, None,
                    ", converted on the CPU because no hardware encoder worked; the Dispatcharr log says why")


def _convert(source, folder, stem, opt, data_dir, progress, hardware, how):
    info = probe(source)
    p = plan(info, opt, hardware)
    _need_space(folder, min(p["max_bytes"], info["size"]))
    name = free_name(folder, f"{stem} ({min(p['width'], p['height'])}p {LABELS[opt['codec']]})", ".mp4")
    part = os.path.join(folder, f".{name}.part")
    cmd = [_bin("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-progress", "pipe:1", "-y", *p["before"]]
    for cut in p["inputs"]:
        cmd += [*cut, "-threads", str(p["threads"]), "-i", source]
    cmd += ["-filter_complex_threads", str(p["threads"]), "-filter_complex", p["graph"], *p["out"], part]
    began = time.monotonic()

    def on_line(line):
        key, eq, value = line.partition("=")
        if not eq or not re.fullmatch(r"[a-z_0-9]+", key):
            return False
        if key == "out_time_us" and value.lstrip("-").isdigit():
            done = min(0.99, max(0.0, int(value) / 1e6 / p["length"]))
            took = time.monotonic() - began
            left = f", about {max(1, math.ceil(took / done * (1 - done) / 60))} min left" if done > 0.01 and took > 10 else ""
            progress(done, f"Optimizing: {int(done * 100)}%{left}")
        return True
    try:
        _run(cmd, data_dir, on_line, "video conversion")
        made = probe(part)                              # only keep a file that reads back whole
        if made["duration"] < p["length"] - 1.5:
            raise RuntimeError(f"the new file is incomplete ({_clock(made['duration'])} of {_clock(p['length'])})")
        os.replace(part, os.path.join(folder, name))
    finally:
        try:
            os.remove(part)
        except OSError:
            pass
    return name, (f"{_clock(made['duration'])}, {made['width']}x{made['height']} {LABELS[opt['codec']]}, "
                  f"{_size(made['size'])} (was {_clock(info['duration'])}, {_size(info['size'])}){how}")


# ------------------------------------------------------------------ downloads
def _javascript_engine():
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower())
    path = os.path.join(VENDOR, f"qjs-linux-{arch}")
    if not arch or not os.path.isfile(path):
        return None
    if not os.access(path, os.X_OK):                    # zip imports drop the executable bit
        try:
            os.chmod(path, 0o755)
        except OSError as exc:
            logger.warning("YuleLog can't run its JavaScript engine: %s", exc)
            return None
    return path


def _python():
    cand = sys.executable
    if cand and os.path.basename(cand).startswith("python"):
        return cand
    return shutil.which("python3") or shutil.which("python") or "python3"


def _yt_dlp(*args):
    cmd = [_python(), os.path.join(VENDOR, "yt-dlp"), "--ignore-config", "--no-cache-dir", "--no-playlist",
           "--use-extractors", "youtube", "--no-warnings", "--color", "never"]
    engine = _javascript_engine()
    if engine:
        cmd += ["--js-runtimes", f"quickjs:{engine}"]
    ffmpeg = _bin("ffmpeg")
    if os.path.isabs(ffmpeg):
        cmd += ["--ffmpeg-location", os.path.dirname(ffmpeg)]
    return cmd + list(args)


def _youtube_error(exc):
    text = re.sub(r"^ERROR:\s*(\[[^\]]*\]\s*)?", "", str(exc))
    if "not a bot" in text or "HTTP Error 429" in text:
        return "YouTube is refusing downloads from this server right now. Try again later."
    if "No suitable extractor" in text or "Unsupported URL" in text:
        return "that isn't a link to a YouTube video"
    return text


def fetch_youtube(url, work, opt, data_dir, progress):
    """Download one YouTube video. Returns (path, title, options left to apply, note)."""
    url = youtube_video(url)
    if not url:
        raise ValueError("that YouTube link isn't for a single video; open the video and copy its link")
    found = {}

    def on_info(line):
        if line.startswith("{"):
            try:
                found.update(json.loads(line))
            except ValueError:
                return False
            return True
        return False
    height = opt["height"] or 2160
    # SDR only: YuleLog's channels are SDR and HDR would look washed out
    pick = ["-f", f"bv*[height<={height}][dynamic_range=SDR]+ba/b[height<={height}]/bv*[height<={height}]+ba/bv*+ba/b",
            "-S", f"res:{height},fps:30"]
    progress(0.0, "Looking up the video")
    try:
        _run(_yt_dlp(*pick, "--skip-download", "--print",
                     "%(.{id,title,duration,live_status,uploader,license,filesize_approx})j", "--", url), data_dir, on_info, "YouTube lookup")
    except RuntimeError as exc:
        raise RuntimeError(_youtube_error(exc)) from None
    if found.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise RuntimeError("that is a live stream; only finished videos can be downloaded")
    if not found.get("id"):
        raise RuntimeError("YouTube gave no details for that link; use the link of a single video")
    duration = float(found.get("duration") or 0)
    base = [*pick, "--merge-output-format", "mkv", "--newline", "--retries", "5",
            "-o", os.path.join(work, "download.%(ext)s"), "--progress-template", "download:YLP %(progress._percent_str)s"]

    # Progress goes by the size on disk: yt-dlp reports none while fetching part of
    # a video, and starts again from 0% for the sound.
    seen = {"most": 0}
    expect = 0.0

    def on_line(line):
        return line.startswith("YLP")

    def on_tick():
        got = 0
        for f in os.listdir(work):
            try:
                got += os.path.getsize(os.path.join(work, f))
            except OSError:
                pass
        seen["most"] = max(seen["most"], got)           # merging removes the separate streams
        if seen["most"]:
            done = min(0.99, seen["most"] / expect) if expect else 0.0
            progress(done, f"Downloading: {_size(seen['most'])}" + (f" of about {_size(expect)}" if expect else ""))

    end = opt["skip_start"] + opt["length"] + 5
    part = bool(opt["length"] and duration > 1.5 * end)
    tries = [["--download-sections", f"*{opt['skip_start']}-{end}"]] if part else []
    if not part or duration <= FULL_DOWNLOAD_MAX:
        tries.append([])
    for n, extra in enumerate(tries):
        whole = float(found.get("filesize_approx") or 0)
        expect = whole * (end - opt["skip_start"]) / duration if extra else whole
        try:
            if extra:
                progress(0.0, f"Downloading the first {_clock(end)} of {_clock(duration)}")
            else:                                       # the streams and the merged file exist side by side
                _need_space(work, 2 * whole)
            _run(_yt_dlp(*base, *extra, "--", url), data_dir, on_line, "YouTube download", on_tick)
            break
        except RuntimeError as exc:
            seen["most"] = 0
            for f in os.listdir(work):
                os.remove(os.path.join(work, f))
            if n + 1 == len(tries):
                hint = (" The video is over 3 hours, so YuleLog only tried the part you asked for. Set the download limit "
                        "to 0 to get all of it." if part and
                        duration > FULL_DOWNLOAD_MAX else "")
                raise RuntimeError(_youtube_error(exc) + hint) from None
    files = [os.path.join(work, f) for f in os.listdir(work) if f.startswith("download.") and not f.endswith(".part")]
    if not files:
        raise RuntimeError("YouTube sent no video")
    left = dict(opt, skip_start=0, skip_end=0) if extra else opt
    note = f"By {found['uploader']}" if found.get("uploader") else ""
    if found.get("license"):
        note += f"{', ' if note else ''}license: {found['license']}"
    return max(files, key=os.path.getsize), clean_name(found.get("title")) or found["id"], left, note


def fetch_file(url, work, data_dir, progress):
    """Download a direct link to a video file. Returns (path, name without extension)."""
    name = os.path.basename(urllib.parse.unquote(urllib.parse.urlsplit(url).path)) or "video.mp4"
    name = clean_name(name, 170) or "video.mp4"
    if not name.lower().endswith(_config.VIDEO_EXTS):
        name += ".mp4"
    path = os.path.join(work, name)
    req = urllib.request.Request(url, headers={"User-Agent": "YuleLog-Dispatcharr/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp, open(path, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        if total > MAX_DOWNLOAD_BYTES:
            raise ValueError("the file is larger than 2 GB")
        _need_space(work, total)
        got = 0
        while chunk := resp.read(1024 * 1024):
            if os.path.exists(_stop_path(data_dir)):
                raise Stopped()
            got += len(chunk)
            if got > MAX_DOWNLOAD_BYTES:
                raise ValueError("the file is larger than 2 GB")
            out.write(chunk)
            progress(got / total if total else 0.0, f"Downloaded {got // (1024 * 1024)} MB")
        if total and got != total:
            raise OSError(f"the download ended early ({got} of {total} bytes)")
    return path, os.path.splitext(name)[0]


def shorten(path, limit, data_dir):
    """Cut a file to ``limit`` seconds without re-encoding. Returns the file to use."""
    try:
        if not limit or probe(path)["duration"] <= limit + 10:
            return path
        out = os.path.join(os.path.dirname(path), "short" + os.path.splitext(path)[1])
        _run([_bin("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", path, "-t", str(limit),
              "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", out], data_dir, lambda line: False, "shortening")
        probe(out)
        return out
    except Stopped:
        raise
    except Exception as exc:  # noqa: BLE001 - the whole file is still good
        logger.warning("YuleLog kept the whole video, because it could not be shortened: %s", exc)
        return path


def download(settings, data_dir, report):
    url = str(settings.get("video_download_url") or "").strip()
    if re.match(r"(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", url, re.IGNORECASE):
        url = f"https://{url}"
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("enter a YouTube link or an http(s) link to a video file first")
    library = _config.video_dir(data_dir)
    os.makedirs(library, exist_ok=True)
    convert = _config._bool(_config.gget(settings, "opt_after_download"), True)
    opt = options(settings)
    if not convert:                                     # trimming is part of optimizing
        opt.update(skip_start=0, skip_end=0)
    share = 0.4 if convert else 1.0                     # how much of the progress bar is the download
    fetching = lambda done, text: report(int(done * share * 100), text)  # noqa: E731
    with job(data_dir) as work:
        note = ""
        if is_youtube(url):
            path, stem, opt, note = fetch_youtube(url, work, opt, data_dir, fetching)
        else:
            path, stem = fetch_file(url, work, data_dir, fetching)
        problem = None
        if convert:
            try:
                name, summary = optimize(path, library, stem, opt, data_dir, lambda done, text: report(
                    int((share + done * (1 - share)) * 100), text))
            except Stopped:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the download, it may be fine as it is
                problem = str(exc)
        if not convert or problem:
            path = shorten(path, opt["length"], data_dir)
            name = free_name(library, stem, os.path.splitext(path)[1])
            summary = _size(os.path.getsize(path))
            os.replace(path, os.path.join(library, name))
    message = f"Saved '{name}': {summary}."
    if problem:
        message = f"Saved '{name}' as downloaded ({summary}), because optimizing it failed: {problem}."
    return bool(problem), " ".join(x for x in (
        message, f"{note}." if note else "", "Click 'Reload Video List', then choose it in a channel's Video setting.") if x)
