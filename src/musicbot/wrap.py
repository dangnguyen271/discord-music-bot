"""Pure formatting for the /wrap weekly statistics embed."""

import discord
from discord.utils import escape_markdown

from musicbot.storage import WeeklyStats

WINDOW_DAYS = 7
WINDOW_SECONDS = WINDOW_DAYS * 24 * 3600
EMPTY_MESSAGE = "No plays recorded in the last 7 days yet."
# Song titles and artist names are cut to this many characters in the lists,
# which keeps every field well under Discord's 1024-character limit.
TITLE_LIMIT = 60


def member_empty_message(display_name: str) -> str:
    return f"No plays requested by {escape_markdown(display_name)} in the last {WINDOW_DAYS} days."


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


def build_wrap_embed(stats: WeeklyStats, subject: str) -> discord.Embed | None:
    """The /wrap embed for `subject` (server or member name); None for an empty week."""
    if stats.total_plays == 0:
        return None
    embed = discord.Embed(title=f"🎧 Weekly wrap — {subject}"[:256], colour=discord.Colour.blurple())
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
        embed.add_field(name="Busiest day", value=f"{day} — {_plays(n)}", inline=False)
    embed.set_footer(text=f"Last {WINDOW_DAYS} days")
    return embed
