import logging
from importlib.resources import files
from types import SimpleNamespace

import discord
import pytest

from musicbot import donate as donate_mod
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
    def __init__(self, error=None, no_files=False):
        self.no_files = no_files
        self.sent: list[str] = []
        self.files: list[discord.File | None] = []
        self.error = error

    async def send(self, content, **kwargs):
        if self.error or (self.no_files and "file" in kwargs):
            if not self.error:
                raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no")
            raise self.error
        self.sent.append(content)
        self.files.append(kwargs.get("file"))


def make_cog(channel, text_channel_id=5):
    player = SimpleNamespace(guild_id=1, text_channel_id=text_channel_id)
    music = SimpleNamespace(
        event_hooks=[], panel=SimpleNamespace(channel=lambda p: channel)
    )
    bot = SimpleNamespace(
        players=SimpleNamespace(get=lambda gid: player),
        get_cog=lambda name: music,
        storage=FakeStorage(),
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
        self.files = []

    async def send_message(self, content, **kwargs):
        self.sent.append(content)
        self.files.append(kwargs.get("file"))


async def test_donate_command_replies_publicly():
    cog, _, _ = make_cog(FakeChannel())
    response = FakeResponse()
    await cog.donate.callback(cog, SimpleNamespace(response=response))
    assert response.sent == [DONATE_TEXT]
    assert [f.filename for f in response.files] == ["donate_qr.png"]


def test_qr_asset_is_a_png():
    data = (files("musicbot") / "assets" / "donate_qr.png").read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")


async def test_auto_message_attaches_a_fresh_qr_file_each_time():
    channel = FakeChannel()
    cog, _, _ = make_cog(channel)
    for _ in range(6):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == [DONATE_TEXT, DONATE_TEXT]
    assert [f.filename for f in channel.files] == ["donate_qr.png", "donate_qr.png"]
    assert channel.files[0] is not channel.files[1]


@pytest.fixture
def no_asset(monkeypatch):
    monkeypatch.setattr(donate_mod, "_QR_WARNED", False)
    monkeypatch.setattr(donate_mod, "_QR_ASSET", files("musicbot") / "assets" / "missing.png")


async def test_missing_asset_sends_text_only_and_warns_once(no_asset, caplog):
    channel = FakeChannel()
    cog, _, _ = make_cog(channel)
    response = FakeResponse()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            await cog.on_player_event(PlayerEvent("track_start", 1))
        await cog.donate.callback(cog, SimpleNamespace(response=response))
    assert channel.sent == [DONATE_TEXT]
    assert channel.files == [None]
    assert response.sent == [DONATE_TEXT]
    assert response.files == [None]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


async def test_forbidden_attachment_falls_back_to_text(caplog):
    channel = FakeChannel(no_files=True)
    cog, _, _ = make_cog(channel)
    for _ in range(3):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == [DONATE_TEXT]
    assert channel.files == [None]


async def test_donate_command_forbidden_attachment_falls_back_to_text():
    class Resp(FakeResponse):
        async def send_message(self, content, **kwargs):
            if "file" in kwargs:
                raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no")
            await super().send_message(content, **kwargs)

    cog, _, _ = make_cog(FakeChannel())
    response = Resp()
    await cog.donate.callback(cog, SimpleNamespace(response=response))
    assert response.sent == [DONATE_TEXT]
    assert response.files == [None]


class FakeStorage:
    def __init__(self):
        self.auto = {}

    def get_settings(self, guild_id):
        return SimpleNamespace(donate_auto=self.auto.get(guild_id, True))

    def set_donate_auto(self, guild_id, enabled):
        self.auto[guild_id] = enabled


def with_storage(cog):
    return cog.bot.storage


async def test_nothing_posted_when_auto_is_off():
    channel = FakeChannel()
    cog, _, _ = make_cog(channel)
    with_storage(cog).auto[1] = False
    for _ in range(6):
        await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == []


async def test_turning_auto_back_on_starts_a_fresh_count():
    channel = FakeChannel()
    cog, _, _ = make_cog(channel)
    storage = with_storage(cog)
    await cog.on_player_event(PlayerEvent("track_start", 1))
    await cog.on_player_event(PlayerEvent("track_start", 1))
    response = FakeResponse()
    await cog.donate.callback(cog, SimpleNamespace(response=response, guild_id=1), "off")
    await cog.donate.callback(cog, SimpleNamespace(response=response, guild_id=1), "on")
    assert storage.auto[1] is True
    await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == []  # would have been the 3rd without the reset
    await cog.on_player_event(PlayerEvent("track_start", 1))
    await cog.on_player_event(PlayerEvent("track_start", 1))
    assert channel.sent == [DONATE_TEXT]


@pytest.mark.parametrize("choice, enabled", [("off", False), ("on", True)])
async def test_donate_auto_toggle_replies_publicly_without_donate_text(choice, enabled):
    cog, _, _ = make_cog(FakeChannel())
    storage = with_storage(cog)
    response = FakeResponse()
    await cog.donate.callback(cog, SimpleNamespace(response=response, guild_id=1), choice)
    assert storage.auto[1] is enabled
    assert response.sent == [f"Automatic donate messages are now **{choice}** for this server."]
    assert response.files == [None]


async def test_plain_donate_unchanged_and_leaves_setting_alone():
    cog, _, _ = make_cog(FakeChannel())
    storage = with_storage(cog)
    response = FakeResponse()
    await cog.donate.callback(cog, SimpleNamespace(response=response, guild_id=1), None)
    assert response.sent == [DONATE_TEXT]
    assert storage.auto == {}
