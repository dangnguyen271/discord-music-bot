import random
from collections import deque

from musicbot.models import LoopMode, Track


class TrackQueue:
    def __init__(self, max_size: int = 500) -> None:
        self.max_size = max_size
        self.current: Track | None = None
        self.loop: LoopMode = LoopMode.OFF
        self._items: deque[Track] = deque()

    def __len__(self) -> int:
        return len(self._items)

    @property
    def upcoming(self) -> list[Track]:
        return list(self._items)

    @property
    def total_duration(self) -> int:
        return sum(t.duration or 0 for t in self._items)

    def add(self, tracks: list[Track], *, front: bool = False) -> int:
        room = max(0, self.max_size - len(self._items))
        accepted = tracks[:room]
        if front:
            self._items.extendleft(reversed(accepted))
        else:
            self._items.extend(accepted)
        return len(accepted)

    def advance(self, *, skipped: bool = False) -> Track | None:
        if self.loop is LoopMode.TRACK and not skipped and self.current is not None:
            return self.current
        if self.loop is LoopMode.QUEUE and self.current is not None:
            self._items.append(self.current)
        self.current = self._items.popleft() if self._items else None
        return self.current

    def shuffle(self) -> None:
        items = list(self._items)
        random.shuffle(items)
        self._items = deque(items)

    def remove(self, position: int) -> Track:
        if not 1 <= position <= len(self._items):
            raise IndexError(f"position {position} out of range")
        track = self._items[position - 1]
        del self._items[position - 1]
        return track

    def move(self, position: int, to: int) -> tuple[Track, int]:
        """Move the track at 1-based `position` to `to` (past the end → last); returns it and where it landed."""
        track = self.remove(position)
        to = min(max(to, 1), len(self._items) + 1)
        self._items.insert(to - 1, track)
        return track, to

    def clear(self) -> None:
        self.current = None
        self._items.clear()
        self.loop = LoopMode.OFF
