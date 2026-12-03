# musicbot

A personal Discord music bot for a few friends' servers. Plays YouTube, YouTube Music, Spotify (track/album/playlist, resolved to YouTube), SoundCloud and direct audio URLs, with a queue, a now-playing control panel with "Suggested next" picks, per-server volume and autoplay, shared saved playlists, and a `/wrap` of the last week, month, 3 months or year.

## Setup

### 1. Discord application
1. In the [Developer Portal](https://discord.com/developers/applications) create an application, open the **Bot** tab, click **Reset Token** and paste the token into `.env` as `DISCORD_TOKEN`. Never commit it.
2. If you turn **Public Bot** off, also set **Installation → Install Link** to **None**.
3. Under **Installation**, use **Guild Install** with scopes `bot` and `applications.commands`, and permissions: View Channels, Send Messages, Embed Links, Attach Files (for the donate QR), Connect, Speak. Open the generated link to add the bot to a server.
4. For instant slash-command sync while developing: Discord **Settings → Advanced → Developer Mode**, right-click your server, **Copy Server ID**, and put it in `.env` as `DEV_GUILD_ID`. Leave it unset to sync globally.

### 2. Prerequisites
- Docker with the compose plugin (`sudo apt install docker.io docker-compose-v2`)
- Your user in the `docker` group (`sudo usermod -aG docker $USER`, then log out and in again)
- Docker starting on boot (`sudo systemctl enable docker`; usually already on)

The image brings its own Python 3.13, ffmpeg, [deno](https://deno.com/) (used by yt-dlp for YouTube) and the PO-token provider runs as a second container, so nothing else is needed on the host. For running outside Docker (development) see below.

### 3. Install
```bash
git clone <repo> ~/discord-music-bot && cd ~/discord-music-bot
cp .env.example .env        # then fill in DISCORD_TOKEN (and DEV_GUILD_ID)
deploy/install.sh           # builds the image, starts the bot + bgutil, installs the update timer
sudo loginctl enable-linger $USER   # run the update timer when logged out / after reboot
```

Stop any other instance of the bot using the same token first (a second instance breaks voice).
`deploy/install.sh` also removes the old `musicbot.service` systemd unit if it is installed.

`.env` options: `DISCORD_TOKEN` (required), `DEV_GUILD_ID`, `LOG_LEVEL` (default `INFO`). Under Docker, `DB_PATH` and `POT_PROVIDER_URL` are set by `docker-compose.yml` (the database is `data/musicbot.db` on the host) and the bot uses Vietnam time (`TZ=Asia/Ho_Chi_Minh`, for `/wrap`'s busiest day).

**Data directory:** the bot runs as a non-root user with UID/GID 1000 and writes `./data`. `deploy/install.sh` creates `data/` as you; if your UID is not 1000 (`id -u`), add `APP_UID=<uid>` and `APP_GID=<gid>` to `.env` before building. If `data/` was created by root, fix it with `sudo chown -R $USER: data`.

## Run

The bot and bgutil run under Docker compose with `restart: unless-stopped`: they restart after a crash and come back after a reboot.

```bash
docker compose up -d             # start (or apply a changed docker-compose.yml / .env)
docker compose up -d --build     # rebuild and start (may reuse cached yt-dlp layers; see below)
docker compose logs -f bot       # follow logs
docker compose restart bot       # restart the bot (leaves voice cleanly, panels are disabled)
docker compose stop bot          # stop it (stays stopped across reboots until `docker compose up -d`)
docker compose ps                # status
```

`docker compose up -d --build` may reuse cached yt-dlp layers, so it does not necessarily fetch a newer yt-dlp. After changing the code, deploy with `deploy/update.sh`: it rebuilds with fresh yt-dlp and recreates the bot because its code changed.

Outside Docker, for development (needs Python 3.13 via [uv](https://docs.astral.sh/uv/), ffmpeg, deno and a bgutil provider reachable at `POT_PROVIDER_URL`, e.g. `docker run -d --name bgutil-provider -p 127.0.0.1:4416:4416 brainicism/bgutil-ytdlp-pot-provider`):
```bash
uv sync
uv run --no-sync python -m musicbot
```
Never run it while the Docker bot is up with the same token.

### Updating
`musicbot-update.timer` (systemd user timer) runs `deploy/update.sh` daily at 05:00 Vietnam time (`Asia/Ho_Chi_Minh`). It rebuilds the bot image from a fresh base image, upgrading only `yt-dlp`, `yt-dlp-ejs` and `bgutil-ytdlp-pot-provider`, and pulls the bgutil image (recreating that container if it changed). It recreates the bot only if the running container differs from the new image (those versions, Python, deno or the bot's code) and only if the bot is running; a stopped bot stays stopped. A failed build or pull leaves the running bot alone and exits non-zero; anything left pending is applied on the next run. Run it by hand with `deploy/update.sh`; `deploy/update.sh --dry-run` only shows what is running and what is in the image. Timer logs: `journalctl --user -u musicbot-update`. Deno, uv and the Python patch version are pinned in the `Dockerfile` (`DENO_VERSION`, `UV_VERSION`, `PYTHON_VERSION`).

## Commands
| Command | What it does |
|---|---|
| `/play <query> [next]` | Play a URL or search text; `next` queues it at the front |
| `/queue [page]` | Show the queue |
| `/skip`, `/pause`, `/resume` | Playback control |
| `/stop` | Clear the queue and leave the voice channel |
| `/nowplaying` | Post the control panel (pause, skip, stop, loop, shuffle buttons, "Suggested next" dropdown) |
| `/volume <0-100>` | Set the volume (remembered per server; 100 gives the best quality) |
| `/seek <position>` | Jump to `1:23`, `83` or `1:02:03` |
| `/loop <off\|track\|queue>` | Loop mode |
| `/shuffle` | Shuffle upcoming tracks |
| `/remove <position>` | Remove a track from the queue |
| `/move <from> [to]` | Move a queued track; without `to` it plays next |
| `/autoplay <on/off>` | Keep playing related tracks when the queue ends |
| `/playlist save\|load\|list\|show\|delete` | Shared saved playlists per server |
| `/wrap [period] [user]` | Top songs, artists and listeners of the last week (default), month, 3 months or year (server or one member) |
| `/donate [auto]` | Show the donation details with the payment QR image attached (also posted automatically after every 3rd song). `auto: on\|off` turns that automatic message on or off for the server (default on; the count restarts when toggled) |

The bot leaves after 1 minute alone in a channel, or after 10 minutes idle or paused.

## Troubleshooting
- **YouTube "Sign in to confirm you're not a bot"**: check the bgutil container is running (`docker compose ps`; start it with `docker compose up -d`), then run `deploy/update.sh` to get the latest yt-dlp.
- **Spotify links fail**: the bot parses Spotify's embed page, which is undocumented. Its format has probably changed and the parser in `src/musicbot/spotify.py` needs updating.
- **Bot is "speaking" but nobody hears anything**: `davey` is pinned to `0.1.7` because `davey` 0.2.0 makes voice silent with `discord.py` 2.7.1. Do not upgrade `davey` or `discord.py` (the update script deliberately leaves them alone, and the image build fails if either one moved); rebuild with `docker compose build bot` (or `uv sync` outside Docker) to restore the pin. After any change to either, verify audio is actually audible.
- **yt-dlp fails with a Deno / JS runtime error**: Deno is pinned in the `Dockerfile` (`DENO_VERSION`). Bump it if yt-dlp starts requiring a newer Deno, then run `deploy/update.sh`.
- **`docker: permission denied`**: your user is not in the `docker` group yet, or you have not logged in again since being added.
- **`unable to open database file`**: the container user (UID 1000 by default) cannot write `data/`; see "Data directory" above.
- **Slash commands missing**: with `DEV_GUILD_ID` unset, global sync can take a while; set it for instant sync in one server.

## Architecture
- `__main__.py`: entry point, logging setup
- `bot.py`: bot class, startup, command sync, cog loading
- `config.py`: `.env` settings
- `models.py`: `Track` and shared data types
- `classify.py`: decides what kind of input a query is (URL type or search)
- `resolver.py`: turns a query into tracks, with the fallback chain
- `ytdl.py`: yt-dlp wrapper (search, extraction, PO tokens)
- `spotify.py`: Spotify embed-page scraper
- `queue.py`: track queue with loop and shuffle
- `player.py`: per-guild playback state machine over the voice client
- `policy.py`: voice guard and idle/alone timeout rules
- `storage.py`: SQLite for settings, saved playlists and the 7-day play history
- `wrap.py`: `/wrap` embed formatting
- `panel.py`: now-playing embed, buttons, suggestions dropdown, progress bar
- `cogs/music.py`: playback slash commands and panel controls
- `cogs/panel_manager.py`: posting/editing the panel and fetching its suggestions
- `cogs/playlists.py`: `/playlist` command group
- `cogs/donate.py`, `donate.py`: `/donate`, the donate text, the payment QR (`assets/donate_qr.png`, packaged with the wheel) and the every-3-songs counter
- `cogs/wrap.py`: `/wrap` command and hourly play-history pruning
- `Dockerfile`, `docker-compose.yml`: the bot image and the bot + bgutil services
- `deploy/`: install and update scripts, systemd user timer for the daily update
- `docs/`: `SPEC.md` and `MANUAL_TEST.md`
