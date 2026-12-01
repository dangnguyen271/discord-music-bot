import unicodedata

import pytest

from musicbot.models import Track
from musicbot.storage import GuildSettings, PlaylistError, Storage, WeeklyStats, normalize_artist


@pytest.fixture
def db(tmp_path):
    s = Storage(str(tmp_path / "sub" / "bot.db"))
    yield s
    s.close()


def tracks(n=3):
    return [Track(title=f"t{i}", url=f"https://youtu.be/{i:011d}", duration=i) for i in range(n)]


def test_default_settings_and_persistence(tmp_path):
    path = str(tmp_path / "bot.db")
    s = Storage(path)
    assert s.get_settings(1) == GuildSettings(False, 100)
    s.set_autoplay(1, True)
    s.set_volume(1, 40)
    s.close()
    s2 = Storage(path)
    assert s2.get_settings(1) == GuildSettings(True, 40)
    assert s2.get_settings(2) == GuildSettings(False, 100)
    s2.close()


def test_stored_volume_above_100_is_clamped(db):
    db.set_volume(1, 150)  # saved before the cap was lowered to 100
    assert db.get_settings(1).volume == 100
    db.set_volume(1, 100)
    assert db.get_settings(1).volume == 100


def test_set_one_setting_keeps_other(db):
    db.set_volume(1, 30)
    db.set_autoplay(1, True)
    assert db.get_settings(1) == GuildSettings(True, 30)


def test_memory_storage():
    s = Storage(":memory:")
    s.set_volume(5, 70)
    assert s.get_settings(5).volume == 70


def test_roundtrip_order_and_fields(db):
    ts = [
        Track(title="a", url="https://youtu.be/aaaaaaaaaaa", duration=10),
        Track(title="b", url=None, query="artist - song", duration=None, source="spotify"),
        Track(title="c", url="https://youtu.be/ccccccccccc", requester_id=9),
    ]
    db.save_playlist(1, "Chill", ts, created_by=9)
    loaded = db.load_playlist(1, "chill")
    assert [t.title for t in loaded] == ["a", "b", "c"]
    assert loaded[1].url is None and loaded[1].query == "artist - song"
    assert loaded[1].source == "spotify"
    assert loaded[0].duration == 10 and loaded[1].duration is None
    assert all(t.requester_id is None for t in loaded)


def test_load_missing(db):
    assert db.load_playlist(1, "nope") is None


def test_overwrite_case_insensitive(db):
    db.save_playlist(1, "Chill", tracks(3), 1)
    db.save_playlist(1, " chill ", tracks(1), 1)
    assert db.list_playlists(1) == [("chill", 1)]
    assert len(db.load_playlist(1, "CHILL")) == 1


def test_guild_isolation(db):
    db.save_playlist(1, "x", tracks(2), 1)
    assert db.load_playlist(2, "x") is None
    assert db.list_playlists(2) == []
    assert db.delete_playlist(2, "x") is False
    assert db.list_playlists(1) == [("x", 2)]


def test_validation(db):
    with pytest.raises(PlaylistError):
        db.save_playlist(1, "x" * 51, tracks(1), 1)
    with pytest.raises(PlaylistError):
        db.save_playlist(1, "   ", tracks(1), 1)
    with pytest.raises(PlaylistError, match="at most 500"):
        db.save_playlist(1, "big", tracks(501), 1)
    with pytest.raises(PlaylistError, match="Nothing to save"):
        db.save_playlist(1, "empty", [], 1)
    db.save_playlist(1, "x" * 50, tracks(500), 1)
    assert len(db.load_playlist(1, "x" * 50)) == 500


def test_failed_overwrite_keeps_old(db):
    db.save_playlist(1, "keep", tracks(2), 1)
    with pytest.raises(PlaylistError):
        db.save_playlist(1, "keep", tracks(501), 1)
    assert len(db.load_playlist(1, "keep")) == 2


