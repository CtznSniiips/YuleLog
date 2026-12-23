"""Publish YuleLog channels to Dispatcharr: an M3U account, an XMLTV EPG
source, and the refresh sequence that turns them into channels."""

import fcntl
import html
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config as _config
from . import dispatcharr_proxy as _proxy

logger = logging.getLogger(__name__)

M3U_FILE = "yulelog.m3u"
EPG_FILE = "yulelog_epg.xml"
STATE_FILE = "refresh-state.json"
TIMEOUT = 1800


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


@contextmanager
def _locked(data_dir):
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, ".refresh.lock"), "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_state(data_dir):
    try:
        with open(os.path.join(data_dir, STATE_FILE), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"phase": "idle"}


def _write_state(data_dir, state):
    _atomic_write(os.path.join(data_dir, STATE_FILE), json.dumps(state))


_LOGO_VERSION_DIR = re.compile(r"^\d+-[0-9a-f]{8}$")


def export_logos(settings, fs):
    """Copy each channel's logo into Dispatcharr's watched logo directory, under
    YuleLog's own ``yulelog/`` folder, and remove versions no longer used.

    ``fs`` is the ``context["dispatcharr"]`` helper: ``ensure_directory("logos")``
    finds/creates the directory (it requires the filesystem_write capability)
    and ``remove_directory`` deletes old versions. Only folders YuleLog names
    (``<channel>-<hash>``) are ever removed. Returns the logo directory, or
    None if logos can't be copied (channels then fall back to the default URL)."""
    if not fs or "ensure_directory" not in fs:
        logger.warning("YuleLog: this Dispatcharr has no plugin directory helpers; channel logos not copied")
        return None
    try:
        logos_dir = fs["ensure_directory"]("logos")
        base = os.path.join(logos_dir, _config.LOGO_SUBDIR)
        if os.path.isdir(base) and not os.path.islink(base) and any(
                os.path.isfile(os.path.join(base, name)) for name in os.listdir(base)):
            # 0.2.0/0.2.1 kept loose files here; start the folder over in the new layout
            fs["remove_directory"](base)
        os.makedirs(base, exist_ok=True)
        keep = set()
        for n in range(1, _config.channel_count(settings) + 1):
            if _config.custom_logo_url(settings, n):
                continue
            src, dest = _config.logo_copy_path(settings, n, logos_dir)
            keep.add(os.path.basename(os.path.dirname(dest)))
            if not os.path.isfile(dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(src, "rb") as fin, open(dest + ".tmp", "wb") as fout:
                    fout.write(fin.read())
                os.replace(dest + ".tmp", dest)
        for name in os.listdir(base):
            path = os.path.join(base, name)
            if _LOGO_VERSION_DIR.match(name) and name not in keep and os.path.isdir(path) \
                    and not os.path.islink(path):
                fs["remove_directory"](path)
        return logos_dir
    except (OSError, ValueError, PermissionError) as exc:
        logger.warning("YuleLog could not copy channel logos: %s", exc)
        return None


def build_xmltv(settings, port, now=None, days=7, logos_dir=None, channel_names=None):
    now = now or datetime.now(timezone.utc)
    start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=now.hour % 4)
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="YuleLog">']
    count = _config.channel_count(settings)
    for n in range(1, count + 1):
        ch = _config.channel(settings, n)
        out.append(f'  <channel id="{_config.tvg_id(n)}"><display-name>{html.escape(ch["name"])}</display-name>'
                   f'<icon src="{html.escape(_config.logo_url(settings, n, port, logos_dir))}"/></channel>')
    for n in range(1, count + 1):
        ch = _config.channel(settings, n)
        desc = html.escape(_config.describe_channel(settings, n, channel_names))
        t = start
        end = start + timedelta(days=days)
        while t < end:
            t2 = t + timedelta(hours=4)
            out.append(
                f'  <programme start="{t:%Y%m%d%H%M%S} +0000" stop="{t2:%Y%m%d%H%M%S} +0000" '
                f'channel="{_config.tvg_id(n)}"><title>{html.escape(ch["name"])}</title>'
                f'<desc>{desc}</desc><category>Music</category><category>Holiday</category></programme>')
            t = t2
    out.append("</tv>")
    return "\n".join(out) + "\n"


def publish(settings, data_dir, dispatch_internal, fs=None):
    """Write the playlist and guide, register them, start the refreshes."""
    from apps.epg.models import EPGSource
    from apps.m3u.models import M3UAccount

    port = _config._int(_config.gget(settings, "server_port"), _config.DEFAULT_PORT)
    with _locked(data_dir):
        state = read_state(data_dir)
        if state.get("phase") not in ("idle", "complete", "error", None) and \
                time.time() - state.get("started", 0) < TIMEOUT:
            return {"status": "ok", "message": "A YuleLog refresh is already running; try again shortly."}
        m3u_path = os.path.join(data_dir, M3U_FILE)
        epg_path = os.path.join(data_dir, EPG_FILE)
        logos_dir = export_logos(settings, fs)
        _atomic_write(m3u_path, _config.m3u_content(settings, port, logos_dir))
        names = _proxy.channel_names({_config.channel(settings, n)["audio_channel"]
                                      for n in range(1, _config.channel_count(settings) + 1)})
        _atomic_write(epg_path, build_xmltv(settings, port, logos_dir=logos_dir, channel_names=names))
        account, created = M3UAccount.objects.update_or_create(
            name=_config.M3U_ACCOUNT_NAME,
            defaults={"file_path": m3u_path, "is_active": True, "account_type": "STD", "refresh_interval": 0},
        )
        source, _ = EPGSource.objects.update_or_create(
            name=_config.EPG_SOURCE_NAME,
            defaults={"source_type": "xmltv", "url": "", "file_path": epg_path, "is_active": True},
        )
        state = {"phase": "epg", "started": time.time(), "account_id": account.id, "source_id": source.id,
                 "auto_channels": _config._bool(_config.gget(settings, "auto_channels"), True)}
        _write_state(data_dir, state)
        state["task_id"] = dispatch_internal("apps.epg.tasks.refresh_epg_data", args=[source.id])
        _write_state(data_dir, state)
    count = _config.channel_count(settings)
    return {"status": "ok", "message": f"{'Created' if created else 'Updated'} {count} YuleLog channel(s); "
                                       "Dispatcharr is refreshing the guide and playlist."}


