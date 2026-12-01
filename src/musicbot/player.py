"""Per-guild playback state machine driving a discord.py voice client."""

import asyncio
import logging
import shlex
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Literal

import discord
from discord.errors import FFmpegProcessError

from musicbot.models import StreamInfo, Track
from musicbot.queue import TrackQueue
from musicbot.storage import MAX_VOLUME
from musicbot.ytdl import ExtractionError

log = logging.getLogger(__name__)

HISTORY_SIZE = 50
# Volume (percent) at which an Opus stream is sent to Discord as-is.
PASSTHROUGH_VOLUME = 100
VOICE_LOST_MESSAGE = "Lost voice connection — use /play to start again"
# A source that ends on its own more than this many seconds before the track's
# duration died early (e.g. ffmpeg got a 403) and is resumed where it stopped.
PREMATURE_END_SLACK = 5
MAX_RESUMES = 3
# A resumed source that then plays this many seconds without dying earns back the budget.
RESUME_RESET_SECONDS = 30
# A track played (excluding paused time) for at least this long counts as a play for /wrap.
PLAY_COUNT_SECONDS = 30
# Opus encoder settings for re-encoded (PCM) sources, tuned for music rather
# than discord.py's voice-chat defaults (15% expected loss, auto signal type).
ENCODER_SETTINGS = {
    "application": "audio",
    "bitrate": 128,
    "fec": True,
    "expected_packet_loss": 0.02,
    "bandwidth": "full",
    "signal_type": "music",
}


class _VoiceLost(Exception):
    """The voice client is not connected; no track can be played right now."""


@dataclass
class PlayerEvent:
    kind: Literal["track_start", "track_error", "queue_end", "disconnected"]
    guild_id: int
    track: Track | None = None
    message: str | None = None


EventHandler = Callable[[PlayerEvent], Awaitable[None]]
AudioFactory = Callable[[StreamInfo, int, int], discord.AudioSource]


def is_passthrough(stream: StreamInfo, volume_pct: int) -> bool:
    """Whether `stream` at `volume_pct` is played without decoding and re-encoding.

    Only YouTube (incl. lazy Spotify tracks resolved there) is known to serve
    20 ms Opus packets, which discord.py's player sends one per 20 ms.
    """
    return (
        volume_pct == PASSTHROUGH_VOLUME
        and stream.codec == "opus"
        and stream.track.source == "youtube"
    )


def default_audio_factory(stream: StreamInfo, start: int, volume_pct: int) -> discord.AudioSource:
    before = ["-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 -reconnect_delay_max 5"]
    if start > 0:
        before.append(f"-ss {start}")
    if stream.http_headers:
        headers = "".join(f"{k}: {v}\r\n" for k, v in stream.http_headers.items())
        before.append(f"-headers {shlex.quote(headers)}")
    before_options = " ".join(before)
    if is_passthrough(stream, volume_pct):
        # Remux the Opus packets as they are: no generation loss from re-encoding.
        # -copypriorss 0: a stream-copy seek starts at the preceding cluster;
        # drop the packets before the seek point instead of playing them.
        return discord.FFmpegOpusAudio(
            stream.stream_url,
            before_options=before_options,
            options="-vn -copypriorss 0",
            codec="copy",
        )
    audio = discord.FFmpegPCMAudio(stream.stream_url, before_options=before_options, options="-vn")
    return discord.PCMVolumeTransformer(audio, volume=volume_pct / 100)


