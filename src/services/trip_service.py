"""Propose priced trips and collect the participating growers' decisions."""

import uuid
from datetime import UTC, datetime, time, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from src.models.identity import Factory
from src.models.trip import Trip, TripLot
from src.models.user import User
from src.repositories.trip_repository import TripRepository
from src.schemas.consolidation import ConsolidationPlanRequest
from src.schemas.trip import TripAction, TripCreate, TripRead, TripStatus
from src.services.consolidation_service import (
    DEFAULT_FEEDER_FEE_VND,
    FIRM_MAX_CRATES,
    SOFT_RIPE_MAX_CRATES,
    ConsolidationService,
)
from src.services.factory_scope import member_factory_ids
from src.services.lot_service import can_grower_access_lot
from src.utils import clock
from src.utils.identifiers import format_trip_code
from src.utils.pagination import PaginatedResponse


def _not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy chuyến.", code="TRIP_NOT_FOUND")


def _not_plannable() -> ConflictError:
    return ConflictError("Đề nghị không đủ điều kiện lập chuyến.", code="OFFER_NOT_PLANNABLE")


def _reserved() -> ConflictError:
    return ConflictError("Lô đang thuộc một chuyến khác.", code="LOT_ALREADY_ON_TRIP")


def _not_confirmable(reason: str) -> ConflictError:
    return ConflictError(reason, code="TRIP_NOT_CONFIRMABLE")


def _stale(trip: Trip, now: datetime) -> bool:
    return trip.status == "proposed" and clock.as_utc(trip.first_pickup_at) <= now


def _close(trip: Trip, now: datetime, reason: str | None) -> None:
    trip.status = "cancelled" if reason else "expired"
    trip.closed_reason = reason
    trip.closed_at = now
    for row in trip.lots:
        row.is_active = False


def _read(trip: Trip, user: User, now: datetime) -> TripRead:
    grower = user.role == "grower"
    factory_role = user.role in ("factory_buyer", "factory_kcs")
    status = "expired" if _stale(trip, now) else trip.status
    own_rows = [row for row in trip.lots if grower and can_grower_access_lot(user, row.lot)]
    actions: list[TripAction] = []
    if status == "proposed":
        if any(row.confirmed_at is None for row in own_rows):
            actions.extend(["confirm", "decline"])
        if any(row.confirmed_at for row in own_rows):
            actions.append("cancel")
    if status == "confirmed" and own_rows and now < clock.as_utc(trip.first_pickup_at):
        actions.append("cancel")
    lots = []
    for row in trip.lots:
        own = row in own_rows
        values = {
            key: getattr(row, key)
            for key in (
                "offer_id",
                "lot_id",
                "lot_code",
                "farm_name",
                "province",
                "cultivar",
                "ripeness",
                "net_weight_kg",
                "crates_total",
                "pickup_order",
            )
        }
        for key in ("planned_pickup_at", "planned_departure_at", "confirmed_at"):
            value = getattr(row, key)
            values[key] = clock.as_utc(value) if value else None
        for key in ("solo_cost_vnd", "allocated_freight_vnd"):
            values[key] = getattr(row, key) if own or user.role == "admin" else None
        lots.append(dict(values, is_own=own))
    data = {
        key: getattr(trip, key)
        for key in (
            "id",
            "trip_code",
            "closed_reason",
            "receiving_date",
            "vehicle_class",
            "road_distance_km",
            "estimated_duration_min",
            "routing_provider",
            "total_net_kg",
            "total_gross_cargo_kg",
            "total_crates",
            "crate_limit",
            "peak_hour_ban_warning",
        )
    }
    for key in (
        "planned_arrival_at",
        "first_pickup_at",
        "confirmed_at",
        "closed_at",
        "created_at",
        "updated_at",
    ):
        value = getattr(trip, key)
        data[key] = clock.as_utc(value) if value else None
    return TripRead.model_validate(
        dict(
            data,
            status=status,
            factory={
                "id": trip.factory.id,
                "name": trip.factory.name,
                "province": trip.factory.province,
            },
            lots=lots,
            allowed_actions=actions,
            total_cost_vnd=None if factory_role else trip.total_cost_vnd,
            cost_breakdown=None if factory_role else trip.cost_breakdown,
        )
    )


