# SPDX-License-Identifier: GPL-2.0-or-later
"""Software lighting effects. Every effect is a pure function of time and position,
so all devices stay in step without talking to each other."""
import colorsys
import math

import numpy as np

from .devices.base import as_rgb

# key: (label, colours used: 0 = none, uses speed)
EFFECTS = {
    "static": ("Static", 1, False), "breathing": ("Breathing", 4, True),
    "cycle": ("Color cycle", 0, True), "rainbow": ("Rainbow", 0, True),
    "wave": ("Color wave", 4, True), "comet": ("Comet", 1, True),
    "twinkle": ("Twinkle", 2, True), "temperature": ("Temperature", 3, False),
    "builtin": ("Hardware effect", 4, True), "off": ("Off", 0, False),
}
DEFAULT = {"type": "rainbow", "colors": ["#00c8ff", "#7a2cff"], "speed": 50,
           "brightness": 100, "reverse": False, "builtin": "Rainbow", "sensor": "cpu_temp"}
STATIC = {"static", "off", "builtin"}


def normalize(spec):
    """Fill gaps and clamp values so that bad config can never reach a device."""
    out = dict(DEFAULT)
    out.update({k: v for k, v in (spec or {}).items() if k in DEFAULT})
    if out["type"] not in EFFECTS:
        out["type"] = "static"
    colors = []
    for c in out["colors"] if isinstance(out["colors"], list) else []:
        try:
            colors.append("#%02x%02x%02x" % as_rgb(c))
        except (ValueError, AttributeError):
            pass
    out["colors"] = colors[:6] or ["#ffffff"]
    for k in ("speed", "brightness"):
        try:
            out[k] = max(0, min(100, int(out[k])))
        except (TypeError, ValueError):
            out[k] = DEFAULT[k]
    out["reverse"] = bool(out["reverse"])
    return out


def hue(h):
    """Array of hues (0..1) -> RGB floats in 0..255."""
    k = (np.asarray(h)[:, None] * 6 + np.array([5.0, 3.0, 1.0])) % 6
    return 255 * (1 - np.clip(np.minimum(k, 4 - k), 0, 1))


def gradient(colors, x, loop=True):
    pts = np.array([as_rgb(c) for c in colors], float)
    if len(pts) == 1:
        return np.repeat(pts, len(x), axis=0)
    if loop:
        pts = np.vstack([pts, pts[:1]])
        x = np.mod(x, 1)
    grid = np.linspace(0, 1, len(pts))
    return np.stack([np.interp(x, grid, pts[:, i]) for i in range(3)], axis=1)


def deepen(rgb):
    """Screen colours (0..255) -> what an LED needs to look the same.

    An LED shines in proportion to its number, a screen does not. Without this,
    mixed colours look pale and dark ones far too bright.
    """
    return 255 * (np.asarray(rgb, float) / 255) ** 2.2


def deepen_hex(color):
    return "#%02x%02x%02x" % tuple(int(round(v)) for v in deepen(as_rgb(color)))


def trim_hex(color, trim):
    """trim: [red, green, blue] in percent"""
    return "#%02x%02x%02x" % tuple(round(v * t / 100) for v, t in zip(as_rgb(color), trim))


def render(spec, pos, t, sensors=None, master=100, deep=False):
    """Colours for LEDs at pos at time t, as a uint8 array (n, 3)."""
    kind, n = spec["type"], len(pos)
    rate = 0.05 * 24 ** (spec["speed"] / 100)       # 0.05 .. 1.2 turns per second
    phase = t * rate
    p = 1 - pos if spec["reverse"] else pos
    colors = spec["colors"]
    if kind == "off":
        out = np.zeros((n, 3))
    elif kind == "breathing":
        c = np.array(as_rgb(colors[int(phase) % len(colors)]), float)
        out = np.tile(c * (0.5 - 0.5 * math.cos(2 * math.pi * phase)) ** 1.5, (n, 1))
    elif kind == "cycle":
        out = np.tile(np.array(colorsys.hsv_to_rgb(phase * 0.3 % 1, 1, 1)) * 255, (n, 1))
    elif kind == "rainbow":
        out = hue((p - phase) % 1)
    elif kind == "wave":
        out = gradient(colors, p - phase)
    elif kind == "comet":
        behind = (phase - p) % 1                    # distance behind the head
        out = np.array(as_rgb(colors[0]), float) * (np.clip(1 - behind / 0.55, 0, 1) ** 2)[:, None]
    elif kind == "twinkle":
        i = np.arange(n) + 1
        seed = np.modf(np.sin(i * 12.9898) * 43758.5453)[0] % 1
        glow = np.clip(np.sin(2 * math.pi * (phase * (0.5 + seed) + seed * 7)), 0, 1) ** 3
        pick = np.array([as_rgb(c) for c in colors], float)[(seed * 997).astype(int) % len(colors)]
        out = pick * glow[:, None]
    elif kind == "temperature":
        value = (sensors or {}).get(spec["sensor"])
        lo, hi = (28, 45) if spec["sensor"] == "coolant" else (35, 85)
        x = 0.0 if value is None else min(1.0, max(0.0, (value - lo) / (hi - lo)))
        ramp = colors if len(colors) >= 2 else ["#0080ff", "#ffb000", "#ff1000"]
        out = np.repeat(gradient(ramp, np.array([x]), loop=False), n, axis=0)
    else:
        out = np.tile(np.array(as_rgb(colors[0]), float), (n, 1))
    if deep:                                        # before dimming, which is linear already
        out = deepen(np.clip(out, 0, 255))
    scale = spec["brightness"] / 100 * master / 100
    return np.clip(np.round(out * scale), 0, 255).astype(np.uint8)
