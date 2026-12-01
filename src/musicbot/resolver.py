"""Turn raw /play text into a list of Tracks."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from musicbot.classify import InputKind, classify
from musicbot.models import Track
from musicbot.spotify import SpotifyError, SpotifyItem
from musicbot.ytdl import ExtractionError, YtdlSource

SEARCH_TIMEOUT = 15.0


class ResolveError(Exception):
    """str() is a user-facing message."""


@dataclass
class ResolveResult:
    tracks: list[Track]
    label: str
    total_found: int


def _lazy_track(item: SpotifyItem) -> Track:
    name = f"{item.artist} - {item.title}"
    return Track(
        title=name,
        url=None,
        query=name,
        duration=item.duration_ms // 1000 if item.duration_ms else None,
        uploader=item.artist,
        source="search",
    )


class Resolver:
    def __init__(
        self,
        ytdl: YtdlSource,
        spotify_fetch: Callable[[str, str], Awaitable[list[SpotifyItem]]],
        import_cap: int = 200,
    ) -> None:
        self._ytdl = ytdl
        self._spotify_fetch = spotify_fetch
        self._import_cap = import_cap

    async def resolve(self, text: str, requester_id: int) -> ResolveResult:
        try:
            classified = classify(text)
        except ValueError as e:
            raise ResolveError(str(e)) from e

        spotify_type: str | None = None
        if classified.kind is InputKind.SPOTIFY:
            spotify_type = classified.spotify_type
            try:
                items = await self._spotify_fetch(spotify_type, classified.spotify_id)
            except SpotifyError as e:
                raise ResolveError("Couldn't read that Spotify link") from e
            total = len(items)
            tracks = [_lazy_track(i) for i in items[: self._import_cap]]
        elif classified.kind is InputKind.SEARCH:
            try:
                tracks = (
                    await self._ytdl.search(classified.value, limit=1, timeout=SEARCH_TIMEOUT)
                )[:1]
            except ExtractionError as e:
                raise ResolveError("Couldn't load that link") from e
            if not tracks:
                raise ResolveError(f'No results for "{classified.value}"')
            total = len(tracks)
        else:
            try:
                tracks = await self._ytdl.resolve_url(classified.value, limit=self._import_cap)
            except ExtractionError as e:
                raise ResolveError("Couldn't load that link") from e
            total = len(tracks)

        if not tracks:
            raise ResolveError("That playlist is empty or unavailable")

        for t in tracks:
            t.requester_id = requester_id

        if len(tracks) == 1:
            label = tracks[0].title
        elif spotify_type:
            label = f"{len(tracks)} tracks from Spotify {spotify_type}"
        else:
            label = f"{len(tracks)} tracks from playlist"
        return ResolveResult(tracks=tracks, label=label, total_found=total)
