"""YuleLog stream server (gevent pywsgi, loopback only).

Routes:
  GET  /stream/{n}                   MPEG-TS for YuleLog channel n (one worker per channel)
  GET  /internal/realsrc/{channel}   A Dispatcharr channel's TS, read by workers
  GET  /logo.png                     Channel logo for the M3U
  GET  /health
  GET  /internal/status              Active channels (JSON)
  POST /internal/restart             Stop every active worker
  GET  /internal/sharing/{channel}   Can other players use this channel too? (JSON)

Dispatcharr's live proxy is the only client of /stream/{n} and fans the
stream out to viewers, so no client sharing is needed here. The worker
process lifecycle (gevent-safe subprocess, reaping the process group) is
adapted from the Dispatcharr Multiview plugin (MIT, sethwv).
"""

import importlib.util
import json
import logging
import os
import signal
import subprocess
import sys
import time
import traceback
import types
import uuid
from collections import deque
from contextvars import copy_context
from urllib.parse import parse_qs

from . import config as _config
from . import dispatcharr_proxy as _proxy

logger = logging.getLogger(__name__)

_CODE_DIR = os.path.dirname(os.path.abspath(__file__))
_WORKER = os.path.join(_CODE_DIR, "worker.py")
CHUNK = 188 * 348
STARTUP_TIMEOUT = 45
STARTUP_PACKETS = 7
FAILURE_COOLDOWNS = (3, 10, 30, 120)
_native_subprocess = None


class _ClosingIterator:
    """WSGI response iterator that always runs its cleanup once."""

    def __init__(self, iterable, cleanup):
        self._it = iter(iterable)
        self._cleanup = cleanup
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            close = getattr(self._it, "close", None)
            if close:
                close()
        finally:
            self._cleanup()


def _python_exe():
    import shutil
    cand = sys.executable
    if cand and os.path.basename(cand).startswith("python"):
        return cand
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return cand or "python3"


def _spawn(cmd, env):
    """Start a child without gevent's default-loop-only child watcher."""
    from gevent import monkey
    from gevent.fileobject import FileObjectPosix

    global _native_subprocess
    if _native_subprocess is None:
        spec = importlib.util.spec_from_file_location("_yulelog_subprocess", subprocess.__file__)
        native = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(native)
        native._USE_POSIX_SPAWN = False
        native_os = types.ModuleType("_yulelog_os")
        native_os.__dict__.update(vars(os))
        native_os.close = monkey.get_original("os", "close")
        native_os.waitpid = monkey.get_original("os", "waitpid")
        native.os = native_os
        _native_subprocess = native
    proc = _native_subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, bufsize=0, start_new_session=True)
    proc.stdin = FileObjectPosix(proc.stdin, mode="wb")
    proc.stdout = FileObjectPosix(proc.stdout, mode="rb")
    proc.stderr = FileObjectPosix(proc.stderr, mode="rb")
    return proc


def _wait(proc, timeout):
    try:
        return proc.wait(timeout)
    except subprocess.TimeoutExpired:
        return None


def _close_db():
    try:
        from django.db import close_old_connections
        close_old_connections()
    except Exception:
        pass


class _StallWatchdog:
    """Log where the server thread is stuck if it stops responding.

    Every stream runs on this one thread, and some Dispatcharr calls it makes
    (Redis, database, locks) really block here, so one slow call silences every
    channel. This runs on a native thread, which keeps going meanwhile."""

    LIMIT = 5.0

    def __init__(self, limit=LIMIT):
        from gevent import monkey
        self.limit = limit
        self._last = time.monotonic()
        self._ident = monkey.get_original("threading", "get_ident")()
        self._event = monkey.get_original("threading", "Event")()
        self._thread = monkey.get_original("threading", "Thread")(target=self._run, daemon=True,
                                                                 name="yulelog-watchdog")

    def start(self):
        self.beat()
        self._thread.start()

    def beat(self):
        self._last = time.monotonic()

    def stop(self):
        self._event.set()

    def _run(self):
        reported = None
        while not self._event.wait(min(1.0, self.limit / 2)):
            last = self._last
            if reported is not None and last != reported:
                logger.warning("YuleLog server is responding again after %.0fs", last - reported)
                reported = None
            if reported is None and time.monotonic() - last > self.limit:
                reported = last
                frame = sys._current_frames().get(self._ident)
                where = "".join(traceback.format_stack(frame)[-8:]) if frame else "unknown"
                logger.warning("YuleLog server has not responded for %.0fs; every channel is paused. Stuck in:\n%s",
                               time.monotonic() - last, where)


