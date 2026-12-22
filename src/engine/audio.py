"""PCM plumbing: per-track ffmpeg decoders, a read-ahead buffer with track
markers, gapless/crossfading playlist playback, and the real-time feeder that
writes PCM into the main encoder.

All PCM in YuleLog is signed 16-bit little-endian, 48 kHz, stereo.
"""

import collections
import logging
import os
import shutil
import subprocess
import threading
import time

try:
    import numpy as np
except Exception:  # pragma: no cover - numpy ships with Dispatcharr
    np = None

SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_BYTES = 4                       # s16 * 2 channels
BYTES_PER_SEC = SAMPLE_RATE * FRAME_BYTES
CHUNK_BYTES = BYTES_PER_SEC // 10     # 100 ms

log = logging.getLogger("yulelog.audio")


def ffmpeg_bin():
    return os.environ.get("YULELOG_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe_bin():
    """ffprobe next to the ffmpeg in use, else the one on PATH."""
    if os.environ.get("YULELOG_FFPROBE"):
        return os.environ["YULELOG_FFPROBE"]
    ff = ffmpeg_bin()
    if os.path.isabs(ff):
        beside = os.path.join(os.path.dirname(ff), "ffprobe" + (".exe" if ff.lower().endswith(".exe") else ""))
        if os.path.isfile(beside):
            return beside
    return shutil.which("ffprobe") or "ffprobe"


def silence(nbytes):
    return bytes(nbytes - (nbytes % FRAME_BYTES))


def apply_gain(data, gain):
    if gain >= 0.999 or not data:
        return data
    if np is None:
        return data
    pcm = np.frombuffer(data, dtype="<i2").astype(np.float32) * max(0.0, gain)
    return np.clip(pcm, -32768, 32767).astype("<i2").tobytes()


class Decoder:
    """One ffmpeg process that turns an input (URL or fed bytes) into PCM."""

    def __init__(self, url=None, *, feed=False, input_args=(), label="track"):
        self.label = label
        cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error"]
        if not feed:
            cmd.append("-nostdin")
        if url and url.startswith(("http://", "https://")):
            cmd += ["-user_agent", "YuleLog-Dispatcharr/1.0", "-reconnect", "1",
                    "-reconnect_on_network_error", "1", "-reconnect_delay_max", "5",
                    "-rw_timeout", "20000000"]
        cmd += list(input_args)
        cmd += ["-i", "pipe:0" if feed else url,
                "-vn", "-sn", "-dn", "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE),
                "-f", "s16le", "pipe:1"]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
        )
        self._stderr = collections.deque(maxlen=8)
        threading.Thread(target=self._drain, daemon=True, name=f"dec-err-{label}").start()

    def _drain(self):
        try:
            for line in self.proc.stderr:
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self._stderr.append(text)
        except Exception:
            pass

    def read(self, n):
        try:
            return self.proc.stdout.read(n) or b""
        except (OSError, ValueError):
            return b""

    def read_exact(self, n):
        out = bytearray()
        while len(out) < n:
            chunk = self.read(n - len(out))
            if not chunk:
                break
            out += chunk
        return bytes(out)

    def write(self, data):
        try:
            self.proc.stdin.write(data)
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def close_input(self):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass

    def errors(self):
        return list(self._stderr)

    def close(self):
        self.close_input()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(2)
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                pipe.close()
            except Exception:
                pass


