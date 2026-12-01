import pytest

from musicbot.classify import ClassifiedInput, InputKind, classify

VID = "dQw4w9WgXcQ"
WATCH = f"https://www.youtube.com/watch?v={VID}"


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        (f"youtu.be/{VID}", InputKind.YT_VIDEO, WATCH),
        (f"https://youtu.be/{VID}?t=3", InputKind.YT_VIDEO, WATCH),
        (f"https://www.youtube.com/watch?v={VID}&list=PLx&t=5", InputKind.YT_VIDEO, WATCH),
        (f"https://music.youtube.com/watch?v={VID}", InputKind.YT_VIDEO, WATCH),
        (f"https://m.youtube.com/watch?v={VID}", InputKind.YT_VIDEO, WATCH),
        (f"https://youtube.com/shorts/{VID}", InputKind.YT_VIDEO, WATCH),
        (f"https://www.youtube.com/live/{VID}", InputKind.YT_VIDEO, WATCH),
        (
            "https://www.youtube.com/playlist?list=PLabc",
            InputKind.YT_PLAYLIST,
            "https://www.youtube.com/playlist?list=PLabc",
        ),
        (
            "https://music.youtube.com/playlist?list=OLAK5uy_x",
            InputKind.YT_PLAYLIST,
            "https://www.youtube.com/playlist?list=OLAK5uy_x",
        ),
        (
            "https://www.youtube.com/@channel",
            InputKind.DIRECT_URL,
            "https://www.youtube.com/@channel",
        ),
        ("https://soundcloud.com/artist/song", InputKind.SOUNDCLOUD, "https://soundcloud.com/artist/song"),
        ("https://on.soundcloud.com/abc", InputKind.SOUNDCLOUD, "https://on.soundcloud.com/abc"),
        ("https://example.com/a.mp3", InputKind.DIRECT_URL, "https://example.com/a.mp3"),
        ("https://example.com/stream", InputKind.DIRECT_URL, "https://example.com/stream"),
        (
            "  never gonna give you up ",
            InputKind.SEARCH,
            "never gonna give you up",
        ),
    ],
)
def test_classify(text, kind, value):
    result = classify(text)
    assert result.kind is kind
    assert result.value == value


@pytest.mark.parametrize(
    ("text", "stype"),
    [
        ("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC?si=z", "track"),
        ("https://open.spotify.com/intl-de/album/4uLU6hMCjMI75M1A2tKUQC", "album"),
        ("open.spotify.com/playlist/4uLU6hMCjMI75M1A2tKUQC", "playlist"),
    ],
)
def test_spotify(text, stype):
    result = classify(text)
    assert isinstance(result, ClassifiedInput)
    assert result.kind is InputKind.SPOTIFY
    assert result.spotify_type == stype
    assert result.spotify_id == "4uLU6hMCjMI75M1A2tKUQC"


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_raises(text):
    with pytest.raises(ValueError):
        classify(text)


def test_unsupported_spotify_raises():
    with pytest.raises(ValueError, match="Unsupported Spotify link"):
        classify("https://open.spotify.com/artist/4uLU6hMCjMI75M1A2tKUQC")
