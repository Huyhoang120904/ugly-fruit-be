"""Application configuration via Pydantic BaseSettings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed runtime configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    APP_NAME: str = "ugly-fruit-be"
    APP_ENV: Literal["development", "staging", "production", "test"] = "development"
    APP_VERSION: str = "0.1.0"
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/uglyfruit"
    CORS_ORIGINS: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    JWT_SECRET_KEY: str = "dev-only-change-me-to-a-random-secret-key-at-least-32-chars"
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    LOG_LEVEL: str = "INFO"

    VIETMAP_KEY: str | None = None
    VIETMAP_SERVICES_KEY: str | None = None
    VIETMAP_BASE_URL: str = "https://maps.vietmap.vn"
    OSRM_FALLBACK_URL: str = "https://router.project-osrm.org"

    @property
    def vietmap_routing_key(self) -> str | None:
        """Return Services-capable VietMap key when configured, else Tilemap key."""
        return (self.VIETMAP_SERVICES_KEY or self.VIETMAP_KEY or "").strip() or None

    @model_validator(mode="after")
    def validate_production_secret(self) -> "Settings":
        """Reject weak or placeholder JWT secrets when running in production."""
        if self.APP_ENV == "production":
            lowered = self.JWT_SECRET_KEY.lower()
            if len(self.JWT_SECRET_KEY) < 32 or "change-me" in lowered or "dev-only" in lowered:
                raise ValueError(
                    "JWT_SECRET_KEY must be a strong random secret (>= 32 chars) in production."
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