class TripService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = TripRepository(db)

    async def detail(self, trip_id: uuid.UUID, user: User, *, lock: bool = False) -> Trip:
        trip = await self.repo.get(trip_id, lock=lock)
        if trip is None:
            raise _not_found()
        if user.role == "grower" and not any(
            can_grower_access_lot(user, row.lot) for row in trip.lots
        ):
            raise _not_found()
        if user.role in ("factory_buyer", "factory_kcs") and (
            trip.confirmed_at is None
            or trip.factory_id not in await member_factory_ids(self.db, user)
        ):
            raise _not_found()
        return trip

    async def read(self, trip_id: uuid.UUID, user: User) -> TripRead:
        return _read(await self.detail(trip_id, user), user, clock.now())

    async def list_trips(
        self, user: User, status: TripStatus | None, page: int, page_size: int
    ) -> PaginatedResponse[TripRead]:
        now = clock.now()
        factory_ids = (
            await member_factory_ids(self.db, user)
            if user.role in ("factory_kcs", "factory_buyer")
            else None
        )
        trips, total = await self.repo.list_scoped(user, factory_ids, status, now, page, page_size)
        return PaginatedResponse(
            items=[_read(trip, user, now) for trip in trips],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def change(self, trip_id: uuid.UUID, user: User, action: TripAction) -> TripRead:
        trip = await self.detail(trip_id, user, lock=True)
        now = clock.now()
        if action not in _read(trip, user, now).allowed_actions:
            raise ConflictError("Không thể thực hiện thao tác này.", code="TRIP_NOT_ACTIONABLE")
        if action == "confirm":
            for row in trip.lots:
                if row.confirmed_at is None and can_grower_access_lot(user, row.lot):
                    row.confirmed_at = now
                    row.confirmed_by_user_id = user.id
            if all(row.confirmed_at for row in trip.lots):
                trip.status = "confirmed"
                trip.confirmed_at = now
        else:
            _close(trip, now, "declined" if action == "decline" else "cancelled")
        trip.updated_at = now
        await self.db.flush()
        response = _read(trip, user, now)
        await self.db.commit()
        return response

    async def create(self, payload: TripCreate, user: User) -> TripRead:
        if payload.receiving_date < clock.vn_today():
            raise BadRequestError("Ngày nhận đã qua.", code="RECEIVING_DATE_IN_PAST")
        factory = await self.db.get(Factory, payload.factory_id)
        if factory is None or not factory.is_active:
            raise NotFoundError("Không tìm thấy nhà máy.", code="FACTORY_NOT_FOUND")
        province = factory.province
        user_id = user.id
        offers = await self.repo.offers(payload.offer_ids)
        if len(offers) != len(payload.offer_ids) or any(
            o.status != "confirmed"
            or o.factory_id != payload.factory_id
            or o.demand.receiving_date != payload.receiving_date
            or not o.lot.collection_point_id
            for o in offers
        ):
            raise _not_plannable()
        if not any(can_grower_access_lot(user, o.lot) for o in offers):
            raise ForbiddenError("Bạn không có lô trên chuyến.", code="LOT_ACCESS_FORBIDDEN")
        lot_ids = [o.lot_id for o in offers]
        if await self.repo.occupied(lot_ids):
            raise _reserved()
        req = ConsolidationPlanRequest(
            factory_id=payload.factory_id,
            receiving_date=payload.receiving_date,
            target_arrival_time=payload.target_arrival_time,
            lot_ids=lot_ids,
        )
        plan = await ConsolidationService(self.db).plan(user, req, exact_group=True)
        if await self.repo.occupied(lot_ids):
            raise _reserved()
        if len(plan.trips) != 1 or set(plan.trips[0].offer_ids) != set(payload.offer_ids):
            if plan.unassigned_lots:
                raise _not_confirmable(plan.unassigned_lots[0].reason)
            raise _not_plannable()
        price = plan.trips[0]
        for check in price.constraint_checks:
            if check.status == "blocked":
                if check.code == "weight_limit":
                    raise _not_confirmable("Khối lượng cả sọt vượt tải trọng xe 2.000 kg.")
                raise _not_confirmable(check.detail)
        if price.total_trip_cost_vnd > price.sum_solo_cost_vnd:
            raise _not_confirmable("Chi phí chuyến ghép cao hơn tổng chi phí đi riêng.")
        if price.total_trip_cost_vnd != payload.expected_total_cost_vnd:
            raise ConflictError("Chi phí ước tính đã thay đổi.", code="TRIP_PLAN_CHANGED")
        arrival = datetime.combine(
            payload.receiving_date, time.fromisoformat(payload.target_arrival_time), clock.VN_TZ
        ).astimezone(UTC)
        times = []
        cursor = arrival
        for stop in reversed(price.stops[:-1]):
            departure = cursor - timedelta(minutes=stop.leg_duration_min)
            cursor = departure - timedelta(minutes=stop.loading_minutes)
            times.append((cursor, departure))
        times.reverse()
        old = await self.repo.lock_reservations(lot_ids)
        now = clock.now()
        if cursor <= now:
            raise _not_confirmable("Đã đến hoặc qua giờ đón đầu tiên.")
        for active in old:
            if _stale(active, now):
                _close(active, now, None)
            elif active.status in ("proposed", "confirmed"):
                raise _reserved()
        await self.db.flush()
        rows = {
            o.id: (o, lot, demand, cp)
            for o, lot, demand, cp in await self.repo.eligible(
                factory_id=payload.factory_id,
                receiving_date=payload.receiving_date,
                lot_ids=lot_ids,
            )
            if o.id in price.offer_ids
        }
        if set(rows) != set(price.offer_ids):
            raise _not_plannable()
        current_limit = (
            FIRM_MAX_CRATES
            if all(lot.ripeness == "firm" for _, lot, _, _ in rows.values())
            else SOFT_RIPE_MAX_CRATES
        )
        if price.total_crates > current_limit:
            raise _not_confirmable(f"Tổng số sọt vượt giới hạn {current_limit} sọt.")
        for offer_id, stop in zip(price.offer_ids, price.stops[:-1], strict=True):
            _, lot, _, point = rows[offer_id]
            if point is None:
                raise _not_plannable()
            feeder_cost = 0
            if price.vehicle_class == "truck_2t" and point.feeder_transfer_required:
                feeder_cost = (
                    int(point.estimated_feeder_cost_vnd)
                    if point.estimated_feeder_cost_vnd is not None
                    else DEFAULT_FEEDER_FEE_VND
                )
            if (
                lot.crates_total != stop.crates
                or float(lot.declared_weight_kg) != stop.net_weight_kg
                or float(point.geo_lat) != stop.geo_lat
                or float(point.geo_lng) != stop.geo_lng
                or point.truck_2t_accessible != stop.truck_2t_accessible
                or feeder_cost != stop.feeder_cost_vnd
            ):
                raise ConflictError("Thông tin lập chuyến đã thay đổi.", code="TRIP_PLAN_CHANGED")
        await self.db.refresh(user)
        arrival_time = time.fromisoformat(payload.target_arrival_time)
        if any(
            d.window_start and d.window_end and not d.window_start <= arrival_time <= d.window_end
            for _, _, d, _ in rows.values()
        ):
            raise _not_confirmable("Giờ đến nằm ngoài khung giờ tiếp nhận.")
        if not any(can_grower_access_lot(user, lot) for _, lot, _, _ in rows.values()):
            raise ForbiddenError("Bạn không có lô trên chuyến.", code="LOT_ACCESS_FORBIDDEN")
        trip = Trip(
            id=uuid.uuid4(),
            factory_id=payload.factory_id,
            receiving_date=payload.receiving_date,
            created_by_user_id=user_id,
            status="proposed",
            vehicle_class=price.vehicle_class,
            planned_arrival_at=arrival,
            first_pickup_at=cursor,
            total_net_kg=price.total_net_kg,
            total_gross_cargo_kg=price.total_gross_cargo_kg,
            vehicle_payload_kg=1000 if price.vehicle_class == "truck_1t" else 2000,
            total_crates=price.total_crates,
            crate_limit=current_limit,
            road_distance_km=price.road_distance_km,
            estimated_duration_min=price.estimated_duration_min,
            routing_provider=price.routing_provider,
            total_cost_vnd=price.total_trip_cost_vnd,
            peak_hour_ban_warning=price.peak_hour_ban_warning,
            cost_breakdown=dict(
                base_truck=price.base_truck_cost_vnd,
                extra_stops=price.extra_stops_fee_vnd,
                loading=price.loading_fee_vnd,
                waiting=price.waiting_fee_vnd,
                crate_return=price.crate_return_fee_vnd,
                feeder=price.feeder_transfer_fee_vnd,
                toll=price.estimated_toll_vnd,
            ),
        )
        for idx, (offer_id, allocation, (pickup, departure)) in enumerate(
            zip(price.offer_ids, price.allocations, times, strict=True), 1
        ):
            _, lot, _, _ = rows[offer_id]
            own = can_grower_access_lot(user, lot)
            trip.lots.append(
                TripLot(
                    offer_id=offer_id,
                    lot_id=lot.id,
                    lot=lot,
                    lot_code=lot.lot_code,
                    farm_name=lot.farm_name,
                    province=lot.province,
                    cultivar=lot.cultivar,
                    ripeness=lot.ripeness,
                    net_weight_kg=allocation.net_weight_kg,
                    crates_total=allocation.crates_total,
                    pickup_order=idx,
                    planned_pickup_at=pickup,
                    planned_departure_at=departure,
                    solo_cost_vnd=allocation.solo_cost_vnd,
                    allocated_freight_vnd=allocation.allocated_freight_vnd,
                    is_active=True,
                    confirmed_at=now if own else None,
                    confirmed_by_user_id=user_id if own else None,
                )
            )
        if all(row.confirmed_at for row in trip.lots):
            trip.status = "confirmed"
            trip.confirmed_at = now
        while True:
            trip.trip_code = format_trip_code(province, payload.receiving_date)
            try:
                async with self.db.begin_nested():
                    self.db.add(trip)
                    await self.db.flush()
                break
            except IntegrityError as exc:
                error = str(exc.orig)
                if (
                    "uq_trips_trip_code" in error
                    or "UNIQUE constraint failed: trips.trip_code" in error
                ):
                    continue
                if (
                    "uq_trip_lots_active_lot" in error
                    or "UNIQUE constraint failed: trip_lots.lot_id" in error
                ):
                    raise _reserved() from exc
                raise
        response = await self.read(trip.id, user)
        await self.db.commit()
        return response
