"""Static layers of the YuleLog hearth (original artwork, MIT).

Draws the brick surround, firebox, hearth stone, grate, logs, coal bed and,
optionally, a holiday mantel, then writes raw float32 layers that
render_hearth.c animates (fire, firelight, embers, twinkle lights, bloom).

    python3 hearth_scene.py OUTDIR [--width 1920 --height 1080 --holiday]

Layers (little-endian float32, row major, W x H):
    albedo.f32   3 ch   scene colour before firelight
    light.f32    1 ch   how much firelight each pixel receives
    back.f32     4 ch   logs behind the flames (rgb + alpha)
    front.f32    4 ch   grate and logs in front of the flames (rgb + alpha)
    rim.f32      1 ch   extra light on log surfaces facing the fire
    ember.f32    1 ch   glowing cracks and coals
    bulbs.txt           x y r g b phase  (holiday lights)
"""

import argparse
import math
import os

import cairocffi as cairo
import numpy as np
from scipy import ndimage

rng = np.random.default_rng(1224)


# ------------------------------------------------------------------ helpers
def fbm(h, w, scale, octaves=5, seed=0, aspect=1.0):
    """Smooth fractal noise in [-1, 1] (static textures only)."""
    r = np.random.default_rng(seed)
    out = np.zeros((h, w), np.float32)
    amp, total = 1.0, 0.0
    s = scale
    for _ in range(octaves):
        gh, gw = max(2, int(h / s) + 3), max(2, int(w / (s * aspect)) + 3)
        grid = r.standard_normal((gh, gw)).astype(np.float32)
        up = ndimage.zoom(grid, (h / (gh - 3), w / (gw - 3)), order=3)[:h, :w]
        out += amp * up
        total += amp
        amp *= 0.5
        s /= 2
    out /= total
    return np.clip(out / 1.6, -1, 1)


def surface(w, h):
    return cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)


