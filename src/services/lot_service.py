"""Business logic for Lots, append-only Grading Card Revisions, and stock allocation."""

import math
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import utc_now
from src.core.enums import Cultivar, GradingCardStatus, LotStatus, OfferCloseReason, UserRole
from src.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from src.models.lot import GradingCardRevision, Lot
from src.models.user import User
from src.repositories.identity_repository import FactoryRepository
from src.repositories.lot_repository import GradingCardRepository, LotRepository
from src.repositories.offer_repository import LotOfferRepository
from src.schemas.consolidation import RipenessProfile
from src.schemas.lot import (
    GradingCardDraftCreate,
    GradingCardRead,
    GradingCardSignRequest,
    GradingCardSummary,
    LotCreate,
    LotDetailRead,
    LotRead,
    LotUpdate,
)
from src.services.factory_scope import member_factory_ids
from src.services.location_service import LocationService
from src.utils import clock
from src.utils.hashing import canonical_sha256
from src.utils.identifiers import format_lot_code, generate_ulid, province_to_code
from src.utils.pagination import PaginatedResponse, calculate_offset

# Tolerated drift between a grower's device clock and the server.
HARVESTED_AT_MAX_SKEW = timedelta(minutes=5)

PRE_ALLOCATION_STATUSES = frozenset(
    {
        LotStatus.DRAFT.value,
        LotStatus.SYNCING.value,
        LotStatus.AWAITING_QA.value,
        LotStatus.GRADED.value,
    }
)
ENDED_STATUSES = frozenset({LotStatus.CLOSED.value, LotStatus.CANCELLED.value})


def can_grower_access_lot(user: User, lot: Lot) -> bool:
    """A grower may act on lots they created or that belong to their organization."""
    if lot.created_by_user_id is not None and lot.created_by_user_id == user.id:
        return True
    return user.primary_org_id is not None and lot.organization_id == user.primary_org_id


def ensure_lot_access(user: User, lot: Lot) -> None:
    """Block growers from another organization's lots. Other roles are gated by the router."""
    if user.role == UserRole.GROWER.value and not can_grower_access_lot(user, lot):
        raise ForbiddenError(
            "Bạn không có quyền truy cập lô hàng thuộc HTX/nhà vườn khác.",
            code="LOT_ACCESS_FORBIDDEN",
        )


def ensure_lot_active(lot: Lot) -> None:
    """Block work on a lot that was withdrawn or closed."""
    if lot.status in ENDED_STATUSES:
        raise ConflictError("Lô này đã đóng hoặc đã huỷ.", code="LOT_NOT_ACTIVE")


