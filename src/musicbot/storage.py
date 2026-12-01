import re
import sqlite3
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from musicbot.models import Track

MAX_NAME_LEN = 50
MAX_VOLUME = 100  # percent; volumes stored before the cap was lowered are clamped
MAX_TRACKS = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    autoplay INTEGER NOT NULL DEFAULT 0,
    volume INTEGER NOT NULL DEFAULT 100,
    donate_auto INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    UNIQUE (guild_id, name_key)
);
CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    query TEXT,
    duration INTEGER,
    source TEXT NOT NULL,
    PRIMARY KEY (playlist_id, pos)
);
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    played_at REAL NOT NULL,
    video_key TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    requester_id INTEGER,
    duration INTEGER,
    listened INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plays_guild_time ON plays (guild_id, played_at);
"""

TOP_SONGS = 5
TOP_ARTISTS = 5
TOP_LISTENERS = 3

# Channel-name decorations that aren't part of the artist's name.
_ARTIST_SUFFIXES = [
    re.compile(r"(?<=\S)\s+-\s+Topic$"),
    re.compile(r"(?<=\S)\s*VEVO$"),
    re.compile(r"(?<=\S)[\s\-–—]+Official(?:\s+(?:Artist\s+)?Channel)?$", re.IGNORECASE),
]


@dataclass
class GuildSettings:
    autoplay: bool = False
    volume: int = 100
    donate_auto: bool = True


class PlaylistError(Exception):
    pass


@dataclass
class WeeklyStats:
    total_plays: int
    total_seconds: int
    top_songs: list[tuple[str, int]]
    top_artists: list[tuple[str, int]]
    top_listeners: list[tuple[int, int]]  # empty when filtered to one user
    busiest_day: tuple[str, int] | None


def normalize_artist(uploader: str | None, title: str) -> str:
    """The artist to credit for a play.

    Lazy Spotify tracks carry the Spotify artist as their uploader; YouTube
    uploads carry the channel name, cleaned of "- Topic"/"VEVO"/"Official".
    The result is NFC-normalised, so composed and decomposed spellings match.
    """
    name = unicodedata.normalize("NFC", uploader or "").strip()
    if not name:
        artist, sep, _ = unicodedata.normalize("NFC", title).partition(" - ")
        return artist.strip() if sep and artist.strip() else "Unknown"
    for suffix in _ARTIST_SUFFIXES:
        name = suffix.sub("", name).strip()
    return name


def _artist_key(artist: str) -> str:
    """Grouping key for artists: case-insensitive, whatever the Unicode form."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", artist).casefold())


def _song_key(track: Track) -> str:
    return track.video_id or track.url or track.title.casefold()


def _clean_name(name: str) -> tuple[str, str]:
    stripped = name.strip()
    if not 1 <= len(stripped) <= MAX_NAME_LEN:
        raise PlaylistError("Playlist name must be 1–50 characters")
    return stripped, stripped.casefold()


