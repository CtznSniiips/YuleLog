"""SiriusXM now-playing metadata from xmplaylist.com (optional source).

Free, no key (https://xmplaylist.com/docs). Endpoints used:

* ``/api/station``: every station (name, number, deeplink); once per start.
* ``/api/station/{deeplink}``: a station's recent plays; once per start, to
  show what is already playing.
* ``/api/feed``: recent plays across all stations. The docs ask integrations
  to poll this instead of single stations. It is cached for two minutes, so
  changes can show up a couple of minutes late.

A play looks like ``{"channelId": deeplink, "timestamp": ISO UTC, "track":
{"title", "artists": [..]}, "spotify": {"albumImageLarge", ...}}``.
"""

import calendar
import logging
import re
import time
import urllib.parse

from . import httputil
from .nowplaying import Track
from .stellar import StellarFeed, match_station

log = logging.getLogger("yulelog.xmplaylist")

BASE_URL = "https://xmplaylist.com/api"
POLL_SECS = 120         # the feed's documented cache time, when the reply doesn't say
MIN_POLL_SECS = 30
RETRY_SECS = 180
STALE_SECS = 20 * 60    # no new song for this long: it's a talk break, not that song


def parse_time(text):
    """Epoch seconds for "2026-12-22T16:12:20.123Z", or None."""
    try:
        return float(calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def poll_wait(headers):
    """Seconds until the cached copy we were given expires."""
    ages = [int(n) for n in re.findall(r"(?:s-maxage|max-age)\s*=\s*(\d+)", headers.get("cache-control", ""))]
    if not ages or not max(ages):
        return POLL_SECS
    age = headers.get("age", "")
    left = max(ages) - (int(age) if age.isdigit() else 0)
    return max(MIN_POLL_SECS, min(600, left + 1))


def retry_wait(exc):
    after = (getattr(exc, "headers", None) or {}).get("retry-after", "")
    return max(RETRY_SECS, min(3600, int(after))) if after.isdigit() else RETRY_SECS


def _results(payload):
    rows = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise httputil.HTTPError("unexpected answer from xmplaylist.com")
    return [r for r in rows if isinstance(r, dict)]


def stations_from_payload(payload):
    """The station list in the shape stellar.match_station() expects."""
    return [{"id": str(r["deeplink"]), "guid": str(r.get("id") or ""), "name": r.get("name") or "",
             "channel_number": r.get("number")} for r in _results(payload) if r.get("deeplink")]


def newest_play(payload, station, *, any_station=False):
    """(started_epoch, Track) of the station's latest song in ``payload``, or None."""
    wanted = {str(station.get(k) or "").casefold() for k in ("id", "guid")} - {""}
    best = None
    for row in _results(payload):
        if not any_station and str(row.get("channelId") or "").casefold() not in wanted:
            continue
        info = row.get("track")
        started = parse_time(row.get("timestamp"))
        if not isinstance(info, dict) or not info.get("title") or started is None:
            continue
        if best is None or started > best[0]:
            best = (started, _track(station, info, row.get("spotify")))
    return best


def _label(station):
    number = station.get("channel_number")
    return f"SiriusXM {station.get('name')}" + (f" · Ch {number}" if number else "")


def _track(station, info, spotify):
    artists = info.get("artists") or []
    if isinstance(artists, str):
        artists = [artists]
    spotify = spotify if isinstance(spotify, dict) else {}
    art = next((spotify[k] for k in ("albumImageLarge", "albumImageMedium", "albumImageSmall")
                if str(spotify.get(k) or "").startswith(("http://", "https://"))), None)
    return Track(title=str(info["title"]), artist=", ".join(str(a) for a in artists if a), art_url=art,
                 source_label=_label(station), extra={"station": station.get("name")})


class XMPlaylistFeed(StellarFeed):
    """Follows one station and publishes its songs to NowPlaying."""

    def __init__(self, *, base_url="", **kw):
        super().__init__(label="xmplaylist", **kw)
        self.base = (base_url or BASE_URL).rstrip("/")
        self._started = None        # when the last song published began, per xmplaylist
        self._idle = False

    def _get(self, path, response_headers=None):
        return httputil.get_json(f"{self.base}/{path}", timeout=15, headers={"Accept": "application/json"},
                                 response_headers=response_headers)

    def stations(self):
        return stations_from_payload(self._get("station"))

    def check(self):
        """(stations, how many of them have a song in the feed), for Test Connections."""
        stations = self.stations()
        payload = self._get("feed")
        return stations, sum(newest_play(payload, st) is not None for st in stations)

    def _run(self):
        warned = False
        while not self._stop.is_set():
            wait = POLL_SECS
            try:
                if self.station is None:
                    self.station = match_station(self.stations(), self.channel_name, self.override)
                    if self.station is None:
                        if not warned:
                            log.warning("No XMPlaylist station matches channel %r%s", self.channel_name,
                                        f" (override {self.override!r})" if self.override else "")
                            warned = True
                        wait = 3600
                    else:
                        log.info("Channel %r matched XMPlaylist station %r (ch %s)", self.channel_name,
                                 self.station["name"], self.station.get("channel_number"))
                        path = "station/" + urllib.parse.quote(self.station["id"], safe="")
                        self._take(newest_play(self._get(path), self.station, any_station=True), first=True)
                        wait = MIN_POLL_SECS
                else:
                    headers = {}
                    payload = self._get("feed", headers)
                    wait = poll_wait(headers)
                    self._take(newest_play(payload, self.station))
            except Exception as exc:
                log.warning("XMPlaylist request failed: %s", exc)
                wait = retry_wait(exc)
            self._check_idle()
            deadline = time.monotonic() + wait
            while not self._stop.is_set() and time.monotonic() < deadline:
                self._publish_due()
                self._stop.wait(0.5)

    def _take(self, play, first=False):
        if play is None or (self._started is not None and play[0] <= self._started):
            return
        started, track = play
        age = time.time() - started
        self._started = started
        if age > STALE_SECS:
            return      # _check_idle shows the station name instead
        self._idle = False
        # the start time is known, so wait only for what is left of the buffered audio
        hold = 0.0 if first else max(0.0, self.delay + self._latency() - max(0.0, age))
        self._pending.append((time.monotonic() + hold, track))

    def _check_idle(self):
        if self.station is None or self._idle:
            return
        if self._started is None or time.time() - self._started > STALE_SECS:
            self._idle = True
            self._pending.append((time.monotonic(), Track(title=self.station["name"], artist="",
                                                          source_label=_label(self.station),
                                                          extra={"station": self.station["name"]})))
