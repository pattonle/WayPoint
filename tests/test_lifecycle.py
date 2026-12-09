import unittest
import runpy
import asyncio
from contextlib import chdir
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

import main
import tasks


class TestLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_close_cancels_started_jobs_before_closing_http_session(self):
        loops = (tasks.update_stats_periodically, tasks.update_server_stats_periodically,
                 tasks.apex_play_monitor, tasks.map_reminder_monitor, tasks.season_monitor,
                 tasks.thermal_throttle_alert, tasks.thermal_throttle_check)
        bot = main.WayPointBot(command_prefix="!", intents=main.intents)
        ready = asyncio.Event()
        api = AsyncMock()
        async def verify_jobs_finished():
            self.assertTrue(all(loop.get_task().done() for loop in loops))
        api.close.side_effect = verify_jobs_finished
        with patch.object(tasks, "OWNER_DISCORD_ID", 123), patch.object(main, "api", api), \
             patch.object(bot, "wait_until_ready", ready.wait), \
             patch.multiple(tasks, bot=None, db=None, api=None):
            try:
                tasks.setup_tasks(bot, AsyncMock(), api)
                started = [loop.get_task() for loop in loops]
                tasks.setup_tasks(bot, tasks.db, api)
                await asyncio.sleep(0)
                self.assertEqual(started, [loop.get_task() for loop in loops])
                self.assertTrue(all(loop.is_running() for loop in loops))
                await bot.close()
                api.close.assert_awaited_once()
            finally:
                for loop in loops:
                    loop.cancel()
                await asyncio.gather(*started, return_exceptions=True)

    def test_entry_point_configures_log_only_when_run(self):
        with TemporaryDirectory() as tmp, chdir(tmp), \
             patch.object(main.commands.Bot, "run") as run:
            runpy.run_module("main", run_name="__main__")
            run.assert_called_once()
            self.assertTrue(run.call_args.kwargs["log_handler"].baseFilename.endswith("discord.log"))

    async def test_repeated_ready_events_do_not_repeat_startup(self):
        db, api = AsyncMock(), AsyncMock()
        with patch.multiple(main, db=db, api=api), \
             patch.object(main, "setup_all_commands", new_callable=AsyncMock) as register, \
             patch.object(main, "setup_tasks") as start, \
             patch.object(main.bot.tree, "sync", new_callable=AsyncMock) as sync, \
             patch.object(main.bot._connection, "user", MagicMock(name="bot-user")):
            await main.bot.setup_hook()
            await main.on_ready()
            await main.on_ready()
            db.init.assert_awaited_once()
            api.fetch_all_data.assert_awaited_once()
            register.assert_awaited_once_with(main.bot, db, api)
            sync.assert_awaited_once()
            start.assert_called_once_with(main.bot, db, api)

    async def test_join_persists_guild_and_close_releases_clients(self):
        db, api = AsyncMock(), AsyncMock()
        with patch.multiple(main, db=db, api=api), \
             patch.object(main.commands.Bot, "close", new_callable=AsyncMock) as close:
            await main.on_guild_join(MagicMock(id=42))
            db.save_server_config.assert_awaited_once_with(discord_server_id=42)
            await main.bot.close()
            api.close.assert_awaited_once()
            close.assert_awaited_once()
