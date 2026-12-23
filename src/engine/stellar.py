"""SiriusXM now-playing metadata from StellarTunerLog.

Two feeds are supported:

* the free bulk feed published for the Dispatcharr community, rewritten every
  5-6 seconds (``https://stellartunerlog.com/nowplaying-fresh.json``; the
  30-second ``nowplaying.json`` is the backup), and
* the keyed API (``https://api.stellartunerlog.com/v1/nowplaying`` with an
  ``X-API-Key`` header) for people with a subscription.

Both return ``{"stations": {id: {name, channel_number, artist, title, album,
cut_type, artwork_url, ...}}}``. A Dispatcharr channel is matched to a
station by name (or by an explicit override: station id, name or number).

Notes from StellarTunerLog's admin about the free feed: ``started_utc`` is
SiriusXM's own start time for the cut and is often missing. A new entry can be
provisional for up to a minute, with album or artwork blank until SiriusXM's
data catches up; some of those turn out to be promos and disappear again.
"""

import calendar
import difflib
import logging
import re
import threading
import time
import unicodedata
from dataclasses import replace

from . import httputil
from .nowplaying import Track

log = logging.getLogger("yulelog.stellar")

FREE_FEED = "https://stellartunerlog.com/nowplaying-fresh.json"
BACKUP_FEED = "https://stellartunerlog.com/nowplaying.json"
FRESH_POLL_SECS = 10
API_FEED = "https://api.stellartunerlog.com/v1/nowplaying"

# cut types that are not a song or a show segment worth naming on screen
_HIDE_CUTS = {"spot", "promo", "link", "id", "sweeper", "liner"}
_PREFIX_TOKENS = ("siriusxm", "sirius xm", "sirius", "sxm", "xm radio", "xm")


def normalize(name):
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    text = text.casefold().replace("&", " and ").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "", text)


def _strip_prefixes(text):
    t = text.strip()
    changed = True
    while changed:
        changed = False
        low = t.casefold()
        for token in _PREFIX_TOKENS:
            if low.startswith(token) and (len(t) == len(token) or not t[len(token)].isalnum()):
                t = t[len(token):].lstrip(" -:|.•·")
                changed = True
                break
    return t


def name_candidates(channel_name):
    """Plausible station names hidden in a Dispatcharr channel name.

    "US| SXM: Holly (HD)" -> "us sxm holly hd", "holly hd", "holly", ...
    """
    raw = str(channel_name or "")
    variants = {raw}
    no_brackets = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", raw)
    variants.add(no_brackets)
    for v in list(variants):
        for part in re.split(r"\s*[|:•·]\s*|\s+-\s+", v):
            variants.add(part)
    for v in list(variants):
        variants.add(re.sub(r"^\s*\d{1,4}\s*[-.)]?\s+", "", v))        # "002 - Hits 1"
        variants.add(re.sub(r"\b(hd|fhd|uhd|sd|4k|backup|alt)\b", " ", v, flags=re.I))
    out = []
    for v in variants:
        for cand in (v, _strip_prefixes(v)):
            n = normalize(cand)
            if n and n not in out:
                out.append(n)
    out.sort(key=len, reverse=True)
    return out


def channel_number_hint(channel_name):
    m = re.search(r"(?:\bch(?:annel)?\.?\s*|#|\(\s*)(\d{1,3})\b", str(channel_name or ""), re.I)
    return int(m.group(1)) if m else None


def stations_from_payload(payload):
    stations = payload.get("stations") if isinstance(payload, dict) else payload
    if isinstance(stations, dict):
        rows = []
        for key, value in stations.items():
            if isinstance(value, dict):
                rows.append({"id": str(value.get("id") or key), **value})
        return rows
    if isinstance(stations, list):
        return [s for s in stations if isinstance(s, dict)]
    return []


