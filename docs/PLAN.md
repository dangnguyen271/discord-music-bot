# Discord Music Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A self-hosted, slash-command Discord music bot that plays YouTube/YouTube Music/Spotify/SoundCloud/direct audio in voice channels, per [SPEC.md](SPEC.md).

**Architecture:** Pure, unit-tested core (queue, input classification, Spotify parsing, policies, storage) under `src/musicbot/`, wrapped by thin async adapters for yt-dlp and Discord voice. One `GuildPlayer` per guild drives an ffmpeg→discord.py audio pipeline; cogs map slash commands and the now-playing panel onto players. Runs as a systemd user service beside a Dockerised PO-token provider.

**Tech Stack:** Python 3.13 (uv), discord.py[voice] 2.7.1 (+davey), yt-dlp[default] + Deno, bgutil-ytdlp-pot-provider, ffmpeg, SQLite, aiohttp, pytest + pytest-asyncio.

**Spec:** [docs/SPEC.md](SPEC.md)

## Global Constraints

- Python `==3.13.*` via `uv python pin 3.13`; never use system Python 3.14 for the bot.
- `discord.py[voice]==2.7.1`; pin `davey` to the exact version verified in Task 2.
- yt-dlp needs Deno ≥ 2.3 on `PATH` (`~/.deno/bin`).
- PO token provider at `POT_PROVIDER_URL` (default `http://127.0.0.1:4416`), passed as yt-dlp extractor arg `youtubepot-bgutilhttp:base_url`.
- Intents: `guilds`, `voice_states` only. Slash commands only.
- Limits: queue 500 (excluding current), import 200, saved playlist 500 tracks, playlist name 1–50 chars, volume 0–150 (default 100).
- Timers: alone 60 s, idle (empty or paused) 600 s.
- Autocomplete: max 5 results, must return within 2.5 s (else `[]`); choice name ≤ 100 chars.
- Errors are ephemeral; successes are public.
- Stream URLs are resolved only at play time.
- All blocking yt-dlp calls run via `asyncio.to_thread`.
- `.env` is git-ignored; never commit tokens.
- The systemd service runs `uv run --no-sync` (the updater upgrades yt-dlp inside `.venv` without touching `uv.lock`).

## Review Focus

1. **Track queued hours ago**: the stream URL must not be stale. It is fetched at play time, not at enqueue time. → Task 7 `test_resolve_never_fetches_streams`, Task 10 `test_stream_resolved_at_play_time`.
2. **Slow or failing YouTube search in autocomplete**: return no suggestions within 2.5 s, and `/play <raw text>` still works. → Task 6 `test_search_timeout_returns_empty`.
3. **Unavailable/private/age-restricted track mid-queue or in a playlist**: skip it, post an error, keep playing. → Task 6 `test_flat_playlist_skips_unavailable`, Task 10 `test_failed_track_emits_error_and_advances`.
4. **Bot kicked or disconnected by an admin**: the queue clears, the panel is disabled, and the next `/play` rejoins cleanly. → Task 10 `test_external_disconnect_resets_state`.
5. **Two friends spam `/play` at once**: one voice connection, both tracks queued in order. → Task 10 `test_concurrent_enqueue_connects_once`.

## File Structure

```
pyproject.toml  .python-version  .env.example  .gitignore  README.md
src/musicbot/
  __main__.py        entry: config + logging + run bot
  config.py          Settings from env
  bot.py             MusicBot(commands.Bot): intents, setup_hook, sync
  models.py          Track, StreamInfo, LoopMode
  queue.py           TrackQueue (pure)
  classify.py        classify(text) -> ClassifiedInput (pure)
  spotify.py         embed HTML parsing + fetch
  ytdl.py            YtdlSource: search / resolve_url / stream / related
  resolver.py        Resolver: text -> ResolveResult
  storage.py         SQLite: guild settings + saved playlists
  policy.py          parse_timestamp, format_duration, progress_bar, decide_voice, IdleTracker (pure)
  player.py          GuildPlayer, PlayerManager, PlayerEvent
  panel.py           PanelState, build_panel_embed, PanelView
  cogs/music.py      playback slash commands, autocomplete, idle loop, voice-state listener
  cogs/playlists.py  /playlist group
tests/  (one test_<module>.py per module; fixtures/ for Spotify HTML)
deploy/  musicbot.service  musicbot-update.service  musicbot-update.timer  update.sh  bgutil.sh
docs/  SPEC.md  PLAN.md  MANUAL_TEST.md
```

---

### Task 0: Owner setup (manual — the user does this)

- [ ] **Step 1:** Discord Developer Portal → New Application → Bot → Reset Token → copy it. Under Installation/OAuth2 choose scopes `bot` and `applications.commands`, and permissions View Channel, Send Messages, Embed Links, Connect, Speak. Open the URL and invite the bot to your server. Also create a private test server and invite it there. Enable Developer Mode in Discord, then right-click the test server → Copy Server ID (this is `DEV_GUILD_ID`).
- [ ] **Step 2:** `sudo apt install -y ffmpeg` then install Docker Engine (docs.docker.com/engine/install) and run `sudo usermod -aG docker $USER`, then re-login. Verify: `ffmpeg -version` and `docker run --rm hello-world`.
- [ ] **Step 3:** Create an empty **private** GitHub repo `discord-music-bot`.

