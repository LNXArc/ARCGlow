# SPDX-License-Identifier: GPL-2.0-or-later
"""The ArcGlow window. It only talks to the service, never to hardware."""
import base64
import functools
import math
import os
import re
import shutil
import subprocess
import sys
import time

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

from . import APP_ID, catalog, theme  # noqa: E402
from .config import CHANNEL, SCREENS, TRIM_MIN, clean_channel, merge  # noqa: E402
from .daemon import Client  # noqa: E402
from .effects import EFFECTS, normalize  # noqa: E402
from .palette import ColorButton  # noqa: E402
from .sensors import Sensors  # noqa: E402
from .theme import CYAN, EMBER, MUTED, rgb  # noqa: E402
from .tray import Tray, XApp  # noqa: E402

FIXED_COLORS = ("rainbow", "cycle", "Rainbow", "Rainbow Morph")      # on the cooler
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUS = {"ok": ("Connected", "mg-ok"), "setup": ("Needs setup", "mg-warn"), "missing": ("Not found", "mg-warn"),
          "error": ("Problem", "mg-bad"), "starting": ("Starting", "mg-warn"), "off": ("Switched off", "mg-dim")}
GET_OPENRGB = "sudo apt install openrgb"


@functools.lru_cache(maxsize=1)
def apt_openrgb():
    """The version of OpenRGB that this system's own packages offer, like (0, 9), or None."""
    try:
        text = subprocess.run(["apt-cache", "policy", "openrgb"], capture_output=True, text=True, timeout=10,
                              env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"Candidate: (?:\d+:)?(\d+)\.(\d+)", text)
    return (int(m[1]), int(m[2])) if m else None


def label(text="", *classes, wrap=False, selectable=False):
    w = Gtk.Label(label=text, xalign=0, wrap=wrap, selectable=selectable)
    if wrap:
        w.set_max_width_chars(60)
    if "mg-title" in classes:
        w.set_ellipsize(Pango.EllipsizeMode.END)        # or GTK may reserve room for a second line
    for c in classes:
        w.get_style_context().add_class(c)
    return w


def box(*children, vertical=True, spacing=10, card=False):
    b = (theme.Card if card else Gtk.Box)(
        orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=spacing)
    for c in children:
        b.pack_start(c, False, True, 0)
    return b


def titlebar(text):
    b = box(label(text.upper(), "mg-title"))
    b.get_style_context().add_class("mg-titlebar")
    b.set_margin_start(8)
    b.set_margin_end(8)
    return b


def scroller(child):
    s = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
    child.set_border_width(12)
    s.add(child)
    return s


def scale(value, lo, hi, changed):
    s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 1)
    s.set_value(value)
    s.set_value_pos(Gtk.PositionType.RIGHT)
    s.set_hexpand(True)
    s.connect("value-changed", lambda w: changed(int(w.get_value())))
    return s


def combo(options, active, changed):
    """options: [(id, text)]"""
    c = Gtk.ComboBoxText()
    for key, text in options:
        c.append(str(key), text)
    c.set_active_id(str(active))
    c.connect("changed", lambda w: changed(w.get_active_id()))
    return c


