"""Draw YuleLog's logo (original artwork, MIT). Usage: python3 make_logo.py out.png"""
import math
import sys

from PIL import Image, ImageDraw, ImageFilter

S = 1024  # draw at 2x, downsample for antialiasing
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((0, 0, S - 1, S - 1), radius=200, fill=(28, 18, 22, 255))

# warm glow
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
gd = ImageDraw.Draw(glow)
gd.ellipse((180, 230, 844, 860), fill=(255, 120, 30, 150))
glow = glow.filter(ImageFilter.GaussianBlur(110))
img = Image.alpha_composite(img, glow)
d = ImageDraw.Draw(img)


def teardrop(cx, bottom, w, h, color):
    pts = []
    n = 120
    for i in range(n + 1):
        a = 2 * math.pi * i / n
        # parametric teardrop pointing up
        x = math.sin(a) * (math.sin(a / 2) ** 1.4)
        y = -math.cos(a)
        pts.append((cx + x * w / 2, bottom - h / 2 + y * h / 2))
    d.polygon(pts, fill=color)


teardrop(512, 700, 420, 560, (226, 64, 24, 255))
teardrop(500, 700, 300, 430, (252, 140, 30, 255))
teardrop(520, 700, 170, 270, (255, 214, 92, 255))

# the log
d.rounded_rectangle((170, 640, 854, 800), radius=80, fill=(92, 52, 30, 255))
for y in (680, 720, 760):
    d.line((250, y, 760, y), fill=(70, 38, 22, 255), width=10)
d.ellipse((770, 640, 900, 800), fill=(196, 140, 86, 255))
for r in (52, 34, 16):
    d.ellipse((835 - r, 720 - r, 835 + r, 720 + r), outline=(150, 96, 52, 255), width=8)

# holly
for dx, ang in ((-70, -30), (-10, 30)):
    cx, cy = 300 + dx, 650
    leaf = Image.new("RGBA", (200, 90), (0, 0, 0, 0))
    ld = ImageDraw.Draw(leaf)
    ld.ellipse((0, 10, 200, 80), fill=(46, 140, 72, 255))
    leaf = leaf.rotate(ang, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(leaf, (cx - leaf.width // 2, cy - leaf.height // 2))
d = ImageDraw.Draw(img)
for bx, by in ((258, 640), (292, 668), (232, 676)):
    d.ellipse((bx - 26, by - 26, bx + 26, by + 26), fill=(206, 32, 48, 255))
    d.ellipse((bx - 12, by - 16, bx - 2, by - 6), fill=(255, 150, 150, 255))

img = img.resize((512, 512), Image.LANCZOS)
img.save(sys.argv[1])
