import io
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from api import API, BADGE_RETRY_DELAY, MAX_BADGE_BYTES
from config import RANK_BADGE_FILES, RANK_BADGE_URL, SEASON_API_URL


def response(payload, status_error=None):
    resp = MagicMock()
    resp.raise_for_status.side_effect = status_error
    resp.json = AsyncMock(return_value=payload)
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    context = MagicMock()
    context.__aenter__.return_value = resp
    return context


def badge_response(body=b"\x89PNG badge", content_type="image/png"):
    resp = MagicMock(content_type=content_type)

    async def chunks(size):
        yield body
    resp.content.iter_chunked = chunks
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

    async def test_season_dates_refresh_keeps_last_good_copy(self):
        payload = {"info": {"ID": 31, "Name": "Cipher"}, "dates": {"Start": 1793728800, "End": 1802196000}}
        self.session.get.side_effect = [response(payload), response({"Error": "down"}), response({"info": {}})]
        season = await self.api.fetch_current_season()
        self.assertEqual(season.title, "Season 31: Cipher")
        self.assertEqual(self.session.get.call_args.args[0], SEASON_API_URL)
        with redirect_stdout(io.StringIO()):
            self.assertIs(await self.api.fetch_current_season(), season)
            self.assertIs(await self.api.fetch_current_season(), season)
        self.assertIs(self.api.current_season, season)

    async def test_rank_badges_are_validated_cached_and_retried_after_cooldown(self):
        def first_attempt(url):
            if url.endswith("/master.png"):
                raise aiohttp.ClientError("unavailable")
            if url.endswith("/gold4.png"):
                return badge_response(content_type="text/html")
            if url.endswith("/diamond4.png"):
                return badge_response(b"x" * (MAX_BADGE_BYTES + 1))
            return badge_response()
        self.session.get.side_effect = first_attempt
        badges = await self.api.fetch_rank_badges()
        self.assertEqual(set(badges), set(RANK_BADGE_FILES) - {"Gold", "Diamond", "Master"})
        self.assertEqual(badges["Platinum"], b"\x89PNG badge")
        self.session.get.assert_any_call(RANK_BADGE_URL.format("platinum4"))
        self.assertEqual(self.session.get.call_count, len(RANK_BADGE_FILES))
        self.assertIs(await self.api.fetch_rank_badges(), badges)
        self.assertEqual(self.session.get.call_count, len(RANK_BADGE_FILES))

        self.session.get.side_effect = lambda url: badge_response()
        self.api._badge_retry_at -= BADGE_RETRY_DELAY
        await self.api.fetch_rank_badges()
        await self.api.fetch_rank_badges()
        self.assertEqual(set(badges), set(RANK_BADGE_FILES))
        self.assertEqual(self.session.get.call_count, len(RANK_BADGE_FILES) + 3)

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
