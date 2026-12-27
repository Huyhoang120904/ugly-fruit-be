"""VietMap PNG tile proxy, Route v4 client, OSRM/Haversine fallback, and DB snapshot cache."""

import hashlib
import json
import math
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings, get_settings
from src.core.database import utc_now
from src.core.exceptions import BadRequestError, NotFoundError, ServiceUnavailableError
from src.core.logging import get_logger
from src.models.vietmap import VietMapRouteSnapshot
from src.schemas.consolidation import RoutingProvider, TileStyle

logger = get_logger(__name__)

PNG_MAGIC_PREFIX = b"\x89PNG"
TILE_CACHE_MAX_ENTRIES = 256
SNAPSHOT_TTL_DAYS = 14
HAVERSINE_ROAD_FACTOR = Decimal("1.32")
FALLBACK_AVG_SPEED_KMH = Decimal("38")
OSRM_TRUCK_DURATION_FACTOR = 1.30

ALLOWED_TILE_STYLES: frozenset[str] = frozenset({"tm", "lm"})

VIETMAP_423_WARNING = (
    "VietMap Route v4 trả về HTTP 423 (khóa VIETMAP_KEY hiện chỉ bật Tilemap/bản đồ nền, "
    "chưa mở Services Routing & BOT). Hệ thống đã tự động chuyển sang OSRM để lấy tuyến "
    "đường bộ thực tế (chưa bao gồm phí BOT và cấm tải). Cấu hình VIETMAP_SERVICES_KEY "
    "trong .env backend để bật Route v4 + ước tính phí BOT."
)

VIETMAP_UNCONFIGURED_WARNING = (
    "Chưa cấu hình VIETMAP_KEY/VIETMAP_SERVICES_KEY cho Route v4. Hệ thống đang dùng OSRM "
    "để tính khoảng cách và hình học tuyến đường bộ (chưa bao gồm phí BOT và cấm tải)."
)

# Bounded in-memory LRU cache for PNG raster tiles (no API keys stored in keys or values).
_tile_lru_cache: OrderedDict[tuple[str, int, int, int], bytes] = OrderedDict()


def clear_tile_cache() -> None:
    """Clear the in-memory tile LRU cache (used in tests)."""
    _tile_lru_cache.clear()


def _ensure_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def validate_tile_coords(style: str, z: int, x: int, y: int) -> TileStyle:
    """Validate raster tile style and slippy-map z/x/y bounds."""
    if style not in ALLOWED_TILE_STYLES:
        raise BadRequestError(
            "Tile style must be 'tm' or 'lm'.",
            code="INVALID_TILE_STYLE",
        )
    if not (0 <= z <= 18):
        raise BadRequestError("Zoom level z must be between 0 and 18.", code="INVALID_TILE_ZOOM")
    max_coord = 1 << z
    if not (0 <= x < max_coord and 0 <= y < max_coord):
        raise BadRequestError(
            f"Tile coordinates x={x}, y={y} are out of range for z={z}.",
            code="INVALID_TILE_COORDS",
        )
    return "tm" if style == "tm" else "lm"


