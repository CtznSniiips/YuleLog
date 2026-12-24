"""Settings model: defaults, per-channel views, and the worker config.

Pure Python (no Django) so it can be unit tested. Field ids:

* global settings use plain ids (``subsonic_url``, ``output_resolution`` ...)
* channel settings are ``ch{n}_{key}`` for n = 1..MAX_CHANNELS
"""

import hashlib
import os
import re
import urllib.parse

MAX_CHANNELS = 8
DEFAULT_PORT = 9393
BUILTIN_VIDEO = "builtin:fireplace_stone.mp4"            # default for new channels
BUILTIN_BRICK = "builtin:fireplace_brick.mp4"
BUILTIN_VIDEOS = {BUILTIN_VIDEO: "Stone fireplace (built in)", BUILTIN_BRICK: "Red brick fireplace (built in)"}
M3U_ACCOUNT_NAME = "YuleLog"
EPG_SOURCE_NAME = "YuleLog"

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080)}
CRACKLE_LEVELS = {"off": 0.0, "soft": 0.15, "medium": 0.3, "loud": 0.6}

GLOBAL_DEFAULTS = {
    "channel_count": "1",
    "output_resolution": "1080p",
    "output_fps": "30",
    "video_bitrate": 4500,
    "audio_bitrate": "192",
    "video_encoder": "libx264",
    "x264_preset": "veryfast",
    "vaapi_device": "/dev/dri/renderD128",
    "server_port": DEFAULT_PORT,
    "auto_channels": True,
    "subsonic_url": "",
    "subsonic_username": "",
    "subsonic_password": "",
    "subsonic_label": "Navidrome",
    "subsonic_legacy_auth": False,
    "subsonic_scrobble": False,
    "subsonic_max_bitrate": 0,
    "ma_url": "",
    "ma_token": "",
    "ma_slimproto_host": "",
    "ma_slimproto_port": 3483,
    "ma_follow_volume": False,
    "subwave_url": "",
    "subwave_password": "",
    "subwave_format": "mp3",
    "subwave_stream_url": "",
    "subwave_api_url": "",
    "subwave_label": "SUB/WAVE",
    "subwave_delay": 0,
    "sxm_source": "stellar",
    "stl_api_key": "",
    "stl_feed_url": "",
    "stl_delay": 0,
    "stl_sooner": False,
    "video_download_url": "",
    "video_folder": "",
    "download_minutes": 60,
    "opt_after_download": True,
    "opt_video": "_none",
    "opt_resolution": "1080",
    "opt_codec": "h264",
    "opt_quality": "balanced",
    "opt_length": "0",
    "opt_skip_start": 0,
    "opt_skip_end": 0,
    "opt_sound": True,
    "opt_loop": True,
    "opt_replace": False,
    "upload_enabled": False,
    "upload_port": 9394,
}

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".m2ts",
              ".mts", ".ts", ".ogv", ".3gp", ".vob", ".divx", ".asf", ".gif", ".mxf", ".f4v")

CHANNEL_DEFAULTS = {
    "name": "",
    "number": 0,
    "logo": "",
    "logo_url": "",
    "profiles": ["_all"],
    "video": BUILTIN_VIDEO,
    "video_channel": "_none",
    "video_custom": "",
    "video_random": True,
    "video_image": "",
    "audio": "crackle",
    "audio_channel": "_none",
    "music_mode": "random",
    "playlists": [],
    "genres": [],
    "ma_uris": "",
    "ma_start": "resume",
    "min_rating": "0",
    "year_from": 0,
    "year_to": 0,
    "shuffle": True,
    "crossfade": 0,
    "crackle": "soft",
    "overlay": "track",
    "overlay_secs": 15,
    "overlay_repeat": 0,
    "overlay_position": "top_left",
    "overlay_size": "medium",
    "overlay_art": True,
    "sxm": "auto",
    "sxm_station": "",
    "sxm_delay": "",
}


