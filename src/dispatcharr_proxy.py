"""Read a Dispatcharr channel through its own live proxy.

Adapted from the Dispatcharr Multiview plugin (MIT, sethwv): it mirrors the
init -> add_client -> get_buffer -> StreamGenerator -> cleanup sequence of the
live proxy's stream view, so channels used by YuleLog show up in Dispatcharr's
stats and respect their stream profiles and fallbacks.

All Django imports are deferred so this module imports without Django.
"""

import logging
import time
import uuid as _uuid

logger = logging.getLogger(__name__)

USER_AGENT = "yulelog-plugin"
CLIENT_IP = "127.0.0.1"
TEARDOWN_WAIT = 5.0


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


def _watch_until_data(proxy, channel_uuid, client_manager, reader, state):
    """Interrupt ``reader`` if the channel is replaced before its first data."""
    import gevent

    while not state["data"]:
        if proxy.client_managers.get(channel_uuid) is not client_manager:
            reader.kill(ChannelGone("channel stopped"), block=False)
            return
        gevent.sleep(0.5)


def live_stream(channel_uuid):
    """Yield MPEG-TS chunks for a Dispatcharr channel (generator)."""
    import gevent

    from apps.proxy.live_proxy.server import ProxyServer
    from apps.proxy.live_proxy.services.channel_service import ChannelService
    from apps.proxy.live_proxy.url_utils import get_stream_info_for_switch
    from apps.proxy.live_proxy.output.ts.generator import StreamGenerator

    proxy = ProxyServer.get_instance()
    if not _wait_for_teardown(ChannelService, channel_uuid):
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
