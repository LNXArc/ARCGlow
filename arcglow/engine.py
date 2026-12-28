# SPDX-License-Identifier: GPL-2.0-or-later
"""Runs the devices: one thread each, plus sensors, cooling and the screen."""
import base64
import io
import logging
import threading
import time

import numpy as np

from . import aidriver, catalog, config, devices, effects
from .devices import galax, openrgb
from .devices.base import Unavailable
from .devices.hydroshift import MODE_BUILTIN, MODE_SETTING, MODE_STREAM
from .hid import enumerate_hid
from .sensors import Sensors
from .smbus import memory_buses

log = logging.getLogger("arcglow")
FAN_FLOOR, PUMP_FLOOR = 20, 30       # never go below these when we are in charge
SAFE_FANS, SAFE_PUMP = 60, 80        # speeds left behind when we let go


def why_missing(cls):
    """A reason the user can act on."""
    if cls.key == "corsair":
        if not memory_buses():
            return "setup", "ArcGlow can't reach the memory yet. Run setup with --memory, and restart if it tells you to."
        return "missing", "No supported Corsair RGB memory answered on the memory bus."
    if cls.key == "gpu":
        if galax.in_this_pc():
            return "setup", "ArcGlow can't reach the card's lighting. Run setup. It also needs NVIDIA's own driver."
        return "missing", "Only the GALAX / KFA2 GeForce RTX 4070 Ti is supported, and it was not found."
    ids = {"unihub": (0x0CF2, 0xA104), "gigabyte": (0x048D, 0x5711), "hydroshift": (0x0416, 0x7399)}
    if cls.key in ("keyboard", "mouse"):
        if not any(n.vid == 0x046D and n.pid in cls.products for n in enumerate_hid()):
            return "missing", "Not connected with its USB cable."
    elif not any((n.vid, n.pid) == ids[cls.key] for n in enumerate_hid()):
        return "missing", "Not connected."
    elif cls.key == "gigabyte" and not cls.knows_board():
        return "missing", "This is another Gigabyte board than the one ArcGlow controls itself. Pick yours in the catalog."
    return "error", "Found, but it did not answer."