def ckey(n, key):
    return f"ch{n}_{key}"


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _list(v):
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if x not in (None, "")]
    if isinstance(v, str) and v.strip():
        return [s.strip() for s in v.split(",") if s.strip()]
    return []


def gget(settings, key):
    v = (settings or {}).get(key)
    return GLOBAL_DEFAULTS[key] if v is None else v


def channel_count(settings):
    return max(1, min(MAX_CHANNELS, _int(gget(settings, "channel_count"), 1)))


def channel(settings, n):
    """Settings for channel n with defaults applied."""
    s = settings or {}
    out = {}
    for key, default in CHANNEL_DEFAULTS.items():
        v = s.get(ckey(n, key))
        out[key] = default if v is None else v
    if not str(out["name"]).strip():
        out["name"] = "YuleLog" if n == 1 else f"YuleLog {n}"
    return out


def mac_for_slot(n):
    """Stable, locally administered MAC for a channel's Music Assistant player
    (must match engine.slimproto.mac_for_slot)."""
    return "02:79:6c:%02x:%02x:%02x" % (0x67, (n >> 8) & 0xFF, n & 0xFF)


def profile_selection(settings, n):
    """Channel profile ids the channel should be in, or None for all profiles."""
    chosen = _list(channel(settings, n)["profiles"])
    if not chosen or "_all" in chosen:
        return None
    return {int(v) for v in chosen if str(v).isdigit()}


LOGO_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def logo_file(settings, n):
    """The channel's uploaded logo, if there is a usable one."""
    path = str(channel(settings, n)["logo"] or "").strip()
    if path and path.lower().endswith(LOGO_EXTS) and os.path.isfile(path):
        return path
    return None


BUNDLED_LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
LOGO_SUBDIR = "yulelog"


def custom_logo_url(settings, n):
    custom = str(channel(settings, n)["logo_url"] or "").strip()
    if custom.startswith(("http://", "https://", "/data/logos/")):
        return custom.replace('"', "%22")
    return None


def logo_copy_path(settings, n, logos_dir):
    """Where the channel's logo is copied inside Dispatcharr's logo folder. The
    name carries a hash of the image, so a new logo gets a new path and
    Dispatcharr treats it as a new logo instead of serving a cached one."""
    src = logo_file(settings, n) or BUNDLED_LOGO
    with open(src, "rb") as fh:
        digest = hashlib.sha1(fh.read()).hexdigest()[:8]
    ext = os.path.splitext(src)[1].lower() or ".png"
    # one folder per logo version, so an old one can be removed with
    # Dispatcharr's remove_directory helper (it only removes directories)
    return src, os.path.join(logos_dir, LOGO_SUBDIR, f"{n}-{digest}", f"yulelog-{n}{ext}")


def logo_url(settings, n, port, logos_dir=None):
    """Logo location Dispatcharr uses for the channel: a pasted link, else a copy
    in Dispatcharr's logo folder (its logo proxy refuses loopback URLs), else
    YuleLog's own server as a last resort."""
    custom = custom_logo_url(settings, n)
    if custom:
        return custom
    if logos_dir:
        return logo_copy_path(settings, n, logos_dir)[1]
    path = logo_file(settings, n)
    if path:
        stamp = f"{path}:{int(os.path.getmtime(path))}:{os.path.getsize(path)}"
        version = hashlib.sha1(stamp.encode("utf-8")).hexdigest()[:8]
        return f"http://127.0.0.1:{port}/logo/{n}?v={version}"
    return f"http://127.0.0.1:{port}/logo/{n}?v=yulelog"


def tvg_id(n):
    return f"yulelog-{n}"


def ma_slim_host(settings):
    host = str(gget(settings, "ma_slimproto_host") or "").strip()
    if host:
        return host
    try:
        return urllib.parse.urlsplit(str(gget(settings, "ma_url"))).hostname or ""
    except ValueError:
        return ""


