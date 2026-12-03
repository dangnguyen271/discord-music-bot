# Discord Music Bot — Spec

Status: agreed 2026-12-01 (grilling session). Personal bot for a few friends' servers.

## 1. Goal

A self-hosted Discord bot that plays audio in voice channels from YouTube (links, playlists, search),
YouTube Music, Spotify links, SoundCloud and direct audio URLs, controlled with slash commands.

## 2. Platform & stack

| Concern | Decision |
|---|---|
| Host | This Linux box (home IP), always on |
| Process mgmt | **Docker compose** (`docker-compose.yml`): services `bot` and `bgutil`, `restart: unless-stopped` (restart on crash, start on boot with the Docker daemon); logs via `docker compose logs bot` |
| Language | Python **3.13**, managed by **uv** (project-pinned; in the image: `python:3.13.x-slim` + `uv sync --frozen`) |
| Discord lib | `discord.py[voice]==2.7.1` (pulls `davey` for mandatory DAVE voice E2EE, `PyNaCl`) |
| Extraction | `yt-dlp[default]` (includes `yt-dlp-ejs`) + **Deno ≥ 2.3** (JS runtime required by yt-dlp for YouTube; pinned in the `Dockerfile`) |
| PO tokens | `bgutil-ytdlp-pot-provider` plugin + its server as the compose `bgutil` service (no published port; the bot reaches `http://bgutil:4416`) |
| Audio | ffmpeg (Debian package in the image) |
| Storage | SQLite file (`data/musicbot.db`), stdlib `sqlite3` |
| Secrets | `.env` (git-ignored); `.env.example` committed |
| VCS | git, pushed to a **private GitHub repo** |
| Tests | pytest (+ pytest-asyncio) for pure logic, written test-first; manual checklist for voice |

## 3. Scope of servers

Multi-guild capable; each guild has an independent player, queue and settings.

## 4. Sources

