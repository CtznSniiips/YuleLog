"""Now-playing state shared between audio sources and the overlay."""

import threading
from dataclasses import dataclass, field


@dataclass
class Track:
    title: str = ""
    artist: str = ""
    album: str = ""
    year: str = ""
    duration: float | None = None      # seconds, when the source knows it
    art_url: str | None = None
    art_headers: dict = field(default_factory=dict)
    source_label: str = ""             # e.g. "Navidrome", "Music Assistant", "SiriusXM Holly"
    stream_url: str | None = None      # only used by sources that decode the track themselves
    extra: dict = field(default_factory=dict)

    @property
    def key(self):
        return (self.title, self.artist, self.album, self.art_url)

    def is_empty(self):
        return not (self.title or self.artist)


class NowPlaying:
    """Thread-safe holder of the track currently heard and when it started.

    ``started_at`` and ``elapsed`` are in media seconds (the clock the overlay
    and the audio share), not wall time.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._track = None
        self._started_at = 0.0
        self._version = 0
        self._offset = 0.0   # elapsed position reported by a source that knows it

    def set(self, track, started_at, offset=0.0):
        with self._lock:
            if track is not None and self._track is not None and track.key == self._track.key:
                # same song re-announced (e.g. a metadata poll): keep its start time
                if offset:
                    self._offset, self._started_at = offset, started_at
                return False
            self._track = track
            self._started_at = started_at
            self._offset = offset
            self._version += 1
            return True

    def revise(self, track):
        """Fill in details of the song already showing (album, art) without
        announcing it again. Returns False when ``track`` is another song."""
        with self._lock:
            if self._track is None or (track.title, track.artist) != (self._track.title, self._track.artist):
                return False
            if track.key != self._track.key:
                self._track = track
                self._version += 1      # redraw; the start time stays, so it doesn't show again
            return True

    def clear(self, at):
        return self.set(None, at)

    def snapshot(self):
        with self._lock:
            return self._track, self._started_at, self._offset, self._version
