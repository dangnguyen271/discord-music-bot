import logging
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


class FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeSleeper:
    """Records requested sleeps and advances the fake clock instead of sleeping."""

    def __init__(self, clock):
        self.clock = clock
        self.calls: list[float] = []

    async def __call__(self, seconds):
        self.calls.append(seconds)
        self.clock.now += seconds


class FakeProber:
    """Returns scripted HTTP statuses (or raises scripted errors); 206 once exhausted."""

    def __init__(self, script=(), clock=None):
        self.script = list(script)
        self.clock = clock
        self.calls: list[tuple[str, dict]] = []
        self.times: list[float] = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if self.clock is not None:
            self.times.append(self.clock.now)
        item = self.script.pop(0) if self.script else 206
        if isinstance(item, Exception):
            raise item
        return item


def src(script, clients=None, prober=None, clock=None, deadline=None):
    ex = FakeExtractor(script)
    clock = clock or FakeClock()
    sleeper = FakeSleeper(clock)
    kwargs = {} if clients is None else {"fallback_clients": clients}
    if deadline is not None:
        kwargs["deadline"] = deadline
    source = YtdlSource(
        ex, POT, prober=prober or FakeProber(), clock=clock, sleeper=sleeper, **kwargs
    )
    source.sleeper = sleeper  # test handle
    return source, ex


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


async def test_stream_carries_audio_codec():
    s, _ = src([yt_info(1, acodec="opus", format_id="251")])
    info = await s.stream(YT_TRACK)
    assert info.codec == "opus"


async def test_stream_codec_none_when_unknown():
    s, _ = src([yt_info(1)])
    info = await s.stream(YT_TRACK)
    assert info.codec is None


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


async def test_stream_waits_until_available_at():
    clock = FakeClock(100)
    prober = FakeProber(clock=clock)
    s, ex = src([yt_info(1, available_at=106)], prober=prober, clock=clock)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/1"
    assert s.sleeper.calls == [6]
    assert prober.times == [106]  # probed only after the wait
    assert len(ex.calls) == 1


async def test_stream_available_at_capped_at_20s():
    s, _ = src([yt_info(1, available_at=500)], clock=FakeClock(100))
    await s.stream(YT_TRACK)
    assert s.sleeper.calls == [20]


async def test_stream_available_at_past_no_wait():
    s, _ = src([yt_info(1, available_at=90)], clock=FakeClock(100))
    await s.stream(YT_TRACK)
    assert s.sleeper.calls == []


async def test_stream_available_at_read_from_selected_format():
    formats = [
        {"format_id": "140", "url": "https://stream/140", "available_at": 150},
        {"format_id": "251", "url": "https://stream/1", "available_at": 104},
    ]
    s, _ = src([yt_info(1, format_id="251", formats=formats)], clock=FakeClock(100))
    await s.stream(YT_TRACK)
    assert s.sleeper.calls == [4]


async def test_stream_probe_403_reprobes_after_2s():
    clock = FakeClock(100)
    prober = FakeProber([403, 206], clock=clock)
    s, ex = src([yt_info(1)], prober=prober, clock=clock)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/1"
    assert len(ex.calls) == 1
    assert s.sleeper.calls == [2]
    assert prober.times == [100, 102]


async def test_stream_probe_403_after_wait_reprobes_then_reextracts(caplog):
    caplog.set_level(logging.INFO, logger="musicbot.ytdl")
    clock = FakeClock(100)
    prober = FakeProber([403, 403, 206], clock=clock)
    infos = [yt_info(1, available_at=106), yt_info(2, available_at=111)]
    s, ex = src(infos, prober=prober, clock=clock)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/2"
    assert len(ex.calls) == 2
    assert [o["extractor_args"].get("youtube") for _, o in ex.calls] == [None, None]
    assert s.sleeper.calls == [6, 2, 3]  # wait, re-probe delay, wait for the new URL
    assert prober.calls == [
        ("https://stream/1", {"User-Agent": "UA"}),
        ("https://stream/1", {"User-Agent": "UA"}),
        ("https://stream/2", {"User-Agent": "UA"}),
    ]
    refused = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(refused) == 1
    assert "403" in refused[0] and "attempt 1" in refused[0] and "aaaaaaaaaaa" in refused[0]
    assert "https://stream/1" not in refused[0]
    waits = [r.getMessage() for r in caplog.records if r.levelname == "INFO"]
    assert any("waiting 6.0 s" in m.lower() and "aaaaaaaaaaa" in m for m in waits)


async def test_stream_probe_410_also_reextracts():
    s, ex = src([yt_info(1), yt_info(2)], prober=FakeProber([410, 410, 206]))
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/2"
    assert len(ex.calls) == 2


