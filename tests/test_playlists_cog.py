from musicbot.cogs.playlists import SHOW_LIMIT, show_description, track_line
from musicbot.models import Track


def _track(title="Song", duration=185, **kw):
    return Track(title=title, url="https://example.com/x", duration=duration, **kw)


def test_track_line_with_duration():
    assert track_line(1, _track("Song", 185)) == "1. Song (3:05)"


def test_track_line_without_duration():
    assert track_line(2, _track("Song", None)) == "2. Song"


def test_track_line_live():
    assert track_line(3, _track("Radio", None, is_live=True)) == "3. Radio (live)"


def test_track_line_escapes_markdown():
    assert track_line(1, _track("a*b*", 60)) == r"1. a\*b\* (1:00)"


def test_show_description_short_has_no_more_line():
    text = show_description([_track(f"T{i}") for i in range(3)])
    assert text.splitlines() == ["1. T0 (3:05)", "2. T1 (3:05)", "3. T2 (3:05)"]


def test_show_description_truncates_with_more_line():
    text = show_description([_track(f"T{i}") for i in range(SHOW_LIMIT + 7)])
    lines = text.splitlines()
    assert len(lines) == SHOW_LIMIT + 1
    assert lines[SHOW_LIMIT - 1].startswith(f"{SHOW_LIMIT}. ")
    assert lines[-1] == "…and 7 more"


def test_plural():
    from musicbot.cogs.playlists import _plural

    assert _plural(1) == "1 track"
    assert _plural(0) == "0 tracks"
    assert _plural(5) == "5 tracks"
