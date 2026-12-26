"""Async authentication service operations including JWT rotation and revocation."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.models import RevokedToken, User
from src.auth.schemas import TokenPair, UserCreate, UserRead
from src.core.config import get_settings
from src.core.exceptions import ConflictError, UnauthorizedError
from src.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    """Fetch a user by normalized lowercase email."""
    stmt = select(User).where(User.email == email.strip().lower())
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_user_by_id(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Fetch a user by primary key UUID."""
    stmt = select(User).where(User.id == user_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def is_token_revoked(db: AsyncSession, jti: str) -> bool:
    """Return True if the JWT identifier exists in the persistent revocation table."""
    stmt = select(RevokedToken.jti).where(RevokedToken.jti == jti)
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None


async def _add_revoked_token(
    db: AsyncSession,
    *,
    jti: str,
    token_type: str,
    exp: int | float | None,
) -> None:
    expires_at = (
        datetime.fromtimestamp(exp, tz=UTC) if isinstance(exp, int | float) else datetime.now(UTC)
    )
    db.add(RevokedToken(jti=jti, token_type=token_type, expires_at=expires_at))


async def register_user(db: AsyncSession, payload: UserCreate) -> User:
    """Register a new user with an Argon2 hashed password."""
    normalized_email = str(payload.email).strip().lower()
    existing = await get_user_by_email(db, normalized_email)
    if existing is not None:
        raise ConflictError(
            f"An account with email '{normalized_email}' already exists.",
            code="EMAIL_ALREADY_EXISTS",
        )

    user = User(
        email=normalized_email,
        full_name=payload.full_name.strip(),
        hashed_password=hash_password(payload.password),
        role=payload.role.value,
        is_active=True,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            f"An account with email '{normalized_email}' already exists.",
            code="EMAIL_ALREADY_EXISTS",
        ) from exc
    await db.refresh(user)
    return user


async def authenticate_user(db: AsyncSession, email: str, password: str) -> User:
    """Verify credentials and return active user."""
    user = await get_user_by_email(db, email)
    if user is None or not verify_password(password, user.hashed_password):
        raise UnauthorizedError("Invalid email or password.", code="INVALID_CREDENTIALS")
    if not user.is_active:
        raise UnauthorizedError("User account is inactive.", code="ACCOUNT_INACTIVE")
    return user


def issue_token_pair(user: User) -> TokenPair:
    """Issue a signed JWT access and refresh token pair containing the user profile."""
    settings = get_settings()
    subject = str(user.id)
    return TokenPair(
        access_token=create_access_token(subject=subject, role=user.role, settings=settings),
        refresh_token=create_refresh_token(subject=subject, role=user.role, settings=settings),
        token_type="bearer",
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserRead.model_validate(user),
    )


async def refresh_session(db: AsyncSession, refresh_token: str) -> TokenPair:
    """Rotate a valid unrevoked refresh JWT into a fresh token pair."""
    payload = decode_token(refresh_token, expected_type="refresh")
    jti = str(payload["jti"])

    if await is_token_revoked(db, jti):
        raise UnauthorizedError("Refresh token has been revoked.", code="TOKEN_REVOKED")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject.", code="INVALID_TOKEN") from exc

    user = await get_user_by_id(db, user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User not found or inactive.", code="USER_INACTIVE")

    await _add_revoked_token(
        db,
        jti=jti,
        token_type="refresh",
        exp=payload.get("exp"),
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise UnauthorizedError("Refresh token has been revoked.", code="TOKEN_REVOKED") from exc

    return issue_token_pair(user)


async def logout_session(
    db: AsyncSession,
    *,
    access_token: str | None = None,
    refresh_token: str | None = None,
) -> None:
    """Revoke active access token and optional refresh token idempotently."""
    tokens_to_revoke: list[tuple[str, str, int | float | None]] = []

    if access_token:
        try:
            access_payload = decode_token(access_token, expected_type="access")
            tokens_to_revoke.append(
                (str(access_payload["jti"]), "access", access_payload.get("exp"))
            )
        except UnauthorizedError:
            pass

    if refresh_token:
        try:
            refresh_payload = decode_token(refresh_token, expected_type="refresh")
            tokens_to_revoke.append(
                (str(refresh_payload["jti"]), "refresh", refresh_payload.get("exp"))
            )
        except UnauthorizedError:
            pass

    for jti, token_type, exp in tokens_to_revoke:
        if not await is_token_revoked(db, jti):
            await _add_revoked_token(db, jti=jti, token_type=token_type, exp=exp)

    if tokens_to_revoke:
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
