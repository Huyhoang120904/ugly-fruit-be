"""Trip availability queries shared by planning and reservation."""

import uuid
from datetime import date, datetime

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.models.demand import FactoryDemand
from src.models.identity import CollectionPoint
from src.models.lot import Lot
from src.models.offer import LotOffer
from src.models.trip import Trip, TripLot
from src.models.user import User
from src.repositories.lot_repository import grower_lot_filter
from src.utils import clock
from src.utils.pagination import calculate_offset


class TripRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def eligible(
        self,
        *,
        factory_id: uuid.UUID | None = None,
        receiving_date: date | None = None,
        lot_ids: list[uuid.UUID] | None = None,
    ) -> list[tuple[LotOffer, Lot, FactoryDemand, CollectionPoint | None]]:
        active = (
            select(TripLot.id)
            .join(Trip, Trip.id == TripLot.trip_id)
            .where(
                TripLot.lot_id == Lot.id,
                TripLot.is_active.is_(True),
                or_(
                    Trip.status == "confirmed",
                    (Trip.status == "proposed") & (Trip.first_pickup_at > clock.now()),
                ),
            )
            .exists()
        )
        stmt = (
            select(LotOffer, Lot, FactoryDemand, CollectionPoint)
            .join(Lot, Lot.id == LotOffer.lot_id)
            .join(FactoryDemand, FactoryDemand.id == LotOffer.demand_id)
            .outerjoin(CollectionPoint, CollectionPoint.id == Lot.collection_point_id)
            .where(
                LotOffer.status == "confirmed",
                FactoryDemand.receiving_date >= clock.vn_today(),
                ~active,
            )
            .order_by(Lot.harvest_date, Lot.id)
            .execution_options(populate_existing=True)
        )
        if factory_id is not None:
            stmt = stmt.where(LotOffer.factory_id == factory_id)
        if receiving_date is not None:
            stmt = stmt.where(FactoryDemand.receiving_date == receiving_date)
        if lot_ids is not None:
            stmt = stmt.where(Lot.id.in_(lot_ids))
        return [(offer, lot, demand, cp) for offer, lot, demand, cp in await self.db.execute(stmt)]

    async def get(self, trip_id: uuid.UUID, *, lock: bool = False) -> Trip | None:
        stmt = (
            select(Trip)
            .where(Trip.id == trip_id)
            .options(selectinload(Trip.factory), selectinload(Trip.lots).selectinload(TripLot.lot))
            .execution_options(populate_existing=True)
        )
        return await self.db.scalar(stmt.with_for_update() if lock else stmt)

    async def list_scoped(
        self,
        user: User,
        factory_ids: list[uuid.UUID] | None,
        status: str | None,
        now: datetime,
        page: int,
        page_size: int,
    ) -> tuple[list[Trip], int]:
        stmt = select(Trip)
        if user.role == "grower":
            stmt = stmt.where(
                Trip.lots.any(TripLot.lot.has(grower_lot_filter(user.id, user.primary_org_id)))
            )
        if factory_ids is not None:
            stmt = stmt.where(
                Trip.confirmed_at.is_not(None),
                Trip.factory_id.in_(factory_ids),
            )
        if status:
            stmt = stmt.where(
                case(
                    ((Trip.status == "proposed") & (Trip.first_pickup_at <= now), "expired"),
                    else_=Trip.status,
                )
                == status
            )
        total = await self.db.scalar(select(func.count()).select_from(stmt.subquery()))
        stmt = (
            stmt.options(
                selectinload(Trip.factory), selectinload(Trip.lots).selectinload(TripLot.lot)
            )
            .order_by(Trip.planned_arrival_at.desc(), Trip.id)
            .offset(calculate_offset(page, page_size))
            .limit(page_size)
        )
        return list(await self.db.scalars(stmt)), total or 0

    async def offers(self, offer_ids: list[uuid.UUID]) -> list[LotOffer]:
        return list(
            await self.db.scalars(
                select(LotOffer)
                .where(LotOffer.id.in_(offer_ids))
                .options(selectinload(LotOffer.lot), selectinload(LotOffer.demand))
            )
        )

    async def lock_reservations(self, lot_ids: list[uuid.UUID]) -> list[Trip]:
        await self.db.execute(
            select(Lot.id).where(Lot.id.in_(lot_ids)).order_by(Lot.id).with_for_update()
        )
        old_ids = select(TripLot.trip_id).where(
            TripLot.is_active.is_(True), TripLot.lot_id.in_(lot_ids)
        )
        old = await self.db.scalars(
            select(Trip)
            .where(Trip.id.in_(old_ids))
            .order_by(Trip.id)
            .with_for_update()
            .options(selectinload(Trip.lots))
            .execution_options(populate_existing=True)
        )
        return list(old)

    async def occupied(self, lot_ids: list[uuid.UUID]) -> bool:
        return bool(
            await self.db.scalar(
                select(TripLot.id)
                .join(Trip, Trip.id == TripLot.trip_id)
                .where(
                    TripLot.is_active.is_(True),
                    TripLot.lot_id.in_(lot_ids),
                    (Trip.status == "confirmed")
                    | ((Trip.status == "proposed") & (Trip.first_pickup_at > clock.now())),
                )
                .limit(1)
            )
        )
