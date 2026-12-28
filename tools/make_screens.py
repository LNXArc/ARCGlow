#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Draws the moving backgrounds of the designed cooler screens (data/screens/*.mp4).

Only needed to change the artwork; ArcGlow itself just plays the finished loops.
Everything is computed here, no pictures are used. Each loop ends where it begins.

    tools/make_screens.py                    draw all of them
    tools/make_screens.py aurora             draw one
    tools/make_screens.py --still DIR [name] one frame of each, to look at
    tools/make_screens.py --thumbs           the small pictures for the Screen page (after the loops)
"""
import functools
import math
import multiprocessing
import os
import sys

import cairo
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, FPS = 480, 24
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "screens")
SECONDS = {"arclight": 6, "cyberpunk": 10, "neuromancer": 8, "horizon": 10, "aurora": 10}
TAU = 2 * math.pi
CJK = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"


# --- small tools ---------------------------------------------------------------
def rgb(h):
    return (np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)]) / 255) ** 2.2


def smooth(a, b, x):
    x = np.clip((x - a) / (b - a), 0, 1)
    return x * x * (3 - 2 * x)


def lerp(a, b, k):
    return a + (b - a) * k


def blur(a, sigma):
    """Gaussian blur of an H x W x C array."""
    p = int(sigma * 3) + 1
    a = np.pad(a, ((p, p), (p, p), (0, 0)), mode="edge")
    fy, fx = np.fft.fftfreq(a.shape[0])[:, None], np.fft.rfftfreq(a.shape[1])[None]
    g = np.exp(-2 * (math.pi * sigma) ** 2 * (fy ** 2 + fx ** 2))[..., None]
    return np.fft.irfft2(np.fft.rfft2(a, axes=(0, 1)) * g, a.shape[:2], axes=(0, 1))[p:-p, p:-p]


def bloom(a, amount=0.5, sizes=(3, 9, 26)):
    light = np.maximum(a - 0.25, 0)
    return np.maximum(a + sum(blur(light, s) for s in sizes) * amount / len(sizes) * 1.6, 0)


def finish(a, seed=1):
    a = 1 - np.exp(-np.maximum(a, 0) * 1.25)
    y, x = np.mgrid[0:a.shape[0], 0:a.shape[1]] / a.shape[0] * 2 - 1
    a = a * (1 - 0.28 * smooth(0.75, 1.42, np.hypot(x, y)))[..., None]
    dither = np.random.default_rng(seed).random(a.shape[:2])[..., None] - 0.5     # against banding
    return Image.fromarray(np.clip(a ** (1 / 2.2) * 255 + dither, 0, 255).astype(np.uint8))


def shrink(a, n=2):
    h, w = a.shape[0] // n, a.shape[1] // n
    return a.reshape(h, n, w, n, -1).mean((1, 3))


def noise(h, w, seed, power=1.6, lo=1, stretch=1.0):
    """Cloudy noise that repeats seamlessly in both directions, 0 to 1."""
    r = np.random.default_rng(seed)
    fy, fx = np.fft.fftfreq(h)[:, None] * h, np.fft.fftfreq(w)[None] * w * stretch
    f = np.hypot(fy, fx)
    amp = np.where(f < lo, 0, 1 / np.maximum(f, 1) ** power)
    a = np.fft.ifft2(amp * np.exp(1j * r.random((h, w)) * TAU)).real
    a = (a - a.mean()) / a.std()
    return np.clip(a * 0.2 + 0.5, 0, 1)


def pick(tex, y, x):
    """Bilinear, repeating texture lookup; y and x in texture sizes."""
    h, w = tex.shape[:2]
    y, x = (y % 1) * h, (x % 1) * w
    y0, x0 = np.floor(y).astype(int), np.floor(x).astype(int)
    fy, fx = y - y0, x - x0
    if tex.ndim == 3:
        fy, fx = fy[..., None], fx[..., None]
    y0, x0 = y0 % h, x0 % w
    y1, x1 = (y0 + 1) % h, (x0 + 1) % w
    return (tex[y0, x0] * (1 - fx) + tex[y0, x1] * fx) * (1 - fy) + (tex[y1, x0] * (1 - fx) + tex[y1, x1] * fx) * fy


def hashed(*n):
    """Repeatable pseudo-random numbers, 0 to 1, from whole-number arrays."""
    v = sum(np.asarray(k, float) * c for k, c in zip(n, (12.9898, 78.233, 37.719, 9.151)))
    return np.abs(np.sin(v) * 43758.5453) % 1


def cairo_layer(draw, scale=2):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, W * scale, W * scale)
    c = cairo.Context(s)
    c.scale(scale, scale)
    draw(c)
    s.flush()
    a = np.frombuffer(s.get_data(), np.uint8).reshape(W * scale, W * scale, 4)[..., [2, 1, 0]] / 255.0
    return shrink(a ** 2.2, scale)


# --- Arclight: a server aisle with a turning fan --------------------------------
def arclight(t):
    n = W * 2
    y, x = (np.mgrid[0:n, 0:n] + 0.5) / 2
    cx, cy, f, end = 240, 212, 500, 3.0
    dx, dy = (x - cx) / f, (y - cy) / f
    zw, zf, zc = 1 / np.maximum(np.abs(dx), 1e-6), 1.02 / np.maximum(dy, 1e-6), 1.25 / np.maximum(-dy, 1e-6)
    cyan, ice, ember = rgb("#28c8f0"), rgb("#bdf4ff"), rgb("#ff6a2a")

    def wall(z, h, side):
        rack = np.floor(z / 0.36)
        u = z / 0.36 - rack
        unit = np.floor(h / 0.085)
        v = h / 0.085 - unit
        metal = 0.012 + 0.02 * smooth(0.06, 0.2, v) * smooth(1, 0.8, v)
        metal = metal * (0.6 + 0.8 * hashed(rack, unit, side))
        slots = (np.sin(u * TAU * 16) > 0.2) & (v > 0.32) & (v < 0.72) & (u > 0.5)
        a = np.where(slots, metal * 0.35, metal)[..., None] * rgb("#7fb6cc") * 3
        for i, pos in enumerate((0.2, 0.28, 0.36)):
            r = hashed(rack, unit, side, i)
            on = 0.35 + 0.65 * (np.sin(TAU * (t * np.floor(1 + r * 5) + r * 7)) > -0.2)
            dot = np.exp(-(((u - pos) * 0.36) ** 2 + ((v - 0.5) * 0.085) ** 2) / 0.00006)
            a = a + (dot * on * (r > 0.3))[..., None] * np.where((r > 0.88)[..., None], ember, cyan) * 5
        run = 0.55 + 1.3 * np.exp(-(((h * 0.45 - t * 2 + rack * 0.3 + side * 0.5) % 1) / 0.12) ** 2)
        bar = np.exp(-(np.minimum(u, 1 - u) * 0.36 / 0.012) ** 2)
        return a + (bar * run)[..., None] * lerp(cyan, ice, 0.35) * 2.6

    def aisle(z_floor, bounce=False):
        a = wall(zw, -dy * zw * (-1 if bounce else 1) + (2 * -1.02 if bounce else 0), np.sign(dx))
        return a * np.exp(-0.25 * (zw - 2))[..., None]

    img = aisle(zf)
    floor = (zf < zw) & (dy > 0)
    img = np.where(floor[..., None], aisle(zf, True) * 0.35 + rgb("#0a1a22") * 0.5, img)
    ceil = (zc < zw) & (dy < 0)
    strip = np.exp(-((np.abs(dx * zc) - 0.55) / 0.02) ** 2)
    img = np.where(ceil[..., None], rgb("#0b1b23") * 0.4 + strip[..., None] * cyan * 1.6, img)
    back = np.minimum(np.minimum(zw, np.where(dy > 0, zf, 99)), np.where(dy < 0, zc, 99)) > end
    img = np.where(back[..., None], rgb("#0d1f29") * 0.35, img)

    # the fan on the end wall
    big = 152
    r, th = np.hypot(x - cx, y - cy) / big, np.arctan2(y - cy, x - cx)
    k = 9
    p = ((th - 0.95 * r - t * TAU) * k / TAU) % 1
    blade = smooth(0, 0.05, p) * smooth(0.86, 0.8, p)
    face = (0.05 + 0.5 * smooth(0.75, 0.02, p) ** 2) * (0.35 + 0.65 * r)
    edge = np.exp(-((p - 0.035) / 0.03) ** 2) * (0.25 + 0.75 * r)
    fan = (blade * face)[..., None] * rgb("#3f7f98") * 0.75 + (edge * blade)[..., None] * cyan * 0.75
    fan = lerp(fan, rgb("#0a161d") * 0.6, smooth(0.36, 0.34, r)[..., None])
    fan = fan + (np.exp(-((r - 0.355) / 0.008) ** 2))[..., None] * cyan * 0.8
    for ring in np.arange(0.46, 0.96, 0.098):
        fan = fan * (1 - 0.55 * np.exp(-((r - ring) / 0.007) ** 2))[..., None]
    img = lerp(img, fan, smooth(1.0, 0.99, r)[..., None])
    sweep = 0.5 + 0.5 * np.cos(th * 2 - t * TAU * 2)
    ring = np.exp(-((r - 1.035) / 0.017) ** 2)
    img = img + (ring * (0.6 + 2.8 * sweep ** 6))[..., None] * lerp(cyan, ice, (sweep ** 6)[..., None] * 0.6)
    img = shrink(img)

    # the theme's glowing card edge, with light running round it
    y, x = np.mgrid[0:W, 0:W] + 0.5 - W / 2
    half, rad = 224, 34
    qx, qy = np.abs(x) - half + rad, np.abs(y) - half + rad
    d = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - rad
    a = np.arctan2(y, x) / TAU
    lit = sum(np.exp(-(((a - t * s - o + 0.5) % 1 - 0.5) / 0.035) ** 2) for s, o in ((1, 0), (1, 0.5), (-1, 0.2), (-1, 0.7)))
    img = img * smooth(3, -2, d)[..., None] * (0.55 + 0.45 * smooth(-2, -40, d))[..., None]
    img = img + np.exp(-(d / 1.3) ** 2)[..., None] * (cyan * 0.9 + lit[..., None] * ice * 3.2)
    return finish(bloom(img, 0.55))


# --- Cyberpunk: flying down a neon street in the rain ----------------------------
@functools.lru_cache(maxsize=None)
def signs():
    """[(z, side, y, half height, half width, picture)], one stretch of street."""
    words = [("電脳", "#ff2a6d"), ("ネオン", "#05d9e8"), ("冷却水", "#fcee0a"), ("夜市", "#ff3b2f"), ("サイバー", "#d300ff"),
             ("酒場", "#ff9b21"), ("未来", "#05d9e8"), ("ラーメン", "#ff2a6d"), ("二四時", "#39ff88"), ("修理", "#fcee0a")]
    r, out = np.random.default_rng(12), []
    for i, (word, color) in enumerate(words):
        cell = 96
        im = Image.new("L", (cell + 24, cell * len(word) + 24))
        d = ImageDraw.Draw(im)
        full = i % 3 == 1                             # a lit panel instead of tubes
        if full:
            d.rounded_rectangle((3, 3, im.width - 4, im.height - 4), 10, fill=215)
        else:
            d.rounded_rectangle((5, 5, im.width - 6, im.height - 6), 10, outline=230, width=5)
        for j, ch in enumerate(word):
            d.text((im.width / 2, 12 + cell * (j + 0.5)), ch, font=ImageFont.truetype(CJK, 78),
                   fill=12 if full else 255, anchor="mm")
        a = (np.asarray(im) / 255.0) ** 1.6
        tex = a[..., None] * rgb(color) * 3.4 + (a ** 6)[..., None] * (0.0 if full else 1.0)
        hw = 0.115 + 0.03 * r.random()
        out.append((i * 0.8 + 0.35 * r.random(), -1 if i % 2 else 1, 0.1 + 0.62 * r.random(),
                    hw * im.height / im.width, hw, tex + 0.01))
    return out


def cyberpunk(t):
    n, period = W * 2, 8.0
    py, px = (np.mgrid[0:n, 0:n] + 0.5) / 2
    cam = t * period
    pink, cyan, violet = rgb("#ff2a8d"), rgb("#05d9e8"), rgb("#5a1a9a")
    ripple = noise(256, 256, 5, 1.2, 3)

    def street(dx, dy):
        """Colour seen along each ray that goes up or level."""
        zw = 1 / np.maximum(np.abs(dx), 1e-5)
        side = np.sign(dx)
        h, along = dy * zw, cam + zw
        block = np.floor(along / 1.0)
        b = block % period
        tall = 0.9 + 2.6 * hashed(b, side, 3) ** 1.4
        sky = lerp(rgb("#ff3d8a") * 0.85, rgb("#1a0b3d") * 0.6, smooth(0, 0.42, dy)[..., None])
        # far towers in the haze
        for layer, (size, base, tint) in enumerate(((26, 0.30, 0.55), (17, 0.20, 0.3))):
            c = np.floor(dx * size + layer * 0.4)
            top = base * (0.45 + 0.75 * hashed(c, layer, 8))
            win = hashed(c, np.floor(dx * size * 6), np.floor(dy * 95), layer) > 0.8
            tower = rgb("#7a1f78") * tint + win[..., None] * lerp(cyan, pink, hashed(c, 5)[..., None]) * 0.8
            sky = np.where((dy < top)[..., None], lerp(tower, rgb("#ff3d8a") * 0.8, smooth(0.16, 0, dy)[..., None]), sky)
        u, row = along - block, np.floor(h / 0.075)
        col = np.floor(u / 0.1)
        in_win = (np.abs(u / 0.1 - col - 0.5) < 0.33) & (np.abs(h / 0.075 - row - 0.5) < 0.28)
        lit = hashed(b, col, row, side)
        shop = h < -0.12
        tint = np.where((lit > 0.93)[..., None], pink, np.where((lit > 0.84)[..., None], cyan, rgb("#ffb45e")))
        a = rgb("#17102b") * (0.5 + 0.5 * hashed(b, side))[..., None]
        a = a + (in_win & (lit > 0.7) & ~shop)[..., None] * tint * (0.25 + 1.0 * hashed(row, col, b))[..., None]
        front = lerp(pink, cyan, (hashed(b, side, 9) > 0.5)[..., None] * 1.0)
        goods = 0.35 + 0.9 * hashed(np.floor(u * 14), b, side) * smooth(-0.4, -0.2, h + 0.12 * hashed(np.floor(u * 40), b))
        a = a + (shop & (np.abs(u - 0.5) < 0.42) & (h > -0.4))[..., None] * lerp(front, rgb("#ffd9a0"), 0.25) * (goods * 0.75)[..., None]
        for level in (-0.12, 0.42, 1.1):              # tubes along the buildings
            on = hashed(b, side, level * 10) > 0.45
            a = a + (np.exp(-((h - level) / 0.012) ** 2) * on)[..., None] * front * 2.6
        a = a + (np.exp(-(np.minimum(u, 1 - u) / 0.012) ** 2) * (hashed(b, side, 4) > 0.55))[..., None] * front * 1.8
        fog = np.exp(-0.17 * np.maximum(zw - 1.2, 0))[..., None]
        a = lerp(rgb("#c22a86") * 0.62, a, fog)
        img = np.where((h < tall)[..., None], a, sky)
        depth = np.where(h < tall, zw, 99.0)
        items = sorted((((z - cam - 0.6) % period + 0.6, s, y, hh, hw, tex) for z, s, y, hh, hw, tex in signs()),
                       key=lambda q: -q[0])
        for z, s, y, hh, hw, tex in items:
            u, v = (dx * z - s * (0.97 - hw)) / hw, (dy * z - y) / hh
            hit = (np.abs(u) < 1) & (np.abs(v) < 1) & (z < depth)
            if hit.any():
                near = smooth(0.6, 0.95, z)
                got = pick(tex, (0.5 - v[hit] / 2) * 0.998, (u[hit] / 2 + 0.5) * 0.998)
                img[hit] = lerp(img[hit], lerp(rgb("#c22a86") * 0.6, got, math.exp(-0.1 * z)), near)
        return img

    dx, dy = (px - 240) / 330, (262 - py) / 330
    up = dy >= 0
    zf = 0.42 / np.maximum(-dy, 1e-4)
    wob = pick(ripple, zf * 0.5 + cam / period * 2, dx * zf * 0.8) - 0.5
    below = (-dy < 0.42 * np.abs(dx))
    ray_y = np.where(up | below, dy, -dy * (1 + 0.0 * wob))
    ray_x = np.where(up | below, dx, dx + wob * 0.10)
    img = street(ray_x, ray_y)
    road = ~up & ~below
    lane = np.exp(-((np.abs(dx * zf) - 0.02) / 0.01) ** 2) * (((zf + cam) * 2) % 1 < 0.5)
    wet = img * (0.30 + 0.5 * smooth(0.35, 0.65, wob + 0.5))[..., None] + rgb("#120a24") * 0.4
    img = np.where(road[..., None], wet + lane[..., None] * cyan * 0.5, img)
    img = shrink(img)

    def cars(c):
        for i in range(7):
            r = np.random.default_rng(40 + i)
            z = (r.random() * 8 - t * 8 * (2 if i % 2 else 1)) % 8 + 0.8
            x, y = (-0.4 if i % 2 else 0.42) * (0.6 + 0.6 * r.random()), 0.2 + 0.42 * r.random()
            fade = min(1, (8.8 - z) / 2) * min(1, (z - 0.8) / 0.5)
            col = (1, 0.93, 0.8) if i % 2 else (1, 0.12, 0.2)
            for e in (-0.035, 0.035):
                c.arc(240 + 330 * (x + e) / z, 262 - 330 * y / z, 0.6 + 3.2 / z, 0, TAU)
                c.set_source_rgba(*col, fade)
                c.fill()
    img = img + cairo_layer(cars) * 2.2

    def rain(c):
        r = np.random.default_rng(3)
        c.set_line_cap(cairo.LINE_CAP_ROUND)
        for i in range(110):
            near = r.random()
            length = 12 + 34 * near
            fall = W + 80
            y = (r.random() * fall + t * fall * (10 + round(8 * near))) % fall - 60
            x = r.random() * (W + 60) - 30 - y * 0.06
            c.move_to(x, y)
            c.line_to(x - length * 0.06, y + length)
            c.set_line_width(0.6 + 0.8 * near)
            c.set_source_rgba(0.75, 0.85, 1, 0.16 + 0.2 * near)
            c.stroke()
    return finish(bloom(img, 0.75) + cairo_layer(rain) * 1.4)


# --- Neuromancer: the matrix as lines of light, under a dead-channel sky ----------
def neuromancer(t):
    n, cells = W * 2, 12
    py, px = (np.mgrid[0:n, 0:n] + 0.5) / 2
    f, horizon, high = 300, 258, 1.0
    cam = t * cells
    jade, pale, red = rgb("#16e08a"), rgb("#c8ffe6"), rgb("#ff2b3d")
    dx, dy = (px - 240) / f, (py - horizon) / f

    # the sky: grey static with rolling bars
    step = int(round(t * SECONDS["neuromancer"] * FPS)) // 3
    r = np.random.default_rng(900 + step)
    grain = np.repeat(np.repeat(r.random((W // 3, W // 6)), 6, 0), 12, 1)
    v = py / horizon
    roll = 0.5 + 0.5 * np.sin(TAU * (v * 1.5 - t * 2))
    sky = (0.05 + 0.055 * grain) * (0.55 + 0.6 * roll) * smooth(1.05, 0.15, v) + 0.008
    img = sky[..., None] * np.array([0.82, 1.0, 0.98])
    img = img + np.exp(-((py - horizon) / 26) ** 2)[..., None] * jade * 0.55

    # the grid
    z = high / np.maximum(dy, 1e-4)
    gx, gz = dx * z, z + cam
    wide = np.maximum(0.012, z * 0.0016)
    near = lambda a: np.abs((a + 0.5) % 1 - 0.5)                          # noqa: E731
    line = np.exp(-(near(gx) / wide) ** 2) + np.exp(-(near(gz) / (wide * (1 + z * 0.25))) ** 2)
    fade = np.exp(-z * 0.11)
    lane = np.round(gx)
    speed = 1 + np.floor(hashed(lane, 2) * 3)
    pulse = ((gz - 2 * cam * speed + hashed(lane, 7) * cells) / cells) % 1
    pulse = np.exp(-(pulse / 0.045) ** 2) * np.exp(-(near(gx) / (wide * 1.7)) ** 2) * (hashed(lane, 3) > 0.35)
    ground = rgb("#03130d") * 0.8 + (line * fade)[..., None] * jade * 0.95 + (pulse * fade)[..., None] * pale * 4
    img = np.where((dy > 0)[..., None], ground, img)
    img = shrink(img)

    # data stores as glass blocks with bright edges; the red one is the ice
    r = np.random.default_rng(21)
    things = []
    for i in range(22):
        s = -1 if i % 2 else 1
        things.append((s * (1.5 + 4.4 * r.random() ** 1.1), i * cells / 22 + 0.3 * r.random(), 0.34 + 0.3 * r.random(),
                       0.6 + 2.3 * r.random() ** 1.6, int(r.random() * 3), i == 9))

    def project(x, h, z):
        return 240 + f * x / z, horizon + f * (high - h) / z

    def draw(c):
        c.set_line_join(cairo.LINE_JOIN_ROUND)
        todo = []
        for rep in range(3):
            for x, z, w, h, kind, ice in things:
                d = (z - cam) % cells + rep * cells
                if 1.2 < d < 26:
                    todo.append((d, x, w, h, kind, ice))
        for d, x, w, h, kind, ice in sorted(todo, reverse=True):
            a = math.exp(-d * 0.085) * min(1, (d - 1.2) / 1.2)
            col = (1, 0.16, 0.24) if ice else ((0.55, 1, 0.8), (0.35, 0.95, 0.85), (0.8, 1, 0.93))[kind]
            if ice:
                w, h = 0.75, 2.6
            floors = {0: [(0, 1), (1, 1)], 1: [(0, 1), (0.34, 1), (0.34, 0.66), (0.68, 0.66), (0.68, 0.34), (1, 0.34)],
                      2: [(0, 1), (1, 0.02)]}[0 if ice else kind]
            rings = []
            for up, size in floors:
                q = w * size
                rings.append([project(x + sx * q, h * up, d + sz * q) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
            for lo, hi in zip(rings, rings[1:]):
                for e in ((2, 3), (1, 2), (3, 0), (0, 1)):
                    c.move_to(*lo[e[0]])
                    for q in (lo[e[1]], hi[e[1]], hi[e[0]]):
                        c.line_to(*q)
                    c.close_path()
                    c.set_source_rgba(col[0] * 0.1, col[1] * 0.16, col[2] * 0.15, 0.62 * a)
                    c.fill_preserve()
                    c.set_source_rgba(*col, 0.85 * a)
                    c.set_line_width(max(0.7, 3.0 / d))
                    c.stroke()
            if kind == 0 or ice:                      # layers inside the block
                for k in range(1, 7):
                    pts = [project(x + sx * w, h * k / 7, d + sz * w) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
                    c.move_to(*pts[0])
                    for q in pts[1:]:
                        c.line_to(*q)
                    c.close_path()
                    c.set_source_rgba(*col, a * (0.75 if (k + int(t * 48)) % 7 == 0 else 0.22))
                    c.set_line_width(max(0.5, 1.8 / d))
                    c.stroke()
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, n, n)
    c = cairo.Context(s)
    c.scale(2, 2)
    draw(c)
    s.flush()
    layer = np.frombuffer(s.get_data(), np.uint8).reshape(n, n, 4) / 255.0
    layer = shrink(np.dstack([layer[..., [2, 1, 0]] ** 1.8 * 1.5, layer[..., 3]]))
    img = img * (1 - layer[..., 3:]) + layer[..., :3]
    return finish(bloom(img, 0.8, (2, 7, 22)))


# --- Event Horizon: light bent round a black hole -----------------------------------
@functools.lru_cache(maxsize=None)
def bent_rays():
    """Follows one light ray per pixel backwards: where it crosses the disc, and where it ends up."""
    n = W * 2
    py, px = (np.mgrid[0:n, 0:n].astype(np.float32) + 0.5) / 2
    dist, tilt, roll, f = 17.0, math.radians(9.5), math.radians(-13), 640.0
    x, y = (px - 240) / f, (196 - py) / f
    x, y = x * math.cos(roll) - y * math.sin(roll), x * math.sin(roll) + y * math.cos(roll)
    d = np.stack([x, y, np.ones_like(x)], -1).reshape(-1, 3)
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    c, s = math.cos(tilt), math.sin(tilt)
    v = np.stack([d[:, 0], d[:, 1] * c - d[:, 2] * s, d[:, 1] * s + d[:, 2] * c], -1)
    p = np.broadcast_to(np.array([0, dist * s, -dist * c], np.float32), v.shape).copy()
    h2 = (np.cross(p, v) ** 2).sum(1)
    hits = np.full((3, len(p), 3), np.nan, np.float32)            # radius, angle, brightness from motion
    count = np.zeros(len(p), int)
    alive = np.ones(len(p), bool)
    for _ in range(620):
        r = np.linalg.norm(p, axis=1)
        alive &= (r > 1.0) & ~((r > 22) & ((p * v).sum(1) > 0))
        i = np.nonzero(alive)[0]
        if not len(i):
            break
        q, w, ri = p[i], v[i], r[i]
        step = np.clip(0.07 * ri, 0.03, 0.6)[:, None]
        w = w - 1.5 * h2[i, None] * q / ri[:, None] ** 5 * step
        new = q + w * step
        cross = np.nonzero((q[:, 1] * new[:, 1] < 0) & (count[i] < 3))[0]
        if len(cross):
            k = q[cross, 1] / (q[cross, 1] - new[cross, 1])
            at = q[cross] + (new[cross] - q[cross]) * k[:, None]
            rad = np.hypot(at[:, 0], at[:, 2])
            ang = np.arctan2(at[:, 2], at[:, 0])
            speed = np.sqrt(0.5 / np.maximum(rad - 1, 0.5)) * 0.55
            toward = -(np.stack([-np.sin(ang), np.cos(ang)], -1) * w[cross][:, [0, 2]]).sum(1) / np.linalg.norm(w[cross], axis=1)
            boost = (np.sqrt(1 - speed ** 2) / (1 - speed * toward)) ** 3
            j = i[cross]
            hits[count[j], j] = np.stack([rad, ang, boost], -1)
            count[j] += 1
        v[i], p[i] = w, new
    fell = np.linalg.norm(p, axis=1) <= 1.05
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return hits.reshape(3, n, n, 3), v.reshape(n, n, 3), fell.reshape(n, n)


@functools.lru_cache(maxsize=None)
def horizon_sky():
    _, v, fell = bent_rays()
    lon, lat = np.arctan2(v[..., 0], v[..., 2]) / TAU, v[..., 1] / 2 + 0.5
    stars = np.zeros((1024, 2048, 3))
    r = np.random.default_rng(6)
    for y, x, b, c in zip(r.integers(1, 1023, 5200), r.integers(1, 2047, 5200), r.random(5200) ** 7, r.random(5200)):
        col = lerp(rgb("#ffd9b0"), rgb("#bcd4ff"), c)
        stars[y, x] += col * (0.25 + 6 * b)
        stars[y, x + 1] += col * 2 * b
        stars[y + 1, x] += col * 2 * b
    cloud = noise(512, 1024, 14, 1.9, 2)
    a = pick(stars, lat, lon) + (smooth(0.5, 0.95, pick(cloud, lat, lon)) ** 2)[..., None] * rgb("#3b2a78") * 0.55
    return np.where(fell[..., None], 0, a)


def horizon(t):
    hits, _, _ = bent_rays()
    gas = noise(256, 1024, 31, 1.45, 2, 0.16)
    img, clear = np.zeros(hits.shape[1:3] + (3,)), np.ones(hits.shape[1:3])
    for r, ang, boost in (np.moveaxis(h, -1, 0) for h in hits):
        ok = np.isfinite(r) & (r > 2.5) & (r < 9.5)
        r, ang, boost = (np.where(ok, a, 5.0) for a in (r, ang, boost))
        tex = 0
        for k in (0, 0.5):                            # inner gas turns faster: two passes that fade into each other
            age = (t + k) % 1
            turn = ang / TAU - (age - 0.5) * 3.4 / r ** 1.1
            tex = tex + pick(gas, (r - 2.5) / 7.2 + k * 0.37, turn) * (1 - abs(2 * age - 1))
        body = smooth(2.5, 3.1, r) * smooth(9.0, 3.8, r)
        dens = body * (0.1 + 1.1 * smooth(0.32, 0.72, tex))
        heat = np.clip(1.12 * (3.2 / r) ** 0.85 * boost ** 0.3, 0, 1.5)
        col = np.stack([heat * 1.25, heat ** 2.1 * 0.62, heat ** 4.0 * 0.32], -1)
        a = np.where(ok, np.clip(dens * 1.15, 0, 0.97), 0)
        img = img + (clear * a * boost ** 0.6 * 1.05)[..., None] * col
        clear = clear * (1 - a)
    img = img + clear[..., None] * horizon_sky()
    return finish(bloom(shrink(img), 0.42, (3, 12, 34)))


# --- Aurora: northern lights over a frozen lake ---------------------------------------
LAND = (0.62, 0.1)                     # which part of the height map is in view


@functools.lru_cache(maxsize=None)
def aurora_land():
    """Mountains, drawn from a height map: picture and coverage, for the part above the lake."""
    n, size, tile, tall = W * 2, 2048, 13.0, 1.9
    high, weight = 0, 1.0
    for k in range(6):                                # sharp ridges, with finer ones on their flanks
        r = 1 - np.abs(noise(size, size, 80 + k, 2.6, 4 * 2 ** k) - 0.5) * 3.2
        r = np.clip(r, 0, 1) ** 1.5 * weight
        high, weight = high + r * 0.46 ** k, np.clip(r * 1.6, 0, 1)
    high = high / high.max()
    gy, gx = np.gradient(high * tall * size / tile)
    normal = np.dstack([-gx, np.ones_like(high), -gy])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)
    moon = np.clip(normal @ (np.array([-0.72, 0.55, -0.42]) / 0.998), 0, 1)
    snow = smooth(0.40, 0.62, normal[..., 1] + 0.3 * (noise(size, size, 71, 1.2, 8) - 0.5))
    look = lerp(rgb("#2a4058") * 0.5, rgb("#d5e9ff"), snow[..., None]) * (0.07 + 0.85 * moon)[..., None]
    img, best = np.zeros((n, n, 3)), np.full(n, 330 * 2.0)
    rows, cols = np.arange(n)[:, None], (np.arange(n) + 0.5) / n - 0.5
    for z in np.geomspace(1.6, 10, 1300):
        u, v = cols * z / tile + LAND[0], z / tile + LAND[1]
        lift = smooth(1.6, 5.5, z) * (0.55 + 0.6 * smooth(0.03, 0.5, np.abs(cols + 0.05))) * tall
        top = 330 * 2 - (pick(high, np.full(n, v), u) * lift - 0.10) * 480 / z * 2
        a = lerp(pick(look, np.full(n, v), u), rgb("#1d4c66") * 0.7, 1 - math.exp(-0.075 * (z - 1.6)))
        fill = (rows >= top) & (rows < best)
        img = np.where(fill[..., None], a[None], img)
        best = np.minimum(best, top)
    cover = (rows >= best).astype(float)
    return shrink(img), shrink(cover[..., None])[..., 0]


def aurora(t):
    y, x = np.mgrid[0:W, 0:W].astype(float)
    lake = 330
    img = lerp(rgb("#050a22"), rgb("#123a4e"), smooth(0, lake, y)[..., None]) * 0.75
    r = np.random.default_rng(8)
    for sx, sy, b, p in zip(r.random(230) * W, r.random(230) ** 1.3 * 300, r.random(230) ** 4, r.random(230)):
        glow = 0.6 + 0.4 * math.sin(TAU * (t * (1 + int(p * 3)) + p))
        yy, xx = int(sy), min(W - 2, int(sx))
        img[yy, xx] += (0.25 + 1.8 * b) * glow
        img[yy, xx + 1] += 0.9 * b * glow
        img[yy + 1, xx] += 0.9 * b * glow
    # curtains: thousands of upright rays along a folded line; folds overlap and get brighter
    rays = noise(64, 2048, 17, 0.75, 3, 0.16)
    light = np.zeros((lake, W, 3))
    rows = np.arange(lake)[:, None]
    for i, (base, amp, tall, power, a1, a2) in enumerate(((214, 34, 125, 1.0, 0.11, 0.034), (160, 36, 105, 0.7, 0.14, 0.028),
                                                          (104, 26, 80, 0.35, 0.10, 0.034))):
        s = np.linspace(0, 1, 5200)
        ph = i * 1.9
        px = (s * 1.5 - 0.25 + a1 * np.sin(TAU * (1.3 * s + t + ph)) + a2 * np.sin(TAU * (5.1 * s - t + ph * 2))) * W
        by = base + amp * np.sin(TAU * (0.9 * s - t + ph)) + 9 * np.sin(TAU * (3.4 * s + t * 2 + ph))
        glow = pick(rays, np.full_like(s, (t + i * 0.31) % 1), s * 1.0 + i * 0.2)
        wash = 0.35 + 0.65 * np.sin(TAU * (1.2 * s + t + ph)) ** 2
        glow = (0.3 + 1.15 * smooth(0.35, 0.85, glow)) * wash * power
        col = np.clip(px, 0, W - 1).astype(int)
        ok = (px >= 0) & (px < W)
        up = by[None] - rows
        reach = tall * (0.6 + 0.8 * glow[None] / 1.6)
        shape = np.where(up > 0, np.exp(-up / reach) * smooth(0, 9, up), np.exp(up / 4) * 0.0)
        k = np.clip(up / (tall * 1.5), 0, 1)
        for ch, (g, v) in enumerate(zip(rgb("#3dffa0"), rgb("#9a4dff"))):
            tint = (g * (1 - k) ** 1.4 + v * k ** 0.8 * 1.3) * shape * glow[None]
            flat = (rows * W + col[None])[:, ok].ravel()
            light[..., ch] += np.bincount(flat, tint[:, ok].ravel(), lake * W).reshape(lake, W)
    light = blur(light, 1.6) * 0.085 + blur(light, 16) * 0.035
    img[:lake] += light
    land, cover = aurora_land()
    shine = blur(light, 40).mean((0, 1)) * 5
    img = img * (1 - cover[..., None]) + land * (0.5 + shine * 1.7)
    # the lake mirrors all of it
    k = np.arange(W - lake)
    wave = np.sin(TAU * (k[:, None] * 0.11 - t * 3 + x[lake:] / W * 1.5)) * (0.5 + k[:, None] * 0.03)
    src = np.clip(lake - 1 - k[:, None] * 1.25 + wave, 0, lake - 1).astype(int)
    img[lake:] = img[src, x[lake:].astype(int)] * (0.62 - 0.32 * smooth(0, 150, k))[:, None, None] + rgb("#06121e") * 0.5
    img[lake:lake + 2] += rgb("#7fb8c8") * 0.12

    def front(c):
        r = np.random.default_rng(2)
        c.set_source_rgb(1, 1, 1)
        for side in (0, 1):                           # the banks the trees stand on
            c.move_to(W if side else 0, 338)
            for px, py in ((60, 341), (120, 345), (185, 351), (130, 358), (60, 366), (0, 374)):
                c.line_to(W - px if side else px, py)
            c.close_path()
            c.fill()
            for i in range(13):
                far = r.random()
                x0 = i * 11 + 6 * r.random() - 6
                h = (150 - x0 * 0.72) * (0.55 + 0.5 * r.random())
                if h < 22:
                    continue
                x0 = W - x0 if side else x0
                ground = 344 + 16 * far
                layers = int(6 + h / 14)
                for j in range(layers):
                    q = j / layers
                    half = h * 0.19 * (1 - q) ** 0.85 + 1
                    yy = ground - h * q * 0.95
                    c.move_to(x0, yy - h / layers * 1.9)
                    c.line_to(x0 + half, yy)
                    c.line_to(x0 - half, yy + 1.5)
                    c.close_path()
                c.fill()
    trees = cairo_layer(front)[..., :1]
    img = img * (1 - trees) + rgb("#04101a") * 0.6 * trees

    def snow(c):
        r = np.random.default_rng(5)
        for i in range(95):
            near = r.random() ** 2
            yy = (r.random() + t * (1 + int(near * 2.9))) % 1 * (W + 20) - 10
            xx = r.random() * W + 9 * math.sin(TAU * (t * (1 + i % 2) + r.random()))
            c.arc(xx, yy, 0.7 + 1.9 * near, 0, TAU)
            c.set_source_rgba(0.9, 0.97, 1, 0.35 + 0.4 * r.random())
            c.fill()
    return finish(bloom(img, 0.45) + cairo_layer(snow) * 0.8)


ART = {f.__name__: f for f in (arclight, cyberpunk, neuromancer, horizon, aurora)}


# --- writing the files -------------------------------------------------------------------
def frame(job):
    name, i, n = job
    return ART[name](i / n).tobytes()


def write(name):
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    n = SECONDS[name] * FPS
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, name + ".mp4")
    pipe = Gst.parse_launch(
        f"appsrc name=in format=time caps=video/x-raw,format=RGB,width={W},height={W},framerate={FPS}/1 ! videoconvert ! "
        "video/x-raw,format=I420 ! x264enc pass=qual quantizer=21 speed-preset=slower key-int-max=60 ! "
        f"video/x-h264,profile=high ! mp4mux faststart=true ! filesink location={path}")
    src = pipe.get_by_name("in")
    pipe.set_state(Gst.State.PLAYING)
    ART[name](0)                                  # works out the parts that never change, once for all
    with multiprocessing.get_context("fork").Pool(6) as pool:
        for i, data in enumerate(pool.imap(frame, [(name, i, n) for i in range(n)])):
            buf = Gst.Buffer.new_wrapped(data)
            buf.pts, buf.duration = i * Gst.SECOND // FPS, Gst.SECOND // FPS
            src.emit("push-buffer", buf)
    src.emit("end-of-stream")
    done = pipe.get_bus().timed_pop_filtered(60 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    if not done or done.type == Gst.MessageType.ERROR:
        raise SystemExit(f"{name}: could not write the video")
    print(f"{path}: {n} pictures, {os.path.getsize(path) / 1e6:.1f} MB")


def thumbs():
    import time
    sys.path.insert(0, os.path.dirname(os.path.dirname(OUT)))
    from arcglow import config, screens
    now = time.struct_time((2026, 1, 1, 10, 24, 0, 3, 1, 0))
    for name in ART:
        cfg = config.clean({"lcd": {"mode": "theme", "theme": name, "metrics": ["cpu_temp"]}})["lcd"]
        source = screens.VideoSource({**cfg, "path": os.path.join(OUT, name + ".mp4")}, own=True)
        for _ in range(40):
            img = source.frame({}).copy()
        source.close()
        layer = screens.DRAW[name](screens.readings(cfg, {"cpu_temp": 52, "gpu_temp": 48, "cpu_load": 36, "gpu_load": 71}), cfg, now)
        img.paste(layer, (0, 0), layer)
        img.resize((208, 208), Image.LANCZOS).save(os.path.join(OUT, name + ".jpg"), quality=90)


def main(args):
    for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    if args[:1] == ["--still"]:
        for name in args[2:] or ART:
            ART[name](0.3).save(os.path.join(args[1], name + ".png"))
        return
    if args == ["--thumbs"]:
        return thumbs()
    for name in args or ART:
        write(name)


if __name__ == "__main__":
    main(sys.argv[1:])
