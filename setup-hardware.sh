#!/bin/bash
# Grants access to the lighting hardware. Run with sudo.
#   (no option)  cooler, fan hub, motherboard, graphics card, keyboard and mouse
#   --memory     also Corsair memory: may add a kernel boot option, which needs a restart
#   --device VVVV:PPPP   one more USB device, for a driver written by an AI (see "Direct control with AI" in the README)
#   --undo       removes everything this script added
set -euo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
root="${DESTDIR:-}"                       # only used by the tests
rules="$root/etc/udev/rules.d/60-arcglow.rules"
memory="$root/etc/udev/rules.d/61-arcglow-memory.rules"
devices="$root/etc/udev/rules.d/62-arcglow-devices.rules"
modules="$root/etc/modules-load.d/arcglow.conf"
grub="$root/etc/default/grub.d/99-arcglow.cfg"
# The same files from when this program was called MintGlow
old=("$root/etc/udev/rules.d/60-mintglow.rules" "$root/etc/udev/rules.d/61-mintglow-memory.rules"
     "$root/etc/modules-load.d/mintglow.conf")
old_grub="$root/etc/default/grub.d/99-mintglow.cfg"

run() { if [ -z "$root" ]; then "$@"; fi; }
reload_udev() {
    run udevadm control --reload-rules
    run udevadm trigger --subsystem-match=hidraw --subsystem-match=i2c-dev
    run udevadm settle
}
memory_bus() { grep -qsE '^SMBus (PIIX4 adapter port 0|I801)' "$root"/sys/class/i2c-dev/*/name; }
starts_with_grub() { [ -n "$root" ] || { command -v update-grub >/dev/null && [ -f /boot/grub/grub.cfg ]; }; }

case "${1:-}" in ""|--memory|--undo) ;;
    --device) if ! [[ "${2:-}" =~ ^[0-9a-f]{4}:[0-9a-f]{4}$ ]]; then
                  echo "Give the device's USB numbers, like --device 1b1c:1b2e" >&2; exit 2; fi ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;; esac
if [ -z "$root" ] && [ "$(id -u)" -ne 0 ]; then
    echo "Please run this with sudo." >&2
    exit 1
fi
if [ -z "$root" ] && ! udevadm control --ping >/dev/null 2>&1; then
    echo "This system doesn't use systemd's udev, or it isn't running. ArcGlow can't set up the access here." >&2
    exit 1
fi

if [ "${1:-}" = "--undo" ]; then
    rm -f "$rules" "$memory" "$devices" "$modules" "${old[@]}"
    reload_udev
    if [ -f "$grub" ] || [ -f "$old_grub" ]; then
        rm -f "$grub" "$old_grub"
        run update-grub
        echo "Removed the kernel boot option. It stays active until you restart."
    fi
    echo "Hardware access removed."
    exit 0
fi

if [ "${1:-}" = "--device" ]; then
    line="SUBSYSTEM==\"hidraw\", ATTRS{idVendor}==\"${2%:*}\", ATTRS{idProduct}==\"${2#*:}\", TAG+=\"uaccess\""
    [ -f "$devices" ] || install -D -m 644 /dev/null "$devices"
    grep -qxF "$line" "$devices" || echo "$line" >> "$devices"
    reload_udev
    echo "USB device $2: ready."
    exit 0
fi

install -D -m 644 "$here/data/60-arcglow.rules" "$rules"
install -D -m 644 "$here/data/arcglow-modules.conf" "$modules"
if [ "${1:-}" = "--memory" ] || [ -f "$old_grub" ] || [ -f "${old[1]}" ]; then      # keep what MintGlow had
    install -D -m 644 "$here/data/61-arcglow-memory.rules" "$memory"
fi
if [ -f "$old_grub" ]; then                    # the same boot option under the new name, so no restart is needed
    install -D -m 644 "$here/data/99-arcglow.cfg" "$grub"
    rm -f "$old_grub"
fi
rm -f "${old[@]}"
run modprobe i2c-dev || echo "The i2c-dev kernel module could not be loaded, so memory and graphics card lighting won't work." >&2
reload_udev
echo "Cooler, fan hub, motherboard, graphics card, keyboard and mouse: ready."

if [ "${1:-}" = "--memory" ]; then
    if memory_bus && [ ! -f "$grub" ]; then
        echo "Memory: ready."                 # the firmware doesn't block it, so no boot option is needed
    elif starts_with_grub; then
        install -D -m 644 "$here/data/99-arcglow.cfg" "$grub"
        run update-grub
        echo "Memory: ready after you restart the PC."
    else
        echo "Memory: not ready. This PC doesn't start with GRUB, so ArcGlow can't add the boot option it needs." >&2
        echo "Add this to your kernel options yourself, then restart: acpi_enforce_resources=lax" >&2
        exit 1
    fi
fi
