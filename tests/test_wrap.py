import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from musicbot.cogs.wrap import WrapCog
from musicbot.models import Track
from musicbot.storage import Storage, WeeklyStats
from musicbot.wrap import EMPTY_MESSAGE, TITLE_LIMIT, build_wrap_embed, format_listening_time


def stats(**kw) -> WeeklyStats:
    defaults = dict(
        total_plays=42,
        total_seconds=2 * 3600 + 13 * 60 + 5,
        top_songs=[("Never Gonna Give You Up", 5), ("Bohemian Rhapsody", 1)],
        top_artists=[("Rick Astley", 5), ("Queen", 1)],
        top_listeners=[(7, 30), (8, 1)],
        busiest_day=("Friday", 12),
    )
    defaults.update(kw)
    return WeeklyStats(**defaults)


def fields(embed):
    return {f.name: f.value for f in embed.fields}


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0s"), (45, "45s"), (60, "1m"), (13 * 60 + 59, "13m"), (3600, "1h 0m"), (7985, "2h 13m")],
)
def test_format_listening_time(seconds, expected):
    assert format_listening_time(seconds) == expected


def test_empty_week_has_no_embed():
    empty = WeeklyStats(0, 0, [], [], [], None)
    assert build_wrap_embed(empty, "My Server") is None
    assert EMPTY_MESSAGE == "No plays recorded in the last 7 days yet."


def test_server_embed():
    embed = build_wrap_embed(stats(), "My Server")
    assert embed.title == "🎧 Weekly wrap — My Server"
    assert [f.name for f in embed.fields] == [
        "Plays & listening time", "Top songs", "Top artists", "Top listeners", "Busiest day",
    ]
    assert fields(embed) == {
        "Plays & listening time": "42 plays · 2h 13m",
        "Top songs": "1. Never Gonna Give You Up — 5 plays\n2. Bohemian Rhapsody — 1 play",
        "Top artists": "1. Rick Astley — 5 plays\n2. Queen — 1 play",
        "Top listeners": "1. <@7> — 30 plays\n2. <@8> — 1 play",
        "Busiest day": "Friday — 12 plays",
    }


def test_member_embed_has_no_listeners():
    embed = build_wrap_embed(stats(total_plays=1, total_seconds=40, top_listeners=[]), "Alice")
    assert embed.title == "🎧 Weekly wrap — Alice"
    assert "Top listeners" not in fields(embed)
    assert fields(embed)["Plays & listening time"] == "1 play · 40s"


def test_titles_truncated_and_escaped():
    long_title = "x" * 100
    embed = build_wrap_embed(
        stats(top_songs=[(long_title, 2), ("a*b*", 1)], top_artists=[("_c_", 1)]), "S"
    )
    first, second = fields(embed)["Top songs"].splitlines()
    assert first == f"1. {'x' * (TITLE_LIMIT - 1)}… — 2 plays"
    assert second == r"2. a\*b\* — 1 play"
    assert fields(embed)["Top artists"] == r"1. \_c\_ — 1 play"


def test_worst_case_fields_fit_embed_limits():
    nasty = "*" * 200
    embed = build_wrap_embed(
        stats(
            top_songs=[(nasty, 10**6)] * 5,
            top_artists=[(nasty, 10**6)] * 5,
            top_listeners=[(2**63 - 1, 10**6)] * 3,
        ),
        "n" * 100,
    )
    assert all(len(f.value) <= 1024 for f in embed.fields)
    assert len(embed.title) <= 256
    assert len(embed) <= 6000


# --- the /wrap command ----------------------------------------------------


class FakeResponse:
    def __init__(self):
        self.sent = []

    def is_done(self):
        return bool(self.sent)

    async def send_message(self, content=None, *, embed=None, ephemeral=False):
        self.sent.append((content, embed, ephemeral))


@pytest.fixture
def wrap_cog():
    storage = Storage(":memory:")
    now = time.time()
    song = Track(title="Song", url="https://www.youtube.com/watch?v=sssssssssss", uploader="Band")
    storage.record_play(1, replace(song, requester_id=7), 60, now - 60)
    storage.record_play(1, song, 60, now - 30)
    storage.record_play(1, song, 60, now - 8 * 24 * 3600)  # outside the window
    yield WrapCog(SimpleNamespace(storage=storage))
    storage.close()


def interaction():
    return SimpleNamespace(guild=SimpleNamespace(id=1, name="Srv"), response=FakeResponse())


async def test_wrap_command_server_view(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, None)
    [(content, embed, ephemeral)] = i.response.sent
    assert content is None and ephemeral is False
    assert embed.title == "🎧 Weekly wrap — Srv"
    assert fields(embed)["Plays & listening time"] == "2 plays · 2m"
    assert fields(embed)["Top listeners"] == "1. <@7> — 1 play"


async def test_wrap_command_member_view(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, SimpleNamespace(id=7, display_name="Alice"))
    [(_, embed, _)] = i.response.sent
    assert embed.title == "🎧 Weekly wrap — Alice"
    assert fields(embed)["Plays & listening time"] == "1 play · 1m"


async def test_wrap_command_empty_week_is_ephemeral(wrap_cog):
    i = interaction()
    i.guild.id = 2  # no plays in this server
    await wrap_cog.wrap.callback(wrap_cog, i, None)
    assert i.response.sent == [(EMPTY_MESSAGE, None, True)]


async def test_wrap_command_member_without_plays_is_ephemeral(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, SimpleNamespace(id=99, display_name="No*body"))
    assert i.response.sent == [("No plays requested by No\\*body in the last 7 days.", None, True)]
