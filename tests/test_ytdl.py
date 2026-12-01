import time

import pytest

from musicbot.models import Track
from musicbot.ytdl import ExtractionError, YtdlSource

POT = "http://pot:4416"


class FakeExtractor:
    def __init__(self, script):
        self.script = list(script)
        self.calls: list[tuple[str, dict]] = []

    def extract(self, url, opts):
        self.calls.append((url, opts))
        item = self.script.pop(0) if self.script else ExtractionError("no more")
        if callable(item):
            return item()
        if isinstance(item, Exception):
            raise item
        return item


def entry(i, **kw):
    d = {"id": i, "title": f"T{i}", "duration": 100.0, "uploader": f"U{i}", "ie_key": "Youtube"}
    d.update(kw)
    return d


class FakeProber:
    """Returns scripted HTTP statuses (or raises scripted errors); 206 once exhausted."""

    def __init__(self, script=()):
        self.script = list(script)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        item = self.script.pop(0) if self.script else 206
        if isinstance(item, Exception):
            raise item
        return item


def src(script, clients=None, prober=None):
    ex = FakeExtractor(script)
    kwargs = {} if clients is None else {"fallback_clients": clients}
    return YtdlSource(ex, POT, prober=prober or FakeProber(), **kwargs), ex


def yt_info(n=1, **kw):
    d = {
        "id": "aaaaaaaaaaa",
        "url": f"https://stream/{n}",
        "http_headers": {"User-Agent": "UA"},
        "title": "Vid",
        "webpage_url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "extractor_key": "Youtube",
    }
    d.update(kw)
    return d


YT_TRACK = Track(title="Vid", url="https://www.youtube.com/watch?v=aaaaaaaaaaa")


async def test_search_maps_entries():
    s, ex = src([{"entries": [entry("aaaaaaaaaaa"), entry("bbbbbbbbbbb")]}])
    tracks = await s.search("hello", limit=2)
    assert [t.title for t in tracks] == ["T" + "a" * 11, "T" + "b" * 11]
    assert tracks[0].url == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    assert tracks[0].duration == 100
    assert tracks[0].uploader == "U" + "a" * 11
    url, opts = ex.calls[0]
    assert url == "ytsearch2:hello"
    assert opts["extract_flat"] == "in_playlist"
    assert opts["extractor_args"]["youtubepot-bgutilhttp"]["base_url"] == [POT]


async def test_search_timeout_returns_empty():
    s, _ = src([lambda: time.sleep(1) or {"entries": []}])
    assert await s.search("x", timeout=0.1) == []


async def test_flat_playlist_skips_unavailable():
    entries = [
        entry("aaaaaaaaaaa"),
        entry("bbbbbbbbbbb", title="[Private video]"),
        entry("ccccccccccc", title="[Deleted video]"),
        entry("ddddddddddd", availability="needs_auth"),
        entry("eeeeeeeeeee", availability="unlisted"),
        entry("fffffffffff", availability="public"),
        {"title": "no id"},
    ]
    s, _ = src([{"entries": entries}])
    tracks = await s.resolve_url("https://www.youtube.com/playlist?list=PL1")
    assert [t.url[-11:] for t in tracks] == ["aaaaaaaaaaa", "eeeeeeeeeee", "fffffffffff"]


async def test_resolve_url_truncates_to_limit():
    s, _ = src([{"entries": [entry(f"{i:011d}") for i in range(10)]}])
    assert len(await s.resolve_url("https://www.youtube.com/playlist?list=PL1", limit=3)) == 3


async def test_resolve_single_video_has_no_stream_url():
    info = {
        "id": "aaaaaaaaaaa", "title": "Vid", "webpage_url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "duration": 12, "channel": "Chan", "thumbnails": [{"url": "t1"}, {"url": "t2"}],
        "live_status": "is_live", "extractor_key": "Youtube", "url": "https://stream/x",
    }
    s, _ = src([info])
    [t] = await s.resolve_url("https://www.youtube.com/watch?v=aaaaaaaaaaa")
    assert (t.title, t.uploader, t.thumbnail, t.is_live, t.source) == ("Vid", "Chan", "t2", True, "youtube")
    assert "stream" not in repr(t)


async def test_resolve_soundcloud_source():
    info = {"title": "S", "webpage_url": "https://soundcloud.com/a/b", "extractor_key": "Soundcloud"}
    s, _ = src([info])
    [t] = await s.resolve_url("https://soundcloud.com/a/b")
    assert t.source == "soundcloud"


