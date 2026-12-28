# SPDX-License-Identifier: GPL-2.0-or-later
"""Drivers written by an AI: the lock around them, the checks, the try-out and the requests. No AI and no hardware needed."""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

from arcglow import aidriver, aisandbox, aiwriter, catalog, config, daemon, engine  # noqa: E402
from arcglow.devices.base import Unavailable  # noqa: E402
from arcglow.hid import HidNode  # noqa: E402

NAME = "HyperX Pulsefire Haste"
ENTRY = catalog.get(NAME)
# One connection with an output report of 8 bytes (number 5) and a feature report of 64 bytes (number 6)
DESCRIPTOR = bytes.fromhex("0600ff0901a101150026ff0075088505950809019102" "850695400901b102c0")
GOOD = '''
import struct
ZONES = [{"id": "logo", "name": "Logo", "leds": 1}, {"id": "strip", "name": "Strip", "leds": 2}]
INTERFACE = {"number": 1, "usage_page": 0xFF00}
FPS = 20
def start(io):
    io.send_feature(bytes([6, 1]))
def show(io, colors):
    io.write(bytes([5, 0, *colors["logo"][0]]))
    for i, c in enumerate(colors["strip"]):
        io.write(struct.pack("BBBBB", 5, 1 + i, *c))
def stop(io):
    io.send_feature(bytes([6, 0]))
'''


def node(**kw):
    vid, pid = (int(x, 16) for x in ENTRY["ids"][0].split(":"))
    return HidNode("/dev/null", vid, pid, "test", kw.get("descriptor", DESCRIPTOR), kw.get("interface", 1))


def with_show(body, top=""):
    return f'ZONES = [{{"id": "a", "leds": 1}}]\nINTERFACE = {{}}\nFPS = 20\n{top}\ndef start(io): pass\ndef stop(io): pass\n' \
           f"def show(io, colors):\n" + "".join(f"    {x}\n" for x in body.split("\n"))


class Descriptor(unittest.TestCase):
    def test_reports_and_usages(self):
        n = node()
        self.assertEqual(n.reports(), {"input": {}, "output": {5: 8}, "feature": {6: 64}})
        self.assertEqual(n.usages(), [(0xFF00, 1)])

    def test_picks_the_right_connection(self):
        a, b = node(interface=0), node(interface=2)
        self.assertIs(aidriver.pick([a, b], {"number": 2}), b)
        for wrong in ({"number": 7}, {"usage_page": 1}, {"path": "/dev/sda"}, [1]):
            with self.assertRaises(ValueError):
                aidriver.pick([a, b], wrong)


