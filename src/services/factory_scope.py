"""Which factories a factory-side account may act for."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import ForbiddenError
from src.models.user import User
from src.repositories.identity_repository import (
    FactoryRepository,
    OrganizationMemberRepository,
)


async def member_factory_ids(db: AsyncSession, user: User) -> list[uuid.UUID]:
    """Factories a buyer or KCS user may act for. Never empty."""
    member = await OrganizationMemberRepository(db).get_primary_for_user(user.id)
    factory_ids: list[uuid.UUID] = []
    if member is not None:
        if member.scoped_factory_id is not None:
            factory_ids = [member.scoped_factory_id]
        else:
            factory_ids = await FactoryRepository(db).list_ids_by_org(member.organization_id)
    if not factory_ids:
        raise ForbiddenError(
            "Tài khoản chưa được gắn với xưởng nào.",
            code="FACTORY_SCOPE_MISSING",
        )
    return factory_ids
