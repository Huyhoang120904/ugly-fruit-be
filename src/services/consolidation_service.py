"""Auto-consolidation planner, GHN tariff engine, constraint guard, and freight allocator."""

import math
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, cast

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import UserRole
from src.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from src.models.demand import FactoryDemand
from src.models.identity import CollectionPoint, Factory
from src.models.lot import Lot
from src.models.offer import LotOffer
from src.models.user import User
from src.repositories.identity_repository import (
    CollectionPointRepository,
    OrganizationMemberRepository,
)
from src.repositories.trip_repository import TripRepository
from src.schemas.consolidation import (
    CandidateCollectionPoint,
    CandidateFactory,
    CandidateLot,
    ConsolidationCandidatesResponse,
    ConsolidationPlanRequest,
    ConsolidationPlanResponse,
    ConsolidationSummary,
    ConstraintCheck,
    DestinationRead,
    FreightAllocationRow,
    PlannedStop,
    PlannedTrip,
    StackingStatus,
    UnassignedLot,
)
from src.services.lot_service import can_grower_access_lot
from src.services.vietmap_service import (
    HAVERSINE_ROAD_FACTOR,
    RouteResult,
    RoutingBatchContext,
    VietMapService,
    haversine_km,
)
from src.utils import clock

# Physical crate and truck constants (bản fix §3 & MVP-2026-12-26.md)
CRATE_TARE_KG = Decimal("1.8")
TRUCK_1T_CURB_KG = Decimal("1800")
TRUCK_2T_CURB_KG = Decimal("2800")
SOFT_RIPE_MAX_CRATES = 84
FIRM_MAX_CRATES = 112
LOADING_MIN_PER_STOP = 30
MAX_POLICY_KM = Decimal("120")

# GHN 1-way stepped tariff & provisional surcharge assumptions (*)
EXTRA_STOP_FEE_VND = 100_000
LOADING_FEE_PER_KG_VND = Decimal("300")
WAITING_FEE_PER_TRIP_VND = 100_000
CRATE_RETURN_FEE_PER_LOT_VND = 100_000
DEFAULT_FEEDER_FEE_VND = 150_000

# EPA Scope 3 Cat 4 diesel emissions estimate (L/100km & kg CO2/L, bản fix §6)
CO2_1T_L_PER_100KM = Decimal("8.0")
CO2_2T_L_PER_100KM = Decimal("11.0")
CO2_KG_PER_LITER = Decimal("2.69")

# Clustering objective penalties (km-equivalent)
SOLO_TRIP_PENALTY_KM = 12.0

TRIP_COLORS: tuple[str, ...] = ("#0284C7", "#7C3AED", "#0F766E", "#BE123C")

# Peak-hour truck ban windows as (start_min, end_min, label)
DONG_NAI_BAN_WINDOWS: tuple[tuple[int, int, str], ...] = (
    (5 * 60, 8 * 60, "05:00-08:00"),
    (11 * 60, 13 * 60, "11:00-13:00"),
    (16 * 60, 19 * 60, "16:00-19:00"),
)
HCMC_BAN_WINDOWS: tuple[tuple[int, int, str], ...] = (
    (6 * 60, 9 * 60, "06:00-09:00"),
    (16 * 60, 20 * 60, "16:00-20:00"),
)

DISCLOSURE_NOTE_VI = (
    "Số liệu ước tính dùng biểu giá 1 chiều GHN (19/05/2026) và phụ phí giả định (*): "
    "thêm điểm 100.000 đ, bốc xếp 300 đ/kg, xe chờ 100.000 đ/chuyến, "
    "trả sọt rỗng 100.000 đ/vựa, tăng bo hẻm nhỏ 150.000 đ/vườn. "
    "Không dùng tỷ lệ mô phỏng (31,62% / 41% / 9-15%) làm kết quả thực tế hay báo giá cam kết."
)


@dataclass(frozen=True)
class PlanningLot:
    """Normalized lot entity used uniformly by both real_db and sandbox planners."""

    lot_code: str
    farm_name: str
    province: str
    geo_lat: float
    geo_lng: float
    net_weight_kg: Decimal
    crates_total: int
    gross_weight_kg: Decimal
    truck_2t_accessible: bool | None
    feeder_transfer_required: bool
    estimated_feeder_cost_vnd: int
    origin_point_id: uuid.UUID | None = None
    ripeness: str | None = None
    offer_id: uuid.UUID | None = None
    is_own: bool = True


@dataclass(frozen=True)
class AllocationInput:
    """Minimal input required by the deterministic Largest Remainder allocator."""

    lot_code: str
    solo_cost_vnd: int


@dataclass(frozen=True)
class AllocationOutput:
    """Computed freight split for a single lot within a trip."""

    lot_code: str
    share_pct: Decimal
    exact_allocated_vnd: Decimal
    allocated_freight_vnd: int
    rounding_adjustment_vnd: int
    savings_vnd: int
    savings_pct: Decimal


