"""Music Assistant: JSON-RPC client, catalog helpers and the channel source.

A YuleLog channel that uses Music Assistant connects to it as a SlimProto
(Squeezelite) player, so Music Assistant does all the hard work: providers
such as Spotify or Tidal, crossfades, radio mode. YuleLog then asks Music
Assistant to play the channel's selection on that player and reads the
current track from the player's state for the overlay.
"""

import logging
import threading
import time
import urllib.parse

from . import httputil
from .nowplaying import Track
from .slimproto import SlimprotoPlayer

log = logging.getLogger("yulelog.ma")


class MAError(Exception):
    pass


class MAClient:
    def __init__(self, url, token, timeout=15):
        if not url:
            raise MAError("Music Assistant URL is not set")
        self.base = url.rstrip("/")
        self.token = (token or "").strip()
        self.timeout = timeout
        self._n = 0

    def call(self, command, **args):
        self._n += 1
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        payload = {"message_id": f"yulelog-{self._n}", "command": command, "args": args}
        try:
            result = httputil.post_json(f"{self.base}/api", payload, headers=headers, timeout=self.timeout)
        except httputil.HTTPError as exc:
            raise MAError(str(exc)) from None
        if isinstance(result, dict) and "error_code" in result:
            raise MAError(result.get("details") or f"{command} failed ({result['error_code']})")
        return result

    # ---------------------------------------------------------------- catalog
    def _items(self, command, limit=500, **args):
        out = []
        offset = 0
        while True:
            batch = self.call(command, limit=limit, offset=offset, **args) or []
            if isinstance(batch, dict):    # paged result shape
                batch = batch.get("items") or []
            out += batch
            if len(batch) < limit or len(out) >= 5000:
                return out
            offset += limit

    def playlists(self):
        items = self._items("music/playlists/library_items")
        out = [{"id": p["uri"], "name": p.get("name") or p["uri"],
                "owner": p.get("owner") or ""} for p in items if p.get("uri")]
        out.sort(key=lambda p: p["name"].casefold())
        return out

    def genres(self):
        items = self._items("music/genres/library_items")
        out = [{"id": g["uri"], "name": g.get("name") or g["uri"]} for g in items if g.get("uri")]
        out.sort(key=lambda g: g["name"].casefold())
        return out

    def favorite_track_uris(self, limit=500):
        items = self.call("music/tracks/library_items", favorite=True, limit=limit,
                          sort_field="random") or []
        return [t["uri"] for t in items if t.get("uri")]

    def random_track_uris(self, limit=300):
        items = self.call("music/tracks/library_items", limit=limit, sort_field="random") or []
        return [t["uri"] for t in items if t.get("uri")]

    def image_url(self, url):
        if not url:
            return None
        if url.startswith("/"):
            return self.base + url
        return url

    # ---------------------------------------------------------------- players
    def find_player(self, mac, name):
        players = self.call("players/all") or []
        mac = mac.lower()
        for p in players:
            ids = {str(p.get("player_id", "")).lower()}
            for proto in p.get("protocols") or []:
                ids.add(str(proto.get("protocol_id", "")).lower())
            for out in p.get("output_protocols") or []:
                ids.add(str(out.get("output_protocol_id", "")).lower())
            if mac in ids:
                return p
        for p in players:
            if name and p.get("name") == name:
                return p
        return None


