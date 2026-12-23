"""Reading a channel from Dispatcharr's own stream address, so others can share it."""

import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from test_channel_reconnect import _Manager, proxy, with_redis  # noqa: F401  (fixture)

from yulelog import dispatcharr_proxy, server


@pytest.fixture
def dispatcharr(monkeypatch):
    """Dispatcharr's web worker: answers HEAD as told."""
    said = types.SimpleNamespace(status=200, kind="video/mp2t", asked=[])

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_HEAD(self):
            said.asked.append(self.path)
            self.send_response(said.status)
            self.send_header("Content-Type", said.kind)
            self.end_headers()
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(dispatcharr_proxy, "STREAM_PORT", srv.server_port)
    yield said
    srv.shutdown()


def test_uses_the_stream_address(proxy, dispatcharr):  # noqa: F811
    url, reason = dispatcharr_proxy.shared_stream_url("c")
    assert url.endswith("/proxy/ts/stream/c?output_format=mpegts") and reason == ""
    assert proxy.started == [] and dispatcharr.asked == ["/proxy/ts/stream/c?output_format=mpegts"]


@pytest.mark.parametrize("status, kind, why", [
    (403, "application/json", "Network Access"), (404, "text/html", "HTTP 404"), (405, "text/html", "HTTP 405"),
    (200, "application/octet-stream", "octet-stream")])      # the last is a Redirect stream profile
def test_falls_back_with_a_reason(proxy, dispatcharr, status, kind, why):  # noqa: F811
    dispatcharr.status, dispatcharr.kind = status, kind
    url, reason = dispatcharr_proxy.shared_stream_url("c")
    assert url is None and why in reason


def test_unreachable(proxy, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dispatcharr_proxy, "STREAM_PORT", 1)
    assert "can't be reached" in dispatcharr_proxy.shared_stream_url("c")[1]


def test_channel_already_running_in_here(proxy, dispatcharr):  # noqa: F811
    """e.g. opened by a YuleLog version that didn't use the stream address."""
    with_redis(proxy, {}).client_managers["c"] = _Manager()
    t = threading.Thread(target=(done := threading.Event()).wait, name="stream-c", daemon=True)
    t.start()
    assert dispatcharr_proxy.shared_stream_url("c") == (None, "")
    done.set()
    t.join()
    assert dispatcharr_proxy.shared_stream_url("c")[0]           # nothing runs it any more
    assert "c" not in proxy.client_managers


def _ask(monkeypatch, tmp_path, answer):
    monkeypatch.setattr(dispatcharr_proxy, "resolve_channel_uuid", lambda v: "c")
    monkeypatch.setattr(dispatcharr_proxy, "shared_stream_url", lambda c: answer)
    monkeypatch.setattr(dispatcharr_proxy, "live_stream", lambda c: (b for b in [b"G"]))
    srv = server.YuleLogServer(0, data_dir=str(tmp_path), get_settings=dict)
    srv.tokens["tk"] = set()
    got = {}
    body = srv._serve_realsrc("7", "tk", lambda status, headers: got.update(status=status, **dict(headers)))
    return got, b"".join(body)


def test_worker_is_redirected(monkeypatch, tmp_path):
    got, _ = _ask(monkeypatch, tmp_path, ("http://127.0.0.1:5656/x", ""))
    assert got["status"].startswith("302") and got["Location"] == "http://127.0.0.1:5656/x"


def test_worker_gets_the_private_stream_and_the_log_says_why(monkeypatch, tmp_path, caplog):
    got, body = _ask(monkeypatch, tmp_path, (None, "it said no"))
    assert got["status"].startswith("200") and body == b"G" and "it said no" in caplog.text


@pytest.mark.parametrize("status, expect, result", [
    (200, "other players can use it at the same time", "ok"), (403, "Network Access", "partial")])
def test_test_connections_reports_sharing(dispatcharr, monkeypatch, tmp_path, status, expect, result):
    import yulelog

    dispatcharr.status = status
    monkeypatch.setattr(dispatcharr_proxy, "resolve_channel_uuid", lambda v: "c")
    monkeypatch.setattr(dispatcharr_proxy, "channel_names", lambda ids: {"7": "Holly"})
    srv = server.YuleLogServer(0, data_dir=str(tmp_path), get_settings=dict)

    class Relay(BaseHTTPRequestHandler):            # YuleLog's server, without its gevent loop
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b"".join(srv.wsgi_app({"PATH_INFO": self.path, "REMOTE_ADDR": "127.0.0.1"}, lambda *a: None))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
    relay = HTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    settings = {"server_port": relay.server_port, "ch1_audio": "channel", "ch1_audio_channel": "7", "ch1_sxm": "off",
                "ch1_video": "channel", "ch1_video_channel": "7"}
    out = yulelog.Plugin().run("test_sources", {}, {"settings": settings})
    assert out["status"] == result and out["message"].count("Holly") == 1 and expect in out["message"]
    assert len(dispatcharr.asked) == 1
    relay.shutdown()
    relay.server_close()
    out = yulelog.Plugin().run("test_sources", {}, {"settings": settings})       # server not running: say nothing
    assert "Holly" not in out["message"]