def subsonic_ready(settings):
    return bool(str(gget(settings, "subsonic_url")).strip() and str(gget(settings, "subsonic_username")).strip())


def subwave_ready(settings):
    return bool(str(gget(settings, "subwave_url")).strip() or str(gget(settings, "subwave_stream_url")).strip())


SUBWAVE_FORMATS = ("mp3", "aac", "opus", "flac")


def subwave_endpoints(settings):
    """(stream URL, API base) for the SUB/WAVE station. Behind SUB/WAVE's bundled
    proxy both share one origin: /stream.<fmt> and /api. Without it, the
    controller (:7701) and Icecast (:7702) are separate, hence the overrides."""
    base = str(gget(settings, "subwave_url") or "").strip().rstrip("/")
    fmt = str(gget(settings, "subwave_format") or "mp3")
    fmt = fmt if fmt in SUBWAVE_FORMATS else "mp3"
    stream = str(gget(settings, "subwave_stream_url") or "").strip() or f"{base}/stream.{fmt}"
    api = (str(gget(settings, "subwave_api_url") or "").strip() or f"{base}/api").rstrip("/")
    password = str(gget(settings, "subwave_password") or "")
    if password:
        # Icecast listener auth: HTTP Basic with the station password (any user name)
        parts = urllib.parse.urlsplit(stream)
        netloc = f"listener:{urllib.parse.quote(password, safe='')}@{parts.hostname or ''}"
        if parts.port:
            netloc += f":{parts.port}"
        stream = urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    return stream, api


def ma_ready(settings):
    return bool(str(gget(settings, "ma_url")).strip())


# ---------------------------------------------------------------- videos
NAS_DIRS = ("@eaDir", "#recycle", "#snapshot", "lost+found")
LIBRARY_DEPTH = 4             # folders inside the video library
LIBRARY_LIMIT = 500           # videos listed
LIBRARY_MAX_DIRS = 2000       # folders looked at, in case a big share is mounted inside


def video_dir(data_dir):
    """The one place for local videos: <plugin data>/videos, which is
    /data/plugins/_data/yulelog/videos in Dispatcharr."""
    return os.path.join(data_dir or "", "videos")


def library_videos(data_dir):
    """Videos in the library as relative paths ("a.mp4", "Christmas/b.mkv"). Loose
    files may have any extension, since uploads can be any format; files in folders
    need a video one, as folders may hold covers, subtitles and so on."""
    base = video_dir(data_dir)
    out, seen = [], 0
    for root, dirs, files in os.walk(base):
        seen += 1
        rel = os.path.relpath(root, base)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted((d for d in dirs if not d.startswith(".") and d not in NAS_DIRS), key=str.casefold) \
            if depth < LIBRARY_DEPTH else []
        for f in sorted(files, key=str.casefold):
            if f.startswith(".") or f.endswith(".part") or (depth and not f.lower().endswith(VIDEO_EXTS)) \
                    or not os.path.isfile(os.path.join(root, f)):
                continue
            out.append(f if not depth else os.path.join(rel, f))
            if len(out) >= LIBRARY_LIMIT:
                return out
        if seen >= LIBRARY_MAX_DIRS:
            break
    return out


def folder_videos(folder, limit=500):
    """Video files (relative paths) in the separate folder that versions before
    0.2.16 could be pointed at. Still listed for anyone who has it set."""
    folder = str(folder or "").strip()
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    for root, dirs, files in os.walk(folder):
        depth = os.path.relpath(root, folder).count(os.sep) + (0 if root == folder else 1)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < 2 else []
        for f in sorted(files, key=str.casefold):
            if f.lower().endswith(VIDEO_EXTS) and not f.startswith("."):
                out.append(os.path.relpath(os.path.join(root, f), folder))
                if len(out) >= limit:
                    return out
    return out


def _inside(base, rel):
    path = os.path.realpath(os.path.join(base, rel))
    base = os.path.realpath(base)
    return path if path == base or path.startswith(base + os.sep) else None


