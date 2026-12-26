"""HTTP routes for Lots, append-only Grading Card Revisions, and stock reservation."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.constants import UserRole
from src.auth.dependencies import require_roles
from src.auth.models import User
from src.core.database import get_db
from src.core.pagination import PaginatedResponse
from src.lots.constants import Cultivar, LotStatus
from src.lots.schemas import (
    GradingCardDraftCreate,
    GradingCardRead,
    GradingCardSignRequest,
    LotCreate,
    LotDetailRead,
    LotRead,
    WeightReservationRequest,
)
from src.lots.service import (
    create_grading_card_draft,
    create_lot,
    get_lot_detail,
    list_lots,
    reserve_lot_weight,
    sign_grading_card,
    to_lot_read,
)

router = APIRouter(prefix="/lots", tags=["Lots"])


@router.get("", response_model=PaginatedResponse[LotRead])
async def get_lots(
    db: Annotated[AsyncSession, Depends(get_db)],
    lot_status: Annotated[LotStatus | None, Query(alias="status")] = None,
    cultivar: Cultivar | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[LotRead]:
    """List intake lots with pagination, filters, and eager-loaded latest grading card."""
    return await list_lots(
        db,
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
    db: Annotated[AsyncSession, Depends(get_db)],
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
    lot, created = await create_lot(db, payload)
    if not created:
        response.status_code = status.HTTP_200_OK
    return to_lot_read(lot)


@router.get("/{lot_id}", response_model=LotDetailRead)
async def get_lot(
    lot_id: uuid.UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LotDetailRead:
    """Return full lot details including append-only grading card revision history."""
    lot = await get_lot_detail(db, lot_id)
    summary = to_lot_read(lot)
    return LotDetailRead(
        **summary.model_dump(),
        grading_cards=[GradingCardRead.model_validate(card) for card in lot.grading_cards],
    )


@router.post(
    "/{lot_id}/grading-cards",
    response_model=GradingCardRead,
    status_code=status.HTTP_201_CREATED,
)
async def post_grading_card_draft(
    lot_id: uuid.UUID,
    payload: GradingCardDraftCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _current_user: Annotated[
        User,
        Depends(require_roles(UserRole.QA_REVIEWER, UserRole.ADMIN)),
    ],
) -> GradingCardRead:
    """Create the next grading card revision draft and compute sample power flag."""
    card = await create_grading_card_draft(db, lot_id, payload)
    return GradingCardRead.model_validate(card)


@router.post(
    "/{lot_id}/grading-cards/{revision}/sign",
    response_model=GradingCardRead,
)
async def post_sign_grading_card(
    lot_id: uuid.UUID,
    revision: int,
    payload: GradingCardSignRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _current_user: Annotated[
        User,
        Depends(require_roles(UserRole.QA_REVIEWER, UserRole.ADMIN)),
    ],
) -> GradingCardRead:
    """Sign a draft grading card with canonical SHA-256 hash and mark prior signed superseded."""
    card = await sign_grading_card(db, lot_id, revision, payload)
    return GradingCardRead.model_validate(card)


@router.post(
    "/{lot_id}/reserve",
    response_model=LotRead,
)
async def post_reserve_lot_weight(
    lot_id: uuid.UUID,
    payload: WeightReservationRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _current_user: Annotated[
        User,
        Depends(require_roles(UserRole.BUYER, UserRole.DISPATCHER, UserRole.ADMIN)),
    ],
) -> LotRead:
    """Atomically reserve available weight for factory processing using SELECT ... FOR UPDATE."""
    lot = await reserve_lot_weight(db, lot_id, payload.weight_kg)
    return to_lot_read(lot)
