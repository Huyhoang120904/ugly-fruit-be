"""Pydantic v2 schemas for factory demands."""

import uuid
from datetime import date, time
from decimal import Decimal
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
)

from src.core.enums import Cultivar, DemandStatus, ProcessType
from src.schemas.common import OffsetDateTime, UtcDateTime
from src.schemas.consolidation import RipenessProfile


def _local_time(value: time) -> time:
    if value.tzinfo is not None:
        raise ValueError("Receiving window times are Vietnam local times without an offset.")
    return value.replace(microsecond=0)


def _unique(values: list[RipenessProfile]) -> list[RipenessProfile]:
    if len(set(values)) != len(values):
        raise ValueError("Ripeness values must be unique.")
    return values


def _blank_to_none(value: str | None) -> str | None:
    return (value.strip() or None) if value is not None else None


QuantityKg = Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)]
TolerancePct = Annotated[Decimal, Field(ge=0, le=50, decimal_places=2)]
PriceVndKg = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=0)]
MinBrix = Annotated[Decimal, Field(ge=0, le=40, decimal_places=1)]
MaxDefectPct = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
WindowTime = Annotated[time, AfterValidator(_local_time)]
AcceptedRipeness = Annotated[list[RipenessProfile], Field(min_length=1), AfterValidator(_unique)]
Notes = Annotated[Annotated[str, Field(max_length=1000)] | None, AfterValidator(_blank_to_none)]

JsonNumber = Annotated[
    Decimal,
    PlainSerializer(float, return_type=float, when_used="json"),
]
JsonInteger = Annotated[
    Decimal,
    PlainSerializer(int, return_type=int, when_used="json"),
]


class DemandFactoryOption(BaseModel):
    """A factory the user may post demands for, with what it accepts (no contact details)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    factory_code: str
    province: str
    process_types: list[ProcessType]
    accepted_cultivars: list[Cultivar]


class DemandCreate(BaseModel):
    """Request payload for posting a demand. Buyers with one factory may omit factory_id."""

    factory_id: uuid.UUID | None = None
    cultivar: Cultivar
    process_type: ProcessType
    quantity_kg: QuantityKg
    quantity_tolerance_pct: TolerancePct = Decimal("10")
    receiving_date: date
    window_start: WindowTime | None = None
    window_end: WindowTime | None = None
    price_vnd_kg: PriceVndKg
    respond_by: OffsetDateTime | None = None
    accepted_ripeness: AcceptedRipeness
    min_brix: MinBrix | None = None
    max_defect_pct: MaxDefectPct | None = None
    notes: Notes = None


class DemandUpdate(BaseModel):
    """Partial update. Omitted fields are kept; explicit null clears a nullable field."""

    cultivar: Cultivar | None = None
    process_type: ProcessType | None = None
    quantity_kg: QuantityKg | None = None
    quantity_tolerance_pct: TolerancePct | None = None
    receiving_date: date | None = None
    window_start: WindowTime | None = None
    window_end: WindowTime | None = None
    price_vnd_kg: PriceVndKg | None = None
    respond_by: OffsetDateTime | None = None
    accepted_ripeness: AcceptedRipeness | None = None
    min_brix: MinBrix | None = None
    max_defect_pct: MaxDefectPct | None = None
    notes: Notes = None

    # Field validators skip defaults, so this only fires for a null the client actually sent.
    @field_validator(
        "cultivar",
        "process_type",
        "quantity_kg",
        "quantity_tolerance_pct",
        "receiving_date",
        "price_vnd_kg",
        "accepted_ripeness",
        mode="before",
    )
    @classmethod
    def _reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("This field is required and cannot be null.")
        return value


class DemandRead(BaseModel):
    """A demand with the public identity of its factory (no contact details)."""

    id: uuid.UUID
    demand_code: str
    factory_id: uuid.UUID
    factory_name: str
    factory_code: str
    factory_province: str
    created_by_user_id: uuid.UUID | None
    cultivar: Cultivar
    process_type: ProcessType
    quantity_kg: JsonNumber
    quantity_tolerance_pct: JsonNumber
    receiving_date: date
    window_start: time | None
    window_end: time | None
    price_vnd_kg: JsonInteger
    respond_by: UtcDateTime | None
    accepted_ripeness: list[RipenessProfile]
    min_brix: JsonNumber | None
    max_defect_pct: JsonNumber | None
    notes: str | None
    status: DemandStatus
    is_expired: bool
    confirmed_kg: JsonNumber
    remaining_kg: JsonNumber
    created_at: UtcDateTime
    updated_at: UtcDateTime
