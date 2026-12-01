from types import SimpleNamespace

import discord

from musicbot.cogs.donate import DonateCog
from musicbot.donate import DONATE_TEXT, DonateCounter
from musicbot.player import PlayerEvent


def test_donate_text_exact():
    assert DONATE_TEXT == "Hãy donate vì Đăng đã hát 3 bài:\nSTK: 6420800306\nNgân hàng: BIDV"


def test_counter_true_on_every_third_start():
    counter = DonateCounter()
    assert [counter.on_track_start() for _ in range(7)] == [False, False, True, False, False, True, False]


def test_counter_reset():
    counter = DonateCounter()
    counter.on_track_start()
    counter.on_track_start()
    counter.reset()
    assert [counter.on_track_start() for _ in range(3)] == [False, False, True]


class FakeChannel:
    def __init__(self, error=None):
        self.sent: list[str] = []
        self.error = error

    async def send(self, content):
        if self.error:
            raise self.error
        self.sent.append(content)


def make_cog(channel, text_channel_id=5):
    player = SimpleNamespace(guild_id=1, text_channel_id=text_channel_id)
    music = SimpleNamespace(
        event_hooks=[], panel=SimpleNamespace(channel=lambda p: channel)
    )
    bot = SimpleNamespace(
        players=SimpleNamespace(get=lambda gid: player), get_cog=lambda name: music
    )
    return DonateCog(bot), player, music


async def test_posts_on_every_third_track_start():
    channel = FakeChannel()
    cog, _, music = make_cog(channel)
    await cog.cog_load()
    assert music.event_hooks == [cog.on_player_event]
    for _ in range(6):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == [DONATE_TEXT, DONATE_TEXT]


async def test_other_events_do_not_count_and_disconnect_resets():
    channel = FakeChannel()
    cog, _, _ = make_cog(channel)
    await cog.on_player_event(PlayerEvent("track_start", 1))
    await cog.on_player_event(PlayerEvent("track_start", 1))
    await cog.on_player_event(PlayerEvent("track_error", 1))
    await cog.on_player_event(PlayerEvent("queue_end", 1))
    await cog.on_player_event(PlayerEvent("disconnected", 1))
    for _ in range(2):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == []
    await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == [DONATE_TEXT]


async def test_no_channel_skips_silently():
    channel = FakeChannel()
    cog, _, _ = make_cog(channel, text_channel_id=None)
    for _ in range(3):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == []


async def test_unsendable_channel_is_swallowed(caplog):
    response = SimpleNamespace(status=403, reason="Forbidden")
    channel = FakeChannel(error=discord.Forbidden(response, "no"))
    cog, player, _ = make_cog(channel)
    for _ in range(3):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert "donate" in caplog.text.lower()
    assert player.text_channel_id == 5  # the panel's channel state is left alone


class FakeResponse:
    def __init__(self):
        self.sent = []

    async def send_message(self, content):
        self.sent.append(content)


async def test_donate_command_replies_publicly():
    cog, _, _ = make_cog(FakeChannel())
    response = FakeResponse()
    await cog.donate.callback(cog, SimpleNamespace(response=response))
    assert response.sent == [DONATE_TEXT]
