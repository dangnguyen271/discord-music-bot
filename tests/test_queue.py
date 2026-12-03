import random

import pytest

from musicbot.models import LoopMode, Track
from musicbot.queue import TrackQueue


def t(n: str) -> Track:
    return Track(title=n, url=f"https://www.youtube.com/watch?v={n:0>11}", duration=60)


def test_add_and_advance_fifo():
    q = TrackQueue()
    q.add([t("a"), t("b")])
    assert q.advance().title == "a"
    assert q.advance().title == "b"
    assert q.advance() is None
    assert q.current is None


def test_add_front():
    q = TrackQueue()
    q.add([t("a")])
    q.add([t("b"), t("c")], front=True)
    assert [x.title for x in q.upcoming] == ["b", "c", "a"]


def test_cap_truncates():
    q = TrackQueue(max_size=3)
    assert q.add([t(str(i)) for i in range(5)]) == 3
    assert len(q) == 3


def test_loop_track_repeats_unless_skipped():
    q = TrackQueue()
    q.add([t("a"), t("b")])
    q.advance()
    q.loop = LoopMode.TRACK
    assert q.advance().title == "a"
    assert q.advance(skipped=True).title == "b"


def test_loop_queue_rotates():
    q = TrackQueue()
    q.add([t("a"), t("b")])
    q.loop = LoopMode.QUEUE
    assert [q.advance().title for _ in range(4)] == ["a", "b", "a", "b"]


def test_shuffle_keeps_current_and_items():
    random.seed(1234)
    q = TrackQueue()
    q.add([t(str(i)) for i in range(20)])
    current = q.advance()
    before = [x.title for x in q.upcoming]
    q.shuffle()
    assert q.current is current
    assert sorted(x.title for x in q.upcoming) == sorted(before)
    assert len(q) == len(before)


def test_remove_1_based():
    q = TrackQueue()
    q.add([t("a"), t("b")])
    assert q.remove(2).title == "b"
    with pytest.raises(IndexError):
        q.remove(5)
    with pytest.raises(IndexError):
        q.remove(0)


def test_clear_resets_everything():
    q = TrackQueue()
    q.add([t("a"), t("b")])
    q.advance()
    q.loop = LoopMode.QUEUE
    q.clear()
    assert q.current is None
    assert q.upcoming == []
    assert q.loop is LoopMode.OFF


def test_total_duration_and_upcoming_is_copy():
    q = TrackQueue()
    q.add([t("a"), t("b"), Track("live", None, query="x")])
    assert q.total_duration == 120
    q.upcoming.clear()
    assert len(q) == 3


def test_video_id():
    assert t("a").video_id == "0000000000a"
    assert Track("x", "https://soundcloud.com/a/b", source="soundcloud").video_id is None
    assert Track("x", None, query="foo").video_id is None
    assert Track("x", "https://youtu.be/dQw4w9WgXcQ?t=3").video_id == "dQw4w9WgXcQ"


def titles(q):
    return [x.title for x in q.upcoming]


@pytest.mark.parametrize(
    ("src", "dst", "order", "landed"),
    [
        (4, 1, ["d", "a", "b", "c"], 1),
        (1, 3, ["b", "c", "a", "d"], 3),
        (2, 2, ["a", "b", "c", "d"], 2),
        (1, 99, ["b", "c", "d", "a"], 4),  # past the end → last
    ],
)
def test_move(src, dst, order, landed):
    q = TrackQueue()
    q.add([t("a"), t("b"), t("c"), t("d")])
    track, position = q.move(src, dst)
    assert (track.title, position) == ("abcd"[src - 1], landed)
    assert titles(q) == order


def test_move_invalid_source():
    q = TrackQueue()
    q.add([t("a")])
    for bad in (0, 2):
        with pytest.raises(IndexError):
            q.move(bad, 1)
    assert titles(q) == ["a"]
