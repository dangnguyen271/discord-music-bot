import asyncio
import shlex

import discord
import pytest

from discord.errors import FFmpegProcessError

from musicbot.models import LoopMode, StreamInfo, Track
from musicbot.player import (
    ENCODER_SETTINGS,
    MAX_VOLUME,
    VOICE_LOST_MESSAGE,
    GuildPlayer,
    PlayerManager,
    default_audio_factory,
    is_passthrough,
)
from musicbot.storage import Storage
from musicbot.ytdl import ExtractionError

GUILD = 42


def yt(vid: str, **kw) -> Track:
    """A YouTube track whose 11-char video id is `vid` repeated/padded."""
    video_id = (vid * 11)[:11]
    kw.setdefault("duration", 200)
    return Track(title=vid, url=f"https://www.youtube.com/watch?v={video_id}", **kw)


class FakeVoice:
    def __init__(self, channel):
        self.channel = channel
        self.source = None
        self.paused = False
        self.disconnect_calls = 0
        self.moves = []
        self.connected = True
        self._after = None
        self.play_kwargs: list[dict] = []  # encoder kwargs of each play() call

    def is_connected(self):
        return self.connected

    def play(self, source, *, after=None, **kwargs):
        if not self.connected:
            raise discord.ClientException("Not connected to voice.")
        assert self.source is None, "already playing"
        self.source = source
        self.paused = False
        self._after = after
        self.play_kwargs.append(kwargs)

    def is_playing(self):
        return self.source is not None and not self.paused

    def is_paused(self):
        return self.source is not None and self.paused

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self._end(None)

    def finish(self, error=None):
        """Simulate the current source ending on its own (or failing)."""
        self._end(error)

    def _end(self, error):
        if self.source is None:
            return
        after = self._after
        self.source = None
        self.paused = False
        self._after = None
        if after is not None:
            after(error)

    async def disconnect(self, *, force=False):
        self.disconnect_calls += 1
        self.stop()

    async def move_to(self, channel):
        self.moves.append(channel)
        self.channel = channel


class FakeChannel:
    def __init__(self, channel_id: int = 1):
        self.id = channel_id
        self.connect_calls = 0

    async def connect(self):
        self.connect_calls += 1
        await asyncio.sleep(0)  # give a concurrent caller the chance to race
        return FakeVoice(self)


class FakeYtdl:
    def __init__(self):
        self.stream_calls: list[str] = []
        self.failing: set[str] = set()
        self.related_calls: list[tuple[str, set[str]]] = []
        self.related_result: Track | None = None
        self.on_stream = None  # optional hook run during resolution
        self.blocked: dict[str, asyncio.Event] = {}  # titles whose resolution waits
        self.refreshed: dict[str, Track] = {}  # title -> track the stream resolves to
        self.codecs: dict[str, str] = {}  # title -> audio codec of its stream

    def block(self, title: str) -> asyncio.Event:
        self.blocked[title] = asyncio.Event()
        return self.blocked[title]

    async def stream(self, track):
        self.stream_calls.append(track.title)
        if self.on_stream is not None:
            self.on_stream()
        await asyncio.sleep(0)  # let work scheduled by on_stream run mid-resolution
        if track.title in self.blocked:
            await self.blocked.pop(track.title).wait()
        if track.title in self.failing:
            raise ExtractionError(f"boom {track.title}")
        return StreamInfo(
            f"https://cdn.example/{track.title}", {}, self.refreshed.get(track.title, track),
            codec=self.codecs.get(track.title),
        )

    async def related(self, video_id, exclude):
        self.related_calls.append((video_id, set(exclude)))
        return self.related_result


class FakeSource:
    def __init__(self, stream, start, volume_pct):
        self.stream = stream
        self.start = start
        self.volume = volume_pct / 100
        self.opus = is_passthrough(stream, volume_pct)  # like default_audio_factory
        self.cleaned_up = False

    def is_opus(self):
        return self.opus

    def cleanup(self):
        self.cleaned_up = True


class RecordingFactory:
    def __init__(self):
        self.calls: list[tuple[str, int, int]] = []
        self.sources: list[FakeSource] = []
        self.on_call = None  # optional hook run after building a source

    def __call__(self, stream, start, volume_pct):
        self.calls.append((stream.track.title, start, volume_pct))
        source = FakeSource(stream, start, volume_pct)
        self.sources.append(source)
        if self.on_call is not None:
            self.on_call()
        return source


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


WALL_START = 1_700_000_000.0


class Harness:
    def __init__(self):
        self.ytdl = FakeYtdl()
        self.storage = Storage(":memory:")
        self.events = []
        self.handler_error: Exception | None = None
        self.factory = RecordingFactory()
        self.clock = FakeClock()
        self.wall = FakeClock()
        self.wall.now = WALL_START
        self.channel = FakeChannel()
        self.player = GuildPlayer(
            GUILD,
            self.ytdl,
            self.storage,
            self.on_event,
            audio_factory=self.factory,
            clock=self.clock,
            wall_clock=self.wall,
        )

    async def on_event(self, event):
        self.events.append(event)
        if self.handler_error is not None:
            raise self.handler_error

    @property
    def kinds(self):
        return [e.kind for e in self.events]

    @property
    def voice(self) -> FakeVoice:
        return self.player.voice

    async def connect(self):
        await self.player.connect(self.channel)
        return self.player.voice

    async def play(self, *tracks):
        await self.connect()
        await self.player.enqueue(list(tracks))
        await settle()

    def finish(self, error=None):
        """End the current source after it played to the end of its track."""
        current = self.player.queue.current
        if current is not None and current.duration is not None:
            self.clock.now += current.duration - self.player.position
        self.voice.finish(error)

    def end_early(self, at: int):
        """End the current source on its own after `at` seconds (e.g. a 403)."""
        self.clock.now += at - self.player.position
        self.voice.finish()


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.fixture
def h():
    harness = Harness()
    yield harness
    harness.storage.close()


