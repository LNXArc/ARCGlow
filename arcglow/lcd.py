# SPDX-License-Identifier: GPL-2.0-or-later
"""Picture sources for the 480x480 cooler screen, and the H.264 encoder.

Firmware 1.2 and 1.3 flicker on still JPEGs, so everything is sent as one
continuous H.264 stream, which is also what the vendor software does.
"""
import functools
import math
import os
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence  # noqa: E402

from .devices.base import as_rgb  # noqa: E402
from .sensors import Sensors  # noqa: E402

Gst.init(None)
SIZE = 480
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
FONTS = ["/usr/share/fonts/truetype/ubuntu/UbuntuSans[wdth,wght].ttf",
         "/usr/share/fonts/truetype/ubuntu/Ubuntu[wdth,wght].ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
RANGE = {"cpu_temp": (30, 95), "gpu_temp": (30, 90), "coolant": (20, 60),
         "cpu_clock": (0, 5500), "gpu_clock": (0, 3000), "gpu_power": (0, 300),
         "pump_rpm": (0, 3300), "fan_rpm": (0, 2500)}
SHORT = {"cpu_load": "CPU LOAD", "gpu_load": "GPU LOAD", "ram_load": "MEMORY"}


@functools.lru_cache(maxsize=64)
def font(size, weight=600):
    for path in FONTS:
        if os.path.exists(path):
            f = ImageFont.truetype(path, size)
            try:
                axes = f.get_variation_axes()
                f.set_variation_by_axes([100 if a["maximum"] <= 200 else weight for a in axes])
            except (OSError, AttributeError, KeyError):
                pass
            return f
    try:
        return ImageFont.load_default(size)
    except TypeError:                            # Pillow before 10.1
        return ImageFont.load_default()


def value_text(key, sensors):
    v = sensors.get(key)
    unit = Sensors.LABELS.get(key, ("", ""))[1]
    if v is None:
        return "--", unit
    return (f"{v:.1f}" if key == "coolant" else f"{v:.0f}"), unit


def shown(cfg, sensors):
    """The chosen readings. Some coolers never report a coolant temperature: show another one instead."""
    keys = [k for k in cfg["metrics"] if k in Sensors.LABELS]
    if "coolant" in keys and sensors.get("coolant") is None:
        spare = [k for k in ("cpu_temp", "cpu_load", "gpu_temp", "gpu_load") if k not in keys]
        keys[keys.index("coolant")] = next((k for k in spare if sensors.get(k) is not None), "coolant")
    return keys


def fraction(key, sensors):
    v = sensors.get(key)
    lo, hi = RANGE.get(key, (0, 100))
    return 0.0 if v is None else min(1.0, max(0.0, (v - lo) / (hi - lo)))


def label(key):
    return SHORT.get(key, Sensors.LABELS.get(key, (key, ""))[0].upper())


def arc(img, box, width, frac, color, track=(26, 43, 52), start=135, sweep=270):
    """Anti-aliased gauge arc with round ends, drawn at 3x and scaled down."""
    k = 3
    x0, y0, x1, y1 = box
    w = x1 - x0
    layer = Image.new("RGBA", (w * k, w * k))
    d = ImageDraw.Draw(layer)

    def stroke(a0, a1, fill):
        d.arc((0, 0, w * k - 1, w * k - 1), a0, a1, fill=fill, width=width * k)
        r, c = (w - width) * k / 2, w * k / 2
        for a in (a0, a1):
            x, y = c + r * math.cos(math.radians(a)), c + r * math.sin(math.radians(a))
            h = width * k / 2
            d.ellipse((x - h, y - h, x + h, y + h), fill=fill)

    stroke(start, start + sweep, track + (255,))
    if frac > 0.004:
        stroke(start, start + sweep * frac, tuple(color) + (255,))
    layer = layer.resize((w, w), Image.LANCZOS)
    img.paste(layer, (x0, y0), layer)


def draw_dashboard(cfg, sensors):
    accent, second = as_rgb(cfg["accent"]), as_rgb(cfg["accent2"])
    bg = as_rgb(cfg["background"])
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    keys = shown(cfg, sensors) or ["cpu_temp"]
    dim, white = (159, 180, 191), (230, 243, 248)
    layout = cfg["layout"]
    if layout == "list":
        keys = keys[:4]
        row = 400 / len(keys)
        for i, k in enumerate(keys):
            y, c = 40 + i * row, accent if i % 2 == 0 else second
            text, unit = value_text(k, sensors)
            mid = y + row / 2 - 10
            d.text((50, mid), label(k), font=font(28, 500), fill=dim, anchor="lm")
            d.text((430, mid), f"{text} {unit}", font=font(46, 700), fill=white, anchor="rm")
            by = mid + 36
            d.rounded_rectangle((50, by, 430, by + 10), 5, fill=(26, 43, 52))
            w = 380 * fraction(k, sensors)
            if w >= 10:
                d.rounded_rectangle((50, by, 50 + w, by + 10), 5, fill=c)
    elif layout == "single":
        k = keys[0]
        text, unit = value_text(k, sensors)
        arc(img, (40, 40, 440, 440), 26, fraction(k, sensors), accent)
        d = ImageDraw.Draw(img)
        d.text((240, 225), text, font=font(130, 700), fill=white, anchor="mm")
        d.text((240, 318), unit, font=font(38, 500), fill=accent, anchor="mm")
        d.text((240, 400), label(k), font=font(32, 500), fill=dim, anchor="mm")
    else:                                # "rings": two outer arcs and a big centre value
        keys = (keys + ["cpu_temp", "gpu_temp"])[:3]
        arc(img, (24, 24, 456, 456), 20, fraction(keys[1], sensors), accent, start=100, sweep=160)
        _right_arc(img, fraction(keys[2], sensors), second)
        d = ImageDraw.Draw(img)
        text, unit = value_text(keys[0], sensors)
        d.text((240, 130), label(keys[0]), font=font(28, 500), fill=dim, anchor="mm")
        d.text((240, 205), text, font=font(96, 700), fill=white, anchor="mm")
        d.text((240, 268), unit, font=font(28, 500), fill=dim, anchor="mm")
        for k, x, c in ((keys[1], 160, accent), (keys[2], 320, second)):
            text, unit = value_text(k, sensors)
            sep = "" if unit in ("%", "°C") else " "
            d.text((x, 328), text + sep + unit.replace("°C", "°"), font=font(42, 700),
                   fill=c, anchor="mm")
            d.text((x, 368), label(k), font=font(22, 500), fill=dim, anchor="mm")
    return img


def _right_arc(img, frac, color):
    """Mirror image of the left arc."""
    left = Image.new("RGB", (SIZE, SIZE), img.getpixel((240, 240)))
    arc(left, (24, 24, 456, 456), 20, frac, color, start=100, sweep=160)
    img.paste(ImageOps.mirror(left).crop((240, 0, SIZE, SIZE)), (240, 0))


def draw_clock(cfg, now=None):
    now = now or time.localtime()
    img = Image.new("RGB", (SIZE, SIZE), as_rgb(cfg["background"]))
    accent = as_rgb(cfg["accent"])
    arc(img, (30, 30, 450, 450), 10, now.tm_sec / 60, accent, start=-90, sweep=360)
    d = ImageDraw.Draw(img)
    fmt = "%H:%M" if cfg["clock24"] else "%I:%M"
    d.text((240, 220), time.strftime(fmt, now).lstrip("0") if not cfg["clock24"]
           else time.strftime(fmt, now), font=font(124, 700), fill=(230, 243, 248), anchor="mm")
    d.text((240, 315), time.strftime("%A", now), font=font(34, 600), fill=accent, anchor="mm")
    d.text((240, 358), time.strftime("%-d %B", now), font=font(28, 500),
           fill=(159, 180, 191), anchor="mm")
    return img


def overlay(img, cfg, sensors):
    """Up to three readings in a strip at the bottom of an image or video."""
    keys = shown(cfg, sensors)[:3]
    if not keys:
        return img
    img = img.copy()
    band = Image.new("RGBA", (SIZE, 110), (0, 0, 0, 150))
    img.paste(band, (0, SIZE - 110), band)
    d = ImageDraw.Draw(img)
    for i, k in enumerate(keys):
        x = SIZE * (i + 0.5) / len(keys)
        text, unit = value_text(k, sensors)
        d.text((x, SIZE - 72), f"{text}{unit}", font=font(38, 700), fill=(255, 255, 255), anchor="mm")
        d.text((x, SIZE - 32), label(k), font=font(20, 500), fill=(200, 205, 212), anchor="mm")
    return img


def fit(img, mode):
    img = img.convert("RGB")
    if mode == "contain":
        return ImageOps.pad(img, (SIZE, SIZE), Image.LANCZOS)
    return ImageOps.fit(img, (SIZE, SIZE), Image.LANCZOS)


class DashboardSource:
    fps = 10

    def __init__(self, cfg):
        self.cfg, self.key, self.img = cfg, None, None

    def frame(self, sensors):
        if self.cfg["mode"] == "clock":
            key = time.localtime()[:6]
            make = lambda: draw_clock(self.cfg)                       # noqa: E731
        else:
            key = tuple(value_text(k, sensors)[0] for k in Sensors.LABELS)
            make = lambda: draw_dashboard(self.cfg, sensors)          # noqa: E731
        if key != self.key:
            self.key, self.img = key, make()
        return self.img

    def close(self):
        pass


class ImageSource:
    """Still pictures and animated GIF/WebP files."""

    def __init__(self, cfg):
        self.cfg = cfg
        with Image.open(cfg["path"]) as im:
            if getattr(im, "n_frames", 1) > 600:
                raise ValueError("this animation has more than 600 frames; use a video file")
            self.frames = [(fit(f, cfg["fit"]), max(20, f.info.get("duration", 100)) / 1000)
                           for f in ImageSequence.Iterator(im)]
        self.length = sum(d for _, d in self.frames)
        self.fps = 20 if len(self.frames) > 1 else 10

    def frame(self, sensors):
        img = self.frames[0][0]
        if len(self.frames) > 1:
            at = time.monotonic() % self.length
            for img, duration in self.frames:
                at -= duration
                if at < 0:
                    break
        return overlay(img, self.cfg, sensors) if self.cfg["overlay"] else img

    def close(self):
        pass


class VideoSource:
    """Any file GStreamer can play, looped and without sound."""
    fps = 24

    def __init__(self, cfg, own=False):
        """own: one of ArcGlow's loops, already in the right size; no need to wake the graphics card."""
        self.cfg = cfg
        crop = "aspectratiocrop aspect-ratio=1/1 ! " if cfg["fit"] != "contain" else ""
        own = own and Gst.ElementFactory.find("avdec_h264")
        self.pipe = Gst.parse_launch(
            ("filesrc name=src ! qtdemux ! h264parse ! avdec_h264 max-threads=1 ! videoconvert ! " if own else
             "uridecodebin name=src ! videoconvert ! " + crop + "videoscale add-borders=true ! videorate ! ") +
            f"video/x-raw,format=RGB,width={SIZE},height={SIZE},"
            f"pixel-aspect-ratio=1/1,framerate={self.fps}/1 ! "
            "appsink name=out sync=false max-buffers=3")
        src = self.pipe.get_by_name("src")
        if own:
            src.set_property("location", cfg["path"])
        else:
            src.set_property("uri", Gst.filename_to_uri(cfg["path"]))
        self.out = self.pipe.get_by_name("out")
        self.pipe.set_state(Gst.State.PLAYING)
        self.last = None

    def _pull(self, timeout):
        sample = self.out.emit("try-pull-sample", int(timeout * Gst.SECOND))
        if not sample:
            return None
        buf = sample.get_buffer()
        return Image.frombytes("RGB", (SIZE, SIZE), buf.extract_dup(0, buf.get_size()))

    def frame(self, sensors):
        img = self._pull(5 if self.last is None else 0.5)
        if img is None:
            if self.out.get_property("eos"):
                self.pipe.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH, 0)
                img = self._pull(2)
            if img is None and self.last is None:
                raise ValueError("this file could not be played")
        self.last = img or self.last
        return overlay(self.last, self.cfg, sensors) if self.cfg["overlay"] else self.last

    def close(self):
        self.pipe.set_state(Gst.State.NULL)


