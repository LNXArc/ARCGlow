# SPDX-License-Identifier: GPL-2.0-or-later
"""Gigabyte RGB Fusion 2 over USB, ITE IT5711 (048d:5711).

Ported from OpenRGB's GigabyteRGBFusion2USBController (GPL-2.0-or-later).
The zone table is the one OpenRGB lists for the B650E AORUS STEALTH ICE.
Nothing here is ever saved to the controller's flash (no 0x5E command).
"""
import struct
import time

import numpy as np

from .. import catalog
from ..hid import HidDevice, enumerate_hid
from .base import Device, Zone

RID = 0xCC
BOARD = "B650E AORUS STEALTH ICE"      # many boards have this chip, each with its lights in other places
SINGLES = [("led_c", "12V RGB header (LED_C)", 4),
           ("io_cover", "I/O cover", 9),
           ("chipset", "Chipset accent", 10)]
# id, name, ARGB register, bit that turns the built-in effect off, calibration slot
STRIPS = [("argb1", "ARGB header 1", 0x58, 0x01, 0),
          ("argb2", "ARGB header 2", 0x59, 0x02, 1),
          ("argb3", "ARGB header 3", 0x62, 0x08, 2)]
MAX_STRIP = 256


def effect_packet(led, rgb):
    """Static colour for one LED group."""
    header = 0x20 + led if led < 8 else 0x90 + led - 8
    pkt = bytearray(64)
    struct.pack_into("<BBIIBBBBI", pkt, 0, RID, header, 1 << led, 0, 0,
                     1, 255, 0, int(rgb[0]) << 16 | int(rgb[1]) << 8 | int(rgb[2]))
    return bytes(pkt)


def strip_packets(register, rgb, order):
    """order: byte index of (r, g, b) as calibrated in the controller."""
    data = np.empty_like(rgb)
    for channel, index in enumerate(order):
        data[:, index] = rgb[:, channel]
    raw = data.tobytes()
    for off in range(0, len(raw), 57):
        chunk = raw[off:off + 57]
        yield (struct.pack("<BBHB", RID, register, off, len(chunk)) + chunk).ljust(64, b"\0")


def decode_order(value):
    order = (value >> 16 & 0xFF, value >> 8 & 0xFF, value & 0xFF)
    return order if sorted(order) == [0, 1, 2] else (1, 0, 2)   # GRB is the usual one


def count_code(n):
    return 0 if n <= 32 else 1 if n <= 64 else 2


class GigabyteFusion(Device):
    key = "gigabyte"
    name = "Gigabyte AORUS motherboard"
    max_fps = 20

    @staticmethod
    def knows_board():
        return catalog.board()[1].lower() == BOARD.lower()

    @classmethod
    def find(cls, config):
        if not cls.knows_board():
            return []
        return [cls(n.path, config.get("gigabyte", {})) for n in enumerate_hid()
                if (n.vid, n.pid) == (0x048D, 0x5711) and n.has_report(RID)]

    def __init__(self, path, config, hid=None):
        super().__init__()
        self.hid = hid or HidDevice(path)
        a, b = self._read(0x60), self._read(0x61)
        fw = a[4:8]
        self.info = {"firmware": ".".join(map(str, fw)), "path": path,
                     "chip": a[12:40].split(b"\0")[0].decode("ascii", "replace")}
        cal = struct.unpack_from("<II", a, 44) + struct.unpack_from("<IIII", b, 4)
        self.order = [decode_order(v) for v in cal]
        if a[11] & 0x02:
            self._cc(0x48, 0)              # leave Windows "lamp array" mode
        for reg in [*range(0x20, 0x28), 0x90, 0x91, 0x92]:
            self._cc(reg)
        self._cc(0x28, 0xFF, 0x07)
        self._cc(0x31, 0)                  # audio beat mode off

        counts = [max(0, min(MAX_STRIP, int(n))) for n in (config.get("argb") or [0, 0, 0])]
        counts = (counts + [0, 0, 0])[:3]
        self.single, self.strip, disabled = {}, {}, 0
        for zid, name, led in SINGLES:
            zid = "gigabyte." + zid
            self.single[zid] = led
            self.zones.append(Zone(zid, name, np.zeros(1), layout="single"))
        for (zid, name, reg, bit, slot), n in zip(STRIPS, counts):
            if n:
                zid = "gigabyte." + zid
                self.strip[zid] = (reg, self.order[slot])
                self.zones.append(Zone(zid, name, np.arange(n) / n))
                disabled |= bit
        c = [count_code(n) for n in counts]
        self._cc(0x34, c[1] << 4 | c[0], c[2])
        self._cc(0x32, disabled)
        time.sleep(0.05)

    def _send(self, pkt):
        self.hid.send_feature(pkt)

    def _cc(self, a, b=0, c=0):
        self._send(bytes((RID, a, b, c)).ljust(64, b"\0"))

    def _read(self, what):
        self._cc(what)
        d = self.hid.get_feature(RID, 64)
        if len(d) < 64:
            raise OSError("short reply from the motherboard RGB controller")
        return d

    def write(self, frames):
        mask = 0
        for zid, rgb in frames.items():
            if zid in self.single:
                led = self.single[zid]
                self._send(effect_packet(led, rgb[0]))
                mask |= 1 << led
            else:
                reg, order = self.strip[zid]
                for pkt in strip_packets(reg, rgb, order):
                    self._send(pkt)
        if mask:
            self._send(struct.pack("<BBII", RID, 0x28, mask, 0).ljust(64, b"\0"))

    def close(self):
        self.hid.close()