async def test_enqueue_starts_playback_and_emits_track_start(h):
    await h.connect()
    added = await h.player.enqueue([yt("a")])
    await settle()
    assert added == 1
    assert h.kinds == ["track_start"]
    assert h.events[0].guild_id == GUILD
    assert h.events[0].track.title == "a"
    assert h.player.queue.current.title == "a"
    assert h.player.is_playing
    assert h.voice.source.stream.stream_url == "https://cdn.example/a"
    assert list(h.player.history) == ["aaaaaaaaaaa"]


async def test_stream_resolved_at_play_time(h):
    await h.play(yt("a"), yt("b"))
    assert h.ytdl.stream_calls == ["a"]
    h.finish()
    await settle()
    assert h.ytdl.stream_calls == ["a", "b"]


async def test_track_finish_advances(h):
    await h.play(yt("a"), yt("b"))
    h.finish()
    await settle()
    assert h.kinds == ["track_start", "track_start"]
    assert h.events[1].track.title == "b"
    assert h.player.queue.current.title == "b"
    assert h.player.queue.upcoming == []


async def test_failed_track_emits_error_and_advances(h):
    h.ytdl.failing.add("a")
    await h.play(yt("a"), yt("b"))
    assert h.kinds == ["track_error", "track_start"]
    assert h.events[0].track.title == "a"
    assert h.events[0].message == "boom a"
    assert h.events[1].track.title == "b"


async def test_playback_error_in_after_callback_emits_error_and_advances(h):
    await h.play(yt("a"), yt("b"))
    h.finish(RuntimeError("ffmpeg died"))
    await settle()
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.events[1].track.title == "a"
    assert h.events[1].message == "ffmpeg died"
    assert h.player.queue.current.title == "b"


async def test_queue_end_emits_queue_end_when_autoplay_off(h):
    await h.play(yt("a"))
    h.finish()
    await settle()
    assert h.kinds == ["track_start", "queue_end"]
    assert h.ytdl.related_calls == []
    assert h.player.queue.current is None
    assert not h.player.is_playing