def test_delete(db):
    assert db.delete_playlist(1, "missing") is False
    db.save_playlist(1, "Gone", tracks(2), 1)
    assert db.delete_playlist(1, "gone") is True
    assert db.load_playlist(1, "Gone") is None
    count = db._conn.execute("SELECT COUNT(*) FROM playlist_tracks").fetchone()[0]
    assert count == 0


def test_list_sorted_case_insensitive(db):
    for n in ["banana", "Apple", "cherry"]:
        db.save_playlist(1, n, tracks(1), 1)
    assert [n for n, _ in db.list_playlists(1)] == ["Apple", "banana", "cherry"]


def test_playlist_names_prefix(db):
    for n in ["Chill", "chaos", "Rock"]:
        db.save_playlist(1, n, tracks(1), 1)
    assert db.playlist_names(1, "ch") == ["chaos", "Chill"]
    assert db.playlist_names(1, "CH") == ["chaos", "Chill"]
    assert db.playlist_names(1, "") == ["chaos", "Chill", "Rock"]
    assert db.playlist_names(1, "", limit=2) == ["chaos", "Chill"]
    assert db.playlist_names(1, "%") == []


# --- play history (/wrap) -------------------------------------------------

MONDAY_NOON = 1699876800.0  # 2023-11-13 12:00 UTC, a Monday
DAY = 86400.0


@pytest.fixture
def utc(monkeypatch):
    """Weekday names are computed in local time; pin it to UTC."""
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def song(title, vid=None, uploader="Artist", requester=None, url=None, duration=200, source="youtube"):
    if vid is not None:
        url = f"https://www.youtube.com/watch?v={(vid * 11)[:11]}"
    return Track(
        title=title, url=url, uploader=uploader, requester_id=requester,
        duration=duration, source=source,
    )


def test_empty_stats(db):
    stats = db.weekly_stats(1, since=0)
    assert stats == WeeklyStats(
        total_plays=0, total_seconds=0, top_songs=[], top_artists=[],
        top_listeners=[], busiest_day=None,
    )


def test_record_play_totals(db):
    db.record_play(1, song("a", "a"), listened=100, played_at=MONDAY_NOON)
    db.record_play(1, song("b", "b"), listened=45, played_at=MONDAY_NOON + 10)
    stats = db.weekly_stats(1, since=0)
    assert stats.total_plays == 2
    assert stats.total_seconds == 145


def test_record_play_stores_fields(db):
    db.record_play(1, song("a", "a", uploader="Rick VEVO", requester=7, duration=212), 99, MONDAY_NOON)
    row = db._conn.execute(
        "SELECT guild_id, played_at, video_key, title, artist, requester_id, duration, listened FROM plays"
    ).fetchone()
    assert row == (1, MONDAY_NOON, "aaaaaaaaaaa", "a", "Rick", 7, 212, 99)


def test_songs_grouped_by_video_id_with_latest_title(db):
    db.record_play(1, song("New title", "a"), 60, MONDAY_NOON + 100)
    db.record_play(1, song("Old title", "a"), 60, MONDAY_NOON)  # recorded later, played earlier
    db.record_play(1, song("Other", "b"), 60, MONDAY_NOON + 50)
    assert db.weekly_stats(1, since=0).top_songs == [("New title", 2), ("Other", 1)]


def test_song_key_falls_back_to_url_then_title(db):
    sc = "https://soundcloud.com/x/y"
    db.record_play(1, song("SC one", url=sc, source="soundcloud"), 60, MONDAY_NOON)
    db.record_play(1, song("SC two", url=sc, source="soundcloud"), 60, MONDAY_NOON + 1)
    db.record_play(1, song("Lazy Song"), 60, MONDAY_NOON + 2)
    db.record_play(1, song("lazy song"), 60, MONDAY_NOON + 3)
    assert db.weekly_stats(1, since=0).top_songs == [("lazy song", 2), ("SC two", 2)]


