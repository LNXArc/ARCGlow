# SPDX-License-Identifier: GPL-2.0-or-later
import copy
import json
import os
import re

from .devices.base import as_rgb
from .effects import normalize
from .sensors import Sensors

DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "arcglow")
DEFAULT = {
    "power": True,
    "tray": True,                           # minimize the window to the system tray
    "brightness": 100,
    "deep": True,                           # match the LEDs to colors as a screen shows them
    "effect": {"type": "rainbow"},          # used by every zone that is in sync
    "zones": {},                            # id: {"sync": bool, "effect": {...}}
    "unihub": {"fans": [None] * 4},         # None = detect
    "trim": {},                             # "unihub.PORT/FAN" or a zone id: [red, green, blue] in percent
    "gigabyte": {"argb": [0, 0, 0]},
    "lcd": {"mode": "dashboard", "layout": "rings", "brightness": 80, "rotation": 0,
            "metrics": ["coolant", "cpu_temp", "gpu_temp"], "accent": "#3fc3e0",
            "accent2": "#f7702d", "background": "#050a0e", "clock24": True,
            "path": "", "fit": "cover", "overlay": False, "theme": "arclight"},
    "cooling": {},                          # channel: see clean_channel()
    "hardware": {"off": [],                 # ArcGlow's own drivers that are switched off
                 "added": [],               # names from the catalog
                 "leds": {}},               # OpenRGB zone: number of LEDs, for headers that can't tell
    "ai": {"tool": "claude", "command": ""},        # who writes drivers: "claude", "command" or "paste"
}
NATIVE = ("unihub", "gigabyte", "corsair", "hydroshift", "gpu", "keyboard", "mouse")
SCREENS = {"arclight": ("Arclight", 4), "cyberpunk": ("Cyberpunk", 4), "neuromancer": ("Neuromancer", 4),
           "horizon": ("Event Horizon", 4), "aurora": ("Aurora", 3)}       # name, number of readings
TRIM_MIN = 0
TRIM_KEY = r"unihub\.[0-3]/[0-5]|gigabyte\.\w+|corsair\.[0-9a-f]{2}|hydroshift\.ring|gpu\.light" \
    r"|keyboard\.\w+|mouse\.strip" \
    r"|openrgb\.[0-9a-f]{6}-\d+/\d+|ai\.[a-z0-9-]+\.\w+"
CHANNEL = {"mode": "leave", "percent": 50, "sensor": "cpu_temp",
           "points": [[30, 30], [50, 40], [65, 60], [80, 100]]}


def merge(base, patch):
    out = copy.deepcopy(base)
    for k, v in patch.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) \
            else copy.deepcopy(v)
    return out


def _num(value, lo, hi, default):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _choice(value, options, default):
    return value if value in options else default


def _color(value, default):
    try:
        return "#%02x%02x%02x" % as_rgb(value)
    except (ValueError, AttributeError):
        return default


def clean_channel(ch):
    ch = {**CHANNEL, **(ch if isinstance(ch, dict) else {})}
    points = []
    for p in ch["points"] if isinstance(ch["points"], list) else []:
        try:
            points.append([_num(p[0], 0, 110, 50), _num(p[1], 0, 100, 100)])
        except (TypeError, IndexError):
            pass
    return {"mode": _choice(ch["mode"], ("leave", "fixed", "curve"), "leave"),
            "percent": _num(ch["percent"], 0, 100, 50),
            "sensor": _choice(ch["sensor"], ("cpu_temp", "gpu_temp", "coolant"), "cpu_temp"),
            "points": sorted(points)[:8] or copy.deepcopy(CHANNEL["points"])}


