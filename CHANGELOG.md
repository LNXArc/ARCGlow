# Changelog

## 0.8.0
- Direct control with AI: Claude or another AI can write a driver for a USB device that you pick, so that it doesn't need
  OpenRGB. The driver runs locked up, is checked and tried first, and can be removed again. See the README.
- `setup-hardware.sh --device VVVV:PPPP` gives access to one more USB device.
- ArcGlow's own motherboard driver only runs on the board it was made for, the B650E AORUS STEALTH ICE. Before, it also took
  over other Gigabyte boards with the same chip. These can now use OpenRGB or an AI driver.

## 0.7.0
- The program is now called ArcGlow. Until 0.6.0 its name was MintGlow. The installer replaces MintGlow and copies its
  settings and profiles.

## 0.6.0
- Setup now also gives access to the graphics card, and with `--memory` to the memory. Before, these only worked
  if something else on the PC had already opened that access.
- The memory boot option is only added when the firmware really blocks the memory bus.
- The installer checks everything first, and names a video package it used to forget. It says so when a system is
  too old or runs without systemd.
- Tested on Debian 12 and 13 and on Ubuntu 22.04 and 24.04, with simulated hardware.
- The OpenRGB advice depends on what your system offers.

## 0.5.0
- The window can be minimized to the system tray.

## 0.4.0
- Direct control of the Logitech G915 X keyboard and G502 X PLUS mouse, on their USB cable.

## 0.3.0
- Settings page with a catalog of 2,656 devices. Hardware without a driver in ArcGlow can run through OpenRGB.

## 0.2.0 to 0.2.3
- Five designed cooler screens: Arclight, Cyberpunk, Neuromancer, Event Horizon and Aurora.
- Fixes for finding the screens, and for pauses in their animations.
