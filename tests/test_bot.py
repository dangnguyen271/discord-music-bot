import asyncio
import signal

import discord

from musicbot.bot import MusicBot
from musicbot.config import Settings


def make_bot() -> MusicBot:
    return MusicBot(Settings("tok", None, ":memory:", "http://x", "INFO"))


async def test_sigterm_handler_schedules_close_once():
    bot = make_bot()
    calls = []

    async def fake_close():
        calls.append(1)

    bot.close = fake_close
    bot._request_shutdown()
    bot._request_shutdown()
    await bot._shutdown_task
    assert calls == [1]


async def test_close_runs_once_and_stops_players():
    bot = make_bot()
    stopped = []

    class P:
        guild_id = 1

        async def stop(self):
            stopped.append(1)

    class Players:
        def all(self):
            return [P()]

    bot.players = Players()
    await bot.close()
    await bot.close()
    assert stopped == [1]


def test_mentions_disabled():
    assert make_bot().allowed_mentions.everyone is False
    assert make_bot().allowed_mentions.users is False
    assert make_bot().allowed_mentions.roles is False


async def test_setup_hook_registers_sigterm(monkeypatch):
    bot = make_bot()
    registered = {}
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, cb: registered.update({sig: cb}))
    monkeypatch.setattr(bot, "wait_until_ready", asyncio.Event().wait)  # cog loops wait, never run
    try:
        await bot.setup_hook()
    except Exception:
        pass  # later setup (extensions, sync) needs a real connection
    finally:
        await bot.close()  # cancel the loaded cogs' tasks and close the HTTP session
    assert registered[signal.SIGTERM] == bot._request_shutdown


async def test_second_close_waits_for_shutdown_in_progress():
    bot = make_bot()
    release = asyncio.Event()
    stopped = []

    class P:
        guild_id = 1

        async def stop(self):
            await release.wait()
            stopped.append(1)

    class Players:
        def all(self):
            return [P()]

    bot.players = Players()
    first = asyncio.create_task(bot.close())
    await asyncio.sleep(0)
    second = asyncio.create_task(bot.close())
    await asyncio.sleep(0.01)
    assert not second.done()  # must not return while the first shutdown is still running

    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), timeout=1)
    assert stopped == [1]
    assert bot.is_closed()