async def test_autoplay_enqueues_related_not_in_history(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"), yt("b"))
    h.finish()
    await settle()
    h.finish()
    await settle()
    assert h.ytdl.related_calls == [("bbbbbbbbbbb", {"aaaaaaaaaaa", "bbbbbbbbbbb"})]
    assert h.kinds == ["track_start", "track_start", "track_start"]
    assert h.events[2].track.title == "r"
    assert h.player.queue.current.title == "r"
    assert list(h.player.history) == ["aaaaaaaaaaa", "bbbbbbbbbbb", "rrrrrrrrrrr"]


async def test_autoplay_without_candidate_emits_queue_end(h):
    h.storage.set_autoplay(GUILD, True)
    await h.play(yt("a"))
    h.finish()
    await settle()
    assert len(h.ytdl.related_calls) == 1
    assert h.kinds == ["track_start", "queue_end"]


async def test_skip_on_last_track_with_autoplay_enqueues_related(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"))
    await h.player.skip()
    await settle()
    assert h.ytdl.related_calls == [("aaaaaaaaaaa", {"aaaaaaaaaaa"})]
    assert h.kinds == ["track_start", "track_start"]
    assert h.player.queue.current.title == "r"


async def test_failed_last_track_with_autoplay_enqueues_related(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"), yt("b"))
    h.ytdl.failing.add("b")
    h.finish()
    await settle()
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.player.queue.current.title == "r"


async def test_failing_autoplay_track_does_not_loop(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    h.ytdl.failing.add("r")
    await h.play(yt("a"))
    await h.player.skip()
    await settle()
    assert len(h.ytdl.related_calls) == 1
    assert h.ytdl.stream_calls == ["a", "r"]
    assert h.kinds == ["track_start", "track_error", "queue_end"]


async def test_voice_lost_never_autoplays(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"))
    await h.player.on_voice_lost()
    await settle()
    assert h.ytdl.related_calls == []
    assert h.kinds == ["track_start", "disconnected"]


async def test_seek_replays_current_with_offset(h):
    await h.play(yt("a", duration=200), yt("b"))
    await h.player.seek(90)
    await settle()
    assert h.factory.calls[-1] == ("a", 90, 100)
    assert h.voice.source.start == 90
    assert h.player.queue.current.title == "a"
    assert [t.title for t in h.player.queue.upcoming] == ["b"]
    assert h.kinds == ["track_start"]
    assert h.player.position == 90
    h.clock.now += 5
    assert h.player.position == 95


async def test_seek_rejects_live_and_past_end(h):
    with pytest.raises(ValueError):
        await h.player.seek(10)  # nothing playing
    await h.play(yt("a", duration=100))
    with pytest.raises(ValueError):
        await h.player.seek(100)
    with pytest.raises(ValueError):
        await h.player.seek(-1)
    h.finish()
    await settle()
    await h.player.enqueue([yt("l", duration=None, is_live=True)])
    await settle()
    assert h.player.queue.current.title == "l"
    with pytest.raises(ValueError):
        await h.player.seek(10)


async def test_volume_applies_and_persists(h):
    await h.play(yt("a"), yt("b"))
    assert h.factory.calls[-1] == ("a", 0, 100)
    h.player.set_volume(50)
    assert h.voice.source.volume == 0.5
    assert h.storage.get_settings(GUILD).volume == 50
    h.finish()
    await settle()
    assert h.factory.calls[-1] == ("b", 0, 50)
    with pytest.raises(ValueError):
        h.player.set_volume(101)
    with pytest.raises(ValueError):
        h.player.set_volume(-1)
    assert h.storage.get_settings(GUILD).volume == 50


def test_volume_capped_at_100():
    assert MAX_VOLUME == 100


async def test_play_uses_music_encoder_settings(h):
    await h.play(yt("a"))
    assert h.voice.play_kwargs == [ENCODER_SETTINGS]
    assert ENCODER_SETTINGS == {
        "application": "audio",
        "bitrate": 128,
        "fec": True,
        "expected_packet_loss": 0.02,
        "bandwidth": "full",
        "signal_type": "music",
    }
    await h.player.seek(30)
    assert h.voice.play_kwargs == [ENCODER_SETTINGS, ENCODER_SETTINGS]


async def test_volume_crossing_passthrough_boundary_restarts_from_position(h):
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200))
    first = h.voice.source
    h.clock.now += 40
    h.player.set_volume(90)  # 100 -> 90: opus passthrough -> PCM
    assert h.factory.calls == [("a", 0, 100), ("a", 40, 90)]
    assert h.voice.source is h.factory.sources[-1] and h.voice.source is not first
    assert h.player.position == 40
    assert h.storage.get_settings(GUILD).volume == 90
    h.clock.now += 10
    h.player.set_volume(100)  # 90 -> 100: PCM -> opus passthrough
    assert h.factory.calls[-1] == ("a", 50, 100)
    assert h.player.position == 50
    await settle()
    assert h.ytdl.stream_calls == ["a"]  # the stream URL is reused, not re-resolved
    assert h.kinds == ["track_start"]
    assert h.player.queue.current.title == "a"


async def test_volume_change_between_non_100_values_adjusts_live(h):
    h.ytdl.codecs["a"] = "opus"
    h.storage.set_volume(GUILD, 90)
    await h.play(yt("a"))
    source = h.voice.source
    h.player.set_volume(80)
    assert h.voice.source is source
    assert source.volume == 0.8
    assert len(h.factory.calls) == 1


async def test_volume_change_on_non_opus_stream_adjusts_live(h):
    h.ytdl.codecs["a"] = "mp4a.40.2"
    await h.play(yt("a"))
    source = h.voice.source
    h.player.set_volume(90)  # never passthrough, so no restart needed
    assert h.voice.source is source
    assert source.volume == 0.9
    assert len(h.factory.calls) == 1


async def test_volume_crossing_while_disconnected_only_stores(h):
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200))
    source = h.voice.source
    h.voice.connected = False
    h.clock.now += 40
    h.player.set_volume(90)
    assert h.storage.get_settings(GUILD).volume == 90
    assert len(h.factory.calls) == 1
    assert h.voice.source is source


async def test_volume_crossing_on_live_track_restarts_from_start(h):
    h.ytdl.codecs["l"] = "opus"
    await h.play(yt("l", duration=None, is_live=True))
    h.clock.now += 40
    h.player.set_volume(90)
    assert h.factory.calls == [("l", 0, 100), ("l", 0, 90)]
    assert h.voice.source is h.factory.sources[-1]


async def test_volume_mode_follows_the_live_source(h):
    # The playing source decides the current mode, not the stored volume.
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200))
    assert h.voice.source.is_opus()
    h.storage.set_volume(GUILD, 90)  # changed behind the player's back
    h.clock.now += 40
    h.player.set_volume(80)
    assert h.factory.calls[-1] == ("a", 40, 80)
    assert not h.voice.source.is_opus()


async def test_volume_restart_keeps_pause(h):
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200))
    h.clock.now += 40
    h.player.pause()
    h.clock.now += 100  # paused time doesn't count
    h.player.set_volume(90)
    assert h.factory.calls[-1] == ("a", 40, 90)
    assert h.player.is_paused
    assert h.player.position == 40
    h.clock.now += 5
    assert h.player.position == 40
    h.player.resume()
    h.clock.now += 5
    assert h.player.position == 45


async def test_volume_restarted_source_end_handled_once(h):
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200), yt("b"))
    h.clock.now += 40
    h.player.set_volume(90)
    await settle()  # the replaced source's `after` is ignored
    assert h.player.queue.current.title == "a"
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start", "track_start"]


