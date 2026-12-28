# SPDX-License-Identifier: GPL-2.0-or-later
"""The color button and the palette it opens. Changes apply at once, so the lights follow along."""
import colorsys
import re

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from .theme import rgb  # noqa: E402

HUES = (0, 12, 24, 36, 48, 62, 85, 115, 140, 160, 175, 188, 202, 216, 232, 250, 268, 285, 302, 320, 340)
# (saturation, brightness) of each row, from pastel to very deep
SHADES = ((.30, 1), (.55, 1), (.80, 1), (1, 1), (1, .85), (1, .70), (1, .55), (1, .40), (1, .27))
WHITES = ("#ff9329", "#ffb46b", "#ffc98f", "#ffdcb4", "#ffebd7", "#fff6ed", "#ffffff", "#f1f4ff", "#dfe8ff",
          "#cbdbff", "#b4ccff", "#9dbcff", "#dddddd", "#bbbbbb", "#999999", "#777777", "#5c5c5c", "#444444",
          "#2e2e2e", "#1a1a1a", "#000000")
CELL = 27


def to_hex(h, s, v):
    """Hue in degrees, saturation and brightness in 0..1 -> '#rrggbb'"""
    return "#%02x%02x%02x" % tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h % 360 / 360, s, v))


def rows():
    return [[to_hex(h, s, v) for h in HUES] for s, v in SHADES] + [list(WHITES)]


class Swatch(Gtk.DrawingArea):
    def __init__(self, value, w, h):
        super().__init__()
        self.value = value
        self.set_size_request(w, h)
        self.connect("draw", self.on_draw)

    def set(self, value):
        self.value = value
        self.queue_draw()

    def on_draw(self, _w, cr):
        a = self.get_allocation()
        cr.set_source_rgb(*rgb(self.value))
        cr.rectangle(0, 0, a.width, a.height)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.22)            # keeps very dark colors visible
        cr.set_line_width(1)
        cr.rectangle(0.5, 0.5, a.width - 1, a.height - 1)
        cr.stroke()