class GuildPlayer:
    def __init__(
        self,
        guild_id: int,
        ytdl,
        storage,
        on_event: EventHandler,
        audio_factory: AudioFactory = default_audio_factory,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.guild_id = guild_id
        self.queue = TrackQueue()
        self.voice: discord.VoiceClient | None = None
        self.history: deque[str] = deque(maxlen=HISTORY_SIZE)
        self.text_channel_id: int | None = None
        self.panel_message_id: int | None = None
        # "Suggested next" picks for the current track; filled by the music cog.
        self.suggestions: list[Track] = []

        self._ytdl = ytdl
        self._storage = storage
        self._on_event = on_event
        self._audio_factory = audio_factory
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = asyncio.Lock()
        # Task running _run(); while alive it owns advancing the queue.
        self._task: asyncio.Task | None = None
        # Bumped whenever a source is replaced or torn down, so the `after`
        # callback of an outdated source is ignored.
        self._generation = 0
        self._skip_requested = False
        self._source: discord.AudioSource | None = None
        self._stream: StreamInfo | None = None
        self._start_offset = 0
        self._started_at = 0.0
        self._paused_at: float | None = None
        self._paused_total = 0.0
        self._resumes = 0  # premature-end resumes of the current track
        self._resume_start = 0  # position of the latest premature-end resume
        # Runner task while it awaits ytdl.stream() for queue.current; skip cancels it.
        self._resolving: asyncio.Task | None = None
        # The play in progress: one fresh start of a track, spanning its
        # premature-end resumes. Recorded once, when it ends (see _end_play).
        self._play_track: Track | None = None
        self._play_started = 0.0  # wall-clock time the play started
        self._play_listened = 0  # position reached when its last source ended

    # --- state ---------------------------------------------------------------

    @property
    def is_playing(self) -> bool:
        return self.voice is not None and self.voice.is_playing()

    @property
    def is_paused(self) -> bool:
        return self.voice is not None and self.voice.is_paused()

    @property
    def position(self) -> int:
        if self._source is None:
            return 0
        now = self._paused_at if self._paused_at is not None else self._clock()
        return int(self._start_offset + (now - self._started_at - self._paused_total))

    def _idle(self) -> bool:
        running = self._task is not None and not self._task.done()
        return self.queue.current is None and not running

    # --- commands ------------------------------------------------------------

    async def connect(self, channel: discord.VoiceChannel) -> None:
        async with self._lock:
            if self.voice is not None:
                if self.voice.channel != channel:
                    await self.voice.move_to(channel)
                return
            self.voice = await channel.connect()

    async def enqueue(self, tracks: list[Track], *, front: bool = False) -> int:
        async with self._lock:
            added = self.queue.add(tracks, front=front)
            if added and self.voice is not None and self._idle():
                self._task = asyncio.create_task(self._run())
            return added

    async def skip(self) -> bool:
        if self.voice is None:
            return False
        if self._source is not None:
            self._skip_requested = True
            self.voice.stop()
            return True
        resolving = self._resolving
        if resolving is None or resolving.done() or self.queue.current is None:
            return False
        # The current track is still loading (or being resumed): abandon it.
        # Cancelling stops the runner at its await, before anything is played.
        self._resolving = None
        resolving.cancel()
        self._task = asyncio.create_task(self._run(skipped=True))
        return True

    def pause(self) -> bool:
        if not self.is_playing:
            return False
        self.voice.pause()
        self._paused_at = self._clock()
        return True

    def resume(self) -> bool:
        if not self.is_paused:
            return False
        self.voice.resume()
        if self._paused_at is not None:
            self._paused_total += self._clock() - self._paused_at
            self._paused_at = None
        return True

    async def stop(self) -> None:
        await self._teardown(disconnect=True)

    async def on_voice_lost(self) -> None:
        await self._teardown(disconnect=False)

    async def seek(self, seconds: int) -> None:
        track = self.queue.current
        if track is None or self._source is None or self._stream is None or self.voice is None:
            raise ValueError("Nothing is playing")
        if track.is_live:
            raise ValueError("Can't seek in a live stream")
        if track.duration is None:
            raise ValueError("This track's length is unknown")
        if not 0 <= seconds < track.duration:
            raise ValueError("Position is outside the track")
        if not self._connected():
            raise ValueError("Not connected to voice")
        self._restart(seconds, self._volume())

    def set_volume(self, pct: int) -> None:
        if not 0 <= pct <= MAX_VOLUME:
            raise ValueError(f"Volume must be between 0 and {MAX_VOLUME}")
        self._storage.set_volume(self.guild_id, pct)
        source, stream, track = self._source, self._stream, self.queue.current
        if source is None or stream is None or track is None:
            return
        if source.is_opus() != is_passthrough(stream, pct) and self._connected():
            # Switching between Opus passthrough and the PCM path needs a new
            # source; continue from where the current one is.
            paused = self.is_paused
            self._restart(0 if track.is_live else self.position, pct)
            if paused:
                self.pause()
        elif hasattr(source, "volume"):
            source.volume = pct / 100

    def _restart(self, start: int, volume_pct: int) -> None:
        """Replace the current source with a fresh one of the same stream at `start`."""
        source = self._audio_factory(self._stream, start, volume_pct)
        # _play bumps the generation, so the stopped source's `after` is ignored.
        self.voice.stop()
        self._play(source, start=start)

    # --- playback driving ----------------------------------------------------

    def _volume(self) -> int:
        return self._storage.get_settings(self.guild_id).volume

    async def _emit(self, kind: str, track: Track | None = None, message: str | None = None):
        try:
            await self._on_event(PlayerEvent(kind, self.guild_id, track, message))
        except Exception:
            log.exception("on_event handler failed for %s in guild %s", kind, self.guild_id)

    def _play(self, source: discord.AudioSource, start: int) -> None:
        self._generation += 1
        generation = self._generation
        loop = asyncio.get_running_loop()

        def after(error: Exception | None) -> None:
            # Runs on discord.py's audio thread.
            try:
                loop.call_soon_threadsafe(self._on_source_end, generation, error)
            except RuntimeError:  # event loop already closed (shutdown)
                pass

        self._source = source
        self._skip_requested = False
        self._start_offset = start
        self._started_at = self._clock()
        self._paused_at = None
        self._paused_total = 0.0
        self.voice.play(source, after=after, **ENCODER_SETTINGS)

    def _on_source_end(self, generation: int, error: Exception | None) -> None:
        if generation != self._generation:
            return
        skipped = self._skip_requested
        position = self.position
        self._skip_requested = False
        self._source = None
        self._stream = None
        track = self.queue.current
        if self._resumes and position - self._resume_start >= RESUME_RESET_SECONDS:
            self._resumes = 0  # the resumed source played fine for a while
        # A dead ffmpeg reaches us two ways: a PCMVolumeTransformer hides the
        # FFmpeg source's `_current_error`, so discord.py's AudioPlayer passes
        # after(None); the unwrapped FFmpegOpusAudio of the passthrough path
        # exposes it, so after() gets an FFmpegProcessError. Treat both alike:
        # resume if the track ended early, otherwise just move on.
        if isinstance(error, FFmpegProcessError):
            log.warning("ffmpeg failed in guild %s: %s", self.guild_id, error)
            error = None
        self._play_listened = position
        if error is None and not skipped and self._ended_early(track, position):
            self._task = asyncio.create_task(self._recover(track, position))
        else:
            self._end_play()
            self._task = asyncio.create_task(self._after_track(error, skipped))

    @staticmethod
    def _ended_early(track: Track | None, position: int) -> bool:
        if track is None or track.is_live or track.duration is None:
            return False
        return position < track.duration - PREMATURE_END_SLACK

    async def _recover(self, track: Track, position: int) -> None:
        """Resume `track` at `position` with a fresh stream URL after it died early."""
        try:
            await self._try_resume(track, position)
        finally:
            if self._source is None:  # gave up, failed, or was skipped/stopped meanwhile
                self._end_play()

    async def _try_resume(self, track: Track, position: int) -> None:
        if self._resumes >= MAX_RESUMES:
            await self._emit(
                "track_error", track, f"Playback kept failing for **{track.title}**, skipping"
            )
            self.queue.current = None
            await self._run()
            return
        self._resumes += 1
        self._resume_start = position
        log.warning(
            "%r ended early at %ss of %ss in guild %s; resuming (%d/%d)",
            track.title, position, track.duration, self.guild_id, self._resumes, MAX_RESUMES,
        )
        try:
            started = await self._start(track, resume_at=position)
        except _VoiceLost:
            await self._park(track)
            return
        if not started:
            self.queue.current = None  # drop the failed track (see _after_track)
            await self._run()

    async def _after_track(self, error: Exception | None, skipped: bool) -> None:
        if error is not None:
            await self._emit("track_error", self.queue.current, str(error))
            self.queue.current = None  # drop it so no loop mode retries it forever
            await self._run()
        else:
            await self._run(skipped=skipped)

    async def _run(self, *, skipped: bool = False) -> None:
        """Advance until a track is playing or the queue is exhausted.

        When the queue empties, autoplay is tried at most once per run, so an
        autoplayed track that fails to start ends the run instead of looping.
        Teardown (stop / voice lost) clears `voice` and cancels this task, so
        it never autoplays.
        """
        autoplay_tried = False
        while self.voice is not None:
            track = self.queue.advance(skipped=skipped)
            skipped = False
            if track is None:
                if not autoplay_tried:
                    autoplay_tried = True
                    candidate = await self._autoplay_candidate()
                    if self.voice is None:
                        return
                    if candidate is not None and len(self.queue) == 0:
                        self.queue.add([candidate])
                    if len(self.queue):
                        continue
                await self._emit("queue_end")
                if len(self.queue):  # something was enqueued while we were emitting
                    continue
                return
            try:
                started = await self._start(track)
            except _VoiceLost:
                await self._park(track)
                return
            if started:
                return
            self.queue.current = None  # drop the failed track (see _after_track)

    def _connected(self) -> bool:
        return self.voice is not None and self.voice.is_connected()

    async def _start(self, track: Track, *, resume_at: int | None = None) -> bool:
        """Resolve and play `track`. Returns False if it failed (error emitted).

        With `resume_at`, playback continues the current track from that
        position: no track_start is emitted and the resume budget is kept.

        Raises _VoiceLost, before consuming anything else, when the voice
        client is not connected: retrying the next tracks would fail the same way.
        """
        if not self._connected():
            raise _VoiceLost
        try:
            self._resolving = asyncio.current_task()
            try:
                stream = await self._ytdl.stream(track)
            finally:
                if self._resolving is asyncio.current_task():
                    self._resolving = None
            if self.voice is None:
                return True
            if not self._connected():
                raise _VoiceLost
            start = resume_at or 0
            source = self._audio_factory(stream, start, self._volume())
            try:
                self._play(source, start=start)
            except discord.ClientException:
                if self._connected():
                    raise
                source.cleanup()
                raise _VoiceLost from None
            self.queue.current = stream.track
            self._stream = stream
        except _VoiceLost:
            self._source = None
            raise
        except Exception as e:
            if not isinstance(e, ExtractionError):
                log.exception("Could not start %r in guild %s", track.title, self.guild_id)
            self._source = None
            self._stream = None
            await self._emit("track_error", track, str(e))
            return False
        if resume_at is not None:
            return True
        self._resumes = 0
        self.suggestions = []
        self._begin_play(track, stream.track)
        if stream.track.video_id is not None:
            self.history.append(stream.track.video_id)
        await self._emit("track_start", stream.track)
        return True

    def _begin_play(self, queued: Track, track: Track) -> None:
        self._end_play()  # a pending play should already be over; don't lose it
        if queued.url is None and queued.uploader:
            # A lazy (Spotify) track: credit its artist, not the YouTube uploader.
            track = replace(track, uploader=queued.uploader)
        self._play_track = track
        self._play_started = self._wall_clock()
        self._play_listened = 0

    def _end_play(self) -> None:
        """Record the play in progress if it lasted long enough; at most once per play."""
        track, self._play_track = self._play_track, None
        if track is None or self._play_listened < PLAY_COUNT_SECONDS:
            return
        try:
            self._storage.record_play(self.guild_id, track, self._play_listened, self._play_started)
        except Exception:
            log.exception("Could not record a play of %r in guild %s", track.title, self.guild_id)

    async def _park(self, track: Track) -> None:
        """Put `track` back at the front and stop the run until the next /play."""
        self.queue.current = None
        self._stream = None
        self.queue.add([track], front=True)
        await self._emit("track_error", track, VOICE_LOST_MESSAGE)

    async def _autoplay_candidate(self) -> Track | None:
        if not self._storage.get_settings(self.guild_id).autoplay or not self.history:
            return None
        return await self._ytdl.related(self.history[-1], set(self.history))

    async def _teardown(self, *, disconnect: bool) -> None:
        voice = self.voice
        if voice is None:
            if disconnect:
                self.queue.clear()
            return
        self.voice = None
        self._generation += 1
        task = self._task
        self._task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        if self._source is not None:
            self._play_listened = self.position
        self._end_play()
        self.queue.clear()
        self.suggestions = []
        self._source = None
        self._stream = None
        self._skip_requested = False
        self._paused_at = None
        voice.stop()
        if disconnect:
            await voice.disconnect()
        await self._emit("disconnected")


class PlayerManager:
    def __init__(self, ytdl, storage, on_event: EventHandler) -> None:
        self._ytdl = ytdl
        self._storage = storage
        self._on_event = on_event
        self._players: dict[int, GuildPlayer] = {}

    def get(self, guild_id: int) -> GuildPlayer:
        player = self._players.get(guild_id)
        if player is None:
            player = GuildPlayer(guild_id, self._ytdl, self._storage, self._on_event)
            self._players[guild_id] = player
        return player

    def all(self) -> list[GuildPlayer]:
        return list(self._players.values())
