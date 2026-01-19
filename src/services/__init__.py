"""Service components for the copy-trading bot."""

from src.services.position_manager import PositionManager
from src.services.signal_aggregator import SignalAggregator

__all__ = [
    "PositionManager",
    "SignalAggregator",
]
