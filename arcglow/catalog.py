# SPDX-License-Identifier: GPL-2.0-or-later
"""The list of known hardware: what each entry is, and whether it is in this PC. Only reads."""
import functools
import glob
import json
import os
import re

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "catalog.json")
KINDS = {"motherboard": "Motherboards", "memory": "Memory", "gpu": "Graphics cards", "fan": "Fans and fan hubs",
         "cooler": "Liquid coolers (AIO)", "strip": "Lights and LED strips", "case": "Cases and complete PCs",
         "keyboard": "Keyboards and laptops", "mouse": "Mice", "mousemat": "Mouse pads and docks",
         "headset": "Headsets and stands", "monitor": "Monitors", "audio": "Speakers and microphones",
         "gamepad": "Game controllers", "storage": "Drives", "other": "Other"}
# The versions of OpenRGB in which an entry can first appear.
SINCE = {"0.9": (0, 9), "1.0": (1, 0), "1.1": (1, 1), "next": (1, 2)}


@functools.lru_cache(None)
def _data():
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def entries():
    return _data()["entries"]


def known_detectors():
    """The name of every detector in any version of OpenRGB. One that isn't told "off" is on."""
    return set(_data()["known"])


@functools.lru_cache(None)
def _by_name():
    return {e["name"]: e for e in entries()}


def get(name):
    return _by_name().get(name)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def board(root="/sys"):
    """-> (maker, model) of the motherboard"""
    d = root + "/class/dmi/id/"
    return _read(d + "board_vendor"), re.sub(r"-CF\d?$", "", _read(d + "board_name"))


def connected_ids(root="/sys"):
    """USB devices as "vvvv:pppp" and cards as "vvvv:pppp:ssss:ssss", from what the kernel already knows."""
    out = set()
    for d in glob.glob(root + "/bus/usb/devices/*"):
        ids = _read(d + "/idVendor"), _read(d + "/idProduct")
        if all(ids):
            out.add(":".join(ids).lower())
    for d in glob.glob(root + "/bus/hid/devices/*"):               # adds the ones on Bluetooth
        m = re.match(r"\w{4}:(\w{4}):(\w{4})\.", os.path.basename(d))
        if m:
            out.add(f"{m[1]}:{m[2]}".lower())
    for d in glob.glob(root + "/bus/pci/devices/*"):
        ids = [_read(f"{d}/{n}")[2:] for n in ("vendor", "device", "subsystem_vendor", "subsystem_device")]
        if all(ids):
            out.add(":".join(ids).lower())
    return out


def fits_board(entry, this_board):
    """False for a motherboard that is certainly not the one in this PC."""
    if "board" not in entry:
        return True
    return re.sub(r"-CF\d?$", "", entry["board"]).lower() == this_board[1].lower()


def is_connected(entry, ids, this_board):
    """True, False, or None when it can't be told from here (memory, network lights, older boards)."""
    if "board" in entry:
        return fits_board(entry, this_board) and (not entry.get("ids") or bool(ids & set(entry["ids"])))
    return bool(ids & set(entry["ids"])) if entry.get("ids") else None


def find(ids, this_board):
    """Names of everything in the list that is certainly in this PC."""
    found = [e for e in entries() if is_connected(e, ids, this_board)]
    if any("board" in e for e in found):                           # the exact board is better than its family
        found = [e for e in found if e["kind"] != "motherboard" or "board" in e]
    return [e["name"] for e in found]


def native_entry(key, info, this_board):
    """The entry that stands for hardware one of ArcGlow's own drivers is running."""
    mine = [e for e in entries() if e.get("native") == key]
    if key == "corsair":
        mine = [e for e in mine if e["name"].endswith(info.get("model") or "?")]
    if key == "gigabyte" and not any(fits_board(e, this_board) for e in mine):
        return None
    return mine[0]["name"] if mine else None
