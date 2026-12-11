import asyncio
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from commands import pi_monitor
from database import Database


class TestPiMonitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.db = Database(Path(tmp) / "bot.db")
        await self.db.init()
        self.owner = SimpleNamespace(id=42, send=AsyncMock())
        self.bot = MagicMock()
        self.bot.guilds = [SimpleNamespace(owner_id=self.owner.id)]
        self.bot.get_user.return_value = self.owner
        self.bot.fetch_user = AsyncMock()
        self.enterContext(patch.object(pi_monitor, "OWNER_DISCORD_ID", None))
        self.sensor = self.enterContext(patch.object(pi_monitor, "read_cpu_temp_c", return_value=None))
        self.clock = self.enterContext(patch.object(pi_monitor, "monotonic", return_value=100.0))
        self.cog = pi_monitor.PiMonitor(self.bot, self.db)
        self.addAsyncCleanup(self.cog.cog_unload)
        self.interaction = MagicMock()
        self.reply = self.interaction.response.send_message = AsyncMock()

    async def test_threshold_sequence_and_daily_delivery(self):
        before = datetime(2026, 12, 11, 8, 29)
        report_time = before + timedelta(minutes=1)
        for temp, when, count in [(50, before, 0), (62, report_time, 2), (64, report_time, 2),
                                  (71, report_time, 3), (81.5, report_time, 4), (79, report_time, 4),
                                  (69, report_time, 5), (50, report_time, 5)]:
            await self.cog._evaluate_temp(temp, when)
            self.assertEqual(self.owner.send.await_count, count, f"at {temp}°C")
        self.assertIsNone(self.cog._last_alert_level)
        self.assertEqual([call.args[0] for call in self.owner.send.await_args_list], [
            "🌡️ **Pi Soft-Throttle Notice:** CPU reached **62.0°C** (Pi 3B+ soft throttling starts at 60°C).",
            "🌡️ **Daily Pi Health Report:** CPU temp is **62.0°C** (✅ Normal).",
            "⚠️ **Pi Temp Warning:** CPU reached **71.0°C** (≥ 70°C).",
            "🔥 **CRITICAL Pi Temp Alert:** CPU is at **81.5°C** (hard thermal throttling ≥ 80°C)!",
            "✅ **Pi Cooling Down:** CPU dropped from critical to **69.0°C**.",
        ])
        tomorrow = report_time + timedelta(days=1, hours=3)
        await self.cog._evaluate_temp(70, tomorrow)
        self.assertIn("(⚠️ Warm)", self.owner.send.await_args.args[0])
        await self.cog._evaluate_temp(80, tomorrow + timedelta(days=1))
        self.assertIn("(🔥 Hot)", self.owner.send.await_args.args[0])

    async def test_cooldown_downgrade_and_recovery_boundaries(self):
        before = datetime(2026, 12, 11, 7)
        await self.cog._evaluate_temp(80, before)
        self.clock.return_value += 1799.0
        await self.cog._evaluate_temp(75, before)
        self.assertEqual(self.owner.send.await_count, 1)
        self.clock.return_value += 1
        await self.cog._evaluate_temp(75, before)
        self.assertEqual(self.cog._last_alert_level, "warning")
        self.assertIn("Pi Temp Warning", self.owner.send.await_args.args[0])
        await self.cog._evaluate_temp(80, before)
        await self.cog._evaluate_temp(74.9, before)
        self.assertIn("Cooling Down", self.owner.send.await_args.args[0])
        self.clock.return_value += 1799
        await self.cog._evaluate_temp(73, before)
        await self.cog._evaluate_temp(55, before)
        self.assertEqual(self.owner.send.await_count, 4)
        self.assertEqual(self.cog._last_alert_level, "warning")
        await self.cog._evaluate_temp(54.9, before)
        await self.cog._evaluate_temp(60, before)
        self.assertEqual(self.owner.send.await_count, 5)
        self.assertIn("Soft-Throttle", self.owner.send.await_args.args[0])

    async def test_persistent_switch_manual_check_and_no_duplicate_daily_report(self):
        self.assertTrue(await self.db.is_pi_monitor_enabled())
        await self.cog.check_pi_temp()  # No sensor: no alert, no daily date consumed.
        self.owner.send.assert_not_awaited()
        self.assertIsNone(self.cog._last_daily_date)
        self.sensor.reset_mock()
        self.sensor.return_value = 85.0
        now = datetime(2026, 12, 11, 9)
        await self.cog._evaluate_temp(85.0, now)
        self.assertEqual(self.cog._last_alert_level, "critical")
        self.owner.send.reset_mock()

        # Leave the actual loop waiting for Discord; toggling must not restart it.
        self.bot.wait_until_ready = asyncio.Event().wait
        await self.cog.cog_load()
        task = self.cog.check_pi_temp.get_task()
        await asyncio.sleep(0)
        await self.cog.pi_monitor.callback(self.cog, self.interaction, False)
        reopened = Database(self.db.db_path)
        await reopened.init()
        self.assertFalse(await reopened.is_pi_monitor_enabled())
        self.assertIsNone(self.cog._last_alert_level)
        self.assertEqual(self.cog._last_alert_time, 0.0)
        self.assertEqual(self.cog._last_daily_date, now.date())
        self.reply.assert_awaited_with("🔕 Pi temperature alerts and the daily report are now **off** "
                                       "for this bot in every server. `/pi-temp` still works for manual checks.",
                                       ephemeral=True)
        await self.cog.check_pi_temp()
        self.sensor.assert_not_called()
        self.owner.send.assert_not_awaited()
        await self.cog.pi_temp.callback(self.cog, self.interaction)
        self.reply.assert_awaited_with("🌡️ Raspberry Pi CPU Temperature: **85.0°C** (🔥 Critical)\n"
                                       "Background alerts: **🔕 Off**", ephemeral=True)
        self.owner.send.assert_not_awaited()
        await self.cog.pi_monitor.callback(self.cog, self.interaction, True)
        self.reply.assert_awaited_with("🔔 Pi temperature alerts and the daily report are now **on** for this bot.",
                                       ephemeral=True)
        self.assertTrue(await reopened.is_pi_monitor_enabled())
        with patch.object(pi_monitor, "datetime") as local_clock:
            local_clock.now.return_value = now
            await self.cog.check_pi_temp()
        self.owner.send.assert_awaited_once()
        self.assertIn("CRITICAL", self.owner.send.await_args.args[0])
        self.assertIs(self.cog.check_pi_temp.get_task(), task)
        self.assertTrue(self.cog.check_pi_temp.is_running())
        await self.cog.cog_unload()
        self.assertTrue(task.cancelled())

    async def test_manual_check_without_sensor_and_on_boundaries(self):
        await self.cog.pi_temp.callback(self.cog, self.interaction)
        self.reply.assert_awaited_with("ℹ️ CPU thermal sensor not available on this host "
                                       "(not running on Raspberry Pi Linux).", ephemeral=True)
        for temp, status in [(69.9, "✅ Normal"), (70.0, "⚠️ Warm"), (80.0, "🔥 Critical")]:
            self.sensor.return_value = temp
            await self.cog.pi_temp.callback(self.cog, self.interaction)
            self.reply.assert_awaited_with(f"🌡️ Raspberry Pi CPU Temperature: **{temp:.1f}°C** ({status})\n"
                                           "Background alerts: **🔔 On**", ephemeral=True)

    async def test_distinct_owners_and_failed_dms_do_not_block_other_recipients(self):
        self.bot.guilds = [SimpleNamespace(owner_id=i) for i in [None, 42, 42, 43, 44]]
        blocked = AsyncMock()
        blocked.send.side_effect = discord.Forbidden(MagicMock(status=403), "DMs closed")
        self.bot.get_user.side_effect = lambda id_: blocked if id_ == 42 else None
        self.bot.fetch_user.side_effect = [discord.HTTPException(MagicMock(status=500), "unavailable"), self.owner]
        with self.assertLogs(pi_monitor.__name__, level="WARNING") as logs:
            await self.cog._notify_owners("hot")
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([call.args[0] for call in self.bot.fetch_user.await_args_list], [43, 44])
        blocked.send.assert_awaited_once_with("hot")
        self.owner.send.assert_awaited_once_with("hot")
        with patch.object(pi_monitor, "OWNER_DISCORD_ID", 99):
            self.bot.get_user.side_effect = None
            self.bot.get_user.reset_mock()
            await self.cog._notify_owners("daily")
            self.bot.get_user.assert_called_once_with(99)
            self.owner.send.assert_awaited_with("daily")

    async def test_both_commands_require_existing_admin_role(self):
        for command in (self.cog.pi_temp, self.cog.pi_monitor):
            self.interaction.user.roles = []
            with self.assertRaises(discord.app_commands.MissingRole):
                await command._check_can_run(self.interaction)
            self.interaction.user.roles = [SimpleNamespace(name="Admin")]
            self.assertTrue(await command._check_can_run(self.interaction))
