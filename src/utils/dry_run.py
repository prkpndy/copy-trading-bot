"""Dry run executor for simulating trades."""

from datetime import datetime, timezone
from typing import Protocol

import aiohttp

from src.config import get_settings
from src.models.position import PositionSide
from src.models.signal import Signal, SignalType
from src.services.position_manager import PositionManager
from src.services.signal_aggregator import SignalAggregator
from src.utils.logger import get_logger

logger = get_logger(__name__)


class Executor(Protocol):
    """Protocol for trade executors."""

    async def execute_signal(self, signal: Signal) -> bool:
        """Execute a trading signal. Returns True if successful."""
        ...

    async def close(self) -> None:
        """Clean up resources."""
        ...


class DryRunExecutor:
    """
    Simulates trade execution without placing real orders.

    Fetches real prices from Paradex to simulate realistic execution.
    """

    def __init__(
        self,
        position_manager: PositionManager,
        signal_aggregator: SignalAggregator,
    ) -> None:
        self.settings = get_settings()
        self.position_manager = position_manager
        self.signal_aggregator = signal_aggregator
        self._session: aiohttp.ClientSession | None = None

        # Price cache
        self._price_cache: dict[str, tuple[float, datetime]] = {}
        self._cache_ttl_seconds = 10

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Clean up resources."""
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_price(self, market: str) -> float:
        """
        Get current price for a market.

        Uses Paradex API to fetch real prices.
        """
        # Check cache
        if market in self._price_cache:
            price, cached_at = self._price_cache[market]
            age = (datetime.now(timezone.utc) - cached_at).total_seconds()
            if age < self._cache_ttl_seconds:
                return price

        # Fetch from Paradex
        try:
            session = await self._get_session()
            url = f"{self.settings.paradex_api_url}/v1/markets/summary"

            async with session.get(url, params={"market": market}) as response:
                if response.status == 200:
                    data = await response.json()
                    # Parse price from response
                    if isinstance(data, dict) and "results" in data:
                        for result in data["results"]:
                            if result.get("symbol") == market:
                                price = float(result.get("mark_price", 0))
                                if price > 0:
                                    self._price_cache[market] = (price, datetime.now(timezone.utc))
                                    return price

            # Fallback: try BBO endpoint
            url = f"{self.settings.paradex_api_url}/v1/bbo/{market}"
            async with session.get(url) as response:
                if response.status == 200:
                    data = await response.json()
                    bid = float(data.get("bid", 0))
                    ask = float(data.get("ask", 0))
                    if bid > 0 and ask > 0:
                        price = (bid + ask) / 2
                        self._price_cache[market] = (price, datetime.now(timezone.utc))
                        return price

        except Exception as e:
            logger.warning("Failed to fetch price from Paradex", market=market, error=str(e))

        # Use a default price for testing
        logger.warning("Using fallback price", market=market)
        return self._get_fallback_price(market)

    def _get_fallback_price(self, market: str) -> float:
        """Get fallback prices for common assets."""
        fallbacks = {
            "BTC-USD-PERP": 95000.0,
            "ETH-USD-PERP": 3500.0,
            "SOL-USD-PERP": 200.0,
            "AVAX-USD-PERP": 40.0,
            "DOGE-USD-PERP": 0.35,
            "LINK-USD-PERP": 25.0,
        }
        return fallbacks.get(market, 100.0)

    async def execute_signal(self, signal: Signal) -> bool:
        """
        Execute a trading signal in dry run mode.

        Returns True if the simulated trade was successful.
        """
        try:
            if signal.signal_type == SignalType.CLOSE:
                return await self._execute_close(signal)
            else:
                return await self._execute_open(signal)

        except Exception as e:
            logger.error(
                "DRY RUN: Failed to execute signal",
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
            logger.info(
                "DRY RUN: Already have position",
                asset=asset,
                market=market,
            )
            return False

        # Check if we can open
        if not self.position_manager.can_open_position():
            logger.warning("DRY RUN: Cannot open position (limits reached)")
            return False

        # Get current price
        price = await self.get_price(market)

        # Calculate size
        size = self.position_manager.calculate_position_size(price)

        # Determine side
        side = PositionSide.LONG if signal.signal_type == SignalType.OPEN_LONG else PositionSide.SHORT

        # Open the position
        position = self.position_manager.open_position(
            asset=market,
            side=side,
            size=size,
            entry_price=price,
            triggering_traders=signal.traders_in_consensus,
        )

        # Mark in signal aggregator
        self.signal_aggregator.mark_our_position_opened(asset)

        logger.info(
            "DRY RUN: Opened position",
            market=market,
            side=side.value,
            size=size,
            price=price,
            notional=size * price,
            consensus=signal.consensus_count,
        )

        return True

    async def _execute_close(self, signal: Signal) -> bool:
        """Execute a close signal."""
        market = signal.paradex_market
        asset = signal.asset

        # Check if we have a position to close
        if not self.position_manager.has_position(market):
            logger.info(
                "DRY RUN: No position to close",
                asset=asset,
                market=market,
            )
            return False

        # Get current price
        price = await self.get_price(market)

        # Close the position
        pnl = self.position_manager.close_position(market, price)

        # Mark in signal aggregator
        self.signal_aggregator.mark_our_position_closed(asset)

        logger.info(
            "DRY RUN: Closed position",
            market=market,
            exit_price=price,
            pnl=pnl,
            close_weight=signal.total_close_weight,
        )

        return True

    def print_summary(self) -> None:
        """Print a summary of dry run performance."""
        stats = self.position_manager.get_statistics()
        state = self.position_manager.get_state()

        logger.info("=" * 50)
        logger.info("DRY RUN SUMMARY")
        logger.info("=" * 50)
        logger.info(f"Initial Capital: ${self.settings.initial_capital:.2f}")
        logger.info(f"Current Capital: ${state.capital:.2f}")
        logger.info(f"Total PnL: ${stats['total_pnl']:.2f}")
        logger.info(f"Total Trades: {stats['total_trades']}")
        logger.info(f"Win Rate: {stats['win_rate']:.1%}")
        logger.info(f"Max Drawdown: {state.current_drawdown:.1%}")
        logger.info(f"Open Positions: {state.open_position_count}")
        logger.info("=" * 50)
