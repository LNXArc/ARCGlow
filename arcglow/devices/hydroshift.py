# SPDX-License-Identifier: GPL-2.0-or-later
"""Lian Li HydroShift LCD RGB cooler (0416:7399): screen, ring light, pump, sensors.

Protocol knowledge from lian-li-linux (MIT) and prikotov/hydroshift-lcd (MIT).
"""
import struct
import threading
import time

import numpy as np

from ..hid import HidDevice, enumerate_hid
from .base import Device, Zone, as_rgb, level5

HANDSHAKE, FAN_LIGHT, FIRMWARE, PUMP_PWM, FAN_PWM, RESET = 0x81, 0x85, 0x86, 0x8A, 0x8B, 0x8E
LCD_CONTROL, LCD_H264, LCD_AVAILABLE = 0x0C, 0x0D, 0x17
MODE_BUILTIN, MODE_STREAM, MODE_SETTING = 0, 1, 4

BUILTIN = {"Rainbow": 1, "Rainbow Morph": 2, "Static": 3, "Breathing": 4, "Runway": 5,
           "Meteor": 6, "Ticker Tape": 7, "Fluctuation": 8, "Transmit": 9,
           "Colorful Starry Night": 10, "Static Starry Night": 11, "Big Bang": 13,
           "Burst": 14, "Colors Morph": 15, "Bounce": 16}
# Nearest hardware effect for each software effect (the ring has no per-LED mode).
EQUIVALENT = {"static": "Static", "breathing": "Breathing", "cycle": "Rainbow Morph",
              "rainbow": "Rainbow", "wave": "Runway", "comet": "Meteor",
              "twinkle": "Colorful Starry Night"}


def command_a(cmd, payload=b""):
    return (bytes((1, cmd, 0, 0, 0, len(payload))) + payload).ljust(64, b"\0")


def command_b(cmd, payload=b""):
    """Split a payload into 1024-byte reports with an 11-byte header."""
    total = len(payload)
    out = []
    for num, off in enumerate(range(0, max(total, 1), 1013)):
        part = payload[off:off + 1013]
        out.append((struct.pack(">BBI", 2, cmd, total) + num.to_bytes(3, "big")
                    + struct.pack(">H", len(part)) + part).ljust(1024, b"\0"))
    return out


def light_payload(spec):
    """spec['builtin'] may be 'Off'."""
    p = bytearray(20)
    off = spec["builtin"] == "Off" or spec["brightness"] == 0
    p[0] = BUILTIN.get(spec["builtin"], 3)
    p[1], p[2] = level5(spec["brightness"]), level5(spec["speed"])
    for i, c in enumerate(spec["colors"][:4]):
        p[3 + i * 3:6 + i * 3] = bytes(as_rgb(c))
    p[15], p[16] = int(spec["reverse"]), int(off)
    p[19] = 24
    return bytes(p)


def parse_status(report):
    n = report[5]
    if n < 4 or len(report) < 6 + n:
        return None
    d = report[6:6 + n]
    status = {"fan_rpm": d[0] << 8 | d[1], "pump_rpm": d[2] << 8 | d[3], "coolant": None}
    if n >= 7 and d[4]:
        temp = d[5] + (d[6] % 10) / 10
        if temp > 1.0:                   # 1.0 is a start-up placeholder
            status["coolant"] = temp
    return status


def fan_pwm(percent):
    """This model expects 10..100 % remapped to 12..95."""
    return 0 if percent < 10 else min(95, 12 + int((percent - 10) * 83 / 90))


