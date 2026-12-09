"""
API operations using aiohttp for the WayPoint Discord bot.
"""
import aiohttp
from datetime import datetime, timedelta
from config import (
    API_ENDPOINTS,
    PLAYER_BRIDGE_URL,
    STEAM_API_KEY,
    STEAM_PLAYER_SUMMARIES_URL,
    STEAM_RESOLVE_VANITY_URL,
)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=10)


class API:
    """Handles all API operations for fetching Apex Legends and Steam data."""

    def __init__(self):
        """Initialize the API instance."""
        self.map_data = {}
        self.ltm_data = {}
        self.server_data = {}
        self.predator_data = {}
        self.predcap_data = {}
        self.matchmaking_server_data = {}
        self.crossplay_server_data = {}
        self.console_server_data = {}
        self.last_fetch = None
        self.last_fetch_success = None
        self.cache_duration = timedelta(seconds=30)
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        """Return a reusable aiohttp ClientSession with a default timeout."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT)
        return self._session

    async def close(self):
        """Close the underlying aiohttp session."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _get_json(self, url, params=None):
        session = await self._get_session()
        try:
            async with session.get(url, params=params) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        except aiohttp.ClientResponseError as error:
            raise ValueError(f"API returned HTTP {error.status}.") from None
        except (aiohttp.ClientError, TimeoutError, ValueError):
            # HTTP exception text and response bodies may contain the authenticated URL.
            raise ValueError("API request failed or returned invalid JSON.") from None
        if not isinstance(data, dict) or "Error" in data:
            raise ValueError("API returned an error or unexpected data.")
        return data

    async def fetch_all_data(self):
        """
        Fetch and update all global API data (predator, map, server).
        Implements basic caching to avoid excessive API calls.
        """
        now = datetime.now()
        if self.last_fetch and (now - self.last_fetch) < self.cache_duration:
            print("⚡ Using cached API data")
            return

        responses = {}
        for key, url in API_ENDPOINTS.items():
            try:
                responses[key] = await self._get_json(url)
            except ValueError as e:
                print(f"❌ Failed to fetch {key}: {e}")

        # Preserve previous non-empty data if a single fetch failed
        if responses.get("map"):
            self.map_data = responses["map"]
            self.ltm_data = self.map_data.get('ltm', {})
        if responses.get("server"):
            self.server_data = responses["server"]
            self.matchmaking_server_data = self.server_data.get('EA_novafusion', {})
            self.crossplay_server_data = self.server_data.get('ApexOauth_Crossplay', {})
            self.console_server_data = self.server_data.get('otherPlatforms', {})
        if responses.get("predator"):
            self.predator_data = responses["predator"]
            self.predcap_data = self.predator_data.get('RP', {})

        if any(responses.values()):
            self.last_fetch_success = now
        self.last_fetch = now
        print(f"✅ API data updated at {now.strftime('%I:%M:%S %p')}")

    async def _fetch_bridge(self, params: dict) -> dict:
        """Query the Mozambique Here /bridge endpoint and validate the payload."""
        data = await self._get_json(PLAYER_BRIDGE_URL, params)
        if not isinstance(data.get("global"), dict):
            raise ValueError("Unexpected response from Apex API.")
        return data

    async def fetch_player_stats(self, apex_uid, platform):
        """
        Fetch player statistics from the API by Apex UID.

        Args:
            apex_uid (str): Apex Legends UID
            platform (str): Gaming platform (PC, PS4, X1)

        Returns:
            dict: Player statistics data
        """
        return await self._fetch_bridge({"uid": apex_uid, "platform": platform})

    async def fetch_player_stats_by_name(self, gamertag, platform):
        """Fetch player statistics directly by gamertag and platform."""
        return await self._fetch_bridge({"player": gamertag, "platform": platform})

    def get_predcap_value(self, platform):
        """
        Get the predator cap value for a specific platform.

        Args:
            platform (str): Gaming platform (PC, PS4, X1)

        Returns:
            int: Predator cap RP value, or 0 if not available
        """
        entry = self.predcap_data.get(platform)
        if isinstance(entry, dict):
            return entry.get('val', 0)
        return 0

    async def get_player_game(self, player_id):
        """Return the visible game, None for idle, or raise if presence is unavailable."""
        player = await self.get_steam_player(player_id)
        if not player or (not player.get("gameid") and player.get("communityvisibilitystate") != 3):
            raise ValueError("Steam game status is unavailable.")
        return player.get("gameid")

    async def _resolve_vanity(self, vanity):
        """Resolve a Steam vanity URL to a SteamID64, or return None."""
        if not STEAM_API_KEY:
            return None
        params = {"key": STEAM_API_KEY, "vanityurl": vanity}
        try:
            data = await self._get_json(STEAM_RESOLVE_VANITY_URL, params)
            response = data.get('response')
            if not isinstance(response, dict):
                raise ValueError("Unexpected response from Steam.")
            return response.get('steamid') if response.get('success') == 1 else None
        except ValueError as e:
            print(f"❌ Failed to resolve vanity URL {vanity}: {e}")
            return None

    async def get_steam_player(self, steam_identifier):
        """Get Steam player summary dict for a SteamID64 or vanity name, or None."""
        if not STEAM_API_KEY:
            return None
        steam_id = steam_identifier
        if not str(steam_identifier).isdigit():
            steam_id = await self._resolve_vanity(steam_identifier)
            if steam_id is None:
                return None

        params = {"key": STEAM_API_KEY, "steamids": steam_id}
        try:
            data = await self._get_json(STEAM_PLAYER_SUMMARIES_URL, params)
            response = data.get('response')
            players = response.get("players") if isinstance(response, dict) else None
            if not isinstance(players, list) or (players and not isinstance(players[0], dict)):
                raise ValueError("Unexpected response from Steam.")
            return players[0] if players else None
        except ValueError as e:
            print(f"❌ Failed to fetch Steam player summary for {steam_id}: {e}")
            return None
