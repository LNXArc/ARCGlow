#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Builds data/catalog.json from what OpenRGB publishes. Only needed to refresh the catalog.

    python3 -I tools/make_catalog.py DEVICES.csv SOURCES OUTPUT

DEVICES.csv  https://openrgb.org/data/supported_devices_pipeline.csv
SOURCES      a folder with one folder per version, oldest first by the names in VERSIONS. Each holds
             OpenRGB's "Controllers" folder and pci_ids.h.

    python3 -I tools/make_catalog.py --sources SOURCES CATALOG

only notes in an existing catalog where OpenRGB's code for each USB device is.
"""
import collections
import csv
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from arcglow import aiwriter  # noqa: E402

CODE = {}                                        # files by "src", see usable()
VERSIONS = ["0.9", "1.0", "1.1", "next"]         # "0.9" is the October 2025 code that Linux Mint packages
ANY = "any"

# name, category, driver, ids. ArcGlow's own drivers, for hardware OpenRGB doesn't know (yet).
OWN = [("Lian Li HydroShift LCD RGB", "Lian Li", "cooler", "hydroshift", ["0416:7399"], []),
       ("GALAX / KFA2 GeForce RTX 4070 Ti", "GALAX / KFA2", "gpu", "gpu", [], ["10de:2782:10de:17af"])]
# In OpenRGB's code but not in its list, because one detector takes every Logitech HID++ 2.0 product.
EXTRA = [("Logitech G915 X", "keyboard", ["046d:c359"], "Logitech HID++ 2.0"),
         ("Logitech PRO X RAPID", "keyboard", ["046d:c35b"], "Logitech HID++ 2.0")]
# Entries that a driver of ArcGlow covers as well: name -> driver
NATIVE = {"Lian Li Uni Hub - AL V2": "unihub", "Gigabyte B650E AORUS STEALTH ICE": "gigabyte",
          "Corsair Dominator Platinum RGB DDR4": "corsair", "Corsair Dominator Platinum RGB DDR5": "corsair",
          "Corsair Dominator Titanium RGB DDR5": "corsair", "Logitech G502 X Plus": "mouse", "Logitech G915 X": "keyboard"}
# Headings that nothing in the list or in the name gives away.
KIND = {"gpu": ["NVIDIA card"], "mouse": ["Cooler Master MM531", "Corsair Dark Core",
                  "Corsair Harpoon", "Corsair Ironclaw", "Corsair Katar", "Corsair M55", "Corsair M65", "Corsair M75", "Endorfy Omnis", "Genesis Xenon 200", "Glorious Model", "Marsback M1", "Logitech G502 X",
                  "MSI Clutch GM11", "Roccat Burst", "Roccat Ko", "SteelSeries Rival", "SteelSeries Sensei", "ZET Fury"],
        "keyboard": ["Acer Nitro", "ASUS Aura Core", "ASUS TUF laptop", "Cooler Master CK", "Cooler Master MK", "Corsair Strafe",
                     "FL ESPORTS", "GaiZhongGai 1", "GaiZhongGai 2", "GaiZhongGai 4", "GaiZhongGai 6", "Gigabyte Aorus 1",
                     "Motospeed V70", "MSI laptop", "OKS Optical", "QMK keyboard", "Raspberry Pi 500", "Roccat Vulcan",
                     "Skyloong", "Turtle Beach Command", "YMDK", "CLEVO Lightbar", "Ionico", "MSI GE68HX Lightbar"],
        "headset": ["Logitech G522", "Razer Kraken"], "strip": ["GaiZhongGai", "LightSalt", "Razer Chroma Mug"],
        "motherboard": ["NZXT B650E"], "case": ["HP Omen 30L", "Lian Li O11", "Valve Steam", "Razer Chroma PC Case"],
        "fan": ["Corsair Commander Core", "HYTE Nexus"], "mousemat": ["Razer Mouse Dock", "Razer Charging Pad"],
        "other": ["Lego", "Linux LED", "HID LampArray", "Razer Mouse Bungee", "Skydimo SK0902", "Razer Core"]}
# Better names for detectors that cover a whole family.
LABELS = {"Corsair DRAM": "Corsair RGB memory (other models)", "Corsair Dominator Platinum": "Corsair RGB memory (other models)",
          "Corsair Vengeance Pro": "Corsair Vengeance RGB Pro DDR4", "Corsair Vengeance RGB DRAM": "Corsair Vengeance RGB (first DDR4 kits)",
          "HYTE Nexus": "HYTE THICC Q60", "Kingston Fury DDR4 DRAM": "Kingston Fury RGB memory DDR4",
          "Kingston Fury DDR5 DRAM": "Kingston Fury RGB memory DDR5", "Patriot Viper": "Patriot Viper RGB memory",
          "Patriot Viper Steel": "Patriot Viper Steel RGB memory", "T-Force Xtreem DDR4 DRAM": "T-Force Xtreem ARGB memory DDR4",
          "Nvidia NvAPI Illumination": "NVIDIA card with NVIDIA's own lighting control (other models)",
          "Lego Dimensions Toypad Base": "Lego Dimensions Toy Pad", "Logitech Lightspeed Receiver": "Logitech Lightspeed receiver",
          "ENE SMBus DRAM": "G.Skill, GeIL, T-Force, ADATA and other memory with ENE lighting",
          "ASUS Aura SMBus Motherboard": "ASUS motherboard with Aura (older, SMBus)",
          "ASUS Aura Motherboard": "ASUS motherboard with Aura (USB)",
          "ASUS Aura Addressable": "ASUS motherboard ARGB headers (USB)",
          "ASRock Motherboard SMBus Controllers": "ASRock motherboard with ASR RGB or Polychrome (SMBus)",
          "ASRock Polychrome USB": "ASRock motherboard with Polychrome (USB)",
          "EVGA Motherboard SMBus Controllers": "EVGA motherboard with ACX 30 lighting",
          "MSI Mystic Light SMBus": "MSI motherboard with Mystic Light (older, SMBus)",
          "MSI-RGB": "MSI motherboard with NCT6795D lighting (MSI-RGB)",
          "MSI Function LED Super-IO": "MSI motherboard with Function LED",
          "MSI Mystic Light Common": "MSI motherboard with Mystic Light (USB, common)",
          "MSI Mystic Light X870": "MSI X870 motherboard with Mystic Light (USB)",
          "Gigabyte RGB Fusion": "Gigabyte motherboard with RGB Fusion 1 (SMBus)",
          "Gigabyte RGB": "Gigabyte motherboard with Super I/O lighting",
          "Gigabyte RGB Fusion 2 USB": "Gigabyte motherboard with RGB Fusion 2 (USB, other models)",
          "Gigabyte RGB Fusion 2 SMBus": "Gigabyte motherboard with RGB Fusion 2 (SMBus, other models)",
          "Gigabyte RGB Fusion 2 DRAM": "Gigabyte AORUS RGB memory", "Lenovo": "Lenovo motherboard",
          "HyperX DRAM": "HyperX Predator and Fury RGB memory", "Crucial Ballistix": "Crucial Ballistix RGB memory",
          "KasaSmart": "TP-Link Kasa smart light", "LIFX": "LIFX light", "Yeelight": "Yeelight light",
          "Govee": "Govee light", "Nanoleaf": "Nanoleaf light", "Espurna": "Espurna light", "DMX": "DMX lighting",
          "E1.31": "E1.31 (sACN) lighting", "DDP": "DDP (WLED and others) lighting",
          "ElgatoKeyLight": "Elgato Key Light", "LED Strip": "Serial LED strip (Adalight, TPM2 and others)",
          "FanBus": "FanBus fans", "Linux LED": "Linux LED (/sys/class/leds)",
          "Faustus": "ASUS TUF laptop keyboard (Faustus)", "ASUS TUF Laptop": "ASUS TUF laptop keyboard",
          "QMK OpenRGB Devices": "QMK keyboard (OpenRGB protocol)", "QMK VialRGB Devices": "QMK keyboard (VialRGB)",
          "Logitech HID++ 2.0": "Logitech HID++ 2.0 device", "HID LampArray Device": "HID LampArray device",
          "AcerNitroHidKeyboardController": "Acer Nitro laptop keyboard",
          "Arctic RGB controller": "Arctic RGB controller", "RTL9209": "Realtek RTL9209 ARGB controller",
          "RTL9201": "SSD enclosure with Realtek RTL9201", "RTL9210": "SSD enclosure with Realtek RTL9210",
          "RTL9220": "SSD enclosure with Realtek RTL9220", "JPU ELITE": "DeepRGB JPU ELITE",
          "NEEDMAX 10 ELITE": "DeepRGB NEEDMAX 10 ELITE"}
# These do nothing until their address or port is entered in OpenRGB itself.
SETUP = {"KasaSmart", "LIFX", "Yeelight", "Govee", "Nanoleaf", "Espurna", "DMX", "E1.31", "DDP", "ElgatoKeyLight",
         "Elgato Light Strip", "LED Strip", "FanBus", "Linux LED", "Philips Hue", "Philips Wiz",
         "QMK OpenRGB Devices"}
SKIP = {"Debug Controllers", "Unknown", "name", "", "HP Omen 4-Zone Laptop Keyboard"}   # not hardware, or Windows only
NVAPI = "Nvidia NvAPI Illumination"
# The October 2025 version has to be told which Corsair kit it is, by the start of the part number.
CORSAIR_CODES = {"Corsair Dominator Platinum RGB DDR4": "CMT", "Corsair Dominator Platinum RGB DDR5": "CMT",
                 "Corsair Dominator Titanium RGB DDR5": "CMP", "Corsair Vengeance RGB Pro SL DDR4": "CMH",
                 "Corsair Vengeance RGB DDR5": "CMH", "Corsair Vengeance RGB RS DDR4": "CMG"}
VARIANT = re.compile(r"\s*\((?:PID 0x\w+|wired|wireless|bluetooth|dongle|usb|usb cable|usb-c|receiver(?: \d)?|"
                     r"2\.4 ?ghz|wired 2|xbox|classic|none|stm32|arm|legacy|vendor)\)$|\s+(?:2\.4 ?ghz|USB)$", re.I)
BRANDS = ["Cooler Master", "Lian Li", "Das Keyboard", "Red Square", "Turtle Beach", "MadCatz", "Fractal Design",
          "Dream Cheeky", "FL ESPORTS", "Raspberry Pi", "GALAX / KFA2", "HP Omen", "Philips", "TP-Link", "Logitech",
          "ThunderX3", "T-Force", "Elgato", "Mountain", "Red Dragon"]
BRAND_NAMES = {"Asus": "ASUS", "iGame": "Colorful", "Aorus": "Gigabyte", "SteelSeries": "SteelSeries",
               "G.Skill,": "G.Skill and others", "QMK": "QMK", "SSD": "Realtek", "Serial": "Generic", "Linux": "Generic",
               "HID": "Generic", "DDP": "Generic", "DMX": "Generic", "E1.31": "Generic", "GALAX": "GALAX / KFA2",
               "KFA2": "GALAX / KFA2", "RTL9209": "Realtek", "Prism8": "Nollie", "YICO": "DeepRGB", "JSAUX": "JSAUX",
               "HP Omen": "HP", "Everest": "Everest", "Asrock": "ASRock", "EVision": "EVision", "SPC": "SPC Gear", "Nvidia": "NVIDIA",
               "CLEVO": "Clevo", "Attack": "Attack Shark", "Dark": "Dark Project", "Anne": "Anne Pro", "N5312A": "Generic",
               "Np93": "Generic", "XPG": "ADATA XPG", "Advanced": "Generic", "Winbond": "Generic", "SRGBMods": "SRGBmods"}


def strip(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r'//[^\n"]*$', " ", text, flags=re.M)


def arguments(text):
    out, cur, depth, quoted = [], "", 0, False
    for c in text:
        if c == '"':
            quoted = not quoted
        if not quoted:
            depth += (c in "({") - (c in ")}")
            if c == "," and not depth:
                out.append(cur.strip())
                cur = ""
                continue
        cur += c
    return out + [cur.strip()]


class Tree:
    """The detectors that one version of OpenRGB registers."""

    def __init__(self, root):
        self.root = root
        files = [f for ext in ("cpp", "h") for f in glob.glob(root + "/**/*." + ext, recursive=True)
                 if not re.search(r"_(Windows|MacOS|Windows_MacOS)\.\w+$", f)]
        self.text = {f: strip(open(f, errors="replace").read()) for f in sorted(files)}
        self.defs, self.local = {}, {}
        for f, t in self.text.items():
            mine = self.local[f] = dict(re.findall(r"^[ \t]*#[ \t]*define[ \t]+(\w+)[ \t]+(.+?)[ \t]*$", t, re.M))
            for m in re.finditer(r'char\s*\*?\s*(\w+)\s*(?:\[\])?\s*=\s*("[^"]*")', t):
                mine[m[1]] = m[2]
            for k, v in mine.items():
                self.defs.setdefault(k, v)
        self.found = []                          # (name, function, id or None, file)
        for f, t in self.text.items():
            for m in re.finditer(r"\bREGISTER_(\w*DETECTOR\w*)\s*\(", t):
                line = t[t.rfind("\n", 0, m.start()) + 1:m.start()]
                if "define" in line:
                    continue
                end, depth = m.end(), 1
                while depth:
                    depth += {"(": 1, ")": -1}.get(t[end], 0)
                    end += 1
                a = arguments(t[m.end():end - 1])
                name = self.value(a[0], f)
                if name.startswith('"'):
                    self.found.append((name.strip('"'), a[1] if len(a) > 1 else "", self.ident(m[1], a, f), f))

    def value(self, x, f):
        for _ in range(8):
            if x in self.local[f]:
                x = self.local[f][x]
            elif x in self.defs:
                x = self.defs[x]
            else:
                break
        return x.strip()

    def number(self, x, f):
        x = self.value(x, f).strip("() ")
        if "ANY" in x:
            return ANY
        try:
            return "%04x" % int(x, 0)
        except ValueError:
            return None

    def ident(self, kind, a, f):
        """-> "vvvv:pppp" for USB, "vvvv:pppp:ssss:ssss" for a card, or None"""
        if "PCI" in kind:
            ids = a[2:6]
        elif kind.startswith("WOOTING"):
            ids = a[1:3]
        elif ("HID" in kind or "SERIAL" in kind) and "ONLY" not in kind and "DYNAMIC" not in kind:
            ids = a[2:4]
        else:
            return None
        ids = [self.number(x, f) for x in ids]
        return ":".join(ids) if ids and None not in ids else None


def razer_types(tree):
    """OpenRGB lists the type of every Razer product: {pid: type}"""
    out = {}
    for f, t in tree.text.items():
        if f.endswith("RazerDevices.cpp"):
            for m in re.finditer(r'"([^"]+)",\s*(\w+),\s*DEVICE_TYPE_(\w+)', t):
                out[tree.number(m[2], f)] = m[3]
    return out


def gigabyte_boards(tree):
    """[(board, usb id)] and [board] for the ones on the memory bus"""
    usb, smbus = [], []
    for f, t in tree.text.items():
        if f.endswith("GigabyteFusion2USB_Devices.cpp"):
            names = dict(re.findall(r'gb_fusion2_device\s+(\w+)\s*=\s*\{[^"}]*"([^"]+)"', t))
            for m in re.finditer(r"gb_fusion2_it(\w{4})_devices\[\]\s*=\s*\{(.*?)\};", t, re.S):
                usb += [(names[n], "048d:" + m[1].lower()) for n in re.findall(r"&(\w+)", m[2]) if n in names]
        if f.endswith("GigabyteRGBFusion2SMBusControllerDetect.cpp"):
            smbus = re.findall(r'^\s+"([A-Z]\d{3}[^"]+)"', t, re.M)
    return usb, smbus


def nvidia_cards(tree):
    """[(card, id)] for the ones OpenRGB drives through NVIDIA's own library"""
    return [(m[2], ":".join(tree.number(x.strip(), f) for x in m[1].split(",")[:4]))
            for f, t in tree.text.items() if "NVIDIAIlluminationControllerDetect" in f
            for m in re.finditer(r'\{(NVIDIA_VEN,[^{}"]*)"([^"]+?)\s*"\s*\}', t)]


