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

    USER_PROVISION_SECRET_KEY: str | None = None

    VIETMAP_KEY: str | None = None
    VIETMAP_SERVICES_KEY: str | None = None
    VIETMAP_BASE_URL: str = "https://maps.vietmap.vn"
    OSRM_FALLBACK_URL: str = "https://router.project-osrm.org"
    NOMINATIM_BASE_URL: str = "https://nominatim.openstreetmap.org"
    NOMINATIM_USER_AGENT: str = "UglyFruitSupply/0.1 (contact@uglyfruit.supply)"

    R2_ACCOUNT_ID: str | None = None
    R2_ACCESS_KEY_ID: str | None = None
    R2_SECRET_ACCESS_KEY: str | None = None
    R2_BUCKET_NAME: str | None = None
    R2_PUBLIC_BASE_URL: str | None = None
    R2_ENDPOINT_URL: str | None = None
    R2_PRESIGN_EXPIRES_SECONDS: int = 300
    MEDIA_MAX_UPLOAD_BYTES: int = 10 * 1024 * 1024
    LOCAL_MEDIA_ROOT: str = ".local_r2"

    @property
    def vietmap_routing_key(self) -> str | None:
        """Return Services-capable VietMap key when configured, else Tilemap key."""
        return (self.VIETMAP_SERVICES_KEY or self.VIETMAP_KEY or "").strip() or None

    @property
    def r2_configured(self) -> bool:
        """Return True when all required Cloudflare R2 S3 credentials are configured."""
        return all(
            bool((val or "").strip())
            for val in (
                self.R2_ACCOUNT_ID,
                self.R2_ACCESS_KEY_ID,
                self.R2_SECRET_ACCESS_KEY,
                self.R2_BUCKET_NAME,
            )
        )

    @property
    def r2_endpoint(self) -> str | None:
        """Return custom R2 endpoint override or default Cloudflare R2 S3 API endpoint."""
        override = (self.R2_ENDPOINT_URL or "").strip().rstrip("/")
        if override:
            return override
        acct = (self.R2_ACCOUNT_ID or "").strip()
        return f"https://{acct}.r2.cloudflarestorage.com" if acct else None

    @model_validator(mode="after")
    def validate_production_secret(self) -> "Settings":
        """Reject weak or placeholder secrets when running in production."""
        if self.APP_ENV == "production":
            lowered = self.JWT_SECRET_KEY.lower()
            if len(self.JWT_SECRET_KEY) < 32 or "change-me" in lowered or "dev-only" in lowered:
                raise ValueError(
                    "JWT_SECRET_KEY must be a strong random secret (>= 32 chars) in production."
                )
            provision_secret = (self.USER_PROVISION_SECRET_KEY or "").strip()
            if provision_secret:
                provision_lower = provision_secret.lower()
                if (
                    len(provision_secret) < 32
                    or "change-me" in provision_lower
                    or "dev-only" in provision_lower
                ):
                    raise ValueError(
                        "USER_PROVISION_SECRET_KEY must be a strong random secret "
                        "(>= 32 chars) in production."
                    )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
