"""Subsonic / OpenSubsonic client (Navidrome, Gonic, Airsonic, Ampache, ...).

Used by the plugin to list playlists and genres for the settings page, and by
the stream worker to pick tracks that match a channel's filters.
"""

import hashlib
import logging
import random
import secrets
import threading
import time
import urllib.parse

from . import httputil
from .nowplaying import Track

log = logging.getLogger("yulelog.subsonic")

API_VERSION = "1.16.1"
CLIENT = "YuleLog"


class SubsonicError(Exception):
    pass


class SubsonicClient:
    def __init__(self, url, username, password, *, legacy_auth=False, timeout=15):
        if not url:
            raise SubsonicError("Subsonic server URL is not set")
        self.base = url.rstrip("/")
        if self.base.endswith("/rest"):
            self.base = self.base[:-5]
        self.username = username or ""
        self.password = password or ""
        self.legacy_auth = legacy_auth
        self.timeout = timeout

    def _auth(self):
        params = {"u": self.username, "v": API_VERSION, "c": CLIENT, "f": "json"}
        if self.legacy_auth:
            params["p"] = "enc:" + self.password.encode("utf-8").hex()
        else:
            salt = secrets.token_hex(6)
            params["t"] = hashlib.md5((self.password + salt).encode("utf-8")).hexdigest()
            params["s"] = salt
        return params

    def url(self, endpoint, **params):
        query = {**self._auth(), **{k: v for k, v in params.items() if v is not None}}
        return f"{self.base}/rest/{endpoint}?{urllib.parse.urlencode(query, doseq=True)}"

    def call(self, endpoint, **params):
        data = httputil.get_json(self.url(endpoint, **params), timeout=self.timeout)
        resp = (data or {}).get("subsonic-response") or {}
        if resp.get("status") != "ok":
            err = resp.get("error") or {}
            raise SubsonicError(err.get("message") or f"{endpoint} failed")
        return resp

    # ---------------------------------------------------------------- catalog
    def ping(self):
        resp = self.call("ping")
        return resp.get("type") or resp.get("serverVersion") or "subsonic"

    def playlists(self):
        resp = self.call("getPlaylists")
        items = (resp.get("playlists") or {}).get("playlist") or []
        return [{"id": str(p["id"]), "name": p.get("name") or str(p["id"]),
                 "count": p.get("songCount")} for p in items]

    def genres(self):
        resp = self.call("getGenres")
        items = (resp.get("genres") or {}).get("genre") or []
        out = []
        for g in items:
            name = g.get("value") or g.get("name")
            if name:
                out.append({"id": name, "name": name, "count": g.get("songCount")})
        out.sort(key=lambda g: g["name"].casefold())
        return out

    def music_folders(self):
        resp = self.call("getMusicFolders")
        items = (resp.get("musicFolders") or {}).get("musicFolder") or []
        return [{"id": str(f["id"]), "name": f.get("name") or str(f["id"])} for f in items]

    # ---------------------------------------------------------------- tracks
    def playlist_songs(self, playlist_id):
        resp = self.call("getPlaylist", id=playlist_id)
        return (resp.get("playlist") or {}).get("entry") or []

    def genre_songs(self, genre, limit=2000):
        out = []
        offset = 0
        while len(out) < limit:
            resp = self.call("getSongsByGenre", genre=genre, count=500, offset=offset)
            batch = (resp.get("songsByGenre") or {}).get("song") or []
            out += batch
            if len(batch) < 500:
                break
            offset += 500
        return out[:limit]

    def starred_songs(self):
        resp = self.call("getStarred2")
        return (resp.get("starred2") or {}).get("song") or []

    def random_songs(self, size=100, genre=None, from_year=None, to_year=None, folder=None):
        resp = self.call("getRandomSongs", size=size, genre=genre, fromYear=from_year,
                         toYear=to_year, musicFolderId=folder)
        return (resp.get("randomSongs") or {}).get("song") or []

    def stream_url(self, song_id, max_bitrate=0):
        return self.url("stream", id=song_id, format="raw" if not max_bitrate else None,
                        maxBitRate=max_bitrate or None, estimateContentLength="true")

    def cover_url(self, cover_id, size=600):
        return self.url("getCoverArt", id=cover_id, size=size) if cover_id else None

    def scrobble(self, song_id, submission=True):
        try:
            self.call("scrobble", id=song_id, submission="true" if submission else "false")
        except Exception as exc:  # scrobbling is best effort
            log.debug("scrobble failed: %s", exc)


def _year(song):
    try:
        return int(song.get("year") or 0)
    except (TypeError, ValueError):
        return 0