def match_station(stations, channel_name, override=""):
    """Return the station dict for a channel, or None."""
    if not stations:
        return None
    by_id = {str(s.get("id", "")).casefold(): s for s in stations}
    by_name = {}
    by_number = {}
    for s in stations:
        by_name.setdefault(normalize(s.get("name")), s)
        by_name.setdefault(normalize(_strip_prefixes(str(s.get("name") or ""))), s)
        try:
            by_number.setdefault(int(s.get("channel_number")), s)
        except (TypeError, ValueError):
            pass
    override = str(override or "").strip()
    if override:
        if override.casefold() in by_id:
            return by_id[override.casefold()]
        if override.isdigit() and int(override) in by_number:
            return by_number[int(override)]
        return by_name.get(normalize(_strip_prefixes(override))) or by_name.get(normalize(override))
    cands = name_candidates(channel_name)
    for cand in cands:
        if cand in by_name:
            return by_name[cand]
    number = channel_number_hint(channel_name)
    if number is not None and number in by_number:
        return by_number[number]
    # last resort: close fuzzy match on the longest candidate only
    if cands:
        best = difflib.get_close_matches(cands[0], list(by_name), n=1, cutoff=0.9)
        if best:
            return by_name[best[0]]
    return None


def station_track(station):
    cut = str(station.get("cut_type") or "").casefold()
    name = station.get("name") or ""
    number = station.get("channel_number")
    label = f"SiriusXM {name}" + (f" · Ch {number}" if number else "")
    if cut in _HIDE_CUTS:
        return Track(title=name, artist="", source_label=label,
                     art_url=None, extra={"station": name, "cut_type": cut})
    return Track(
        title=str(station.get("title") or "").strip(),
        artist=str(station.get("artist") or "").strip(),
        album=str(station.get("album") or "").strip(),
        art_url=station.get("artwork_url") or None,
        source_label=label,
        extra={"station": name, "cut_type": cut},
    )