class Storage:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.create_function("artist_key", 1, _artist_key, deterministic=True)
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        # Databases created before the donate toggle lack the column; existing rows get ON.
        columns = {r[1] for r in self._conn.execute("PRAGMA table_info(guild_settings)")}
        if "donate_auto" not in columns:
            self._conn.execute(
                "ALTER TABLE guild_settings ADD COLUMN donate_auto INTEGER NOT NULL DEFAULT 1"
            )

    def close(self) -> None:
        self._conn.close()

    # settings

    def get_settings(self, guild_id: int) -> GuildSettings:
        row = self._conn.execute(
            "SELECT autoplay, volume, donate_auto FROM guild_settings WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        if row is None:
            return GuildSettings()
        return GuildSettings(
            autoplay=bool(row[0]), volume=min(row[1], MAX_VOLUME), donate_auto=bool(row[2])
        )

    def set_autoplay(self, guild_id: int, enabled: bool) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO guild_settings (guild_id, autoplay) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET autoplay = excluded.autoplay",
                (guild_id, int(enabled)),
            )

    def set_donate_auto(self, guild_id: int, enabled: bool) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO guild_settings (guild_id, donate_auto) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET donate_auto = excluded.donate_auto",
                (guild_id, int(enabled)),
            )

    def set_volume(self, guild_id: int, volume: int) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO guild_settings (guild_id, volume) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET volume = excluded.volume",
                (guild_id, volume),
            )

    # playlists

    def save_playlist(
        self, guild_id: int, name: str, tracks: list[Track], created_by: int
    ) -> None:
        display, key = _clean_name(name)
        if not tracks:
            raise PlaylistError("Nothing to save")
        if len(tracks) > MAX_TRACKS:
            raise PlaylistError("Playlists can hold at most 500 tracks")
        with self._conn:
            row = self._conn.execute(
                "SELECT id FROM playlists WHERE guild_id = ? AND name_key = ?",
                (guild_id, key),
            ).fetchone()
            if row is None:
                playlist_id = self._conn.execute(
                    "INSERT INTO playlists (guild_id, name, name_key, created_by) "
                    "VALUES (?, ?, ?, ?)",
                    (guild_id, display, key, created_by),
                ).lastrowid
            else:
                playlist_id = row[0]
                self._conn.execute(
                    "UPDATE playlists SET name = ?, created_by = ? WHERE id = ?",
                    (display, created_by, playlist_id),
                )
                self._conn.execute(
                    "DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,)
                )
            self._conn.executemany(
                "INSERT INTO playlist_tracks "
                "(playlist_id, pos, title, url, query, duration, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (playlist_id, i, t.title, t.url, t.query, t.duration, t.source)
                    for i, t in enumerate(tracks)
                ],
            )

    def load_playlist(self, guild_id: int, name: str) -> list[Track] | None:
        key = name.strip().casefold()
        row = self._conn.execute(
            "SELECT id FROM playlists WHERE guild_id = ? AND name_key = ?", (guild_id, key)
        ).fetchone()
        if row is None:
            return None
        rows = self._conn.execute(
            "SELECT title, url, query, duration, source FROM playlist_tracks "
            "WHERE playlist_id = ? ORDER BY pos",
            (row[0],),
        ).fetchall()
        return [
            Track(title=r[0], url=r[1], query=r[2], duration=r[3], source=r[4]) for r in rows
        ]

    def list_playlists(self, guild_id: int) -> list[tuple[str, int]]:
        rows = self._conn.execute(
            "SELECT p.name, COUNT(t.pos) FROM playlists p "
            "LEFT JOIN playlist_tracks t ON t.playlist_id = p.id "
            "WHERE p.guild_id = ? GROUP BY p.id ORDER BY p.name_key, p.name",
            (guild_id,),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def delete_playlist(self, guild_id: int, name: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM playlists WHERE guild_id = ? AND name_key = ?",
                (guild_id, name.strip().casefold()),
            )
        return cur.rowcount > 0

    def playlist_names(self, guild_id: int, prefix: str, limit: int = 25) -> list[str]:
        key = prefix.strip().casefold()
        rows = self._conn.execute(
            "SELECT name FROM playlists WHERE guild_id = ? "
            "AND substr(name_key, 1, ?) = ? ORDER BY name_key, name LIMIT ?",
            (guild_id, len(key), key, limit),
        ).fetchall()
        return [r[0] for r in rows]

    # play history (/wrap)

    def record_play(self, guild_id: int, track: Track, listened: int, played_at: float) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO plays (guild_id, played_at, video_key, title, artist, "
                "requester_id, duration, listened) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    guild_id, played_at, _song_key(track), track.title,
                    normalize_artist(track.uploader, track.title),
                    track.requester_id, track.duration, listened,
                ),
            )

    def prune_plays(self, older_than: float) -> int:
        with self._conn:
            cur = self._conn.execute("DELETE FROM plays WHERE played_at < ?", (older_than,))
        return cur.rowcount

    def weekly_stats(self, guild_id: int, since: float, user_id: int | None = None) -> WeeklyStats:
        where = "guild_id = ? AND played_at >= ?"
        params: tuple = (guild_id, since)
        if user_id is not None:
            where += " AND requester_id = ?"
            params += (user_id,)

        def top(select: str, group: str, limit: int, extra: str = "") -> list[tuple]:
            # Most plays first; ties go to the most recently played. SQLite takes
            # the bare `select` column from the row holding MAX(played_at).
            rows = self._conn.execute(
                f"SELECT {select}, COUNT(*) AS n, MAX(played_at) FROM plays "
                f"WHERE {where}{extra} GROUP BY {group} ORDER BY n DESC, MAX(played_at) DESC LIMIT ?",
                params + (limit,),
            ).fetchall()
            return [(r[0], r[1]) for r in rows]

        total_plays, total_seconds = self._conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(listened), 0) FROM plays WHERE {where}", params
        ).fetchone()
        listeners = []
        if user_id is None:
            listeners = top("requester_id", "requester_id", TOP_LISTENERS, " AND requester_id IS NOT NULL")
        return WeeklyStats(
            total_plays=total_plays,
            total_seconds=total_seconds,
            top_songs=top("title", "video_key", TOP_SONGS),
            top_artists=top("artist", "artist_key(artist)", TOP_ARTISTS),
            top_listeners=listeners,
            busiest_day=self._busiest_day(where, params),
        )

    def _busiest_day(self, where: str, params: tuple) -> tuple[str, int] | None:
        """The local weekday with the most plays; ties go to the most recent."""
        counts: Counter[str] = Counter()
        last: dict[str, float] = {}
        rows = self._conn.execute(
            f"SELECT played_at FROM plays WHERE {where} ORDER BY played_at", params
        ).fetchall()
        for (played_at,) in rows:
            day = time.strftime("%A", time.localtime(played_at))
            counts[day] += 1
            last[day] = played_at
        if not counts:
            return None
        day = max(counts, key=lambda d: (counts[d], last[d]))
        return day, counts[day]
