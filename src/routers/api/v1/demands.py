"""API v1 HTTP routes for factory demands."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from src.core.enums import Cultivar, DemandStatus, UserRole
from src.dependencies.auth import get_current_user, require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.demand import DemandCreate, DemandFactoryOption, DemandRead, DemandUpdate
from src.schemas.offer import LotMatch
from src.services.demand_service import DemandService
from src.services.offer_service import OfferService
from src.utils.pagination import PaginatedResponse

router = APIRouter(prefix="/demands", tags=["Demands"])

SignedInUser = Annotated[User, Depends(get_current_user)]
DemandWriter = Annotated[
    User,
    Depends(require_roles(UserRole.FACTORY_BUYER, UserRole.ADMIN)),
]
# KCS pick a factory for a grading card from the same list, without any right to post demands.
FactoryOptionReader = Annotated[
    User,
    Depends(require_roles(UserRole.FACTORY_BUYER, UserRole.FACTORY_KCS, UserRole.ADMIN)),
]


@router.get("", response_model=PaginatedResponse[DemandRead])
async def get_demands(
    db: DbSession,
    current_user: SignedInUser,
    demand_status: Annotated[DemandStatus | None, Query(alias="status")] = None,
    cultivar: Cultivar | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[DemandRead]:
    """List demands: factory users see their factories, growers see open current demands."""
    return await DemandService(db).list_demands(
        current_user,
        status=demand_status,
        cultivar=cultivar,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=DemandRead, status_code=status.HTTP_201_CREATED)
async def post_demand(
    payload: DemandCreate,
    db: DbSession,
    current_user: DemandWriter,
) -> DemandRead:
    """Post a new demand for a factory."""
    return await DemandService(db).create_demand(payload, current_user)


# Declared before "/{demand_id}" so the literal path wins.
@router.get("/factory-options", response_model=list[DemandFactoryOption])
async def get_demand_factory_options(
    db: DbSession,
    current_user: FactoryOptionReader,
) -> list[DemandFactoryOption]:
    """List the caller's active factories: to post demands for, or to sign cards for."""
    return await DemandService(db).list_factory_options(current_user)


@router.get("/{demand_id}", response_model=DemandRead)
async def get_demand(
    demand_id: uuid.UUID,
    db: DbSession,
    current_user: SignedInUser,
) -> DemandRead:
    """Return one demand within the caller's scope."""
    return await DemandService(db).get_demand(demand_id, current_user)


@router.get("/{demand_id}/matches", response_model=list[LotMatch])
async def get_demand_matches(
    demand_id: uuid.UUID,
    db: DbSession,
    current_user: SignedInUser,
) -> list[LotMatch]:
    """Lots that could be offered for this demand; growers get only their own."""
    return await OfferService(db).list_matches(demand_id, current_user)


@router.patch("/{demand_id}", response_model=DemandRead)
async def patch_demand(
    demand_id: uuid.UUID,
    payload: DemandUpdate,
    db: DbSession,
    current_user: DemandWriter,
) -> DemandRead:
    """Partially update an open demand."""
    return await DemandService(db).update_demand(demand_id, payload, current_user)


@router.post("/{demand_id}/close", response_model=DemandRead)
async def post_close_demand(
    demand_id: uuid.UUID,
    db: DbSession,
    current_user: DemandWriter,
) -> DemandRead:
    """Close an open demand."""
    return await DemandService(db).set_status(demand_id, DemandStatus.CLOSED, current_user)


@router.post("/{demand_id}/cancel", response_model=DemandRead)
async def post_cancel_demand(
    demand_id: uuid.UUID,
    db: DbSession,
    current_user: DemandWriter,
) -> DemandRead:
    """Cancel an open demand."""
    return await DemandService(db).set_status(demand_id, DemandStatus.CANCELLED, current_user)
