"""One polite copy of a JSON feed, shared by every YuleLog channel.

Each channel runs in its own process, so the copy lives in two small files (in
memory, /dev/shm, where available). Whichever channel finds the copy due takes
the lock and fetches it for all of them. Agreed with StellarTunerLog's admin:

* one request per install every ~10 s with a little jitter, whatever the
  number of channels;
* gzip and ETag/If-None-Match;
* a short timeout, and backing off on errors before using the backup feed.
"""

import fcntl
import hashlib
import json
import logging
import os
import random
import tempfile
import time

from . import httputil

log = logging.getLogger("yulelog.feed")

POLL_SECS = 10
JITTER_SECS = 2
BACKUP_POLL_SECS = 30
TIMEOUT = 5
TRIES = 3                   # failures in a row (10, 20, 40 s apart) before the backup is used
MAX_BACKOFF = 600
KEEP_SECS = 120             # an older copy isn't "now playing" any more


def _default_dir():
    return "/dev/shm" if os.access("/dev/shm", os.W_OK) else tempfile.gettempdir()


class SharedFeed:
    """``poll()`` returns the parsed feed when there is a new copy, else None."""

    def __init__(self, url, *, backup_url="", headers=None, poll_secs=None, directory=None):
        self.url = url
        self.backup_url = backup_url
        self.headers = {**(headers or {}), "Accept-Encoding": "gzip"}
        self.poll_secs = poll_secs      # None: half of what the feed asks for
        ident = json.dumps([os.getuid(), url, backup_url, sorted((headers or {}).items())])
        base = os.path.join(directory or _default_dir(),
                            "yulelog-feed-" + hashlib.sha256(ident.encode()).hexdigest()[:16])
        self._meta_path, self._body_path, self._lock_path = base + ".meta", base + ".json", base + ".lock"
        self._seen = None

    def poll(self):
        meta = self._read_meta()
        if self._due(meta):
            meta = self._refresh() or meta
        if not meta.get("seq") or meta["seq"] == self._seen or \
                not 0 <= time.monotonic() - meta.get("checked", 0) <= KEEP_SECS:
            return None
        try:
            with open(self._body_path, "rb") as fh:
                payload = json.loads(fh.read())
        except (OSError, ValueError):
            return None
        self._seen = meta["seq"]
        return payload

    # -- shared state (time.monotonic() is the same clock in every process) --

    def _read_meta(self):
        try:
            with open(self._meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            return meta if isinstance(meta, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _due(meta):
        left = meta.get("next", 0) - time.monotonic()
        return left <= 0 or left > 3600 + JITTER_SECS       # the latter: left over from before a reboot

    @staticmethod
    def _write(path, data):
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise

    def _refresh(self):
        """Fetch for everyone, unless another channel is already doing it."""
        with open(self._lock_path, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return None
            meta = self._read_meta()
            if not self._due(meta):
                return meta
            self._fetch(meta)
            self._write(self._meta_path, json.dumps(meta).encode())
            return meta

    # -- fetching --

    def _fetch(self, meta):
        fails = meta.get("fails", 0)
        on_backup = bool(self.backup_url) and fails >= TRIES
        now = time.monotonic()
        if not on_backup or now >= meta.get("retry_main", 0):
            error = self._request(meta, self.url)
            if error is None:
                if fails:
                    log.info("%s is answering again", httputil.redact(self.url))
                meta.update(fails=0, backup_fails=0)
                self._schedule(meta, self.poll_secs or meta.get("asked", 15))
                return
            fails += 1
            meta["fails"] = fails
            wait = max(self._backoff(fails), error[1])
            meta["retry_main"] = time.monotonic() + wait
            if not self.backup_url or fails < TRIES:
                log.log(logging.WARNING if fails == 1 else logging.INFO, "%s; trying again in %.0fs", error[0], wait)
                self._schedule(meta, wait)
                return
            if fails == TRIES:
                log.warning("%s; using %s for now", error[0], httputil.redact(self.backup_url))
        error = self._request(meta, self.backup_url)
        if error is None:
            meta["backup_fails"] = 0
            self._schedule(meta, BACKUP_POLL_SECS)
        else:
            meta["backup_fails"] = meta.get("backup_fails", 0) + 1
            wait = max(self._backoff(meta["backup_fails"] + 1), error[1])
            log.log(logging.WARNING if meta["backup_fails"] == 1 else logging.INFO,
                    "%s; trying again in %.0fs", error[0], wait)
            self._schedule(meta, wait)

    @staticmethod
    def _backoff(fails):
        return min(MAX_BACKOFF, POLL_SECS * 2 ** min(fails - 1, 10))

    @staticmethod
    def _schedule(meta, secs):
        meta["next"] = time.monotonic() + max(0.0, secs + random.uniform(-JITTER_SECS, JITTER_SECS))

    def _request(self, meta, url):
        """One request; None on success, else (message, seconds the server asked us to wait)."""
        headers, reply = dict(self.headers), {}
        if meta.get("etag") and meta.get("from") == url:
            headers["If-None-Match"] = meta["etag"]
        try:
            body = httputil.get_bytes(url, headers=headers, timeout=TIMEOUT, max_bytes=32 * 1024 * 1024,
                                      response_headers=reply)
            payload = json.loads(body)
            if not isinstance(payload, dict) or not payload.get("stations"):
                raise ValueError("no stations in it")
        except httputil.HTTPError as exc:
            if exc.status == 304 and "If-None-Match" in headers:
                meta["checked"] = time.monotonic()
                return None
            after = (exc.headers or {}).get("retry-after", "")
            return str(exc), min(3600, int(after)) if after.isdigit() else 0
        except ValueError as exc:
            return f"unusable answer from {httputil.redact(url)}: {exc}", 0
        self._write(self._body_path, body)
        try:
            asked = max(10, min(60, int(payload.get("poll_interval_seconds") or 30) // 2))
        except (TypeError, ValueError):
            asked = 15
        meta.update({"seq": time.monotonic_ns(), "checked": time.monotonic(), "from": url,
                     "etag": reply.get("etag", ""), "asked": asked})
        return None