class Lock(unittest.TestCase):
    def test_refused_before_it_runs(self):
        for bad in ("import os", "from os import path", "import struct, socket", "x = ().__class__", "x = __builtins__",
                    "x = '{0.a}'.format(1)", "x = (i for i in ()).gi_frame", "async def f(): pass",
                    "def f(x):\n    match x:\n        case int(__class__=c): return c", "x = 1 +"):
            with self.subTest(bad), self.assertRaises(ValueError):
                aisandbox.check(with_show("pass", bad))
        with self.assertRaisesRegex(ValueError, "missing function: stop"):
            aisandbox.check("def start(io): pass\ndef show(io, c): pass")
        aisandbox.check(GOOD)

    def test_nothing_useful_is_within_reach(self):
        for bad in ("open('/etc/passwd')", "eval('1')", "exec('1')", "getattr(io, 'write')", "globals()", "type(io)", "print(1)",
                    "vars(io)", "compile('1', '', 'eval')", "breakpoint()", "input()"):
            with self.subTest(bad), self.assertRaisesRegex(OSError, "NameError"):
                aidriver.rehearse(NAME, with_show(bad), [node()])

    def test_the_process_itself_is_locked(self):
        """Even code that got past every check can't open files, connect, start programs or fill the memory."""
        tries = {"file": "open('/etc/passwd')", "write": "open('/tmp/arcglow-x', 'w')", "device": "open('/dev/hidraw0', 'rb')",
                 "socket": "__import__('socket').socket()", "fork": "__import__('os').fork()",
                 "program": "__import__('os').posix_spawn('/bin/true', ['true'], {})", "memory": "bytearray(1 << 30)"}
        for what, code in tries.items():
            with self.subTest(what):
                r = subprocess.run([sys.executable, "-I", "-S", "-c", "import sys, os, socket\nsys.path.insert(0, sys.argv[1])\n"
                                    f"import aisandbox\naisandbox.lock()\ntry:\n    {code}\nexcept (OSError, MemoryError) as e:\n"
                                    "    print('refused')\nelse:\n    print('WORKED')", os.path.dirname(aidriver.SANDBOX)],
                                   capture_output=True, text=True, timeout=20)
                self.assertEqual(r.stdout.strip(), "refused", r.stderr)

    def test_a_driver_that_hangs_is_stopped(self):
        with mock.patch.object(aidriver, "MAX_TIME", 0.7):
            start = time.monotonic()
            with self.assertRaisesRegex(OSError, "too long"):
                aidriver.rehearse(NAME, with_show("while True: pass"), [node()])
            self.assertLess(time.monotonic() - start, 5)

    def test_limits_for_one_picture(self):
        for body, problem in (("for i in range(700): io.write(bytes([5, i % 256]))", "more than 600 messages"),
                              ("for i in range(9): io.sleep(1)", "seconds of sleep")):
            with self.subTest(problem), mock.patch.object(aidriver.time, "sleep"), self.assertRaisesRegex(OSError, problem):
                aidriver.rehearse(NAME, with_show(body), [node()])


class Checks(unittest.TestCase):
    def test_good_driver(self):
        r = aidriver.rehearse(NAME, GOOD, [node()])
        self.assertEqual(r["zones"], [["Logo", 1], ["Strip", 2]])

    def test_repeats_the_picture_for_devices_that_need_it(self):
        for refresh, more in (("REFRESH = 0.1\n", True), ("", False)):
            mouse = FakeMouse()
            dev = aidriver.AiDevice(NAME, refresh + GOOD, [node()], mouse)
            dev.poll()
            self.assertEqual(len(mouse.sent), 1, "nothing to repeat yet")
            dev.write({z.id: z.pos[:, None].repeat(3, 1).astype("uint8") for z in dev.zones})
            first = len(mouse.sent)
            time.sleep(0.15)
            dev.poll()
            self.assertEqual(mouse.sent[1:first] == mouse.sent[first:], more)
            dev.close()

    def test_only_what_the_device_accepts(self):
        for body, problem in (("io.write(bytes([9, 1]))", "no output report 0x09 here, only: 0x05"),
                              ("io.write(bytes([6, 1]))", "no output report 0x06"),
                              ("io.send_feature(bytes([5, 1]))", "no feature report 0x05"),
                              ("io.write(bytes([5]) + bytes(9))", "10 bytes, but output report 0x05 has 9"),
                              ("io.write(b'')", "empty")):
            with self.subTest(problem), self.assertRaisesRegex(OSError, problem):
                aidriver.rehearse(NAME, with_show(body), [node()])

    def test_drivers_that_do_nothing_useful(self):
        for code, problem in ((with_show("pass"), "different messages"),
                              (with_show("io.write(bytes([5, 1]))"), "different messages"),
                              (GOOD.replace('*colors["logo"][0]', "0, 0, 0"), "only zone ai.*logo"),
                              (GOOD.replace('"leds": 2', '"leds": 99999'), "leds must be"),
                              (GOOD.replace('"id": "strip"', '"id": "logo"'), "own id"),
                              (GOOD.replace("ZONES =", "OTHER ="), "ZONES must be"),
                              (GOOD.replace("0xFF00", "0xFF01"), "no connection like")):
            with self.subTest(problem), self.assertRaisesRegex((OSError, ValueError), problem):
                aidriver.rehearse(NAME, code, [node()])

    def test_security_keys_are_left_alone(self):
        fido = node(descriptor=bytes.fromhex("06d0f10901a1010920150026ff007508954081020921" "9540" "9102c0"))
        self.assertEqual(aidriver.nodes_of(ENTRY, [fido]), [])
        self.assertEqual(len(aidriver.nodes_of(ENTRY, [node()])), 1)