class PcmBuffer:
    """Bounded FIFO of PCM chunks; a chunk may carry a marker (e.g. a Track)
    that the consumer reports when it reaches that chunk."""

    def __init__(self, capacity_bytes):
        self.capacity = capacity_bytes
        self._chunks = collections.deque()   # [bytearray, marker]
        self._size = 0
        self._cond = threading.Condition()
        self.closed = False

    def __len__(self):
        with self._cond:
            return self._size

    def put(self, data, marker=None, stop=None):
        """Append data; blocks while full. Returns False once closed/stopped."""
        if not data and marker is None:
            return True
        with self._cond:
            while self._size >= self.capacity and not self.closed and not (stop and stop.is_set()):
                self._cond.wait(0.25)
            if self.closed or (stop and stop.is_set()):
                return False
            self._chunks.append([bytearray(data), marker])
            self._size += len(data)
            self._cond.notify_all()
            return True

    def take(self, n):
        """Non-blocking: up to n bytes plus [(offset, marker)] reached in them."""
        out = bytearray()
        events = []
        with self._cond:
            while self._chunks and len(out) < n:
                chunk = self._chunks[0]
                if chunk[1] is not None:
                    events.append((len(out), chunk[1]))
                    chunk[1] = None
                want = n - len(out)
                if len(chunk[0]) <= want:
                    out += chunk[0]
                    self._chunks.popleft()
                else:
                    out += chunk[0][:want]
                    del chunk[0][:want]
            self._size -= len(out)
            # zero-length marker chunks at the head are reached as well
            while self._chunks and not self._chunks[0][0]:
                if self._chunks[0][1] is not None:
                    events.append((len(out), self._chunks[0][1]))
                self._chunks.popleft()
            self._cond.notify_all()
        return bytes(out), events

    def pop_tail(self, nbytes):
        """Remove up to nbytes from the unconsumed end (for crossfades)."""
        out = bytearray()
        with self._cond:
            while self._chunks and len(out) < nbytes:
                chunk = self._chunks[-1]
                if chunk[1] is not None and len(out) + len(chunk[0]) > nbytes:
                    # never split across a track marker: stop at the marker's chunk
                    keep = len(chunk[0]) - (nbytes - len(out))
                    keep -= keep % FRAME_BYTES
                    out[:0] = chunk[0][keep:]
                    del chunk[0][keep:]
                    break
                if chunk[1] is not None:
                    break
                out[:0] = chunk[0]
                self._chunks.pop()
            self._size -= len(out)
            self._cond.notify_all()
        return bytes(out)

    def clear(self):
        with self._cond:
            self._chunks.clear()
            self._size = 0
            self._cond.notify_all()

    def close(self):
        with self._cond:
            self.closed = True
            self._cond.notify_all()


def crossfade(tail, head):
    """Equal-power crossfade of two equally long s16le stereo buffers."""
    n = min(len(tail), len(head))
    n -= n % FRAME_BYTES
    if np is None or n == 0:
        return tail + head
    a = np.frombuffer(tail[:n], dtype="<i2").astype(np.float32).reshape(-1, 2)
    b = np.frombuffer(head[:n], dtype="<i2").astype(np.float32).reshape(-1, 2)
    x = np.linspace(0.0, 1.0, len(a), dtype=np.float32)[:, None]
    mixed = a * np.cos(x * np.pi / 2) + b * np.sin(x * np.pi / 2)
    return np.clip(mixed, -32768, 32767).astype("<i2").tobytes() + tail[n:] + head[n:]


