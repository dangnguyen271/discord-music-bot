import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from musicbot.cogs.wrap import WrapCog
from musicbot.models import Track
from musicbot.storage import Storage, PlayStats
from musicbot.wrap import (
    PERIODS,
    RETENTION_DAYS,
    TITLE_LIMIT,
    build_wrap_embed,
    empty_message,
    format_listening_time,
    member_empty_message,
)


def stats(**kw) -> PlayStats:
    defaults = dict(
        total_plays=42,
        total_seconds=2 * 3600 + 13 * 60 + 5,
        top_songs=[("Never Gonna Give You Up", 5), ("Bohemian Rhapsody", 1)],
        top_artists=[("Rick Astley", 5), ("Queen", 1)],
        top_listeners=[(7, 30), (8, 1)],
        busiest_day=("Friday", 12),
    )
    defaults.update(kw)
    return PlayStats(**defaults)


def fields(embed):
    return {f.name: f.value for f in embed.fields}


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0s"), (45, "45s"), (60, "1m"), (13 * 60 + 59, "13m"), (3600, "1h 0m"), (7985, "2h 13m")],
)
def test_format_listening_time(seconds, expected):
    assert format_listening_time(seconds) == expected


def test_empty_week_has_no_embed():
    empty = PlayStats(0, 0, [], [], [], None)
    assert build_wrap_embed(empty, "My Server") is None
    assert empty_message(PERIODS["week"]) == "No plays recorded in the last 7 days yet."


def test_periods():
    assert {k: (p.days, p.title) for k, p in PERIODS.items()} == {
        "week": (7, "Weekly wrap"),
        "month": (30, "Monthly wrap"),
        "3months": (90, "3-month wrap"),
        "year": (365, "Yearly wrap"),
    }
    assert RETENTION_DAYS == max(p.days for p in PERIODS.values()) == 365


@pytest.mark.parametrize(
    ("key", "title", "footer", "empty", "member_empty"),
    [
        ("month", "🎧 Monthly wrap — S", "Last 30 days", "No plays recorded in the last 30 days yet.",
         "No plays requested by A\\*b in the last 30 days."),
        ("3months", "🎧 3-month wrap — S", "Last 90 days", "No plays recorded in the last 90 days yet.",
         "No plays requested by A\\*b in the last 90 days."),
        ("year", "🎧 Yearly wrap — S", "Last 365 days", "No plays recorded in the last 365 days yet.",
         "No plays requested by A\\*b in the last 365 days."),
    ],
)
def test_longer_period_embed(key, title, footer, empty, member_empty):
    period = PERIODS[key]
    embed = build_wrap_embed(stats(), "S", period)
    assert embed.title == title
    assert embed.footer.text == footer
    # Over more than a week the weekday is a pattern, not one specific day.
    assert fields(embed)["Busiest weekday"] == "Friday — 12 plays"
    assert "Busiest day" not in fields(embed)
    assert empty_message(period) == empty
    assert member_empty_message("A*b", period) == member_empty


def test_server_embed():
    embed = build_wrap_embed(stats(), "My Server")
    assert embed.title == "🎧 Weekly wrap — My Server"
    assert embed.footer.text == "Last 7 days"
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
    storage.record_play(1, song, 60, now - 8 * 24 * 3600)  # outside the week
    storage.record_play(1, song, 60, now - 200 * 24 * 3600)  # only in the year
    storage.record_play(1, song, 60, now - 400 * 24 * 3600)  # older than any period
    yield WrapCog(SimpleNamespace(storage=storage))
    storage.close()


def interaction():
    return SimpleNamespace(guild=SimpleNamespace(id=1, name="Srv"), response=FakeResponse())


async def test_wrap_command_server_view(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i)
    [(content, embed, ephemeral)] = i.response.sent
    assert content is None and ephemeral is False
    assert embed.title == "🎧 Weekly wrap — Srv"
    assert fields(embed)["Plays & listening time"] == "2 plays · 2m"
    assert fields(embed)["Top listeners"] == "1. <@7> — 1 play"


async def test_wrap_command_member_view(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, user=SimpleNamespace(id=7, display_name="Alice"))
    [(_, embed, _)] = i.response.sent
    assert embed.title == "🎧 Weekly wrap — Alice"
    assert fields(embed)["Plays & listening time"] == "1 play · 1m"


async def test_wrap_command_empty_week_is_ephemeral(wrap_cog):
    i = interaction()
    i.guild.id = 2  # no plays in this server
    await wrap_cog.wrap.callback(wrap_cog, i)
    assert i.response.sent == [("No plays recorded in the last 7 days yet.", None, True)]


async def test_wrap_command_member_without_plays_is_ephemeral(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, user=SimpleNamespace(id=99, display_name="No*body"))
    assert i.response.sent == [("No plays requested by No\\*body in the last 7 days.", None, True)]


@pytest.mark.parametrize(("period", "plays", "title"), [
    ("month", "3 plays · 3m", "🎧 Monthly wrap — Srv"),
    ("3months", "3 plays · 3m", "🎧 3-month wrap — Srv"),
    ("year", "4 plays · 4m", "🎧 Yearly wrap — Srv"),
])
async def test_wrap_command_period(wrap_cog, period, plays, title):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, period=period)
    [(_, embed, _)] = i.response.sent
    assert embed.title == title
    assert fields(embed)["Plays & listening time"] == plays


async def test_wrap_command_member_without_plays_in_period(wrap_cog):
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, period="year", user=SimpleNamespace(id=99, display_name="Bob"))
    assert i.response.sent == [("No plays requested by Bob in the last 365 days.", None, True)]


def test_wrap_command_offers_the_four_periods(wrap_cog):
    [param] = [p for p in wrap_cog.wrap.parameters if p.name == "period"]
    assert [(c.name, c.value) for c in param.choices] == [
        ("Week", "week"), ("Month", "month"), ("3 months", "3months"), ("Year", "year"),
    ]
    assert not param.required


async def test_prune_keeps_a_year(wrap_cog):
    await wrap_cog.prune.coro(wrap_cog)
    i = interaction()
    await wrap_cog.wrap.callback(wrap_cog, i, period="year")
    [(_, embed, _)] = i.response.sent
    assert fields(embed)["Plays & listening time"] == "4 plays · 4m"
    assert wrap_cog.bot.storage.play_stats(1, since=0).total_plays == 4  # the 400-day-old play is gone
