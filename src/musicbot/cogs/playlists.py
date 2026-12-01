"""The /playlist command group: shared, per-server saved playlists."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown

from musicbot.cogs.music import _label
from musicbot.models import Track
from musicbot.policy import VoiceDecision, format_duration
from musicbot.storage import MAX_TRACKS, PlaylistError

if TYPE_CHECKING:
    from musicbot.bot import MusicBot

log = logging.getLogger(__name__)

SHOW_LIMIT = 25


def track_line(index: int, track: Track) -> str:
    line = f"{index}. {escape_markdown(track.title)}"
    if track.is_live:
        return f"{line} (live)"
    if track.duration is not None:
        return f"{line} ({format_duration(track.duration)})"
    return line


def show_description(tracks: list[Track]) -> str:
    lines = [track_line(i, t) for i, t in enumerate(tracks[:SHOW_LIMIT], 1)]
    if len(tracks) > SHOW_LIMIT:
        lines.append(f"…and {len(tracks) - SHOW_LIMIT} more")
    return "\n".join(lines)


class PlaylistsCog(commands.Cog, name="Playlists"):
    playlist = app_commands.Group(
        name="playlist", description="Saved playlists shared by this server", guild_only=True
    )

    def __init__(self, bot: MusicBot) -> None:
        self.bot = bot

    @property
    def _music(self):
        return self.bot.get_cog("Music")

    @playlist.command(name="save", description="Save the current track and the queue as a playlist")
    @app_commands.describe(name="Playlist name (1–50 characters)")
    async def save(self, interaction: discord.Interaction, name: str) -> None:
        music = self._music
        q = self.bot.players.get(interaction.guild_id).queue
        if q.current is None:
            await music._send(interaction, "Nothing is playing to save.", ephemeral=True)
            return
        tracks = [q.current, *q.upcoming]
        note = ""
        if len(tracks) > MAX_TRACKS:
            tracks = tracks[:MAX_TRACKS]
            note = f" — only the first {MAX_TRACKS} were saved"
        try:
            self.bot.storage.save_playlist(interaction.guild_id, name, tracks, interaction.user.id)
        except PlaylistError as e:
            await music._send(interaction, str(e), ephemeral=True)
            return
        await music._send(
            interaction, f"Saved **{escape_markdown(name.strip())}** ({len(tracks)} tracks){note}"
        )

    @playlist.command(name="load", description="Queue a saved playlist")
    @app_commands.describe(name="Playlist name", play_next="Put it at the front of the queue")
    @app_commands.rename(play_next="next")
    async def load(self, interaction: discord.Interaction, name: str, play_next: bool = False) -> None:
        music = self._music
        tracks = self.bot.storage.load_playlist(interaction.guild_id, name)
        if tracks is None:
            await music._send(interaction, f"No playlist named **{escape_markdown(name.strip())}**.", ephemeral=True)
            return
        player, decision, channel, refusal = music._check_voice(interaction, wants_join=True)
        if refusal is not None:
            await interaction.response.send_message(refusal, ephemeral=True)
            return
        await interaction.response.defer()
        if not await music._join(interaction, player, decision, channel):
            return
        if not music._connected(player):
            await music._send(interaction, "I left the voice channel — try again.", ephemeral=True)
            return
        for t in tracks:
            t.requester_id = interaction.user.id
        if decision is VoiceDecision.JOIN or player.text_channel_id is None:
            player.text_channel_id = interaction.channel_id
            player.panel_message_id = None
        starts_now = player.queue.current is None and (play_next or len(player.queue) == 0)
        added = await player.enqueue(tracks, front=play_next)
        wanted = len(tracks)
        if added == 0:
            await music._send(interaction, f"Queue is full ({player.queue.max_size} tracks).", ephemeral=True)
            return
        if added < wanted:
            text = f"Added {added} of {wanted} — queue full"
        elif wanted == 1:
            if starts_now:
                text = f"Now playing {_label(tracks[0])}"
            else:
                text = f"Added {_label(tracks[0])} — position {1 if play_next else len(player.queue)}"
        else:
            text = f"Added playlist **{escape_markdown(name.strip())}** ({wanted} tracks)"
            if starts_now:
                text += " — starting now"
        await music._send(interaction, text)

    @playlist.command(name="list", description="List saved playlists")
    async def list_(self, interaction: discord.Interaction) -> None:
        playlists = self.bot.storage.list_playlists(interaction.guild_id)
        if not playlists:
            await self._music._send(interaction, "No saved playlists yet.", ephemeral=True)
            return
        lines = [f"**{escape_markdown(n)}** — {c} track{'s' if c != 1 else ''}" for n, c in playlists]
        embed = discord.Embed(
            title="Saved playlists", description="\n".join(lines)[:4096], colour=discord.Colour.blurple()
        )
        await interaction.response.send_message(embed=embed)

    @playlist.command(name="show", description="Show the tracks in a saved playlist")
    @app_commands.describe(name="Playlist name")
    async def show(self, interaction: discord.Interaction, name: str) -> None:
        tracks = self.bot.storage.load_playlist(interaction.guild_id, name)
        if tracks is None:
            await self._music._send(
                interaction, f"No playlist named **{escape_markdown(name.strip())}**.", ephemeral=True
            )
            return
        embed = discord.Embed(
            title=name.strip()[:256], description=show_description(tracks), colour=discord.Colour.blurple()
        )
        embed.set_footer(text=f"{len(tracks)} tracks")
        await interaction.response.send_message(embed=embed)

    @playlist.command(name="delete", description="Delete a saved playlist")
    @app_commands.describe(name="Playlist name")
    async def delete(self, interaction: discord.Interaction, name: str) -> None:
        shown = escape_markdown(name.strip())
        if self.bot.storage.delete_playlist(interaction.guild_id, name):
            await self._music._send(interaction, f"Deleted **{shown}**.")
        else:
            await self._music._send(interaction, f"No playlist named **{shown}**.", ephemeral=True)

    @load.autocomplete("name")
    @show.autocomplete("name")
    @delete.autocomplete("name")
    async def name_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            names = self.bot.storage.playlist_names(interaction.guild_id, current)
            return [app_commands.Choice(name=n[:100], value=n) for n in names[:25]]
        except Exception:
            log.debug("Playlist autocomplete failed", exc_info=True)
            return []

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        log.error("Command %s failed", interaction.command and interaction.command.name, exc_info=error)
        try:
            await self._music._send(interaction, "Something went wrong.", ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: MusicBot) -> None:
    await bot.add_cog(PlaylistsCog(bot))
