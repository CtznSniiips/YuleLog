from engine import stellar

STATIONS = stellar.stations_from_payload({"stations": {
    "9585": {"id": "9585", "name": "Top of the Country Radio", "channel_number": 155, "artist": "A", "title": "T",
             "cut_type": "Song", "artwork_url": "https://x/a.jpg"},
    "holly": {"name": "Holly", "channel_number": 70, "artist": "Mariah Carey",
              "title": "All I Want for Christmas Is You", "album": "Merry Christmas", "cut_type": "Song"},
    "8206": {"name": "80s on 8", "channel_number": 8, "artist": "a-ha", "title": "Take On Me", "cut_type": "Song"},
    "hits1": {"name": "SiriusXM Hits 1", "channel_number": 2, "artist": "x", "title": "y", "cut_type": "Spot"},
    "cnbc": {"name": "CNBC", "channel_number": 112, "artist": "Squawk", "title": ".DJI", "cut_type": "Exp"},
}})


def name(channel, override=""):
    st = stellar.match_station(STATIONS, channel, override)
    return st and st["name"]


def test_matches_common_iptv_names():
    assert name("SXM | Holly") == "Holly"
    assert name("US: SiriusXM Holly (HD)") == "Holly"
    assert name("Sirius XM - 80s on 8") == "80s on 8"
    assert name("SiriusXM Hits 1") == "SiriusXM Hits 1"
    assert name("Hits 1") == "SiriusXM Hits 1"
    assert name("002 - Hits 1") == "SiriusXM Hits 1"
    assert name("XM Top of the Country Radio") == "Top of the Country Radio"


def test_number_hint_and_no_false_positive():
    assert name("Satellite radio ch 70") == "Holly"
    assert name("Christmas Yule Log 4K") is None
    assert name("90s on 9") is None


def test_override_by_id_number_or_name():
    assert name("whatever", "cnbc") == "CNBC"
    assert name("whatever", "155") == "Top of the Country Radio"
    assert name("whatever", "SiriusXM Holly") == "Holly"


def test_tracks_hide_ads_and_label_station():
    holly = stellar.station_track(stellar.match_station(STATIONS, "Holly"))
    assert holly.title.startswith("All I Want") and holly.source_label == "SiriusXM Holly · Ch 70"
    ad = stellar.station_track(stellar.match_station(STATIONS, "Hits 1"))
    assert ad.title == "SiriusXM Hits 1" and ad.artist == ""
