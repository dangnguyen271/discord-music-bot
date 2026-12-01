#!/usr/bin/env bash
# Install and enable the systemd user units. Does not use sudo.
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p "$HOME/.config/systemd/user"
cp deploy/*.service deploy/*.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable musicbot.service musicbot-update.timer

echo "Units installed and enabled. Start now with:"
echo "  systemctl --user start musicbot.service musicbot-update.timer"
echo "To keep the bot running when you are logged out and across reboots, run once:"
echo "  sudo loginctl enable-linger $USER"
