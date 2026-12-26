"""Async authentication service operations."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.models import User
from src.auth.schemas import TokenPair, UserCreate
from src.core.config import get_settings
from src.core.exceptions import ConflictError, UnauthorizedError
from src.core.security import (
    create_access_token,
    create_refresh_token,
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
    """Issue a signed JWT access and refresh token pair."""
    settings = get_settings()
    subject = str(user.id)
    return TokenPair(
        access_token=create_access_token(subject=subject, role=user.role, settings=settings),
        refresh_token=create_refresh_token(subject=subject, role=user.role, settings=settings),
        token_type="bearer",
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
