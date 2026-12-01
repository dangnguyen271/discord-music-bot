#!/usr/bin/env bash
# Daily update. Usage: deploy/update.sh [--dry-run]
#
# Rebuilds the bot image (fresh base image; ONLY yt-dlp, yt-dlp-ejs and
# bgutil-ytdlp-pot-provider are upgraded past uv.lock), pulls the bgutil image, then:
#   - bgutil: `docker compose up -d` (recreates it only if its image changed);
#   - bot: recreated only if the running container differs from the image (yt-dlp
#     versions, Python, Deno or bot code), and only if the bot is running: a stopped
#     bot is left stopped.
# The apply step always runs, also after a failed build or pull, so an upgrade left
# pending by an earlier partial run is applied. Exit status is non-zero if any step
# failed. A failed build or pull never touches the running bot.
#
# DO NOT upgrade davey or discord.py here. davey is pinned to 0.1.7 in pyproject.toml
# because davey 0.2.0 makes voice silent with discord.py 2.7.1 (the bot shows as
# speaking but nobody hears audio). The Dockerfile build fails if either one moved.
set -euo pipefail

usage() { echo "usage: $0 [--dry-run]" >&2; }

DRY_RUN=0
case $# in
  0) ;;
  1) if [[ "$1" == "--dry-run" ]]; then DRY_RUN=1; else usage; exit 2; fi ;;
  *) usage; exit 2 ;;
esac

cd "$(dirname "$0")/.."
IMAGE=musicbot-bot:latest

log() { echo "[update $(date '+%F %T')] $*"; }

# What the bot runs: package versions, Python, Deno and a hash of the bot code.
FINGERPRINT='
set -e
/app/.venv/bin/python - <<"PY"
import hashlib, pathlib, sys
from importlib.metadata import version
for p in ("yt-dlp", "yt-dlp-ejs", "bgutil-ytdlp-pot-provider", "davey", "discord.py"):
    print(f"{p}=={version(p)}")
print("python", sys.version.split()[0])
code = hashlib.sha256()
# Every file under src/ (assets included, bytecode caches excluded), the Dockerfile
# (when present in the image) and uv.lock.
files = [f for f in pathlib.Path("/app/src").rglob("*") if f.is_file() and "__pycache__" not in f.parts]
files += [pathlib.Path("/app/uv.lock"), pathlib.Path("/app/Dockerfile")]
for f in sorted(files):
    if f.exists():
        code.update(str(f).encode() + b"\0" + f.read_bytes())
print("code", code.hexdigest()[:16])
PY
deno --version | head -1
'

# A crash-looping (restarting) bot counts as running, so a fixed image replaces it.
bot_container() { docker compose ps -q --status running --status restarting bot 2>/dev/null || true; }
running_fingerprint() {
  local id out
  id=$(bot_container)
  [[ -n "$id" ]] || { echo "not running"; return; }
  out=$(docker exec "$id" sh -c "$FINGERPRINT" 2>/dev/null) && echo "$out" || echo "unknown"
}
image_fingerprint() {
  local out
  docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "no image"; return; }
  out=$(docker run --rm --entrypoint "" "$IMAGE" sh -c "$FINGERPRINT" 2>/dev/null) && echo "$out" || echo "unknown"
}

old_running=$(running_fingerprint)
log "running bot:"; echo "$old_running"

if (( DRY_RUN )); then
  log "dry run: nothing will be changed"
  log "current image $IMAGE:"; image_fingerprint
  log "would run: docker compose build --pull --build-arg YTDLP_CACHEBUST=$(date +%F) bot"
  log "would run: docker compose pull bgutil"
  log "would run: docker compose up -d --no-deps bgutil"
  log "would run: docker compose up -d --no-deps bot, only if the bot is running and differs from the image"
  exit 0
fi

status=0
if ! docker compose build --pull --build-arg "YTDLP_CACHEBUST=$(date +%F)" bot; then
  log "ERROR: bot image build failed; the running bot is unchanged"
  status=1
fi
if ! docker compose pull bgutil; then
  log "ERROR: bgutil image pull failed"
  status=1
fi

# Apply whatever is pending, whether or not the steps above succeeded.
if ! docker compose up -d --no-deps bgutil; then
  log "ERROR: could not start/recreate bgutil"
  status=1
fi

new_image=$(image_fingerprint)
log "bot image:"; echo "$new_image"
if [[ "$old_running" == "not running" ]]; then
  log "bot is not running; leaving it stopped (start it with: docker compose up -d)"
elif [[ "$new_image" == "no image" || "$new_image" == "unknown" ]]; then
  log "ERROR: cannot read the bot image; not recreating the bot"
  status=1
elif [[ "$old_running" == "$new_image" ]]; then
  log "bot is up to date; not restarting it"
else
  diff <(echo "$old_running") <(echo "$new_image") | grep '^[<>]' | sed 's/^</  old:/; s/^>/  new:/' || true
  log "bot differs from the image; recreating it"
  if ! docker compose up -d --no-deps --force-recreate bot; then
    log "ERROR: recreating the bot failed; trying to start it again"
    docker compose up -d --no-deps bot || true
    status=1
  fi
fi

exit "$status"
