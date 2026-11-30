from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import os


def env_decimal(name: str, default: str) -> Decimal:
    return Decimal(os.getenv(name, default))


def env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "development")
    trading_mode: str = os.getenv("TRADING_MODE", "disabled")
    database_url: str = os.getenv("DATABASE_URL", "")
    redis_url: str = os.getenv("REDIS_URL", "")
    model_artifact_dir: str = os.getenv("MODEL_ARTIFACT_DIR", "/data/models")
    autonomous_trading_enabled: bool = os.getenv("AUTONOMOUS_TRADING_ENABLED", "false").lower() == "true"
    allow_unvalidated_model_live: bool = os.getenv("ALLOW_UNVALIDATED_MODEL_LIVE", "false").lower() == "true"
    auto_entry_timeframe: str = os.getenv("AUTO_ENTRY_TIMEFRAME", "5m")
    max_crypto_holding_hours: int = env_int("MAX_CRYPTO_HOLDING_HOURS", 24)
    auto_start_streams: bool = os.getenv("AUTO_START_STREAMS", "false").lower() == "true"
    upstox_universe_size: int = env_int("UPSTOX_UNIVERSE_SIZE", 100)
    coindcx_universe_size: int = env_int("COINDCX_UNIVERSE_SIZE", 50)

    upstox_access_token: str = os.getenv("UPSTOX_ACCESS_TOKEN", "")
    upstox_algo_name: str = os.getenv("UPSTOX_ALGO_NAME", "")
    coindcx_api_key: str = os.getenv("COINDCX_API_KEY", "")
    coindcx_api_secret: str = os.getenv("COINDCX_API_SECRET", "")
    upstox_static_ip: str = os.getenv("UPSTOX_STATIC_IP", "")
    fee_schedule_verified: bool = os.getenv("FEE_SCHEDULE_VERIFIED", "false").lower() == "true"
    upstox_round_trip_fee_pct: Decimal = env_decimal("UPSTOX_ROUND_TRIP_FEE_PCT", "0.10")
    coindcx_round_trip_fee_pct: Decimal = env_decimal("COINDCX_ROUND_TRIP_FEE_PCT", "0.20")
    default_slippage_pct: Decimal = env_decimal("DEFAULT_SLIPPAGE_PCT", "0.05")

    risk_per_trade_pct: Decimal = env_decimal("RISK_PER_TRADE_PCT", "0.25")
    hard_max_risk_per_trade_pct: Decimal = env_decimal("HARD_MAX_RISK_PER_TRADE_PCT", "0.50")
    max_daily_loss_pct: Decimal = env_decimal("MAX_DAILY_LOSS_PCT", "2.00")
    max_rolling_24h_loss_pct: Decimal = env_decimal("MAX_ROLLING_24H_LOSS_PCT", "2.00")
    max_weekly_loss_pct: Decimal = env_decimal("MAX_WEEKLY_LOSS_PCT", "4.00")
    max_account_drawdown_pct: Decimal = env_decimal("MAX_ACCOUNT_DRAWDOWN_PCT", "8.00")
    max_consecutive_losses: int = env_int("MAX_CONSECUTIVE_LOSSES", 3)
    max_total_open_positions: int = env_int("MAX_TOTAL_OPEN_POSITIONS", 2)
    max_upstox_open_positions: int = env_int("MAX_UPSTOX_OPEN_POSITIONS", 1)
    max_coindcx_open_positions: int = env_int("MAX_COINDCX_OPEN_POSITIONS", 1)

    @property
    def live_enabled(self) -> bool:
        return self.trading_mode.lower() == "live"


settings = Settings()
