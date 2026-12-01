import discord

from musicbot.models import LoopMode, Track
from musicbot.panel import (
    PanelState,
    PanelView,
    build_panel_embed,
    search_choices,
    suggestion_exclude,
    suggestion_options,
)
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


def _suggestion(i: int, **kw) -> Track:
    vid = chr(ord("a") + i) * 11
    fields = {"title": f"Song {i}", "uploader": f"Artist {i}", "url": f"https://www.youtube.com/watch?v={vid}"}
    fields.update(kw)
    return _track(**fields)


def test_suggestion_options_label_description_and_value():
    options = suggestion_options([_suggestion(0, duration=225), _suggestion(1, duration=None, uploader=None)])

    assert options[0].label == "Song 0 — Artist 0"
    assert options[0].description == "3:45"
    assert options[0].value == "aaaaaaaaaaa"
    assert options[1].label == "Song 1"
    assert options[1].description is None
    assert options[1].value == "bbbbbbbbbbb"


def test_suggestion_options_truncate_label_to_100():
    options = suggestion_options([_suggestion(0, title="x" * 150)])

    assert len(options[0].label) == 100
    assert options[0].label.endswith("…")


def test_suggestion_options_capped_at_10_and_skip_tracks_without_video_id():
    tracks = [_suggestion(0, url=None)] + [_suggestion(i) for i in range(1, 13)]

    options = suggestion_options(tracks)

    assert [o.value for o in options] == [chr(ord("a") + i) * 11 for i in range(1, 11)]


def _selects(view: discord.ui.View) -> list[discord.ui.Select]:
    return [item for item in view.children if isinstance(item, discord.ui.Select)]


async def test_panel_view_with_suggestions_adds_dropdown_on_row_1():
    view = PanelView(cog=None, suggestions=[_suggestion(i) for i in range(3)])

    [select] = _selects(view)
    assert select.custom_id == "np:suggest"
    assert select.placeholder == "Suggested next…"
    assert select.min_values == 1 and select.max_values == 1
    assert select.row == 1
    assert [o.value for o in select.options] == ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    assert len([item for item in view.children if isinstance(item, discord.ui.Button)]) == 5


async def test_panel_view_without_suggestions_or_disabled_has_no_dropdown():
    assert _selects(PanelView(cog=None, suggestions=[])) == []
    assert _selects(PanelView(cog=None, disabled=True, suggestions=[_suggestion(0)])) == []


async def test_persistent_panel_view_routes_suggest_dropdown():
    view = PanelView.persistent(cog=None)

    assert view.is_persistent()
    assert [s.custom_id for s in _selects(view)] == ["np:suggest"]


def test_suggestion_exclude_combines_history_upcoming_and_current():
    upcoming = [_suggestion(1), _track(url=None, query="lazy spotify track")]

    exclude = suggestion_exclude(["zzzzzzzzzzz"], upcoming, _suggestion(2))

    assert exclude == {"zzzzzzzzzzz", "bbbbbbbbbbb", "ccccccccccc"}
    assert suggestion_exclude([], [], None) == set()
