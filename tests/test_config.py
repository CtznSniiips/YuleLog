import os
import xml.etree.ElementTree as ET

import pytest

from yulelog import config as c
from yulelog import outputs


def base(**over):
    s = {"channel_count": "2", "subsonic_url": "http://nav:4533", "subsonic_username": "u",
         "subsonic_password": "p", "ma_url": "http://ma:8095", "ma_token": "tok"}
    s.update(over)
    return s


def build(settings, n=1):
    return c.build_worker_config(settings, n, code_dir="/code", data_dir="/data", port=9393, token="tk",
                                 channel_names={"7": "SXM | Holly", "9": "Fireplace 4K"})


def test_defaults_are_a_crackling_hearth():
    cfg = build({})
    assert cfg["video"] == {"kind": "file", "path": "/code/assets/videos/fireplace_stone.mp4", "random_start": True}
    assert cfg["audio"] == {"kind": "crackle"}
    assert cfg["crackle"]["volume"] == 1.0
    assert cfg["overlay"]["mode"] == "off"          # nothing to show for a plain fire
    assert cfg["name"] == "YuleLog"


def test_subsonic_selection():
    s = base(ch1_audio="subsonic", ch1_music_mode="playlists",
             ch1_playlists=["subsonic:p1", "ma:library://playlist/3", "subsonic:p2"],
             ch1_min_rating="4", ch1_crossfade=99, ch1_crackle="medium", ch1_overlay="always")
    cfg = build(s)
    sub = cfg["audio"]["subsonic"]
    assert cfg["audio"]["kind"] == "subsonic"
    assert sub["playlists"] == ["p1", "p2"]
    assert sub["min_rating"] == 4 and sub["crossfade"] == 12
    assert cfg["crackle"]["volume"] == 0.3
    assert cfg["overlay"]["mode"] == "always"


def test_favorites_map_to_starred():
    cfg = build(base(ch1_audio="subsonic", ch1_music_mode="favorites"))
    assert cfg["audio"]["subsonic"]["mode"] == "starred"


def test_music_assistant_selection_and_player_identity():
    s = base(ch2_name="Den Fire", ch2_audio="ma", ch2_music_mode="genres",
             ch2_genres=["ma:library://genre/4", "subsonic:Rock"], ch2_ma_uris="spotify://playlist/x\n")
    cfg = build(s, 2)
    ma = cfg["audio"]["ma"]
    assert ma["uris"] == ["library://genre/4", "spotify://playlist/x"]
    assert ma["slim_host"] == "ma" and ma["slim_port"] == 3483
    assert ma["mac"] == c.mac_for_slot(2)
    assert ma["player_name"] == "YuleLog · Den Fire"


def test_mac_matches_engine():
    from engine.slimproto import mac_for_slot
    assert all(c.mac_for_slot(n) == mac_for_slot(n) for n in range(1, 9))


def test_channel_audio_with_sxm_metadata():
    s = base(ch1_audio="channel", ch1_audio_channel="7", ch1_sxm_delay="12")
    cfg = build(s)
    assert cfg["audio"] == {"kind": "live", "url": "http://127.0.0.1:9393/internal/realsrc/7?worker=tk"}
    assert cfg["metadata"]["channel_name"] == "SXM | Holly"
    assert cfg["metadata"]["delay"] == 12
    assert cfg["overlay"]["mode"] == "track"


def test_channel_video_with_its_own_audio():
    s = base(ch1_video="channel", ch1_video_channel="9", ch1_audio="video", ch1_sxm="off")
    cfg = build(s)
    assert cfg["video"]["kind"] == "live"
    assert cfg["audio"] == {"kind": "video"}
    assert "metadata" not in cfg


def test_same_channel_for_audio_and_video_reads_it_once():
    s = base(ch1_video="channel", ch1_video_channel="7", ch1_audio="channel", ch1_audio_channel="7")
    assert build(s)["audio"] == {"kind": "video"}


@pytest.mark.parametrize("over,msg", [
    ({"ch1_video": "channel"}, "video"),
    ({"ch1_audio": "channel"}, "audio"),
    ({"ch1_video": "image"}, "image"),
    ({"ch1_audio": "subsonic", "subsonic_url": ""}, "Subsonic"),
])
def test_incomplete_channels_explain_themselves(over, msg):
    with pytest.raises(ValueError, match=msg):
        build(base(**over))


def test_custom_video_url_vs_file():
    assert build(base(ch1_video="custom", ch1_video_custom="http://x/fire.mp4"))["video"]["kind"] == "file"
    assert build(base(ch1_video="custom", ch1_video_custom="http://x/live.m3u8"))["video"]["kind"] == "live"
    assert build(base(ch1_video="custom", ch1_video_custom="/media/fire.mkv"))["video"] == \
        {"kind": "file", "path": "/media/fire.mkv", "random_start": True}


