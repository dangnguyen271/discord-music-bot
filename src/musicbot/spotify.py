"""Parse Spotify embed pages (no Spotify API/account needed)."""

import json
import re
from dataclasses import dataclass

import aiohttp

_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


@dataclass(frozen=True)
class SpotifyItem:
    title: str
    artist: str
    duration_ms: int | None


class SpotifyError(Exception):
    pass


def _duration(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _clean_artists(subtitle: str) -> str:
    # Spotify separates artists with ",\xa0"
    parts = [p.strip() for p in subtitle.replace("\xa0", " ").split(",")]
    return ", ".join(p for p in parts if p)


def parse_embed_html(html: str) -> list[SpotifyItem]:
    match = _NEXT_DATA_RE.search(html)
    if not match:
        raise SpotifyError("no __NEXT_DATA__ in embed page")
    try:
        data = json.loads(match.group(1))
        entity = data["props"]["pageProps"]["state"]["data"]["entity"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SpotifyError(f"unexpected embed data: {exc!r}") from exc
    if not isinstance(entity, dict):
        raise SpotifyError("embed entity is not an object")

    items: list[SpotifyItem] = []
    if "trackList" in entity:
        for t in entity["trackList"] or []:
            title = (t.get("title") or "").strip()
            artist = _clean_artists(t.get("subtitle") or "")
            if title and artist:
                items.append(SpotifyItem(title, artist, _duration(t.get("duration"))))
    else:
        title = (entity.get("title") or entity.get("name") or "").strip()
        artists = entity.get("artists") or []
        artist = ", ".join(
            a["name"].strip() for a in artists if isinstance(a, dict) and a.get("name")
        )
        if title and artist:
            items.append(SpotifyItem(title, artist, _duration(entity.get("duration"))))
    if not items:
        raise SpotifyError("no tracks found in embed data")
    return items


async def fetch_spotify(
    kind: str, spotify_id: str, session: aiohttp.ClientSession
) -> list[SpotifyItem]:
    url = f"https://open.spotify.com/embed/{kind}/{spotify_id}"
    try:
        async with session.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                raise SpotifyError(f"spotify embed returned HTTP {resp.status}")
            html = await resp.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise SpotifyError(f"spotify fetch failed: {exc!r}") from exc
    return parse_embed_html(html)
