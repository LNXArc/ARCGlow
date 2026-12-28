# SPDX-License-Identifier: GPL-2.0-or-later
"""The hardware catalog, and hardware that runs through OpenRGB."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from test_arcglow import FakeCooler, FakeHub, FakeLogitech, wait_for  # noqa: E402

from arcglow import catalog, config, engine  # noqa: E402
from arcglow.devices import corsair, galax, gigabyte, hydroshift, logitech, openrgb, unihub  # noqa: E402

BOARD = ("Gigabyte Technology Co., Ltd.", "B650E AORUS STEALTH ICE")
FIND_BOARD = gigabyte.GigabyteFusion.__dict__["find"]          # the real one; most tests replace it
KEYBOARD, MSI = "Razer Huntsman Elite", "MSI motherboard MS-7D25"


class Catalog(unittest.TestCase):
    def test_complete_and_consistent(self):
        entries = catalog.entries()
        self.assertGreater(len(entries), 2500)
        self.assertEqual(len({e["name"].lower() for e in entries}), len(entries))
        used = set()
        for e in entries:
            self.assertIn(e["kind"], catalog.KINDS, e)
            self.assertIn(e["since"], catalog.SINCE, e)
            self.assertTrue(e["brand"] and (e.get("detectors") or e.get("native")), e)
            self.assertIn(e.get("native", "gpu"), config.NATIVE)
            used |= set(e.get("detectors", ()))
        self.assertEqual(catalog.known_detectors() - used, {"Debug Controllers", "Unknown"})
        for kind in catalog.KINDS:
            self.assertTrue(any(e["kind"] == kind for e in entries), kind)

    def test_kinds(self):
        for name, kind in {"Corsair Ironclaw Wireless": "mouse", "Corsair K70 RGB": "keyboard", "NZXT Kraken X3 Series RGB": "cooler",
                           "Razer Kraken V3": "headset", "Razer Firefly": "mousemat", "Lian Li Uni Hub - SL": "fan",
                           "MSI motherboard MS-7D25": "motherboard", "Logitech G915 X": "keyboard"}.items():
            self.assertEqual(catalog.get(name)["kind"], kind, name)

    def test_finding(self):
        ids = {"048d:5711", "0416:7399", "0cf2:a104", "046d:c095", "10de:2782:10de:17af", "1d6b:0002"}
        self.assertEqual(set(catalog.find(ids, BOARD)), {
            "Gigabyte B650E AORUS STEALTH ICE", "Lian Li HydroShift LCD RGB", "Lian Li Uni Hub - AL V2",
            "Logitech G502 X Plus", "GALAX / KFA2 GeForce RTX 4070 Ti"})
        found = catalog.find({"048d:5711"}, (BOARD[0], "SOMETHING NEW"))
        self.assertEqual(found, ["Gigabyte motherboard with RGB Fusion 2 (USB, other models)"])
        self.assertEqual(catalog.native_entry("corsair", {"model": "Dominator Titanium RGB DDR5"}, BOARD),
                         "Corsair Dominator Titanium RGB DDR5")
        self.assertIsNone(catalog.is_connected(catalog.get("Corsair Vengeance RGB DDR5"), ids, BOARD))

    def test_settings(self):
        c = config.clean({"hardware": {"off": ["gpu", "x", 3], "added": [KEYBOARD, KEYBOARD, 5, None],
                                       "leds": {"openrgb.abcdef-0/1": "30", "../x": 4}}})
        self.assertEqual(c["hardware"], {"off": ["gpu"], "added": [KEYBOARD], "leds": {"openrgb.abcdef-0/1": 30}})
        self.assertEqual(config.clean({"hardware": 7})["hardware"], config.DEFAULT["hardware"])
        self.assertEqual(config.clean({"trim": {"openrgb.abcdef-0/1": [1, 2, 3]}})["trim"], {"openrgb.abcdef-0/1": [1, 2, 3]})


class ThroughOpenRgb(unittest.TestCase):
    def setUp(self):
        self.log = os.path.join(tempfile.mkdtemp(), "log")
        home = tempfile.mkdtemp()
        env = {"ARCGLOW_OPENRGB": os.path.join(HERE, "fake_openrgb.py"), "FAKE_LOG": self.log, "XDG_CONFIG_HOME": home}
        self.hub, self.cooler, self.board = FakeHub(), FakeCooler(), []
        nothing = classmethod(lambda cls, c: [])
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(config, "DIR", os.path.join(home, "arcglow")),
                  mock.patch.object(unihub.UniHubAlV2, "find", lambda c: [unihub.UniHubAlV2("x", c["unihub"], hid=self.hub)]),
                  mock.patch.object(hydroshift.HydroShift, "find",
                                    lambda c: [hydroshift.HydroShift("x", hid=self.cooler, settle=False)]),
                  mock.patch.object(corsair.CorsairDram, "find", nothing), mock.patch.object(galax.GalaxGpu, "find", nothing),
                  mock.patch.object(gigabyte.GigabyteFusion, "find", lambda c: list(self.board)),
                  mock.patch.object(catalog, "board", lambda root="/sys": BOARD),
                  mock.patch.object(catalog, "connected_ids", lambda root="/sys": {"1532:0226", "1462:7d25", "1b1c:0c10"}),
                  mock.patch.object(openrgb.Server, "delay", 800), mock.patch.object(openrgb.Server, "watch", 0.4),
                  mock.patch.object(openrgb.OpenRgb, "search", 3)):
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, *added, **more):
        self.e = engine.Engine(config.clean({"effect": {"type": "static", "colors": ["#ff0000"]}, "deep": False,
                                             "hardware": {"added": list(added), **more}}), save=False)
        self.e.start()
        self.addCleanup(self.e.stop)
        self.w = self.e.workers["openrgb"]

    def notes(self, what=None):
        try:
            with open(self.log) as f:
                rows = [json.loads(line) for line in f if line.endswith("\n")]
        except OSError:
            return []
        return [r for r in rows if what in (None, r["what"])]

    def ready(self, n):
        self.assertTrue(wait_for(lambda: self.w.status == "ok" and len(self.w.dev.zones) == n, 15), (self.w.status, self.w.message))

    def pick(self, **hardware):
        self.e.patch({"hardware": hardware})

    def test_nothing_chosen_nothing_started(self):
        self.run_with()
        self.assertTrue(wait_for(lambda: self.w.status == "unused" and self.e.workers["unihub"].status == "ok"))
        s = self.e.state()
        self.assertEqual((self.notes(), [d["key"] for d in s["devices"]]),
                         ([], ["unihub", "gigabyte", "corsair", "hydroshift", "gpu"]))
        self.assertEqual(s["hardware"]["native"]["unihub"], "Lian Li Uni Hub - AL V2")
        self.assertIsNone(self.e.finder.server.process)

    def test_direct_and_own_effects(self):
        self.run_with(KEYBOARD, MSI)
        self.ready(3)
        found = self.notes("detect")[0]
        self.assertEqual(found["on"], ["MSI Mystic Light MS_7D25", KEYBOARD])
        self.assertEqual(found["off"], len(catalog.known_detectors()) - 2)
        names = {z.name: z for z in self.w.dev.zones}
        self.assertEqual(list(names), ["MSI MPG Z690", "Keyboard", "Logo"])
        np.testing.assert_allclose(names["Keyboard"].pos[:7], [0, 1 / 6, 2 / 6, 3 / 6, 4 / 6, 5 / 6, 0])
        self.assertTrue(wait_for(lambda: self.notes("leds")))
        self.assertEqual(self.notes("leds")[-1]["leds"], ["ff0000"] * 13)
        self.assertTrue(wait_for(lambda: self.notes("mode")[-1]["mode"] == "Static"))
        self.assertEqual(self.notes("mode")[-1]["colors"], ["ff0000"])
        self.assertEqual([m["mode"] for m in self.notes("mode")], ["Direct", "Static"])

        time.sleep(0.3)
        n = len(self.notes())
        time.sleep(0.8)
        self.assertEqual(len(self.notes()), n, "a still picture should cause no traffic")
        for v in range(10, 30):                                        # a slider on the move
            self.e.patch({"effect": {"type": "breathing", "colors": ["#0000%02x" % v], "speed": 100}})
            time.sleep(0.03)
        self.assertTrue(wait_for(lambda: self.notes("mode")[-1]["mode"] == "Breathing"))
        time.sleep(0.6)
        self.assertEqual(len(self.notes("mode")), 3, "every step was written to the board's memory")
        self.assertEqual((self.notes("mode")[-1]["speed"], self.notes("mode")[-1]["colors"]), (0, ["00001d"]))

        logo = names["Logo"].id
        self.e.patch({"zones": {logo: {"sync": False, "effect": {"type": "static", "colors": ["#00ff00"]}}},
                      "trim": {logo: [100, 50, 100]}})
        self.assertTrue(wait_for(lambda: self.notes("leds")[-1]["leds"][12] == "008000"))
        self.e.patch({"power": False})
        self.assertTrue(wait_for(lambda: self.notes("leds")[-1]["leds"] == ["000000"] * 13))
        self.assertTrue(wait_for(lambda: self.notes("mode")[-1]["mode"] == "Static"))
        self.assertEqual(self.notes("mode")[-1]["colors"], ["000000"])
        s = self.e.state()["hardware"]["added"]
        self.assertEqual(s, {KEYBOARD: ("ok", ""), MSI: ("ok", "")})
        self.assertEqual(self.notes("unexpected"), [])

    def test_number_of_leds(self):
        self.run_with("Corsair Commander Pro")
        self.assertTrue(wait_for(lambda: self.w.status == "ok", 15))
        part = self.w.dev.info["controllers"][0]["parts"][0]
        self.assertEqual((self.w.dev.zones, part["count"], part["max"]), ([], 0, 204))
        self.pick(leds={part["id"]: 24})
        self.assertTrue(wait_for(lambda: self.w.dev and self.w.dev.zones and self.w.dev.zones[0].count == 24, 15))
        self.assertTrue(wait_for(lambda: self.notes("leds") and self.notes("leds")[-1]["leds"] == ["ff0000"] * 24))
        self.assertEqual(len(self.notes("start")), 1)

    def test_changing_the_choice(self):
        self.run_with(KEYBOARD)
        self.ready(2)
        self.pick(added=[KEYBOARD, "Corsair Commander Pro"])
        self.assertTrue(wait_for(lambda: len(self.notes("detect")) == 2, 15))
        self.assertEqual(self.notes("detect")[1]["on"], ["Corsair Commander Pro", KEYBOARD])
        self.ready(2)
        process = self.e.finder.server.process
        self.pick(added=[])
        self.assertTrue(wait_for(lambda: self.w.status == "unused"))
        self.assertIsNotNone(process.wait(5))
        self.assertNotIn("openrgb", self.e.live()["status"])

    def test_new_detectors_stay_off(self):
        os.environ.update(FAKE_VERSION="1.3", FAKE_NEW="Something from the future")
        self.run_with(KEYBOARD)
        self.ready(2)
        self.assertEqual(len(self.notes("start")), 2)
        self.assertEqual([d["on"] for d in self.notes("detect")], [[KEYBOARD]])

    def test_never_two_drivers_on_one_device(self):
        other = "Gigabyte motherboard with RGB Fusion 2 (USB, other models)"
        self.board = [mock.Mock(zones=[], info={}, max_fps=20, poll=lambda: False)]
        self.run_with(other)
        mine = self.e.workers["gigabyte"]
        self.assertTrue(wait_for(lambda: self.w.status == "unused" and mine.status == "ok"))
        self.assertIn("already", self.e.state()["hardware"]["added"][other][1])
        self.assertEqual(self.notes(), [])
        self.pick(off=["gigabyte"])
        self.ready(1)
        self.assertEqual((mine.status, mine.dev), ("off", None))
        self.assertTrue(self.board[0].close.called)
        process = self.e.finder.server.process
        opened = []
        gigabyte.GigabyteFusion.find = lambda c: (opened.append(process.poll()), list(self.board))[1]
        self.pick(off=[])
        self.assertTrue(wait_for(lambda: mine.status == "ok", 15))
        self.assertIsNotNone(opened[0], "OpenRGB was still running")

    def test_logitech_next_to_another_logitech(self):
        """OpenRGB's detector for all newer Logitech keyboards must not reach the one we run ourselves."""
        fake, fake2 = FakeLogitech(), FakeLogitech("mouse")
        with mock.patch.object(logitech.LogitechKeyboard, "find", lambda c: [logitech.LogitechKeyboard("x", "G915 X", hid=fake)]), \
                mock.patch.object(logitech.LogitechMouse, "find", lambda c: [logitech.LogitechMouse("x", "G502 X PLUS", hid=fake2)]):
            self.run_with(KEYBOARD, "Logitech G512")
            self.ready(2)
            self.assertEqual(self.notes("detect")[0]["on"], ["Logitech G512", KEYBOARD])
            self.assertTrue(wait_for(lambda: set(fake.on.values()) == {(255, 0, 0)} == set(fake2.on.values())))
            s = self.e.state()
            self.assertEqual(s["hardware"]["native"]["keyboard"], "Logitech G915 X")
            self.assertEqual(s["hardware"]["native"]["mouse"], "Logitech G502 X Plus")
            self.pick(off=["keyboard", "mouse"])
            self.assertTrue(wait_for(lambda: fake.closed and fake2.closed))
            self.assertEqual((fake.control, fake2.control), ((0, 0), (0, 0)), "back to their own lighting")
            self.e.stop()

    def test_other_boards_are_left_out(self):
        self.run_with("Gigabyte B850 AORUS STEALTH ICE")
        self.assertTrue(wait_for(lambda: self.w.status == "unused"))
        self.assertIn("different motherboard", self.e.state()["hardware"]["added"]["Gigabyte B850 AORUS STEALTH ICE"][1])

    def test_another_gigabyte_board_with_the_same_chip(self):
        """ArcGlow's own driver only knows the lights of one board. It leaves the others to OpenRGB."""
        node = mock.Mock(vid=0x048D, pid=0x5711, path="x", has_report=lambda r: r == 0xCC)
        with mock.patch.object(gigabyte, "enumerate_hid", lambda: [node]), mock.patch.object(engine, "enumerate_hid", lambda: [node]), \
                mock.patch.object(gigabyte.GigabyteFusion, "find", FIND_BOARD), \
                mock.patch.object(gigabyte.GigabyteFusion, "__init__", lambda s, path, cfg: setattr(s, "path", path)):
            for name, mine in (("B650E AORUS STEALTH ICE", 1), ("B850 AORUS STEALTH ICE", 0), ("", 0)):
                with mock.patch.object(catalog, "board", lambda root="/sys": (BOARD[0], name)):
                    self.assertEqual(len(gigabyte.GigabyteFusion.find({})), mine, name)
            self.assertEqual(engine.why_missing(gigabyte.GigabyteFusion)[0], "error")
            with mock.patch.object(catalog, "board", lambda root="/sys": (BOARD[0], "B850 AORUS STEALTH ICE")), \
                    mock.patch.object(catalog, "connected_ids", lambda root="/sys": {"048d:5711"}):
                self.run_with("Gigabyte B850 AORUS STEALTH ICE")
                self.ready(1)
                own = self.e.workers["gigabyte"]
                self.assertEqual((own.status, own.dev), ("off", None))       # paused for OpenRGB
                self.assertIn("another Gigabyte board", engine.why_missing(gigabyte.GigabyteFusion)[1])
                self.assertEqual(self.notes("detect")[0]["on"], ["Gigabyte RGB Fusion 2 USB"])
                self.e.stop()

    def test_not_installed_too_old_not_there(self):
        self.run_with(KEYBOARD, "Logitech G515 LS TKL")
        self.assertTrue(wait_for(lambda: self.w.status == "ok", 15))
        s = self.e.state()["hardware"]
        self.assertEqual((s["openrgb"], s["added"]["Logitech G515 LS TKL"]),
                         ((0, 9), ("setup", "Needs OpenRGB 1.0 or newer. This PC has 0.9.")))
        self.pick(added=["G.Skill, GeIL, T-Force, ADATA and other memory with ENE lighting", "Patriot Viper RGB memory", "Philips Hue"])
        self.ready(1)
        s = self.e.state()["hardware"]["added"]
        self.assertEqual(s["Patriot Viper RGB memory"], ("ok", "OpenRGB found: ENE DRAM"))
        self.assertIn("address", s["Philips Hue"][1])
        self.pick(added=["Logitech G203 Lightsync"])
        self.assertTrue(wait_for(lambda: self.w.status == "missing", 15))
        with mock.patch.object(openrgb, "program", lambda: None):
            self.pick(added=[KEYBOARD])
            self.assertTrue(wait_for(lambda: self.w.status == "setup"))
            self.assertIn("not installed", self.e.state()["hardware"]["added"][KEYBOARD][1])
            self.assertIsNone(self.e.finder.server.process)

    def test_openrgb_crashes(self):
        self.run_with(KEYBOARD)
        self.ready(2)
        self.e.finder.server.process.kill()
        self.assertTrue(wait_for(lambda: self.w.status == "error"))
        self.ready(2)
        self.assertEqual(self.e.workers["unihub"].status, "ok")

    def test_own_settings_are_used_but_not_changed(self):
        folder = os.path.join(os.environ["XDG_CONFIG_HOME"], "OpenRGB")
        os.makedirs(folder)
        own = {"PhilipsHueDevices": {"bridges": [{"ip": "10.0.0.2"}]}, "Client": {"clients": []},
               "Detectors": {"detectors": {"Mine": True}}}
        with open(os.path.join(folder, "OpenRGB.json"), "w") as f:
            json.dump(own, f)
        self.run_with(KEYBOARD)
        self.ready(2)
        d = self.notes("detect")[0]
        self.assertEqual((d["on"], d["extra"]), ([KEYBOARD], ["PhilipsHueDevices"]))
        with open(os.path.join(folder, "OpenRGB.json")) as f:
            self.assertEqual(json.load(f), own)
        self.assertEqual(os.stat(self.e.finder.server.path).st_mode & 0o777, 0o600)

    def test_switching_own_devices_off(self):
        self.run_with()
        self.e.patch({"cooling": {"unihub.0": {"mode": "fixed", "percent": 25}, "hydroshift.pump": {"mode": "fixed", "percent": 90}}})
        hub, aio = (self.e.workers[k] for k in ("unihub", "hydroshift"))
        self.assertTrue(wait_for(lambda: len(self.cooler.frames) > 20 and len(self.e.cooling.current) == 2))
        speeds = []
        with mock.patch.object(unihub.UniHubAlV2, "set_speed", lambda s, i, p: speeds.append((i, p))):
            self.pick(off=["unihub", "hydroshift"])
            self.assertTrue(wait_for(lambda: (hub.status, aio.status) == ("off", "off")))
            time.sleep(1.5)
        self.assertEqual(speeds, [(0, engine.SAFE_FANS)])
        self.assertEqual(self.cooler.control[-1][0], 0, "the cooler should show its own screen")
        n, k = len(self.cooler.frames), len(self.hub.out)
        time.sleep(0.6)
        self.assertEqual((len(self.cooler.frames), len(self.hub.out)), (n, k))
        self.assertEqual(self.e.live()["cooling"], {})
        self.pick(off=[])
        self.assertTrue(wait_for(lambda: len(self.cooler.frames) > n + 20 and len(self.hub.out) > k))
        self.assertEqual((self.cooler.jams, self.cooler.unsafe), (0, 0))


if __name__ == "__main__":
    unittest.main()