### Task 1: Project scaffold & config

**Files:** Create `pyproject.toml`, `.python-version`, `.gitignore`, `.env.example`, `src/musicbot/__init__.py`, `src/musicbot/config.py`, `tests/test_config.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Settings: discord_token: str; dev_guild_id: int | None; db_path: str; pot_provider_url: str; log_level: str`, `def load_settings(env: Mapping[str, str]) -> Settings` (raises `ValueError("DISCORD_TOKEN is required")`).

- [ ] **Step 1:** Install user-level tools: `curl -LsSf https://astral.sh/uv/install.sh | sh` and `curl -fsSL https://deno.land/install.sh | sh`. Verify with `uv --version` and `deno --version` (≥ 2.3).
- [ ] **Step 2:** In the repo, run `git init`, `uv init --package --name musicbot`, `uv python pin 3.13`, `uv add "discord.py[voice]==2.7.1" "yt-dlp[default]" bgutil-ytdlp-pot-provider aiohttp python-dotenv` and `uv add --dev pytest pytest-asyncio`. Set `[tool.pytest.ini_options] asyncio_mode = "auto"`, `testpaths = ["tests"]`. `.gitignore` covers `.env`, `.venv/`, `data/`, `__pycache__/`. `.env.example` lists the variables from SPEC §13.
- [ ] **Step 3: Failing tests** in `tests/test_config.py`:
```python
def test_defaults():
    s = load_settings({"DISCORD_TOKEN": "t"})
    assert (s.dev_guild_id, s.db_path, s.pot_provider_url, s.log_level) == (None, "data/musicbot.db", "http://127.0.0.1:4416", "INFO")
def test_dev_guild_parsed():
    assert load_settings({"DISCORD_TOKEN": "t", "DEV_GUILD_ID": "123"}).dev_guild_id == 123
def test_missing_token():
    with pytest.raises(ValueError, match="DISCORD_TOKEN"): load_settings({})
```
- [ ] **Step 4:** Run `uv run pytest tests/test_config.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 5:** Implement `load_settings` in `config.py`.
- [ ] **Step 6:** Run `uv run pytest -v`. Expected: 3 passed.
- [ ] **Step 7:** Commit: `git add -A && git commit -m "chore: scaffold project and config"`.

> **Superseded:** the deployment parts of this task (systemd service, `deploy/bgutil.sh`) were replaced by Docker compose in Task 19; see README.md and docs/SPEC.md §12.

### Task 2: Stack spike — voice + extraction smoke test (de-risks DAVE, Python 3.13, PO tokens)

**Files:** Create `deploy/bgutil.sh`, `src/musicbot/__main__.py`, `src/musicbot/bot.py` (minimal; Task 11 fills it out)

**Interfaces:**
- Produces: `class MusicBot(commands.Bot)` with `__init__(self, settings: Settings)`; `main() -> None` in `__main__.py` (loads `.env` with python-dotenv, configures logging at `settings.log_level`, runs bot).

- [ ] **Step 1:** Write `deploy/bgutil.sh`. It runs `docker rm -f bgutil-provider; docker run -d --name bgutil-provider --restart unless-stopped -p 127.0.0.1:4416:4416 brainicism/bgutil-ytdlp-pot-provider`. Run it, then check `curl -s http://127.0.0.1:4416/ping`. Expected: a JSON response.
- [ ] **Step 2:** Run `uv run yt-dlp -v -f bestaudio --get-url "https://www.youtube.com/watch?v=dQw4w9WgXcQ"`. Expected: a googlevideo URL, and the verbose log shows the JS runtime `deno` and the PO token provider `bgutil:http` being used.
- [ ] **Step 3:** Write a temporary `/spike url:<str>` command in `bot.py`. It joins the caller's voice channel, gets the stream URL with yt-dlp (`bestaudio`) and plays it with `discord.FFmpegPCMAudio`. Sync commands to `DEV_GUILD_ID` in `setup_hook`.
- [ ] **Step 4:** Copy `.env.example` to `.env` and fill it in. Run `uv run python -m musicbot`, then use `/spike` with a YouTube URL in the test server. Expected: you hear audio, and the logs show no DAVE or encryption errors.
- [ ] **Step 5:** Record the working `davey` version (`uv pip show davey`). Pin it exactly with `uv add "davey==<ver>"`. If voice fails on 3.13 with a `davey` problem, try the previous `davey` release. If it still fails, stop and report: the fallback (py-cord 2.8.x) needs a user decision.
- [ ] **Step 6:** Remove `/spike`, then commit: `git commit -am "chore: verify voice + extraction stack, pin davey"`.

### Task 3: Models & TrackQueue

