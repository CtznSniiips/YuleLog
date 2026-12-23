"""Joining another Dispatcharr channel for its audio while that channel is
being stopped, as happens when a viewer reconnects straight away."""

import logging
import sys
import threading
import time
import types

import gevent
import pytest

from yulelog import dispatcharr_proxy, server


class _Manager:
    def __init__(self):
        self.clients, self.removed = set(), []

    def add_client(self, client_id, ip, **_kw):
        self.clients.add(client_id)

    def remove_client(self, client_id):
        self.removed.append(client_id)
        self.clients.discard(client_id)


@pytest.fixture
def proxy(monkeypatch):
    """A minimal live proxy: ``stopping`` channels, ``started`` inits."""
    p = types.SimpleNamespace(client_managers={}, stopping=set(), started=[], chunks=[b"G" * 188], self_remove=True,
                              get_buffer=lambda cid: object())

    class Service:
        @staticmethod
        def is_channel_teardown_active(cid):
            return cid in p.stopping

        @staticmethod
        def initialize_channel(cid, *a, **kw):
            assert cid not in p.stopping, "initialized while stopping"
            p.started.append(cid)
            p.client_managers[cid] = _Manager()
            return True

    class Generator:
        def __init__(self, cid, client_id, *a, **kw):
            self.cid, self.client_id = cid, client_id

        def generate(self):
            manager = p.client_managers[self.cid]
            try:
                while not p.chunks:
                    gevent.sleep(0.05)
                yield from p.chunks
            finally:
                manager.remove_client(self.client_id)      # as Dispatcharr's own generator does

    base = "apps.proxy.live_proxy"
    mods = {f"{base}.server": {"ProxyServer": types.SimpleNamespace(get_instance=lambda: p)},
            f"{base}.services.channel_service": {"ChannelService": Service},
            f"{base}.url_utils": {"get_stream_info_for_switch": lambda cid: {"url": "http://x"}},
            f"{base}.output.ts.generator": {"StreamGenerator": Generator}}
    for name, attrs in mods.items():
        parts = name.split(".")
        for i in range(1, len(parts) + 1):
            sub = ".".join(parts[:i])
            mod = types.ModuleType(sub)
            mod.__path__ = []
            if sub == name:
                mod.__dict__.update(attrs)
            monkeypatch.setitem(sys.modules, sub, mod)
    return p


def test_waits_for_shutdown_instead_of_joining_a_dying_channel(proxy):
    dying = proxy.client_managers["c"] = _Manager()
    proxy.stopping.add("c")

    def finish():
        proxy.client_managers.pop("c")
        proxy.stopping.discard("c")
    gevent.spawn_later(0.5, finish)
    assert list(dispatcharr_proxy.live_stream("c")) == proxy.chunks
    assert not dying.clients and proxy.started == ["c"]


def test_gives_up_if_shutdown_never_finishes(proxy, monkeypatch):
    monkeypatch.setattr(dispatcharr_proxy._wait_for_teardown, "__defaults__", (0.5,))
    proxy.stopping.add("c")
    assert list(dispatcharr_proxy.live_stream("c")) == [] and not proxy.started


def test_client_is_removed_only_once(proxy):
    """A second removal makes Dispatcharr stop the channel twice and refuse
    new viewers for up to a minute."""
    list(dispatcharr_proxy.live_stream("c"))
    assert len(proxy.client_managers["c"].removed) == 1


def test_leaves_a_channel_that_stops_before_sending_data(proxy):
    proxy.chunks = []
    gevent.spawn_later(0.3, lambda: proxy.client_managers.pop("c"))
    t0 = time.monotonic()
    with gevent.Timeout(5):
        got = gevent.spawn(lambda: list(dispatcharr_proxy.live_stream("c"))).get()
    assert got == [] and time.monotonic() - t0 < 3


def test_stall_is_logged_with_its_location(caplog):
    caplog.set_level(logging.WARNING)

    def stuck_call():
        time.sleep(1.5)

    def run():
        dog = server._StallWatchdog(limit=0.5)
        dog.start()
        stuck_call()
        dog.beat()
        time.sleep(0.4)
        dog.stop()
    t = threading.Thread(target=run)
    t.start()
    t.join()
    text = caplog.text
    assert "has not responded" in text and "stuck_call" in text and "responding again" in text


class _Redis:
    def __init__(self, **keys):
        self.keys = keys

    def get(self, key):
        return self.keys.get(key)

    def hget(self, key, field):
        return self.keys.get(key, {}).get(field)

    def exists(self, key):
        return key in self.keys


def with_redis(proxy, keys):
    proxy.redis_client, proxy.worker_id = _Redis(**keys), "box:daphne"
    proxy._stop_local_stream_activity = lambda cid: proxy.client_managers.pop(cid, None)
    proxy._clean_redis_keys = lambda cid: None
    return proxy


def test_restarts_a_channel_left_without_a_stream(proxy):
    """A plugin update can swallow Dispatcharr's queued "stop the channel"."""
    dead = with_redis(proxy, {}).client_managers["c"] = _Manager()
    assert list(dispatcharr_proxy.live_stream("c")) == proxy.chunks
    assert proxy.started == ["c"] and not dead.removed


@pytest.mark.parametrize("keys", [
    {"live:channel:c:owner": "box:uwsgi", "live:worker:box:uwsgi:heartbeat": "1"},
    {"live:channel:c:metadata": {"owner": b"box:uwsgi"}, "live:worker:box:uwsgi:heartbeat": "1"}])
def test_joins_a_channel_another_worker_runs(proxy, keys):
    with_redis(proxy, keys).client_managers["c"] = _Manager()
    assert list(dispatcharr_proxy.live_stream("c")) == proxy.chunks
    assert proxy.started == []


def test_joins_a_channel_streaming_in_this_process(proxy):
    with_redis(proxy, {}).client_managers["c"] = _Manager()
    done = threading.Event()
    t = threading.Thread(target=done.wait, name="stream-c", daemon=True)
    t.start()
    assert list(dispatcharr_proxy.live_stream("c")) == proxy.chunks
    assert proxy.started == []
    done.set()
