# SPDX-License-Identifier: GPL-2.0-or-later
"""Lian Li UNI HUB for UNI FAN AL V2 (0cf2:a104).

Protocol knowledge from OpenRGB (GPL-2.0-or-later) and lian-li-linux (MIT).
Each of the four ports drives two rings per fan: 8 inner and 12 outer LEDs.
"""
import threading
import time

import numpy as np

from ..hid import HidDevice, enumerate_hid
from .base import Device, Zone, as_rgb, level5

RID = 0xE0
INNER, OUTER = 8, 12
PER_FAN = INNER + OUTER
MAX_FANS = 6
OUT_SIZE = 353           # report id + 352 bytes, from the HID descriptor
SPEED = (0x02, 0x01, 0x00, 0xFF, 0xFE)
BRIGHT = (0x04, 0x03, 0x02, 0x01, 0x00)
MAX_SUM = 460            # vendor limit for R+G+B per LED

# name: (inner mode, outer mode, number of colours used)
BUILTIN = {
    "Rainbow": (5, 43, 0), "Rainbow Morph": (4, 4, 0), "Color Cycle": (24, 46, 6),
    "Breathing": (2, 2, 1), "Meteor": (25, 25, 6), "Runway": (26, 26, 6),
    "Mixing": (35, 50, 6), "Tide": (37, 51, 6), "Scan": (38, 52, 6),
    "Wave": (30, 59, 6), "Spring": (31, 60, 6), "Tail Chasing": (32, 61, 6),
    "Stack": (36, 67, 6), "Colorful City": (40, 56, 6), "Render": (41, 57, 6),
    "Twinkle": (42, 58, 6),
}


def limit(rgb):
    """Scale each LED so that R+G+B never exceeds the vendor limit."""
    total = rgb.sum(axis=1, keepdims=True).astype(float)
    scale = np.minimum(1.0, MAX_SUM / np.maximum(total, 1))
    return (rgb * scale).astype(np.uint8)


def color_packet(port, rgb):
    """The hub wants its bytes in R, B, G order."""
    pkt = bytearray(OUT_SIZE)
    pkt[0], pkt[1] = RID, 0x30 | port
    data = limit(rgb)[:, [0, 2, 1]].tobytes()
    pkt[2:2 + len(data)] = data
    return bytes(pkt)


class UniHubAlV2(Device):
    key = "unihub"
    name = "Lian Li UNI FAN AL V2"
    max_fps = 15

    @classmethod
    def find(cls, config):
        return [cls(n.path, config.get("unihub", {})) for n in enumerate_hid()
                if (n.vid, n.pid) == (0x0CF2, 0xA104)]

    def __init__(self, path, config, hid=None):
        super().__init__()
        self.lock = threading.RLock()
        self.hid = hid or HidDevice(path)
        fw = self._query(0x01)
        if fw[1:5] != bytes((0xE0, 0x50, 0x80, 0xC6)):
            raise OSError("unexpected UNI hub firmware id " + fw[1:6].hex())
        self.info = {"firmware": f"{fw[5] >> 4}.{fw[5] & 15}", "path": path}
        rpm = self.read_rpm()
        self.fans = self._fan_counts(config.get("fans"), rpm)
        for port, n in enumerate(self.fans):
            if not n:
                continue
            ring = np.concatenate([np.arange(INNER) / INNER, np.arange(OUTER) / OUTER])
            self.zones.append(Zone(f"unihub.{port}", f"Fans on port {port + 1}",
                                   np.tile(ring, n), layout="fans",
                                   builtin=list(BUILTIN)))
            self._quantity(port)

    @staticmethod
    def _fan_counts(configured, rpm):
        """None in the config means: 3 fans on every port that reports a speed."""
        out = []
        for port in range(4):
            n = configured[port] if configured and port < len(configured) else None
            out.append((3 if rpm[port] else 0) if n is None else max(0, min(MAX_FANS, int(n))))
        return out

    def _feature(self, *data):
        with self.lock:
            self.hid.send_feature(bytes((RID,) + data).ljust(7, b"\0"))
            time.sleep(0.005)

    def _query(self, what):
        with self.lock:
            self.hid.send_feature(bytes((RID, 0x50, what, 0, 0, 0, 0)))
            time.sleep(0.02)
            return self.hid.get_input(RID, 65)

    def _quantity(self, port):
        self._feature(0x10, 0x60, port + 1, self.fans[port])

    def _show(self):
        """The hub may hold back new colours until it gets this."""
        self._feature(0x60, 0x00, 0x01)

    def _ring(self, ring_port, rgb, mode, speed=0, direction=0, brightness=0):
        with self.lock:
            self.hid.write(color_packet(ring_port, rgb))
            time.sleep(0.005)
            self._feature(0x10 | ring_port, mode, speed, direction, brightness)

    def adjust(self, zone_id, rgb, trim, blink=None):
        """Match fans whose LEDs differ a little.

        trim: {"unihub.PORT/FAN": [red, green, blue] in percent}; blink: (fan, on) or None.
        The limit comes first, or it would brighten the other two colours again.
        """
        fans = {i: trim.get(f"{zone_id}/{i}") for i in range(len(rgb) // PER_FAN)}
        if not any(fans.values()) and not blink:
            return rgb
        out = limit(rgb).reshape(-1, PER_FAN, 3).astype(float)
        if blink and blink[0] < len(out):
            out[blink[0]] = 153 if blink[1] else 0
        for i, t in fans.items():
            if t:
                out[i] *= np.array(t) / 100
        return np.rint(out).astype(np.uint8).reshape(-1, 3)

    def write(self, frames):
        for zid, rgb in frames.items():
            port = int(zid.split(".")[1])
            fans = rgb.reshape(-1, PER_FAN, 3)
            self._ring(port * 2, fans[:, :INNER].reshape(-1, 3), 0x01)
            self._ring(port * 2 + 1, fans[:, INNER:].reshape(-1, 3), 0x01)
            self._quantity(port)
        self._show()

    def set_builtin(self, zone_id, spec):
        port = int(zone_id.split(".")[1])
        inner, outer, slots = BUILTIN[spec["builtin"]]
        colors = np.array([as_rgb(c) for c in spec["colors"]] or [(0, 0, 0)], np.uint8)
        speed, bright = SPEED[level5(spec["speed"])], BRIGHT[level5(spec["brightness"])]
        if spec["brightness"] == 0:
            bright = 0x08
        for ring, mode, leds in ((port * 2, inner, INNER), (port * 2 + 1, outer, OUTER)):
            if slots == 1:      # full per-LED data, one colour per fan
                rgb = np.repeat(colors[np.arange(MAX_FANS) % len(colors)], leds, axis=0)
            else:               # a palette of six per fan
                rgb = np.tile(colors[np.arange(6) % len(colors)], (MAX_FANS, 1))
            self._ring(ring, rgb, mode, speed, int(spec["reverse"]), bright)
        self._quantity(port)
        self._show()

    # --- fan speed -----------------------------------------------------------
    def read_rpm(self):
        d = self._query(0x00)
        return [d[2 + i * 2] << 8 | d[3 + i * 2] for i in range(4)]

    def set_speed(self, port, percent):
        self._feature(0x20 | port, 0x00, max(0, min(100, int(percent))))

    def close(self):
        self.hid.close()
