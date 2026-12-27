"""Async SQLAlchemy repositories for User and RevokedToken models."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.models.user import RevokedToken, User
from src.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    """Data access operations for platform user accounts."""

    model = User

    async def get_by_email(self, email: str) -> User | None:
        """Fetch a user by normalized lowercase email."""
        stmt = select(User).where(User.email == email.strip().lower())
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_email_with_identity(self, email: str) -> User | None:
        """Fetch a user with primary organization and memberships eagerly loaded."""
        stmt = (
            select(User)
            .where(User.email == email.strip().lower())
            .options(
                selectinload(User.primary_org),
                selectinload(User.memberships),
            )
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_uuid(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user by UUID primary key."""
        stmt = select(User).where(User.id == user_id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_uuid_with_identity(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user by UUID with primary organization and memberships eagerly loaded."""
        stmt = (
            select(User)
            .where(User.id == user_id)
            .options(
                selectinload(User.primary_org),
                selectinload(User.memberships),
            )
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()


class RevokedTokenRepository(BaseRepository[RevokedToken]):
    """Data access operations for persistent JWT revocation records."""

    model = RevokedToken

    async def is_revoked(self, jti: str) -> bool:
        """Return True if the JWT identifier is recorded in revoked_tokens."""
        stmt = select(RevokedToken.jti).where(RevokedToken.jti == jti)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none() is not None
