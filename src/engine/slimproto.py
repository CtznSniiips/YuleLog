"""A minimal SlimProto (Squeezebox) player.

Music Assistant streams to Squeezelite-compatible players over SlimProto: the
player opens a TCP connection to the server (port 3483), the server sends
``strm`` commands that contain an HTTP request for the audio, and the player
reports progress back with ``STAT`` messages. This module implements just
enough of the player side for a YuleLog channel to show up in Music Assistant
as a normal player and to receive its audio as PCM.
"""

import logging
import socket
import struct
import threading
import time

from .audio import BYTES_PER_SEC, CHUNK_BYTES, Decoder, PcmBuffer, silence
from .httputil import tcp_connect

log = logging.getLogger("yulelog.slimproto")

DEVICE_ID = 12               # squeezelite
CAPABILITIES = ("Model=squeezelite,ModelName=YuleLog,Firmware=yulelog,AccuratePlayPoints=1,"
                "HasDigitalOut=0,MaxSampleRate=96000,flc,pcm,mp3,ogg,aac")
STRM = struct.Struct("!cc5sBcBcBBBLHL")      # 24 bytes, then the HTTP request

# PCM codec detail codes used in strm/codc ('p' format)
_PCM_SIZE = {b"0": "s8", b"1": "s16", b"2": "s24", b"3": "s32"}
_PCM_RATE = {b"0": 11025, b"1": 22050, b"2": 32000, b"3": 44100, b"4": 48000, b"5": 8000,
             b"6": 12000, b"7": 16000, b"8": 24000, b"9": 96000, b":": 88200,
             b";": 176400, b"<": 192000, b"=": 352800, b">": 384000}


class _StreamStart:
    def __init__(self, session):
        self.session = session


class _StreamEnd:
    def __init__(self, session):
        self.session = session


class _Session:
    """One strm-s: an HTTP fetch piped through an ffmpeg decoder."""

    def __init__(self, player, httpreq, host, port, codec, autostart):
        self.player = player
        self.httpreq = httpreq
        self.host = host
        self.port = port
        self.codec = codec
        self.autostart = autostart
        self.cont = threading.Event()
        self.stop = threading.Event()
        self.bytes_received = 0
        self.sock = None
        self.decoder = None

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="slim-http").start()

    def cancel(self):
        self.stop.set()
        self.cont.set()
        for closer in (lambda: self.sock and self.sock.close(),
                       lambda: self.decoder and self.decoder.close()):
            try:
                closer()
            except Exception:
                pass

    def _input_args(self, first_bytes):
        fmt = self.codec[:1]
        if fmt == b"p" and not first_bytes.startswith(b"RIFF"):
            size = _PCM_SIZE.get(self.codec[1:2], "s16")
            rate = _PCM_RATE.get(self.codec[2:3], 44100)
            channels = int(self.codec[3:4]) if self.codec[3:4].isdigit() else 2
            endian = "le" if self.codec[4:5] == b"1" else "be"
            sample = "s8" if size == "s8" else f"{size}{endian}"
            return ["-f", sample, "-ar", str(rate), "-ac", str(channels)]
        return []

    def _run(self):
        player = self.player
        try:
            self.sock = tcp_connect(self.host, self.port, timeout=15)
            self.sock.sendall(self.httpreq)
            header = bytearray()
            while b"\r\n\r\n" not in header:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise ConnectionError("stream closed before headers")
                header += chunk
                if len(header) > 65536:
                    raise ConnectionError("oversized HTTP headers")
            head, _, body = bytes(header).partition(b"\r\n\r\n")
            player.send(b"RESP", head + b"\r\n\r\n")
            status = head.split(b"\r\n", 1)[0]
            log.info("Music Assistant stream from %s:%s: %s", self.host, self.port,
                     status.decode("latin-1", "replace"))
            if b" 200" not in status and b" 206" not in status:
                return
            if self.autostart in (b"2", b"3"):
                self.cont.wait(5)
            if self.stop.is_set():
                return
            self.decoder = Decoder(feed=True, input_args=self._input_args(body), label="ma")
            threading.Thread(target=self._pump_body, args=(body,), daemon=True,
                             name="slim-body").start()
            first = True
            while not self.stop.is_set():
                pcm = self.decoder.read(CHUNK_BYTES)
                if not pcm:
                    break
                if not player.buffer.put(pcm, marker=_StreamStart(self) if first else None,
                                         stop=self.stop):
                    return
                first = False
            if not self.stop.is_set():
                if first:
                    log.warning("Music Assistant stream had no decodable audio (%s)",
                                "; ".join(self.decoder.errors()))
                    player.stat(b"STMn")
                player.buffer.put(b"", marker=_StreamEnd(self), stop=self.stop)
                player.stat(b"STMd")       # decoder ready for the next track
        except Exception as exc:
            if not self.stop.is_set():
                log.warning("Music Assistant stream from %s:%s failed: %s", self.host, self.port, exc)
                player.stat(b"STMn")
        finally:
            try:
                self.sock and self.sock.close()
            except Exception:
                pass

    def _pump_body(self, body):
        dec = self.decoder
        try:
            if body:
                self.bytes_received += len(body)
                dec.write(body)
            while not self.stop.is_set():
                data = self.sock.recv(65536)
                if not data:
                    break
                self.bytes_received += len(data)
                if not dec.write(data):
                    break
        except Exception:
            pass
        finally:
            dec.close_input()


