"""Business logic for factory demands: factory scoping, date rules and state changes."""

import uuid
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import Cultivar, DemandStatus, OfferCloseReason, ProcessType, UserRole
from src.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from src.models.demand import FactoryDemand
from src.models.identity import Factory
from src.models.user import User
from src.repositories.demand_repository import FactoryDemandRepository
from src.repositories.identity_repository import FactoryRepository
from src.repositories.offer_repository import LotOfferRepository
from src.schemas.consolidation import RipenessProfile
from src.schemas.demand import DemandCreate, DemandFactoryOption, DemandRead, DemandUpdate
from src.services.factory_scope import member_factory_ids
from src.services.matching_rules import demand_capacity_kg, is_demand_expired
from src.utils import clock
from src.utils.identifiers import format_demand_code, generate_ulid
from src.utils.pagination import PaginatedResponse, calculate_offset

# Terms a standing offer was made on: changing one voids it, and confirmed lots freeze them.
OFFER_TERMS = (
    "cultivar",
    "process_type",
    "price_vnd_kg",
    "receiving_date",
    "accepted_ripeness",
    "min_brix",
    "max_defect_pct",
)


def to_demand_read(demand: FactoryDemand, confirmed_kg: Decimal) -> DemandRead:
    """Map a FactoryDemand (with preloaded factory) into DemandRead."""
    return DemandRead(
        id=demand.id,
        demand_code=demand.demand_code,
        factory_id=demand.factory_id,
        factory_name=demand.factory.name,
        factory_code=demand.factory.factory_code,
        factory_province=demand.factory.province,
        created_by_user_id=demand.created_by_user_id,
        cultivar=Cultivar(demand.cultivar),
        process_type=ProcessType(demand.process_type),
        quantity_kg=demand.quantity_kg,
        quantity_tolerance_pct=demand.quantity_tolerance_pct,
        receiving_date=demand.receiving_date,
        window_start=demand.window_start,
        window_end=demand.window_end,
        price_vnd_kg=demand.price_vnd_kg,
        respond_by=demand.respond_by,
        accepted_ripeness=cast(list[RipenessProfile], demand.accepted_ripeness),
        min_brix=demand.min_brix,
        max_defect_pct=demand.max_defect_pct,
        notes=demand.notes,
        status=DemandStatus(demand.status),
        is_expired=is_demand_expired(demand),
        confirmed_kg=confirmed_kg,
        remaining_kg=max(demand.quantity_kg - confirmed_kg, Decimal(0)),
        created_at=demand.created_at,
        updated_at=demand.updated_at,
    )


def _column_values(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: value.value if isinstance(value, StrEnum) else value for name, value in values.items()
    }


def check_demand_terms(
    factory: Factory,
    terms: Mapping[str, Any],
    *,
    check_receiving_date: bool,
    check_respond_by: bool,
) -> None:
    """Validate the rules that need the factory profile, several fields, or the current time."""
    if terms["cultivar"] not in factory.accepted_cultivars:
        raise BadRequestError(
            "Xưởng chưa khai nhận giống xoài này.",
            code="CULTIVAR_NOT_ACCEPTED",
        )
    if terms["process_type"] not in factory.process_types:
        raise BadRequestError(
            "Xưởng chưa khai dây chuyền chế biến này.",
            code="PROCESS_TYPE_NOT_ACCEPTED",
        )

    receiving_date = terms["receiving_date"]
    if check_receiving_date and receiving_date < clock.vn_today():
        raise BadRequestError(
            "Ngày nhận hàng phải từ hôm nay trở đi.",
            code="RECEIVING_DATE_IN_PAST",
        )

    start, end = terms["window_start"], terms["window_end"]
    if (start is None) != (end is None) or (start is not None and end <= start):
        raise BadRequestError(
            "Khung giờ nhận cần đủ giờ bắt đầu và kết thúc, giờ kết thúc sau giờ bắt đầu.",
            code="RECEIVING_WINDOW_INVALID",
        )

    respond_by: datetime | None = terms["respond_by"]
    if respond_by is None:
        return
    respond_by = clock.as_utc(respond_by)
    if check_respond_by and respond_by <= clock.now():
        raise BadRequestError(
            "Hạn phản hồi phải ở tương lai.",
            code="RESPOND_BY_IN_PAST",
        )
    if clock.vn_date(respond_by) > receiving_date:
        raise BadRequestError(
            "Hạn phản hồi không được sau ngày nhận hàng.",
            code="RESPOND_BY_AFTER_RECEIVING_DATE",
        )