def test_video_library(tmp_path):
    lib = tmp_path / "videos"
    for name in ("top.mp4", "odd.hevc", "half.mp4.part", ".hidden.mp4", "Christmas/stone.MKV", "Christmas/cover.jpg",
                 "NAS/a/b/c/ok.mp4", "NAS/a/b/c/d/deep.mp4", "@eaDir/thumb.mp4", ".trash/x.mp4"):
        (lib / name).parent.mkdir(parents=True, exist_ok=True)
        (lib / name).write_bytes(b"x")
    assert c.library_videos(str(tmp_path)) == ["odd.hevc", "top.mp4", "Christmas/stone.MKV", "NAS/a/b/c/ok.mp4"]
    assert c.library_videos(str(tmp_path / "none")) == [] == c.library_videos(None)
    assert build(base(ch1_video="lib:log.webm"))["video"]["path"] == "/data/videos/log.webm"
    assert build(base(ch1_video="lib:Christmas/stone.MKV"))["video"]["path"] == "/data/videos/Christmas/stone.MKV"
    for bad in ("../../etc/passwd", "a/../../x", "/etc/passwd", "", ".."):
        with pytest.raises(ValueError):
            build(base(ch1_video=f"lib:{bad}"))


def test_m3u_and_xmltv():
    s = base(ch1_name='Fire, "Big"', ch1_number=500)
    m3u = c.m3u_content(s, 9393)
    assert m3u.startswith("#EXTM3U")
    assert 'tvg-id="yulelog-1"' in m3u and 'tvg-chno="500"' in m3u
    assert "http://127.0.0.1:9393/stream/2" in m3u
    assert "Fire  'Big'" in m3u
    root = ET.fromstring(outputs.build_xmltv(s, 9393))
    assert [ch.get("id") for ch in root.findall("channel")] == ["yulelog-1", "yulelog-2"]
    assert len(root.findall("programme")) == 2 * 42


def test_guide_names_the_audio_channel():
    s = base(ch1_audio="channel", ch1_audio_channel="7", ch2_audio="channel", ch2_audio_channel="8")
    root = ET.fromstring(outputs.build_xmltv(s, 9393, channel_names={"7": "Rock & <Roll>"}))
    descs = {p.get("channel"): p.findtext("desc") for p in root.findall("programme")}
    assert descs["yulelog-1"] == "A crackling fireplace with audio from Rock & <Roll>."
    assert descs["yulelog-2"] == "A crackling fireplace with audio from another channel."     # since deleted


def test_publish_looks_up_the_names(monkeypatch, tmp_path):
    from test_plugin import fake_django
    fake_django(monkeypatch)
    asked = []
    monkeypatch.setattr(outputs._proxy, "channel_names", lambda ids: asked.append(set(ids)) or {"7": "Holly"})
    outputs.publish({"ch1_audio": "channel", "ch1_audio_channel": "7"}, str(tmp_path), lambda n, args: "t")
    assert "7" in asked[0]
    assert "audio from Holly." in (tmp_path / outputs.EPG_FILE).read_text()


def test_missing_video_plays_the_built_in_fire(tmp_path):
    fire = tmp_path / "mine.mp4"
    fire.write_bytes(b"x")
    cfg = build(base(ch1_video="custom", ch1_video_custom=str(fire)))
    assert c.replace_missing_video(cfg, "/code") is None and cfg["video"]["path"] == str(fire)
    fire.unlink()
    assert c.replace_missing_video(cfg, "/code") == str(fire)
    assert cfg["video"]["path"] == "/code/assets/videos/fireplace_stone.mp4"
    for video in ({"ch1_video_custom": "http://x/fire.mp4"}, {"ch1_video_custom": "http://x/live.m3u8"}):
        assert c.replace_missing_video(build(base(ch1_video="custom", **video)), "/code") is None


def test_video_folder(tmp_path):
    (tmp_path / "fire").mkdir()
    (tmp_path / "fire" / "log.mkv").write_bytes(b"x")
    (tmp_path / "top.AVI").write_bytes(b"x")
    (tmp_path / "notes.txt").write_bytes(b"x")
    assert sorted(c.folder_videos(str(tmp_path))) == ["fire/log.mkv", "top.AVI"]
    s = base(video_folder=str(tmp_path), ch1_video="dir:fire/log.mkv")
    assert build(s)["video"] == {"kind": "file", "path": str(tmp_path / "fire" / "log.mkv"), "random_start": True}
    with pytest.raises(ValueError):
        build(base(video_folder=str(tmp_path), ch1_video="dir:../../etc/passwd"))


def test_retired_builtin_falls_back_to_default():
    assert build(base(ch1_video="builtin:yulelog_hearth_holiday.mp4"))["video"]["path"] == \
        "/code/assets/videos/fireplace_stone.mp4"