async def test_stream_falls_back_through_clients():
    ok = {"url": "https://stream/ok", "http_headers": {"A": "b"}, "title": "New", "webpage_url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "extractor_key": "Youtube"}
    s, ex = src([ExtractionError("1"), ExtractionError("2"), ok])
    track = Track(title="Old", url="https://www.youtube.com/watch?v=aaaaaaaaaaa", requester_id=7)
    info = await s.stream(track)
    assert info.stream_url == "https://stream/ok"
    assert info.http_headers == {"A": "b"}
    assert info.track.title == "New" and info.track.requester_id == 7
    assert track.title == "Old"
    yt = [o["extractor_args"].get("youtube", {}).get("player_client") for _, o in ex.calls]
    assert yt == [None, ["tv"], ["web_safari"]]
    assert ex.calls[0][1]["format"] == "bestaudio/best"
    assert ex.calls[0][1]["noplaylist"] is True


async def test_stream_soundcloud_fallback():
    ok = {"url": "https://sc/stream", "title": "SC"}
    s, ex = src([ExtractionError("a")] * 3 + [{"entries": [ok]}])
    track = Track(title="Song", url="https://www.youtube.com/watch?v=aaaaaaaaaaa", uploader="Artist")
    info = await s.stream(track)
    assert ex.calls[3][0] == "scsearch1:Artist Song"
    assert info.track.source == "soundcloud"
    assert info.stream_url == "https://sc/stream"


async def test_stream_all_fail_raises():
    s, ex = src([])
    track = Track(title="Song", url="https://www.youtube.com/watch?v=aaaaaaaaaaa")
    with pytest.raises(ExtractionError, match="Song"):
        await s.stream(track)
    assert len(ex.calls) == 4


async def test_stream_lazy_track_searches_youtube_first():
    ok = {"url": "https://stream/ok", "title": "a - b", "webpage_url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "extractor_key": "Youtube"}
    s, ex = src([{"entries": [ok]}])
    info = await s.stream(Track(title="b", url=None, query="a - b", requester_id=3))
    assert ex.calls[0][0] == "ytsearch1:a - b"
    assert info.stream_url == "https://stream/ok"
    assert info.track.requester_id == 3


async def test_stream_non_youtube_single_attempt():
    s, ex = src([])
    track = Track(title="S", url="https://soundcloud.com/a/b", source="soundcloud")
    with pytest.raises(ExtractionError):
        await s.stream(track)
    assert len(ex.calls) == 1
    assert "youtube" not in ex.calls[0][1]["extractor_args"]


async def test_related_skips_excluded():
    s, ex = src([{"entries": [entry("aaaaaaaaaaa"), entry("bbbbbbbbbbb"), entry("ccccccccccc")]}])
    t = await s.related("aaaaaaaaaaa", {"bbbbbbbbbbb"})
    assert t.url.endswith("ccccccccccc") and t.requester_id is None
    url, opts = ex.calls[0]
    assert url == "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDaaaaaaaaaaa"
    assert opts["playlist_items"] == "2:11"


async def test_related_none_on_error():
    s, _ = src([ExtractionError("x")])
    assert await s.related("aaaaaaaaaaa", set()) is None


async def test_stream_reextracts_on_probe_403(caplog):
    prober = FakeProber([403, 206])
    s, ex = src([yt_info(1), yt_info(2)], prober=prober)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/2"
    assert len(ex.calls) == 2
    yt_clients = [o["extractor_args"].get("youtube") for _, o in ex.calls]
    assert yt_clients == [None, None]  # retried with the same (default) client
    assert prober.calls == [
        ("https://stream/1", {"User-Agent": "UA"}),
        ("https://stream/2", {"User-Agent": "UA"}),
    ]
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "403" in message and "attempt 1" in message and "aaaaaaaaaaa" in message
    assert "https://stream/1" not in message


async def test_stream_probe_410_also_reextracts():
    s, ex = src([yt_info(1), yt_info(2)], prober=FakeProber([410, 206]))
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/2"
    assert len(ex.calls) == 2


async def test_stream_probe_403_exhausts_then_falls_back():
    prober = FakeProber([403, 403, 403, 206])
    s, ex = src([yt_info(n) for n in range(1, 5)], prober=prober)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/4"
    yt_clients = [o["extractor_args"].get("youtube", {}).get("player_client") for _, o in ex.calls]
    assert yt_clients == [None, None, None, ["tv"]]
    assert len(prober.calls) == 4


async def test_stream_probe_403_everywhere_falls_back_to_soundcloud():
    prober = FakeProber([403] * 9)
    sc = {"url": "https://sc/stream", "title": "SC"}
    s, ex = src([yt_info(n) for n in range(9)] + [{"entries": [sc]}], prober=prober)
    info = await s.stream(YT_TRACK)
    assert len(ex.calls) == 10
    assert ex.calls[9][0].startswith("scsearch1:")
    assert info.track.source == "soundcloud"
    assert info.stream_url == "https://sc/stream"
    assert len(prober.calls) == 9  # the SoundCloud URL is not probed


async def test_stream_probe_network_error_accepts_url(caplog):
    prober = FakeProber([TimeoutError("timed out")])
    s, ex = src([yt_info(1)], prober=prober)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/1"
    assert len(ex.calls) == 1
    assert any(r.levelname == "WARNING" and "probe" in r.getMessage() for r in caplog.records)


async def test_stream_lazy_track_reextracts_on_probe_403():
    prober = FakeProber([403, 206])
    s, ex = src([{"entries": [yt_info(1)]}, {"entries": [yt_info(2)]}], prober=prober)
    info = await s.stream(Track(title="b", url=None, query="a - b"))
    assert [c[0] for c in ex.calls] == ["ytsearch1:a - b", "ytsearch1:a - b"]
    assert info.stream_url == "https://stream/2"


async def test_stream_soundcloud_not_probed():
    prober = FakeProber([403])
    s, ex = src([{"url": "https://sc/stream", "title": "S"}], prober=prober)
    info = await s.stream(Track(title="S", url="https://soundcloud.com/a/b", source="soundcloud"))
    assert info.stream_url == "https://sc/stream"
    assert prober.calls == []
    assert len(ex.calls) == 1