def decode_polyline(encoded: str, precision: int = 5) -> list[list[float]]:
    """Decode Google/VietMap encoded polyline into GeoJSON [[lng, lat], ...] coordinates."""
    if not encoded:
        return []
    coords: list[list[float]] = []
    index = 0
    length = len(encoded)
    lat = 0
    lng = 0
    factor = float(10**precision)

    while index < length:
        shift = 0
        result = 0
        while index < length:
            byte = ord(encoded[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        delta_lat = ~(result >> 1) if (result & 1) else (result >> 1)
        lat += delta_lat

        shift = 0
        result = 0
        while index < length:
            byte = ord(encoded[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        delta_lng = ~(result >> 1) if (result & 1) else (result >> 1)
        lng += delta_lng

        coords.append([round(lng / factor, 6), round(lat / factor, 6)])
    return coords


def build_google_maps_nav_url(waypoints: list[tuple[float, float]]) -> str:
    """Build a free Google Maps driving directions URL from (lat, lng) waypoints."""
    if not waypoints:
        return "https://www.google.com/maps"
    if len(waypoints) == 1:
        lat, lng = waypoints[0]
        return f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lng:.6f}"
    origin_lat, origin_lng = waypoints[0]
    dest_lat, dest_lng = waypoints[-1]
    base = (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={origin_lat:.6f},{origin_lng:.6f}"
        f"&destination={dest_lat:.6f},{dest_lng:.6f}"
        "&travelmode=driving"
    )
    middle = waypoints[1:-1]
    if middle:
        encoded_wp = quote(
            "|".join(f"{lat:.6f},{lng:.6f}" for lat, lng in middle),
            safe=",",
        )
        base += f"&waypoints={encoded_wp}"
    return base


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in km between two WGS84 points."""
    r = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def compute_route_cache_key(
    *,
    waypoints: list[tuple[float, float]],
    vehicle_profile: str,
    gross_vehicle_weight_kg: Decimal,
    request_type: str,
) -> str:
    """Build deterministic SHA-256 cache key (never contains API credentials)."""
    canonical = {
        "waypoints": [[round(lat, 5), round(lng, 5)] for lat, lng in waypoints],
        "vehicle_profile": vehicle_profile,
        "gvw_kg": int(gross_vehicle_weight_kg),
        "request_type": request_type,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class RouteResult:
    """Normalized route snapshot result returned to the consolidation planner."""

    provider: RoutingProvider
    road_distance_km: Decimal
    estimated_duration_min: int
    estimated_toll_vnd: Decimal | None
    toll_stations: list[dict[str, Any]]
    route_geometry: list[list[float]]
    google_maps_nav_url: str
    truck_restriction_status: str
    truck_restriction_notes: str | None
    from_cache: bool
    leg_metrics: list[tuple[Decimal, int]] | None = None


@dataclass
class RoutingBatchContext:
    """Per-plan mutable counters and circuit-breaker state for external routing APIs."""

    skip_vietmap: bool = False
    warning: str | None = None
    cache_hits: int = 0
    live_api_calls: int = 0
    providers_used: set[RoutingProvider] = field(default_factory=set)

    @property
    def primary_provider(self) -> RoutingProvider:
        if "vietmap_v4" in self.providers_used:
            return "vietmap_v4"
        if "osrm_fallback" in self.providers_used:
            return "osrm_fallback"
        return "haversine_fallback"


def _extract_vietmap_v4_toll(
    path: dict[str, Any],
) -> tuple[Decimal | None, list[dict[str, Any]]]:
    """Extract total toll cost and station list from a VietMap Route v4 path object."""
    stations_raw = path.get("tolls")
    if not isinstance(stations_raw, list):
        stations_raw = path.get("toll_stations")
    stations: list[dict[str, Any]] = []
    station_sum = Decimal("0")
    has_station_cost = False
    if isinstance(stations_raw, list):
        for item in stations_raw:
            if not isinstance(item, dict):
                continue
            cost_val = item.get("price") or item.get("cost") or item.get("toll_cost")
            station_entry = dict(item)
            if cost_val is not None:
                try:
                    station_sum += Decimal(str(cost_val))
                    has_station_cost = True
                except Exception:
                    pass
            stations.append(station_entry)

    raw_total = path.get("toll_cost")
    if raw_total is None:
        raw_total = path.get("total_toll_cost")
    if raw_total is None:
        raw_total = path.get("toll")
    if raw_total is not None and not isinstance(raw_total, (dict, list)):
        try:
            return Decimal(str(raw_total)).quantize(Decimal("1")), stations
        except Exception:
            pass
    if has_station_cost:
        return station_sum.quantize(Decimal("1")), stations
    if isinstance(stations_raw, list) and len(stations_raw) == 0:
        return Decimal("0"), stations
    return None, stations


def _parse_vietmap_duration_min(raw_time: Any, distance_km: Decimal) -> int:
    """Parse VietMap Route v4 time defensively (handles both ms and s units)."""
    val = float(raw_time or 0)
    if val <= 0:
        return 1
    km = float(distance_km)
    implied_speed_if_seconds = km / (val / 3600.0)
    if (km > 0 and implied_speed_if_seconds < 1.0) or (km < 500.0 and val > 86_400.0):
        seconds = val / 1000.0
    else:
        seconds = val
    return max(1, round(seconds / 60.0))


def _parse_vietmap_leg_metrics(
    path: dict[str, Any],
    total_distance_km: Decimal,
    total_time_raw: Any,
) -> list[tuple[Decimal, int]] | None:
    """Extract per-leg (distance_km, duration_min) from Route v4 instructions.

    VietMap marks intermediate pickup stops with sign == 5 and final arrival with sign == 4.
    """
    instructions = path.get("instructions")
    if not isinstance(instructions, list) or not instructions:
        return None

    # Determine whether instruction time matches milliseconds or seconds using path totals.
    val_total = float(total_time_raw or 0)
    km_total = float(total_distance_km)
    is_ms = False
    if val_total > 0:
        implied_speed_if_sec = km_total / (val_total / 3600.0)
        is_ms = (km_total > 0 and implied_speed_if_sec < 1.0) or (
            km_total < 500.0 and val_total > 86_400.0
        )

    legs: list[tuple[Decimal, int]] = []
    acc_dist_m = Decimal("0")
    acc_time_raw = 0.0
    for step in instructions:
        if not isinstance(step, dict):
            continue
        acc_dist_m += Decimal(str(step.get("distance", 0) or 0))
        acc_time_raw += float(step.get("time", 0) or 0)
        sign = step.get("sign")
        if sign in (4, 5):
            leg_km = (acc_dist_m / Decimal("1000")).quantize(Decimal("0.01"))
            leg_sec = acc_time_raw / 1000.0 if is_ms else acc_time_raw
            leg_min = max(1, round(leg_sec / 60.0)) if leg_sec > 0 else 1
            legs.append((leg_km, leg_min))
            acc_dist_m = Decimal("0")
            acc_time_raw = 0.0
            if sign == 4:
                break

    return legs if legs else None


def _load_leg_metrics_from_meta(meta: dict[str, Any] | None) -> list[tuple[Decimal, int]] | None:
    if not isinstance(meta, dict):
        return None
    raw_legs = meta.get("legs")
    if not isinstance(raw_legs, list) or not raw_legs:
        return None
    parsed: list[tuple[Decimal, int]] = []
    for item in raw_legs:
        if not isinstance(item, dict) or "distance_km" not in item or "duration_min" not in item:
            return None
        parsed.append((Decimal(str(item["distance_km"])), int(item["duration_min"])))
    return parsed


def _parse_vietmap_geometry(path: dict[str, Any]) -> list[list[float]]:
    points = path.get("points")
    points_encoded = path.get("points_encoded", True)
    if isinstance(points, str) and points_encoded:
        return decode_polyline(points, precision=5)
    if isinstance(points, dict):
        coords = points.get("coordinates")
        if isinstance(coords, list):
            return [
                [float(pt[0]), float(pt[1])]
                for pt in coords
                if isinstance(pt, list) and len(pt) >= 2
            ]
    if isinstance(points, list):
        return [
            [float(pt[0]), float(pt[1])] for pt in points if isinstance(pt, list) and len(pt) >= 2
        ]
    return []


class VietMapService:
    """Async client for VietMap PNG tiles and cached Route v4 / OSRM / Haversine routing."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def tilemap_configured(self) -> bool:
        return bool((self.settings.VIETMAP_KEY or "").strip())

    @property
    def services_key_configured(self) -> bool:
        return bool((self.settings.VIETMAP_SERVICES_KEY or "").strip())

    async def count_cached_snapshots(self, db: AsyncSession) -> int:
        stmt = select(func.count(VietMapRouteSnapshot.id))
        return int((await db.execute(stmt)).scalar_one())

    async def fetch_tile_png(
        self,
        style: str,
        z: int,
        x: int,
        y: int,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> bytes:
        """Fetch a VietMap PNG raster tile through BE proxy with bounded LRU cache."""
        validated_style = validate_tile_coords(style, z, x, y)
        cache_key = (validated_style, z, x, y)
        cached = _tile_lru_cache.get(cache_key)
        if cached is not None:
            _tile_lru_cache.move_to_end(cache_key)
            return cached

        api_key = (self.settings.VIETMAP_KEY or "").strip()
        if not api_key:
            raise ServiceUnavailableError(
                "VietMap Tilemap key chưa được cấu hình trên backend.",
                code="VIETMAP_TILEMAP_UNCONFIGURED",
            )

        base = self.settings.VIETMAP_BASE_URL.rstrip("/")
        candidates = (
            ("retina_tile", f"{base}/{validated_style}/{z}/{x}/{y}@2x.png"),
            ("standard_tile", f"{base}/maps/tiles/{validated_style}/{z}/{x}/{y}.png"),
        )

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        saw_non_404_failure = False
        try:
            for endpoint_label, url in candidates:
                try:
                    response = await client.get(url, params={"apikey": api_key})
                except httpx.HTTPError as exc:
                    saw_non_404_failure = True
                    logger.warning(
                        "vietmap_tile_request_error",
                        endpoint=endpoint_label,
                        style=validated_style,
                        z=z,
                        x=x,
                        y=y,
                        error_type=type(exc).__name__,
                    )
                    continue

                if response.status_code == 200 and response.content.startswith(PNG_MAGIC_PREFIX):
                    tile_bytes = response.content
                    _tile_lru_cache[cache_key] = tile_bytes
                    _tile_lru_cache.move_to_end(cache_key)
                    while len(_tile_lru_cache) > TILE_CACHE_MAX_ENTRIES:
                        _tile_lru_cache.popitem(last=False)
                    return tile_bytes

                if response.status_code != 404:
                    saw_non_404_failure = True
                logger.warning(
                    "vietmap_tile_bad_response",
                    endpoint=endpoint_label,
                    style=validated_style,
                    z=z,
                    x=x,
                    y=y,
                    status_code=response.status_code,
                )
        finally:
            if owns_client:
                await client.aclose()

        if not saw_non_404_failure:
            raise NotFoundError(
                "Tile không nằm trong vùng phủ sóng của VietMap.",
                code="VIETMAP_TILE_NOT_FOUND",
            )
        raise ServiceUnavailableError(
            "Không thể tải tile PNG từ VietMap.",
            code="VIETMAP_TILE_UNAVAILABLE",
        )

    async def compute_route(
        self,
        db: AsyncSession,
        *,
        waypoints: list[tuple[float, float]],
        gross_vehicle_weight_kg: Decimal,
        request_type: Literal["solo_baseline", "consolidated_trip", "pairwise_matrix"],
        batch: RoutingBatchContext,
        vehicle_profile: str = "truck",
        origin_point_id: uuid.UUID | None = None,
        destination_factory_id: uuid.UUID | None = None,
        is_simulated_data: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> RouteResult:
        """Resolve route via DB cache -> VietMap Route v4 -> OSRM -> Haversine x 1.32."""
        nav_url = build_google_maps_nav_url(waypoints)
        cache_key = compute_route_cache_key(
            waypoints=waypoints,
            vehicle_profile=vehicle_profile,
            gross_vehicle_weight_kg=gross_vehicle_weight_kg,
            request_type=request_type,
        )

        # 1. Check 14-day DB snapshot cache.
        existing = await self._get_fresh_snapshot(db, cache_key)
        stale_fallback = (
            existing is not None
            and existing.provider != "vietmap_v4"
            and self.services_key_configured
            and not batch.skip_vietmap
        )
        if existing is not None and not stale_fallback:
            provider: RoutingProvider = (
                "vietmap_v4"
                if existing.provider == "vietmap_v4"
                else "osrm_fallback"
                if existing.provider == "osrm_fallback"
                else "haversine_fallback"
            )
            batch.cache_hits += 1
            batch.providers_used.add(provider)
            if provider == "osrm_fallback" and batch.warning is None:
                batch.warning = (
                    VIETMAP_423_WARNING
                    if (self.tilemap_configured and not self.services_key_configured)
                    else existing.truck_restriction_notes or VIETMAP_UNCONFIGURED_WARNING
                )
            return RouteResult(
                provider=provider,
                road_distance_km=Decimal(str(existing.road_distance_km)),
                estimated_duration_min=int(existing.estimated_duration_min),
                estimated_toll_vnd=(
                    Decimal(str(existing.estimated_toll_vnd))
                    if existing.estimated_toll_vnd is not None
                    else None
                ),
                toll_stations=list(existing.toll_stations_json or []),
                route_geometry=list(existing.route_geometry_json or []),
                google_maps_nav_url=existing.google_maps_nav_url or nav_url,
                truck_restriction_status=existing.truck_restriction_status,
                truck_restriction_notes=existing.truck_restriction_notes,
                from_cache=True,
                leg_metrics=_load_leg_metrics_from_meta(existing.raw_response_meta),
            )

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        try:
            result_data: dict[str, Any] | None = None

            # 2. Try VietMap Route v4 unless skipped earlier in this batch.
            routing_key = self.settings.vietmap_routing_key
            if not batch.skip_vietmap:
                if not routing_key:
                    batch.skip_vietmap = True
                    if batch.warning is None:
                        batch.warning = VIETMAP_UNCONFIGURED_WARNING
                else:
                    result_data = await self._call_vietmap_route_v4(
                        client=client,
                        api_key=routing_key,
                        waypoints=waypoints,
                        gross_vehicle_weight_kg=gross_vehicle_weight_kg,
                        vehicle_profile=vehicle_profile,
                        batch=batch,
                    )

            # 3. Fallback to OSRM public road router.
            if result_data is None:
                result_data = await self._call_osrm(
                    client=client,
                    waypoints=waypoints,
                    batch=batch,
                )

            # 4. Last-resort Haversine x 1.32 fallback.
            if result_data is None:
                result_data = self._build_haversine_fallback(waypoints, batch)
        finally:
            if owns_client:
                await client.aclose()

        provider_out: RoutingProvider = result_data["provider"]
        batch.providers_used.add(provider_out)

        snapshot = await self._persist_snapshot(
            db=db,
            cache_key=cache_key,
            provider=provider_out,
            request_type=request_type,
            origin_point_id=origin_point_id,
            destination_factory_id=destination_factory_id,
            waypoints=waypoints,
            vehicle_profile=vehicle_profile,
            gross_vehicle_weight_kg=gross_vehicle_weight_kg,
            road_distance_km=result_data["road_distance_km"],
            estimated_duration_min=result_data["estimated_duration_min"],
            estimated_toll_vnd=result_data["estimated_toll_vnd"],
            toll_stations=result_data["toll_stations"],
            truck_restriction_status=result_data["truck_restriction_status"],
            truck_restriction_notes=result_data["truck_restriction_notes"],
            route_geometry=result_data["route_geometry"],
            google_maps_nav_url=nav_url,
            is_simulated_data=is_simulated_data,
            raw_response_meta=result_data["raw_meta"],
        )

        return RouteResult(
            provider=provider_out,
            road_distance_km=Decimal(str(snapshot.road_distance_km)),
            estimated_duration_min=int(snapshot.estimated_duration_min),
            estimated_toll_vnd=(
                Decimal(str(snapshot.estimated_toll_vnd))
                if snapshot.estimated_toll_vnd is not None
                else None
            ),
            toll_stations=list(snapshot.toll_stations_json or []),
            route_geometry=list(snapshot.route_geometry_json or []),
            google_maps_nav_url=snapshot.google_maps_nav_url or nav_url,
            truck_restriction_status=snapshot.truck_restriction_status,
            truck_restriction_notes=snapshot.truck_restriction_notes,
            from_cache=False,
            leg_metrics=_load_leg_metrics_from_meta(snapshot.raw_response_meta),
        )

    async def _get_fresh_snapshot(
        self, db: AsyncSession, cache_key: str
    ) -> VietMapRouteSnapshot | None:
        stmt = select(VietMapRouteSnapshot).where(VietMapRouteSnapshot.cache_key == cache_key)
        snapshot = (await db.execute(stmt)).scalar_one_or_none()
        if snapshot is None:
            return None
        expires_at = _ensure_aware_utc(snapshot.expires_at)
        if expires_at is not None and expires_at <= utc_now():
            return None
        return snapshot

    async def _call_vietmap_route_v4(
        self,
        *,
        client: httpx.AsyncClient,
        api_key: str,
        waypoints: list[tuple[float, float]],
        gross_vehicle_weight_kg: Decimal,
        vehicle_profile: str,
        batch: RoutingBatchContext,
    ) -> dict[str, Any] | None:
        base = self.settings.VIETMAP_BASE_URL.rstrip("/")
        url = f"{base}/api/route/v4"
        params: list[tuple[str, str | int | float | bool | None]] = [
            ("api-version", "4"),
            ("apikey", api_key),
            ("vehicle", vehicle_profile),
            ("capacity", str(int(gross_vehicle_weight_kg))),
            ("annotations", "toll"),
            ("points_encoded", "true"),
        ]
        for lat, lng in waypoints:
            params.append(("point", f"{lat:.6f},{lng:.6f}"))

        batch.live_api_calls += 1
        try:
            response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            batch.skip_vietmap = True
            batch.warning = (
                "Không kết nối được VietMap Route v4; đã chuyển sang OSRM fallback "
                "(chưa bao gồm phí BOT và cấm tải)."
            )
            logger.warning("vietmap_route_v4_error", error_type=type(exc).__name__)
            return None

        if response.status_code == 423:
            batch.skip_vietmap = True
            batch.warning = VIETMAP_423_WARNING
            logger.warning("vietmap_route_v4_limited", status_code=423)
            return None

        if response.status_code != 200:
            batch.skip_vietmap = True
            batch.warning = (
                f"VietMap Route v4 trả về HTTP {response.status_code}; "
                "đã chuyển sang OSRM fallback (chưa bao gồm phí BOT và cấm tải)."
            )
            logger.warning("vietmap_route_v4_http_error", status_code=response.status_code)
            return None

        try:
            payload = response.json()
        except ValueError:
            batch.skip_vietmap = True
            batch.warning = (
                "VietMap Route v4 trả về dữ liệu không hợp lệ; đã chuyển sang OSRM fallback."
            )
            return None

        paths = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(paths, list) or not paths or not isinstance(paths[0], dict):
            batch.skip_vietmap = True
            batch.warning = (
                "VietMap Route v4 không trả về tuyến đường hợp lệ; đã chuyển sang OSRM fallback."
            )
            return None

        path = paths[0]
        raw_distance_m = path.get("distance", 0)
        raw_time = path.get("time", 0)
        distance_km = (Decimal(str(raw_distance_m)) / Decimal("1000")).quantize(Decimal("0.01"))
        duration_min = _parse_vietmap_duration_min(raw_time, distance_km)
        toll_vnd, toll_stations = _extract_vietmap_v4_toll(path)
        geometry = _parse_vietmap_geometry(path)
        if not geometry:
            geometry = [[round(lng, 6), round(lat, 6)] for lat, lng in waypoints]
        leg_metrics = _parse_vietmap_leg_metrics(path, distance_km, raw_time)
        meta_legs = (
            [
                {"distance_km": float(leg_km), "duration_min": leg_min}
                for leg_km, leg_min in leg_metrics
            ]
            if leg_metrics is not None
            else None
        )

        return {
            "provider": "vietmap_v4",
            "road_distance_km": distance_km,
            "estimated_duration_min": duration_min,
            "estimated_toll_vnd": toll_vnd,
            "toll_stations": toll_stations,
            "truck_restriction_status": "verified_v4",
            "truck_restriction_notes": "Đã gọi VietMap Route v4 theo tải trọng toàn bộ xe (GVW).",
            "route_geometry": geometry,
            "raw_meta": {
                "code": payload.get("code"),
                "points_encoded": path.get("points_encoded", True),
                "has_toll": toll_vnd is not None,
                "legs": meta_legs,
            },
        }

    async def _call_osrm(
        self,
        *,
        client: httpx.AsyncClient,
        waypoints: list[tuple[float, float]],
        batch: RoutingBatchContext,
    ) -> dict[str, Any] | None:
        base = self.settings.OSRM_FALLBACK_URL.rstrip("/")
        coord_str = ";".join(f"{lng:.6f},{lat:.6f}" for lat, lng in waypoints)
        url = f"{base}/route/v1/driving/{coord_str}"
        batch.live_api_calls += 1
        try:
            response = await client.get(
                url,
                params={"overview": "full", "geometries": "geojson"},
            )
        except httpx.HTTPError as exc:
            logger.warning("osrm_route_error", error_type=type(exc).__name__)
            return None

        if response.status_code != 200:
            logger.warning("osrm_route_http_error", status_code=response.status_code)
            return None

        try:
            payload = response.json()
        except ValueError:
            return None

        routes = payload.get("routes") if isinstance(payload, dict) else None
        if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
            return None

        route = routes[0]
        raw_distance_m = route.get("distance", 0)
        raw_duration_s = route.get("duration", 0)
        distance_km = (Decimal(str(raw_distance_m)) / Decimal("1000")).quantize(Decimal("0.01"))
        duration_min = max(1, round((float(raw_duration_s) * OSRM_TRUCK_DURATION_FACTOR) / 60.0))
        geometry_obj = route.get("geometry")
        geometry: list[list[float]] = []
        if isinstance(geometry_obj, dict) and isinstance(geometry_obj.get("coordinates"), list):
            geometry = [
                [round(float(pt[0]), 6), round(float(pt[1]), 6)]
                for pt in geometry_obj["coordinates"]
                if isinstance(pt, list) and len(pt) >= 2
            ]
        if not geometry:
            geometry = [[round(lng, 6), round(lat, 6)] for lat, lng in waypoints]

        return {
            "provider": "osrm_fallback",
            "road_distance_km": distance_km,
            "estimated_duration_min": duration_min,
            "estimated_toll_vnd": None,
            "toll_stations": [],
            "truck_restriction_status": "unverified",
            "truck_restriction_notes": (
                "OSRM fallback: chưa bao gồm phí BOT và hạn chế tải trọng/cấm tải VietMap."
            ),
            "route_geometry": geometry,
            "raw_meta": {"code": payload.get("code")},
        }

    def _build_haversine_fallback(
        self,
        waypoints: list[tuple[float, float]],
        batch: RoutingBatchContext,
    ) -> dict[str, Any]:
        total_straight_km = 0.0
        for idx in range(len(waypoints) - 1):
            total_straight_km += haversine_km(
                waypoints[idx][0],
                waypoints[idx][1],
                waypoints[idx + 1][0],
                waypoints[idx + 1][1],
            )
        distance_km = (Decimal(str(total_straight_km)) * HAVERSINE_ROAD_FACTOR).quantize(
            Decimal("0.01")
        )
        duration_min = max(
            1,
            round(float(distance_km / FALLBACK_AVG_SPEED_KMH) * 60.0),
        )
        if batch.warning is None:
            batch.warning = (
                "VietMap Route v4 và OSRM không khả dụng; đang dùng ước tính Haversine x 1.32 "
                "(chưa bao gồm hình học đường bộ, phí BOT và cấm tải)."
            )
        return {
            "provider": "haversine_fallback",
            "road_distance_km": distance_km,
            "estimated_duration_min": duration_min,
            "estimated_toll_vnd": None,
            "toll_stations": [],
            "truck_restriction_status": "unverified",
            "truck_restriction_notes": (
                "Haversine x 1.32 fallback: chỉ dùng tham khảo khi mất kết nối API bản đồ."
            ),
            "route_geometry": [[round(lng, 6), round(lat, 6)] for lat, lng in waypoints],
            "raw_meta": {"method": "haversine_x_1.32"},
        }

    async def _persist_snapshot(
        self,
        *,
        db: AsyncSession,
        cache_key: str,
        provider: RoutingProvider,
        request_type: str,
        origin_point_id: uuid.UUID | None,
        destination_factory_id: uuid.UUID | None,
        waypoints: list[tuple[float, float]],
        vehicle_profile: str,
        gross_vehicle_weight_kg: Decimal,
        road_distance_km: Decimal,
        estimated_duration_min: int,
        estimated_toll_vnd: Decimal | None,
        toll_stations: list[dict[str, Any]],
        truck_restriction_status: str,
        truck_restriction_notes: str | None,
        route_geometry: list[list[float]],
        google_maps_nav_url: str,
        is_simulated_data: bool,
        raw_response_meta: dict[str, Any],
    ) -> VietMapRouteSnapshot:
        now = utc_now()
        existing_stmt = select(VietMapRouteSnapshot).where(
            VietMapRouteSnapshot.cache_key == cache_key
        )
        existing = (await db.execute(existing_stmt)).scalar_one_or_none()
        if existing is not None:
            existing.provider = provider
            existing.request_type = request_type
            existing.origin_point_id = origin_point_id
            existing.destination_factory_id = destination_factory_id
            existing.waypoints_json = [
                {"lat": round(lat, 6), "lng": round(lng, 6)} for lat, lng in waypoints
            ]
            existing.vehicle_profile = vehicle_profile
            existing.gross_vehicle_weight_kg = gross_vehicle_weight_kg.quantize(Decimal("0.01"))
            existing.road_distance_km = road_distance_km.quantize(Decimal("0.01"))
            existing.estimated_duration_min = estimated_duration_min
            existing.estimated_toll_vnd = (
                estimated_toll_vnd.quantize(Decimal("1"))
                if estimated_toll_vnd is not None
                else None
            )
            existing.toll_stations_json = toll_stations
            existing.truck_restriction_status = truck_restriction_status
            existing.truck_restriction_notes = truck_restriction_notes
            existing.route_geometry_json = route_geometry
            existing.google_maps_nav_url = google_maps_nav_url
            existing.is_simulated_data = is_simulated_data
            existing.raw_response_meta = raw_response_meta
            existing.fetched_at = now
            existing.expires_at = now + timedelta(days=SNAPSHOT_TTL_DAYS)
            await db.commit()
            await db.refresh(existing)
            return existing

        snapshot = VietMapRouteSnapshot(
            cache_key=cache_key,
            provider=provider,
            request_type=request_type,
            origin_point_id=origin_point_id,
            destination_factory_id=destination_factory_id,
            waypoints_json=[{"lat": round(lat, 6), "lng": round(lng, 6)} for lat, lng in waypoints],
            vehicle_profile=vehicle_profile,
            gross_vehicle_weight_kg=gross_vehicle_weight_kg.quantize(Decimal("0.01")),
            road_distance_km=road_distance_km.quantize(Decimal("0.01")),
            estimated_duration_min=estimated_duration_min,
            estimated_toll_vnd=(
                estimated_toll_vnd.quantize(Decimal("1"))
                if estimated_toll_vnd is not None
                else None
            ),
            toll_stations_json=toll_stations,
            truck_restriction_status=truck_restriction_status,
            truck_restriction_notes=truck_restriction_notes,
            route_geometry_json=route_geometry,
            google_maps_nav_url=google_maps_nav_url,
            is_simulated_data=is_simulated_data,
            raw_response_meta=raw_response_meta,
            fetched_at=now,
            expires_at=now + timedelta(days=SNAPSHOT_TTL_DAYS),
        )
        db.add(snapshot)
        try:
            await db.commit()
            await db.refresh(snapshot)
            return snapshot
        except IntegrityError:
            await db.rollback()
            stmt = select(VietMapRouteSnapshot).where(VietMapRouteSnapshot.cache_key == cache_key)
            existing = (await db.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                return existing
            raise
