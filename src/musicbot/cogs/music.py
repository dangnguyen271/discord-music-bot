"""Music slash commands, the now-playing panel lifecycle, and idle disconnects."""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord.utils import escape_markdown

from musicbot.classify import InputKind, classify
from musicbot.models import LoopMode, Track
from musicbot.panel import PanelState, PanelView, build_panel_embed, search_choices
from musicbot.player import VOICE_LOST_MESSAGE, GuildPlayer, PlayerEvent
from musicbot.policy import IdleTracker, VoiceDecision, decide_voice, format_duration, parse_timestamp
from musicbot.resolver import ResolveError

if TYPE_CHECKING:
    from musicbot.bot import MusicBot

log = logging.getLogger(__name__)

PAGE_SIZE = 10
QUEUE_END_FOOTER = "Queue finished — /play to add more"
_NEXT_LOOP = {LoopMode.OFF: LoopMode.TRACK, LoopMode.TRACK: LoopMode.QUEUE, LoopMode.QUEUE: LoopMode.OFF}
VoiceChannel = discord.VoiceChannel | discord.StageChannel


def voice_refusal(decision: VoiceDecision, bot_channel: str | None) -> str | None:
    """SPEC §5 wording for a refused decision; `bot_channel` is the bot channel's mention."""
    if decision is VoiceDecision.REFUSE_NOT_IN_VC:
        return "Join a voice channel first."
    if decision is VoiceDecision.REFUSE_BUSY:
        return f"I'm busy in {bot_channel} — join there."
    if decision is VoiceDecision.REFUSE_WRONG_VC:
        return f"You need to be in {bot_channel} to do that." if bot_channel else "I'm not in a voice channel."
    return None


def _looks_like_url(text: str) -> bool:
    try:
        return classify(text).kind is not InputKind.SEARCH
    except ValueError:
        return True


def track_label(track: Track) -> str:
    title = f"**{escape_markdown(track.title)}**"
    if track.is_live:
        return f"{title} (live)"
    if track.duration is not None:
        return f"{title} ({format_duration(track.duration)})"
    return title


