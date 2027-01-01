"""Async SQLAlchemy repository for factory demands."""

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import selectinload

from src.core.enums import Cultivar, DemandStatus
from src.models.demand import FactoryDemand
from src.repositories.base import BaseRepository
from src.utils import clock


def _scope_filters(
    factory_ids: list[uuid.UUID] | None,
    open_to_growers_at: datetime | None,
) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = []
    if factory_ids is not None:
        filters.append(FactoryDemand.factory_id.in_(factory_ids))
    if open_to_growers_at is not None:
        filters.extend(
            [
                FactoryDemand.status == DemandStatus.OPEN.value,
                FactoryDemand.receiving_date >= clock.vn_date(open_to_growers_at),
                or_(
                    FactoryDemand.respond_by.is_(None),
                    FactoryDemand.respond_by > open_to_growers_at,
                ),
            ]
        )
    return filters


class FactoryDemandRepository(BaseRepository[FactoryDemand]):
    """Data access for factory demands.

    `factory_ids` limits rows to those factories (None means no limit).
    `open_to_growers_at` limits rows to what a grower may see at that instant.
    """

    model = FactoryDemand

    async def get_scoped(
        self,
        demand_id: uuid.UUID,
        *,
        factory_ids: list[uuid.UUID] | None = None,
        open_to_growers_at: datetime | None = None,
        for_update: bool = False,
    ) -> FactoryDemand | None:
        """Fetch one in-scope demand with its factory, optionally locking the row."""
        stmt = (
            select(FactoryDemand)
            .where(
                FactoryDemand.id == demand_id,
                *_scope_filters(factory_ids, open_to_growers_at),
            )
            .options(selectinload(FactoryDemand.factory))
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def count_by_code_prefix(self, prefix: str) -> int:
        """Count existing demands sharing a demand_code prefix."""
        stmt = select(func.count(FactoryDemand.id)).where(
            FactoryDemand.demand_code.like(f"{prefix}%")
        )
        result = await self.db.execute(stmt)
        return int(result.scalar_one())

    async def list_paginated(
        self,
        *,
        status: DemandStatus | None = None,
        cultivar: Cultivar | None = None,
        factory_ids: list[uuid.UUID] | None = None,
        open_to_growers_at: datetime | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[FactoryDemand], int]:
        """Growers get the soonest receiving date first; everyone else gets newest first."""
        filters = _scope_filters(factory_ids, open_to_growers_at)
        if status is not None:
            filters.append(FactoryDemand.status == status.value)
        if cultivar is not None:
            filters.append(FactoryDemand.cultivar == cultivar.value)

        count_stmt = select(func.count(FactoryDemand.id)).where(*filters)
        total = int((await self.db.execute(count_stmt)).scalar_one())

        newest_first = (FactoryDemand.created_at.desc(), FactoryDemand.id.desc())
        ordering = (
            (FactoryDemand.receiving_date.asc(), *newest_first)
            if open_to_growers_at is not None
            else newest_first
        )
        items_stmt = (
            select(FactoryDemand)
            .where(*filters)
            .options(selectinload(FactoryDemand.factory))
            .order_by(*ordering)
            .offset(offset)
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        demands = list((await self.db.execute(items_stmt)).scalars().all())
        return demands, total
