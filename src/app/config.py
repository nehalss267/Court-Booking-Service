from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://booking:booking@localhost:5432/booking",
        validation_alias="DATABASE_URL",
    )
    jwt_secret: str = Field(
        default="dev-secret-change-me", validation_alias="JWT_SECRET"
    )
    auth_required: bool = Field(default=False, validation_alias="AUTH_REQUIRED")
    hold_ttl_seconds: int = Field(default=300, validation_alias="APP_HOLD_TTL_SECONDS")
    max_bookings: int = Field(default=3, validation_alias="APP_MAX_BOOKINGS")
    max_holds: int = Field(default=3, validation_alias="APP_MAX_HOLDS")
    max_occurrences: int = Field(default=12, validation_alias="APP_MAX_OCCURRENCES")
    booking_horizon_days: int = Field(
        default=31, validation_alias="APP_BOOKING_HORIZON_DAYS"
    )
    refund_hours: int = Field(default=24, validation_alias="APP_REFUND_HOURS")
    worker_interval_seconds: int = Field(
        default=60, validation_alias="APP_WORKER_INTERVAL_SECONDS"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
