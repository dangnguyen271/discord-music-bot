"""Pure formatting for the /wrap statistics embed, and the periods it covers."""

from dataclasses import dataclass

import discord
from discord.utils import escape_markdown

from musicbot.storage import PlayStats


@dataclass(frozen=True)
class Period:
    days: int
    title: str

    @property
    def seconds(self) -> int:
        return self.days * 24 * 3600


# /wrap's `period` choices, in the order Discord shows them; the first is the default.
PERIODS: dict[str, Period] = {
    "week": Period(7, "Weekly wrap"),
    "month": Period(30, "Monthly wrap"),
    "3months": Period(90, "3-month wrap"),
    "year": Period(365, "Yearly wrap"),
}
PERIOD_NAMES = {"week": "Week", "month": "Month", "3months": "3 months", "year": "Year"}
DEFAULT_PERIOD = PERIODS["week"]
# Play history is kept as long as the longest period needs.
RETENTION_DAYS = max(p.days for p in PERIODS.values())
RETENTION_SECONDS = RETENTION_DAYS * 24 * 3600
# Song titles and artist names are cut to this many characters in the lists,
# which keeps every field well under Discord's 1024-character limit.
TITLE_LIMIT = 60


def empty_message(period: Period = DEFAULT_PERIOD) -> str:
    return f"No plays recorded in the last {period.days} days yet."


def member_empty_message(display_name: str, period: Period = DEFAULT_PERIOD) -> str:
    return f"No plays requested by {escape_markdown(display_name)} in the last {period.days} days."


def _plays(n: int) -> str:
    return f"{n} play{'s' if n != 1 else ''}"


def format_listening_time(seconds: int) -> str:
    hours, minutes = divmod(seconds // 60, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds}s"


def _name(text: str) -> str:
    if len(text) > TITLE_LIMIT:
        text = text[: TITLE_LIMIT - 1] + "…"
    return escape_markdown(text)


def _ranking(entries: list[tuple[str, int]]) -> str:
    return "\n".join(f"{i}. {label} — {_plays(n)}" for i, (label, n) in enumerate(entries, 1))


def build_wrap_embed(stats: PlayStats, subject: str, period: Period = DEFAULT_PERIOD) -> discord.Embed | None:
    """The /wrap embed for `subject` (server or member name); None when nothing was played."""
    if stats.total_plays == 0:
        return None
    embed = discord.Embed(title=f"🎧 {period.title} — {subject}"[:256], colour=discord.Colour.blurple())
    embed.add_field(
        name="Plays & listening time",
        value=f"{_plays(stats.total_plays)} · {format_listening_time(stats.total_seconds)}",
        inline=False,
    )
    if stats.top_songs:
        embed.add_field(name="Top songs", value=_ranking([(_name(t), n) for t, n in stats.top_songs]), inline=False)
    if stats.top_artists:
        embed.add_field(
            name="Top artists", value=_ranking([(_name(a), n) for a, n in stats.top_artists]), inline=False
        )
    if stats.top_listeners:
        embed.add_field(
            name="Top listeners", value=_ranking([(f"<@{u}>", n) for u, n in stats.top_listeners]), inline=False
        )
    if stats.busiest_day is not None:
        day, n = stats.busiest_day
        # In a week each weekday is one day; over longer periods it is a pattern.
        label = "Busiest day" if period.days <= 7 else "Busiest weekday"
        embed.add_field(name=label, value=f"{day} — {_plays(n)}", inline=False)
    embed.set_footer(text=f"Last {period.days} days")
    return embed
