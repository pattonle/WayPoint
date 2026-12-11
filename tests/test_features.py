import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

import config
import progress
import tasks
from analytics import observed_rp_points, summarize_observed_points, summarize_play_time
from charts import create_rp_chart
from commands import admin_commands, user_commands
from database import Database
from seasons import Season


def reply_text(mock):
    """Collect visible text from a mocked send/edit call, whether plain text or an embed."""
    call = mock.await_args
    parts = [str(arg) for arg in call.args] + [str(call.kwargs.get("content") or "")]
    embed = call.kwargs.get("embed")
    if embed is not None:
        parts += [embed.title or "", embed.description or ""]
        parts += [f"{field.name} {field.value}" for field in embed.fields]
    return "\n".join(parts)


class TestFeatureDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "waypoint.db"))
        await self.db.init()
        await self.db.save_user(1, 2, "uid", "PC", 9000)

    async def test_preferences_defaults_update_validate_and_delete(self):
        defaults = await self.db.get_preferences(1)
        self.assertTrue(all(defaults.values()))
        changed = await self.db.update_preferences(1, public_sessions=False, share_history=False)
        self.assertFalse(changed["public_sessions"])
        self.assertFalse(changed["share_history"])
        self.assertTrue(changed["session_dms"])
        with self.assertRaises(ValueError):
            await self.db.update_preferences(1, typo=True)
        self.assertTrue(await self.db.delete_user(1))
        self.assertEqual(await self.db.get_preferences(1), defaults)
        self.assertEqual(await self.db.get_map_reminders(), [])

    async def test_season_configuration_and_window_queries(self):
        await self.db.save_season(2, "2026-03-01", "Split 2")
        self.assertEqual((await self.db.get_season(2))[:2], ("2026-03-01", "Split 2"))
        self.assertIsNotNone((await self.db.get_season(2))[2])
        first = datetime(2026, 3, 1, 12, tzinfo=config.TIMEZONE_ET)
        await self.db.record_session(1, 2, 9000, 9100, first - timedelta(hours=1), first, "manual")
        await self.db.record_session(1, 2, 9100, 9050, first + timedelta(days=1), first + timedelta(days=1, hours=1))
        await self.db.record_session(1, 2, 9050, 9200, first + timedelta(days=3), first + timedelta(days=3, hours=1))
        sessions = await self.db.get_user_sessions_since(1, "2026-03-02T00:00:00-05:00",
                                                          "2026-03-04T00:00:00-05:00")
        self.assertEqual([row[2] for row in sessions], [-50])

    async def test_session_status_cancel_and_steam_pause_lifecycle(self):
        self.assertIsNone(await self.db.get_active_sessions(99))
        self.assertEqual(await self.db.cancel_active_sessions(99), (False, False))
        self.assertEqual(await self.db.cancel_active_sessions(1), (False, False))
        await self.db.update_user_tracking(1, 9000, "2026-01-01T10:00:00")
        await self.db.set_session_start(1, 9050, "2026-01-01T11:00:00")
        self.assertEqual(await self.db.cancel_active_sessions(1), (True, True))
        self.assertEqual((await self.db.get_active_sessions(1))[5], 1)
        await self.db.set_steam_paused(1, False)
        self.assertEqual((await self.db.get_active_sessions(1))[5], 0)

    async def test_persistent_map_reminder_crud_and_state(self):
        self.assertIsNone(await self.db.get_map_reminder(1))
        self.assertFalse(await self.db.delete_map_reminder(1))
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        self.assertEqual(await self.db.get_map_reminder(1), (2, 3, "Olympus"))
        self.assertEqual(await self.db.get_map_reminders(), [(1, 2, 3, "Olympus")])
        self.assertIsNone(await self.db.get_ranked_map_state())
        await self.db.set_ranked_map_state("World's Edge")
        self.assertEqual(await self.db.get_ranked_map_state(), "World's Edge")
        self.assertTrue(await self.db.delete_map_reminder(1))

    async def test_sqlite_backup_is_private_atomic_and_verifiable(self):
        path = await self.db.create_backup()
        self.assertEqual(path.parent.name, "backups")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.db.verify_latest_backup(), (path, "ok"))
        self.assertEqual(await Database(":memory:").integrity_check(), "ok")
        with self.assertRaises(ValueError):
            await Database(":memory:").create_backup()

    async def test_backup_restore_check_supports_host_paths_with_spaces(self):
        directory = os.path.join(self.tmp.name, "my bot data")
        os.mkdir(directory)
        database = Database(os.path.join(directory, "server.db"))
        await database.init()
        await database.save_user(5, 6, "space-path", "PC")
        path = await database.create_backup()
        self.assertEqual(database.verify_latest_backup(), (path, "ok"))

    def test_backup_verifier_reports_missing_and_corrupt_files(self):
        path, message = self.db.verify_latest_backup()
        self.assertIsNone(path)
        self.assertIn("No local backup", message)
        backups = os.path.join(self.tmp.name, "backups")
        os.mkdir(backups)
        corrupt = os.path.join(backups, "waypoint-20990101-000000-000000.sqlite3")
        with open(corrupt, "wb") as file:
            file.write(b"not sqlite")
        path, message = self.db.verify_latest_backup()
        self.assertEqual(path.name, "waypoint-20990101-000000-000000.sqlite3")
        self.assertNotEqual(message, "ok")