class Worker(threading.Thread):
    """Finds one kind of device, keeps it lit, and reconnects when needed."""

    def __init__(self, engine, cls):
        super().__init__(name=cls.key, daemon=True)
        self.engine, self.cls = engine, cls
        self.dev, self.extra = None, []
        self.status, self.message = "starting", ""
        self.wake, self.reset = threading.Event(), False
        self.sent, self.colors = {}, {}
        self.revision = 0                # counts changes of the zones while connected
        self.retired = False             # its driver was removed or replaced

    def reconnect(self):
        self.reset = True
        self.wake.set()

    def _open(self):
        try:
            found = self.cls.find(self.engine.config)
        except Unavailable as e:
            self.status, self.message = e.args
            return
        except PermissionError:
            self.status, self.message = "setup", "No permission to use this device yet. Run setup."
            if self.cls.key.startswith("ai."):
                self.message = "No permission to use this device yet. Allow it with this command:"
            return
        except OSError as e:
            self.status, self.message = "error", str(e)
            return
        if not found:
            self.status, self.message = why_missing(self.cls)
            return
        self.dev, self.extra = found[0], found[1:]
        for d in self.extra:
            d.close()
        self.sent, self.colors = {}, {}
        self.status, self.message = "ok", ""
        log.info("%s ready: %s", self.cls.name, self.dev.info)

    def _close(self):
        dev, self.dev = self.dev, None
        if dev:
            try:
                dev.close()
            except OSError:
                pass

    def run(self):
        while not self.engine.stopping.is_set() and not self.retired:
            if self.reset:
                self.reset = False
                self._close()
            resting = self.engine.resting(self.cls.key)
            if resting:
                if self.dev and self.cls.key == "hydroshift":
                    self.engine.screen.let_go(self.dev)
                self._close()
                self.status, self.message = "off", resting
                self.wake.wait(10)
                self.wake.clear()
                continue
            if not self.dev:
                self._open()
                if not self.dev:
                    self.wake.wait(10)
                    self.wake.clear()
                    continue
            start = time.monotonic()
            try:
                self._tick(self.dev)
            except OSError as e:
                log.warning("%s: %s", self.cls.name, e)
                self.status, self.message = "error", e.strerror or str(e)
                self._close()
                self.wake.wait(3)
                continue
            self.wake.wait(max(0.005, 1 / self.dev.max_fps - (time.monotonic() - start)))
            self.wake.clear()
        self._close()

    def _tick(self, dev):
        if dev.poll():
            self.sent, self.colors = {}, {}
            self.revision += 1
        frames = {}
        now, deep = time.monotonic(), self.engine.config["deep"]
        for zone in dev.zones:
            spec, master = self.engine.effect_for(zone.id)
            hardware = spec["type"] == "builtin" and spec["builtin"] in zone.builtin
            if spec["type"] == "builtin" and not hardware:
                spec = {**spec, "type": "rainbow"}
            soft = {**spec, "type": "rainbow"} if hardware else spec
            rgb = effects.render(soft, zone.pos, now, self.engine.sensors, master)
            self.colors[zone.id] = rgb
            if not zone.direct and not hardware:
                name = dev.closest(zone, spec["type"])
                if name:
                    spec, hardware = {**spec, "builtin": name}, True
                elif spec["type"] == "off":
                    spec, hardware = {**spec, "builtin": "Off"}, True
            if hardware:
                if deep:
                    spec = {**spec, "colors": [effects.deepen_hex(c) for c in spec["colors"]]}
                trim = self.engine.config["trim"].get(zone.id)
                if trim:                     # the hardware draws the effect, so match the colors it is given
                    spec = {**spec, "colors": [effects.trim_hex(c, trim) for c in spec["colors"]]}
                key = {**spec, "type": "builtin", "brightness": round(spec["brightness"] * master / 100)}
                if self.sent.get(zone.id) != key:
                    dev.set_builtin(zone.id, key)
                    self.sent[zone.id] = key
            else:
                if deep:                     # self.colors keeps the screen version, for the window
                    rgb = effects.render(soft, zone.pos, now, self.engine.sensors, master, deep=True)
                rgb = dev.adjust(zone.id, rgb, self.engine.config["trim"], self.engine.blinking(zone.id))
                raw = rgb.tobytes()
                if self.sent.get(zone.id) != raw:
                    frames[zone.id] = rgb
                    self.sent[zone.id] = raw
        if frames:
            dev.write(frames)


STUCK = "The cooler's screen is stuck. Trying again shortly."


