"""/wrap: the server's (or one member's) music over the last week, month, 3 months or year."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from musicbot.wrap import (
    PERIOD_NAMES,
    PERIODS,
    RETENTION_DAYS,
    RETENTION_SECONDS,
    build_wrap_embed,
    empty_message,
    member_empty_message,
)

if TYPE_CHECKING:
    from musicbot.bot import MusicBot

log = logging.getLogger(__name__)


class WrapCog(commands.Cog, name="Wrap"):
    def __init__(self, bot: MusicBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.prune.start()  # the first run happens right away, at startup

    async def cog_unload(self) -> None:
        self.prune.cancel()

    @tasks.loop(hours=1)
    async def prune(self) -> None:
        try:
            removed = self.bot.storage.prune_plays(time.time() - RETENTION_SECONDS)
        except Exception:
            log.exception("Pruning play history failed")
            return
        if removed:
            log.info("Pruned %d plays older than %d days", removed, RETENTION_DAYS)

    @app_commands.command(name="wrap", description="This server's top songs, artists and listeners")
    @app_commands.describe(period="How far back to look (default: week)", user="Show one member's plays instead")
    @app_commands.choices(period=[app_commands.Choice(name=PERIOD_NAMES[k], value=k) for k in PERIODS])
    @app_commands.guild_only()
    async def wrap(
        self,
        interaction: discord.Interaction,
        period: str = "week",
        user: discord.Member | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("This only works in a server.", ephemeral=True)
            return
        chosen = PERIODS.get(period, PERIODS["week"])
        stats = self.bot.storage.play_stats(
            guild.id, since=time.time() - chosen.seconds, user_id=user.id if user else None
        )
        embed = build_wrap_embed(stats, user.display_name if user else guild.name, chosen)
        if embed is None:
            message = member_empty_message(user.display_name, chosen) if user else empty_message(chosen)
            await interaction.response.send_message(message, ephemeral=True)
            return
        await interaction.response.send_message(embed=embed)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        log.error("Command %s failed", interaction.command and interaction.command.name, exc_info=error)
        try:
            if interaction.response.is_done():
                await interaction.followup.send("Something went wrong.", ephemeral=True)
            else:
                await interaction.response.send_message("Something went wrong.", ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: MusicBot) -> None:
    await bot.add_cog(WrapCog(bot))