**Files:** Create `src/musicbot/models.py`, `src/musicbot/queue.py`, `tests/test_queue.py`

**Interfaces:**
- Produces:
  - `class LoopMode(Enum): OFF="off"; TRACK="track"; QUEUE="queue"`
  - `@dataclass class Track: title: str; url: str | None; query: str | None = None; duration: int | None = None; uploader: str | None = None; thumbnail: str | None = None; is_live: bool = False; requester_id: int | None = None; source: str = "youtube"`, plus the property `video_id -> str | None` (only for YouTube URLs). A *lazy* track has `url=None` and `query` set.
  - `@dataclass class StreamInfo: stream_url: str; http_headers: dict[str, str]; track: Track` (track with filled metadata)
  - `class TrackQueue(max_size: int = 500)`:
    - attributes `current: Track | None` and `loop: LoopMode`
    - `add(tracks: list[Track], *, front: bool = False) -> int` returns the count added after truncating to capacity
    - `advance(*, skipped: bool = False) -> Track | None` sets and returns the new `current`
    - `shuffle() -> None`
    - `remove(position: int) -> Track` uses 1-based positions and raises `IndexError`
    - `clear() -> None` resets current, upcoming and loop
    - properties `upcoming -> list[Track]` (a copy) and `total_duration -> int`; `__len__` gives the upcoming count

- [ ] **Step 1: Failing tests:**
```python
def t(n): return Track(title=n, url=f"https://www.youtube.com/watch?v={n:0>11}", duration=60)
def test_add_and_advance_fifo(): q=TrackQueue(); q.add([t("a"),t("b")]); assert q.advance().title=="a" and q.advance().title=="b" and q.advance() is None
def test_add_front(): q=TrackQueue(); q.add([t("a")]); q.add([t("b"),t("c")], front=True); assert [x.title for x in q.upcoming]==["b","c","a"]
def test_cap_truncates(): q=TrackQueue(max_size=3); assert q.add([t(str(i)) for i in range(5)])==3 and len(q)==3
def test_loop_track_repeats_unless_skipped(): q=TrackQueue(); q.add([t("a"),t("b")]); q.advance(); q.loop=LoopMode.TRACK; assert q.advance().title=="a"; assert q.advance(skipped=True).title=="b"
def test_loop_queue_rotates(): q=TrackQueue(); q.add([t("a"),t("b")]); q.loop=LoopMode.QUEUE; assert [q.advance().title for _ in range(4)]==["a","b","a","b"]
def test_shuffle_keeps_current_and_items(): ...  # current unchanged; sorted titles equal
def test_remove_1_based(): q=TrackQueue(); q.add([t("a"),t("b")]); assert q.remove(2).title=="b"; pytest.raises(IndexError, q.remove, 5)
def test_video_id(): assert t("a").video_id=="0000000000a"; assert Track("x", "https://soundcloud.com/a/b", source="soundcloud").video_id is None
```
- [ ] **Step 2:** Run `uv run pytest tests/test_queue.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `models.py` and `queue.py` (with `collections.deque`). In QUEUE loop mode, `advance` appends the finished `current` to the back before popping. In TRACK mode it returns `current` unless `skipped`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: track model and queue`.

### Task 4: Input classification

**Files:** Create `src/musicbot/classify.py`, `tests/test_classify.py`

**Interfaces:**
- Produces: `class InputKind(Enum): YT_VIDEO, YT_PLAYLIST, SPOTIFY, SOUNDCLOUD, DIRECT_URL, SEARCH`; `@dataclass(frozen=True) class ClassifiedInput: kind: InputKind; value: str; spotify_type: str | None = None; spotify_id: str | None = None`; `def classify(text: str) -> ClassifiedInput` (raises `ValueError` on empty).

- [ ] **Step 1: Failing tests:** use a parametrized table of `(input, kind, value)`:
  - `youtu.be/dQw4w9WgXcQ`, `https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLx&t=5`, `https://music.youtube.com/watch?v=dQw4w9WgXcQ` and `https://youtube.com/shorts/dQw4w9WgXcQ` → `YT_VIDEO` with value `https://www.youtube.com/watch?v=dQw4w9WgXcQ`
  - `https://www.youtube.com/playlist?list=PLabc` and `https://music.youtube.com/playlist?list=OLAK5uy_x` → `YT_PLAYLIST` with value `https://www.youtube.com/playlist?list=<id>`
  - `https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC?si=z` → `SPOTIFY` with `spotify_type="track"` and `spotify_id="4uLU6hMCjMI75M1A2tKUQC"`; the same for `/intl-de/album/<id>` and `/playlist/<id>`
  - `https://soundcloud.com/artist/song` and `https://on.soundcloud.com/abc` → `SOUNDCLOUD`
  - `https://example.com/a.mp3` and `https://example.com/stream` → `DIRECT_URL`
  - `"  never gonna give you up "` → `SEARCH` with value `"never gonna give you up"`
  - `""` → `ValueError`