async def test_volume_restart_from_premature_end_detection_still_resumes(h):
    h.ytdl.codecs["a"] = "opus"
    await h.play(yt("a", duration=200), yt("b"))
    h.clock.now += 40
    h.player.set_volume(90)
    h.end_early(60)
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert h.factory.calls[-1] == ("a", 60, 90)
    assert h.kinds == ["track_start"]


async def test_stop_clears_and_emits_disconnected(h):
    await h.play(yt("a"), yt("b"))
    voice = h.voice
    await h.player.stop()
    await settle()
    assert voice.disconnect_calls == 1
    assert h.player.voice is None
    assert len(h.player.queue) == 0
    assert h.player.queue.current is None
    assert h.kinds == ["track_start", "disconnected"]
    assert h.ytdl.stream_calls == ["a"]


async def test_stop_prevents_autoplay(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"))
    await h.player.stop()
    await settle()
    assert h.ytdl.related_calls == []
    assert h.kinds == ["track_start", "disconnected"]


async def test_external_disconnect_resets_state(h):
    await h.play(yt("a"), yt("b"))
    h.player.queue.loop = LoopMode.QUEUE
    voice = h.voice
    await h.player.on_voice_lost()
    await settle()
    assert len(h.player.queue) == 0
    assert h.player.queue.current is None
    assert h.player.queue.loop is LoopMode.OFF
    assert h.player.voice is None
    assert voice.disconnect_calls == 0
    assert h.kinds == ["track_start", "disconnected"]
    await h.player.on_voice_lost()
    assert h.kinds == ["track_start", "disconnected"]


async def test_concurrent_enqueue_connects_once(h):
    async def connect_and_enqueue(track):
        await h.player.connect(h.channel)
        await h.player.enqueue([track])

    await asyncio.gather(connect_and_enqueue(yt("a")), connect_and_enqueue(yt("b")))
    await settle()
    assert h.channel.connect_calls == 1
    assert h.player.queue.current.title == "a"
    assert [t.title for t in h.player.queue.upcoming] == ["b"]
    assert h.kinds == ["track_start"]


async def test_connect_is_noop_in_same_channel_and_moves_otherwise(h):
    voice = await h.connect()
    await h.player.connect(h.channel)
    assert h.channel.connect_calls == 1
    other = FakeChannel(2)
    await h.player.connect(other)
    assert other.connect_calls == 0
    assert voice.moves == [other]
    assert h.player.voice is voice


async def test_enqueue_when_not_connected_only_queues(h):
    added = await h.player.enqueue([yt("a"), yt("b")])
    await settle()
    assert added == 2
    assert h.ytdl.stream_calls == []
    assert h.player.queue.current is None
    assert len(h.player.queue) == 2
    assert h.events == []


async def test_enqueue_front_while_playing(h):
    await h.play(yt("a"), yt("b"))
    await h.player.enqueue([yt("c")], front=True)
    await settle()
    assert [t.title for t in h.player.queue.upcoming] == ["c", "b"]
    assert h.kinds == ["track_start"]


async def test_skip_moves_to_next_track(h):
    await h.play(yt("a"), yt("b"))
    await h.player.skip()
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start", "track_start"]


async def test_skip_with_loop_track_moves_on(h):
    await h.play(yt("a"), yt("b"))
    h.player.queue.loop = LoopMode.TRACK
    h.finish()
    await settle()
    assert h.player.queue.current.title == "a"  # natural end repeats
    await h.player.skip()
    await settle()
    assert h.player.queue.current.title == "b"
    assert [e.track.title for e in h.events] == ["a", "a", "b"]


async def test_failing_track_with_loop_track_does_not_loop_forever(h):
    await h.play(yt("a"), yt("b"))
    h.player.queue.loop = LoopMode.TRACK
    h.ytdl.failing.add("a")
    h.finish()  # natural end, loop TRACK → replay a, which now fails
    await settle()
    assert h.ytdl.stream_calls == ["a", "a", "b"]
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_playback_error_with_loop_track_moves_on(h):
    await h.play(yt("a"), yt("b"))
    h.player.queue.loop = LoopMode.TRACK
    h.finish(RuntimeError("ffmpeg died"))
    await settle()
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_failing_only_track_with_loop_queue_ends(h):
    h.ytdl.failing.add("a")
    await h.connect()
    h.player.queue.loop = LoopMode.QUEUE
    await h.player.enqueue([yt("a")])
    await settle()
    assert h.ytdl.stream_calls == ["a"]
    assert h.kinds == ["track_error", "queue_end"]


async def test_pause_resume_position_accounting(h):
    await h.play(yt("a"))
    assert h.player.position == 0
    h.clock.now += 10
    assert h.player.position == 10
    assert h.player.pause() is True
    assert h.player.pause() is False
    assert h.player.is_paused and not h.player.is_playing
    h.clock.now += 30
    assert h.player.position == 10
    assert h.player.resume() is True
    assert h.player.resume() is False
    assert h.player.is_playing
    h.clock.now += 5
    assert h.player.position == 15


async def test_on_event_exception_does_not_break_playback(h):
    h.handler_error = RuntimeError("handler bug")
    await h.play(yt("a"), yt("b"))
    h.finish()
    await settle()
    assert h.kinds == ["track_start", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_enqueue_after_queue_end_restarts_playback(h):
    await h.play(yt("a"))
    h.finish()
    await settle()
    await h.player.enqueue([yt("b")])
    await settle()
    assert h.kinds == ["track_start", "queue_end", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_player_manager_creates_on_demand():
    storage = Storage(":memory:")

    async def on_event(event):
        pass

    manager = PlayerManager(FakeYtdl(), storage, on_event)
    first = manager.get(1)
    assert manager.get(1) is first
    second = manager.get(2)
    assert first.guild_id == 1 and second.guild_id == 2
    assert manager.all() == [first, second]
    storage.close()


async def test_track_end_while_voice_disconnected_does_not_drain_queue(h):
    await h.play(yt("a"), yt("b"), yt("c"))
    h.voice.connected = False
    h.finish()
    await settle()
    assert h.ytdl.stream_calls == ["a"]
    assert h.player.queue.current is None
    assert [t.title for t in h.player.queue.upcoming] == ["b", "c"]
    assert h.kinds == ["track_start", "track_error"]
    assert h.events[1].track.title == "b"
    assert h.events[1].message == VOICE_LOST_MESSAGE

    h.voice.connected = True
    await h.player.enqueue([yt("d")])
    await settle()
    assert h.player.queue.current.title == "b"
    assert [t.title for t in h.player.queue.upcoming] == ["c", "d"]


async def test_voice_lost_during_resolution_keeps_track(h):
    await h.play(yt("a"), yt("b"), yt("c"))
    voice = h.voice
    h.ytdl.on_stream = lambda: setattr(voice, "connected", False)
    h.finish()
    await settle()
    assert h.ytdl.stream_calls == ["a", "b"]
    assert [c[0] for c in h.factory.calls] == ["a"]  # no ffmpeg spawned for b
    assert [t.title for t in h.player.queue.upcoming] == ["b", "c"]
    assert h.kinds == ["track_start", "track_error"]
    assert h.events[1].message == VOICE_LOST_MESSAGE


async def test_play_raising_not_connected_keeps_track_and_cleans_up_source(h):
    await h.play(yt("a"), yt("b"), yt("c"))
    voice = h.voice
    h.factory.on_call = lambda: setattr(voice, "connected", False)
    h.finish()
    await settle()
    assert h.ytdl.stream_calls == ["a", "b"]
    assert h.factory.sources[-1].cleaned_up
    assert [t.title for t in h.player.queue.upcoming] == ["b", "c"]
    assert h.kinds == ["track_start", "track_error"]
    assert h.events[1].message == VOICE_LOST_MESSAGE


async def test_seek_rejected_when_voice_disconnected(h):
    await h.play(yt("a", duration=200))
    h.voice.connected = False
    with pytest.raises(ValueError):
        await h.player.seek(30)
    assert h.voice.source is not None  # current source left alone


async def test_premature_end_resumes_from_position(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.end_early(30)
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]  # fresh extraction
    assert h.factory.calls[-1] == ("a", 30, 100)
    assert h.voice.source.start == 30
    assert h.player.queue.current.title == "a"
    assert [t.title for t in h.player.queue.upcoming] == ["b"]
    assert h.kinds == ["track_start"]
    assert list(h.player.history) == ["aaaaaaaaaaa"]
    assert h.player.position == 30
    h.clock.now += 5
    assert h.player.position == 35


async def test_premature_end_at_start_resumes_from_zero(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.voice.finish()  # e.g. ffmpeg got a 403 on its first request
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert h.factory.calls[-1] == ("a", 0, 100)
    assert h.player.queue.current.title == "a"
    assert h.kinds == ["track_start"]


async def test_premature_end_gives_up_after_three_resumes(h):
    await h.play(yt("a", duration=200), yt("b"))
    for at in (30, 40, 50):
        h.end_early(at)
        await settle()
        assert h.player.queue.current.title == "a"
    assert h.kinds == ["track_start"]
    h.end_early(60)
    await settle()
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.events[1].track.title == "a"
    assert h.events[1].message == "Playback kept failing for **a**, skipping"
    assert h.player.queue.current.title == "b"
    assert h.ytdl.stream_calls == ["a", "a", "a", "a", "b"]


async def test_resume_budget_resets_for_next_track(h):
    await h.play(yt("a", duration=200), yt("b", duration=200))
    h.end_early(30)
    await settle()
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    for at in (10, 20, 30):
        h.end_early(at)
        await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start", "track_start"]


async def test_premature_end_with_ffmpeg_process_error_resumes(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.clock.now += 30 - h.player.position
    h.voice.finish(FFmpegProcessError("FFmpeg exited with code 1"))
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert h.factory.calls[-1] == ("a", 30, 100)
    assert h.kinds == ["track_start"]


async def test_ffmpeg_process_error_at_natural_end_advances_quietly(h):
    # The unwrapped FFmpegOpusAudio (passthrough) surfaces ffmpeg's exit code;
    # like the PCM path, a failed ffmpeg at the end just moves on.
    await h.play(yt("a", duration=200), yt("b"))
    h.finish(FFmpegProcessError("FFmpeg exited with code 1"))
    await settle()
    assert h.kinds == ["track_start", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_ffmpeg_process_error_at_end_keeps_loop_track(h):
    await h.play(yt("a", duration=200))
    h.player.queue.loop = LoopMode.TRACK
    h.finish(FFmpegProcessError("FFmpeg exited with code 1"))
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert h.kinds == ["track_start", "track_start"]


async def test_resume_budget_resets_after_30s_of_good_playback(h):
    await h.play(yt("a", duration=1000), yt("b"))
    for at in (30, 70, 110, 150):  # each failure comes 40s after the previous resume
        h.end_early(at)
        await settle()
        assert h.player.queue.current.title == "a"
    assert h.kinds == ["track_start"]
    assert h.ytdl.stream_calls == ["a"] * 5


async def test_end_near_duration_is_natural(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.end_early(195)
    await settle()
    assert h.ytdl.stream_calls == ["a", "b"]
    assert h.kinds == ["track_start", "track_start"]
    assert h.player.queue.current.title == "b"


async def test_live_or_unknown_duration_not_resumed(h):
    await h.play(yt("l", duration=None, is_live=True), yt("u", duration=None), yt("b"))
    h.end_early(30)
    await settle()
    assert h.player.queue.current.title == "u"
    h.end_early(30)
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.ytdl.stream_calls == ["l", "u", "b"]
    assert h.kinds == ["track_start", "track_start", "track_start"]


async def test_live_track_with_duration_not_resumed(h):
    await h.play(yt("l", duration=200, is_live=True), yt("b"))
    h.end_early(30)
    await settle()
    assert h.ytdl.stream_calls == ["l", "b"]
    assert h.player.queue.current.title == "b"


async def test_premature_end_under_loop_track_resumes(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.player.queue.loop = LoopMode.TRACK
    h.end_early(30)
    await settle()
    assert h.factory.calls[-1] == ("a", 30, 100)
    assert h.kinds == ["track_start"]
    h.finish()  # a real end under loop TRACK restarts from 0
    await settle()
    assert h.factory.calls[-1] == ("a", 0, 100)
    assert h.kinds == ["track_start", "track_start"]


async def test_premature_end_resume_extraction_failure_moves_on(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.ytdl.failing.add("a")
    h.end_early(30)
    await settle()
    assert h.kinds == ["track_start", "track_error", "track_start"]
    assert h.events[1].message == "boom a"
    assert h.player.queue.current.title == "b"


async def test_premature_end_with_voice_lost_parks_track(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.voice.connected = False
    h.end_early(30)
    await settle()
    assert h.ytdl.stream_calls == ["a"]
    assert h.player.queue.current is None
    assert [t.title for t in h.player.queue.upcoming] == ["a", "b"]
    assert h.kinds == ["track_start", "track_error"]
    assert h.events[1].message == VOICE_LOST_MESSAGE


async def test_premature_end_after_pause_resumes_from_played_position(h):
    await h.play(yt("a", duration=200))
    h.clock.now += 20
    h.player.pause()
    h.clock.now += 100
    h.player.resume()
    h.end_early(30)
    await settle()
    assert h.factory.calls[-1] == ("a", 30, 100)
    assert h.player.position == 30


async def test_stop_during_resume_does_not_restart(h):
    await h.play(yt("a", duration=200))
    voice = h.voice

    async def stop_during_resolution():
        await h.player.stop()

    h.ytdl.on_stream = lambda: asyncio.ensure_future(stop_during_resolution())
    h.end_early(30)
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert h.factory.calls == [("a", 0, 100)]  # no ffmpeg spawned for the resume
    assert voice.source is None
    assert h.kinds == ["track_start", "disconnected"]


async def test_skip_with_nothing_playing_returns_false(h):
    assert await h.player.skip() is False
    await h.connect()
    assert await h.player.skip() is False


async def test_skip_while_resolving_moves_to_next(h):
    release = h.ytdl.block("a")
    await h.play(yt("a"), yt("b"))
    assert h.player.queue.current.title == "a"
    assert h.kinds == []
    assert await h.player.skip() is True
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start"]
    assert h.events[0].track.title == "b"
    release.set()  # the abandoned resolution finishing must not play anything
    await settle()
    assert [c[0] for c in h.factory.calls] == ["b"]
    assert h.voice.source.stream.track.title == "b"
    assert h.kinds == ["track_start"]


async def test_skip_while_resuming_moves_to_next(h):
    await h.play(yt("a", duration=200), yt("b"))
    release = h.ytdl.block("a")
    h.end_early(30)
    await settle()
    assert h.ytdl.stream_calls == ["a", "a"]
    assert await h.player.skip() is True
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start", "track_start"]
    release.set()
    await settle()
    assert [c[:2] for c in h.factory.calls] == [("a", 0), ("b", 0)]
    assert h.voice.source.stream.track.title == "b"


async def test_skip_while_resolving_under_loop_track_moves_on(h):
    await h.play(yt("a"), yt("b"), yt("c"))
    h.player.queue.loop = LoopMode.TRACK
    h.ytdl.block("b")
    await h.player.skip()  # skip a (playing) → b starts resolving
    await settle()
    assert h.player.queue.current.title == "b"
    assert await h.player.skip() is True  # skip b while resolving
    await settle()
    assert h.player.queue.current.title == "c"
    assert [e.track.title for e in h.events] == ["a", "c"]


async def test_skip_while_resolving_last_track_tries_autoplay(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a"))
    h.ytdl.block("b")
    await h.player.enqueue([yt("b")])
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    assert await h.player.skip() is True
    await settle()
    assert h.ytdl.related_calls == [("aaaaaaaaaaa", {"aaaaaaaaaaa"})]
    assert h.player.queue.current.title == "r"
    assert [e.track.title for e in h.events] == ["a", "r"]


class RecordingFFmpeg(discord.AudioSource):
    instances: list["RecordingFFmpeg"] = []

    def __init__(self, source, *, before_options=None, options=None):
        self.source = source
        self.before_options = before_options
        self.options = options
        RecordingFFmpeg.instances.append(self)

    def read(self):
        return b""


class RecordingFFmpegOpus(discord.AudioSource):
    instances: list["RecordingFFmpegOpus"] = []

    def __init__(self, source, *, before_options=None, options=None, codec=None):
        self.source = source
        self.before_options = before_options
        self.options = options
        self.codec = codec
        RecordingFFmpegOpus.instances.append(self)

    def read(self):
        return b""

    def is_opus(self):
        return True


@pytest.fixture
def ffmpeg(monkeypatch):
    RecordingFFmpeg.instances = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", RecordingFFmpeg)
    return RecordingFFmpeg.instances


@pytest.fixture
def ffmpeg_opus(monkeypatch):
    RecordingFFmpegOpus.instances = []
    monkeypatch.setattr(discord, "FFmpegOpusAudio", RecordingFFmpegOpus)
    return RecordingFFmpegOpus.instances


def stream_info(headers, codec=None, source="youtube"):
    return StreamInfo("https://cdn.example/a.webm", headers, yt("a", source=source), codec=codec)


def test_default_audio_factory_without_offset_or_headers(ffmpeg):
    audio = default_audio_factory(stream_info({}), 0, 80)
    assert isinstance(audio, discord.PCMVolumeTransformer)
    assert audio.volume == 0.8
    rec = ffmpeg[-1]
    assert audio.original is rec
    assert rec.source == "https://cdn.example/a.webm"
    assert rec.options == "-vn"
    assert rec.before_options == "-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 -reconnect_delay_max 5"


def test_default_audio_factory_with_offset_and_headers(ffmpeg):
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux)", "Referer": "https://x.example/"}
    audio = default_audio_factory(stream_info(headers), 90, 70)
    assert audio.volume == 0.7
    rec = ffmpeg[-1]
    assert rec.options == "-vn"
    args = shlex.split(rec.before_options)
    assert args[:8] == [
        "-reconnect", "1", "-reconnect_streamed", "1",
        "-reconnect_on_network_error", "1", "-reconnect_delay_max", "5",
    ]
    assert args[args.index("-ss") + 1] == "90"
    assert args[args.index("-headers") + 1] == (
        "User-Agent: Mozilla/5.0 (X11; Linux)\r\nReferer: https://x.example/\r\n"
    )


def test_default_audio_factory_headers_without_offset(ffmpeg):
    default_audio_factory(stream_info({"Cookie": "a=b; c='d'"}), 0, 100)
    args = shlex.split(ffmpeg[-1].before_options)
    assert "-ss" not in args
    assert args[-2:] == ["-headers", "Cookie: a=b; c='d'\r\n"]


def test_default_audio_factory_passes_opus_through_at_100(ffmpeg, ffmpeg_opus):
    audio = default_audio_factory(stream_info({}, codec="opus"), 0, 100)
    assert ffmpeg == []
    [rec] = ffmpeg_opus
    assert audio is rec
    assert rec.codec == "copy"
    assert rec.source == "https://cdn.example/a.webm"
    # Without -copypriorss 0, a stream-copy seek starts at the preceding
    # cluster and plays up to ~3 s of audio from before the seek point.
    assert rec.options == "-vn -copypriorss 0"


@pytest.mark.parametrize("source", ["soundcloud", "direct"])
def test_default_audio_factory_passthrough_only_for_youtube(ffmpeg, ffmpeg_opus, source):
    audio = default_audio_factory(stream_info({}, codec="opus", source=source), 0, 100)
    assert ffmpeg_opus == []
    assert isinstance(audio, discord.PCMVolumeTransformer)
    assert audio.original is ffmpeg[-1]


@pytest.mark.parametrize(
    "codec,volume",
    [("opus", 90), ("opus", 0), ("mp4a.40.2", 100), (None, 100), ("none", 100)],
)
def test_default_audio_factory_reencodes_unless_opus_at_100(ffmpeg, ffmpeg_opus, codec, volume):
    audio = default_audio_factory(stream_info({}, codec=codec), 0, volume)
    assert ffmpeg_opus == []
    assert isinstance(audio, discord.PCMVolumeTransformer)
    assert audio.original is ffmpeg[-1]
    assert audio.volume == volume / 100


def test_default_audio_factory_same_before_options_in_both_paths(ffmpeg, ffmpeg_opus):
    headers = {"User-Agent": "UA", "Cookie": "a=b"}
    default_audio_factory(stream_info(headers, codec="opus"), 42, 100)
    default_audio_factory(stream_info(headers, codec="opus"), 42, 90)
    assert ffmpeg_opus[-1].before_options == ffmpeg[-1].before_options
    assert ffmpeg[-1].options == "-vn"
    args = shlex.split(ffmpeg_opus[-1].before_options)
    assert args[args.index("-ss") + 1] == "42"
    assert args[args.index("-headers") + 1] == "User-Agent: UA\r\nCookie: a=b\r\n"


async def test_suggestions_cleared_when_a_new_track_starts(h):
    await h.play(yt("a", duration=200), yt("b"))
    assert h.player.suggestions == []
    h.player.suggestions = [yt("x")]
    h.end_early(30)  # resuming the same track keeps its suggestions
    await settle()
    assert [t.title for t in h.player.suggestions] == ["x"]
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.player.suggestions == []


async def test_stop_clears_suggestions(h):
    await h.play(yt("a"))
    h.player.suggestions = [yt("x")]
    await h.player.stop()
    assert h.player.suggestions == []


# --- play counting (/wrap) ------------------------------------------------


def recorded(h):
    """(title, listened, requester_id, artist, played_at) of every recorded play."""
    return h.storage._conn.execute(
        "SELECT title, listened, requester_id, artist, played_at FROM plays ORDER BY id"
    ).fetchall()


async def test_play_counted_once_when_track_ends_naturally(h):
    await h.play(yt("a", duration=200, uploader="Up", requester_id=7), yt("b"))
    h.wall.now += 500  # the play is dated when it started
    h.finish()
    await settle()
    assert recorded(h) == [("a", 200, 7, "Up", WALL_START)]


async def test_skip_before_30s_not_counted(h):
    await h.play(yt("a"), yt("b"))
    h.clock.now += 29
    await h.player.skip()
    await settle()
    assert h.player.queue.current.title == "b"
    assert recorded(h) == []


async def test_skip_after_30s_counts_listened_time(h):
    await h.play(yt("a"), yt("b"))
    h.clock.now += 45
    await h.player.skip()
    await settle()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 45)]


async def test_stop_after_30s_counts(h):
    await h.play(yt("a"))
    h.clock.now += 31
    await h.player.stop()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 31)]


async def test_stop_before_30s_not_counted(h):
    await h.play(yt("a"))
    h.clock.now += 10
    await h.player.stop()
    await h.player.stop()
    assert recorded(h) == []


async def test_voice_lost_after_30s_counts(h):
    await h.play(yt("a"))
    h.clock.now += 40
    await h.player.on_voice_lost()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 40)]


async def test_paused_time_not_counted(h):
    await h.play(yt("a"), yt("b"))
    h.clock.now += 20
    h.player.pause()
    h.clock.now += 100
    h.player.resume()
    h.clock.now += 5
    await h.player.skip()
    await settle()
    assert recorded(h) == []


async def test_premature_end_resume_counts_once(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.end_early(40)
    await settle()
    assert recorded(h) == []  # still the same play
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 200)]


async def test_stop_while_resuming_counts_position_reached(h):
    await h.play(yt("a", duration=200))
    h.ytdl.block("a")
    h.end_early(40)
    await settle()
    assert h.voice.source is None  # resume still resolving
    await h.player.stop()
    await settle()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 40)]


async def test_resume_giving_up_counts_position_reached(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.end_early(40)
    await settle()
    h.ytdl.failing.add("a")
    h.end_early(50)  # the resume of a now fails to load
    await settle()
    assert h.player.queue.current.title == "b"
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 50)]


