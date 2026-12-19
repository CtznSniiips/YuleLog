"""Now-playing overlay: renders a panel with Pillow and streams it to the
encoder as raw RGBA frames at a low frame rate."""

import io
import logging
import os
import threading
import time
from collections import OrderedDict

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import httputil

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

log = logging.getLogger("yulelog.overlay")

FPS = 5            # default for callers that don't pass the video's frame rate
MAX_FPS = 30       # one overlay frame per video frame, up to this
FADE_SECS = 0.8


def overlay_fps(video_fps):
    """Overlay frame rate for a channel: the video's own, capped at MAX_FPS, so
    fades change on every frame instead of in a few visible steps."""
    try:
        v = int(video_fps)
    except (TypeError, ValueError):
        v = 0
    return min(MAX_FPS, v) if v > 0 else MAX_FPS


def _ease(x):
    """Smoothstep: fades start and finish gently instead of snapping."""
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)
_FONT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")

POSITIONS = ("bottom_left", "bottom_right", "top_left", "top_right", "bottom_center")
SIZES = {"small": 0.8, "medium": 1.0, "large": 1.25}

GOLD = (236, 186, 96, 255)
WHITE = (255, 255, 255, 255)


def _font(weight, size):
    name = {"regular": "Inter-Regular.otf", "semibold": "Inter-SemiBold.otf",
            "bold": "Inter-Bold.otf"}[weight]
    try:
        return ImageFont.truetype(os.path.join(_FONT_DIR, name), size)
    except OSError:
        return ImageFont.load_default(size)


def _even(v):
    v = int(round(v))
    return v + (v & 1)


class PanelGeometry:
    def __init__(self, out_w, out_h, position="top_left", size="medium"):
        s = out_h / 1080.0 * SIZES.get(size, 1.0)
        self.scale = s
        self.w = _even(min(out_w * 0.9, 720 * s))
        self.h = _even(176 * s)
        mx, my = out_w * 0.045, out_h * 0.065
        if position.endswith("right"):
            x = out_w - mx - self.w
        elif position.endswith("center"):
            x = (out_w - self.w) / 2
        else:
            x = mx
        y = my if position.startswith("top") else out_h - my - self.h
        self.x = max(0, min(_even(x), out_w - self.w))
        self.y = max(0, min(_even(y), out_h - self.h))


class ArtCache:
    """Downloads album art in the background, keeps the last few in memory."""

    def __init__(self, size_px):
        self.size = size_px
        self._cache = OrderedDict()
        self._pending = set()
        self._lock = threading.Lock()
        self.on_ready = None

    def get(self, url, headers=None):
        if not url:
            return None
        with self._lock:
            if url in self._cache:
                self._cache.move_to_end(url)
                return self._cache[url]
            if url in self._pending:
                return None
            self._pending.add(url)
        threading.Thread(target=self._fetch, args=(url, headers or {}), daemon=True).start()
        return None

    def _fetch(self, url, headers):
        img = False
        try:
            data = httputil.get_bytes(url, headers=headers, timeout=10, max_bytes=12 * 1024 * 1024)
            im = Image.open(io.BytesIO(data))
            im = ImageOps.exif_transpose(im).convert("RGB")
            img = ImageOps.fit(im, (self.size, self.size), Image.LANCZOS)
        except Exception as exc:
            log.debug("album art unavailable: %s", exc)
        with self._lock:
            self._pending.discard(url)
            self._cache[url] = img
            while len(self._cache) > 24:
                self._cache.popitem(last=False)
        if self.on_ready:
            self.on_ready()


def _fit(draw, text, font, width):
    if not text:
        return ""
    if draw.textlength(text, font=font) <= width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid].rstrip() + ell, font=font) <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ell


def _rounded_mask(size, radius):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


class PanelRenderer:
    def __init__(self, geometry, show_art=True):
        self.g = geometry
        s = geometry.scale
        self.show_art = show_art
        self.pad = int(16 * s)
        self.art = int(geometry.h - 2 * self.pad)
        self.f_eyebrow = _font("semibold", max(10, int(17 * s)))
        self.f_title = _font("semibold", max(12, int(33 * s)))
        self.f_artist = _font("regular", max(11, int(25 * s)))
        self.f_album = _font("regular", max(10, int(21 * s)))
        self._art_mask = _rounded_mask((self.art, self.art), int(10 * s))

    def render(self, track, art_image=None, progress=None):
        g, s, pad = self.g, self.g.scale, self.pad
        img = Image.new("RGBA", (g.w, g.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, g.w - 1, g.h - 1), radius=int(20 * s), fill=(14, 11, 16, 196),
                            outline=(255, 255, 255, 34), width=max(1, int(1.5 * s)))
        x = pad
        if self.show_art:
            if art_image:
                img.paste(art_image.convert("RGBA"), (pad, pad), self._art_mask)
            else:
                self._placeholder(img, pad, pad)
            x = pad + self.art + int(20 * s)
        width = g.w - x - pad
        eyebrow = "NOW PLAYING" + (f"  ·  {track.source_label.upper()}" if track.source_label else "")
        y = pad + int(2 * s)
        d.text((x, y), _fit(d, eyebrow, self.f_eyebrow, width), font=self.f_eyebrow, fill=GOLD)
        y += int(30 * s)
        d.text((x, y), _fit(d, track.title or track.artist, self.f_title, width), font=self.f_title, fill=WHITE)
        y += int(43 * s)
        if track.artist and track.title:
            d.text((x, y), _fit(d, track.artist, self.f_artist, width), font=self.f_artist,
                   fill=(255, 255, 255, 222))
        y += int(33 * s)
        album = track.album
        if track.year and album:
            album = f"{album}  ·  {track.year}"
        if album:
            d.text((x, y), _fit(d, album, self.f_album, width), font=self.f_album,
                   fill=(255, 255, 255, 150))
        if progress is not None:
            bar_y = g.h - pad - int(3 * s)
            d.rounded_rectangle((x, bar_y, x + width, bar_y + int(4 * s)), radius=int(2 * s),
                                fill=(255, 255, 255, 46))
            filled = int(width * max(0.0, min(1.0, progress)))
            if filled > 2:
                d.rounded_rectangle((x, bar_y, x + filled, bar_y + int(4 * s)), radius=int(2 * s), fill=GOLD)
        return img

    def _placeholder(self, img, x0, y0):
        n = self.art
        tile = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        d = ImageDraw.Draw(tile)
        for i in range(n):  # warm vertical gradient
            t = i / max(1, n - 1)
            d.line((0, i, n, i), fill=(int(120 - 60 * t), int(36 - 16 * t), int(30 - 10 * t), 255))
        c = n / 2
        for r, col in ((0.40, (24, 18, 20, 255)), (0.36, (34, 26, 28, 255)), (0.13, (236, 186, 96, 255)),
                       (0.035, (24, 18, 20, 255))):
            d.ellipse((c - n * r, c - n * r, c + n * r, c + n * r), fill=col)
        img.paste(tile, (x0, y0), self._art_mask)


