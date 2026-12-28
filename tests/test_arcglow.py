# SPDX-License-Identifier: GPL-2.0-or-later
import collections
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from arcglow import config, daemon, effects, engine, smbus  # noqa: E402
from arcglow.devices import corsair, galax, gigabyte, hydroshift, logitech, unihub  # noqa: E402

# The tests must never reach a real mouse or keyboard.
logitech.LogitechKeyboard.products, logitech.LogitechMouse.products = {}, {}


class FakeHub:
    def __init__(self, rpm=(1320, 0, 0, 1320)):
        self.rpm, self.feat, self.out, self.ask = rpm, [], [], 0

    def send_feature(self, d):
        assert len(d) == 7 and d[0] == 0xE0, d
        self.feat.append(bytes(d))
        if d[1] == 0x50:
            self.ask = d[2]

    def get_input(self, rid, size):
        body = bytes((0xE0, 0x50, 0x80, 0xC6, 0x04)) if self.ask == 1 else \
            b"\xf0" + b"".join(r.to_bytes(2, "big") for r in self.rpm)
        return (b"\xe0" + body).ljust(size, b"\0")

    def write(self, d):
        assert len(d) == 353 and d[0] == 0xE0
        self.out.append(bytes(d))

    def close(self):
        pass


class FakeCooler:
    """Answers like firmware 1.3 and reassembles chunked B transfers.

    Like the real one it answers screen commands late, and jams when a picture comes before the
    answer: it then shows nothing and refuses pictures with code 2 until it is reset.
    """

    def __init__(self):
        self.q, self.cv = collections.deque(), threading.Condition()
        self.frames, self.control, self.sent_a, self.part = [], [], [], b""
        self.busy, self.resets, self.times, self.asked = False, 0, [], 0
        self.pending, self.jams, self.unsafe, self.refused_at = None, 0, 0, 0
        self.coolant = bytes((1, 31, 4))

    def reply(self, *reports):
        with self.cv:
            self.q.extend(reports)
            self.cv.notify_all()

    def answer(self, cmd, code):
        def send():
            self.pending = None
            self.reply((bytes((2, cmd, 0, 0, 0, 1, 0, 0, 0, 0, 1)) + bytes([code])).ljust(512, b"\0"))
        self.pending = threading.Timer(0.3, send)
        self.pending.start()

    def picture(self, data):
        if self.pending:
            self.pending.cancel()
            self.pending, self.busy, self.jams = None, True, self.jams + 1
        if not self.busy:
            self.frames.append(data)
            self.times.append(time.monotonic())
        elif time.monotonic() > self.refused_at + 0.2:
            self.refused_at = time.monotonic()
            self.reply(bytes((2, 0x0D, 0, 0, 0, 1, 0, 0, 0, 0, 1, 2)).ljust(512, b"\0"))

    def write(self, d):
        if d[0] == 1:
            assert len(d) == 64
            cmd, data = d[1], bytes(d[6:6 + d[5]])
            self.sent_a.append((cmd, data))
            if cmd == 0x81:
                out = (1320).to_bytes(2, "big") + (2650).to_bytes(2, "big") + self.coolant
            elif cmd == 0x86:
                out = b"N9,01,HS,SQ,HydroShift,V3.0C.013,1.3"
            elif cmd == 0x8E:
                self.busy, self.resets, out = False, self.resets + 1, b"\1"
            else:
                return
            self.reply((bytes((1, cmd, 0, 0, 0, len(out))) + out).ljust(64, b"\0"))
        else:
            assert len(d) == 1024 and d[0] == 2
            total, num, n = (int.from_bytes(d[a:b], "big") for a, b in ((2, 6), (6, 9), (9, 11)))
            assert n <= 1013 and num == len(self.part) // 1013
            self.part += bytes(d[11:11 + n])
            if len(self.part) < total:
                return
            data, self.part = self.part, b""
            if d[1] == 0x0D:
                self.picture(data)
            elif d[1] == 0x0C:
                self.unsafe += self.busy and data[0] == 1              # this crashed the real one
                self.control.append(data)
                self.answer(0x0C, data[0])
            elif d[1] == 0x17:
                self.asked += 1
                self.answer(0x17, self.busy)

    def read(self, size, timeout):
        with self.cv:
            self.cv.wait_for(lambda: self.q, timeout)
            return self.q.popleft() if self.q else b""

    def close(self):
        pass


class FakeBus:
    """One Dominator Titanium at 0x19 and a stranger at 0x18."""
    path = "fake"

    def __init__(self, pid=0x0800):
        self.info = bytearray(32)
        self.info[2:4], self.info[28] = pid.to_bytes(2, "little"), 4
        self.i, self.blocks, self.writes = 0, [], []

    def read_byte(self, addr, reg):
        if addr == 0x18:
            return 0x99
        if addr != 0x19:
            raise OSError(6, "no device")
        if reg == 0x40:
            self.i += 1
            return self.info[self.i - 1]
        return {0x43: 0x1A, 0x44: 0x04, 0x42: corsair.crc8(self.info)}[reg]

    def write_byte(self, addr, reg, v):
        self.writes.append((addr, reg))
        if reg == 0x21:
            self.i = 0

    def write_block(self, addr, reg, data):
        self.blocks.append((addr, reg, bytes(data)))

    def close(self):
        pass


class FakeCard:
    """The lighting chip of a GALAX RTX 4070 Ti, set to follow the motherboard cable."""
    path = "fake"

    def __init__(self, chip=(2, 1)):
        self.reg = {0: chip[0], 1: chip[1], 2: 0, 3: 0xC6, 4: 0xFF, 0x27: 1, 0x2D: 0x40, 0x30: 1, 0x40: 0xFF}
        self.writes = []

    def read_byte(self, addr, reg):
        assert addr == 0x50
        return self.reg[reg]

    def write_i2c_block(self, addr, reg, values):
        assert addr == 0x50
        self.writes.append((reg, bytes(values)))
        for i, v in enumerate(values):
            self.reg[reg + i] = v

    def close(self):
        pass


