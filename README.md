# musicbot

A personal Discord music bot for a few friends' servers. Plays YouTube, YouTube Music, Spotify (track/album/playlist, resolved to YouTube), SoundCloud and direct audio URLs, with a queue, a now-playing control panel with "Suggested next" picks, per-server volume and autoplay, shared saved playlists, and a `/wrap` of the last 7 days.

## Setup

### 1. Discord application
1. In the [Developer Portal](https://discord.com/developers/applications) create an application, open the **Bot** tab, click **Reset Token** and paste the token into `.env` as `DISCORD_TOKEN`. Never commit it.
2. If you turn **Public Bot** off, also set **Installation → Install Link** to **None**.
3. Under **Installation**, use **Guild Install** with scopes `bot` and `applications.commands`, and permissions: View Channels, Send Messages, Embed Links, Connect, Speak. Open the generated link to add the bot to a server.
4. For instant slash-command sync while developing: Discord **Settings → Advanced → Developer Mode**, right-click your server, **Copy Server ID**, and put it in `.env` as `DEV_GUILD_ID`. Leave it unset to sync globally.

### 2. Prerequisites
- `ffmpeg` (`sudo apt install ffmpeg`)
- Docker (`sudo apt install docker.io`) and your user in the `docker` group (`sudo usermod -aG docker $USER`, then log in again)
- [uv](https://docs.astral.sh/uv/)
- [deno](https://deno.com/) (used by yt-dlp to solve YouTube challenges)

### 3. Install
```bash
git clone <repo> ~/discord-music-bot && cd ~/discord-music-bot
cp .env.example .env        # then fill in DISCORD_TOKEN (and DEV_GUILD_ID)
uv sync
deploy/bgutil.sh            # starts the PO-token provider container
```

`.env` options: `DISCORD_TOKEN` (required), `DEV_GUILD_ID`, `DB_PATH` (default `data/musicbot.db`), `POT_PROVIDER_URL` (default `http://127.0.0.1:4416`), `LOG_LEVEL` (default `INFO`).

## Run

Foreground, for testing:
```bash
uv run python -m musicbot
```

As a service (starts on boot, restarts on failure):
```bash
deploy/install.sh                                   # installs and enables the systemd user units
systemctl --user start musicbot.service musicbot-update.timer
sudo loginctl enable-linger $USER                   # keep running when logged out / after reboot
journalctl --user -u musicbot -f                    # follow logs
```

### Updating
`musicbot-update.timer` runs `deploy/update.sh` daily at 05:00. It upgrades `yt-dlp`, `yt-dlp-ejs` and `bgutil-ytdlp-pot-provider`, pulls the bgutil image (recreating the container if it changed) and upgrades deno, then restarts the bot only if something changed. Run it by hand with `deploy/update.sh`; `deploy/update.sh --dry-run` only shows current versions.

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
| `/autoplay <on/off>` | Keep playing related tracks when the queue ends |
| `/playlist save\|load\|list\|show\|delete` | Shared saved playlists per server |
| `/wrap [user]` | Top songs, artists and listeners of the last 7 days (server or one member) |
| `/donate` | Show the donation details (also posted automatically after every 3rd song) |

The bot leaves after 1 minute alone in a channel, or after 10 minutes idle or paused.

## Troubleshooting
- **YouTube "Sign in to confirm you're not a bot"**: check the bgutil container is running (`docker ps`; restart with `deploy/bgutil.sh`), then run `deploy/update.sh` to get the latest yt-dlp.
- **Spotify links fail**: the bot parses Spotify's embed page, which is undocumented. Its format has probably changed and the parser in `src/musicbot/spotify.py` needs updating.
- **Bot is "speaking" but nobody hears anything**: `davey` is pinned to `0.1.7` because `davey` 0.2.0 makes voice silent with `discord.py` 2.7.1. Do not upgrade `davey` or `discord.py` (the update script deliberately leaves them alone); reinstall with `uv sync` to restore the pin. After any change to either, verify audio is actually audible.
- **`docker: permission denied`**: your user is not in the `docker` group yet, or you have not logged in again since being added.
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
- `cogs/donate.py`, `donate.py`: `/donate`, the donate text and the every-3-songs counter
- `cogs/wrap.py`: `/wrap` command and hourly play-history pruning
- `deploy/`: systemd units, install, update and bgutil scripts
- `docs/`: `SPEC.md` and `MANUAL_TEST.md`
