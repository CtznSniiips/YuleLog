from yulelog import config as c
from yulelog import fields

VALID = {"boolean", "number", "string", "text", "select", "multiselect", "info", "section", "table", "file"}


def test_fields_are_well_formed(tmp_path):
    settings = {"channel_count": "3"}
    built = fields.build_fields(settings, str(tmp_path))
    ids = [f["id"] for f in built]
    assert len(ids) == len(set(ids))
    sections = {f["id"] for f in built if f["type"] == "section"}
    for f in built:
        assert f["type"] in VALID, f
        if "section" in f:
            assert f["section"] in sections, f
        if f["type"] == "select":
            values = {o["value"] for o in f["options"]}
            assert f.get("default") in values, f["id"]
    for n in (1, 2, 3):
        for key in c.CHANNEL_DEFAULTS:
            assert c.ckey(n, key) in ids, c.ckey(n, key)
    for key in c.GLOBAL_DEFAULTS:
        assert key in ids or key == "video_folder", key


def test_catalog_options_feed_multiselects(tmp_path):
    import json
    (tmp_path / "catalog.json").write_text(json.dumps({
        "subsonic": {"playlists": [{"id": "p1", "name": "Christmas"}], "genres": []},
        "ma": {"playlists": [{"id": "library://playlist/2", "name": "Holiday Mix"}], "genres": []},
    }))
    (tmp_path / "videos").mkdir()
    (tmp_path / "videos" / "log.webm").write_bytes(b"x")
    built = {f["id"]: f for f in fields.build_fields({"subsonic_label": "Navi"}, str(tmp_path))}
    labels = [o["label"] for o in built["ch1_playlists"]["options"]]
    assert labels == ["Navi · Christmas", "Music Assistant · Holiday Mix"]
    assert {"value": "lib:log.webm", "label": "log.webm"} in built["ch1_video"]["options"]
    assert str(tmp_path / "videos") in built["videos_info"]["description"] and "video_folder" not in built


def test_old_video_folder_only_for_those_who_set_it(tmp_path):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "fire.mp4").write_bytes(b"x")
    built = {f["id"]: f for f in fields.build_fields({"video_folder": str(tmp_path / "old")}, str(tmp_path))}
    assert "video_folder" in built
    assert {"value": "dir:fire.mp4", "label": "Old video folder: fire.mp4"} in built["ch1_video"]["options"]