def test_channel_logos(tmp_path):
    logo = tmp_path / "den.png"
    logo.write_bytes(b"\x89PNG fake")
    s = base(ch1_logo=str(logo), ch2_logo_url='https://x/"a".png')
    url1 = c.logo_url(s, 1, 9393)
    assert url1.startswith("http://127.0.0.1:9393/logo/1?v=") and url1 != "http://127.0.0.1:9393/logo/1?v=yulelog"
    assert c.logo_url(s, 1, 9393) == url1                      # stable between publishes
    assert c.logo_url(s, 2, 9393) == "https://x/%22a%22.png"
    assert c.logo_url(base(), 1, 9393) == "http://127.0.0.1:9393/logo/1?v=yulelog"
    assert c.logo_file(base(ch1_logo=str(tmp_path / "missing.png")), 1) is None
    m3u = c.m3u_content(s, 9393)
    assert f'tvg-logo="{url1}"' in m3u and 'tvg-logo="https://x/%22a%22.png"' in m3u


def test_profile_selection():
    assert c.profile_selection({}, 1) is None
    assert c.profile_selection({"ch1_profiles": ["_all", "3"]}, 1) is None
    assert c.profile_selection({"ch1_profiles": []}, 1) is None
    assert c.profile_selection({"ch1_profiles": ["2", "5"]}, 1) == {2, 5}


def test_logo_copies(tmp_path):
    import fakes
    from yulelog import outputs
    fs = fakes.dispatcharr_fs(tmp_path / "data")
    logos = tmp_path / "data" / "logos"
    # loose files from 0.2.0/0.2.1 are cleared away, other people's logos are not touched
    (logos / "yulelog").mkdir(parents=True)
    (logos / "yulelog" / "yulelog-1-0123abcd.png").write_bytes(b"old")
    (logos / "someone-else.png").write_bytes(b"theirs")
    up = tmp_path / "den.jpg"
    up.write_bytes(b"\xff\xd8 fake jpeg")
    s = base(channel_count="3", ch1_logo=str(up), ch3_logo_url="https://x/a.png")
    assert outputs.export_logos(s, fs) == str(logos)
    assert (logos / "someone-else.png").exists() and not (logos / "yulelog" / "yulelog-1-0123abcd.png").exists()
    u1, u2 = c.logo_url(s, 1, 9393, str(logos)), c.logo_url(s, 2, 9393, str(logos))
    assert u1.startswith(f"{logos}/yulelog/1-") and u1.endswith("/yulelog-1.jpg")
    assert open(u1, "rb").read() == up.read_bytes()
    assert open(u2, "rb").read()[:4] == b"\x89PNG"                      # bundled YuleLog logo
    assert c.logo_url(s, 3, 9393, str(logos)) == "https://x/a.png"
    up.write_bytes(b"\xff\xd8 another jpeg")                            # replaced logo -> new path, old copy removed
    outputs.export_logos(s, fs)
    new1 = c.logo_url(s, 1, 9393, str(logos))
    assert new1 != u1 and os.path.isfile(new1) and not os.path.exists(u1)
    assert sorted(os.listdir(logos / "yulelog")) == sorted(
        [os.path.basename(os.path.dirname(new1)), os.path.basename(os.path.dirname(u2))])
    assert fs["removed"][0] == f"{logos}/yulelog"                         # the old loose-file layout, once
    assert all(p.startswith(f"{logos}/yulelog/") for p in fs["removed"][1:]) and len(fs["removed"]) == 2
    assert outputs.export_logos(s, None) is None                          # no helpers: nothing written
    m3u = c.m3u_content(s, 9393, str(logos))
    assert f'tvg-logo="{new1}"' in m3u


def test_subwave_channel():
    s = base(ch1_audio="subwave", subwave_url="http://radio.lan:7777/", subwave_format="aac")
    cfg = build(s)
    assert cfg["audio"] == {"kind": "live", "url": "http://radio.lan:7777/stream.aac"}
    assert cfg["metadata"] == {"kind": "subwave", "api": "http://radio.lan:7777/api", "delay": 0,
                               "label": "SUB/WAVE"}
    assert cfg["overlay"]["mode"] != "off"
    s.update(subwave_password="p@ss word", subwave_format="bogus")
    assert build(s)["audio"]["url"] == "http://listener:p%40ss%20word@radio.lan:7777/stream.mp3"
    byo = base(ch1_audio="subwave", subwave_stream_url="http://h:7702/stream.mp3", subwave_api_url="http://h:7701/")
    cfg = build(byo)
    assert cfg["audio"]["url"] == "http://h:7702/stream.mp3" and cfg["metadata"]["api"] == "http://h:7701"
    with pytest.raises(ValueError):
        build(base(ch1_audio="subwave"))