def corsair_kits(tree):
    return [n for f, t in tree.text.items() if f.endswith("CorsairDRAMDevices.cpp")
            for n in re.findall(r'^\s+"(Corsair [^"]+)"', t, re.M)]


KINDS = {"MOUSE": "mouse", "KEYBOARD": "keyboard", "LAPTOP": "keyboard", "KEYPAD": "keyboard", "MOUSEMAT": "mousemat",
         "HEADSET": "headset", "HEADSET_STAND": "headset", "HEADSETSTAND": "headset", "MICROPHONE": "audio",
         "SPEAKER": "audio", "LEDSTRIP": "strip", "LIGHT": "strip", "COOLER": "cooler", "GPU": "gpu", "CASE": "case",
         "MONITOR": "monitor", "ACCESSORY": "other", "STORAGE": "storage", "MOTHERBOARD": "motherboard", "RAM": "memory",
         "GAMEPAD": "gamepad"}
# First match wins. These settle what the list leaves open or files under a heading nobody would look at.
RULES = [
    (r"\b(DRAM|memory)\b|Patriot Viper|Ballistix|T-Force Xtreem|Vengeance", "memory"),
    (r"motherboard|Mystic Light MS_|JGINYUE|HP Omen 30L|Framework Desktop|ROG AURA Terminal", "motherboard"),
    (r"^(?!.*(Monitor|keyboard)).*(Hydro|Kraken (X|M|20|Z|E)|Ryuo|Ryujin|Strix LC|Waterforce X|Trinity|Hanbo|"
     r"H100i|THICC|HydroShift|Loop Connect|Coreliquid|Commander Core)", "cooler"),
    (r"Uni Hub|Riing|Wraith|ATC800|Quad Lumi|iCUE Link|Commander Pro|Lighting Node|Smart Device|RGB & Fan|Hue ?(2|\+)|"
     r"NZXT RGB Controller|Nexus Portal|FanBus|Nollie|Airgoo|DeepRGB|Prism8|Arctic RGB|Cooler Master (Small )?A?RGB|"
     r"RTL9209|Z Sync|YICO|JPU|NEEDMAX|SRGBmods", "fan"),
    (r"Monitor|Alienware AW\d|ROG (Strix|STRIX|SWIFT) (XG|PG)|ROG PG\d|Universal Screen|Optix controller", "monitor"),
    (r"1000D|SPEC OMEGA|C300 GLASS|XPS 730x|O11 Dynamic|Lian Li O11|Steam Machine", "case"),
    (r"RTL92|Enclosure|Firecuda|FireCuda|Arion|S40G|SSD", "storage"),
    (r"Mousemat|Mouse ?(Pad|mat)|Pulsefire Mat|Fury Ultra|QCK|QcK|Powerplay|MM\d00|Firefly|Goliathus|Strider|CNVS|"
     r"Balteus|Scabbard|Prism (Cloth|XL)|Mouse Pad|Reflect|MP750", "mousemat"),
    (r"Headset|Kraken|Void|Elo 7|Throne|ST100|Headphone|G933|Siberia|Arctis|Tiamat|Barracuda", "headset"),
    (r"QuadCast|Quadcast|DuoCast|Seiren|SoundB|Speaker|Pixelbar|Lumina|Nommo|Leviathan|Scape|Karaoke", "audio"),
    (r"Hotas|Dual ?S|Joystick|Gamepad|ROG Ally|Thrustmaster|GameSir|Retroid|Cyclone|Controller \(Xbox", "gamepad"),
    (r"Strip|strip|\blight\b|lighting|Hue$|Wiz$|Key Light|blink\(1\)|BlinkyTape|Lightbar|Light Bar|LS100|LT100|Strimer|"
     r"Addressable RGB|amBX|Gaming Light|Skydimo|Luxafor", "strip"),
    (r"Keyboard|\bK\d\d|Wooting|Keychron|Keeb|TKL|Ducky|Dygma|Blade", "keyboard"),
    (r"Mouse|Mice|Slipstream|Lightspeed Receiver|Omni Receiver|Harpoon|Ironclaw|Katar|M55|M65|M75|Scimitar|Sabre|"
     r"Glaive|Nightsword|Dark Core", "mouse")]


