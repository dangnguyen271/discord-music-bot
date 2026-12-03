from types import SimpleNamespace

import pytest

from musicbot.cogs.music import MusicCog, voice_refusal
from musicbot.models import Track
from musicbot.policy import VoiceDecision
from musicbot.queue import TrackQueue


@pytest.mark.parametrize(
    "decision,bot_channel,expected",
    [
        (VoiceDecision.REFUSE_NOT_IN_VC, None, "Join a voice channel first."),
        (VoiceDecision.REFUSE_BUSY, "<#42>", "I'm busy in <#42> — join there."),
        (VoiceDecision.REFUSE_WRONG_VC, "<#42>", "You need to be in <#42> to do that."),
        (VoiceDecision.REFUSE_WRONG_VC, None, "I'm not in a voice channel."),
    ],
)
def test_voice_refusal_wording(decision, bot_channel, expected):
    assert voice_refusal(decision, bot_channel) == expected


def test_volume_command_range_is_0_to_100():
    [level] = MusicCog.volume.parameters
    assert (level.min_value, level.max_value) == (0, 100)
    assert "0–100%" in MusicCog.volume.description


@pytest.mark.parametrize("decision", [VoiceDecision.JOIN, VoiceDecision.OK, VoiceDecision.MOVE])
def test_voice_refusal_none_for_allowed_decisions(decision):
    assert voice_refusal(decision, "<#42>") is None


class FakeResponse:
    def __init__(self):
        self.sent: list[tuple[str, bool]] = []

    def is_done(self):
        return bool(self.sent)

    async def send_message(self, content, *, ephemeral=False):
        self.sent.append((content, ephemeral))


class FakePlayer:
    def __init__(self, suggestions, room=500):
        self.queue = TrackQueue(max_size=room)
        self.queue.current = Track(title="Now", url="https://www.youtube.com/watch?v=nnnnnnnnnnn")
        self.suggestions = suggestions
        self.enqueued: list[Track] = []

    async def enqueue(self, tracks, *, front=False):
        assert not front
        self.enqueued += tracks
        return self.queue.add(tracks)


def _suggestion(vid: str) -> Track:
    return Track(title=f"Song {vid}", url=f"https://www.youtube.com/watch?v={vid * 11}", duration=65)


@pytest.fixture
def cog(monkeypatch):
    cog = MusicCog(SimpleNamespace())
    cog.shown = []

    async def show(player):
        cog.shown.append([t.title for t in player.suggestions])

    monkeypatch.setattr(cog.panel, "show", show)
    return cog


def _pick(cog, player, monkeypatch):
    async def ensure_voice(interaction, wants_join):
        assert wants_join is False
        return player

    monkeypatch.setattr(cog, "ensure_voice", ensure_voice)
    return SimpleNamespace(response=FakeResponse(), user=SimpleNamespace(id=7))


async def test_suggestion_pick_appends_to_end_and_refreshes_panel(cog, monkeypatch):
    player = FakePlayer([_suggestion("a"), _suggestion("b")])
    player.queue.add([_suggestion("q")])
    interaction = _pick(cog, player, monkeypatch)

    await cog.on_suggestion(interaction, "b" * 11)

    assert [t.title for t in player.queue.upcoming] == ["Song q", "Song b"]
    assert player.enqueued[0].requester_id == 7
    assert interaction.response.sent == [("Added **Song b** (1:05) — position 2", False)]
    assert [t.title for t in player.suggestions] == ["Song a"]
    assert cog.shown == [["Song a"]]


async def test_suggestion_pick_unknown_value_has_expired(cog, monkeypatch):
    player = FakePlayer([_suggestion("a")])
    interaction = _pick(cog, player, monkeypatch)

    await cog.on_suggestion(interaction, "z" * 11)

    assert interaction.response.sent == [("That suggestion has expired.", True)]
    assert player.enqueued == []


async def test_suggestion_pick_queue_full(cog, monkeypatch):
    player = FakePlayer([_suggestion("a")], room=0)
    interaction = _pick(cog, player, monkeypatch)

    await cog.on_suggestion(interaction, "a" * 11)

    assert interaction.response.sent == [("Queue is full (0 tracks).", True)]
    assert [t.title for t in player.suggestions] == ["Song a"]
    assert cog.shown == []


# --- /move ----------------------------------------------------------------


def _queued_player(*names):
    player = FakePlayer([])
    player.queue.add([_suggestion(n) for n in names])
    return player


def test_move_command_options():
    src, to = MusicCog.move.parameters
    assert (src.display_name, src.required, src.min_value) == ("from", True, 1)
    assert (to.name, to.required, to.default, to.min_value) == ("to", False, 1, 1)


async def test_move_to_front_by_default(cog, monkeypatch):
    player = _queued_player("a", "b", "c")
    interaction = _pick(cog, player, monkeypatch)
    await cog.move.callback(cog, interaction, 3)
    assert [t.title for t in player.queue.upcoming] == ["Song c", "Song a", "Song b"]
    assert interaction.response.sent == [("Moved **Song c** (1:05) to play next", False)]


async def test_move_to_position(cog, monkeypatch):
    player = _queued_player("a", "b", "c")
    interaction = _pick(cog, player, monkeypatch)
    await cog.move.callback(cog, interaction, 1, 9)
    assert [t.title for t in player.queue.upcoming] == ["Song b", "Song c", "Song a"]
    assert interaction.response.sent == [("Moved **Song a** (1:05) to position 3", False)]


async def test_move_bad_position_is_ephemeral(cog, monkeypatch):
    player = _queued_player("a")
    interaction = _pick(cog, player, monkeypatch)
    await cog.move.callback(cog, interaction, 4)
    assert interaction.response.sent == [("There's no track at position 4.", True)]
    assert [t.title for t in player.queue.upcoming] == ["Song a"]
