"""yt-dlp adapter: the only module that talks to yt-dlp."""

import asyncio
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Protocol

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

from musicbot.models import StreamInfo, Track

log = logging.getLogger(__name__)

# player_client lists tried in order; [] means yt-dlp's default.
FALLBACK_CLIENTS: list[list[str]] = [[], ["tv"], ["web_safari"]]

# YouTube stream URLs answer 403 until the info dict's `available_at` (unix
# time); yt-dlp's own downloader sleeps until then, so we do the same.
MAX_AVAILABILITY_WAIT = 20.0
# A probe refused with 403/410 is retried once after this delay, then the
# stream is re-extracted, up to EXTRACT_ATTEMPTS times per YouTube client.
REPROBE_DELAY = 2.0
EXTRACT_ATTEMPTS = 2
# Upper bound for one stream() call across the whole fallback chain.
STREAM_DEADLINE = 60.0
PROBE_TIMEOUT = 5.0
_REJECTED_STATUSES = {403, 410}

_BAD_TITLES = {"[Private video]", "[Deleted video]"}
_OK_AVAILABILITY = {"public", "unlisted"}


class ExtractionError(Exception):
    pass


class Extractor(Protocol):
    def extract(self, url: str, opts: dict) -> dict: ...


class YtDlpExtractor:
    def extract(self, url: str, opts: dict) -> dict:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except (DownloadError, ExtractorError) as e:
            raise ExtractionError(str(e)) from e
        if not isinstance(info, dict):
            raise ExtractionError(f"No information returned for {url}")
        return info


Prober = Callable[[str, dict[str, str]], int]
"""Blocking check of a stream URL: returns the HTTP status of a small ranged GET."""


def http_probe(url: str, headers: dict[str, str]) -> int:
    request = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-1023"})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
            return response.status
    except urllib.error.HTTPError as e:
        e.close()
        return e.code


def _available_at(info: dict) -> float | None:
    """When the selected stream URL starts working: top level, else its format's."""
    if info.get("available_at") is not None:
        return float(info["available_at"])
    selected = list(info.get("requested_formats") or [])
    selected += [f for f in info.get("formats") or [] if f.get("format_id") == info.get("format_id")]
    for fmt in selected:
        if fmt.get("available_at") is not None:
            return float(fmt["available_at"])
    return None


def _source(info: dict, default: str = "direct") -> str:
    key = str(info.get("ie_key") or info.get("extractor_key") or "")
    if key.startswith("Youtube"):
        return "youtube"
    if key.lower().startswith("soundcloud"):
        return "soundcloud"
    return "direct" if key else default


def _track_from_info(info: dict, default_source: str = "direct") -> Track | None:
    source = _source(info, default_source)
    url = info.get("webpage_url")
    if not url and source == "youtube" and info.get("id"):
        url = f"https://www.youtube.com/watch?v={info['id']}"
    if not url and info.get("url"):
        url = info["url"]
    if not url:
        return None
    duration = info.get("duration")
    thumbnail = info.get("thumbnail")
    if not thumbnail and info.get("thumbnails"):
        thumbnail = info["thumbnails"][-1].get("url")
    return Track(
        title=info.get("title") or url,
        url=url,
        duration=int(duration) if duration is not None else None,
        uploader=info.get("uploader") or info.get("channel"),
        thumbnail=thumbnail,
        is_live=info.get("live_status") == "is_live" or bool(info.get("is_live")),
        source=source,
    )


def _is_available(entry: dict) -> bool:
    if entry.get("title") in _BAD_TITLES:
        return False
    availability = entry.get("availability")
    if availability is not None and availability not in _OK_AVAILABILITY:
        return False
    return bool(entry.get("id") or entry.get("url") or entry.get("webpage_url"))


def _tracks_from_entries(entries: list) -> list[Track]:
    tracks = []
    for entry in entries:
        if not entry or not _is_available(entry):
            continue
        track = _track_from_info(entry, "youtube")
        if track is not None:
            tracks.append(track)
    return tracks