- [ ] **Step 2:** Run `uv run pytest tests/test_classify.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement with `urllib.parse`. Accept inputs without a scheme for known hosts (`youtu.be/...`).
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: classify play input`.

### Task 5: Spotify embed parsing

**Files:** Create `src/musicbot/spotify.py`, `tests/test_spotify.py`, `tests/fixtures/spotify_track.html`, `spotify_album.html`, `spotify_playlist.html`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class SpotifyItem: title: str; artist: str; duration_ms: int | None`, `class SpotifyError(Exception)`, `def parse_embed_html(html: str) -> list[SpotifyItem]`, `async def fetch_spotify(kind: str, spotify_id: str, session: aiohttp.ClientSession) -> list[SpotifyItem]` (GET `https://open.spotify.com/embed/{kind}/{id}` with a browser User-Agent; non-200 → `SpotifyError`).

- [ ] **Step 1:** Capture the fixtures with `curl -A "Mozilla/5.0" -s https://open.spotify.com/embed/{track|album|playlist}/<id> -o tests/fixtures/...` using one public track, one album and one editorial playlist (for example `37i9dQZF1DXcBWIGoYBM5M`). Then inspect the `__NEXT_DATA__` JSON to find the entity: a track entity has `title` and `artists`, while album and playlist entities have a `trackList[]` of `{title, subtitle, duration}`.
- [ ] **Step 2: Failing tests:**
  - `test_track_fixture`: one item, with title and artist equal to the captured values
  - `test_playlist_fixture`: `len(items) >= 20` and every item has a non-empty title and artist
  - `test_no_next_data_raises`: `parse_embed_html("<html></html>")` raises `SpotifyError`
- [ ] **Step 3:** Run `uv run pytest tests/test_spotify.py -v`. Expected: FAIL.
- [ ] **Step 4:** Implement it. Extract `<script id="__NEXT_DATA__" type="application/json">` with a regex, `json.loads` it, and read the entity under `props.pageProps.state.data.entity`. Use the paths the fixtures actually show. Join multiple artists with `", "`.
- [ ] **Step 5:** Run the tests. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: parse spotify embed pages`.

### Task 6: yt-dlp adapter

**Files:** Create `src/musicbot/ytdl.py`, `tests/test_ytdl.py`

**Interfaces:**
- Consumes: `Track` and `StreamInfo` (Task 3).
- Produces:
  - `class ExtractionError(Exception)`
  - `class Extractor(Protocol): def extract(self, url: str, opts: dict) -> dict` (sync)
  - `class YtDlpExtractor` (real implementation; `yt_dlp.YoutubeDL(opts).extract_info(url, download=False)`, re-raising `yt_dlp.utils.DownloadError` as `ExtractionError`)
  - `class YtdlSource(extractor: Extractor, pot_url: str, fallback_clients: list[list[str]] = FALLBACK_CLIENTS)` with these methods:
    - `async search(query: str, limit: int = 5, timeout: float = 2.5) -> list[Track]` (`ytsearch{limit}:` flat)
    - `async resolve_url(url: str, limit: int = 200) -> list[Track]` (single video → 1 track; playlist → flat entries, truncated to `limit`)
    - `async stream(track: Track) -> StreamInfo` (fallback chain, SPEC §4.1)
    - `async related(video_id: str, exclude: set[str]) -> Track | None` (Mix `list=RD<id>`, `playlist_items: "2:11"`, flat)
  - `FALLBACK_CLIENTS` is a module constant, a list of `player_client` lists tried in order. It starts as `[[], ["tv"], ["web_safari"]]`, where `[]` means yt-dlp's default; update it to whatever works in the Task 2 spike.
- All opts include `quiet`, `no_warnings` and `extractor_args["youtubepot-bgutilhttp"]["base_url"] = [pot_url]`. Stream opts use `format: "bestaudio/best"` and `noplaylist: True`.

- [ ] **Step 1: Failing tests** with a `FakeExtractor` that records `(url, opts)` and returns scripted dicts or raises:
  - `test_search_maps_entries`: entries → Tracks (title, url `https://www.youtube.com/watch?v=<id>`, duration, uploader)
  - `test_search_timeout_returns_empty`: the extractor sleeps 3 s; `await src.search("x", timeout=0.1) == []`
  - `test_flat_playlist_skips_unavailable`: entries titled `[Private video]` or `[Deleted video]`, or with `availability` other than `None`/`"public"`/`"unlisted"`, are dropped
  - `test_resolve_url_truncates_to_limit`
  - `test_stream_falls_back_through_clients`: the first two calls raise `ExtractionError`; the third returns a `url` → a `StreamInfo`, and the recorded opts show `player_client` lists in order
  - `test_stream_soundcloud_fallback`: all YouTube attempts fail → the next call URL starts with `scsearch1:` and the result's `track.source == "soundcloud"`
  - `test_stream_all_fail_raises`
  - `test_stream_lazy_track_searches_youtube_first`: a track with `url=None, query="a - b"` → first extract URL `ytsearch1:a - b`
  - `test_related_skips_excluded`
