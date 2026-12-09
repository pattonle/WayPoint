import unittest
from unittest.mock import AsyncMock, MagicMock

from api import API
import embeds


class TestApiAndEmbeds(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = API()

    async def asyncTearDown(self):
        await self.api.close()

    def test_get_predcap_value(self):
        self.api.predcap_data = {"PC": {"val": 25000}, "X1": {"val": 18000}}
        self.assertEqual(self.api.get_predcap_value("PC"), 25000)
        self.assertEqual(self.api.get_predcap_value("X1"), 18000)
        self.assertEqual(self.api.get_predcap_value("PS4"), 0)

    def test_large_leaderboard_respects_discord_description_limit(self):
        entries = [
            {"display_name": f"Player {n}", "apex_name": "A" * 32, "platform": "PC",
             "rank_label": "Diamond 1", "rp": 15000 - n}
            for n in range(100)
        ]
        embed = embeds.create_leaderboard_embed("Guild", entries, "noon")
        self.assertLessEqual(len(embed.description), 4096)
        self.assertIn("Player 0", embed.description)
        self.assertNotIn("Player 99", embed.description)
        self.assertIn("more", embed.description)

    def test_status_with_many_regions_stays_sendable_and_includes_each_service(self):
        self.api.matchmaking_server_data = {f"region-{n}": {"Status": "UP"} for n in range(30)}
        self.api.crossplay_server_data = {"ASIA": {"Status": "SLOW"}}
        self.api.console_server_data = {"Xbox": {"Status": "DOWN"}}
        embed = embeds.create_server_status_embed("noon", self.api)
        self.assertLessEqual(len(embed.fields), 25)
        status = " ".join(field.value for field in embed.fields)
        for label in ("UP", "SLOW", "DOWN"):
            self.assertIn(label, status)
        self.assertIn("more", " ".join(f.name + f.value for f in embed.fields))

    async def test_fetch_bridge_raises_on_api_error_payload(self):
        mock_resp = AsyncMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = AsyncMock(return_value={"Error": "Player not found"})

        mock_cm = AsyncMock()
        mock_cm.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.get.return_value = mock_cm
        mock_session.closed = False
        mock_session.close = AsyncMock()
        self.api._session = mock_session

        with self.assertRaises(ValueError):
            await self.api.fetch_player_stats_by_name("Nobody", "PC")

    async def test_embeds_handle_empty_global_cache_safely(self):
        player_payload = {
            "global": {
                "name": "TestPlayer",
                "uid": "uid_1",
                "rank": {"rankName": "Diamond", "rankDiv": 3, "rankScore": 12500},
            }
        }
        stats_embed = await embeds.create_player_stats_embed(
            "PC", "uid_1", "11/25/2026 9:55 AM", self.api, player_data=player_payload
        )
        self.assertIn("APEX LEGENDS STATS", stats_embed.title)

        server_embed = embeds.create_server_status_embed("11/25/2026 9:55 AM", self.api)
        self.assertIn("SERVER STATUS", server_embed.title)

        maps_embed = embeds.create_maps_embed(self.api, "11/25/2026 9:55 AM")
        self.assertIn("MAP ROTATION", maps_embed.title)

        lb_embed = embeds.create_leaderboard_embed("Test Guild", [], "11/25/2026 9:55 AM")
        self.assertIn("Leaderboard", lb_embed.title)

        summary_embed = embeds.create_session_summary_embed(
            "TestPlayer", 9000, 9240, "1h 30m", "+160.0 RP/hr", "Diamond 3", source="steam"
        )
        self.assertIn("TestPlayer", summary_embed.title)

        history_embed = embeds.create_history_embed(
            "TestPlayer", [], (0, 0, 0, 0), "11/25/2026 9:55 AM"
        )
        self.assertIn("TestPlayer", history_embed.title)


if __name__ == "__main__":
    unittest.main()
