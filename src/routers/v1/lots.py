"""API v1 HTTP routes for Lots, Grading Card Revisions, and stock reservation."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from src.core.enums import Cultivar, LotStatus, UserRole
from src.dependencies.auth import require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.lot import (
    GradingCardDraftCreate,
    GradingCardRead,
    GradingCardSignRequest,
    LotCreate,
    LotDetailRead,
    LotRead,
    WeightReservationRequest,
)
from src.services.lot_service import LotService, to_lot_detail_read, to_lot_read
from src.utils.pagination import PaginatedResponse

router = APIRouter(prefix="/lots", tags=["Lots"])


@router.get("", response_model=PaginatedResponse[LotRead])
async def get_lots(
    db: DbSession,
    lot_status: Annotated[LotStatus | None, Query(alias="status")] = None,
    cultivar: Cultivar | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[LotRead]:
    """List intake lots with pagination, filters, and eager-loaded latest grading card."""
    service = LotService(db)
    return await service.list_lots(
        status=lot_status,
        cultivar=cultivar,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=LotRead, status_code=status.HTTP_201_CREATED)
async def post_lot(
    payload: LotCreate,
    response: Response,
    db: DbSession,
    _current_user: Annotated[
        User,
        Depends(
            require_roles(
                UserRole.GROWER,
                UserRole.QA_REVIEWER,
                UserRole.DISPATCHER,
                UserRole.ADMIN,
            )
        ),
    ],
) -> LotRead:
    """Create a new lot idempotently via draft_id (201 created, 200 idempotent replay)."""
    service = LotService(db)
    lot, created = await service.create_lot(payload)
    if not created:
        response.status_code = status.HTTP_200_OK
    return to_lot_read(lot)


@router.get("/{lot_id}", response_model=LotDetailRead)
async def get_lot(lot_id: uuid.UUID, db: DbSession) -> LotDetailRead:
    """Return full lot details including append-only grading card revision history."""
    service = LotService(db)
    lot = await service.get_lot_detail(lot_id)
    return to_lot_detail_read(lot)


@router.post(
    "/{lot_id}/grading-cards",
    response_model=GradingCardRead,
    status_code=status.HTTP_201_CREATED,
)
async def post_grading_card_draft(
    lot_id: uuid.UUID,
    payload: GradingCardDraftCreate,
    db: DbSession,
    _current_user: Annotated[
        User,
        Depends(require_roles(UserRole.QA_REVIEWER, UserRole.ADMIN)),
    ],
) -> GradingCardRead:
    """Create the next grading card revision draft and compute sample power flag."""
    service = LotService(db)
    card = await service.create_grading_card_draft(lot_id, payload)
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
        Depends(require_roles(UserRole.QA_REVIEWER, UserRole.ADMIN)),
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
        Depends(require_roles(UserRole.BUYER, UserRole.DISPATCHER, UserRole.ADMIN)),
    ],
) -> LotRead:
    """Atomically reserve available weight for factory processing using SELECT ... FOR UPDATE."""
    service = LotService(db)
    lot = await service.reserve_lot_weight(lot_id, payload.weight_kg)
    return to_lot_read(lot)
