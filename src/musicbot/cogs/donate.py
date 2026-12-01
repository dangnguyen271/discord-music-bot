"""/donate, plus the same message after every 3rd song start in a server."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

import discord
from discord import app_commands
from discord.ext import commands

from musicbot.donate import DONATE_TEXT, DonateCounter, qr_kwargs
from musicbot.player import PlayerEvent

if TYPE_CHECKING:
    from musicbot.bot import MusicBot

log = logging.getLogger(__name__)


class DonateCog(commands.Cog, name="Donate"):
    def __init__(self, bot: MusicBot) -> None:
        self.bot = bot
        self._counters: dict[int, DonateCounter] = {}
        self._warned: set[int] = set()

    async def cog_load(self) -> None:
        self.bot.get_cog("Music").event_hooks.append(self.on_player_event)

    async def cog_unload(self) -> None:
        music = self.bot.get_cog("Music")
        if music is not None and self.on_player_event in music.event_hooks:
            music.event_hooks.remove(self.on_player_event)

    async def on_player_event(self, event: PlayerEvent) -> None:
        if event.kind == "disconnected":
            self._counters.pop(event.guild_id, None)
        elif event.kind == "track_start":
            if not self.bot.storage.get_settings(event.guild_id).donate_auto:
                return
            counter = self._counters.setdefault(event.guild_id, DonateCounter())
            if counter.on_track_start():
                await self._post(event.guild_id)

    async def _post(self, guild_id: int) -> None:
        player = self.bot.players.get(guild_id)
        if player.text_channel_id is None:
            return
        channel = self.bot.get_cog("Music").panel.channel(player)
        try:
            kwargs = qr_kwargs()
            try:
                await channel.send(DONATE_TEXT, **kwargs)
            except discord.Forbidden:
                if not kwargs:
                    raise
                # Probably missing Attach Files: retry with the text alone.
                await channel.send(DONATE_TEXT)
        except (discord.NotFound, discord.Forbidden) as e:
            if guild_id not in self._warned:
                self._warned.add(guild_id)
                log.warning("Can't post the donate message in channel %s (guild %s): %s", player.text_channel_id, guild_id, e)

    @app_commands.command(description="Support the bot")
    @app_commands.describe(auto="Turn the automatic donate message (every 3rd song) on or off")
    @app_commands.guild_only()
    async def donate(
        self, interaction: discord.Interaction, auto: Literal["on", "off"] | None = None
    ) -> None:
        if auto is not None:
            self.bot.storage.set_donate_auto(interaction.guild_id, auto == "on")
            # Fresh start: turning it back on counts 3 songs from now, not from before.
            self._counters.pop(interaction.guild_id, None)
            await interaction.response.send_message(
                f"Automatic donate messages are now **{auto}** for this server."
            )
            return
        kwargs = qr_kwargs()
        try:
            await interaction.response.send_message(DONATE_TEXT, **kwargs)
        except discord.Forbidden:
            if not kwargs:
                raise
            await interaction.response.send_message(DONATE_TEXT)


async def setup(bot: MusicBot) -> None:
    await bot.add_cog(DonateCog(bot))
