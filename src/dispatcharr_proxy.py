"""Read another Dispatcharr channel.

YuleLog's workers normally read it from Dispatcharr's own stream address
(``shared_stream_url``), like any player. Dispatcharr's stream workers then own
the channel, so other viewers can share it.

``live_stream`` is the fallback for when that address can't be used (network
rules, Redirect profiles). It runs the channel inside this process, which
Dispatcharr doesn't treat as a stream worker: the ownership lease lapses after
30 s and anyone else who opens the channel is dropped.


Adapted from the Dispatcharr Multiview plugin (MIT, sethwv): it mirrors the
init -> add_client -> get_buffer -> StreamGenerator -> cleanup sequence of the
live proxy's stream view, so channels used by YuleLog show up in Dispatcharr's
stats and respect their stream profiles and fallbacks.

All Django imports are deferred so this module imports without Django.
"""

import http.client
import logging
import threading
import time
import uuid as _uuid

from .engine.httputil import tcp_connect

logger = logging.getLogger(__name__)

USER_AGENT = "yulelog-plugin"
CLIENT_IP = "127.0.0.1"
TEARDOWN_WAIT = 5.0
STREAM_PORT = 5656          # Dispatcharr's web workers, inside the container


def resolve_channel_uuid(value):
    try:
        return str(_uuid.UUID(str(value)))
    except (TypeError, ValueError):
        pass
    try:
        from apps.channels.models import Channel
        return str(Channel.objects.values_list("uuid", flat=True).get(id=int(value)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("yulelog: cannot resolve channel %r: %s", value, exc)
        return None


def channel_names(ids):
    """{str(id): name} for the given channel ids."""
    out = {}
    ids = [int(i) for i in ids if str(i).isdigit()]
    if not ids:
        return out
    try:
        from apps.channels.models import Channel
        for cid, name in Channel.objects.filter(id__in=ids).values_list("id", "name"):
            out[str(cid)] = name
    except Exception as exc:  # noqa: BLE001
        logger.debug("channel names unavailable: %s", exc)
    return out


class ChannelGone(Exception):
    """The channel was torn down while a reader waited for its first data."""


def _wait_for_teardown(service, channel_uuid, timeout=TEARDOWN_WAIT):
    """Wait until Dispatcharr has finished stopping the channel. While it is
    stopping, the old client manager is still registered; joining it leaves the
    reader attached to a channel that never sends anything. Dispatcharr's own
    stream view refuses new viewers in this state. False if it takes too long."""
    import gevent

    deadline = time.monotonic() + timeout
    while service.is_channel_teardown_active(channel_uuid):
        if time.monotonic() >= deadline:
            return False
        gevent.sleep(0.2)
    return True


def _is_dead(proxy, channel_uuid):
    """True when this process still has the channel registered but nothing runs it.

    Dispatcharr schedules "stop this channel" on the event loop of whichever
    thread the last viewer left from. If that is YuleLog's server and it shuts
    down first (a plugin update during the shutdown delay), the stop never
    runs. Dispatcharr's workers then clean up Redis, but this process keeps the
    old client manager, and every later viewer would wait on it for nothing."""
    redis = getattr(proxy, "redis_client", None)
    if redis is None or channel_uuid not in proxy.client_managers or \
            channel_uuid in getattr(proxy, "_channels_setting_up", ()) or \
            channel_uuid in getattr(proxy, "_stopping_channels", ()):
        return False
    if any(t.name == f"stream-{channel_uuid}" and t.is_alive() for t in threading.enumerate()):
        return False
    if getattr(getattr(proxy, "stream_managers", {}).get(channel_uuid), "running", False):
        return False
    # running in another worker? (their heartbeats expire within 30 s)
    for owner in (redis.get(f"live:channel:{channel_uuid}:owner"),
                  redis.hget(f"live:channel:{channel_uuid}:metadata", "owner")):
        owner = owner.decode() if isinstance(owner, bytes) else owner
        if owner and owner != proxy.worker_id and redis.exists(f"live:worker:{owner}:heartbeat"):
            return False
    return True


def _confirmed_dead(proxy, channel_uuid):
    """_is_dead, but not fooled by a channel that is just being set up."""
    import gevent

    for _ in range(3):
        if not _is_dead(proxy, channel_uuid):
            return False
        gevent.sleep(0.3)
    return True


def _discard_dead(proxy, channel_uuid):
    logger.warning("yulelog: channel %s was left over without a running stream; starting it again", channel_uuid)
    for step in ("_stop_local_stream_activity", "_clean_redis_keys"):
        try:
            getattr(proxy, step)(channel_uuid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("yulelog: %s failed for %s: %s", step, channel_uuid, exc)
    for registry in ("stream_managers", "stream_buffers", "client_managers"):
        getattr(proxy, registry, {}).pop(channel_uuid, None)


def _watch_until_data(proxy, channel_uuid, client_manager, reader, state):
    """Interrupt ``reader`` if the channel is replaced or dies before its first data."""
    import gevent

    ticks = 0
    while not state["data"]:
        ticks += 1
        if proxy.client_managers.get(channel_uuid) is not client_manager or \
                (ticks % 6 == 0 and _confirmed_dead(proxy, channel_uuid)):
            reader.kill(ChannelGone("channel stopped"), block=False)
            return
        gevent.sleep(0.5)


def _probe(channel_uuid):
    """Ask Dispatcharr about its stream address without opening the channel.
    Returns (url, "") or (None, reason)."""
    path = f"/proxy/ts/stream/{channel_uuid}?output_format=mpegts"
    conn = http.client.HTTPConnection("127.0.0.1", STREAM_PORT, timeout=5)
    try:
        conn.sock = tcp_connect("127.0.0.1", STREAM_PORT, 3)
        conn.request("HEAD", path, headers={"User-Agent": USER_AGENT})
        resp = conn.getresponse()
        kind = resp.getheader("Content-Type", "").split(";")[0].strip().lower()
        if resp.status == 403:
            return None, "Dispatcharr's Network Access settings don't allow streams from 127.0.0.1"
        if resp.status != 200:
            return None, f"its stream address answered HTTP {resp.status}"
        if kind != "video/mp2t":
            return None, f"its stream address offers {kind or 'an unknown type'}, not MPEG-TS"
        return f"http://127.0.0.1:{STREAM_PORT}{path}", ""
    except (OSError, http.client.HTTPException) as exc:
        return None, f"its stream address can't be reached ({exc})"
    finally:
        conn.close()


def sharing_problem(channel_uuid):
    """Why other players can't share this channel with YuleLog; "" if they can.
    Only asks: the channel is not opened and nothing is cleaned up."""
    import gevent

    return gevent.get_hub().threadpool.apply(_probe, (channel_uuid,))[1]


def shared_stream_url(channel_uuid):
    """(url, "") when the channel can be read like any player does, else
    (None, reason); an empty reason means it is already running in here."""
    import gevent
    from apps.proxy.live_proxy.server import ProxyServer
    from apps.proxy.live_proxy.services.channel_service import ChannelService

    proxy = ProxyServer.get_instance()
    _wait_for_teardown(ChannelService, channel_uuid)
    if channel_uuid in proxy.client_managers:
        if not _confirmed_dead(proxy, channel_uuid):
            return None, ""
        _discard_dead(proxy, channel_uuid)
    return gevent.get_hub().threadpool.apply(_probe, (channel_uuid,))


def live_stream(channel_uuid):
    """Yield MPEG-TS chunks for a Dispatcharr channel (generator)."""
    import gevent

    from apps.proxy.live_proxy.server import ProxyServer
    from apps.proxy.live_proxy.services.channel_service import ChannelService
    from apps.proxy.live_proxy.url_utils import get_stream_info_for_switch
    from apps.proxy.live_proxy.output.ts.generator import StreamGenerator

    proxy = ProxyServer.get_instance()
    settled = _wait_for_teardown(ChannelService, channel_uuid)
    if _confirmed_dead(proxy, channel_uuid):
        _discard_dead(proxy, channel_uuid)
    elif not settled:
        logger.info("yulelog: channel %s is still shutting down", channel_uuid)
        return
    client_manager = proxy.client_managers.get(channel_uuid)
    if client_manager is None:
        info = get_stream_info_for_switch(channel_uuid)
        if not info or info.get("error"):
            logger.warning("yulelog: channel %s unavailable: %s", channel_uuid,
                           (info or {}).get("error", "no stream info"))
            return
        ok = ChannelService.initialize_channel(
            channel_uuid, info["url"], info.get("user_agent"),
            transcode=info.get("transcode", False),
            stream_profile_value=info.get("stream_profile"),
            stream_id=info.get("stream_id"),
            m3u_profile_id=info.get("m3u_profile_id"),
            stream_name=info.get("stream_name"),
        )
        if not ok:
            logger.warning("yulelog: initialize_channel failed for %s", channel_uuid)
            return
        client_manager = proxy.client_managers.get(channel_uuid)
        if client_manager is None:
            logger.warning("yulelog: no client manager for %s after init", channel_uuid)
            return

    client_id = str(_uuid.uuid4())
    client_manager.add_client(client_id, CLIENT_IP, user_agent=USER_AGENT, user=None, output_format="mpegts")
    gen = None
    watcher = None
    state = {"data": False}
    try:
        try:
            buffer = proxy.get_buffer(channel_uuid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("yulelog: get_buffer failed for %s: %s", channel_uuid, exc)
            return
        gen = StreamGenerator(channel_uuid, client_id, CLIENT_IP, USER_AGENT,
                                 channel_initializing=True, user=None, buffer=buffer).generate()
        watcher = gevent.spawn(_watch_until_data, proxy, channel_uuid, client_manager, gevent.getcurrent(), state)
        for chunk in gen:
            if chunk:
                state["data"] = True
                yield chunk
    except ChannelGone:
        logger.info("yulelog: channel %s stopped before it sent data; will rejoin", channel_uuid)
    finally:
        state["data"] = True
        if watcher is not None:
            watcher.kill(block=False)
        if gen is not None:
            try:
                gen.close()
            except Exception:
                pass
        try:
            # The generator removes its client itself when it closes. Removing
            # it again counts as a second "last viewer left": Dispatcharr then
            # stops the channel twice and the second stop leaves its "stopping"
            # flag set, refusing new viewers for up to a minute.
            if client_id in client_manager.clients:
                client_manager.remove_client(client_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("yulelog: remove_client failed: %s", exc)
