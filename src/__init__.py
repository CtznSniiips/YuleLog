"""YuleLog: fireplace + music channels for Dispatcharr."""

import http.client
import json
import logging
import os
import time
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_PLUGIN_DIR, "plugin.json"), encoding="utf-8") as _fh:
    _MANIFEST = json.load(_fh)

MAX_VIDEO_BYTES = 2 * 1024 ** 3


def _load(name):
    """Load a sibling module by file path (robust across Dispatcharr plugin
    reloads, where the parent package may be missing from sys.modules).
    Pattern from the Dispatcharr Multiview plugin (MIT)."""
    import importlib._bootstrap
    import importlib.util
    import sys

    full = f"{__name__}.{name}"
    with importlib._bootstrap._ModuleLockManager(full):
        if full in sys.modules:
            return sys.modules[full]
        spec = importlib.util.spec_from_file_location(full, os.path.join(_PLUGIN_DIR, f"{name}.py"))
        mod = importlib.util.module_from_spec(spec)
        mod.__builtins__ = __builtins__
        sys.modules[full] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(full, None)
            raise
        return mod


def _cfg():
    return _load("config")


def _settings(context):
    getter = context.get("get_settings")
    if getter:
        try:
            return getter() or {}
        except Exception:
            pass
    return context.get("settings") or {}


def _port(settings):
    c = _cfg()
    return c._int(c.gget(settings, "server_port"), c.DEFAULT_PORT) or c.DEFAULT_PORT


