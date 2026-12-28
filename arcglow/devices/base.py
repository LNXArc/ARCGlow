# SPDX-License-Identifier: GPL-2.0-or-later
from dataclasses import dataclass, field

import numpy as np


@dataclass
class Zone:
    """A group of LEDs that shows one effect.

    pos holds one value in 0..1 per LED: where along the effect it sits.
    direct is False when the hardware only runs built-in effects.
    """
    id: str
    name: str
    pos: np.ndarray
    direct: bool = True
    layout: str = "strip"            # "strip", "fans" or "single" (used by the GUI)
    builtin: list = field(default_factory=list)   # names of hardware effects
    grid: list = field(default_factory=list)      # [x, y] per LED in key widths, for the drawing in the window
    device: str = ""                 # when one driver runs several devices: which one this belongs to

    @property
    def count(self):
        return len(self.pos)

    def describe(self):
        return {"id": self.id, "name": self.name, "count": self.count, "device": self.device,
                "direct": self.direct, "layout": self.layout, "builtin": self.builtin, "grid": self.grid}


class Unavailable(Exception):
    """Raised by find() to say why there is nothing: (status, message)"""


class Device:
    key = ""
    name = ""
    max_fps = 20

    def __init__(self):
        self.zones = []
        self.info = {}

    def poll(self):
        """Called before every picture. True when the zones have changed."""
        return False

    def closest(self, zone, effect):
        """For zones that aren't direct: the hardware effect that comes closest, or None."""
        return None

    def write(self, frames):
        """frames: {zone_id: uint8 array (n, 3) in RGB}. Only changed zones are given."""
        raise NotImplementedError

    def adjust(self, zone_id, rgb, trim, blink=None):
        """Colour matching just before write(). trim: {zone_id: [red, green, blue] in percent}"""
        t = trim.get(zone_id)
        return np.rint(rgb * (np.array(t) / 100)).astype(np.uint8) if t else rgb

    def set_builtin(self, zone_id, spec):
        """Start a hardware effect. spec as in effects.normalize()."""
        raise NotImplementedError

    def close(self):
        pass


def as_rgb(value):
    """'#rrggbb' -> (r, g, b)"""
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def level5(percent):
    """0..100 -> 0..4"""
    return max(0, min(4, round(percent / 25)))
