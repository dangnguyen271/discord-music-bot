import asyncio
import logging

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from musicbot.config import Settings

log = logging.getLogger(__name__)


class MusicBot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.settings = settings

    async def setup_hook(self) -> None:
        # TEMP: Task 2 spike — remove after voice verified
        self.tree.add_command(spike)
        self.tree.add_command(spike_stop)
        if self.settings.dev_guild_id is not None:
            guild = discord.Object(id=self.settings.dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
        else:
            synced = await self.tree.sync()
        log.info("Synced %d app commands", len(synced))

    async def on_ready(self) -> None:
        log.info("Logged in as %s (id=%s)", self.user, getattr(self.user, "id", None))


# TEMP: Task 2 spike — remove after voice verified
@app_commands.command(name="spike", description="Spike: play a YouTube URL in your voice channel")
async def spike(interaction: discord.Interaction, url: str) -> None:
    bot: MusicBot = interaction.client  # type: ignore[assignment]
    member = interaction.user
    if (
        interaction.guild is None
        or not isinstance(member, discord.Member)
        or member.voice is None
        or member.voice.channel is None
    ):
        await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
        return
    await interaction.response.defer()
    channel = member.voice.channel
    vc = interaction.guild.voice_client
    if vc is None:
        vc = await channel.connect()
    elif vc.channel != channel:
        await vc.move_to(channel)

    opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "extractor_args": {
            "youtubepot-bgutilhttp": {"base_url": [bot.settings.pot_provider_url]}
        },
    }

    def extract() -> dict:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False)

    info = await asyncio.to_thread(extract)
    source = discord.FFmpegPCMAudio(
        info["url"],
        before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
        options="-vn",
    )
    if vc.is_playing():
        vc.stop()
    vc.play(source)
    await interaction.followup.send(f"Playing {info.get('title', url)}")


# TEMP: Task 2 spike — remove after voice verified
@app_commands.command(name="spike_stop", description="Spike: disconnect from voice")
async def spike_stop(interaction: discord.Interaction) -> None:
    vc = interaction.guild.voice_client if interaction.guild else None
    if vc is None:
        await interaction.response.send_message("Not connected.", ephemeral=True)
        return
    await vc.disconnect()
    await interaction.response.send_message("Disconnected.")
