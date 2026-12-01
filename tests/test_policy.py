import pytest

from musicbot.policy import (
    IdleTracker,
    VoiceDecision,
    decide_voice,
    format_duration,
    parse_timestamp,
    progress_bar,
)


@pytest.mark.parametrize(
    "text,expected",
    [("83", 83), ("0", 0), ("1:23", 83), ("1:02:03", 3723), (" 1:23 ", 83)],
)
def test_parse_timestamp_valid(text, expected):
    assert parse_timestamp(text) == expected


@pytest.mark.parametrize("text", ["1:75", "-3", "", "abc", "1:2:3:4", "1:-5", "1:", "1.5"])
def test_parse_timestamp_invalid(text):
    with pytest.raises(ValueError):
        parse_timestamp(text)


@pytest.mark.parametrize(
    "sec,expected",
    [(None, "?"), (5, "0:05"), (225, "3:45"), (3599, "59:59"), (3600, "1:00:00"), (3723, "1:02:03")],
)
def test_format_duration(sec, expected):
    assert format_duration(sec) == expected


def test_progress_bar():
    assert progress_bar(0, 100).startswith("🔘")
    assert progress_bar(100, 100).endswith("🔘")
    assert progress_bar(5, None) == "🔴 LIVE"
    assert progress_bar(5, 0) == "🔴 LIVE"
    assert progress_bar(500, 100).endswith("🔘")
    bar = progress_bar(50, 100)
    assert len(bar) == 12 and bar.count("🔘") == 1 and bar[6] == "🔘"


@pytest.mark.parametrize(
    "user,bot,busy,alone,join,expected",
    [
        (None, 1, False, False, True, VoiceDecision.REFUSE_NOT_IN_VC),
        (None, None, False, False, False, VoiceDecision.REFUSE_NOT_IN_VC),
        (1, None, False, False, True, VoiceDecision.JOIN),
        (1, None, False, False, False, VoiceDecision.REFUSE_WRONG_VC),
        (1, 1, True, False, False, VoiceDecision.OK),
        (1, 2, True, False, True, VoiceDecision.REFUSE_BUSY),
        (1, 2, False, False, True, VoiceDecision.MOVE),
        (1, 2, True, True, True, VoiceDecision.MOVE),
        (1, 2, False, False, False, VoiceDecision.REFUSE_WRONG_VC),
    ],
)
def test_decide_voice(user, bot, busy, alone, join, expected):
    assert (
        decide_voice(user, bot, bot_busy=busy, bot_alone=alone, wants_join=join) == expected
    )


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make():
    clock = FakeClock()
    return clock, IdleTracker(clock=clock)


def test_fresh_tracker_does_not_leave():
    _, t = make()
    assert t.should_leave() is False


def test_alone_timeout():
    clock, t = make()
    t.update(alone=True, playing=True)
    clock.now += 59
    t.update(alone=True, playing=True)
    assert t.should_leave() is False
    clock.now += 1
    t.update(alone=True, playing=True)
    assert t.should_leave() is True


def test_idle_timeout():
    clock, t = make()
    t.update(alone=False, playing=False)
    clock.now += 599
    t.update(alone=False, playing=False)
    assert t.should_leave() is False
    clock.now += 1
    assert t.should_leave() is True


def test_not_alone_resets_alone_timer():
    clock, t = make()
    t.update(alone=True, playing=True)
    clock.now += 50
    t.update(alone=False, playing=True)
    clock.now += 50
    t.update(alone=True, playing=True)
    clock.now += 50
    assert t.should_leave() is False
    clock.now += 10
    assert t.should_leave() is True


def test_playing_resets_idle_timer():
    clock, t = make()
    t.update(alone=False, playing=False)
    clock.now += 500
    t.update(alone=False, playing=True)
    clock.now += 500
    t.update(alone=False, playing=False)
    clock.now += 500
    assert t.should_leave() is False
    clock.now += 100
    assert t.should_leave() is True
