"""The now-playing panel fades in and out smoothly: one overlay frame per video
frame (up to 30 fps) with eased, unquantized opacity, instead of a few
visible steps."""

import os
import threading

from yulelog.engine import overlay
from yulelog.engine.nowplaying import NowPlaying, Track


class _Clock:
    def now(self):
        return 1e9          # never hold the writer back


def _alphas(fps, secs, show_secs=3.0):
    g = overlay.PanelGeometry(640, 360, "top_left", "small")
    np_ = NowPlaying()
    np_.set(Track(title="Silent Night", artist="Bing Crosby"), 0.0)
    r, w = os.pipe()
    stop = threading.Event()
    kwargs = {"fps": fps} if fps else {}
    writer = overlay.OverlayWriter(w, g, np_, _Clock(), stop, mode="track", show_secs=show_secs,
                                   show_art=False, show_progress=False, **kwargs)
    rate = fps or overlay.FPS
    frame = g.w * g.h * 4
    writer.start()
    out = []
    with os.fdopen(r, "rb") as fh:
        for _ in range(int(secs * rate)):
            data = fh.read(frame)
            out.append(max(data[3::4]))         # the panel's peak opacity in this frame
        stop.set()
    writer.join(5)
    return rate, out


def test_fade_is_smooth_at_the_video_frame_rate():
    rate, a = _alphas(30, 4.5, show_secs=3.0)
    peak = max(a)
    fade_in, fade_out = a[: int(rate * 1.0)], a[int(rate * 2.0): int(rate * 3.5)]
    # every frame of the fade is a new, larger (or smaller) step
    assert len(set(v for v in fade_in if 0 < v < peak)) >= 0.6 * rate * overlay.FADE_SECS
    assert len(set(v for v in fade_out if 0 < v < peak)) >= 0.6 * rate * overlay.FADE_SECS
    assert all(b >= a_ for a_, b in zip(fade_in, fade_in[1:]))           # monotonic in
    assert all(b <= a_ for a_, b in zip(fade_out, fade_out[1:]))         # monotonic out
    # eased: the first and last steps are gentler than the middle ones
    steps = [b - a_ for a_, b in zip(fade_out, fade_out[1:]) if b != a_]
    assert abs(steps[0]) < max(abs(s) for s in steps) and abs(steps[-1]) < max(abs(s) for s in steps)
    assert a[-1] == 0 and peak > 200


def test_frame_rate_is_capped():
    assert overlay.overlay_fps(25) == 25 and overlay.overlay_fps(60) == 30 and overlay.overlay_fps(0) == 30
