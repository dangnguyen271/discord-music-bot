import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import parse_qs, urlparse

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}


class LoopMode(Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


@dataclass
class Track:
    title: str
    url: str | None
    query: str | None = None
    duration: int | None = None
    uploader: str | None = None
    thumbnail: str | None = None
    is_live: bool = False
    requester_id: int | None = None
    source: str = "youtube"

    @property
    def video_id(self) -> str | None:
        if self.source != "youtube" or not self.url:
            return None
        try:
            parsed = urlparse(self.url)
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        if host == "youtu.be":
            candidate = parsed.path.lstrip("/").split("/")[0]
        elif host in _YOUTUBE_HOSTS and parsed.path == "/watch":
            candidate = (parse_qs(parsed.query).get("v") or [""])[0]
        else:
            return None
        return candidate if _VIDEO_ID_RE.match(candidate) else None


@dataclass
class StreamInfo:
    stream_url: str
    http_headers: dict[str, str]
    track: Track
    codec: str | None = None  # the stream's audio codec as yt-dlp reports it ("opus", ...)