class Screen(threading.Thread):
    rest = 2                             # seconds the cooler gets after a reset

    def __init__(self, engine):
        super().__init__(name="screen", daemon=True)
        self.engine = engine
        self.changed = threading.Event()
        self.image, self.error, self.preview_until = None, "", 0
        self.source = self.encoder = self.dev = None
        self.source_key = self.settings = None
        self.refused, self.watch_from, self.retry_at, self.due = 0, 0, 0, 0

    def preview(self):
        self.preview_until = time.monotonic() + 5
        img = self.image
        if img is None:
            return None
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode()

    def let_go(self, dev):
        """The cooler was switched off in the settings: stop the pictures, then show its own screen."""
        end = time.monotonic() + 4
        while self.dev is dev and time.monotonic() < end and not self.engine.stopping.is_set():
            time.sleep(0.05)
        try:
            dev.lcd_control(MODE_BUILTIN, self.engine.config["lcd"]["brightness"])
        except OSError as e:
            log.warning("cooler screen: %s", e)

    def _drop_encoder(self):
        if self.encoder:
            self.encoder.close()
        self.encoder = None

    def _drop_source(self):
        if self.source:
            self.source.close()
        self.source = self.source_key = None
        self._drop_encoder()

    def _open_source(self, cfg):
        from . import lcd
        key = {k: v for k, v in cfg.items() if k not in ("brightness", "rotation")}
        if key == self.source_key:
            return
        self._drop_source()
        self.source_key, self.error = key, ""
        try:
            self.source = lcd.open_source(cfg)
        except Exception as e:           # a broken media file must not stop the screen
            log.warning("screen: %s", e)
            self.error = str(e)
            self.source = lcd.DashboardSource({**cfg, "mode": "dashboard"})

    def run(self):
        while not self.engine.stopping.is_set():
            try:
                delay = self._tick()
            except OSError as e:
                log.warning("screen: %s", e)
                self.engine.workers["hydroshift"].reconnect()
                self.dev = None
                delay = 3
            except Exception as e:
                log.exception("screen")
                self.error = str(e)
                self._drop_encoder()
                if self.source_key and self.source_key["mode"] == "media":
                    from . import lcd
                    if self.source:
                        self.source.close()
                    self.source = lcd.DashboardSource({**self.source_key, "mode": "dashboard"})
                delay = 1
            self.engine.stopping.wait(delay)
        self._drop_source()

    def _tick(self):
        from . import lcd
        start = time.monotonic()
        cfg = self.engine.config["lcd"]
        dev = self.engine.device("hydroshift")
        if dev is not self.dev:
            self.dev, self.settings, self.refused = dev, None, 0
            self._drop_encoder()
        streaming = self.engine.config["power"] and cfg["mode"] != "builtin"
        if not dev and start > self.preview_until:
            self._drop_source()
            return 0.3
        if not streaming:
            self._drop_source()
            self.image = None
            level = cfg["brightness"] if self.engine.config["power"] else 0
            if dev and self.settings != ("builtin", level):
                dev.lcd_control(MODE_BUILTIN, level)
                dev.lcd_control(MODE_SETTING, level)
                self.settings = ("builtin", level)
            return 0.3
        self._open_source(cfg)
        img = self.source.frame(self.engine.sensors)
        self.image = img
        fps = self.source.fps
        if dev:
            want = ("stream", cfg["brightness"], fps)
            if self.settings != want:
                if not self.settings or self.settings[0] != "stream":
                    if not self._ready(dev):
                        return 0.5
                    dev.lcd_control(MODE_STREAM, cfg["brightness"], fps)
                dev.lcd_control(MODE_SETTING, cfg["brightness"], fps)
                self.settings = want
            if not self.encoder:
                self.encoder = lcd.Encoder(fps)
            if cfg["rotation"]:
                img = img.rotate(-cfg["rotation"])
            for unit in self.encoder.encode(img):
                dev.lcd_frame(unit)
            self._watch(dev)
        # Pictures are due at fixed times, so one that took longer doesn't delay all that follow.
        now = time.monotonic()
        self.due = max(self.due + 1 / fps, now - 2 / fps)
        return min(1 / fps, max(0.001, self.due - now))

    def _ready(self, dev):
        """Pictures sent into a jammed screen can crash the cooler's controller, so check and reset first."""
        if time.monotonic() < self.retry_at:
            return False
        if dev.lcd_stuck() is not False:     # a badly jammed one doesn't even answer
            log.warning("cooler screen is stuck, resetting it")
            dev.lcd_reset()
            if self.engine.stopping.wait(self.rest):
                return False
            if dev.lcd_stuck():
                self.error = STUCK
                self.retry_at = time.monotonic() + 10
                return False
        if self.error == STUCK:
            self.error = ""
        dev.picture_refused()                # forget an old answer
        self.refused = 0
        return True

    def _watch(self, dev):
        """Start over when the cooler keeps refusing pictures. Only listens, see HydroShift._lcd_ask."""
        if not dev.picture_refused():
            return
        self.refused += 1
        if self.refused >= 3 and time.monotonic() >= self.watch_from:
            self.watch_from = time.monotonic() + 30
            self.settings = None
            self._drop_encoder()


def curve(points, temp):
    xs, ys = zip(*points)
    return float(np.interp(temp, xs, ys))


