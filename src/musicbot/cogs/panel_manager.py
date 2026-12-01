"""Now-playing panel lifecycle: posting and editing the panel, and fetching "Suggested next"."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord

from musicbot.models import Track
from musicbot.panel import (
    MAX_SUGGESTIONS,
    PanelState,
    PanelView,
    build_panel_embed,
    suggestion_exclude,
)
from musicbot.player import GuildPlayer

if TYPE_CHECKING:
    from musicbot.bot import MusicBot
    from musicbot.cogs.music import MusicCog

log = logging.getLogger(__name__)

QUEUE_END_FOOTER = "Queue finished — /play to add more"


class PanelManager:
    """Owned by MusicCog: one panel message per guild, plus its background suggestion fetch."""

    def __init__(self, bot: MusicBot, cog: MusicCog) -> None:
        self.bot = bot
        self.cog = cog
        self._embeds: dict[int, discord.Embed] = {}
        self._suggestion_tasks: dict[int, asyncio.Task] = {}

    def close(self) -> None:
        for task in self._suggestion_tasks.values():
            task.cancel()
        self._suggestion_tasks.clear()

    # --- building ------------------------------------------------------------

    def _state(self, player: GuildPlayer) -> PanelState | None:
        track = player.queue.current
        if track is None:
            return None
        settings = self.bot.storage.get_settings(player.guild_id)
        return PanelState(
            track=track,
            position=player.position,
            paused=player.is_paused,
            loop=player.queue.loop,
            autoplay=settings.autoplay,
            volume=settings.volume,
            queue_len=len(player.queue),
            requester_mention="Autoplay" if track.requester_id is None else f"<@{track.requester_id}>",
        )

    def embed(self, player: GuildPlayer) -> discord.Embed | None:
        state = self._state(player)
        if state is None:
            return None
        embed = build_panel_embed(state)
        self._embeds[player.guild_id] = embed
        return embed

    def view(self, player: GuildPlayer, *, disabled: bool = False) -> PanelView:
        if disabled:
            return PanelView(self.cog, disabled=True)
        return PanelView(self.cog, suggestions=player.suggestions)

    def channel(self, player: GuildPlayer) -> discord.PartialMessageable:
        return self.bot.get_partial_messageable(player.text_channel_id, guild_id=player.guild_id)

    # --- messages ------------------------------------------------------------

    async def show(self, player: GuildPlayer) -> None:
        """Edit the panel in place, re-posting it if it is gone."""
        embed = self.embed(player)
        if embed is None or player.text_channel_id is None:
            return
        channel = self.channel(player)
        if player.panel_message_id is not None:
            try:
                await channel.get_partial_message(player.panel_message_id).edit(embed=embed, view=self.view(player))
                return
            except (discord.NotFound, discord.Forbidden):
                player.panel_message_id = None
        try:
            message = await channel.send(embed=embed, view=self.view(player))
        except (discord.NotFound, discord.Forbidden) as e:
            log.warning("Can't post the panel in channel %s (guild %s): %s", player.text_channel_id, player.guild_id, e)
            player.text_channel_id = None  # stop retrying until the next /play sets a channel
            return
        player.panel_message_id = message.id

    async def edit(self, player: GuildPlayer, channel_id: int | None, message_id: int | None, **fields) -> None:
        if channel_id is None or message_id is None:
            return
        channel = self.bot.get_partial_messageable(channel_id, guild_id=player.guild_id)
        try:
            await channel.get_partial_message(message_id).edit(**fields)
        except discord.HTTPException as e:
            log.debug("Could not edit panel %s in guild %s: %s", message_id, player.guild_id, e)

    async def show_queue_end(self, player: GuildPlayer) -> None:
        embed = self._embeds.get(player.guild_id)
        if embed is None:
            return
        embed = embed.copy().set_footer(text=QUEUE_END_FOOTER)
        await self.edit(player, player.text_channel_id, player.panel_message_id, embed=embed, view=self.view(player))

    async def retire(self, player: GuildPlayer) -> None:
        """The player disconnected: disable the panel's controls and forget its state."""
        self._embeds.pop(player.guild_id, None)
        self._cancel_suggestions(player.guild_id)
        await self.edit(
            player, player.text_channel_id, player.panel_message_id, view=self.view(player, disabled=True)
        )

    # --- suggestions ---------------------------------------------------------

    def _cancel_suggestions(self, guild_id: int) -> None:
        task = self._suggestion_tasks.pop(guild_id, None)
        if task is not None:
            task.cancel()

    def schedule_suggestions(self, player: GuildPlayer, track: Track | None) -> None:
        """Fetch "Suggested next" for `track` in the background, replacing any earlier fetch."""
        self._cancel_suggestions(player.guild_id)
        if track is None or track.video_id is None:
            return
        task = asyncio.create_task(self._load_suggestions(player, track))
        self._suggestion_tasks[player.guild_id] = task

        def forget(done: asyncio.Task) -> None:
            if self._suggestion_tasks.get(player.guild_id) is done:
                del self._suggestion_tasks[player.guild_id]

        task.add_done_callback(forget)

    async def _load_suggestions(self, player: GuildPlayer, track: Track) -> None:
        try:
            exclude = suggestion_exclude(player.history, player.queue.upcoming, track)
            suggestions = await self.bot.ytdl.related_many(track.video_id, exclude, limit=MAX_SUGGESTIONS)
            if not suggestions or player.queue.current is not track:
                return
            player.suggestions = suggestions
            await self.show(player)
        except Exception:
            log.exception("Loading suggestions failed in guild %s", player.guild_id)
