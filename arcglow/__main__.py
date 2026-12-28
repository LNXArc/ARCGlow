# SPDX-License-Identifier: GPL-2.0-or-later
import argparse
import sys

from . import __version__
from .effects import EFFECTS


def main():
    ap = argparse.ArgumentParser(prog="arcglow", description="RGB, cooler screen and fan control.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("gui", help="open the window (default)")
    sub.add_parser("daemon", help="run the background service")
    sub.add_parser("status", help="show devices and sensors")
    p = sub.add_parser("effect", help="set the effect for everything in sync")
    p.add_argument("type", choices=[e for e in EFFECTS if e != "builtin"])
    p.add_argument("colors", nargs="*", metavar="RRGGBB")
    p.add_argument("--speed", type=int)
    p = sub.add_parser("brightness", help="set overall brightness")
    p.add_argument("percent", type=int)
    sub.add_parser("on", help="turn the lights on")
    sub.add_parser("off", help="turn the lights and screen off")
    p = sub.add_parser("profile", help="load a saved profile")
    p.add_argument("name")
    args = ap.parse_args()

    if args.cmd == "daemon":
        from .daemon import main as run
        return run()
    if args.cmd in (None, "gui"):
        from .gui import main as run
        return run()

    from .daemon import Client
    try:
        c = Client()
    except OSError:
        sys.exit("The ArcGlow service is not running. Start it with: systemctl --user start arcglow")
    try:
        if args.cmd == "status":
            s = c.call("state")
            for d in s["devices"]:
                print(f"{d['name']}: {d['status']}" + (f" - {d['message']}" if d["message"] else ""))
                for z in d["zones"]:
                    print(f"    {z['id']:<20} {z['name']} ({z['count']} LEDs)")
            for k, v in s["cooling"].items():
                print(f"{v['name']}: {v['rpm'] or '--'} RPM")
            for k, v in s["sensors"].items():
                print(f"{k}: {v:.1f}")
        elif args.cmd == "effect":
            e = {"type": args.type}
            if args.colors:
                e["colors"] = ["#" + x.lstrip("#") for x in args.colors]
            if args.speed is not None:
                e["speed"] = args.speed
            c.call("patch", patch={"power": True, "effect": e})
        elif args.cmd == "brightness":
            c.call("patch", patch={"brightness": args.percent})
        elif args.cmd in ("on", "off"):
            c.call("patch", patch={"power": args.cmd == "on"})
        elif args.cmd == "profile":
            c.call("load_profile", name=args.name)
    except (ValueError, OSError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