class HydroShift(Device):
    key = "hydroshift"
    name = "Lian Li HydroShift LCD cooler"
    max_fps = 2

    def closest(self, zone, effect):
        return EQUIVALENT.get(effect)

    @classmethod
    def find(cls, config):
        return [cls(n.path) for n in enumerate_hid() if (n.vid, n.pid) == (0x0416, 0x7399)]

    def __init__(self, path, hid=None, settle=None):
        super().__init__()
        self.hid = hid or HidDevice(path)
        self.lock = threading.RLock()
        self.replies = {}
        self.arrived = threading.Condition()
        self.status, self.status_at = {}, 0.0
        self.closed = threading.Event()
        self.error = None
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
        if settle or (settle is None and uptime < 90):
            time.sleep(10)               # the cooler needs this right after power-on
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()
        fw = self.ask_a(FIRMWARE, timeout=3)
        self.info = {"path": path, "firmware":
                     fw[6:6 + fw[5]].split(b"\0")[0].decode("ascii", "replace") if fw else "unknown"}
        self.zones = [Zone("hydroshift.ring", "Radiator fans", np.arange(24) / 24,
                           direct=False, layout="fans", builtin=list(BUILTIN))]

    # --- transport -----------------------------------------------------------
    def _read_loop(self):
        """Ask for sensors every second and sort all incoming reports."""
        next_poll = 0.0
        while not self.closed.is_set():
            try:
                now = time.monotonic()
                if now >= next_poll:
                    next_poll = now + 1
                    with self.lock:
                        self.hid.write(command_a(HANDSHAKE))
                r = self.hid.read(1024, 0.1)
            except (OSError, ValueError) as e:
                if not self.closed.is_set():
                    self.error = e
                return
            if len(r) < 6:
                continue
            if r[0] == 1 and r[1] == HANDSHAKE:
                s = parse_status(r)
                if s:
                    self.status, self.status_at = s, time.monotonic()
            with self.arrived:
                self.replies[r[0], r[1]] = r
                self.arrived.notify_all()

    def _wait(self, key, timeout):
        with self.arrived:
            self.arrived.wait_for(lambda: key in self.replies, timeout)
            return self.replies.pop(key, None)

    def ask_a(self, cmd, payload=b"", timeout=1.0):
        with self.arrived:
            self.replies.pop((1, cmd), None)
        self.send_a(cmd, payload)
        return self._wait((1, cmd), timeout)

    def _check(self):
        if self.error:
            raise OSError(f"cooler disconnected: {self.error}")

    def send_a(self, cmd, payload=b""):
        self._check()
        with self.lock:
            self.hid.write(command_a(cmd, payload))

    def send_b(self, cmd, payload=b""):
        self._check()
        with self.lock:
            for pkt in command_b(cmd, payload):
                self.hid.write(pkt)

    # --- screen --------------------------------------------------------------
    # The cooler answers about once a second and has room for one answer only. A picture sent
    # before the answer is out jams its screen, so every question and setting here waits, and
    # nothing is asked while pictures play.
    def _lcd_ask(self, cmd, payload=b""):
        with self.arrived:
            self.replies.pop((2, cmd), None)
        self.send_b(cmd, payload)
        return self._wait((2, cmd), 2.2)

    def lcd_control(self, mode, brightness=100, fps=24):
        self._lcd_ask(LCD_CONTROL, bytes((mode, max(0, min(100, brightness)), 0, 0, 0, 0, 0, fps)))

    def lcd_frame(self, access_unit):
        self.send_b(LCD_H264, access_unit)

    def lcd_stuck(self):
        """True or False, or None without an answer. Not while pictures play."""
        r = self._lcd_ask(LCD_AVAILABLE)
        return None if r is None else not (r[9] << 8 | r[10] == 1 and r[11] == 0)

    def picture_refused(self):
        """A jammed screen answers pictures with a code about once a second; a working one is silent."""
        with self.arrived:
            r = self.replies.pop((2, LCD_H264), None)
        return bool(r and r[11])

    def lcd_reset(self):
        r = self.ask_a(RESET, timeout=2)
        time.sleep(0.5)
        return bool(r and r[6] == 1)

    # --- light, pump and fans --------------------------------------------------
    def write(self, frames):
        """Not per-LED: show the frame's average as a plain colour."""
        for rgb in frames.values():
            color = "#%02x%02x%02x" % tuple(int(v) for v in rgb.mean(axis=0))
            self.set_builtin("", {"builtin": "Static", "colors": [color] * 4, "speed": 50,
                                  "brightness": 100, "reverse": False})

    def set_builtin(self, zone_id, spec):
        spec = dict(spec)
        colors = spec["colors"] or ["#ffffff"]
        spec["colors"] = [colors[i % len(colors)] for i in range(4)]
        self.send_a(FAN_LIGHT, light_payload(spec))

    def sensors(self):
        """Empty when the last report is too old to trust."""
        return dict(self.status) if time.monotonic() - self.status_at < 5 else {}

    def set_pump(self, percent):
        self.send_a(PUMP_PWM, bytes((0, max(1, min(100, int(percent))))))

    def set_fans(self, percent):
        self.send_a(FAN_PWM, bytes((0, fan_pwm(max(0, min(100, int(percent)))))))

    def close(self):
        self.closed.set()
        self.reader.join(2)
        self.hid.close()