class MusicAssistantSource:
    """PCM source + metadata for a channel fed by Music Assistant."""

    def __init__(self, client, *, slim_host, slim_port=3483, mac, player_name,
                 start_mode="resume", uris=(), favorites=False, shuffle=True,
                 follow_volume=False, nowplaying=None, clock=None, label="Music Assistant"):
        self.client = client
        self.player = SlimprotoPlayer(slim_host, slim_port, mac=mac, name=player_name)
        self.mac = mac
        self.player_name = player_name
        self.start_mode = start_mode
        self.uris = [u for u in uris if u]
        self.favorites = favorites
        self.shuffle = shuffle
        self.follow_volume = follow_volume
        self.nowplaying = nowplaying
        self.clock = clock
        self.label = label
        self.player_id = None
        self._stop = threading.Event()

    @property
    def gain(self):
        # TV volume is usually what people adjust; Music Assistant's slider is opt-in
        return self.player.gain if self.follow_volume else 1.0

    def read(self, n):
        return self.player.read(n)

    def start(self):
        self.player.start()
        threading.Thread(target=self._control, daemon=True, name="ma-control").start()
        return self

    def stop(self):
        self._stop.set()
        self.player.stop()

    def _selection(self):
        uris = list(self.uris)
        if self.favorites:
            try:
                uris += self.client.favorite_track_uris()
            except Exception as exc:
                log.warning("Could not list Music Assistant favorites: %s", exc)
        if not uris:
            uris = self.client.random_track_uris()
        return uris

    def _start_playback(self):
        if self.start_mode == "external":
            log.info("Music Assistant player %r is ready; start playback from Music Assistant",
                     self.player_name)
            return
        if self.start_mode == "resume":
            try:
                queue = self.client.call("player_queues/get_active_queue", player_id=self.player_id) or {}
                if queue.get("items"):
                    self.client.call("player_queues/play", queue_id=queue.get("queue_id") or self.player_id)
                    log.info("Resumed Music Assistant queue on %r", self.player_name)
                    return
            except Exception as exc:
                log.info("No queue to resume (%s); starting the channel's selection", exc)
        uris = self._selection()
        if not uris:
            log.warning("Nothing to play: the Music Assistant selection is empty")
            return
        # shuffle and repeat are separate commands so this works on older servers too,
        # whose play_media has no shuffle argument
        for command, args in (("player_queues/shuffle", {"shuffle_enabled": bool(self.shuffle)}),
                              ("player_queues/repeat", {"repeat_mode": "all"})):
            try:
                self.client.call(command, queue_id=self.player_id, **args)
            except Exception as exc:
                log.debug("%s failed: %s", command, exc)
        self.client.call("player_queues/play_media", queue_id=self.player_id, media=uris, option="replace")
        log.info("Started %s Music Assistant item(s) on %r", len(uris), self.player_name)

    def _control(self):
        # wait for the player to appear in Music Assistant
        deadline = time.monotonic() + 60
        while not self._stop.is_set() and self.player_id is None:
            if self.player.connected:
                try:
                    found = self.client.find_player(self.mac, self.player_name)
                    if found:
                        self.player_id = found["player_id"]
                        log.info("Music Assistant player %r is %s", self.player_name, self.player_id)
                except Exception as exc:
                    log.warning("Music Assistant API error: %s", exc)
            if self.player_id is None:
                if time.monotonic() > deadline:
                    log.warning("Player %s never appeared in Music Assistant. Is the Squeezelite "
                                "player provider enabled there?", self.mac)
                    deadline = time.monotonic() + 300
                self._stop.wait(1.5)
        if self._stop.is_set():
            return
        try:
            self._start_playback()
        except Exception as exc:
            log.warning("Could not start Music Assistant playback on %s: %s", self.player_id, exc)
        last = None
        while not self._stop.wait(2.0):
            try:
                state = self.client.call("players/get", player_id=self.player_id) or {}
                media = state.get("current_media") or {}
                key = (media.get("title"), media.get("artist"), media.get("image_url"))
                if key != last:
                    last = key
                    if media.get("title") or media.get("artist"):
                        track = Track(
                            title=media.get("title") or "",
                            artist=media.get("artist") or "",
                            album=media.get("album") or "",
                            duration=media.get("duration"),
                            art_url=self.client.image_url(media.get("image_url")),
                            art_headers={"Authorization": f"Bearer {self.client.token}"}
                            if self.client.token and _same_host(media.get("image_url"), self.client.base) else {},
                            source_label=self.label,
                        )
                        if self.nowplaying is not None:
                            elapsed = float(media.get("elapsed_time") or 0)
                            self.nowplaying.set(track, self.clock.now() if self.clock else 0, offset=elapsed)
                    elif self.nowplaying is not None:
                        self.nowplaying.clear(self.clock.now() if self.clock else 0)
            except Exception as exc:
                log.debug("Music Assistant state poll failed: %s", exc)


def _same_host(url, base):
    if not url or url.startswith("/"):
        return True
    try:
        return urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(base).netloc
    except Exception:
        return False