class TestProgressAnalytics(unittest.TestCase):
    def test_observed_samples_do_not_sum_overlapping_session_changes(self):
        start = datetime(2026, 1, 1, tzinfo=config.TIMEZONE_ET)
        sessions = [
            (10000, 10100, 100, start, start + timedelta(hours=2), "manual"),
            (10050, 10200, 150, start + timedelta(hours=1), start + timedelta(hours=3), "steam"),
        ]
        points = observed_rp_points(sessions, start)
        self.assertEqual([rp for _, rp in points], [10000, 10050, 10100, 10200])
        self.assertEqual(summarize_observed_points(points)["change"], 200)

    def test_play_time_merges_overlaps_and_skips_sessions_before_the_split(self):
        since = datetime(2026, 1, 1, tzinfo=config.TIMEZONE_ET)
        sessions = [
            (9000, 9100, 100, since - timedelta(hours=1), since + timedelta(hours=1), "manual"),
            (10000, 10100, 100, since + timedelta(hours=2), since + timedelta(hours=4), "manual"),
            (10050, 10200, 150, since + timedelta(hours=3), since + timedelta(hours=5), "steam"),
            (10200, 10150, -50, since + timedelta(days=1), since + timedelta(days=1, minutes=30), "steam"),
        ]
        self.assertEqual(summarize_play_time(sessions, since), {"sessions": 2, "seconds": 3.5 * 3600, "rp_change": 150})
        self.assertIsNone(summarize_play_time(sessions[:1], since))

    def test_chart_requires_multiple_points_and_draws_rank_badges(self):
        start = datetime(2026, 1, 1, tzinfo=config.TIMEZONE_ET)
        with self.assertRaises(ValueError):
            create_rp_chart([(start, 9000)], "Season")
        points = [(start, 7600), (start + timedelta(days=1), 8300)]
        badge = BytesIO()
        Image.new("RGBA", (64, 64), (255, 0, 255, 255)).save(badge, "PNG")
        plain = Image.open(create_rp_chart(points, "Split"))
        badged = Image.open(create_rp_chart(points, "Split", {"Gold": badge.getvalue(), "Platinum": b"not a png"},
                                            highlight_latest=True))
        self.assertEqual(plain.format, "PNG")
        self.assertGreater(plain.width, plain.height)
        magenta = (255, 0, 255)
        self.assertNotIn(magenta, {colour for _, colour in plain.convert("RGB").getcolors(1 << 20)})
        self.assertIn(magenta, {colour for _, colour in badged.convert("RGB").getcolors(1 << 20)})


