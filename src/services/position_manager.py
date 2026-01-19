"""Position manager for tracking our positions."""

from dataclasses import dataclass, field
from datetime import datetime, timezone

from src.config import get_settings
from src.models.position import OurPosition, PositionSide, PositionStatus
from src.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class PositionManagerState:
    """State snapshot of the position manager."""

    capital: float
    available_capital: float
    total_pnl: float
    open_position_count: int
    peak_capital: float
    current_drawdown: float


class PositionManager:
    """
    Manages our trading positions and capital.

    Tracks:
    - Open positions
    - Available capital
    - Total PnL
    - Max drawdown
    """

    def __init__(self, initial_capital: float | None = None) -> None:
        self.settings = get_settings()
        self._initial_capital = initial_capital or self.settings.initial_capital
        self._capital = self._initial_capital
        self._peak_capital = self._initial_capital
        self._total_pnl = 0.0

        # {asset: OurPosition}
        self._positions: dict[str, OurPosition] = {}

        # Trade history
        self._closed_trades: list[OurPosition] = []

    @property
    def capital(self) -> float:
        """Current available capital."""
        return self._capital

    @property
    def total_pnl(self) -> float:
        """Total realized PnL."""
        return self._total_pnl

    @property
    def drawdown(self) -> float:
        """Current drawdown from peak."""
        if self._peak_capital == 0:
            return 0.0
        return (self._peak_capital - self._capital) / self._peak_capital

    @property
    def open_position_count(self) -> int:
        """Number of open positions."""
        return len(self._positions)

    def can_open_position(self, notional_size: float | None = None) -> bool:
        """Check if we can open a new position."""
        # Check max positions
        if self.open_position_count >= self.settings.max_positions:
            logger.warning("Max positions reached", count=self.open_position_count)
            return False

        # Check max drawdown
        if self.drawdown >= self.settings.max_drawdown_pct:
            logger.warning("Max drawdown reached", drawdown=f"{self.drawdown:.1%}")
            return False

        # Check available capital
        if notional_size:
            max_notional = self._capital * self.settings.position_size_pct
            if notional_size > max_notional:
                logger.warning(
                    "Insufficient capital",
                    requested=notional_size,
                    available=max_notional,
                )
                return False

        return True

    def calculate_position_size(self, asset_price: float) -> float:
        """
        Calculate position size based on settings.

        Returns size in asset units.
        """
        notional = self._capital * self.settings.position_size_pct
        size = notional / asset_price
        return size

    def open_position(
        self,
        asset: str,
        side: PositionSide,
        size: float,
        entry_price: float,
        triggering_traders: list[str] | None = None,
        traders_at_open: dict[str, float] | None = None,
    ) -> OurPosition:
        """
        Open a new position.

        Returns the created position.
        """
        if asset in self._positions:
            raise ValueError(f"Position already exists for {asset}")

        position = OurPosition(
            asset=asset,
            side=side,
            size=size,
            entry_price=entry_price,
            opened_at=datetime.now(timezone.utc),
            status=PositionStatus.OPEN,
            triggering_traders=triggering_traders or [],
            traders_at_open=traders_at_open or {},
        )

        self._positions[asset] = position

        logger.info(
            "Position opened",
            asset=asset,
            side=side.value,
            size=size,
            entry_price=entry_price,
            notional=size * entry_price,
        )

        return position

    def close_position(self, asset: str, exit_price: float) -> float:
        """
        Close a position and return realized PnL.
        """
        if asset not in self._positions:
            raise ValueError(f"No position exists for {asset}")

        position = self._positions[asset]
        position.exit_price = exit_price
        position.closed_at = datetime.now(timezone.utc)
        position.status = PositionStatus.CLOSED

        pnl = position.calculate_realized_pnl()

        # Update capital
        self._capital += pnl
        self._total_pnl += pnl

        # Update peak
        if self._capital > self._peak_capital:
            self._peak_capital = self._capital

        # Move to history
        self._closed_trades.append(position)
        del self._positions[asset]

        logger.info(
            "Position closed",
            asset=asset,
            side=position.side.value,
            entry_price=position.entry_price,
            exit_price=exit_price,
            pnl=pnl,
            total_pnl=self._total_pnl,
        )

        return pnl

    def get_position(self, asset: str) -> OurPosition | None:
        """Get position for an asset."""
        return self._positions.get(asset)

    def has_position(self, asset: str) -> bool:
        """Check if we have an open position for an asset."""
        return asset in self._positions

    def get_all_positions(self) -> list[OurPosition]:
        """Get all open positions."""
        return list(self._positions.values())

    def get_state(self) -> PositionManagerState:
        """Get current state snapshot."""
        return PositionManagerState(
            capital=self._capital,
            available_capital=self._capital * (1 - self.settings.position_size_pct * self.open_position_count),
            total_pnl=self._total_pnl,
            open_position_count=self.open_position_count,
            peak_capital=self._peak_capital,
            current_drawdown=self.drawdown,
        )

    def get_trade_history(self) -> list[OurPosition]:
        """Get list of closed trades."""
        return self._closed_trades.copy()

    def get_statistics(self) -> dict:
        """Get trading statistics."""
        if not self._closed_trades:
            return {
                "total_trades": 0,
                "winning_trades": 0,
                "losing_trades": 0,
                "win_rate": 0.0,
                "total_pnl": 0.0,
                "avg_pnl": 0.0,
                "largest_win": 0.0,
                "largest_loss": 0.0,
            }

        pnls = [t.calculate_realized_pnl() for t in self._closed_trades]
        winning = [p for p in pnls if p > 0]
        losing = [p for p in pnls if p < 0]

        return {
            "total_trades": len(self._closed_trades),
            "winning_trades": len(winning),
            "losing_trades": len(losing),
            "win_rate": len(winning) / len(self._closed_trades) if self._closed_trades else 0,
            "total_pnl": sum(pnls),
            "avg_pnl": sum(pnls) / len(pnls) if pnls else 0,
            "largest_win": max(winning) if winning else 0,
            "largest_loss": min(losing) if losing else 0,
        }
