"""Settings page fields (built at discovery time by Plugin.get_fields)."""

import logging

from . import catalog as _catalog
from . import config as _config
from . import outputs as _outputs

logger = logging.getLogger(__name__)

C = _config.CHANNEL_DEFAULTS
G = _config.GLOBAL_DEFAULTS


def _opts(*pairs):
    return [{"value": v, "label": label} for v, label in pairs]


def _yulelog_channel_ids():
    try:
        from apps.channels.models import Channel
        from apps.m3u.models import M3UAccount
        acct = M3UAccount.objects.filter(name=_config.M3U_ACCOUNT_NAME).first()
        if not acct:
            return set()
        return set(Channel.objects.filter(streams__m3u_account=acct).values_list("id", flat=True).distinct())
    except Exception:
        return set()


def channel_options():
    """Dispatcharr channels (with streams), excluding YuleLog's own outputs."""
    opts = [{"value": "_none", "label": "Select a channel"}]
    try:
        from django.db.models import Count
        from apps.channels.models import Channel
        own = _yulelog_channel_ids()
        rows = (Channel.objects.annotate(n_streams=Count("streams")).filter(n_streams__gt=0)
                .order_by("channel_number", "name").values("id", "name", "channel_number"))
        for ch in rows:
            if ch["id"] in own:
                continue
            num = ch["channel_number"]
            num = (int(num) if float(num).is_integer() else num) if num is not None else ""
            opts.append({"value": str(ch["id"]), "label": f"{num} - {ch['name']}".strip(" -")})
    except Exception as exc:
        logger.debug("channel list unavailable: %s", exc)
    return opts


def profile_options():
    opts = [{"value": "_all", "label": "All profiles"}]
    try:
        from apps.channels.models import ChannelProfile
        for pid, name in ChannelProfile.objects.order_by("name").values_list("id", "name"):
            opts.append({"value": str(pid), "label": name})
    except Exception as exc:
        logger.debug("channel profiles unavailable: %s", exc)
    return opts


def video_options(data_dir, settings=None):
    opts = [{"value": v, "label": label} for v, label in _config.BUILTIN_VIDEOS.items()]
    for name in _config.library_videos(data_dir):
        opts.append({"value": f"lib:{name}", "label": name})
    for rel in _config.folder_videos(_config.gget(settings or {}, "video_folder")):
        opts.append({"value": f"dir:{rel}", "label": f"Old video folder: {rel}"})
    opts += _opts(("channel", "A Dispatcharr channel"), ("custom", "Video URL"),
                  ("image", "Uploaded image"), ("black", "Black screen"))
    return opts


