"""Plugin entry points with Dispatcharr's models faked."""

import json
import sys
import types

import yulelog
from yulelog import outputs


class _Obj:
    _next = 1

    def __init__(self, **kw):
        self.__dict__.update(kw)
        self.id = _Obj._next
        _Obj._next += 1


class _Manager:
    def __init__(self):
        self.rows = {}

    def update_or_create(self, name, defaults):
        created = name not in self.rows
        row = self.rows.setdefault(name, _Obj(name=name))
        row.__dict__.update(defaults)
        return row, created


class _Row:
    def __init__(self, store):
        self.store = store
        self.auto_channel_sync = False
        self.enabled = True
        self.custom_properties = None

    def save(self, update_fields):
        self.store["auto"] = self.auto_channel_sync
        self.store["props"] = self.custom_properties


class _GroupRows:
    def __init__(self, store):
        self.row = _Row(store)

    def filter(self, **kw):
        return [self.row]


def fake_django(monkeypatch):
    import tempfile
    monkeypatch.setattr(outputs, "LOGOS_DIR", tempfile.mkdtemp(prefix="yulelog-logos-"))
    m3u, epg, groups = _Manager(), _Manager(), {}
    mods = {
        "apps": types.ModuleType("apps"),
        "apps.m3u": types.ModuleType("apps.m3u"),
        "apps.m3u.models": types.SimpleNamespace(M3UAccount=types.SimpleNamespace(objects=m3u)),
        "apps.epg": types.ModuleType("apps.epg"),
        "apps.epg.models": types.SimpleNamespace(EPGSource=types.SimpleNamespace(objects=epg)),
        "apps.channels": types.ModuleType("apps.channels"),
        "apps.channels.models": types.SimpleNamespace(
            ChannelGroupM3UAccount=types.SimpleNamespace(objects=_GroupRows(groups))),
    }
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return m3u, epg, groups


class _Task:
    def __init__(self, ready=True):
        self._ready = ready

    def ready(self):
        return self._ready

    def successful(self):
        return True


def test_publish_and_refresh_sequence(monkeypatch, tmp_path):
    m3u, epg, groups = fake_django(monkeypatch)
    dispatched = []

    def dispatch(name, args):
        dispatched.append((name, args))
        return f"task-{len(dispatched)}"

    plugin = yulelog.Plugin()
    settings = {"channel_count": "2", "server_port": 9400}
    result = plugin.run("publish", {}, {"settings": settings, "data_dir": str(tmp_path),
                                        "dispatch_internal_task": dispatch})
    assert result["status"] == "ok" and "_dispatcharr" not in result   # no reload: it would cut off live streams
    assert m3u.rows["YuleLog"].file_path.endswith("yulelog.m3u")
    m3u_text = (tmp_path / "yulelog.m3u").read_text()
    assert "http://127.0.0.1:9400/stream/2" in m3u_text
    assert f'tvg-logo="{outputs.LOGOS_DIR}/yulelog/yulelog-1-' in m3u_text
    assert dispatched == [("apps.epg.tasks.refresh_epg_data", [epg.rows["YuleLog"].id])]
    # guide done -> playlist refresh
    outputs.advance(str(tmp_path), dispatch, lambda tid: _Task())
    assert dispatched[-1][0] == "apps.m3u.tasks.refresh_single_m3u_account"
    # playlist done -> auto channel sync switched on -> one more playlist refresh
    outputs.advance(str(tmp_path), dispatch, lambda tid: _Task())
    assert groups["auto"] is True and len(dispatched) == 3
    assert groups["props"] == {"custom_epg_id": epg.rows["YuleLog"].id, "channel_numbering_mode": "provider",
                               "yulelog_numbering": True, "skip_channel_profile_memberships": True,
                               "yulelog_profiles": True}
    state = outputs.advance(str(tmp_path), dispatch, lambda tid: _Task())
    assert state["phase"] == "complete"
    # a second publish does not need the extra pass
    plugin.run("publish", {}, {"settings": settings, "data_dir": str(tmp_path), "dispatch_internal_task": dispatch})
    outputs.advance(str(tmp_path), dispatch, lambda tid: _Task())
    state = outputs.advance(str(tmp_path), dispatch, lambda tid: _Task())
    assert state["phase"] == "complete" and len(dispatched) == 5


