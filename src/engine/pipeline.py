"""Build and run one YuleLog channel: an ffmpeg encoder fed by a video source,
an audio source (PCM pipe, live channel, or the video's own audio), optional
fireplace crackle, and the now-playing overlay. MPEG-TS goes to stdout."""

import collections
import json
import logging
import os
import signal
import subprocess
import tempfile
import threading
import time

from . import overlay as _overlay
from .audio import AudioFeeder, LiveAudioSource, MediaClock, PlaylistPlayer, ffmpeg_bin, ffprobe_bin
from .nowplaying import NowPlaying

log = logging.getLogger("yulelog.pipeline")

ENCODERS = ("libx264", "h264_nvenc", "h264_qsv", "h264_vaapi")
FILE_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".ts", ".ogv", ".gif")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


class Graph:
    """Collects ffmpeg inputs and filter chains."""

    def __init__(self):
        self.inputs = []      # list of arg lists
        self.filters = []

    def add_input(self, args):
        self.inputs.append(list(args))
        return len(self.inputs) - 1

    def args(self):
        out = []
        for a in self.inputs:
            out += a
        return out


# Encoder settings to try, in order. Some VAAPI drivers (e.g. Intel i965)
# only support constant-quality (CQP) rate control and reject a bitrate.
VARIANTS = {"h264_vaapi": ("bitrate", "cqp")}


def _encoder_args(out, encoder, variant=None):
    fps = int(out["fps"])
    kbps = int(out["video_kbps"])
    common = ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
              "-g", str(fps * 2)]
    if encoder == "h264_vaapi" and variant == "cqp":
        return ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "24", "-g", str(fps * 2)]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ll", "-rc", "cbr", *common]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", *common]
    if encoder == "h264_vaapi":
        return ["-c:v", "h264_vaapi", *common]
    return ["-c:v", "libx264", "-preset", out.get("preset") or "veryfast", "-tune", "zerolatency",
            "-profile:v", "high", "-keyint_min", str(fps), "-sc_threshold", "0", *common]


def _probe_cache_path(out=None):
    return (out or {}).get("probe_cache") or os.path.join(tempfile.gettempdir(), "yulelog-encoders.json")


