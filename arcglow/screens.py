# SPDX-License-Identifier: GPL-2.0-or-later
"""The designed cooler screens: a moving background with live readings on top.

The backgrounds are short loops in data/screens, drawn by tools/make_screens.py.
The readings are only drawn again when a number changes.
"""
import functools
import math
import os
import time

import cairo
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .config import SCREENS
from .lcd import SIZE, VideoSource, font, fraction, label, shown, value_text

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "screens")
SPARE = ("cpu_temp", "gpu_temp", "cpu_load", "gpu_load", "ram_load")
HOT = 0.86                               # of the gauge: about 86 °C for the processor
K = 2                                    # drawn at twice the size, then made smaller
LATO = "/usr/share/fonts/truetype/lato/Lato-%s.ttf"
MONO = "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono[wght].ttf"


@functools.lru_cache(maxsize=64)
def face(name, size):
    """A font for one of the designs, or the usual one where it is not installed."""
    path = MONO if name == "mono" else LATO % name
    if os.path.exists(path):
        f = ImageFont.truetype(path, size)
        if name == "mono":
            f.set_variation_by_axes([700])
        return f
    return font(size, {"Light": 300, "Regular": 400}.get(name, 700))


def readings(cfg, sensors):
    """[(name, number, unit, 0 to 1, too hot)] for as many places as the design has."""
    places = SCREENS[cfg["theme"]][1]
    keys = shown(cfg, sensors)
    keys += [k for k in SPARE if k not in keys]
    out = []
    for k in keys[:places]:
        text, unit = value_text(k, sensors)
        if unit == "MHz" and text != "--":
            text, unit = f"{float(text) / 1000:.1f}", "GHz"
        part = fraction(k, sensors)
        name = {"cpu_temp": "CPU", "gpu_temp": "GPU", "gpu_mem": "GPU MEM", "fan_rpm": "FANS"}.get(k, label(k))
        out.append((name, text, unit, part, unit == "°C" and part >= HOT))
    return out


class Layer:
    """A see-through picture in 480 x 480 units."""

    def __init__(self):
        self.img = Image.new("RGBA", (SIZE * K, SIZE * K))
        self.d = ImageDraw.Draw(self.img)

    def text(self, x, y, s, f, fill, anchor="mm", spread=0):
        name, size = f
        fnt = face(name, round(size * K)) if name != "Ubuntu" else font(round(size * K), 700)
        if not spread:
            self.d.text((x * K, y * K), s, font=fnt, fill=fill, anchor=anchor)
            return self.d.textlength(s, font=fnt) / K
        widths = [self.d.textlength(c, font=fnt) / K + spread for c in s]          # spaced-out capitals
        total = sum(widths) - spread
        x -= {"l": 0, "m": total / 2, "r": total}[anchor[0]]
        for c, w in zip(s, widths):
            self.d.text((x * K, y * K), c, font=fnt, fill=fill, anchor="l" + anchor[1])
            x += w
        return total

    def width(self, s, f):
        name, size = f
        return self.d.textlength(s, font=face(name, round(size * K)) if name != "Ubuntu" else font(round(size * K), 700)) / K

    def fit(self, s, f, room):
        """The font, made smaller until the text fits."""
        w = self.width(s, f)
        return f if w <= room else (f[0], f[1] * room / w)

    def poly(self, points, fill):
        self.d.polygon([(x * K, y * K) for x, y in points], fill=fill)

    def rect(self, x0, y0, x1, y1, fill=None, radius=0, outline=None, width=1):
        self.d.rounded_rectangle((x0 * K, y0 * K, x1 * K, y1 * K), radius * K, fill, outline, round(width * K))

    def done(self, color, size, strength, back=None, lines=None):
        """The finished picture, with light (or a shadow) round everything and `back` behind it."""
        img = self.img.resize((SIZE, SIZE), Image.BOX)
        a = img.getchannel("A")
        if lines:
            img.putalpha(ImageChops.multiply(a, lines))
        out = Image.new("RGBA", img.size, tuple(color) + (0,))
        out.putalpha(a.filter(ImageFilter.GaussianBlur(size)).point([min(255, int(v * strength)) for v in range(256)]))
        if back:
            out = Image.alpha_composite(back, out)
        out.alpha_composite(img)
        return out


@functools.lru_cache(maxsize=8)
def shade(box, color, soft, round_=False):
    """A soft dark patch that keeps text readable."""
    img = Image.new("RGBA", (SIZE, SIZE), tuple(color[:3]) + (0,))
    d = ImageDraw.Draw(img)
    (d.ellipse if round_ else d.rectangle)(box, fill=color)
    return img.filter(ImageFilter.GaussianBlur(soft))


