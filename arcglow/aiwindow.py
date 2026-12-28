# SPDX-License-Identifier: GPL-2.0-or-later
"""The window that takes one device from "found" to direct control with a driver written by an AI."""
from gi.repository import Gdk, GLib, Gtk

from . import aidriver, aiwriter, catalog
from .gui import ROOT, box, combo
from .gui import label as plain_label
from .theme import Card

TOOLS = [("claude", "Claude Code on this PC"), ("command", "Another AI program on this PC"),
         ("paste", "Any AI chat, by copy and paste")]
ABOUT = {
    "claude": "Uses your own Claude account and counts toward its usage.",
    "command": "The command must read the request from its input and print the answer, for example: ollama run MODEL",
    "paste": "Works with any AI in your browser. You copy a request into the chat and paste the answer back here."}


def label(text="", *classes, wrap=False, **more):
    w = plain_label(text, *classes, wrap=wrap, **more)
    if wrap:
        w.set_width_chars(60)                    # or GTK makes room for the height of a much narrower text
    return w


class AiWindow(Gtk.Window):
    def __init__(self, app, name):
        super().__init__(title="Direct control with AI", transient_for=app, modal=False, default_width=600)
        self.get_style_context().add_class("mg-window")
        self.app, self.name, self.entry = app, name, catalog.get(name)
        self.ai = dict(app.state["config"].get("ai") or {"tool": "claude", "command": ""})
        self.job, self.timer, self.by, self.code = None, 0, "", ""
        self.body = box(spacing=14, card=True)
        self.add(self.body)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", lambda _w, e: e.keyval == Gdk.KEY_Escape and self.destroy())
        self.choose()
        self.show_all()

    # --- building blocks -----------------------------------------------------------
    def page(self, title, *parts):
        for c in self.body.get_children():
            c.destroy()
        self.body.pack_start(label(title.upper(), "mg-title"), False, False, 0)
        self.body.pack_start(label(self.name, "mg-head", wrap=True), False, False, 0)
        for p in parts:
            self.body.pack_start(p, isinstance(p, Gtk.ScrolledWindow), True, 0)
        self.body.show_all()
        self.resize(600, 1)                      # as high as this page needs

    def buttons(self, *items):
        row = box(vertical=False)
        for text, action in items:
            b = Gtk.Button(label=text)
            b.connect("clicked", lambda _b, action=action: action())
            row.pack_start(b, False, False, 0)
        return row

    def every(self, ms, check):
        """check() is called until it returns False"""
        if self.timer:
            GLib.source_remove(self.timer)

        def run():
            again = check()
            if not again and self.timer == mine[0]:
                self.timer = 0
            return again
        mine = [GLib.timeout_add(ms, run)]
        self.timer = mine[0]

    def on_destroy(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if self.job:
            self.job.cancel.set()
        self.app.call("ai_end")

    # --- step 1: which AI ------------------------------------------------------------
    def choose(self, problem=""):
        about, command = label("", "mg-dim", wrap=True), Gtk.Entry(text=self.ai["command"], placeholder_text="Command of your AI")
        command.get_accessible().set_name("Command of your AI")
        command.set_no_show_all(True)

        def pick(tool):
            self.ai["tool"] = tool
            missing = tool == "claude" and not aiwriter.claude()
            about.set_text("Claude Code is not installed on this PC. Choose another way, or install it from claude.com/claude-code."
                           if missing else ABOUT[tool])
            command.set_visible(tool == "command")
        parts = [label("An AI writes a driver for this one device, so that ArcGlow controls its lights without OpenRGB. "
                       "It is checked first, then you try it, and it is only kept if you say so.", wrap=True)]
        if problem:
            parts.append(label(problem, "mg-warn", wrap=True))
        parts += [combo(TOOLS, self.ai["tool"], pick), command, about,
                  label("The AI gets the device's name, its USB details and OpenRGB's public code for it, which ArcGlow "
                        "downloads from gitlab.com. Nothing else about you or your PC is added.", "mg-dim", wrap=True),
                  label("The driver can only reach this device, and never your files or the network. Still, no check can rule "
                        "out that a wrong command upsets the device itself. ArcGlow can't promise that it is safe.", "mg-warn", wrap=True),
                  self.buttons(("Write the driver", lambda: self.write(command.get_text())), ("Cancel", self.destroy))]
        self.page("Direct control with AI", *parts)
        pick(self.ai["tool"])

    # --- step 2: writing -----------------------------------------------------------------
    def write(self, command, code="", problem=""):
        self.ai["command"] = command.strip()
        self.app.patch({"ai": dict(self.ai)})
        self.app.call("ai_end")
        self.by = {"claude": "Claude", "paste": "an AI chat"}.get(self.ai["tool"]) or self.ai["command"].split(" ")[0] or "an AI"
        self.job = aiwriter.Job(self.entry, self.ai, code, problem)
        self.job.start()
        spin, text = Gtk.Spinner(active=True), label("", wrap=True)
        self.page("Writing the driver", box(spin, text, vertical=False),
                  label("This can take a few minutes. Nothing is sent to your device yet.", "mg-dim", wrap=True),
                  self.buttons(("Cancel", self.destroy)))

        def check():
            text.set_text(self.job.text)
            if self.job.phase == "running":
                return True
            if self.job.phase == "paste":
                self.paste()
            elif self.job.phase == "done":
                self.ready()
            else:
                self.choose(self.job.text)
            return False
        self.every(250, check)

    def paste(self, problem=""):
        view = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.CHAR)
        view.get_accessible().set_name("The AI's answer")
        hold = Gtk.ScrolledWindow()
        hold.set_size_request(-1, 220)
        hold.add(view)
        done = label("", "mg-ok")

        def copy():
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.job.request, -1)
            done.set_text(f"Copied ({len(self.job.request) // 1000 + 1},000 characters)")

        def check():
            b = view.get_buffer()
            answer = b.get_text(*b.get_bounds(), False)
            try:
                wrong = self.job.check(answer)
            except ValueError as e:
                return done.set_text(str(e))
            if not wrong:
                return self.ready()
            self.job.request = aiwriter.request(self.entry, self.job.nodes, self.job.files, self.job.code, wrong)
            self.paste(wrong)
        first = [label("The check found a problem: " + problem, "mg-warn", wrap=True),
                 label("Copy the new request. It tells the AI what to correct.", wrap=True)] if problem else \
            [label("1. Copy the request and paste it into your AI chat. Use a capable model: the request is long.", wrap=True)]
        self.page("Copy and paste", *first, self.buttons(("Copy the request", copy)), done,
                  label("Then paste the AI's whole answer here:" if problem else "2. Paste the AI's whole answer here:"), hold,
                  self.buttons(("Check the answer", check), ("Cancel", self.destroy)))

    # --- step 3: trying -------------------------------------------------------------------
    def ready(self):
        self.code = self.job.code
        lights = ", ".join(f"{n} ({c})" for n, c in self.job.result["zones"])
        self.page("Ready to try", label("The driver passed the checks. Nothing has been sent to your device yet.", "mg-ok", wrap=True),
                  label(f"Lights: {lights}", "mg-dim", wrap=True),
                  label("The try-out takes about 20 seconds. All lights of the device turn red, green, blue and white, "
                        "and then show a rainbow.", wrap=True),
                  self.buttons(("Try it on my device", self.try_it), ("Show the code", self.show_code), ("Cancel", self.destroy)))

    def show_code(self):
        show_code(self, self.code)

    def try_it(self):
        if self.app.call("ai_try", name=self.name, code=self.code) is None:
            return self.failed("The try-out could not be started.")
        color = label("", "mg-head")
        self.page("Trying it out", box(label("The device should now be:"), color, vertical=False),
                  self.buttons(("Stop", lambda: self.app.call("ai_end"))))

        def check():
            t = self.app.call("ai_trial")
            if t and t["phase"] == "running":
                color.set_text(t["text"].upper())
                return True
            phase = t["phase"] if t else "error"
            if phase == "done":
                self.judge()
            elif phase == "setup":
                self.setup()
            else:
                self.failed("You stopped the try-out." if phase == "none" else t["text"] if t else "ArcGlow's service stopped.")
            return False
        self.every(250, check)

    def setup(self):
        node = aidriver.nodes_of(self.entry)[:1]
        ids = f"{node[0].vid:04x}:{node[0].pid:04x}" if node else "VVVV:PPPP"
        self.page("One more step", label("Linux doesn't let ArcGlow use this device yet. Run this once in a terminal:", wrap=True),
                  label(f"sudo '{ROOT}/setup-hardware.sh' --device {ids}", "mg-head", wrap=True, selectable=True),
                  self.buttons(("Try it on my device", self.try_it), ("Cancel", self.destroy)))

    def failed(self, problem):
        self.ask_again("That didn't work", label(problem, "mg-warn", wrap=True), problem)

    def judge(self):
        self.ask_again("Did it look right?", label("Did all lights turn red, green, blue and white, and then show a rainbow?", wrap=True),
                       "", ("Yes, keep it", self.keep))

    def ask_again(self, title, text, problem, *more):
        what = Gtk.Entry(hexpand=True, placeholder_text="What did you see? For example: red and blue are swapped")
        what.get_accessible().set_name("What did you see?")

        def again():
            seen = what.get_text().strip()
            if not (seen or problem):
                return what.grab_focus()
            self.write(self.ai["command"], self.code, "\n".join(filter(None, (
                f"On the real device: {problem}" if problem else "",
                f"The user tried it on the real device with red, green, blue, white and a rainbow and saw: {seen}" if seen else ""))))
        self.page(title, text, what, self.buttons(*more, ("Let the AI correct it", again), ("Show the code", self.show_code),
                                                  ("Discard", self.destroy)))

    def keep(self):
        if self.app.call("ai_keep", by=self.by) is None:
            return self.failed("The driver could not be kept.")
        self.page("Direct control is on", label("ArcGlow now controls this device itself. You'll find its lights on the Lighting page, "
                                                "and you can remove the driver on the Settings page.", "mg-ok", wrap=True),
                  self.buttons(("Close", self.destroy)))
        GLib.timeout_add(1200, self.app.reload)


def show_code(parent, code):
    w = Gtk.Window(title="Driver", transient_for=parent, default_width=720, default_height=560)
    w.get_style_context().add_class("mg-window")
    view = Gtk.TextView(monospace=True, editable=False, left_margin=12, top_margin=12)
    view.get_buffer().set_text(code)
    hold = Gtk.ScrolledWindow()
    hold.add(view)
    card = Card(orientation=Gtk.Orientation.VERTICAL)
    card.pack_start(hold, True, True, 0)
    w.add(card)
    w.show_all()
