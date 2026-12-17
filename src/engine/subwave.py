"""SUB/WAVE (https://github.com/perminder-klair/subwave): a self-hosted AI radio
station. YuleLog plays its Icecast stream like any live source and polls the
controller's public now-playing endpoint for the overlay.

Behind SUB/WAVE's bundled proxy everything shares one origin: the stream at
``/stream.mp3`` (``.aac`` / ``.opus`` / ``.flac`` when enabled) and the API
under ``/api``. Bring-your-own-proxy installs expose the controller (``:7701``)
and Icecast (``:7702``) separately, so both URLs can be overridden.
"""

import logging
import threading
import time
import urllib.parse

from . import httputil
from .nowplaying import Track

log = logging.getLogger("yulelog.subwave")

def _absolute(api, path):
    if not path:
        return None
    if path.startswith(("http://", "https://")):
        return path
    # avatar paths come as "/api/persona-avatar/…": resolve against the API's origin
    parts = urllib.parse.urlsplit(api)
    if path.startswith("/api/") and parts.path.rstrip("/").endswith("/api"):
        return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')[:-4]}{path}"
    return urllib.parse.urljoin(api + "/", path.lstrip("/"))


def track_from_payload(payload, api, label="SUB/WAVE"):
    """Turn a /now-playing response into a Track, or None if it has nothing."""
    if not isinstance(payload, dict):
        return None
    np_ = payload.get("nowPlaying") or {}
    dj = payload.get("dj") or {}
    station = dj.get("station")
    if isinstance(station, dict):
        station = station.get("name") or ""
    station = str(station or "").strip()
    source = label if not station or station.casefold() == label.casefold() else f"{label} · {station}"
    title = str(np_.get("title") or "").strip()
    if title:
        song_id = np_.get("subsonic_id")
        year = np_.get("year")
        duration = np_.get("duration")
        return Track(
            title=title,
            artist=str(np_.get("artist") or ""),
            album=str(np_.get("album") or ""),
            year=str(year) if year else "",
            duration=float(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
            art_url=f"{api}/cover/{urllib.parse.quote(str(song_id), safe='')}" if song_id else None,
            source_label=source,
            extra={"subwave_id": song_id},
        )
    # no song: a jingle or the DJ talking
    name = str(dj.get("name") or "").strip()
    if not name:
        return None
    show = payload.get("activeShow") or {}
    return Track(title=name, artist=str(show.get("name") or dj.get("tagline") or "On air"),
                 art_url=_absolute(api, dj.get("avatar")), source_label=source, extra={"dj": True})


class SubwaveFeed:
    """Polls now-playing and publishes changes to NowPlaying, delayed by how far
    the audio YuleLog plays sits behind the station's live edge."""

    def __init__(self, api, *, nowplaying, clock=None, latency=None, delay_secs=0.0,
                 label="SUB/WAVE", interval=3.0):
        self.api = api.rstrip("/")
        self.nowplaying = nowplaying
        self.clock = clock
        self.latency = latency
        self.delay = max(0.0, float(delay_secs or 0))
        self.label = label or "SUB/WAVE"
        self.interval = interval
        self._stop = threading.Event()
        self._pending = []          # [(apply_at_monotonic, Track)]
        self._last_key = None

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="subwave").start()
        return self

    def stop(self):
        self._stop.set()

    def fetch(self):
        return httputil.get_json(f"{self.api}/now-playing", timeout=10, max_bytes=4 * 1024 * 1024)

    def _hold_back(self):
        extra = 0.0
        if self.latency is not None:
            try:
                extra = max(0.0, float(self.latency()))
            except Exception:
                extra = 0.0
        return self.delay + extra

    def _run(self):
        failures = 0
        next_poll = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_poll:
                try:
                    track = track_from_payload(self.fetch(), self.api, self.label)
                    failures = 0
                    if track is not None and track.key != self._last_key:
                        self._last_key = track.key
                        # the first one is already playing when we tune in
                        at = now if not self._pending and self.nowplaying.snapshot()[0] is None \
                            else now + self._hold_back()
                        self._pending.append((at, track))
                except Exception as exc:
                    failures += 1
                    if failures in (1, 10):
                        log.warning("SUB/WAVE now-playing failed: %s", exc)
                next_poll = now + (self.interval if failures < 3 else 30)
            self._publish_due()
            self._stop.wait(0.25)

    def _publish_due(self):
        now = time.monotonic()
        while self._pending and self._pending[0][0] <= now:
            _, track = self._pending.pop(0)
            when = self.clock.now() if self.clock is not None else 0.0
            self.nowplaying.set(track, when)
