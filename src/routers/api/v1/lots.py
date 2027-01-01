"""API v1 HTTP routes for Lots, Grading Card Revisions, and stock reservation."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from src.core.enums import Cultivar, LotStatus, UserRole
from src.dependencies.auth import get_current_user, require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.repositories.identity_repository import OrganizationMemberRepository
from src.schemas.lot import (
    GradingCardDraftCreate,
    GradingCardRead,
    GradingCardSignRequest,
    LotCreate,
    LotDetailRead,
    LotRead,
    LotUpdate,
    WeightReservationRequest,
)
from src.services.lot_service import (
    LotService,
    ensure_lot_access,
    to_lot_detail_read,
    to_lot_read,
)
from src.utils.pagination import PaginatedResponse

router = APIRouter(prefix="/lots", tags=["Lots"])


@router.get("", response_model=PaginatedResponse[LotRead])
async def get_lots(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    lot_status: Annotated[LotStatus | None, Query(alias="status")] = None,
    cultivar: Cultivar | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[LotRead]:
    """List lots scoped strictly by organization/creator for growers; open to buyers/admins."""
    service = LotService(db)
    org_filter: uuid.UUID | None = None
    creator_filter: uuid.UUID | None = None
    if current_user.role == UserRole.GROWER.value:
        org_filter = current_user.primary_org_id
        creator_filter = current_user.id

    return await service.list_lots(
        status=lot_status,
        cultivar=cultivar,
        search=search,
        organization_id=org_filter,
        created_by_user_id=creator_filter,
        include_cancelled=current_user.role != UserRole.FACTORY_BUYER.value,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=LotRead, status_code=status.HTTP_201_CREATED)
async def post_lot(
    payload: LotCreate,
    response: Response,
    db: DbSession,
    current_user: Annotated[
        User,
        Depends(
            require_roles(
                UserRole.GROWER,
                UserRole.FACTORY_KCS,
                UserRole.ADMIN,
            )
        ),
    ],
) -> LotRead:
    """Create a new lot idempotently via draft_id stamped with real org/user ownership."""
    member = await OrganizationMemberRepository(db).get_primary_for_user(current_user.id)
    service = LotService(db)
    lot, created = await service.create_lot(
        payload,
        organization_id=current_user.primary_org_id,
        collection_point_id=member.scoped_collection_point_id if member is not None else None,
        created_by_user_id=current_user.id,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return to_lot_read(lot)


@router.get("/{lot_id}", response_model=LotDetailRead)
async def get_lot(
    lot_id: uuid.UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> LotDetailRead:
    """Return full lot details enforcing grower ownership scope."""
    service = LotService(db)
    lot = await service.get_lot_detail(lot_id)
    ensure_lot_access(current_user, lot)
    return to_lot_detail_read(lot)


@router.patch("/{lot_id}", response_model=LotDetailRead)
async def patch_lot(
    lot_id: uuid.UUID,
    payload: LotUpdate,
    db: DbSession,
    current_user: Annotated[User, Depends(require_roles(UserRole.GROWER, UserRole.ADMIN))],
) -> LotDetailRead:
    """Edit an unallocated lot; changed declarations go back to QA."""
    return to_lot_detail_read(await LotService(db).update_lot(lot_id, payload, current_user))


@router.post("/{lot_id}/cancel", response_model=LotDetailRead)
async def post_cancel_lot(
    lot_id: uuid.UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(require_roles(UserRole.GROWER, UserRole.ADMIN))],
) -> LotDetailRead:
    """Withdraw a lot that no factory holds."""
    return to_lot_detail_read(await LotService(db).cancel_lot(lot_id, current_user))


@router.post(
    "/{lot_id}/grading-cards",
    response_model=GradingCardRead,
    status_code=status.HTTP_201_CREATED,
)
async def post_grading_card_draft(
    lot_id: uuid.UUID,
    payload: GradingCardDraftCreate,
    db: DbSession,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.GROWER, UserRole.FACTORY_KCS, UserRole.ADMIN)),
    ],
) -> GradingCardRead:
    """Create the next grading card revision draft and compute sample power flag."""
    service = LotService(db)
    card = await service.create_grading_card_draft(lot_id, payload, author=current_user)
    return GradingCardRead.model_validate(card)


@router.post(
    "/{lot_id}/grading-cards/{revision}/sign",
    response_model=GradingCardRead,
)
async def post_sign_grading_card(
    lot_id: uuid.UUID,
    revision: int,
    payload: GradingCardSignRequest,
    db: DbSession,
    _current_user: Annotated[
        User,
        Depends(require_roles(UserRole.FACTORY_KCS, UserRole.ADMIN)),
    ],
) -> GradingCardRead:
    """Sign a draft grading card with canonical SHA-256 hash and mark prior signed superseded."""
    service = LotService(db)
    card = await service.sign_grading_card(lot_id, revision, payload)
    return GradingCardRead.model_validate(card)


@router.post("/{lot_id}/reserve", response_model=LotRead)
async def post_reserve_lot_weight(
    lot_id: uuid.UUID,
    payload: WeightReservationRequest,
    db: DbSession,
    _current_user: Annotated[
        User,
        Depends(
            require_roles(
                UserRole.FACTORY_BUYER,
                UserRole.ADMIN,
            )
        ),
    ],
) -> LotRead:
    """Atomically reserve available weight for factory processing using SELECT ... FOR UPDATE."""
    service = LotService(db)
    lot = await service.reserve_lot_weight(lot_id, payload.weight_kg)
    return to_lot_read(lot)