- [ ] **Step 2:** Run `uv run pytest tests/test_ytdl.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement it. Run every extract in `asyncio.to_thread`, and bound `search` with `asyncio.wait_for`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: yt-dlp adapter with fallback chain`.

### Task 7: Resolver

**Files:** Create `src/musicbot/resolver.py`, `tests/test_resolver.py`

**Interfaces:**
- Consumes: `classify` (Task 4), `SpotifyItem`/`SpotifyError` (Task 5), and `YtdlSource.search`/`resolve_url` (Task 6).
- Produces:
  - `class ResolveError(Exception)`, whose `str()` is a user-facing message
  - `@dataclass class ResolveResult: tracks: list[Track]; label: str; total_found: int`
  - `class Resolver(ytdl: YtdlSource, spotify_fetch: Callable[[str, str], Awaitable[list[SpotifyItem]]], import_cap: int = 200)` with `async resolve(text: str, requester_id: int) -> ResolveResult`
  - Labels are the track title for single items, and `"<n> tracks from <playlist/album title>"` otherwise.

- [ ] **Step 1: Failing tests** with fake ytdl and spotify functions:
  - `test_search_uses_top_result` (requester_id set on the track)
  - `test_search_no_results_raises` (message `No results for "<q>"`)
  - `test_spotify_playlist_becomes_lazy_tracks`: `url is None`, `query == "Artist - Title"`, `source == "search"`
  - `test_import_cap_200`: 250 items → 200 tracks, `total_found == 250`
  - `test_resolve_never_fetches_streams`: the fake ytdl's `stream` raises if it's called
  - `test_spotify_error_message`: `SpotifyError` → `ResolveError("Couldn't read that Spotify link")`
- [ ] **Step 2:** Run `uv run pytest tests/test_resolver.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: resolve play input into tracks`.

### Task 8: Storage

**Files:** Create `src/musicbot/storage.py`, `tests/test_storage.py`

**Interfaces:**
- Produces: `@dataclass class GuildSettings: autoplay: bool = False; volume: int = 100`, and `class PlaylistError(Exception)`. `class Storage(path: str)` creates the parent dir and the tables on init, and has these methods:
  - `get_settings(guild_id: int) -> GuildSettings`
  - `set_autoplay(guild_id: int, enabled: bool) -> None`
  - `set_volume(guild_id: int, volume: int) -> None`
  - `save_playlist(guild_id: int, name: str, tracks: list[Track], created_by: int) -> None`, which overwrites on a case-insensitive name match and raises `PlaylistError` if the name has the wrong length or the playlist has more than 500 tracks
  - `load_playlist(guild_id: int, name: str) -> list[Track] | None`
  - `list_playlists(guild_id: int) -> list[tuple[str, int]]`
  - `delete_playlist(guild_id: int, name: str) -> bool`
  - `playlist_names(guild_id: int, prefix: str, limit: int = 25) -> list[str]`
- Schema: `guild_settings(guild_id PK, autoplay INT, volume INT)`, `playlists(id PK, guild_id, name, name_key, created_by, UNIQUE(guild_id, name_key))` and `playlist_tracks(playlist_id FK ON DELETE CASCADE, pos, title, url, query, duration, source)`. Turn on `PRAGMA foreign_keys=ON`.

- [ ] **Step 1: Failing tests** (all on `tmp_path`):
  - default settings are `(False, 100)`, and they persist across a new `Storage` instance
  - save/load round-trip keeps order, lazy `query`, `url=None` and `duration`
  - saving `"Chill"` then `"chill"` overwrites, so `list_playlists` has 1 entry
  - playlists are isolated per guild
  - a 51-char name and 501 tracks both raise `PlaylistError`
  - deleting a missing playlist returns `False`
  - `playlist_names(g, "ch")` matches case-insensitively
- [ ] **Step 2:** Run `uv run pytest tests/test_storage.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement it with stdlib `sqlite3` (`check_same_thread=False`; the calls are tiny, so they're fine inline).
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: sqlite storage for settings and playlists`.

### Task 9: Pure policies & formatting

**Files:** Create `src/musicbot/policy.py`, `tests/test_policy.py`

**Interfaces:**
- Produces:
  - `parse_timestamp(s: str) -> int` (`"83"`, `"1:23"` and `"1:02:03"`; anything else raises `ValueError`)
  - `format_duration(sec: int | None) -> str` (`None` → `"?"`, `225` → `"3:45"`, `3723` → `"1:02:03"`)
  - `progress_bar(pos: int, dur: int | None, width: int = 12) -> str`
  - `class VoiceDecision(Enum): JOIN, OK, MOVE, REFUSE_NOT_IN_VC, REFUSE_BUSY, REFUSE_WRONG_VC`
  - `decide_voice(user_ch: int | None, bot_ch: int | None, *, bot_busy: bool, bot_alone: bool, wants_join: bool) -> VoiceDecision`
  - `class IdleTracker(alone_timeout: float = 60, idle_timeout: float = 600, clock: Callable[[], float] = time.monotonic)` with `update(*, alone: bool, playing: bool) -> None` and `should_leave() -> bool`