def switch(active, changed):
    s = Gtk.Switch(active=active, valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
    s.connect("notify::active", lambda w, _: changed(w.get_active()))
    return s


def form(rows):
    g = Gtk.Grid(column_spacing=18, row_spacing=12)
    for i, (text, widget) in enumerate(rows):
        if not text:                                  # needs the full width
            g.attach(widget, 0, i, 2, 1)
            continue
        g.attach(label(text.upper(), "mg-key"), 0, i, 1, 1)
        g.attach(widget, 1, i, 1, 1)
    return g


def status_label(status):
    text, style = STATUS.get(status, STATUS["starting"])
    return label("● " + text, style)


def group_of(zone_id):
    """Zones with the same group are parts of one device."""
    if zone_id.startswith("ai."):
        return zone_id.rsplit(".", 1)[0]
    return zone_id.split("/")[0] if zone_id.startswith("openrgb") else zone_id.split(".")[0]


def clear(container):
    for c in container.get_children():
        c.destroy()


class ZoneView(Gtk.DrawingArea):
    """Draws a zone with the colors it is showing right now."""

    def __init__(self, zone, height=46):
        super().__init__()
        self.zone, self.colors, self.h = zone, b"", height
        fans = max(1, zone["count"] // 20) if zone["layout"] == "fans" else 0
        self.keys = []                   # keyboards: (x, y, width) fitted to the picture
        if len(zone.get("grid") or ()) > 1:
            xs, ys = zip(*zone["grid"])
            wide, high = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            self.unit = min(220 / wide, height / high, 14)
            for i, (x, y) in enumerate(zone["grid"]):        # wide keys reach to the next one
                right = min((a for a, b in zone["grid"] if b == y and a > x), default=x + 1)
                self.keys.append(((x - min(xs)) * self.unit, (y - min(ys)) * self.unit, min(right - x, 2.25) * self.unit))
        self.set_size_request(max(height, fans * (height + 6)) if fans else 220 if self.keys else 150, height)
        self.connect("draw", self.on_draw)

    def show_colors(self, hexstr):
        data = bytes.fromhex(hexstr or "")
        if data != self.colors:
            self.colors = data
            self.queue_draw()

    def on_draw(self, _w, cr):
        n = len(self.colors) // 3
        if not n:
            return

        def set_color(i):
            r, g, b = self.colors[i * 3:i * 3 + 3]
            cr.set_source_rgb(*(0.10 + 0.90 * v / 255 for v in (r, g, b)))

        if len(self.keys) == n:
            for i, (x, y, w) in enumerate(self.keys):
                set_color(i)
                cr.rectangle(x, y, w - 1, self.unit - 1)
                cr.fill()
        elif self.zone["layout"] == "fans":
            size = self.h
            rings = [(0, 8, 0.24, 0.13), (8, 12, 0.43, 0.10)] if self.zone["direct"] else [(0, 24, 0.40, 0.14)]
            per = 20 if self.zone["direct"] else 24
            for fan in range(n // per):
                cx, cy = fan * (size + 6) + size / 2, size / 2
                for first, count, radius, width in rings:
                    cr.set_line_width(size * width)
                    for i in range(count):
                        set_color(fan * per + first + i)
                        a = 2 * math.pi * i / count - math.pi / 2
                        cr.arc(cx, cy, size * radius, a, a + 2 * math.pi / count * 0.86)
                        cr.stroke()
        else:
            w = 150 / n
            for i in range(n):
                set_color(i)
                cr.rectangle(i * w, self.h * 0.3, max(1, w - (1.5 if n < 60 else 0)), self.h * 0.4)
                cr.fill()


class EffectEditor(Gtk.Box):
    def __init__(self, changed):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.changed = changed

    def load(self, spec, builtin):
        self.spec, self.builtin = normalize(spec), builtin
        self.build()

    def set(self, **values):
        self.spec.update(values)
        self.changed(dict(self.spec))

    def build(self):
        clear(self)
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=5,
                           min_children_per_line=3, column_spacing=6, row_spacing=6, homogeneous=True)
        group = None
        for key, (text, _, _) in EFFECTS.items():
            if key == "builtin" and not self.builtin:
                continue
            b = Gtk.RadioButton.new_with_label_from_widget(group, text)
            b.set_mode(False)
            b.get_style_context().add_class("mg-effect")
            group = group or b
            b.set_active(key == self.spec["type"])
            b.connect("toggled", self.on_type, key)
            flow.add(b)
        self.pack_start(flow, False, False, 0)

        _, colors, speed = EFFECTS[self.spec["type"]]
        rows = []
        if self.spec["type"] == "builtin":
            name = self.spec["builtin"] if self.spec["builtin"] in self.builtin else self.builtin[0]
            rows.append(("Pattern", combo([(b, b) for b in self.builtin], name,
                                          lambda v: self.set(builtin=v))))
        if colors:
            rows.append(("Colors" if colors > 1 else "Color", self.color_row(colors)))
        if self.spec["type"] == "temperature":
            rows.append(("Follows", combo([("cpu_temp", "CPU temperature"), ("gpu_temp", "GPU temperature"),
                                           ("coolant", "Coolant temperature")], self.spec["sensor"],
                                          lambda v: self.set(sensor=v))))
        if speed:
            rows.append(("Speed", scale(self.spec["speed"], 0, 100, lambda v: self.set(speed=v))))
        if self.spec["type"] != "off":
            rows.append(("Brightness", scale(self.spec["brightness"], 0, 100, lambda v: self.set(brightness=v))))
        if self.spec["type"] in ("rainbow", "wave", "comet", "builtin"):
            rows.append(("Reverse", switch(self.spec["reverse"], lambda v: self.set(reverse=v))))
        self.pack_start(form(rows), False, False, 0)
        self.show_all()

    def color_row(self, most):
        row = box(vertical=False, spacing=6)
        colors = self.spec["colors"][:most]

        def change(i, value):
            colors[i] = value
            self.set(colors=list(colors))

        def resize(new):
            self.set(colors=new)
            self.build()
        for i, c in enumerate(colors):
            row.pack_start(ColorButton(c, lambda v, i=i: change(i, v)), False, False, 0)
        if len(colors) < most:
            b = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
            b.set_tooltip_text("Add a color")
            b.connect("clicked", lambda *_: resize(colors + ["#ffffff"]))
            row.pack_start(b, False, False, 0)
        if len(colors) > 1:
            b = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
            b.set_tooltip_text("Remove the last color")
            b.connect("clicked", lambda *_: resize(colors[:-1]))
            row.pack_start(b, False, False, 0)
        return row

    def on_type(self, button, key):
        if button.get_active() and key != self.spec["type"]:
            if key == "builtin" and self.spec["builtin"] not in self.builtin:
                self.spec["builtin"] = self.builtin[0]
            if key == "temperature":
                self.spec["colors"] = ["#0080ff", "#ffb000", "#ff1000"]
            self.set(type=key)
            GLib.idle_add(self.build)


class ColorMatch(theme.Card):
    """Red, green and blue sliders for each fan or part, to even out LEDs that differ a little."""

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.app = app
        self.title = label("", "mg-title")
        self.note = label("", "mg-dim", wrap=True)
        self.grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        for w in (self.title, self.note, self.grid):
            self.pack_start(w, False, True, 0)

    def load(self, title, note, rows, usable=True):
        """rows: [(key in the settings, name, what to send with "identify")]"""
        self.title.set_text(title.upper())
        self.note.set_text(note)
        self.grid.set_sensitive(usable)
        clear(self.grid)
        for i, r in enumerate(rows):
            self.row(i, *r)
        self.grid.show_all()

    def row(self, i, key, name, target):
        value = list(self.app.state["config"].get("trim", {}).get(key, [100] * 3))
        sliders = []

        def change(n, v):
            if value[n] != v:
                value[n] = v
                self.app.patch({"trim": {key: list(value)}})
        self.grid.attach(label(name.upper(), "mg-key"), 0, i, 1, 1)
        blink = Gtk.Button(label="Blink", valign=Gtk.Align.CENTER)
        blink.connect("clicked", lambda *_: self.app.call("identify", **target))
        self.grid.attach(blink, 1, i, 1, 1)
        for n, color in enumerate(("red", "green", "blue")):
            s = scale(value[n], TRIM_MIN, 100, lambda v, n=n: change(n, v))
            s.get_style_context().add_class("mg-" + color)
            s.set_tooltip_text(f"{name}: {color}, percent")
            s.get_accessible().set_name(f"{name} {color}")
            sliders.append(s)
            self.grid.attach(s, 2 + n, i, 1, 1)
        reset = Gtk.Button.new_from_icon_name("edit-undo-symbolic", Gtk.IconSize.BUTTON)
        reset.set_valign(Gtk.Align.CENTER)
        reset.set_tooltip_text(f"{name}: back to 100%")
        reset.connect("clicked", lambda *_: [s.set_value(100) for s in sliders])
        self.grid.attach(reset, 5, i, 1, 1)


class LightingPage(Gtk.Box):
    def __init__(self, app):
        super().__init__(spacing=4)
        self.set_border_width(12)
        self.app, self.selected, self.views = app, None, {}
        self.list = Gtk.ListBox()
        self.list.get_style_context().add_class("mg-zones")
        self.list.connect("row-selected", self.on_row)
        side = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        side.set_size_request(320, -1)
        side.add(self.list)
        panel = box(label("ZONES", "mg-title"), card=True)
        panel.pack_start(side, True, True, 0)
        self.pack_start(panel, False, False, 0)
        self.title = label("", "mg-title")
        self.title.set_hexpand(True)
        self.identify = Gtk.Button(label="Blink to identify", valign=Gtk.Align.CENTER)
        self.identify.connect("clicked", lambda *_: app.call("identify", zone=self.selected))
        self.follow = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.follow.connect("notify::active", self.on_follow)
        self.follow_row = box(self.follow, label("Follow the shared effect"), vertical=False)
        self.editor = EffectEditor(self.on_effect)
        self.deep = Gtk.Switch(valign=Gtk.Align.START)
        self.deep.connect("notify::active", self.on_deep)
        text = box(label("Deep colors", "mg-head"),
                   label("Makes the lights match the colors on your screen. When off, they are brighter but paler.",
                         "mg-dim", wrap=True), spacing=2)
        self.deep_row = box(self.deep, text, vertical=False, spacing=14)
        self.note = label("", "mg-dim", wrap=True)
        right = box(box(self.title, self.identify, vertical=False), self.follow_row, self.note,
                    self.editor, self.deep_row, spacing=16, card=True)
        s = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.match = ColorMatch(app)
        column = box(right, self.match, spacing=4)
        column.set_valign(Gtk.Align.START)
        s.add(column)
        self.pack_start(s, True, True, 0)

    def load(self):
        keep = self.selected
        self.busy = True
        clear(self.list)
        self.views, self.zones = {}, {}
        first = Gtk.ListBoxRow()
        first.zone = None
        first.add(box(label("Everything in sync", "mg-head"),
                      label("One effect shared by all devices", "mg-dim"), spacing=2))
        self.list.add(first)
        pick = first
        for dev in self.app.state["devices"]:
            for z in dev["zones"]:
                self.zones[z["id"]] = z
                row = Gtk.ListBoxRow()
                row.zone = z["id"]
                view = self.views[z["id"]] = ZoneView(z)
                owner = z.get("device") if z.get("device") != z["name"] else ""
                row.add(box(label(z["name"], "mg-head"), label(owner or dev["name"], "mg-dim"), view, spacing=3))
                self.list.add(row)
                if z["id"] == keep:
                    pick = row
        self.list.show_all()
        self.busy = False
        self.list.select_row(pick)

    def zone_config(self):
        z = self.app.state["config"]["zones"].get(self.selected)
        return z or {"sync": True, "effect": self.app.state["config"]["effect"]}

    def on_row(self, _l, row):
        if self.busy or not row:
            return
        self.selected = row.zone
        self.refresh()

    def refresh(self):
        self.busy = True
        zone = self.zones.get(self.selected)
        z = self.zone_config()
        self.title.set_text((zone["name"] if zone else "Everything in sync").upper())
        for w in (self.identify, self.follow_row):
            w.set_visible(bool(zone))
        self.deep_row.set_visible(not zone)
        self.deep.set_active(self.app.state["config"].get("deep", True))
        self.follow.set_active(z["sync"])
        self.note.set_visible(bool(zone and not zone["direct"]))
        self.note.set_text(("This device only runs its own effects" if (self.selected or "").startswith("openrgb") else
                            "These fans only run effects built into the cooler") +
                           ", so shared effects use the closest match and are not in step with the rest.")
        if zone:
            self.editor.load(z["effect"], zone["builtin"])
        else:
            self.editor.load(self.app.state["config"]["effect"], [])
        self.editor.set_visible(not zone or not z["sync"])      # after load(), which shows everything
        self.show_match()
        self.busy = False

    def show_match(self):
        """The color sliders: one row per fan on a hub port, otherwise one per part of the same device."""
        zone = self.zones.get(self.selected)
        self.match.set_visible(bool(zone))
        if not zone:
            return
        z, dev = self.zone_config(), group_of(zone["id"])
        spec = self.app.state["config"]["effect"] if z["sync"] else z["effect"]
        if dev == "unihub":
            usable = spec["type"] != "builtin"
            self.match.load(
                "Match fan colors",
                "If a fan looks slightly off, lower its red, green or blue until it matches the others. "
                "Blink shows which fan is which." if usable else
                "The hub draws hardware effects itself, so these sliders don't change them. "
                "Pick another effect to use them.",
                [(f"{zone['id']}/{i}", f"Fan {i + 1}", {"zone": zone["id"], "fan": i})
                 for i in range(zone["count"] // 20)], usable)
            return
        rows = [(k, v["name"], {"zone": k}) for k, v in self.zones.items() if group_of(k) == dev]
        note, usable = "If the color looks slightly off, lower red, green or blue until it matches the rest.", True
        if dev == "hydroshift":
            usable = (spec["builtin"] if spec["type"] == "builtin" else spec["type"]) not in FIXED_COLORS
            note = ("All radiator fans change together. Some of the cooler's own patterns may ignore the sliders."
                    if usable else "The cooler's rainbow patterns have fixed colors. Pick another effect to use these.")
        if not zone["direct"] and dev != "hydroshift":
            note = "If the color looks slightly off, lower red, green or blue. Some of the device's own effects ignore this."
        self.match.load({"gigabyte": "Match motherboard colors", "corsair": "Match memory colors",
                         "gpu": "Match graphics card color", "keyboard": "Match keyboard colors", "mouse": "Match mouse color",
                         "hydroshift": "Match cooler fan colors"}.get(dev, "Match colors"), note, rows, usable)

    def on_follow(self, sw, _p):
        if self.busy:
            return
        z = self.zone_config()
        self.app.patch({"zones": {self.selected: {"sync": sw.get_active(), "effect": z["effect"]}}})
        self.refresh()

    def on_deep(self, sw, _p):
        if not self.busy:
            self.app.patch({"deep": sw.get_active()})

    def on_effect(self, spec):
        if self.selected:
            was = self.zone_config()["effect"]
            self.app.patch({"zones": {self.selected: {"sync": False, "effect": spec}}})
            if (was["type"], was["builtin"]) != (spec["type"], spec["builtin"]):
                self.show_match()
        else:
            self.app.patch({"effect": spec})

    def live(self, data):
        for zid, view in self.views.items():
            view.show_colors(data["colors"].get(zid))


class ScreenPage(Gtk.Box):
    def __init__(self, app):
        super().__init__(spacing=4)
        self.set_border_width(12)
        self.app = app
        self.image = Gtk.Image()
        self.image.set_size_request(320, 320)
        self.error = label("", "mg-warn", wrap=True)
        self.error.set_max_width_chars(36)
        self.error.set_no_show_all(True)
        preview = box(label("PREVIEW", "mg-title"), self.image, self.error, card=True)
        preview.set_valign(Gtk.Align.START)
        self.pack_start(preview, False, False, 0)
        self.body = box(spacing=16)
        settings = box(label("COOLER SCREEN", "mg-title"), self.body, spacing=16, card=True)
        s = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        settings.set_valign(Gtk.Align.START)
        s.add(settings)
        self.pack_start(s, True, True, 0)

    def set(self, rebuild=False, **values):
        self.app.patch({"lcd": values})
        if rebuild:
            GLib.idle_add(self.load)

    def load(self):
        clear(self.body)
        c = self.app.state["config"]["lcd"]
        mode = c["mode"]
        rows = [("", box(label("CHOOSE A DESIGNED SCREEN", "mg-key"), self.designs(c["theme"] if mode == "theme" else None),
                         spacing=8)),
                ("Or show", combo([("theme", "Designed screens"), ("dashboard", "System readings"), ("clock", "Clock"),
                                ("media", "Picture, GIF or video"), ("builtin", "Cooler's own screen")],
                               mode, lambda v: self.set(True, mode=v)))]
        metrics = [(k, f"{v[0]} ({v[1]})") for k, v in Sensors.LABELS.items()]
        if self.app.state["sensors"].get("coolant") is None:
            metrics = [(k, t + " - not reported, shows another reading" if k == "coolant" else t) for k, t in metrics]

        def metric_rows(names, optional=False, spare=()):
            picks = list(c["metrics"])
            picks += [k for k in spare if k not in picks][:max(0, len(names) - len(picks))]

            def change(i, v):
                picks[i] = "" if v == "none" else v
                self.set(metrics=[p for p in picks if p])
            picks += [""] * (len(names) - len(picks))
            for i, name in enumerate(names):
                options = ([("none", "Nothing")] if optional else []) + metrics
                rows.append((name, combo(options, picks[i] or "none", lambda v, i=i: change(i, v))))

        if mode == "theme":
            metric_rows(["Main", "Second", "Third", "Fourth"][:SCREENS[c["theme"]][1]] if c["theme"] != "aurora"
                        else ["Left", "Middle", "Right"], spare=("cpu_temp", "gpu_temp", "cpu_load", "gpu_load"))
            if c["theme"] == "aurora":
                rows.append(("24-hour clock", switch(c["clock24"], lambda v: self.set(clock24=v))))
        if mode == "dashboard":
            rows.append(("Layout", combo([("rings", "Rings"), ("single", "One big gauge"), ("list", "Bars")],
                                         c["layout"], lambda v: self.set(True, layout=v))))
            if c["layout"] == "rings":
                metric_rows(["Center", "Left", "Right"])
            elif c["layout"] == "single":
                metric_rows(["Reading"])
            else:
                metric_rows(["First", "Second", "Third", "Fourth"], optional=True)
        if mode == "clock":
            rows.append(("24-hour clock", switch(c["clock24"], lambda v: self.set(clock24=v))))
        if mode in ("dashboard", "clock"):
            colors = box(vertical=False, spacing=6)
            for key, tip in (("accent", "Main color"), ("accent2", "Second color"), ("background", "Background")):
                b = ColorButton(c[key], lambda v, key=key: self.set(**{key: v}))
                b.set_tooltip_text(tip)
                colors.pack_start(b, False, False, 0)
            rows.append(("Colors", colors))
        if mode == "media":
            pick = Gtk.FileChooserButton(title="Choose a picture, GIF or video")
            flt = Gtk.FileFilter()
            flt.set_name("Pictures and videos")
            flt.add_mime_type("image/*")
            flt.add_mime_type("video/*")
            pick.add_filter(flt)
            if c["path"]:
                pick.set_filename(c["path"])
            pick.connect("file-set", lambda w: self.set(path=w.get_filename() or ""))
            rows.append(("File", pick))
            rows.append(("Fit", combo([("cover", "Fill the screen"), ("contain", "Show all of it")], c["fit"],
                                      lambda v: self.set(fit=v))))
            rows.append(("Show readings", switch(c["overlay"], lambda v: self.set(True, overlay=v))))
            if c["overlay"]:
                metric_rows(["Left", "Middle", "Right"], optional=True)
        rows.append(("Brightness", scale(c["brightness"], 0, 100, lambda v: self.set(brightness=v))))
        if mode != "builtin":
            rows.append(("Rotate", combo([(0, "Not turned"), (270, "Quarter turn counter-clockwise"), (180, "Upside down"),
                                          (90, "Quarter turn clockwise")], c["rotation"],
                                         lambda v: self.set(rotation=int(v)))))
        self.body.pack_start(form(rows), False, False, 0)
        self.body.show_all()

    def designs(self, active):
        """A small picture of every designed screen; a click switches the cooler to it."""
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=5, min_children_per_line=3,
                           column_spacing=6, row_spacing=6, homogeneous=True)
        group = Gtk.RadioButton()                     # never shown: pressed in while no design is in use
        for key, (name, _) in SCREENS.items():
            b = Gtk.RadioButton.new_from_widget(group)
            b.set_mode(False)
            b.get_style_context().add_class("mg-effect")
            picture = Gtk.Image()
            try:
                picture.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_size(
                    os.path.join(ROOT, "data", "screens", key + ".jpg"), 92, 92))
            except GLib.Error:
                pass                                  # the name alone will do
            b.add(box(picture, label(name), spacing=6))
            b.get_child().get_children()[1].set_xalign(0.5)
            b.set_active(key == active)
            b.connect("toggled", lambda w, key=key: w.get_active() and self.set(True, mode="theme", theme=key))
            flow.add(b)
        return flow

    def live(self, data):
        self.error.set_text(data["lcd_error"])
        self.error.set_visible(bool(data["lcd_error"]))
        r = self.app.call("preview")
        if r and r["jpeg"]:
            loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
            loader.write(base64.b64decode(r["jpeg"]))
            loader.close()
            self.image.set_from_pixbuf(loader.get_pixbuf().scale_simple(320, 320, GdkPixbuf.InterpType.BILINEAR))
        else:
            self.image.clear()


class CurveView(Gtk.DrawingArea):
    """Drag points to edit. Horizontal: 20-100 °C, vertical: 0-100 %."""

    def __init__(self, points, changed):
        super().__init__()
        self.points, self.changed, self.drag, self.temp = [list(p) for p in points], changed, None, None
        self.set_size_request(380, 170)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.BUTTON1_MOTION_MASK)
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_press)
        self.connect("motion-notify-event", self.on_move)
        self.connect("button-release-event", self.on_release)

    def area(self):
        a = self.get_allocation()
        return 34, 8, a.width - 54, a.height - 32

    def xy(self, temp, pct):
        x, y, w, h = self.area()
        return x + (min(100, max(20, temp)) - 20) / 80 * w, y + h - pct / 100 * h

    def on_draw(self, _w, cr):
        x, y, w, h = self.area()
        cr.set_font_size(10)
        for v in range(0, 101, 25):
            _, py = self.xy(20, v)
            cr.set_source_rgba(1, 1, 1, 0.09)
            cr.rectangle(x, py, w, 1)
            cr.fill()
            cr.set_source_rgb(*rgb(MUTED))
            cr.move_to(2, py + 4)
            cr.show_text(f"{v}%")
        for t in range(20, 101, 20):
            px, _ = self.xy(t, 0)
            cr.move_to(px - 10, y + h + 16)
            cr.show_text(f"{t}°")
        if self.temp is not None:
            px, _ = self.xy(self.temp, 0)
            cr.set_source_rgb(*rgb(EMBER))
            cr.rectangle(px, y, 1.5, h)
            cr.fill()
        cr.set_source_rgb(*rgb(CYAN))
        cr.set_line_width(2.5)
        pts = [self.xy(*p) for p in self.points]
        cr.move_to(x, pts[0][1])
        for p in pts:
            cr.line_to(*p)
        cr.line_to(x + w, pts[-1][1])
        cr.stroke()
        for px, py in pts:
            cr.arc(px, py, 6, 0, 2 * math.pi)
            cr.fill()

    def on_press(self, _w, e):
        near = [(math.hypot(e.x - px, e.y - py), i) for i, (px, py) in
                enumerate(self.xy(*p) for p in self.points)]
        dist, i = min(near)
        self.drag = i if dist < 22 else None

    def on_move(self, _w, e):
        if self.drag is None:
            return
        x, y, w, h = self.area()
        i = self.drag
        lo = self.points[i - 1][0] + 1 if i else 20
        hi = self.points[i + 1][0] - 1 if i + 1 < len(self.points) else 100
        self.points[i] = [int(max(lo, min(hi, 20 + (e.x - x) / w * 80))),
                          int(max(0, min(100, 100 - (e.y - y) / h * 100)))]
        self.queue_draw()

    def on_release(self, *_):
        if self.drag is not None:
            self.drag = None
            self.changed([list(p) for p in self.points])


class CoolingPage(Gtk.Box):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.body = box(spacing=8)
        self.pack_start(scroller(self.body), True, True, 0)
        self.rpm, self.curves = {}, {}

    def load(self):
        clear(self.body)
        self.rpm, self.curves = {}, {}
        self.channels = set(self.app.state["cooling"])
        self.body.pack_start(titlebar("Cooling"), False, False, 0)
        self.body.pack_start(label(
            "ArcGlow leaves fan and pump speeds alone until you change them here. When it stops, or "
            "you go back to “Leave alone”, fans are left at 60% and the pump at 80%.",
            "mg-dim", wrap=True), False, False, 0)
        self.body.get_children()[-1].set_margin_start(24)
        if not self.channels:
            self.body.pack_start(label("No fans found yet.", "mg-dim"), False, False, 0)
        for ch, info in self.app.state["cooling"].items():
            self.body.pack_start(self.card(ch, info), False, False, 0)
        self.body.show_all()

    def set(self, ch, rebuild=False, **values):
        current = clean_channel(self.app.state["config"]["cooling"].get(ch))
        self.app.patch({"cooling": {ch: {**current, **values}}})
        if rebuild:
            GLib.idle_add(self.load)

    def card(self, ch, info):
        c = clean_channel(self.app.state["config"]["cooling"].get(ch) or CHANNEL)
        self.rpm[ch] = label("--", "mg-big")
        name = label(info["name"].upper(), "mg-title")
        name.set_hexpand(True)
        rows = [("Speed", combo([("leave", "Leave alone"), ("fixed", "Fixed speed"), ("curve", "Follow temperature")],
                                c["mode"], lambda v: self.set(ch, True, mode=v)))]
        if c["mode"] == "fixed":
            floor = 30 if ch.endswith("pump") else 20
            rows.append(("Percent", scale(max(floor, c["percent"]), floor, 100, lambda v: self.set(ch, percent=v))))
        if c["mode"] == "curve":
            rows.append(("Sensor", combo([("cpu_temp", "CPU"), ("gpu_temp", "GPU"), ("coolant", "Coolant")],
                                         c["sensor"], lambda v: self.set(ch, sensor=v))))
            view = CurveView(c["points"], lambda p: self.set(ch, points=p))
            self.curves[ch] = view
            rows.append(("Curve", view))
        return box(box(name, self.rpm[ch], vertical=False), form(rows), card=True)

    def live(self, data):
        if set(data["cooling"]) != self.channels:
            self.app.reload()
            return
        for ch, info in data["cooling"].items():
            rpm = "--" if info["rpm"] is None else info["rpm"]
            pct = "" if info["percent"] is None else f"  ·  {info['percent']}%"
            self.rpm[ch].set_text(f"{rpm} RPM{pct}")
            if ch in self.curves:
                sensor = clean_channel(self.app.state["config"]["cooling"].get(ch))["sensor"]
                self.curves[ch].temp = data["sensors"].get(sensor)
                self.curves[ch].queue_draw()


class DevicesPage(Gtk.Box):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.body = box(spacing=8)
        self.pack_start(scroller(self.body), True, True, 0)

    def load(self):
        clear(self.body)
        cfg = self.app.state["config"]
        self.body.pack_start(titlebar("Devices"), False, False, 0)
        for d in self.app.state["devices"]:
            name = label(d["name"].upper(), "mg-title")
            name.set_hexpand(True)
            card = box(box(name, status_label(d["status"]), vertical=False), card=True)
            facts = [f"{k.capitalize()}: {d['info'][k]}" for k in ("model", "firmware", "unsupported") if d["info"].get(k)]
            facts += [c["name"] for c in d["info"].get("controllers", ())]
            if facts:
                card.pack_start(label("   ".join(facts), "mg-dim", wrap=True), False, False, 0)
            if d["message"]:
                card.pack_start(label(d["message"], wrap=True), False, False, 0)
            if d["status"] == "setup":
                cmd = (GET_OPENRGB if apt_openrgb() else "https://openrgb.org") if d["key"] == "openrgb" else \
                    f"sudo '{ROOT}/setup-hardware.sh'" + (" --memory" if d["key"] == "corsair" else "")
                if d["key"].startswith("ai."):
                    ids = [i for i in (catalog.get(d["name"]) or {}).get("ids", ()) if i in self.app.state["hardware"]["ai"]["usb"]]
                    cmd = f"sudo '{ROOT}/setup-hardware.sh' --device {(ids or ['VVVV:PPPP'])[0]}"
                card.pack_start(label(cmd, "mg-dim", wrap=True, selectable=True), False, False, 0)
            if d["key"] == "unihub" and d["status"] == "ok":
                rows = []
                for port in range(4):
                    n = cfg["unihub"]["fans"][port]
                    rows.append((f"Fans on port {port + 1}", combo(
                        [("auto", "Detect")] + [(i, str(i)) for i in range(7)], "auto" if n is None else n,
                        lambda v, port=port: self.set_list("unihub", "fans", port, None if v == "auto" else int(v)))))
                card.pack_start(form(rows), False, False, 0)
            if d["key"] == "gigabyte" and d["status"] == "ok":
                rows = []
                for i in range(3):
                    spin = Gtk.SpinButton.new_with_range(0, 256, 1)
                    spin.set_value(cfg["gigabyte"]["argb"][i])
                    spin.connect("value-changed", lambda w, i=i: self.set_list(
                        "gigabyte", "argb", i, int(w.get_value())))
                    rows.append((f"LEDs on ARGB header {i + 1}", spin))
                card.pack_start(form(rows), False, False, 0)
            self.body.pack_start(card, False, False, 0)
        b = Gtk.Button(label="Look for devices again", halign=Gtk.Align.START, margin_start=8)
        b.connect("clicked", lambda *_: (self.app.call("rescan"), GLib.timeout_add(2500, self.app.reload)))
        choose = Gtk.Button(label="Choose your hardware")
        choose.connect("clicked", lambda *_: self.app.tabs["Settings"].set_active(True))
        self.body.pack_start(box(b, choose, vertical=False), False, False, 0)
        self.body.show_all()

    def set_list(self, section, key, index, value):
        values = list(self.app.state["config"][section][key])
        values[index] = value
        self.app.patch({section: {key: values}})

    def live(self, data):
        pass


class SettingsPage(Gtk.Box):
    """What is in this PC, and the catalog to pick more from."""

    def __init__(self, app):
        super().__init__(spacing=4)
        self.set_border_width(12)
        self.app, self.waiting, self.filling = app, 0, True
        self.mine = box(spacing=14)
        side = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        side.set_size_request(330, -1)
        side.add(self.mine)
        mine = box(label("MY HARDWARE", "mg-title"), spacing=14, card=True)
        mine.pack_start(side, True, True, 0)

        kinds = {k: 0 for k in catalog.KINDS}
        for e in catalog.entries():
            kinds[e["kind"]] += 1
        self.kind = combo([("", "Everything")] + [(k, f"{t} ({kinds[k]})") for k, t in catalog.KINDS.items()], "", self.on_kind)
        self.brand = combo([], "", lambda _v: self.fill())
        self.search = Gtk.SearchEntry(placeholder_text="Search, for example: Z790, K70, Kraken", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.fill())
        self.rows = Gtk.ListStore(bool, str, str, str)            # in use, name, kind, runs through
        self.view = Gtk.TreeView(model=self.rows, enable_search=False)
        self.view.set_tooltip_column(1)
        tick = Gtk.CellRendererToggle()
        tick.connect("toggled", lambda _c, path: self.toggle(self.rows[path][1]))
        self.view.append_column(Gtk.TreeViewColumn("USE", tick, active=0))
        for i, (title, width) in enumerate((("HARDWARE", 260), ("KIND", 150), ("CONTROLLED BY", 150)), 1):
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END, ypad=5)
            col = Gtk.TreeViewColumn(title, cell, text=i)
            col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            col.set_fixed_width(width)
            col.set_expand(i == 1)
            self.view.append_column(col)
        self.view.connect("row-activated", lambda _v, path, _c: self.toggle(self.rows[path][1]))
        table = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, overlay_scrolling=False)
        table.set_size_request(-1, 200)
        table.get_style_context().add_class("mg-list")
        table.add(self.view)
        self.count = label("", "mg-dim")
        picker = box(label("HARDWARE CATALOG", "mg-title"),
                     label("Tick what you have. ArcGlow controls some hardware itself and uses OpenRGB for the rest "
                           "unless you choose Direct Control with AI to write the specific drivers. "
                           "Anything you don't tick is left alone.", "mg-dim", wrap=True),
                     box(self.kind, self.brand, vertical=False), self.search, spacing=12, card=True)
        picker.pack_start(table, True, True, 0)
        picker.pack_start(self.count, False, False, 0)
        self.tray = switch(True, lambda v: self.app.loading or self.app.patch({"tray": v}))
        self.tray.get_accessible().set_name("Minimize to the system tray")
        window = box(label("WINDOW", "mg-title"),
                     box(self.tray, label("Minimize to the system tray"), vertical=False, spacing=12), spacing=14, card=True)
        window.set_no_show_all(not XApp)
        self.ai = box(spacing=10)
        ai = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=230)
        ai.add(self.ai)
        left = box(spacing=4)
        left.pack_start(mine, True, True, 0)
        left.pack_start(box(label("DIRECT CONTROL WITH AI", "mg-title"), ai, spacing=12, card=True), False, False, 0)
        left.pack_start(window, False, False, 0)
        self.pack_start(left, False, False, 0)
        self.pack_start(picker, True, True, 0)
        self.fill_brands()

    # --- the catalog ---------------------------------------------------------
    def on_kind(self, _value):
        self.fill_brands()
        self.fill()

    def fill_brands(self):
        kind, keep = self.kind.get_active_id(), self.brand.get_active_id()
        names = sorted({e["brand"] for e in catalog.entries() if kind in ("", e["kind"])}, key=str.lower)
        self.filling = True
        self.brand.remove_all()
        self.brand.append("", "All brands")
        for n in names:
            self.brand.append(n, n)
        self.brand.set_active_id(keep if keep in names else "")
        self.filling = False

    def in_use(self, entry):
        hw = self.app.state["hardware"]
        return entry["name"] in self.app.state["config"]["hardware"]["added"] or entry["name"] in hw["native"].values()

    def ai_key(self, name):
        return next((k for k, v in self.app.state["hardware"]["native"].items() if v == name and k.startswith("ai.")), None)

    def runs_through(self, entry):
        if entry.get("native"):
            return "ArcGlow"
        if self.ai_key(entry["name"]):
            return "ArcGlow, by AI"
        return "OpenRGB" + {"0.9": "", "next": " after 1.1"}.get(entry["since"], f" {entry['since']}+")

    def fill(self):
        if self.filling or not self.app.state:
            return
        kind, brand = self.kind.get_active_id(), self.brand.get_active_id()
        words = self.search.get_text().lower().split()
        self.view.set_model(None)
        self.rows.clear()
        for e in catalog.entries():
            text = f"{e['name']} {e['brand']}".lower()
            if kind in ("", e["kind"]) and brand in ("", e["brand"]) and all(w in text for w in words):
                self.rows.append([self.in_use(e), e["name"], catalog.KINDS[e["kind"]], self.runs_through(e)])
        self.view.set_model(self.rows)
        self.view.set_tooltip_column(1)
        n = len(self.rows)
        self.count.set_text(f"{n:,} of {len(catalog.entries()):,} shown" if n else
                            "Nothing found. Try fewer words, or another kind or brand.")

    # --- choosing --------------------------------------------------------------
    def change(self, off=None, added=None):
        now = self.app.state["config"]["hardware"]
        self.app.patch({"hardware": {"off": now["off"] if off is None else off,
                                     "added": now["added"] if added is None else added}})
        self.refresh()
        GLib.timeout_add(500, self.app.reload)

    def switch_driver(self, key, on):
        off = [k for k in self.app.state["config"]["hardware"]["off"] if k != key]
        self.change(off=off if on else off + [key])

    def toggle(self, name):
        entry, now, hw = catalog.get(name), self.app.state["config"]["hardware"], self.app.state["hardware"]
        key, added = entry.get("native") or self.ai_key(name), [n for n in now["added"] if n != name]
        if self.in_use(entry):
            if hw["native"].get(key) == name:
                del hw["native"][key]
                self.change(off=now["off"] + [key], added=added)
            else:
                self.change(added=added)
        elif key in now["off"]:
            self.change(off=[k for k in now["off"] if k != key], added=added + [name])
        else:
            self.change(added=added + [name])

    # --- what is in use ----------------------------------------------------------
    def load(self):
        clear(self.mine)
        self.tray.set_active(self.app.state["config"].get("tray", True))
        cfg, hw, devices = self.app.state["config"]["hardware"], self.app.state["hardware"], self.app.state["devices"]
        for d in devices:
            if d["key"] == "openrgb" or d["status"] == "missing":
                continue
            sw = switch(d["status"] != "off", lambda v, key=d["key"]: self.switch_driver(key, v))
            sw.get_accessible().set_name(d["name"])
            note = d["message"]
            if d["key"] == "hydroshift" and d["status"] == "off" and any(
                    c.get("mode") == "curve" and c.get("sensor") == "coolant" for c in self.app.state["config"]["cooling"].values()):
                note = "Fans that follow the coolant temperature now run at full speed, because it can't be read."
            self.row(sw, hw["native"].get(d["key"]) or d["name"], note, d["status"])
        shown = set(hw["native"].values())
        for name in cfg["added"]:
            if name in shown:
                continue
            status, message = hw["added"].get(name, ("starting", ""))
            b = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
            b.set_tooltip_text(f"Stop using {name}")
            b.connect("clicked", lambda *_, name=name: self.toggle(name))
            self.row(b, name, message or "Through OpenRGB", status)
        picked = [e for e in map(catalog.get, cfg["added"]) if e and not e.get("native")]
        have = hw["openrgb"]
        offer = apt_openrgb() if picked and have is None else None
        got = tuple(have) if have is not None else offer or (0, 0)
        if offer and any(catalog.SINCE[e["since"]] <= offer for e in picked):
            self.tip("Some of this needs OpenRGB. Install it with this command, then restart the PC once:")
            self.mine.pack_start(label(GET_OPENRGB, selectable=True), False, False, 0)
        if any(catalog.SINCE[e["since"]] > got for e in picked) and have != []:
            self.tip(("Some of this needs a newer OpenRGB than this system offers. " if any(got) else
                      "Some of this needs OpenRGB, which this system doesn't offer itself. ")
                     + "Get it from openrgb.org: the .deb, plus the hidapi-hotplug package named there.")
        self.led_counts(devices, cfg)
        own = {d["key"] for d in devices if d["status"] != "missing"}
        rest = [e for e in map(catalog.get, hw["found"])
                if e["name"] not in shown and e["name"] not in cfg["added"] and e.get("native") not in own]
        if rest:
            self.mine.pack_start(label("ALSO FOUND IN THIS PC", "mg-key"), False, False, 0)
        for e in rest:
            b = Gtk.Button(label="Use", valign=Gtk.Align.CENTER)
            b.connect("clicked", lambda *_, name=e["name"]: self.toggle(name))
            self.row(b, e["name"], f"Needs {self.runs_through(e)}")
        again = Gtk.Button(label="Look for hardware again", halign=Gtk.Align.START)
        again.connect("clicked", lambda *_: (self.app.call("rescan"), GLib.timeout_add(2500, self.app.reload)))
        self.mine.pack_start(again, False, False, 0)
        self.mine.show_all()
        self.load_ai()
        self.fill() if not len(self.rows) else self.refresh()

    def refresh(self):
        for row in self.rows:
            entry = catalog.get(row[1])
            row[0], row[3] = self.in_use(entry), self.runs_through(entry)

    def load_ai(self):
        """Devices that could get, or have, a driver written by an AI."""
        clear(self.ai)
        ai, devices = self.app.state["hardware"]["ai"], {d["key"]: d for d in self.app.state["devices"]}
        for key, d in ai["kept"].items():
            text = box(label(d["name"], "mg-head", wrap=True), label(f"Driver by {d['by']}", "mg-dim"), spacing=2)
            if key not in devices:
                text.pack_start(label("Not connected.", "mg-dim"), False, False, 0)
            again, code, remove = (Gtk.Button(label=t) for t in ("Write again", "Code", "Remove"))
            again.connect("clicked", lambda *_, n=d["name"]: self.open_ai(n))
            code.connect("clicked", lambda *_, k=key: self.show_ai(k))
            remove.connect("clicked", lambda *_, k=key: (self.app.call("ai_remove", key=k), GLib.timeout_add(500, self.app.reload)))
            again.set_sensitive(key in devices)
            self.ai.pack_start(box(text, box(again, code, remove, vertical=False, spacing=6), spacing=6), False, False, 0)
        for name in ai["can"]:
            b = Gtk.Button(label="Add direct control…", halign=Gtk.Align.START)
            b.get_accessible().set_name(f"Add direct control for {name}")
            b.connect("clicked", lambda *_, n=name: self.open_ai(n))
            self.ai.pack_start(box(label(name, "mg-head", wrap=True), b, spacing=6), False, False, 0)
        note = "Claude or another AI writes a driver for a USB device you pick here, so it doesn't need OpenRGB." if ai["can"] else \
            "For USB devices that ArcGlow can't control itself yet. " + (
                "There are no others in this PC." if ai["kept"] else "Everything it could be used for in this PC is already controlled directly.")
        self.ai.pack_start(label(note, "mg-dim", wrap=True), False, False, 0)
        for row in self.ai.get_children():
            for w in [row] + (row.get_children() if isinstance(row, Gtk.Box) else []):
                if isinstance(w, Gtk.Label):
                    w.set_max_width_chars(38)
        self.ai.show_all()

    def open_ai(self, name):
        from .aiwindow import AiWindow
        AiWindow(self.app, name)

    def show_ai(self, key):
        from .aiwindow import show_code
        reply = self.app.call("ai_code", key=key)
        if reply:
            show_code(self.app, reply["code"])

    def tip(self, text):
        tip = label(text, "mg-warn", wrap=True)
        tip.set_max_width_chars(34)
        self.mine.pack_start(tip, False, False, 0)

    def row(self, control, name, note, status=None):
        control.set_valign(Gtk.Align.CENTER)
        holder = Gtk.Box()
        holder.set_size_request(54, -1)
        holder.add(control)
        text = box(label(name, "mg-head", wrap=True), spacing=2)
        if status:
            text.pack_start(status_label(status), False, False, 0)
        if note:
            text.pack_start(label(note, "mg-dim", wrap=True), False, False, 0)
        for w in text.get_children():
            w.set_max_width_chars(30)
        text.set_hexpand(True)
        self.mine.pack_start(box(holder, text, vertical=False, spacing=8), False, False, 0)

    def led_counts(self, devices, cfg):
        """Headers can't tell how many LEDs hang on them."""
        parts = [(c, p) for d in devices for c in d["info"].get("controllers", ()) for p in c["parts"] if p["min"] != p["max"]]
        if not parts:
            return
        rows = []
        for c, p in parts:
            spin = Gtk.SpinButton.new_with_range(p["min"], p["max"], 1)
            spin.set_value(cfg["leds"].get(p["id"], p["count"]))
            spin.connect("value-changed", lambda w, zid=p["id"]: self.set_leds(zid, int(w.get_value())))
            rows.append(box(label(f"{c['name']}: {p['name']}", "mg-dim", wrap=True), spin, spacing=4))
            spin.set_halign(Gtk.Align.START)
        self.mine.pack_start(label("NUMBER OF LEDS", "mg-key"), False, False, 0)
        for r in rows:
            self.mine.pack_start(r, False, False, 0)

    def set_leds(self, zone_id, n):
        if self.waiting:
            GLib.source_remove(self.waiting)

        def send():
            self.waiting = 0
            self.app.patch({"hardware": {"leds": {zone_id: n}}})
        self.waiting = GLib.timeout_add(800, send)

    def live(self, data):
        pass


