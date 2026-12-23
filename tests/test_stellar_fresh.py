"""StellarTunerLog's fresh feed: start times, late details and the backup feed."""

import calendar
import gzip
import json
import time
from http.server import BaseHTTPRequestHandler

import fakes
import pytest

from yulelog.engine import httputil, stellar
from yulelog.engine.nowplaying import NowPlaying

NOW = calendar.timegm((2026, 12, 23, 17, 28, 20))
HOLLY = {"id": "9521", "name": "Jolly Christmas", "channel_number": 608, "title": "Rudolph ", "artist": "Gene Autry",
         "album": "", "cut_type": "Song", "artwork_url": "", "started_utc": "2026-12-23T17:28:10.500Z"}


def payload(updated="2026-12-23T17:28:15Z", **station):
    return {"updated_utc": updated, "poll_interval_seconds": 30, "stations": {"9521": {**HOLLY, **station}}}


@pytest.mark.parametrize("station, updated, age", [
    ({}, "2026-12-23T17:28:15Z", 9.5),
    ({"started_utc": "2026-12-23T17:28:10Z"}, "2026-12-23T17:28:15Z", 10),
    ({"started_utc": None}, "2026-12-23T17:28:15Z", None),
    ({"started_utc": "soon"}, "2026-12-23T17:28:15Z", None),
    ({}, "2026-12-23T18:28:15Z", None),         # our clock is an hour off: don't trust it
])
def test_song_age(station, updated, age):
    assert stellar.song_age(payload(updated), {**HOLLY, **station}, now=NOW) == age


@pytest.mark.parametrize("buffered, delay, sooner, hold", [
    (12, 0, False, 2.5), (12, 5, True, 7.5), (6, 0, False, 0)])
def test_waits_only_for_what_is_left(monkeypatch, buffered, delay, sooner, hold):
    monkeypatch.setattr(time, "time", lambda: NOW)
    feed = stellar.StellarFeed(delay_secs=delay, latency=lambda: buffered, sooner=sooner)
    assert feed._hold(payload(), 10, HOLLY) == hold


def test_late_album_and_art_do_not_announce_the_song_again():
    np = NowPlaying()
    clock = type("C", (), {"t": 5.0, "now": lambda self: self.t})()
    feed = stellar.StellarFeed(nowplaying=np, clock=clock)

    def poll(**station):
        feed._take(payload(), {**HOLLY, **station}, 10, first=True)
        feed._publish_due()
        clock.t += 10
        return np.snapshot()

    track, started, _o, v1 = poll()
    assert (track.title, track.album, started) == ("Rudolph", "", 5.0)
    track, started, _o, v2 = poll(album="Christmas Classics", artwork_url="https://x/art.jpg")
    assert (track.album, track.art_url, started) == ("Christmas Classics", "https://x/art.jpg", 5.0)
    assert v2 > v1                                      # redrawn, but still the same start
    track, started, _o, v3 = poll(artwork_url="https://x/other.jpg")
    assert (track.album, track.art_url, v3) == ("Christmas Classics", "https://x/art.jpg", v2)     # settled
    track, started, _o, _v = poll(title="Jingle Bells")
    assert (track.title, track.art_url, started) == ("Jingle Bells", None, 35.0)


def test_details_wait_behind_a_title_that_is_still_held():
    np = NowPlaying()
    feed = stellar.StellarFeed(nowplaying=np, latency=lambda: 30)
    feed._take(payload(), {**HOLLY, "title": "Old"}, 10, first=True)
    feed._publish_due()
    feed._take({}, HOLLY, 10)
    feed._take({}, {**HOLLY, "album": "Album"}, 10)
    feed._publish_due()
    assert np.snapshot()[0].title == "Old"


def test_backup_feed(monkeypatch):
    routes = {"/plain.json": payload()}
    _srv, url = fakes.static(routes)
    monkeypatch.setattr(stellar, "FREE_FEED", f"{url}/fresh.json")
    monkeypatch.setattr(stellar, "BACKUP_FEED", f"{url}/plain.json")
    feed = stellar.StellarFeed()
    assert feed.fetch()[1][0]["name"] == "Jolly Christmas" and feed._backup
    routes["/fresh.json"] = payload(title="Fresh")
    assert feed.fetch()[1][0]["title"] == "Fresh" and not feed._backup
    with pytest.raises(httputil.HTTPError):                     # a custom URL has no backup
        stellar.StellarFeed(feed_url=f"{url}/mine.json").fetch()


class _Gzip(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        assert "gzip" in self.headers.get("Accept-Encoding", "")
        self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(gzip.compress(json.dumps(payload()).encode()))


def test_compressed_feed():
    _srv, url = fakes.serve(_Gzip)
    assert stellar.StellarFeed(feed_url=url).fetch()[1][0]["id"] == "9521"
