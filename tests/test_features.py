import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

import config
import tasks
from analytics import observed_rp_points, summarize_observed_points
from charts import create_rp_chart
from commands import admin_commands, user_commands
from database import Database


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
        self.assertEqual(await self.db.get_season(2), ("2026-03-01", "Split 2"))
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

    def test_chart_requires_multiple_points_and_produces_png(self):
        start = datetime(2026, 1, 1, tzinfo=config.TIMEZONE_ET)
        with self.assertRaises(ValueError):
            create_rp_chart([(start, 9000)], "Season")
        image_bytes = create_rp_chart([(start, 9000), (start + timedelta(days=1), 9250)], "Split")
        image = Image.open(image_bytes)
        self.assertEqual(image.format, "PNG")
        self.assertGreater(image.width, image.height)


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
        self.api.fetch_all_data = AsyncMock()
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
        self.assertEqual(await self.db.get_season(2), ("2026-01-01", "Split 1"))
        await self.db.save_server_config(2, apex_server_channel_id=13, sessions_channel_id=14)
        self.bot.get_channel.return_value = None
        await admin_commands.doctor.callback(self.i)
        fields = {field.name: field.value for field in self.i.followup.send.await_args.kwargs["embed"].fields}
        self.assertIsInstance(self.i.followup.send.await_args.kwargs["view"], admin_commands.DoctorView)
        self.assertIn("Apex API data", fields)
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
        self.assertEqual([item.label for item in view.children], ["Split 2", "30 days", "7 days"])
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

    async def test_cancelled_steam_session_stays_paused_until_game_exits(self):
        await self.db.set_steam_paused(1, True)
        self.api.get_player_game.side_effect = ["1172470", None]
        await tasks.apex_play_monitor.coro()
        self.assertEqual((await self.db.get_active_sessions(1))[5], 1)
        await tasks.apex_play_monitor.coro()
        self.assertEqual((await self.db.get_active_sessions(1))[5], 0)
        self.api.fetch_player_stats.assert_not_awaited()

