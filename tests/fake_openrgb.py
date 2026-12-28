#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Stands in for OpenRGB in the tests: same command line, settings file and network messages, no hardware.

FAKE_LOG      every start, detection and message is added to this file as one JSON line
FAKE_VERSION  what --version says; from 1.0 on it lists all detectors and waits before using them
FAKE_NEW      name of a detector that ArcGlow can't know about
"""
import json
import os
import socket
import struct
import sys
import threading
import time

VERSION = os.environ.get("FAKE_VERSION", "0.9+git20251009")
args = sys.argv[1:]
if "--version" in args:
    print(f"OpenRGB {VERSION}, for controlling RGB lighting.\n  Version:\t\t {VERSION}")
    sys.exit()


def note(what, **more):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps({"what": what, **more}) + "\n")


def text(s):
    return struct.pack("<H", len(s) + 1) + s.encode() + b"\0"


def mode(name, flags, colors=0, speed=(0, 100)):
    return {"name": name, "nums": [0, flags, *speed, 0, 100, min(colors, 1), colors, speed[0], 100, 0, 0], "colors": colors}


PER_LED, OWN, RANDOM, SAVES, SPEED, LEFT_RIGHT, BRIGHT = 32, 64, 128, 512, 1, 2, 16
DEVICES = {
    "Razer Huntsman Elite": dict(name="Razer Huntsman Elite", type=5, zones=[("Keyboard", 2, 12, 12, 12, (2, 6)), ("Logo", 0, 1, 1, 1, None)],
                                 modes=[mode("Off", 0), mode("Direct", PER_LED), mode("Wave", SPEED | LEFT_RIGHT)]),
    "Corsair Commander Pro": dict(name="Corsair Commander Pro", type=4, zones=[("Channel 1", 1, 0, 204, 0, None)],
                                  modes=[mode("Direct", PER_LED), mode("Rainbow Wave", SPEED)]),
    "MSI Mystic Light MS_7D25": dict(name="MSI MPG Z690", type=0, zones=[("JRGB1", 0, 1, 1, 1, None), ("JRGB2", 0, 1, 1, 1, None)],
                                     modes=[mode("Static", OWN | SAVES, 1), mode("Breathing", OWN | SAVES | SPEED, 2, (9, 0)),
                                            mode("Rainbow", RANDOM | SAVES | SPEED | BRIGHT)]),
    "Gigabyte RGB Fusion 2 USB": dict(name="Gigabyte board", type=0, zones=[("D_LED1", 1, 0, 100, 10, None)], modes=[mode("Direct", PER_LED)]),
    "ENE SMBus DRAM": dict(name="ENE DRAM", type=1, zones=[("DRAM", 1, 8, 8, 8, None)], modes=[mode("Direct", PER_LED)]),
}


class Fake:
    def __init__(self, folder):
        self.path, self.devices, self.clients = os.path.join(folder, "OpenRGB.json"), [], []

    def detect(self):
        with open(self.path) as f:
            data = json.load(f)
        names = data["Detectors"]["detectors"]
        new = [n for n in (os.environ.get("FAKE_NEW"),) if n and n not in names]
        if new:
            names.update({n: True for n in new})
            with open(self.path, "w") as f:
                json.dump(data, f)
        if VERSION >= "1":
            time.sleep(data["Detectors"].get("initial_detection_delay_ms", 0) / 1000)
        on = sorted(n for n, v in names.items() if v)
        note("detect", on=on, off=len(names) - len(on), extra=sorted(set(data) - {"Detectors"}))
        for n in on:
            if n in DEVICES:
                time.sleep(0.2)
                d = DEVICES[n]
                self.devices.append({**d, "zones": [list(z) for z in d["zones"]]})
                self.tell()

    def tell(self):
        for c in list(self.clients):
            try:
                self.send(c, 100)
            except OSError:
                self.clients.remove(c)

    def send(self, sock, kind, data=b"", device=0):
        sock.sendall(b"ORGB" + struct.pack("<III", device, kind, len(data)) + data)

    def describe(self, d, protocol):
        assert protocol == 4
        out = struct.pack("<i", d["type"]) + b"".join(map(text, (d["name"], "Maker", "Description", "1", "S1", "/dev/x")))
        out += struct.pack("<Hi", len(d["modes"]), 0)
        for m in d["modes"]:
            out += text(m["name"]) + struct.pack("<iIIIIIIIIIII", *m["nums"]) + struct.pack("<H", m["colors"]) + bytes(4 * m["colors"])
        out += struct.pack("<H", len(d["zones"]))
        for name, kind, low, high, count, matrix in d["zones"]:
            out += text(name) + struct.pack("<iIII", kind, low, high, count)
            if matrix:
                h, w = matrix
                out += struct.pack("<HII", 8 + 4 * h * w, h, w) + struct.pack(f"<{h * w}I", *range(h * w))
            else:
                out += struct.pack("<H", 0)
            out += struct.pack("<H", 1) + text("Segment") + struct.pack("<iII", 1, 0, count)
        total = sum(z[4] for z in d["zones"])
        out += struct.pack("<H", total) + b"".join(text(f"LED {i}") + bytes(4) for i in range(total))
        out += struct.pack("<H", total) + bytes(4 * total)
        return struct.pack("<I", len(out) + 4) + out

    def serve(self, sock):
        f = sock.makefile("rb")
        while True:
            head = f.read(16)
            if len(head) < 16:
                return
            assert head[:4] == b"ORGB", head
            device, kind, size = struct.unpack("<III", head[4:])
            data = f.read(size)
            if kind == 40:
                self.send(sock, 40, struct.pack("<I", 5))
                self.clients.append(sock)
            elif kind == 50:
                note("client", name=data.decode())
            elif kind == 0:
                self.send(sock, 0, struct.pack("<I", len(self.devices)))
            elif kind == 1:
                self.send(sock, 1, self.describe(self.devices[device], *struct.unpack("<I", data)), device)
            elif kind == 1000:
                zone, count = struct.unpack("<ii", data)
                self.devices[device]["zones"][zone][4] = count
                note("resize", device=self.devices[device]["name"], zone=zone, count=count)
                self.tell()
            elif kind == 1050:
                total, count = struct.unpack_from("<IH", data)
                assert total == size and count == sum(z[4] for z in self.devices[device]["zones"]) and size == 6 + 4 * count
                note("leds", device=self.devices[device]["name"], leds=[data[6 + 4 * i:9 + 4 * i].hex() for i in range(count)])
            elif kind == 1101:
                total, index, n = struct.unpack_from("<IiH", data)
                m = self.devices[device]["modes"][index]
                nums = struct.unpack_from("<iIIIIIIIIIII", data, 10 + n)
                count, = struct.unpack_from("<H", data, 58 + n)
                assert total == size == 60 + n + 4 * count and data[10:9 + n].decode() == m["name"]
                assert nums[:8] == tuple(m["nums"][:8]), "only speed, brightness, direction and colors may change"
                note("mode", device=self.devices[device]["name"], mode=m["name"], speed=nums[8], brightness=nums[9],
                     direction=nums[10], color_mode=nums[11], colors=[data[60 + n + 4 * i:63 + n + 4 * i].hex() for i in range(count)])
            else:
                note("unexpected", kind=kind)


def value(name):
    return args[args.index(name) + 1]


assert "--server" in args and "--noautoconnect" in args and value("--server-host") == "127.0.0.1", args
assert os.path.isdir(value("--config"))
note("start")
fake = Fake(value("--config"))
server = socket.create_server(("127.0.0.1", int(value("--server-port"))))
threading.Thread(target=fake.detect, daemon=True).start()
while True:
    threading.Thread(target=fake.serve, args=(server.accept()[0],), daemon=True).start()