class PlaylistPlayer:
    """Decode tracks from a provider back to back into a read-ahead buffer.

    ``provider.next_track()`` returns a Track with ``stream_url`` (or None when
    nothing is available yet). Playback is gapless; with ``crossfade_secs`` the
    end of one track is blended into the start of the next.
    """

    def __init__(self, provider, *, crossfade_secs=0.0, buffer_secs=10.0, label="music"):
        self.provider = provider
        self.crossfade_bytes = int(max(0.0, min(12.0, crossfade_secs)) * BYTES_PER_SEC)
        self.crossfade_bytes -= self.crossfade_bytes % FRAME_BYTES
        cap = int(max(buffer_secs, crossfade_secs + 4) * BYTES_PER_SEC)
        self.buffer = PcmBuffer(cap)
        self.gain = 1.0
        self.label = label
        self._stop = threading.Event()
        self._decoder = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"playlist-{label}")

    def start(self):
        self._thread.start()
        return self

    def read(self, n):
        return self.buffer.take(n)

    def stop(self):
        self._stop.set()
        self.buffer.close()
        dec = self._decoder
        if dec:
            dec.close()

    def _run(self):
        failures = 0
        while not self._stop.is_set():
            try:
                track = self.provider.next_track()
            except Exception as exc:
                log.warning("%s: could not pick the next track: %s", self.label, exc)
                track = None
            if track is None or not track.stream_url:
                self._stop.wait(min(30, 2 + failures * 3))
                failures += 1
                continue
            ok = self._play(track)
            failures = 0 if ok else failures + 1
            if failures >= 5:
                log.warning("%s: %s tracks in a row failed; backing off", self.label, failures)
                self._stop.wait(min(60, failures * 5))

    def _play(self, track):
        dec = Decoder(track.stream_url, label=self.label)
        self._decoder = dec
        try:
            head = dec.read_exact(CHUNK_BYTES)
            if not head:
                log.warning("%s: no audio from %r (%s)", self.label, track.title,
                            "; ".join(dec.errors()) or "empty stream")
                return False
            log.info("%s: playing %s - %s", self.label, track.artist, track.title)
            if self.crossfade_bytes and len(self.buffer) > self.crossfade_bytes + CHUNK_BYTES:
                head += dec.read_exact(self.crossfade_bytes - len(head))
                tail = self.buffer.pop_tail(len(head))
                head = crossfade(tail, head) if tail else head
            if not self.buffer.put(head, marker=track, stop=self._stop):
                return True
            while not self._stop.is_set():
                chunk = dec.read(CHUNK_BYTES)
                if not chunk:
                    break
                if not self.buffer.put(chunk, stop=self._stop):
                    break
            return True
        finally:
            dec.close()
            self._decoder = None


class MediaClock:
    """Seconds of audio handed to the encoder; drives overlay timing."""

    def __init__(self):
        self._bytes = 0
        self._lock = threading.Lock()
        self._wall0 = time.monotonic()
        self.audio_driven = False

    def advance(self, nbytes):
        with self._lock:
            self._bytes += nbytes

    def now(self):
        if not self.audio_driven:
            return time.monotonic() - self._wall0
        with self._lock:
            return self._bytes / BYTES_PER_SEC


class AudioFeeder(threading.Thread):
    """Write PCM from a source into the encoder at real-time pace.

    The source's ``read(n)`` must not block; missing audio is replaced with
    silence so the encoder never starves. Track markers are published to the
    NowPlaying holder at the media time where they are heard.
    """

    STEP = BYTES_PER_SEC // 50          # 20 ms
    LEAD = 0.30                         # seconds written ahead of wall clock

    def __init__(self, fd, source, nowplaying, clock, stop, on_track=None):
        super().__init__(daemon=True, name="audio-feeder")
        self.fd = fd
        self.source = source
        self.nowplaying = nowplaying
        self.clock = clock
        self.stop_event = stop
        self.on_track = on_track
        clock.audio_driven = True

    def run(self):
        written = 0
        t0 = time.monotonic()
        try:
            while not self.stop_event.is_set():
                target = (time.monotonic() - t0 + self.LEAD) * BYTES_PER_SEC
                if written >= target:
                    time.sleep(min(0.02, (written - target) / BYTES_PER_SEC + 0.001))
                    continue
                data, events = self.source.read(self.STEP)
                gain = getattr(self.source, "gain", 1.0)
                if gain < 0.999:
                    data = apply_gain(data, gain)
                for offset, marker in events:
                    when = (written + offset) / BYTES_PER_SEC
                    if self.on_track:
                        self.on_track(marker, when)
                    elif hasattr(marker, "title"):
                        self.nowplaying.set(marker, when)
                if len(data) < self.STEP:
                    data += silence(self.STEP - len(data))
                view = memoryview(data)
                while view:
                    n = os.write(self.fd, view)
                    view = view[n:]
                written += len(data)
                self.clock.advance(len(data))
                if time.monotonic() - t0 > written / BYTES_PER_SEC + 5:
                    # far behind (encoder stalled): don't try to catch up in a burst
                    t0 = time.monotonic() - written / BYTES_PER_SEC
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass


