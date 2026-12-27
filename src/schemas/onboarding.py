"""Pydantic v2 DTOs for role-specific user onboarding flows (Domain 1 Identity)."""

import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.core.enums import (
    CollectionPointType,
    Cultivar,
    ProcessType,
)
from src.schemas.auth import OrganizationMemberSummary, OrganizationSummary, UserRead

OnboardingFlow = Literal[
    "grower_collection_point",
    "factory_profile",
    "profile_only",
]


class ReceivingWindowInput(BaseModel):
    """One factory receiving shift window entry."""

    day_range: str = Field(min_length=1, max_length=40)
    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    end: str = Field(pattern=r"^\d{2}:\d{2}$")
    note: str | None = Field(default=None, max_length=160)


class CollectionPointSummary(BaseModel):
    """DTO returned for a grower / HTX collection point."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    point_code: str
    name: str
    point_type: CollectionPointType
    province: str
    district: str | None = None
    commune: str
    address_detail: str | None = None
    geo_lat: float
    geo_lng: float
    contact_name: str | None = None
    contact_phone: str | None = None
    truck_2t_accessible: bool | None = None
    max_truck_tonnage: float | None = None
    narrow_alley_flag: bool
    feeder_transfer_required: bool
    estimated_feeder_cost_vnd: int | None = None
    loading_notes: str | None = None
    establishment_code: str | None = None
    holdback_required: bool
    is_active: bool


class FactorySummary(BaseModel):
    """DTO returned for a receiving processing factory."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    factory_code: str
    name: str
    province: str
    district: str | None = None
    commune: str | None = None
    address_detail: str | None = None
    geo_lat: float
    geo_lng: float
    process_types: list[ProcessType]
    accepted_cultivars: list[Cultivar]
    receiving_windows: list[ReceivingWindowInput]
    crate_exchange_supported: bool | None = None
    crate_exchange_terms: str | None = None
    accepts_per_lot_receiving: bool | None = None
    max_harvest_to_receiving_hours: float | None = None
    establishment_code: str | None = None
    contact_name: str | None = None
    contact_phone: str | None = None
    is_active: bool


class GrowerOnboardingRequest(BaseModel):
    """Onboarding payload creating/updating grower org + primary collection_point."""

    user_phone: str | None = Field(default=None, max_length=24)

    org_name: str = Field(min_length=2, max_length=160)
    org_type: Literal["collection_point", "cooperative"] = "collection_point"
    tax_code: str | None = Field(default=None, max_length=32)
    establishment_code: str | None = Field(default=None, max_length=64)
    org_contact_phone: str | None = Field(default=None, max_length=24)
    org_address_detail: str | None = Field(default=None, max_length=500)
    province: str = Field(min_length=2, max_length=80)
    province_code: str | None = Field(default=None, max_length=16)
    commune: str = Field(min_length=2, max_length=80)
    ward_code: str | None = Field(default=None, max_length=16)

    point_name: str = Field(min_length=2, max_length=160)
    point_type: CollectionPointType = CollectionPointType.VUA
    district: str | None = Field(default=None, max_length=80)
    point_commune: str | None = Field(default=None, max_length=80)
    point_address_detail: str | None = Field(default=None, max_length=500)
    geo_lat: Decimal = Field(ge=Decimal("-90"), le=Decimal("90"))
    geo_lng: Decimal = Field(ge=Decimal("-180"), le=Decimal("180"))
    contact_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = Field(default=None, max_length=24)
    truck_2t_accessible: bool | None = None
    max_truck_tonnage: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("99.99"))
    narrow_alley_flag: bool = False
    feeder_transfer_required: bool = False
    estimated_feeder_cost_vnd: Decimal | None = Field(default=None, ge=Decimal("0"))
    loading_notes: str | None = Field(default=None, max_length=1000)


class FactoryOnboardingRequest(BaseModel):
    """Onboarding payload creating/updating factory org + primary factory profile."""

    user_phone: str | None = Field(default=None, max_length=24)

    org_name: str = Field(min_length=2, max_length=160)
    tax_code: str | None = Field(default=None, max_length=32)
    establishment_code: str | None = Field(default=None, max_length=64)
    org_contact_phone: str | None = Field(default=None, max_length=24)
    org_address_detail: str | None = Field(default=None, max_length=500)
    province: str = Field(min_length=2, max_length=80)
    province_code: str | None = Field(default=None, max_length=16)
    commune: str | None = Field(default=None, max_length=80)
    ward_code: str | None = Field(default=None, max_length=16)

    factory_name: str = Field(min_length=2, max_length=160)
    district: str | None = Field(default=None, max_length=80)
    factory_commune: str | None = Field(default=None, max_length=80)
    factory_address_detail: str | None = Field(default=None, max_length=500)
    geo_lat: Decimal = Field(ge=Decimal("-90"), le=Decimal("90"))
    geo_lng: Decimal = Field(ge=Decimal("-180"), le=Decimal("180"))
    process_types: list[ProcessType] = Field(min_length=1)
    accepted_cultivars: list[Cultivar] = Field(min_length=1)
    receiving_windows: list[ReceivingWindowInput] = Field(default_factory=list)
    crate_exchange_supported: bool | None = None
    crate_exchange_terms: str | None = Field(default=None, max_length=500)
    accepts_per_lot_receiving: bool | None = None
    # Strictly nullable with NO default per MVP-2026-12-26.md
    max_harvest_to_receiving_hours: Decimal | None = Field(
        default=None, gt=Decimal("0"), le=Decimal("999.99")
    )
    contact_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = Field(default=None, max_length=24)


class ProfileOnboardingRequest(BaseModel):
    """Minimal onboarding confirmation for internal/scoped roles."""

    full_name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=24)


class OnboardingStatusResponse(BaseModel):
    """Full onboarding snapshot returned by GET /status and POST onboarding endpoints."""

    user: UserRead
    onboarding_completed: bool
    required_flow: OnboardingFlow
    organization: OrganizationSummary | None = None
    membership: OrganizationMemberSummary | None = None
    collection_point: CollectionPointSummary | None = None
    factory: FactorySummary | None = None
