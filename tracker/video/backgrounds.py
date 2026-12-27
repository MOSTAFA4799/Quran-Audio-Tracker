"""Calm landscape and geometric backgrounds drawn by code.

They are original artwork (no third-party licence, no people, no text) and deterministic: the same
theme and size always give the same picture. Soft layers are drawn small and scaled up.
"""
import math
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter


def _hex(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def gradient(size, stops):
    """Vertical gradient from [(position 0..1, '#rrggbb'), ...]."""
    w, h = size
    column = Image.new("RGB", (1, h))
    px = column.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            if t <= p1 or (p1, c1) == stops[-1]:
                f = min(max((t - p0) / max(p1 - p0, 1e-6), 0), 1)
                f = f * f * (3 - 2 * f)
                px[0, y] = tuple(round(a + (b - a) * f) for a, b in zip(_hex(c0), _hex(c1)))
                break
    return column.resize((w, h))


def _value_noise(size, cell, rng):
    w, h = size
    small = Image.new("L", (max(w // cell[0], 2), max(h // cell[1], 2)))
    small.putdata([rng.randrange(256) for _ in range(small.width * small.height)])
    return small.resize(size, Image.BICUBIC)


def _clouds(img, rng, color, band, cover, strength):
    """Soft horizontal clouds between band[0] and band[1] (fractions of the height)."""
    w, h = img.size
    sw, sh = w // 4, h // 4
    noise = None
    for i, (cx, cy) in enumerate(((60, 18), (28, 9), (12, 5))):
        layer = _value_noise((sw, sh), (cx, cy), rng)
        noise = layer if noise is None else Image.blend(noise, layer, (0.33, 0.2)[i - 1])
    low = int(255 * (1 - cover))
    noise = noise.point(lambda v: min(max(v - low, 0) * 3, 255))
    mask = gradient((sw, sh), [(0, "#000000"), (band[0], "#000000"), ((band[0] + band[1]) / 2, "#ffffff"),
                               (band[1], "#000000"), (1, "#000000")]).convert("L")
    alpha = ImageChops.multiply(noise, mask).point(lambda v: int(v * strength))
    alpha = alpha.filter(ImageFilter.GaussianBlur(3)).resize((w, h), Image.BICUBIC)
    img.paste(Image.new("RGB", (w, h), _hex(color)), (0, 0), alpha)


def _glow(img, center, radius, color, strength):
    w, h = img.size
    sw, sh = w // 4, h // 4
    alpha = Image.new("L", (sw, sh), 0)
    x, y, r = center[0] * sw, center[1] * sh, radius * max(sw, sh)
    ImageDraw.Draw(alpha).ellipse((x - r, y - r, x + r, y + r), fill=int(255 * strength))
    alpha = alpha.filter(ImageFilter.GaussianBlur(r * 0.6)).resize((w, h), Image.BICUBIC)
    img.paste(Image.new("RGB", (w, h), _hex(color)), (0, 0), alpha)


def _ridge(rng, width, base, height, roughness):
    """Points of a mountain ridge line by midpoint displacement."""
    pts = [base + rng.uniform(-height, height) * 0.5 for _ in range(5)]
    amp = height * 0.6
    for _ in range(7):
        nxt = []
        for a, b in zip(pts, pts[1:]):
            nxt += [a, (a + b) / 2 + rng.uniform(-amp, amp)]
        pts = nxt + [pts[-1]]
        amp *= roughness
    step = width / (len(pts) - 1)
    return [(i * step, y) for i, y in enumerate(pts)]


def _layer(img, points, color, haze=None, haze_strength=0.0):
    w, h = img.size
    mask = Image.new("L", (w * 2, h * 2), 0)  # drawn double size, then reduced, for smooth edges
    ImageDraw.Draw(mask).polygon([(x * 2, y * 2) for x, y in points] + [(w * 2, h * 2), (0, h * 2)], fill=255)
    mask = mask.resize((w, h), Image.LANCZOS)
    img.paste(Image.new("RGB", (w, h), _hex(color)), (0, 0), mask)
    if haze:
        top = min(y for _, y in points) / h
        mist = gradient((w, h), [(0, "#000000"), (max(top, 0.01), "#000000"), (min(top + 0.28, 1), "#ffffff"),
                                 (1, "#ffffff")]).convert("L")
        mist = ImageChops.multiply(mist, mask).point(lambda v: int(v * haze_strength))
        img.paste(Image.new("RGB", (w, h), _hex(haze)), (0, 0), mist)


def _mountains(img, rng, colors, start, gap, haze, haze_strength=0.55, height=0.09):
    w, h = img.size
    for i, color in enumerate(colors):
        base = h * (start + gap * i)
        _layer(img, _ridge(rng, w, base, h * height, 0.52), color, haze, haze_strength * (1 - i / (len(colors) + 1)))


def dawn(size):
    rng = random.Random(11)
    img = gradient(size, [(0, "#1d3557"), (0.42, "#6d7fa8"), (0.68, "#e8b4a0"), (0.82, "#f6d7b0"), (1, "#f8e5c4")])
    _glow(img, (0.5, 0.78), 0.14, "#ffe8c2", 0.85)
    _clouds(img, rng, "#f3c6b4", (0.34, 0.74), 0.55, 0.75)
    _clouds(img, rng, "#8f8fb4", (0.08, 0.46), 0.45, 0.55)
    _mountains(img, rng, ["#8d7f9e", "#5d5c80", "#343a5c"], 0.82, 0.055, "#f2d3bd", height=0.045)
    return img


def golden(size):
    rng = random.Random(5)
    img = gradient(size, [(0, "#3b2f4a"), (0.35, "#8a5a52"), (0.62, "#d99a55"), (0.78, "#f4c977"), (1, "#b87d43")])
    _glow(img, (0.68, 0.66), 0.2, "#ffd98a", 0.75)
    _glow(img, (0.68, 0.68), 0.05, "#fff2cf", 0.9)
    _clouds(img, rng, "#f0b978", (0.2, 0.62), 0.5, 0.65)
    _clouds(img, rng, "#5a3f55", (0.04, 0.4), 0.45, 0.6)
    _mountains(img, rng, ["#8a5638", "#5c3a2e", "#35231f"], 0.8, 0.065, "#f1b266", 0.45, 0.04)
    return img


def mountains(size):
    rng = random.Random(23)
    img = gradient(size, [(0, "#31495e"), (0.35, "#7b95a6"), (0.6, "#c5d3d8"), (1, "#dde5e6")])
    _clouds(img, rng, "#e9eef0", (0.1, 0.55), 0.55, 0.6)
    _mountains(img, rng, ["#93a9b4", "#6f8b98", "#4d6c79", "#314f59", "#1b343c"], 0.5, 0.105, "#dbe4e6", 0.75)
    return img


def ocean(size):
    w, h = size
    rng = random.Random(7)
    horizon = int(h * 0.62)
    img = gradient(size, [(0, "#14375a"), (0.4, "#4d7f9f"), (0.62, "#bcd4d6"), (1, "#bcd4d6")])
    _clouds(img, rng, "#e6eeee", (0.16, 0.6), 0.5, 0.65)
    sea = gradient((w, h - horizon), [(0, "#6f9ca8"), (0.3, "#2f6478"), (1, "#0d2c40")])
    img.paste(sea, (0, horizon))
    waves = Image.new("L", (w, h - horizon), 0)
    draw = ImageDraw.Draw(waves)
    for _ in range(int(w * (h - horizon) / 3200)):
        depth = rng.random() ** 1.6
        y = depth * (h - horizon)
        length = w * (0.008 + 0.05 * depth) * rng.uniform(0.5, 1.5)
        x = rng.uniform(-length, w)
        near_light = math.exp(-(((x + length / 2) / w - 0.5) / 0.16) ** 2)
        draw.line((x, y, x + length, y), fill=int(30 + 120 * near_light * (1 - depth * 0.6)), width=max(1, int(1 + depth * 3)))
    waves = waves.filter(ImageFilter.GaussianBlur(0.8))
    img.paste(Image.new("RGB", waves.size, _hex("#e4f1ee")), (0, horizon), waves)
    _glow(img, (0.5, 0.62), 0.09, "#eef4ea", 0.45)
    return img


def night(size):
    w, h = size
    rng = random.Random(41)
    img = gradient(size, [(0, "#050b1c"), (0.55, "#101d3c"), (0.85, "#263a5e"), (1, "#3a4f70")])
    _clouds(img, rng, "#5b6a9a", (0.08, 0.62), 0.45, 0.35)  # a faint band of far light
    stars = Image.new("L", (w * 2, h * 2), 0)
    draw = ImageDraw.Draw(stars)
    for _ in range(int(w * h / 2600)):
        x, y = rng.uniform(0, w * 2), rng.uniform(0, h * 1.6)
        r = rng.choice((0.8, 0.8, 1, 1, 1.4, 2.2))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=int(rng.uniform(60, 235) * (1 - y / (h * 2))))
    stars = stars.resize(size, Image.LANCZOS)
    img.paste(Image.new("RGB", size, (238, 242, 255)), (0, 0), stars)
    _mountains(img, rng, ["#14213d", "#0a1328", "#050a17"], 0.82, 0.06, None, height=0.05)
    return img


def forest(size):
    w, h = size
    rng = random.Random(3)
    img = gradient(size, [(0, "#2c4a4a"), (0.45, "#83a398"), (0.7, "#cddcd0"), (1, "#cddcd0")])
    _glow(img, (0.3, 0.34), 0.2, "#eaf2de", 0.6)
    for i, color in enumerate(("#8aa89b", "#5e8175", "#3a5c52", "#1f3b34", "#0f241f")):
        mask = Image.new("L", (w * 2, h * 2), 0)
        draw = ImageDraw.Draw(mask)
        base = h * (0.62 + 0.085 * i)
        tree = h * (0.07 + 0.022 * i)
        x = -tree
        while x < w + tree:
            th = tree * rng.uniform(0.7, 1.4)
            half = th * rng.uniform(0.17, 0.24)
            y = base + rng.uniform(-0.012, 0.012) * h
            for tier in range(4):  # a simple fir: stacked triangles
                top = y - th + tier * th * 0.2
                spread = half * (0.45 + tier * 0.22)
                draw.polygon([(x * 2, top * 2), ((x - spread) * 2, (top + th * 0.38) * 2),
                              ((x + spread) * 2, (top + th * 0.38) * 2)], fill=255)
            draw.rectangle(((x - half) * 2, (y - th * 0.1) * 2, (x + half) * 2, (y + th * 0.1) * 2), fill=255)
            x += half * rng.uniform(0.8, 1.5)
        draw.rectangle((0, base * 2, w * 2, h * 2), fill=255)
        mask = mask.resize(size, Image.LANCZOS)
        img.paste(Image.new("RGB", size, _hex(color)), (0, 0), mask)
        _clouds(img, rng, "#d6e4da", (0.55 + 0.085 * i, 0.75 + 0.085 * i), 0.55, 0.35)
    return img


def geometric(size):
    """A quiet eight-point star lattice (two overlapping squares), navy and teal."""
    w, h = size
    img = gradient(size, [(0, "#0a2533"), (0.5, "#0d3544"), (1, "#0a2533")])
    scale = 2
    lines = Image.new("L", (w * scale, h * scale), 0)
    draw = ImageDraw.Draw(lines)
    cell = min(w, h) / 5 * scale
    radius = cell * 0.5
    for row in range(int(h * scale / cell) + 2):
        for col in range(int(w * scale / cell) + 2):
            cx, cy = col * cell, row * cell
            for turn in (0, 45):
                pts = [(cx + radius * math.cos(math.radians(turn + 90 * k)),
                        cy + radius * math.sin(math.radians(turn + 90 * k))) for k in range(4)]
                draw.line(pts + pts[:2], fill=255, width=scale * 2, joint="curve")
    lines = lines.resize(size, Image.LANCZOS).point(lambda v: int(v * 0.22))
    img.paste(Image.new("RGB", size, _hex("#4fd1c5")), (0, 0), lines)
    return img


DRAWERS = {"dawn": dawn, "golden": golden, "mountains": mountains, "ocean": ocean,
           "night": night, "forest": forest, "geometric": geometric}


@lru_cache(maxsize=8)
def draw(name, size):
    """Cached; treat the returned image as read-only (copy before drawing on it)."""
    return DRAWERS[name](size)