def resolve_video(ch, code_dir, data_dir, port, token, video_folder=""):
    sel = str(ch["video"] or BUILTIN_VIDEO)
    if sel.startswith("builtin:"):
        if sel not in BUILTIN_VIDEOS:      # a built-in from an older version: use the default
            sel = BUILTIN_VIDEO
        path = os.path.join(code_dir, "assets", "videos", os.path.basename(sel[8:]))
        return {"kind": "file", "path": path}
    if sel.startswith("lib:"):
        rel = os.path.normpath(sel[4:])
        if os.path.isabs(rel) or rel.split(os.sep)[0] in (".", ".."):
            raise ValueError("the selected video is not in YuleLog's video library")
        return {"kind": "file", "path": os.path.join(video_dir(data_dir), rel)}
    if sel.startswith("dir:"):
        path = _inside(video_folder, sel[4:]) if video_folder else None
        if not path:
            raise ValueError("the selected video is not in the video folder")
        return {"kind": "file", "path": path}
    if sel == "channel":
        cid = str(ch["video_channel"] or "")
        if not cid or cid == "_none":
            raise ValueError("pick the channel to use as video")
        return {"kind": "live", "url": realsrc_url(port, cid, token), "channel_id": cid}
    if sel == "custom":
        value = str(ch["video_custom"] or "").strip()
        if not value:
            raise ValueError("enter a video URL")
        parsed = urllib.parse.urlsplit(value)
        is_url = parsed.scheme in ("http", "https", "rtmp", "rtsp", "udp", "srt")
        if is_url and not parsed.path.lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".m4v", ".gif")):
            return {"kind": "live", "url": value}
        return {"kind": "file", "path": value}       # a web file, or a local path set before 0.2.16
    if sel == "image":
        path = str(ch["video_image"] or "").strip()
        if not path:
            raise ValueError("upload a background image")
        return {"kind": "image", "path": path}
    return {"kind": "black"}


def realsrc_url(port, channel_id, token):
    return f"http://127.0.0.1:{port}/internal/realsrc/{channel_id}?worker={token}"


def _split_ids(values, prefix):
    return [v[len(prefix):] for v in _list(values) if v.startswith(prefix)]


def unused_audio_channel(ch):
    """Why a picked audio channel is being ignored, or None."""
    if str(ch["audio_channel"] or "_none") == "_none" or ch["audio"] == "channel":
        return None
    return ("an Audio channel is selected but Audio is not set to 'Another Dispatcharr channel', "
            "so its sound is not used")


def replace_missing_video(cfg, code_dir):
    """If the channel's local video file is gone (moved or deleted), switch to the
    built-in fire so the channel still plays. Returns the missing path, or None."""
    video = cfg["video"]
    path = str(video.get("path") or "")
    if video.get("kind") != "file" or "://" in path or os.path.isfile(path):
        return None
    converted = os.path.splitext(path)[0] + ".mp4"      # "Optimize Video" replaced e.g. a .webm
    if os.path.isfile(converted):
        video["path"] = converted
        return None
    video["path"] = os.path.join(code_dir, "assets", "videos", BUILTIN_VIDEO[8:])
    return path


