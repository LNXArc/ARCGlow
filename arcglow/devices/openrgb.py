# SPDX-License-Identifier: GPL-2.0-or-later
"""All hardware that ArcGlow has no driver of its own for, through OpenRGB.

ArcGlow starts its own copy of OpenRGB in the background, with its own settings folder and only
reachable from this PC. In those settings every detector is switched off except the ones for the
hardware that the user picked, so OpenRGB leaves everything else alone.
"""
import functools
import hashlib
import json
import logging
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import threading
import time

import numpy as np

from .. import catalog, config
from .base import Device, Unavailable, Zone, as_rgb

log = logging.getLogger("arcglow")
COUNT, DATA, VERSION, NAME, CHANGED, RESIZE, LEDS, MODE = 0, 1, 40, 50, 100, 1000, 1050, 1101
PROTOCOL = 4                             # understood by 0.9 and by everything newer
# mode flags
SPEED, DIRECTION, BRIGHTNESS, PER_LED, OWN_COLORS, RANDOM, SAVES = 1, 0b1110, 1 << 4, 1 << 5, 1 << 6, 1 << 7, 1 << 9
KIND = {0: "motherboard", 1: "memory", 2: "gpu"}
# Our effects for devices that only run their own: the first name that the device has.
CLOSEST = {"static": ["static"], "temperature": ["static"],
           "breathing": ["breathing", "breath", "static"], "twinkle": ["twinkle", "starlight", "breathing", "static"],
           "cycle": ["spectrum cycle", "color cycle", "colour cycle", "cycle", "rainbow", "static"],
           "rainbow": ["rainbow wave", "rainbow", "wave", "spectrum cycle", "color cycle", "static"],
           "wave": ["wave", "color wave", "rainbow wave", "rainbow", "static"],
           "comet": ["comet", "chase", "meteor", "wave", "static"]}
# Parts of the user's own OpenRGB settings that are about the program, not about hardware.
NOT_OURS = {"Detectors", "Client", "Server", "AutoStart", "UserInterface", "Plugins", "Theme", "LogManager",
            "ProfileManager", "Profiles"}


def program():
    return os.environ.get("ARCGLOW_OPENRGB") or shutil.which("openrgb")


@functools.lru_cache(4)
def _version(path, _changed):
    try:
        text = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    m = re.search(r"OpenRGB\s+\D{0,8}(\d+)\.(\d+)", text)
    return (int(m[1]), int(m[2])) if m else ()


def version():
    """(major, minor) of the installed OpenRGB, () if it doesn't say, None without OpenRGB"""
    path = program()
    try:
        return _version(path, os.stat(path).st_mtime) if path else None
    except OSError:
        return None


# --- messages ---------------------------------------------------------------------------------
class Parser:
    def __init__(self, data):
        self.data, self.at = data, 0

    def take(self, fmt):
        out = struct.unpack_from("<" + fmt, self.data, self.at)
        self.at += struct.calcsize("<" + fmt)
        return out if len(out) > 1 else out[0]

    def text(self):
        n = self.take("H")
        self.at += n
        return self.data[self.at - n:self.at].split(b"\0")[0].decode("utf-8", "replace")

    def colors(self):
        n = self.take("H")
        self.at += 4 * n
        return self.data[self.at - 4 * n:self.at]


