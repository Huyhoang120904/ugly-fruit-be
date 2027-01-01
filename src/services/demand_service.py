"""Business logic for factory demands: factory scoping, date rules and state changes."""

import uuid
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import Cultivar, DemandStatus, ProcessType, UserRole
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
from src.repositories.identity_repository import (
    FactoryRepository,
    OrganizationMemberRepository,
)
from src.schemas.consolidation import RipenessProfile
from src.schemas.demand import DemandCreate, DemandFactoryOption, DemandRead, DemandUpdate
from src.utils import clock
from src.utils.identifiers import format_demand_code, generate_ulid
from src.utils.pagination import PaginatedResponse, calculate_offset


def is_demand_expired(demand: FactoryDemand) -> bool:
    """An open demand growers no longer see because its deadline or receiving date passed."""
    if demand.status != DemandStatus.OPEN.value:
        return False
    if demand.receiving_date < clock.vn_today():
        return True
    return demand.respond_by is not None and clock.as_utc(demand.respond_by) <= clock.now()


def to_demand_read(demand: FactoryDemand) -> DemandRead:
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


def _demand_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy nhu cầu thu mua.", code="DEMAND_NOT_FOUND")


def _factory_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy xưởng.", code="FACTORY_NOT_FOUND")


class DemandService:
    """Application service for factory demands."""

    def __init__(self, db: AsyncSession) -> None:
        self.demand_repo = FactoryDemandRepository(db)
        self.factory_repo = FactoryRepository(db)
        self.member_repo = OrganizationMemberRepository(db)

    async def _member_factory_ids(self, user: User) -> list[uuid.UUID]:
        """Factories a buyer or KCS user may act for. Never empty."""
        member = await self.member_repo.get_primary_for_user(user.id)
        factory_ids: list[uuid.UUID] = []
        if member is not None:
            if member.scoped_factory_id is not None:
                factory_ids = [member.scoped_factory_id]
            else:
                factory_ids = await self.factory_repo.list_ids_by_org(member.organization_id)
        if not factory_ids:
            raise ForbiddenError(
                "Tài khoản chưa được gắn với xưởng nào.",
                code="FACTORY_SCOPE_MISSING",
            )
        return factory_ids

    async def _read_scope(self, user: User) -> tuple[list[uuid.UUID] | None, datetime | None]:
        """Return (factory_ids, open_to_growers_at) for the user's role."""
        if user.role == UserRole.ADMIN.value:
            return None, None
        if user.role == UserRole.GROWER.value:
            return None, clock.now()
        return await self._member_factory_ids(user), None

    async def _find(
        self, demand_id: uuid.UUID, user: User, *, for_update: bool = False
    ) -> FactoryDemand:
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
        demand = await self._find(demand_id, user, for_update=True)
        if demand.status != DemandStatus.OPEN.value:
            raise ConflictError(
                "Nhu cầu này không còn mở nên không thể thay đổi.",
                code="DEMAND_NOT_OPEN",
            )
        return demand

    async def _reload(self, demand_id: uuid.UUID) -> DemandRead:
        demand = await self.demand_repo.get_scoped(demand_id)
        if demand is None:  # pragma: no cover - defensive guard
            raise _demand_not_found()
        return to_demand_read(demand)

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
            None if is_admin else await self._member_factory_ids(user)
        )
        if not factories and not is_admin:
            raise ForbiddenError(
                "Xưởng của tài khoản đang ngừng hoạt động.",
                code="FACTORY_INACTIVE",
            )
        return factories

    async def list_factory_options(self, user: User) -> list[DemandFactoryOption]:
        """Return the active factories the user may post demands for."""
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
        return PaginatedResponse(
            items=[to_demand_read(demand) for demand in demands],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_demand(self, demand_id: uuid.UUID, user: User) -> DemandRead:
        """Return one demand visible to the user."""
        return to_demand_read(await self._find(demand_id, user))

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
            for name, value in changes.items():
                setattr(demand, name, value)
            await self.demand_repo.commit()
        return await self._reload(demand_id)

    async def set_status(
        self, demand_id: uuid.UUID, status: DemandStatus, user: User
    ) -> DemandRead:
        """Move an open demand to closed or cancelled."""
        demand = await self._find_open_for_write(demand_id, user)
        demand.status = status.value
        await self.demand_repo.commit()
        return await self._reload(demand_id)
