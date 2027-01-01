"""Pydantic v2 schemas for Lots and append-only Grading Card Revisions."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator

from src.core.enums import Cultivar, GradingCardStatus, LotStatus, SpecEvaluationStatus, UserRole
from src.schemas.common import OffsetDateTime, UtcDateTime
from src.schemas.consolidation import RipenessProfile

WeightKg = Annotated[
    Decimal,
    PlainSerializer(lambda v: float(v), return_type=float, when_used="json"),
]

DeclaredWeightKg = Annotated[Decimal, Field(gt=0, le=50_000, decimal_places=2)]
CratesTotal = Annotated[int, Field(gt=0, le=5_000)]


class PhysicalMeasurement(BaseModel):
    """Instrument-recorded, QA-verified or grower-declared physical quality measurement."""

    metric: str = Field(min_length=1, max_length=64)
    value: float
    unit: str = Field(min_length=1, max_length=24)
    source_type: Literal["ai_vision", "instrument", "qa", "grower"] = "instrument"
    device_id: str | None = Field(default=None, max_length=80)
    sample_count: int | None = Field(default=None, ge=1)


class FactorySpecEvaluation(BaseModel):
    """Factory processing line suitability decision for a lot revision."""

    line: str = Field(min_length=1, max_length=64)
    status: SpecEvaluationStatus
    reason: str | None = Field(default=None, max_length=280)


class GradingCardDraftCreate(BaseModel):
    """Request payload for creating the next grading card revision draft."""

    crates_sampled: int = Field(ge=0)
    fruits_inspected: int = Field(ge=0)
    visual_assessment: dict[str, Any] = Field(default_factory=dict)
    physical_measurements: list[PhysicalMeasurement] = Field(default_factory=list)
    factory_spec_evaluation: list[FactorySpecEvaluation] = Field(default_factory=list)


class GradingCardSignRequest(BaseModel):
    """Request payload to cryptographically seal and sign a grading card revision."""

    reviewer_name: str = Field(min_length=2, max_length=120)


class GradingCardSummary(BaseModel):
    """Compact grading card snapshot embedded in list responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    revision: int
    status: GradingCardStatus
    drafted_by_role: UserRole | None = None
    crates_sampled: int
    fruits_inspected: int
    low_sample_power: bool
    physical_measurements: list[dict[str, Any]]
    factory_spec_evaluation: list[dict[str, Any]]
    reviewer_name: str | None
    signed_at: datetime | None
    card_sha256: str | None
    created_at: datetime


class GradingCardRead(GradingCardSummary):
    """Full grading card revision representation."""

    lot_id: uuid.UUID
    visual_assessment: dict[str, Any]
    updated_at: datetime


class LotCreate(BaseModel):
    """Request payload for idempotent lot intake creation."""

    draft_id: uuid.UUID
    cultivar: Cultivar
    farm_name: str = Field(min_length=2, max_length=160)
    province: str = Field(min_length=2, max_length=80)
    province_code: str | None = Field(default=None, max_length=16)
    harvest_date: date
    ripeness: RipenessProfile | None = None
    harvested_at: OffsetDateTime | None = None
    declared_weight_kg: DeclaredWeightKg
    crates_total: CratesTotal
    notes: str | None = Field(default=None, max_length=1000)


class LotUpdate(BaseModel):
    """Partial update. Omitted fields are kept; null clears only `harvested_at` and `notes`."""

    cultivar: Cultivar | None = None
    farm_name: str | None = Field(default=None, min_length=2, max_length=160)
    province: str | None = Field(default=None, min_length=2, max_length=80)
    province_code: str | None = Field(default=None, max_length=16)
    harvest_date: date | None = None
    ripeness: RipenessProfile | None = None
    harvested_at: OffsetDateTime | None = None
    declared_weight_kg: DeclaredWeightKg | None = None
    crates_total: CratesTotal | None = None
    notes: str | None = Field(default=None, max_length=1000)

    # Field validators skip defaults, so this only fires for a null the client actually sent.
    @field_validator(
        "cultivar",
        "farm_name",
        "province",
        "harvest_date",
        "ripeness",
        "declared_weight_kg",
        "crates_total",
        mode="before",
    )
    @classmethod
    def _reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("This field is required and cannot be null.")
        return value


class LotRead(BaseModel):
    """Lot summary returned in paginated list and creation responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    lot_code: str
    public_ulid: str
    draft_id: uuid.UUID
    organization_id: uuid.UUID | None = None
    collection_point_id: uuid.UUID | None = None
    created_by_user_id: uuid.UUID | None = None
    cultivar: Cultivar
    farm_name: str
    province: str
    harvest_date: date
    ripeness: RipenessProfile | None = None
    harvested_at: UtcDateTime | None = None
    declared_weight_kg: WeightKg
    available_weight_kg: WeightKg
    crates_total: int
    status: LotStatus
    latest_grading_card: GradingCardSummary | None = None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class LotDetailRead(LotRead):
    """Detailed lot representation including full append-only grading history."""

    grading_cards: list[GradingCardRead] = Field(default_factory=list)


class WeightReservationRequest(BaseModel):
    """Request payload for concurrency-safe lot weight reservation."""

    weight_kg: Decimal = Field(gt=0, decimal_places=2)