class Mode:
    FIELDS = ("value", "flags", "speed_min", "speed_max", "brightness_min", "brightness_max", "colors_min",
              "colors_max", "speed", "brightness", "direction", "color_mode")

    def __init__(self, p):
        self.name = p.text()
        for key, value in zip(self.FIELDS, p.take("iIIIIIIIIIII")):
            setattr(self, key, value)
        self.colors = p.colors()

    def pack(self, index):
        name = self.name.encode() + b"\0"
        body = struct.pack("<iH", index, len(name)) + name \
            + struct.pack("<iIIIIIIIIIII", *(getattr(self, k) for k in self.FIELDS)) \
            + struct.pack("<H", len(self.colors) // 4) + self.colors
        return struct.pack("<I", len(body) + 4) + body


class Part:
    """What OpenRGB calls a zone."""

    def __init__(self, p, protocol):
        self.name = p.text()
        self.kind, self.min, self.max, self.count, size = p.take("iIIIH")
        end, self.matrix = p.at + size, None
        if size >= 8:
            h, w = p.take("II")
            if h * w * 4 + 8 <= size:
                self.matrix = np.frombuffer(p.data, "<u4", h * w, p.at).reshape(h, w)
        p.at = end
        if protocol >= 4:
            for _ in range(p.take("H")):
                p.text()
                p.take("iII")

    def positions(self):
        pos = np.arange(self.count) / max(1, self.count)
        if self.matrix is not None and self.matrix.shape[1] > 1:
            for (_, col), led in np.ndenumerate(self.matrix):
                if led < self.count:
                    pos[led] = col / self.matrix.shape[1]
        return pos


class Controller:
    def __init__(self, index, data, protocol):
        p = Parser(data)
        p.take("I")
        self.index, self.kind = index, p.take("i")
        self.name, self.vendor, self.description, self.version, self.serial, self.location = (
            p.text() for _ in range(6))
        count, self.active = p.take("Hi")
        self.modes = [Mode(p) for _ in range(count)]
        self.parts = [Part(p, protocol) for _ in range(p.take("H"))]
        for _ in range(p.take("H")):
            p.text()
            p.take("I")
        self.frame = np.zeros((p.take("H"), 4), np.uint8)
        self.direct = self._direct()

    def _direct(self):
        """The mode that shows any picture we send and doesn't store it, or None."""
        fit = {m.name.lower(): i for i, m in reversed(list(enumerate(self.modes)))
               if m.flags & PER_LED and not m.flags & SAVES}
        return next((fit[n] for n in ("direct", "custom", "static") if n in fit), None)


class Client:
    def __init__(self, port, timeout=5):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.changed = False
        self.send(VERSION, struct.pack("<I", PROTOCOL))
        self.protocol = min(PROTOCOL, struct.unpack("<I", self.wait(VERSION)[:4])[0])
        if self.protocol < 3:
            raise OSError("This version of OpenRGB is too old.")
        self.send(NAME, b"ArcGlow\0")

    def close(self):
        self.sock.close()

    def send(self, kind, data=b"", device=0):
        self.sock.sendall(b"ORGB" + struct.pack("<III", device, kind, len(data)) + data)

    def _exactly(self, n):
        out = bytearray()
        while len(out) < n:
            part = self.sock.recv(n - len(out))
            if not part:
                raise OSError("OpenRGB stopped.")
            out += part
        return bytes(out)

    def _packet(self):
        head = self._exactly(16)
        device, kind, size = struct.unpack("<III", head[4:])
        if head[:4] != b"ORGB" or size > 1 << 24:
            raise OSError("OpenRGB sent something unexpected.")
        self.changed |= kind == CHANGED
        return kind, device, self._exactly(size)

    def wait(self, want, device=None):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            kind, sender, data = self._packet()
            if kind == want and device in (None, sender):
                return data
        raise OSError("OpenRGB did not answer.")

    def listen(self):
        """Pick up news without waiting. -> True if the list of devices changed"""
        while select.select([self.sock], [], [], 0)[0]:
            self._packet()
        changed, self.changed = self.changed, False
        return changed

    def count(self):
        self.send(COUNT)
        return struct.unpack("<I", self.wait(COUNT)[:4])[0]

    def controllers(self):
        out = []
        for i in range(self.count()):
            self.send(DATA, struct.pack("<I", self.protocol), i)
            try:
                out.append(Controller(i, self.wait(DATA, i), self.protocol))
            except (struct.error, ValueError) as e:
                raise OSError(f"Could not read OpenRGB's list: {e}") from e
        return out


# --- OpenRGB itself ---------------------------------------------------------------------------
def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _names(settings):
    found = settings.get("Detectors")
    found = found.get("detectors") if isinstance(found, dict) else None
    return set(found) if isinstance(found, dict) else set()


class Server:
    """Our copy of OpenRGB."""
    delay = 2500                         # ms between listing all detectors and using them (from version 1.0 on)
    watch = 1.0                          # seconds after the start in which that list is checked

    def __init__(self):
        self.folder = os.path.join(config.DIR, "openrgb")
        self.path = os.path.join(self.folder, "OpenRGB.json")
        self.lock, self.closed = threading.Lock(), False
        self.process = self.plan = None
        self.port = self.started = 0

    def write(self, detectors, code):
        """Everything is off except `detectors`. Lights with an address keep the one from the user's own OpenRGB."""
        home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        own = _json(os.path.join(home, "OpenRGB", "OpenRGB.json"))
        names = catalog.known_detectors() | _names(own) | _names(_json(self.path)) | set(detectors)
        data = {k: v for k, v in own.items() if k not in NOT_OURS}
        data["Detectors"] = {"detectors": {n: n in detectors for n in sorted(names)},
                             "initial_detection_delay_ms": self.delay}
        if code:
            data["CorsairDominatorSettings"] = {"model": code}
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        with open(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        return names

    def connect(self, detectors, code):
        """Runs OpenRGB with exactly these detectors. -> Client"""
        plan = (program(), frozenset(detectors), code)
        if self.process and self.process.poll() is None and self.plan == plan:
            return Client(self.port)
        for _ in range(3):
            self.stop()
            names = self.write(detectors, code)
            client = self._start(plan)
            if not self._strangers(names):
                return client
            log.info("OpenRGB has new detectors, starting it again with those off")
            client.close()
        self.stop()
        raise OSError("OpenRGB does not keep to its settings, so it was stopped.")

    def _start(self, plan):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with self.lock:
            if self.closed:
                raise OSError("ArcGlow is stopping.")
            self.process = process = subprocess.Popen(
                [plan[0], "--server", "--server-host", "127.0.0.1", "--server-port", str(port),
                 "--config", self.folder, "--noautoconnect"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.port, self.plan = port, plan
        log.info("started OpenRGB for: %s", ", ".join(sorted(plan[1])))
        end = time.monotonic() + 30
        while True:                      # it opens the port just before it looks at the detectors
            self.started = time.monotonic()
            try:
                return Client(port)
            except ConnectionRefusedError:
                if process.poll() is not None:
                    raise OSError("OpenRGB stopped right after it was started.") from None
                if time.monotonic() > end:
                    raise OSError("OpenRGB did not start.") from None
                time.sleep(0.05)

    def _strangers(self, names):
        """True as soon as OpenRGB lists a detector that we had not switched off."""
        while time.monotonic() < self.started + self.watch:
            if _names(_json(self.path)) - names:
                return True
            time.sleep(0.05)
        return False

    def stop(self, for_good=False):
        with self.lock:
            self.closed |= for_good
            process, self.process, self.plan = self.process, None, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


class OpenRgb(Device):
    key = "openrgb"
    name = "OpenRGB hardware"
    max_fps = 15
    search = 12                          # seconds that OpenRGB gets to find something
    calm = 0.4                           # built-in effects are sent when they have been left alone this long

    def __init__(self, client, sizes=None):
        super().__init__()
        self.client, self.sizes = client, sizes or {}
        self.where, self.only, self.waiting = {}, {}, {}
        self._load()

    def close(self):
        self.client.close()

    def _load(self):
        found = self._read()
        wanted = [(c, i, self.sizes[p.id]) for c in found for i, p in enumerate(c.parts)
                  if p.id in self.sizes and p.min <= self.sizes[p.id] <= p.max and self.sizes[p.id] != p.count]
        for c, i, n in wanted:
            self.client.send(RESIZE, struct.pack("<ii", i, n), c.index)
        if wanted:
            time.sleep(0.5)
            self.client.listen()
            found = self._read()
        self.controllers, self.zones, self.where, self.only, self.waiting = found, [], {}, {}, {}
        for c in found:
            if c.direct is not None:
                mode = c.modes[c.direct]
                mode.color_mode = 1
                self.client.send(MODE, mode.pack(c.direct), c.index)
                at = 0
                for p in c.parts:
                    if p.count:
                        self.zones.append(Zone(p.id, p.name or c.name, p.positions(), device=c.name,
                                               layout="strip" if p.count > 1 else "single"))
                        self.where[p.id] = c, at, p.count
                    at += p.count
            elif c.modes:                # only has its own effects, and those are for the whole device
                n = max(1, min(64, len(c.frame)))
                zid = c.id + "/0"
                self.zones.append(Zone(zid, c.name, np.arange(n) / n, direct=False, device=c.name,
                                       builtin=[m.name for m in c.modes]))
                self.only[zid] = c
        self.info = {"controllers": [
            {"name": c.name, "kind": KIND.get(c.kind, ""),
             "parts": [{"id": p.id, "name": p.name, "count": p.count, "min": p.min, "max": p.max} for p in c.parts]}
            for c in found]}

    def _read(self):
        """The devices, with names that stay the same after a restart."""
        found, seen = self.client.controllers(), {}
        for c in found:
            digest = hashlib.sha1(f"{c.name}|{c.serial}".encode()).hexdigest()[:6]
            seen[digest] = seen.get(digest, -1) + 1
            c.id = f"openrgb.{digest}-{seen[digest]}"
            for i, p in enumerate(c.parts):
                p.id = f"{c.id}/{i}"
        return found

    def poll(self):
        changed = self.client.listen()
        if changed:
            time.sleep(0.5)              # they often come and go in pairs
            self.client.listen()
            self._load()
        for zid, (spec, since) in list(self.waiting.items()):
            if time.monotonic() - since >= self.calm:
                del self.waiting[zid]
                self._builtin(self.only[zid], spec)
        return changed

    def write(self, frames):
        touched = {}
        for zid, rgb in frames.items():
            if zid in self.where:
                c, at, n = self.where[zid]
                c.frame[at:at + n, :3] = rgb
                touched[c.index] = c
        for c in touched.values():
            self._leds(c)

    def _leds(self, c):
        raw = c.frame.tobytes()
        self.client.send(LEDS, struct.pack("<IH", 6 + len(raw), len(c.frame)) + raw, c.index)

    def closest(self, zone, effect):
        if effect == "off":
            return None                  # _builtin() knows what to do
        names = {n.lower(): n for n in reversed(zone.builtin)}
        return next((names[n] for n in CLOSEST.get(effect, ()) if n in names), zone.builtin[0])

    def set_builtin(self, zone_id, spec):
        """Many of these devices store every change in their flash memory, so don't follow a moving slider."""
        self.waiting[zone_id] = spec, time.monotonic()

    def _builtin(self, c, spec):
        name, colors = spec["builtin"], [as_rgb(v) for v in spec["colors"]]
        index = next((i for i, m in enumerate(c.modes) if m.name.lower() == name.lower()), None)
        if index is None:                # "Off", which not all devices have
            index = next((i for i, m in enumerate(c.modes) if m.name.lower() == "static"), 0)
            spec = {**spec, "brightness": 0}
        mode = c.modes[index]
        if mode.flags & SPEED:
            mode.speed = _between(mode.speed_min, mode.speed_max, spec["speed"])
        if mode.flags & BRIGHTNESS:
            mode.brightness = _between(mode.brightness_min, mode.brightness_max, spec["brightness"])
        if not mode.flags & BRIGHTNESS or not spec["brightness"]:
            colors = [tuple(round(v * spec["brightness"] / 100) for v in rgb) for rgb in colors]
        if mode.flags & DIRECTION:       # left/right, up/down, horizontal/vertical: two directions each
            first = 0 if mode.flags & 2 else 2 if mode.flags & 4 else 4
            mode.direction = first + bool(spec["reverse"])
        if mode.flags & OWN_COLORS:
            n = max(mode.colors_min, min(mode.colors_max, len(colors)))
            mode.color_mode, mode.colors = 2, b"".join(bytes((*colors[i % len(colors)], 0)) for i in range(n))
        elif mode.flags & PER_LED:
            mode.color_mode = 1
            for i in range(len(c.frame)):
                c.frame[i, :3] = colors[i * len(colors) // len(c.frame)]
        else:
            mode.color_mode = 3 if mode.flags & RANDOM else 0
        self.client.send(MODE, mode.pack(index), c.index)
        if mode.color_mode == 1:
            self._leds(c)


def _between(low, high, percent):
    """Slow can be the higher number, so low may be more than high."""
    return round(low + (high - low) * percent / 100)


class Finder:
    """Decides what OpenRGB is needed for, and takes the place of a device class in a Worker."""
    key, name = OpenRgb.key, OpenRgb.name
    # Detectors for hardware that ArcGlow's own drivers run as well. Never both at once.
    SHARED = {"unihub": {"Lian Li Uni Hub - AL V2"}, "gigabyte": {"Gigabyte RGB Fusion 2 USB"},
              "corsair": {"Corsair DRAM", "Corsair Dominator Platinum"},
              "keyboard": {"Logitech HID++ 2.0"},
              "mouse": {"Logitech HID++ 2.0", "Logitech HID++ 2.0 G502 X Plus (wired)"}}

    def __init__(self, engine):
        self.engine, self.server = engine, Server()
        self.given, self.fresh = set(), False       # given: own drivers that have to stay out of the way

    def holds(self, key):
        plan = self.server.plan
        return key in self.given or bool(plan and plan[1] & self.SHARED.get(key, set()))

    def owner(self, entry):
        """The driver of ours that runs this hardware already, if any."""
        need = set(entry.get("detectors", ()))
        busy = {k: names for k, names in self._busy().items() if need & names}
        return next(iter(busy)) if busy and not need - set().union(*busy.values()) else None

    def _busy(self):
        """Our own drivers that are running something, with the detectors that would find it too."""
        out = {k: names for k, names in self.SHARED.items() if k not in self.given
               and not self.engine.switched_off(k) and self.engine.workers[k].status != "missing"}
        return {**out, **self.engine.ai_detectors()}

    def plan(self, chosen):
        """-> (detectors, code for Corsair memory, own drivers to pause)"""
        this_board, have = catalog.board(), version()
        detectors, code, given = set(), None, set()
        taken = set().union(*self._busy().values())
        for e in filter(None, map(catalog.get, chosen)):
            if (e.get("native") or not catalog.fits_board(e, this_board) or self.owner(e)
                    or (have and catalog.SINCE[e["since"]] > have)):
                continue
            detectors |= set(e["detectors"]) - taken
            code = e.get("code") or code
            given |= {k for k, names in self.SHARED.items() if (set(e["detectors"]) - taken) & names}
        return detectors, code, given

    def _give(self, keys):
        changed, self.given = self.given ^ keys, keys
        for k in changed:
            self.engine.workers[k].wake.set()
        end = time.monotonic() + 5
        while any(self.engine.workers[k].dev for k in keys) and time.monotonic() < end:
            time.sleep(0.05)

    def find(self, cfg):
        try:
            return self._find(cfg["hardware"])
        finally:
            for k in self.SHARED:        # let the ones that were waiting for us look again
                if self.engine.workers[k].status == "off":
                    self.engine.workers[k].wake.set()

    def _find(self, hardware):
        if not hardware["added"]:
            self._give(set())
            self.server.stop()
            raise Unavailable("unused", "")
        while any(w.status == "starting" for k, w in self.engine.workers.items() if k in self.SHARED or k.startswith("ai.")):
            if self.engine.stopping.wait(0.1):        # first see what our own drivers have found
                raise Unavailable("starting", "")
        detectors, code, given = self.plan(hardware["added"])
        installed = version() is not None
        self._give(given if installed else set())
        if not detectors or not installed or self.fresh:
            self.fresh = False
            self.server.stop()
        if not detectors:
            raise Unavailable("unused", "")
        if not installed:
            raise Unavailable("setup", "OpenRGB is not installed yet.")
        me = self.engine.workers[self.key]
        me.status, me.message = "starting", "Looking for your hardware."
        client = self.server.connect(detectors, code)
        try:
            self._wait(client)
            return [OpenRgb(client, hardware["leds"])]
        except BaseException:
            client.close()
            raise

    def _wait(self, client):
        """Until the list has something in it and stays the same for a moment."""
        last, since = 0, time.monotonic()
        while not self.engine.stopping.is_set():
            n, now = client.count(), time.monotonic()
            if n != last:
                last, since = n, now
            if n and now - since >= 1.5:
                client.listen()
                return
            if not n and now > self.server.started + OpenRgb.search:
                raise Unavailable("missing", "OpenRGB did not find the hardware you picked. If you have only just "
                                             "installed OpenRGB, restart the PC once so that it may use the devices.")
            time.sleep(0.3)
        raise Unavailable("starting", "")
