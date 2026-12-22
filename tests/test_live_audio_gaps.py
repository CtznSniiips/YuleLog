"""A provider that goes quiet and then catches up, replayed on a fake clock."""

from yulelog.engine import audio

# (seconds since the first audio arrived, seconds of audio delivered in total by then).
# From a Dispatcharr log of 2026-12-22, where 0.2.5 dropped out twice in two minutes:
# steady blocks, then two quiet spells that each end in one large burst.
STEADY = [(6.0 * i, 11.0 + 5.0 * i) for i in range(1, 12)]
LOGGED = [(0.0, 11.0), *STEADY, (68.0, 68.7), (69.74, 76.9), (75.0, 86.0), (85.0, 100.0), (100.0, 124.6),
          (128.89, 143.3), (135.0, 155.0), (145.0, 165.0)]


def replay(monkeypatch, arrivals, secs, start=None):
    """Play ``arrivals`` in real time; returns (source, seconds of silence after playback began)."""
    now = [0.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: now[0])
    if start is not None:
        monkeypatch.setattr(audio.LiveAudioSource, "START_MARGIN", start)
    src = audio.LiveAudioSource("http://unused", label="test")
    pending, got, played, silent = list(arrivals), 0.0, False, 0
    for tick in range(int(secs * 10)):
        now[0] = tick / 10
        while pending and pending[0][0] <= now[0]:
            _, total = pending.pop(0)
            for _ in range(round((total - got) * 10)):
                src.buf.put(b"\0" * audio.CHUNK_BYTES)
            got = total
            src._arrived()
        data = src.read(audio.CHUNK_BYTES)[0]
        played = played or bool(data)
        silent += played and not data
    return src, silent / 10


def test_logged_gaps_no_longer_drop_out(monkeypatch):
    src, silent = replay(monkeypatch, LOGGED, 140)
    assert (src.underruns, silent) == (0, 0)


def test_old_margin_drops_out_on_the_same_gaps(monkeypatch):
    # proves the replay really contains the gaps from the log
    src, silent = replay(monkeypatch, LOGGED, 140, start=1.0)
    assert src.underruns >= 1 and silent > 1


def test_longer_gaps_stop_after_the_buffer_has_grown(monkeypatch):
    # 20 s of audio every 20 s: more than the start margin covers
    src, _ = replay(monkeypatch, [(0.0, 6.0)] + [(20.0 * i, 6.0 + 20.0 * i) for i in range(1, 30)], 580)
    assert src.underruns == 1