| Input | Behaviour |
|---|---|
| YouTube / YouTube Music video URL | Queue that track |
| YouTube / YouTube Music playlist URL | Queue up to **200** entries (flat extraction); unavailable/private entries skipped |
| Video URL that also has `list=` | Queue the video only (not the playlist) |
| Plain text | YouTube search (see §6 autocomplete); top result if no suggestion picked |
| Spotify track / album / playlist URL | Read `open.spotify.com/embed/{type}/{id}` page (`__NEXT_DATA__` JSON) → "artist – title" strings → queued as **lazy search tracks** resolved on YouTube at play time. No Spotify account/API |
| SoundCloud track / set URL | Via yt-dlp (no auth) |
| Direct audio URL (`.mp3`, `.ogg`, `.m4a`, `.flac`, `.wav`, `.opus`, or anything else yt-dlp's generic extractor accepts) | Played as-is |

### 4.1 Failure fallback chain (per track, at play time)

1. yt-dlp with default YouTube clients (PO-token provider active).
2. Retry with alternate YouTube player clients (configurable list in `config.py`).
3. SoundCloud search `scsearch1:"<artist> <title>"`.
4. Give up: post an error (public: "Couldn't play X, skipping") and advance the queue.

No Google account cookies are used.

### 4.2 Stream URL lifetime

Stream URLs are resolved **at play time**, never at enqueue time (YouTube URLs expire after a few hours).

## 5. Permissions & voice rules

- Anyone in the **same voice channel as the bot** may use every control command.
- `/play` from a user not in a voice channel → ephemeral error.
- Bot not connected → joins the user's channel.
- Bot in another channel of the same guild:
  - if it is **idle** (nothing playing) or **alone** → moves to the user's channel;
  - otherwise → ephemeral refusal: "I'm busy in #<channel> — join there."
- Control commands from a user not in the bot's channel → ephemeral refusal.
- Bot needs **Connect** and **Speak** in the target channel; missing perms → ephemeral error.

## 6. Commands (slash only; no Message Content intent)

Intents: `guilds`, `voice_states`.

| Command | Behaviour |
|---|---|
| `/play query:<text> [next:bool]` | Resolve and enqueue (append, or insert at front when `next`). `query` has **autocomplete**: up to 5 YouTube results ("Title — Channel (m:ss)"), value = video URL. Autocomplete must answer within Discord's 3 s window; on timeout return no suggestions (typing raw text still works). Starts playback if idle |
| `/queue [page]` | Paginated queue (10/page), total duration, loop/autoplay state |
| `/skip` | Skip current track |
| `/pause`, `/resume` | Pause / resume |
| `/stop` | Clear queue, stop, disconnect, remove now-playing panel buttons |
| `/nowplaying` | (Re)post the now-playing panel |
| `/volume level:<0–100>` | Set volume %, applies immediately; remembered per guild (default 100). At 100% an Opus stream (e.g. YouTube format 251) is passed through to Discord without re-encoding; other volumes/codecs are decoded, scaled and re-encoded with music-tuned Opus settings. Changing volume across 100% restarts the current track from its position (brief blip) |
| `/seek position:<"1:23" \| "83" \| "1:02:03">` | Seek within current track; rejected for live streams or beyond duration |
| `/loop mode:<off\|track\|queue>` | Loop mode (resets to off when bot disconnects) |
| `/shuffle` | Shuffle upcoming queue (not the current track) |
| `/remove position:<int>` | Remove upcoming item (1-based as shown in `/queue`) |
| `/move from:<int> [to:<int>]` | Move an upcoming item; `to` defaults to 1 (play next), past the end → last. Replies "Moved <track> to play next" / "to position N"; bad `from` → ephemeral "There's no track at position N." |
| `/autoplay enabled:<bool>` | Toggle autoplay; remembered per guild (default **off**) |
| `/playlist save name:<text>` | Save current track + upcoming queue as a guild playlist (overwrites same name after confirm-free replace) |
| `/playlist load name:<text> [next:bool]` | Enqueue saved playlist (autocomplete on name) |
| `/playlist list` | List guild playlists with track counts |
| `/playlist show name:<text>` | Show tracks in a playlist |
| `/playlist delete name:<text>` | Delete a playlist |
| `/wrap [period] [user]` | Stats for the last week, month, 3 months or year, for the server or one member (see §18) |
| `/donate [auto:on\|off]` | Post the donate text + payment QR. The same message is also posted automatically after every 3rd song start in a server. `auto` toggles that automatic message per guild (default **on**, anyone may change it, public reply, no donate text posted); the 3-song count restarts on toggle |

Replies: success messages **public** ("Added **X** (3:45) — position 4"); errors **ephemeral**.

## 7. Now-playing panel

- One message per guild in the channel where playback was started; on each new track the
  existing panel is **edited** (re-posted if deleted).
- Embed: title (link), channel/artist, thumbnail, requester, progress bar `▬▬▬🔘▬▬▬▬ 1:23 / 3:45`
  (updated on track change and on button press; not live-ticking), loop mode, autoplay, volume, queue length.
- Buttons: ⏯ pause/resume, ⏭ skip, ⏹ stop, 🔁 cycle loop (off→track→queue), 🔀 shuffle.
  Buttons follow the same voice-channel permission rule (ephemeral refusal otherwise).
- "Suggested next…" dropdown under the buttons: up to 10 tracks from the current track's YouTube Mix
  (flat, entries 2–30), excluding tracks already queued, the current track and the played history
  (last 50). Fetched in the background after each track starts (the panel shows up without it first);
  omitted when the track isn't a YouTube video or nothing is found. Option: "Title — Uploader"
  (≤100 chars), duration as description. Picking one appends it to the **end** of the queue
  (requester = picker; reply "Added **Title** (m:ss) — position N") and removes it from the dropdown.
  Same voice-channel rule as the buttons; a pick that is no longer offered (e.g. after a restart or
  a track change) gets an ephemeral "That suggestion has expired."
- On stop/disconnect the panel's buttons are disabled and the dropdown is removed.

## 8. Autoplay

When enabled and the queue empties after a track finishes: fetch the YouTube Mix
`https://www.youtube.com/watch?v=<id>&list=RD<id>` (flat, entries 2–11), pick the first entry not
in the guild's **played history** (last 50 video IDs), enqueue it (requester shown as "Autoplay").
If the last track wasn't a YouTube video or no candidate is found, stop normally.

## 9. Idle / disconnect

- **Alone** (no non-bot members in channel) for **60 s** → disconnect.
- **Idle** (nothing playing — empty queue, or paused) for **10 min** → disconnect.
- On disconnect (any cause, including being kicked/moved by an admin): clear queue, reset loop,
  disable panel buttons, release voice resources.

## 10. Limits

- Queue max **500** items (current excluded). Over-cap adds are truncated with a notice ("Added 120 of 200 — queue full").
- Playlist/album import max **200** entries per command.
- No track length limit. Live streams allowed (no seek).
- Saved playlist max 500 tracks; name 1–50 chars, case-insensitive unique per guild.

## 11. Persistence

- **Not persisted:** queue, current track, loop mode, played history (lost on restart).
- **Persisted (SQLite):** saved playlists (per guild, shared by all members), guild settings
  (`autoplay`, `volume`, `donate_auto`), play history for `/wrap` (rolling 365 days, see §18).
- Saved playlist tracks store `title`, `url` (or lazy search query for unresolved Spotify items), `duration`.

## 12. Operations

- Docker compose runs the bot (non-root, `./data` mounted at `/app/data`, `TZ=Asia/Ho_Chi_Minh`,
  `stop_grace_period: 30s`; SIGTERM → graceful close) and bgutil, both `restart: unless-stopped`.
  `deploy/install.sh` builds, starts both and installs the update timer.
- `systemd --user` timer `musicbot-update.timer` daily **05:00 Asia/Ho_Chi_Minh** → `deploy/update.sh`: rebuild the bot
  image (`--pull`, upgrading only `yt-dlp`, `yt-dlp-ejs`, `bgutil-ytdlp-pot-provider`; never `davey` /
  `discord.py`, the build fails if they moved), `docker compose pull bgutil` + `up -d` (recreated only if
  its image changed), and recreate the bot **only if it is running and differs from the new image**
  (those versions, Python, Deno or code). Failed build/pull: running bot untouched, non-zero exit;
  pending changes are applied on the next run.
- Logging: Python `logging` to stdout (Docker `json-file` log driver, 10 MB × 3), INFO default;
  `LOG_LEVEL` env override.
- Slash commands: synced to `DEV_GUILD_ID` when set (instant), globally otherwise.

## 13. Configuration (`.env`)

| Var | Required | Default |
|---|---|---|
| `DISCORD_TOKEN` | yes | — |
| `DEV_GUILD_ID` | no | unset (global sync) |
| `DB_PATH` | no | `data/musicbot.db` (compose sets `/app/data/musicbot.db`) |
| `POT_PROVIDER_URL` | no | `http://127.0.0.1:4416` (compose sets `http://bgutil:4416`) |
| `LOG_LEVEL` | no | `INFO` |

## 14. Testing

- Unit tests (TDD): queue, input classification, Spotify embed parsing (saved HTML fixture),
  resolver (fake extractor), storage, idle policy, voice guard, timestamp parsing, progress bar, player state machine (fake voice client).
- Manual checklist `docs/MANUAL_TEST.md` run in a private test server before calling v1 done.

## 15. Manual steps (owner)

1. Discord Developer Portal: create application + bot, copy token, invite with scopes `bot applications.commands`, perms Connect, Speak, Send Messages, Embed Links, View Channel.
2. Install Docker + compose (`docker.io docker-compose-v2`), add user to `docker` group, `systemctl enable docker`.
3. Create a private GitHub repo.

## 16. Known risks

- YouTube changes frequently → occasional failures; mitigated by daily updates, PO tokens, fallback chain.
- Spotify embed page is undocumented and may change or truncate long playlists.
- discord.py has had no release since 2.7.1 (Mar 2026); pin `davey` to a known-good version and verify voice early (Task 2).

## 17. Defaults chosen without explicit discussion (change freely)

- Volume range 0–100 (above 100% clipped audibly), default 100, persisted per guild; volumes stored above 100 are read as 100.
- Paused counts as idle for the 10-minute timer.
- Loop mode resets on disconnect.
- Progress bar is refreshed on events, not live-ticking (avoids rate limits).
- Saving a playlist with an existing name overwrites it.

## 18. Wrap (week, month, 3 months, year)

- **Play history:** a track counts as one *play* once it has played **≥ 30 s** (position-based,
  paused time excluded; a seek counts by position reached). Recorded once when the play ends
  (natural end, skip, stop, error, disconnect) with the seconds listened. Resumes after a premature
  end belong to the same play; a loop-track replay is a new play; autoplay tracks count (no requester).
- Stored per play: guild, start time (unix), song key (YouTube video id, else URL, else lowercased
  title), title, artist, requester, duration, seconds listened.
- **Artist:** the uploader with a trailing " - Topic", "VEVO" or "Official" / "Official (Artist)
  Channel" stripped; for Spotify tracks the Spotify artist; with no uploader, the part of the title
  before " - ", else "Unknown". Stored NFC-normalised; artists are grouped case-insensitively and
  shown with their latest spelling.
- **Retention:** rolling 365 days (the longest period); older rows are deleted at startup and hourly.
  About 200 bytes per play on disk: ~5 MB a year at ~75 plays a day.
- **`/wrap [period] [user]`** (guild only, no voice requirement): `period` is Week (7 days, default),
  Month (30 days), 3 months (90 days) or Year (365 days). Public embed "🎧 <Weekly | Monthly | 3-month |
  Yearly> wrap — <server name>" (or "— <member display name>" with `user`, counting only that member's
  requests) over the last N days, footer "Last N days", with fields: Plays & listening time ("42 plays · 2h 13m"), Top songs (5), Top artists (5),
  Top listeners (3, mentions; server view only), Busiest day (weekday in Vietnam time: the bot container runs with `TZ=Asia/Ho_Chi_Minh`; named
  "Busiest weekday" for periods longer than a week).
  Rankings: most plays first, ties to the most recently played; songs grouped by song key and shown
  with their latest title; titles cut to 60 characters. No plays in the period → ephemeral
  "No plays recorded in the last N days yet." (with `user`: "No plays requested by <display name> in
  the last N days.")
