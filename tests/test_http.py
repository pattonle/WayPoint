import io
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from api import API


def response(payload, status_error=None):
    resp = MagicMock()
    resp.raise_for_status.side_effect = status_error
    resp.json = AsyncMock(return_value=payload)
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    context = MagicMock()
    context.__aenter__.return_value = resp
    return context


class TestHTTP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = API()
        self.session = MagicMock(closed=False)
        self.session.close = AsyncMock()
        self.api._session = self.session
        self.addAsyncCleanup(self.api.close)

    async def test_global_refresh_caches_successes_and_keeps_last_good_data(self):
        maps = {"ltm": {"current": {"map": "Olympus"}}}
        servers = {"EA_novafusion": {"EU": {"Status": "UP"}}}
        endpoints = {"map": "map", "server": "server", "predator": "pred"}
        self.session.get.side_effect = [
            response(maps), response(servers), response({"RP": {"PC": {"val": 21000}}}),
            response({"message": "Unavailable"}, aiohttp.ClientError("503")),
            response(ValueError("invalid JSON")), response({"Error": "rate limited"}),
        ]
        with patch("api.API_ENDPOINTS", endpoints):
            await self.api.fetch_all_data()
            await self.api.fetch_all_data()
            self.assertEqual(self.session.get.call_count, 3)
            self.api.last_fetch -= timedelta(minutes=5)
            await self.api.fetch_all_data()
        self.assertEqual(self.session.get.call_count, 6)
        self.assertEqual(self.api.map_data, maps)
        self.assertEqual(self.api.ltm_data, maps["ltm"])
        self.assertEqual(self.api.matchmaking_server_data, servers["EA_novafusion"])
        self.assertEqual(self.api.get_predcap_value("PC"), 21000)

    async def test_transport_failures_do_not_disclose_authenticated_urls(self):
        url = "https://example.invalid/?auth=test-credential"
        self.session.get.side_effect = aiohttp.ClientError(url)
        output = io.StringIO()
        with redirect_stdout(output), patch("api.API_ENDPOINTS", {"map": url}):
            await self.api.fetch_all_data()
            with self.assertRaises((ValueError, aiohttp.ClientError)) as caught:
                await self.api.fetch_player_stats("uid", "PC")
        self.assertNotIn("test-credential", output.getvalue() + str(caught.exception))

    async def test_bridge_validates_payload_and_sends_player_params(self):
        payload = {"global": {"uid": "123"}}
        self.session.get.side_effect = [response(payload), response({"global": None})]
        self.assertEqual(await self.api.fetch_player_stats_by_name("a & b", "PC"), payload)
        self.assertEqual(self.session.get.call_args.kwargs["params"], {"player": "a & b", "platform": "PC"})
        with self.assertRaises(ValueError):
            await self.api.fetch_player_stats("123", "PC")

    async def test_steam_presence_distinguishes_idle_from_unknown(self):
        player = {"steamid": "123", "communityvisibilitystate": 3}
        with patch("api.STEAM_API_KEY", "test"):
            for payload, expected in (({**player, "gameid": "1172470"}, "1172470"), (player, None)):
                self.session.get.return_value = response({"response": {"players": [payload]}})
                self.assertEqual(await self.api.get_player_game("123"), expected)
            for payload in ({"response": {"players": []}}, {"response": {"players": [
                    {**player, "communityvisibilitystate": 1}]}}, {}, aiohttp.ClientError("offline")):
                self.session.get.return_value = response(payload)
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    await self.api.get_player_game("123")
        with patch("api.STEAM_API_KEY", None), self.assertRaises(ValueError):
            await self.api.get_player_game("123")

    async def test_steam_vanity_resolution_and_private_or_missing_profile(self):
        player = {"steamid": "123", "personaname": "A"}
        self.session.get.side_effect = [
            response({"response": {"success": 1, "steamid": "123"}}),
            response({"response": {"players": [player]}}),
            response({"response": {"success": 42}}), response({"response": {"players": []}}),
        ]
        with patch("api.STEAM_API_KEY", "test"):
            self.assertEqual(await self.api.get_steam_player("alice"), player)
            self.assertEqual(self.session.get.call_args.kwargs["params"]["steamids"], "123")
            self.assertIsNone(await self.api.get_steam_player("missing"))
            self.assertIsNone(await self.api.get_steam_player("456"))
        with patch("api.STEAM_API_KEY", None):
            self.assertIsNone(await self.api.get_steam_player("alice"))