class YuleLogServer:
    def __init__(self, port, *, data_dir, get_settings):
        self.host = "127.0.0.1"
        self.port = port
        self.data_dir = data_dir
        self.get_settings = get_settings
        self._server = None
        self._context = None
        self.active = {}        # slot -> info dict
        self._not_shared = set()    # reasons already logged
        self.tokens = {}        # worker token -> set of realsrc greenlets
        self.failures = {}      # slot -> (count, retry_at)

    # ---------------------------------------------------------------- wsgi
    def wsgi_app(self, environ, start_response):
        if self._context is None:
            return self._route(environ, start_response)
        ctx = self._context.copy()
        response = ctx.run(self._route, environ, start_response)

        def body():
            it = ctx.run(iter, response)
            while True:
                try:
                    chunk = ctx.run(next, it)
                except StopIteration:
                    return
                yield chunk
        return _ClosingIterator(body(), lambda: ctx.run(getattr(response, "close", lambda: None)))

    def _route(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "GET")
        if environ.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b"Forbidden\n"]
        try:
            if path == "/health":
                start_response("200 OK", [("Content-Type", "text/plain")])
                return [b"OK\n"]
            if path == "/logo.png" or path.startswith("/logo/"):
                return self._serve_logo(path, start_response)
            if path == "/internal/status":
                return self._json(start_response, "200 OK", {"active": [
                    {"slot": s, "name": i["name"], "since": i["since"]} for s, i in sorted(self.active.items())]})
            if path == "/internal/restart" and method == "POST":
                if environ.get("HTTP_ORIGIN"):
                    start_response("403 Forbidden", [("Content-Type", "text/plain")])
                    return [b"Forbidden\n"]
                return self._json(start_response, "200 OK", {"count": self.stop_all("restart requested")})
            if path.startswith("/stream/"):
                return self._serve_stream(path.split("/")[2], start_response)
            if path.startswith("/internal/sharing/"):
                channel_uuid = _proxy.resolve_channel_uuid(path.rsplit("/", 1)[-1])
                problem = _proxy.sharing_problem(channel_uuid) if channel_uuid else "the channel no longer exists"
                return self._json(start_response, "200 OK", {"problem": problem})
            if path.startswith("/internal/realsrc/"):
                token = parse_qs(environ.get("QUERY_STRING", "")).get("worker", [None])[0]
                return self._serve_realsrc(path.rsplit("/", 1)[-1], token, start_response)
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not Found\n"]
        finally:
            _close_db()

    def _serve_logo(self, path, start_response):
        import mimetypes

        logo = os.path.join(_CODE_DIR, "logo.png")
        slot = path.rsplit("/", 1)[-1].split(".", 1)[0]
        if slot.isdigit():
            logo = _config.logo_file(self.get_settings() or {}, int(slot)) or logo
        try:
            with open(logo, "rb") as fh:
                data = fh.read(20 * 1024 * 1024)
        except OSError:
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not Found\n"]
        ctype = mimetypes.guess_type(logo)[0] or "image/png"
        start_response("200 OK", [("Content-Type", ctype), ("Content-Length", str(len(data))),
                                  ("Cache-Control", "max-age=3600")])
        return [data]

    @staticmethod
    def _json(start_response, status, data):
        body = json.dumps(data).encode()
        start_response(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")])
        return [body]

    @staticmethod
    def _unavailable(start_response, reason, retry=5):
        start_response("503 Service Unavailable", [("Content-Type", "text/plain"), ("Retry-After", str(retry)),
                                                   ("Cache-Control", "no-store")])
        return [f"{reason}\n".encode()]

    # ---------------------------------------------------------------- streams
    def _serve_stream(self, raw_slot, start_response):
        try:
            slot = int(raw_slot)
        except ValueError:
            start_response("400 Bad Request", [("Content-Type", "text/plain")])
            return [b"Invalid channel\n"]
        count, retry_at = self.failures.get(slot, (0, 0))
        if time.monotonic() < retry_at:
            return self._unavailable(start_response, "YuleLog channel is cooling down after failures",
                                     int(retry_at - time.monotonic()) + 1)
        if slot in self.active:
            # Dispatcharr reconnecting while the previous worker winds down
            self.stop_slot(slot, "replaced by a new request")
        settings = self.get_settings() or {}
        if slot < 1 or slot > _config.channel_count(settings):
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Unknown YuleLog channel\n"]
        token = uuid.uuid4().hex
        ch = _config.channel(settings, slot)
        ids = {ch["video_channel"], ch["audio_channel"]} - {"_none", "", None}
        try:
            cfg = _config.build_worker_config(settings, slot, code_dir=_CODE_DIR, data_dir=self.data_dir,
                                              port=self.port, token=token,
                                              channel_names=_proxy.channel_names(ids))
        except ValueError as exc:
            logger.warning("YuleLog channel %s is not configured: %s", slot, exc)
            return self._unavailable(start_response, f"YuleLog channel {slot}: {exc}", 30)
        missing = _config.replace_missing_video(cfg, _CODE_DIR)
        if missing:
            logger.warning("YuleLog channel %s (%s): video file %s was not found, so the built-in fireplace is playing. "
                           "Choose the video again in the channel's settings.", slot, ch["name"], missing)
        ignored = _config.unused_audio_channel(ch)
        if ignored:
            logger.warning("YuleLog channel %s (%s): %s", slot, ch["name"], ignored)
        return self._launch(slot, token, cfg, start_response)

    def _launch(self, slot, token, cfg, start_response):
        import gevent

        env = dict(os.environ, PYTHONUNBUFFERED="1")
        env.pop("DJANGO_SETTINGS_MODULE", None)
        info = {"name": cfg.get("name"), "since": time.time(), "token": token,
                "stderr": deque(maxlen=40), "proc": None, "cleaning": False}
        self.tokens[token] = set()
        self.active[slot] = info
        proc = None
        try:
            with gevent.Timeout(STARTUP_TIMEOUT, RuntimeError("worker startup timed out")):
                proc = _spawn([_python_exe(), _WORKER], env)
                info["proc"] = proc
                info["stderr_gl"] = gevent.spawn(self._drain, proc, slot, info)
                proc.stdin.write(json.dumps(cfg).encode())
                proc.stdin.close()
                first = bytearray()
                need = 188 * STARTUP_PACKETS
                while len(first) < need:
                    chunk = proc.stdout.read(need - len(first))
                    if not chunk:
                        raise RuntimeError("worker exited during startup")
                    first += chunk
                if any(first[i] != 0x47 for i in range(0, need, 188)):
                    raise RuntimeError("worker produced invalid MPEG-TS")
        except Exception as exc:
            logger.warning("YuleLog channel %s failed to start: %s\n%s", slot, exc, "\n".join(info["stderr"]))
            self._cleanup(slot, info, str(exc))
            delay = self._record_failure(slot)
            return self._unavailable(start_response, f"YuleLog channel {slot} failed to start", delay)
        logger.info("YuleLog channel %s (%s) started", slot, cfg.get("name"))
        start_response("200 OK", [("Content-Type", "video/mp2t"), ("Cache-Control", "no-cache"),
                                  ("X-Accel-Buffering", "no")])

        def pump():
            reason = "worker output ended"
            try:
                yield bytes(first)
                while True:
                    chunk = proc.stdout.read(CHUNK)
                    if not chunk:
                        break
                    yield chunk
            except GeneratorExit:
                reason = "viewer disconnected"
                raise
            finally:
                if reason == "worker output ended" and time.time() - info["since"] < 30:
                    self._record_failure(slot)
                else:
                    self.failures.pop(slot, None)
                self._cleanup(slot, info, reason)

        return _ClosingIterator(pump(), lambda: self._cleanup(slot, info, "response closed"))

    def _record_failure(self, slot):
        count = self.failures.get(slot, (0, 0))[0] + 1
        delay = FAILURE_COOLDOWNS[min(count, len(FAILURE_COOLDOWNS)) - 1]
        self.failures[slot] = (count, time.monotonic() + delay)
        return delay

    def _drain(self, proc, slot, info):
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                info["stderr"].append(line[-1000:])
                if " WARNING: " in line or " ERROR: " in line or "Traceback" in line:
                    logger.warning("yulelog[%s] %s", slot, line)
                elif " INFO: " in line:
                    logger.info("yulelog[%s] %s", slot, line)
                else:
                    logger.debug("yulelog[%s] %s", slot, line)
        except Exception:
            pass

    def _cleanup(self, slot, info, reason):
        import gevent

        if info.get("cleaning"):
            return
        info["cleaning"] = True
        proc = info.get("proc")
        try:
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
                code = gevent.get_hub().threadpool.apply(_wait, (proc, 5))
                if code is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    gevent.get_hub().threadpool.apply(_wait, (proc, 3))
                for pipe in (proc.stdout, proc.stderr):
                    try:
                        pipe.close()
                    except Exception:
                        pass
        except Exception:
            logger.exception("YuleLog channel %s cleanup failed", slot)
        finally:
            for gl in self.tokens.pop(info.get("token"), set()):
                gl.kill(block=False)
            if info.get("stderr_gl") is not None:
                info["stderr_gl"].kill(block=False)
            if self.active.get(slot) is info:
                self.active.pop(slot, None)
            logger.info("YuleLog channel %s ended: %s", slot, reason)

    def stop_slot(self, slot, reason):
        info = self.active.get(slot)
        if info:
            self._cleanup(slot, info, reason)

    def stop_all(self, reason):
        slots = list(self.active)
        # signal every worker first so they exit together, then reap them;
        # Dispatcharr gives the service only a few seconds to stop
        for slot in slots:
            proc = (self.active.get(slot) or {}).get("proc")
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
        for slot in slots:
            self.stop_slot(slot, reason)
        return len(slots)

    # ---------------------------------------------------------------- sources
    def _serve_realsrc(self, raw_id, token, start_response):
        import gevent

        sources = self.tokens.get(token)
        if sources is None:
            return self._unavailable(start_response, "worker is no longer active", 1)
        channel_uuid = _proxy.resolve_channel_uuid(raw_id)
        if channel_uuid is None:
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Unknown channel\n"]
        try:
            url, reason = _proxy.shared_stream_url(channel_uuid)
        except Exception as exc:  # noqa: BLE001
            url, reason = None, str(exc)
        if url:
            start_response("302 Found", [("Location", url), ("Content-Length", "0"), ("Cache-Control", "no-store")])
            return [b""]
        if reason and reason not in self._not_shared:
            self._not_shared.add(reason)
            logger.warning("YuleLog opens other channels privately, so other viewers can't share them: %s", reason)
        me = gevent.getcurrent()
        sources.add(me)
        gen = None
        first = None
        for attempt in range(3):
            gen = _proxy.live_stream(channel_uuid)
            try:
                first = next(gen)
                break
            except StopIteration:
                gen = None
                if attempt < 2:
                    gevent.sleep(1.0)
        if gen is None:
            sources.discard(me)
            return self._unavailable(start_response, "channel not ready", 3)
        start_response("200 OK", [("Content-Type", "video/mp2t"), ("Cache-Control", "no-cache")])

        def body():
            try:
                yield first
                yield from gen
            finally:
                gen.close()
                sources.discard(me)
                _close_db()

        return _ClosingIterator(body(), gen.close)

    # ---------------------------------------------------------------- lifecycle
    def serve(self, stop_event, on_tick=None):
        import gevent
        from gevent import pywsgi

        self._context = copy_context()
        watchdog = _StallWatchdog()
        try:
            # the previous instance may still be letting go of the port after a
            # plugin update; keep trying for a while rather than failing (which
            # makes Dispatcharr back off before restarting the service)
            for attempt in range(60):
                if stop_event.is_set():
                    return
                self._server = pywsgi.WSGIServer((self.host, self.port), self.wsgi_app, log=None)
                try:
                    self._server.start()
                    break
                except OSError:
                    if attempt == 59:
                        raise
                    if attempt == 0:
                        logger.info("YuleLog waiting for port %s to be free", self.port)
                    gevent.sleep(0.5)
            logger.info("YuleLog stream server listening on %s:%s", self.host, self.port)
            self._start_upload()
            watchdog.start()
            while not stop_event.is_set():
                watchdog.beat()
                if on_tick:
                    on_tick()
                gevent.sleep(0.5)
        finally:
            watchdog.stop()
            self.stop()

    def _start_upload(self):
        from gevent import pywsgi

        settings = self.get_settings() or {}
        if not _config._bool(_config.gget(settings, "upload_enabled")):
            return
        port = _config._int(_config.gget(settings, "upload_port"), 9394) or 9394
        from .upload import UploadApp
        app = UploadApp(self.data_dir)
        ctx = self._context

        def wsgi(environ, start_response):
            return ctx.copy().run(app, environ, start_response)
        try:
            self._upload_server = pywsgi.WSGIServer(("0.0.0.0", port), wsgi, log=None)
            self._upload_server.start()
            logger.info("YuleLog video upload page on port %s", port)
        except OSError as exc:
            logger.warning("YuleLog upload page could not listen on port %s: %s", port, exc)
            self._upload_server = None

    def stop(self):
        # close the listening sockets first so a restarted instance can bind
        for srv in (self._server, getattr(self, "_upload_server", None)):
            if srv is not None:
                try:
                    srv.close()
                except Exception:
                    pass
        # let readers of other channels leave properly: once this thread's event
        # loop is gone they can't, and Dispatcharr would keep them as viewers
        readers = [gl for sources in self.tokens.values() for gl in sources]
        self.stop_all("server stopping")
        if readers:
            import gevent
            gevent.joinall(readers, timeout=2)
        for srv in (self._server, getattr(self, "_upload_server", None)):
            if srv is not None:
                try:
                    srv.stop(timeout=1)
                except Exception:
                    pass
        logger.info("YuleLog stream server stopped")
