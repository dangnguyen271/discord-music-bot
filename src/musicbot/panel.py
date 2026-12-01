"""Now-playing panel: embed, persistent controls view, suggestions dropdown, search choices."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from musicbot.models import LoopMode, Track
from musicbot.policy import format_duration, progress_bar

if TYPE_CHECKING:
    from musicbot.cogs.music import MusicCog

CHOICE_MAX = 100
MAX_SUGGESTIONS = 10
SUGGEST_ID = "np:suggest"


@dataclass
class PanelState:
    track: Track
    position: int
    paused: bool
    loop: LoopMode
    autoplay: bool
    volume: int
    queue_len: int
    requester_mention: str


def _progress_line(track: Track, position: int) -> str:
    if track.is_live:
        return progress_bar(position, None)
    if track.duration is None:
        return format_duration(position)
    times = f"{format_duration(position)} / {format_duration(track.duration)}"
    return f"{progress_bar(position, track.duration)} {times}"


def build_panel_embed(state: PanelState) -> discord.Embed:
    track = state.track
    lines = []
    if track.uploader:
        lines.append(track.uploader)
    lines.append(("⏸ " if state.paused else "") + _progress_line(track, state.position))
    embed = discord.Embed(
        title=track.title[:256],
        url=track.url,
        description="\n".join(lines),
        colour=discord.Colour.blurple(),
    )
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    embed.add_field(name="Requested by", value=state.requester_mention)
    embed.add_field(name="Loop", value=state.loop.value.capitalize())
    embed.add_field(name="Autoplay", value="On" if state.autoplay else "Off")
    embed.add_field(name="Volume", value=f"{state.volume}%")
    noun = "track" if state.queue_len == 1 else "tracks"
    embed.add_field(name="Queue", value=f"{state.queue_len} {noun}")
    return embed


def _truncate(text: str, limit: int = CHOICE_MAX) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def search_choices(tracks: list[Track]) -> list[app_commands.Choice[str]]:
    choices = []
    for t in tracks:
        if not t.url or len(t.url) > CHOICE_MAX:
            continue
        name = t.title
        if t.uploader:
            name += f" — {t.uploader}"
        if t.duration is not None:
            name += f" ({format_duration(t.duration)})"
        choices.append(app_commands.Choice(name=_truncate(name), value=t.url))
    return choices


def suggestion_options(tracks: list[Track]) -> list[discord.SelectOption]:
    options = []
    for t in tracks:
        if t.video_id is None:
            continue
        label = f"{t.title} — {t.uploader}" if t.uploader else t.title
        description = format_duration(t.duration) if t.duration is not None else None
        options.append(discord.SelectOption(label=_truncate(label), value=t.video_id, description=description))
        if len(options) == MAX_SUGGESTIONS:
            break
    return options


def suggestion_exclude(history: Iterable[str], upcoming: Iterable[Track], current: Track | None) -> set[str]:
    """Video ids not worth suggesting: recently played, already queued, or playing now."""
    tracks = [*upcoming, current] if current is not None else list(upcoming)
    return set(history) | {t.video_id for t in tracks if t.video_id is not None}


class SuggestSelect(discord.ui.Select):
    def __init__(self, options: list[discord.SelectOption]) -> None:
        super().__init__(
            custom_id=SUGGEST_ID,
            placeholder="Suggested next…",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog.on_suggestion(interaction, self.values[0])


class PanelView(discord.ui.View):
    """Persistent controls: buttons delegate to MusicCog.on_panel_button, the dropdown to on_suggestion."""

    def __init__(self, cog: MusicCog | None, disabled: bool = False, suggestions: list[Track] | None = None) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        for item in self.children:
            item.disabled = disabled
        options = suggestion_options(suggestions or []) if not disabled else []
        if options:
            self.add_item(SuggestSelect(options))

    @classmethod
    def persistent(cls, cog: MusicCog | None) -> PanelView:
        """The view registered at startup, so panels posted before a restart still route every control."""
        view = cls(cog)
        view.add_item(SuggestSelect([]))  # never sent; values come from the interaction
        return view

    async def _dispatch(self, interaction: discord.Interaction, action: str) -> None:
        await self.cog.on_panel_button(interaction, action)

    @discord.ui.button(emoji="⏯", style=discord.ButtonStyle.secondary, custom_id="np:pause")
    async def pause(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._dispatch(interaction, "pause")

    @discord.ui.button(emoji="⏭", style=discord.ButtonStyle.secondary, custom_id="np:skip")
    async def skip(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._dispatch(interaction, "skip")

    @discord.ui.button(emoji="⏹", style=discord.ButtonStyle.danger, custom_id="np:stop")
    async def stop_(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._dispatch(interaction, "stop")

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="np:loop")
    async def loop(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._dispatch(interaction, "loop")

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="np:shuffle")
    async def shuffle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._dispatch(interaction, "shuffle")