class Cooling:
    """Only touches channels that the user switched away from 'leave'."""

    def __init__(self, engine):
        self.engine = engine
        self.current = {}                # channel: percent last sent
        self.rpm = {}

    def channels(self):
        out = {}
        hub, aio = (self.engine.device(k) for k in ("unihub", "hydroshift"))
        if hub:
            for port, n in enumerate(hub.fans):
                if n:
                    out[f"unihub.{port}"] = (f"Fans on port {port + 1}", hub,
                                             lambda p, d=hub, i=port: d.set_speed(i, p))
        if aio:
            out["hydroshift.fans"] = ("Radiator fans", aio, aio.set_fans)
            out["hydroshift.pump"] = ("Pump", aio, aio.set_pump)
        return out

    @staticmethod
    def limits(channel):
        return (PUMP_FLOOR, SAFE_PUMP) if channel.endswith("pump") else (FAN_FLOOR, SAFE_FANS)

    def target(self, channel, cfg, sensors):
        floor, _ = self.limits(channel)
        if cfg["mode"] == "fixed":
            return max(floor, cfg["percent"])
        temp = sensors.get(cfg["sensor"])
        if temp is None:
            return 100                   # no reading: assume the worst
        return max(floor, curve(cfg["points"], temp))

    def tick(self):
        cfg, channels = self.engine.config["cooling"], self.channels()
        for ch, (_, dev, apply) in channels.items():
            c = cfg.get(ch) or config.CHANNEL
            key = (ch, id(dev))
            if c["mode"] == "leave":
                if self.current.pop(key, None) is not None:
                    apply(self.limits(ch)[1])
                continue
            want, now = self.target(ch, c, self.engine.sensors), self.current.get(key)
            if now is not None and want < now:
                want = max(want, now - 4)          # speed up at once, slow down gently
            want = round(want)
            if want != now:
                apply(want)
                self.current[key] = want
        live = {(c, id(v[1])) for c, v in channels.items()}
        self.current = {k: v for k, v in self.current.items() if k in live}
        hub = self.engine.device("unihub")
        rpm = {f"unihub.{i}": r for i, r in enumerate(hub.read_rpm())} if hub else {}
        rpm["hydroshift.fans"] = self.engine.sensors.get("fan_rpm")
        rpm["hydroshift.pump"] = self.engine.sensors.get("pump_rpm")
        self.rpm = rpm

    def release(self, keys=("unihub", "hydroshift")):
        for ch, (_, dev, apply) in self.channels().items():
            if (ch, id(dev)) in self.current and ch.split(".")[0] in keys:
                try:
                    apply(self.limits(ch)[1])
                except OSError as e:
                    log.warning("could not reset %s: %s", ch, e)

    def describe(self):
        return {ch: {"name": v[0], "rpm": self.rpm.get(ch), "percent": self.current.get((ch, id(v[1])))}
                for ch, v in self.channels().items()}


