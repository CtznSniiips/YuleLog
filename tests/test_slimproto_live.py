"""SlimProto player against the real aioslimproto server (the library Music
Assistant uses). Skipped when aioslimproto is not installed."""

import asyncio
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

aioslimproto = pytest.importorskip("aioslimproto")
np = pytest.importorskip("numpy")

import fakes  # noqa: E402
from engine.audio import BYTES_PER_SEC  # noqa: E402
from engine.slimproto import SlimprotoPlayer  # noqa: E402


def test_plays_and_enqueues_gaplessly():
    from aioslimproto import SlimServer
    from aioslimproto.models import EventType

    fakes.make_media()
    routes = {f"/{n}.flac": open(os.path.join(fakes.MEDIA, f"{n}.flac"), "rb").read() for n in ("s1", "s2")}
    _srv, base = fakes.static(routes)
    port = 34831
    events = []
    pcm = bytearray()
    names = []

    async def main():
        server = SlimServer(cli_port=None, cli_port_json=None, control_port=port,
                            initial_power=lambda c: _true())
        enqueued = {"done": False}

        async def on_event(evt):
            events.append(evt.type)
            client = server.get_player(evt.player_id)
            if evt.type == EventType.PLAYER_CONNECTED:
                await client.power(True)
                await client.play_url(f"{base}/s1.flac", mime_type="audio/flac")
            elif evt.type == EventType.PLAYER_DECODER_READY and not enqueued["done"]:
                enqueued["done"] = True
                await client.play_url(f"{base}/s2.flac", mime_type="audio/flac", enqueue=True)
            elif evt.type == EventType.PLAYER_NAME_RECEIVED:
                names.append(evt.data)

        server.subscribe(on_event)
        await server.start()
        player = SlimprotoPlayer("127.0.0.1", port, mac="02:79:6c:67:00:09", name="YuleLog Test").start()
        stop = threading.Event()

        def consume():
            t0 = time.monotonic()
            got = 0
            while not stop.is_set():
                target = (time.monotonic() - t0) * BYTES_PER_SEC
                if got >= target:
                    time.sleep(0.01)
                    continue
                data, _ = player.read(3840)
                data += bytes(3840 - len(data))
                pcm.extend(data)
                got += len(data)

        th = threading.Thread(target=consume, daemon=True)
        th.start()
        await asyncio.sleep(16)
        clients = server.players
        elapsed = clients[0].elapsed_seconds if clients else None
        stop.set()
        player.stop()
        await server.stop()
        return elapsed

    async def _true():
        return True

    elapsed = asyncio.run(main())
    assert EventType.PLAYER_CONNECTED in events
    assert names and names[0] == "YuleLog Test"
    a = np.frombuffer(bytes(pcm), dtype="<i2").reshape(-1, 2)[:, 0].astype(float)
    sr = 48000

    def dominant(sec):
        seg = a[int(sec * sr):int(sec * sr) + sr // 2]
        sp = np.abs(np.fft.rfft(seg))
        return np.argmax(sp) * sr / len(seg)

    first = next(i for i in range(len(a)) if abs(a[i]) > 500) / sr
    assert first < 3.0, "playback should start promptly"
    assert abs(dominant(first + 2) - 440) < 5
    assert abs(dominant(first + 8) - 660) < 5
    # no gap between the two tracks
    rms = [np.sqrt((a[i:i + 2400] ** 2).mean()) for i in range(int(first * sr), int((first + 11.5) * sr), 2400)]
    assert min(rms) > 1000, "gap or dropout between enqueued tracks"
    assert elapsed is not None
