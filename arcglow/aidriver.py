# SPDX-License-Identifier: GPL-2.0-or-later
"""Drivers written by an AI for one device that the user picked: checking, trying, keeping and running them.

The driver itself runs locked up in aisandbox.py. Everything it wants to send comes through Link, which only
knows the one device, and only passes on what that device says it accepts.
"""
import hashlib
import json
import os
import re
import select
import subprocess
import sys
import threading
import time

import numpy as np

from . import aisandbox, catalog, config
from .devices.base import Device, Unavailable, Zone
from .hid import HidDevice, enumerate_hid

SANDBOX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "aisandbox.py")
MAX_MESSAGES, MAX_REST, MAX_TIME = 600, 2.0, 6.0       # for one picture
MAX_LEDS = 2000
SECURITY_KEY = 0xF1D0                                   # never touch these


# --- which device ---------------------------------------------------------------
def nodes_of(entry, nodes=None):
    """The USB connections of an entry of the catalog that is plugged in."""
    ids = set(entry.get("ids", ()))
    mine = [n for n in (enumerate_hid() if nodes is None else nodes) if f"{n.vid:04x}:{n.pid:04x}" in ids]
    return [] if any(page == SECURITY_KEY for n in mine for page, _ in n.usages()) else mine


def may_use(nodes):
    """True when we are allowed to open what a driver would need."""
    mine = [n for n in nodes if n.reports()["output"] or n.reports()["feature"]] or nodes
    return all(os.access(n.path, os.R_OK | os.W_OK) for n in mine)


def key_of(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return f"ai.{slug}-{hashlib.sha256(name.encode()).hexdigest()[:4]}"


def pick(nodes, want):
    """The connection that a driver asked for."""
    want = want or {}
    if not isinstance(want, dict) or set(want) - {"number", "usage_page", "usage"}:
        raise ValueError("INTERFACE must be a dict with number, usage_page and usage")
    fits = []
    for n in nodes:
        page, usage = want.get("usage_page"), want.get("usage")
        if want.get("number") not in (None, n.interface):
            continue
        if (page, usage) == (None, None) or any(page in (None, p) and usage in (None, u) for p, u in n.usages()):
            fits.append(n)
    if not fits:
        raise ValueError("this device has no connection like the one in INTERFACE")
    return next((n for n in fits if n.reports()["output"] or n.reports()["feature"]), fits[0])


class Link:
    """The only way from a driver to its device."""

    def __init__(self, node, hid=None):
        self.reports = node.reports()
        self.hid = hid or HidDevice(node.path)
        self.lock = threading.Lock()
        self.fresh()

    def fresh(self):
        self.messages, self.rest = 0, 0.0

    def _size(self, kind, report):
        sizes = self.reports[kind]
        if report not in sizes:
            raise ValueError(f"the device has no {kind} report 0x{report:02x} here, only: "
                             + (", ".join(f"0x{r:02x}" for r in sorted(sizes)) or "none"))
        return sizes[report] + 1

    def _data(self, kind, data):
        data = bytes.fromhex(data)
        if not data:
            raise ValueError("empty message")
        size = self._size(kind, data[0])
        if len(data) > size:
            raise ValueError(f"{len(data)} bytes, but {kind} report 0x{data[0]:02x} has {size} including its number")
        return data

    def handle(self, m):
        op = m.get("op")
        self.messages += 1
        if self.messages > MAX_MESSAGES:
            raise ValueError(f"more than {MAX_MESSAGES} messages for one picture")
        if op == "write":
            self.hid.write(self._data("output", m["data"]))
        elif op == "send_feature":
            self.hid.send_feature(self._data("feature", m["data"]))
        elif op == "get_feature":
            return self.hid.get_feature(m["report"], min(self._size("feature", m["report"]), max(1, m["size"])))
        elif op == "read":
            return self.hid.read(min(4096, max(1, m["size"])), min(0.5, max(0.0, m["timeout"])))
        elif op == "sleep":
            pause = min(1.0, max(0.0, m["seconds"]))
            self.rest += pause
            if self.rest > MAX_REST:
                raise ValueError(f"more than {MAX_REST:.0f} seconds of sleep for one picture")
            time.sleep(pause)
        else:
            raise ValueError("unknown request")
        return b""

    def close(self):
        self.hid.close()


class Sandbox:
    def __init__(self, code):
        aisandbox.check(code)
        self.link, self.rest = None, b""
        self.process = subprocess.Popen([sys.executable, "-I", "-S", SANDBOX], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0, cwd="/", env={"LANG": "C.UTF-8"})
        try:
            self._send({"code": code})
            self.about = self._work()
        except BaseException:
            self.close()
            raise

    def _send(self, message):
        data = memoryview(json.dumps(message).encode() + b"\n")
        try:
            while data:
                data = data[self.process.stdin.write(data):]
        except OSError:
            raise OSError("the driver stopped") from None

    def _receive(self, end):
        while b"\n" not in self.rest:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.process.stdout], [], [], left)[0]:
                raise OSError("the driver took too long")
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data or len(self.rest) > 1 << 20:
                raise OSError("the driver stopped")
            self.rest += data
        line, self.rest = self.rest.split(b"\n", 1)
        try:
            message = json.loads(line)
        except ValueError:
            raise OSError("the driver sent nonsense") from None
        if not isinstance(message, dict):
            raise OSError("the driver sent nonsense")
        return message

    def _work(self):
        """Serve the driver until it is done with what it was asked."""
        end = time.monotonic() + MAX_TIME
        while True:
            m = self._receive(end)
            if "done" in m:
                return m["done"]
            if "failed" in m:
                raise OSError(str(m["failed"])[:400])
            try:
                if not self.link:
                    raise ValueError("the device can only be used in start, show and stop")
                reply = {"data": self.link.handle(m).hex()}
            except (OSError, ValueError, KeyError, TypeError, OverflowError) as e:
                reply = {"error": str(e)[:300]}
            self._send(reply)

    def call(self, what, **args):
        self.link.fresh()
        self._send({"call": what, **args})
        self._work()

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


