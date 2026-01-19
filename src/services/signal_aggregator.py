"""Signal aggregator for detecting trading consensus."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from src.config import get_settings
from src.models.signal import Signal, SignalType, TraderPositionSnapshot
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Callback type for signal events
SignalCallback = Callable[[Signal], None]


@dataclass
class TrackedPosition:
    """Internal position tracking for a trader on an asset."""

    direction: str  # "LONG" or "SHORT"
    size: float
    opened_at: datetime
    original_size: float = 0.0

    def __post_init__(self) -> None:
        if self.original_size == 0.0:
            self.original_size = self.size


# Asset mapping from Hyperliquid to Paradex
ASSET_MAPPING: dict[str, str] = {
    "BTC": "BTC-USD-PERP",
    "ETH": "ETH-USD-PERP",
    "SOL": "SOL-USD-PERP",
    "AVAX": "AVAX-USD-PERP",
    "MATIC": "MATIC-USD-PERP",
    "ARB": "ARB-USD-PERP",
    "OP": "OP-USD-PERP",
    "DOGE": "DOGE-USD-PERP",
    "LINK": "LINK-USD-PERP",
    "UNI": "UNI-USD-PERP",
    # Add more as needed
}


class SignalAggregator:
    """
    Aggregates trader positions and detects consensus signals.

    Implements:
    - Open signal: When net majority (longs - shorts) >= threshold within time window
    - Close signal: When proportional close weight >= threshold
    """

    def __init__(self) -> None:
        self.settings = get_settings()

        # State: {asset: {trader_address: TrackedPosition}}
        self._positions: dict[str, dict[str, TrackedPosition]] = {}

        # Track which traders were in position when WE opened
        # {asset: {trader_address: original_size}}
        self._our_position_traders: dict[str, dict[str, float]] = {}

        # Signal callbacks
        self._signal_callbacks: list[SignalCallback] = []

        # Assets we currently have positions in
        self._our_open_assets: set[str] = set()

    def on_signal(self, callback: SignalCallback) -> None:
        """Register a callback for signal events."""
        self._signal_callbacks.append(callback)

    def update_position(
        self,
        trader: str,
        asset: str,
        direction: str,
        size: float,
        opened_at: datetime | None = None,
    ) -> Signal | None:
        """
        Update a trader's position and check for signals.

        Args:
            trader: Trader's address
            asset: Asset symbol (e.g., "ETH")
            direction: "LONG" or "SHORT"
            size: Current position size (0 = closed)
            opened_at: When position was opened

        Returns:
            Signal if consensus threshold reached, None otherwise
        """
        if opened_at is None:
            opened_at = datetime.now(timezone.utc)

        # Initialize asset tracking if needed
        if asset not in self._positions:
            self._positions[asset] = {}

        existing = self._positions[asset].get(trader)

        if size == 0:
            # Position closed
            if existing:
                logger.debug(
                    "Trader closed position",
                    trader=trader[:10],
                    asset=asset,
                    was_direction=existing.direction,
                )
                del self._positions[asset][trader]
        else:
            # Position opened or updated
            if existing:
                # Update existing position
                existing.size = size
                existing.direction = direction
            else:
                # New position
                self._positions[asset][trader] = TrackedPosition(
                    direction=direction,
                    size=size,
                    opened_at=opened_at,
                )
                logger.debug(
                    "Trader opened position",
                    trader=trader[:10],
                    asset=asset,
                    direction=direction,
                    size=size,
                )

        # Check for signals
        signal = self._check_signals(asset)

        if signal:
            self._emit_signal(signal)

        return signal

    def mark_our_position_opened(self, asset: str) -> None:
        """
        Mark that we have opened a position in an asset.

        Captures the current traders' positions for close signal tracking.
        """
        self._our_open_assets.add(asset)

        # Capture current trader positions
        self._our_position_traders[asset] = {}
        for trader, pos in self._positions.get(asset, {}).items():
            self._our_position_traders[asset][trader] = pos.original_size

        logger.info(
            "Marked our position opened",
            asset=asset,
            tracking_traders=len(self._our_position_traders.get(asset, {})),
        )

    def mark_our_position_closed(self, asset: str) -> None:
        """Mark that we have closed our position in an asset."""
        self._our_open_assets.discard(asset)
        self._our_position_traders.pop(asset, None)
        logger.info("Marked our position closed", asset=asset)

    def _check_signals(self, asset: str) -> Signal | None:
        """Check if any signal thresholds are met for an asset."""
        # Check open signal (only if we don't have a position)
        if asset not in self._our_open_assets:
            signal = self._check_open_signal(asset)
            if signal:
                return signal

        # Check close signal (only if we have a position)
        if asset in self._our_open_assets:
            signal = self._check_close_signal(asset)
            if signal:
                return signal

        return None

    def _check_open_signal(self, asset: str) -> Signal | None:
        """
        Check for open signal based on net majority within time window.

        Logic:
        1. Filter positions opened within TIME_WINDOW
        2. Count longs and shorts
        3. Calculate net = longs - shorts
        4. If abs(net) >= N * P1: emit signal
        """
        positions = self._positions.get(asset, {})
        if not positions:
            return None

        n = self.settings.top_traders_count
        threshold = int(n * self.settings.open_threshold)
        time_window = timedelta(minutes=self.settings.time_window_minutes)
        now = datetime.now(timezone.utc)
        cutoff = now - time_window

        # Filter by time window
        recent_positions = {
            addr: pos
            for addr, pos in positions.items()
            if pos.opened_at >= cutoff
        }

        if not recent_positions:
            return None

        # Count longs and shorts
        longs = [addr for addr, pos in recent_positions.items() if pos.direction == "LONG"]
        shorts = [addr for addr, pos in recent_positions.items() if pos.direction == "SHORT"]

        net = len(longs) - len(shorts)

        # Check thresholds
        if net >= threshold:
            # Open LONG signal
            paradex_market = ASSET_MAPPING.get(asset, f"{asset}-USD-PERP")
            return Signal(
                signal_type=SignalType.OPEN_LONG,
                asset=asset,
                paradex_market=paradex_market,
                timestamp=now,
                traders_in_consensus=longs,
                consensus_count=len(longs),
                consensus_ratio=len(longs) / n,
                net_direction=net,
            )

        if net <= -threshold:
            # Open SHORT signal
            paradex_market = ASSET_MAPPING.get(asset, f"{asset}-USD-PERP")
            return Signal(
                signal_type=SignalType.OPEN_SHORT,
                asset=asset,
                paradex_market=paradex_market,
                timestamp=now,
                traders_in_consensus=shorts,
                consensus_count=len(shorts),
                consensus_ratio=len(shorts) / n,
                net_direction=net,
            )

        return None

    def _check_close_signal(self, asset: str) -> Signal | None:
        """
        Check for close signal based on proportional closes.

        Logic:
        1. For each trader we tracked at open, calculate close_ratio
        2. Sum all close_ratios to get total_close_weight
        3. If total_close_weight >= num_tracked_traders * P2: emit CLOSE
        """
        tracked = self._our_position_traders.get(asset, {})
        if not tracked:
            return None

        current_positions = self._positions.get(asset, {})
        threshold = self.settings.close_threshold

        total_close_weight = 0.0
        closed_traders: list[str] = []

        for trader, original_size in tracked.items():
            current_pos = current_positions.get(trader)

            if current_pos is None:
                # Fully closed
                close_ratio = 1.0
            else:
                # Calculate proportional close
                current_size = current_pos.size
                if original_size > 0:
                    close_ratio = max(0.0, 1.0 - (current_size / original_size))
                else:
                    close_ratio = 1.0

            if close_ratio > 0:
                closed_traders.append(trader)

            total_close_weight += close_ratio

        num_tracked = len(tracked)
        required_weight = num_tracked * threshold

        if total_close_weight >= required_weight:
            paradex_market = ASSET_MAPPING.get(asset, f"{asset}-USD-PERP")
            now = datetime.now(timezone.utc)

            return Signal(
                signal_type=SignalType.CLOSE,
                asset=asset,
                paradex_market=paradex_market,
                timestamp=now,
                traders_in_consensus=closed_traders,
                consensus_count=len(closed_traders),
                consensus_ratio=total_close_weight / num_tracked if num_tracked > 0 else 0,
                net_direction=0,
                total_close_weight=total_close_weight,
            )

        return None

    def _emit_signal(self, signal: Signal) -> None:
        """Emit signal to all registered callbacks."""
        logger.info(
            "Signal generated",
            signal_type=signal.signal_type.value,
            asset=signal.asset,
            consensus=signal.consensus_count,
            ratio=f"{signal.consensus_ratio:.1%}",
        )

        for callback in self._signal_callbacks:
            try:
                callback(signal)
            except Exception as e:
                logger.error("Signal callback error", error=str(e))

    def get_asset_state(self, asset: str) -> dict[str, Any]:
        """Get current state for an asset (for debugging/monitoring)."""
        positions = self._positions.get(asset, {})

        longs = sum(1 for p in positions.values() if p.direction == "LONG")
        shorts = sum(1 for p in positions.values() if p.direction == "SHORT")

        return {
            "asset": asset,
            "total_positions": len(positions),
            "longs": longs,
            "shorts": shorts,
            "net": longs - shorts,
            "we_have_position": asset in self._our_open_assets,
            "tracked_at_open": len(self._our_position_traders.get(asset, {})),
        }

    def get_all_states(self) -> list[dict[str, Any]]:
        """Get state for all tracked assets."""
        return [self.get_asset_state(asset) for asset in self._positions]
