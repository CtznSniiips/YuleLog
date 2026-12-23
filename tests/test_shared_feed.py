"""The feed copy shared by all channels: request count, ETag, gzip, back-off, backup."""

import gzip
import json
import multiprocessing
import time
from http.server import BaseHTTPRequestHandler

import fakes
import pytest

from yulelog.engine import sharedfeed, stellar
from yulelog.engine.sharedfeed import SharedFeed


class _Feed(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        srv.hits.append((self.path, self.headers.get("If-None-Match")))
        assert self.headers.get("Accept-Encoding") == "gzip"
        if self.path in srv.down:
            self.send_response(503)
            for k, v in srv.down[self.path].items():
                self.send_header(k, v)
            self.end_headers()
            return
        tag = f'"{srv.title}"'
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("ETag", tag)
        self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(gzip.compress(json.dumps({"stations": {"1": {"title": srv.title + self.path}}}).encode()))


@pytest.fixture
def server():
    srv, url = fakes.serve(_Feed, hits=[], down={}, title="A")
    srv.url = url
    return srv


@pytest.fixture
def clock(monkeypatch):
    c = type("Clock", (), {"t": 1000.0})()
    monkeypatch.setattr(sharedfeed.time, "monotonic", lambda: c.t)
    monkeypatch.setattr(sharedfeed.time, "monotonic_ns", lambda: int(c.t * 1e9))
    monkeypatch.setattr(sharedfeed.random, "uniform", lambda a, b: 0.0)
    return c


def make(server, tmp_path, **kw):
    return SharedFeed(server.url + "/fresh", backup_url=server.url + "/plain", poll_secs=10,
                      directory=str(tmp_path), **kw)


def title(payload):
    return payload and payload["stations"]["1"]["title"]


def test_channels_share_one_copy_and_unchanged_is_not_downloaded(server, clock, tmp_path):
    a, b = make(server, tmp_path), make(server, tmp_path)
    assert title(a.poll()) == title(b.poll()) == "A/fresh"
    assert a.poll() is None and len(server.hits) == 1
    clock.t += 10
    assert b.poll() is None and a.poll() is None            # 304
    assert server.hits[1:] == [("/fresh", '"A"')]
    server.title = "B"
    clock.t += 10
    assert title(a.poll()) == title(b.poll()) == "B/fresh"
    assert len(server.hits) == 3


def test_backs_off_before_using_the_backup_and_returns(server, clock, tmp_path):
    feed = make(server, tmp_path)
    feed.poll()
    server.down["/fresh"] = {}
    start, log = clock.t, []
    while clock.t < start + 75:
        clock.t += 1
        n = len(server.hits)
        got = title(feed.poll())
        log += [(clock.t - start, path) for path, _ in server.hits[n:]]
    # tries at 10, then 10 and 20 s apart, and only then the plain feed
    assert log[:4] == [(10, "/fresh"), (20, "/fresh"), (40, "/fresh"), (40, "/plain")]
    assert [p for t, p in log[4:]] == ["/plain"]             # 70 s; the fresh one isn't hammered
    server.down.clear()
    clock.t += 40
    got = title(feed.poll())
    assert got == "A/fresh"


def test_retry_after_is_honoured(server, clock, tmp_path):
    server.down["/fresh"] = {"Retry-After": "300"}
    feed = make(server, tmp_path)
    feed.poll()
    clock.t += 299
    feed.poll()
    assert len(server.hits) == 1


def test_old_copy_is_not_shown_after_a_long_pause(server, clock, tmp_path):
    make(server, tmp_path).poll()
    server.down.update({"/fresh": {}, "/plain": {}})
    clock.t += 600
    assert make(server, tmp_path).poll() is None


def _channel(url, directory, secs, out):
    feed = SharedFeed(url, poll_secs=10, directory=directory)
    end, got = time.monotonic() + secs, 0
    while time.monotonic() < end:
        got += feed.poll() is not None
        time.sleep(0.02)
    out.put(got)


def test_separate_processes_make_one_request(server, tmp_path):
    out = multiprocessing.get_context("fork").Queue()
    procs = [multiprocessing.get_context("fork").Process(target=_channel, args=(server.url + "/fresh", str(tmp_path), 2, out))
             for _ in range(6)]
    for p in procs:
        p.start()
    assert [out.get(timeout=20) for _ in procs] == [1] * 6
    for p in procs:
        p.join()
    assert len(server.hits) == 1


def test_jitter_stays_within_two_seconds():
    waits = []
    for _ in range(200):
        meta = {}
        SharedFeed._schedule(meta, 10)
        waits.append(meta["next"] - time.monotonic())
    assert 7.9 < min(waits) < 9 and 11 < max(waits) <= 12


def test_free_feed_settings():
    src = stellar.StellarFeed()._shared()
    assert (src.url, src.backup_url, src.poll_secs) == (stellar.FREE_FEED, stellar.BACKUP_FEED, 10)
    assert stellar.StellarFeed(feed_url="http://x/y.json")._shared().backup_url == ""