class OverlayController:
    """Decides what the overlay shows at a given media time."""

    def __init__(self, mode="always", show_secs=12, repeat_mins=0):
        self.mode = mode
        self.show_secs = max(3, float(show_secs or 12))
        self.repeat = max(0.0, float(repeat_mins or 0)) * 60

    def alpha(self, track, started, now):
        if self.mode == "off" or track is None or track.is_empty():
            return 0.0
        if self.mode == "always":
            return _ease((now - started) / FADE_SECS + 1.0)
        since = now - started
        if since < 0:
            return 0.0
        if self.repeat and since >= self.repeat:
            since %= self.repeat     # show again every `repeat` seconds while it plays
        fade_in = _ease(since / FADE_SECS)
        fade_out = _ease((self.show_secs - since) / FADE_SECS)
        return min(fade_in, fade_out)


class OverlayWriter(threading.Thread):
    """Writes RGBA frames for the panel into the encoder's overlay pipe."""

    def __init__(self, fd, geometry, nowplaying, clock, stop, *, mode="always", show_secs=12,
                 repeat_mins=0, show_art=True, show_progress=True, fps=FPS):
        super().__init__(daemon=True, name="overlay")
        self.fd = fd
        self.fps = max(1, int(fps or FPS))
        self.g = geometry
        self.nowplaying = nowplaying
        self.clock = clock
        self.stop_event = stop
        self.controller = OverlayController(mode, show_secs, repeat_mins)
        self.renderer = PanelRenderer(geometry, show_art)
        self.show_art = show_art
        self.show_progress = show_progress
        self.arts = ArtCache(self.renderer.art)
        self._dirty = threading.Event()
        self.arts.on_ready = self._dirty.set
        self._blank = bytes(geometry.w * geometry.h * 4)

    def _frame(self, t, cache):
        track, started, offset, version = self.nowplaying.snapshot()
        alpha = self.controller.alpha(track, started, t)
        if alpha <= 0.0:
            return self._blank
        art = self.arts.get(track.art_url, track.art_headers) if self.show_art else None
        progress = None
        if self.show_progress and track.duration:
            progress = (t - started + offset) / track.duration
            progress = round(max(0.0, min(1.0, progress)) * 200) / 200   # re-render ~every 0.5%
        key = (version, bool(art), progress)
        if cache.get("key") != key:
            img = self.renderer.render(track, art or None, progress)
            cache["key"] = key
            cache["rgba"] = img.tobytes()
            cache["faded"] = (None, None)
        if alpha >= 0.999:
            return cache["rgba"]
        # exact opacity for this frame (only computed while fading; the last
        # result is reused while it doesn't change)
        level = max(1, round(alpha * 255))
        if cache["faded"][0] == level:
            return cache["faded"][1]
        if np is not None:
            if cache.get("alpha_src") is None or cache.get("alpha_key") != cache["key"]:
                arr = np.frombuffer(cache["rgba"], dtype=np.uint8).reshape(-1, 4)
                cache["alpha_src"] = arr[:, 3].astype(np.uint16)
                cache["alpha_key"] = cache["key"]
            out = np.frombuffer(cache["rgba"], dtype=np.uint8).reshape(-1, 4).copy()
            out[:, 3] = (cache["alpha_src"] * level + 127) // 255
            faded = out.tobytes()
        else:
            img = Image.frombytes("RGBA", (self.g.w, self.g.h), cache["rgba"])
            img.putalpha(img.getchannel("A").point(lambda a: (a * level + 127) // 255))
            faded = img.tobytes()
        cache["faded"] = (level, faded)
        return faded

    def run(self):
        cache = {}
        k = 0
        try:
            while not self.stop_event.is_set():
                t = k / self.fps
                # stay within half a second of the audio so overlay and sound agree
                while not self.stop_event.is_set() and self.clock.now() + 0.5 < t:
                    time.sleep(0.02)
                data = self._frame(t, cache)
                view = memoryview(data)
                while view:
                    n = os.write(self.fd, view)
                    view = view[n:]
                k += 1
        except (BrokenPipeError, OSError):
            pass
        except Exception:
            log.exception("overlay writer failed")
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass
