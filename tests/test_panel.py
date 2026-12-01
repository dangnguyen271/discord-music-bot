import discord

from musicbot.models import LoopMode, Track
from musicbot.panel import PanelState, PanelView, build_panel_embed, search_choices
from musicbot.policy import progress_bar


def _track(**kw) -> Track:
    defaults = dict(
        title="Song",
        url="https://www.youtube.com/watch?v=abcdefghijk",
        duration=225,
        uploader="Artist",
        thumbnail="https://i.ytimg.com/vi/abcdefghijk/hq.jpg",
    )
    defaults.update(kw)
    return Track(**defaults)


def _state(**kw) -> PanelState:
    defaults = dict(
        track=_track(),
        position=83,
        paused=False,
        loop=LoopMode.QUEUE,
        autoplay=True,
        volume=80,
        queue_len=4,
        requester_mention="<@123>",
    )
    defaults.update(kw)
    return PanelState(**defaults)


def test_embed_contains_progress_and_meta():
    embed = build_panel_embed(_state())

    assert progress_bar(83, 225) in embed.description
    assert "1:23 / 3:45" in embed.description
    assert embed.title == "Song"
    assert embed.url == "https://www.youtube.com/watch?v=abcdefghijk"
    fields = {f.name: f.value for f in embed.fields}
    assert fields["Loop"] == "Queue"
    assert fields["Autoplay"] == "On"
    assert fields["Volume"] == "80%"
    assert fields["Queue"] == "4 tracks"
    assert fields["Requested by"] == "<@123>"


def test_embed_live_track_shows_live_without_time():
    embed = build_panel_embed(_state(track=_track(duration=None, is_live=True)))

    assert "LIVE" in embed.description
    assert "/" not in embed.description


def test_search_choices_truncate_to_100():
    tracks = [
        _track(title="x" * 150, uploader="Up", duration=65),
        _track(title="Short", uploader="Chan", duration=225,
               url="https://www.youtube.com/watch?v=bbbbbbbbbbb"),
    ]

    choices = search_choices(tracks)

    assert len(choices[0].name) == 100
    assert choices[0].name.endswith("…")
    assert choices[0].value == "https://www.youtube.com/watch?v=abcdefghijk"
    assert choices[1].name == "Short — Chan (3:45)"
    assert choices[1].value == "https://www.youtube.com/watch?v=bbbbbbbbbbb"


def test_search_choices_skip_tracks_without_url():
    assert search_choices([_track(url=None)]) == []


async def test_panel_view_disabled_flag_disables_all_buttons():
    enabled = PanelView(cog=None)
    disabled = PanelView(cog=None, disabled=True)

    assert enabled.timeout is None
    ids = sorted(item.custom_id for item in enabled.children)
    assert ids == ["np:loop", "np:pause", "np:shuffle", "np:skip", "np:stop"]
    assert all(isinstance(item, discord.ui.Button) for item in disabled.children)
    assert not any(item.disabled for item in enabled.children)
    assert all(item.disabled for item in disabled.children)