def build_worker_config(settings, n, *, code_dir, data_dir, port, token, channel_names=None):
    """Return the JSON-serialisable config the stream worker runs from.

    ``channel_names`` maps Dispatcharr channel id -> name (used for SiriusXM
    matching). Raises ValueError with a user-facing reason when the channel
    cannot be built.
    """
    ch = channel(settings, n)
    channel_names = channel_names or {}
    w, h = RESOLUTIONS.get(str(gget(settings, "output_resolution")), RESOLUTIONS["1080p"])
    cfg = {
        "slot": n,
        "name": ch["name"],
        "output": {
            "width": w, "height": h,
            "fps": _int(gget(settings, "output_fps"), 30) or 30,
            "video_kbps": max(500, _int(gget(settings, "video_bitrate"), 4500)),
            "audio_kbps": _int(gget(settings, "audio_bitrate"), 192) or 192,
            "encoder": str(gget(settings, "video_encoder")),
            "probe_cache": os.path.join(data_dir, "encoder-probes.json") if data_dir else "",
            "preset": str(gget(settings, "x264_preset")),
            "vaapi_device": str(gget(settings, "vaapi_device")),
        },
        "video": dict(resolve_video(ch, code_dir, data_dir, port, token,
                                    str(gget(settings, "video_folder") or "").strip()),
                      random_start=_bool(ch["video_random"])),
        "overlay": {
            "mode": str(ch["overlay"]),
            "show_secs": _int(ch["overlay_secs"], 15) or 15,
            "repeat_mins": _int(ch["overlay_repeat"], 0),
            "position": str(ch["overlay_position"]),
            "size": str(ch["overlay_size"]),
            "art": _bool(ch["overlay_art"], True),
            "progress": True,
        },
    }
    crackle = CRACKLE_LEVELS.get(str(ch["crackle"]), 0.0)
    crackle_path = os.path.join(code_dir, "assets", "audio", "crackle.m4a")
    cfg["crackle"] = {"path": crackle_path, "volume": crackle}

    audio = str(ch["audio"])
    mode = str(ch["music_mode"])
    if audio == "subsonic":
        if not subsonic_ready(settings):
            raise ValueError("Subsonic server settings are incomplete")
        cfg["audio"] = {"kind": "subsonic", "subsonic": {
            "url": str(gget(settings, "subsonic_url")).strip(),
            "username": str(gget(settings, "subsonic_username")).strip(),
            "password": str(gget(settings, "subsonic_password")),
            "legacy_auth": _bool(gget(settings, "subsonic_legacy_auth")),
            "label": str(gget(settings, "subsonic_label") or "Subsonic"),
            "scrobble": _bool(gget(settings, "subsonic_scrobble")),
            "max_bitrate": _int(gget(settings, "subsonic_max_bitrate")),
            "mode": {"favorites": "starred", "uris": "random"}.get(mode, mode),
            "playlists": _split_ids(ch["playlists"], "subsonic:"),
            "genres": _split_ids(ch["genres"], "subsonic:"),
            "min_rating": _int(ch["min_rating"]),
            "year_from": _int(ch["year_from"]),
            "year_to": _int(ch["year_to"]),
            "shuffle": _bool(ch["shuffle"], True),
            "crossfade": max(0, min(12, _int(ch["crossfade"]))),
        }}
    elif audio == "ma":
        if not ma_ready(settings):
            raise ValueError("Music Assistant server settings are incomplete")
        uris = []
        if mode == "playlists":
            uris = _split_ids(ch["playlists"], "ma:")
        elif mode == "genres":
            uris = _split_ids(ch["genres"], "ma:")
        extra = [u.strip() for u in re.split(r"[\r\n,]+", str(ch["ma_uris"] or "")) if u.strip()]
        if mode == "uris" or extra:
            uris += extra
        cfg["audio"] = {"kind": "ma", "ma": {
            "url": str(gget(settings, "ma_url")).strip(),
            "token": str(gget(settings, "ma_token")).strip(),
            "slim_host": ma_slim_host(settings),
            "slim_port": _int(gget(settings, "ma_slimproto_port"), 3483) or 3483,
            "mac": mac_for_slot(n),
            "player_name": f"YuleLog · {ch['name']}" if ch["name"] != "YuleLog" else "YuleLog",
            "start_mode": str(ch["ma_start"]),
            "uris": uris,
            "favorites": mode == "favorites",
            "shuffle": _bool(ch["shuffle"], True),
            "follow_volume": _bool(gget(settings, "ma_follow_volume")),
        }}
    elif audio in ("channel", "video"):
        video = cfg["video"]
        if audio == "channel":
            cid = str(ch["audio_channel"] or "")
            if not cid or cid == "_none":
                raise ValueError("pick the channel to take audio from")
        else:
            cid = video.get("channel_id")
        if audio == "video" and video["kind"] in ("image", "black"):
            cfg["audio"] = {"kind": "none"}
        elif audio == "video" or (video.get("kind") == "live" and video.get("channel_id") == cid):
            cfg["audio"] = {"kind": "video"}
        else:
            cfg["audio"] = {"kind": "live", "url": realsrc_url(port, cid, token)}
        if cid and str(ch["sxm"]) != "off":
            delay = ch["sxm_delay"]
            cfg["metadata"] = {
                "kind": "xmplaylist" if str(gget(settings, "sxm_source")) == "xmplaylist" else "stellar",
                "api_key": str(gget(settings, "stl_api_key") or "").strip(),
                "feed_url": str(gget(settings, "stl_feed_url") or "").strip(),
                "channel_name": channel_names.get(str(cid), ""),
                "override": str(ch["sxm_station"] or "").strip(),
                "delay": _int(gget(settings, "stl_delay")) if delay in ("", None) else _int(delay),
                "sooner": _bool(gget(settings, "stl_sooner")),
            }
    elif audio == "subwave":
        if not subwave_ready(settings):
            raise ValueError("SUB/WAVE station URL is not set")
        stream, api = subwave_endpoints(settings)
        cfg["audio"] = {"kind": "live", "url": stream}
        if not str(gget(settings, "subwave_url")).strip() and not str(gget(settings, "subwave_api_url")).strip():
            api = None
        if api:
            cfg["metadata"] = {"kind": "subwave", "api": api, "delay": _int(gget(settings, "subwave_delay")),
                               "label": str(gget(settings, "subwave_label") or "SUB/WAVE")}
    elif audio == "crackle":
        cfg["audio"] = {"kind": "crackle"}
        cfg["crackle"]["volume"] = 1.0
    else:
        cfg["audio"] = {"kind": "none"}
    if cfg["audio"]["kind"] in ("crackle", "none", "video") and not cfg.get("metadata"):
        cfg["overlay"]["mode"] = "off"
    return cfg


