"""Password hashing (Argon2 via pwdlib) and JWT token helpers (PyJWT)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from pwdlib import PasswordHash

from src.core.config import Settings, get_settings
from src.core.exceptions import UnauthorizedError

_password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2."""
    return _password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against an Argon2 hash."""
    return _password_hash.verify(plain_password, hashed_password)


def _create_token(
    *,
    subject: str,
    role: str,
    token_type: Literal["access", "refresh"],
    expires_delta: timedelta,
    settings: Settings,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "type": token_type,
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_access_token(
    subject: str,
    role: str,
    settings: Settings | None = None,
) -> str:
    """Create a signed JWT access token."""
    cfg = settings or get_settings()
    return _create_token(
        subject=subject,
        role=role,
        token_type="access",
        expires_delta=timedelta(minutes=cfg.JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
        settings=cfg,
    )


def create_refresh_token(
    subject: str,
    role: str,
    settings: Settings | None = None,
) -> str:
    """Create a signed JWT refresh token."""
    cfg = settings or get_settings()
    return _create_token(
        subject=subject,
        role=role,
        token_type="refresh",
        expires_delta=timedelta(days=cfg.JWT_REFRESH_TOKEN_EXPIRE_DAYS),
        settings=cfg,
    )


def decode_token(
    token: str,
    *,
    expected_type: Literal["access", "refresh"] = "access",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Decode and validate a JWT token, enforcing token type, subject, jti, and expiration."""
    cfg = settings or get_settings()
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            cfg.JWT_SECRET_KEY,
            algorithms=[cfg.JWT_ALGORITHM],
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Token has expired.", code="TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid authentication token.", code="INVALID_TOKEN") from exc

    if payload.get("type") != expected_type:
        raise UnauthorizedError("Invalid token type.", code="INVALID_TOKEN_TYPE")

    if not isinstance(payload.get("sub"), str):
        raise UnauthorizedError("Token subject missing.", code="INVALID_TOKEN")

    if not isinstance(payload.get("jti"), str) or not payload["jti"]:
        raise UnauthorizedError("Token identifier missing.", code="INVALID_TOKEN")

    return payload