def _global_fields(settings, data_dir, cat):
    status = [_outputs.status_line(data_dir)] if data_dir else []
    status += _catalog.status_lines(cat, settings)
    videos = _config.library_videos(data_dir)
    intro = (
        "Each YuleLog channel combines a video (the built-in fireplace, your own video, an image, or "
        "another channel) with audio (your music library, another channel's audio, or a crackling fire). "
        "After changing settings, click Save, then 'Create / Update Channels'."
    )
    fields = [
        {"id": "intro", "label": "YuleLog", "type": "info", "description": intro},
    ]
    if status:
        fields.append({"id": "status", "label": "Status", "type": "info", "description": "\n".join(status)})

    fields += [
        {"id": "sec_output", "label": "Channels & output", "type": "section"},
        {"id": "channel_count", "label": "Number of YuleLog channels", "type": "select", "section": "sec_output",
         "default": G["channel_count"],
         "options": _opts(*[(str(i), str(i)) for i in range(1, _config.MAX_CHANNELS + 1)]),
         "help_text": "Save and reload the plugin page to show the settings for added channels."},
        {"id": "auto_channels", "label": "Create Dispatcharr channels automatically", "type": "boolean",
         "section": "sec_output", "default": True,
         "help_text": "Turns on auto channel sync for the YuleLog group. Off: create channels from the "
                      "YuleLog streams yourself."},
        {"id": "output_resolution", "label": "Resolution", "type": "select", "section": "sec_output",
         "default": G["output_resolution"], "options": _opts(("720p", "720p"), ("1080p", "1080p"))},
        {"id": "output_fps", "label": "Frame rate", "type": "select", "section": "sec_output",
         "default": G["output_fps"], "options": _opts(("24", "24"), ("25", "25"), ("30", "30"))},
        {"id": "video_bitrate", "label": "Video bitrate (kbps)", "type": "number", "section": "sec_output",
         "default": G["video_bitrate"], "help_text": "4500 suits 1080p fireplaces; 2500 for 720p."},
        {"id": "audio_bitrate", "label": "Audio bitrate (kbps)", "type": "select", "section": "sec_output",
         "default": G["audio_bitrate"], "options": _opts(("128", "128"), ("192", "192"), ("256", "256"))},
        {"id": "video_encoder", "label": "Video encoder", "type": "select", "section": "sec_output",
         "default": G["video_encoder"],
         "options": _opts(("libx264", "CPU (libx264)"), ("h264_nvenc", "NVIDIA NVENC"),
                          ("h264_qsv", "Intel Quick Sync"), ("h264_vaapi", "VAAPI (Intel/AMD)")),
         "help_text": "Hardware encoders fall back to CPU automatically if they fail to start."},
        {"id": "x264_preset", "label": "CPU encoder preset", "type": "select", "section": "sec_output",
         "default": G["x264_preset"],
         "options": _opts(("ultrafast", "ultrafast"), ("superfast", "superfast"), ("veryfast", "veryfast"),
                          ("faster", "faster"), ("fast", "fast"))},
        {"id": "vaapi_device", "label": "VAAPI device", "type": "string", "section": "sec_output",
         "default": G["vaapi_device"]},
        {"id": "server_port", "label": "Internal stream port", "type": "number", "section": "sec_output",
         "default": G["server_port"],
         "help_text": "Loopback-only port the YuleLog streams are served on. Restart Dispatcharr after changing it, "
                      "then run 'Create / Update Channels'."},

        {"id": "sec_subsonic", "label": "Navidrome / Subsonic", "type": "section", "collapsed": True},
        {"id": "subsonic_url", "label": "Server URL", "type": "string", "section": "sec_subsonic",
         "default": "", "placeholder": "http://navidrome:4533"},
        {"id": "subsonic_username", "label": "Username", "type": "string", "section": "sec_subsonic", "default": ""},
        {"id": "subsonic_password", "label": "Password", "type": "string", "input_type": "password",
         "section": "sec_subsonic", "default": ""},
        {"id": "subsonic_label", "label": "Name shown on screen", "type": "string", "section": "sec_subsonic",
         "default": G["subsonic_label"]},
        {"id": "subsonic_legacy_auth", "label": "Use legacy password auth", "type": "boolean",
         "section": "sec_subsonic", "default": False,
         "help_text": "Only for servers that reject token auth (e.g. some LDAP setups)."},
        {"id": "subsonic_scrobble", "label": "Scrobble plays", "type": "boolean", "section": "sec_subsonic",
         "default": False, "help_text": "Report played tracks to the server (now playing, play counts)."},
        {"id": "subsonic_max_bitrate", "label": "Max bitrate (kbps, 0 = original)", "type": "number",
         "section": "sec_subsonic", "default": 0},

        {"id": "sec_ma", "label": "Music Assistant", "type": "section", "collapsed": True},
        {"id": "ma_info", "label": "How it works", "type": "info", "section": "sec_ma",
         "description": "Each Music Assistant channel joins Music Assistant as a Squeezelite player named "
                        "'YuleLog · <channel>' while someone watches it, so you can also control it from the "
                        "Music Assistant app. Enable the Squeezelite player provider in Music Assistant."},
        {"id": "ma_url", "label": "Server URL", "type": "string", "section": "sec_ma", "default": "",
         "placeholder": "http://music-assistant:8095"},
        {"id": "ma_token", "label": "Long-lived access token", "type": "string", "input_type": "password",
         "section": "sec_ma", "default": "",
         "help_text": "Create one in Music Assistant under Settings > Profile."},
        {"id": "ma_slimproto_host", "label": "SlimProto host (optional)", "type": "string", "section": "sec_ma",
         "default": "", "help_text": "Defaults to the host of the server URL."},
        {"id": "ma_slimproto_port", "label": "SlimProto port", "type": "number", "section": "sec_ma",
         "default": G["ma_slimproto_port"]},

        {"id": "ma_follow_volume", "label": "Follow Music Assistant's volume", "type": "boolean",
         "section": "sec_ma", "default": False,
         "help_text": "Off: YuleLog plays at full level and you use the TV's volume."},

        {"id": "sec_subwave", "label": "SUB/WAVE", "type": "section", "collapsed": True},
        {"id": "subwave_info", "label": "How it works", "type": "info", "section": "sec_subwave",
         "description": "Plays a SUB/WAVE station's stream on any channel whose Audio is 'SUB/WAVE', with the "
                        "DJ's track info and album art in the overlay. Use the address you open SUB/WAVE at."},
        {"id": "subwave_url", "label": "Station URL", "type": "string", "section": "sec_subwave", "default": "",
         "placeholder": "http://192.168.1.10:7777"},
        {"id": "subwave_password", "label": "Station password (private stations only)", "type": "string",
         "input_type": "password", "section": "sec_subwave", "default": ""},
        {"id": "subwave_format", "label": "Stream format", "type": "select", "section": "sec_subwave",
         "default": G["subwave_format"],
         "options": _opts(("mp3", "MP3 (always available)"), ("aac", "AAC"), ("opus", "Opus"),
                          ("flac", "FLAC (lossless)")),
         "help_text": "AAC, Opus and FLAC must be turned on in SUB/WAVE's admin first."},
        {"id": "subwave_label", "label": "Name shown in the overlay", "type": "string",
         "section": "sec_subwave", "default": G["subwave_label"]},
        {"id": "subwave_delay", "label": "Extra metadata delay (seconds)", "type": "number",
         "section": "sec_subwave", "default": 0,
         "help_text": "YuleLog already allows for its own buffering; raise this if titles change early."},
        {"id": "subwave_stream_url", "label": "Stream URL override", "type": "string",
         "section": "sec_subwave", "default": "",
         "help_text": "Advanced: only for setups without SUB/WAVE's bundled proxy, e.g. http://host:7702/stream.mp3"},
        {"id": "subwave_api_url", "label": "API URL override", "type": "string", "section": "sec_subwave",
         "default": "", "help_text": "Advanced: e.g. http://host:7701 for the controller without the proxy."},

        {"id": "sec_sxm", "label": "SiriusXM now playing", "type": "section", "collapsed": True},
        {"id": "sxm_info", "label": "About", "type": "info", "section": "sec_sxm",
         "description": "When a channel's audio comes from a Dispatcharr channel whose name matches a SiriusXM "
                        "station, the overlay shows what is playing. StellarTunerLog and XMPlaylist are independent, "
                        "fan-operated services."},
        {"id": "sxm_source", "label": "Track info source", "type": "select", "section": "sec_sxm",
         "default": G["sxm_source"],
         "options": _opts(("stellar", "StellarTunerLog"), ("xmplaylist", "XMPlaylist")),
         "help_text": "XMPlaylist is free and needs no key, but its feed only refreshes every two minutes, so "
                      "track changes usually show later. Restart the channel after changing this."},
        {"id": "stl_api_key", "label": "StellarTunerLog API key (optional)", "type": "string",
         "input_type": "password", "section": "sec_sxm", "default": "",
         "help_text": "Leave blank to use the free community feed."},
        {"id": "stl_delay", "label": "Default metadata delay (seconds)", "type": "number", "section": "sec_sxm",
         "default": 0, "help_text": "Delay track changes to match a stream that runs behind live."},
        {"id": "stl_sooner", "label": "Show track changes sooner (StellarTunerLog)", "type": "boolean", "section": "sec_sxm",
         "default": False,
         "help_text": "Only affects songs StellarTunerLog has no start time for; the rest are timed exactly. Such "
                      "songs then show sooner, now and then a few seconds before they start."},
        {"id": "stl_feed_url", "label": "StellarTunerLog feed URL override", "type": "string", "section": "sec_sxm",
         "default": "", "help_text": "Advanced. Leave blank."},

        {"id": "sec_videos", "label": "Fireplace videos", "type": "section", "collapsed": True},
        {"id": "videos_info", "label": "Video library", "type": "info", "section": "sec_videos",
         "description": f"{len(videos)} video(s) in {_config.video_dir(data_dir)}. Put your own videos there, in "
         "folders if you like: copy them in, use the upload page below, or paste a direct link and click 'Download "
         "Video'. Then click 'Reload Video List' and choose one in a channel's Video setting. If you ever uninstall "
         "YuleLog and choose to delete its data, these videos are deleted too."},
        {"id": "upload_enabled", "label": "Video upload page", "type": "boolean", "section": "sec_videos",
         "default": False,
         "help_text": "Serves a page at http://<dispatcharr-host>:<upload port>/ for uploading videos of any size "
                      "or format. Sign in with a Dispatcharr admin account. Restart Dispatcharr after turning "
                      "it on, and publish the port if Dispatcharr runs in Docker with port mappings."},
        {"id": "upload_port", "label": "Upload page port", "type": "number", "section": "sec_videos",
         "default": G["upload_port"]},
        {"id": "video_download_url", "label": "Video link to download", "type": "string",
         "section": "sec_videos", "default": "", "placeholder": "https://www.youtube.com/watch?v=...",
         "help_text": "A YouTube video, or a direct link to a video file. Click Save, then 'Download Video'. Only "
                      "download videos you have permission to use, such as your own or Creative Commons ones."},
        {"id": "download_minutes", "label": "Download at most (minutes)", "type": "number", "section": "sec_videos",
         "default": G["download_minutes"], "min": 0,
         "help_text": "0 downloads the entire video. Channels loop, so an hour of a 10-hour video is usually plenty; "
                      "a whole one can take 10 GB or more and hours to optimize."},

        {"id": "sec_optimize", "label": "Optimize videos", "type": "section", "collapsed": True},
        {"id": "opt_info", "label": "About", "type": "info", "section": "sec_optimize",
         "description": "Makes a smaller copy of a video that is easy to play and loops smoothly. Used by 'Optimize "
         "Video' for the video chosen here, and after each download if that is on. It runs in the background on half "
         "of the CPU; an hour of video can take from several minutes to a few hours. Click Save before starting."},
        {"id": "opt_video", "label": "Video to optimize", "type": "select", "section": "sec_optimize",
         "default": G["opt_video"], "options": _opts(("_none", "Choose a video")) + [
             {"value": v, "label": v} for v in videos]},
        {"id": "opt_after_download", "label": "Optimize downloads automatically", "type": "boolean",
         "section": "sec_optimize", "default": G["opt_after_download"]},
        {"id": "opt_codec", "label": "Format", "type": "select", "section": "sec_optimize", "default": G["opt_codec"],
         "options": _opts(("h264", "H.264 (faster to convert)"), ("h265", "H.265 (smaller file, about 3x slower to convert)")),
         "help_text": "This is only how the file is stored. Channels are always sent in the format set under output."},
        {"id": "opt_quality", "label": "File size", "type": "select", "section": "sec_optimize",
         "default": G["opt_quality"],
         "options": _opts(("best", "Best quality"), ("balanced", "Balanced"), ("small", "Smallest file")),
         "help_text": "At most, per hour of 1080p: Best 3.7 GB, Balanced 2.1 GB, Smallest 1.2 GB. With H.265: 2.3, 1.4 "
                      "and 0.8 GB. Calm fires usually come out much smaller."},
        {"id": "opt_resolution", "label": "Resolution", "type": "select", "section": "sec_optimize",
         "default": G["opt_resolution"], "options": _opts(("1080", "1080p"), ("720", "720p"), ("0", "Same as the original")),
         "help_text": "Videos are never enlarged."},
        {"id": "opt_length", "label": "Longest video to make", "type": "select", "section": "sec_optimize",
         "default": G["opt_length"], "options": _opts(("10", "10 minutes"), ("30", "30 minutes"), ("60", "1 hour"),
                                                      ("120", "2 hours"), ("0", "No limit")),
         "help_text": "For 'Optimize Video'. Downloads have their own limit, under 'Fireplace videos'."},
        {"id": "opt_skip_start", "label": "Skip at the start (seconds)", "type": "number", "section": "sec_optimize",
         "default": 0, "help_text": "Cuts off an intro."},
        {"id": "opt_skip_end", "label": "Skip at the end (seconds)", "type": "number", "section": "sec_optimize",
         "default": 0, "help_text": "Cuts off an outro. Not needed if the length limit already ends the video earlier."},
        {"id": "opt_loop", "label": "Smooth loop", "type": "boolean", "section": "sec_optimize", "default": G["opt_loop"],
         "help_text": "Fades the end into the beginning over 2 seconds, so the restart is hard to notice."},
        {"id": "opt_sound", "label": "Keep the video's own sound", "type": "boolean", "section": "sec_optimize",
         "default": G["opt_sound"], "help_text": "Only needed for channels that use the video's own sound."},
        {"id": "opt_replace", "label": "Replace the original", "type": "boolean", "section": "sec_optimize",
         "default": G["opt_replace"],
         "help_text": "Off: 'Optimize Video' saves a copy next to the original. On: the original is deleted once the "
                      "new file has been checked, including any parts you cut off."},
    ]
    if str(_config.gget(settings, "video_folder") or "").strip():       # only for those who set it before 0.2.16
        fields.append(
            {"id": "video_folder", "label": "Old video folder", "type": "string", "section": "sec_videos", "default": "",
             "help_text": "Still works, but videos now live in the library folder above. To switch: move your videos "
                          "there, click 'Reload Video List', choose them again in each channel, then clear this."})
    return fields