@functools.lru_cache(maxsize=1)
def scan_lines():
    """Every fourth line a little darker, like an old tube."""
    img = Image.new("L", (SIZE, SIZE), 255)
    d = ImageDraw.Draw(img)
    for y in range(0, SIZE, 4):
        d.line((0, y, SIZE, y), fill=140)
    return img


def small(unit):
    return unit.replace("°C", "°")


# --- the five designs: readings in, picture out ------------------------------------
def arclight(r, cfg, now):
    cyan, white, dim, ember = (86, 220, 238), (240, 251, 255), (159, 180, 191), (255, 122, 52)
    a = Layer()
    name, text, unit, part, hot = r[0]
    f = a.fit(text, ("Ubuntu", 104), 170)
    w = a.width(text, f)
    a.text(240, 208, text, f, ember if hot else white)
    if unit in ("°C", "%"):
        a.text(240 + w / 2 + 3, 208 - f[1] * 0.36, small(unit), ("Ubuntu", 40 if unit == "°C" else 28), cyan, "lt")
    else:
        a.text(240, 262, unit, ("Ubuntu", 22), cyan)
    a.text(240, 144, name, ("Ubuntu", 25), dim, spread=2)
    for i, (name, text, unit, part, hot) in enumerate(r[1:4]):
        x = 36 + i * 138
        a.rect(x, 376, x + 132, 448, (5, 12, 17, 222), 12, (71, 142, 164, 255), 1.2)
        a.text(x + 66, 391, name, a.fit(name, ("Ubuntu", 18), 116), dim)
        s = text + (small(unit) if unit in ("°C", "%") else " " + unit)
        a.text(x + 66, 416, s, a.fit(s, ("Ubuntu", 34), 118), ember if hot else white)
        a.rect(x + 14, 436, x + 118, 440, (26, 43, 52, 255), 2)
        if part > 0.03:
            a.rect(x + 14, 436, x + 14 + 104 * part, 440, (ember if hot else cyan) + (255,), 2)
    return a.done((20, 190, 235), 7, 0.7, shade((156, 128, 324, 296), (3, 9, 13, 235), 17, True))


# Angular numbers for the Cyberpunk panel, as lines on a grid 4 wide and 7 high.
STROKES = {"0": [((4, 0), (0, 0), (0, 7), (3.1, 7), (4, 6.1), (4, 0), (0, 0))], "1": [((0.9, 0), (2.6, 0), (2.6, 7))],
           "2": [((0, 0), (4, 0), (4, 3.5), (0, 3.5), (0, 7), (4, 7))],
           "3": [((0, 0), (4, 0), (4, 6.1), (3.1, 7), (0, 7)), ((0.9, 3.5), (4, 3.5))],
           "4": [((0, 0), (0, 3.9), (4, 3.9)), ((3.4, 1.2), (3.4, 7))],
           "5": [((4, 0), (0, 0), (0, 3.5), (4, 3.5), (4, 6.1), (3.1, 7), (0, 7))],
           "6": [((4, 0), (0.9, 0), (0, 0.9), (0, 7), (4, 7), (4, 3.5), (0, 3.5))],
           "7": [((0, 0), (4, 0), (4, 1.8), (1.7, 7))],
           "8": [((0, 3.5), (0, 0), (4, 0), (4, 7), (0, 7), (0, 3.5), (4, 3.5))],
           "9": [((4, 3.5), (0, 3.5), (0, 0), (4, 0), (4, 6.1), (3.1, 7), (0, 7))],
           "-": [((0.6, 3.5), (3.4, 3.5))], ".": [((0, 6.9), (0.9, 6.9))]}


def angular(s, height, color, room):
    """Text in the angular numbers, as a picture at K times the size and at most `room` wide."""
    u = height * K / 8
    wide = {".": 0.9}
    s = "".join(c for c in s if c in STROKES)
    units = sum(wide.get(c, 4) + 1.75 for c in s) or 1
    h = min(1.42 * u, room * K / units)               # wide numbers, narrower when there are many
    width = units * h
    surface = cairo.ImageSurface(cairo.FORMAT_A8, math.ceil(width) + 4, math.ceil(height * K) + 2)
    c = cairo.Context(surface)
    c.set_line_width(u * 1.05)
    c.set_line_join(cairo.LINE_JOIN_MITER)
    c.set_miter_limit(3)
    x = 0.55 * h
    for ch in s:
        for line in STROKES[ch]:
            for i, (px, py) in enumerate(line):
                (c.line_to if i else c.move_to)(x + px * h, (py + 0.5) * u)
            c.stroke()
        x += (wide.get(ch, 4) + 1.75) * h
    c.set_operator(cairo.OPERATOR_CLEAR)              # one thin cut through all of them
    c.rectangle(0, 5.05 * u, width + 4, 0.22 * u)
    c.fill()
    surface.flush()
    mask = Image.frombuffer("L", (surface.get_width(), surface.get_height()), bytes(surface.get_data()), "raw", "L",
                            surface.get_stride(), 1)
    out = Image.new("RGBA", mask.size, tuple(color) + (0,))
    out.putalpha(mask)
    return out


