"""Business logic for Lots, append-only Grading Card Revisions, and stock allocation."""

import math
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import utc_now
from src.core.enums import Cultivar, GradingCardStatus, LotStatus
from src.core.exceptions import BadRequestError, ConflictError, NotFoundError
from src.models.lot import GradingCardRevision, Lot
from src.repositories.lot_repository import GradingCardRepository, LotRepository
from src.schemas.consolidation import RipenessProfile
from src.schemas.lot import (
    GradingCardDraftCreate,
    GradingCardRead,
    GradingCardSignRequest,
    GradingCardSummary,
    LotCreate,
    LotDetailRead,
    LotRead,
)
from src.services.location_service import LocationService
from src.utils import clock
from src.utils.hashing import canonical_sha256
from src.utils.identifiers import format_lot_code, generate_ulid, province_to_code
from src.utils.pagination import PaginatedResponse, calculate_offset

# Tolerated drift between a grower's device clock and the server.
HARVESTED_AT_MAX_SKEW = timedelta(minutes=5)


def check_harvested_at(harvested_at: datetime | None, harvest_date: date) -> None:
    """Reject a cut time that is in the future or falls outside the harvest date (VN)."""
    if harvested_at is None:
        return
    if harvested_at > clock.now() + HARVESTED_AT_MAX_SKEW:
        raise BadRequestError(
            "Giờ cắt không được ở tương lai.",
            code="HARVESTED_AT_IN_FUTURE",
        )
    if clock.vn_date(harvested_at) != harvest_date:
        raise BadRequestError(
            "Giờ cắt phải cùng ngày với ngày thu hoạch (giờ Việt Nam).",
            code="HARVESTED_AT_DATE_MISMATCH",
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
    return canonical_sha256(canonical_payload)


def to_lot_read(lot: Lot) -> LotRead:
    """Map a Lot ORM instance (with preloaded grading_cards) into LotRead DTO."""
    latest = GradingCardSummary.model_validate(lot.grading_cards[0]) if lot.grading_cards else None
    return LotRead(
        id=lot.id,
        lot_code=lot.lot_code,
        public_ulid=lot.public_ulid,
        draft_id=lot.draft_id,
        organization_id=lot.organization_id,
        collection_point_id=lot.collection_point_id,
        created_by_user_id=lot.created_by_user_id,
        cultivar=Cultivar(lot.cultivar),
        farm_name=lot.farm_name,
        province=lot.province,
        harvest_date=lot.harvest_date,
        ripeness=cast(RipenessProfile | None, lot.ripeness),
        harvested_at=lot.harvested_at,
        declared_weight_kg=lot.declared_weight_kg,
        available_weight_kg=lot.available_weight_kg,
        crates_total=lot.crates_total,
        status=LotStatus(lot.status),
        latest_grading_card=latest,
        notes=lot.notes,
        created_at=lot.created_at,
        updated_at=lot.updated_at,
    )


def to_lot_detail_read(lot: Lot) -> LotDetailRead:
    """Map a Lot ORM instance (with full grading_cards) into LotDetailRead DTO."""
    summary = to_lot_read(lot)
    return LotDetailRead(
        **summary.model_dump(),
        grading_cards=[GradingCardRead.model_validate(card) for card in lot.grading_cards],
    )


class LotService:
    """Application service orchestrating lot and grading card workflows."""

    def __init__(self, db: AsyncSession) -> None:
        self.lot_repo = LotRepository(db)
        self.card_repo = GradingCardRepository(db)

    async def _next_lot_code(self, province: str, harvest_date: date) -> str:
        prefix = f"LOT-{province_to_code(province)}-{harvest_date.strftime('%Y%m%d')}-"
        count = await self.lot_repo.count_by_code_prefix(prefix)
        return format_lot_code(province, harvest_date, count + 1)

    async def create_lot(
        self,
        payload: LotCreate,
        *,
        organization_id: uuid.UUID | None = None,
        collection_point_id: uuid.UUID | None = None,
        created_by_user_id: uuid.UUID | None = None,
    ) -> tuple[Lot, bool]:
        """Create a lot idempotently keyed by offline PWA draft_id."""
        existing = await self.lot_repo.get_by_draft_id(payload.draft_id)
        if existing is not None:
            return existing, False

        # Checked only for new lots, so replaying an accepted draft always succeeds.
        check_harvested_at(payload.harvested_at, payload.harvest_date)

        resolved_province, _ = LocationService().resolve_names(
            province=payload.province,
            province_code=payload.province_code,
        )
        province_name = (resolved_province or payload.province).strip()

        lot_code = await self._next_lot_code(province_name, payload.harvest_date)
        lot = Lot(
            lot_code=lot_code,
            public_ulid=generate_ulid(),
            draft_id=payload.draft_id,
            organization_id=organization_id,
            collection_point_id=collection_point_id,
            created_by_user_id=created_by_user_id,
            cultivar=payload.cultivar.value,
            farm_name=payload.farm_name.strip(),
            province=province_name,
            harvest_date=payload.harvest_date,
            ripeness=payload.ripeness,
            harvested_at=payload.harvested_at,
            declared_weight_kg=payload.declared_weight_kg,
            available_weight_kg=payload.declared_weight_kg,
            crates_total=payload.crates_total,
            status=LotStatus.AWAITING_QA.value,
            notes=payload.notes.strip() if payload.notes else None,
        )
        self.lot_repo.add(lot)
        try:
            await self.lot_repo.commit()
        except IntegrityError:
            await self.lot_repo.rollback()
            replayed = await self.lot_repo.get_by_draft_id(payload.draft_id)
            if replayed is not None:
                return replayed, False
            # Retry once if concurrent request collided on sequential lot_code suffix.
            lot.lot_code = f"{lot_code}-{generate_ulid()[-4:]}"
            self.lot_repo.add(lot)
            await self.lot_repo.commit()

        created_lot = await self.get_lot_detail(lot.id)
        return created_lot, True

    async def list_lots(
        self,
        *,
        status: LotStatus | None = None,
        cultivar: Cultivar | None = None,
        search: str | None = None,
        organization_id: uuid.UUID | None = None,
        created_by_user_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[LotRead]:
        """Return paginated lots with eager-loaded grading cards."""
        offset = calculate_offset(page, page_size)
        lots, total = await self.lot_repo.list_paginated(
            status=status,
            cultivar=cultivar,
            search=search,
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            offset=offset,
            limit=page_size,
        )
        return PaginatedResponse(
            items=[to_lot_read(lot) for lot in lots],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_lot_detail(self, lot_id: uuid.UUID) -> Lot:
        """Fetch a single lot with its complete append-only grading card history."""
        lot = await self.lot_repo.get_detail(lot_id)
        if lot is None:
            raise NotFoundError(f"Lot '{lot_id}' not found.", code="LOT_NOT_FOUND")
        return lot

    async def create_grading_card_draft(
        self,
        lot_id: uuid.UUID,
        payload: GradingCardDraftCreate,
    ) -> GradingCardRevision:
        """Create the next sequential grading card draft revision for a lot."""
        lot = await self.get_lot_detail(lot_id)
        current_max = await self.card_repo.get_max_revision(lot.id)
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
        self.card_repo.add(card)
        await self.card_repo.commit()
        await self.card_repo.refresh(card)
        return card

    async def sign_grading_card(
        self,
        lot_id: uuid.UUID,
        revision: int,
        payload: GradingCardSignRequest,
    ) -> GradingCardRevision:
        """Sign a draft grading card with SHA-256 and supersede prior signed revisions."""
        lot = await self.lot_repo.get_for_update(lot_id)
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
            if (
                existing_card.id != target.id
                and existing_card.status == GradingCardStatus.SIGNED.value
            ):
                existing_card.status = GradingCardStatus.SUPERSEDED.value

        target.status = GradingCardStatus.SIGNED.value
        target.reviewer_name = reviewer_name
        target.signed_at = signed_at
        target.card_sha256 = digest
        lot.status = LotStatus.GRADED.value

        await self.lot_repo.commit()
        await self.card_repo.refresh(target)
        return target

    async def reserve_lot_weight(self, lot_id: uuid.UUID, kg: Decimal) -> Lot:
        """Atomically reserve available lot weight using SELECT ... FOR UPDATE."""
        if kg <= 0:
            raise BadRequestError("Reservation weight must be positive.", code="INVALID_WEIGHT")

        lot = await self.lot_repo.get_for_update(lot_id)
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
        await self.lot_repo.commit()
        await self.lot_repo.refresh(lot)
        return lot
