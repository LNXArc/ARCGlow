# SPDX-License-Identifier: GPL-2.0-or-later
"""Minimal hidraw access. No third-party library is needed."""
import fcntl
import glob
import os
import re
import select


def _ioc(nr, length):
    # _IOC(_IOC_READ | _IOC_WRITE, 'H', nr, length)
    return (3 << 30) | (length << 16) | (ord("H") << 8) | nr


class HidNode:
    """One /dev/hidraw node as described by sysfs. Not opened yet."""

    def __init__(self, path, vid, pid, name, descriptor, interface=None):
        self.path, self.vid, self.pid = path, vid, pid
        self.name, self.descriptor, self.interface = name, descriptor, interface

    def _items(self):
        i, d = 0, self.descriptor
        while i < len(d):
            if d[i] == 0xFE and i + 1 < len(d):                  # a long item, never used in practice
                i += 3 + d[i + 1]
                continue
            size = (0, 1, 2, 4)[d[i] & 3]
            yield d[i] & 0xFC, int.from_bytes(d[i + 1:i + 1 + size], "little")
            i += 1 + size

    def reports(self):
        """-> {"input"|"output"|"feature": {report id: bytes without the id}}. Id 0 when they have no numbers."""
        kinds, bits = {0x80: "input", 0x90: "output", 0xB0: "feature"}, {"input": {}, "output": {}, "feature": {}}
        now, stack = {"size": 0, "count": 0, "id": 0}, []
        for tag, value in self._items():
            if tag in (0x74, 0x94, 0x84):
                now[{0x74: "size", 0x94: "count", 0x84: "id"}[tag]] = value
            elif tag == 0xA4:
                stack.append(dict(now))
            elif tag == 0xB4 and stack:
                now = stack.pop()
            elif tag in kinds:
                mine = bits[kinds[tag]]
                mine[now["id"]] = mine.get(now["id"], 0) + now["size"] * now["count"]
        return {k: {r: (n + 7) // 8 for r, n in v.items()} for k, v in bits.items()}

    def usages(self):
        """[(usage page, usage)] of the outer collections"""
        out, page, usage, depth = [], 0, 0, 0
        for tag, value in self._items():
            if tag == 0x04:
                page = value
            elif tag == 0x08:
                usage = value
            elif tag == 0xA0:
                if not depth:
                    out.append((page, usage))
                depth += 1
            elif tag == 0xC0:
                depth -= 1
        return out

    def has_report(self, report_id):
        """True if the descriptor declares this report id (item 0x85)."""
        i, d = 0, self.descriptor
        while i < len(d):
            item = d[i]
            size = (0, 1, 2, 4)[item & 3]
            if item == 0x85 and d[i + 1] == report_id:
                return True
            i += 1 + size
        return False


def enumerate_hid(root="/sys/class/hidraw"):
    nodes = []
    for entry in sorted(glob.glob(root + "/hidraw*")):
        try:
            with open(entry + "/device/uevent") as f:
                info = dict(l.strip().split("=", 1) for l in f if "=" in l)
            with open(entry + "/device/report_descriptor", "rb") as f:
                desc = f.read()
            _, vid, pid = info["HID_ID"].split(":")
            where = re.search(r"/input(\d+)$", info.get("HID_PHYS", ""))
        except (OSError, KeyError, ValueError):
            continue
        nodes.append(HidNode("/dev/" + os.path.basename(entry), int(vid, 16),
                             int(pid, 16), info.get("HID_NAME", "").strip(), desc,
                             int(where[1]) if where else None))
    return nodes


class HidDevice:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def write(self, data):
        """Send an output report. data[0] is the report id."""
        n = os.write(self.fd, bytes(data))
        if n != len(data):
            raise OSError(f"short HID write ({n}/{len(data)})")

    def read(self, size=1024, timeout=1.0):
        """Return one input report, or b'' on timeout."""
        ready, _, _ = select.select([self.fd], [], [], max(0, timeout))
        if not ready:
            return b""
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return b""

    def _ioctl(self, nr, buf):
        return fcntl.ioctl(self.fd, _ioc(nr, len(buf)), buf, True)

    def send_feature(self, data):
        self._ioctl(0x06, bytearray(data))

    def get_feature(self, report_id, size):
        buf = bytearray(size)
        buf[0] = report_id
        n = self._ioctl(0x07, buf)
        return bytes(buf[:n])

    def get_input(self, report_id, size):
        buf = bytearray(size)
        buf[0] = report_id
        n = self._ioctl(0x0A, buf)
        return bytes(buf[:n])
