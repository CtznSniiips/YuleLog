"""The "Show track changes sooner" setting: how long a track change is held back."""

import calendar
import time

import pytest
from test_config import base, build

from yulelog.engine.stellar import StellarFeed, feed_lag

NOW = calendar.timegm((2026, 12, 22, 15, 44, 10))
FEED = {"updated_utc": "2026-12-22T15:44:00Z", "poll_interval_seconds": 30}


@pytest.mark.parametrize("payload, lag", [
    (FEED, 25.0),                                                   # 10 s old + half of 30
    ({**FEED, "updated_utc": "2026-12-22T15:45:00Z"}, 22.5),        # clock wrong: 7.5 + 15
    ({**FEED, "updated_utc": "2026-12-20T00:00:00Z"}, 22.5),        # stale
    ({**FEED, "updated_utc": "soon"}, 22.5),
    ({}, 22.5),
    ([], 22.5),
])
def test_feed_lag(payload, lag):
    assert feed_lag(payload, 15, now=NOW) == lag


@pytest.mark.parametrize("sooner, buffered, delay, hold", [
    (False, 12, 0, 12),     # unchanged by default
    (False, 12, 5, 17),
    (True, 12, 0, 0),       # the feed is already later than the buffer
    (True, 40, 0, 15),
    (True, 12, 5, 5),       # a delay the user set still applies in full
])
def test_hold(monkeypatch, sooner, buffered, delay, hold):
    monkeypatch.setattr(time, "time", lambda: NOW)
    feed = StellarFeed(delay_secs=delay, latency=lambda: buffered, sooner=sooner)
    assert feed._hold(FEED, 15) == hold


def test_setting_reaches_the_worker():
    s = base(ch1_audio="channel", ch1_audio_channel="7")
    assert build(s)["metadata"]["sooner"] is False
    assert build({**s, "stl_sooner": True})["metadata"]["sooner"] is True