class Window(Gtk.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title="ArcGlow", default_width=1120, default_height=760)
        self.get_style_context().add_class("mg-window")
        self.set_icon_name("arcglow")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        theme.install()
        self.client, self.state, self.pending, self.loading = None, None, {}, False
        self.tray = Tray(self)
        self.status = None

        bar = Gtk.HeaderBar(title="ArcGlow", show_close_button=True)
        self.set_titlebar(bar)
        self.power = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="All lights and the screen")
        self.power.connect("notify::active", lambda w, _: self.loading or self.patch({"power": w.get_active()}))
        self.bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.bright.set_draw_value(False)
        self.bright.set_size_request(130, -1)
        self.bright.set_tooltip_text("Overall light brightness")
        self.bright.connect("value-changed", lambda w: self.loading or self.patch({"brightness": int(w.get_value())}))
        icon = Gtk.Image.new_from_icon_name("display-brightness-symbolic", Gtk.IconSize.BUTTON)
        bar.set_custom_title(Gtk.Box())             # the wordmark takes the place of the title
        bar.pack_start(theme.Wordmark())
        self.menu = Gtk.MenuButton(label="Profiles")
        self.popover = Gtk.Popover()
        self.menu.set_popover(self.popover)
        self.popover.connect("show", lambda *_: self.build_profiles())
        self.menu.set_valign(Gtk.Align.CENTER)
        for w in (self.menu, self.bright, icon, self.power):
            bar.pack_end(w)

        self.stack = Gtk.Stack()
        self.pages = {"Lighting": LightingPage(self), "Screen": ScreenPage(self),
                      "Cooling": CoolingPage(self), "Devices": DevicesPage(self), "Settings": SettingsPage(self)}
        nav, self.tabs = box(vertical=False, spacing=0), {}
        nav.get_style_context().add_class("mg-nav")
        first = None
        for name, page in self.pages.items():
            self.stack.add_named(page, name)
            tab = self.tabs[name] = Gtk.RadioButton.new_with_label_from_widget(first, name.upper())
            tab.set_mode(False)
            tab.connect("toggled", lambda t, name=name: t.get_active() and self.show_page(name))
            first = first or tab
            nav.pack_start(tab, False, False, 0)
        self.notice = label("", "mg-warn", wrap=True)
        self.notice.set_margin_start(20)
        self.notice.set_margin_top(12)
        self.notice.set_no_show_all(True)
        self.health, self.readings = label(), label()
        foot = box(self.health, vertical=False)
        foot.pack_end(self.readings, False, False, 0)
        foot.get_style_context().add_class("mg-foot")
        main = box(nav, self.notice, spacing=0)
        main.pack_start(self.stack, True, True, 0)
        main.pack_start(foot, False, False, 0)
        self.add(main)
        self.pulse = theme.Pulse(self)
        self.show_all()
        self.started = False
        self.connect_service()
        GLib.timeout_add(100, self.tick)

    # --- service -------------------------------------------------------------
    def connect_service(self):
        try:
            self.client = Client(timeout=3)
        except OSError:
            self.client = None
            if not self.started:
                self.started = True
                start_service()
            self.say("Starting the ArcGlow service…")
            return
        self.say("")
        self.reload()

    def say(self, text):
        self.notice.set_text(text)
        self.notice.set_visible(bool(text))

    def call(self, cmd, **args):
        if not self.client:
            return None
        try:
            return self.client.call(cmd, **args)
        except ValueError as e:
            self.say(str(e))
        except OSError:
            self.client.close()
            self.client = None
            self.say("Lost contact with the ArcGlow service. Reconnecting…")
        return None

    def patch(self, patch):
        """Remember locally at once; send at most every 100 ms."""
        self.state["config"] = merge(self.state["config"], patch)
        self.pending = merge(self.pending, patch)
        self.tray.enable(self.state["config"].get("tray", True))

    def reload(self):
        s = self.call("state")
        if s:
            if self.pending:                        # changed while we asked
                s["config"] = merge(s["config"], self.pending)
            self.state, self.loading = s, True
            self.status = self.summary(s)
            self.power.set_active(s["config"]["power"])
            self.bright.set_value(s["config"]["brightness"])
            for p in self.pages.values():
                p.load()
            self.loading = False
            self.tray.enable(s["config"].get("tray", True))
        return False

    # --- for the tray icon -----------------------------------------------------
    def fresh_state(self):
        """What the menu needs to know. While hidden, the window doesn't keep up with changes made elsewhere."""
        if not self.get_visible() and self.state and not self.pending:
            self.state = self.call("state") or self.state
        return self.state if self.client else None

    def set_power(self, on):
        self.power.set_active(on)
        self.patch({"power": on})

    def woke(self):
        if self.client:
            self.reload()

    def close_for_good(self):
        self.destroy()

    def tick(self):
        if not self.get_visible() and self.client and not self.pending:
            return True                             # in the tray: nothing to draw
        if not self.client:
            now = time.monotonic()
            self.show_footer(None)
            if now >= getattr(self, "retry", 0):
                self.retry = now + 1
                self.connect_service()
            return True
        if self.pending:
            patch, self.pending = self.pending, {}
            self.call("patch", patch=patch)
        data = self.call("live")
        self.show_footer(data)
        if data:
            if self.summary(data) != self.status:
                self.reload()
            else:
                self.stack.get_visible_child().live(data)
        return True

    @staticmethod
    def summary(data):
        """When this changes, the pages are out of date."""
        return {k: v[0] for k, v in data["status"].items()}, data.get("revision")

    def show_footer(self, data):
        style = self.health.get_style_context()
        for c in ("mg-ok", "mg-warn"):
            style.remove_class(c)
        if not data:
            self.health.set_text("● Service not running")
            style.add_class("mg-warn")
            self.readings.set_text("")
            return
        n, off = (sum(v[0] == s for v in data["status"].values()) for s in ("ok", "off"))
        self.health.set_text(f"● {n} of {len(data['status']) - off} devices connected")
        style.add_class("mg-ok" if n else "mg-warn")
        parts = [f"{name}  {data['sensors'][key]:.0f} °C" for key, name in
                 (("cpu_temp", "CPU"), ("gpu_temp", "GPU"), ("coolant", "Coolant"))
                 if data["sensors"].get(key) is not None]
        parts += [f"{c['name']}  {c['rpm']} RPM" for c in data["cooling"].values() if c["rpm"]][:3]
        self.readings.set_text("      ".join(parts))

    def show_page(self, name):
        self.stack.set_visible_child_name(name)

    # --- profiles --------------------------------------------------------------
    def build_profiles(self):
        clear(self.popover)
        s = self.call("state")
        names = s["profiles"] if s else []
        rows = box(spacing=6)
        rows.set_border_width(12)
        for n in names:
            load = Gtk.Button(label=n, hexpand=True)
            load.connect("clicked", lambda _b, n=n: self.profile("load_profile", n))
            rm = Gtk.Button.new_from_icon_name("edit-delete-symbolic", Gtk.IconSize.BUTTON)
            rm.set_tooltip_text(f"Delete {n}")
            rm.connect("clicked", lambda _b, n=n: self.profile("delete_profile", n))
            row = box(vertical=False, spacing=6)
            row.pack_start(load, True, True, 0)
            row.pack_start(rm, False, False, 0)
            rows.pack_start(row, False, False, 0)
        entry = Gtk.Entry(placeholder_text="Name for the current look", width_chars=26)
        save = Gtk.Button(label="Save")

        def on_save(*_):
            if entry.get_text().strip():
                self.profile("save_profile", entry.get_text())
        save.connect("clicked", on_save)
        entry.connect("activate", on_save)
        rows.pack_start(box(entry, save, vertical=False, spacing=6), False, False, 0)
        self.popover.add(rows)
        rows.show_all()

    def profile(self, cmd, name):
        self.say("")
        if self.pending:
            patch, self.pending = self.pending, {}
            self.call("patch", patch=patch)
        self.call(cmd, name=name)
        self.popover.popdown()
        self.reload()


def start_service():
    unit = os.path.expanduser("~/.config/systemd/user/arcglow.service")
    if os.path.exists(unit) and shutil.which("systemctl"):
        subprocess.Popen(["systemctl", "--user", "start", "arcglow.service"])
    else:
        subprocess.Popen([sys.executable, "-m", "arcglow", "daemon"], cwd=ROOT, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    app = Gtk.Application(application_id=APP_ID)

    def activate(a):
        windows = a.get_windows()
        if windows:
            windows[0].tray.show()                  # also when it is in the tray
        else:
            Window(a).present()
    app.connect("activate", activate)
    app.run([])