- [ ] **Step 1: Failing tests:**
  - timestamp table, including `"1:75"` → `ValueError` and `"-3"` → `ValueError`
  - duration table
  - `progress_bar(0, 100)` starts with `"🔘"`, `progress_bar(100, 100)` ends with `"🔘"`, and `progress_bar(5, None) == "🔴 LIVE"`
  - decision table:
    - `(None, *, wants_join=True)` → `REFUSE_NOT_IN_VC`
    - `(1, None, join)` → `JOIN`
    - `(1, 1)` → `OK`
    - `(1, 2, busy=True, alone=False, join)` → `REFUSE_BUSY`
    - `(1, 2, busy=False, join)` → `MOVE`
    - `(1, 2, busy=True, alone=True, join)` → `MOVE`
    - `(1, 2, wants_join=False)` → `REFUSE_WRONG_VC`
    - `(1, None, wants_join=False)` → `REFUSE_WRONG_VC`
  - idle (with a fake clock):
    - alone for 59 s → False; alone for 60 s → True
    - not playing for 600 s → True
    - becoming not-alone resets the alone timer
    - playing resets the idle timer
- [ ] **Step 2:** Run `uv run pytest tests/test_policy.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: voice/idle policies and formatting`.

### Task 10: GuildPlayer & PlayerManager

**Files:** Create `src/musicbot/player.py`, `tests/test_player.py`

**Interfaces:**
- Consumes: `TrackQueue`, `LoopMode`, `StreamInfo` (Task 3); `YtdlSource.stream`/`related` (Task 6); `Storage.get_settings` (Task 8).
- Produces:
  - `@dataclass class PlayerEvent: kind: Literal["track_start", "track_error", "queue_end", "disconnected"]; guild_id: int; track: Track | None = None; message: str | None = None`
  - `AudioFactory = Callable[[StreamInfo, int, int], discord.AudioSource]`, called as `(stream, start_seconds, volume_pct)`. The default builds `PCMVolumeTransformer(FFmpegPCMAudio(url, before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -ss <start> -headers <...>", options="-vn"), volume/100)`.
  - `class GuildPlayer(guild_id: int, ytdl, storage, on_event: Callable[[PlayerEvent], Awaitable[None]], audio_factory: AudioFactory = default_audio_factory)` with:
    - attributes `queue: TrackQueue`, `voice: discord.VoiceClient | None`, `history: deque[str]` (maxlen 50), `text_channel_id: int | None`, `panel_message_id: int | None`
    - `async connect(channel: discord.VoiceChannel) -> None` (connects or moves)
    - `async enqueue(tracks: list[Track], *, front: bool = False) -> int` (starts playback if idle)
    - `async skip()`, `pause() -> bool`, `resume() -> bool`
    - `async stop() -> None` (clear, disconnect, emit `disconnected`)
    - `async seek(seconds: int) -> None` (`ValueError` if the track is live or `seconds >= duration`)
    - `set_volume(pct: int) -> None` (applies to the live source and persists via storage)
    - properties `position -> int`, `is_playing -> bool`, `is_paused -> bool`
    - `on_voice_lost() -> None` (cleanup for an external disconnect)
    - a per-player `asyncio.Lock` around connect+enqueue
  - `class PlayerManager(ytdl, storage, on_event)` with `get(guild_id) -> GuildPlayer` (create on demand) and `all() -> list[GuildPlayer]`
- Algorithm: the `after` callback posts `loop.call_soon_threadsafe(self._advance_event.set)` to a per-player `_runner` task. The runner runs `queue.advance()`, then `ytdl.stream(track)`. If that raises `ExtractionError`, it emits `track_error` and continues. Otherwise it calls `voice.play(audio_factory(...))` and emits `track_start`. When `advance()` returns `None`: if `storage.get_settings(g).autoplay` is on and the last track has a `video_id`, it calls `related(last_id, set(history))` and enqueues the result; otherwise it emits `queue_end`. `seek` sets `_seek_to` and calls `voice.stop()`; when `_seek_to` is set the runner replays `current` from that offset without advancing. Position = `start_offset + (monotonic - started_at - paused_total)`.

- [ ] **Step 1: Failing tests** use a `FakeVoice` (with `play(source, after)`, `stop()` → calls `after(None)`, `pause/resume/is_playing/is_paused`, `disconnect()`, `channel`, `move_to()`) plus a `FakeYtdl` and an in-memory `Storage(":memory:")`:
  - `test_enqueue_starts_playback_and_emits_track_start`
  - `test_stream_resolved_at_play_time`: `FakeYtdl.stream` is not called until the track becomes current
  - `test_track_finish_advances`
  - `test_failed_track_emits_error_and_advances`
  - `test_queue_end_emits_queue_end_when_autoplay_off`
  - `test_autoplay_enqueues_related_not_in_history`
  - `test_seek_replays_current_with_offset`: the audio_factory is called with `start=90`, and the queue does not advance
  - `test_seek_rejects_live_and_past_end`
  - `test_volume_applies_and_persists`
  - `test_stop_clears_and_emits_disconnected`
  - `test_external_disconnect_resets_state`: `on_voice_lost()` → empty queue, `current is None`, loop OFF, and a `disconnected` event
  - `test_concurrent_enqueue_connects_once`: `asyncio.gather` of two `connect+enqueue` calls → one `connect` call, and both tracks in order