def clean_zones(key, zones):
    """What the driver says about its lights -> [Zone]"""
    out, seen = [], set()
    if not isinstance(zones, list) or not 0 < len(zones) <= 24:
        raise ValueError("ZONES must be a list of 1 to 24 zones")
    for z in zones:
        if not isinstance(z, dict) or not re.fullmatch(r"[a-z0-9_]{1,24}", str(z.get("id"))) or z["id"] in seen:
            raise ValueError("every zone needs its own id of small letters, digits and _")
        n = z.get("leds")
        if type(n) is not int or not 0 < n <= MAX_LEDS:
            raise ValueError(f"zone {z['id']}: leds must be a number from 1 to {MAX_LEDS}")
        seen.add(z["id"])
        name = " ".join(str(z.get("name") or z["id"]).split())[:40]
        out.append(Zone(f"{key}.{z['id']}", name, np.arange(n) / n, layout="single" if n == 1 else "strip"))
    if sum(z.count for z in out) > MAX_LEDS:
        raise ValueError(f"more than {MAX_LEDS} lights")
    return out


class AiDevice(Device):
    def __init__(self, name, code, nodes, hid=None):
        super().__init__()
        self.name, self.key = name, key_of(name)
        self.box = self.link = None
        try:
            self.box = Sandbox(code)
            node = pick(nodes, self.box.about["INTERFACE"])
            self.zones = clean_zones(self.key, self.box.about["ZONES"])
            fps = self.box.about["FPS"]
            self.max_fps = max(1, min(20, fps)) if isinstance(fps, (int, float)) else 10
            again = self.box.about["REFRESH"]
            self.refresh = max(0.05, again) if isinstance(again, (int, float)) and again > 0 else None
            self.last = None
            self.link = self.box.link = Link(node, hid)
            self.info = {"path": node.path, "ai": True}
            self.colors = {z.id: np.zeros((z.count, 3), np.uint8) for z in self.zones}
            self.started = True
            self.box.call("start")
        except ValueError as e:
            self.close()
            raise OSError(str(e)) from None
        except BaseException:
            self.close()
            raise

    def poll(self):
        """Some devices go back to their own lighting when they hear nothing for a while."""
        if self.refresh and self.last and time.monotonic() - self.last >= self.refresh:
            self.write({})
        return False

    def write(self, frames):
        self.colors.update(frames)
        self.last = time.monotonic()
        self.box.call("show", colors={z.split(".")[-1]: c.tobytes().hex() for z, c in self.colors.items()})

    def close(self):
        box, link, self.box, self.link = self.box, self.link, None, None
        if box:
            if link and getattr(self, "started", False):
                try:
                    box.call("stop")
                except (OSError, ValueError):
                    pass
            box.close()
        if link:
            link.close()


# --- checking without the device --------------------------------------------------
class Recorder:
    """Stands in for the device while a new driver is checked."""

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(bytes(data))

    send_feature = write

    def get_feature(self, report_id, size):
        return bytes([report_id]) + bytes(size - 1)

    def read(self, size=1024, timeout=1.0):
        return b""

    def close(self):
        pass


