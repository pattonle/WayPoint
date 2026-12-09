import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import progress
from api import API
from commands import admin_commands as admin, user_commands as user
from database import Database


class TestInteractions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(os.path.join(tmp.name, "bot.db"))
        await self.db.init()
        self.bot = MagicMock()
        self.api = API()
        self.api.fetch_all_data = AsyncMock()
        self.payload = {"global": {"uid": 777, "name": "Ace",
                                   "rank": {"rankScore": 9100, "rankName": "Platinum", "rankDiv": 4}}}
        self.api.fetch_player_stats = AsyncMock(return_value=self.payload)
        self.api.fetch_player_stats_by_name = AsyncMock(return_value=self.payload)
        self.api.fetch_rank_badges = AsyncMock(return_value={})
        self.api.get_steam_player = AsyncMock(return_value={"steamid": "123", "personaname": "Ace", "avatar": "https://example.org/a"})
        for module in (admin, user):
            self.enterContext(patch.multiple(module, bot=self.bot, db=self.db, api=self.api))
        self.channel = AsyncMock(id=42, mention="<#42>")
        self.channel.send.return_value.id = 99
        self.bot.get_channel.return_value = self.channel
        self.i = MagicMock()
        self.i.user = SimpleNamespace(id=1, display_name="Alice")
        self.i.guild.id = 2
        self.i.guild.name = "Guild"
        self.i.response, self.i.followup = AsyncMock(), AsyncMock()
        self.i.channel = self.channel
        self.pc = discord.app_commands.Choice(name="PC", value="PC")

    async def register(self):
        await user.register_user.callback(self.i, "Ace", self.pc)

    async def test_registration_profile_and_removal(self):
        await self.register()
        self.assertEqual((await self.db.get_user(1))[1:5], (2, "777", "PC", 9100))
        await user.profile.callback(self.i)
        fields = {f.name: f.value for f in self.i.response.send_message.await_args.kwargs["embed"].fields}
        self.assertEqual(fields["Apex UID"], "`777`")
        self.assertIn("Inactive", fields["Manual /track"])
        await user.unregister_user.callback(self.i)
        self.assertIsNotNone(await self.db.get_user(1))
        confirm = self.i.response.send_message.await_args.kwargs["view"]
        await confirm.keep.callback(self.i)
        self.assertIn("still registered", self.i.response.edit_message.await_args.kwargs["embed"].description)
        self.assertIsNotNone(await self.db.get_user(1))
        await user.unregister_user.callback(self.i)
        await self.i.response.send_message.await_args.kwargs["view"].confirm.callback(self.i)
        self.assertIsNone(await self.db.get_user(1))
        self.assertIn("removed", self.i.response.edit_message.await_args.kwargs["embed"].title)
        await user.unregister_user.callback(self.i)
        self.assertIn("not currently registered", self.i.response.send_message.await_args.args[0])

    async def test_null_uid_is_not_a_valid_registration(self):
        self.api.fetch_player_stats_by_name.return_value = {"global": {"uid": None}}
        await self.register()
        self.assertIsNone(await self.db.get_user(1))
        self.assertIn("Failed to register", self.i.followup.send.await_args.args[0])

    async def test_stats_posts_live_summary_but_friend_lookup_stays_private(self):
        await self.register()
        old_panel = self.bot.get_partial_messageable.return_value.get_partial_message.return_value
        old_panel.delete = AsyncMock()
        await user.stats.callback(self.i)
        self.i.response.defer.assert_awaited_with(ephemeral=True, thinking=True)
        posted = self.channel.send.await_args.kwargs
        self.assertIsInstance(posted["view"], progress.ProgressPanelView)
        self.assertEqual({f.name: f.value for f in posted["embed"].fields}["🏆 Rank"], "Platinum IV")
        self.assertIn("Live summary posted in <#42>", self.i.followup.send.await_args.args[0])
        self.assertEqual(await self.db.get_progress_panel(1), (2, 42, 99, None, "Platinum|4|9100"))
        await user.stats.callback(self.i)
        self.bot.get_partial_messageable.assert_called_with(42, guild_id=2)
        old_panel.delete.assert_awaited_once()
        self.assertEqual(self.channel.send.await_count, 2)

        self.i.user = SimpleNamespace(id=3, display_name="Bob")
        await user.stats.callback(self.i, player=SimpleNamespace(id=1, display_name="Alice"))
        reply = self.i.followup.send.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        self.assertNotIn("file", reply)
        self.assertEqual(reply["embed"].author.name, "Ace · PC")
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_stats_adopts_old_stats_message_even_without_permission_to_post(self):
        await self.register()
        await self.db.update_user_stats_message(1, 33, 42)
        self.channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "forbidden")
        await user.stats.callback(self.i)
        self.assertIn("can't post here", self.i.followup.send.await_args.args[0])
        self.assertEqual(await self.db.get_progress_panel(1), (2, 42, 33, progress.LEGACY_PANEL, None))
        self.assertEqual((await self.db.get_user(1))[6:8], (None, None))

    async def test_lookup_reuses_player_payload_and_reports_api_errors(self):
        await user.lookup.callback(self.i, "Ace", self.pc)
        self.assertIn("Ace", self.i.followup.send.await_args.kwargs["embed"].description)
        self.api.fetch_player_stats.assert_not_awaited()
        self.api.fetch_player_stats_by_name.side_effect = ValueError("unavailable")
        await user.lookup.callback(self.i, "Ace", self.pc)
        self.assertTrue(self.i.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("Could not find stats", self.i.followup.send.await_args.args[0])

    async def test_maps_formats_current_and_next_rotation(self):
        self.api.map_data = {"ranked": {"current": {"map": "A", "remainingMins": 90}, "next": {"map": "B"}}}
        self.api.ltm_data = {"current": {"map": "C", "eventName": "Control", "remainingMins": 5}}
        await user.maps.callback(self.i)
        fields = self.i.followup.send.await_args.kwargs["embed"].fields
        self.assertIn("1.5h (90m)", fields[0].value)
        self.assertIn("`B`", fields[0].value)
        self.assertIn("`Control` on `C`", fields[2].value)

    async def test_leaderboard_orders_live_and_cached_entries_for_this_guild(self):
        await user.leaderboard.callback(self.i)
        self.assertIn("No registered players", self.i.followup.send.await_args.kwargs["embed"].description)
        await self.register()
        await self.db.save_user(3, 2, "second", "PS4", 11000)
        await self.db.save_user(4, 5, "other guild", "PC", 14000)
        self.i.guild.get_member.side_effect = lambda uid: self.i.user if uid == 1 else None
        self.api.fetch_player_stats.side_effect = [self.payload, ValueError("offline")]
        await user.leaderboard.callback(self.i)
        desc = self.i.followup.send.await_args.kwargs["embed"].description
        self.assertLess(desc.index("User 3"), desc.index("Alice"))
        self.assertIn("Cached", desc)
        self.assertNotIn("other guild", desc)

    async def test_history_includes_signed_change_and_session_source(self):
        await self.register()
        await self.db.record_session(1, 2, 9100, 9000, "2026-01-01T10:00", "2026-01-01T12:00", "manual")
        await user.history.callback(self.i)
        recent = self.i.response.send_message.await_args.kwargs["embed"].fields[-1].value
        for detail in ("-100 RP", "2h", "Manual"):
            self.assertIn(detail, recent)

    async def test_tracking_resets_bad_timestamp_but_preserves_session_on_api_failure(self):
        await self.register()
        await self.db.update_user_tracking(1, 9000, "invalid")
        self.api.fetch_player_stats.side_effect = ValueError("offline")
        await user.track.callback(self.i)
        self.assertEqual((await self.db.get_user(1))[5], "invalid")
        self.api.fetch_player_stats.side_effect = None
        await user.track.callback(self.i)
        self.assertIsNone((await self.db.get_user(1))[5])
        self.assertEqual(await self.db.get_user_sessions(1), [])
        self.assertIn("reset", self.i.followup.send.await_args.args[0])

    async def test_steam_link_profile_and_unavailable_lookup(self):
        await self.register()
        await user.getsteam.callback(self.i)
        self.assertIn("No Steam ID", self.i.response.send_message.await_args.args[0])
        await user.setsteam.callback(self.i, "alias")
        self.assertEqual((await self.db.get_user(1))[8], "123")
        await user.getsteam.callback(self.i)
        embed = self.i.followup.send.await_args.kwargs["embed"]
        self.assertIn("profiles/123", embed.description)
        self.assertEqual(embed.thumbnail.url, "https://example.org/a")
        self.api.get_steam_player.return_value = None
        await user.setsteam.callback(self.i, "unknown")
        self.assertEqual((await self.db.get_user(1))[8], "123")
        await user.getsteam.callback(self.i)
        self.assertIn("could not be fetched", self.i.followup.send.await_args.args[0])

    async def test_unregistered_commands_give_private_feedback(self):
        for command, args, deferred in (
            (user.profile, (), False), (user.stats, (), False), (user.history, (), False),
            (user.track, (), True), (user.getsteam, (), False), (user.setsteam, ("alias",), True),
        ):
            with self.subTest(command=command.name):
                reply = self.i.followup.send if deferred else self.i.response.send_message
                reply.reset_mock()
                await command.callback(self.i, *args)
                reply.assert_awaited_once()
                self.assertIn("not registered", reply.await_args.args[0])
                self.assertTrue(reply.await_args.kwargs["ephemeral"])

    async def test_admin_channels_save_and_refresh_the_status_message(self):
        await admin.sessions_channel.callback(self.i)
        await admin.apex_status.callback(self.i)
        self.assertEqual(await self.db.get_server(2), (2, 42, 99, 42))
        self.channel.fetch_message.return_value.id = 99
        await admin.apex_status.callback(self.i)
        self.channel.fetch_message.return_value.edit.assert_awaited_once()
        self.channel.fetch_message.side_effect = discord.NotFound(MagicMock(status=404), "missing")
        self.channel.send.return_value.id = 100
        await admin.apex_status.callback(self.i)
        self.assertEqual(await self.db.get_server(2), (2, 42, 100, 42))

    async def test_failed_channel_change_keeps_working_status_destination(self):
        await self.db.save_server_config(2, 11, 22)
        self.channel.fetch_message.side_effect = discord.NotFound(MagicMock(status=404), "wrong channel")
        self.channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "forbidden")
        await admin.apex_status.callback(self.i)
        self.assertEqual((await self.db.get_server(2))[1:3], (11, 22))
        self.assertTrue(self.i.followup.send.await_args.kwargs["ephemeral"])