async def test_resume_failing_on_last_track_counts_at_queue_end(h):
    await h.play(yt("a", duration=200))
    h.ytdl.failing.add("a")
    h.end_early(40)
    await settle()
    assert h.kinds == ["track_start", "track_error", "queue_end"]
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 40)]


async def test_skip_while_resuming_counts_once(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.ytdl.block("a")
    h.end_early(40)
    await settle()
    assert await h.player.skip() is True
    await settle()
    assert h.player.queue.current.title == "b"
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 40)]


async def test_loop_track_replay_counts_again(h):
    await h.play(yt("a", duration=60))
    h.player.queue.loop = LoopMode.TRACK
    h.finish()
    await settle()
    h.finish()
    await settle()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 60), ("a", 60)]


async def test_seek_counts_listened_by_position(h):
    await h.play(yt("a", duration=200), yt("b"))
    h.clock.now += 5
    await h.player.seek(100)
    h.clock.now += 5
    await h.player.skip()
    await settle()
    assert [(r[0], r[1]) for r in recorded(h)] == [("a", 105)]


async def test_autoplay_track_counts_without_requester(h):
    h.storage.set_autoplay(GUILD, True)
    h.ytdl.related_result = yt("r")
    await h.play(yt("a", requester_id=7))
    h.finish()
    await settle()
    h.finish()
    await settle()
    assert [(r[0], r[2]) for r in recorded(h)] == [("a", 7), ("r", None)]


async def test_lazy_spotify_track_keeps_spotify_artist(h):
    lazy = Track(title="Queen - Song", url=None, query="Queen - Song", duration=200, uploader="Queen", source="search")
    h.ytdl.refreshed["Queen - Song"] = yt("q", uploader="Some Reupload Channel", duration=200)
    await h.play(lazy)
    h.finish()
    await settle()
    assert [(r[0], r[3]) for r in recorded(h)] == [("q", "Queen")]


async def test_failing_record_play_does_not_break_playback(h):
    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    h.storage.record_play = boom
    await h.play(yt("a"), yt("b"))
    h.finish()
    await settle()
    assert h.player.queue.current.title == "b"
    assert h.kinds == ["track_start", "track_start"]
