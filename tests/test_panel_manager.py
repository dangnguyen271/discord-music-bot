import asyncio
from types import SimpleNamespace

import discord
import pytest

from musicbot.cogs.panel_manager import PanelManager
from musicbot.models import Track
from musicbot.queue import TrackQueue
from musicbot.storage import Storage

GUILD = 42


def yt(vid: str, **kw) -> Track:
    return Track(title=vid, url=f"https://www.youtube.com/watch?v={vid * 11}", duration=200, **kw)


class FakeMessage:
    def __init__(self, edits):
        self.edits = edits

    async def edit(self, **fields):
        self.edits.append(fields)


class FakeChannel:
    def __init__(self):
        self.edits: list[dict] = []

    def get_partial_message(self, message_id):
        return FakeMessage(self.edits)


class FakeYtdl:
    def __init__(self, result=None, error=None):
        self.result = result or []
        self.error = error
        self.calls: list[tuple[str, set[str], int]] = []
        self.gate = asyncio.Event()
        self.gate.set()

    async def related_many(self, video_id, exclude, limit=10):
        self.calls.append((video_id, set(exclude), limit))
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def storage():
    db = Storage(":memory:")
    yield db
    db.close()


def harness(ytdl, storage):
    channel = FakeChannel()
    bot = SimpleNamespace(
        storage=storage,
        ytdl=ytdl,
        get_partial_messageable=lambda channel_id, guild_id: channel,
    )
    queue = TrackQueue()
    player = SimpleNamespace(
        guild_id=GUILD,
        queue=queue,
        history=["hhhhhhhhhhh"],
        suggestions=[],
        text_channel_id=1,
        panel_message_id=2,
        position=0,
        is_paused=False,
    )
    return PanelManager(bot, cog=None), player, channel


def start(player, track, *upcoming):
    player.queue.add(list(upcoming))
    player.queue.current = track


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


async def test_suggestions_stored_and_panel_edited_with_dropdown(storage):
    ytdl = FakeYtdl(result=[yt("s"), yt("t")])
    panel, player, channel = harness(ytdl, storage)
    current = yt("a")
    start(player, current, yt("b"), Track(title="lazy", url=None, query="lazy"))

    panel.schedule_suggestions(player, current)
    await settle()

    assert ytdl.calls == [("a" * 11, {"hhhhhhhhhhh", "b" * 11, "a" * 11}, 10)]
    assert [t.title for t in player.suggestions] == ["s", "t"]
    [edit] = channel.edits
    [select] = [i for i in edit["view"].children if isinstance(i, discord.ui.Select)]
    assert [o.value for o in select.options] == ["s" * 11, "t" * 11]


async def test_suggestions_dropped_when_track_changed_meanwhile(storage):
    ytdl = FakeYtdl(result=[yt("s")])
    ytdl.gate.clear()
    panel, player, channel = harness(ytdl, storage)
    current = yt("a")
    start(player, current)

    panel.schedule_suggestions(player, current)
    await settle()
    player.queue.current = yt("b")
    ytdl.gate.set()
    await settle()

    assert player.suggestions == []
    assert channel.edits == []


async def test_new_track_cancels_previous_fetch(storage):
    ytdl = FakeYtdl(result=[yt("s")])
    ytdl.gate.clear()
    panel, player, _ = harness(ytdl, storage)
    first, second = yt("a"), yt("b")
    start(player, first)
    panel.schedule_suggestions(player, first)
    await settle()
    [task] = panel._suggestion_tasks.values()

    player.queue.current = second
    panel.schedule_suggestions(player, second)
    await settle()

    assert task.cancelled()
    assert [c[0] for c in ytdl.calls] == ["a" * 11, "b" * 11]


async def test_no_fetch_without_video_id(storage):
    ytdl = FakeYtdl(result=[yt("s")])
    panel, player, channel = harness(ytdl, storage)
    current = Track(title="sc", url="https://soundcloud.com/x/y", source="soundcloud")
    start(player, current)

    panel.schedule_suggestions(player, current)
    await settle()

    assert ytdl.calls == []
    assert channel.edits == []


async def test_fetch_error_is_logged_not_raised(storage, caplog):
    ytdl = FakeYtdl(error=RuntimeError("boom"))
    panel, player, channel = harness(ytdl, storage)
    current = yt("a")
    start(player, current)

    panel.schedule_suggestions(player, current)
    await settle()

    assert player.suggestions == []
    assert channel.edits == []
    assert "Loading suggestions failed" in caplog.text
    assert panel._suggestion_tasks == {}
