"""Hyperliquid REST API client."""

from datetime import datetime
from typing import Any

import aiohttp

from src.config import get_settings
from src.models.trader import TraderPosition
from src.utils.logger import get_logger

logger = get_logger(__name__)


class HyperliquidClient:
    """Client for Hyperliquid REST API (info endpoints only)."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.api_url = self.settings.hyperliquid_api_url
        self.stats_url = self.settings.hyperliquid_stats_url
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get or create aiohttp session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Close the client session."""
        if self._session and not self._session.closed:
            await self._session.close()

    async def _post_info(self, payload: dict[str, Any]) -> Any:
        """Make a POST request to the info endpoint."""
        session = await self._get_session()
        url = f"{self.api_url}/info"

        async with session.post(url, json=payload) as response:
            response.raise_for_status()
            return await response.json()

    async def get_leaderboard(self) -> list[dict[str, Any]]:
        """
        Fetch the leaderboard from stats server.

        Returns list of trader entries with PnL, volume, etc.
        """
        session = await self._get_session()
        url = f"{self.stats_url}/leaderboard"

        logger.info("Fetching leaderboard", url=url)

        async with session.get(url) as response:
            response.raise_for_status()
            data = await response.json()

        logger.info("Leaderboard fetched", count=len(data) if isinstance(data, list) else "N/A")
        return data if isinstance(data, list) else []

    async def get_user_state(self, address: str) -> dict[str, Any]:
        """
        Get a user's clearinghouse state (positions, margin, etc.).

        This is a public endpoint - no auth required.
        """
        payload = {
            "type": "clearinghouseState",
            "user": address,
        }

        logger.debug("Fetching user state", address=address)
        return await self._post_info(payload)

    async def get_user_positions(self, address: str) -> list[TraderPosition]:
        """
        Get a user's current perpetual positions.

        Returns list of TraderPosition objects.
        """
        state = await self.get_user_state(address)
        positions: list[TraderPosition] = []

        asset_positions = state.get("assetPositions", [])
        for ap in asset_positions:
            pos = ap.get("position", {})
            size = float(pos.get("szi", 0))

            if size == 0:
                continue

            direction = "LONG" if size > 0 else "SHORT"
            positions.append(
                TraderPosition(
                    trader_address=address,
                    asset=pos.get("coin", ""),
                    direction=direction,
                    size=abs(size),
                    entry_price=float(pos.get("entryPx", 0)),
                    opened_at=datetime.now(),  # API doesn't provide open time
                )
            )

        logger.debug("Fetched positions", address=address, count=len(positions))
        return positions

    async def get_user_fills(
        self,
        address: str,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Get a user's recent fills/trades.

        Args:
            address: User's Ethereum address
            start_time: Start timestamp in milliseconds (optional)
            end_time: End timestamp in milliseconds (optional)

        Returns list of fill objects.
        """
        if start_time or end_time:
            payload: dict[str, Any] = {
                "type": "userFillsByTime",
                "user": address,
            }
            if start_time:
                payload["startTime"] = start_time
            if end_time:
                payload["endTime"] = end_time
        else:
            payload = {
                "type": "userFills",
                "user": address,
            }

        logger.debug("Fetching user fills", address=address)
        return await self._post_info(payload)

    async def get_all_mids(self) -> dict[str, str]:
        """
        Get mid prices for all assets.

        Returns dict mapping asset symbol to mid price.
        """
        payload = {"type": "allMids"}
        return await self._post_info(payload)

    async def get_meta(self) -> dict[str, Any]:
        """Get exchange metadata (asset info, etc.)."""
        payload = {"type": "meta"}
        return await self._post_info(payload)