def to_rgba(surf):
    """Cairo ARGB32 (premultiplied BGRA) -> float RGBA, straight alpha."""
    w, h = surf.get_width(), surf.get_height()
    buf = np.frombuffer(surf.get_data(), np.uint8).reshape(h, surf.get_stride() // 4, 4)[:, :w]
    a = buf[..., 3].astype(np.float32) / 255
    rgb = buf[..., [2, 1, 0]].astype(np.float32) / 255
    rgb = np.where(a[..., None] > 0, rgb / np.maximum(a[..., None], 1e-4), 0)
    return np.dstack([np.clip(rgb, 0, 1), a])


def mask(w, h, draw):
    s = surface(w, h)
    c = cairo.Context(s)
    c.set_source_rgba(1, 1, 1, 1)
    draw(c)
    return to_rgba(s)[..., 3]


def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


# ------------------------------------------------------------------ scene
def build(W, H, holiday):
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    S = H / 1080.0

    # geometry
    ox0, ox1 = 0.255 * W, 0.745 * W           # opening
    oy0, oy1 = 0.355 * H, 0.835 * H
    arch = 0.07 * H
    bx0, bx1 = 0.335 * W, 0.665 * W           # firebox back wall
    by0, by1 = 0.40 * H, 0.745 * H
    mantel_y0, mantel_y1 = 0.215 * H, 0.275 * H
    cx = W / 2

    def opening_path(c, inset=0.0):
        c.move_to(ox0 + inset, oy1)
        c.line_to(ox0 + inset, oy0 + arch)
        c.curve_to(ox0 + inset, oy0 - arch * 0.25 + inset, ox1 - inset, oy0 - arch * 0.25 + inset,
                   ox1 - inset, oy0 + arch)
        c.line_to(ox1 - inset, oy1)
        c.close_path()

    opening = mask(W, H, lambda c: (opening_path(c), c.fill()))

    # ---- brick wall
    bh, bw = 30 * S, 72 * S
    row = np.floor(yy / bh)
    off = np.where(row % 2 == 1, bw / 2, 0)
    col = np.floor((xx + off) / bw)
    fx = (xx + off) - col * bw
    fy = yy - row * bh
    edge = np.minimum(np.minimum(fx, bw - fx), np.minimum(fy, bh - fy))
    mortar = smooth(1.2 * S, 3.4 * S, edge)
    h = ((row * 73856093).astype(np.int64) ^ (col * 19349663).astype(np.int64)) & 0xFFFF
    tint = (h % 997) / 997.0
    tint2 = (h % 613) / 613.0
    grain = fbm(H, W, 18 * S, 4, seed=3)
    blot = fbm(H, W, 140 * S, 3, seed=4)
    bevel = smooth(0, 6 * S, fy) * 0.12 - smooth(bh - 6 * S, bh, fy) * 0.18   # lit top edge, shaded bottom
    br = 0.46 + 0.14 * tint + 0.06 * grain + 0.05 * blot + bevel
    bg = 0.21 + 0.06 * tint + 0.10 * tint2 * 0.4 + 0.03 * grain + bevel * 0.6
    bb = 0.15 + 0.04 * tint + 0.025 * grain + bevel * 0.4
    mort = 0.52 + 0.06 * grain
    wall = np.dstack([br * mortar + mort * (1 - mortar),
                      bg * mortar + (mort - 0.04) * (1 - mortar),
                      bb * mortar + (mort - 0.08) * (1 - mortar)])

    # soot above the opening
    soot = np.exp(-((xx - cx) / (0.18 * W)) ** 2) * smooth(oy0 + 0.02 * H, oy0 - 0.16 * H, yy) * \
        smooth(mantel_y1, oy0 - 0.05 * H, yy)
    wall *= (1 - 0.55 * soot)[..., None]
    albedo = wall.copy()

    # ---- arch ring (voussoirs): radial bricks around the opening top
    ring = mask(W, H, lambda c: (opening_path(c, -26 * S), c.fill())) - opening
    ring = np.clip(ring, 0, 1) * (yy < oy0 + arch + 20 * S)
    ang = np.arctan2(yy - (oy0 + arch * 3.5), xx - cx)
    seg = np.abs(((ang * 38 / math.pi) % 1.0) - 0.5)
    vous = smooth(0.42, 0.47, seg)
    ringcol = np.dstack([0.50 + 0.05 * grain, 0.24 + 0.03 * grain, 0.17 + 0.02 * grain]) * (1 - 0.6 * vous[..., None])
    albedo = albedo * (1 - ring[..., None]) + ringcol * ring[..., None]

    # ---- firebox interior: back wall, angled sides, floor (fire brick, sooty)
    inside = opening
    # fire brick pattern (smaller, running bond) on the back wall, stretched on the sides
    fb_h = 24 * S
    u = np.where(xx < bx0, (xx - ox0) / (bx0 - ox0), np.where(xx > bx1, (ox1 - xx) / (ox1 - bx1), 1.0))
    side = (xx < bx0) | (xx > bx1)
    # perspective: on side walls rows converge towards the back
    yb = np.where(side, by0 + (yy - by0) * (0.75 + 0.25 * (1 - u)), yy)
    frow = np.floor(yb / fb_h)
    foff = np.where(frow % 2 == 1, fb_h * 1.1, 0)
    fcol = np.floor((xx + foff) / (fb_h * 2.2))
    ffx = (xx + foff) - fcol * fb_h * 2.2
    ffy = yb - frow * fb_h
    fedge = np.minimum(np.minimum(ffx, fb_h * 2.2 - ffx), np.minimum(ffy, fb_h - ffy))
    fm = smooth(1.0 * S, 2.6 * S, fedge)
    ftint = (((frow * 31 + fcol * 17).astype(np.int64)) % 7) / 7.0
    fire_r = (0.36 + 0.06 * ftint) * fm + 0.26 * (1 - fm)
    fire_g = (0.19 + 0.03 * ftint) * fm + 0.17 * (1 - fm)
    fire_b = (0.13 + 0.02 * ftint) * fm + 0.13 * (1 - fm)
    sootv = smooth(by1, by0 - 0.06 * H, yy) * 0.85 + 0.1
    sootv = np.clip(sootv + 0.25 * fbm(H, W, 60 * S, 3, seed=8), 0, 1)
    inner = np.dstack([fire_r, fire_g, fire_b]) * (1 - 0.82 * sootv)[..., None]
    shade = np.where(side, 0.55 + 0.25 * u, 1.0)            # side walls a little darker
    inner *= shade[..., None]
    floor = (yy > by1 + (np.abs(xx - cx) / (W * 0.25)) * (oy1 - by1) * 0.0) & (yy > by1)
    floorcol = np.dstack([0.20 + 0.04 * grain, 0.16 + 0.03 * grain, 0.14 + 0.03 * grain])
    inner = np.where(floor[..., None], floorcol, inner)
    albedo = albedo * (1 - inside[..., None]) + inner * inside[..., None]

    # ---- hearth stone slab
    slab_y = oy1
    slab = (yy >= slab_y).astype(np.float32)
    stone = fbm(H, W, 90 * S, 5, seed=11, aspect=2.5)
    joints = np.abs(((xx - cx) / (W / 5.0)) % 1.0 - 0.5) > 0.4985
    slabcol = np.dstack([0.40 + 0.08 * stone, 0.37 + 0.07 * stone, 0.35 + 0.07 * stone])
    slabcol *= np.where(joints, 0.55, 1.0)[..., None]
    lip = smooth(slab_y + 10 * S, slab_y, yy) * 0.35
    slabcol = slabcol + lip[..., None]
    albedo = albedo * (1 - slab[..., None]) + slabcol * slab[..., None]

    # ---- mantel
    mant = mask(W, H, lambda c: (c.rectangle(0.13 * W, mantel_y0, 0.74 * W, mantel_y1 - mantel_y0), c.fill()))
    wood = fbm(H, W, 6 * S, 4, seed=21, aspect=14)
    knots = fbm(H, W, 40 * S, 2, seed=22)
    face = smooth(mantel_y0 + 14 * S, mantel_y0 + 18 * S, yy)         # top bevel vs front face
    mcol = np.dstack([0.36 + 0.10 * wood + 0.04 * knots, 0.20 + 0.06 * wood, 0.10 + 0.03 * wood])
    mcol = mcol * (0.75 + 0.45 * (1 - face))[..., None]
    mcol *= (1 - 0.35 * smooth(mantel_y1 - 8 * S, mantel_y1, yy))[..., None]
    albedo = albedo * (1 - mant[..., None]) + mcol * mant[..., None]
    shadow = smooth(mantel_y1 + 40 * S, mantel_y1, yy) * (yy > mantel_y1) * \
        (xx > 0.12 * W) * (xx < 0.88 * W)
    albedo *= (1 - 0.45 * shadow)[..., None]

    # ---- firelight receptivity
    d = np.sqrt(((xx - cx) / (0.42 * W)) ** 2 + ((yy - 0.70 * H) / (0.62 * H)) ** 2)
    light = 0.06 + 1.25 * np.exp(-d * 2.1)
    light = np.where(inside > 0.5, 0.25 + 1.9 * np.exp(-d * 2.6), light)
    light *= np.where(slab > 0.5, 1.15, 1.0)                    # the floor catches a lot of light
    light *= 1 - 0.65 * shadow
    # the mantel underside and its front are lit from below
    light = np.where(mant > 0.5, light * (0.55 + 0.6 * face), light)
    light = light.astype(np.float32)

    # ---- logs, grate and coals
    back = surface(W, H)
    front = surface(W, H)
    ember = np.zeros((H, W), np.float32)
    rim = np.zeros((H, W), np.float32)
    bark = fbm(H, W, 5 * S, 4, seed=31, aspect=10)
    crack = fbm(H, W, 22 * S, 4, seed=32)

    def log_mask(x0, y0, x1, y1, r):
        def draw(c):
            c.set_line_width(2 * r)
            c.set_line_cap(cairo.LINE_CAP_ROUND)
            c.move_to(x0, y0)
            c.line_to(x1, y1)
            c.stroke()
        return mask(W, H, draw)

    def add_log(layer, x0, y0, x1, y1, r, seed):
        m = log_mask(x0, y0, x1, y1, r)
        dx, dy = x1 - x0, y1 - y0
        L = math.hypot(dx, dy)
        nx, ny = -dy / L, dx / L
        if ny > 0:
            nx, ny = -nx, -ny                                      # normal points up
        t = ((xx - x0) * dx + (yy - y0) * dy) / (L * L)
        v = ((xx - x0) * nx + (yy - y0) * ny) / r                 # -1 bottom .. +1 top
        cap = (t < 0) | (t > 1)
        shade = np.clip(0.55 + 0.45 * v, 0.15, 1.1)
        b = bark + 0.4 * fbm(H, W, 3 * S, 2, seed=seed)
        col = np.dstack([0.26 + 0.16 * b, 0.16 + 0.09 * b, 0.10 + 0.05 * b]) * shade[..., None]
        char = smooth(-0.1, 0.8, v)                                # charred where the fire licks
        col = col * (1 - 0.55 * char)[..., None]
        ring_r = np.sqrt(np.where(t < 0, (t * L) ** 2, np.where(t > 1, ((t - 1) * L) ** 2, 0)) + (v * r) ** 2)
        rings = 0.5 + 0.5 * np.sin(ring_r / (3.2 * S))
        capcol = np.dstack([0.52 + 0.07 * rings, 0.36 + 0.05 * rings, 0.22 + 0.03 * rings])
        capcol *= (1 - 0.6 * smooth(r * 0.8, r, ring_r))[..., None]  # dark bark rim on the end
        col = np.where(cap[..., None], capcol, col)
        cracks = smooth(0.035, 0.0, np.abs(crack + 0.1 * b)) * smooth(0.1, 0.8, v) * (~cap)
        e = cracks * m
        ember[:] = np.maximum(ember, e)
        rim[:] = np.maximum(rim, m * smooth(0.2, 1.0, v) * (~cap))
        rgba = np.dstack([col, m])
        layer.append(rgba)

    back_layers, front_layers = [], []
    add_log(back_layers, 0.34 * W, 0.700 * H, 0.66 * W, 0.690 * H, 34 * S, 41)
    add_log(front_layers, 0.335 * W, 0.745 * H, 0.505 * W, 0.725 * H, 30 * S, 42)
    add_log(front_layers, 0.495 * W, 0.722 * H, 0.668 * W, 0.748 * H, 29 * S, 43)
    add_log(back_layers, 0.43 * W, 0.66 * H, 0.60 * W, 0.645 * H, 22 * S, 44)

    def flatten(layers):
        out = np.zeros((H, W, 4), np.float32)
        for lay in layers:
            a = lay[..., 3:4]
            out[..., :3] = out[..., :3] * (1 - a) + lay[..., :3] * a
            out[..., 3:4] = out[..., 3:4] + a * (1 - out[..., 3:4])
        return out

    back_a = flatten(back_layers)
    front_a = flatten(front_layers)

    # coal bed under the grate
    coals = np.zeros((H, W), np.float32)
    s = surface(W, H)
    c = cairo.Context(s)
    for _ in range(int(230)):
        x = rng.uniform(0.345, 0.655) * W
        y = rng.uniform(0.772, 0.818) * H
        rx = rng.uniform(5, 12) * S
        c.save()
        c.translate(x, y)
        c.scale(1, rng.uniform(0.45, 0.75))
        c.arc(0, 0, rx, 0, 2 * math.pi)
        c.restore()
        c.set_source_rgba(1, 1, 1, 1)
        c.fill()
    coals = to_rgba(s)[..., 3]
    coal_col = np.dstack([0.16 + 0.05 * grain, 0.11 + 0.04 * grain, 0.09 + 0.03 * grain])
    albedo = albedo * (1 - coals[..., None]) + coal_col * coals[..., None]
    bed = smooth(0.765 * H, 0.78 * H, yy) * smooth(0.83 * H, 0.815 * H, yy) * \
        smooth(0.335 * W, 0.37 * W, xx) * smooth(0.665 * W, 0.63 * W, xx)
    gaps = smooth(0.0, 0.6, 1 - coals) * bed
    coal_cracks = coals * smooth(0.08, 0.0, np.abs(crack))
    ember = np.maximum(ember, np.clip(gaps * 0.95 + coal_cracks * 0.7 * bed, 0, 1))

    # grate: front bar and uprights (dark iron, in front of everything)
    def grate(c):
        c.set_line_cap(cairo.LINE_CAP_ROUND)
        c.set_line_width(11 * S)
        c.move_to(0.33 * W, 0.80 * H)
        c.line_to(0.67 * W, 0.80 * H)
        c.stroke()
        for gx in (0.335, 0.665):          # legs / finials
            c.set_line_width(14 * S)
            c.move_to(gx * W, 0.80 * H)
            c.line_to(gx * W, 0.832 * H)
            c.stroke()
            c.arc(gx * W, 0.722 * H, 12 * S, 0, 2 * math.pi)
            c.fill()
            c.set_line_width(10 * S)
            c.move_to(gx * W, 0.722 * H)
            c.line_to(gx * W, 0.80 * H)
            c.stroke()
    gm = mask(W, H, grate)
    iron = np.ones((H, W, 3), np.float32) * np.array([0.09, 0.085, 0.08], np.float32)
    iron = np.clip(iron + (0.05 * fbm(H, W, 4 * S, 2, seed=51))[..., None], 0.03, 1)
    front_a[..., :3] = front_a[..., :3] * (1 - gm[..., None]) + iron * gm[..., None]
    front_a[..., 3] = np.maximum(front_a[..., 3], gm)
    rim = np.maximum(rim, gm * 0.5)
    ember = ember * (1 - gm)

    bulbs = []
    if holiday:
        albedo, bulbs = add_holiday(albedo, W, H, S, mantel_y0, mantel_y1, xx, yy, light)

    return albedo.astype(np.float32), light, back_a, front_a, rim.astype(np.float32), \
        np.clip(ember, 0, 1).astype(np.float32), bulbs


def add_holiday(albedo, W, H, S, my0, my1, xx, yy, light):
    """Garland with mini lights along the mantel, and stockings."""
    s = surface(W, H)
    c = cairo.Context(s)
    r = np.random.default_rng(77)
    # stockings (hung from the mantel front, below the garland)
    stock = surface(W, H)
    sc = cairo.Context(stock)
    colors = [(0.62, 0.06, 0.08), (0.08, 0.32, 0.16), (0.62, 0.06, 0.08), (0.08, 0.32, 0.16)]
    for i, sx in enumerate((0.19, 0.29, 0.71, 0.81)):
        x = sx * W
        top = my1 - 4 * S
        w = 62 * S
        hgt = 150 * S
        toe_right = sx > 0.5
        sc.save()
        sc.translate(x, top)
        if not toe_right:
            sc.scale(-1, 1)
        sc.move_to(-w / 2, 0)
        sc.line_to(w / 2, 0)
        sc.line_to(w / 2, hgt * 0.72)
        sc.curve_to(w / 2, hgt * 0.80, w * 1.15, hgt * 0.78, w * 1.20, hgt * 0.90)
        sc.curve_to(w * 1.24, hgt * 1.02, w * 0.9, hgt * 1.05, w * 0.55, hgt * 1.02)
        sc.curve_to(w * 0.1, hgt * 0.99, -w / 2, hgt * 1.0, -w / 2, hgt * 0.78)
        sc.close_path()
        sc.set_source_rgb(*colors[i])
        sc.fill()
        # knit stripes
        sc.set_source_rgba(1, 1, 1, 0.10)
        for k in range(4):
            sc.rectangle(-w / 2, hgt * (0.38 + 0.11 * k), w, 5 * S)
        sc.fill()
        # cuff
        sc.rectangle(-w / 2 - 6 * S, 0, w + 12 * S, 36 * S)
        sc.set_source_rgb(0.93, 0.91, 0.87)
        sc.fill()
        sc.restore()
    st = to_rgba(stock)
    fuzz = 0.85 + 0.15 * fbm(H, W, 2.5 * S, 2, seed=91)
    knit = 0.82 + 0.18 * fbm(H, W, 3 * S, 2, seed=92)
    is_cuff = (st[..., 0] > 0.8)
    stcol = st[..., :3] * np.where(is_cuff, fuzz, knit)[..., None]
    # soft shadow of the stockings on the wall
    sh = ndimage.gaussian_filter(st[..., 3], 6 * S)
    sh = np.roll(np.roll(sh, int(8 * S), 0), int(6 * S), 1)
    albedo = albedo * (1 - 0.5 * sh[..., None])
    albedo = albedo * (1 - st[..., 3:4]) + stcol * st[..., 3:4]

    # garland: many needle strokes around a gently sagging path on the mantel front
    def path_y(t):
        return my0 - 6 * S + 14 * S * math.sin(t * math.pi * 6) ** 2
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    n = 9000
    for i in range(n):
        t = r.uniform(0, 1)
        x = (0.12 + 0.76 * t) * W
        y = path_y(t) + r.normal(0, 9 * S)
        a = r.uniform(0, 2 * math.pi)
        ln = r.uniform(7, 15) * S
        g = r.uniform(0.15, 0.42)
        c.set_source_rgba(0.05 * g * 2, g, 0.10 * g * 2.2, 1)
        c.set_line_width(r.uniform(1.4, 2.4) * S)
        c.move_to(x, y)
        c.line_to(x + ln * math.cos(a), y + ln * math.sin(a))
        c.stroke()
    # berries and pinecones
    for i in range(70):
        t = r.uniform(0.02, 0.98)
        x = (0.12 + 0.76 * t) * W
        y = path_y(t) + r.normal(0, 6 * S)
        if r.random() < 0.7:
            c.set_source_rgb(0.65, 0.05, 0.07)
            c.arc(x, y, r.uniform(3.5, 5.5) * S, 0, 2 * math.pi)
        else:
            c.set_source_rgb(0.30, 0.18, 0.09)
            c.save()
            c.translate(x, y)
            c.scale(1, 1.5)
            c.arc(0, 0, 7 * S, 0, 2 * math.pi)
            c.restore()
        c.fill()
    gar = to_rgba(s)
    albedo = albedo * (1 - gar[..., 3:4]) + gar[..., :3] * gar[..., 3:4]

    bulbs = []
    palette = [(1.0, 0.78, 0.45)] * 3 + [(1.0, 0.25, 0.2), (0.3, 1.0, 0.4), (0.35, 0.55, 1.0), (1.0, 0.8, 0.2)]
    for i in range(58):
        t = (i + 0.5) / 58
        x = (0.12 + 0.76 * t) * W + r.normal(0, 3 * S)
        y = path_y(t) + r.normal(0, 5 * S)
        col = palette[r.integers(len(palette))]
        bulbs.append((x, y, *col, r.uniform(0, 1)))
    return albedo, bulbs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--holiday", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    albedo, light, back, front, rim, ember, bulbs = build(a.width, a.height, a.holiday)
    for name, arr in (("albedo", albedo), ("light", light), ("back", back), ("front", front),
                      ("rim", rim), ("ember", ember)):
        np.ascontiguousarray(arr, dtype="<f4").tofile(os.path.join(a.out, f"{name}.f32"))
    with open(os.path.join(a.out, "bulbs.txt"), "w") as fh:
        for b in bulbs:
            fh.write(" ".join(f"{v:.4f}" for v in b) + "\n")


if __name__ == "__main__":
    main()