def song_matches(song, *, min_rating=0, year_from=0, year_to=0, exclude_genres=()):
    if song.get("isVideo") or song.get("type") in ("video", "podcast"):
        return False
    if min_rating and int(song.get("userRating") or 0) < min_rating:
        return False
    year = _year(song)
    if year_from and (not year or year < year_from):
        return False
    if year_to and (not year or year > year_to):
        return False
    if exclude_genres:
        genres = {str(song.get("genre") or "").casefold()}
        genres |= {str(g.get("name", "")).casefold() for g in song.get("genres") or [] if isinstance(g, dict)}
        if genres & exclude_genres:
            return False
    return True


class SubsonicQueue:
    """Endless, filtered track picker for one YuleLog channel.

    mode: "random" (whole library), "playlists", "genres", "starred".
    """

    def __init__(self, client, *, mode="random", playlists=(), genres=(), min_rating=0,
                 year_from=0, year_to=0, exclude_genres=(), shuffle=True, scrobble=False,
                 label="Subsonic", max_bitrate=0):
        self.client = client
        self.mode = mode
        self.playlists = [p for p in playlists if p]
        self.genres = [g for g in genres if g]
        self.filters = dict(min_rating=int(min_rating or 0), year_from=int(year_from or 0),
                            year_to=int(year_to or 0),
                            exclude_genres={g.casefold() for g in exclude_genres if g})
        self.shuffle = shuffle
        self.scrobble_enabled = scrobble
        self.label = label
        self.max_bitrate = max_bitrate
        self._pool = []
        self._pool_built = 0.0
        self._pool_empty = False
        self._recent = []
        self._lock = threading.Lock()

    # pool modes reuse the whole matching set; random mode keeps asking the server
    def _build_pool(self):
        songs = []
        if self.mode == "playlists":
            for pid in self.playlists:
                try:
                    songs += self.client.playlist_songs(pid)
                except Exception as exc:
                    log.warning("playlist %s unavailable: %s", pid, exc)
        elif self.mode == "genres":
            for genre in self.genres:
                try:
                    songs += self.client.genre_songs(genre)
                except Exception as exc:
                    log.warning("genre %s unavailable: %s", genre, exc)
        elif self.mode == "starred":
            songs = self.client.starred_songs()
        seen = set()
        pool = []
        for s in songs:
            if s.get("id") in seen or not song_matches(s, **self.filters):
                continue
            seen.add(s.get("id"))
            pool.append(s)
        if self.shuffle:
            random.shuffle(pool)
        log.info("%s: %s matching tracks (%s)", self.label, len(pool), self.mode)
        return pool

    def _random_batch(self):
        genre = random.choice(self.genres) if self.genres else None
        for _ in range(6):
            batch = self.client.random_songs(
                size=100, genre=genre,
                from_year=self.filters["year_from"] or None,
                to_year=self.filters["year_to"] or None,
            )
            batch = [s for s in batch if song_matches(s, **self.filters)]
            if batch:
                return batch
        return []

    def next_track(self):
        with self._lock:
            if not self._pool:
                if self.mode == "random":
                    self._pool = self._random_batch()
                else:
                    # rebuild after each full pass; while nothing matches, retry every 30 s
                    if self._pool_empty and time.monotonic() - self._pool_built < 30:
                        return None
                    self._pool = self._build_pool()
                    self._pool_built = time.monotonic()
                    self._pool_empty = not self._pool
                    if self.shuffle and self._recent:
                        # avoid replaying the last few songs right after a reshuffle
                        recent = set(self._recent[-10:])
                        head = [s for s in self._pool if s.get("id") not in recent]
                        self._pool = head + [s for s in self._pool if s.get("id") in recent]
                        if len(self._pool) > 1 and self._pool[0].get("id") == self._recent[-1]:
                            self._pool.append(self._pool.pop(0))
            if not self._pool:
                return None
            song = self._pool.pop(0)
            self._recent = (self._recent + [song.get("id")])[-50:]
        return self._track(song)

    def _track(self, song):
        duration = song.get("duration")
        return Track(
            title=song.get("title") or "",
            artist=song.get("displayArtist") or song.get("artist") or "",
            album=song.get("album") or "",
            year=str(song.get("year") or ""),
            duration=float(duration) if duration else None,
            art_url=self.client.cover_url(song.get("coverArt") or song.get("albumId")),
            source_label=self.label,
            stream_url=self.client.stream_url(song["id"], self.max_bitrate),
            extra={"subsonic_id": song["id"]},
        )

    def track_started(self, track):
        if self.scrobble_enabled and track.extra.get("subsonic_id"):
            threading.Thread(target=self.client.scrobble, args=(track.extra["subsonic_id"], False),
                             daemon=True).start()

    def track_finished(self, track, played):
        if (self.scrobble_enabled and track.extra.get("subsonic_id")
                and played >= min(240, (track.duration or 60) / 2)):
            threading.Thread(target=self.client.scrobble, args=(track.extra["subsonic_id"], True),
                             daemon=True).start()