def cyberpunk(r, cfg, now):
    yellow, black, cyan, pink = (252, 238, 10), (12, 8, 20), (5, 232, 245), (255, 42, 109)
    a = Layer()
    name, text, unit, part, hot = r[0]
    x0, y0, x1, y1 = 26, 292, 296, 446
    panel = [(x0, y0), (x1 - 86, y0), (x1 - 72, y0 + 12), (x1, y0 + 12), (x1, y1 - 26), (x1 - 26, y1), (x0 + 60, y1),
             (x0 + 50, y1 - 8), (x0, y1 - 8)]
    a.poly([(x + 5, y + 5) for x, y in panel], (5, 217, 232, 235))
    a.poly(panel, (pink if hot else yellow) + (255,))
    a.text(x0 + 16, y0 + 25, name, a.fit(name, ("Black", 25), 160), black, "lm", spread=1.5)
    for i in range(7):                                # warning stripes
        q = x1 - 82 + i * 10
        a.poly([(q + 5, y0 + 20), (q + 10, y0 + 20), (q + 5, y0 + 30), (q, y0 + 30)], black + (255,))
    num = angular(text, 80, black, 196 if len(unit) < 3 else 176)
    a.img.alpha_composite(num, ((x0 + 13) * K, (y0 + 41) * K))
    a.text(x0 + 15 + num.width / K, y0 + 42, unit, ("Black", 31 if len(unit) < 3 else 24), black, "lt")
    for i in range(14):                               # load, in slanted steps
        q = x0 + 16 + i * 15.5
        on = i < round(part * 14)
        a.poly([(q + 4, 424), (q + 15, 424), (q + 11, 433), (q, 433)], black + (255,) if on else tuple(int(v * 0.8) for v in (pink if hot else yellow)) + (255,))
    for i, (name, text, unit, part, hot) in enumerate(r[1:4]):
        y = 292 + i * 52
        a.poly([(308, y), (454, y), (454, y + 34), (442, y + 46), (308, y + 46)], (10, 6, 24, 225))
        a.poly([(308, y), (313, y), (313, y + 46), (308, y + 46)], (pink if hot else cyan) + (255,))
        a.text(322, y + 13, name, a.fit(name, ("Black", 16), 122), pink, "lm")
        s = text + (small(unit) if unit in ("°C", "%") else " " + unit)
        a.text(322, y + 32, s, a.fit(s, ("Black", 27), 118), pink if hot else cyan, "lm")
    return a.done((0, 0, 0), 6, 0.7)


def neuromancer(r, cfg, now):
    jade, pale, dim, red = (54, 240, 160), (214, 255, 236), (120, 190, 164), (255, 70, 84)
    a = Layer()
    for x0, y0, x1, y1 in ((22, 30, 268, 188), (18, 342, 462, 458)):
        a.rect(x0, y0, x1, y1, (2, 14, 10, 205), 3, (54, 240, 160, 120), 1.2)
        for x, y, sx, sy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):      # corner marks
            for w, h in ((16, 3), (3, 16)):
                a.rect(min(x, x + sx * w), min(y, y + sy * h), max(x, x + sx * w), max(y, y + sy * h), jade + (255,))
    name, text, unit, part, hot = r[0]
    a.text(38, 55, "> " + name.lower(), a.fit("> " + name.lower(), ("mono", 28), 216), jade, "lm")
    f = a.fit(text, ("mono", 114), 172 if len(unit) < 3 else 150)
    w = a.text(36, 123, text, f, red if hot else pale, "lm")
    a.text(40 + w, 123 - f[1] * 0.36, unit, ("mono", 31), jade, "lt")
    if now.tm_sec % 2 == 0:
        a.rect(43 + w, 141, 59 + w, 163, jade + (255,))
    for i, (name, text, unit, part, hot) in enumerate(r[1:4]):
        y = 366 + i * 35
        c = red if hot else pale
        a.text(34, y, name.lower(), a.fit(name.lower(), ("mono", 25), 116), dim, "lm")
        for j in range(12):
            on = j < round(part * 12)
            a.rect(162 + j * 13, y - 9, 171 + j * 13, y + 9, (red if hot else jade) + (255 if on else 50,))
        s = text + (unit if unit in ("°C", "%") else " " + unit)
        a.text(446, y, s, a.fit(s, ("mono", 28), 118), c, "rm")
    return a.done((20, 226, 140), 6, 0.55, lines=scan_lines())


