# SPDX-License-Identifier: GPL-2.0-or-later
"""The icon in the system tray, and minimizing the window to it. Uses XApp, which is part of Linux Mint."""
import ctypes
import os

import gi
from gi.repository import Gdk, GLib, Gtk

try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp
except (ImportError, ValueError):                # another desktop: the window minimizes as usual
    XApp = None

ICON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "arcglow.svg")


def showing_desktop():
    """True while "Show desktop" is what hides the windows. They come back by themselves."""
    try:                                         # Gdk.property_get can't be used from Python
        x = ctypes.CDLL("libX11.so.6")
    except OSError:
        return False
    word, pointer = ctypes.c_ulong, ctypes.c_void_p
    x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = pointer, [ctypes.c_char_p]
    x.XDefaultRootWindow.restype, x.XDefaultRootWindow.argtypes = word, [pointer]
    x.XInternAtom.restype, x.XInternAtom.argtypes = word, [pointer, ctypes.c_char_p, ctypes.c_int]
    x.XGetWindowProperty.argtypes = [pointer, word, word, ctypes.c_long, ctypes.c_long, ctypes.c_int, word] + [pointer] * 5
    x.XFree.argtypes = x.XCloseDisplay.argtypes = [pointer]
    display = x.XOpenDisplay(None)
    if not display:
        return False
    try:
        kind, size, count, rest = word(), ctypes.c_int(), word(), word()
        data = ctypes.POINTER(word)()
        x.XGetWindowProperty(display, x.XDefaultRootWindow(display), x.XInternAtom(display, b"_NET_SHOWING_DESKTOP", 0),
                             0, 1, 0, 0, *(ctypes.addressof(v) for v in (kind, size, count, rest, data)))
        if not data:
            return False
        on = bool(count.value and size.value == 32 and data[0])
        x.XFree(data)
        return on
    finally:
        x.XCloseDisplay(display)


class Tray:
    def __init__(self, window):
        self.window, self.icon = window, None
        self.maximized, self.back = False, None  # back: the size to return to from maximized
        self.normal, self.noting = None, 0       # place and size while not maximized
        self.menu = Gtk.Menu()
        window.connect("window-state-event", self.on_state)
        window.connect("configure-event", self.on_configure)
        window.connect("destroy", lambda *_: self.enable(False))

    def enable(self, on):
        if on and XApp and not self.icon:
            self.icon = XApp.StatusIcon()
            self.icon.set_name("arcglow")
            self.icon.set_icon_name(ICON)
            self.icon.set_tooltip_text("ArcGlow")
            self.icon.set_secondary_menu(self.menu)
            self.icon.connect("activate", lambda _i, button, _t: button == 1 and self.toggle())
            self.icon.connect("button-press-event", lambda _i, _x, _y, button, *_: button == 3 and self.fill())
            self.fill()
        if self.icon:
            self.icon.set_visible(on)
            if not on:
                self.icon = None

    def usable(self):
        """Only hide the window when there is an icon to bring it back with."""
        return bool(self.icon) and XApp.StatusIcon.any_monitors()

    def on_state(self, _w, event):
        iconified = Gdk.WindowState.ICONIFIED
        if event.changed_mask & iconified and event.new_window_state & iconified:
            GLib.timeout_add(200, self.hide_if_minimized)
        maximized = Gdk.WindowState.MAXIMIZED
        if self.back and event.changed_mask & maximized and not event.new_window_state & maximized:
            size, self.back = self.back, None    # hiding a maximized window makes it lose a few pixels
            GLib.idle_add(lambda: self.window.resize(*size))
        return False

    def hide_if_minimized(self):
        w = self.window.get_window()
        if w and w.get_state() & Gdk.WindowState.ICONIFIED and self.usable() and not showing_desktop():
            self.hide()
        return False

    def on_configure(self, *_):
        if not self.noting:                      # wait until moving, resizing or maximizing is over
            self.noting = GLib.timeout_add(300, self.note_place)
        return False

    def note_place(self):
        self.noting = 0
        w = self.window.get_window()
        if w and self.window.get_visible() and not w.get_state() & (Gdk.WindowState.ICONIFIED | Gdk.WindowState.MAXIMIZED):
            self.normal = self.window.get_position(), self.window.get_size()
        return False

    def hide(self):
        if self.window.get_visible():
            self.maximized = self.window.is_maximized()
            self.note_place()
            self.window.hide()
        return False

    def show(self):
        w = self.window
        if not w.get_visible():
            w.deiconify()                        # or it would come back minimized
            w.unmaximize()                       # so that it still knows its normal size afterwards
            if self.normal:
                w.move(*self.normal[0])
                w.resize(*self.normal[1])
            w.show()
            if self.maximized:
                w.maximize()
                GLib.timeout_add(500, self.remember, self.normal and self.normal[1])
            w.woke()
        w.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)

    def remember(self, size):
        self.back = size if self.window.is_maximized() else None
        return False

    def toggle(self):
        if self.window.get_visible() and self.window.is_active():
            self.hide()
        else:
            self.show()

    def fill(self):
        w = self.window
        for item in self.menu.get_children():
            self.menu.remove(item)
        state = w.fresh_state()
        self.add("Open ArcGlow", self.show)
        if state:
            self.menu.append(Gtk.SeparatorMenuItem())
            lights = Gtk.CheckMenuItem(label="Lights on", active=state["config"]["power"])
            lights.connect("toggled", lambda i: w.set_power(i.get_active()))
            self.menu.append(lights)
            if state["profiles"]:
                sub = Gtk.Menu()
                for name in state["profiles"]:
                    item = Gtk.MenuItem(label=name)
                    item.connect("activate", lambda _i, name=name: w.profile("load_profile", name))
                    sub.append(item)
                top = Gtk.MenuItem(label="Profiles")
                top.set_submenu(sub)
                self.menu.append(top)
        self.menu.append(Gtk.SeparatorMenuItem())
        self.add("Close window (lights keep running)", w.close_for_good)
        self.menu.show_all()

    def add(self, text, action):
        item = Gtk.MenuItem(label=text)
        item.connect("activate", lambda *_: action())
        self.menu.append(item)
