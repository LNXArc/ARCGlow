# SPDX-License-Identifier: GPL-2.0-or-later
"""The Arclight look: colors, style sheet, glowing cards and the wordmark.

Colors, proportions and the banner picture come from the ARCLIGHT theme for
Unraid by GaBoNtZ (MIT, see NOTICE).
"""
import bisect
import math
import os
import time

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

BANNER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "banner.jpg")
CYAN, EMBER, MUTED = "#3fc3e0", "#f7702d", "#9fb4bf"

CSS = """
.mg-window { color: #e6f3f8; background-color: #050a0e;
  background-image: radial-gradient(ellipse at top, rgba(24,42,53,0.75), rgba(5,10,14,0) 70%); }
.mg-window scrolledwindow, .mg-window viewport, .mg-window stack, .mg-window flowbox,
.mg-window flowboxchild, .mg-window list { background: transparent; border: none; box-shadow: none; }
.mg-window undershoot, .mg-window overshoot { background: none; }
.mg-window label { color: inherit; text-shadow: none; }

.mg-window headerbar { min-height: 66px; padding: 0 12px; color: #e6f3f8; border: none;
  border-bottom: 1px solid #369dbc; box-shadow: 0 2px 10px rgba(0,172,224,0.13);
  background-color: #060b0f;
  background-image: linear-gradient(to right, rgba(5,10,14,0.86), rgba(5,10,14,0.5) 26%,
    rgba(5,10,14,0.12) 42%, rgba(5,10,14,0.5) 60%, rgba(5,10,14,0.9) 74%), url("@BANNER@");
  background-size: 100% 100%, cover; background-position: center; background-repeat: no-repeat; }
.mg-window headerbar button.titlebutton { background: transparent; border-color: transparent;
  box-shadow: none; color: #c0e7ec; }
.mg-window headerbar button.titlebutton:hover { background: rgba(96,221,237,0.16); }

.mg-nav { background-image: linear-gradient(#141d23, #0a1116 45%, #060a0f); padding: 0 12px;
  border-bottom: 1px solid #369dbc; box-shadow: inset 0 1px rgba(182,217,222,0.2); }
.mg-window .mg-nav button { background: none; border: none; border-radius: 0; box-shadow: none;
  color: #b9d3d6; padding: 11px 16px 12px; font-weight: 700; letter-spacing: 1.5px; font-size: 13px; }
.mg-window .mg-nav button:hover { color: #f3feff; background-color: rgba(96,221,237,0.07); }
.mg-window .mg-nav button:checked { color: #ffffff;
  background-image: radial-gradient(ellipse at bottom, rgba(31,196,246,0.42), rgba(31,196,246,0) 65%),
    linear-gradient(#8feeff, #56dcee);
  background-size: 100% 16px, 30px 3px; background-position: bottom, bottom; background-repeat: no-repeat; }

.mg-foot { background-color: #05080b; border-top: 1px solid #1f3039; padding: 6px 16px; }
.mg-window .mg-foot label { font-size: 12px; color: #9fb4bf; }
.mg-window .mg-foot label.mg-ok { color: #35d77d; }
.mg-window .mg-foot label.mg-warn { color: #f7702d; }

.mg-card { padding: 28px; }
.mg-window .mg-titlebar { border: 1px solid #478ea4; border-radius: 14px; padding: 9px 16px;
  background-image: linear-gradient(#16232b, #0c1319 60%, #090e13);
  box-shadow: inset 0 1px rgba(220,251,255,0.35), 0 0 8px rgba(12,181,232,0.25); }
.mg-window label.mg-title { font-size: 15px; font-weight: 700; letter-spacing: 1px; }
.mg-window label.mg-head { font-weight: 700; }
.mg-window label.mg-key { font-size: 11px; font-weight: 700; letter-spacing: 1px; color: #9fb4bf; }
.mg-window label.mg-dim { color: #9fb4bf; }
.mg-window label.mg-warn { color: #f7702d; }
.mg-window label.mg-bad { color: #ff6775; }
.mg-window label.mg-ok { color: #35d77d; }
.mg-window label.mg-big { font-size: 24px; font-weight: 400; color: #8fd8e5; }

.mg-window .mg-zones row { border-radius: 8px; padding: 8px 10px; margin: 0 0 7px; color: #e6f3f8;
  background-color: rgba(2,6,9,0.55); border: 1px solid #22343d; box-shadow: none; }
.mg-window .mg-zones row:hover { border-color: #38505c; background-color: rgba(86,220,238,0.06); }
.mg-window .mg-zones row:selected { border-color: #56dcee; background-color: rgba(63,195,224,0.13);
  box-shadow: 0 0 6px rgba(31,196,246,0.45); }

.mg-window button, .mg-window spinbutton, .mg-window entry { color: #d6f0f3; text-shadow: none;
  border: 1px solid #50747f; border-radius: 6px; }
.mg-window button { background-color: #0d161d; padding: 5px 11px;
  background-image: linear-gradient(165deg, #1b272f, #0d161d 48%, #081016);
  box-shadow: inset 0 1px rgba(194,232,237,0.2), 0 2px 4px rgba(0,0,0,0.4); }
.mg-window button:hover { border-color: #56dcee; color: #ffffff; }
.mg-window button:active { background-image: linear-gradient(#081016, #0d161d); }
.mg-window button:disabled { opacity: 0.55; }
.mg-window button.color { padding: 4px; }
.mg-window button:focus, .mg-window scale:focus, .mg-window switch:focus, .mg-window row:focus {
  outline: 2px solid rgba(119,229,243,0.85); outline-offset: -3px; }
.mg-window .mg-effect { padding: 9px 12px; }
.mg-window .mg-effect:checked { color: #ffffff; border-color: #56dcee;
  background-image: linear-gradient(135deg, #056580, #067a99);
  box-shadow: inset 0 1px rgba(214,250,255,0.35), 0 0 7px rgba(31,196,246,0.45); }
.mg-window entry, .mg-window spinbutton { background-color: #060c11; background-image: none;
  box-shadow: none; caret-color: #56dcee; }
.mg-window textview, .mg-window textview text { background-color: #060c11; color: #d6f0f3; }
.mg-window entry:focus { border-color: #56dcee; background-color: #121920; }
.mg-window spinbutton entry, .mg-window spinbutton button { border: none; background: none; box-shadow: none; }

.mg-window switch { background-color: #455c63; background-image: none; border: 1px solid #7a98a1;
  border-radius: 14px; color: transparent; box-shadow: inset 0 1px 3px rgba(0,0,0,0.5); }
.mg-window switch:checked { border-color: #63dd95; color: transparent;
  background-image: linear-gradient(#70eaa6, #35d77d 30%, #189853);
  box-shadow: 0 0 5px rgba(53,215,125,0.3); }
.mg-window switch slider { background-color: #e8f3f5; background-image: linear-gradient(#ffffff, #d0e1e3);
  border: 1px solid #a6c3c7; border-radius: 50%; box-shadow: none; }

.mg-window scale trough { background-color: #04080b; background-image: none; border: 1px solid #2a4552;
  border-radius: 6px; min-height: 6px; }
.mg-window scale highlight { border: none; border-radius: 6px; background-color: #3fc3e0;
  background-image: linear-gradient(#8fd8e5, #3fc3e0 35%, #0684a6); }
.mg-window scale slider { background-color: #e8f3f5; background-image: linear-gradient(#ffffff, #c4dade);
  border: 1px solid #56dcee; border-radius: 50%; min-width: 14px; min-height: 14px;
  box-shadow: 0 0 6px rgba(31,196,246,0.55); }
.mg-window scale.mg-red highlight { background-image: linear-gradient(#ff9ba4, #ff5a5f 35%, #b3262e); }
.mg-window scale.mg-green highlight { background-image: linear-gradient(#70eaa6, #35d77d 35%, #189853); }
.mg-window scale.mg-blue highlight { background-image: linear-gradient(#9dbcff, #4d86ff 35%, #1f4fc4); }
.mg-window scale.mg-hue trough { background-image: linear-gradient(to right, #ff0000, #ffff00, #00ff00,
  #00ffff, #0000ff, #ff00ff, #ff0000); }
.mg-window scale.mg-hue highlight { background: none; }
.mg-window scale:disabled, .mg-window label:disabled { opacity: 0.45; }
.mg-window scale value { color: #8fd8e5; margin-left: 8px; }

.mg-window treeview.view { background-color: #060c11; color: #e6f3f8; border-color: #1b2c35; }
.mg-window treeview.view:hover { background-color: #0c1a22; }
.mg-window treeview.view:selected { background-color: #0b3f50; color: #ffffff; }
.mg-window treeview.view check { min-width: 16px; min-height: 16px; background-color: #04080b; background-image: none;
  border: 1px solid #50747f; border-radius: 4px; color: #ffffff; box-shadow: none; }
.mg-window treeview.view check:checked { border-color: #63dd95; background-color: #189853; }
.mg-window treeview.view header button { border-radius: 0; border: none; border-bottom: 1px solid #369dbc; box-shadow: none;
  background-color: #0c1319; background-image: none; color: #9fb4bf; font-size: 11px; font-weight: 700; }
.mg-window .mg-list { border: 1px solid #22343d; border-radius: 8px; }

.mg-window scrollbar, .mg-window scrollbar trough { background: transparent; border: none; }
.mg-window scrollbar slider { background-color: #44646e; border-radius: 6px; }
.mg-window scrollbar slider:hover { background-color: #628a96; }

.mg-window popover, .mg-window popover.background { background-color: #0c1319; color: #e6f3f8;
  border: 1px solid #478ea4; border-radius: 12px; box-shadow: 0 6px 18px rgba(0,0,0,0.6); }
menu, .menu { background-color: #0c1319; color: #e6f3f8; border: 1px solid #478ea4; }
menu menuitem { color: #e6f3f8; padding: 6px 10px; }
menu menuitem:hover { background-color: #067a99; background-image: none; color: #ffffff; }
tooltip, tooltip.background { background-color: #0c1319; color: #e6f3f8; border: 1px solid #478ea4;
  border-radius: 6px; }
tooltip * { color: #e6f3f8; background: transparent; }
"""