def horizon(r, cfg, now):
    white, warm, dim, red = (255, 246, 232), (255, 190, 116), (226, 196, 164), (255, 92, 60)
    a = Layer()
    name, text, unit, part, hot = r[0]
    tail = small(unit)
    f = a.fit(text, ("Light", 88), 136 if len(tail) < 2 else 112)
    w = a.width(text, f)
    x = 240 if len(tail) < 2 else 226
    a.text(x, 166, text, f, red if hot else white)
    a.text(x + 2 + w / 2, 166 - f[1] * 0.35, tail, ("Light", 40 if tail == "°" else 24 if tail == "%" else 19), warm, "lt")
    a.text(240, 114, name, a.fit(name, ("Regular", 21), 92), warm, spread=1.5)
    for i, (name, text, unit, part, hot) in enumerate(r[1:4]):
        x = 92 + i * 148
        a.text(x, 402, name, a.fit(name, ("Regular", 19), 118), dim, spread=1.5)
        s = text + (small(unit) if unit in ("°C", "%") else " " + unit)
        a.text(x, 434, s, a.fit(s, ("Light", 43), 134), red if hot else white)
        if i:
            a.rect(x - 74.5, 398, x - 73.5, 450, (255, 190, 116, 110))
    return a.done((0, 0, 0), 5, 0.9, shade((10, 388, 470, 470), (0, 0, 0, 175), 16))


def aurora(r, cfg, now):
    white, mint, dim, red = (255, 255, 255), (126, 255, 196), (206, 226, 236), (255, 120, 110)
    a = Layer()
    clock = time.strftime("%H:%M" if cfg["clock24"] else "%I:%M", now)
    a.text(240, 92, clock if cfg["clock24"] else clock.lstrip("0"), ("Light", 122), white)
    a.text(240, 170, time.strftime("%A, %-d %B", now), ("Regular", 26), white)
    for i, (name, text, unit, part, hot) in enumerate(r[:3]):
        x = 92 + i * 148
        a.text(x, 396, name, a.fit(name, ("Regular", 20), 124), dim, spread=1)
        s = text + (small(unit) if unit in ("°C", "%") else " " + unit)
        a.text(x, 426, s, a.fit(s, ("Regular", 38), 130), red if hot else white)
        a.rect(x - 50, 449, x + 50, 453, (255, 255, 255, 60), 2)
        if part > 0.04:
            a.rect(x - 50, 449, x - 50 + 100 * part, 453, (red if hot else mint) + (255,), 2)
    return a.done((2, 14, 26), 7, 1.15)


DRAW = {f.__name__: f for f in (arclight, cyberpunk, neuromancer, horizon, aurora)}


def glitch(img, n):
    """Now and then a few strips jump sideways, for about a fifth of a second."""
    k = n % 170
    if k > 4:
        return img
    img = img.copy()
    for i in range(4):
        v = (n // 2 * 7919 + i * 104729) % 9973
        y, h, dx = 40 + v % 400, 8 + v % 27, v % 31 - 15
        strip = img.crop((0, y, SIZE, y + h))
        red, green, blue = strip.split()
        strip = Image.merge("RGB", (ImageChops.offset(red, dx + 5, 0), ImageChops.offset(green, dx, 0),
                                    ImageChops.offset(blue, dx - 5, 0)))
        img.paste(strip, (0, y))
    return img


class ThemeSource(VideoSource):
    def __init__(self, cfg):
        path = os.path.join(DIR, cfg["theme"] + ".mp4")
        if not os.path.isfile(path):
            raise ValueError("the background of this screen is missing; run install.sh again")
        super().__init__({**cfg, "path": path, "fit": "cover", "overlay": False}, own=True)
        self.key = self.layer = None
        self.n = 0

    def frame(self, sensors):
        img = super().frame(sensors)
        now, theme = time.localtime(), self.cfg["theme"]
        r = readings(self.cfg, sensors)
        key = (r, now[:5], now.tm_sec % 2 if theme == "neuromancer" else 0)
        if key != self.key:
            self.key, self.layer = key, DRAW[theme](r, self.cfg, now)
        img = img.copy()
        img.paste(self.layer, (0, 0), self.layer)
        self.n += 1
        return glitch(img, self.n) if theme == "cyberpunk" else img
