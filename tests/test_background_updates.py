import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import tasks
from api import API


class TestBackgroundUpdates(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.db, self.api = MagicMock(), AsyncMock(), API()
        self.api.fetch_all_data = AsyncMock()
        self.api.fetch_player_stats = AsyncMock(return_value={"global": {"name": "Ace", "rank": {"rankScore": 5000}}})
        self.enterContext(patch.multiple(tasks, bot=self.bot, db=self.db, api=self.api))
        self.channel = AsyncMock()
        self.message = AsyncMock()

    def configure_channels(self):
        self.bot.get_channel.side_effect = lambda cid: self.channel if cid == 10 else None
        self.channel.fetch_message.side_effect = [
            discord.NotFound(MagicMock(status=404), "deleted"),
            discord.Forbidden(MagicMock(status=403), "inaccessible"), self.message,
        ]

    async def test_stats_reaches_next_player_after_inaccessible_messages(self):
        self.configure_channels()
        self.db.get_all_users.return_value = [
            (i, 1, str(i), "PC", 0, None, msg, ch)
            for i, (msg, ch) in enumerate([(None, None), (21, 99), (22, 10), (23, 10), (24, 10)])
        ]
        await tasks.update_stats_periodically()
        self.api.fetch_player_stats.assert_awaited_once_with("4", "PC")
        self.assertIn("Ace", self.message.edit.await_args.kwargs["embed"].description)

    async def test_status_reaches_next_server_after_inaccessible_messages(self):
        self.configure_channels()
        self.db.get_all_servers.return_value = [(1,), (2, 99, 21), (3, 10, 22), (4, 10, 23), (5, 10, 24)]
        await tasks.update_server_stats_periodically()
        self.message.edit.assert_awaited_once()
        self.assertIn("SERVER STATUS", self.message.edit.await_args.kwargs["embed"].title)

    async def test_closed_owner_dms_do_not_kill_temperature_monitoring(self):
        owner = AsyncMock()
        self.bot.fetch_user = AsyncMock(return_value=owner)
        owner.send.side_effect = [discord.Forbidden(MagicMock(status=403), "DMs closed"), None]
        with patch.object(tasks, "OWNER_DISCORD_ID", 123), \
             patch.object(tasks, "check_cpu_temp", return_value=SimpleNamespace(temperature=82)):
            await tasks.thermal_throttle_check()
            await tasks.thermal_throttle_alert()
        self.assertIn("Daily CPU Temperature", owner.send.await_args_list[0].args[0])
        self.assertIn("URGENT", owner.send.await_args_list[1].args[0])

    async def test_steam_poll_skips_failed_or_unlinked_users_without_clearing_session(self):
        self.db.get_all_users.return_value = [
            (1, 2, "one", "PC", 6000, None, None, None, "111", 6000, None, 1),
            (2, 2, "two", "PC", 0, None, None, None, None),
            (3, 2, "three", "PC", 0, None, None, None, "333"),
        ]
        self.api.get_player_game = AsyncMock(side_effect=[ValueError("status unavailable"), "1172470"])
        await tasks.apex_play_monitor()
        self.db.set_session_end.assert_not_awaited()
        self.assertEqual(self.db.set_session_start.await_args.args[:2], (3, 5000))