class LiveAudioSource:
    """Decode a live stream (another Dispatcharr channel) to PCM in the
    background, through a jitter buffer.

    ``read`` never blocks, so the encoder starts at once and plays silence
    until the live audio arrives instead of waiting on it (which can exceed
    Dispatcharr's stream startup timeout).

    Dispatcharr hands a client its channel data in buffer-sized blocks (about
    256 KB), which for an audio-only channel is often 10 s or more of audio at
    a time. The buffer keeps everything it receives and plays it at real time.
    Playback starts START_MARGIN seconds after audio first arrives, so a late
    block has that much longer to turn up. Providers can also send nothing for
    10 s or more and then catch up in one burst, which a small margin does not
    cover. If the buffer still runs dry, it waits for audio again plus
    ``margin``, which grows each time; the silence it adds becomes permanent
    headroom, so dropouts stop after the first one or two. Audio is only
    discarded past MAX_SECS (a source running fast for hours)."""

    START_MARGIN = 5.0
    REFILL_MARGIN = 3.0
    MAX_MARGIN = 10.0
    MAX_SECS = 120.0

    def __init__(self, url, label="live"):
        self.url = url
        self.label = label
        self.buf = PcmBuffer(BYTES_PER_SEC * int(self.MAX_SECS + 60))
        self._stop = threading.Event()
        self._decoder = None
        self._lock = threading.Lock()
        self.margin = self.START_MARGIN
        self._playing = False
        self._ready_at = None       # when playback may (re)start once audio is buffered
        self.underruns = 0

    def start(self):
        threading.Thread(target=self._run, daemon=True, name=f"live-{self.label}").start()
        return self

    def buffered_secs(self):
        return len(self.buf) / BYTES_PER_SEC

    def read(self, n):
        with self._lock:
            have = len(self.buf)
            if not self._playing:
                if not have or self._ready_at is None or time.monotonic() < self._ready_at:
                    return b"", []
                self._playing = True
                log.info("%s: live audio playing (%.1fs buffered)", self.label, have / BYTES_PER_SEC)
            if have < n:
                self._playing = False
                self._ready_at = None
                self.underruns += 1
                self.margin = (self.REFILL_MARGIN if self.underruns == 1
                               else min(self.MAX_MARGIN, self.margin * 1.5))
                log.info("%s: live audio ran dry; adding %.1fs of buffer", self.label, self.margin)
                return self.buf.take(have - have % FRAME_BYTES)
        return self.buf.take(n)

    def stop(self):
        self._stop.set()
        self.buf.close()
        dec = self._decoder
        if dec is not None:
            dec.close()

    def _arrived(self):
        with self._lock:
            if not self._playing and self._ready_at is None:
                self._ready_at = time.monotonic() + self.margin
            excess = len(self.buf) - int(BYTES_PER_SEC * self.MAX_SECS)
            if excess > 0:
                self.buf.take(excess - excess % FRAME_BYTES)

    def _run(self):
        while not self._stop.is_set():
            self._decoder = dec = Decoder(self.url, label=self.label, input_args=(
                "-analyzeduration", "1000000", "-probesize", "500000", "-fflags", "+genpts+discardcorrupt"))
            got = 0
            try:
                while not self._stop.is_set():
                    data = dec.read(CHUNK_BYTES)
                    if not data:
                        break
                    got += len(data)
                    if not self.buf.put(data, stop=self._stop):
                        break
                    self._arrived()
            finally:
                dec.close()
            if self._stop.is_set():
                break
            log.warning("%s: live audio ended (%ss decoded), reconnecting: %s", self.label,
                        got // BYTES_PER_SEC, "; ".join(dec.errors()[-2:]) or "no error")
            self._stop.wait(1.0 if got else 2.0)