def _enable_auto_sync(account_id, source_id=None):
    """Turn on auto channel sync for YuleLog's group, point it at YuleLog's guide,
    and number channels from the playlist's tvg-chno (YuleLog's channel number
    setting). Returns True when something changed (a second refresh is needed)."""
    from apps.channels.models import ChannelGroupM3UAccount

    changed = False
    for row in ChannelGroupM3UAccount.objects.filter(m3u_account_id=account_id):
        before = dict(row.custom_properties or {})
        props = dict(before)
        if source_id and not props.get("custom_epg_id"):
            props["custom_epg_id"] = source_id
        if not props.get("yulelog_profiles"):
            # YuleLog sets profile membership per channel after each refresh, so
            # auto-sync must not reset it for the whole group
            props["skip_channel_profile_memberships"] = True
            props["yulelog_profiles"] = True
        if not props.get("yulelog_numbering"):
            # "provider" mode uses each stream's tvg-chno and falls back to the
            # next free number for channels left at 0. Set once, so a later change
            # made in Dispatcharr's group settings is kept.
            props["channel_numbering_mode"] = "provider"
            props["yulelog_numbering"] = True
        if not row.auto_channel_sync or props != before or not row.enabled:
            row.auto_channel_sync = True
            row.enabled = True
            row.custom_properties = props
            row.save(update_fields=["auto_channel_sync", "enabled", "custom_properties"])
            changed = True
    return changed


def apply_profiles(settings, account_id):
    """Put each YuleLog channel in the channel profiles chosen for it."""
    from apps.channels.models import Channel, ChannelProfile, ChannelProfileMembership

    all_ids = set(ChannelProfile.objects.values_list("id", flat=True))
    changed = 0
    for n in range(1, _config.channel_count(settings) + 1):
        wanted = _config.profile_selection(settings, n)
        target = all_ids if wanted is None else all_ids & wanted
        channel_ids = list(Channel.objects.filter(streams__m3u_account_id=account_id,
                                                  streams__tvg_id=_config.tvg_id(n))
                           .values_list("id", flat=True).distinct())
        for cid in channel_ids:
            have = {m.channel_profile_id: m for m in ChannelProfileMembership.objects.filter(channel_id=cid)}
            for pid in all_ids:
                on = pid in target
                row = have.get(pid)
                if row is None:
                    if on:
                        ChannelProfileMembership.objects.create(channel_id=cid, channel_profile_id=pid, enabled=True)
                        changed += 1
                elif row.enabled != on:
                    row.enabled = on
                    row.save(update_fields=["enabled"])
                    changed += 1
    return changed


def advance(data_dir, dispatch_internal, result_for, get_settings=None):
    """Called from the leader loop: move the refresh sequence along."""
    with _locked(data_dir):
        state = read_state(data_dir)
        phase = state.get("phase")
        if phase not in ("epg", "m3u", "m3u_sync"):
            return state
        task_id = state.get("task_id")
        if not task_id:
            if time.time() - state.get("started", 0) > 120:
                state.update(phase="error", error="refresh task was never queued")
                _write_state(data_dir, state)
            return state
        task = result_for(task_id)
        if not task.ready():
            if time.time() - state.get("started", 0) > TIMEOUT:
                state.update(phase="error", error=f"{phase} refresh timed out")
                _write_state(data_dir, state)
            return state
        if not task.successful():
            logger.warning("YuleLog %s refresh failed", phase)
        if phase == "epg":
            state.update(phase="m3u", task_id=None)
            _write_state(data_dir, state)
            state["task_id"] = dispatch_internal("apps.m3u.tasks.refresh_single_m3u_account",
                                                 args=[state["account_id"]])
        elif phase == "m3u" and state.get("auto_channels") and _enable_auto_sync(state["account_id"],
                                                                                  state.get("source_id")):
            # the YuleLog group exists now; refresh once more so Dispatcharr creates the channels
            state.update(phase="m3u_sync", task_id=None)
            _write_state(data_dir, state)
            state["task_id"] = dispatch_internal("apps.m3u.tasks.refresh_single_m3u_account",
                                                 args=[state["account_id"]])
        else:
            if get_settings is not None:
                try:
                    changed = apply_profiles(get_settings() or {}, state["account_id"])
                    if changed:
                        logger.info("YuleLog updated %s channel profile membership(s)", changed)
                except Exception:
                    logger.exception("YuleLog could not update channel profiles")
            state.update(phase="complete", finished=time.time())
            logger.info("YuleLog channels published")
        _write_state(data_dir, state)
        return state


def status_line(data_dir):
    state = read_state(data_dir)
    phase = state.get("phase")
    if phase == "complete":
        when = datetime.fromtimestamp(state.get("finished", 0)).strftime("%Y-%m-%d %H:%M")
        return f"Channels last published {when}."
    if phase in ("epg", "m3u", "m3u_sync"):
        return "Publishing channels to Dispatcharr..."
    if phase == "error":
        return f"Last publish failed: {state.get('error')}"
    return "Channels have not been published yet: click 'Create / Update Channels'."
