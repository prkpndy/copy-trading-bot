"""Trader data models."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class TraderStats:
    """Statistics for a trader used in ranking."""

    pnl_30d: float  # 30-day realized PnL in USD
    volume_30d: float  # 30-day trading volume in USD
    trade_count_30d: int  # Number of trades in 30 days
    sharpe_ratio: float  # Sharpe ratio (if available, else estimated)
    last_active: datetime  # Last trade timestamp

    @property
    def is_profitable(self) -> bool:
        """Check if trader has positive 30-day PnL."""
        return self.pnl_30d > 0


@dataclass
class Trader:
    """Represents a trader being monitored."""

    address: str  # Ethereum address (0x...)
    stats: TraderStats
    rank: int = 0  # Position in our top N ranking
    composite_score: float = 0.0  # Normalized ranking score

    def __hash__(self) -> int:
        return hash(self.address)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Trader):
            return False
        return self.address.lower() == other.address.lower()


@dataclass
class TraderPosition:
    """A trader's position in a specific asset."""

    trader_address: str
    asset: str  # e.g., "ETH", "BTC"
    direction: str  # "LONG" or "SHORT"
    size: float  # Position size in asset units
    entry_price: float
    opened_at: datetime
    original_size: float = field(default=0.0)  # Size when we started tracking

    def __post_init__(self) -> None:
        if self.original_size == 0.0:
            self.original_size = self.size

    @property
    def close_ratio(self) -> float:
        """Calculate how much of the position has been closed (0.0 to 1.0)."""
        if self.original_size == 0:
            return 1.0
        remaining_ratio = self.size / self.original_size
        return max(0.0, min(1.0, 1.0 - remaining_ratio))

    @property
    def is_closed(self) -> bool:
        """Check if position is fully closed."""
        return self.size == 0 or self.close_ratio >= 0.99