def rgb(value):
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))


def install():
    css = Gtk.CssProvider()
    css.load_from_data(CSS.replace("@BANNER@", GLib.filename_to_uri(BANNER)).encode())
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


# The theme's "energy ring": light by angle around the card, the same twice per turn.
PULSE = [(0, "#3fc3e0", 0), (104, "#047ca0", 0), (111, "#047ca0", .2), (128, "#11bff4", .7), (138, "#63edff", 1),
         (140, "#effdff", 1), (144, "#effdff", 1), (145, "#57ebff", 0), (150, "#57ebff", 0), (151, "#57ebff", 1),
         (154, "#57ebff", 1), (155, "#1da9d4", 0), (160, "#1da9d4", 0), (161, "#1da9d4", .6), (164, "#1da9d4", .6),
         (165, "#1da9d4", 0), (180, "#3fc3e0", 0)]


def _pulse_table():
    angles, table = [p[0] for p in PULSE], []
    for a in range(180):
        i = bisect.bisect_right(angles, a) - 1
        (a0, c0, o0), (a1, c1, o1) = PULSE[i], PULSE[i + 1]
        t = (a - a0) / (a1 - a0)
        table.append(tuple(u + (v - u) * t for u, v in zip(rgb(c0) + (o0,), rgb(c1) + (o1,))))
    return table