def category(name, ids, listed, razer):
    for kind, starts in KIND.items():
        if name.startswith(tuple(starts)):
            return kind
    if any(i.count(":") == 3 for i in ids):
        return "gpu"
    if any(i.startswith("1532:") for i in ids):
        for i in ids:
            kind = razer.get(i[5:])
            if kind and kind != "GPU":                  # the external graphics case, not a card
                return KINDS.get(kind, "other") if kind != "COOLER" else "cooler"
    kinds = {KINDS.get(k.upper().replace("DEVICE_TYPE_", "")) for k in listed} - {None}
    if len(kinds) == 1 and not kinds & {"cooler", "strip", "other", "case"}:
        return kinds.pop()
    for pattern, kind in RULES:
        if re.search(pattern, name):
            return kind
    return sorted(kinds)[0] if len(kinds) == 1 else "mouse" if "mouse" in kinds and len(kinds) == 1 else "other"


def brand(name):
    for b in BRANDS:
        if name.startswith(b):
            return BRAND_NAMES.get(b, b)
    first = name.split()[0]
    return BRAND_NAMES.get(first, first)


def usable(entry, src, trees):
    """Whether ArcGlow could hand this code to an AI: some is too long, or switched off in OpenRGB."""
    version, folders = src.split("/")
    if src not in CODE:
        CODE[src] = {}
        for folder in folders.split("+"):
            root = os.path.join(trees[version].root, "Controllers", folder) + "/"
            for path in glob.glob(root + "**/*.*", recursive=True):
                if path.endswith((".cpp", ".h")) and not aiwriter.OTHER_SYSTEMS.search(path):
                    with open(path, errors="replace") as f:
                        CODE[src][path[len(root):]] = f.read()
    try:
        return bool(aiwriter.relevant(CODE[src], entry))
    except OSError:
        return False