class FakeLogitech:
    """Answers like the real G915 X and G502 X PLUS did: same feature places, lights and error codes."""

    def __init__(self, kind="keyboard"):
        self.keyboard = kind == "keyboard"
        self.places = {0x8071: 6, 0x8081: 7, 0x4540: 10} if self.keyboard else {0x8071: 9, 0x8081: 10}
        self.lights = {*range(1, 112), 153, *range(155, 159), *range(180, 189), 210} if self.keyboard else set(range(1, 9))
        self.q, self.next, self.on, self.control = collections.deque(), {}, {}, (0, 0)
        self.calls, self.busy, self.mute, self.closed, self.first_seen = [], 0, 0, False, None

    def write(self, d):
        assert len(d) == 20 and d[:2] == b"\x11\xff" and d[3] & 15, d
        if self.mute:
            self.mute -= 1
            return
        place, function, data = d[2], d[3] >> 4, d[4:]
        feature = {v: k for k, v in self.places.items()}.get(place, 0 if not place else None)
        self.calls.append((feature, function, bytes(data)))
        self.q.append(b"\x11\xff\x05\x20" + bytes(16))                    # an answer meant for somebody else
        out = bytes(data)
        if feature == 0 and function == 0:
            out = bytes([self.places.get(data[0] << 8 | data[1], 0)])
        elif feature == 0x4540:
            out = b"\1"
        elif feature == 0x8071 and function == 5:
            assert data[0] == 1
            self.control = data[1], data[2]
            if self.control == (3, 5):
                self.first_seen = dict(self.on)
            if self.control == (0, 0):
                self.on = {}
        elif feature == 0x8081 and function == 0:
            bits = bytearray(14)
            for i in self.lights:
                if i // 112 == data[1]:
                    bits[i % 112 // 8] |= 1 << i % 8
            out = bytes(data[:2]) + bits
        elif feature == 0x8081 and self.control[0] == 3 and function in (1, 5, 6):
            if function == 1:
                items = [([data[n]], data[n + 1:n + 4]) for n in range(0, 16, 4)]
            elif function == 5:
                items = [(range(data[n], data[n + 1] + 1), data[n + 2:n + 5]) for n in range(0, 15, 5)]
            else:
                items = [(data[3:], data[:3])]
            for ids, rgb in items:
                assert ids[0] in self.lights and ids[-1] in self.lights, (function, d.hex())
                self.next.update((i, tuple(rgb)) for i in ids if i in self.lights)
        elif feature == 0x8081 and function == 7:
            if self.busy:
                self.busy -= 1
                self.q.append(bytes((0x11, 0xFF, 0xFF, place, d[3], 8)).ljust(20, b"\0"))
                return
            self.on.update(self.next)
            self.next = {}
        else:
            raise AssertionError(f"unexpected {feature} {function}")
        self.q.append((d[:4] + out).ljust(20, b"\0"))

    def read(self, size=64, timeout=0):
        if self.q:
            return self.q.popleft()
        time.sleep(min(max(0, timeout), 0.01))
        return b""

    def close(self):
        self.closed = True


class TraySetting(unittest.TestCase):
    def test_setting(self):
        self.assertIs(config.clean({})["tray"], True)
        self.assertIs(config.clean({"tray": False})["tray"], False)
        self.assertNotIn("tray", config.PROFILE_KEYS)


class SetUp(unittest.TestCase):
    """The scripts, with everything they write going to a private folder."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def run_setup(self, root, *args):
        return subprocess.run([self.here + "/setup-hardware.sh", *args], env={**os.environ, "DESTDIR": root},
                              capture_output=True, text=True)

    def files(self, root):
        return {f for _d, _s, names in os.walk(root + "/etc") for f in names}

    def test_hardware_access(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.run_setup(root).returncode, 0)
            self.assertEqual(self.files(root), {"60-arcglow.rules", "arcglow.conf"}, "the memory bus stays closed")
            out = self.run_setup(root, "--memory")
            self.assertIn("after you restart", out.stdout)
            self.assertEqual(self.files(root), {"60-arcglow.rules", "61-arcglow-memory.rules", "arcglow.conf", "99-arcglow.cfg"})
            self.assertEqual(self.run_setup(root, "--undo").returncode, 0)
            self.assertEqual(self.files(root), set())
            self.assertEqual(self.run_setup(root, "--nonsense").returncode, 2)

    def test_no_boot_option_when_not_needed(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(root + "/sys/class/i2c-dev/i2c-4")
            with open(root + "/sys/class/i2c-dev/i2c-4/name", "w") as f:
                f.write("SMBus I801 adapter at efa0\n")
            self.assertIn("Memory: ready.", self.run_setup(root, "--memory").stdout)
            self.assertNotIn("99-arcglow.cfg", self.files(root))

    def test_install_stops_before_changing_anything(self):
        with tempfile.TemporaryDirectory() as home:
            os.mkdir(home + "/bin")
            with open(home + "/bin/systemctl", "w") as f:
                f.write("#!/bin/sh\nexit 1\n")
            os.chmod(home + "/bin/systemctl", 0o755)
            r = subprocess.run([self.here + "/install.sh"], env={"HOME": home, "PATH": home + "/bin:/usr/bin:/bin"},
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("needs systemd", r.stderr)
            self.assertEqual(os.listdir(home), ["bin"])

    def test_access_for_one_more_device(self):
        with tempfile.TemporaryDirectory() as root:
            for args in (("--device",), ("--device", "1b1c"), ("--device", '1b1c:1b2e", RUN+="x')):
                self.assertEqual(self.run_setup(root, *args).returncode, 2)
            self.assertEqual(self.files(root), set())
            for ids in ("1b1c:1b2e", "03f0:048e", "1b1c:1b2e"):
                self.assertEqual(self.run_setup(root, "--device", ids).returncode, 0)
            with open(root + "/etc/udev/rules.d/62-arcglow-devices.rules") as f:
                rules = f.read().splitlines()
            self.assertEqual(rules, [f'SUBSYSTEM=="hidraw", ATTRS{{idVendor}}=="{v}", ATTRS{{idProduct}}=="{p}", TAG+="uaccess"'
                                     for v, p in (("1b1c", "1b2e"), ("03f0", "048e"))])
            self.assertEqual(self.run_setup(root).returncode, 0)
            self.assertIn("62-arcglow-devices.rules", self.files(root), "the normal setup keeps them")
            self.assertEqual(self.run_setup(root, "--undo").returncode, 0)
            self.assertEqual(self.files(root), set())

    def test_setup_takes_over_from_mintglow(self):
        old = ("udev/rules.d/60-mintglow.rules", "modules-load.d/mintglow.conf", "default/grub.d/99-mintglow.cfg")
        for args in ((), ("--memory",), ("--undo",)):
            with tempfile.TemporaryDirectory() as root:
                for f in old:
                    os.makedirs(os.path.dirname(f"{root}/etc/{f}"), exist_ok=True)
                    open(f"{root}/etc/{f}", "w").close()
                self.assertEqual(self.run_setup(root, *args).returncode, 0)
                self.assertEqual(self.files(root), set() if args == ("--undo",) else
                                 {"60-arcglow.rules", "61-arcglow-memory.rules", "arcglow.conf", "99-arcglow.cfg"})

    def test_install_takes_over_from_mintglow(self):
        with tempfile.TemporaryDirectory() as home:
            def put(path, text="x", mode=0o644):
                os.makedirs(os.path.dirname(f"{home}/{path}"), exist_ok=True)
                with open(f"{home}/{path}", "w") as f:
                    f.write(text)
                os.chmod(f"{home}/{path}", mode)
            put("bin/systemctl", f'#!/bin/sh\necho "$@" >> {home}/calls\n', 0o755)
            put("bin/pgrep", f"#!/bin/sh\ntest -e {home}/window\n", 0o755)
            old = (".config/systemd/user/mintglow.service", ".local/bin/mintglow", ".local/share/mintglow/mintglow/gui.py",
                   ".local/share/applications/mintglow.desktop")
            for f in old:
                put(f)
            put(".config/mintglow/config.json", '{"brightness": 41}')
            put(".config/mintglow/profiles/Blue Ice.json", "{}")
            put("window")

            def install():
                return subprocess.run([self.here + "/install.sh"], capture_output=True, text=True,
                                      env={"HOME": home, "PATH": home + "/bin:/usr/bin:/bin"})
            r = install()
            self.assertIn("window is still open", r.stderr)
            self.assertTrue(all(os.path.exists(f"{home}/{f}") for f in old), "nothing may change while the window is open")
            self.assertFalse(os.path.exists(home + "/.config/arcglow"))

            os.unlink(home + "/window")
            os.unlink(home + "/calls")
            self.assertEqual(install().returncode, 0)
            self.assertFalse(any(os.path.exists(f"{home}/{f}") for f in old))
            for d in ("mintglow", "arcglow"):
                with open(f"{home}/.config/{d}/config.json") as f:
                    self.assertEqual(f.read(), '{"brightness": 41}')
            self.assertTrue(os.path.exists(home + "/.config/arcglow/profiles/Blue Ice.json"))
            with open(home + "/calls") as f:
                calls = f.read().splitlines()
            self.assertLess(calls.index("--user disable --now mintglow.service"), calls.index("--user enable --now arcglow.service"))

            put(".config/arcglow/config.json", '{"brightness": 77}')     # installing again keeps the newer settings
            self.assertEqual(install().returncode, 0)
            with open(home + "/.config/arcglow/config.json") as f:
                self.assertIn("77", f.read())

    def test_card_that_cannot_be_reached_yet(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/0000:01:00.0")
            for name, value in zip(("vendor", "device", "subsystem_vendor", "subsystem_device"), next(iter(galax.MODELS))):
                with open(f"{root}/0000:01:00.0/{name}", "w") as f:
                    f.write(value + "\n")
            self.assertTrue(galax.in_this_pc(root))
            self.assertFalse(galax.in_this_pc(root + "/nothing"))


class Protocols(unittest.TestCase):
    def test_logitech_keyboard(self):
        f = FakeLogitech()
        d = logitech.LogitechKeyboard("x", "G915 X", hid=f)
        self.assertEqual(f.control, (0, 0), "opening it must not change anything")
        self.assertEqual({z.id.split(".")[1]: z.count for z in d.zones}, {"keys": 87, "numpad": 17, "gkeys": 9, "media": 5, "logo": 1})
        ids = [i for v in d.leds.values() for i in v]
        self.assertEqual((len(ids), len(set(ids))), (119, 119))
        self.assertEqual(f.lights - set(ids), {47, 97, *range(99, 104)}, "only positions without a key are left out")
        rnd = np.random.default_rng(1)

        def show(make):
            n = len(f.calls)
            frames = {z.id: np.array(make(z), np.uint8).reshape(z.count, 3) for z in d.zones}
            d.write(frames)
            want = {i: tuple(map(int, c)) for z, rgb in frames.items() for i, c in zip(d.leds[z], rgb)}
            return want, {i: f.on.get(i) for i in want}, len(f.calls) - n

        f.busy = 3
        want, got, _n = show(lambda z: [[0, 90, 200]] * z.count)
        self.assertEqual((got, f.first_seen), (want, f.on), "it must be painted before we take over")
        self.assertEqual(f.control, (3, 5))
        want, got, n = show(lambda z: [[200, 0, 0]] * z.count)
        self.assertEqual((got, n), (want, 2), "one color takes one message and one to show it")
        self.assertEqual(show(lambda z: [[200, 0, 0]] * z.count)[2], 0, "nothing new, nothing sent")
        for t in (0.1, 0.35, 0.8):
            for kind in ("rainbow", "wave", "comet"):
                spec = effects.normalize({"type": kind})
                want, got, n = show(lambda z: effects.render(spec, z.pos, t))
                self.assertEqual(got, want)
                self.assertLessEqual(n, 11, kind)
        want, got, n = show(lambda z: rnd.integers(0, 256, (z.count, 3)))
        self.assertLessEqual(max(abs(a - b) for i in want for a, b in zip(want[i], got[i])), 64)
        want, got, _n = show(lambda z: [[1, 2, 3]] * z.count)
        self.assertEqual(got, want)

        n = len(f.calls)                                     # left alone, then used again
        f.q.append(bytes((0x11, 0xFF, 6, 0x10, 0)).ljust(20, b"\0"))
        self.assertFalse(d.poll())
        self.assertEqual(len(f.calls), n)
        f.on = {}
        f.q.append(bytes((0x11, 0xFF, 6, 0x10, 1)).ljust(20, b"\0"))
        d.poll()
        self.assertEqual({i: f.on.get(i) for i in want}, want)
        f.mute = 1
        want, got, _n = show(lambda z: [[9, 9, 9]] * z.count)
        self.assertEqual(got, want, "one lost message must not matter")
        d.close()
        self.assertEqual((f.control, f.closed), ((0, 0), True))
        used = {(a, b) for a, b, _ in f.calls}
        self.assertLessEqual(used, {(0, 0), (0x4540, 0), (0x8071, 5), (0x8081, 0), (0x8081, 1), (0x8081, 5), (0x8081, 6), (0x8081, 7)})
        with self.assertRaises(ValueError):
            d.pp.call(0x8071, 1)                             # effects that can be stored in the device

    def test_logitech_mouse(self):
        f = FakeLogitech("mouse")
        d = logitech.LogitechMouse("x", "G502 X PLUS", hid=f)
        self.assertEqual(sorted(d.leds["mouse.strip"]), list(range(1, 9)))
        rgb = np.arange(24, dtype=np.uint8).reshape(8, 3)
        d.write({"mouse.strip": rgb})
        self.assertEqual([f.on[i] for i in d.leds["mouse.strip"]], [tuple(map(int, c)) for c in rgb])
        f.mute = 99
        with self.assertRaises(OSError):
            d.write({"mouse.strip": rgb[::-1]})
        d.close()
        self.assertTrue(f.closed)

    def test_graphics_card(self):
        model = next(iter(galax.MODELS.values()))
        card = FakeCard()
        d = galax.GalaxGpu(card, model)
        self.assertEqual(card.writes, [], "opening the card must not change anything")
        d.write({"gpu.light": np.array([[1, 2, 3]], np.uint8)})
        self.assertEqual(card.writes, [(2, b"\1\2\3"), (0x30, b"\1"), (0x27, b"\0")])
        d.write({"gpu.light": np.array([[4, 5, 6]], np.uint8)})
        self.assertEqual(card.writes[3:], [(2, b"\4\5\6")])
        for reg, data in ((0x40, b"\x5a"), (0x2D, b"\1"), (2, b"\1"), (0x27, b"\1\1")):
            with self.assertRaises(ValueError):
                d._write(reg, data)
        with self.assertRaises(OSError):                               # a monitor answers 00 ff here
            galax.GalaxGpu(FakeCard((0, 0xFF)), model)

    def test_graphics_card_bus(self):
        root = tempfile.mkdtemp()

        def add(n, name, *ids):
            pci = os.path.join(root, f"pci{n}")
            os.makedirs(os.path.join(pci, f"i2c-{n}"))
            os.makedirs(os.path.join(root, "dev", f"i2c-{n}"))
            os.symlink(os.path.join(pci, f"i2c-{n}"), os.path.join(root, "dev", f"i2c-{n}", "device"))
            for f, v in zip(("vendor", "device", "subsystem_vendor", "subsystem_device"), ids):
                with open(os.path.join(pci, f), "w") as out:
                    out.write(v + "\n")
            with open(os.path.join(root, "dev", f"i2c-{n}", "name"), "w") as out:
                out.write(name + "\n")
        mine = ("0x10de", "0x2782", "0x10de", "0x17af")
        add(2, "SMBus PIIX4 adapter port 0 at 0b00", *mine)
        add(5, "NVIDIA i2c adapter 1 at 1:00.0", *mine)
        add(7, "NVIDIA i2c adapter 3 at 1:00.0", *mine)
        add(8, "NVIDIA i2c adapter 1 at 2:00.0", "0x10de", "0x2782", "0x1043", "0x88a4")
        self.assertEqual([p for p, _ in galax.card_buses(os.path.join(root, "dev"))], ["/dev/i2c-5"])

    def test_bus_address_limits(self):
        with mock.patch.object(smbus.os, "open", return_value=-1):
            memory, card = smbus.SMBus("x"), smbus.SMBus("x", allowed={0x50})
        with self.assertRaises(PermissionError):                       # the memory's own settings live there
            memory.write_i2c_block(0x50, 2, b"\1")
        with self.assertRaises(PermissionError):
            card.write_byte(0x51, 2, 1)

    def test_hub_detects_ports_and_orders_bytes(self):
        h = FakeHub()
        d = unihub.UniHubAlV2("x", {}, hid=h)
        self.assertEqual(d.fans, [3, 0, 0, 3])
        self.assertEqual([z.id for z in d.zones], ["unihub.0", "unihub.3"])
        h.feat.clear()
        d.write({"unihub.3": np.tile(np.array([[200, 100, 50]], np.uint8), (60, 1))})
        self.assertEqual([p[1] for p in h.out], [0x36, 0x37])
        self.assertEqual(h.out[0][2:5], bytes((200, 50, 100)))        # R, B, G
        self.assertEqual(sum(1 for b in h.out[0][2:] if b), 3 * 8 * 3)
        self.assertEqual(sum(1 for b in h.out[1][2:] if b), 3 * 12 * 3)
        self.assertEqual([f[:6] for f in h.feat],
                         [bytes((0xE0, 0x16, 1, 0, 0, 0)), bytes((0xE0, 0x17, 1, 0, 0, 0)),
                          bytes((0xE0, 0x10, 0x60, 4, 3, 0)), bytes((0xE0, 0x60, 0, 1, 0, 0))])
        h.feat.clear()                                                # one "show it" for all ports together
        d.write({z: np.zeros((60, 3), np.uint8) for z in ("unihub.0", "unihub.3")})
        self.assertEqual([f[1] for f in h.feat], [0x10, 0x11, 0x10, 0x16, 0x17, 0x10, 0x60])

    def test_hub_limits_white(self):
        out = unihub.limit(np.array([[255, 255, 255], [255, 0, 0]], np.uint8))
        self.assertLessEqual(int(out[0].sum()), 460)
        self.assertEqual(out[1].tolist(), [255, 0, 0])

    def test_hub_matches_single_fans(self):
        h = FakeHub()
        d = unihub.UniHubAlV2("x", {"fans": [2, 0, 0, 0]}, hid=h)
        blue = np.tile(np.array([[28, 113, 216]], np.uint8), (40, 1))
        self.assertIs(d.adjust("unihub.0", blue, {"unihub.3/1": [50, 50, 50]}), blue)
        out = d.adjust("unihub.0", blue, {"unihub.0/1": [100, 90, 50]})
        self.assertEqual((out[:20] == blue[:20]).all(), True)
        self.assertEqual(np.unique(out[20:], axis=0).tolist(), [[28, 102, 108]])
        h.out.clear()
        d.write({"unihub.0": out})
        self.assertEqual((h.out[0][2:5], h.out[0][2 + 24:5 + 24]), (bytes((28, 216, 113)), bytes((28, 108, 102))))
        self.assertEqual((h.out[1][2:5], h.out[1][2 + 36:5 + 36]), (bytes((28, 216, 113)), bytes((28, 108, 102))))
        white = np.full((40, 3), 255, np.uint8)                       # limited to 153 first, then lowered
        out = d.adjust("unihub.0", white, {"unihub.0/1": [80, 100, 100]})
        self.assertEqual((out[0].tolist(), out[39].tolist()), ([153] * 3, [122, 153, 153]))
        self.assertEqual(unihub.limit(out).tolist(), out.tolist())
        on, off = (d.adjust("unihub.0", blue, {}, (1, x)) for x in (True, False))
        self.assertEqual((on[39].tolist(), off[39].tolist(), on[0].tolist()), ([153] * 3, [0] * 3, [28, 113, 216]))

    def test_other_devices_match_colors(self):
        blue = np.tile(np.array([[2, 43, 177]], np.uint8), (12, 1))
        trim = {"corsair.19": [100, 50, 0], "gigabyte.chipset": [50, 100, 100], "unihub.0/0": [0, 0, 0]}
        bus = FakeBus()
        d = corsair.CorsairDram(bus)
        self.assertIs(d.adjust("corsair.1b", blue, trim), blue)
        out = d.adjust("corsair.19", blue, trim)
        self.assertEqual((out.dtype, np.unique(out, axis=0).tolist()), (np.uint8, [[2, 22, 0]]))
        g = gigabyte.GigabyteFusion
        self.assertEqual(g.adjust(None, "gigabyte.chipset", blue[:1], trim).tolist(), [[1, 43, 177]])
        self.assertIs(g.adjust(None, "gigabyte.io_cover", blue, trim), blue)
        self.assertEqual(effects.trim_hex("#022bb1", [100, 50, 0]), "#021600")

    def test_gigabyte_packets(self):
        p = gigabyte.effect_packet(9, (0xFF, 0x21, 0x00))
        self.assertEqual(len(p), 64)
        self.assertEqual(p[:2], bytes((0xCC, 0x91)))
        self.assertEqual(int.from_bytes(p[2:6], "little"), 1 << 9)
        self.assertEqual((p[11], p[12]), (1, 255))
        self.assertEqual(p[14:18], bytes((0x00, 0x21, 0xFF, 0x00)))   # 0x00FF2100 as in OpenRGB
        self.assertEqual(gigabyte.decode_order(0x00010002), (1, 0, 2))
        pk = list(gigabyte.strip_packets(0x58, np.tile(np.array([[1, 2, 3]], np.uint8), (20, 1)), (1, 0, 2)))
        self.assertEqual([len(x) for x in pk], [64, 64])
        self.assertEqual(pk[0][5:8], bytes((2, 1, 3)))
        self.assertEqual(int.from_bytes(pk[1][2:4], "little"), 57)

    def test_corsair(self):
        self.assertEqual(corsair.crc8(b"123456789"), 0xF4)            # standard CRC-8 check value
        b = FakeBus()
        d = corsair.CorsairDram(b)
        self.assertEqual([z.id for z in d.zones], ["corsair.19"])
        self.assertTrue(all(a == 0x19 for a, _ in b.writes), "wrote to an unverified address")
        rgb = np.zeros((12, 3), np.uint8)
        rgb[0] = (9, 8, 7)
        d.write({"corsair.19": rgb})
        self.assertEqual([(r, len(x)) for _, r, x in b.blocks], [(0x31, 32), (0x32, 6)])
        whole = b.blocks[0][2] + b.blocks[1][2]
        self.assertEqual((whole[0], whole[34:37]), (12, bytes((9, 8, 7))))   # reversed wiring
        self.assertEqual(corsair.crc8(whole), 0)

    def test_corsair_ignores_unknown_products(self):
        b = FakeBus(pid=0x7777)
        self.assertEqual(corsair.CorsairDram(b).zones, [])
        self.assertEqual(b.blocks, [])

    def test_smbus_refuses_spd_and_pmic(self):
        bus = smbus.SMBus.__new__(smbus.SMBus)
        bus.fd, bus._addr = -1, None
        for addr in [*range(0x48, 0x58), 0x30, 0x36, 0x08]:
            with self.assertRaises(PermissionError):
                bus.write_byte(addr, 0, 0)

    def test_smbus_retries_refused_messages(self):
        bus = smbus.SMBus.__new__(smbus.SMBus)
        bus.fd, bus._addr = -1, 0x19
        for refusals, code, calls, works in ((2, 6, 3, True), (99, 6, smbus.TRIES, False), (99, 5, 1, False)):
            answers = [OSError(code, "refused")] * refusals + [0]
            with mock.patch.object(smbus.fcntl, "ioctl", side_effect=answers) as ioctl:
                if works:
                    bus.write_block(0x19, 0x31, b"abc")
                else:
                    self.assertRaises(OSError, bus.write_block, 0x19, 0x31, b"abc")
                self.assertEqual(ioctl.call_count, calls)

    def test_cooler_without_coolant_sensor(self):
        c = FakeCooler()
        c.coolant = bytes(3)                                          # what a real 1.3 cooler sends
        d = hydroshift.HydroShift("x", hid=c, settle=False)
        time.sleep(0.3)
        self.assertEqual(d.sensors(), {"fan_rpm": 1320, "pump_rpm": 2650, "coolant": None})
        d.close()
        from arcglow import lcd
        cfg = config.clean({})["lcd"]
        have = {"cpu_temp": 50.0, "gpu_temp": 40.0, "cpu_load": 7.0, "coolant": None}
        self.assertEqual(lcd.shown(cfg, have), ["cpu_load", "cpu_temp", "gpu_temp"])
        self.assertEqual(lcd.shown(cfg, {**have, "coolant": 31.0}), ["coolant", "cpu_temp", "gpu_temp"])
        self.assertEqual(lcd.shown(cfg, {}), ["coolant", "cpu_temp", "gpu_temp"])

    def test_cooler_sensors_and_light(self):
        c = FakeCooler()
        d = hydroshift.HydroShift("x", hid=c, settle=False)
        time.sleep(0.3)
        self.assertEqual(d.sensors(), {"fan_rpm": 1320, "pump_rpm": 2650, "coolant": 31.4})
        self.assertTrue(d.info["firmware"].endswith("1.3"))
        d.set_builtin("", {"builtin": "Static", "colors": ["#102030"], "speed": 50,
                           "brightness": 100, "reverse": True})
        d.set_pump(100)
        d.set_fans(100)
        d.close()
        light = dict(c.sent_a)[0x85]
        self.assertEqual((len(light), light[0], light[1], light[3:6]), (20, 3, 4, bytes((16, 32, 48))))
        self.assertEqual((light[15], light[16], light[19]), (1, 0, 24))
        self.assertEqual((dict(c.sent_a)[0x8A], dict(c.sent_a)[0x8B]), (b"\0\x64", b"\0\x5f"))

    def test_chunking(self):
        data = os.urandom(5000)
        packets = hydroshift.command_b(0x0D, data)
        self.assertEqual(len(packets), 5)
        self.assertEqual(b"".join(p[11:11 + int.from_bytes(p[9:11], "big")] for p in packets), data)
        self.assertEqual(len(hydroshift.command_b(0x17)), 1)


class Logic(unittest.TestCase):
    def test_effects_cover_every_led(self):
        for kind in effects.EFFECTS:
            for t in (0, 1.7, 1e6):
                a = effects.render(effects.normalize({"type": kind}), np.arange(20) / 20, t, {})
                self.assertEqual((a.shape, a.dtype), ((20, 3), np.uint8), kind)
        self.assertEqual(effects.render(effects.normalize({"type": "static"}), np.zeros(1), 0, master=0).max(), 0)

    def test_deep_colors(self):
        self.assertEqual(effects.deepen_hex("#1c71d8"), "#022bb1")
        self.assertEqual([effects.deepen_hex(c) for c in ("#000000", "#ffffff", "#ff0000")],
                         ["#000000", "#ffffff", "#ff0000"])
        spec = effects.normalize({"type": "static", "colors": ["#1c71d8"], "brightness": 50})
        self.assertEqual(effects.render(spec, np.zeros(1), 0, deep=True).tolist(), [[1, 21, 88]])
        self.assertEqual(effects.render(spec, np.zeros(1), 0).tolist(), [[14, 56, 108]])
        self.assertTrue(config.clean({})["deep"])
        self.assertFalse(config.clean({"deep": False})["deep"])

    def test_palette(self):
        from arcglow import palette
        rows = palette.rows()
        self.assertEqual({len(r) for r in rows}, {len(palette.HUES)})
        colors = [c for r in rows for c in r]
        self.assertEqual(len(set(colors)), len(colors))
        self.assertGreaterEqual(len(colors), 200)
        self.assertEqual([effects.normalize({"colors": [c]})["colors"] for c in colors], [[c] for c in colors])

    def test_bad_config_is_repaired(self):
        c = config.clean({"brightness": "x", "effect": {"type": "nope", "colors": ["zz", "#010203"]},
                          "zones": 5, "unihub": {"fans": [99, None]}, "gigabyte": {"argb": "a"},
                          "lcd": {"metrics": ["bogus", "cpu_temp"], "rotation": 45, "accent": 3},
                          "cooling": {"unihub.0": {"mode": "curve", "points": [["a"], [80, 500], [20, 10]]}}})
        self.assertEqual(c["brightness"], 100)
        self.assertEqual((c["effect"]["type"], c["effect"]["colors"]), ("static", ["#010203"]))
        self.assertEqual(c["unihub"]["fans"], [6, None, None, None])
        self.assertEqual((c["lcd"]["metrics"], c["lcd"]["rotation"]), (["cpu_temp"], 0))
        self.assertEqual(c["cooling"]["unihub.0"]["points"], [[20, 10], [80, 100]])
        self.assertEqual(config.clean(c), c)

    def test_fan_colors_are_kept_apart_from_other_settings(self):
        c = config.clean({"unihub": {"fans": [4, 1, 1, 4]}, "trim": {
            "unihub.0/3": [90, "x", -5], "unihub.0/0": [100, 100, 100], "unihub.9/0": [60] * 3, "unihub.3/1": 7,
            "corsair.1b": [100, 80, 100], "gigabyte.io_cover": [70, 100, 100], "hydroshift.ring": [1, 2, 3],
            "gpu.light": [5, 6, 7], "gpu.x": [5, 6, 7], "unihub.0": [50] * 3, "corsair.zz": [50] * 3, "hydroshift.pump": [50] * 3}})
        self.assertEqual(c["trim"], {"unihub.0/3": [90, 100, 0], "corsair.1b": [100, 80, 100],
                                     "gigabyte.io_cover": [70, 100, 100], "hydroshift.ring": [1, 2, 3],
                                     "gpu.light": [5, 6, 7]})
        self.assertEqual(c["unihub"], {"fans": [4, 1, 1, 4]})
        self.assertEqual(config.clean(c), c)
        config.save_profile("Colors", c)
        self.assertEqual(config.load_profile("Colors", config.clean({}))["trim"], {})
        old = {k: v for k, v in c.items() if k != "trim"}              # settings saved by the previous version
        self.assertEqual(config.clean(old), {**c, "trim": {}})

    def test_profiles(self):
        c = config.clean({"brightness": 30, "cooling": {"unihub.0": {"mode": "fixed"}}})
        config.save_profile("Night time", c)
        now = config.clean({"cooling": {}})
        back = config.load_profile("Night time", now)
        self.assertEqual((back["brightness"], back["cooling"]), (30, {}))
        for bad in ("../x", "", "a/b", ".hidden"):
            with self.assertRaises(ValueError):
                config.save_profile(bad, c)


class Media(unittest.TestCase):
    """Pictures, GIFs and looping video, with files made on the spot."""

    def cfg(self, path, **kw):
        return config.clean({"lcd": {"mode": "media", "path": path, **kw}})["lcd"]

    def test_gif_and_picture(self):
        from PIL import Image
        from arcglow import lcd
        d = tempfile.mkdtemp()
        reds = [Image.new("RGB", (300, 200), (v, 0, 0)) for v in (40, 240)]
        reds[0].save(d + "/a.gif", save_all=True, append_images=reds[1:], duration=100, loop=0)
        reds[1].save(d + "/a.png")
        src = lcd.open_source(self.cfg(d + "/a.gif"))
        seen = set()
        for _ in range(12):
            img = src.frame({})
            self.assertEqual(img.size, (480, 480))
            seen.add(img.getpixel((240, 240))[0] > 128)
            time.sleep(0.03)
        self.assertEqual(seen, {True, False})
        src = lcd.open_source(self.cfg(d + "/a.png", overlay=True))
        self.assertEqual(src.frame({"cpu_temp": 50}).getpixel((240, 100))[0], 240)

    def test_video_loops(self):
        from gi.repository import Gst
        from arcglow import lcd
        path = tempfile.mkdtemp() + "/v.mkv"
        p = Gst.parse_launch("videotestsrc num-buffers=24 pattern=ball ! video/x-raw,width=640,height=360,"
                             f"framerate=24/1 ! x264enc ! matroskamux ! filesink location={path}")
        p.set_state(Gst.State.PLAYING)
        p.get_bus().timed_pop_filtered(10 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        p.set_state(Gst.State.NULL)
        src = lcd.open_source(self.cfg(path))
        frames = [src.frame({}).tobytes() for _ in range(60)]          # 2.5 times its length
        src.close()
        self.assertGreater(len(set(frames[30:])), 10, "the video did not loop")

    def test_designed_screens(self):
        from arcglow import lcd, screens
        now = time.struct_time((2026, 1, 1, 10, 24, 0, 3, 1, 0))
        odd = {"cpu_temp": 100.0, "cpu_clock": 5049.7, "fan_rpm": 2500.0, "coolant": 31.4, "gpu_power": 312.0, "ram_load": 100.0}
        for name, (_, places) in config.SCREENS.items():
            self.assertTrue(os.path.isfile(os.path.join(screens.DIR, name + ".jpg")))
            for metrics in ([], ["cpu_clock", "fan_rpm", "gpu_power", "ram_load"], ["coolant", "gpu_temp"]):
                cfg = config.clean({"lcd": {"mode": "theme", "theme": name, "metrics": metrics}})["lcd"]
                for sensors in ({}, odd):
                    r = screens.readings(cfg, sensors)
                    self.assertEqual(len(r), places)
                    self.assertEqual(screens.DRAW[name](r, cfg, now).size, (480, 480))
            src = lcd.open_source(cfg)
            self.addCleanup(src.close)
            cool, hot = (src.frame({"cpu_temp": t, "coolant": t}) for t in (40.0, 95.0))
            self.assertEqual((cool.size, cool.mode), ((480, 480), "RGB"))
            self.assertNotEqual(cool.tobytes(), hot.tobytes())
        cfg["metrics"] = ["cpu_temp", "cpu_clock", "gpu_temp"]
        self.assertEqual([x[1:3] for x in screens.readings(cfg, odd)], [("100", "°C"), ("5.0", "GHz"), ("--", "°C")])
        self.assertEqual([screens.readings(cfg, {"cpu_temp": t})[0][4] for t in (70, 95)], [False, True])

    def test_designed_screen_restarts_cleanly(self):
        from arcglow import lcd, screens
        cfg = config.clean({"lcd": {"mode": "theme", "theme": "arclight"}})["lcd"]
        src = lcd.VideoSource({**cfg, "path": os.path.join(screens.DIR, "arclight.mp4")}, own=True)
        self.addCleanup(src.close)
        f = [np.asarray(src.frame({}).resize((120, 120)), np.int16) for _ in range(152)]
        step = [np.abs(a - b).mean() for a, b in zip(f, f[1:])]
        self.assertLess(step[143], 1.3 * np.median(step), "a jump where the loop restarts")
        self.assertLess(np.abs(f[148] - f[4]).mean(), 0.5)

    def test_missing_background(self):
        from arcglow import lcd, screens
        cfg = config.clean({"lcd": {"mode": "theme", "theme": "aurora"}})["lcd"]
        with mock.patch.object(screens, "DIR", "/nope"), self.assertRaises(ValueError):
            lcd.open_source(cfg)

    def test_broken_file(self):
        from arcglow import lcd
        path = tempfile.mkdtemp() + "/bad.mp4"
        with open(path, "wb") as f:
            f.write(b"not a video")
        with self.assertRaises(ValueError):
            src = lcd.open_source(self.cfg(path))
            self.addCleanup(src.close)
            src.frame({})


class CoolingTest(unittest.TestCase):
    def setUp(self):
        hub = unihub.UniHubAlV2("x", {}, hid=FakeHub())
        aio = mock.Mock()
        self.sent = []
        hub.set_speed = lambda i, p: self.sent.append((f"unihub.{i}", p))
        aio.set_fans = lambda p: self.sent.append(("hydroshift.fans", p))
        aio.set_pump = lambda p: self.sent.append(("hydroshift.pump", p))
        self.e = mock.Mock(sensors={"cpu_temp": 50.0}, config=config.clean({}),
                           workers={"unihub": mock.Mock(dev=hub), "hydroshift": mock.Mock(dev=aio)})
        self.e.device = lambda k: self.e.workers[k].dev
        self.c = engine.Cooling(self.e)

    def use(self, **channels):
        self.e.config = config.clean({"cooling": {k.replace("_", "."): v for k, v in channels.items()}})

    def test_hands_off_by_default(self):
        self.c.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.c.rpm["unihub.0"], 1320)

    def test_curve_missing_sensor_and_release(self):
        self.use(unihub_0={"mode": "curve", "points": [[40, 40], [60, 80]]})
        self.c.tick()
        self.assertEqual(self.sent, [("unihub.0", 60)])
        self.e.sensors = {}
        self.c.tick()
        self.assertEqual(self.sent[-1], ("unihub.0", 100))
        self.e.sensors = {"cpu_temp": 40.0}
        self.c.tick()
        self.assertEqual(self.sent[-1], ("unihub.0", 96))             # slows down gently
        self.use()
        self.c.tick()
        self.assertEqual(self.sent[-1], ("unihub.0", engine.SAFE_FANS))

    def test_floors(self):
        self.use(hydroshift_pump={"mode": "fixed", "percent": 0}, unihub_3={"mode": "fixed", "percent": 0})
        self.c.tick()
        self.assertEqual(dict(self.sent), {"hydroshift.pump": engine.PUMP_FLOOR, "unihub.3": engine.FAN_FLOOR})
        self.sent.clear()
        self.c.release()
        self.assertEqual(dict(self.sent), {"hydroshift.pump": engine.SAFE_PUMP, "unihub.3": engine.SAFE_FANS})


def wait_for(check, timeout=10):
    end = time.monotonic() + timeout
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    return check()


class WholeService(unittest.TestCase):
    def test_everything_together(self):
        hub, cooler, bus, card = FakeHub(), FakeCooler(), FakeBus(), FakeCard()
        model = next(iter(galax.MODELS.values()))
        patches = [
            mock.patch.object(unihub.UniHubAlV2, "find", lambda c: [unihub.UniHubAlV2("x", c["unihub"], hid=hub)]),
            mock.patch.object(hydroshift.HydroShift, "find", lambda c: [hydroshift.HydroShift("x", hid=cooler, settle=False)]),
            mock.patch.object(corsair.CorsairDram, "find", lambda c: [corsair.CorsairDram(bus)]),
            mock.patch.object(gigabyte.GigabyteFusion, "find", lambda c: []),
            mock.patch.object(galax.GalaxGpu, "find", lambda c: [galax.GalaxGpu(card, model)]),
            mock.patch.object(engine, "enumerate_hid", lambda: [])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        path = os.path.join(tempfile.mkdtemp(), "s.sock")
        e = engine.Engine(config.clean({}))
        e.screen.rest = 0.1
        cooler.busy = True                                             # how version 0.2.2 left it
        srv = daemon.Server(path, e)
        e.start()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = daemon.Client(path)
            self.addCleanup(c.close)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            wait_for(lambda: len(cooler.frames) > 12 and len(bus.blocks) > 12
                     and "coolant" in c.call("live")["sensors"])
            s = c.call("state")
            st = {d["key"]: d["status"] for d in s["devices"]}
            self.assertEqual(st, {"unihub": "ok", "hydroshift": "ok", "corsair": "ok", "gigabyte": "missing", "gpu": "ok"})
            self.assertEqual(s["sensors"]["coolant"], 31.4)
            self.assertGreater(len(cooler.frames), 10)
            self.assertEqual((cooler.resets, cooler.unsafe), (1, 0), "a stuck screen must be reset first")
            self.assertIn(b"\0\0\1\x67\x42", cooler.frames[0])        # starts with a baseline SPS
            self.assertEqual([x[0] for x in cooler.control[:2]], [1, 4])
            self.assertGreater(len(bus.blocks), 10)
            self.assertTrue(c.call("preview")["jpeg"])

            c.call("patch", patch={"effect": {"type": "static", "colors": ["#0000ff"]}})
            time.sleep(0.8)
            n = len(hub.out), len(bus.blocks)
            time.sleep(1)
            self.assertEqual((len(hub.out), len(bus.blocks)), n, "a still picture should cause no traffic")
            self.assertEqual(hub.out[-1][2:5], bytes((0, 255, 0)))

            c.call("patch", patch={"effect": {"type": "static", "colors": ["#1c71d8"]}})
            self.assertTrue(wait_for(lambda: hub.out[-1][2:5] == bytes((2, 177, 43)), 3))
            self.assertTrue(wait_for(lambda: hub.feat[-1][1] == 0x60 or hub.feat[-1][1] == 0x50, 1))
            self.assertTrue(wait_for(lambda: card.writes[-1] == (2, bytes((2, 43, 177))), 3))
            self.assertEqual((card.reg[0x27], card.reg[0x2D], card.reg[0x40]), (0, 0x40, 0xFF))
            self.assertEqual(c.call("live")["colors"]["unihub.0"][:6], "1c71d8", "the window shows screen colors")
            c.call("patch", patch={"deep": False})
            self.assertTrue(wait_for(lambda: hub.out[-1][2:5] == bytes((28, 216, 113)), 3))
            c.call("patch", patch={"deep": True, "effect": {"type": "static", "colors": ["#0000ff"]}})
            time.sleep(0.8)
            n = len(hub.out), len(bus.blocks)

            opened = sum(f[1:3] == b"\x50\1" for f in hub.feat)
            c.call("patch", patch={"trim": {"unihub.0/2": [100, 100, 50]}})
            time.sleep(0.5)
            new = hub.out[n[0]:]
            self.assertEqual([p[1] for p in new], [0x30, 0x31], "only that port should be sent again")
            self.assertEqual((new[0][2:5], new[0][2 + 48:5 + 48]), (bytes((0, 255, 0)), bytes((0, 128, 0))))
            self.assertEqual(sum(f[1:3] == b"\x50\1" for f in hub.feat), opened, "the hub was reconnected")
            def cooler_light():
                return [d for cmd, d in cooler.sent_a if cmd == 0x85][-1]
            self.assertEqual(cooler_light()[:6], bytes((3, 4, 2, 0, 0, 255)))
            k = len(bus.blocks), len(hub.out)
            c.call("patch", patch={"trim": {"corsair.19": [100, 100, 40], "hydroshift.ring": [100, 100, 60]}})
            self.assertTrue(wait_for(lambda: len(bus.blocks) == k[0] + 2 and cooler_light()[3:6] == bytes((0, 0, 153)), 3))
            want = corsair.direct_packet(np.tile(np.array([[0, 0, 102]], np.uint8), (12, 1)), False)
            self.assertEqual(sorted(b"".join(b[2] for b in bus.blocks[-2:])), sorted(want))
            self.assertEqual(len(hub.out), k[1], "the hub fans should not be touched")
            c.call("identify", zone="unihub.3", fan=1)
            self.assertTrue(wait_for(lambda: any(p[1] == 0x36 and p[2 + 24:5 + 24] == bytes([153] * 3) for p in hub.out)))
            self.assertTrue(wait_for(lambda: hub.out[-1][1] == 0x37 and hub.out[-1][2 + 36:5 + 36] == bytes((0, 255, 0))))
            n = len(hub.out)
            time.sleep(1.2)
            self.assertEqual(len(hub.out), n, "still sending after the blink ended")

            c.call("patch", patch={"zones": {"unihub.0": {"sync": False, "effect": {"type": "builtin", "builtin": "Meteor"}}}})
            time.sleep(0.8)
            self.assertIn(bytes((0xE0, 0x10, 25, 0, 0, 0, 0)), hub.feat)

            c.call("patch", patch={"lcd": {"mode": "theme", "theme": "cyberpunk"}})
            before = len(cooler.frames)
            self.assertTrue(wait_for(lambda: len(cooler.frames) > before + 48, 5), "the designed screen is not moving")
            self.assertEqual((c.call("live")["lcd_error"], cooler.control[-1][7]), ("", 24))
            first, asked = len(cooler.times), cooler.asked
            time.sleep(3)
            t = np.array(cooler.times[first:])
            self.assertEqual(cooler.asked, asked, "a question while pictures play jams the screen")
            self.assertLess(np.diff(t).max(), 0.12, "the moving picture pauses")
            self.assertAlmostEqual((len(t) - 1) / (t[-1] - t[0]), 24, delta=0.7)
            c.call("patch", patch={"lcd": {"brightness": 55}})
            self.assertTrue(wait_for(lambda: cooler.control[-1][:2] == bytes((4, 55)), 3))
            before = len(cooler.frames)
            self.assertTrue(wait_for(lambda: len(cooler.frames) > before + 24, 3), "stopped after a brightness change")
            self.assertEqual((cooler.jams, cooler.resets), (0, 1))

            cooler.busy = True                                         # firmware gets stuck
            self.assertTrue(wait_for(lambda: cooler.resets == 2))
            before = len(cooler.frames)
            self.assertTrue(wait_for(lambda: len(cooler.frames) > before + 5))

            c.call("patch", patch={"lcd": {"mode": "media", "path": "/nope.mp4"}})
            time.sleep(0.5)
            self.assertIn("choose a picture", c.call("live")["lcd_error"])
            with self.assertRaises(ValueError):
                c.call("load_profile", name="missing")
            c.call("patch", patch={"power": False})
            time.sleep(0.8)
            self.assertEqual(cooler.control[-1][:2], bytes((4, 0)))
        finally:
            srv.shutdown()
            e.stop()
        self.assertEqual(cooler.control[-1][0], 0)                     # back to its own screen
        self.assertEqual((cooler.jams, cooler.unsafe), (0, 0))
        self.assertFalse(config.load()["power"])


if __name__ == "__main__":
    unittest.main()