def test_top_songs_limited_to_five_ties_by_recency(db):
    for i, vid in enumerate("abcdef"):
        db.record_play(1, song(vid, vid), 60, MONDAY_NOON + i)
    db.record_play(1, song("a", "a"), 60, MONDAY_NOON - 100)
    stats = db.weekly_stats(1, since=0)
    assert stats.top_songs == [("a", 2), ("f", 1), ("e", 1), ("d", 1), ("c", 1)]


def test_top_artists_normalised_grouped_limited(db):
    for i, uploader in enumerate(["X - Topic", "X", "XVEVO", "Y", "Z", "W", "V", "U"]):
        db.record_play(1, song(f"s{i}", uploader=uploader), 60, MONDAY_NOON + i)
    db.record_play(1, song("s8", uploader="Y"), 60, MONDAY_NOON + 8)
    stats = db.weekly_stats(1, since=0)
    assert stats.top_artists == [("X", 3), ("Y", 2), ("U", 1), ("V", 1), ("W", 1)]


def test_top_artists_grouped_across_unicode_forms_and_case(db):
    nfc = unicodedata.normalize("NFC", "Sơn Tùng M-TP")
    nfd = unicodedata.normalize("NFD", "Sơn Tùng M-TP")
    assert nfc != nfd
    for i, uploader in enumerate([nfd, nfc, "SƠN TÙNG M-TP", nfd + " - Topic"]):
        db.record_play(1, song(f"s{i}", uploader=uploader), 60, MONDAY_NOON + i)
    db.record_play(1, song("q", uploader="queen"), 60, MONDAY_NOON + 10)
    db.record_play(1, song("q2", uploader="Queen"), 60, MONDAY_NOON + 11)
    stats = db.weekly_stats(1, since=0)
    # Display name: the most recent play's spelling, stored in NFC.
    assert stats.top_artists == [(nfc, 4), ("Queen", 2)]
    artists = [r[0] for r in db._conn.execute("SELECT artist FROM plays ORDER BY played_at")]
    assert artists[:4] == [nfc, nfc, "SƠN TÙNG M-TP", nfc]


def test_normalize_artist_returns_nfc():
    nfd = unicodedata.normalize("NFD", "Đen Vâu")
    assert normalize_artist(nfd, "x") == unicodedata.normalize("NFC", "Đen Vâu")
    assert normalize_artist(None, unicodedata.normalize("NFD", "Hà Anh Tuấn - Tháng Tư")) == (
        unicodedata.normalize("NFC", "Hà Anh Tuấn")
    )


def test_top_listeners_excludes_autoplay_limited_to_three(db):
    plays = [(7, 0), (7, 1), (8, 2), (9, 3), (10, 4), (None, 5), (None, 6), (None, 7)]
    for requester, offset in plays:
        db.record_play(1, song(f"s{offset}", requester=requester), 60, MONDAY_NOON + offset)
    stats = db.weekly_stats(1, since=0)
    assert stats.total_plays == 8
    assert stats.top_listeners == [(7, 2), (10, 1), (9, 1)]


def test_user_filter(db):
    db.record_play(1, song("mine", "a", requester=7), 50, MONDAY_NOON)
    db.record_play(1, song("mine", "a", requester=7), 50, MONDAY_NOON + 1)
    db.record_play(1, song("theirs", "b", requester=8), 60, MONDAY_NOON + 2)
    db.record_play(1, song("auto", "c"), 60, MONDAY_NOON + 3)
    stats = db.weekly_stats(1, since=0, user_id=7)
    assert stats.total_plays == 2
    assert stats.total_seconds == 100
    assert stats.top_songs == [("mine", 2)]
    assert stats.top_listeners == []


def test_since_cutoff_and_guild_isolation(db):
    db.record_play(1, song("old", "a"), 60, MONDAY_NOON - 1)
    db.record_play(1, song("new", "b"), 60, MONDAY_NOON)
    db.record_play(2, song("elsewhere", "c"), 60, MONDAY_NOON + 1)
    stats = db.weekly_stats(1, since=MONDAY_NOON)
    assert stats.total_plays == 1
    assert stats.top_songs == [("new", 1)]


