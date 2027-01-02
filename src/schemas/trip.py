import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from src.schemas.consolidation import ConsolidationPlanRequest, RipenessProfile, RoutingProvider

TripStatus = Literal["proposed", "confirmed", "cancelled", "expired"]
TripAction = Literal["confirm", "decline", "cancel"]


class TripCreate(BaseModel):
    factory_id: uuid.UUID
    receiving_date: date
    target_arrival_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    offer_ids: list[uuid.UUID] = Field(min_length=1, max_length=3)
    expected_total_cost_vnd: int = Field(ge=0)

    @field_validator("target_arrival_time")
    @classmethod
    def valid_time(cls, value: str) -> str:
        return ConsolidationPlanRequest.validate_clock_time(value)

    @field_validator("offer_ids")
    @classmethod
    def distinct(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Mỗi đề nghị chỉ xuất hiện một lần.")
        return value


class TripFactory(BaseModel):
    id: uuid.UUID
    name: str
    province: str


class TripLotRead(BaseModel):
    offer_id: uuid.UUID
    lot_id: uuid.UUID
    lot_code: str
    farm_name: str
    province: str
    cultivar: str
    ripeness: RipenessProfile | None
    net_weight_kg: float
    crates_total: int
    pickup_order: int
    planned_pickup_at: datetime
    planned_departure_at: datetime
    is_own: bool
    confirmed_at: datetime | None
    solo_cost_vnd: int | None
    allocated_freight_vnd: int | None


class FreightBreakdown(BaseModel):
    base_truck: int
    extra_stops: int
    loading: int
    waiting: int
    crate_return: int
    feeder: int
    toll: int | None


class TripRead(BaseModel):
    id: uuid.UUID
    trip_code: str
    status: TripStatus
    closed_reason: Literal["cancelled", "declined"] | None
    factory: TripFactory
    receiving_date: date
    planned_arrival_at: datetime
    first_pickup_at: datetime
    vehicle_class: Literal["truck_1t", "truck_2t"]
    road_distance_km: float
    estimated_duration_min: int
    routing_provider: RoutingProvider
    total_net_kg: float
    total_gross_cargo_kg: float
    total_crates: int
    crate_limit: int
    peak_hour_ban_warning: str | None
    total_cost_vnd: int | None
    cost_breakdown: FreightBreakdown | None
    lots: list[TripLotRead]
    allowed_actions: list[TripAction]
    confirmed_at: datetime | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime
