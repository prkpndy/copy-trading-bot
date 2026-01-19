"""Main entry point for the copy-trading bot."""

import asyncio
import signal
from datetime import datetime, timezone
from typing import Any

from src.config import get_settings
from src.models.signal import Signal
from src.services.hyperliquid import (
    HyperliquidClient,
    HyperliquidWebSocket,
    LeaderboardService,
    parse_fill_to_position,
)
from src.services.paradex import ParadexClient
from src.services.position_manager import PositionManager
from src.services.signal_aggregator import SignalAggregator
from src.utils.dry_run import DryRunExecutor
from src.utils.logger import get_logger, setup_logging

logger = get_logger(__name__)


class CopyTradingBot:
    """
    Main bot class that orchestrates all components.

    Flow:
    1. Fetch and rank top traders from Hyperliquid
    2. Subscribe to their trades via WebSocket
    3. Aggregate positions and detect consensus signals
    4. Execute trades on Paradex (or simulate in dry run mode)
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self._running = False
        self._shutdown_event = asyncio.Event()

        # Initialize components
        self.hl_client = HyperliquidClient()
        self.hl_ws = HyperliquidWebSocket()
        self.leaderboard = LeaderboardService(self.hl_client)
        self.position_manager = PositionManager()
        self.signal_aggregator = SignalAggregator()

        # Executor (dry run or real)
        if self.settings.dry_run:
            self.executor = DryRunExecutor(self.position_manager, self.signal_aggregator)
        else:
            self.executor = ParadexClient(self.position_manager, self.signal_aggregator)

        # Track current top traders
        self._current_traders: list[str] = []

    async def start(self) -> None:
        """Start the bot."""
        logger.info(
            "Starting Copy Trading Bot",
            dry_run=self.settings.dry_run,
            top_traders=self.settings.top_traders_count,
            open_threshold=f"{self.settings.open_threshold:.0%}",
            close_threshold=f"{self.settings.close_threshold:.0%}",
        )

        self._running = True

        try:
            # Initialize executor if needed
            if hasattr(self.executor, "initialize"):
                await self.executor.initialize()

            # Fetch initial top traders
            await self._refresh_traders()

            # Set up signal handler
            self.signal_aggregator.on_signal(self._on_signal)

            # Set up fill handler
            self.hl_ws.on_fill(self._on_fill)

            # Start WebSocket and connect
            await self.hl_ws.connect()
            await self.hl_ws.subscribe_to_traders(self._current_traders)

            # Start background tasks
            tasks = [
                asyncio.create_task(self._run_websocket_listener()),
                asyncio.create_task(self._run_leaderboard_refresh()),
                asyncio.create_task(self._run_status_reporter()),
            ]

            # Wait for shutdown
            await self._shutdown_event.wait()

            # Cancel tasks
            for task in tasks:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        except Exception as e:
            logger.error("Bot error", error=str(e))
            raise
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Stop the bot gracefully."""
        logger.info("Stopping bot...")
        self._running = False
        self._shutdown_event.set()

        # Clean up
        await self.hl_ws.disconnect()
        await self.hl_client.close()
        await self.executor.close()

        # Print summary
        if hasattr(self.executor, "print_summary"):
            self.executor.print_summary()

        logger.info("Bot stopped")

    async def _refresh_traders(self) -> None:
        """Refresh the list of top traders."""
        logger.info("Refreshing top traders...")

        traders = await self.leaderboard.get_top_traders()
        new_addresses = [t.address for t in traders]

        if new_addresses != self._current_traders:
            logger.info(
                "Top traders updated",
                count=len(traders),
                new=len(set(new_addresses) - set(self._current_traders)),
                removed=len(set(self._current_traders) - set(new_addresses)),
            )

            # Update WebSocket subscriptions
            if self._running and self.hl_ws._ws:
                await self.hl_ws.update_subscriptions(new_addresses)

            self._current_traders = new_addresses

            # Log top 3
            for i, trader in enumerate(traders[:3]):
                logger.info(
                    f"#{i+1} Trader",
                    address=trader.address[:10] + "...",
                    pnl=f"${trader.stats.pnl_30d:,.0f}",
                    score=f"{trader.composite_score:.3f}",
                )

    def _on_fill(self, user: str, fill: dict[str, Any]) -> None:
        """Handle a fill event from a tracked trader."""
        position = parse_fill_to_position(user, fill)
        if not position:
            return

        # Determine if this is an open or close
        dir_str = fill.get("dir", "")
        is_close = "Close" in dir_str

        if is_close:
            # Position closed
            self.signal_aggregator.update_position(
                trader=user,
                asset=position.asset,
                direction=position.direction,
                size=0,  # Closed
                opened_at=position.opened_at,
            )
        else:
            # Position opened or updated
            self.signal_aggregator.update_position(
                trader=user,
                asset=position.asset,
                direction=position.direction,
                size=position.size,
                opened_at=position.opened_at,
            )

    def _on_signal(self, signal: Signal) -> None:
        """Handle a generated trading signal."""
        logger.info(
            "Signal received",
            type=signal.signal_type.value,
            asset=signal.asset,
            market=signal.paradex_market,
            consensus=signal.consensus_count,
            strength=signal.strength.value,
        )

        # Execute asynchronously
        asyncio.create_task(self._execute_signal(signal))

    async def _execute_signal(self, signal: Signal) -> None:
        """Execute a trading signal."""
        try:
            success = await self.executor.execute_signal(signal)
            if success:
                logger.info(
                    "Signal executed successfully",
                    type=signal.signal_type.value,
                    asset=signal.asset,
                )
            else:
                logger.warning(
                    "Signal execution failed",
                    type=signal.signal_type.value,
                    asset=signal.asset,
                )
        except Exception as e:
            logger.error(
                "Signal execution error",
                type=signal.signal_type.value,
                asset=signal.asset,
                error=str(e),
            )

    async def _run_websocket_listener(self) -> None:
        """Run the WebSocket listener loop."""
        while self._running:
            try:
                await self.hl_ws.listen()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("WebSocket listener error", error=str(e))
                await asyncio.sleep(5)

    async def _run_leaderboard_refresh(self) -> None:
        """Periodically refresh the leaderboard."""
        while self._running:
            try:
                await asyncio.sleep(self.settings.leaderboard_refresh_interval)
                await self._refresh_traders()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Leaderboard refresh error", error=str(e))

    async def _run_status_reporter(self) -> None:
        """Periodically report bot status."""
        while self._running:
            try:
                await asyncio.sleep(300)  # Every 5 minutes

                state = self.position_manager.get_state()
                logger.info(
                    "Status report",
                    capital=f"${state.capital:.2f}",
                    pnl=f"${state.total_pnl:.2f}",
                    positions=state.open_position_count,
                    drawdown=f"{state.current_drawdown:.1%}",
                )

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Status reporter error", error=str(e))


def handle_shutdown(bot: CopyTradingBot) -> None:
    """Handle shutdown signals."""
    logger.info("Shutdown signal received")
    asyncio.create_task(bot.stop())


async def main() -> None:
    """Main entry point."""
    setup_logging()

    settings = get_settings()
    logger.info(
        "Configuration loaded",
        dry_run=settings.dry_run,
        paradex_env=settings.paradex_env.value,
        initial_capital=f"${settings.initial_capital:.2f}",
    )

    bot = CopyTradingBot()

    # Set up signal handlers
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: handle_shutdown(bot))

    try:
        await bot.start()
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt")
    finally:
        await bot.stop()


if __name__ == "__main__":
    asyncio.run(main())
