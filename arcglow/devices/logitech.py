# SPDX-License-Identifier: GPL-2.0-or-later
"""Logitech G915 X keyboard and G502 X PLUS mouse on their USB cable, over HID++ 2.0.

Feature and light numbers from OpenRGB's LogitechHIDPP20Controller (GPL-2.0-or-later).
Unlike other programs this leaves the profiles stored in the device running, so DPI steps,
macros and G keys keep working. Only temporary colors are sent: the commands that can write
to the device's memory are not in ALLOWED, and it goes back to its own lighting on close().
"""
import time

import numpy as np

from ..hid import HidDevice, enumerate_hid
from .base import Device, Zone

VENDOR, SOFTWARE = 0x046D, 0x0B                  # the latter marks which answers are for us
ROOT, LAYOUT, EFFECTS, LIGHTS = 0x0000, 0x4540, 0x8071, 0x8081
CONTROL = 5                                      # EFFECTS: who draws, the device or we
SINGLES, RANGES, SAME, SHOW = 1, 5, 6, 7         # LIGHTS: 4 lights, 3 ranges, 13 lights of one color, show it
ALLOWED = {ROOT: {0}, LAYOUT: {0}, EFFECTS: {0, CONTROL}, LIGHTS: {0, SINGLES, RANGES, SAME, SHOW}}
BUSY = 8
FULL = 13                                        # lights in one SAME message
# Every message takes 6 ms, and the mouse and the keyboard have to take turns.
BUDGET = 12                                      # messages per picture


class HidPP:
    def __init__(self, hid):
        self.hid, self.index, self.events = hid, {ROOT: 0}, []
        for feature in (EFFECTS, LIGHTS):
            if not self.find(feature):
                raise OSError("this device has no lighting that ArcGlow knows")

    def find(self, feature):
        """The place of a feature in this device's own list, 0 if it has none."""
        if feature not in self.index:
            self.index[feature] = self.call(ROOT, 0, feature >> 8, feature & 0xFF)[0]
        return self.index[feature]

    def _sort(self, report):
        if len(report) > 5 and report[2] == self.index.get(EFFECTS) and report[3] & 0x0F == 0:
            self.events.append(report[3:])

    def listen(self):
        """What the device said by itself since the last time."""
        while True:
            report = self.hid.read(64, 0)
            if not report:
                break
            self._sort(report)
        out, self.events = self.events, []
        return out

    def call(self, feature, function, *data):
        if function not in ALLOWED[feature]:
            raise ValueError(f"refusing to call function {function} of 0x{feature:04x}")
        index, tag = self.index[feature], function << 4 | SOFTWARE
        packet = bytes((0x11, 0xFF, index, tag, *data)).ljust(20, b"\0")
        for _ in range(3):
            self.hid.write(packet)
            end = time.monotonic() + 0.3
            while time.monotonic() < end:
                r = self.hid.read(64, end - time.monotonic())
                if len(r) > 4 and r[2] == index and r[3] == tag:
                    return r[4:]
                if len(r) > 5 and r[2] in (0x8F, 0xFF) and r[3] == index and r[4] == tag:
                    if r[5] != BUSY:
                        raise OSError(f"the device refused a command (error {r[5]})")
                    time.sleep(0.004)
                    self.hid.write(packet)
                    continue
                self._sort(r)
        raise OSError("the device stopped answering")


