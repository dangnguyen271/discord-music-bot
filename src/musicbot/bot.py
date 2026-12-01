import functools
import logging

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from musicbot.config import Settings
from musicbot.panel import PanelView
from musicbot.player import PlayerEvent, PlayerManager
from musicbot.resolver import Resolver
from musicbot.spotify import fetch_spotify
from musicbot.storage import Storage
from musicbot.ytdl import YtDlpExtractor, YtdlSource

log = logging.getLogger(__name__)


class MusicBot(commands.Bot):
    storage: Storage
    http_session: aiohttp.ClientSession
    ytdl: YtdlSource
    resolver: Resolver
    players: PlayerManager

    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_contexts=app_commands.AppCommandContext(guild=True, dm_channel=False, private_channel=False),
        )
        self.settings = settings

    async def setup_hook(self) -> None:
        self.storage = Storage(self.settings.db_path)
        self.http_session = aiohttp.ClientSession()
        self.ytdl = YtdlSource(YtDlpExtractor(), self.settings.pot_provider_url)
        self.resolver = Resolver(self.ytdl, functools.partial(fetch_spotify, session=self.http_session))
        self.players = PlayerManager(self.ytdl, self.storage, on_event=self._on_player_event)

        await self.load_extension("musicbot.cogs.music")
        await self.load_extension("musicbot.cogs.playlists")
        self.add_view(PanelView.persistent(self.get_cog("Music")))

        if self.settings.dev_guild_id is not None:
            guild = discord.Object(id=self.settings.dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
        else:
            synced = await self.tree.sync()
        log.info("Synced %d app commands: %s", len(synced), ", ".join(sorted(c.name for c in synced)))

    async def _on_player_event(self, event: PlayerEvent) -> None:
        cog = self.get_cog("Music")
        if cog is not None:
            await cog.on_player_event(event)

    async def close(self) -> None:
        for player in self.players.all() if hasattr(self, "players") else []:
            try:
                await player.stop()
            except Exception:
                log.exception("Failed to stop player in guild %s", player.guild_id)
        if hasattr(self, "http_session"):
            await self.http_session.close()
        if hasattr(self, "storage"):
            self.storage.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (id=%s)", self.user, getattr(self.user, "id", None))