class YtdlSource:
    def __init__(
        self,
        extractor: Extractor,
        pot_url: str,
        fallback_clients: list[list[str]] = FALLBACK_CLIENTS,
        prober: Prober = http_probe,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        deadline: float = STREAM_DEADLINE,
    ) -> None:
        self._extractor = extractor
        self._pot_url = pot_url
        self._fallback_clients = fallback_clients
        self._prober = prober
        self._clock = clock
        self._sleep = sleeper
        self._deadline = deadline

    def _opts(self, **extra) -> dict:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extractor_args": {"youtubepot-bgutilhttp": {"base_url": [self._pot_url]}},
        }
        opts.update(extra)
        return opts

    async def _extract(self, url: str, opts: dict) -> dict:
        return await asyncio.to_thread(self._extractor.extract, url, opts)

    async def search(self, query: str, limit: int = 5, timeout: float = 2.5) -> list[Track]:
        opts = self._opts(extract_flat="in_playlist")
        try:
            info = await asyncio.wait_for(self._extract(f"ytsearch{limit}:{query}", opts), timeout)
        except TimeoutError:
            log.warning("Search timed out for %r", query)
            return []
        return _tracks_from_entries(info.get("entries") or [])

    async def resolve_url(self, url: str, limit: int = 200) -> list[Track]:
        info = await self._extract(url, self._opts(extract_flat="in_playlist"))
        if "entries" in info:
            return _tracks_from_entries(list(info["entries"] or []))[:limit]
        track = _track_from_info(info)
        if track is None:
            raise ExtractionError(f"Could not read track info from {url}")
        return [track]

    async def stream(self, track: Track) -> StreamInfo:
        try:
            async with asyncio.timeout(self._deadline):
                return await self._stream(track)
        except TimeoutError:
            raise ExtractionError(f"Timed out loading '{track.title}'") from None

    async def _stream(self, track: Track) -> StreamInfo:
        lazy = track.url is None
        is_youtube = lazy or track.source == "youtube"
        attempts: list[tuple[str, list[str] | None, str]] = []
        if is_youtube:
            target = f"ytsearch1:{track.query}" if lazy else track.url
            for clients in self._fallback_clients:
                attempts.append((target, clients, "youtube"))
            sc_query = track.query if lazy else f"{track.uploader or ''} {track.title}".strip()
            attempts.append((f"scsearch1:{sc_query}", None, "soundcloud"))
        else:
            attempts.append((track.url, None, track.source))

        for target, clients, source in attempts:
            args = {"youtubepot-bgutilhttp": {"base_url": [self._pot_url]}}
            if clients:
                args["youtube"] = {"player_client": clients}
            opts = self._opts(format="bestaudio/best", noplaylist=True, extractor_args=args)
            tries = EXTRACT_ATTEMPTS if source == "youtube" else 1
            for attempt in range(1, tries + 1):
                try:
                    info = await self._extract(target, opts)
                    if info.get("entries"):
                        info = next(iter(info["entries"]))
                    if not info or not info.get("url"):
                        raise ExtractionError("no stream url in result")
                except ExtractionError as e:
                    log.warning("Stream attempt failed for %r (clients=%s): %s", track.title, clients, e)
                    break
                headers = info.get("http_headers", {})
                if source == "youtube":
                    await self._wait_until_available(info, track)
                    status = await self._probe(info["url"], headers, track)
                    if status in _REJECTED_STATUSES:
                        await self._sleep(REPROBE_DELAY)
                        status = await self._probe(info["url"], headers, track)
                    if status in _REJECTED_STATUSES:
                        log.warning(
                            "Stream URL for %r (video %s) refused with HTTP %d "
                            "(attempt %d/%d, clients=%s)",
                            info.get("title") or track.title, info.get("id") or track.video_id,
                            status, attempt, tries, clients,
                        )
                        continue
                return StreamInfo(
                    stream_url=info["url"],
                    http_headers=headers,
                    track=self._refresh(track, info, source),
                    codec=info.get("acodec"),
                )
        raise ExtractionError(f"Could not get a stream for '{track.title}'")

    async def _wait_until_available(self, info: dict, track: Track) -> None:
        available_at = _available_at(info)
        if available_at is None:
            return
        wait = min(available_at - self._clock(), MAX_AVAILABILITY_WAIT)
        if wait <= 0:
            return
        log.info(
            "Waiting %.1f s for stream availability of %r (video %s)",
            wait, info.get("title") or track.title, info.get("id") or track.video_id,
        )
        await self._sleep(wait)

    async def _probe(self, url: str, headers: dict[str, str], track: Track) -> int | None:
        """HTTP status of a ranged GET on `url`, or None if the probe itself failed."""
        try:
            return await asyncio.to_thread(self._prober, url, headers)
        except Exception as e:
            # Don't block playback on probe flakiness; ffmpeg gets to try the URL.
            # Only the type is logged: urllib errors can embed the signed URL.
            log.warning(
                "Stream probe failed for %r, using the URL anyway: %s", track.title, type(e).__name__
            )
            return None

    @staticmethod
    def _refresh(track: Track, info: dict, source: str) -> Track:
        fresh = _track_from_info(info, source)
        new = replace(track)
        if fresh is not None:
            new.title = info.get("title") or track.title
            new.url = fresh.url
            new.duration = fresh.duration if fresh.duration is not None else track.duration
            new.uploader = fresh.uploader or track.uploader
            new.thumbnail = fresh.thumbnail or track.thumbnail
            new.is_live = fresh.is_live
        if source == "soundcloud":
            new.source = "soundcloud"
        elif fresh is not None:
            new.source = fresh.source if info.get("ie_key") or info.get("extractor_key") else source
        else:
            new.source = source
        return new

    async def related(self, video_id: str, exclude: set[str]) -> Track | None:
        tracks = await self._mix(video_id, exclude, limit=1, playlist_items="2:11")
        return tracks[0] if tracks else None

    async def related_many(self, video_id: str, exclude: set[str], limit: int = 10) -> list[Track]:
        """Up to `limit` tracks from the video's YouTube Mix, skipping `exclude` and the seed."""
        return await self._mix(video_id, exclude, limit=limit, playlist_items="2:30")

    async def _mix(self, video_id: str, exclude: set[str], *, limit: int, playlist_items: str) -> list[Track]:
        url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
        opts = self._opts(extract_flat="in_playlist", playlist_items=playlist_items)
        try:
            info = await self._extract(url, opts)
        except ExtractionError as e:
            log.warning("Related lookup failed for %s: %s", video_id, e)
            return []
        seen = set(exclude) | {video_id}
        tracks: list[Track] = []
        for entry in info.get("entries") or []:
            if len(tracks) >= limit:
                break
            if not entry or entry.get("id") in seen or not _is_available(entry):
                continue
            track = _track_from_info(entry, "youtube")
            if track is not None:
                seen.add(entry.get("id"))
                tracks.append(track)
        return tracks