class TestFeatureCommands(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "commands.db"))
        await self.db.init()
        await self.db.save_user(1, 2, "uid", "PC", 9000)
        self.api = MagicMock()
        self.api.map_data = {"ranked": {"current": {"map": "World's Edge"}, "next": {"map": "Olympus"}}}
        self.api.last_fetch_success = None
        self.api.current_season = None
        self.api.fetch_all_data = AsyncMock()
        self.api.fetch_player_stats = AsyncMock(return_value=self.rank_payload(9150))
        self.api.fetch_rank_badges = AsyncMock(return_value={})
        self.api.get_predcap_value.return_value = 17500
        self.bot = MagicMock()
        user_commands.bot, user_commands.db, user_commands.api = self.bot, self.db, self.api
        admin_commands.bot, admin_commands.db, admin_commands.api = self.bot, self.db, self.api
        self.i = MagicMock()
        self.i.user = SimpleNamespace(id=1, display_name="Ace")
        self.i.guild = SimpleNamespace(id=2, name="Guild")
        self.i.channel = SimpleNamespace(id=3, mention="<#3>")
        self.i.response.defer = AsyncMock()
        self.i.response.send_message = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.i.app_permissions = SimpleNamespace(send_messages=True, embed_links=True)
        self.i.response.edit_message = AsyncMock()
        self.i.edit_original_response = AsyncMock()

    @staticmethod
    def rank_payload(score, name="Platinum", div=4):
        image = f"https://api.mozambiquehe.re/assets/ranks/{name.lower()}{div}.png"
        return {"global": {"name": "AceTTV", "rank": {"rankName": name, "rankDiv": div, "rankScore": score,
                                                       "rankImg": image}}}

    async def register_session(self, start_days_ago=1, start_rp=9000, end_rp=9150):
        start = datetime.now(config.TIMEZONE_ET) - timedelta(days=start_days_ago)
        await self.db.record_session(1, 2, start_rp, end_rp, start, start + timedelta(hours=1))

    async def test_progress_chart_and_single_sample_fallback(self):
        await self.db.save_season(2, (datetime.now().date() - timedelta(days=10)).isoformat(), "Split 1")
        await self.register_session()
        self.i.user = SimpleNamespace(id=1, display_name="Ace")
        await user_commands.progress.callback(self.i)
        reply = self.i.response.send_message.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        self.assertEqual(reply["file"].filename, "rp-progress.png")
        self.assertIn("Split 1", reply["embed"].title)
        await self.db.update_preferences(1, share_history=False)
        self.i.user.id = 99
        await user_commands.progress.callback(self.i, player=SimpleNamespace(id=1, display_name="Ace"))
        self.assertIn("chosen not to share", self.i.response.send_message.await_args.args[0])

    async def test_progress_with_one_in_season_observation_omits_chart(self):
        since = datetime.combine(
            (datetime.now(config.TIMEZONE_ET) - timedelta(days=1)).date(),
            datetime.min.time(),
            config.TIMEZONE_ET,
        )
        await self.db.save_season(2, since.date().isoformat(), "New split")
        await self.db.record_session(1, 2, 9000, 9050, since - timedelta(hours=1), since + timedelta(hours=1))
        await user_commands.progress.callback(self.i)
        result = self.i.response.send_message.await_args.kwargs
        self.assertIn("New split", result["embed"].title)
        self.assertNotIn("file", result)

    async def test_progress_no_history_and_unregistered_feedback(self):
        await user_commands.progress.callback(self.i)
        reply = self.i.response.send_message.await_args.kwargs
        self.assertIn("No tracked RP sessions", reply["embed"].description)
        self.assertIn("/season", reply["embed"].description)
        self.assertNotIn("file", reply)
        self.i.user.id = 99
        await user_commands.progress.callback(self.i)
        self.assertIn("not registered", self.i.response.send_message.await_args.args[0])

    async def test_weekly_recap_private_and_empty(self):
        await user_commands.recap.callback(self.i)
        self.assertIn("No RP sessions", reply_text(self.i.response.send_message))
        self.assertNotIn("view", self.i.response.send_message.await_args.kwargs)
        await self.register_session()
        await user_commands.recap.callback(self.i)
        result = self.i.response.send_message.await_args.kwargs
        self.assertTrue(result["ephemeral"])
        self.assertIn("+150 RP", reply_text(self.i.response.send_message))
        self.assertIsInstance(result["view"], user_commands.RecapView)

    async def test_rank_goal_set_status_clear_and_date_validation(self):
        deadline = (datetime.now(config.TIMEZONE_ET).date() + timedelta(days=10)).isoformat()
        await user_commands.set_rank_goal.callback(
            self.i, user_commands.app_commands.Choice(name="Diamond", value="Diamond"), deadline
        )
        self.assertIn("Rank goal set", self.i.response.send_message.await_args.args[0])
        goal = await self.db.get_rank_goal(1)
        self.assertEqual(goal[:3], ("Diamond", 12000, 9150))

        await user_commands.rank_goal_status.callback(self.i)
        embed = self.i.response.send_message.await_args.kwargs["embed"]
        self.assertIn("Needed pace", [field.name for field in embed.fields])
        self.assertIn("RP/day", next(field.value for field in embed.fields if field.name == "Needed pace"))

        await user_commands.clear_rank_goal.callback(self.i)
        self.assertIsNone(await self.db.get_rank_goal(1))

        await user_commands.set_rank_goal.callback(
            self.i, user_commands.app_commands.Choice(name="Diamond", value="Diamond"), "not-a-date"
        )
        self.assertIn("YYYY-MM-DD", self.i.response.send_message.await_args.args[0])
        self.assertIsNone(await self.db.get_rank_goal(1))

    async def test_rank_goal_uses_split_end_or_requires_deadline(self):
        now = datetime.now(config.TIMEZONE_ET)
        self.api.current_season = Season(31, "Cipher", now - timedelta(days=10), now + timedelta(days=5),
                                         now + timedelta(days=20))
        await user_commands.set_rank_goal.callback(
            self.i, user_commands.app_commands.Choice(name="Diamond", value="Diamond")
        )
        goal = await self.db.get_rank_goal(1)
        self.assertTrue(goal[3].startswith((now + timedelta(days=5)).astimezone(config.TIMEZONE_ET).date().isoformat()))

        self.api.current_season = None
        await user_commands.clear_rank_goal.callback(self.i)
        await user_commands.set_rank_goal.callback(
            self.i, user_commands.app_commands.Choice(name="Diamond", value="Diamond")
        )
        self.assertIn("Season end is unavailable", self.i.response.send_message.await_args.args[0])
        self.assertIsNone(await self.db.get_rank_goal(1))

    async def test_private_history_export_only_contains_callers_sessions(self):
        await self.register_session()
        await self.db.record_session(
            99, 2, 4000, 4100, datetime.now(config.TIMEZONE_ET) - timedelta(hours=2),
            datetime.now(config.TIMEZONE_ET) - timedelta(hours=1), "manual"
        )
        await user_commands.export_history.callback(self.i)
        result = self.i.response.send_message.await_args.kwargs
        self.assertTrue(result["ephemeral"])
        self.assertEqual(result["file"].filename, "waypoint-rp-history.csv")
        contents = result["file"].fp.getvalue().decode("utf-8-sig")
        self.assertIn("started_at,ended_at,start_rp,end_rp,rp_change,source", contents)
        self.assertIn(",9000,9150,150,manual", contents)
        self.assertNotIn("4000", contents)

        self.i.user.id = 99
        await user_commands.export_history.callback(self.i)
        self.assertIn("Register first", self.i.response.send_message.await_args.args[0])

    async def test_preferences_show_update_and_registration_requirement(self):
        await user_commands.preferences.callback(self.i)
        self.assertIn("Public session posts — ✅ On", reply_text(self.i.response.send_message))
        await user_commands.preferences.callback(self.i, public_sessions=False, leaderboard=False, map_reminders=False)
        stored = await self.db.get_preferences(1)
        self.assertFalse(stored["public_sessions"])
        self.assertFalse(stored["leaderboard_opt_in"])
        self.assertFalse(stored["map_reminders"])
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        await user_commands.preferences.callback(self.i, map_reminders=False)
        self.assertIsNone(await self.db.get_map_reminder(1))
        self.i.user.id = 99
        await user_commands.preferences.callback(self.i, share_history=False)
        self.assertIn("Register first", self.i.response.send_message.await_args.args[0])

    async def test_session_status_and_cancel(self):
        await user_commands.session_status.callback(self.i)
        self.assertIn("Manual /track ⚪ Not running", reply_text(self.i.response.send_message))
        self.i.user.id = 99
        await user_commands.session_status.callback(self.i)
        self.assertIn("Register first", self.i.response.send_message.await_args.args[0])
        self.i.user.id = 1
        await self.db.update_user_tracking(1, 9000, "2026-01-01T10:00:00")
        await user_commands.session_status.callback(self.i)
        self.assertIn("🟢 Started", reply_text(self.i.response.send_message))
        await user_commands.session_cancel.callback(self.i)
        self.assertIn("manual tracking", reply_text(self.i.response.send_message))
        self.assertIn("no RP session", reply_text(self.i.response.send_message))
        await user_commands.session_cancel.callback(self.i)
        self.assertIn("No active tracking", reply_text(self.i.response.send_message))
        await self.db.set_session_start(1, 9000, "2026-01-01T10:00:00")
        await self.db.cancel_active_sessions(1)
        await user_commands.session_status.callback(self.i)
        self.assertIn("Paused until Apex closes", reply_text(self.i.response.send_message))

    async def test_map_reminder_set_status_cancel_and_validation(self):
        await user_commands.map_reminder_set.callback(self.i, "oLyMpUs")
        self.assertEqual(await self.db.get_map_reminder(1), (2, 3, "Olympus"))
        self.assertIn("Olympus", reply_text(self.i.followup.send))
        await user_commands.map_reminder_status.callback(self.i)
        self.assertIn("Olympus", reply_text(self.i.response.send_message))
        self.assertIsInstance(self.i.response.send_message.await_args.kwargs["view"], user_commands.MapReminderView)
        await user_commands.map_reminder_cancel.callback(self.i)
        self.assertIn("cancelled", reply_text(self.i.response.send_message))
        await user_commands.map_reminder_cancel.callback(self.i)
        self.assertIn("no active", reply_text(self.i.response.send_message))
        await user_commands.map_reminder_status.callback(self.i)
        self.assertIn("no active", reply_text(self.i.response.send_message))
        await user_commands.map_reminder_set.callback(self.i, "Unknown")
        self.assertIn("Choose one", self.i.followup.send.await_args.args[0])
        await self.db.update_preferences(1, map_reminders=False)
        await user_commands.map_reminder_set.callback(self.i, "Olympus")
        self.assertIn("disabled", self.i.followup.send.await_args.args[0])
        self.i.user.id = 99
        await user_commands.map_reminder_set.callback(self.i, "Olympus")
        self.assertIn("Register first", self.i.followup.send.await_args.args[0])

    async def test_map_reminder_handles_unavailable_rotation_and_defers_api_call(self):
        self.api.map_data = {"ranked": []}
        await user_commands.map_reminder_set.callback(self.i, "Olympus")
        self.i.response.defer.assert_awaited()
        self.assertIn("rotation unavailable", self.i.followup.send.await_args.args[0])

    async def test_leaderboard_excludes_players_who_opt_out(self):
        await self.db.save_user(2, 2, "visible", "PC", 9000)
        await self.db.update_preferences(1, leaderboard_opt_in=False)
        self.api.fetch_player_stats = AsyncMock(return_value={
            "global": {"name": "Visible", "rank": {"rankScore": 9100, "rankName": "Gold"}}
        })
        self.i.guild.get_member = MagicMock(return_value=None)
        await user_commands.leaderboard.callback(self.i)
        description = self.i.followup.send.await_args.kwargs["embed"].description
        self.assertIn("User 2", description)
        self.assertNotIn("Ace", description)
        self.api.fetch_player_stats.assert_awaited_once_with("visible", "PC")

    async def test_admin_season_doctor_and_backup_commands(self):
        await admin_commands.season.callback(self.i, "not-a-date")
        self.assertIn("ISO date", self.i.response.send_message.await_args.args[0])
        await admin_commands.season.callback(self.i, "2099-01-01")
        self.assertIn("future", self.i.response.send_message.await_args.args[0])
        await admin_commands.season.callback(self.i, "2026-01-01", "Split 1")
        self.assertEqual((await self.db.get_season(2))[:2], ("2026-01-01", "Split 1"))
        self.assertIn("Automatic dates take over", reply_text(self.i.response.send_message))
        await self.db.save_server_config(2, apex_server_channel_id=13, sessions_channel_id=14)
        self.bot.get_channel.return_value = None
        await admin_commands.doctor.callback(self.i)
        fields = {field.name: field.value for field in self.i.followup.send.await_args.kwargs["embed"].fields}
        self.assertIsInstance(self.i.followup.send.await_args.kwargs["view"], admin_commands.DoctorView)
        self.assertIn("Apex API data", fields)
        self.assertIn("Unavailable", fields["Season dates"])
        self.assertIn("Status feed · server 2", fields)
        self.assertIn("not cached", fields["Status feed · server 2"])
        await admin_commands.backup_check.callback(self.i)
        self.assertIn("No local backup", reply_text(self.i.response.send_message))
        await admin_commands.backup_database.callback(self.i)
        self.assertIn("not uploaded", reply_text(self.i.followup.send))
        await admin_commands.backup_check.callback(self.i)
        self.assertIn("passed SQLite", reply_text(self.i.response.send_message))


    @staticmethod
    def button(view, label):
        return next(item for item in view.children if item.label == label)

    async def test_buttons_reject_other_members_and_disable_on_timeout(self):
        view = user_commands.QuickActionsView(1)
        stranger = MagicMock()
        stranger.user = SimpleNamespace(id=2)
        stranger.response.send_message = AsyncMock()
        self.assertFalse(await view.interaction_check(stranger))
        self.assertIn("belong to someone else", stranger.response.send_message.await_args.args[0])
        self.assertTrue(await view.interaction_check(self.i))
        self.assertIs(view.interaction, self.i)
        await view.on_timeout()
        self.assertTrue(all(item.disabled for item in view.children))
        self.i.edit_original_response.assert_awaited_once_with(view=view)
        self.i.edit_original_response.side_effect = discord.HTTPException(MagicMock(status=404), "expired")
        await view.on_timeout()

    async def test_preference_buttons_toggle_and_rerender(self):
        await user_commands.preferences.callback(self.i)
        view = self.i.response.send_message.await_args.kwargs["view"]
        self.assertIs(view.interaction, self.i)
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        await self.button(view, "Map reminders").callback(self.i)
        self.assertFalse((await self.db.get_preferences(1))["map_reminders"])
        self.assertIsNone(await self.db.get_map_reminder(1))
        self.assertIn("Map reminders — ❌ Off", reply_text(self.i.response.edit_message))
        self.assertEqual(self.button(view, "Map reminders").style, discord.ButtonStyle.secondary)
        await self.button(view, "Map reminders").callback(self.i)
        self.assertTrue((await self.db.get_preferences(1))["map_reminders"])

    async def test_progress_period_buttons_switch_window_and_recheck_access(self):
        await self.db.save_season(2, (datetime.now().date() - timedelta(days=60)).isoformat(), "Split 2")
        await self.register_session(start_days_ago=40, start_rp=8000, end_rp=8500)
        await self.register_session(start_days_ago=2, start_rp=8500, end_rp=8700)
        await user_commands.progress.callback(self.i)
        view = self.i.response.send_message.await_args.kwargs["view"]
        self.assertEqual([item.label for item in view.children],
                         ["Split 2", "30 days", "7 days", "Post live summary here"])
        self.assertTrue(self.button(view, "Split 2").disabled)
        await self.button(view, "7 days").callback(self.i)
        edit = self.i.response.edit_message.await_args.kwargs
        self.assertIn("last 7 days", edit["embed"].title)
        self.assertEqual(edit["attachments"][0].filename, "rp-progress.png")
        self.assertTrue(self.button(view, "7 days").disabled)
        self.assertFalse(self.button(view, "Split 2").disabled)
        await self.db.save_user(5, 2, "friend", "PC", 9000)
        viewer = SimpleNamespace(id=5, display_name="Friend")
        self.i.user = viewer
        await user_commands.progress.callback(self.i, player=SimpleNamespace(id=1, display_name="Ace"))
        view = self.i.response.send_message.await_args.kwargs["view"]
        self.assertNotIn("Post live summary here", [item.label for item in view.children])
        await self.db.update_preferences(1, share_history=False)
        await self.button(view, "30 days").callback(self.i)
        self.assertIn("chosen not to share", self.i.response.edit_message.await_args.kwargs["content"])
        self.assertIsNone(self.i.response.edit_message.await_args.kwargs["view"])

    async def test_recap_graph_button_opens_weekly_progress_view(self):
        await self.register_session(start_days_ago=3, start_rp=9000, end_rp=9100)
        await self.register_session(start_days_ago=1, start_rp=9100, end_rp=9300)
        await user_commands.recap.callback(self.i)
        recap_view = self.i.response.send_message.await_args.kwargs["view"]
        await recap_view.graph.callback(self.i)
        edit = self.i.response.edit_message.await_args.kwargs
        self.assertIn("last 7 days", edit["embed"].title)
        self.assertIsInstance(edit["view"], user_commands.ProgressView)
        self.assertEqual(edit["view"].period, "7d")
        self.assertTrue(recap_view.is_finished())

    async def test_session_buttons_toggle_refresh_and_confirm_discard(self):
        self.api.fetch_player_stats = AsyncMock(return_value={"global": {"rank": {"rankName": "Gold", "rankScore": 9000}}})
        controls = user_commands.SessionControlsView()
        self.assertIsNone(controls.timeout)
        self.assertTrue(all(item.custom_id.startswith("waypoint:session:") for item in controls.children))
        await controls.discard.callback(self.i)
        self.assertIn("No active tracking", reply_text(self.i.response.send_message))
        await controls.toggle.callback(self.i)
        self.i.response.defer.assert_awaited_with(ephemeral=True, thinking=True)
        self.assertIn("Tracking started", reply_text(self.i.followup.send))
        self.assertIsInstance(self.i.followup.send.await_args.kwargs["view"], user_commands.SessionControlsView)
        await controls.refresh.callback(self.i)
        self.assertIn("🟢 Started", reply_text(self.i.response.edit_message))
        await controls.discard.callback(self.i)
        confirm = self.i.response.send_message.await_args.kwargs["view"]
        await confirm.keep.callback(self.i)
        self.assertIsNotNone((await self.db.get_active_sessions(1))[0])
        await controls.discard.callback(self.i)
        await self.i.response.send_message.await_args.kwargs["view"].confirm.callback(self.i)
        self.assertIn("no RP session was recorded", reply_text(self.i.response.edit_message))
        self.assertIsNone((await self.db.get_active_sessions(1))[0])
        await controls.toggle.callback(self.i)
        self.api.fetch_player_stats.return_value = {"global": {"rank": {"rankName": "Gold", "rankScore": 9080}}}
        await controls.toggle.callback(self.i)
        self.assertIn("Tracking ended", self.i.followup.send.await_args.kwargs["content"])
        self.assertIsInstance(self.i.followup.send.await_args.kwargs["view"], user_commands.QuickActionsView)
        self.assertEqual((await self.db.get_user_sessions(1))[0][2], 80)
        self.i.user.id = 99
        for name in ("discard", "refresh"):
            await getattr(controls, name).callback(self.i)
            self.assertIn("Register first", reply_text(self.i.response.send_message))

    async def test_quick_action_buttons_open_private_panels(self):
        await user_commands.profile.callback(self.i)
        view = self.i.response.send_message.await_args.kwargs["view"]
        self.assertEqual([item.label for item in view.children], ["Progress", "Session", "Preferences"])
        await self.button(view, "Progress").callback(self.i)
        self.assertIsInstance(self.i.response.send_message.await_args.kwargs["view"], user_commands.ProgressView)
        await self.button(view, "Session").callback(self.i)
        self.assertIsInstance(self.i.response.send_message.await_args.kwargs["view"], user_commands.SessionControlsView)
        await self.button(view, "Preferences").callback(self.i)
        self.assertIsInstance(self.i.response.send_message.await_args.kwargs["view"], user_commands.PreferencesView)
        await self.register_session()
        await user_commands.history.callback(self.i, player=SimpleNamespace(id=1, display_name="Ace"))
        history_view = self.i.response.send_message.await_args.kwargs["view"]
        self.assertEqual([item.label for item in history_view.children], ["Progress"])
        self.i.user.id = 99
        await self.button(view, "Session").callback(self.i)
        self.assertIn("Register first", reply_text(self.i.response.send_message))
        await self.button(view, "Preferences").callback(self.i)
        self.assertIn("Register first", reply_text(self.i.response.send_message))

    async def test_maps_remind_button_and_reminder_cancel_button(self):
        self.api.ltm_data = {}
        await user_commands.maps.callback(self.i)
        view = self.i.followup.send.await_args.kwargs["view"]
        self.assertIsInstance(view, user_commands.MapReminderButtonView)
        self.assertEqual(view.children[0].label, "Remind me: Olympus")
        await view.children[0].callback(self.i)
        self.i.response.defer.assert_awaited_with(ephemeral=True, thinking=True)
        self.assertEqual(await self.db.get_map_reminder(1), (2, 3, "Olympus"))
        reminder_view = self.i.followup.send.await_args.kwargs["view"]
        await reminder_view.cancel.callback(self.i)
        self.assertIsNone(await self.db.get_map_reminder(1))
        self.assertIn("cancelled", reply_text(self.i.response.edit_message))
        await view.on_timeout()
        self.assertTrue(view.children[0].disabled)
        self.i.edit_original_response.assert_awaited_with(view=view)
        self.i.guild = None
        await user_commands.maps.callback(self.i)
        self.assertNotIn("view", self.i.followup.send.await_args.kwargs)
        embed, error = await user_commands.set_map_reminder(self.i, "Olympus")
        self.assertIsNone(embed)
        self.assertIn("inside a server", error)

    async def test_doctor_buttons_rerun_backup_and_verify_in_place(self):
        await admin_commands.doctor.callback(self.i)
        view = self.i.followup.send.await_args.kwargs["view"]
        self.assertIn("⚠️", reply_text(self.i.followup.send))
        await view.verify.callback(self.i)
        self.assertIn("No local backup exists", self.i.edit_original_response.await_args.kwargs["embed"].description)
        await view.backup.callback(self.i)
        self.assertIn("Local backup created", self.i.edit_original_response.await_args.kwargs["embed"].description)
        await view.verify.callback(self.i)
        embed = self.i.edit_original_response.await_args.kwargs["embed"]
        self.assertIn("passed SQLite", embed.description)
        self.assertEqual({f.name: f.value for f in embed.fields}["Latest local backup"], "✅ OK")
        await view.rerun.callback(self.i)
        self.assertIsNone(self.i.edit_original_response.await_args.kwargs["embed"].description)
        with patch.object(self.db, "create_backup", AsyncMock(side_effect=OSError("read-only"))):
            await view.backup.callback(self.i)
        self.assertIn("Could not create", self.i.edit_original_response.await_args.kwargs["embed"].description)

    def live_channel(self, *message_ids):
        channel = MagicMock()
        channel.id, channel.mention = 3, "<#3>"
        channel.send = AsyncMock(side_effect=[SimpleNamespace(id=message_id) for message_id in message_ids])
        message = channel.get_partial_message.return_value
        message.edit, message.delete = AsyncMock(), AsyncMock()
        self.i.channel = channel
        self.bot.get_partial_messageable.return_value = channel
        self.bot.get_guild.return_value.get_member.side_effect = lambda member_id: SimpleNamespace(
            id=member_id, display_name=f"Player {member_id}"
        )
        return channel, message

    def post(self, channel):
        return progress.post_progress_panel(
            self.bot, self.db, self.api, self.i.user, 2, channel, progress.ProgressPanelView(self.bot, self.db)
        )

    def detect_season(self):
        now = datetime.now(timezone.utc)
        self.api.current_season = Season(31, "Cipher", now - timedelta(days=40), now - timedelta(days=5),
                                         now + timedelta(days=50))
        return self.api.current_season.ranked_window(now)

    async def test_live_summary_shows_rank_and_split_and_redraws_after_session(self):
        window = self.detect_season()
        await self.register_session()
        channel, message = self.live_channel(100, 101)
        await user_commands.progress.callback(self.i)
        self.assertIn("Season 31: Cipher · Split 2", reply_text(self.i.response.send_message))
        self.assertIn("Ends", reply_text(self.i.response.send_message))
        view = self.i.response.send_message.await_args.kwargs["view"]
        await self.button(view, "Post live summary here").callback(self.i)
        self.i.response.defer.assert_awaited_with()
        posted = channel.send.await_args.kwargs
        self.assertEqual(posted["file"].filename, "rp-progress.png")
        self.assertIsInstance(posted["view"], progress.ProgressPanelView)
        embed = posted["embed"]
        self.assertEqual(embed.footer.text, progress.PANEL_FOOTER)
        self.assertEqual(embed.author.name, "AceTTV · PC")
        self.assertEqual(embed.thumbnail.url, "https://api.mozambiquehe.re/assets/ranks/platinum4.png")
        self.assertEqual({f.name: f.value for f in embed.fields}, {
            "🏆 Rank": "Platinum IV",
            "🌟 Ranked points": "9,150 RP",
            "🎯 RP to Diamond": "2,850 RP",
            "📈 Season 31: Cipher · Split 2": "9,000 → 9,150 RP (+150)",
            "⛰️ Peak": "9,150 RP",
            "🎮 Played": "1 session · 1h",
            "⚡ Avg RP/hour": "+150.0 RP/hr",
            "Ends": embed.fields[-1].value,
        })
        self.api.fetch_rank_badges.assert_awaited()
        self.assertIn("Live summary posted in <#3>", self.i.followup.send.await_args.args[0])
        self.assertEqual(await self.db.get_progress_panel(1), (2, 3, 100, window.key, "Platinum|4|9150"))
        await self.button(view, "Post live summary here").callback(self.i)
        self.assertEqual((await self.db.get_progress_panel(1))[2], 101)
        channel.get_partial_message.assert_called_with(100)
        message.delete.assert_awaited_once()

        controls = user_commands.SessionControlsView()
        await controls.toggle.callback(self.i)
        self.api.fetch_player_stats.return_value = self.rank_payload(9300)
        await controls.toggle.callback(self.i)
        channel.get_partial_message.assert_called_with(101)
        edit = message.edit.await_args.kwargs
        self.assertIsInstance(edit["view"], progress.ProgressPanelView)
        self.assertEqual(edit["attachments"][0].filename, "rp-progress.png")
        fields = {f.name: f.value for f in edit["embed"].fields}
        self.assertEqual(fields["📈 Season 31: Cipher · Split 2"], "9,000 → 9,300 RP (+300)")
        self.assertEqual(fields["🎮 Played"][:10], "2 sessions")
        self.assertEqual((await self.db.get_progress_panel(1))[4], "Platinum|4|9300")

        message.edit.side_effect = discord.NotFound(MagicMock(status=404), "deleted")
        self.assertFalse(await progress.refresh_progress_panel(self.bot, self.db, self.api, 1))
        self.assertIsNone(await self.db.get_progress_panel(1))

    async def test_live_summary_redraws_only_when_the_live_rank_changes(self):
        channel, message = self.live_channel(100)
        self.api.fetch_player_stats.side_effect = ValueError("Apex API unavailable")
        await self.post(channel)
        embed = channel.send.await_args.kwargs["embed"]
        self.assertIn("Live rank is unavailable", embed.description)
        self.assertIsNone(embed.thumbnail.url)
        self.assertIsNone((await self.db.get_progress_panel(1))[4])
        with redirect_stdout(StringIO()):
            await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
        message.edit.assert_not_awaited()

        self.api.fetch_player_stats.side_effect = None
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
        message.edit.assert_awaited_once()
        self.assertEqual(self.api.fetch_player_stats.await_count, 3)
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
        message.edit.assert_awaited_once()

        self.api.fetch_player_stats.return_value = self.rank_payload(16100, "Master", 0)
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api)
        message.edit.assert_awaited_once()
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
        self.assertEqual(message.edit.await_count, 2)
        embed = message.edit.await_args.kwargs["embed"]
        fields = {f.name: f.value for f in embed.fields}
        self.assertEqual(fields["🏆 Rank"], "Master")
        self.assertEqual(fields["🎯 RP to Predator"], "1,400 RP")
        self.assertEqual(embed.thumbnail.url, "https://api.mozambiquehe.re/assets/ranks/master0.png")
        self.assertEqual((await self.db.get_progress_panel(1))[4], "Master|0|16100")

    async def test_minute_loop_adopts_old_stats_messages_and_survives_a_failing_panel(self):
        channel, message = self.live_channel(100)
        await self.db.save_user(5, 2, "friend", "PC", 9000)
        await self.post(channel)
        await self.db.update_user_stats_message(1, 50, 3)
        await self.db.update_user_stats_message(5, 51, 3)

        async def player_stats(uid, platform):
            if uid == "uid":
                raise RuntimeError("unexpected payload")
            return self.rank_payload(9000)
        self.api.fetch_player_stats = AsyncMock(side_effect=player_stats)
        with patch.multiple(tasks, bot=self.bot, db=self.db, api=self.api), redirect_stdout(StringIO()) as output:
            await tasks.update_stats_periodically.coro()
        self.api.fetch_all_data.assert_awaited_once()
        self.assertIn("Failed to check the live summary for 1", output.getvalue())
        channel.get_partial_message.assert_any_call(50)
        message.delete.assert_awaited_once()
        self.assertEqual((await self.db.get_progress_panel(1))[2], 100)
        self.assertEqual(await self.db.get_progress_panel(5), (2, 3, 51, None, "Platinum|4|9000"))
        channel.get_partial_message.assert_called_with(51)
        self.assertIsInstance(message.edit.await_args.kwargs["view"], progress.ProgressPanelView)
        self.assertIn("Player 5", message.edit.await_args.kwargs["embed"].title)
        for discord_id in (1, 5):
            self.assertEqual((await self.db.get_user(discord_id))[6:8], (None, None))

    async def test_live_summary_follows_owner_privacy_removal_and_unregister(self):
        channel, message = self.live_channel(100, 101, 102)
        await self.post(channel)
        panel_view = progress.ProgressPanelView(self.bot, self.db)
        self.assertIsNone(panel_view.timeout)
        self.i.message = SimpleNamespace(id=100)
        self.i.user = SimpleNamespace(id=5, display_name="Friend")
        await panel_view.remove.callback(self.i)
        self.assertIn("Only the player", self.i.response.send_message.await_args.args[0])
        self.assertIsNotNone(await self.db.get_progress_panel(1))
        self.i.user = SimpleNamespace(id=1, display_name="Ace")
        await panel_view.remove.callback(self.i)
        self.assertIn("removed", self.i.followup.send.await_args.args[0])
        self.assertIsNone(await self.db.get_progress_panel(1))

        await self.register_session()
        await self.post(channel)
        await user_commands.preferences.callback(self.i, share_history=False)
        edit = message.edit.await_args.kwargs
        self.assertEqual(edit["attachments"], [])
        self.assertIn(progress.HISTORY_HIDDEN_NOTE, edit["embed"].description)
        self.assertEqual([f.name for f in edit["embed"].fields], ["🏆 Rank", "🌟 Ranked points", "🎯 RP to Diamond"])
        self.assertEqual((await self.db.get_progress_panel(1))[3], progress.HIDDEN_HISTORY)
        self.assertIn(progress.HISTORY_HIDDEN_NOTE, await self.post(channel))
        self.assertIsNone(channel.send.await_args.kwargs["file"])
        await user_commands.preferences.callback(self.i)
        preference_view = self.i.response.send_message.await_args.kwargs["view"]
        await self.button(preference_view, "Share history").callback(self.i)
        self.assertEqual(message.edit.await_args.kwargs["attachments"][0].filename, "rp-progress.png")
        self.assertIsNone((await self.db.get_progress_panel(1))[3])

        await user_commands.ConfirmUnregisterView(1).confirm.callback(self.i)
        self.assertIsNone(await self.db.get_progress_panel(1))
        self.assertEqual(message.delete.await_count, 3)
        self.assertIn("Register first", await self.post(channel))
        await self.db.save_user(1, 2, "uid", "PC", 9000)
        channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "missing access")
        self.assertIn("can't post here", await self.post(channel))

    async def test_live_summary_is_never_orphaned_by_races_or_failed_updates(self):
        self.addCleanup(progress._panel_locks.clear)
        channel, message = self.live_channel(100, 101, 102)
        await asyncio.gather(self.post(channel), self.post(channel))
        self.assertEqual((await self.db.get_progress_panel(1))[2], 101)
        channel.get_partial_message.assert_called_once_with(100)

        message.delete.side_effect = discord.HTTPException(MagicMock(status=500), "unavailable")
        self.assertIn("couldn't remove your previous", await self.post(channel))
        channel.get_partial_message.assert_called_with(102)
        self.assertEqual((await self.db.get_progress_panel(1))[2], 101)
        message.edit.side_effect = discord.HTTPException(MagicMock(status=500), "unavailable")
        with redirect_stdout(StringIO()):
            await user_commands.preferences.callback(self.i, share_history=False)
        self.assertEqual(self.i.followup.send.await_args.args[0], user_commands.LIVE_PANEL_HIDE_RETRY_NOTE)
        self.i.message = SimpleNamespace(id=101)
        await progress.ProgressPanelView(self.bot, self.db).remove.callback(self.i)
        self.assertIn("couldn't delete", self.i.followup.send.await_args.args[0])
        message.edit.side_effect = None
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api)
        self.assertEqual((await self.db.get_progress_panel(1))[3], progress.HIDDEN_HISTORY)

        await user_commands.ConfirmUnregisterView(1).confirm.callback(self.i)
        self.assertEqual(self.i.followup.send.await_args.args[0], user_commands.LIVE_PANEL_DELETE_RETRY_NOTE)
        self.assertIsNotNone(await self.db.get_progress_panel(1))
        message.delete.side_effect = None
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api)
        self.assertIsNone(await self.db.get_progress_panel(1))

        thread = MagicMock(spec=discord.Thread)
        self.assertIn("threads", await progress.post_progress_panel(
            self.bot, self.db, self.api, self.i.user, 2, thread, progress.ProgressPanelView(self.bot, self.db)
        ))

    async def test_live_summary_the_bot_can_no_longer_reach_is_dropped_not_retried_forever(self):
        channel, message = self.live_channel(100)
        await self.db.save_progress_panel(1, 2, 3, 50, progress.LEGACY_PANEL)
        message.delete.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Access")
        with redirect_stdout(StringIO()):
            self.assertIn("Live summary posted", await self.post(channel))
        self.assertEqual((await self.db.get_progress_panel(1))[2], 100)

        message.edit.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Permissions")
        message.delete.side_effect = None
        self.api.fetch_player_stats.return_value = self.rank_payload(9200)
        with redirect_stdout(StringIO()):
            await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
            await progress.refresh_changed_progress_panels(self.bot, self.db, self.api, check_rank=True)
        self.assertEqual(message.delete.await_count, 2)
        self.assertIsNone(await self.db.get_progress_panel(1))

    async def test_new_split_or_season_override_redraws_live_charts(self):
        channel, message = self.live_channel()
        await self.db.save_progress_panel(1, 2, 3, 100, "previous split")
        window = self.detect_season()
        self.api.fetch_current_season = AsyncMock()
        with patch.multiple(tasks, bot=self.bot, db=self.db, api=self.api):
            await tasks.season_monitor.coro()
        self.api.fetch_current_season.assert_awaited_once()
        message.edit.assert_awaited_once()
        self.assertEqual((await self.db.get_progress_panel(1))[3], window.key)
        await progress.refresh_changed_progress_panels(self.bot, self.db, self.api)
        message.edit.assert_awaited_once()

        today = datetime.now(config.TIMEZONE_ET).date().isoformat()
        await admin_commands.season.callback(self.i, today, "Ranked reset")
        self.assertEqual(message.edit.await_count, 2)
        self.assertIn("Ranked reset", (await self.db.get_progress_panel(1))[3])
        await admin_commands.season.callback(self.i)
        self.assertIsNone(await self.db.get_season(2))
        self.assertIn("Using automatic season dates", reply_text(self.i.response.send_message))
        self.assertIn("Season 31: Cipher · Split 2", reply_text(self.i.response.send_message))
        self.assertEqual((await self.db.get_progress_panel(1))[3], window.key)
        self.api.current_season = None
        await admin_commands.season.callback(self.i)
        self.assertIn("Already using automatic", reply_text(self.i.response.send_message))
        self.assertIn("unavailable", reply_text(self.i.response.send_message))

