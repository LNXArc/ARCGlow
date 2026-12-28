#!/bin/bash
# Removes ArcGlow for the current user. Settings in ~/.config/arcglow are kept.
set -euo pipefail
app="$HOME/.local/share/arcglow"
systemctl --user disable --now arcglow.service 2>/dev/null || true
if [ -f /etc/udev/rules.d/60-arcglow.rules ] || [ -f /etc/udev/rules.d/60-mintglow.rules ]; then
    echo "Hardware access is still set up. To remove that too, run this first and then uninstall again:"
    echo "  sudo '$app/setup-hardware.sh' --undo"
    exit 1
fi
rm -f "$HOME/.local/bin/arcglow" "$HOME/.local/share/applications/arcglow.desktop" \
      "$HOME/.local/share/icons/hicolor/scalable/apps/arcglow.svg" "$HOME/.config/systemd/user/arcglow.service"
rm -rf "$app"
systemctl --user daemon-reload
echo "ArcGlow was removed. Your settings are still in ~/.config/arcglow."