- [ ] **Step 2:** Run `uv run pytest tests/test_player.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement it. Inject `channel.connect` through the channel object, so tests pass a fake channel whose `connect()` returns a `FakeVoice` and counts calls.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: everything passes.
- [ ] **Step 5:** Commit: `feat: guild player state machine`.

### Task 11: Bot wiring, music commands, now-playing panel

**Files:** Modify `src/musicbot/bot.py`. Create `src/musicbot/panel.py`, `src/musicbot/cogs/__init__.py`, `src/musicbot/cogs/music.py`, `tests/test_panel.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `@dataclass class PanelState: track: Track; position: int; paused: bool; loop: LoopMode; autoplay: bool; volume: int; queue_len: int; requester_mention: str`
  - `build_panel_embed(state: PanelState) -> discord.Embed`
  - `class PanelView(discord.ui.View)` (`timeout=None`; buttons ⏯ ⏭ ⏹ 🔁 🔀, with `custom_id`s prefixed `np:`; constructor `(cog: "MusicCog", disabled: bool = False)`)
  - `def search_choices(tracks: list[Track]) -> list[app_commands.Choice[str]]`, which makes names `"Title — Uploader (m:ss)"` truncated to 100 chars with `…`, and values = url
  - `MusicBot` keeps `settings`, `storage`, `ytdl`, `resolver`, `players: PlayerManager` and `http_session: aiohttp.ClientSession`. In `setup_hook` it loads the cogs, adds the persistent `PanelView`, and syncs (dev guild if set, else global).
  - `MusicCog` provides the commands in SPEC §6 (all except `/playlist`), and the shared guard `async ensure_voice(interaction: discord.Interaction, wants_join: bool) -> GuildPlayer | None`. The guard sends the ephemeral refusal itself and returns `None` when the action is refused.

- [ ] **Step 1: Failing tests** in `tests/test_panel.py`:
  - `test_embed_contains_progress_and_meta`: the description contains `progress_bar(...)` and `"1:23 / 3:45"`; the fields include loop, autoplay and volume
  - `test_search_choices_truncate_to_100`
  - `test_panel_view_disabled_flag_disables_all_buttons`