def test_waits_for_running_tasks(monkeypatch, tmp_path):
    fake_django(monkeypatch)
    plugin = yulelog.Plugin()
    plugin.run("publish", {}, {"settings": {}, "data_dir": str(tmp_path), "dispatch_internal_task": lambda n, args: "t"})
    state = outputs.advance(str(tmp_path), lambda n, args: "t2", lambda tid: _Task(ready=False))
    assert state["phase"] == "epg"


def test_get_fields_and_unconfigured_actions(tmp_path):
    plugin = yulelog.Plugin()
    fields = plugin.get_fields({"settings": {}, "data_dir": str(tmp_path)})
    assert any(f["id"] == "ch1_audio" for f in fields)
    ctx = {"settings": {}, "data_dir": str(tmp_path)}
    assert plugin.run("refresh_catalog", {}, ctx)["status"] == "error"
    assert "Nothing to test" in plugin.run("test_sources", {}, ctx)["message"]
    assert plugin.run("download_video", {}, ctx)["status"] == "error"
    assert plugin.run("nope", {}, ctx)["status"] == "error"


def test_refresh_catalog_with_fake_subsonic(tmp_path):
    import fakes
    _srv, url = fakes.subsonic()
    plugin = yulelog.Plugin()
    ctx = {"settings": {"subsonic_url": url, "subsonic_username": "steve", "subsonic_password": "pw",
                        "subsonic_label": "Navidrome"}, "data_dir": str(tmp_path)}
    result = plugin.run("refresh_catalog", {}, ctx)
    assert result["status"] == "ok", result
    assert "1 playlists, 2 genres" in result["message"]
    cat = json.loads((tmp_path / "catalog.json").read_text())
    assert cat["subsonic"]["genres"][0]["name"] == "Holiday"
    assert "connected" in plugin.run("test_sources", {}, ctx)["message"]
    bad = dict(ctx, settings={**ctx["settings"], "subsonic_username": "mallory"})
    assert plugin.run("refresh_catalog", {}, bad)["status"] == "error"


def test_download_video(tmp_path):
    import fakes
    _srv, base = fakes.static({"/Fire%20place.webm": b"\x1aE\xdf\xa3" + b"0" * 5000})
    plugin = yulelog.Plugin()
    ctx = {"settings": {"video_download_url": f"{base}/Fire%20place.webm"}, "data_dir": str(tmp_path)}
    result = plugin.run("download_video", {}, ctx)
    assert result["status"] == "ok", result
    assert (tmp_path / "videos" / "Fire place.webm").stat().st_size == 5004
    from yulelog import config
    assert config.library_videos(str(tmp_path)) == ["Fire place.webm"]


class _Membership:
    def __init__(self, store, channel_id, channel_profile_id, enabled=True):
        self.store, self.channel_id, self.channel_profile_id, self.enabled = store, channel_id, channel_profile_id, enabled

    def save(self, update_fields):
        pass


class _MemberManager:
    def __init__(self):
        self.rows = []

    def filter(self, channel_id):
        return [r for r in self.rows if r.channel_id == channel_id]

    def create(self, channel_id, channel_profile_id, enabled):
        self.rows.append(_Membership(self, channel_id, channel_profile_id, enabled))


class _Values(list):
    def values_list(self, *a, flat=False):
        return self

    def distinct(self):
        return self


def test_apply_profiles(monkeypatch):
    members = _MemberManager()
    members.rows.append(_Membership(members, 100, 2, enabled=True))      # channel 1 currently in profile 2
    by_tvg = {"yulelog-1": [100], "yulelog-2": [200]}
    models = types.SimpleNamespace(
        ChannelProfile=types.SimpleNamespace(objects=types.SimpleNamespace(
            values_list=lambda *a, flat=False: [1, 2, 3])),
        Channel=types.SimpleNamespace(objects=types.SimpleNamespace(
            filter=lambda **kw: _Values(by_tvg[kw["streams__tvg_id"]]))),
        ChannelProfileMembership=types.SimpleNamespace(objects=members),
    )
    monkeypatch.setitem(sys.modules, "apps", types.ModuleType("apps"))
    monkeypatch.setitem(sys.modules, "apps.channels", types.ModuleType("apps.channels"))
    monkeypatch.setitem(sys.modules, "apps.channels.models", models)
    settings = {"channel_count": "2", "ch1_profiles": ["1", "3"]}          # channel 2 keeps the default: all
    outputs.apply_profiles(settings, 7)
    on = {(r.channel_id, r.channel_profile_id) for r in members.rows if r.enabled}
    assert on == {(100, 1), (100, 3), (200, 1), (200, 2), (200, 3)}
    assert outputs.apply_profiles(settings, 7) == 0                        # idempotent
