import pytest

from musicbot.models import Track
from musicbot.storage import GuildSettings, PlaylistError, Storage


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
