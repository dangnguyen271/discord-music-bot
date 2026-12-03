# Manual test checklist

Run in a private test server first, then once in the real server. Join a voice channel before testing playback.

## Sources (`/play`)
- [ ] YouTube video URL
- [ ] YouTube playlist URL (all tracks queued)
- [ ] YouTube Music URL
- [ ] Spotify track URL
- [ ] Spotify album URL
- [ ] Spotify playlist URL
- [ ] SoundCloud URL
- [ ] Direct `.mp3` URL
- [ ] Plain-text search (autocomplete suggestions appear, picking one plays it)
- [ ] `/play next:True` puts the track at the front of the queue

## Commands
- [ ] `/queue` (and `/queue page:2` with a long queue)
- [ ] `/skip`
- [ ] `/pause` and `/resume`
- [ ] `/stop` clears the queue and leaves the channel
- [ ] `/nowplaying` posts the panel in the current text channel
- [ ] `/volume` at 0, 100, 150; value is remembered next session
- [ ] `/seek` with `1:23`, `83` and `1:02:03`; invalid input is refused politely
- [ ] `/loop` off / track / queue
- [ ] `/shuffle`
- [ ] `/remove` valid and invalid position
- [ ] `/move from:3` makes track 3 play next; `/move from:1 to:99` sends it to the end; `/move from:99` replies (only to you) "There's no track at position 99."
- [ ] `/autoplay` on and off
- [ ] `/playlist save`, `/playlist load`, `/playlist list`, `/playlist show`, `/playlist delete`
- [ ] `/playlist save` with an existing name overwrites; autocomplete lists names
- [ ] Commands are refused for users not in the bot's voice channel

## Now-playing panel buttons
- [ ] Pause/resume
- [ ] Skip
- [ ] Stop
- [ ] Loop (cycles modes)
- [ ] Shuffle
- [ ] Buttons still work after a bot restart (persistent view)
- [ ] "Suggested next…" dropdown appears a few seconds after a YouTube track starts (up to 10, none already queued or recently played); picking one replies "Added … — position N", adds it to the end of `/queue` and drops it from the dropdown; after a restart, picking from an old panel says "That suggestion has expired."

## Voice behaviour
- [ ] Busy in another voice channel: a second user asking from a different channel is refused
- [ ] Bot idle in channel A: `/play` from channel B moves it
- [ ] Bot leaves after 1 minute alone in the channel
- [ ] Bot leaves after 10 minutes idle or paused
- [ ] Admin disconnects the bot from voice: it recovers and can join again on the next `/play`

## Autoplay
- [ ] Autoplay on: when the queue ends, a related track starts
- [ ] Autoplay off: playback ends and the bot idles
- [ ] The autoplay setting persists across a bot restart

## Wrap
- [ ] Play a track for over 30 s, then skip: `/wrap` shows 1 play with its title, artist and you as top listener
- [ ] Skip a track within 30 s: `/wrap` does not count it
- [ ] `/wrap user:<member>` shows only that member's plays and no "Top listeners"
- [ ] `/wrap` in a server with no plays in the last 7 days replies (only to you) "No plays recorded in the last 7 days yet."
- [ ] `/wrap period:` offers Week, Month, 3 months, Year; `period:Year` shows "🎧 Yearly wrap", footer "Last 365 days" and "Busiest weekday"
- [ ] Plays survive a bot restart

## Edge cases
- [ ] Queue-full notice (500 tracks) shows "Added N of M — queue full" / "Queue is full"
- [ ] A playlist containing an unavailable/private video skips it and continues with the rest

## Operations
- [ ] Crash restart: `sudo kill -9 $(docker inspect -f '{{.State.Pid}}' musicbot-bot-1)` from the host (not `docker kill`, which counts as a manual stop so `unless-stopped` will not restart it): Docker restarts it within seconds
- [ ] `docker compose restart bot` → bot leaves voice, panel buttons disabled, and comes back online
- [ ] Reboot: the bot comes back online by itself (Docker enabled at boot)
- [ ] `systemctl --user list-timers` shows `musicbot-update.timer`
- [ ] `deploy/update.sh --dry-run` prints the running and image versions and exits 0
- [ ] `deploy/update.sh` with nothing new: "bot is up to date; not restarting it"
- [ ] `/wrap` busiest day follows Vietnam time (`docker compose exec bot date` shows `+07`)
- [ ] After any davey / discord.py change: verify audio is actually audible (the bot showing "speaking" is not enough)

## Donate
- [ ] `/donate` replies publicly with the three-line donate text (Vietnamese diacritics intact)
- [ ] Play 3 songs (any source, autoplay included): the donate text is posted in the music channel when the 3rd starts, and again at the 6th
- [ ] `/donate auto:off` replies publicly "Automatic donate messages are now **off** for this server." (no donate text); play 3+ songs: nothing is posted; plain `/donate` still works
- [ ] `/donate auto:on`: the message returns after 3 more songs; the setting survives a bot restart
- [ ] A song resumed after a dropped stream does not count as a new song
- [ ] After the bot leaves the voice channel and rejoins, the count starts again from 0