def add_sources(entries, trees):
    """"src": the version and folder of OpenRGB's code for a USB device. An AI gets that to write a driver from."""
    where, home, needs = {}, {}, {}
    for version in ("next", "1.1"):
        for f in trees[version].text:
            m = re.search(r"/Controllers/([^/]+)/", f)
            if m:
                home.setdefault((version, os.path.basename(f)), set()).add(m[1])
        for f, t in trees[version].text.items():          # some folders use code from another one
            m = re.search(r"/Controllers/([^/]+)/", f)
            for h in re.findall(r'#include\s+"(?:[^"]*/)?([\w.]+)"', t) if m else ():
                there = home.get((version, h), {m[1]})
                if m[1] not in there:
                    needs.setdefault((version, m[1]), set()).add(min(there))
    for version in ("next", "1.1"):              # a released version is better than the current state
        for name, _func, ident, f in trees[version].found:
            m = re.search(r"/Controllers/([^/]+)/", f)
            if m and ident and ident.count(":") == 1:
                where[name] = f"{version}/" + "+".join([m[1], *sorted(needs.get((version, m[1]), ()))])
    for e in entries:
        e.pop("src", None)
        found = sorted({where[d] for d in e.get("detectors", ()) if d in where})
        if found and any(i.count(":") == 1 for i in e.get("ids", ())) and not e.get("native") and usable(e, found[0], trees):
            e["src"] = found[0]


