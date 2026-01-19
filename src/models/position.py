"""Position models for tracking our own positions."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class PositionSide(str, Enum):
    """Position direction."""

    LONG = "LONG"
    SHORT = "SHORT"


class PositionStatus(str, Enum):
    """Position lifecycle status."""

    PENDING = "PENDING"  # Signal received, order not yet placed
    OPEN = "OPEN"  # Position is active
    CLOSING = "CLOSING"  # Close order placed, awaiting fill
    CLOSED = "CLOSED"  # Position fully closed


@dataclass
class OurPosition:
    """Represents one of our active positions on Paradex."""

    asset: str  # e.g., "ETH-USD-PERP"
    side: PositionSide
    size: float  # Position size in asset units
    entry_price: float
    opened_at: datetime
    status: PositionStatus = PositionStatus.OPEN

    # Tracking which traders triggered this position
    triggering_traders: list[str] = field(default_factory=list)
    # Snapshot of trader positions when we opened
    traders_at_open: dict[str, float] = field(default_factory=dict)  # {addr: size}

    # Exit tracking
    exit_price: float | None = None
    closed_at: datetime | None = None

    @property
    def notional_value(self) -> float:
        """Calculate current notional value."""
        return self.size * self.entry_price

    @property
    def unrealized_pnl(self, current_price: float) -> float:
        """Calculate unrealized PnL given current price."""
        price_diff = current_price - self.entry_price
        if self.side == PositionSide.SHORT:
            price_diff = -price_diff
        return price_diff * self.size

    def calculate_realized_pnl(self) -> float:
        """Calculate realized PnL after position is closed."""
        if self.exit_price is None:
            return 0.0
        price_diff = self.exit_price - self.entry_price
        if self.side == PositionSide.SHORT:
            price_diff = -price_diff
        return price_diff * self.size


@dataclass
class PositionSummary:
    """Summary of all our positions."""

    total_positions: int
    total_notional: float
    total_unrealized_pnl: float
    positions_by_asset: dict[str, OurPosition]