def ensure_lot_unallocated(lot: Lot) -> None:
    """Block changes once any weight is held for a factory."""
    if (
        lot.status not in PRE_ALLOCATION_STATUSES
        or lot.available_weight_kg != lot.declared_weight_kg
    ):
        raise ConflictError(
            "Lô đã được nhà máy giữ chỗ nên không thể sửa hoặc huỷ.",
            code="LOT_ALREADY_ALLOCATED",
        )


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
        "factory_id": str(card.factory_id) if card.factory_id is not None else None,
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
    # A superseded card describes an outdated lot; it stays in the history only.
    current_card = next(
        (c for c in lot.grading_cards if c.status != GradingCardStatus.SUPERSEDED.value), None
    )
    latest = GradingCardSummary.model_validate(current_card) if current_card else None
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
        self.db = db
        self.lot_repo = LotRepository(db)
        self.card_repo = GradingCardRepository(db)
        self.factory_repo = FactoryRepository(db)
        self.offer_repo = LotOfferRepository(db)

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
        include_cancelled: bool = True,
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
            include_cancelled=include_cancelled,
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

    async def _lock_lot(self, lot_id: uuid.UUID) -> Lot:
        lot = await self.lot_repo.get_for_update(lot_id)
        if lot is None:
            raise NotFoundError(f"Lot '{lot_id}' not found.", code="LOT_NOT_FOUND")
        return lot

    async def update_lot(self, lot_id: uuid.UUID, payload: LotUpdate, user: User) -> Lot:
        """Edit an unallocated lot. Anything but notes voids earlier cards and needs new QA."""
        lot = await self._lock_lot(lot_id)
        ensure_lot_access(user, lot)
        ensure_lot_active(lot)
        ensure_lot_unallocated(lot)

        values = payload.model_dump(exclude_unset=True)
        province_code = values.pop("province_code", None)
        if "province" in values:
            resolved, _ = LocationService().resolve_names(
                province=values["province"], province_code=province_code
            )
            values["province"] = (resolved or values["province"]).strip()
        if "cultivar" in values:
            values["cultivar"] = values["cultivar"].value
        if "farm_name" in values:
            values["farm_name"] = values["farm_name"].strip()
        if values.get("notes") is not None:
            values["notes"] = values["notes"].strip() or None

        def differs(name: str, value: object) -> bool:
            current = getattr(lot, name)
            if name == "harvested_at" and current is not None and value is not None:
                return clock.as_utc(cast(datetime, value)) != clock.as_utc(current)
            return bool(current != value)

        changes = {name: value for name, value in values.items() if differs(name, value)}
        if "harvest_date" in changes or "harvested_at" in changes:
            cut_at = changes.get("harvested_at", lot.harvested_at)
            check_harvested_at(
                clock.as_utc(cut_at) if cut_at is not None else None,
                changes.get("harvest_date", lot.harvest_date),
            )

        for name, value in changes.items():
            setattr(lot, name, value)
        if "declared_weight_kg" in changes:
            lot.available_weight_kg = changes["declared_weight_kg"]
        if changes.keys() - {"notes"}:
            # Approval covers the exact data KCS saw, so changed data must be reviewed again.
            for card in lot.grading_cards:
                card.status = GradingCardStatus.SUPERSEDED.value
            lot.status = LotStatus.AWAITING_QA.value
            await self.offer_repo.void_live(OfferCloseReason.LOT_CHANGED, lot_id=lot.id)
        await self.lot_repo.commit()
        return await self.get_lot_detail(lot_id)

    async def cancel_lot(self, lot_id: uuid.UUID, user: User) -> Lot:
        """Withdraw a lot that no factory holds. The record and its cards are kept."""
        lot = await self._lock_lot(lot_id)
        ensure_lot_access(user, lot)
        ensure_lot_active(lot)
        ensure_lot_unallocated(lot)
        lot.status = LotStatus.CANCELLED.value
        await self.offer_repo.void_live(OfferCloseReason.LOT_CANCELLED, lot_id=lot.id)
        await self.lot_repo.commit()
        return await self.get_lot_detail(lot_id)

    async def _factory_for_new_card(
        self, requested_id: uuid.UUID | None, author: User | None
    ) -> uuid.UUID | None:
        """KCS cards belong to one of the author's factories; a grower's draft to none."""
        if author is not None and author.role == UserRole.GROWER.value:
            return None
        if author is not None and author.role == UserRole.FACTORY_KCS.value:
            own = await member_factory_ids(self.db, author)
            if requested_id is None:
                if len(own) != 1:
                    raise BadRequestError(
                        "Vui lòng chọn xưởng cho phiếu kiểm.", code="FACTORY_REQUIRED"
                    )
                return own[0]
            if requested_id not in own:
                raise NotFoundError("Không tìm thấy xưởng.", code="FACTORY_NOT_FOUND")
        elif requested_id is not None and await self.factory_repo.get_by_id(requested_id) is None:
            raise NotFoundError("Không tìm thấy xưởng.", code="FACTORY_NOT_FOUND")
        return requested_id

    async def _claim_card_for_signer(self, card: GradingCardRevision, signer: User) -> None:
        """KCS sign only their own factories' cards; an unassigned draft becomes theirs."""
        own = await member_factory_ids(self.db, signer)
        if card.factory_id is None:
            if len(own) != 1:
                raise BadRequestError(
                    "Phiếu nháp chưa gắn xưởng. Vui lòng lập phiếu mới và chọn xưởng.",
                    code="FACTORY_REQUIRED",
                )
            card.factory_id = own[0]
        elif card.factory_id not in own:
            raise ForbiddenError(
                "Phiếu này thuộc xưởng khác nên bạn không thể ký.",
                code="CARD_FACTORY_FORBIDDEN",
            )

    async def _reload_card(self, card_id: uuid.UUID) -> GradingCardRevision:
        card = await self.card_repo.get_with_factory(card_id)
        if card is None:  # pragma: no cover - cards are never deleted
            raise NotFoundError("Grading card not found.", code="GRADING_CARD_NOT_FOUND")
        return card

    async def create_grading_card_draft(
        self,
        lot_id: uuid.UUID,
        payload: GradingCardDraftCreate,
        *,
        author: User | None = None,
    ) -> GradingCardRevision:
        """Create the next grading card draft. Growers may draft but never judge suitability."""
        lot = await self._lock_lot(lot_id)
        if author is not None:
            ensure_lot_access(author, lot)
        ensure_lot_active(lot)
        if author is not None and author.role == UserRole.GROWER.value:
            if payload.factory_spec_evaluation:
                raise ForbiddenError(
                    "Điểm gom chỉ lập phiếu nháp, KCS mới được kết luận đạt hay không đạt.",
                    code="GROWER_CANNOT_EVALUATE",
                )
            if lot.status != LotStatus.AWAITING_QA.value:
                raise ConflictError(
                    "Lô đã được kiểm định nên không thể lập thêm phiếu nháp.",
                    code="LOT_NOT_AWAITING_QA",
                )
        if payload.crates_sampled > lot.crates_total:
            raise BadRequestError(
                "Số sọt lấy mẫu không được nhiều hơn tổng số sọt của lô.",
                code="CRATES_SAMPLED_EXCEEDS_TOTAL",
            )
        factory_id = await self._factory_for_new_card(payload.factory_id, author)
        visual = payload.visual_assessment
        measurements = [m.model_dump(mode="json") for m in payload.physical_measurements]
        if author is not None and author.role == UserRole.GROWER.value:
            # The server labels the source, so a grower's figures never read as KCS or instrument.
            visual = {**visual, "source_type": "grower"}
            measurements = [{**m, "source_type": "grower"} for m in measurements]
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
            created_by_user_id=author.id if author is not None else None,
            factory_id=factory_id,
            drafted_by_role=author.role if author is not None else None,
            status=GradingCardStatus.DRAFT.value,
            crates_sampled=payload.crates_sampled,
            fruits_inspected=payload.fruits_inspected,
            low_sample_power=low_power,
            visual_assessment=visual,
            physical_measurements=measurements,
            factory_spec_evaluation=[
                item.model_dump(mode="json") for item in payload.factory_spec_evaluation
            ],
        )
        self.card_repo.add(card)
        await self.card_repo.commit()
        return await self._reload_card(card.id)

    async def sign_grading_card(
        self,
        lot_id: uuid.UUID,
        revision: int,
        payload: GradingCardSignRequest,
        *,
        signer: User | None = None,
    ) -> GradingCardRevision:
        """Sign a draft with SHA-256 and supersede its factory's earlier signed revisions."""
        lot = await self._lock_lot(lot_id)
        ensure_lot_active(lot)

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

        if target.drafted_by_role == UserRole.GROWER.value:
            raise ConflictError(
                "Phiếu nháp do điểm gom lập chỉ để tham khảo. KCS cần lập phiếu riêng rồi ký.",
                code="GROWER_DRAFT_NOT_SIGNABLE",
            )

        if signer is not None and signer.role == UserRole.FACTORY_KCS.value:
            await self._claim_card_for_signer(target, signer)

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
                and existing_card.factory_id == target.factory_id
                and existing_card.status == GradingCardStatus.SIGNED.value
            ):
                existing_card.status = GradingCardStatus.SUPERSEDED.value

        target.status = GradingCardStatus.SIGNED.value
        target.reviewer_name = reviewer_name
        target.signed_at = signed_at
        target.card_sha256 = digest
        # Re-signing must not hide that part of the lot is already held.
        if lot.status in PRE_ALLOCATION_STATUSES:
            lot.status = LotStatus.GRADED.value

        await self.lot_repo.commit()
        return await self._reload_card(target.id)