class Requests(unittest.TestCase):
    def test_what_the_ai_gets(self):
        text = aiwriter.request(ENTRY, [node()], {"A.cpp": "hid_write(dev, buf, 9);"})
        for part in (NAME, ENTRY["ids"][0], "output reports: 0x05 (9 bytes)", "feature reports: 0x06 (65 bytes)", "hid_write(dev"):
            self.assertIn(part, text)
        for private in (os.path.expanduser("~"), os.uname().nodename, "/dev/"):
            self.assertNotIn(private, text)

    def test_answers(self):
        self.assertEqual(aiwriter.extract(f"Sure!\n```python\n{GOOD}```\nHave fun"), GOOD.strip() + "\n")
        self.assertEqual(aiwriter.extract(GOOD), GOOD.strip() + "\n")
        with self.assertRaisesRegex(ValueError, "can't be done: it uses libusb"):
            aiwriter.extract("CANNOT: it uses libusb")
        with self.assertRaisesRegex(ValueError, "no driver"):
            aiwriter.extract("I can't help with that.")

    def test_download_is_only_read(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as tar:
            for name in ("x/Controllers/Foo/A.cpp", "x/Controllers/Foo/A_Windows.cpp", "x/Controllers/Foo/notes.txt", "../../evil.h"):
                info = tarfile.TarInfo(name)
                info.size = 2
                tar.addfile(info, io.BytesIO(b"ok"))
        seen = []

        def fake(request, timeout):
            seen.append(request.full_url)
            return io.BytesIO(data.getvalue())
        with mock.patch.object(aiwriter.urllib.request, "urlopen", fake):
            files = aiwriter.download("1.1/Foo+Bar")
        self.assertEqual([u.rsplit("=", 1)[1] for u in seen], ["Controllers/Foo", "Controllers/Bar"])
        self.assertTrue(all(u.startswith("https://gitlab.com/CalcProgrammer1/OpenRGB/") for u in seen))
        self.assertIn("A.cpp", files)
        self.assertFalse({f for f in files if "Windows" in f or f.endswith("txt")})

    def test_an_ai_program_corrects_itself(self):
        """The "AI" answers with a broken driver first, and with a good one when it is told what was wrong."""
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("bad", GOOD.replace("[5, 0,", "[7, 0,")), ("good", GOOD)):
                with open(f"{d}/{name}", "w") as f:
                    f.write(f"```python\n{text}```")
            with open(d + "/my-ai", "w") as f:
                f.write(f'#!/bin/sh\nif grep -q "no output report 0x07"; then cat {d}/good; else cat {d}/bad; fi\n')
            os.chmod(d + "/my-ai", 0o755)
            job = aiwriter.Job(ENTRY, {"tool": "command", "command": d + "/my-ai --fast"}, nodes=[node()], files={"A.cpp": "x"})
            job.run()
            self.assertEqual((job.phase, job.text), ("done", ""))
            self.assertEqual(job.code, GOOD.strip() + "\n")
            for command, problem in ((d + "/none", "no program called"), ("", "Enter the command"), ("false", "stopped with a problem")):
                job = aiwriter.Job(ENTRY, {"tool": "command", "command": command}, nodes=[node()], files={"A.cpp": "x"})
                job.run()
                self.assertEqual(job.phase, "error")
                self.assertIn(problem, job.text)

    def test_cancel_stops_the_ai(self):
        job = aiwriter.Job(ENTRY, {"tool": "command", "command": "sleep 60"}, nodes=[node()], files={"A.cpp": "x"})
        job.start()
        time.sleep(0.5)
        job.cancel.set()
        job.join(5)
        self.assertEqual((job.is_alive(), job.phase), (False, "stopped"))

    def test_claude_gets_no_tools(self):
        with mock.patch.object(aiwriter, "claude", lambda: "/x/claude"):
            c = aiwriter.command({"tool": "claude", "command": ""})
        self.assertEqual(c[c.index("--tools") + 1], "")
        self.assertTrue({"--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(c))

    def test_every_offered_device_has_code_to_work_from(self):
        offered = [e for e in catalog.entries() if "src" in e]
        self.assertGreater(len(offered), 1500)
        for e in offered:
            self.assertRegex(e["src"], r"^(1\.1|next)/\w+(\+\w+)*$")
            self.assertNotIn("native", e)


def absent(cls):
    """One of our own drivers in a PC without its hardware"""
    def find(_config):
        raise Unavailable("missing", "")
    return type(cls.__name__, (cls,), {"find": staticmethod(find)})


class FakeMouse(aidriver.Recorder):
    """The device in the try-outs"""

    def __init__(self):
        super().__init__()
        self.closed = False

    def close(self):
        self.closed = True


class InTheService(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mouse, self.plugged = FakeMouse(), [node()]
        for p in (mock.patch.object(config, "DIR", self.tmp.name), mock.patch.object(engine, "enumerate_hid", lambda: self.plugged),
                  mock.patch.object(aidriver, "enumerate_hid", lambda: self.plugged),
                  mock.patch.object(aidriver, "HidDevice", lambda path: self.mouse),
                  mock.patch.object(engine.devices, "ALL", [absent(c) for c in engine.devices.ALL]),
                  mock.patch.object(catalog, "connected_ids", lambda: {ENTRY["ids"][0]}),
                  mock.patch.object(aidriver.Trial, "HOLD", 0.15), mock.patch.object(aidriver.Trial, "RAINBOW", 0.3)):
            p.start()
            self.addCleanup(p.stop)

    def service(self):
        e = engine.Engine(config.load())
        for w in e.workers.values():
            w.start()
        self.addCleanup(self.stop, e)
        return e

    @staticmethod
    def stop(e):
        e.stopping.set()
        for w in e.workers.values():
            w.wake.set()
            w.join(5)

    def wait(self, check, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.02)
        self.fail("took too long")

    def ask(self, e, cmd, **args):
        return daemon.handle(e, {"cmd": cmd, **args})

    def test_from_found_to_kept_and_removed(self):
        e = self.service()
        hw = e.hardware()
        self.assertEqual(list(hw["ai"]["can"]), [NAME])
        with self.assertRaisesRegex(ValueError, "Try the driver"):
            self.ask(e, "ai_keep", by="x")
        self.ask(e, "ai_try", name=NAME, code=GOOD)
        self.wait(lambda: self.ask(e, "ai_trial")["phase"] != "running")
        self.assertEqual(self.ask(e, "ai_trial")["phase"], "done", self.ask(e, "ai_trial"))
        for color in ("ff0000", "00ff00", "0000ff", "ffffff"):
            self.assertIn(bytes.fromhex("0500" + color), self.mouse.sent)
        self.assertEqual((self.mouse.sent[0], self.mouse.sent[-1], self.mouse.closed), (b"\6\1", b"\6\0", True))
        self.assertFalse(os.path.exists(self.tmp.name + "/drivers"), "nothing is kept before the user says so")

        self.ask(e, "ai_keep", by="Claude")
        key = aidriver.key_of(NAME)
        self.wait(lambda: e.workers[key].status == "ok")
        hw = e.hardware()
        self.assertEqual((hw["ai"]["can"], hw["ai"]["kept"][key]["by"], hw["native"][key]), ({}, "Claude", NAME))
        self.assertTrue(set(ENTRY["detectors"]) <= e.ai_detectors()[key], "OpenRGB must leave it alone")
        self.assertEqual({z["id"] for d in e.state()["devices"] for z in d["zones"]}, {key + ".logo", key + ".strip"})
        self.assertEqual(self.ask(e, "ai_code", key=key)["code"], GOOD)
        self.ask(e, "patch", patch={"effect": {"type": "static", "colors": ["#102030"]}, "deep": False,
                                    "trim": {key + ".logo": [50, 100, 100]}})
        self.wait(lambda: bytes.fromhex("0500082030") in self.mouse.sent)

        again = self.service()                               # after a restart it is still there
        self.assertIn(key, again.workers)
        self.ask(e, "patch", patch={"hardware": {"off": [key]}})
        self.wait(lambda: e.workers[key].status == "off")
        self.assertNotIn(key, e.ai_detectors())
        self.ask(e, "ai_remove", key=key)
        self.assertEqual((key in e.workers, os.listdir(self.tmp.name + "/drivers"), e.config["hardware"]["off"]), (False, [], []))
        with self.assertRaises(ValueError):
            self.ask(e, "ai_remove", key="openrgb")

    def test_trouble_in_the_try_out(self):
        e = self.service()
        for code, phase in ((GOOD.replace("0xFF00", "0xFF01"), "error"), (GOOD.replace("def stop", "def halt"), "error")):
            self.ask(e, "ai_try", name=NAME, code=code)
            self.wait(lambda: self.ask(e, "ai_trial")["phase"] != "running")
            self.assertEqual(self.ask(e, "ai_trial")["phase"], phase)
            self.assertEqual(self.mouse.sent, [], "a driver that fails the checks never reaches the device")
        with mock.patch.object(aidriver, "HidDevice", side_effect=PermissionError):
            self.ask(e, "ai_try", name=NAME, code=GOOD)
            self.wait(lambda: self.ask(e, "ai_trial")["phase"] == "setup")
        with mock.patch.object(aidriver.Trial, "HOLD", 30):
            self.ask(e, "ai_try", name=NAME, code=GOOD)
            self.wait(lambda: self.mouse.sent)
            start = time.monotonic()
            self.ask(e, "ai_end")
            self.assertLess(time.monotonic() - start, 3)
        self.assertEqual((self.mouse.sent[-1], self.ask(e, "ai_trial")["phase"]), (b"\6\0", "none"))

    def test_only_for_devices_that_are_there(self):
        e = self.service()
        self.plugged = []
        for name in (NAME, "Logitech G502 X Plus", "no such thing"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "plugged in now"):
                self.ask(e, "ai_try", name=name, code=GOOD)

    def test_only_boards_without_a_driver_of_ours(self):
        e = engine.Engine(config.load())
        self.plugged = [HidNode("/dev/null", 0x048D, 0x5711, "board", DESCRIPTOR, 1)]
        for board, offered in (("B650E AORUS STEALTH ICE", []), ("B850 AORUS STEALTH ICE", ["Gigabyte B850 AORUS STEALTH ICE"])):
            self.assertEqual(list(e.ai_candidates({"048d:5711"}, ("Gigabyte", board))), offered)

    def test_settings(self):
        c = config.clean({"ai": {"tool": "rm", "command": None}, "hardware": {"off": ["ai.x-1", "ai.../x", 5, "mouse"]},
                          "trim": {"ai.x-1.logo": [1, 2, 3]}})
        self.assertEqual((c["ai"], c["hardware"]["off"]), ({"tool": "claude", "command": ""}, ["mouse", "ai.x-1"]))
        self.assertEqual(c["trim"], {"ai.x-1.logo": [1, 2, 3]})


if __name__ == "__main__":
    unittest.main()
