import http.client
import json
import threading
import time

import pytest

gevent = pytest.importorskip("gevent")

from yulelog.upload import UploadApp, safe_name  # noqa: E402


@pytest.fixture
def server(tmp_path):
    from gevent import pywsgi
    changes = []
    app = UploadApp(str(tmp_path), authenticate=lambda u, p: (u, p) == ("admin", "pw"),
                    on_change=lambda: changes.append(1))
    holder = {}

    def run():
        srv = pywsgi.WSGIServer(("127.0.0.1", 0), app, log=None)
        srv.start()
        holder["port"] = srv.server_port
        holder["srv"] = srv
        while not holder.get("stop"):
            gevent.sleep(0.05)
        srv.stop()

    th = threading.Thread(target=run, daemon=True)
    th.start()
    while "port" not in holder:
        time.sleep(0.01)
    yield holder["port"], tmp_path, changes
    holder["stop"] = True
    th.join(5)


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    return r.status, r.getheader("Set-Cookie"), data


def test_login_upload_list_delete(server):
    port, tmp, changes = server
    status, _, page = req(port, "GET", "/")
    assert status == 200 and b"YuleLog videos" in page
    assert req(port, "GET", "/api/videos")[0] == 401
    assert req(port, "POST", "/api/login", json.dumps({"username": "admin", "password": "no"}))[0] == 401
    status, cookie, _ = req(port, "POST", "/api/login", json.dumps({"username": "admin", "password": "pw"}))
    assert status == 200 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    auth = {"Cookie": cookie.split(";")[0]}
    blob = b"\x00\x01video" * 500_000
    assert req(port, "PUT", "/api/videos/My%20Fire.mkv", blob, auth)[0] == 403      # no CSRF header
    status, _, data = req(port, "PUT", "/api/videos/My%20Fire.mkv", blob, {**auth, "X-YuleLog": "1"})
    assert status == 200, data
    assert (tmp / "videos" / "My Fire.mkv").read_bytes() == blob
    listing = json.loads(req(port, "GET", "/api/videos", None, auth)[2])
    assert listing["videos"] == [{"name": "My Fire.mkv", "size": len(blob)}]
    assert req(port, "PUT", "/api/videos/..%2F..%2Fescape.mp4", b"x", {**auth, "X-YuleLog": "1"})[0] == 200
    assert (tmp / "videos" / "escape.mp4").exists() and not (tmp.parent / "escape.mp4").exists()
    assert req(port, "DELETE", "/api/videos/My%20Fire.mkv", None, {**auth, "X-YuleLog": "1"})[0] == 200
    assert not (tmp / "videos" / "My Fire.mkv").exists()
    assert len(changes) == 3


def test_folders_and_special_names(server):
    port, tmp, _ = server
    _, cookie, _ = req(port, "POST", "/api/login", json.dumps({"username": "admin", "password": "pw"}))
    auth = {"Cookie": cookie.split(";")[0], "X-YuleLog": "1"}
    assert req(port, "PUT", "/api/videos/F%C3%AAte.mp4", b"x", auth)[0] == 200
    (tmp / "videos" / "NAS").mkdir()
    (tmp / "videos" / "NAS" / "fire.mp4").write_bytes(b"xy")
    (tmp / "videos" / "fire.mp4").write_bytes(b"x")
    (tmp / "videos" / "Bob's fire.mp4").write_bytes(b"x")           # copied in by hand
    listing = json.loads(req(port, "GET", "/api/videos", None, auth)[2])["videos"]
    assert [v["name"] for v in listing] == ["Bob's fire.mp4", "fire.mp4", "F\u00eate.mp4", "NAS/fire.mp4"]
    assert req(port, "DELETE", "/api/videos/NAS%2Ffire.mp4", None, auth)[0] == 404
    assert req(port, "DELETE", "/api/videos/..%2Fsecret", None, auth)[0] == 404
    assert (tmp / "videos" / "NAS" / "fire.mp4").exists() and (tmp / "videos" / "fire.mp4").exists()
    assert req(port, "DELETE", "/api/videos/Bob%27s%20fire.mp4", None, auth)[0] == 200
    assert req(port, "DELETE", "/api/videos/F%C3%AAte.mp4", None, auth)[0] == 200


def test_login_rate_limit(server):
    port, _, _ = server
    for _ in range(5):
        req(port, "POST", "/api/login", json.dumps({"username": "x", "password": "y"}))
    assert req(port, "POST", "/api/login", json.dumps({"username": "admin", "password": "pw"}))[0] == 429


def test_safe_name():
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name(".hidden") == "hidden"
    assert safe_name("Yule Log (4K) [2023].mp4") == "Yule Log (4K) [2023].mp4"
    assert safe_name("a<b>c.mp4") == "a_b_c.mp4"