class MusicCog(commands.Cog, name="Music"):
    def __init__(self, bot: MusicBot) -> None:
        self.bot = bot
        self._idle: dict[int, IdleTracker] = {}
        self._panel_embeds: dict[int, discord.Embed] = {}

    async def cog_load(self) -> None:
        self.idle_check.start()

    async def cog_unload(self) -> None:
        self.idle_check.cancel()

    # --- helpers -------------------------------------------------------------

    async def send(self, interaction: discord.Interaction, content: str, *, ephemeral: bool = False) -> None:
        if not interaction.response.is_done():
            await interaction.response.send_message(content, ephemeral=ephemeral)
            return
        if ephemeral and interaction.response.type is discord.InteractionResponseType.deferred_channel_message:
            # The first followup would replace the public "thinking…" message and stay public.
            try:
                await interaction.delete_original_response()
            except discord.HTTPException as e:
                log.debug("Could not delete deferred response: %s", e)
        await interaction.followup.send(content, ephemeral=ephemeral)

    @staticmethod
    def _alone(player: GuildPlayer) -> bool:
        channel = player.voice.channel if player.voice is not None else None
        return channel is not None and not any(not m.bot for m in channel.members)

    @staticmethod
    def _connected(player: GuildPlayer) -> bool:
        return player.voice is not None and player.voice.is_connected()

    def _check_voice(
        self, interaction: discord.Interaction, wants_join: bool
    ) -> tuple[GuildPlayer | None, VoiceDecision | None, VoiceChannel | None, str | None]:
        """The network-free part of the guard: (player, decision, target channel, refusal)."""
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            return None, None, None, "This only works in a server."
        player = self.bot.players.get(guild.id)
        user_ch = member.voice.channel if member.voice is not None else None
        bot_ch = player.voice.channel if self._connected(player) else None
        decision = decide_voice(
            user_ch.id if user_ch else None,
            bot_ch.id if bot_ch else None,
            bot_busy=player.queue.current is not None,
            bot_alone=self._alone(player),
            wants_join=wants_join,
        )
        refusal = voice_refusal(decision, bot_ch.mention if bot_ch else None)
        if refusal is None and decision in (VoiceDecision.JOIN, VoiceDecision.MOVE):
            perms = user_ch.permissions_for(guild.me)
            if not (perms.connect and perms.speak):
                refusal = f"I don't have permission to join/speak in {user_ch.mention}."
        return player, decision, user_ch, refusal

    async def _join(
        self, interaction: discord.Interaction, player: GuildPlayer, decision: VoiceDecision, channel: VoiceChannel
    ) -> bool:
        """Connect or move for JOIN/MOVE; send an ephemeral error and return False on failure."""
        if decision not in (VoiceDecision.JOIN, VoiceDecision.MOVE):
            return True
        try:
            if player.voice is not None and not player.voice.is_connected():
                await player.on_voice_lost()  # stale voice client: reset before rejoining
            stale = interaction.guild.voice_client
            if player.voice is None and stale is not None:
                await stale.disconnect(force=True)  # otherwise channel.connect() says "already connected"
            await player.connect(channel)
        except (discord.ClientException, TimeoutError):
            log.warning("Could not connect to %s in guild %s", channel.id, player.guild_id, exc_info=True)
            await self.send(interaction, f"Couldn't join {channel.mention} — try again.", ephemeral=True)
            return False
        return True

    async def ensure_voice(self, interaction: discord.Interaction, wants_join: bool) -> GuildPlayer | None:
        """Apply the voice-channel rules; send the ephemeral refusal and return None if refused."""
        player, decision, channel, refusal = self._check_voice(interaction, wants_join)
        if refusal is not None:
            await self.send(interaction, refusal, ephemeral=True)
            return None
        if not await self._join(interaction, player, decision, channel):
            return None
        return player

    async def _settings_guard(self, interaction: discord.Interaction) -> GuildPlayer | None:
        """Guild settings: anyone may change them while the bot is not connected."""
        player = self.bot.players.get(interaction.guild_id)
        if not self._connected(player):
            return player
        return await self.ensure_voice(interaction, wants_join=False)

    def _panel_state(self, player: GuildPlayer) -> PanelState | None:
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

    def _panel_embed(self, player: GuildPlayer) -> discord.Embed | None:
        state = self._panel_state(player)
        if state is None:
            return None
        embed = build_panel_embed(state)
        self._panel_embeds[player.guild_id] = embed
        return embed

    def _channel(self, player: GuildPlayer) -> discord.PartialMessageable:
        return self.bot.get_partial_messageable(player.text_channel_id, guild_id=player.guild_id)

    async def _show_panel(self, player: GuildPlayer) -> None:
        """Edit the panel in place, re-posting it if it is gone."""
        embed = self._panel_embed(player)
        if embed is None or player.text_channel_id is None:
            return
        channel = self._channel(player)
        if player.panel_message_id is not None:
            try:
                await channel.get_partial_message(player.panel_message_id).edit(embed=embed, view=PanelView(self))
                return
            except (discord.NotFound, discord.Forbidden):
                player.panel_message_id = None
        try:
            message = await channel.send(embed=embed, view=PanelView(self))
        except (discord.NotFound, discord.Forbidden) as e:
            log.warning("Can't post the panel in channel %s (guild %s): %s", player.text_channel_id, player.guild_id, e)
            player.text_channel_id = None  # stop retrying until the next /play sets a channel
            return
        player.panel_message_id = message.id

    async def _edit_panel(self, player: GuildPlayer, channel_id: int | None, message_id: int | None, **fields) -> None:
        if channel_id is None or message_id is None:
            return
        channel = self.bot.get_partial_messageable(channel_id, guild_id=player.guild_id)
        try:
            await channel.get_partial_message(message_id).edit(**fields)
        except discord.HTTPException as e:
            log.debug("Could not edit panel %s in guild %s: %s", message_id, player.guild_id, e)

    # --- player events -------------------------------------------------------

    async def on_player_event(self, event: PlayerEvent) -> None:
        try:
            await self._handle_event(event)
        except Exception:
            log.exception("Failed to handle %s event in guild %s", event.kind, event.guild_id)

    async def _handle_event(self, event: PlayerEvent) -> None:
        player = self.bot.players.get(event.guild_id)
        if event.kind == "track_start":
            await self._show_panel(player)
        elif event.kind == "track_error":
            if player.text_channel_id is None:
                return
            if event.message == VOICE_LOST_MESSAGE:
                text = VOICE_LOST_MESSAGE
            else:
                title = escape_markdown(event.track.title) if event.track else "that track"
                text = f"Couldn't play **{title}**, skipping"
            await self._channel(player).send(text)
        elif event.kind == "queue_end":
            embed = self._panel_embeds.get(player.guild_id)
            if embed is not None:
                embed = embed.copy().set_footer(text=QUEUE_END_FOOTER)
                await self._edit_panel(player, player.text_channel_id, player.panel_message_id, embed=embed)
        elif event.kind == "disconnected":
            self._idle.pop(player.guild_id, None)
            self._panel_embeds.pop(player.guild_id, None)
            await self._edit_panel(
                player, player.text_channel_id, player.panel_message_id, view=PanelView(self, disabled=True)
            )

    # --- panel buttons -------------------------------------------------------

    async def on_panel_button(self, interaction: discord.Interaction, action: str) -> None:
        player = await self.ensure_voice(interaction, wants_join=False)
        if player is None:
            return
        if action == "stop":
            await interaction.response.edit_message(view=PanelView(self, disabled=True))
            await player.stop()
            return
        if action == "skip":
            if not await player.skip():
                await self.send(interaction, "Nothing is playing.", ephemeral=True)
            else:
                await interaction.response.defer()  # track_start / queue_end update the panel
            return
        if action == "pause" and not (player.pause() or player.resume()):
            await self.send(interaction, "Nothing is playing.", ephemeral=True)
            return
        if action == "loop":
            player.queue.loop = _NEXT_LOOP[player.queue.loop]
        elif action == "shuffle":
            player.queue.shuffle()
        embed = self._panel_embed(player)
        if embed is None:
            await interaction.response.defer()
        else:
            await interaction.response.edit_message(embed=embed, view=PanelView(self))

    # --- commands ------------------------------------------------------------

    async def play_tracks(
        self,
        interaction: discord.Interaction,
        resolve: Callable[[], Awaitable[tuple[list[Track], str]]],
        *,
        play_next: bool,
    ) -> None:
        """Shared /play flow: voice pre-check, defer, join, resolve, enqueue, reply.

        `resolve` returns (tracks, summary); summary is the reply used when several tracks are added.
        It may raise ResolveError.
        """
        player, decision, channel, refusal = self._check_voice(interaction, wants_join=True)
        if refusal is not None:
            await interaction.response.send_message(refusal, ephemeral=True)
            return
        await interaction.response.defer()  # joining and resolving can exceed 3 s
        if not await self._join(interaction, player, decision, channel):
            return
        try:
            tracks, summary = await resolve()
        except ResolveError as e:
            await self.send(interaction, str(e), ephemeral=True)
            return
        if not self._connected(player):
            await self.send(interaction, "I left the voice channel — try /play again.", ephemeral=True)
            return
        if decision is VoiceDecision.JOIN or player.text_channel_id is None:
            player.text_channel_id = interaction.channel_id
            player.panel_message_id = None
        starts_now = player.queue.current is None and (play_next or len(player.queue) == 0)
        added = await player.enqueue(tracks, front=play_next)
        wanted = len(tracks)
        if added == 0:
            await self.send(interaction, f"Queue is full ({player.queue.max_size} tracks).", ephemeral=True)
        elif added < wanted:
            await self.send(interaction, f"Added {added} of {wanted} — queue full")
        elif wanted == 1:
            if starts_now:
                text = f"Now playing {track_label(tracks[0])}"
            else:
                position = 1 if play_next else len(player.queue)
                text = f"Added {track_label(tracks[0])} — position {position}"
            await self.send(interaction, text)
        else:
            await self.send(interaction, summary + (" — starting now" if starts_now else ""))

    @app_commands.command(name="play", description="Play a song or playlist (URL or search)")
    @app_commands.describe(query="URL or search text", play_next="Put it at the front of the queue")
    @app_commands.rename(play_next="next")
    async def play(self, interaction: discord.Interaction, query: str, play_next: bool = False) -> None:
        async def resolve() -> tuple[list[Track], str]:
            result = await self.bot.resolver.resolve(query, interaction.user.id)
            summary = f"Added {escape_markdown(result.label)}"
            if result.total_found > len(result.tracks):
                summary += f" (first {len(result.tracks)} of {result.total_found})"
            return result.tracks, summary

        await self.play_tracks(interaction, resolve, play_next=play_next)

    @play.autocomplete("query")
    async def play_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        text = current.strip()
        try:
            if len(text) < 3 or _looks_like_url(text):
                return []
            return search_choices(await self.bot.ytdl.search(text, limit=5, timeout=2.5))
        except Exception:
            log.debug("Autocomplete search failed for %r", text, exc_info=True)
            return []

    @app_commands.command(name="queue", description="Show the queue")
    async def queue(self, interaction: discord.Interaction, page: app_commands.Range[int, 1] = 1) -> None:
        player = self.bot.players.get(interaction.guild_id)
        q = player.queue
        if q.current is None and len(q) == 0:
            await self.send(interaction, "The queue is empty.", ephemeral=True)
            return
        pages = max(1, math.ceil(len(q) / PAGE_SIZE))
        page = min(page, pages)
        start = (page - 1) * PAGE_SIZE
        lines = []
        if q.current is not None:
            lines += [f"Now playing: {track_label(q.current)}", ""]
        for i, t in enumerate(q.upcoming[start : start + PAGE_SIZE], start + 1):
            lines.append(f"`{i}.` {track_label(t)}")
        if not len(q):
            lines.append("Nothing queued after this track.")
        autoplay = "on" if self.bot.storage.get_settings(player.guild_id).autoplay else "off"
        embed = discord.Embed(title="Queue", description="\n".join(lines)[:4096], colour=discord.Colour.blurple())
        embed.set_footer(
            text=f"Page {page}/{pages} · {len(q)} upcoming · {format_duration(q.total_duration)} total"
            f" · Loop: {q.loop.value} · Autoplay: {autoplay}"
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="skip", description="Skip the current track")
    async def skip(self, interaction: discord.Interaction) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        current = player.queue.current
        if current is None or not await player.skip():
            await self.send(interaction, "Nothing is playing.", ephemeral=True)
            return
        await self.send(interaction, f"Skipped {track_label(current)}")

    @app_commands.command(name="pause", description="Pause playback")
    async def pause(self, interaction: discord.Interaction) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        if not player.pause():
            await self.send(interaction, "Nothing is playing.", ephemeral=True)
            return
        await self.send(interaction, "Paused.")

    @app_commands.command(name="resume", description="Resume playback")
    async def resume(self, interaction: discord.Interaction) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        if not player.resume():
            await self.send(interaction, "Nothing is paused.", ephemeral=True)
            return
        await self.send(interaction, "Resumed.")

    @app_commands.command(name="stop", description="Clear the queue and leave the voice channel")
    async def stop(self, interaction: discord.Interaction) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        # Reply first: disconnecting waits on the gateway and can outlast the 3 s deadline.
        await self.send(interaction, "Stopped and cleared the queue.")
        await player.stop()

    @app_commands.command(name="nowplaying", description="Show the now-playing panel here")
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        player = self.bot.players.get(interaction.guild_id)
        embed = self._panel_embed(player)
        if embed is None:
            await self.send(interaction, "Nothing is playing.", ephemeral=True)
            return
        old_channel, old_message = player.text_channel_id, player.panel_message_id
        await interaction.response.send_message(embed=embed, view=PanelView(self))
        message = await interaction.original_response()
        player.text_channel_id, player.panel_message_id = interaction.channel_id, message.id
        if old_message is not None and old_message != message.id:
            await self._edit_panel(player, old_channel, old_message, view=PanelView(self, disabled=True))

    @app_commands.command(name="volume", description="Set the volume (0–150%)")
    async def volume(self, interaction: discord.Interaction, level: app_commands.Range[int, 0, 150]) -> None:
        if (player := await self._settings_guard(interaction)) is None:
            return
        try:
            player.set_volume(level)
        except ValueError as e:
            await self.send(interaction, str(e), ephemeral=True)
            return
        await self.send(interaction, f"Volume set to {level}%")

    @app_commands.command(name="seek", description="Jump to a position in the current track")
    @app_commands.describe(position='e.g. "1:23", "83" or "1:02:03"')
    async def seek(self, interaction: discord.Interaction, position: str) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        try:
            seconds = parse_timestamp(position)
        except ValueError:
            await self.send(interaction, 'Use a time like "1:23", "83" or "1:02:03".', ephemeral=True)
            return
        try:
            await player.seek(seconds)
        except ValueError as e:
            await self.send(interaction, str(e), ephemeral=True)
            return
        await self.send(interaction, f"Seeked to {format_duration(seconds)}")

    @app_commands.command(name="loop", description="Set the loop mode")
    async def loop(self, interaction: discord.Interaction, mode: Literal["off", "track", "queue"]) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        player.queue.loop = LoopMode(mode)
        await self.send(interaction, f"Loop: {mode}")

    @app_commands.command(name="shuffle", description="Shuffle the upcoming tracks")
    async def shuffle(self, interaction: discord.Interaction) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        if len(player.queue) < 2:
            await self.send(interaction, "Not enough tracks to shuffle.", ephemeral=True)
            return
        player.queue.shuffle()
        await self.send(interaction, f"Shuffled {len(player.queue)} tracks")

    @app_commands.command(name="remove", description="Remove a track from the queue")
    @app_commands.describe(position="Position as shown in /queue")
    async def remove(self, interaction: discord.Interaction, position: app_commands.Range[int, 1]) -> None:
        if (player := await self.ensure_voice(interaction, wants_join=False)) is None:
            return
        try:
            track = player.queue.remove(position)
        except IndexError:
            await self.send(interaction, f"There's no track at position {position}.", ephemeral=True)
            return
        await self.send(interaction, f"Removed {track_label(track)}")

    @app_commands.command(name="autoplay", description="Turn autoplay on or off")
    async def autoplay(self, interaction: discord.Interaction, enabled: bool) -> None:
        if (player := await self._settings_guard(interaction)) is None:
            return
        self.bot.storage.set_autoplay(player.guild_id, enabled)
        await self.send(interaction, f"Autoplay {'on' if enabled else 'off'}")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        log.error("Command %s failed", interaction.command and interaction.command.name, exc_info=error)
        try:
            await self.send(interaction, "Something went wrong.", ephemeral=True)
        except discord.HTTPException:
            pass

    # --- idle & voice state --------------------------------------------------

    @tasks.loop(seconds=15)
    async def idle_check(self) -> None:
        for player in self.bot.players.all():
            try:
                await self._check_idle(player)
            except Exception:
                log.exception("Idle check failed in guild %s", player.guild_id)

    @idle_check.before_loop
    async def _before_idle_check(self) -> None:
        await self.bot.wait_until_ready()

    async def _check_idle(self, player: GuildPlayer) -> None:
        if player.voice is None:
            self._idle.pop(player.guild_id, None)
            return
        tracker = self._idle.get(player.guild_id)
        if tracker is None:
            tracker = self._idle[player.guild_id] = IdleTracker()
        tracker.update(alone=self._alone(player), playing=player.is_playing and not player.is_paused)
        if tracker.should_leave():
            log.info("Leaving voice in guild %s (idle or alone)", player.guild_id)
            self._idle.pop(player.guild_id, None)
            await player.stop()

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if self.bot.user is None or member.id != self.bot.user.id or after.channel is not None:
            return
        try:
            await self.bot.players.get(member.guild.id).on_voice_lost()
        except Exception:
            log.exception("Handling voice loss failed in guild %s", member.guild.id)


async def setup(bot: MusicBot) -> None:
    await bot.add_cog(MusicCog(bot))