def test_busiest_day(db, utc):
    db.record_play(1, song("a"), 60, MONDAY_NOON)
    for i in range(3):
        db.record_play(1, song("b"), 60, MONDAY_NOON + 3 * DAY + i)  # Thursday
    db.record_play(1, song("c"), 60, MONDAY_NOON + 5 * DAY)
    assert db.weekly_stats(1, since=0).busiest_day == ("Thursday", 3)


def test_busiest_day_tie_prefers_most_recent(db, utc):
    db.record_play(1, song("a"), 60, MONDAY_NOON + 4 * DAY)  # Friday
    db.record_play(1, song("b"), 60, MONDAY_NOON + DAY)  # Tuesday
    assert db.weekly_stats(1, since=0).busiest_day == ("Friday", 1)


def test_prune_plays(db):
    db.record_play(1, song("old"), 60, MONDAY_NOON - 1)
    db.record_play(2, song("old2"), 60, MONDAY_NOON - 2)
    db.record_play(1, song("new"), 60, MONDAY_NOON)
    assert db.prune_plays(older_than=MONDAY_NOON) == 2
    assert db.weekly_stats(1, since=0).top_songs == [("new", 1)]
    assert db.weekly_stats(2, since=0).total_plays == 0
    assert db.prune_plays(older_than=MONDAY_NOON) == 0


@pytest.mark.parametrize(
    ("uploader", "title", "expected"),
    [
        ("Rick Astley", "Never Gonna Give You Up", "Rick Astley"),
        ("Rick Astley - Topic", "Never Gonna Give You Up", "Rick Astley"),
        ("RickAstleyVEVO", "Never Gonna Give You Up", "RickAstley"),
        ("Rick Astley VEVO", "x", "Rick Astley"),
        ("Imagine Dragons Official", "x", "Imagine Dragons"),
        ("Imagine Dragons - Official", "x", "Imagine Dragons"),
        ("Imagine Dragons Official Channel", "x", "Imagine Dragons"),
        ("Imagine Dragons Official Artist Channel", "x", "Imagine Dragons"),
        ("Official HIGE DANDism", "x", "Official HIGE DANDism"),
        ("Daft Punk, Pharrell Williams", "Get Lucky", "Daft Punk, Pharrell Williams"),
        ("  Spaced  ", "x", "Spaced"),
        (None, "Queen - Bohemian Rhapsody", "Queen"),
        ("", "Queen - Bohemian Rhapsody", "Queen"),
        (None, "Bohemian Rhapsody", "Unknown"),
        ("VEVO", "Queen - Bohemian Rhapsody", "VEVO"),
    ],
)
def test_normalize_artist(uploader, title, expected):
    assert normalize_artist(uploader, title) == expected


def test_donate_auto_defaults_on_and_persists(tmp_path):
    path = str(tmp_path / "bot.db")
    s = Storage(path)
    assert s.get_settings(1).donate_auto is True
    s.set_donate_auto(1, False)
    s.set_autoplay(1, True)  # other settings don't disturb it
    s.close()
    s2 = Storage(path)
    assert s2.get_settings(1) == GuildSettings(True, 100, False)
    assert s2.get_settings(2).donate_auto is True
    s2.set_donate_auto(1, True)
    assert s2.get_settings(1).donate_auto is True
    s2.close()


def test_migrates_old_schema_db_keeping_rows_donate_auto_on(tmp_path):
    import sqlite3

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE guild_settings (guild_id INTEGER PRIMARY KEY, "
        "autoplay INTEGER NOT NULL DEFAULT 0, volume INTEGER NOT NULL DEFAULT 100)"
    )
    conn.execute("INSERT INTO guild_settings VALUES (7, 1, 40)")
    conn.commit()
    conn.close()
    s = Storage(path)
    assert s.get_settings(7) == GuildSettings(True, 40, True)
    s.set_donate_auto(7, False)
    s.close()
    s2 = Storage(path)  # reopening an already-migrated db is fine
    assert s2.get_settings(7) == GuildSettings(True, 40, False)
    s2.close()