class Grid(Gtk.DrawingArea):
    """All colors at once. Click, drag, or use the arrow keys."""

    def __init__(self, picked):
        super().__init__(can_focus=True)
        self.rows, self.picked, self.at = rows(), picked, None
        self.set_size_request(len(HUES) * CELL, len(self.rows) * CELL + 8)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON1_MOTION_MASK
                        | Gdk.EventMask.KEY_PRESS_MASK)
        self.get_accessible().set_name("Colors")
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_mouse)
        self.connect("motion-notify-event", self.on_mouse)
        self.connect("key-press-event", self.on_key)

    def mark(self, value):
        """Outline the cell with this color, if there is one."""
        if self.at and self.rows[self.at[0]][self.at[1]] == value:
            return
        self.at = next(((r, c) for r, row in enumerate(self.rows) for c, v in enumerate(row) if v == value), None)
        self.queue_draw()

    def top(self, r):
        return r * CELL + (8 if r == len(self.rows) - 1 else 0)      # the whites stand apart

    def pick(self, r, c):
        if self.at != (r, c):
            self.at = r, c
            self.queue_draw()
            self.picked(self.rows[r][c])

    def on_mouse(self, _w, e):
        self.grab_focus()
        last = len(self.rows) - 1
        r = last if e.y >= self.top(last) else min(last - 1, max(0, int(e.y // CELL)))
        self.pick(r, min(len(HUES) - 1, max(0, int(e.x // CELL))))
        return True

    def on_key(self, _w, e):
        step = {Gdk.KEY_Left: (0, -1), Gdk.KEY_Right: (0, 1), Gdk.KEY_Up: (-1, 0), Gdk.KEY_Down: (1, 0)}.get(e.keyval)
        if not step:
            return False
        r, c = self.at or (3, 0)
        self.pick(min(len(self.rows) - 1, max(0, r + step[0])), min(len(HUES) - 1, max(0, c + step[1])))
        return True

    def on_draw(self, _w, cr):
        for r, row in enumerate(self.rows):
            for c, value in enumerate(row):
                cr.set_source_rgb(*rgb(value))
                cr.rectangle(c * CELL + 1, self.top(r) + 1, CELL - 2, CELL - 2)
                cr.fill()
        if self.at:
            r, c = self.at
            for color, width in (((0, 0, 0), 4), ((1, 1, 1), 2)):
                cr.set_source_rgb(*color)
                cr.set_line_width(width)
                cr.rectangle(c * CELL + 1.5, self.top(r) + 1.5, CELL - 3, CELL - 3)
                cr.stroke()


class Palette(Gtk.Dialog):
    def __init__(self, parent, value, changed):
        super().__init__(title="Choose a color", transient_for=parent, modal=True, resizable=False)
        self.get_style_context().add_class("mg-window")
        self.value, self.first, self.changed, self.busy = value, value, changed, False
        area = self.get_content_area()
        area.set_border_width(16)
        area.set_spacing(14)
        self.grid = Grid(self.choose)
        area.pack_start(self.grid, False, False, 0)

        form = Gtk.Grid(column_spacing=14, row_spacing=8)
        self.sliders = []
        for i, (name, top) in enumerate((("Hue", 359), ("Saturation", 100), ("Brightness", 100))):
            text = Gtk.Label(label=name.upper(), xalign=0)
            text.get_style_context().add_class("mg-key")
            s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, top, 1)
            s.set_value_pos(Gtk.PositionType.RIGHT)
            s.set_hexpand(True)
            s.get_accessible().set_name(name)
            if name == "Hue":
                s.get_style_context().add_class("mg-hue")
            s.connect("value-changed", self.on_slider)
            self.sliders.append(s)
            form.attach(text, 0, i, 1, 1)
            form.attach(s, 1, i, 1, 1)
        self.swatch = Swatch(value, 104, 52)
        self.entry = Gtk.Entry(max_length=7, width_chars=9)
        self.entry.set_tooltip_text("Color code, for example #1c71d8")
        self.entry.connect("changed", self.on_entry)
        form.attach(self.swatch, 2, 0, 1, 2)
        form.attach(self.entry, 2, 2, 1, 1)
        area.pack_start(form, False, False, 0)

        self.add_button("Undo", Gtk.ResponseType.CANCEL)
        self.add_button("Done", Gtk.ResponseType.OK)
        self.set_default_response(Gtk.ResponseType.OK)
        self.display(value)
        area.show_all()

    def display(self, value, skip=None):
        """Bring every part in line with a color, except the one being used."""
        self.busy = True
        self.value = value
        h, s, v = colorsys.rgb_to_hsv(*rgb(value))
        if skip != "sliders":
            if s and v:                              # a gray has no hue, so leave the slider alone
                self.sliders[0].set_value(round(h * 360) % 360)
            if v:
                self.sliders[1].set_value(round(s * 100))
            self.sliders[2].set_value(round(v * 100))
        if skip != "entry":
            self.entry.set_text(value)
        self.grid.mark(value)
        self.swatch.set(value)
        self.busy = False

    def choose(self, value, skip=None):
        if value != self.value:
            self.display(value, skip)
            self.changed(value)

    def on_slider(self, _s):
        if not self.busy:
            h, s, v = (x.get_value() for x in self.sliders)
            self.choose(to_hex(h, s / 100, v / 100), "sliders")

    def on_entry(self, e):
        text = e.get_text().strip().lower()
        if not self.busy and re.fullmatch("#?[0-9a-f]{6}", text):
            self.choose("#" + text.lstrip("#"), "entry")


class ColorButton(Gtk.Button):
    def __init__(self, value, changed):
        super().__init__()
        self.get_style_context().add_class("color")
        self.swatch = Swatch(value, 38, 24)
        self.add(self.swatch)
        self.set_tooltip_text("Choose a color")
        self.get_accessible().set_name("Choose a color")
        self.changed = changed
        self.connect("clicked", self.open)

    def set(self, value):
        self.swatch.set(value)
        self.changed(value)

    def open(self, *_):
        self.palette = Palette(self.get_toplevel(), self.swatch.value, self.set)
        before = self.palette.first

        def done(d, response):
            if response == Gtk.ResponseType.CANCEL and self.swatch.value != before:
                self.set(before)
            d.destroy()
        self.palette.connect("response", done)
        self.palette.present()