def save(path, entries, known):
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"entries": [\n' + ",\n".join(json.dumps(e, separators=(",", ":"), ensure_ascii=False) for e in entries)
                + '\n],\n"known": ' + json.dumps(known, separators=(",", ":"), ensure_ascii=False) + "}\n")


def main():
    if sys.argv[1] == "--sources":
        sources, output = sys.argv[2:4]
        with open(output, encoding="utf-8") as f:
            data = json.load(f)
        add_sources(data["entries"], {v: Tree(os.path.join(sources, v)) for v in ("1.1", "next")})
        save(output, data["entries"], data["known"])
        print(sum("src" in e for e in data["entries"]), "of", len(data["entries"]), "entries have code for USB")
        return
    csv_path, sources, output = sys.argv[1:4]
    trees = {v: Tree(os.path.join(sources, v)) for v in VERSIONS}
    newest = trees[VERSIONS[-1]]
    razer = razer_types(newest)

    items = collections.OrderedDict()            # detector name: {ids, listed types, versions}
    by_file = collections.defaultdict(set)       # what the list says about products of the same driver

    def item(name):
        return items.setdefault(name, {"ids": set(), "kinds": set(), "versions": set(), "func": set(), "file": set()})
    for version, tree in trees.items():
        for name, func, ident, f in tree.found:
            it = item(name)
            it["versions"].add(version)
            it["func"].add(func)
            it["file"].add(os.path.basename(f))
            if ident:
                it["ids"].add(ident)
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            name = r["Name"].replace("\\|", "|")
            if not name:
                continue
            it = item(name)
            it["versions"].add("next")
            ident = ":".join(x.strip().lower() for x in (r["VID"], r["PID"], r["SVID"], r["SPID"]) if x.strip())
            if re.fullmatch(r"[0-9a-f]{4}(:[0-9a-f]{4}){1,3}", ident):
                it["ids"].add(ident)
            it["kinds"].update(k.strip() for k in r["Category"].split("\n") if k.strip())
    for it in items.values():
        for f in it["file"]:
            by_file[f] |= it["kinds"]
    for it in items.values():
        if not it["kinds"]:
            for f in it["file"]:
                it["kinds"] |= by_file[f]

    # A product that was renamed keeps both names, because each version of OpenRGB only knows its own.
    current = {n for n, *_ in newest.found}
    owner, renamed = {}, {}
    for name, it in items.items():
        if name in current:
            for i in it["ids"]:
                owner.setdefault(i, name)
    for name, it in items.items():
        if name not in current and name not in SKIP:
            now = {owner[i] for i in it["ids"] if i in owner and ANY not in i}
            same = [n for n in current if n.lower() == name.lower()]
            if same or (len(now) == 1 and len(it["ids"]) == 1):
                renamed[name] = same[0] if same else now.pop()

    entries = collections.OrderedDict()

    def add(name, detectors, ids=(), kind=None, versions=(), maker=None, board=None, **more):
        e = entries.setdefault(name.lower(), {"name": name, "brand": maker or brand(name), "kind": kind, "detectors": [],
                                      "ids": [], "since": VERSIONS[-1]})
        e["detectors"] = sorted(set(e["detectors"]) | set(detectors))
        e["ids"] = sorted(set(e["ids"]) | {i for i in ids if ANY not in i})
        for v in versions:
            e["since"] = min(e["since"], v, key=VERSIONS.index)
        if board:
            e["board"] = board
        e.update(more)
        return e

    generic = {}                                 # vendor id: detectors that take any product of a vendor
    for name, it in items.items():
        for i in it["ids"]:
            if i.endswith(":" + ANY):
                generic.setdefault(i[:4], set()).add(name)
    for name, it in items.items():
        if name in SKIP:
            continue
        target = renamed.get(name, name)
        base = LABELS.get(target) or target
        while VARIANT.search(base) and target not in LABELS:
            base = VARIANT.sub("", base)
        base = re.sub(r"\s+", " ", base).strip()
        base = re.sub(r"^Asus\b", "ASUS", base)
        base = re.sub(r"^MSI Mystic Light MS_(1\w{3})$", r"MSI laptop keyboard MS-\1", base)
        base = re.sub(r"^MSI Mystic Light MS_(\w{4})$", r"MSI motherboard MS-\1", base)
        base = re.sub(r"^Logitech HID\+\+ 2\.0 (?=G\d)", "Logitech ", base)
        detectors = {name, target}
        versions = it["versions"]
        if name not in current and name not in renamed:         # only in the list: a detector for the whole brand finds it
            wide = {d for i in it["ids"] for d in generic.get(i[:4], ())}
            detectors |= wide
            versions = versions.union(*(items[d]["versions"] for d in wide))
        more = {"setup": True} if target in SETUP else {}
        kind = category(base, it["ids"], it["kinds"], razer)
        add(base, detectors, it["ids"], kind, versions, **more)

    fusion, fusion_bus = "Gigabyte RGB Fusion 2 USB", "Gigabyte RGB Fusion 2 SMBus"
    chips = {}                                   # usb id: versions that know the chip, whatever the board is
    for version, tree in trees.items():
        for name, _func, ident, _f in tree.found:
            if name == fusion:
                chips.setdefault(ident, []).append(version)
    for version, tree in trees.items():
        usb, smbus = gigabyte_boards(tree)
        for board, ident in usb:
            add("Gigabyte " + board, {fusion}, [ident], "motherboard", chips[ident], "Gigabyte", board)
        for board in smbus:
            add("Gigabyte " + board, {fusion_bus}, [], "motherboard", [version], "Gigabyte", board)
        for kit in corsair_kits(tree):
            old = {"Corsair Vengeance Pro"} if "Vengeance" in kit else {"Corsair Dominator Platinum"}
            code = CORSAIR_CODES.get(kit)
            first = ["0.9"] if code or kit == "Corsair Vengeance RGB Pro DDR4" else []
            add(kit, {"Corsair DRAM"} | old, [], "memory", [version] + first, **({"code": code} if code else {}))
        for card, ident in nvidia_cards(tree):
            add(card, {NVAPI}, [ident], "gpu", [version])
    for name, kind, usb, detector in EXTRA:
        add(name, {detector}, usb, kind, items[detector]["versions"])
    for name, maker, kind, driver, usb, pci in OWN:
        add(name, [], usb + pci, kind, [], maker, native=driver)
    for name, driver in NATIVE.items():
        entries[name.lower()]["native"] = driver

    known = sorted(set(items) - {""})
    out = []
    for e in sorted(entries.values(), key=lambda e: e["name"].lower()):
        out.append({k: v for k, v in e.items() if v not in ([], None)})
    add_sources(out, trees)
    save(output, out, known)
    print(len(out), "entries,", len(known), "detectors")


if __name__ == "__main__":
    main()