def clean(cfg):
    """Return a complete config in which every value is valid."""
    cfg = merge(DEFAULT, cfg if isinstance(cfg, dict) else {})
    for key in ("effect", "zones", "unihub", "trim", "gigabyte", "lcd", "cooling", "hardware", "ai"):
        if not isinstance(cfg[key], dict):
            cfg[key] = copy.deepcopy(DEFAULT[key])
    out = {"power": bool(cfg["power"]), "deep": bool(cfg["deep"]), "tray": bool(cfg["tray"]),
           "brightness": _num(cfg["brightness"], 0, 100, 100),
           "effect": normalize(cfg["effect"])}
    if out["effect"]["type"] == "builtin":          # only makes sense for a single device
        out["effect"]["type"] = "rainbow"
    out["zones"] = {str(k): {"sync": bool(z.get("sync", True)), "effect": normalize(z.get("effect"))}
                    for k, z in cfg["zones"].items() if isinstance(z, dict)}
    fans = cfg["unihub"].get("fans") if isinstance(cfg["unihub"].get("fans"), list) else []
    out["unihub"] = {"fans": [None if n is None else _num(n, 0, 6, None)
                              for n in (fans + [None] * 4)[:4]]}
    trim = {str(k): [_num(v, TRIM_MIN, 100, 100) for v in t] for k, t in cfg["trim"].items()
            if re.fullmatch(TRIM_KEY, str(k)) and isinstance(t, list) and len(t) == 3}
    out["trim"] = {k: t for k, t in trim.items() if t != [100] * 3}
    argb = cfg["gigabyte"].get("argb") if isinstance(cfg["gigabyte"].get("argb"), list) else []
    out["gigabyte"] = {"argb": [_num(n, 0, 256, 0) for n in (argb + [0] * 3)[:3]]}
    lcd, d = cfg["lcd"], DEFAULT["lcd"]
    metrics = lcd["metrics"] if isinstance(lcd["metrics"], list) else d["metrics"]
    out["lcd"] = {
        "mode": _choice(lcd["mode"], ("dashboard", "theme", "clock", "media", "builtin"), "dashboard"),
        "theme": _choice(lcd["theme"], tuple(SCREENS), "arclight"),
        "layout": _choice(lcd["layout"], ("rings", "single", "list"), "rings"),
        "brightness": _num(lcd["brightness"], 0, 100, 80),
        "rotation": _choice(lcd["rotation"], (0, 90, 180, 270), 0),
        "metrics": [m for m in metrics if m in Sensors.LABELS][:4],
        "clock24": bool(lcd["clock24"]), "overlay": bool(lcd["overlay"]),
        "path": str(lcd["path"] or ""), "fit": _choice(lcd["fit"], ("cover", "contain"), "cover"),
        **{k: _color(lcd[k], d[k]) for k in ("accent", "accent2", "background")}}
    out["cooling"] = {str(k): clean_channel(v) for k, v in cfg["cooling"].items()}
    hw = {**DEFAULT["hardware"], **cfg["hardware"]}
    off, added, leds = (hw[k] if isinstance(hw[k], t) else t() for k, t in (("off", list), ("added", list), ("leds", dict)))
    out["hardware"] = {"off": [k for k in NATIVE if k in off]
                       + sorted({k for k in off if isinstance(k, str) and re.fullmatch(r"ai\.[a-z0-9-]{1,60}", k)}),
                       "added": list(dict.fromkeys(n for n in added if isinstance(n, str) and len(n) < 200))[:200],
                       "leds": {str(k): _num(v, 0, 2000, 0) for k, v in leds.items()
                                if re.fullmatch(r"openrgb\.[0-9a-f]{6}-\d+/\d+", str(k))}}
    out["ai"] = {"tool": _choice(cfg["ai"]["tool"], ("claude", "command", "paste"), "claude"),
                 "command": str(cfg["ai"]["command"] or "")[:300]}
    return out


def _write(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load():
    return clean(_read(os.path.join(DIR, "config.json")))


def save(cfg):
    _write(os.path.join(DIR, "config.json"), cfg)


# --- profiles: lighting and screen only; never fan speeds or hardware layout ---
PROFILE_KEYS = ("power", "brightness", "effect", "zones", "lcd")


def _profile_path(name):
    name = name.strip()
    if not re.fullmatch(r"[\w][\w .-]{0,39}", name):
        raise ValueError("use letters, digits, spaces, dots or dashes (up to 40)")
    return os.path.join(DIR, "profiles", name + ".json")


def profiles():
    try:
        return sorted(f[:-5] for f in os.listdir(os.path.join(DIR, "profiles")) if f.endswith(".json"))
    except OSError:
        return []


def save_profile(name, cfg):
    _write(_profile_path(name), {k: cfg[k] for k in PROFILE_KEYS})


def load_profile(name, cfg):
    path = _profile_path(name)
    if not os.path.exists(path):
        raise ValueError(f"there is no profile called {name}")
    data = _read(path)
    return clean({**cfg, **{k: data[k] for k in PROFILE_KEYS if k in data}})


def delete_profile(name):
    os.unlink(_profile_path(name))
