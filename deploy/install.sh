#!/usr/bin/env bash
# First-time setup: build the bot image, start the bot and bgutil with docker compose,
# and install the daily update timer (systemd user units). Does not use sudo.
# Docker restarts both containers after a crash or reboot (restart: unless-stopped).
set -euo pipefail

cd "$(dirname "$0")/.."

if ! docker compose version >/dev/null 2>&1; then
  echo "docker compose is not available (or you are not in the docker group yet)." >&2
  echo "Install it with: sudo apt install docker-compose-v2" >&2
  exit 1
fi
[[ -f .env ]] || { echo "Create .env first: cp .env.example .env, then fill in DISCORD_TOKEN" >&2; exit 1; }

# The bot runs as a non-root user; make sure ./data exists and is ours, not root's.
mkdir -p data

units="$HOME/.config/systemd/user"
mkdir -p "$units"

# Build first: if the build fails, nothing else has changed and any old bot keeps running.
docker compose build --pull --build-arg "YTDLP_CACHEBUST=$(date +%F)" bot

# Only now retire the old musicbot.service, so two instances never run at once.
if [[ -f "$units/musicbot.service" ]]; then
  echo "Removing the old musicbot.service (the bot now runs in Docker)"
  systemctl --user disable --now musicbot.service || true
  rm -f "$units/musicbot.service"
  systemctl --user daemon-reload
fi
docker compose up -d

cp deploy/musicbot-update.service deploy/musicbot-update.timer "$units/"
systemctl --user daemon-reload
systemctl --user enable --now musicbot-update.timer

echo
echo "The bot is running. Follow its logs with: docker compose logs -f bot"
echo "Docker starts it again after a reboot if the docker service is enabled:"
echo "  sudo systemctl enable docker"
echo "To run the daily update timer when you are logged out and after reboots, run once:"
echo "  sudo loginctl enable-linger $USER"
if docker container inspect bgutil-provider >/dev/null 2>&1; then
  echo "The old standalone bgutil-provider container is no longer used by the bot (compose runs"
  echo "its own). Remove it unless you run the bot outside Docker: docker rm -f bgutil-provider"
fi