def parse_utc(text):
    """Epoch seconds for "2026-12-23T17:28:07.058Z", or None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?", str(text or ""))
    try:
        return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)
    except (AttributeError, ValueError):
        return None


def song_age(payload, station, now=None):
    """Seconds since the station's current cut started, or None when the feed
    doesn't say or our clock and the feed's clearly disagree."""
    now = time.time() if now is None else now
    started = parse_utc(station.get("started_utc"))
    updated = parse_utc(payload.get("updated_utc")) if isinstance(payload, dict) else None
    if started is None or updated is None or not -5 <= now - updated <= 300:
        return None
    return max(-60.0, now - started)


def merge_details(old, new):
    """``new``, keeping album and art that ``old`` (same song) already had."""
    if (old.title, old.artist) != (new.title, new.artist):
        return new
    keep_art = old.art_url and "/logos/" not in old.art_url     # a station logo is only a stand-in
    return replace(new, album=new.album or old.album, art_url=old.art_url if keep_art else new.art_url or old.art_url)


def feed_lag(payload, interval, now=None):
    """Roughly how many seconds ago a change first seen in ``payload`` happened.

    Used for entries without a start time. The feed says when it was last
    refreshed; a new song started somewhere in the refresh period before that, so assume the
    middle. Without a believable timestamp, use the average polling wait."""
    try:
        period = max(0.0, min(120.0, float(payload.get("poll_interval_seconds") or 30)))
    except (AttributeError, TypeError, ValueError):
        period = 30.0
    age = interval / 2.0
    try:
        stamp = time.strptime(str(payload.get("updated_utc"))[:19], "%Y-%m-%dT%H:%M:%S")
        seen = (time.time() if now is None else now) - calendar.timegm(stamp)
        if 0 <= seen <= 120:        # otherwise a stale feed or a wrong clock
            age = seen
    except (AttributeError, ValueError):
        pass
    return age + period / 2.0


class StellarFeed:
    """Polls the feed and publishes the matched station's track to NowPlaying."""

    def __init__(self, *, api_key="", feed_url="", channel_name="", override="",
                 delay_secs=0.0, nowplaying=None, clock=None, label="stellar", latency=None, sooner=False):
        self.api_key = api_key.strip()
        self.url = feed_url or (API_FEED if self.api_key else FREE_FEED)
        self.channel_name = channel_name
        self.override = override
        self.delay = max(0.0, float(delay_secs or 0))
        self.latency = latency      # callable: extra seconds YuleLog itself holds the audio back
        self.sooner = bool(sooner)  # count the feed's own lateness towards that wait
        self.nowplaying = nowplaying
        self.clock = clock
        self.label = label
        self.station = None
        self._backup = False      # reading the backup feed
        self._latest = None       # newest track taken from the feed
        self._stop = threading.Event()
        self._pending = []        # [(apply_at_monotonic, Track)]
        self._thread = threading.Thread(target=self._run, daemon=True, name="stellar")

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def fetch(self):
        headers = {"X-API-Key": self.api_key} if self.api_key else {}
        headers["Accept-Encoding"] = "gzip"
        urls = [self.url] + ([BACKUP_FEED] if self.url == FREE_FEED else [])
        for url in urls:
            try:
                payload = httputil.get_json(url, headers=headers, timeout=15, max_bytes=32 * 1024 * 1024)
                stations = stations_from_payload(payload)
                if not stations and url != urls[-1]:
                    raise httputil.HTTPError(f"no stations in {url}")
            except Exception as exc:
                if url == urls[-1]:
                    raise
                if not self._backup:
                    log.warning("StellarTunerLog's fresh feed failed (%s); using the 30-second one", exc)
                self._backup = True
            else:
                if url == self.url and self._backup:
                    log.info("StellarTunerLog's fresh feed is back")
                    self._backup = False
                return payload, stations

    def _run(self):
        interval = 30
        warned = False
        while not self._stop.is_set():
            try:
                payload, stations = self.fetch()
                station = match_station(stations, self.channel_name, self.override)
                if station is None:
                    if not warned:
                        log.warning("No StellarTunerLog station matches channel %r%s",
                                    self.channel_name,
                                    f" (override {self.override!r})" if self.override else "")
                        warned = True
                else:
                    if self.station is None or self.station.get("id") != station.get("id"):
                        log.info("Channel %r matched SiriusXM station %r (ch %s)", self.channel_name,
                                 station.get("name"), station.get("channel_number"))
                    self.station = station
                    first = (self.nowplaying is not None and self.nowplaying.snapshot()[0] is None
                             and not self._pending)
                    self._take(payload, station, interval, first)
                try:
                    interval = max(10, min(60, int(payload.get("poll_interval_seconds") or 30) // 2))
                    if self.url == FREE_FEED and not self._backup:
                        interval = FRESH_POLL_SECS
                except Exception:
                    interval = 15
            except Exception as exc:
                log.warning("StellarTunerLog poll failed: %s", exc)
                interval = 60
            deadline = time.monotonic() + interval
            while not self._stop.is_set() and time.monotonic() < deadline:
                self._publish_due()
                self._stop.wait(0.5)

    def _take(self, payload, station, interval, first=False):
        track = station_track(station)
        last = self._latest
        if last is not None and (track.title, track.artist) == (last.title, last.artist):
            track = merge_details(last, track)
            if track.key == last.key:
                return
            hold = 0.0      # more details for a song already queued or showing
        else:
            # the first track after tuning in is what is playing now; later
            # changes wait until the buffered audio catches up with them
            hold = 0.0 if first else self._hold(payload, interval, station)
            age = song_age(payload, station)
            log.info("Now playing: %s%s (%s; showing it %s)", track.title or track.artist,
                     f" - {track.artist}" if track.title and track.artist else "",
                     "no start time" if age is None else f"started {age:.0f}s ago",
                     f"in {hold:.0f}s" if hold >= 0.5 else "now")
        self._latest = track
        self._pending.append((time.monotonic() + hold, track))

    def _hold(self, payload, interval, station=None):
        """Seconds to keep a track change back so it lands with its music."""
        wait = self._latency()
        age = song_age(payload, station or {})
        if age is not None:         # we know when it started: wait only for what is left
            return max(0.0, self.delay + wait - age)
        if self.sooner:
            wait = max(0.0, wait - feed_lag(payload, interval))
        return self.delay + wait

    def _latency(self):
        if self.latency is None:
            return 0.0
        try:
            return max(0.0, float(self.latency()))
        except Exception:
            return 0.0

    def _publish_due(self):
        now = time.monotonic()
        while self._pending and self._pending[0][0] <= now:
            _, track = self._pending.pop(0)
            if self.nowplaying is not None:
                if not self.nowplaying.revise(track):
                    self.nowplaying.set(track, self.clock.now() if self.clock else 0.0)