def m3u_content(settings, port, logos_dir=None):
    lines = ["#EXTM3U"]
    for n in range(1, channel_count(settings) + 1):
        ch = channel(settings, n)
        name = str(ch["name"]).replace('"', "'").replace(",", " ")
        attrs = [f'tvg-id="{tvg_id(n)}"', f'tvg-name="{name}"', 'group-title="YuleLog"']
        number = _int(ch["number"])
        if number > 0:
            attrs.append(f'tvg-chno="{number}"')
        attrs.append(f'tvg-logo="{logo_url(settings, n, port, logos_dir)}"')
        lines.append(f"#EXTINF:-1 {' '.join(attrs)},{name}")
        lines.append(f"http://127.0.0.1:{port}/stream/{n}")
    return "\n".join(lines) + "\n"


def describe_channel(settings, n, channel_names=None):
    """One line for the EPG description. ``channel_names``: {Dispatcharr channel id: name}."""
    ch = channel(settings, n)
    source = (channel_names or {}).get(str(ch["audio_channel"]))
    audio = {
        "subsonic": f"music from {gget(settings, 'subsonic_label') or 'Subsonic'}",
        "ma": "music from Music Assistant",
        "subwave": f"{gget(settings, 'subwave_label') or 'SUB/WAVE'} radio",
        "channel": f"audio from {source or 'another channel'}",
        "video": "its own sound",
        "crackle": "a crackling fire",
        "none": "no sound",
    }.get(str(ch["audio"]), "music")
    video = "A crackling fireplace" if str(ch["video"]).startswith("builtin:") else "A cozy fire"
    if str(ch["video"]) == "channel":
        video = "A live channel"
    return f"{video} with {audio}."
