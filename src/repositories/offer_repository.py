"""Async SQLAlchemy repository for whole-lot offers."""

import uuid
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func, not_, or_, select, update
from sqlalchemy.orm import selectinload

from src.core.enums import DemandStatus, OfferCloseReason, OfferGroup, OfferStatus
from src.models.demand import FactoryDemand
from src.models.lot import Lot
from src.models.offer import LotOffer
from src.repositories.base import BaseRepository
from src.repositories.lot_repository import grower_lot_filter
from src.utils import clock

# Still waiting for one of the two sides.
PENDING_STATUSES = (OfferStatus.INVITED.value, OfferStatus.OFFERED.value)
# Standing offers: a pair may have only one of these.
LIVE_STATUSES = (*PENDING_STATUSES, OfferStatus.CONFIRMED.value)

_RELATIONS = (
    selectinload(LotOffer.lot),
    selectinload(LotOffer.demand).selectinload(FactoryDemand.factory),
    selectinload(LotOffer.grading_card),
)


def _expired_filter(moment: datetime) -> ColumnElement[bool]:
    """SQL form of `matching_rules.is_offer_expired`; needs a join to FactoryDemand."""
    date_passed = FactoryDemand.receiving_date < clock.vn_date(moment)
    return or_(
        and_(LotOffer.status == OfferStatus.OFFERED.value, date_passed),
        and_(
            LotOffer.status == OfferStatus.INVITED.value,
            FactoryDemand.status == DemandStatus.OPEN.value,
            or_(
                date_passed,
                and_(FactoryDemand.respond_by.is_not(None), FactoryDemand.respond_by <= moment),
            ),
        ),
    )


def _group_filter(group: OfferGroup, moment: datetime) -> ColumnElement[bool]:
    if group == OfferGroup.CONFIRMED:
        return LotOffer.status == OfferStatus.CONFIRMED.value
    pending = LotOffer.status.in_(PENDING_STATUSES)
    if group == OfferGroup.OPEN:
        return and_(pending, not_(_expired_filter(moment)))
    return or_(LotOffer.status.not_in(LIVE_STATUSES), _expired_filter(moment))


class LotOfferRepository(BaseRepository[LotOffer]):
    """Data access for lot offers."""

    model = LotOffer

    async def get_view(self, offer_id: uuid.UUID) -> LotOffer | None:
        """Fetch one offer with its lot, demand, factory and stored card."""
        stmt = (
            select(LotOffer)
            .where(LotOffer.id == offer_id)
            .options(*_RELATIONS)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_for_update(self, offer_id: uuid.UUID) -> LotOffer | None:
        """Lock one offer row. Callers lock its lot and demand first."""
        stmt = (
            select(LotOffer)
            .where(LotOffer.id == offer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def find_live_pair(self, lot_id: uuid.UUID, demand_id: uuid.UUID) -> LotOffer | None:
        stmt = select(LotOffer).where(
            LotOffer.lot_id == lot_id,
            LotOffer.demand_id == demand_id,
            LotOffer.status.in_(LIVE_STATUSES),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_live_for_demand(self, demand_id: uuid.UUID) -> list[LotOffer]:
        stmt = (
            select(LotOffer)
            .where(LotOffer.demand_id == demand_id, LotOffer.status.in_(LIVE_STATUSES))
            .execution_options(populate_existing=True)
        )
        return list((await self.db.execute(stmt)).scalars().all())

    async def list_paginated(
        self,
        *,
        group: OfferGroup | None = None,
        demand_id: uuid.UUID | None = None,
        factory_ids: list[uuid.UUID] | None = None,
        owner: tuple[uuid.UUID, uuid.UUID | None] | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[LotOffer], int]:
        """Newest first. `factory_ids` or `owner` (grower user, org) limits the rows."""
        filters: list[ColumnElement[bool]] = []
        if group is not None:
            filters.append(_group_filter(group, clock.now()))
        if demand_id is not None:
            filters.append(LotOffer.demand_id == demand_id)
        if factory_ids is not None:
            filters.append(LotOffer.factory_id.in_(factory_ids))
        if owner is not None:
            filters.append(grower_lot_filter(*owner))

        base = (
            select(LotOffer)
            .join(FactoryDemand, LotOffer.demand_id == FactoryDemand.id)
            .join(Lot, LotOffer.lot_id == Lot.id)
            .where(*filters)
        )
        count_stmt = base.with_only_columns(func.count(LotOffer.id))
        total = int((await self.db.execute(count_stmt)).scalar_one())

        items_stmt = (
            base.options(*_RELATIONS)
            .order_by(LotOffer.created_at.desc(), LotOffer.id.desc())
            .offset(offset)
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        offers = list((await self.db.execute(items_stmt)).scalars().all())
        return offers, total

    async def confirmed_kg_by_demand(
        self, demand_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, Decimal]:
        """Confirmed weight per demand; demands with nothing confirmed are absent."""
        stmt = (
            select(LotOffer.demand_id, func.sum(LotOffer.weight_kg))
            .where(
                LotOffer.demand_id.in_(demand_ids),
                LotOffer.status == OfferStatus.CONFIRMED.value,
            )
            .group_by(LotOffer.demand_id)
        )
        rows = (await self.db.execute(stmt)).all()
        # SQLite sums as floating point, so restore the column's two decimals.
        return {demand_id: Decimal(total).quantize(Decimal("0.01")) for demand_id, total in rows}

    async def confirmed_kg(self, demand_id: uuid.UUID) -> Decimal:
        totals = await self.confirmed_kg_by_demand([demand_id])
        return totals.get(demand_id, Decimal(0))

    async def void_live(
        self,
        reason: OfferCloseReason,
        *,
        lot_id: uuid.UUID | None = None,
        demand_id: uuid.UUID | None = None,
        keep_id: uuid.UUID | None = None,
    ) -> None:
        """Void the pending offers of one lot or one demand. Confirmed offers are kept."""
        if lot_id is None and demand_id is None:
            raise ValueError("void_live needs a lot or a demand.")
        filters: list[ColumnElement[bool]] = [LotOffer.status.in_(PENDING_STATUSES)]
        if lot_id is not None:
            filters.append(LotOffer.lot_id == lot_id)
        if demand_id is not None:
            filters.append(LotOffer.demand_id == demand_id)
        if keep_id is not None:
            filters.append(LotOffer.id != keep_id)
        await self.db.execute(
            update(LotOffer)
            .where(*filters)
            .values(status=OfferStatus.VOIDED.value, closed_reason=reason.value)
        )
