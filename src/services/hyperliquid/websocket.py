"""Hyperliquid WebSocket manager for real-time updates."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import websockets
from websockets.asyncio.client import ClientConnection

from src.config import get_settings
from src.models.trader import TraderPosition
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Type alias for fill callback
FillCallback = Callable[[str, dict[str, Any]], None]


class HyperliquidWebSocket:
    """WebSocket manager for Hyperliquid real-time data."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.ws_url = self.settings.hyperliquid_ws_url
        self._ws: ClientConnection | None = None
        self._subscribed_users: set[str] = set()
        self._fill_callbacks: list[FillCallback] = []
        self._running = False
        self._reconnect_delay = 1.0
        self._max_reconnect_delay = 60.0

    def on_fill(self, callback: FillCallback) -> None:
        """Register a callback for fill events."""
        self._fill_callbacks.append(callback)

    async def connect(self) -> None:
        """Establish WebSocket connection."""
        logger.info("Connecting to Hyperliquid WebSocket", url=self.ws_url)

        try:
            self._ws = await websockets.connect(self.ws_url)
            self._running = True
            self._reconnect_delay = 1.0
            logger.info("WebSocket connected")
        except Exception as e:
            logger.error("Failed to connect to WebSocket", error=str(e))
            raise

    async def disconnect(self) -> None:
        """Close WebSocket connection."""
        self._running = False
        if self._ws:
            await self._ws.close()
            self._ws = None
        self._subscribed_users.clear()
        logger.info("WebSocket disconnected")

    async def subscribe_user_fills(self, address: str) -> None:
        """
        Subscribe to a user's fill events.

        Note: Hyperliquid limits to 10 unique user subscriptions per IP.
        """
        if not self._ws:
            raise RuntimeError("WebSocket not connected")

        if len(self._subscribed_users) >= 10:
            logger.warning("Max user subscriptions reached (10)", address=address)
            return

        if address in self._subscribed_users:
            logger.debug("Already subscribed to user", address=address)
            return

        subscription = {
            "method": "subscribe",
            "subscription": {
                "type": "userFills",
                "user": address,
            },
        }

        await self._ws.send(json.dumps(subscription))
        self._subscribed_users.add(address)
        logger.info("Subscribed to user fills", address=address)

    async def subscribe_user_events(self, address: str) -> None:
        """
        Subscribe to a user's events (fills, funding, liquidations).

        Alternative to userFills - provides more comprehensive updates.
        """
        if not self._ws:
            raise RuntimeError("WebSocket not connected")

        if len(self._subscribed_users) >= 10:
            logger.warning("Max user subscriptions reached (10)", address=address)
            return

        subscription = {
            "method": "subscribe",
            "subscription": {
                "type": "userEvents",
                "user": address,
            },
        }

        await self._ws.send(json.dumps(subscription))
        self._subscribed_users.add(address)
        logger.info("Subscribed to user events", address=address)

    async def unsubscribe_user(self, address: str) -> None:
        """Unsubscribe from a user's updates."""
        if not self._ws or address not in self._subscribed_users:
            return

        unsubscription = {
            "method": "unsubscribe",
            "subscription": {
                "type": "userFills",
                "user": address,
            },
        }

        await self._ws.send(json.dumps(unsubscription))
        self._subscribed_users.discard(address)
        logger.info("Unsubscribed from user", address=address)

    async def subscribe_to_traders(self, addresses: list[str]) -> None:
        """Subscribe to multiple traders' fills."""
        for address in addresses[:10]:  # Limit to 10
            await self.subscribe_user_fills(address)

    async def update_subscriptions(self, new_addresses: list[str]) -> None:
        """Update subscriptions when trader list changes."""
        new_set = set(new_addresses[:10])
        current_set = self._subscribed_users.copy()

        # Unsubscribe from removed traders
        for addr in current_set - new_set:
            await self.unsubscribe_user(addr)

        # Subscribe to new traders
        for addr in new_set - current_set:
            await self.subscribe_user_fills(addr)

    async def listen(self) -> None:
        """
        Main loop to receive and process messages.

        Should be run as an asyncio task.
        """
        while self._running:
            try:
                if not self._ws:
                    await self.connect()
                    # Re-subscribe after reconnect
                    for addr in list(self._subscribed_users):
                        self._subscribed_users.discard(addr)
                        await self.subscribe_user_fills(addr)

                message = await self._ws.recv()
                await self._process_message(message)

            except websockets.ConnectionClosed as e:
                logger.warning("WebSocket connection closed", code=e.code, reason=e.reason)
                self._ws = None
                await self._handle_reconnect()

            except Exception as e:
                logger.error("Error in WebSocket listener", error=str(e))
                await asyncio.sleep(1)

    async def _handle_reconnect(self) -> None:
        """Handle reconnection with exponential backoff."""
        if not self._running:
            return

        logger.info("Attempting reconnect", delay=self._reconnect_delay)
        await asyncio.sleep(self._reconnect_delay)

        self._reconnect_delay = min(self._reconnect_delay * 2, self._max_reconnect_delay)

        try:
            await self.connect()
        except Exception as e:
            logger.error("Reconnect failed", error=str(e))

    async def _process_message(self, raw_message: str | bytes) -> None:
        """Process an incoming WebSocket message."""
        try:
            if isinstance(raw_message, bytes):
                raw_message = raw_message.decode("utf-8")

            data = json.loads(raw_message)

            # Handle different message types
            channel = data.get("channel")

            if channel == "userFills":
                await self._handle_fills(data)
            elif channel == "userEvents":
                await self._handle_events(data)
            elif channel == "subscriptionResponse":
                logger.debug("Subscription confirmed", data=data)
            else:
                logger.debug("Unhandled message type", channel=channel)

        except json.JSONDecodeError as e:
            logger.warning("Failed to parse WebSocket message", error=str(e))

    async def _handle_fills(self, data: dict[str, Any]) -> None:
        """Handle userFills messages."""
        fills = data.get("data", {}).get("fills", [])
        user = data.get("data", {}).get("user", "")

        if not fills:
            return

        for fill in fills:
            logger.info(
                "Fill received",
                user=user,
                coin=fill.get("coin"),
                side=fill.get("side"),
                size=fill.get("sz"),
                price=fill.get("px"),
            )

            # Notify callbacks
            for callback in self._fill_callbacks:
                try:
                    callback(user, fill)
                except Exception as e:
                    logger.error("Fill callback error", error=str(e))

    async def _handle_events(self, data: dict[str, Any]) -> None:
        """Handle userEvents messages."""
        events = data.get("data", {})

        # userEvents can contain fills among other events
        if "fills" in events:
            for fill in events["fills"]:
                user = fill.get("user", "")
                for callback in self._fill_callbacks:
                    try:
                        callback(user, fill)
                    except Exception as e:
                        logger.error("Event callback error", error=str(e))


def parse_fill_to_position(user: str, fill: dict[str, Any]) -> TraderPosition | None:
    """Convert a fill event to a TraderPosition update."""
    try:
        coin = fill.get("coin", "")
        side = fill.get("side", "")  # "B" for buy, "A" for sell
        size = float(fill.get("sz", 0))
        price = float(fill.get("px", 0))
        timestamp = fill.get("time", 0)

        if not coin or not size:
            return None

        # Determine direction based on side and dir field
        direction_str = fill.get("dir", "")
        if "Long" in direction_str:
            direction = "LONG"
        elif "Short" in direction_str or side == "A":
            direction = "SHORT"
        else:
            direction = "LONG" if side == "B" else "SHORT"

        opened_at = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc)

        return TraderPosition(
            trader_address=user,
            asset=coin,
            direction=direction,
            size=size,
            entry_price=price,
            opened_at=opened_at,
        )

    except (ValueError, KeyError, TypeError) as e:
        logger.warning("Failed to parse fill", fill=fill, error=str(e))
        return None