def rehearse(name, code, nodes):
    """Run a driver without the real device. Raises OSError or ValueError -> {"zones", "messages"}"""
    hid = Recorder()
    dev = AiDevice(name, code, nodes, hid)
    try:
        seen = []
        for color in ((0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255)):
            hid.sent.clear()
            dev.write({z.id: np.full((z.count, 3), color, np.uint8) for z in dev.zones})
            seen.append(tuple(hid.sent))
        if not all(seen) or len(set(seen)) < 4:
            raise ValueError("show() must send different messages for black, red, green and blue")
        for z in dev.zones:
            hid.sent.clear()
            dev.write({z.id: np.full((z.count, 3), 255, np.uint8)})
            if tuple(hid.sent) == seen[-1]:
                raise ValueError(f"nothing changes when only zone {z.id} gets another color")
            dev.write({z.id: np.full((z.count, 3), (0, 0, 255), np.uint8)})
        start = time.monotonic()
        dev.write({z.id: np.full((z.count, 3), 90, np.uint8) for z in dev.zones})
        return {"zones": [[z.name, z.count] for z in dev.zones], "messages": dev.link.messages,
                "seconds": round(time.monotonic() - start, 3)}
    finally:
        box = dev.box
        try:
            box.call("stop")
        finally:
            dev.started = False
            dev.close()


# --- the ones that were kept --------------------------------------------------------
def folder():
    return os.path.join(config.DIR, "drivers")


def kept():
    """-> {key: {"name", "code", "by"}}"""
    out = {}
    try:
        files = sorted(os.listdir(folder()))
    except OSError:
        return out
    for f in files:
        d = config._read(os.path.join(folder(), f)) if f.endswith(".json") else None
        if isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("name", "code", "by")) and catalog.get(d["name"]):
            out[key_of(d["name"])] = d
    return out


def keep(name, code, by):
    config._write(os.path.join(folder(), key_of(name) + ".json"), {"name": name, "by": by[:60], "code": code})


def forget(key):
    try:
        os.unlink(os.path.join(folder(), key + ".json"))
    except FileNotFoundError:
        pass


class Kept:
    """Takes the place of a device class in a Worker."""

    def __init__(self, data):
        self.name, self.code, self.by = data["name"], data["code"], data["by"]
        self.key = key_of(self.name)

    def find(self, _config):
        nodes = nodes_of(catalog.get(self.name))
        if not nodes:
            raise Unavailable("missing", "Not connected.")
        return [AiDevice(self.name, self.code, nodes)]


# --- the try-out ------------------------------------------------------------------
class Trial(threading.Thread):
    STEPS = (("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255)), ("white", (255, 255, 255)))
    HOLD, RAINBOW = 3.0, 5.0

    def __init__(self, name, code, ready, nodes=None, hid=None):
        super().__init__(name="ai trial", daemon=True)
        self.device, self.code, self.ready, self.nodes, self.hid = name, code, ready, nodes, hid
        self.key = key_of(name)
        self.phase, self.text = "running", "Getting ready"
        self.cancel = threading.Event()

    def describe(self):
        return {"name": self.device, "phase": self.phase, "text": self.text}

    def run(self):
        dev = None
        try:
            nodes = self.nodes or nodes_of(catalog.get(self.device))
            if not nodes:
                raise OSError("The device is not connected.")
            rehearse(self.device, self.code, nodes)
            self.ready(self.cancel)
            dev = AiDevice(self.device, self.code, nodes, self.hid)
            for text, color in self.STEPS:
                self.text = text
                dev.write({z.id: np.full((z.count, 3), color, np.uint8) for z in dev.zones})
                end = time.monotonic() + self.HOLD
                while time.monotonic() < end and not self.cancel.wait(0.05):
                    dev.poll()
                if self.cancel.is_set():
                    break
            self.text = "rainbow"
            self._rainbow(dev)
            self.phase, self.text = "done", ""
        except PermissionError:
            self.phase, self.text = "setup", "ArcGlow may not use this device yet."
        except (OSError, ValueError) as e:
            self.phase, self.text = "error", str(e)
        finally:
            if dev:
                dev.close()

    def _rainbow(self, dev):
        from . import effects
        spec, end = effects.normalize({"type": "rainbow"}), time.monotonic() + self.RAINBOW
        while time.monotonic() < end and not self.cancel.is_set():
            start = time.monotonic()
            dev.write({z.id: effects.render(spec, z.pos, start, {}, 100) for z in dev.zones})
            self.cancel.wait(max(0.01, 1 / dev.max_fps - (time.monotonic() - start)))
