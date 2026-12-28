# SPDX-License-Identifier: GPL-2.0-or-later
"""Corsair RGB memory over SMBus.

Ported from OpenRGB's CorsairDRAMController (GPL-2.0-or-later). Only the
volatile "direct" colour buffer is written, never the stored configuration.
"""
import time

import numpy as np

from ..smbus import ALLOWED, SMBus, memory_buses
from .base import Device, Zone

# product id: (name, LED count, LEDs are wired in reverse)
MODELS = {}
for _ids, _model in [
    ((0x0200, 0x0201), ("Dominator Platinum RGB DDR4", 12, True)),
    ((0x0600, 0x0601), ("Dominator Platinum RGB DDR5", 12, True)),
    ((0x0800, 0x0801, 0x0810, 0x0811), ("Dominator Titanium RGB DDR5", 12, True)),
]:
    for _i in _ids:
        MODELS[_i] = _model


def crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1 ^ 0x07) & 0xFF if crc & 0x80 else crc << 1
    return crc


def direct_packet(rgb, reverse):
    body = bytes([len(rgb)]) + (rgb[::-1] if reverse else rgb).tobytes()
    return body + bytes([crc8(body)])


class CorsairDram(Device):
    key = "corsair"
    name = "Corsair Dominator memory"
    max_fps = 20

    @classmethod
    def find(cls, config):
        found = []
        for path in memory_buses():
            dev = cls(SMBus(path))
            if dev.zones:
                found.append(dev)
            else:
                dev.close()
        return found

    def __init__(self, bus):
        super().__init__()
        self.bus = bus
        self.sticks = {}
        self.info = {"path": bus.path}
        self.skipped = []
        for addr in sorted(ALLOWED, reverse=True):
            if self._is_corsair(addr):
                self._add(addr)
        if self.skipped:
            self.info["unsupported"] = ", ".join(self.skipped)

    def _is_corsair(self, addr):
        """Two read-only checks before anything is written to the address."""
        try:
            return (self.bus.read_byte(addr, 0x43) in (0x1A, 0x1B, 0x1C)
                    and self.bus.read_byte(addr, 0x44) in (0x01, 0x03, 0x04))
        except OSError:
            return False

    def _device_info(self, addr):
        for _ in range(3):
            self.bus.write_byte(addr, 0x61, 0)
            self.bus.write_byte(addr, 0x21, 0)
            data = bytes(self.bus.read_byte(addr, 0x40) for _ in range(32))
            if crc8(data) == self.bus.read_byte(addr, 0x42):
                return data
            time.sleep(0.01)
        return None

    def _add(self, addr):
        try:
            data = self._device_info(addr)
        except OSError:
            data = None
        if data is None:
            self.skipped.append(f"0x{addr:02x}: unreadable")
            return
        pid, protocol = data[2] | data[3] << 8, data[28]
        if pid not in MODELS or protocol < 4:
            self.skipped.append(f"0x{addr:02x}: product {pid:04x}, protocol {protocol}")
            return
        name, count, reverse = MODELS[pid]
        zid = f"corsair.{addr:02x}"
        self.sticks[zid] = (addr, reverse)
        self.info["model"] = name
        self.info["firmware"] = f"{data[9]}.{data[8]}.{data[10] | data[11] << 8}"
        self.zones.append(Zone(zid, f"Memory stick {len(self.sticks)}",
                               np.arange(count) / count))

    def write(self, frames):
        for zid, rgb in frames.items():
            addr, reverse = self.sticks[zid]
            pkt = direct_packet(rgb, reverse)
            self.bus.write_block(addr, 0x31, pkt[:32])
            time.sleep(0.001)                # without a pause the stick refuses some messages
            if len(pkt) > 32:
                self.bus.write_block(addr, 0x32, pkt[32:])
                time.sleep(0.001)

    def close(self):
        self.bus.close()
