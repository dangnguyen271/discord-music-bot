"""Pure policies and formatting: timestamps, durations, voice rules, idle tracking."""

from __future__ import annotations

import time
from collections.abc import Callable
from enum import Enum, auto


def parse_timestamp(s: str) -> int:
    """Parse "SS", "M:SS" or "H:MM:SS" into seconds; raise ValueError otherwise."""
    parts = s.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"invalid timestamp: {s!r}")
    for p in parts:
        if not (p.isascii() and p.isdigit()):
            raise ValueError(f"invalid timestamp: {s!r}")
    nums = [int(p) for p in parts]
    if any(n > 59 for n in nums[1:]):
        raise ValueError(f"invalid timestamp: {s!r}")
    total = 0
    for n in nums:
        total = total * 60 + n
    return total


def format_duration(sec: int | None) -> str:
    if sec is None:
        return "?"
    hours, rem = divmod(sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def progress_bar(pos: int, dur: int | None, width: int = 12) -> str:
    if dur is None or dur <= 0:
        return "🔴 LIVE"
    pos = max(0, min(pos, dur))
    idx = min(width - 1, int(pos / dur * width))
    return "".join("🔘" if i == idx else "▬" for i in range(width))


class VoiceDecision(Enum):
    JOIN = auto()
    OK = auto()
    MOVE = auto()
    REFUSE_NOT_IN_VC = auto()
    REFUSE_BUSY = auto()
    REFUSE_WRONG_VC = auto()


def decide_voice(
    user_ch: int | None,
    bot_ch: int | None,
    *,
    bot_busy: bool = False,
    bot_alone: bool = False,
    wants_join: bool,
) -> VoiceDecision:
    if user_ch is None:
        return VoiceDecision.REFUSE_NOT_IN_VC
    if bot_ch is None:
        return VoiceDecision.JOIN if wants_join else VoiceDecision.REFUSE_WRONG_VC
    if user_ch == bot_ch:
        return VoiceDecision.OK
    if wants_join:
        if not bot_busy or bot_alone:
            return VoiceDecision.MOVE
        return VoiceDecision.REFUSE_BUSY
    return VoiceDecision.REFUSE_WRONG_VC


class IdleTracker:
    def __init__(
        self,
        alone_timeout: float = 60,
        idle_timeout: float = 600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._alone_timeout = alone_timeout
        self._idle_timeout = idle_timeout
        self._clock = clock
        self._alone_since: float | None = None
        self._idle_since: float | None = None

    def update(self, *, alone: bool, playing: bool) -> None:
        now = self._clock()
        if alone:
            if self._alone_since is None:
                self._alone_since = now
        else:
            self._alone_since = None
        if playing:
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = now

    def should_leave(self) -> bool:
        now = self._clock()
        if self._alone_since is not None and now - self._alone_since >= self._alone_timeout:
            return True
        return self._idle_since is not None and now - self._idle_since >= self._idle_timeout
