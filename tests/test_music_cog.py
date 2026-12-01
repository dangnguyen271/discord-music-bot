import pytest

from musicbot.cogs.music import voice_refusal
from musicbot.policy import VoiceDecision


@pytest.mark.parametrize(
    "decision,bot_channel,expected",
    [
        (VoiceDecision.REFUSE_NOT_IN_VC, None, "Join a voice channel first."),
        (VoiceDecision.REFUSE_BUSY, "<#42>", "I'm busy in <#42> — join there."),
        (VoiceDecision.REFUSE_WRONG_VC, "<#42>", "You need to be in <#42> to do that."),
        (VoiceDecision.REFUSE_WRONG_VC, None, "I'm not in a voice channel."),
    ],
)
def test_voice_refusal_wording(decision, bot_channel, expected):
    assert voice_refusal(decision, bot_channel) == expected


@pytest.mark.parametrize("decision", [VoiceDecision.JOIN, VoiceDecision.OK, VoiceDecision.MOVE])
def test_voice_refusal_none_for_allowed_decisions(decision):
    assert voice_refusal(decision, "<#42>") is None