class Logitech(Device):
    products = {}                                # USB product: name
    max_fps = 15

    @classmethod
    def find(cls, config):
        return [cls(n.path, cls.products[n.pid]) for n in enumerate_hid()
                if n.vid == VENDOR and n.pid in cls.products and n.has_report(0x11)]

    def __init__(self, path, model, hid=None):
        super().__init__()
        self.hid = hid or HidDevice(path)
        try:
            self.pp = HidPP(self.hid)
            self.info = {"model": model, "path": path}
            self.leds = {}                       # zone: numbers of its lights
            self.setup(self._lights())
        except Exception:
            self.hid.close()
            raise
        self.known = sorted(i for ids in self.leds.values() for i in ids)
        self.want, self.shown, self.ours = {}, {}, False

    def _lights(self):
        found = set()
        for page in range(3):
            bits = self.pp.call(LIGHTS, 0, 0, page)[2:16]
            found |= {page * 112 + i for i in range(112) if bits[i // 8] >> i % 8 & 1}
        return found

    def setup(self, lights):
        raise NotImplementedError

    def poll(self):
        # The device tells when it is left alone (0) and when it is used again. Then paint everything again.
        if self.ours and any(e[1] for e in self.pp.listen()):
            self.shown = {}
            self._paint()
        return False

    def write(self, frames):
        for zone, rgb in frames.items():
            self.want.update(zip(self.leds[zone], map(tuple, rgb.tolist())))
        self._paint()

    def _paint(self):
        changed = {i: c for i, c in self.want.items() if self.shown.get(i) != c}
        if not changed:
            return
        if not self.ours:                        # first draw behind the scenes, so nothing flashes
            self.pp.call(EFFECTS, CONTROL, 1, 3, 6)
        packets, step = self._packets(changed), 8
        while len(packets) > BUDGET and step <= 64:          # many different colors: use fewer shades
            packets = self._packets({i: tuple(min(255, (v + step // 2) // step * step) for v in c)
                                     for i, c in changed.items()})
            step *= 2
        for function, data in packets:
            self.pp.call(LIGHTS, function, *data)
        self.pp.call(LIGHTS, SHOW)
        self.shown.update(changed)
        if not self.ours:
            self.pp.call(EFFECTS, CONTROL, 1, 3, 5)
            self.ours = True

    def _packets(self, changed):
        """The fewest messages for these colors: [(function, data)]"""
        colors, ranges, singles, out = {}, [], [], []
        for i in sorted(changed):
            colors.setdefault(changed[i], []).append(i)
        goal = {**self.want, **changed}
        for color, ids in colors.items():
            runs, at, last = [], self.known.index(ids[0]), ids[-1]
            for i in self.known[at:]:            # gaps between known lights don't matter
                if i > last:
                    break
                if goal.get(i) != color:
                    runs.append(None)
                elif not runs or runs[-1] is None:
                    runs.append([i, i])
                else:
                    runs[-1][1] = i
            runs = [r for r in runs if r]
            whole = -(-len(ids) // FULL)
            if len(runs) / 3 <= min(whole, len(ids) / 4):
                ranges += [(*r, *color) for r in runs]
            elif len(ids) / 4 < whole:
                singles += [(i, *color) for i in ids]
            else:
                for n in range(0, len(ids), FULL):
                    part = ids[n:n + FULL]
                    out.append((SAME, (*color, *part, *part[-1:] * (FULL - len(part)))))
        for function, items, size in ((RANGES, ranges, 3), (SINGLES, singles, 4)):
            for n in range(0, len(items), size):
                part = items[n:n + size]
                part += part[-1:] * (size - len(part))       # light 0 doesn't exist, so repeat the last one
                out.append((function, tuple(v for item in part for v in item)))
        return out

    def close(self):
        try:
            if self.ours:
                self.pp.call(EFFECTS, CONTROL, 1, 0, 0)
        except OSError:                          # unplugged
            pass
        finally:
            self.ours = False
            self.hid.close()


class LogitechMouse(Logitech):
    key = "mouse"
    name = "Logitech mouse"
    products = {0xC095: "G502 X PLUS"}
    ORDER = (3, 4, 8, 7, 6, 5, 2, 1)             # from one end of the strip to the other

    def setup(self, lights):
        ids = [i for i in self.ORDER if i in lights]
        self.leds["mouse.strip"] = ids
        self.zones.append(Zone("mouse.strip", "Mouse", np.arange(len(ids)) / max(1, len(ids))))


def _row(y, *parts):
    """parts: (x of the first, light numbers...) in key widths"""
    return {n: (x + i, y) for x, *numbers in parts for i, n in enumerate(numbers)}


# Light number: (x, y) in key widths, G1 to G5 at the left edge
KEYS = {
    **_row(1, (1.5, 38), (3.5, 55, 56, 57, 58), (8, 59, 60, 61, 62), (12.5, 63, 64, 65, 66), (17, 67, 68, 69)),
    **_row(2, (1.5, 50, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 42, 43, 39), (17, 70, 71, 72)),
    **_row(3, (1.5, 40), (3, 17, 23, 5, 18, 20, 25, 21, 9, 15, 16, 44, 45, 46), (17, 73, 74, 75)),
    **_row(4, (1.5, 54), (3.25, 1, 19, 4, 6, 7, 8, 10, 11, 12, 48, 49), (14.5, 37)),
    **_row(5, (1.5, 105), (3.75, 26, 24, 3, 22, 2, 14, 13, 51, 52, 53), (14.25, 109), (18, 79)),
    **_row(6, (1.5, 104), (2.75, 107), (4, 106), (8, 41), (11.5, 110), (12.75, 111), (14, 98), (15.25, 108), (17, 77, 78, 76))}
ISO_KEYS = {47: (14.25, 4), 97: (2.75, 5)}       # the two extra keys of European layouts
NUMPAD = {**_row(2, (20.5, 80, 81, 82, 83)), **_row(3, (20.5, 92, 93, 94, 84)), **_row(4, (20.5, 89, 90, 91)),
          **_row(5, (20.5, 86, 87, 88, 85)), **_row(6, (20.5, 95), (22.5, 96))}
G_KEYS = {**{180 + i: (0, 2 + i) for i in range(5)}, **_row(0, (3.5, 185, 186, 187, 188))}
MEDIA = _row(0, (9, 153), (20.5, 158, 155, 157, 156))
WIDTH = 24.5


class LogitechKeyboard(Logitech):
    key = "keyboard"
    name = "Logitech keyboard"
    products = {0xC359: "G915 X"}

    def setup(self, lights):
        american = not self.pp.find(LAYOUT) or self.pp.call(LAYOUT, 0)[0] == 1
        parts = [("keys", "Keys", KEYS if american else {**KEYS, **ISO_KEYS}), ("numpad", "Number pad", NUMPAD),
                 ("gkeys", "G keys", G_KEYS), ("media", "Media keys", MEDIA), ("logo", "Logo", {210: (0, 0)})]
        # Moving effects would need too many messages with a color for each key. So the keyboard
        # is divided into columns of keys that share one, each just big enough to fill a message.
        spot = {i: xy for *_, where in parts for i, xy in where.items() if i in lights}
        order, column = sorted(spot, key=spot.get), {}
        for n in range(0, len(order), FULL):
            part = order[n:n + FULL]
            column.update(dict.fromkeys(part, sum(spot[i][0] for i in part) / len(part) / WIDTH))
        for zone, name, where in parts:
            ids = [i for i in where if i in lights]
            if not ids:
                continue
            pos = np.array([column[i] for i in ids])
            self.leds["keyboard." + zone] = ids
            self.zones.append(Zone("keyboard." + zone, name, pos, grid=[list(where[i]) for i in ids],
                                   layout="single" if len(ids) == 1 else "strip"))
