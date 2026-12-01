"""Classify raw /play input into a routable kind."""

import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import parse_qs, urlparse


class InputKind(Enum):
    YT_VIDEO = "yt_video"
    YT_PLAYLIST = "yt_playlist"
    SPOTIFY = "spotify"
    SOUNDCLOUD = "soundcloud"
    DIRECT_URL = "direct_url"
    SEARCH = "search"


@dataclass(frozen=True)
class ClassifiedInput:
    kind: InputKind
    value: str
    spotify_type: str | None = None
    spotify_id: str | None = None


_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
_SC_HOSTS = {"soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"}
_SPOTIFY_HOST = "open.spotify.com"
_KNOWN_HOSTS = _YT_HOSTS | _SC_HOSTS | {_SPOTIFY_HOST}

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_SPOTIFY_PATH = re.compile(r"^/(?:intl-[A-Za-z]+/)?([A-Za-z]+)/([A-Za-z0-9]+)/?$")
_SPOTIFY_TYPES = {"track", "album", "playlist"}


def _watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _classify_youtube(host: str, path: str, query: dict[str, list[str]], original: str) -> ClassifiedInput:
    video_id: str | None = None
    if host == "youtu.be":
        video_id = path.strip("/").split("/")[0]
    elif path == "/watch":
        video_id = (query.get("v") or [""])[0]
    else:
        m = re.match(r"^/(?:shorts|live)/([^/]+)", path)
        if m:
            video_id = m.group(1)
    if video_id and _VIDEO_ID.fullmatch(video_id):
        return ClassifiedInput(InputKind.YT_VIDEO, _watch_url(video_id))

    if host != "youtu.be" and path == "/playlist":
        list_id = (query.get("list") or [""])[0]
        if list_id:
            return ClassifiedInput(
                InputKind.YT_PLAYLIST, f"https://www.youtube.com/playlist?list={list_id}"
            )
    return ClassifiedInput(InputKind.DIRECT_URL, original)


def classify(text: str) -> ClassifiedInput:
    text = text.strip()
    if not text:
        raise ValueError("Empty input")

    candidate = text
    if not re.match(r"^https?://", text, re.IGNORECASE):
        if re.search(r"\s", text) or text.split("/")[0].lower() not in _KNOWN_HOSTS:
            return ClassifiedInput(InputKind.SEARCH, text)
        candidate = "https://" + text

    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if not host or re.search(r"\s", text):
        return ClassifiedInput(InputKind.SEARCH, text)
    url = candidate
    if host in _YT_HOSTS:
        return _classify_youtube(host, parsed.path, parse_qs(parsed.query), url)
    if host == _SPOTIFY_HOST:
        m = _SPOTIFY_PATH.match(parsed.path)
        if not m or m.group(1) not in _SPOTIFY_TYPES:
            raise ValueError("Unsupported Spotify link")
        return ClassifiedInput(
            InputKind.SPOTIFY, url, spotify_type=m.group(1), spotify_id=m.group(2)
        )
    if host in _SC_HOSTS:
        return ClassifiedInput(InputKind.SOUNDCLOUD, url)
    return ClassifiedInput(InputKind.DIRECT_URL, url)
