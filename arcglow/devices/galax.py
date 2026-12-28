# SPDX-License-Identifier: GPL-2.0-or-later
"""GALAX / KFA2 graphics card lighting, over the card's internal I2C bus.

Register layout from OpenRGB's GalaxGPUv2Controller (GPL-2.0-or-later), which
covers the RTX 4080 SG at the same address. The RTX 4070 Ti answers with another
id, and its brightness register uses another scale, so that one is left alone.
Nothing is ever written to the save register: the card's stored lighting is kept.
"""
import glob
import os

import numpy as np

from ..smbus import SMBus
from .base import Device, Zone

ADDRESS = 0x50
# PCI device and subsystem: (name, the chip's id in registers 0 and 1)
MODELS = {("0x10de", "0x2782", "0x10de", "0x17af"): ("GALAX / KFA2 GeForce RTX 4070 Ti", (0x02, 0x01))}
COLOR, SYNC, MODE = 0x02, 0x27, 0x30
SYNC_OFF, MODE_STATIC = 0x00, 0x01
WRITABLE = {COLOR: 3, SYNC: 1, MODE: 1}          # register: bytes


def card_buses(root="/sys/class/i2c-dev"):
    """[(path, model)] The other buses of the card lead to monitors, where 0x50 is the monitor's own data."""
    out = []
    for entry in sorted(glob.glob(root + "/i2c-*")):
        def read(name):
            with open(os.path.join(entry, name)) as f:
                return f.read().strip()
        try:
            if not read("name").startswith("NVIDIA i2c adapter 1 at "):
                continue
            pci = os.path.join(os.path.realpath(entry + "/device"), "..")
            ids = tuple(read(os.path.join(pci, f)) for f in ("vendor", "device", "subsystem_vendor", "subsystem_device"))
        except OSError:
            continue
        if ids in MODELS:
            out.append(("/dev/" + os.path.basename(entry), MODELS[ids]))
    return out


def in_this_pc(root="/sys/bus/pci/devices"):
    """True if the card is there, even when its bus can't be reached yet."""
    for entry in glob.glob(root + "/*"):
        try:
            ids = []
            for name in ("vendor", "device", "subsystem_vendor", "subsystem_device"):
                with open(os.path.join(entry, name)) as f:
                    ids.append(f.read().strip())
        except OSError:
            continue
        if tuple(ids) in MODELS:
            return True
    return False


class GalaxGpu(Device):
    key = "gpu"
    name = "GALAX / KFA2 graphics card"
    max_fps = 10                     # keep the card's bus quiet while gaming

    @classmethod
    def find(cls, config):
        found = []
        for path, model in card_buses():
            bus = SMBus(path, allowed={ADDRESS})
            try:
                found.append(cls(bus, model))
            except OSError:
                bus.close()
                raise
        return found

    def __init__(self, bus, model):
        super().__init__()
        self.bus, self.ready = bus, False
        got = tuple(bus.read_byte(ADDRESS, r) for r in (0, 1))
        if got != model[1]:
            raise OSError("unexpected lighting chip id " + bytes(got).hex())
        self.info = {"model": model[0], "path": bus.path}
        self.zones.append(Zone("gpu.light", "Graphics card", np.zeros(1), layout="single"))

    def _write(self, reg, values):
        if WRITABLE.get(reg) != len(values):
            raise ValueError(f"refusing to write register 0x{reg:02x}")
        self.bus.write_i2c_block(ADDRESS, reg, values)

    def write(self, frames):
        for rgb in frames.values():
            self._write(COLOR, rgb[0].tobytes())
        if not self.ready:           # after the color, so the old one never shows
            self._write(MODE, bytes([MODE_STATIC]))
            self._write(SYNC, bytes([SYNC_OFF]))     # otherwise it follows the cable to the motherboard
            self.ready = True

    def close(self):
        self.bus.close()
