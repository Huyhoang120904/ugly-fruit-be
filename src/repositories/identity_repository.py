"""Async SQLAlchemy repositories for Domain 1 Identity & Organization models."""

import uuid
from collections.abc import Collection

from sqlalchemy import select

from src.models.identity import (
    CollectionPoint,
    Factory,
    Organization,
    OrganizationMember,
)
from src.repositories.base import BaseRepository


class OrganizationRepository(BaseRepository[Organization]):
    """Data access for organizations."""

    model = Organization

    async def get_by_code(self, org_code: str) -> Organization | None:
        stmt = select(Organization).where(Organization.org_code == org_code.strip().upper())
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()


class CollectionPointRepository(BaseRepository[CollectionPoint]):
    """Data access for collection points (vựa / HTX / farm / hub)."""

    model = CollectionPoint

    async def list_by_ids(self, point_ids: Collection[uuid.UUID]) -> list[CollectionPoint]:
        stmt = select(CollectionPoint).where(CollectionPoint.id.in_(point_ids))
        return list((await self.db.execute(stmt)).scalars().all())

    async def get_by_code(self, point_code: str) -> CollectionPoint | None:
        stmt = select(CollectionPoint).where(
            CollectionPoint.point_code == point_code.strip().upper()
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_first_by_org(self, organization_id: uuid.UUID) -> CollectionPoint | None:
        stmt = (
            select(CollectionPoint)
            .where(CollectionPoint.organization_id == organization_id)
            .order_by(CollectionPoint.created_at.asc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()


class FactoryRepository(BaseRepository[Factory]):
    """Data access for processing factories."""

    model = Factory

    async def get_by_code(self, factory_code: str) -> Factory | None:
        stmt = select(Factory).where(Factory.factory_code == factory_code.strip().upper())
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_ids_by_org(self, organization_id: uuid.UUID) -> list[uuid.UUID]:
        stmt = select(Factory.id).where(Factory.organization_id == organization_id)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def list_active(self, factory_ids: list[uuid.UUID] | None = None) -> list[Factory]:
        """Active factories by name, limited to `factory_ids` unless it is None."""
        stmt = select(Factory).where(Factory.is_active.is_(True))
        if factory_ids is not None:
            stmt = stmt.where(Factory.id.in_(factory_ids))
        result = await self.db.execute(stmt.order_by(Factory.name.asc(), Factory.id.asc()))
        return list(result.scalars().all())

    async def get_first_by_org(self, organization_id: uuid.UUID) -> Factory | None:
        stmt = (
            select(Factory)
            .where(Factory.organization_id == organization_id)
            .order_by(Factory.created_at.asc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()


class OrganizationMemberRepository(BaseRepository[OrganizationMember]):
    """Data access for organization memberships and scopes."""

    model = OrganizationMember

    async def get_primary_for_user(self, user_id: uuid.UUID) -> OrganizationMember | None:
        stmt = select(OrganizationMember).where(
            OrganizationMember.user_id == user_id,
            OrganizationMember.is_primary.is_(True),
            OrganizationMember.is_active.is_(True),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_org_and_user(
        self, organization_id: uuid.UUID, user_id: uuid.UUID
    ) -> OrganizationMember | None:
        stmt = select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_id,
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()
