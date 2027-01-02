"""Async SQLAlchemy repositories for Lot and GradingCardRevision models."""

import uuid
from collections.abc import Collection
from datetime import date

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import selectinload

from src.core.enums import Cultivar, GradingCardStatus, LotStatus
from src.models.lot import GradingCardRevision, Lot
from src.repositories.base import BaseRepository

# Every card handed out carries its factory's name.
_WITH_CARDS = selectinload(Lot.grading_cards).selectinload(GradingCardRevision.factory)


def grower_lot_filter(user_id: uuid.UUID, organization_id: uuid.UUID | None) -> ColumnElement[bool]:
    """SQL form of `can_grower_access_lot`: lots the grower created or their organization owns."""
    if organization_id is None:
        return Lot.created_by_user_id == user_id
    return or_(Lot.organization_id == organization_id, Lot.created_by_user_id == user_id)


class LotRepository(BaseRepository[Lot]):
    """Data access operations for mango intake lots."""

    model = Lot

    async def get_by_draft_id(self, draft_id: uuid.UUID) -> Lot | None:
        """Fetch a lot by offline PWA idempotency draft_id."""
        stmt = (
            select(Lot)
            .where(Lot.draft_id == draft_id)
            .options(_WITH_CARDS)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_detail(self, lot_id: uuid.UUID) -> Lot | None:
        """Fetch a lot with eager-loaded grading card revision history."""
        stmt = (
            select(Lot)
            .where(Lot.id == lot_id)
            .options(_WITH_CARDS)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_for_update(self, lot_id: uuid.UUID) -> Lot | None:
        """Fetch a lot row with SELECT ... FOR UPDATE and fresh grading cards."""
        stmt = (
            select(Lot)
            .where(Lot.id == lot_id)
            .options(_WITH_CARDS)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def count_by_code_prefix(self, prefix: str) -> int:
        """Count existing lots sharing a lot_code prefix."""
        stmt = select(func.count(Lot.id)).where(Lot.lot_code.like(f"{prefix}%"))
        result = await self.db.execute(stmt)
        return int(result.scalar_one())

    async def list_matchable(
        self,
        *,
        cultivar: str,
        ripeness: Collection[str],
        harvested_on_or_before: date,
        statuses: Collection[str],
        owner: tuple[uuid.UUID, uuid.UUID | None] | None = None,
    ) -> list[Lot]:
        """Whole lots worth checking against a demand, optionally one grower's (user, org)."""
        filters = [
            Lot.cultivar == cultivar,
            Lot.ripeness.in_(ripeness),
            Lot.harvest_date <= harvested_on_or_before,
            Lot.status.in_(statuses),
            Lot.available_weight_kg == Lot.declared_weight_kg,
        ]
        if owner is not None:
            filters.append(grower_lot_filter(*owner))
        stmt = select(Lot).where(*filters).execution_options(populate_existing=True)
        return list((await self.db.execute(stmt)).scalars().all())

    async def list_paginated(
        self,
        *,
        status: LotStatus | None = None,
        cultivar: Cultivar | None = None,
        search: str | None = None,
        organization_id: uuid.UUID | None = None,
        created_by_user_id: uuid.UUID | None = None,
        include_cancelled: bool = True,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Lot], int]:
        """Query filtered paginated lots with eager-loaded grading cards (no N+1)."""
        filters = []
        if status is not None:
            filters.append(Lot.status == status.value)
        if not include_cancelled:
            filters.append(Lot.status != LotStatus.CANCELLED.value)
        if cultivar is not None:
            filters.append(Lot.cultivar == cultivar.value)
        if organization_id is not None and created_by_user_id is not None:
            filters.append(
                or_(
                    Lot.organization_id == organization_id,
                    Lot.created_by_user_id == created_by_user_id,
                )
            )
        elif organization_id is not None:
            filters.append(Lot.organization_id == organization_id)
        elif created_by_user_id is not None:
            filters.append(Lot.created_by_user_id == created_by_user_id)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            filters.append(
                or_(
                    Lot.lot_code.ilike(pattern),
                    Lot.farm_name.ilike(pattern),
                    Lot.province.ilike(pattern),
                    Lot.public_ulid.ilike(pattern),
                )
            )

        count_stmt = select(func.count(Lot.id)).where(*filters)
        total = int((await self.db.execute(count_stmt)).scalar_one())

        items_stmt = (
            select(Lot)
            .where(*filters)
            .options(_WITH_CARDS)
            .order_by(Lot.created_at.desc(), Lot.id.desc())
            .offset(offset)
            .limit(limit)
        )
        lots = list((await self.db.execute(items_stmt)).scalars().all())
        return lots, total


class GradingCardRepository(BaseRepository[GradingCardRevision]):
    """Data access operations for append-only grading card revisions."""

    model = GradingCardRevision

    async def get_with_factory(self, card_id: uuid.UUID) -> GradingCardRevision | None:
        """Fetch one card, fresh, with its factory."""
        stmt = (
            select(GradingCardRevision)
            .where(GradingCardRevision.id == card_id)
            .options(selectinload(GradingCardRevision.factory))
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_signed(
        self, lot_ids: Collection[uuid.UUID], factory_ids: Collection[uuid.UUID]
    ) -> list[GradingCardRevision]:
        """Signed cards of these lots made for these factories, newest revision first."""
        stmt = (
            select(GradingCardRevision)
            .where(
                GradingCardRevision.lot_id.in_(lot_ids),
                GradingCardRevision.factory_id.in_(factory_ids),
                GradingCardRevision.status == GradingCardStatus.SIGNED.value,
            )
            .order_by(GradingCardRevision.revision.desc())
            .execution_options(populate_existing=True)
        )
        return list((await self.db.execute(stmt)).scalars().all())

    async def get_max_revision(self, lot_id: uuid.UUID) -> int:
        """Return the highest revision number for a lot, or 0 if none exist."""
        stmt = select(func.coalesce(func.max(GradingCardRevision.revision), 0)).where(
            GradingCardRevision.lot_id == lot_id
        )
        result = await self.db.execute(stmt)
        return int(result.scalar_one())
