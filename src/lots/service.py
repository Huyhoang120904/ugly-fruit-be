"""Async business logic for Lots and append-only Grading Card Revisions."""

import hashlib
import math
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import orjson
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from ulid import ULID

from src.core.database import utc_now
from src.core.exceptions import BadRequestError, ConflictError, NotFoundError
from src.core.pagination import PaginatedResponse
from src.lots.constants import (
    Cultivar,
    GradingCardStatus,
    LotStatus,
    province_to_code,
)
from src.lots.models import GradingCardRevision, Lot
from src.lots.schemas import (
    GradingCardDraftCreate,
    GradingCardSignRequest,
    GradingCardSummary,
    LotCreate,
    LotRead,
)


def compute_low_sample_power(
    *,
    fruits_inspected: int,
    crates_sampled: int,
    crates_total: int,
) -> bool:
    """Flag sample sets below minimum statistical inspection thresholds."""
    min_crates = max(3, math.ceil(0.1 * crates_total))
    return fruits_inspected < 48 or crates_sampled < min_crates


def compute_card_sha256(
    *,
    lot_code: str,
    card: GradingCardRevision,
    reviewer_name: str,
    signed_at: datetime,
) -> str:
    """Compute deterministic canonical JSON SHA-256 digest for a signed grading card."""
    canonical_payload = {
        "lot_id": str(card.lot_id),
        "lot_code": lot_code,
        "revision": card.revision,
        "crates_sampled": card.crates_sampled,
        "fruits_inspected": card.fruits_inspected,
        "low_sample_power": card.low_sample_power,
        "visual_assessment": card.visual_assessment,
        "physical_measurements": card.physical_measurements,
        "factory_spec_evaluation": card.factory_spec_evaluation,
        "reviewer_name": reviewer_name,
        "signed_at": signed_at.astimezone(UTC).isoformat(),
    }
    serialized = orjson.dumps(canonical_payload, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(serialized).hexdigest()


def to_lot_read(lot: Lot) -> LotRead:
    """Map a Lot ORM instance (with preloaded grading_cards) into LotRead DTO."""
    latest = GradingCardSummary.model_validate(lot.grading_cards[0]) if lot.grading_cards else None
    return LotRead(
        id=lot.id,
        lot_code=lot.lot_code,
        public_ulid=lot.public_ulid,
        draft_id=lot.draft_id,
        cultivar=Cultivar(lot.cultivar),
        farm_name=lot.farm_name,
        province=lot.province,
        harvest_date=lot.harvest_date,
        declared_weight_kg=lot.declared_weight_kg,
        available_weight_kg=lot.available_weight_kg,
        crates_total=lot.crates_total,
        status=LotStatus(lot.status),
        latest_grading_card=latest,
        notes=lot.notes,
        created_at=lot.created_at,
        updated_at=lot.updated_at,
    )


async def _get_lot_by_draft_id(db: AsyncSession, draft_id: uuid.UUID) -> Lot | None:
    stmt = select(Lot).where(Lot.draft_id == draft_id).options(selectinload(Lot.grading_cards))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _generate_lot_code(db: AsyncSession, province: str, harvest_date: date) -> str:
    prefix = f"LOT-{province_to_code(province)}-{harvest_date.strftime('%Y%m%d')}-"
    stmt = select(func.count(Lot.id)).where(Lot.lot_code.like(f"{prefix}%"))
    count = int((await db.execute(stmt)).scalar_one())
    return f"{prefix}{count + 1:03d}"


async def create_lot(db: AsyncSession, payload: LotCreate) -> tuple[Lot, bool]:
    """Create a lot idempotently keyed by offline PWA draft_id."""
    existing = await _get_lot_by_draft_id(db, payload.draft_id)
    if existing is not None:
        return existing, False

    lot_code = await _generate_lot_code(db, payload.province, payload.harvest_date)
    lot = Lot(
        lot_code=lot_code,
        public_ulid=str(ULID()),
        draft_id=payload.draft_id,
        cultivar=payload.cultivar.value,
        farm_name=payload.farm_name.strip(),
        province=payload.province.strip(),
        harvest_date=payload.harvest_date,
        declared_weight_kg=payload.declared_weight_kg,
        available_weight_kg=payload.declared_weight_kg,
        crates_total=payload.crates_total,
        status=LotStatus.AWAITING_QA.value,
        notes=payload.notes.strip() if payload.notes else None,
    )
    db.add(lot)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replayed = await _get_lot_by_draft_id(db, payload.draft_id)
        if replayed is not None:
            return replayed, False
        # Retry once if concurrent request collided on sequential lot_code suffix.
        lot.lot_code = f"{lot_code}-{str(ULID())[-4:]}"
        db.add(lot)
        await db.commit()

    created_lot = await get_lot_detail(db, lot.id)
    return created_lot, True


async def list_lots(
    db: AsyncSession,
    *,
    status: LotStatus | None = None,
    cultivar: Cultivar | None = None,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[LotRead]:
    """Return paginated lots with eager-loaded grading cards (no N+1)."""
    filters = []
    if status is not None:
        filters.append(Lot.status == status.value)
    if cultivar is not None:
        filters.append(Lot.cultivar == cultivar.value)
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
    total = int((await db.execute(count_stmt)).scalar_one())

    offset = (page - 1) * page_size
    items_stmt = (
        select(Lot)
        .where(*filters)
        .options(selectinload(Lot.grading_cards))
        .order_by(Lot.created_at.desc(), Lot.id.desc())
        .offset(offset)
        .limit(page_size)
    )
    lots = (await db.execute(items_stmt)).scalars().all()
    return PaginatedResponse(
        items=[to_lot_read(lot) for lot in lots],
        total=total,
        page=page,
        page_size=page_size,
    )


async def get_lot_detail(db: AsyncSession, lot_id: uuid.UUID) -> Lot:
    """Fetch a single lot with its complete append-only grading card history."""
    stmt = (
        select(Lot)
        .where(Lot.id == lot_id)
        .options(selectinload(Lot.grading_cards))
        .execution_options(populate_existing=True)
    )
    lot = (await db.execute(stmt)).scalar_one_or_none()
    if lot is None:
        raise NotFoundError(f"Lot '{lot_id}' not found.", code="LOT_NOT_FOUND")
    return lot


async def create_grading_card_draft(
    db: AsyncSession,
    lot_id: uuid.UUID,
    payload: GradingCardDraftCreate,
) -> GradingCardRevision:
    """Create the next sequential grading card draft revision for a lot."""
    lot = await get_lot_detail(db, lot_id)

    max_rev_stmt = select(func.coalesce(func.max(GradingCardRevision.revision), 0)).where(
        GradingCardRevision.lot_id == lot.id
    )
    current_max = int((await db.execute(max_rev_stmt)).scalar_one())
    next_revision = current_max + 1

    low_power = compute_low_sample_power(
        fruits_inspected=payload.fruits_inspected,
        crates_sampled=payload.crates_sampled,
        crates_total=lot.crates_total,
    )

    card = GradingCardRevision(
        lot_id=lot.id,
        revision=next_revision,
        status=GradingCardStatus.DRAFT.value,
        crates_sampled=payload.crates_sampled,
        fruits_inspected=payload.fruits_inspected,
        low_sample_power=low_power,
        visual_assessment=payload.visual_assessment,
        physical_measurements=[
            item.model_dump(mode="json") for item in payload.physical_measurements
        ],
        factory_spec_evaluation=[
            item.model_dump(mode="json") for item in payload.factory_spec_evaluation
        ],
    )
    db.add(card)
    await db.commit()
    await db.refresh(card)
    return card


async def sign_grading_card(
    db: AsyncSession,
    lot_id: uuid.UUID,
    revision: int,
    payload: GradingCardSignRequest,
) -> GradingCardRevision:
    """Sign a draft grading card with canonical SHA-256 and supersede prior signed revisions."""
    lot_stmt = (
        select(Lot)
        .where(Lot.id == lot_id)
        .options(selectinload(Lot.grading_cards))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    lot = (await db.execute(lot_stmt)).scalar_one_or_none()
    if lot is None:
        raise NotFoundError(f"Lot '{lot_id}' not found.", code="LOT_NOT_FOUND")

    target = next((card for card in lot.grading_cards if card.revision == revision), None)
    if target is None:
        raise NotFoundError(
            f"Grading card revision {revision} not found for lot '{lot_id}'.",
            code="GRADING_CARD_NOT_FOUND",
        )

    if target.status != GradingCardStatus.DRAFT.value:
        raise ConflictError(
            f"Grading card revision {revision} is already '{target.status}' and immutable.",
            code="GRADING_CARD_ALREADY_SIGNED",
        )

    signed_at = utc_now()
    reviewer_name = payload.reviewer_name.strip()
    digest = compute_card_sha256(
        lot_code=lot.lot_code,
        card=target,
        reviewer_name=reviewer_name,
        signed_at=signed_at,
    )

    for existing_card in lot.grading_cards:
        if existing_card.id != target.id and existing_card.status == GradingCardStatus.SIGNED.value:
            existing_card.status = GradingCardStatus.SUPERSEDED.value

    target.status = GradingCardStatus.SIGNED.value
    target.reviewer_name = reviewer_name
    target.signed_at = signed_at
    target.card_sha256 = digest
    lot.status = LotStatus.GRADED.value

    await db.commit()
    await db.refresh(target)
    return target


async def reserve_lot_weight(
    db: AsyncSession,
    lot_id: uuid.UUID,
    kg: Decimal,
) -> Lot:
    """Atomically reserve available lot weight using SELECT ... FOR UPDATE."""
    if kg <= 0:
        raise BadRequestError("Reservation weight must be positive.", code="INVALID_WEIGHT")

    stmt = (
        select(Lot)
        .where(Lot.id == lot_id)
        .options(selectinload(Lot.grading_cards))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    lot = (await db.execute(stmt)).scalar_one_or_none()
    if lot is None:
        raise NotFoundError(f"Lot '{lot_id}' not found.", code="LOT_NOT_FOUND")

    if lot.available_weight_kg < kg:
        raise ConflictError(
            f"Requested {kg} kg exceeds available weight ({lot.available_weight_kg} kg).",
            code="INSUFFICIENT_AVAILABLE_WEIGHT",
        )

    lot.available_weight_kg = lot.available_weight_kg - kg
    lot.status = (
        LotStatus.FULLY_ALLOCATED.value
        if lot.available_weight_kg == 0
        else LotStatus.PARTIALLY_ALLOCATED.value
    )
    await db.commit()
    await db.refresh(lot)
    return lot
