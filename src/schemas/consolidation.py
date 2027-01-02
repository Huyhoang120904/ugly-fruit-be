"""Pydantic v2 schemas for VietMap status, consolidation candidates, and trip plans."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

RoutingProvider = Literal["vietmap_v4", "osrm_fallback", "haversine_fallback"]
SourceMode = Literal["real_db", "sandbox"]
RipenessProfile = Literal["soft_ripe", "firm"]
StackingStatus = Literal["ok", "exceeds_soft_ripe_limit", "exceeds_firm_limit"]
ConstraintStatus = Literal["pass", "warning", "blocked"]
TileStyle = Literal["tm", "lm"]


class VietMapStatusResponse(BaseModel):
    """Availability status of VietMap Tilemap proxy and routing services."""

    tilemap_configured: bool
    services_key_configured: bool
    available_styles: list[TileStyle]
    cached_snapshots_count: int


class CandidateCollectionPoint(BaseModel):
    """Authenticated grower's primary collection point coordinates and access metadata."""

    id: uuid.UUID
    point_code: str
    name: str
    province: str
    commune: str
    geo_lat: float
    geo_lng: float
    truck_2t_accessible: bool | None = None
    feeder_transfer_required: bool
    estimated_feeder_cost_vnd: int | None = None


class CandidateFactory(BaseModel):
    """Active receiving factory available as a consolidation destination."""

    id: uuid.UUID
    factory_code: str
    name: str
    province: str
    commune: str | None = None
    geo_lat: float
    geo_lng: float
    process_types: list[str]
    accepted_cultivars: list[str]


class CandidateLot(BaseModel):
    """Eligible mango lot enriched with pickup coordinates and truck-access flags."""

    id: uuid.UUID
    lot_code: str
    farm_name: str
    province: str
    cultivar: str
    harvest_date: date
    declared_weight_kg: float
    available_weight_kg: float
    crates_total: int
    status: str
    offer_id: uuid.UUID
    factory_id: uuid.UUID
    receiving_date: date
    window_start: str | None
    window_end: str | None
    ripeness: RipenessProfile | None
    is_own: bool
    collection_point_id: uuid.UUID | None = None
    geo_lat: float | None = None
    geo_lng: float | None = None
    truck_2t_accessible: bool | None = None
    feeder_transfer_required: bool = False
    estimated_feeder_cost_vnd: int | None = None


class ConsolidationCandidatesResponse(BaseModel):
    """Real database candidates for the consolidation planner."""

    own_collection_point: CandidateCollectionPoint | None = None
    factories: list[CandidateFactory]
    lots: list[CandidateLot]


class DestinationInput(BaseModel):
    """Custom destination factory coordinate payload (sandbox or override)."""

    name: str = Field(min_length=2, max_length=160)
    province: str = Field(min_length=2, max_length=80)
    geo_lat: Decimal = Field(ge=Decimal("-90"), le=Decimal("90"))
    geo_lng: Decimal = Field(ge=Decimal("-180"), le=Decimal("180"))


class DestinationRead(BaseModel):
    """Resolved destination coordinates echoed in consolidation responses."""

    name: str
    province: str
    geo_lat: float
    geo_lng: float


class SandboxLotInput(BaseModel):
    """Transient sandbox lot entry (never persisted into real lots table)."""

    lot_code: str = Field(min_length=1, max_length=40)
    farm_name: str = Field(min_length=1, max_length=160)
    province: str = Field(min_length=1, max_length=80)
    geo_lat: Decimal = Field(ge=Decimal("-90"), le=Decimal("90"))
    geo_lng: Decimal = Field(ge=Decimal("-180"), le=Decimal("180"))
    declared_weight_kg: Decimal = Field(gt=0, decimal_places=2)
    crates_total: int = Field(gt=0)
    cultivar: str | None = Field(default="xoai_keo", max_length=32)
    truck_2t_accessible: bool | None = None
    feeder_transfer_required: bool = False
    estimated_feeder_cost_vnd: Decimal | None = Field(default=None, ge=0)