class TestMapReminderTask(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "map.db"))
        await self.db.init()
        await self.db.save_user(1, 2, "uid", "PC")
        self.bot = MagicMock()
        self.channel = MagicMock()
        self.channel.send = AsyncMock()
        self.bot.get_channel.return_value = self.channel
        self.api = MagicMock()
        self.api.fetch_all_data = AsyncMock()
        self.api.map_data = {"ranked": {"current": {"map": "World's Edge"}}}
        self.enterContext(patch.multiple(tasks, bot=self.bot, db=self.db, api=self.api))

    async def test_first_poll_initializes_map_without_false_alert(self):
        await self.db.save_map_reminder(1, 2, 3, "World's Edge")
        await tasks.map_reminder_monitor.coro()
        self.channel.send.assert_not_awaited()
        self.assertEqual(await self.db.get_ranked_map_state(), "World's Edge")
        self.assertIsNotNone(await self.db.get_map_reminder(1))

    async def test_transition_delivers_once_and_removes_reminder(self):
        await self.db.set_ranked_map_state("World's Edge")
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        self.api.map_data["ranked"]["current"]["map"] = "Olympus"
        await tasks.map_reminder_monitor.coro()
        self.channel.send.assert_awaited_once()
        self.assertIn("<@1>", self.channel.send.await_args.args[0])
        self.assertEqual(await self.db.get_map_reminder(1), None)

    async def test_failed_delivery_retries_and_opt_out_cancels(self):
        await self.db.set_ranked_map_state("World's Edge")
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        self.api.map_data["ranked"]["current"]["map"] = "Olympus"
        self.channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "no access")
        await tasks.map_reminder_monitor.coro()
        self.assertEqual(await self.db.get_ranked_map_state(), "World's Edge")
        self.assertIsNotNone(await self.db.get_map_reminder(1))
        self.channel.send.side_effect = None
        await tasks.map_reminder_monitor.coro()
        self.assertIsNone(await self.db.get_map_reminder(1))
        await self.db.save_map_reminder(1, 2, 3, "Broken Moon")
        await self.db.update_preferences(1, map_reminders=False)
        self.assertIsNone(await self.db.get_map_reminder(1))

    async def test_missing_map_data_does_not_consume_reminders(self):
        await self.db.save_map_reminder(1, 2, 3, "Olympus")
        self.api.map_data = {"ranked": {}}
        await tasks.map_reminder_monitor.coro()
        self.assertIsNone(await self.db.get_ranked_map_state())
        self.assertIsNotNone(await self.db.get_map_reminder(1))


