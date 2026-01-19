"""Paradex trading client."""

from datetime import datetime, timezone
from typing import Any

from src.config import get_settings
from src.models.position import PositionSide
from src.models.signal import Signal, SignalType
from src.services.position_manager import PositionManager
from src.services.signal_aggregator import SignalAggregator
from src.utils.logger import get_logger

logger = get_logger(__name__)


class ParadexClient:
    """
    Client for Paradex trading API.

    Uses the paradex-py SDK for actual order execution.
    """

    def __init__(
        self,
        position_manager: PositionManager,
        signal_aggregator: SignalAggregator,
    ) -> None:
        self.settings = get_settings()
        self.position_manager = position_manager
        self.signal_aggregator = signal_aggregator
        self._client: Any = None
        self._initialized = False

    async def initialize(self) -> None:
        """
        Initialize the Paradex client.

        Requires PARADEX_L2_PRIVATE_KEY and PARADEX_L2_ADDRESS in settings.
        """
        if self._initialized:
            return

        if not self.settings.paradex_l2_private_key:
            raise ValueError("PARADEX_L2_PRIVATE_KEY not configured")

        if not self.settings.paradex_l2_address:
            raise ValueError("PARADEX_L2_ADDRESS not configured")

        try:
            # Import paradex-py SDK
            from paradex_py import ParadexSubkey
            from paradex_py.environment import Environment

            env = (
                Environment.TESTNET
                if self.settings.paradex_env.value == "testnet"
                else Environment.MAINNET
            )

            self._client = ParadexSubkey(
                env=env,
                l2_private_key=self.settings.paradex_l2_private_key,
                l2_address=self.settings.paradex_l2_address,
            )

            self._initialized = True
            logger.info(
                "Paradex client initialized",
                env=self.settings.paradex_env.value,
                address=self.settings.paradex_l2_address[:10] + "...",
            )

        except ImportError:
            logger.error("paradex-py not installed. Run: pip install paradex-py")
            raise
        except Exception as e:
            logger.error("Failed to initialize Paradex client", error=str(e))
            raise

    async def close(self) -> None:
        """Clean up resources."""
        if self._client:
            try:
                await self._client.close()
            except Exception:
                pass
        self._initialized = False

    async def get_account_balance(self) -> float:
        """Get account balance in USD."""
        if not self._initialized:
            await self.initialize()

        try:
            account = await self._client.get_account()
            return float(account.get("account_value", 0))
        except Exception as e:
            logger.error("Failed to get account balance", error=str(e))
            return 0.0

    async def get_positions(self) -> list[dict[str, Any]]:
        """Get current open positions."""
        if not self._initialized:
            await self.initialize()

        try:
            positions = await self._client.get_positions()
            return positions if isinstance(positions, list) else []
        except Exception as e:
            logger.error("Failed to get positions", error=str(e))
            return []

    async def get_market_price(self, market: str) -> float:
        """Get current market price."""
        if not self._initialized:
            await self.initialize()

        try:
            bbo = await self._client.get_bbo(market)
            bid = float(bbo.get("bid", 0))
            ask = float(bbo.get("ask", 0))
            if bid > 0 and ask > 0:
                return (bid + ask) / 2
            return 0.0
        except Exception as e:
            logger.error("Failed to get market price", market=market, error=str(e))
            return 0.0

    async def place_market_order(
        self,
        market: str,
        side: str,  # "BUY" or "SELL"
        size: float,
        reduce_only: bool = False,
    ) -> dict[str, Any] | None:
        """
        Place a market order.

        Returns order response or None on failure.
        """
        if not self._initialized:
            await self.initialize()

        try:
            flags = ["REDUCE_ONLY"] if reduce_only else []

            order = await self._client.submit_order(
                market=market,
                side=side,
                type="MARKET",
                size=str(size),
                price="0",  # Market orders don't need price
                flags=flags,
            )

            logger.info(
                "Order placed",
                market=market,
                side=side,
                size=size,
                order_id=order.get("id"),
            )

            return order

        except Exception as e:
            logger.error(
                "Failed to place order",
                market=market,
                side=side,
                size=size,
                error=str(e),
            )
            return None

    async def execute_signal(self, signal: Signal) -> bool:
        """
        Execute a trading signal.

        Returns True if successful.
        """
        try:
            if signal.signal_type == SignalType.CLOSE:
                return await self._execute_close(signal)
            else:
                return await self._execute_open(signal)

        except Exception as e:
            logger.error(
                "Failed to execute signal",
                signal_type=signal.signal_type.value,
                asset=signal.asset,
                error=str(e),
            )
            return False

    async def _execute_open(self, signal: Signal) -> bool:
        """Execute an open signal."""
        market = signal.paradex_market
        asset = signal.asset

        # Check if we already have a position
        if self.position_manager.has_position(market):
            logger.info("Already have position", market=market)
            return False

        # Check limits
        if not self.position_manager.can_open_position():
            logger.warning("Cannot open position (limits reached)")
            return False

        # Get price
        price = await self.get_market_price(market)
        if price <= 0:
            logger.error("Could not get market price", market=market)
            return False

        # Calculate size
        size = self.position_manager.calculate_position_size(price)

        # Determine order side
        order_side = "BUY" if signal.signal_type == SignalType.OPEN_LONG else "SELL"
        position_side = PositionSide.LONG if signal.signal_type == SignalType.OPEN_LONG else PositionSide.SHORT

        # Place order
        order = await self.place_market_order(market, order_side, size)
        if not order:
            return False

        # Wait for fill (in production, should use WebSocket)
        fill_price = float(order.get("avg_fill_price", price))

        # Track position
        self.position_manager.open_position(
            asset=market,
            side=position_side,
            size=size,
            entry_price=fill_price,
            triggering_traders=signal.traders_in_consensus,
        )

        # Mark in signal aggregator
        self.signal_aggregator.mark_our_position_opened(asset)

        logger.info(
            "Position opened",
            market=market,
            side=position_side.value,
            size=size,
            price=fill_price,
        )

        return True

    async def _execute_close(self, signal: Signal) -> bool:
        """Execute a close signal."""
        market = signal.paradex_market
        asset = signal.asset

        # Get our position
        position = self.position_manager.get_position(market)
        if not position:
            logger.info("No position to close", market=market)
            return False

        # Determine close side (opposite of position)
        close_side = "SELL" if position.side == PositionSide.LONG else "BUY"

        # Place close order
        order = await self.place_market_order(
            market=market,
            side=close_side,
            size=position.size,
            reduce_only=True,
        )

        if not order:
            return False

        # Get fill price
        fill_price = float(order.get("avg_fill_price", 0))
        if fill_price <= 0:
            fill_price = await self.get_market_price(market)

        # Close in position manager
        pnl = self.position_manager.close_position(market, fill_price)

        # Mark in signal aggregator
        self.signal_aggregator.mark_our_position_closed(asset)

        logger.info(
            "Position closed",
            market=market,
            exit_price=fill_price,
            pnl=pnl,
        )

        return True