def _terms_changed(demand: FactoryDemand, merged: Mapping[str, Any]) -> bool:
    def differs(name: str) -> bool:
        if name == "accepted_ripeness":
            return set(merged[name]) != set(demand.accepted_ripeness)
        return bool(merged[name] != getattr(demand, name))

    return any(differs(name) for name in OFFER_TERMS)


def _has_confirmed_lots() -> ConflictError:
    return ConflictError(
        "Nhu cầu đã chốt lô nên không thể huỷ hoặc đổi điều kiện thu mua.",
        code="DEMAND_HAS_CONFIRMED_LOTS",
    )


def _demand_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy nhu cầu thu mua.", code="DEMAND_NOT_FOUND")


def _factory_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy xưởng.", code="FACTORY_NOT_FOUND")


class DemandService:
    """Application service for factory demands."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.demand_repo = FactoryDemandRepository(db)
        self.factory_repo = FactoryRepository(db)
        self.offer_repo = LotOfferRepository(db)

    async def _read_scope(self, user: User) -> tuple[list[uuid.UUID] | None, datetime | None]:
        """Return (factory_ids, open_to_growers_at) for the user's role."""
        if user.role == UserRole.ADMIN.value:
            return None, None
        if user.role == UserRole.GROWER.value:
            return None, clock.now()
        return await member_factory_ids(self.db, user), None

    async def find(
        self, demand_id: uuid.UUID, user: User, *, for_update: bool = False
    ) -> FactoryDemand:
        """Fetch one demand the user may see, or raise DEMAND_NOT_FOUND."""
        factory_ids, open_to_growers_at = await self._read_scope(user)
        demand = await self.demand_repo.get_scoped(
            demand_id,
            factory_ids=factory_ids,
            open_to_growers_at=open_to_growers_at,
            for_update=for_update,
        )
        if demand is None:
            raise _demand_not_found()
        return demand

    async def _find_open_for_write(self, demand_id: uuid.UUID, user: User) -> FactoryDemand:
        demand = await self.find(demand_id, user, for_update=True)
        if demand.status != DemandStatus.OPEN.value:
            raise ConflictError(
                "Nhu cầu này không còn mở nên không thể thay đổi.",
                code="DEMAND_NOT_OPEN",
            )
        return demand

    async def _read(self, demand: FactoryDemand) -> DemandRead:
        return to_demand_read(demand, await self.offer_repo.confirmed_kg(demand.id))

    async def _reload(self, demand_id: uuid.UUID) -> DemandRead:
        demand = await self.demand_repo.get_scoped(demand_id)
        if demand is None:  # pragma: no cover - defensive guard
            raise _demand_not_found()
        return await self._read(demand)

    async def _factory_for_new_demand(self, requested_id: uuid.UUID | None, user: User) -> Factory:
        options = await self._postable_factories(user)
        if requested_id is not None:
            factory = next((item for item in options if item.id == requested_id), None)
            if factory is None:
                raise _factory_not_found()
            return factory
        if user.role == UserRole.ADMIN.value or len(options) != 1:
            raise BadRequestError("Vui lòng chọn xưởng nhận hàng.", code="FACTORY_REQUIRED")
        return options[0]

    async def _postable_factories(self, user: User) -> list[Factory]:
        is_admin = user.role == UserRole.ADMIN.value
        factories = await self.factory_repo.list_active(
            None if is_admin else await member_factory_ids(self.db, user)
        )
        if not factories and not is_admin:
            raise ForbiddenError(
                "Xưởng của tài khoản đang ngừng hoạt động.",
                code="FACTORY_INACTIVE",
            )
        return factories

    async def list_factory_options(self, user: User) -> list[DemandFactoryOption]:
        """Return the active factories in the user's scope (all of them for an admin)."""
        return [
            DemandFactoryOption.model_validate(item)
            for item in await self._postable_factories(user)
        ]

    async def create_demand(self, payload: DemandCreate, user: User) -> DemandRead:
        """Post a new open demand for a factory in the user's scope."""
        user_id = user.id
        factory = await self._factory_for_new_demand(payload.factory_id, user)
        terms = _column_values(payload.model_dump(exclude={"factory_id"}))
        check_demand_terms(factory, terms, check_receiving_date=True, check_respond_by=True)

        receiving_date = payload.receiving_date
        # The sequence sits after the last dash, so slicing it off leaves the shared prefix.
        prefix = format_demand_code(factory.province, receiving_date, 0).rsplit("-", 1)[0]
        sequence = await self.demand_repo.count_by_code_prefix(f"{prefix}-") + 1
        demand_code = format_demand_code(factory.province, receiving_date, sequence)

        demand = FactoryDemand(
            demand_code=demand_code,
            factory_id=factory.id,
            created_by_user_id=user_id,
            status=DemandStatus.OPEN.value,
            **terms,
        )
        self.demand_repo.add(demand)
        try:
            await self.demand_repo.commit()
        except IntegrityError:
            await self.demand_repo.rollback()
            # Retry once if concurrent request collided on sequential demand_code suffix.
            demand.demand_code = f"{demand_code}-{generate_ulid()[-4:]}"
            self.demand_repo.add(demand)
            await self.demand_repo.commit()

        return await self._reload(demand.id)

    async def list_demands(
        self,
        user: User,
        *,
        status: DemandStatus | None = None,
        cultivar: Cultivar | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[DemandRead]:
        """Return the demands visible to the user."""
        factory_ids, open_to_growers_at = await self._read_scope(user)
        demands, total = await self.demand_repo.list_paginated(
            status=status,
            cultivar=cultivar,
            factory_ids=factory_ids,
            open_to_growers_at=open_to_growers_at,
            offset=calculate_offset(page, page_size),
            limit=page_size,
        )
        confirmed = await self.offer_repo.confirmed_kg_by_demand([d.id for d in demands])
        return PaginatedResponse(
            items=[to_demand_read(d, confirmed.get(d.id, Decimal(0))) for d in demands],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_demand(self, demand_id: uuid.UUID, user: User) -> DemandRead:
        """Return one demand visible to the user."""
        return await self._read(await self.find(demand_id, user))

    async def update_demand(
        self, demand_id: uuid.UUID, payload: DemandUpdate, user: User
    ) -> DemandRead:
        """Apply a partial update to an open demand after revalidating the merged result."""
        demand = await self._find_open_for_write(demand_id, user)
        changes = _column_values(payload.model_dump(exclude_unset=True))
        if changes:
            merged = {name: getattr(demand, name) for name in DemandUpdate.model_fields}
            merged.update(changes)
            # Validate before touching the ORM object so a rejected patch leaves nothing dirty.
            check_demand_terms(
                demand.factory,
                merged,
                check_receiving_date=merged["receiving_date"] != demand.receiving_date,
                check_respond_by=(
                    demand.respond_by is None
                    or merged["respond_by"] is None
                    or clock.as_utc(merged["respond_by"]) != clock.as_utc(demand.respond_by)
                ),
            )
            confirmed_kg = await self.offer_repo.confirmed_kg(demand.id)
            reoffer = _terms_changed(demand, merged)
            if reoffer and confirmed_kg > 0:
                raise _has_confirmed_lots()
            capacity = demand_capacity_kg(merged["quantity_kg"], merged["quantity_tolerance_pct"])
            if capacity < confirmed_kg:
                raise ConflictError(
                    "Khối lượng cần kèm dung sai không được thấp hơn phần đã chốt.",
                    code="QUANTITY_BELOW_CONFIRMED",
                )
            if reoffer:
                await self.offer_repo.void_live(
                    OfferCloseReason.DEMAND_CHANGED, demand_id=demand.id
                )
            for name, value in changes.items():
                setattr(demand, name, value)
            await self.demand_repo.commit()
        return await self._reload(demand_id)

    async def set_status(
        self, demand_id: uuid.UUID, status: DemandStatus, user: User
    ) -> DemandRead:
        """Move an open demand to closed or cancelled, ending its pending offers."""
        demand = await self._find_open_for_write(demand_id, user)
        if status == DemandStatus.CANCELLED and await self.offer_repo.confirmed_kg(demand.id) > 0:
            raise _has_confirmed_lots()
        await self.offer_repo.void_live(OfferCloseReason.DEMAND_CLOSED, demand_id=demand.id)
        demand.status = status.value
        await self.demand_repo.commit()
        return await self._reload(demand_id)
