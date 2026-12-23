"""XMPlaylist as the SiriusXM track info source."""

import time

import fakes
import pytest
from test_config import base, build

from yulelog import config as c
from yulelog.engine import xmplaylist as x
from yulelog.engine.nowplaying import NowPlaying

STATIONS = {"count": 2, "results": [
    {"id": "194adbca-34d6", "name": "SiriusXM Hits 1", "number": "2", "deeplink": "siriusxmhits1"},
    {"id": "9521aaaa-0000", "name": "Holly", "number": "70", "deeplink": "holly"}]}


def play(channel, secs_ago, title, artists=("A",), **extra):
    at = time.strftime("%Y-%m-%dT%H:%M:%S.123Z", time.gmtime(time.time() - secs_ago))
    return {"id": title, "channelId": channel, "timestamp": at,
            "track": {"id": "t", "title": title, "artists": list(artists)},
            "spotify": {"albumImageLarge": "https://i.example/l.jpg"}, **extra}


def wait_for(check, secs=6):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def follow(monkeypatch, station, feed, **kw):
    monkeypatch.setattr(x, "POLL_SECS", 0.2)
    monkeypatch.setattr(x, "MIN_POLL_SECS", 0.2)
    _srv, url = fakes.static({"/station": STATIONS, "/station/holly": {"results": station},
                              "/feed": {"results": feed}})
    np = NowPlaying()
    return np, x.XMPlaylistFeed(base_url=url, channel_name="SXM | Holly", nowplaying=np, **kw).start()


def title(np):
    track = np.snapshot()[0]
    return track.title if track else None


def test_newest_play_picks_the_right_station_and_song():
    st = x.stations_from_payload(STATIONS)[1]
    rows = {"results": [play("siriusxmhits1", 1, "Other"), play("holly", 200, "Old"),
                        play("Holly", 10, "New", ("Bing", "Rosemary")), {"channelId": "holly"}]}
    _started, track = x.newest_play(rows, st)
    assert (track.title, track.artist, track.art_url) == ("New", "Bing, Rosemary", "https://i.example/l.jpg")
    assert track.source_label == "SiriusXM Holly · Ch 70"


def test_error_page_is_not_an_empty_feed():
    with pytest.raises(Exception, match="xmplaylist"):
        x.newest_play({"message": "slow down"}, {"id": "holly"})


def test_shows_current_song_then_follows_the_feed(monkeypatch):
    np, feed = follow(monkeypatch, [play("holly", 90, "First")], [play("holly", 5, "Second")],
                      latency=lambda: 7.0)
    try:
        assert wait_for(lambda: title(np) == "First", 1.5)
        time.sleep(0.5)
        assert title(np) == "First"                     # Second's audio is still buffered
        assert wait_for(lambda: title(np) == "Second")  # 7 s of buffer minus the 5 s already gone
    finally:
        feed.stop()


def test_check_counts_stations_in_the_feed():
    _srv, url = fakes.static({"/station": STATIONS, "/feed": {"results": [play("holly", 5, "A"), play("zzz", 5, "B")]}})
    stations, playing = x.XMPlaylistFeed(base_url=url).check()
    assert (len(stations), playing) == (2, 1)


def test_station_name_when_nothing_has_played_for_a_while(monkeypatch):
    np, feed = follow(monkeypatch, [play("holly", 3600, "Ages ago")], [])
    try:
        assert wait_for(lambda: title(np) == "Holly")
    finally:
        feed.stop()


@pytest.mark.parametrize("headers, wait", [
    ({}, 120), ({"cache-control": "no-store"}, 120), ({"cache-control": "public, max-age=0"}, 120),
    ({"cache-control": "public, max-age=0, s-maxage=120", "age": "50"}, 71),
    ({"cache-control": "max-age=120", "age": "119"}, 30)])
def test_polls_when_the_cached_feed_expires(headers, wait):
    assert x.poll_wait(headers) == wait


def test_rate_limit_reply_sets_the_wait():
    err = x.httputil.HTTPError("HTTP 429")
    assert x.retry_wait(err) == 180
    err.headers = {"retry-after": "900"}
    assert x.retry_wait(err) == 900


def test_setting_picks_the_source():
    s = base(ch1_audio="channel", ch1_audio_channel="7", ch1_sxm_delay="4")
    assert build(s)["metadata"]["kind"] == "stellar"
    meta = build({**s, "sxm_source": "xmplaylist"})["metadata"]
    assert (meta["kind"], meta["channel_name"], meta["delay"]) == ("xmplaylist", "SXM | Holly", 4)


def test_ignored_audio_channel_is_reported():
    assert c.unused_audio_channel(c.channel({"ch1_audio_channel": "7"}, 1))
    assert not c.unused_audio_channel(c.channel({"ch1_audio_channel": "7", "ch1_audio": "channel"}, 1))
    assert not c.unused_audio_channel(c.channel({}, 1))