def probe_encoder(out, encoder, variant=None, *, ttl=6 * 3600):
    """Encode a few test frames with the encoder; cached across workers so only
    the first channel start pays for it. Returns (ok, error_text)."""
    w, h, fps = int(out["width"]), int(out["height"]), int(out["fps"])
    device = out.get("vaapi_device") or "/dev/dri/renderD128"
    key = f"{encoder}|{variant}|{device}|{w}x{h}@{fps}|{out['video_kbps']}"
    path = _probe_cache_path(out)
    try:
        with open(path, encoding="utf-8") as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    hit = cache.get(key)
    if hit and time.time() - hit.get("at", 0) < ttl:
        return hit["ok"], hit.get("error", "")
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if encoder == "h264_vaapi":
        cmd += ["-vaapi_device", device]
    tail = "format=nv12,hwupload" if encoder == "h264_vaapi" else (
        "format=nv12" if encoder == "h264_qsv" else "format=yuv420p")
    cmd += ["-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r={fps}", "-frames:v", str(fps // 2 or 5),
            "-vf", tail, *_encoder_args(out, encoder, variant), "-f", "null", "-"]
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, timeout=20)
        ok = res.returncode == 0
        error = "" if ok else res.stderr.decode("utf-8", "replace").strip()[-600:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        ok, error = False, str(exc)
    cache[key] = {"ok": ok, "error": error, "at": time.time()}
    try:
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(tmp, path)
    except OSError:
        pass
    return ok, error


def choose_encoder(out):
    """(encoder, variant) to use: the configured hardware encoder in the first
    setting that works on this machine, else libx264."""
    wanted = out.get("encoder") or "libx264"
    if wanted == "libx264":
        return "libx264", None
    errors = []
    for variant in VARIANTS.get(wanted, (None,)):
        ok, error = probe_encoder(out, wanted, variant)
        if ok:
            if variant not in (None, "bitrate"):
                log.info("%s: using %s mode on this hardware", wanted, variant)
            return wanted, variant
        errors.append(error)
    log.warning("%s is not usable here; using libx264 (software). ffmpeg said: %s",
                wanted, " | ".join(e.splitlines()[-1] if e else "?" for e in errors))
    return "libx264", None


RANDOM_START_MIN_SECS = 60


def _probe_duration(path):
    res = subprocess.run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    return float(res.stdout.strip())


def _keyframe_at_or_before(path, at):
    """Time of the video keyframe at or before ``at`` (a seek lands on one)."""
    res = subprocess.run([ffprobe_bin(), "-v", "error", "-read_intervals", f"{at:.3f}%+#1", "-select_streams", "v:0",
                          "-show_entries", "packet=pts_time,dts_time", "-of", "csv=p=0", path],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    for line in res.stdout.splitlines():
        for value in line.split(","):
            try:
                return float(value)
            except ValueError:
                continue
    raise ValueError("no keyframe found")


def _ffconcat_quote(path):
    return "'" + str(path).replace("'", "'\\''") + "'"


def random_lap(path, out_dir=None, rng=None):
    """Write an ffconcat playlist that plays one full lap of ``path`` starting
    at a random keyframe: from there to the end, then from the start back to
    it. Looped with -stream_loop it plays the whole file in order. (Plain -ss
    with -stream_loop would restart every loop at the same point and never
    show the part before it.) Returns (playlist path, start seconds), or None
    when the file is too short or can't be read."""
    import random as _random
    rng = rng or _random.SystemRandom()
    try:
        duration = _probe_duration(path)
        if duration < RANDOM_START_MIN_SECS:
            return None
        start = _keyframe_at_or_before(path, rng.uniform(0, duration * 0.98))
    except Exception as exc:
        log.info("random start skipped for %s: %s", os.path.basename(path), exc)
        return None
    if start < 1.0:
        return None
    fd, lap = tempfile.mkstemp(prefix="yulelog-lap-", suffix=".ffconcat", dir=out_dir)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("ffconcat version 1.0\n"
                 f"file {_ffconcat_quote(path)}\ninpoint {start:.6f}\n"
                 f"file {_ffconcat_quote(path)}\noutpoint {start:.6f}\n")
    return lap, start


def build_command(cfg, *, audio_fd=None, overlay_fd=None, overlay_geom=None, encoder=None, variant=None):
    """Return the ffmpeg argument list for a channel config."""
    out = cfg["output"]
    w, h, fps = int(out["width"]), int(out["height"]), int(out["fps"])
    encoder = encoder or out.get("encoder") or "libx264"
    video = cfg["video"]
    audio = cfg["audio"]
    crackle = cfg.get("crackle")
    g = Graph()
    head = [ffmpeg_bin(), "-hide_banner", "-loglevel", "warning", "-nostdin"]
    if encoder == "h264_vaapi":
        head += ["-vaapi_device", out.get("vaapi_device") or "/dev/dri/renderD128"]

    live_args = ["-analyzeduration", "3000000", "-probesize", "4000000",
                 "-fflags", "+genpts+discardcorrupt"]
    kind = video["kind"]
    if kind == "file" and video.get("lap"):
        vi = g.add_input(["-stream_loop", "-1", "-re", "-f", "concat", "-safe", "0", "-i", video["lap"]])
    elif kind == "file":
        vi = g.add_input(["-stream_loop", "-1", "-re", "-i", video["path"]])
    elif kind == "image":
        vi = g.add_input(["-loop", "1", "-framerate", str(fps), "-re", "-i", video["path"]])
    elif kind == "live":
        vi = g.add_input([*live_args, "-i", video["url"]])
    else:  # black
        vi = g.add_input(["-re", "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}"])

    keep_ts = audio["kind"] == "video" and kind == "live"
    pre = "setpts=PTS-STARTPTS," if keep_ts else ""
    post = "" if keep_ts else f",setpts=N/({fps}*TB)"
    g.filters.append(
        f"[{vi}:v]{pre}scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bicubic,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps}{post}[bg]"
    )
    vlabel = "bg"
    if overlay_fd is not None and overlay_geom is not None:
        ofps = _overlay.overlay_fps(fps)
        oi = g.add_input(["-f", "rawvideo", "-pix_fmt", "rgba",
                          "-s", f"{overlay_geom.w}x{overlay_geom.h}", "-framerate", str(ofps),
                          "-i", f"pipe:{overlay_fd}"])
        g.filters.append(f"[{oi}:v]setpts=N/({ofps}*TB)[ovl]")
        g.filters.append(f"[bg][ovl]overlay=x={overlay_geom.x}:y={overlay_geom.y}:format=auto:"
                         f"eof_action=repeat:repeatlast=1[vo]")
        vlabel = "vo"
    tail = "format=nv12,hwupload" if encoder == "h264_vaapi" else (
        "format=nv12" if encoder == "h264_qsv" else "format=yuv420p")
    g.filters.append(f"[{vlabel}]{tail}[vout]")

    # ---- audio
    norm = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    akind = audio["kind"]
    main = None
    if akind == "pcm":
        ai = g.add_input(["-f", "s16le", "-ar", "48000", "-ac", "2",
                          "-i", f"pipe:{audio_fd}"])
        g.filters.append(f"[{ai}:a]{norm},asetpts=N/SR/TB[amain]")
        main = "amain"
    elif akind == "live":
        ai = g.add_input([*live_args, "-i", audio["url"]])
        # regenerate timestamps from the sample count: live radio restreams often
        # jump at song boundaries, which otherwise causes stutters and gaps
        g.filters.append(f"[{ai}:a:0]{norm},asetpts=N/SR/TB[amain]")
        main = "amain"
    elif akind == "video":
        if keep_ts:
            g.filters.append(f"[{vi}:a:0]asetpts=PTS-STARTPTS,aresample=48000:async=1000,"
                             f"aformat=sample_fmts=fltp:channel_layouts=stereo[amain]")
        else:
            g.filters.append(f"[{vi}:a:0]{norm},asetpts=N/SR/TB[amain]")
        main = "amain"

    clabel = None
    if crackle and crackle.get("path") and (crackle.get("volume", 0) > 0 or akind in ("crackle",)):
        ci = g.add_input(["-stream_loop", "-1", "-i", crackle["path"]])
        vol = 1.0 if akind == "crackle" else max(0.0, min(2.0, float(crackle.get("volume", 0.3))))
        g.filters.append(f"[{ci}:a]{norm},volume={vol:.3f},asetpts=N/SR/TB[crackle]")
        clabel = "crackle"

    if main and clabel:
        g.filters.append(f"[{main}][{clabel}]amix=inputs=2:duration=first:normalize=0:dropout_transition=0[aout]")
    elif main:
        g.filters.append(f"[{main}]anull[aout]")
    elif clabel:
        g.filters.append(f"[{clabel}]anull[aout]")
    else:
        si = g.add_input(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
        g.filters.append(f"[{si}:a]aformat=sample_fmts=fltp:channel_layouts=stereo[aout]")

    cmd = head + g.args() + [
        "-filter_complex", ";".join(g.filters),
        "-map", "[vout]", "-map", "[aout]",
        *_encoder_args(out, encoder, variant),
        "-c:a", "aac", "-b:a", f"{int(out.get('audio_kbps', 192))}k", "-ar", "48000", "-ac", "2",
        "-max_muxing_queue_size", "4096",
        "-metadata", f"service_name={cfg.get('name', 'YuleLog')}",
        "-metadata", "service_provider=YuleLog",
        "-f", "mpegts", "-mpegts_flags", "+resend_headers", "-muxdelay", "0.2",
        "-flush_packets", "1", "pipe:1",
    ]
    return cmd


class Channel:
    """Runs one channel until stopped or until the viewer goes away."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.stop = threading.Event()
        self.nowplaying = NowPlaying()
        self.clock = MediaClock()
        self.proc = None
        self.parts = []          # things with .stop()
        self._temp_files = []
        self._stderr = collections.deque(maxlen=40)

    # ------------------------------------------------------------- sources
    def _audio_source(self):
        a = self.cfg["audio"]
        kind = a["kind"]
        label = self.cfg.get("name", "yulelog")
        if kind == "subsonic":
            from .subsonic import SubsonicClient, SubsonicQueue
            s = a["subsonic"]
            client = SubsonicClient(s["url"], s["username"], s["password"], legacy_auth=s.get("legacy_auth"))
            queue = SubsonicQueue(client, mode=s.get("mode", "random"), playlists=s.get("playlists", ()),
                                  genres=s.get("genres", ()), min_rating=s.get("min_rating", 0),
                                  year_from=s.get("year_from", 0), year_to=s.get("year_to", 0),
                                  exclude_genres=s.get("exclude_genres", ()), shuffle=s.get("shuffle", True),
                                  scrobble=s.get("scrobble", False), label=s.get("label") or "Subsonic",
                                  max_bitrate=s.get("max_bitrate", 0))
            player = PlaylistPlayer(queue, crossfade_secs=s.get("crossfade", 0), label=label).start()
            return player, queue
        if kind == "ma":
            from .musicassistant import MAClient, MusicAssistantSource
            m = a["ma"]
            client = MAClient(m["url"], m.get("token", ""))
            src = MusicAssistantSource(
                client, slim_host=m["slim_host"], slim_port=m.get("slim_port", 3483), mac=m["mac"],
                player_name=m["player_name"], start_mode=m.get("start_mode", "resume"),
                uris=m.get("uris", ()), favorites=m.get("favorites", False), shuffle=m.get("shuffle", True),
                follow_volume=m.get("follow_volume", False),
                nowplaying=self.nowplaying, clock=self.clock, label=m.get("label") or "Music Assistant",
            ).start()
            return src, None
        return None, None

    def _on_track(self, queue):
        state = {"track": None, "at": 0.0}

        def on_track(track, when):
            prev = state["track"]
            if prev is not None and queue is not None and hasattr(queue, "track_finished"):
                queue.track_finished(prev, when - state["at"])
            state["track"], state["at"] = track, when
            self.nowplaying.set(track, when)
            if queue is not None and hasattr(queue, "track_started"):
                queue.track_started(track)
        return on_track

    # ------------------------------------------------------------- run
    def run(self):
        cfg = self.cfg
        akind = cfg["audio"]["kind"]
        pcm_source, queue = (None, None)
        audio_r = audio_w = ov_r = ov_w = None
        if akind in ("subsonic", "ma"):
            pcm_source, queue = self._audio_source()
        elif akind == "live":
            pcm_source = LiveAudioSource(cfg["audio"]["url"], label=cfg.get("name", "live")).start()
        if pcm_source is not None:
            self.parts.append(pcm_source)
            audio_r, audio_w = os.pipe()
        ov = cfg.get("overlay") or {}
        geom = None
        if ov.get("mode", "off") != "off":
            out = cfg["output"]
            geom = _overlay.PanelGeometry(int(out["width"]), int(out["height"]),
                                          ov.get("position", "top_left"), ov.get("size", "medium"))
            ov_r, ov_w = os.pipe()
        meta = cfg.get("metadata") or {}
        if meta.get("kind") == "stellar":
            from .stellar import StellarFeed
            feed = StellarFeed(api_key=meta.get("api_key", ""), feed_url=meta.get("feed_url", ""),
                               channel_name=meta.get("channel_name", ""), override=meta.get("override", ""),
                               delay_secs=meta.get("delay", 0), nowplaying=self.nowplaying,
                               clock=self.clock, sooner=meta.get("sooner", False),
                               latency=getattr(pcm_source, "buffered_secs", None)).start()
            self.parts.append(feed)
        elif meta.get("kind") == "xmplaylist":
            from .xmplaylist import XMPlaylistFeed
            feed = XMPlaylistFeed(base_url=meta.get("base_url", ""), channel_name=meta.get("channel_name", ""),
                                  override=meta.get("override", ""), delay_secs=meta.get("delay", 0),
                                  nowplaying=self.nowplaying, clock=self.clock,
                                  latency=getattr(pcm_source, "buffered_secs", None)).start()
            self.parts.append(feed)
        elif meta.get("kind") == "subwave":
            from .subwave import SubwaveFeed
            feed = SubwaveFeed(meta["api"], nowplaying=self.nowplaying, clock=self.clock,
                               latency=getattr(pcm_source, "buffered_secs", None),
                               delay_secs=meta.get("delay", 0), label=meta.get("label") or "SUB/WAVE").start()
            self.parts.append(feed)

        audio_cfg = dict(cfg["audio"])
        if pcm_source is not None:
            audio_cfg = {"kind": "pcm"}
        run_cfg = dict(cfg, audio=audio_cfg)
        video = cfg["video"]
        if video.get("kind") == "file" and video.get("random_start") and not video.get("lap"):
            lap = random_lap(video["path"])
            if lap:
                self._temp_files.append(lap[0])
                run_cfg["video"] = dict(video, lap=lap[0])
                log.info("starting the video at %d:%02d:%02d", lap[1] // 3600, lap[1] % 3600 // 60, lap[1] % 60)
        encoders = [choose_encoder(cfg["output"])]
        if encoders[0][0] != "libx264":
            encoders.append(("libx264", None))

        pass_fds = tuple(fd for fd in (audio_r, ov_r) if fd is not None)
        for attempt, (encoder, variant) in enumerate(encoders):
            cmd = build_command(run_cfg, audio_fd=audio_r, overlay_fd=ov_r, overlay_geom=geom,
                                encoder=encoder, variant=variant)
            log.info("starting encoder (%s): %s", encoder, " ".join(_redact_cmd(cmd)))
            started = time.monotonic()
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=None,
                                         stderr=subprocess.PIPE, pass_fds=pass_fds,
                                         start_new_session=True)
            threading.Thread(target=self._drain, daemon=True, name="ffmpeg-log").start()
            if attempt == 0:
                if audio_w is not None:
                    AudioFeeder(audio_w, pcm_source, self.nowplaying, self.clock, self.stop,
                                on_track=self._on_track(queue)).start()
                if ov_w is not None:
                    _overlay.OverlayWriter(
                        ov_w, geom, self.nowplaying, self.clock, self.stop,
                        mode=ov.get("mode", "always"), show_secs=ov.get("show_secs", 12),
                        repeat_mins=ov.get("repeat_mins", 0), show_art=ov.get("art", True),
                        show_progress=ov.get("progress", True),
                        fps=_overlay.overlay_fps(cfg["output"].get("fps")),
                    ).start()
            code = self._wait()
            if self.stop.is_set():
                break
            # the encoder only opens once every input has data, so a hardware
            # encoder failure can show up well after launch
            quick = time.monotonic() - started < 30
            if code and quick and attempt + 1 < len(encoders):
                log.warning("%s failed to start (exit %s); falling back to libx264:\n%s",
                            encoder, code, "\n".join(self._stderr))
                continue
            if code:
                log.warning("encoder exited with %s:\n%s", code, "\n".join(list(self._stderr)[-12:]))
            break
        self.shutdown()
        for fd in (audio_r, ov_r):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return 0

    def _wait(self):
        while True:
            try:
                return self.proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                if self.stop.is_set():
                    self._kill()
                    return self.proc.wait()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(1.5)
            except (subprocess.TimeoutExpired, ProcessLookupError, PermissionError):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass

    def _drain(self):
        proc = self.proc
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    self._stderr.append(line)
                    log.debug("ffmpeg: %s", line)
        except Exception:
            pass

    def shutdown(self):
        self.stop.set()
        self._kill()
        for part in self.parts:
            try:
                part.stop()
            except Exception:
                pass
        for path in self._temp_files:
            try:
                os.remove(path)
            except OSError:
                pass


def _redact_cmd(cmd):
    from .httputil import redact
    return [redact(a) if a.startswith(("http://", "https://")) else a for a in cmd]