def _channel_fields(n, settings, ch_opts, vid_opts, pl_opts, genre_opts, prof_opts):
    k = lambda key: _config.ckey(n, key)  # noqa: E731
    sec = f"sec_ch{n}"
    name = _config.channel(settings, n)["name"]
    f = [
        {"id": sec, "label": f"Channel {n}: {name}", "type": "section", "collapsed": n > 1},
        {"id": k("name"), "label": "Channel name", "type": "string", "section": sec,
         "default": "YuleLog" if n == 1 else f"YuleLog {n}"},
        {"id": k("number"), "label": "Channel number (0 = let Dispatcharr decide)", "type": "number",
         "section": sec, "default": 0},
        {"id": k("profiles"), "label": "Channel profiles", "type": "multiselect", "section": sec,
         "default": ["_all"], "options": prof_opts,
         "help_text": "Which Dispatcharr channel profiles show this channel. Applied by 'Create / Update Channels'."},
        {"id": k("logo"), "label": "Channel logo", "type": "file", "section": sec,
         "accept": ".png,.jpg,.jpeg,.webp,.gif", "max_size": 5 * 1024 * 1024,
         "help_text": "Leave empty to use the YuleLog logo. Click 'Create / Update Channels' after changing it."},
        {"id": k("logo_url"), "label": "Channel logo URL (optional)", "type": "string", "section": sec,
         "default": "", "placeholder": "https://example.com/logo.png",
         "help_text": "Used instead of the uploaded logo when set. Dispatcharr can't load logos from localhost/127.0.0.1 addresses."},
        {"id": k("video"), "label": "Video", "type": "select", "section": sec, "default": C["video"],
         "options": vid_opts},
        {"id": k("video_channel"), "label": "Video channel", "type": "select", "section": sec,
         "default": "_none", "options": ch_opts, "help_text": "Used when Video is 'A Dispatcharr channel'."},
        {"id": k("video_custom"), "label": "Video URL", "type": "string", "section": sec,
         "default": "", "help_text": "Used when Video is 'Video URL'. Links to video files loop; live streams play as they are."},
        {"id": k("video_random"), "label": "Start the video at a random point", "type": "boolean",
         "section": sec, "default": C["video_random"],
         "help_text": "For video files a minute or longer: each time the channel starts it picks a random spot, "
                      "then plays to the end and carries on from the beginning."},
        {"id": k("video_image"), "label": "Background image", "type": "file", "section": sec,
         "accept": ".png,.jpg,.jpeg,.webp", "max_size": 20 * 1024 * 1024,
         "help_text": "Used when Video is 'Uploaded image'."},
        {"id": k("audio"), "label": "Audio", "type": "select", "section": sec, "default": C["audio"],
         "options": _opts(("subsonic", "Navidrome / Subsonic"), ("ma", "Music Assistant"),
                          ("subwave", "SUB/WAVE radio"), ("channel", "Another Dispatcharr channel"), ("video", "The video's own sound"),
                          ("crackle", "Crackling fire only"), ("none", "No sound"))},
        {"id": k("audio_channel"), "label": "Audio channel", "type": "select", "section": sec,
         "default": "_none", "options": ch_opts,
         "help_text": "Ignored unless Audio, just above, is set to 'Another Dispatcharr channel'."},
        {"id": k("crackle"), "label": "Fire crackle under the audio", "type": "select", "section": sec,
         "default": C["crackle"],
         "options": _opts(("off", "Off"), ("soft", "Soft"), ("medium", "Medium"), ("loud", "Loud"))},
        {"id": k("music_mode"), "label": "Music to play", "type": "select", "section": sec,
         "default": C["music_mode"],
         "options": _opts(("random", "Whole library, random"), ("playlists", "Selected playlists"),
                          ("genres", "Selected genres"), ("favorites", "Favorites / starred"),
                          ("uris", "Music Assistant items listed below"))},
        {"id": k("playlists"), "label": "Playlists", "type": "multiselect", "section": sec, "default": [],
         "options": pl_opts,
         "help_text": "Empty? Fill in your music server and run 'Refresh Music Libraries'."},
        {"id": k("genres"), "label": "Genres", "type": "multiselect", "section": sec, "default": [],
         "options": genre_opts},
        {"id": k("min_rating"), "label": "Minimum rating (Subsonic)", "type": "select", "section": sec,
         "default": C["min_rating"],
         "options": _opts(("0", "Any"), ("1", "1 star"), ("2", "2 stars"), ("3", "3 stars"),
                          ("4", "4 stars"), ("5", "5 stars"))},
        {"id": k("year_from"), "label": "From year (Subsonic, 0 = any)", "type": "number", "section": sec,
         "default": 0},
        {"id": k("year_to"), "label": "To year (Subsonic, 0 = any)", "type": "number", "section": sec,
         "default": 0},
        {"id": k("shuffle"), "label": "Shuffle", "type": "boolean", "section": sec, "default": True},
        {"id": k("crossfade"), "label": "Crossfade seconds (Subsonic)", "type": "number", "section": sec,
         "default": 0},
        {"id": k("ma_start"), "label": "When the channel starts (Music Assistant)", "type": "select",
         "section": sec, "default": C["ma_start"],
         "options": _opts(("resume", "Resume its queue, or start the selection"),
                          ("selection", "Always start the selection"),
                          ("external", "Do nothing; I'll pick music in Music Assistant"))},
        {"id": k("ma_uris"), "label": "Music Assistant items (URIs, one per line)", "type": "text",
         "section": sec, "default": "", "rows": 3,
         "placeholder": "library://playlist/12\nspotify://playlist/37i9dQZF1DX0Yxoavh5qJV",
         "help_text": "Copy an item's URI in Music Assistant from its ... menu."},
        {"id": k("overlay"), "label": "Now playing overlay", "type": "select", "section": sec,
         "default": C["overlay"],
         "options": _opts(("off", "Off"), ("track", "When the track changes"), ("always", "Always"))},
        {"id": k("overlay_secs"), "label": "Show for (seconds)", "type": "number", "section": sec,
         "default": C["overlay_secs"]},
        {"id": k("overlay_repeat"), "label": "Show again every (minutes, 0 = once per track)", "type": "number",
         "section": sec, "default": 0},
        {"id": k("overlay_position"), "label": "Overlay position", "type": "select", "section": sec,
         "default": C["overlay_position"],
         "options": _opts(("top_left", "Top left"), ("top_right", "Top right"), ("bottom_left", "Bottom left"),
                          ("bottom_right", "Bottom right"), ("bottom_center", "Bottom center"))},
        {"id": k("overlay_size"), "label": "Overlay size", "type": "select", "section": sec,
         "default": C["overlay_size"],
         "options": _opts(("small", "Small"), ("medium", "Medium"), ("large", "Large"))},
        {"id": k("overlay_art"), "label": "Show album art", "type": "boolean", "section": sec, "default": True},
        {"id": k("sxm"), "label": "SiriusXM now playing for channel audio", "type": "select", "section": sec,
         "default": C["sxm"],
         "options": _opts(("auto", "On (match the channel name)"), ("off", "Off"))},
        {"id": k("sxm_station"), "label": "SiriusXM station override", "type": "string", "section": sec,
         "default": "", "help_text": "Station name, number or id when the channel name doesn't match."},
        {"id": k("sxm_delay"), "label": "Metadata delay for this channel (seconds)", "type": "string",
         "section": sec, "default": "", "placeholder": "default"},
    ]
    return f


def build_fields(settings, data_dir):
    settings = settings or {}
    cat = _catalog.load(data_dir)
    fields = _global_fields(settings, data_dir, cat)
    ch_opts = channel_options()
    vid_opts = video_options(data_dir, settings)
    pl_opts = _catalog.playlist_options(cat, settings)
    genre_opts = _catalog.genre_options(cat, settings)
    prof_opts = profile_options()
    for n in range(1, _config.channel_count(settings) + 1):
        fields += _channel_fields(n, settings, ch_opts, vid_opts, pl_opts, genre_opts, prof_opts)
    return fields
