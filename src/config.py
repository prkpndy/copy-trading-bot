"""Configuration management using pydantic-settings."""

from enum import Enum
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ParadexEnv(str, Enum):
    """Paradex environment."""

    TESTNET = "testnet"
    MAINNET = "mainnet"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Paradex Configuration
    paradex_env: ParadexEnv = ParadexEnv.TESTNET
    paradex_l2_private_key: str = ""
    paradex_l2_address: str = ""

    # Strategy Parameters
    top_traders_count: int = Field(default=10, ge=1, le=10)
    open_threshold: float = Field(default=0.5, ge=0.1, le=1.0)
    close_threshold: float = Field(default=0.5, ge=0.1, le=1.0)
    time_window_minutes: int = Field(default=30, ge=1, le=1440)

    # Position Sizing
    position_size_pct: float = Field(default=0.10, ge=0.01, le=0.5)
    max_positions: int = Field(default=5, ge=1, le=20)
    max_leverage: float = Field(default=3.0, ge=1.0, le=50.0)
    initial_capital: float = Field(default=100.0, ge=1.0)

    # Risk Management
    max_drawdown_pct: float = Field(default=0.20, ge=0.05, le=0.5)
    stop_loss_pct: float = Field(default=0.05, ge=0.01, le=0.3)

    # Execution Mode
    dry_run: bool = True

    # Logging
    log_level: str = "INFO"

    # Hyperliquid API URLs
    hyperliquid_api_url: str = "https://api.hyperliquid.xyz"
    hyperliquid_ws_url: str = "wss://api.hyperliquid.xyz/ws"
    hyperliquid_stats_url: str = "https://stats-data.hyperliquid.xyz/Mainnet"

    # Paradex API URLs (computed based on env)
    @property
    def paradex_api_url(self) -> str:
        if self.paradex_env == ParadexEnv.TESTNET:
            return "https://api.testnet.paradex.trade"
        return "https://api.prod.paradex.trade"

    @property
    def paradex_ws_url(self) -> str:
        if self.paradex_env == ParadexEnv.TESTNET:
            return "wss://ws.api.testnet.paradex.trade/v1"
        return "wss://ws.api.prod.paradex.trade/v1"

    # Trader Ranking Weights
    pnl_weight: float = 0.40
    sharpe_weight: float = 0.25
    volume_weight: float = 0.20
    trade_count_weight: float = 0.15

    # Trader Filters
    min_trades_30d: int = 50
    min_active_days: int = 7

    # Refresh Intervals (seconds)
    leaderboard_refresh_interval: int = 86400  # 24 hours
    position_poll_interval: int = 5  # Fallback if WS fails


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
