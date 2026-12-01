import pytest

from musicbot.models import Track
from musicbot.resolver import ResolveError, Resolver
from musicbot.spotify import SpotifyError, SpotifyItem
from musicbot.ytdl import ExtractionError

VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


class FakeYtdl:
    def __init__(self, search_result=None, url_result=None, error=None):
        self.search_result = search_result or []
        self.url_result = url_result or []
        self.error = error
        self.calls = []

    async def search(self, query, limit=5, timeout=2.5):
        self.calls.append(("search", query, limit, timeout))
        if self.error:
            raise self.error
        return self.search_result

    async def resolve_url(self, url, limit=200):
        self.calls.append(("resolve_url", url, limit))
        if self.error:
            raise self.error
        return self.url_result

    async def stream(self, track):
        raise AssertionError("stream must not be called during resolve")


def spotify_returning(items):
    async def fetch(kind, spotify_id):
        return items

    return fetch


def spotify_failing(kind, spotify_id):
    raise SpotifyError("boom")


async def no_spotify(kind, spotify_id):
    raise AssertionError("spotify must not be called")


def track(title="Song", url=VIDEO):
    return Track(title=title, url=url)


async def test_search_uses_top_result():
    ytdl = FakeYtdl(search_result=[track("Top"), track("Second")])
    result = await Resolver(ytdl, no_spotify).resolve("some song", requester_id=42)
    assert [t.title for t in result.tracks] == ["Top"]
    assert result.tracks[0].requester_id == 42
    assert result.label == "Top"
    assert result.total_found == 1
    assert ytdl.calls == [("search", "some song", 1, 15.0)]


async def test_search_no_results_raises():
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(), no_spotify).resolve("nothing here", 1)
    assert str(exc.value) == 'No results for "nothing here"'


async def test_spotify_playlist_becomes_lazy_tracks():
    items = [SpotifyItem("Title", "Artist", 185_000), SpotifyItem("B", "C", None)]
    resolver = Resolver(FakeYtdl(), spotify_returning(items))
    result = await resolver.resolve("https://open.spotify.com/playlist/abc123", 7)
    first, second = result.tracks
    assert first.url is None
    assert first.query == "Artist - Title"
    assert first.title == "Artist - Title"
    assert first.source == "search"
    assert first.duration == 185
    assert first.uploader == "Artist"
    assert second.duration is None
    assert all(t.requester_id == 7 for t in result.tracks)
    assert result.label == "2 tracks from Spotify playlist"


async def test_spotify_single_track_label_is_title():
    resolver = Resolver(FakeYtdl(), spotify_returning([SpotifyItem("T", "A", 1000)]))
    result = await resolver.resolve("https://open.spotify.com/track/abc123", 1)
    assert result.label == "A - T"


async def test_spotify_album_label():
    items = [SpotifyItem("T", "A", None)] * 3
    resolver = Resolver(FakeYtdl(), spotify_returning(items))
    result = await resolver.resolve("https://open.spotify.com/album/abc123", 1)
    assert result.label == "3 tracks from Spotify album"


async def test_import_cap_200():
    items = [SpotifyItem(f"T{i}", "A", None) for i in range(250)]
    resolver = Resolver(FakeYtdl(), spotify_returning(items))
    result = await resolver.resolve("https://open.spotify.com/playlist/abc123", 1)
    assert len(result.tracks) == 200
    assert result.total_found == 250


async def test_custom_import_cap_passed_to_ytdl():
    ytdl = FakeYtdl(url_result=[track()])
    await Resolver(ytdl, no_spotify, import_cap=50).resolve(VIDEO, 1)
    assert ytdl.calls == [("resolve_url", VIDEO, 50)]


async def test_resolve_never_fetches_streams():
    ytdl = FakeYtdl(url_result=[track("a"), track("b")], search_result=[track("c")])
    resolver = Resolver(ytdl, spotify_returning([SpotifyItem("T", "A", None)]))
    await resolver.resolve(VIDEO, 1)
    await resolver.resolve("a query", 1)
    await resolver.resolve("https://open.spotify.com/track/abc123", 1)


async def test_url_single_track_label_and_requester():
    ytdl = FakeYtdl(url_result=[track("One")])
    result = await Resolver(ytdl, no_spotify).resolve(VIDEO, 9)
    assert result.label == "One"
    assert result.tracks[0].requester_id == 9
    assert result.total_found == 1


async def test_playlist_label():
    ytdl = FakeYtdl(url_result=[track("a"), track("b"), track("c")])
    result = await Resolver(ytdl, no_spotify).resolve(
        "https://www.youtube.com/playlist?list=PL123", 3
    )
    assert result.label == "3 tracks from playlist"
    assert result.total_found == 3
    assert all(t.requester_id == 3 for t in result.tracks)


async def test_empty_playlist_raises():
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(url_result=[]), no_spotify).resolve(VIDEO, 1)
    assert str(exc.value) == "That playlist is empty or unavailable"


async def test_extraction_error_message():
    original = ExtractionError("nope")
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(error=original), no_spotify).resolve(VIDEO, 1)
    assert str(exc.value) == "Couldn't load that link"
    assert exc.value.__cause__ is original


async def test_spotify_error_message():
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(), spotify_failing).resolve(
            "https://open.spotify.com/track/abc123", 1
        )
    assert str(exc.value) == "Couldn't read that Spotify link"
    assert isinstance(exc.value.__cause__, SpotifyError)


async def test_classify_error_message():
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(), no_spotify).resolve("https://open.spotify.com/user/xyz", 1)
    assert str(exc.value) == "Unsupported Spotify link"
    assert isinstance(exc.value.__cause__, ValueError)


async def test_empty_input_message():
    with pytest.raises(ResolveError) as exc:
        await Resolver(FakeYtdl(), no_spotify).resolve("   ", 1)
    assert str(exc.value) == "Empty input"