class ConsolidationPlanRequest(BaseModel):
    """Input parameters for real-DB or sandbox auto-consolidation planning."""

    source_mode: SourceMode = "real_db"
    factory_id: uuid.UUID | None = None
    receiving_date: date | None = None
    lot_ids: list[uuid.UUID] | None = None
    destination: DestinationInput | None = None
    sandbox_lots: list[SandboxLotInput] | None = None
    ripeness_profile: RipenessProfile = "soft_ripe"
    target_arrival_time: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    vehicle_payload_kg: Decimal = Field(default=Decimal("2000"), gt=0, le=Decimal("20000"))
    max_stops_per_trip: int = Field(default=3, ge=1, le=5)
    include_empty_crate_return_fee: bool = True

    @field_validator("target_arrival_time")
    @classmethod
    def validate_clock_time(cls, value: str) -> str:
        """Ensure HH:MM clock values are valid 24-hour times."""
        hour_str, minute_str = value.split(":")
        hour = int(hour_str)
        minute = int(minute_str)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("target_arrival_time must be a valid 24-hour HH:MM time.")
        return value


class PlannedStop(BaseModel):
    """Ordered pickup or factory destination stop inside a planned trip."""

    is_own: bool = True
    sequence: int
    stop_type: Literal["pickup", "destination"]
    lot_code: str | None = None
    label: str
    province: str
    geo_lat: float | None
    geo_lng: float | None
    eta_time: str
    departure_time: str
    loading_minutes: int
    leg_distance_km: float
    leg_duration_min: int
    crates: int
    net_weight_kg: float
    gross_weight_kg: float
    truck_2t_accessible: bool | None = None
    feeder_transfer_required: bool = False
    feeder_cost_vnd: int = 0


class FreightAllocationRow(BaseModel):
    """Deterministic Largest Remainder freight cost allocation for one lot."""

    lot_code: str
    farm_name: str
    net_weight_kg: float
    crates_total: int
    gross_weight_kg: float
    solo_distance_km: float
    solo_cost_vnd: int
    share_pct: float
    exact_allocated_vnd: float
    allocated_freight_vnd: int
    rounding_adjustment_vnd: int
    savings_vnd: int
    savings_pct: float


class ConstraintCheck(BaseModel):
    """Hard or advisory operational check evaluated for a planned trip."""

    code: str
    label: str
    status: ConstraintStatus
    detail: str


class PlannedTrip(BaseModel):
    """One consolidated 1T/2T truck trip with stops, route geometry, costs, and checks."""

    offer_ids: list[uuid.UUID] = Field(default_factory=list)
    has_hidden_stops: bool = False
    trip_code: str
    color_hex: str
    vehicle_class: str
    gross_vehicle_weight_kg: float
    total_net_kg: float
    total_gross_cargo_kg: float
    total_crates: int
    crate_limit: int
    utilization_pct: float
    stacking_status: StackingStatus
    can_confirm: bool
    road_distance_km: float
    within_120km_policy: bool
    estimated_duration_min: int
    routing_provider: RoutingProvider
    estimated_toll_vnd: int | None = None
    base_truck_cost_vnd: int
    extra_stops_fee_vnd: int
    loading_fee_vnd: int
    waiting_fee_vnd: int
    crate_return_fee_vnd: int
    feeder_transfer_fee_vnd: int
    total_trip_cost_vnd: int
    sum_solo_cost_vnd: int
    savings_vnd: int
    savings_pct: float
    peak_hour_ban_warning: str | None = None
    google_maps_nav_url: str | None
    route_geometry: list[list[float]]
    stops: list[PlannedStop]
    allocations: list[FreightAllocationRow]
    constraint_checks: list[ConstraintCheck]


class UnassignedLot(BaseModel):
    """Lot excluded from routing due to missing coordinates, weight cap, or data gaps."""

    lot_code: str
    farm_name: str
    reason: str


class ConsolidationSummary(BaseModel):
    """Aggregate KPIs comparing solo baselines against consolidated trips."""

    total_trips: int
    total_lots: int
    total_net_kg: float
    total_gross_cargo_kg: float
    total_crates: int
    solo_total_distance_km: float
    consolidated_total_distance_km: float
    distance_saved_km: float
    solo_total_cost_vnd: int
    consolidated_total_cost_vnd: int
    total_savings_vnd: int
    total_savings_pct: float
    estimated_co2_solo_kg: float
    estimated_co2_consolidated_kg: float
    co2_saved_pct: float
    includes_bot_toll: bool
    disclosure_note: str


class ConsolidationPlanResponse(BaseModel):
    """Complete auto-consolidation plan response."""

    source_mode: SourceMode
    is_simulated_data: bool
    routing_provider: RoutingProvider
    vietmap_tilemap_active: bool
    vietmap_routing_warning: str | None = None
    cache_hits: int
    live_api_calls: int
    destination: DestinationRead
    summary: ConsolidationSummary
    trips: list[PlannedTrip]
    unassigned_lots: list[UnassignedLot]
