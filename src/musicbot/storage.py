import sqlite3
from dataclasses import dataclass
from pathlib import Path

from musicbot.models import Track

MAX_NAME_LEN = 50
MAX_TRACKS = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    autoplay INTEGER NOT NULL DEFAULT 0,
    volume INTEGER NOT NULL DEFAULT 100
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
"""


@dataclass
class GuildSettings:
    autoplay: bool = False
    volume: int = 100


class PlaylistError(Exception):
    pass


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
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # settings

    def get_settings(self, guild_id: int) -> GuildSettings:
        row = self._conn.execute(
            "SELECT autoplay, volume FROM guild_settings WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        if row is None:
            return GuildSettings()
        return GuildSettings(autoplay=bool(row[0]), volume=row[1])

    def set_autoplay(self, guild_id: int, enabled: bool) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO guild_settings (guild_id, autoplay) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET autoplay = excluded.autoplay",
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
