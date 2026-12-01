#!/usr/bin/env bash
# Daily dependency update. Usage: deploy/update.sh [--dry-run]
#
# Upgrades ONLY yt-dlp[default], yt-dlp-ejs and bgutil-ytdlp-pot-provider, the
# bgutil docker image and deno. Restarts musicbot.service only if something changed.
#
# DO NOT upgrade davey or discord.py here. davey is pinned to 0.1.7 in pyproject.toml
# because davey 0.2.0 makes voice silent with discord.py 2.7.1 (the bot shows as
# speaking but nobody hears audio).
set -euo pipefail

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

cd "$(dirname "$0")/.."
UV="$HOME/.local/bin/uv"
DENO="$HOME/.deno/bin/deno"
PY=.venv/bin/python
IMAGE=brainicism/bgutil-ytdlp-pot-provider
PKGS=(yt-dlp yt-dlp-ejs bgutil-ytdlp-pot-provider)

log() { echo "[update $(date '+%F %T')] $*"; }

versions() {
  "$UV" pip freeze --python "$PY" | grep -iE '^(yt-dlp|yt-dlp-ejs|bgutil-ytdlp-pot-provider)==' | sort || true
}
image_id() {
  local id
  id=$(docker image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null) || id=none
  echo "${id:-none}"
}
deno_version() { "$DENO" --version | head -1; }

old_versions=$(versions)
old_image=$(image_id)
old_deno=$(deno_version)

if (( DRY_RUN )); then
  log "dry run: nothing will be changed"
  log "current packages:"; echo "$old_versions"
  log "current $IMAGE image: $old_image"
  log "current deno: $old_deno"
  log "would run: uv pip install --python $PY -U 'yt-dlp[default]' ${PKGS[*]:1}"
  log "would run: docker pull $IMAGE (and deploy/bgutil.sh if the image changed)"
  log "would run: deno upgrade"
  log "would restart musicbot.service if any package, image or deno changed"
  exit 0
fi

"$UV" pip install --python "$PY" -U "yt-dlp[default]" yt-dlp-ejs bgutil-ytdlp-pot-provider
docker pull "$IMAGE"
new_image=$(image_id)
if [[ "$new_image" != "$old_image" ]]; then
  log "bgutil image changed: $old_image → $new_image; recreating container"
  deploy/bgutil.sh
fi
"$DENO" upgrade || log "deno upgrade failed (continuing)"

new_versions=$(versions)
new_deno=$(deno_version)
changed=0

for p in "${PKGS[@]}"; do
  o=$(grep -iE "^$p==" <<<"$old_versions" | cut -d= -f3 || true)
  n=$(grep -iE "^$p==" <<<"$new_versions" | cut -d= -f3 || true)
  if [[ "$o" != "$n" ]]; then
    log "$p: ${o:-none} → ${n:-none}"
    changed=1
  fi
done
if [[ "$old_deno" != "$new_deno" ]]; then log "deno: $old_deno → $new_deno"; changed=1; fi
if [[ "$old_image" != "$new_image" ]]; then changed=1; fi

if (( changed )); then
  log "something changed; restarting musicbot.service"
  systemctl --user restart musicbot.service
else
  log "nothing changed"
fi
