"""Cached playlists and genres from the music servers, for the settings page.

Dispatcharr builds plugin fields at discovery time, so the lists are fetched
by the "Refresh music libraries" action and stored in the plugin's data
directory; the fields read the cached copy.
"""

import json
import logging
import os
import time

from . import config as _config
from .engine import musicassistant, subsonic

logger = logging.getLogger(__name__)

FILENAME = "catalog.json"


def load(data_dir):
    try:
        with open(os.path.join(data_dir or "", FILENAME), encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data_dir, data):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, FILENAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def refresh(settings, data_dir):
    """Fetch playlists/genres from every configured source. Returns a summary."""
    data = load(data_dir)
    summary = []
    errors = []
    if _config.subsonic_ready(settings):
        g = lambda k: _config.gget(settings, k)  # noqa: E731
        try:
            client = subsonic.SubsonicClient(g("subsonic_url"), g("subsonic_username"), g("subsonic_password"),
                                             legacy_auth=bool(g("subsonic_legacy_auth")))
            data["subsonic"] = {"playlists": client.playlists(), "genres": client.genres(),
                                "updated": time.time(), "error": ""}
            summary.append(f"{g('subsonic_label') or 'Subsonic'}: {len(data['subsonic']['playlists'])} playlists, "
                           f"{len(data['subsonic']['genres'])} genres")
        except Exception as exc:
            data.setdefault("subsonic", {})["error"] = str(exc)
            errors.append(f"Subsonic: {exc}")
    else:
        data.pop("subsonic", None)
    if _config.ma_ready(settings):
        try:
            client = musicassistant.MAClient(_config.gget(settings, "ma_url"), _config.gget(settings, "ma_token"))
            data["ma"] = {"playlists": client.playlists(), "genres": client.genres(),
                          "updated": time.time(), "error": ""}
            summary.append(f"Music Assistant: {len(data['ma']['playlists'])} playlists, "
                           f"{len(data['ma']['genres'])} genres")
        except Exception as exc:
            data.setdefault("ma", {})["error"] = str(exc)
            errors.append(f"Music Assistant: {exc}")
    else:
        data.pop("ma", None)
    _save(data_dir, data)
    return summary, errors


def _options(data, kind, settings):
    opts = []
    label = str(_config.gget(settings, "subsonic_label") or "Subsonic")
    for item in (data.get("subsonic") or {}).get(kind) or []:
        opts.append({"value": f"subsonic:{item['id']}", "label": f"{label} · {item['name']}"})
    for item in (data.get("ma") or {}).get(kind) or []:
        opts.append({"value": f"ma:{item['id']}", "label": f"Music Assistant · {item['name']}"})
    return opts


def playlist_options(data, settings):
    return _options(data, "playlists", settings)


def genre_options(data, settings):
    return _options(data, "genres", settings)


def status_lines(data, settings):
    lines = []
    for key, name in (("subsonic", _config.gget(settings, "subsonic_label") or "Subsonic"),
                      ("ma", "Music Assistant")):
        entry = data.get(key)
        if not entry:
            continue
        if entry.get("error"):
            lines.append(f"{name}: last refresh failed ({entry['error']})")
        elif entry.get("updated"):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["updated"]))
            lines.append(f"{name}: {len(entry.get('playlists') or [])} playlists and "
                         f"{len(entry.get('genres') or [])} genres (refreshed {when})")
    return lines
