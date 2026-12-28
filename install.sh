#!/bin/bash
# Installs ArcGlow for the current user. No root needed.
set -euo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
app="$HOME/.local/share/arcglow"
bin="$HOME/.local/bin/arcglow"
if [ "$(id -u)" -eq 0 ]; then echo "Run this as yourself, without sudo." >&2; exit 1; fi

stop() { printf '%s\n' "$@" "Nothing was installed." >&2; exit 1; }

# Check everything first, so that it never stops halfway.
[ -x /usr/bin/python3 ] || stop "Python 3 is missing. Install it with: sudo apt install python3"
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || stop "This system is too old for ArcGlow. It needs Linux Mint 21, LMDE 6, Ubuntu 22.04, Debian 12 or newer."
systemctl --user show-environment >/dev/null 2>&1 \
    || stop "ArcGlow needs systemd to run in the background, and it isn't running for your user." \
            "MX Linux, antiX and Devuan can start without systemd. Run this from your desktop, not as another user."

if ! /usr/bin/python3 -c '
import gi, numpy, psutil, PIL, cairo
gi.require_version("Gtk", "3.0"); gi.require_version("Gst", "1.0")
from gi.repository import Gst
Gst.init(None)
for part in ("x264enc", "avdec_h264", "h264parse", "qtdemux", "uridecodebin", "aspectratiocrop",
             "videoconvert", "videoscale", "videorate", "appsrc", "appsink"):
    assert Gst.ElementFactory.find(part), part + " is missing"
' 2>&1 | tail -n 1 >&2; then
    echo "Some packages are missing, so nothing was installed yet. Get them with this command, then run ./install.sh again:" >&2
    echo "  sudo apt install python3-gi python3-gi-cairo python3-numpy python3-psutil python3-pil gir1.2-gtk-3.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav fonts-dejavu-core" >&2
    exit 1
fi

# Until version 0.6.0 this program was called MintGlow. Both at once would fight over the devices.
old_unit="$HOME/.config/systemd/user/mintglow.service"
settings="${XDG_CONFIG_HOME:-$HOME/.config}"
if [ -f "$old_unit" ]; then
    if pgrep -u "$(id -u)" -f '^[^ ]*python3 -m mintglow( gui)?$' >/dev/null; then
        stop "The MintGlow window is still open. Close it, also in the system tray (right-click the icon), then run this again."
    fi
    systemctl --user disable --now mintglow.service 2>/dev/null || true
fi
if [ -d "$settings/mintglow" ] && [ ! -e "$settings/arcglow" ]; then
    cp -a "$settings/mintglow" "$settings/arcglow"
    echo "Your MintGlow settings and profiles were copied."
fi

systemctl --user stop arcglow.service 2>/dev/null || true
if [ "$here" != "$app" ]; then
    mkdir -p "$app"
    rm -rf "$app/arcglow" "$app/data"
    cp -r "$here/arcglow" "$here/data" "$here/setup-hardware.sh" "$here/uninstall.sh" \
          "$here/README.md" "$here/LICENSE" "$here/NOTICE" "$app/"
fi
mkdir -p "$(dirname "$bin")"
cat > "$bin" <<EOF
#!/bin/sh
export PYTHONPATH="$app"
exec /usr/bin/python3 -m arcglow "\$@"
EOF
chmod 755 "$bin"
install -D -m 644 "$here/data/arcglow.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/arcglow.svg"
mkdir -p "$HOME/.local/share/applications"
sed "s|@BIN@|$bin|" "$here/data/arcglow.desktop" > "$HOME/.local/share/applications/arcglow.desktop"
install -D -m 644 "$here/data/arcglow.service" "$HOME/.config/systemd/user/arcglow.service"
systemctl --user daemon-reload
systemctl --user enable --now arcglow.service
if [ -f "$old_unit" ]; then
    rm -f "$old_unit" "$HOME/.local/bin/mintglow" "$HOME/.local/share/applications/mintglow.desktop" \
          "$HOME/.local/share/icons/hicolor/scalable/apps/mintglow.svg"
    rm -rf "$HOME/.local/share/mintglow"
    systemctl --user daemon-reload
    echo "ArcGlow took the place of MintGlow. If MintGlow was pinned to your panel, pin ArcGlow instead."
fi
echo "ArcGlow is installed and will start when you log in. Open it from the menu."