class TestPreferenceAwareSteamTracking(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "steam.db"))
        await self.db.init()
        await self.db.save_user(1, 2, "uid", "PC", 9000)
        await self.db.update_user_steam_id(1, "123")
        await self.db.save_server_config(2, sessions_channel_id=3)
        await self.db.set_session_start(1, 9000, "2026-01-01T10:00:00")
        self.api = MagicMock()
        self.api.get_player_game = AsyncMock(return_value=None)
        self.api.fetch_player_stats = AsyncMock(return_value={
            "global": {"name": "Ace", "rank": {"rankName": "Gold", "rankScore": 9100}}
        })
        self.api.fetch_rank_badges = AsyncMock(return_value={})
        self.bot = MagicMock()
        self.feed = MagicMock()
        self.feed.send = AsyncMock()
        self.bot.get_channel.return_value = self.feed
        self.player = MagicMock(display_name="Ace")
        self.player.send = AsyncMock()
        self.bot.fetch_user = AsyncMock(return_value=self.player)
        self.enterContext(patch.multiple(tasks, bot=self.bot, db=self.db, api=self.api))

    async def test_player_preferences_control_public_feed_and_session_dm(self):
        await self.db.update_preferences(1, public_sessions=False, session_dms=False)
        await tasks.apex_play_monitor.coro()
        self.feed.send.assert_not_awaited()
        self.player.send.assert_not_awaited()
        self.assertEqual(len(await self.db.get_user_sessions(1)), 1)

    async def test_steam_session_redraws_live_summary(self):
        self.api.current_season = None
        await self.db.save_progress_panel(1, 2, 3, 100, None)
        self.bot.get_guild.return_value.get_member.return_value = SimpleNamespace(id=1, display_name="Ace")
        panel_channel = self.bot.get_partial_messageable.return_value
        message = panel_channel.get_partial_message.return_value
        message.edit = AsyncMock()
        await tasks.apex_play_monitor.coro()
        self.bot.get_partial_messageable.assert_called_with(3, guild_id=2)
        panel_channel.get_partial_message.assert_called_with(100)
        message.edit.assert_awaited_once()

    async def test_cancelled_steam_session_stays_paused_until_game_exits(self):
        await self.db.set_steam_paused(1, True)
        self.api.get_player_game.side_effect = ["1172470", None]
        await tasks.apex_play_monitor.coro()
        self.assertEqual((await self.db.get_active_sessions(1))[5], 1)
        await tasks.apex_play_monitor.coro()
        self.assertEqual((await self.db.get_active_sessions(1))[5], 0)
        self.api.fetch_player_stats.assert_not_awaited()