- [ ] **Step 2:** Run `uv run pytest tests/test_panel.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `panel.py`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Implement `cogs/music.py`:
  - **Guards:** every control command and button calls `decide_voice` and sends an ephemeral refusal for the `REFUSE_*` results, using the SPEC §5 wording. `/play` defers, because resolving can take longer than 3 s.
  - **Missing permissions:** check that the bot has Connect and Speak before connecting; if not, send an ephemeral error.
  - **`/play` autocomplete:** return `[]` when `current` has fewer than 3 chars or is a URL. Otherwise return `search_choices(await ytdl.search(current, timeout=2.5))`.
  - **`/play` reply:** public `"Added **X** (3:45) — position N"`, or `"Added N tracks from X"`, or with truncation `"Added 120 of 200 — queue full"`.
  - **`on_event` handler:**
    - `track_start` → edit or post the panel in `text_channel_id` (re-post if the edit fails with `NotFound`) and record `history`
    - `track_error` → post a public `"Couldn't play **X**, skipping"`
    - `disconnected` → edit the panel with a disabled view
  - **Idle:** a `tasks.loop(seconds=15)` updates an `IdleTracker` per player (alone = no non-bot members in `voice.channel`; playing = `is_playing and not is_paused`) and calls `stop()` when `should_leave()`.
  - **Voice-state listener:** `on_voice_state_update`, when the bot's own `after.channel is None`, calls `player.on_voice_lost()`.
  - **Panel buttons:** they delegate to the same handlers as the commands, and refresh the panel after each action.
- [ ] **Step 6:** Run `uv run python -m musicbot` and smoke-test `/play` (URL, search with autocomplete, playlist), `/skip`, `/pause`, `/seek 1:00`, `/volume 50`, `/loop`, `/shuffle`, `/remove`, `/queue`, the panel buttons and `/stop` in the test server. Expected: all of them work, and errors appear only to the caller.
- [ ] **Step 7:** Commit: `feat: music commands and now-playing panel`.

### Task 12: Saved playlists commands

**Files:** Create `src/musicbot/cogs/playlists.py`

**Interfaces:**
- Consumes: the `Storage` playlist methods (Task 8), `GuildPlayer.enqueue` (Task 10), and the `MusicCog` voice guard (Task 11; expose it as `MusicCog.ensure_voice(interaction, wants_join: bool) -> GuildPlayer | None`).
- Produces: an `app_commands.Group(name="playlist")` with `save`, `load`, `list`, `show` and `delete`. `name` uses autocomplete via `storage.playlist_names`.

- [ ] **Step 1:** Implement the group:
  - `save` stores `[current] + upcoming` and errors ephemerally if nothing is playing.
  - `load` goes through `ensure_voice(wants_join=True)` and enqueues, honouring the queue cap and the `next` flag.
  - `show` paginates the first 25 tracks, with a "…and N more" line.
  - `PlaylistError` and unknown names produce ephemeral errors.
- [ ] **Step 2:** In the test server, save, list, show, load (including with `next`), delete, overwrite with a different case, and try a 51-char name. Expected: everything behaves as in SPEC §6 and §10.
- [ ] **Step 3:** Run `uv run pytest -v` (no regressions), then commit: `feat: saved playlists`.

> **Superseded:** the deployment parts of this task (systemd service, `deploy/bgutil.sh`) were replaced by Docker compose in Task 19; see README.md and docs/SPEC.md §12.

### Task 13: Deployment, auto-update, docs, full manual test

**Files:** Create `deploy/musicbot.service`, `deploy/musicbot-update.service`, `deploy/musicbot-update.timer`, `deploy/update.sh`, `docs/MANUAL_TEST.md`, `README.md`

**Interfaces:**
- Produces:
  - `musicbot.service`:
    - `WorkingDirectory=%h/discord-music-bot`
    - `Environment=PATH=%h/.deno/bin:%h/.local/bin:/usr/bin:/bin`
    - `ExecStart=%h/.local/bin/uv run --no-sync python -m musicbot`
    - `Restart=on-failure`, `RestartSec=5`
    - `After=network-online.target`
  - Timer: `OnCalendar=*-*-* 05:00:00`, `Persistent=true`.
  - `update.sh` (set `-euo pipefail`):
    - record the versions of `yt-dlp`, `yt-dlp-ejs` and `bgutil-ytdlp-pot-provider` (`uv pip show`) and the bgutil image digest
    - `uv pip install -U "yt-dlp[default]" yt-dlp-ejs bgutil-ytdlp-pot-provider`
    - `docker pull brainicism/bgutil-ytdlp-pot-provider`
    - if the image digest changed, run `deploy/bgutil.sh`
    - `deno upgrade`
    - if any version changed, `systemctl --user restart musicbot`
    - log the old → new versions

- [ ] **Step 1:** Write the units and `update.sh`. Run `bash -n deploy/update.sh` (expected: no output), then run it once by hand (expected: it logs the versions and exits 0).
- [ ] **Step 2:** Install: `mkdir -p ~/.config/systemd/user && cp deploy/*.service deploy/*.timer ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now musicbot musicbot-update.timer && sudo loginctl enable-linger $USER`. Verify with `systemctl --user status musicbot` (active), and check that `systemctl --user list-timers` shows `musicbot-update.timer`.
- [ ] **Step 3:** Write `docs/MANUAL_TEST.md`, one checkbox per item:
  - each source type: YT video, YT playlist, YT Music, Spotify track/album/playlist, SoundCloud, direct mp3
  - every command and every panel button
  - the busy-in-another-channel refusal, and moving when the bot is idle
  - leaving after 1 minute alone, and after 10 minutes idle or paused
  - admin-kick recovery
  - autoplay on/off and its persistence across a restart
  - the queue-full notice
  - an unavailable video in a playlist
  - `kill -9` of the bot → systemd restarts it
  - reboot → the bot comes back online
- [ ] **Step 4:** Write `README.md`: what the bot does, the Task 0 setup steps, the install/run/update commands, `journalctl --user -u musicbot -f`, troubleshooting (YouTube "Sign in to confirm" → check the bgutil container and run update.sh; Spotify failures → embed format changed), and a short architecture map.
- [ ] **Step 5:** Run the whole MANUAL_TEST.md checklist in the test server, then once in the friends' server. Expected: every item passes. File any failures as fixes before continuing.
- [ ] **Step 6:** Commit: `chore: systemd deployment, auto-update, docs`.

### Task 14: Publish to GitHub

- [ ] **Step 1:** Check `git status --ignored` and confirm `.env` and `data/` are ignored. Run `git log -p | grep -i token` and confirm no real token appears.
- [ ] **Step 2:** `git remote add origin git@github.com:<you>/discord-music-bot.git && git branch -M main && git push -u origin main`. Expected: the push succeeds and the repo is private.

---

## Phases at a glance

| Phase | Tasks | Outcome |
|---|---|---|
| 0. Setup | 0–2 | Tools installed; voice + YouTube proven on this box |
| 1. Core logic | 3–9 | Fully unit-tested queue, parsing, extraction, storage, policies |
| 2. Bot | 10–12 | Working bot in the test server with all v1 features |
| 3. Ship | 13–14 | Always-on service, daily updates, docs, private repo |
