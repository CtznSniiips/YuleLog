"""Tiny HTTP helpers on top of urllib (no third-party dependencies)."""

import json
import socket
import zlib
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "YuleLog-Dispatcharr/1.0"


class HTTPError(Exception):
    headers = None      # the response's headers, when the server answered
    status = None


def get_bytes(url, *, headers=None, timeout=10, max_bytes=16 * 1024 * 1024, response_headers=None):
    """``response_headers``: a dict to fill with the reply's headers, names in lower case."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                data = zlib.decompressobj(31).decompress(data, max_bytes + 1)
            if response_headers is not None:
                response_headers.update((k.lower(), v) for k, v in resp.headers.items())
    except urllib.error.HTTPError as exc:
        err = HTTPError(f"HTTP {exc.code} from {_redact(url)}")
        err.status = exc.code
        err.headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
        raise err from None
    except (urllib.error.URLError, OSError, ValueError, zlib.error) as exc:
        raise HTTPError(f"{_redact(url)}: {getattr(exc, 'reason', exc)}") from None
    if len(data) > max_bytes:
        raise HTTPError(f"response from {_redact(url)} was unexpectedly large")
    return data


def get_json(url, *, headers=None, timeout=10, max_bytes=16 * 1024 * 1024, response_headers=None):
    data = get_bytes(url, headers=headers, timeout=timeout, max_bytes=max_bytes, response_headers=response_headers)
    try:
        return json.loads(data)
    except ValueError:
        raise HTTPError(f"invalid JSON from {_redact(url)}") from None


def post_json(url, payload, *, headers=None, timeout=15):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(32 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(2048).decode("utf-8", "replace")
        except Exception:
            pass
        raise HTTPError(f"HTTP {exc.code} from {_redact(url)} {detail}".strip()) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise HTTPError(f"{_redact(url)}: {getattr(exc, 'reason', exc)}") from None
    if not data:
        return None
    try:
        return json.loads(data)
    except ValueError:
        raise HTTPError(f"invalid JSON from {_redact(url)}") from None


_SECRET_PARAMS = {"p", "t", "s", "password", "token", "apikey", "api_key"}


def _redact(url):
    """Strip credentials from a URL before it reaches a log line or error."""
    try:
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        query = [(k, "***" if k.lower() in _SECRET_PARAMS else v) for k, v in query]
        netloc = parts.hostname or ""
        if parts.port:
            netloc += f":{parts.port}"
        return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, urllib.parse.urlencode(query), ""))
    except Exception:
        return "<url>"


redact = _redact


def tcp_connect(host, port, timeout=None):
    """Open a TCP connection like socket.create_connection, but through the
    socket.socket constructor so Dispatcharr's plugin sandbox can check the
    plugin's outbound_network capability (create_connection skips that)."""
    error = None
    for family, kind, proto, _name, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        sock = socket.socket(family, kind, proto)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect(addr)
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise error or OSError(f"could not resolve {host}")