async def test_stream_probe_403_exhausts_then_falls_back():
    prober = FakeProber([403] * 4 + [206])
    s, ex = src([yt_info(n) for n in range(1, 4)], prober=prober)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/3"
    yt_clients = [o["extractor_args"].get("youtube", {}).get("player_client") for _, o in ex.calls]
    assert yt_clients == [None, None, ["tv"]]
    assert len(prober.calls) == 5


async def test_stream_probe_403_everywhere_falls_back_to_soundcloud():
    prober = FakeProber([403] * 12)
    sc = {"url": "https://sc/stream", "title": "SC"}
    s, ex = src([yt_info(n) for n in range(6)] + [{"entries": [sc]}], prober=prober)
    info = await s.stream(YT_TRACK)
    assert len(ex.calls) == 7
    assert ex.calls[6][0].startswith("scsearch1:")
    assert info.track.source == "soundcloud"
    assert info.stream_url == "https://sc/stream"
    assert len(prober.calls) == 12  # the SoundCloud URL is not probed


async def test_stream_probe_network_error_accepts_url(caplog):
    prober = FakeProber([TimeoutError("timed out")])
    s, ex = src([yt_info(1)], prober=prober)
    info = await s.stream(YT_TRACK)
    assert info.stream_url == "https://stream/1"
    assert len(ex.calls) == 1
    assert s.sleeper.calls == []
    assert any(r.levelname == "WARNING" and "probe" in r.getMessage() for r in caplog.records)


async def test_stream_lazy_track_reextracts_on_probe_403():
    prober = FakeProber([403, 403, 206])
    s, ex = src([{"entries": [yt_info(1)]}, {"entries": [yt_info(2)]}], prober=prober)
    info = await s.stream(Track(title="b", url=None, query="a - b"))
    assert [c[0] for c in ex.calls] == ["ytsearch1:a - b", "ytsearch1:a - b"]
    assert info.stream_url == "https://stream/2"


async def test_stream_soundcloud_not_probed_or_delayed():
    prober = FakeProber([403])
    sc = {"url": "https://sc/stream", "title": "S", "available_at": 150}
    s, ex = src([sc], prober=prober, clock=FakeClock(100))
    info = await s.stream(Track(title="S", url="https://soundcloud.com/a/b", source="soundcloud"))
    assert info.stream_url == "https://sc/stream"
    assert prober.calls == []
    assert s.sleeper.calls == []
    assert len(ex.calls) == 1


async def test_stream_times_out_overall():
    slow = lambda: time.sleep(0.3) or yt_info(1)  # noqa: E731
    s, ex = src([slow, yt_info(2)], deadline=0.05)
    with pytest.raises(ExtractionError, match="Timed out loading 'Vid'"):
        await s.stream(YT_TRACK)
    assert len(ex.calls) == 1  # the chain stopped; no further attempts


async def test_stream_probe_error_log_omits_details(caplog):
    error = OSError("<urlopen error https://stream/1?sig=SECRET>")
    s, _ = src([yt_info(1)], prober=FakeProber([error]))
    await s.stream(YT_TRACK)
    messages = [r.getMessage() for r in caplog.records]
    assert any("OSError" in m for m in messages)
    assert not any("SECRET" in m or "https://stream/1" in m for m in messages)


async def test_related_many_excludes_dedupes_and_limits():
    entries = [
        entry("aaaaaaaaaaa"),  # the seed itself
        entry("bbbbbbbbbbb"),
        entry("ccccccccccc"),  # excluded
        entry("bbbbbbbbbbb"),  # duplicate
        entry("ddddddddddd", title="[Deleted video]"),
        entry("eeeeeeeeeee"),
        entry("fffffffffff"),
        entry("ggggggggggg"),
    ]
    s, ex = src([{"entries": entries}])

    tracks = await s.related_many("aaaaaaaaaaa", {"ccccccccccc"}, limit=3)

    assert [t.video_id for t in tracks] == ["bbbbbbbbbbb", "eeeeeeeeeee", "fffffffffff"]
    assert all(t.requester_id is None for t in tracks)
    url, opts = ex.calls[0]
    assert url == "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDaaaaaaaaaaa"
    assert opts["extract_flat"] == "in_playlist"
    assert opts["playlist_items"] == "2:30"


async def test_related_many_defaults_to_ten():
    ids = [chr(ord("b") + i) * 11 for i in range(12)]
    s, _ = src([{"entries": [entry(i) for i in ids]}])

    tracks = await s.related_many("aaaaaaaaaaa", set())

    assert [t.video_id for t in tracks] == ids[:10]


async def test_related_many_empty_on_error():
    s, _ = src([ExtractionError("x")])
    assert await s.related_many("aaaaaaaaaaa", set()) == []
