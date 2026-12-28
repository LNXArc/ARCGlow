# ArcGlow

Control lighting for your motherboard, memory, fans, aio and their screens, graphics cards, keyboard, and mice for Linux Mint and its relatives, in one window.

![The ArcGlow window, with one rainbow effect across all devices](screenshot.png)

*Layout and theme inspired by the original [Arclight theme for Unraid](https://github.com/GaBoNtZ/unraid-themes)
by [GaBoNtZ](https://github.com/GaBoNtZ).*

| Device | What it controls |
|---|---|
| Lian Li UNI FAN AL V2 hub (`0cf2:a104`) | Every LED, 16 built-in patterns, fan speed |
| Lian Li HydroShift LCD RGB (`0416:7399`) | 480×480 screen, radiator fan lighting, pump and fan speed, coolant temperature |
| Gigabyte B650E AORUS STEALTH ICE (`048d:5711`) | I/O cover, chipset accent, 12 V header, three ARGB headers. Not other Gigabyte boards |
| Corsair Dominator Platinum/Titanium RGB | Every LED |
| GALAX / KFA2 GeForce RTX 4070 Ti (`10de:2782`, `10de:17af`) | One color for the whole card |
| Logitech G915 X keyboard (`046d:c359`), on its USB cable | Every key, G keys, media keys and logo |
| Logitech G502 X PLUS mouse (`046d:c095`), on its USB cable | All eight lights |

ArcGlow controls these itself. **All other hardware in its catalog needs OpenRGB, a separate free program, or a driver that
an AI writes for it. Without one of these it won't work with ArcGlow.** See "Your hardware" and "Direct control with AI".

## Which systems

| System | |
|---|---|
| Linux Mint 27 (Cinnamon) | Used with all the hardware above |
| Debian 12 and 13, Ubuntu 22.04 and 24.04 | Installs, runs and passes all tests (version 0.8.0), with simulated hardware |
| Linux Mint 21 and newer, LMDE 6 and newer, other Ubuntu versions since 22.04 | Should work, not tested |
| Pop!_OS and others that start without GRUB | Should work, but you have to add the boot option for the memory yourself |
| Debian 11, Ubuntu 20.04 and older; systems running without systemd | Doesn't work, and the installer says so |

If you try it on another system or desktop, please report how it went.

## Install

If you still have MintGlow, the earlier name of this program: close its window, also in the tray. The installer then
replaces it and copies your settings and profiles.

Download the newest `arcglow-….tar.gz` from the [releases page](https://github.com/LNXArc/arcglow/releases) and unpack it,
or get the source with `git clone https://github.com/LNXArc/arcglow.git`.

Open the `arcglow` folder, right-click an empty spot and choose "Open in Terminal". Then:

1. `./install.sh` installs the app and starts it at login.
   If it asks for missing packages, install those first.
2. `sudo ./setup-hardware.sh` gives you access to the cooler, fan hub, motherboard, graphics card, keyboard and mouse.
3. For the memory: `sudo ./setup-hardware.sh --memory`. Restart if it tells you to.
4. Only for hardware that isn't in the table above: open Settings and either pick it from the catalog and install OpenRGB,
   or press "Add direct control…" if it is offered.

### What step 3 changes

Step 3 gives you access to the memory bus. The firmware of some boards, such as Gigabyte's, reserves that bus, so
Linux will not load its driver. Only then does step 3 add
`acpi_enforce_resources=lax` to the boot options, which OpenRGB also recommends. It allows Linux
drivers and the firmware to use the same hardware ports, for the whole system. The risk is small but real:
in rare cases it causes wrong sensor readings or instability. `sudo ./setup-hardware.sh --undo` reverses it.
ArcGlow itself refuses to touch the addresses of the memory's settings (SPD) and power chips.

## Your hardware

The Settings page shows what is in use, and a catalog of 2,656 entries: everything OpenRGB lists as supported, plus
the devices above. Tick what you have, or press "Use" next to something ArcGlow found in the PC.

- The last column says what controls an entry. For "OpenRGB", install that and restart once.
  Linux Mint 27 and Ubuntu 26.04 offer version 0.9: `sudo apt install openrgb`. Debian 12 and 13 and Ubuntu 22.04 and
  24.04 don't offer it. There, and for entries marked 1.0+, 1.1+ or "after 1.1", get it from openrgb.org: the .deb,
  plus the hidapi-hotplug package named there.
- ArcGlow was only tested with a simulated OpenRGB so far.
- ArcGlow then runs its own OpenRGB in the background, without a window and reachable from this PC only. Hardware that you did
  not tick stays switched off there. Your own OpenRGB settings are copied where needed, never changed.
- ArcGlow never lets OpenRGB use a device that it controls itself. Switch the device off under "My hardware" first.
- Some hardware only runs effects of its own. It gets the closest match, and is not exactly in step with the rest.
- Fan hubs and ARGB headers can't count their LEDs. Enter the number under "My hardware".
- Hardware in the network or on a serial port must be set up in OpenRGB itself once.
- When you switch off a device, its lights stay as they are. Fans that ArcGlow was controlling go to 60% and the pump to 80%.

`tools/make_catalog.py` builds the catalog from OpenRGB's device list and source code.

## Direct control with AI

On the Settings page, "Direct control with AI" lists the USB devices found in this PC that ArcGlow can't control itself.
Press "Add direct control…" next to one, and an AI writes a driver for that device only. Three ways:

- **Claude Code on this PC.** Uses your own Claude account and counts toward its usage.
- **Another AI program on this PC.** Any command that reads the request from its input and prints the answer.
  The request is long, up to about 390,000 characters, so small models usually fail. Not tested with a real program.
- **Any AI chat, by copy and paste.** You copy the request into the chat and paste the answer back.

What happens:

1. ArcGlow downloads OpenRGB's public code for the device from gitlab.com. The AI gets that, the device's name and its USB
   details, and nothing else about you or your PC.
2. The driver is checked with a simulated device. If something is wrong, the AI gets up to two more tries.
3. You try it: red, green, blue, white, rainbow. If it looks wrong, describe what you see and the AI corrects it.
4. It is only kept if you say so. "Remove" on the Settings page takes it away again.

What keeps it in check: the driver runs in a process of its own that can't open files, use the network or start
programs. It can only send messages to the device you picked, and only of the kind and size that the device
says it accepts. OpenRGB is kept away from that device. **What this can't rule out is a wrong command that upsets the device
itself.** The AI is told never to use commands that save, reset or update anything, but nothing can check that for certain.

Good to know: about 1,690 entries of the catalog can be offered, all connected by USB. Memory, graphics cards that use another
connection, network lights and the newest Logitech devices can't. So far this was only tested with real drivers by Claude on
simulated devices, not on a real one. The drivers are based on OpenRGB's code, so its license, the GNU GPL version 2 or later,
applies when you share one. They are stored in `~/.config/arcglow/drivers`.

## Designed cooler screens

Click one at the top of the Screen page: Arclight, Cyberpunk, Neuromancer, Event Horizon or Aurora. Each has a
moving background and shows the readings you pick; Aurora adds a clock. A temperature turns red (orange in Arclight)
when it gets close to the limit. `tools/make_screens.py` draws the backgrounds, if you want to change them.

## Good to know

- Minimizing the window puts it in the system tray. Click the icon to bring it back; right-click it for the lights, your
  profiles, and to close it. The close button closes the window and the icon, while the lights and fans keep running.
  Switch this off under Settings to minimize the usual way. It needs a desktop with XApp icons, like
  Linux Mint's. On others, such as GNOME or KDE, the window minimizes the usual way.
- Don't open OpenRGB or another lighting program yourself at the same time. They would fight over the devices.
- The hub cannot count fans. Ports with a spinning fan are assumed to have three; change it under Devices.
- "Deep colors" under Lighting corrects for LEDs being brighter than a screen at the same color value.
- LEDs can show slightly different colors. Choose a device under Lighting and use its red, green and blue
  sliders to match them: one set per hub fan, motherboard zone, memory stick and part of the keyboard, one for all radiator
  fans, one for the graphics card and one for the mouse.
  They do not affect the hub's own hardware effects.
- The cooler's radiator fans only support built-in patterns, so they can't be exactly in step with the rest.
- The screen gets a continuous H.264 stream, because firmware 1.2 and 1.3 flicker on still pictures.
- Fan and pump speeds are untouched until you change them under Cooling. Then: fans never go below 20% and
  the pump never below 30%, a missing sensor means 100%, and on exit fans stay at 60% and the pump at 80%.
  If the service is killed or crashes, speeds stay as they were until it restarts, a few seconds later.
- The graphics card needs NVIDIA's own driver. While ArcGlow runs, the card no longer follows the RGB cable from the
  motherboard.
- Mouse and keyboard: DPI steps, macros and G keys keep working, because ArcGlow only takes over the lights. Nothing is
  stored in the devices. When ArcGlow stops, they go back to their own lighting. Without the cable they keep their own
  lighting too: the wireless connection is not supported. Moving effects color the keyboard in ten columns, because
  it takes too long to send it a new color for every key.
- ArcGlow never sends the save-to-flash commands of the motherboard, memory and graphics card, so their stored lighting is kept.

## Command line

    arcglow status
    arcglow effect wave 00c8ff ff00aa --speed 40
    arcglow brightness 60
    arcglow profile "Night"
    arcglow off

Logs: `journalctl --user -u arcglow`. Tests: `python3 tests/run.py`.

## Project structure

```
arcglow/
├── README.md                 # What it does, how to install and use it
├── LICENSE                   # GNU GPL, version 2 or later
├── NOTICE                    # Credits: OpenRGB, lian-li-linux, hydroshift-lcd, ARCLIGHT
├── CHANGELOG.md              # What changed in each version
├── .gitignore                # Files that don't belong in the repository
├── .github/ISSUE_TEMPLATE/
│   └── problem.yml           # Form for problem reports
├── screenshot.png            # The ArcGlow window
├── install.sh                # Installs for the current user, no sudo
├── uninstall.sh              # Removes the program, keeps your settings
├── setup-hardware.sh         # Hardware access (sudo); --memory, --device, --undo
│
├── arcglow/                  # The program
│   ├── __init__.py           # Version number
│   ├── __main__.py           # Start and command line
│   ├── daemon.py             # Background service
│   ├── engine.py             # Runs devices, sensors, cooling and the screen
│   ├── config.py             # Settings and profiles
│   ├── effects.py            # Lighting effects
│   ├── catalog.py            # Known hardware and what is in this PC
│   ├── sensors.py            # Temperatures, load and clock speeds
│   ├── gui.py                # The window
│   ├── tray.py               # System tray icon and its menu
│   ├── aiwindow.py           # Direct control with AI: the window
│   ├── aiwriter.py           # Asks the AI for a driver
│   ├── aidriver.py           # Checks, tries and runs drivers by an AI
│   ├── aisandbox.py          # The locked process they run in
│   ├── theme.py              # The Arclight look
│   ├── palette.py            # Color picker
│   ├── lcd.py                # Cooler screen pictures and video encoder
│   ├── screens.py            # The five designed cooler screens
│   ├── hid.py                # USB device access
│   ├── smbus.py              # Memory bus access, safe addresses only
│   └── devices/              # One driver per kind of hardware
│       ├── __init__.py       # List of drivers
│       ├── base.py           # Shared by all drivers
│       ├── unihub.py         # Lian Li UNI FAN AL V2 hub
│       ├── hydroshift.py     # Lian Li HydroShift LCD RGB cooler
│       ├── gigabyte.py       # Gigabyte B650E AORUS STEALTH ICE
│       ├── corsair.py        # Corsair Dominator Platinum/Titanium memory
│       ├── galax.py          # GALAX / KFA2 GeForce RTX 4070 Ti
│       ├── logitech.py       # Logitech G915 X and G502 X PLUS
│       └── openrgb.py        # Everything else, through OpenRGB
│
├── data/
│   ├── catalog.json          # 2,656 hardware entries
│   ├── banner.jpg            # Window banner
│   ├── arcglow.svg           # Icon
│   ├── arcglow.desktop       # Menu entry
│   ├── arcglow.service       # Starts ArcGlow at login
│   ├── 60-arcglow.rules      # Permission to use the USB devices and graphics card
│   ├── 61-arcglow-memory.rules  # Permission to use the memory bus, only with --memory
│   ├── arcglow-modules.conf  # Loads the kernel module for memory and graphics card
│   ├── 99-arcglow.cfg        # Boot option for memory lighting
│   └── screens/              # Cooler backgrounds: a .jpg and .mp4 of each
│       ├── arclight.*
│       ├── aurora.*
│       ├── cyberpunk.*
│       ├── horizon.*
│       └── neuromancer.*
│
├── tools/                    # Only needed for development
│   ├── make_catalog.py       # Rebuilds catalog.json from OpenRGB's lists
│   └── make_screens.py       # Draws the cooler backgrounds
│
└── tests/                    # Run with: python3 tests/run.py
    ├── run.py                # Runs all tests, several at once
    ├── test_arcglow.py       # Drivers, effects, screens and service
    ├── test_openrgb.py       # Catalog and OpenRGB
    ├── test_ai.py            # Drivers by an AI, without an AI
    └── fake_openrgb.py       # Simulated OpenRGB for the tests
```

## Look

The layout and theme are inspired by the original [Arclight theme for Unraid](https://github.com/GaBoNtZ/unraid-themes),
created by [GaBoNtZ](https://github.com/GaBoNtZ). ArcGlow uses its colors, banner artwork and glowing cards
(MIT license, see [NOTICE](NOTICE)).

The light around the cards moves only while the window is in use, and stays
still if animations are turned off in the system settings. The cooler screen starts with the same colors,
which you can change under Screen.

## About

- **Not official.** ArcGlow is not affiliated with or endorsed by Lian Li, Gigabyte, Corsair, GALAX, NVIDIA, Logitech,
  OpenRGB or Linux Mint. Their names are only used to say what it works with.
- **Made with AI.** The code was written with Claude, an AI assistant by Anthropic, and tried on the hardware listed at the top.
- **No warranty.** It controls fans, a pump and low-level hardware. Use it at your own risk.
- **License:** GNU GPL, version 2 or later, see [LICENSE](LICENSE). Credits are in [NOTICE](NOTICE), changes in [CHANGELOG.md](CHANGELOG.md).