class Plugin:
    name = _MANIFEST["name"]
    version = _MANIFEST["version"]
    description = _MANIFEST["description"]
    author = _MANIFEST["author"]
    help_url = _MANIFEST.get("help_url")
    actions = _MANIFEST["actions"]

    # ------------------------------------------------------------ settings
    def get_fields(self, context):
        try:
            return _load("fields").build_fields(context.get("settings") or {}, context.get("data_dir"))
        except Exception:
            logger.exception("YuleLog could not build its settings")
            return [{"id": "error", "label": "YuleLog", "type": "info",
                     "description": "Settings could not be built; check the Dispatcharr log."}]

    # ------------------------------------------------------------ service
    def on_leader_acquired(self, context):
        context["start_service"](lambda stop: self._service(stop, context), name="yulelog")

    def on_leader_lost(self, context):
        pass

    def _service(self, stop_event, context):
        server_mod = _load("server")
        outputs = _load("outputs")
        settings = _settings(context)
        try:                                        # so there is a folder to copy videos into
            os.makedirs(_cfg().video_dir(context["data_dir"]), exist_ok=True)
        except OSError as exc:
            logger.warning("YuleLog could not create its video folder: %s", exc)
        srv = server_mod.YuleLogServer(_port(settings), data_dir=context["data_dir"],
                                       get_settings=lambda: _settings(context))
        state = {"next": 0.0}

        def tick():
            now = time.monotonic()
            if now < state["next"]:
                return
            state["next"] = now + 5
            try:
                from celery.result import AsyncResult
                outputs.advance(context["data_dir"], context["dispatch_internal_task"], AsyncResult,
                                get_settings=lambda: _settings(context))
            except Exception:
                logger.exception("YuleLog refresh step failed")
            finally:
                try:
                    from django.db import close_old_connections
                    close_old_connections()
                except Exception:
                    pass

        srv.serve(stop_event, on_tick=tick)

    # ------------------------------------------------------------ actions
    def run(self, action, params, context):
        settings = _settings(context)
        data_dir = context.get("data_dir")
        if action == "publish":
            # no plugin reload here: a reload restarts the stream server and
            # would cut off every YuleLog channel that is playing
            return _load("outputs").publish(settings, data_dir, context["dispatch_internal_task"],
                                            context.get("dispatcharr"))
        if action == "refresh_catalog":
            summary, errors = _load("catalog").refresh(settings, data_dir)
            if not summary and not errors:
                return {"status": "error", "message": "Fill in a Navidrome/Subsonic or Music Assistant server first."}
            message = "; ".join(summary + errors)
            status = "partial" if errors and summary else ("error" if errors else "ok")
            out = {"status": status, "message": message}
            if summary:
                out["_dispatcharr"] = {"refresh": "plugin"}
            return out
        if action == "test_sources":
            return self._test(settings)
        if action == "download_video":
            return self._download(settings, data_dir, context)
        if action == "restart_streams":
            return self._restart(settings)
        if action == "reload_lists":
            c = _cfg()
            count = len(c.library_videos(data_dir)) + len(c.folder_videos(c.gget(settings, "video_folder")))
            return {"status": "ok", "message": f"Found {count} video(s); the channel settings now list them.",
                    "_dispatcharr": {"refresh": "plugin"}}
        return {"status": "error", "message": f"Unknown action: {action}"}

    def stop(self, context):
        pass

    # ------------------------------------------------------------ helpers
    def _restart(self, settings):
        conn = http.client.HTTPConnection("127.0.0.1", _port(settings), timeout=10)
        try:
            conn.request("POST", "/internal/restart", body=b"{}", headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            count = json.loads(resp.read(4096)).get("count", 0)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return {"status": "error", "message": f"YuleLog's stream server is not reachable: {exc}"}
        finally:
            conn.close()
        return {"status": "ok", "message": f"Restarted {count} active YuleLog channel(s)."}

    def _sharing(self, settings, channel_ids):
        """({id: problem or ""}) for the channels YuleLog reads. YuleLog's server is
        asked because it is what opens them; empty if it can't be reached from here."""
        out = {}
        for cid in channel_ids:
            conn = http.client.HTTPConnection("127.0.0.1", _port(settings), timeout=10)
            try:
                conn.request("GET", f"/internal/sharing/{urllib.parse.quote(cid, safe='')}")
                resp = conn.getresponse()
                if resp.status == 200:
                    out[cid] = str(json.loads(resp.read(4096))["problem"])
            except (OSError, http.client.HTTPException, ValueError, KeyError) as exc:
                logger.debug("sharing check for channel %s: %s", cid, exc)
                break
            finally:
                conn.close()
        return out

    def _test(self, settings):
        c = _cfg()
        from .engine import httputil, musicassistant, stellar, subsonic, xmplaylist
        lines, failed = [], False
        if c.subsonic_ready(settings):
            try:
                client = subsonic.SubsonicClient(c.gget(settings, "subsonic_url"), c.gget(settings, "subsonic_username"),
                                                 c.gget(settings, "subsonic_password"),
                                                 legacy_auth=bool(c.gget(settings, "subsonic_legacy_auth")))
                lines.append(f"Subsonic: connected ({client.ping()})")
            except Exception as exc:
                failed = True
                lines.append(f"Subsonic: {exc}")
        if c.ma_ready(settings):
            try:
                client = musicassistant.MAClient(c.gget(settings, "ma_url"), c.gget(settings, "ma_token"))
                players = client.call("players/all") or []
                lines.append(f"Music Assistant: connected ({len(players)} players)")
            except Exception as exc:
                failed = True
                lines.append(f"Music Assistant: {exc}")
            host, port = c.ma_slim_host(settings), c._int(c.gget(settings, "ma_slimproto_port"), 3483)
            try:
                httputil.tcp_connect(host, port, timeout=5).close()
                lines.append(f"Music Assistant SlimProto {host}:{port}: reachable")
            except ConnectionRefusedError:
                failed = True
                lines.append(f"Music Assistant SlimProto {host}:{port}: nothing is listening. Enable the "
                             "Squeezelite player provider in Music Assistant and check its port.")
            except OSError as exc:
                failed = True
                lines.append(f"Music Assistant SlimProto {host}:{port}: {exc}")
        if c.subwave_ready(settings):
            import urllib.error
            from .engine import subwave as _sw
            stream, api = c.subwave_endpoints(settings)
            try:
                payload = httputil.get_json(f"{api}/now-playing", timeout=10)
                track = _sw.track_from_payload(payload, api)
                online = payload.get("streamOnline")
                lines.append("SUB/WAVE: connected" + ("" if online is not False else " (stream is offline)") +
                             (f", now playing {track.title}" + (f" by {track.artist}" if track.artist else "")
                              if track else ""))
            except Exception as exc:
                failed = True
                lines.append(f"SUB/WAVE now playing: {exc}")
            try:
                req = urllib.request.Request(stream, headers={"User-Agent": httputil.USER_AGENT})
                parts = urllib.parse.urlsplit(stream)
                if parts.password is not None:
                    import base64
                    token = base64.b64encode(f"{urllib.parse.unquote(parts.username or '')}:"
                                             f"{urllib.parse.unquote(parts.password)}".encode()).decode()
                    req = urllib.request.Request(httputil._redact(stream), headers={
                        "User-Agent": httputil.USER_AGENT, "Authorization": f"Basic {token}"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    resp.read(4096)
                lines.append(f"SUB/WAVE stream: OK ({httputil._redact(stream)})")
            except urllib.error.HTTPError as exc:
                failed = True
                hint = " (wrong or missing station password)" if exc.code == 401 else (
                    " (that format isn't enabled in SUB/WAVE)" if exc.code == 404 else "")
                lines.append(f"SUB/WAVE stream: HTTP {exc.code}{hint}")
            except Exception as exc:
                failed = True
                lines.append(f"SUB/WAVE stream: {exc}")
        uses_sxm, reads = [], []
        for n in range(1, c.channel_count(settings) + 1):
            ch = c.channel(settings, n)
            ignored = c.unused_audio_channel(ch)
            if ignored:
                failed = True
                lines.append(f"{ch['name']}: {ignored}")
            for kind in ("audio", "video"):
                other = str(ch[f"{kind}_channel"] or "")
                if ch[kind] == "channel" and other not in ("", "_none", *reads):
                    reads.append(other)
            cid = ch["audio_channel"] if ch["audio"] == "channel" else (
                ch["video_channel"] if ch["audio"] == "video" and ch["video"] == "channel" else None)
            if cid and cid != "_none" and ch["sxm"] != "off":
                uses_sxm.append((n, ch, cid))
        if uses_sxm:
            names = _load("dispatcharr_proxy").channel_names([cid for _, _, cid in uses_sxm])
            source = "XMPlaylist" if c.gget(settings, "sxm_source") == "xmplaylist" else "StellarTunerLog"
            try:
                if source == "XMPlaylist":
                    stations, playing = xmplaylist.XMPlaylistFeed().check()
                    if not playing:
                        failed = True
                    lines.append(f"XMPlaylist feed: recent songs for {playing} stations")
                else:
                    feed = stellar.StellarFeed(api_key=str(c.gget(settings, "stl_api_key") or ""),
                                               feed_url=str(c.gget(settings, "stl_feed_url") or ""))
                    _payload, stations = feed.fetch()
                lines.append(f"{source}: {len(stations)} stations")
                for n, ch, cid in uses_sxm:
                    name = names.get(str(cid), f"channel {cid}")
                    st = stellar.match_station(stations, name, ch["sxm_station"])
                    lines.append(f"  {ch['name']}: '{name}' -> " +
                                 (f"{st.get('name')} (ch {st.get('channel_number')})" if st else
                                  "no match; set a SiriusXM station override"))
            except Exception as exc:
                failed = True
                lines.append(f"{source}: {exc}")
        sharing = self._sharing(settings, reads)
        if sharing:
            names = _load("dispatcharr_proxy").channel_names(sharing)
            for cid, problem in sharing.items():
                failed = failed or bool(problem)
                lines.append(f"'{names.get(cid, f'channel {cid}')}': " + (
                    f"other players can't use it while YuleLog does: {problem}" if problem else
                    "other players can use it at the same time as YuleLog"))
        if not lines:
            return {"status": "ok", "message": "Nothing to test yet: no music servers or SiriusXM channels set up."}
        return {"status": "partial" if failed else "ok", "message": "\n".join(lines), "details": lines}

    def _download(self, settings, data_dir, context):
        url = str(settings.get("video_download_url") or "").strip()
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return {"status": "error", "message": "Enter an http(s) link to a video file first."}
        name = os.path.basename(urllib.parse.unquote(parsed.path)) or "video.mp4"
        name = "".join(ch if ch.isalnum() or ch in " ._-" else "_" for ch in name).strip(" .") or "video.mp4"
        if not name.lower().endswith(_cfg().VIDEO_EXTS):
            name += ".mp4"
        vdir = _cfg().video_dir(data_dir)
        os.makedirs(vdir, exist_ok=True)
        dest = os.path.join(vdir, name)
        tmp = dest + ".part"
        progress = context.get("report_progress") or (lambda *a: None)
        req = urllib.request.Request(url, headers={"User-Agent": "YuleLog-Dispatcharr/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                if total > MAX_VIDEO_BYTES:
                    raise ValueError("the file is larger than 2 GB")
                got = 0
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > MAX_VIDEO_BYTES:
                        raise ValueError("the file is larger than 2 GB")
                    out.write(chunk)
                    if total:
                        progress(int(got * 100 / total), f"Downloaded {got // (1024 * 1024)} MB")
            os.replace(tmp, dest)
        except Exception as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return {"status": "error", "message": f"Download failed: {exc}"}
        return {"status": "ok", "message": f"Saved {name}. Pick '{name}' as a channel's video.",
                "_dispatcharr": {"refresh": "plugin"}}