class Engine:
    def __init__(self, cfg=None, save=True):
        self.config = cfg or config.load()
        self.saving = save
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.sensors, self.flash, self.flash_fan = {}, {}, {}
        self.reader = Sensors()
        self.workers = {cls.key: Worker(self, cls) for cls in devices.ALL}
        self.finder = openrgb.Finder(self)
        self.workers[self.finder.key] = Worker(self, self.finder)
        for data in aidriver.kept().values():
            cls = aidriver.Kept(data)
            self.workers[cls.key] = Worker(self, cls)
        self.trial, self.trial_seen = None, 0
        self.screen = Screen(self)
        self.cooling = Cooling(self)
        self._save_at = None

    def start(self):
        self._read_sensors()
        for w in self.workers.values():
            w.start()
        self.screen.start()
        threading.Thread(target=self._housekeeping, name="housekeeping", daemon=True).start()

    def stop(self):
        with self.lock:
            self.cooling.release()
        self.stopping.set()
        if self.trial:
            self.trial.cancel.set()
            self.trial.join(8)
        self.screen.join(8)
        dev = self.workers["hydroshift"].dev
        if dev:
            try:
                dev.lcd_control(MODE_BUILTIN, self.config["lcd"]["brightness"])
            except OSError:
                pass
        for w in self.workers.values():
            w.wake.set()
            w.join(3)
        self.finder.server.stop(for_good=True)
        self._flush()

    def switched_off(self, key):
        return key in self.config["hardware"]["off"]

    def resting(self, key):
        """Why one of our own drivers must leave its hardware alone, or "" """
        if self.switched_off(key):
            return "Switched off in Settings."
        if self.trial and self.trial.key == key:
            return "Its new driver is being tried out."
        return "Controlled through OpenRGB." if self.finder.holds(key) else ""

    def device(self, key):
        """The connected device, unless it is on its way out."""
        return None if self.switched_off(key) else self.workers[key].dev

    def _read_sensors(self):
        s = self.reader.read()
        aio = self.device("hydroshift")
        if aio:
            s.update({k: v for k, v in aio.sensors().items() if v is not None})
        self.sensors = s

    def _housekeeping(self):
        def slept():
            return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
        offset = slept()
        while not self.stopping.wait(1):
            if slept() - offset > 2:                 # the PC was suspended
                log.info("resumed from sleep, reconnecting")
                self.rescan()
            offset = slept()
            try:
                self._read_sensors()
                with self.lock:
                    if not self.stopping.is_set():
                        self.cooling.tick()
            except OSError as e:
                log.warning("cooling: %s", e)
            except Exception:
                log.exception("housekeeping")
            if self._save_at and time.monotonic() >= self._save_at:
                self._flush()
            if self.trial and time.monotonic() - self.trial_seen > 60:          # the window is gone
                self.ai_end()

    def _flush(self):
        if self._save_at and self.saving:
            try:
                config.save(self.config)
            except OSError as e:
                log.error("could not save settings: %s", e)
        self._save_at = None

    def effect_for(self, zone_id):
        """-> (effect, master brightness)"""
        cfg = self.config
        if self.flash.get(zone_id, 0) > time.monotonic():
            on = int(time.monotonic() * 2) % 2 == 0
            return effects.normalize({"type": "static", "colors": ["#ffffff" if on else "#000000"]}), 100
        if not cfg["power"]:
            return effects.normalize({"type": "off"}), 0
        zone = cfg["zones"].get(zone_id)
        spec = zone["effect"] if zone and not zone["sync"] else cfg["effect"]
        return spec, cfg["brightness"]

    # --- called through the control socket ------------------------------------
    def apply(self, new):
        old = self.config
        gone = set(new["hardware"]["off"]) - set(old["hardware"]["off"])
        if gone:
            with self.lock:              # leave fans at a safe speed, not at whatever they were doing
                self.cooling.release(gone)
                self.config = new
        self.config = new
        for key in ("unihub", "gigabyte"):
            if old[key] != new[key]:
                self.workers[key].reconnect()
        if old["hardware"] != new["hardware"]:
            back = set(old["hardware"]["off"]) - set(new["hardware"]["off"])
            self.finder.given -= back
            for key in (gone | back) & set(self.workers):
                self.workers[key].wake.set()
            self.workers["openrgb"].reconnect()
        self._save_at = time.monotonic() + 1

    def patch(self, patch):
        self.apply(config.clean(config.merge(self.config, patch)))

    def rescan(self):
        self.finder.fresh = True
        for w in self.workers.values():
            w.reconnect()

    def identify(self, zone_id, fan=None):
        if fan is None:
            self.flash[zone_id] = time.monotonic() + 4
        else:
            self.flash_fan[zone_id] = int(fan), time.monotonic() + 4

    def blinking(self, zone_id):
        """-> (fan, on) while one fan of the zone is being identified"""
        fan, until = self.flash_fan.get(zone_id, (0, 0))
        now = time.monotonic()
        return (fan, int(now * 2) % 2 == 0) if now < until else None

    def live(self):
        colors, shown = {}, self.shown()
        for w in shown.values():
            if w.dev:
                colors.update({z: c.tobytes().hex() for z, c in list(w.colors.items())})
        return {"sensors": self.sensors, "colors": colors, "cooling": self.cooling.describe(),
                "lcd_error": self.screen.error,
                "revision": self.workers["openrgb"].revision,
                "status": {k: [w.status, w.message] for k, w in shown.items()}}

    def shown(self):
        """The workers, without OpenRGB while nobody needs it and without a mouse or keyboard that isn't there."""
        return {k: w for k, w in self.workers.items() if w.status != "unused"
                and not ((k in ("keyboard", "mouse") or k.startswith("ai.")) and w.status in ("missing", "starting"))
                and (k != "openrgb" or self.config["hardware"]["added"])}

    def hardware(self):
        """For the Settings page: what is in this PC and how each pick from the catalog is doing."""
        ids, board, have = catalog.connected_ids(), catalog.board(), openrgb.version()
        native = {}
        for k, w in self.workers.items():
            if k.startswith("ai."):
                if w.status != "missing":
                    native[k] = w.cls.name
            elif k != "openrgb" and w.dev:
                native[k] = catalog.native_entry(k, w.dev.info, board)
        kept = {k: {"name": w.cls.name, "by": w.cls.by} for k, w in self.workers.items() if k.startswith("ai.")}
        return {"board": board[1], "openrgb": have, "native": native, "found": catalog.find(ids, board),
                "ai": {"can": self.ai_candidates(ids, board), "kept": kept,
                       "usb": sorted(i for i in ids if i.count(":") == 1)},
                "added": {n: self._describe(n, ids, board, have) for n in self.config["hardware"]["added"]}}

    # --- drivers written by an AI -----------------------------------------------
    def ai_detectors(self):
        """What OpenRGB must leave alone because of them"""
        names = {k: w.cls.name for k, w in self.workers.items()
                 if k.startswith("ai.") and w.status != "missing" and not self.switched_off(k)}
        if self.trial:
            names[self.trial.key] = self.trial.device
        return {k: set(catalog.get(n)["detectors"]) for k, n in names.items()}

    def ai_candidates(self, ids=None, board=None):
        """{name: {"id", "access"}} of what is plugged in and could get a driver of its own."""
        ids, nodes, board = ids or catalog.connected_ids(), enumerate_hid(), board or catalog.board()
        taken = {i for e in catalog.entries() if e.get("native") and catalog.fits_board(e, board) for i in e.get("ids", ())}
        for k, w in self.workers.items():
            if k.startswith("ai."):
                taken |= set(catalog.get(w.cls.name).get("ids", ()))
        out = {}
        for e in map(catalog.get, catalog.find(ids, board)):
            mine = aidriver.nodes_of(e, nodes) if e.get("src") and not taken & set(e.get("ids", ())) else []
            if mine:
                out[e["name"]] = {"id": f"{mine[0].vid:04x}:{mine[0].pid:04x}", "access": aidriver.may_use(mine)}
        return out

    def ai_try(self, name, code):
        redo = aidriver.key_of(name) in self.workers
        if not redo and name not in self.ai_candidates():
            raise ValueError("Direct control can only be added for a USB device that is plugged in now.")
        self.ai_end(resume=False)
        entry = catalog.get(name)

        def ready(cancel):
            """Wait until nobody else is using the device."""
            self.workers["openrgb"].reconnect()
            own, need, end = self.workers.get(aidriver.key_of(name)), set(entry["detectors"]), time.monotonic() + 40
            while True:
                plan = self.finder.server.plan
                if not (own and own.dev) and not (plan and plan[1] & need):
                    return
                if cancel.wait(0.1) or time.monotonic() > end:
                    raise OSError("Something else is still using the device.")
                if own:
                    own.wake.set()
        self.trial_seen = time.monotonic()
        self.trial = aidriver.Trial(name, code, ready)
        self.trial.start()

    def ai_trial(self):
        trial, self.trial_seen = self.trial, time.monotonic()
        return trial.describe() if trial else {"name": "", "phase": "none", "text": ""}

    def ai_end(self, resume=True):
        """Stop trying. The device goes back to whoever had it."""
        trial = self.trial
        if not trial:
            return
        trial.cancel.set()
        if trial.is_alive():
            trial.join(8)
        self.trial = None
        if resume:
            self._wake_others(trial.key)

    def _wake_others(self, key):
        if key in self.workers:
            self.workers[key].wake.set()
        self.workers["openrgb"].reconnect()

    def _retire(self, key):
        old = self.workers.get(key)
        self.workers = {k: w for k, w in self.workers.items() if k != key}
        if old:
            old.retired = True
            old.wake.set()
            if old.is_alive():
                old.join(8)

    def ai_keep(self, by):
        """Keep exactly the driver that was just tried."""
        trial = self.trial
        if not trial or trial.phase != "done":
            raise ValueError("Try the driver on the device first.")
        aidriver.keep(trial.device, trial.code, by)
        self._retire(trial.key)
        cls = aidriver.Kept({"name": trial.device, "code": trial.code, "by": by[:60]})
        worker = Worker(self, cls)
        self.workers = {**self.workers, cls.key: worker}
        self.trial = None
        off = [k for k in self.config["hardware"]["off"] if k != cls.key]
        self.patch({"hardware": {"off": off}})
        if not self.stopping.is_set():
            worker.start()
        self.workers["openrgb"].reconnect()

    def ai_remove(self, key):
        if not key.startswith("ai.") or key not in self.workers:
            raise ValueError("There is no such driver.")
        aidriver.forget(key)
        self._retire(key)
        self.patch({"hardware": {"off": [k for k in self.config["hardware"]["off"] if k != key]}})
        self.workers["openrgb"].reconnect()

    def ai_code(self, key):
        if not key.startswith("ai.") or key not in self.workers:
            raise ValueError("There is no such driver.")
        return self.workers[key].cls.code

    def _describe(self, name, ids, board, have):
        """-> (status, message) of a pick from the catalog"""
        e, bridge = catalog.get(name), self.workers["openrgb"]
        if not e:
            return "error", "Not in this version's catalog."
        if not catalog.fits_board(e, board):
            return "missing", f"This PC has a different motherboard: {board[1] or 'unknown'}."
        if e.get("native"):
            w = self.workers[e["native"]]
            if w.dev and catalog.native_entry(e["native"], w.dev.info, board) != name:
                return "missing", "Not connected."
            return w.status, w.message
        owner = self.finder.owner(e)
        if owner:
            return "ok", "ArcGlow already controls this directly. To use OpenRGB for it, switch the direct control off."
        need = {"0.9": "", "next": " in a version after 1.1"}.get(e["since"], f" {e['since']} or newer")
        if have is None:
            return "setup", f"Needs OpenRGB{need}, which is not installed."
        if have and catalog.SINCE[e["since"]] > have:
            return "setup", f"Needs OpenRGB{need}. This PC has {have[0]}.{have[1]}."
        connected = catalog.is_connected(e, ids, board)
        if connected is False:
            return "missing", "Not connected."
        if bridge.status != "ok":
            return bridge.status if bridge.status != "unused" else "starting", bridge.message
        if e.get("setup"):
            return "ok", "Needs its address or port entered once in OpenRGB itself."
        if connected is None:                # nothing here says what it is, so go by what OpenRGB came up with
            found = bridge.dev.info["controllers"] if bridge.dev else []
            same = [c["name"] for c in found if c["kind"] == e["kind"] or e["kind"] not in openrgb.KIND.values()]
            return ("ok", "OpenRGB found: " + ", ".join(dict.fromkeys(same))) if same else \
                ("missing", "OpenRGB did not find this.")
        return "ok", ""

    def state(self):
        out = self.live()
        out["hardware"] = self.hardware()
        out["config"] = self.config
        out["profiles"] = config.profiles()
        out["devices"] = [{"key": k, "name": w.cls.name, "status": w.status, "message": w.message,
                           "info": w.dev.info if w.dev else {},
                           "zones": [z.describe() for z in w.dev.zones] if w.dev else []}
                          for k, w in self.shown().items()]
        return out