LIGHT = _pulse_table()
TURN = 5.6              # seconds per turn, as in the theme
GLOW, RING, GAP = 8, 2, 4
INSET = GLOW + RING + GAP


class Card(Gtk.Box):
    """A smoked-glass panel inside a glowing ring with light running around it."""

    def __init__(self, **args):
        super().__init__(**args)
        self.get_style_context().add_class("mg-card")
        self.size, self.path = None, []
        self.connect("draw", self.on_draw)

    def perimeter(self, w, h):
        """Short pieces of the ring as (x0, y0, x1, y1, angle)."""
        if self.size != (w, h):
            m = GLOW + RING / 2
            r, points = 18, []
            corners = [(w - m - r, m + r, -90), (w - m - r, h - m - r, 0), (m + r, h - m - r, 90), (m + r, m + r, 180)]
            for cx, cy, start in corners:
                for i in range(7):
                    a = math.radians(start + 15 * i)
                    p = cx + r * math.cos(a), cy + r * math.sin(a)
                    if points and i == 0:
                        x, y = points[-1]
                        n = max(1, int(math.hypot(p[0] - x, p[1] - y) / 9))
                        points += [(x + (p[0] - x) * k / n, y + (p[1] - y) * k / n) for k in range(1, n)]
                    points.append(p)
            x, y = points[-1]
            n = max(1, int((points[0][0] - x) / 9))
            points += [(x + (points[0][0] - x) * k / n, y) for k in range(1, n)]
            self.path = [(*p, *q, math.degrees(math.atan2(q[0] - w / 2, h / 2 - q[1])))
                         for p, q in zip(points, points[1:] + points[:1])]
            self.size = w, h
        return self.path

    def on_draw(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        if w < 2 * INSET + 30 or h < 2 * INSET + 30:
            return False
        cr.save()
        m = GLOW + RING / 2
        for i in range(4):                                  # outer bloom
            cr.set_line_width(RING + 4 * (i + 1) - 1)
            cr.set_source_rgba(0.05, 0.71, 0.91, 0.075)
            rounded(cr, m, m, w - 2 * m, h - 2 * m, 18)
            cr.stroke()
        rounded(cr, m, m, w - 2 * m, h - 2 * m, 18)
        cr.set_source_rgb(*rgb("#04090d"))
        cr.fill_preserve()
        cr.set_line_width(RING)
        cr.set_source_rgb(*rgb("#30849e"))
        cr.stroke()
        turn = time.monotonic() % TURN / TURN * 360 if Pulse.on else 40
        for x0, y0, x1, y1, angle in self.perimeter(w, h):
            r, g, b, a = LIGHT[int(angle - turn) % 180]
            if a:
                cr.set_source_rgba(r, g, b, a)
                cr.move_to(x0, y0)
                cr.line_to(x1, y1)
                cr.stroke()

        x, y, iw, ih = INSET + .5, INSET + .5, w - 2 * INSET - 1, h - 2 * INSET - 1
        rounded(cr, x, y, iw, ih, 12)
        glass = cairo.LinearGradient(x + iw * .4, y, x + iw * .6, y + ih)
        for at, c in ((0, "#1a2d36"), (.26, "#0f1b23"), (.62, "#091219"), (1, "#050b0f")):
            glass.add_color_stop_rgb(at, *rgb(c))
        cr.set_source(glass)
        cr.fill_preserve()
        cr.set_line_width(1)
        cr.set_source_rgb(*rgb("#4a8090"))
        cr.stroke()
        shine = cairo.LinearGradient(x, 0, x + iw, 0)       # lit top edge
        for at, a in ((0, 0), (.06, .55), (.94, .55), (1, 0)):
            shine.add_color_stop_rgba(at, 0.89, 0.99, 1, a)
        cr.set_source(shine)
        cr.rectangle(x + 8, y + .5, iw - 16, 1)
        cr.fill()
        cr.restore()
        return False

    def redraw_ring(self):
        w, h, e = self.get_allocated_width(), self.get_allocated_height(), GLOW + RING + 1
        a = self.get_allocation()
        ox, oy = (0, 0) if self.get_has_window() else (a.x, a.y)
        win = self.get_window()
        if win and self.get_mapped() and min(w, h) > 2 * e:
            for x, y, rw, rh in ((0, 0, w, e), (0, h - e, w, e), (0, e, e, h - 2 * e), (w - e, e, e, h - 2 * e)):
                rect = cairo.RectangleInt(ox + x, oy + y, rw, rh)
                win.invalidate_region(cairo.Region(rect), False)


class Pulse:
    """Moves the light, only while the window is in use and animations are allowed."""
    on = False

    def __init__(self, window):
        self.window, self.timer = window, 0
        settings = Gtk.Settings.get_default()
        self.allowed = lambda: settings.get_property("gtk-enable-animations")
        window.connect("notify::is-active", self.update)
        settings.connect("notify::gtk-enable-animations", self.update)
        window.connect("destroy", lambda *_: self.stop())

    def update(self, *_):
        run = self.window.is_active() and self.allowed()
        if run and not self.timer:
            Pulse.on = True
            self.timer = GLib.timeout_add(50, self.step)
        elif not run:
            self.stop()

    def stop(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def step(self):
        def visit(w):
            if isinstance(w, Card):
                w.redraw_ring()
            elif isinstance(w, Gtk.Container) and w.get_mapped():
                w.forall(visit)
        visit(self.window.stack.get_visible_child())
        return True


class Wordmark(Gtk.DrawingArea):
    """ARCGLOW in the ember gradient of the theme's banner."""

    def __init__(self):
        super().__init__()
        self.layout = self.create_pango_layout("ARCGLOW")
        self.layout.set_font_description(Pango.FontDescription("Ubuntu Sans, Ubuntu, Sans Bold 21"))
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_letter_spacing_new(5 * Pango.SCALE))
        self.layout.set_attributes(attrs)
        self.w, self.h = self.layout.get_pixel_size()
        self.set_size_request(self.w + 4, self.h)
        self.set_valign(Gtk.Align.CENTER)
        self.get_accessible().set_name("ArcGlow")
        self.connect("draw", self.on_draw)

    def on_draw(self, _w, cr):
        cr.move_to(2, 0)
        PangoCairo.layout_path(cr, self.layout)
        cr.set_source_rgba(0, 0, 0, .7)
        cr.set_line_width(4)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke_preserve()
        g = cairo.LinearGradient(0, 0, self.w, 0)
        for at, c in ((0, "#e83c29"), (.5, "#f7702d"), (1, "#ff9a3c")):
            g.add_color_stop_rgb(at, *rgb(c))
        cr.set_source(g)
        cr.fill()