def open_source(cfg):
    if cfg["mode"] == "theme":
        from .screens import ThemeSource
        return ThemeSource(cfg)
    if cfg["mode"] == "media":
        path = cfg["path"]
        if not path or not os.path.isfile(path):
            raise ValueError("choose a picture or video first")
        if path.lower().endswith(IMAGE_EXT + (".gif",)):
            return ImageSource(cfg)
        return VideoSource(cfg)
    return DashboardSource(cfg)


class Encoder:
    """RGB frames in, H.264 access units out.

    The cooler's decoder only takes baseline profile, and stalls when key
    frames come too often.
    """

    def __init__(self, fps):
        self.fps, self.n = fps, 0
        self.pipe = Gst.parse_launch(
            f"appsrc name=in format=time caps=video/x-raw,format=RGB,width={SIZE},"
            f"height={SIZE},framerate={fps}/1 ! videoconvert ! video/x-raw,format=I420 ! "
            "x264enc speed-preset=ultrafast pass=qual quantizer=23 key-int-max=250 bframes=0 "
            "threads=1 rc-lookahead=0 sync-lookahead=0 byte-stream=true aud=false "
            "option-string=\"slices=1:scenecut=0\" ! "
            "video/x-h264,profile=baseline,stream-format=byte-stream,alignment=au ! "
            "appsink name=out sync=false")
        self.src, self.out = self.pipe.get_by_name("in"), self.pipe.get_by_name("out")
        self.pipe.set_state(Gst.State.PLAYING)

    def encode(self, img):
        buf = Gst.Buffer.new_wrapped(img.tobytes())
        buf.pts = self.n * Gst.SECOND // self.fps
        buf.duration = Gst.SECOND // self.fps
        self.n += 1
        self.src.emit("push-buffer", buf)
        units, wait = [], Gst.SECOND
        while True:
            sample = self.out.emit("try-pull-sample", wait)
            if not sample:
                break
            b = sample.get_buffer()
            units.append(b.extract_dup(0, b.get_size()))
            wait = 0
        if not units:
            raise RuntimeError("the H.264 encoder produced no picture")
        return units

    def close(self):
        self.pipe.set_state(Gst.State.NULL)
