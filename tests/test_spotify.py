from pathlib import Path

import pytest

from musicbot.spotify import SpotifyError, SpotifyItem, parse_embed_html

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_track_fixture():
    items = parse_embed_html(load("spotify_track.html"))
    assert items == [SpotifyItem("Never Gonna Give You Up", "Rick Astley", 213573)]


def test_album_fixture():
    items = parse_embed_html(load("spotify_album.html"))
    assert len(items) == 18
    assert items[0] == SpotifyItem("Global Warming (feat. Sensato)", "Pitbull, Sensato", 85400)


def test_playlist_fixture():
    items = parse_embed_html(load("spotify_playlist.html"))
    assert len(items) >= 20
    assert all(i.title and i.artist for i in items)
    assert items[0] == SpotifyItem("Babydoll", "Jamie Miller", 178822)


def test_no_next_data_raises():
    with pytest.raises(SpotifyError):
        parse_embed_html("<html></html>")


@pytest.mark.parametrize(
    "html",
    [
        '<script id="__NEXT_DATA__" type="application/json">{not json</script>',
        '<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>',
    ],
)
def test_malformed_data_raises(html):
    with pytest.raises(SpotifyError):
        parse_embed_html(html)
