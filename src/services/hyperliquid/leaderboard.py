"""Leaderboard fetching and trader ranking logic."""

from datetime import datetime, timedelta, timezone
from typing import Any

from src.config import get_settings
from src.models.trader import Trader, TraderStats
from src.services.hyperliquid.client import HyperliquidClient
from src.utils.logger import get_logger

logger = get_logger(__name__)


class LeaderboardService:
    """Service for fetching and ranking top traders."""

    def __init__(self, client: HyperliquidClient) -> None:
        self.client = client
        self.settings = get_settings()
        self._cached_traders: list[Trader] = []
        self._last_refresh: datetime | None = None

    async def get_top_traders(self, n: int | None = None) -> list[Trader]:
        """
        Get the top N traders based on composite score.

        Args:
            n: Number of traders to return (defaults to settings.top_traders_count)

        Returns:
            List of Trader objects, sorted by rank
        """
        if n is None:
            n = self.settings.top_traders_count

        # Check if cache is still valid
        if self._should_refresh():
            await self._refresh_traders()

        return self._cached_traders[:n]

    def _should_refresh(self) -> bool:
        """Check if leaderboard needs refresh."""
        if not self._cached_traders or self._last_refresh is None:
            return True

        refresh_interval = timedelta(seconds=self.settings.leaderboard_refresh_interval)
        return datetime.now(timezone.utc) - self._last_refresh > refresh_interval

    async def _refresh_traders(self) -> None:
        """Fetch leaderboard and compute rankings."""
        logger.info("Refreshing trader leaderboard")

        try:
            raw_leaderboard = await self.client.get_leaderboard()
            traders = self._parse_leaderboard(raw_leaderboard)
            filtered = self._filter_traders(traders)
            ranked = self._rank_traders(filtered)

            self._cached_traders = ranked
            self._last_refresh = datetime.now(timezone.utc)

            logger.info(
                "Leaderboard refreshed",
                total_traders=len(raw_leaderboard),
                filtered_count=len(filtered),
                top_count=len(ranked),
            )

        except Exception as e:
            logger.error("Failed to refresh leaderboard", error=str(e))
            raise

    def _parse_leaderboard(self, raw_data: list[dict[str, Any]]) -> list[Trader]:
        """Parse raw leaderboard data into Trader objects."""
        traders: list[Trader] = []

        for entry in raw_data:
            try:
                # Parse based on expected leaderboard format
                # Note: Actual format may vary - adjust field names as needed
                address = entry.get("ethAddress") or entry.get("user") or entry.get("address", "")
                if not address:
                    continue

                pnl = float(entry.get("pnl", 0) or entry.get("accountValue", 0) or 0)
                volume = float(entry.get("vlm", 0) or entry.get("volume", 0) or 0)
                trade_count = int(entry.get("nTrades", 0) or entry.get("tradeCount", 0) or 0)

                # Sharpe ratio might not be available - estimate if needed
                sharpe = float(entry.get("sharpe", 0) or entry.get("sharpeRatio", 0) or 0)

                # Last active timestamp
                last_active_ts = entry.get("lastActiveTime") or entry.get("lastTrade")
                if isinstance(last_active_ts, (int, float)):
                    last_active = datetime.fromtimestamp(last_active_ts / 1000, tz=timezone.utc)
                else:
                    last_active = datetime.now(timezone.utc)

                stats = TraderStats(
                    pnl_30d=pnl,
                    volume_30d=volume,
                    trade_count_30d=trade_count,
                    sharpe_ratio=sharpe,
                    last_active=last_active,
                )

                traders.append(Trader(address=address, stats=stats))

            except (ValueError, KeyError, TypeError) as e:
                logger.warning("Failed to parse trader entry", entry=entry, error=str(e))
                continue

        return traders

    def _filter_traders(self, traders: list[Trader]) -> list[Trader]:
        """Filter traders based on minimum requirements."""
        now = datetime.now(timezone.utc)
        min_active = now - timedelta(days=self.settings.min_active_days)

        filtered: list[Trader] = []
        for trader in traders:
            # Must have positive PnL
            if not trader.stats.is_profitable:
                continue

            # Must have minimum trade count
            if trader.stats.trade_count_30d < self.settings.min_trades_30d:
                continue

            # Must be recently active
            if trader.stats.last_active < min_active:
                continue

            filtered.append(trader)

        logger.debug(
            "Filtered traders",
            before=len(traders),
            after=len(filtered),
        )

        return filtered

    def _rank_traders(self, traders: list[Trader]) -> list[Trader]:
        """
        Rank traders by composite score.

        Score = weighted combination of normalized metrics:
        - 40% PnL
        - 25% Sharpe ratio
        - 20% Volume
        - 15% Trade count
        """
        if not traders:
            return []

        # Get min/max for normalization
        pnls = [t.stats.pnl_30d for t in traders]
        sharpes = [t.stats.sharpe_ratio for t in traders]
        volumes = [t.stats.volume_30d for t in traders]
        trades = [t.stats.trade_count_30d for t in traders]

        # Calculate scores
        for trader in traders:
            trader.composite_score = self._calculate_score(
                trader,
                pnl_range=(min(pnls), max(pnls)),
                sharpe_range=(min(sharpes), max(sharpes)),
                volume_range=(min(volumes), max(volumes)),
                trade_range=(min(trades), max(trades)),
            )

        # Sort by score descending
        traders.sort(key=lambda t: t.composite_score, reverse=True)

        # Assign ranks
        for i, trader in enumerate(traders):
            trader.rank = i + 1

        return traders

    def _calculate_score(
        self,
        trader: Trader,
        pnl_range: tuple[float, float],
        sharpe_range: tuple[float, float],
        volume_range: tuple[float, float],
        trade_range: tuple[int, int],
    ) -> float:
        """Calculate composite score for a trader."""

        def normalize(value: float, min_val: float, max_val: float) -> float:
            if max_val == min_val:
                return 0.5
            return (value - min_val) / (max_val - min_val)

        pnl_norm = normalize(trader.stats.pnl_30d, *pnl_range)
        sharpe_norm = normalize(trader.stats.sharpe_ratio, *sharpe_range)
        volume_norm = normalize(trader.stats.volume_30d, *volume_range)
        trade_norm = normalize(float(trader.stats.trade_count_30d), *trade_range)

        score = (
            self.settings.pnl_weight * pnl_norm
            + self.settings.sharpe_weight * sharpe_norm
            + self.settings.volume_weight * volume_norm
            + self.settings.trade_count_weight * trade_norm
        )

        return score

    def get_trader_addresses(self) -> list[str]:
        """Get addresses of currently tracked traders."""
        return [t.address for t in self._cached_traders]