def _strip_accents(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _round_to_nearest_1000(value: Decimal) -> int:
    thousands = (value / Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(thousands) * 1000


def _round_vnd(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _format_clock(total_minutes: int) -> str:
    mod = total_minutes % 1440
    return f"{mod // 60:02d}:{mod % 60:02d}"


def _parse_clock_minutes(clock_str: str) -> int:
    hour_str, minute_str = clock_str.split(":")
    return int(hour_str) * 60 + int(minute_str)


def calc_ghn_base_cost_vnd(
    distance_km: Decimal,
    vehicle_class: Literal["truck_1t", "truck_2t"],
) -> int:
    """Compute GHN 1-way stepped freight cost rounded to the nearest 1,000 VND."""
    d = max(Decimal("0"), distance_km)
    if vehicle_class == "truck_1t":
        if d <= Decimal("4"):
            raw = Decimal("250000")
        elif d <= Decimal("20"):
            raw = Decimal("250000") + (d - Decimal("4")) * Decimal("13000")
        else:
            raw = Decimal("458000") + (d - Decimal("20")) * Decimal("11000")
    else:
        if d <= Decimal("4"):
            raw = Decimal("350000")
        elif d <= Decimal("20"):
            raw = Decimal("350000") + (d - Decimal("4")) * Decimal("15000")
        else:
            raw = Decimal("590000") + (d - Decimal("20")) * Decimal("13000")
    return _round_to_nearest_1000(raw)


def calc_co2_kg(
    distance_km: Decimal,
    vehicle_class: Literal["truck_1t", "truck_2t"],
) -> Decimal:
    """Estimate Scope 3 Cat 4 loaded one-way diesel CO2e emission in kg."""
    liters_per_100km = CO2_1T_L_PER_100KM if vehicle_class == "truck_1t" else CO2_2T_L_PER_100KM
    raw = distance_km * (liters_per_100km / Decimal("100")) * CO2_KG_PER_LITER
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def allocate_largest_remainder(
    trip_total_vnd: int,
    lots: list[AllocationInput],
    step_vnd: int = 1000,
) -> list[AllocationOutput]:
    """Deterministically allocate trip freight so SUM(allocated) == trip_total_vnd exactly.

    Uses Largest Remainder on integer step units (1,000 VND when divisible, else 1 VND)
    with tie-break: remainder DESC, solo_cost_vnd DESC, lot_code ASC.
    """
    if not lots:
        return []
    sum_solo = sum(lot.solo_cost_vnd for lot in lots)
    if sum_solo <= 0:
        raise BadRequestError(
            "Không thể chia cước khi tổng chi phí đi riêng <= 0.",
            code="INVALID_SOLO_COST",
        )

    effective_step = step_vnd if (step_vnd > 0 and trip_total_vnd % step_vnd == 0) else 1
    total_steps = trip_total_vnd // effective_step

    base_steps: list[int] = []
    remainders: list[int] = []
    exact_values: list[Decimal] = []
    for lot in lots:
        numerator = total_steps * lot.solo_cost_vnd
        base_steps.append(numerator // sum_solo)
        remainders.append(numerator % sum_solo)
        exact_val = (Decimal(trip_total_vnd) * Decimal(lot.solo_cost_vnd)) / Decimal(sum_solo)
        exact_values.append(exact_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    remaining_steps = total_steps - sum(base_steps)
    ranked_indices = sorted(
        range(len(lots)),
        key=lambda idx: (-remainders[idx], -lots[idx].solo_cost_vnd, lots[idx].lot_code),
    )
    allocated_steps = list(base_steps)
    for idx in ranked_indices[:remaining_steps]:
        allocated_steps[idx] += 1

    if effective_step > 1 and any(
        steps * effective_step > lot.solo_cost_vnd
        for steps, lot in zip(allocated_steps, lots, strict=True)
    ):
        return allocate_largest_remainder(trip_total_vnd, lots, 1)

    outputs: list[AllocationOutput] = []
    for idx, lot in enumerate(lots):
        allocated_vnd = allocated_steps[idx] * effective_step
        exact_rounded = _round_vnd(exact_values[idx])
        share_pct = ((Decimal(lot.solo_cost_vnd) * Decimal("100")) / Decimal(sum_solo)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        savings_vnd = lot.solo_cost_vnd - allocated_vnd
        savings_pct = (
            ((Decimal(savings_vnd) * Decimal("100")) / Decimal(lot.solo_cost_vnd)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if lot.solo_cost_vnd > 0
            else Decimal("0.00")
        )
        outputs.append(
            AllocationOutput(
                lot_code=lot.lot_code,
                share_pct=share_pct,
                exact_allocated_vnd=exact_values[idx],
                allocated_freight_vnd=allocated_vnd,
                rounding_adjustment_vnd=allocated_vnd - exact_rounded,
                savings_vnd=savings_vnd,
                savings_pct=savings_pct,
            )
        )
    return outputs


def _order_farthest_first(
    lots: list[PlanningLot],
    dest_lat: float,
    dest_lng: float,
) -> list[PlanningLot]:
    return sorted(
        lots,
        key=lambda lot: (
            -haversine_km(lot.geo_lat, lot.geo_lng, dest_lat, dest_lng),
            lot.lot_code,
        ),
    )


def _route_estimate_km(
    ordered_lots: list[PlanningLot],
    dest_lat: float,
    dest_lng: float,
) -> float:
    total = 0.0
    for idx in range(len(ordered_lots) - 1):
        total += haversine_km(
            ordered_lots[idx].geo_lat,
            ordered_lots[idx].geo_lng,
            ordered_lots[idx + 1].geo_lat,
            ordered_lots[idx + 1].geo_lng,
        )
    if ordered_lots:
        total += haversine_km(
            ordered_lots[-1].geo_lat,
            ordered_lots[-1].geo_lng,
            dest_lat,
            dest_lng,
        )
    return total * float(HAVERSINE_ROAD_FACTOR) + SOLO_TRIP_PENALTY_KM


def _crate_limit(lots: list[PlanningLot]) -> int:
    return FIRM_MAX_CRATES if all(lot.ripeness == "firm" for lot in lots) else SOFT_RIPE_MAX_CRATES


def _fits_crates(lots: list[PlanningLot]) -> bool:
    return sum(lot.crates_total for lot in lots) <= _crate_limit(lots)


def solve_clusters(
    lots: list[PlanningLot],
    *,
    dest_lat: float,
    dest_lng: float,
    vehicle_payload_kg: Decimal,
    max_stops_per_trip: int,
) -> list[list[PlanningLot]]:
    """Partition lots into valid 1..max_stops trips minimizing road km + trip penalty.

    Uses exact bitmask DP for N <= 9 and bearing-sweep greedy for N > 9.
    Each cluster carries whole lots within its payload and stacking limits.
    """
    n = len(lots)
    if n == 0:
        return []

    if n <= 9:
        full_mask = (1 << n) - 1
        subset_cost: dict[int, tuple[float, list[PlanningLot]]] = {}

        for mask in range(1, full_mask + 1):
            count = mask.bit_count()
            if count > max_stops_per_trip:
                continue
            members = [lots[i] for i in range(n) if mask & (1 << i)]
            gross_sum = sum((m.gross_weight_kg for m in members), Decimal("0"))
            if gross_sum > vehicle_payload_kg or not _fits_crates(members):
                continue
            ordered = _order_farthest_first(members, dest_lat, dest_lng)
            subset_cost[mask] = (_route_estimate_km(ordered, dest_lat, dest_lng), ordered)

        dp_cost: list[float] = [math.inf] * (full_mask + 1)
        dp_choice: list[int] = [0] * (full_mask + 1)
        dp_cost[0] = 0.0

        valid_by_first_bit: dict[int, list[int]] = {i: [] for i in range(n)}
        for mask in subset_cost:
            lowest_bit = (mask & -mask).bit_length() - 1
            valid_by_first_bit[lowest_bit].append(mask)

        for mask in range(1, full_mask + 1):
            first_bit = (mask & -mask).bit_length() - 1
            best = math.inf
            best_sub = 0
            for sub in valid_by_first_bit[first_bit]:
                if (sub & mask) != sub:
                    continue
                candidate = dp_cost[mask ^ sub] + subset_cost[sub][0]
                if candidate < best:
                    best = candidate
                    best_sub = sub
            dp_cost[mask] = best
            dp_choice[mask] = best_sub

        clusters: list[list[PlanningLot]] = []
        cursor = full_mask
        while cursor > 0:
            chosen = dp_choice[cursor]
            if chosen == 0:
                break
            clusters.append(subset_cost[chosen][1])
            cursor ^= chosen
        return clusters

    # Bearing-sweep greedy fallback for N > 9.
    sorted_by_bearing = sorted(
        lots,
        key=lambda lot: (
            math.atan2(lot.geo_lat - dest_lat, lot.geo_lng - dest_lng),
            -haversine_km(lot.geo_lat, lot.geo_lng, dest_lat, dest_lng),
            lot.lot_code,
        ),
    )
    greedy_clusters: list[list[PlanningLot]] = []
    current: list[PlanningLot] = []
    current_gross = Decimal("0")
    for lot in sorted_by_bearing:
        if current and (
            not _fits_crates([*current, lot])
            or len(current) >= max_stops_per_trip
            or current_gross + lot.gross_weight_kg > vehicle_payload_kg
        ):
            greedy_clusters.append(_order_farthest_first(current, dest_lat, dest_lng))
            current = []
            current_gross = Decimal("0")
        current.append(lot)
        current_gross += lot.gross_weight_kg
    if current:
        greedy_clusters.append(_order_farthest_first(current, dest_lat, dest_lng))
    return greedy_clusters


def _intervals_overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    return start_a < end_b and end_a > start_b


def detect_peak_hour_ban_warning(
    *,
    trip_start_min: int,
    trip_end_min: int,
    provinces: set[str],
    vehicle_class: Literal["truck_1t", "truck_2t"],
) -> str | None:
    """Check whether trip operating minutes intersect Đồng Nai or TP.HCM peak truck bans."""
    if vehicle_class != "truck_2t":
        return None

    normalized_provinces = {_strip_accents(p) for p in provinces}
    checks: list[tuple[str, tuple[tuple[int, int, str], ...]]] = []
    if any("dong nai" in p for p in normalized_provinces):
        checks.append(("Đồng Nai (áp dụng 10/04/2026)", DONG_NAI_BAN_WINDOWS))
    if any(("ho chi minh" in p or "tp.hcm" in p or "hcm" in p) for p in normalized_provinces):
        checks.append(("TP.HCM", HCMC_BAN_WINDOWS))

    # Check overlapping day offsets (-1, 0, +1) so overnight starts around 23:30 are handled.
    hits: list[str] = []
    for region_label, windows in checks:
        matched_labels: list[str] = []
        for win_start, win_end, win_label in windows:
            if any(
                _intervals_overlap(
                    trip_start_min,
                    trip_end_min,
                    win_start + day_offset * 1440,
                    win_end + day_offset * 1440,
                )
                for day_offset in (-1, 0, 1)
            ):
                matched_labels.append(win_label)
        if matched_labels:
            hits.append(f"{region_label}: {', '.join(matched_labels)}")

    if not hits:
        return None
    return (
        "Khung giờ xe 2T giao cắt giờ cấm tải ("
        + "; ".join(hits)
        + "). Cần xác nhận tuyến miễn cấm tải hoặc dời ca trước khi khóa chuyến."
    )


def _distribute_leg_metrics(
    waypoints: list[tuple[float, float]],
    total_distance_km: Decimal,
    total_duration_min: int,
) -> list[tuple[Decimal, int]]:
    """Split trip road distance and duration across legs proportionally by Haversine."""
    num_legs = max(0, len(waypoints) - 1)
    if num_legs == 0:
        return []
    raw_weights = [
        max(
            0.01,
            haversine_km(
                waypoints[i][0],
                waypoints[i][1],
                waypoints[i + 1][0],
                waypoints[i + 1][1],
            ),
        )
        for i in range(num_legs)
    ]
    total_w = sum(raw_weights)
    legs: list[tuple[Decimal, int]] = []
    acc_dist = Decimal("0")
    acc_dur = 0
    for i, w in enumerate(raw_weights):
        if i == num_legs - 1:
            leg_dist = max(Decimal("0"), total_distance_km - acc_dist).quantize(Decimal("0.01"))
            leg_dur = max(1, total_duration_min - acc_dur)
        else:
            ratio = Decimal(str(w / total_w))
            leg_dist = (total_distance_km * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            leg_dur = max(1, round(total_duration_min * (w / total_w)))
            acc_dist += leg_dist
            acc_dur += leg_dur
        legs.append((leg_dist, leg_dur))
    return legs


class ConsolidationService:
    """Orchestrates candidate listing, clustering, VietMap/OSRM routing, and freight split."""

    def __init__(self, db: AsyncSession, vietmap: VietMapService | None = None) -> None:
        self.db = db
        self.vietmap = vietmap or VietMapService()

    async def get_candidates(self, current_user: User) -> ConsolidationCandidatesResponse:
        """Return real PostgreSQL collection point, active factories, and eligible lots."""
        member_repo = OrganizationMemberRepository(self.db)
        cp_repo = CollectionPointRepository(self.db)

        own_cp: CollectionPoint | None = None
        if current_user.role == UserRole.GROWER.value:
            member = await member_repo.get_primary_for_user(current_user.id)
            if member is not None and member.scoped_collection_point_id is not None:
                own_cp = await cp_repo.get_by_id(member.scoped_collection_point_id)
            if own_cp is None and current_user.primary_org_id is not None:
                own_cp = await cp_repo.get_first_by_org(current_user.primary_org_id)

        factories_stmt = (
            select(Factory)
            .where(Factory.is_active.is_(True))
            .order_by(Factory.province.asc(), Factory.name.asc())
        )
        factories = list((await self.db.execute(factories_stmt)).scalars().all())

        rows = (
            await TripRepository(self.db).eligible()
            if current_user.role in ("admin", "grower")
            else []
        )
        own_pairs = {
            (offer.factory_id, demand.receiving_date)
            for offer, lot, demand, _ in rows
            if can_grower_access_lot(current_user, lot)
        }
        candidates = []
        for offer, lot, demand, cp in rows:
            own = current_user.role == "grower" and can_grower_access_lot(current_user, lot)
            if (
                current_user.role == "grower"
                and (offer.factory_id, demand.receiving_date) not in own_pairs
            ):
                continue
            hidden = current_user.role == "grower" and not own
            candidates.append(self._to_candidate_lot(lot, cp, offer, demand, own, hidden))

        return ConsolidationCandidatesResponse(
            own_collection_point=(
                CandidateCollectionPoint(
                    id=own_cp.id,
                    point_code=own_cp.point_code,
                    name=own_cp.name,
                    province=own_cp.province,
                    commune=own_cp.commune,
                    geo_lat=float(own_cp.geo_lat),
                    geo_lng=float(own_cp.geo_lng),
                    truck_2t_accessible=own_cp.truck_2t_accessible,
                    feeder_transfer_required=own_cp.feeder_transfer_required,
                    estimated_feeder_cost_vnd=(
                        int(own_cp.estimated_feeder_cost_vnd)
                        if own_cp.estimated_feeder_cost_vnd is not None
                        else None
                    ),
                )
                if own_cp is not None
                else None
            ),
            factories=[
                CandidateFactory(
                    id=fac.id,
                    factory_code=fac.factory_code,
                    name=fac.name,
                    province=fac.province,
                    commune=fac.commune,
                    geo_lat=float(fac.geo_lat),
                    geo_lng=float(fac.geo_lng),
                    process_types=list(fac.process_types or []),
                    accepted_cultivars=list(fac.accepted_cultivars or []),
                )
                for fac in factories
            ],
            lots=candidates,
        )

    @staticmethod
    def _to_candidate_lot(
        lot: Lot,
        cp: CollectionPoint | None,
        offer: LotOffer,
        demand: FactoryDemand,
        own: bool,
        hidden: bool,
    ) -> CandidateLot:
        return CandidateLot(
            id=lot.id,
            lot_code=lot.lot_code,
            farm_name=lot.farm_name,
            province=lot.province,
            cultivar=lot.cultivar,
            harvest_date=lot.harvest_date,
            declared_weight_kg=float(lot.declared_weight_kg),
            available_weight_kg=float(lot.available_weight_kg),
            crates_total=lot.crates_total,
            status=lot.status,
            offer_id=offer.id,
            factory_id=offer.factory_id,
            receiving_date=demand.receiving_date,
            window_start=demand.window_start.strftime("%H:%M") if demand.window_start else None,
            window_end=demand.window_end.strftime("%H:%M") if demand.window_end else None,
            ripeness=cast(Literal["firm", "soft_ripe"] | None, lot.ripeness),
            is_own=own,
            collection_point_id=None if hidden else lot.collection_point_id,
            geo_lat=float(cp.geo_lat) if cp is not None and not hidden else None,
            geo_lng=float(cp.geo_lng) if cp is not None and not hidden else None,
            truck_2t_accessible=cp.truck_2t_accessible if cp is not None and not hidden else None,
            feeder_transfer_required=cp.feeder_transfer_required
            if cp is not None and not hidden
            else False,
            estimated_feeder_cost_vnd=(
                int(cp.estimated_feeder_cost_vnd)
                if cp is not None and not hidden and cp.estimated_feeder_cost_vnd is not None
                else None
            ),
        )

    async def _resolve_destination(
        self, payload: ConsolidationPlanRequest
    ) -> tuple[DestinationRead, uuid.UUID | None]:
        if payload.factory_id is not None:
            factory = await self.db.get(Factory, payload.factory_id)
            if factory is None or not factory.is_active:
                raise NotFoundError(
                    "Không tìm thấy nhà máy đích đang hoạt động.",
                    code="FACTORY_NOT_FOUND",
                )
            return (
                DestinationRead(
                    name=factory.name,
                    province=factory.province,
                    geo_lat=float(factory.geo_lat),
                    geo_lng=float(factory.geo_lng),
                ),
                factory.id,
            )
        if payload.destination is not None:
            return (
                DestinationRead(
                    name=payload.destination.name.strip(),
                    province=payload.destination.province.strip(),
                    geo_lat=float(payload.destination.geo_lat),
                    geo_lng=float(payload.destination.geo_lng),
                ),
                None,
            )
        raise BadRequestError(
            "Cần chọn nhà máy đích (factory_id) hoặc tọa độ đích (destination).",
            code="DESTINATION_REQUIRED",
        )

    async def _load_real_db_lots(
        self,
        current_user: User,
        payload: ConsolidationPlanRequest,
        *,
        include_all_reasons: bool,
    ) -> tuple[list[PlanningLot], list[UnassignedLot]]:
        rows = await TripRepository(self.db).eligible(
            factory_id=payload.factory_id,
            receiving_date=payload.receiving_date,
            lot_ids=payload.lot_ids,
        )
        plannable: list[PlanningLot] = []
        unassigned: list[UnassignedLot] = []
        arrival = time.fromisoformat(payload.target_arrival_time)
        for offer, lot, demand, cp in rows:
            own = current_user.role == "grower" and can_grower_access_lot(current_user, lot)
            if (
                demand.window_start
                and demand.window_end
                and not demand.window_start <= arrival <= demand.window_end
            ):
                if include_all_reasons or own or current_user.role == "admin":
                    unassigned.append(
                        UnassignedLot(
                            lot_code=lot.lot_code,
                            farm_name=lot.farm_name,
                            reason="Ngoài khung giờ tiếp nhận.",
                        )
                    )
                continue
            if cp is None:
                if not include_all_reasons and not own and current_user.role == "grower":
                    continue
                unassigned.append(
                    UnassignedLot(
                        lot_code=lot.lot_code,
                        farm_name=lot.farm_name,
                        reason="Điểm gom chưa được gắn tọa độ GPS thực tế.",
                    )
                )
                continue
            net_kg = Decimal(str(lot.declared_weight_kg))
            gross_kg = net_kg + Decimal(lot.crates_total) * CRATE_TARE_KG
            if gross_kg > payload.vehicle_payload_kg:
                if not include_all_reasons and not own and current_user.role == "grower":
                    continue
                unassigned.append(
                    UnassignedLot(
                        lot_code=lot.lot_code,
                        farm_name=lot.farm_name,
                        reason=(
                            f"Khối lượng cả sọt ({gross_kg:.1f} kg) vượt tải trọng xe "
                            f"({payload.vehicle_payload_kg:.0f} kg)."
                        ),
                    )
                )
                continue
            feeder_cost = (
                int(cp.estimated_feeder_cost_vnd)
                if cp.estimated_feeder_cost_vnd is not None
                else (DEFAULT_FEEDER_FEE_VND if cp.feeder_transfer_required else 0)
            )
            plannable.append(
                PlanningLot(
                    lot_code=lot.lot_code,
                    farm_name=lot.farm_name,
                    province=lot.province,
                    geo_lat=float(cp.geo_lat),
                    geo_lng=float(cp.geo_lng),
                    net_weight_kg=net_kg,
                    crates_total=lot.crates_total,
                    gross_weight_kg=gross_kg,
                    truck_2t_accessible=cp.truck_2t_accessible,
                    feeder_transfer_required=cp.feeder_transfer_required,
                    estimated_feeder_cost_vnd=feeder_cost,
                    origin_point_id=cp.id,
                    offer_id=offer.id,
                    ripeness=lot.ripeness,
                    is_own=own,
                )
            )
        return plannable, unassigned

    @staticmethod
    def _load_sandbox_lots(
        payload: ConsolidationPlanRequest,
    ) -> tuple[list[PlanningLot], list[UnassignedLot]]:
        plannable: list[PlanningLot] = []
        unassigned: list[UnassignedLot] = []
        seen_codes: set[str] = set()
        for item in payload.sandbox_lots or []:
            lot_code = item.lot_code.strip()
            if lot_code in seen_codes:
                raise BadRequestError(
                    f"Mã lô '{lot_code}' bị trùng lặp trong danh sách sandbox_lots.",
                    code="DUPLICATE_LOT_CODE",
                )
            seen_codes.add(lot_code)
            net_kg = Decimal(str(item.declared_weight_kg))
            gross_kg = net_kg + Decimal(item.crates_total) * CRATE_TARE_KG
            if gross_kg > payload.vehicle_payload_kg:
                unassigned.append(
                    UnassignedLot(
                        lot_code=lot_code,
                        farm_name=item.farm_name,
                        reason=(
                            f"Khối lượng cả sọt ({gross_kg:.1f} kg) vượt tải trọng xe "
                            f"({payload.vehicle_payload_kg:.0f} kg)."
                        ),
                    )
                )
                continue
            feeder_cost = (
                int(item.estimated_feeder_cost_vnd)
                if item.estimated_feeder_cost_vnd is not None
                else (DEFAULT_FEEDER_FEE_VND if item.feeder_transfer_required else 0)
            )
            plannable.append(
                PlanningLot(
                    lot_code=lot_code,
                    ripeness=payload.ripeness_profile,
                    farm_name=item.farm_name.strip(),
                    province=item.province.strip(),
                    geo_lat=float(item.geo_lat),
                    geo_lng=float(item.geo_lng),
                    net_weight_kg=net_kg,
                    crates_total=item.crates_total,
                    gross_weight_kg=gross_kg,
                    truck_2t_accessible=item.truck_2t_accessible,
                    feeder_transfer_required=item.feeder_transfer_required,
                    estimated_feeder_cost_vnd=feeder_cost,
                )
            )
        return plannable, unassigned

    async def plan(
        self,
        current_user: User,
        payload: ConsolidationPlanRequest,
        *,
        http_client: httpx.AsyncClient | None = None,
        exact_group: bool = False,
    ) -> ConsolidationPlanResponse:
        """Compute optimal trips, solo baselines, constraints, and exact freight splits."""
        grower_view = payload.source_mode == "real_db" and current_user.role == "grower"
        if payload.source_mode == "real_db":
            if current_user.role not in ("grower", "admin"):
                raise ForbiddenError("Vai trò không phù hợp.", code="INSUFFICIENT_ROLE")
            if payload.factory_id is None:
                raise BadRequestError("Cần chọn nhà máy.", code="DESTINATION_REQUIRED")
            if payload.receiving_date is None:
                raise BadRequestError("Cần chọn ngày nhận.", code="RECEIVING_DATE_REQUIRED")
            if payload.receiving_date < clock.vn_today():
                raise BadRequestError("Ngày nhận đã qua.", code="RECEIVING_DATE_IN_PAST")
            payload = payload.model_copy(
                update={
                    "max_stops_per_trip": 3,
                    "vehicle_payload_kg": Decimal("2000"),
                    "include_empty_crate_return_fee": True,
                }
            )
        destination, dest_factory_id = await self._resolve_destination(payload)
        is_simulated = payload.source_mode == "sandbox"

        if is_simulated:
            plannable, unassigned = self._load_sandbox_lots(payload)
        else:
            plannable, unassigned = await self._load_real_db_lots(
                current_user, payload, include_all_reasons=exact_group
            )

        batch = RoutingBatchContext()
        for lot in plannable:
            if not _fits_crates([lot]) and (exact_group or not grower_view or lot.is_own):
                unassigned.append(
                    UnassignedLot(
                        lot_code=lot.lot_code,
                        farm_name=lot.farm_name,
                        reason=f"Số sọt vượt giới hạn {_crate_limit([lot])} sọt.",
                    )
                )
        plannable = [lot for lot in plannable if _fits_crates([lot])]

        if not plannable:
            empty_summary = ConsolidationSummary(
                total_trips=0,
                total_lots=0,
                total_net_kg=0.0,
                total_gross_cargo_kg=0.0,
                total_crates=0,
                solo_total_distance_km=0.0,
                consolidated_total_distance_km=0.0,
                distance_saved_km=0.0,
                solo_total_cost_vnd=0,
                consolidated_total_cost_vnd=0,
                total_savings_vnd=0,
                total_savings_pct=0.0,
                estimated_co2_solo_kg=0.0,
                estimated_co2_consolidated_kg=0.0,
                co2_saved_pct=0.0,
                includes_bot_toll=False,
                disclosure_note=DISCLOSURE_NOTE_VI,
            )
            return ConsolidationPlanResponse(
                source_mode=payload.source_mode,
                is_simulated_data=is_simulated,
                routing_provider="haversine_fallback",
                vietmap_tilemap_active=self.vietmap.tilemap_configured,
                vietmap_routing_warning=None,
                cache_hits=0,
                live_api_calls=0,
                destination=destination,
                summary=empty_summary,
                trips=[],
                unassigned_lots=unassigned,
            )

        if exact_group:
            clusters = [_order_farthest_first(plannable, destination.geo_lat, destination.geo_lng)]
        else:
            clusters = solve_clusters(
                plannable,
                dest_lat=destination.geo_lat,
                dest_lng=destination.geo_lng,
                vehicle_payload_kg=payload.vehicle_payload_kg,
                max_stops_per_trip=payload.max_stops_per_trip,
            )
        if grower_view:
            clusters = [cluster for cluster in clusters if any(lot.is_own for lot in cluster)]
        plannable = [lot for cluster in clusters for lot in cluster]
        # Stable ordering by farthest origin stop first for consistent trip numbering.
        clusters.sort(
            key=lambda cluster: (
                -haversine_km(
                    cluster[0].geo_lat,
                    cluster[0].geo_lng,
                    destination.geo_lat,
                    destination.geo_lng,
                ),
                cluster[0].lot_code,
            )
        )

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=12.0)
        try:
            solo_results: dict[str, tuple[RouteResult, int]] = {}

            # Price each lot on the smallest truck that fits.
            for lot in plannable:
                solo_vehicle: Literal["truck_1t", "truck_2t"] = (
                    "truck_1t" if lot.gross_weight_kg <= 1000 else "truck_2t"
                )
                solo_gvw = (
                    TRUCK_1T_CURB_KG if solo_vehicle == "truck_1t" else TRUCK_2T_CURB_KG
                ) + lot.gross_weight_kg
                solo_route = await self.vietmap.compute_route(
                    self.db,
                    waypoints=[
                        (lot.geo_lat, lot.geo_lng),
                        (destination.geo_lat, destination.geo_lng),
                    ],
                    gross_vehicle_weight_kg=solo_gvw,
                    request_type="solo_baseline",
                    batch=batch,
                    vehicle_profile="truck",
                    origin_point_id=lot.origin_point_id,
                    destination_factory_id=dest_factory_id,
                    is_simulated_data=is_simulated,
                    http_client=client,
                )
                solo_base = calc_ghn_base_cost_vnd(solo_route.road_distance_km, solo_vehicle)
                solo_loading = _round_vnd(lot.net_weight_kg * LOADING_FEE_PER_KG_VND)
                solo_crate_ret = (
                    CRATE_RETURN_FEE_PER_LOT_VND if payload.include_empty_crate_return_fee else 0
                )
                solo_toll = int(solo_route.estimated_toll_vnd or 0)
                solo_cost = (
                    solo_base + solo_loading + WAITING_FEE_PER_TRIP_VND + solo_crate_ret + solo_toll
                )
                if solo_vehicle == "truck_2t" and lot.feeder_transfer_required:
                    solo_cost += lot.estimated_feeder_cost_vnd
                solo_results[lot.lot_code] = (solo_route, solo_cost)

            # 2. Route and validate each consolidated cluster.
            trips: list[PlannedTrip] = []
            consol_total_dist = Decimal("0")
            consol_total_cost = 0
            consol_total_co2 = Decimal("0")
            all_have_toll = True
            target_arrival_min = _parse_clock_minutes(payload.target_arrival_time)

            for cluster in clusters:
                trip_idx = len(trips)
                crate_limit = _crate_limit(cluster)
                total_net = sum((lot.net_weight_kg for lot in cluster), Decimal("0"))
                total_gross_cargo = sum((lot.gross_weight_kg for lot in cluster), Decimal("0"))
                total_crates = sum(lot.crates_total for lot in cluster)

                vehicle_class: Literal["truck_1t", "truck_2t"] = (
                    "truck_1t"
                    if len(cluster) == 1 and total_gross_cargo <= Decimal("1000")
                    else "truck_2t"
                )
                curb_kg = TRUCK_1T_CURB_KG if vehicle_class == "truck_1t" else TRUCK_2T_CURB_KG
                gvw_kg = curb_kg + total_gross_cargo

                waypoints = [(lot.geo_lat, lot.geo_lng) for lot in cluster] + [
                    (destination.geo_lat, destination.geo_lng)
                ]
                trip_route = (
                    solo_results[cluster[0].lot_code][0]
                    if len(cluster) == 1
                    else await self.vietmap.compute_route(
                        self.db,
                        waypoints=waypoints,
                        gross_vehicle_weight_kg=gvw_kg,
                        request_type="consolidated_trip",
                        batch=batch,
                        vehicle_profile="truck",
                        origin_point_id=cluster[0].origin_point_id,
                        destination_factory_id=dest_factory_id,
                        is_simulated_data=is_simulated,
                        http_client=client,
                    )
                )

                base_cost = calc_ghn_base_cost_vnd(trip_route.road_distance_km, vehicle_class)
                extra_stops_fee = EXTRA_STOP_FEE_VND * max(0, len(cluster) - 1)
                loading_fee = _round_vnd(total_net * LOADING_FEE_PER_KG_VND)
                waiting_fee = WAITING_FEE_PER_TRIP_VND
                crate_return_fee = (
                    CRATE_RETURN_FEE_PER_LOT_VND * len(cluster)
                    if payload.include_empty_crate_return_fee
                    else 0
                )
                feeder_fee = (
                    sum(
                        lot.estimated_feeder_cost_vnd
                        for lot in cluster
                        if lot.feeder_transfer_required
                    )
                    if vehicle_class == "truck_2t"
                    else 0
                )
                toll_vnd = (
                    int(trip_route.estimated_toll_vnd)
                    if trip_route.estimated_toll_vnd is not None
                    else None
                )
                total_trip_cost = (
                    base_cost
                    + extra_stops_fee
                    + loading_fee
                    + waiting_fee
                    + crate_return_fee
                    + feeder_fee
                    + (toll_vnd or 0)
                )
                sum_solo_cost = sum(solo_results[lot.lot_code][1] for lot in cluster)
                if not exact_group and len(cluster) > 1 and total_trip_cost > sum_solo_cost:
                    clusters.extend([lot] for lot in cluster if not grower_view or lot.is_own)
                    continue
                all_have_toll = all_have_toll and trip_route.estimated_toll_vnd is not None
                trip_savings = sum_solo_cost - total_trip_cost
                trip_savings_pct = (
                    ((Decimal(trip_savings) * Decimal("100")) / Decimal(sum_solo_cost)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if sum_solo_cost > 0
                    else Decimal("0.00")
                )

                # Backward pickup scheduling (30 min loading per stop).
                expected_legs = len(waypoints) - 1
                if (
                    trip_route.leg_metrics is not None
                    and len(trip_route.leg_metrics) == expected_legs
                ):
                    legs = trip_route.leg_metrics
                else:
                    legs = _distribute_leg_metrics(
                        waypoints,
                        trip_route.road_distance_km,
                        trip_route.estimated_duration_min,
                    )
                stop_times: list[tuple[int, int]] = [(target_arrival_min, target_arrival_min)]
                cursor_min = target_arrival_min
                for leg_idx in range(len(cluster) - 1, -1, -1):
                    _, leg_dur = legs[leg_idx]
                    departure_min = cursor_min - leg_dur
                    eta_min = departure_min - LOADING_MIN_PER_STOP
                    stop_times.append((eta_min, departure_min))
                    cursor_min = eta_min
                stop_times.reverse()

                stops: list[PlannedStop] = []
                for idx, lot in enumerate(cluster):
                    leg_dist, leg_dur = legs[idx]
                    eta_min, dep_min = stop_times[idx]
                    stop_feeder = (
                        lot.estimated_feeder_cost_vnd
                        if (vehicle_class == "truck_2t" and lot.feeder_transfer_required)
                        else 0
                    )
                    stops.append(
                        PlannedStop(
                            is_own=lot.is_own,
                            sequence=idx + 1,
                            stop_type="pickup",
                            lot_code=lot.lot_code,
                            label=lot.farm_name,
                            province=lot.province,
                            geo_lat=lot.geo_lat,
                            geo_lng=lot.geo_lng,
                            eta_time=_format_clock(eta_min),
                            departure_time=_format_clock(dep_min),
                            loading_minutes=LOADING_MIN_PER_STOP,
                            leg_distance_km=float(leg_dist),
                            leg_duration_min=leg_dur,
                            crates=lot.crates_total,
                            net_weight_kg=float(lot.net_weight_kg),
                            gross_weight_kg=float(lot.gross_weight_kg),
                            truck_2t_accessible=lot.truck_2t_accessible,
                            feeder_transfer_required=lot.feeder_transfer_required,
                            feeder_cost_vnd=stop_feeder,
                        )
                    )
                stops.append(
                    PlannedStop(
                        is_own=is_simulated,
                        sequence=len(cluster) + 1,
                        stop_type="destination",
                        lot_code=None,
                        label=destination.name,
                        province=destination.province,
                        geo_lat=destination.geo_lat,
                        geo_lng=destination.geo_lng,
                        eta_time=_format_clock(target_arrival_min),
                        departure_time=_format_clock(target_arrival_min),
                        loading_minutes=0,
                        leg_distance_km=0.0,
                        leg_duration_min=0,
                        crates=total_crates,
                        net_weight_kg=float(total_net),
                        gross_weight_kg=float(total_gross_cargo),
                        truck_2t_accessible=True,
                        feeder_transfer_required=False,
                        feeder_cost_vnd=0,
                    )
                )

                # Peak-hour truck ban check.
                provinces = {lot.province for lot in cluster} | {destination.province}
                trip_start_min = stop_times[0][0]
                peak_warning = detect_peak_hour_ban_warning(
                    trip_start_min=trip_start_min,
                    trip_end_min=target_arrival_min,
                    provinces=provinces,
                    vehicle_class=vehicle_class,
                )

                # Stacking limit & 5 hard constraint checks.
                stacking_status: StackingStatus = "ok"
                if crate_limit == SOFT_RIPE_MAX_CRATES and total_crates > crate_limit:
                    stacking_status = "exceeds_soft_ripe_limit"
                elif total_crates > crate_limit:
                    stacking_status = "exceeds_firm_limit"

                constraint_checks = self._build_constraint_checks(
                    cluster=cluster,
                    vehicle_class=vehicle_class,
                    vehicle_payload_kg=payload.vehicle_payload_kg,
                    max_stops_per_trip=payload.max_stops_per_trip,
                    total_gross_cargo=total_gross_cargo,
                    total_crates=total_crates,
                    crate_limit=crate_limit,
                    gvw_kg=gvw_kg,
                    stacking_status=stacking_status,
                    feeder_fee=feeder_fee,
                    peak_warning=peak_warning,
                    total_trip_cost=total_trip_cost,
                    sum_solo_cost=sum_solo_cost,
                )
                if not is_simulated and payload.receiving_date is not None:
                    midnight = datetime.combine(payload.receiving_date, time.min, clock.VN_TZ)
                    future_pickup = midnight + timedelta(minutes=trip_start_min) > clock.now()
                    constraint_checks.append(
                        ConstraintCheck(
                            code="pickup_time",
                            label="Giờ đón đầu tiên",
                            status="pass" if future_pickup else "blocked",
                            detail="Giờ đón đầu tiên còn ở phía trước."
                            if future_pickup
                            else "Đã đến hoặc qua giờ đón đầu tiên.",
                        )
                    )
                can_confirm = stacking_status == "ok" and all(
                    c.status != "blocked" for c in constraint_checks
                )

                # Deterministic Largest Remainder allocation.
                alloc_outputs = allocate_largest_remainder(
                    total_trip_cost,
                    [
                        AllocationInput(
                            lot_code=lot.lot_code,
                            solo_cost_vnd=solo_results[lot.lot_code][1],
                        )
                        for lot in cluster
                    ],
                    step_vnd=1000,
                )
                allocations = [
                    FreightAllocationRow(
                        lot_code=lot.lot_code,
                        farm_name=lot.farm_name,
                        net_weight_kg=float(lot.net_weight_kg),
                        crates_total=lot.crates_total,
                        gross_weight_kg=float(lot.gross_weight_kg),
                        solo_distance_km=float(solo_results[lot.lot_code][0].road_distance_km),
                        solo_cost_vnd=solo_results[lot.lot_code][1],
                        share_pct=float(out.share_pct),
                        exact_allocated_vnd=float(out.exact_allocated_vnd),
                        allocated_freight_vnd=out.allocated_freight_vnd,
                        rounding_adjustment_vnd=out.rounding_adjustment_vnd,
                        savings_vnd=out.savings_vnd,
                        savings_pct=float(out.savings_pct),
                    )
                    for lot, out in zip(cluster, alloc_outputs, strict=True)
                ]

                effective_cap = (
                    Decimal("1000") if vehicle_class == "truck_1t" else payload.vehicle_payload_kg
                )
                utilization_pct = (
                    ((total_gross_cargo * Decimal("100")) / effective_cap).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if effective_cap > 0
                    else Decimal("0.00")
                )

                trips.append(
                    PlannedTrip(
                        offer_ids=[lot.offer_id for lot in cluster if lot.offer_id is not None],
                        trip_code=f"TRIP-{trip_idx + 1:02d}",
                        color_hex=TRIP_COLORS[trip_idx % len(TRIP_COLORS)],
                        vehicle_class=vehicle_class,
                        gross_vehicle_weight_kg=float(gvw_kg.quantize(Decimal("0.01"))),
                        total_net_kg=float(total_net.quantize(Decimal("0.01"))),
                        total_gross_cargo_kg=float(total_gross_cargo.quantize(Decimal("0.01"))),
                        total_crates=total_crates,
                        crate_limit=crate_limit,
                        utilization_pct=float(utilization_pct),
                        stacking_status=stacking_status,
                        can_confirm=can_confirm,
                        road_distance_km=float(trip_route.road_distance_km),
                        within_120km_policy=trip_route.road_distance_km <= MAX_POLICY_KM,
                        estimated_duration_min=trip_route.estimated_duration_min,
                        routing_provider=trip_route.provider,
                        estimated_toll_vnd=toll_vnd,
                        base_truck_cost_vnd=base_cost,
                        extra_stops_fee_vnd=extra_stops_fee,
                        loading_fee_vnd=loading_fee,
                        waiting_fee_vnd=waiting_fee,
                        crate_return_fee_vnd=crate_return_fee,
                        feeder_transfer_fee_vnd=feeder_fee,
                        total_trip_cost_vnd=total_trip_cost,
                        sum_solo_cost_vnd=sum_solo_cost,
                        savings_vnd=trip_savings,
                        savings_pct=float(trip_savings_pct),
                        peak_hour_ban_warning=peak_warning,
                        google_maps_nav_url=trip_route.google_maps_nav_url,
                        route_geometry=trip_route.route_geometry,
                        stops=stops,
                        allocations=allocations,
                        constraint_checks=constraint_checks,
                    )
                )

                consol_total_dist += trip_route.road_distance_km
                consol_total_cost += total_trip_cost
                consol_total_co2 += calc_co2_kg(trip_route.road_distance_km, vehicle_class)
        finally:
            if owns_client:
                await client.aclose()

        visible_codes = {row.lot_code for trip in trips for row in trip.allocations}
        plannable = [lot for lot in plannable if lot.lot_code in visible_codes]
        solo_total_dist = sum(
            (solo_results[lot.lot_code][0].road_distance_km for lot in plannable), Decimal(0)
        )
        solo_total_cost = sum(solo_results[lot.lot_code][1] for lot in plannable)
        solo_total_co2 = sum(
            (
                calc_co2_kg(
                    solo_results[lot.lot_code][0].road_distance_km,
                    "truck_2t" if lot.gross_weight_kg > 1000 else "truck_1t",
                )
                for lot in plannable
            ),
            Decimal(0),
        )
        if grower_view and not exact_group:
            for trip in trips:
                hidden_codes = {
                    stop.lot_code
                    for stop in trip.stops
                    if stop.stop_type == "pickup" and not stop.is_own
                }
                if hidden_codes:
                    trip.has_hidden_stops = True
                    trip.route_geometry = []
                    trip.google_maps_nav_url = None
                    trip.allocations = [
                        row for row in trip.allocations if row.lot_code not in hidden_codes
                    ]
                    access = next(
                        check for check in trip.constraint_checks if check.code == "truck_2t_access"
                    )
                    needs_check = [
                        stop
                        for stop in trip.stops
                        if stop.stop_type == "pickup"
                        and (
                            stop.truck_2t_accessible is None
                            or (
                                trip.vehicle_class == "truck_2t"
                                and (
                                    stop.truck_2t_accessible is False
                                    or stop.feeder_transfer_required
                                )
                            )
                        )
                    ]
                    if needs_check:
                        own_codes = [
                            stop.lot_code for stop in needs_check if stop.is_own and stop.lot_code
                        ]
                        details = (
                            ["Cần kiểm tra đường vào tại " + ", ".join(own_codes) + "."]
                            if own_codes
                            else []
                        )
                        if any(not stop.is_own for stop in needs_check):
                            details.append("Một điểm đón khác cần được kiểm tra.")
                        access.detail = " ".join(details)
                    for stop in trip.stops:
                        if stop.lot_code in hidden_codes:
                            stop.geo_lat = stop.geo_lng = stop.truck_2t_accessible = None
                            stop.feeder_transfer_required = False
                            stop.feeder_cost_vnd = 0
        total_net_all = sum((lot.net_weight_kg for lot in plannable), Decimal("0"))
        total_gross_all = sum((lot.gross_weight_kg for lot in plannable), Decimal("0"))
        total_crates_all = sum(lot.crates_total for lot in plannable)
        dist_saved = (solo_total_dist - consol_total_dist).quantize(Decimal("0.01"))
        savings_total = solo_total_cost - consol_total_cost
        savings_pct_total = (
            ((Decimal(savings_total) * Decimal("100")) / Decimal(solo_total_cost)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if solo_total_cost > 0
            else Decimal("0.00")
        )
        co2_saved_pct = (
            (((solo_total_co2 - consol_total_co2) * Decimal("100")) / solo_total_co2).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if solo_total_co2 > 0
            else Decimal("0.00")
        )

        includes_toll = bool(trips) and all_have_toll
        toll_suffix = (
            " Đã bao gồm phí cầu đường (BOT) từ VietMap Route v4."
            if includes_toll
            else " CHƯA bao gồm phí cầu đường (BOT) do đang dùng tuyến fallback."
        )

        summary = ConsolidationSummary(
            total_trips=len(trips),
            total_lots=len(plannable),
            total_net_kg=float(total_net_all.quantize(Decimal("0.01"))),
            total_gross_cargo_kg=float(total_gross_all.quantize(Decimal("0.01"))),
            total_crates=total_crates_all,
            solo_total_distance_km=float(solo_total_dist.quantize(Decimal("0.01"))),
            consolidated_total_distance_km=float(consol_total_dist.quantize(Decimal("0.01"))),
            distance_saved_km=float(dist_saved),
            solo_total_cost_vnd=solo_total_cost,
            consolidated_total_cost_vnd=consol_total_cost,
            total_savings_vnd=savings_total,
            total_savings_pct=float(savings_pct_total),
            estimated_co2_solo_kg=float(solo_total_co2),
            estimated_co2_consolidated_kg=float(consol_total_co2),
            co2_saved_pct=float(co2_saved_pct),
            includes_bot_toll=includes_toll,
            disclosure_note=DISCLOSURE_NOTE_VI + toll_suffix,
        )

        return ConsolidationPlanResponse(
            source_mode=payload.source_mode,
            is_simulated_data=is_simulated,
            routing_provider=batch.primary_provider,
            vietmap_tilemap_active=self.vietmap.tilemap_configured,
            vietmap_routing_warning=batch.warning,
            cache_hits=batch.cache_hits,
            live_api_calls=batch.live_api_calls,
            destination=destination,
            summary=summary,
            trips=trips,
            unassigned_lots=unassigned,
        )

    @staticmethod
    def _build_constraint_checks(
        *,
        cluster: list[PlanningLot],
        vehicle_class: Literal["truck_1t", "truck_2t"],
        vehicle_payload_kg: Decimal,
        max_stops_per_trip: int,
        total_gross_cargo: Decimal,
        total_crates: int,
        crate_limit: int,
        gvw_kg: Decimal,
        stacking_status: StackingStatus,
        feeder_fee: int,
        peak_warning: str | None,
        total_trip_cost: int,
        sum_solo_cost: int,
    ) -> list[ConstraintCheck]:
        checks: list[ConstraintCheck] = []

        # 1. Stops limit
        stop_ok = len(cluster) <= max_stops_per_trip
        checks.append(
            ConstraintCheck(
                code="stops_limit",
                label="Số điểm đón tối đa",
                status="pass" if stop_ok else "blocked",
                detail=f"{len(cluster)}/{max_stops_per_trip} điểm đón.",
            )
        )

        # 2. Weight limit incl. 1.8 kg crate tare + GVW sent to VietMap
        effective_payload = Decimal("1000") if vehicle_class == "truck_1t" else vehicle_payload_kg
        weight_ok = total_gross_cargo <= effective_payload
        checks.append(
            ConstraintCheck(
                code="weight_limit",
                label="Tải trọng hàng + vỏ sọt (1,8 kg/sọt)",
                status="pass" if weight_ok else "blocked",
                detail=(
                    f"Hàng + sọt: {total_gross_cargo:.1f}/{effective_payload:.0f} kg "
                    f"(GVW gửi VietMap: {gvw_kg:.1f} kg)."
                ),
            )
        )

        # 3. Stacking limit (no auto-splitting)
        if stacking_status == "exceeds_soft_ripe_limit":
            checks.append(
                ConstraintCheck(
                    code="stacking_limit",
                    label="Trần xếp tầng sọt xoài chín mềm",
                    status="blocked",
                    detail=(
                        f"{total_crates}/{crate_limit} sọt - vượt trần 3 tầng (84 sọt). "
                        "Không tự động tách lô; cần đổi xe lớn hơn hoặc hoán đổi lô."
                    ),
                )
            )
        elif stacking_status == "exceeds_firm_limit":
            checks.append(
                ConstraintCheck(
                    code="stacking_limit",
                    label="Trần xếp tầng sọt xoài hườm",
                    status="blocked",
                    detail=(
                        f"{total_crates}/{crate_limit} sọt - vượt trần 4 tầng (112 sọt). "
                        "Không tự động tách lô; cần đổi phương án xe."
                    ),
                )
            )
        else:
            checks.append(
                ConstraintCheck(
                    code="stacking_limit",
                    label="Trần xếp tầng sọt",
                    status="pass",
                    detail=f"{total_crates}/{crate_limit} sọt (trong giới hạn tầng).",
                )
            )

        # 4. 2T alley access / feeder transfer
        feeder_stops = [lot.lot_code for lot in cluster if lot.feeder_transfer_required]
        blocked_2t = [lot.lot_code for lot in cluster if lot.truck_2t_accessible is False]
        unverified_2t = [lot.lot_code for lot in cluster if lot.truck_2t_accessible is None]
        if vehicle_class == "truck_2t" and (feeder_stops or blocked_2t):
            stop_list = ", ".join(sorted(set(feeder_stops + blocked_2t)))
            checks.append(
                ConstraintCheck(
                    code="truck_2t_access",
                    label="Đường vào xe 2T & tăng bo",
                    status="warning",
                    detail=(
                        f"Hẻm nhỏ/cần tăng bo tại {stop_list}; "
                        f"phí tăng bo cộng thêm: {feeder_fee:,} đ.".replace(",", ".")
                    ),
                )
            )
        elif unverified_2t:
            checks.append(
                ConstraintCheck(
                    code="truck_2t_access",
                    label="Đường vào xe 2T & tăng bo",
                    status="warning",
                    detail=(f"Chưa khảo sát đường xe 2T tại: {', '.join(unverified_2t)}."),
                )
            )
        else:
            checks.append(
                ConstraintCheck(
                    code="truck_2t_access",
                    label="Đường vào xe 2T & tăng bo",
                    status="pass",
                    detail="Tất cả điểm đón đều phù hợp xe tiếp cận trực tiếp.",
                )
            )

        # 5. Peak-hour truck ban
        if peak_warning is not None:
            checks.append(
                ConstraintCheck(
                    code="peak_hour_truck_ban",
                    label="Giờ cấm tải cao điểm",
                    status="warning",
                    detail=peak_warning,
                )
            )
        else:
            checks.append(
                ConstraintCheck(
                    code="peak_hour_truck_ban",
                    label="Giờ cấm tải cao điểm",
                    status="pass",
                    detail="Không giao cắt khung giờ cấm tải đã cấu hình.",
                )
            )

        # Advisory check when degenerate consolidated cost exceeds sum of solo costs.
        if total_trip_cost > sum_solo_cost:
            checks.append(
                ConstraintCheck(
                    code="freight_vs_solo",
                    label="So sánh cước ghép vs đi riêng",
                    status="warning",
                    detail=(
                        f"Cước ghép ({total_trip_cost:,} đ) lớn hơn tổng đi riêng "
                        f"({sum_solo_cost:,} đ); cân nhắc chạy xe 1T riêng lẻ.".replace(",", ".")
                    ),
                )
            )

        return checks