class SlimprotoPlayer:
    """PCM source that plays whatever a SlimProto server sends it."""

    def __init__(self, host, port=3483, *, mac="02:79:6c:00:00:01", name="YuleLog",
                 buffer_secs=8.0):
        self.host = host
        self.port = int(port or 3483)
        self.mac = mac.lower()
        self.name = name
        self.buffer = PcmBuffer(int(buffer_secs * BYTES_PER_SEC))
        self.gain = 1.0
        self.powered = True
        self.connected = False
        self._sock = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._session = None           # the newest stream being fetched
        self._playing = None           # the stream whose audio is being heard
        self._paused = False
        self._start_held = False
        self._played_bytes = 0         # of the playing stream
        self._t0 = time.monotonic()
        self._ended = False
        self.on_state = None           # optional callback(event_name)

    # ----------------------------------------------------------- lifecycle
    def start(self):
        threading.Thread(target=self._run, daemon=True, name="slimproto").start()
        return self

    def stop(self):
        self._stop.set()
        try:
            if self._sock:
                self.send(b"BYE!", b"\x00")
                self._sock.close()
        except Exception:
            pass
        if self._session:
            self._session.cancel()
        self.buffer.close()

    # ----------------------------------------------------------- PCM source
    def read(self, n):
        if self._paused or self._start_held or not self.powered:
            return silence(n), []
        data, events = self.buffer.take(n)
        for offset, marker in events:
            if isinstance(marker, _StreamStart):
                self._played_bytes = -(offset)     # count from the marker
                self._playing = marker.session
                self._ended = False
                self.stat(b"STMs")
            elif isinstance(marker, _StreamEnd):
                if marker.session is self._playing:
                    self._ended = True
        self._played_bytes += len(data)
        if self._ended and not data and len(self.buffer) == 0:
            self._ended = False
            self._playing = None
            self.stat(b"STMu")                     # end of playback
        return data, []

    def elapsed_ms(self):
        return max(0, int(self._played_bytes * 1000 / BYTES_PER_SEC)) if self._playing else 0

    # ----------------------------------------------------------- protocol
    def send(self, opcode, payload=b""):
        sock = self._sock
        if sock is None:
            return
        frame = opcode + struct.pack("!I", len(payload)) + payload
        with self._send_lock:
            try:
                sock.sendall(frame)
            except OSError:
                pass

    def stat(self, event, server_ts=0):
        session = self._session
        received = session.bytes_received if session else 0
        elapsed = self.elapsed_ms()
        payload = event + struct.pack(
            "!BBBLLLLHLLLLHLLH",
            0, 0, 0,
            self.buffer.capacity, min(len(self.buffer), self.buffer.capacity),
            received >> 32, received & 0xFFFFFFFF,
            0xFFFF,
            int((time.monotonic() - self._t0) * 1000) & 0xFFFFFFFF,
            self.buffer.capacity, min(len(self.buffer), self.buffer.capacity),
            elapsed // 1000, 0, elapsed & 0xFFFFFFFF, server_ts & 0xFFFFFFFF, 0,
        )
        self.send(b"STAT", payload)

    def _helo(self):
        mac = bytes(int(x, 16) for x in self.mac.split(":"))
        uuid = (self.mac.replace(":", "") * 3)[:32]
        payload = struct.pack("!BB6s16sHLL2s", DEVICE_ID, 0, mac, bytes.fromhex(uuid), 0, 0, 0, b"en")
        self.send(b"HELO", payload + CAPABILITIES.encode())

    def _run(self):
        backoff = 1
        while not self._stop.is_set():
            try:
                sock = tcp_connect(self.host, self.port, timeout=10)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(None)
                self._sock = sock
                self._helo()
                self.connected = True
                backoff = 1
                log.info("Connected to Music Assistant (SlimProto %s:%s) as %s",
                         self.host, self.port, self.mac)
                self._read_loop(sock)
            except OSError as exc:
                if not self._stop.is_set():
                    hint = (" (nothing is listening there: enable the Squeezelite player provider in Music "
                            "Assistant, and check its port)") if isinstance(exc, ConnectionRefusedError) else ""
                    log.warning("SlimProto connection to %s:%s failed: %s%s", self.host, self.port, exc, hint)
            finally:
                self.connected = False
                self._sock = None
            if self._stop.wait(backoff):
                break
            backoff = min(30, backoff * 2)

    def _read_loop(self, sock):
        buf = bytearray()
        while not self._stop.is_set():
            data = sock.recv(65536)
            if not data:
                raise OSError("server closed the connection")
            buf += data
            while len(buf) >= 2:
                size = struct.unpack("!H", buf[:2])[0]
                if len(buf) < 2 + size:
                    break
                frame = bytes(buf[2:2 + size])
                del buf[:2 + size]
                try:
                    self._handle(frame[:4], frame[4:])
                except Exception:
                    log.exception("SlimProto: error handling %r", frame[:4])

    def _handle(self, op, payload):
        if op == b"strm":
            self._strm(payload)
        elif op == b"cont":
            if self._session:
                self._session.cont.set()
        elif op == b"audg":
            if len(payload) >= 18:
                _old_l, _old_r, dvc, _preamp, new_l, _new_r = struct.unpack("!LLBBLL", payload[:18])
                self.gain = (new_l / 65536.0) if dvc else 1.0
        elif op == b"aude":
            if len(payload) >= 2:
                self.powered = bool(payload[1])
        elif op == b"setd":
            if payload[:1] == b"\x00":
                if len(payload) > 1:
                    self.name = payload[1:].split(b"\x00", 1)[0].decode("utf-8", "replace") or self.name
                else:
                    self.send(b"SETD", b"\x00" + self.name.encode("utf-8") + b"\x00")
        # vers, serv, codc, grfe, grfb, grfd, visu, ledc ... are not needed here

    def _strm(self, payload):
        if len(payload) < STRM.size:
            return
        (command, autostart, codec, _threshold, _spdif, _trans_dur, _trans_type, _flags,
         _out_threshold, _reserved, replay_gain, server_port, server_ip) = STRM.unpack(payload[:STRM.size])
        httpreq = payload[STRM.size:]
        if command == b"t":
            self.stat(b"STMt", server_ts=replay_gain)
        elif command == b"s":
            host = socket.inet_ntoa(struct.pack("!L", server_ip)) if server_ip else self.host
            if self._session and self._session is not self._playing:
                # replaced before it was heard
                self._session.cancel()
            session = _Session(self, httpreq, host, server_port or 9000, codec, autostart)
            self._session = session
            self._start_held = autostart in (b"0", b"2") and self._playing is None
            self.stat(b"STMc")
            session.start()
            if self._start_held:
                threading.Thread(target=self._report_buffered, args=(session,), daemon=True).start()
        elif command in (b"q", b"f"):
            for s in {self._session, self._playing} - {None}:
                s.cancel()
            self._session = None
            self._playing = None
            self.buffer.clear()
            self._ended = False
            self.stat(b"STMf")
        elif command == b"p":
            if replay_gain:   # pause for an interval (sync), then resume
                self._paused = True
                threading.Timer(replay_gain / 1000.0, self._resume_after_pause).start()
            else:
                self._paused = True
                self.stat(b"STMp")
        elif command == b"u":
            self._paused = False
            self._start_held = False
            self.stat(b"STMr")
        # 'a' (skip ahead) is only used for sync; ignored

    def _resume_after_pause(self):
        self._paused = False

    def _report_buffered(self, session):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not session.stop.is_set():
            if len(self.buffer) >= BYTES_PER_SEC:
                self.stat(b"STMl")
                return
            time.sleep(0.1)


def mac_for_slot(slot):
    """Stable, locally administered MAC per YuleLog channel slot."""
    return "02:79:6c:%02x:%02x:%02x" % (0x67, (slot >> 8) & 0xFF, slot & 0xFF)

