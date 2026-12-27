"""Offline mocked tests for VietMap proxy, route caching, and auto-consolidation."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.enums import (
    CollectionPointType,
    Cultivar,
    MemberRole,
    OrgStatus,
    OrgType,
    UserRole,
)
from src.core.exceptions import NotFoundError, ServiceUnavailableError
from src.models.identity import CollectionPoint, Factory, Organization, OrganizationMember
from src.models.lot import Lot
from src.models.vietmap import VietMapRouteSnapshot
from src.services.auth_service import AuthService
from src.services.consolidation_service import (
    AllocationInput,
    ConsolidationService,
    allocate_largest_remainder,
    calc_co2_kg,
    calc_ghn_base_cost_vnd,
    detect_peak_hour_ban_warning,
)
from src.services.vietmap_service import (
    RoutingBatchContext,
    VietMapService,
    clear_tile_cache,
    decode_polyline,
    haversine_km,
)

# Minimal valid PNG header + bytes for mocked tile responses.
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDRfake-tile-bytes"

# Valid encoded polyline5 for 2 points near Dong Nai:
# [(10.8510, 107.4948), (10.9447, 106.8243)]
SAMPLE_POLYLINE5 = r"gg_aAc{koS}yQn_eC"

BIEN_HOA_DEST: dict[str, Any] = {
    "name": "Xưởng chế biến Biên Hòa (Giả định)",
    "province": "Đồng Nai",
    "geo_lat": 10.9447,
    "geo_lng": 106.8243,
}

DONG_NAI_6_LOTS: list[dict[str, Any]] = [
    {
        "lot_code": "LOT-DN-01",
        "farm_name": "Vựa Xuân Hưng",
        "province": "Đồng Nai",
        "geo_lat": 10.8510,
        "geo_lng": 107.4948,
        "declared_weight_kg": 500,
        "crates_total": 25,
        "truck_2t_accessible": True,
        "feeder_transfer_required": False,
        "estimated_feeder_cost_vnd": 0,
    },
    {
        "lot_code": "LOT-DN-02",
        "farm_name": "Vựa Xuân Hiệp",
        "province": "Đồng Nai",
        "geo_lat": 10.8980,
        "geo_lng": 107.4200,
        "declared_weight_kg": 400,
        "crates_total": 20,
        "truck_2t_accessible": False,
        "feeder_transfer_required": True,
        "estimated_feeder_cost_vnd": 150000,
    },
    {
        "lot_code": "LOT-DN-03",
        "farm_name": "Vựa Gia Ray",
        "province": "Đồng Nai",
        "geo_lat": 10.9294,
        "geo_lng": 107.3952,
        "declared_weight_kg": 620,
        "crates_total": 31,
        "truck_2t_accessible": True,
        "feeder_transfer_required": False,
        "estimated_feeder_cost_vnd": 0,
    },
    {
        "lot_code": "LOT-DN-04",
        "farm_name": "Vựa Định Quán",
        "province": "Đồng Nai",
        "geo_lat": 11.1971,
        "geo_lng": 107.3520,
        "declared_weight_kg": 540,
        "crates_total": 27,
        "truck_2t_accessible": True,
        "feeder_transfer_required": False,
        "estimated_feeder_cost_vnd": 0,
    },
    {
        "lot_code": "LOT-DN-05",
        "farm_name": "Vựa La Ngà",
        "province": "Đồng Nai",
        "geo_lat": 11.1585,
        "geo_lng": 107.2693,
        "declared_weight_kg": 460,
        "crates_total": 23,
        "truck_2t_accessible": False,
        "feeder_transfer_required": True,
        "estimated_feeder_cost_vnd": 150000,
    },
    {
        "lot_code": "LOT-DN-06",
        "farm_name": "Vựa Long Khánh",
        "province": "Đồng Nai",
        "geo_lat": 10.9377,
        "geo_lng": 107.2412,
        "declared_weight_kg": 700,
        "crates_total": 35,
        "truck_2t_accessible": True,
        "feeder_transfer_required": False,
        "estimated_feeder_cost_vnd": 0,
    },
]


def _encode_polyline5(points_lat_lng: list[tuple[float, float]]) -> str:
    def _enc(value: int) -> str:
        v = ~(value << 1) if value < 0 else (value << 1)
        out = ""
        while v >= 0x20:
            out += chr((0x20 | (v & 0x1F)) + 63)
            v >>= 5
        out += chr(v + 63)
        return out

    prev_lat = 0
    prev_lng = 0
    chunks: list[str] = []
    for lat, lng in points_lat_lng:
        ilat = round(lat * 1e5)
        ilng = round(lng * 1e5)
        chunks.append(_enc(ilat - prev_lat))
        chunks.append(_enc(ilng - prev_lng))
        prev_lat, prev_lng = ilat, ilng
    return "".join(chunks)


def _mock_osrm_response(coords_lng_lat: list[list[float]]) -> httpx.Response:
    dist_km = 0.0
    for i in range(len(coords_lng_lat) - 1):
        dist_km += (
            haversine_km(
                coords_lng_lat[i][1],
                coords_lng_lat[i][0],
                coords_lng_lat[i + 1][1],
                coords_lng_lat[i + 1][0],
            )
            * 1.25
        )
    # Generate >20 interpolated points for route geometry assertions.
    line: list[list[float]] = []
    for i in range(len(coords_lng_lat) - 1):
        x0, y0 = coords_lng_lat[i]
        x1, y1 = coords_lng_lat[i + 1]
        for step in range(12):
            t = step / 12.0
            line.append([round(x0 + (x1 - x0) * t, 6), round(y0 + (y1 - y0) * t, 6)])
    line.append(coords_lng_lat[-1])
    return httpx.Response(
        200,
        json={
            "code": "Ok",
            "routes": [
                {
                    "distance": round(dist_km * 1000),
                    "duration": round((dist_km / 48.0) * 3600),
                    "geometry": {"type": "LineString", "coordinates": line},
                }
            ],
        },
    )


async def _create_and_login(
    client: AsyncClient, db_session: AsyncSession, role: UserRole
) -> tuple[Any, dict[str, str]]:
    email = f"{role.value}-{uuid.uuid4().hex[:8]}@uglyfruit.vn"
    password = "StrongPassword123!"
    user = await AuthService(db_session).create_user(
        email=email,
        password=password,
        full_name=f"User {role.value}",
        role=role,
        mark_onboarded=True,
    )
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    token = str(login.json()["access_token"])
    return user, {"Authorization": f"Bearer {token}"}


def test_largest_remainder_exact_sum_and_tie_break() -> None:
    # Exact Trip 2 case from ban fix section 3: 3,009,000 split across 1511k / 1337k / 1182k.
    trip2_alloc = allocate_largest_remainder(
        3_009_000,
        [
            AllocationInput(lot_code="LOT-DN-04", solo_cost_vnd=1_511_000),
            AllocationInput(lot_code="LOT-DN-05", solo_cost_vnd=1_337_000),
            AllocationInput(lot_code="LOT-DN-06", solo_cost_vnd=1_182_000),
        ],
    )
    by_code = {a.lot_code: a for a in trip2_alloc}
    assert sum(a.allocated_freight_vnd for a in trip2_alloc) == 3_009_000
    assert by_code["LOT-DN-04"].allocated_freight_vnd == 1_128_000
    assert by_code["LOT-DN-05"].allocated_freight_vnd == 998_000
    assert by_code["LOT-DN-06"].allocated_freight_vnd == 883_000

    # Equal remainders: tie-break by solo_cost DESC, then lot_code ASC.
    tied_solo = allocate_largest_remainder(
        10_000,
        [
            AllocationInput(lot_code="LOT-B", solo_cost_vnd=100_000),
            AllocationInput(lot_code="LOT-A", solo_cost_vnd=100_000),
            AllocationInput(lot_code="LOT-C", solo_cost_vnd=100_000),
        ],
    )
    assert sum(a.allocated_freight_vnd for a in tied_solo) == 10_000
    tied_map = {a.lot_code: a.allocated_freight_vnd for a in tied_solo}
    assert tied_map == {"LOT-A": 4_000, "LOT-B": 3_000, "LOT-C": 3_000}

    # Non-multiple of 1,000 VND falls back to 1 VND step to preserve exact 0 drift.
    odd_total = allocate_largest_remainder(
        1_000_500,
        [
            AllocationInput(lot_code="LOT-1", solo_cost_vnd=600_000),
            AllocationInput(lot_code="LOT-2", solo_cost_vnd=400_000),
        ],
    )
    assert sum(a.allocated_freight_vnd for a in odd_total) == 1_000_500


def test_ghn_tariff_and_peak_hour_bans() -> None:
    assert calc_ghn_base_cost_vnd(Decimal("3"), "truck_1t") == 250_000
    assert calc_ghn_base_cost_vnd(Decimal("10"), "truck_1t") == 328_000
    assert calc_ghn_base_cost_vnd(Decimal("50"), "truck_1t") == 788_000
    assert calc_ghn_base_cost_vnd(Decimal("4"), "truck_2t") == 350_000
    assert calc_ghn_base_cost_vnd(Decimal("20"), "truck_2t") == 590_000
    assert calc_ghn_base_cost_vnd(Decimal("100"), "truck_2t") == 1_630_000
    assert calc_co2_kg(Decimal("429"), "truck_1t") == Decimal("92.32")
    assert calc_co2_kg(Decimal("197"), "truck_2t") == Decimal("58.29")

    dn_warn = detect_peak_hour_ban_warning(
        trip_start_min=4 * 60 + 30,
        trip_end_min=8 * 60,
        provinces={"Đồng Nai"},
        vehicle_class="truck_2t",
    )
    assert dn_warn is not None
    assert "05:00-08:00" in dn_warn

    hcm_warn = detect_peak_hour_ban_warning(
        trip_start_min=15 * 60 + 30,
        trip_end_min=17 * 60,
        provinces={"TP.HCM"},
        vehicle_class="truck_2t",
    )
    assert hcm_warn is not None
    assert "16:00-20:00" in hcm_warn


def test_decode_polyline5() -> None:
    pts = [(10.8510, 107.4948), (10.9294, 107.3952), (10.9447, 106.8243)]
    encoded = _encode_polyline5(pts)
    decoded = decode_polyline(encoded)
    assert len(decoded) == 3
    assert abs(decoded[0][0] - 107.4948) < 1e-4
    assert abs(decoded[0][1] - 10.8510) < 1e-4
    assert abs(decoded[-1][0] - 106.8243) < 1e-4


async def test_vietmap_v4_200_with_bot_toll(db_session: AsyncSession) -> None:
    seen_params: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/route/v4"
        seen_params.extend(request.url.params.multi_items())
        encoded = _encode_polyline5([(10.8510, 107.4948), (10.9294, 107.3952), (10.9447, 106.8243)])
        return httpx.Response(
            200,
            json={
                "code": "OK",
                "paths": [
                    {
                        "distance": 89790,
                        "time": 5_400_000,  # ms format
                        "points_encoded": True,
                        "points": encoded,
                        "toll_cost": 45000,
                        "tolls": [{"name": "BOT Trảng Bom", "price": 45000, "type": "entry"}],
                        "instructions": [
                            {"distance": 12000, "time": 900_000, "sign": 0},
                            {"distance": 5500, "time": 600_000, "sign": 5},
                            {"distance": 42000, "time": 2_400_000, "sign": 0},
                            {"distance": 30290, "time": 1_500_000, "sign": 4},
                        ],
                    }
                ],
            },
        )

    settings = Settings(
        VIETMAP_KEY="tile-placeholder",
        VIETMAP_SERVICES_KEY="svc-placeholder",
        VIETMAP_BASE_URL="https://maps.vietmap.vn",
    )
    service = VietMapService(settings=settings)
    batch = RoutingBatchContext()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        res = await service.compute_route(
            db_session,
            waypoints=[(10.8510, 107.4948), (10.9294, 107.3952), (10.9447, 106.8243)],
            gross_vehicle_weight_kg=Decimal("4456.80"),
            request_type="consolidated_trip",
            batch=batch,
            http_client=mock_client,
        )

    assert res.provider == "vietmap_v4"
    assert res.road_distance_km == Decimal("89.79")
    assert res.estimated_duration_min == 90
    assert res.estimated_toll_vnd == Decimal("45000")
    assert len(res.toll_stations) == 1
    assert len(res.route_geometry) == 3
    assert res.leg_metrics == [(Decimal("17.50"), 25), (Decimal("72.29"), 65)]
    assert ("vehicle", "truck") in seen_params
    assert ("capacity", "4456") in seen_params
    assert ("annotations", "toll") in seen_params


async def test_stale_osrm_cache_upgrades_when_services_key_enabled(
    db_session: AsyncSession,
) -> None:
    def osrm_handler(_request: httpx.Request) -> httpx.Response:
        return _mock_osrm_response([[107.4948, 10.8510], [106.8243, 10.9447]])

    def v4_handler(_request: httpx.Request) -> httpx.Response:
        encoded = _encode_polyline5([(10.8510, 107.4948), (10.9447, 106.8243)])
        return httpx.Response(
            200,
            json={
                "code": "OK",
                "paths": [
                    {
                        "distance": 88000,
                        "time": 5_000_000,
                        "points_encoded": True,
                        "points": encoded,
                        "toll_cost": 35000,
                        "tolls": [{"name": "BOT Test", "price": 35000}],
                    }
                ],
            },
        )

    pts = [(10.8510, 107.4948), (10.9447, 106.8243)]
    gvw = Decimal("4456.80")

    # Seed stale osrm_fallback snapshot with no services key.
    old_svc = VietMapService(settings=Settings(VIETMAP_KEY=None, VIETMAP_SERVICES_KEY=None))
    async with httpx.AsyncClient(transport=httpx.MockTransport(osrm_handler)) as mock_osrm:
        r1 = await old_svc.compute_route(
            db_session,
            waypoints=pts,
            gross_vehicle_weight_kg=gvw,
            request_type="consolidated_trip",
            batch=RoutingBatchContext(),
            http_client=mock_osrm,
        )
    assert r1.provider == "osrm_fallback"

    # Once VIETMAP_SERVICES_KEY is configured, stale fallback is upgraded in place.
    new_svc = VietMapService(
        settings=Settings(VIETMAP_KEY="tile", VIETMAP_SERVICES_KEY="svc-enabled")
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(v4_handler)) as mock_v4:
        r2 = await new_svc.compute_route(
            db_session,
            waypoints=pts,
            gross_vehicle_weight_kg=gvw,
            request_type="consolidated_trip",
            batch=RoutingBatchContext(),
            http_client=mock_v4,
        )
    assert r2.provider == "vietmap_v4"
    assert r2.estimated_toll_vnd == Decimal("35000")
    assert r2.from_cache is False

    count = int(
        (await db_session.execute(select(func.count(VietMapRouteSnapshot.id)))).scalar_one()
    )
    assert count == 1


async def test_dong_nai_6_lot_clustering_423_fallback_and_cache_hit(
    db_session: AsyncSession,
) -> None:
    calls = {"vietmap": 0, "osrm": 0}
    recorded_vietmap_capacities: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "maps.vietmap.vn" in str(request.url):
            calls["vietmap"] += 1
            recorded_vietmap_capacities.append(request.url.params.get("capacity"))
            return httpx.Response(423, json={"message": "Your request is limited"})
        if "router.project-osrm.org" in str(request.url):
            calls["osrm"] += 1
            coord_part = request.url.path.split("/driving/")[1]
            pairs = [[float(x) for x in seg.split(",")] for seg in coord_part.split(";")]
            return _mock_osrm_response(pairs)
        raise AssertionError(f"Unexpected request URL: {request.url}")

    user = await AuthService(db_session).create_user(
        email="planner-test@uglyfruit.vn",
        password="StrongPassword123!",
        full_name="Planner Test",
        role=UserRole.ADMIN,
        mark_onboarded=True,
    )
    settings = Settings(
        VIETMAP_KEY="dummy-tile-only",
        VIETMAP_SERVICES_KEY=None,
        VIETMAP_BASE_URL="https://maps.vietmap.vn",
        OSRM_FALLBACK_URL="https://router.project-osrm.org",
    )
    service = ConsolidationService(db_session, vietmap=VietMapService(settings=settings))

    from src.schemas.consolidation import ConsolidationPlanRequest

    req = ConsolidationPlanRequest.model_validate(
        {
            "source_mode": "sandbox",
            "destination": BIEN_HOA_DEST,
            "sandbox_lots": DONG_NAI_6_LOTS,
            "ripeness_profile": "soft_ripe",
            "target_arrival_time": "08:00",
            "vehicle_payload_kg": 2000,
            "max_stops_per_trip": 3,
            "include_empty_crate_return_fee": True,
        }
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        plan1 = await service.plan(user, req, http_client=mock_client)
        plan2 = await service.plan(user, req, http_client=mock_client)

    # Circuit breaker: VietMap hit only ONCE despite 8 route lookups (6 solo + 2 trips).
    assert calls["vietmap"] == 1
    assert calls["osrm"] == 8
    assert plan1.routing_provider == "osrm_fallback"
    assert plan1.vietmap_routing_warning is not None
    assert "423" in plan1.vietmap_routing_warning
    assert plan1.summary.includes_bot_toll is False
    assert plan1.summary.total_trips == 2
    assert plan1.summary.total_lots == 6
    assert plan1.summary.total_crates == 161
    assert plan1.summary.total_net_kg == 3220.0
    assert plan1.is_simulated_data is True

    # Ensure GVW (curb + net + tare) was sent, never cargo-only weight.
    assert recorded_vietmap_capacities[0] is not None
    assert int(recorded_vietmap_capacities[0]) > 2000

    # Check both trips: one OK (76 crates), one blocked (85 > 84 soft-ripe crates).
    crates_to_trip = {t.total_crates: t for t in plan1.trips}
    assert set(crates_to_trip.keys()) == {76, 85}

    t_ok = crates_to_trip[76]
    assert t_ok.stacking_status == "ok"
    assert t_ok.can_confirm is True
    assert t_ok.gross_vehicle_weight_kg == pytest.approx(2800 + 1520 + 76 * 1.8)
    assert t_ok.feeder_transfer_fee_vnd == 150_000
    assert t_ok.peak_hour_ban_warning is not None
    assert "05:00-08:00" in t_ok.peak_hour_ban_warning
    assert len(t_ok.route_geometry) > 20
    assert sum(a.allocated_freight_vnd for a in t_ok.allocations) == t_ok.total_trip_cost_vnd

    t_over = crates_to_trip[85]
    assert t_over.stacking_status == "exceeds_soft_ripe_limit"
    assert t_over.can_confirm is False
    assert t_over.gross_vehicle_weight_kg == pytest.approx(2800 + 1700 + 85 * 1.8)
    assert t_over.feeder_transfer_fee_vnd == 150_000
    assert t_over.peak_hour_ban_warning is not None
    assert sum(a.allocated_freight_vnd for a in t_over.allocations) == t_over.total_trip_cost_vnd

    # Firm profile allows 85 crates (<= 112).
    firm_req = req.model_copy(update={"ripeness_profile": "firm"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        firm_plan = await service.plan(user, firm_req, http_client=mock_client)
    assert all(t.stacking_status == "ok" and t.can_confirm for t in firm_plan.trips)

    # Second identical call hits DB snapshot cache 100% (0 live HTTP calls).
    assert plan2.cache_hits == 8
    assert plan2.live_api_calls == 0
    assert plan2.vietmap_routing_warning is not None

    # Sandbox never seeds real lots or factories tables.
    snap_count = int(
        (await db_session.execute(select(func.count(VietMapRouteSnapshot.id)))).scalar_one()
    )
    lot_count = int((await db_session.execute(select(func.count(Lot.id)))).scalar_one())
    assert snap_count == 8
    assert lot_count == 0


async def test_haversine_fallback_and_degenerate_single_lot(db_session: AsyncSession) -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    user = await AuthService(db_session).create_user(
        email="fallback-test@uglyfruit.vn",
        password="StrongPassword123!",
        full_name="Fallback Test",
        role=UserRole.ADMIN,
        mark_onboarded=True,
    )
    settings = Settings(VIETMAP_KEY=None, VIETMAP_SERVICES_KEY=None)
    service = ConsolidationService(db_session, vietmap=VietMapService(settings=settings))

    from src.schemas.consolidation import ConsolidationPlanRequest

    req = ConsolidationPlanRequest.model_validate(
        {
            "source_mode": "sandbox",
            "destination": BIEN_HOA_DEST,
            "sandbox_lots": [
                {
                    "lot_code": "LOT-SINGLE-BIG",
                    "farm_name": "Vựa Đơn Lẻ",
                    "province": "Đồng Nai",
                    "geo_lat": 10.9377,
                    "geo_lng": 107.2412,
                    "declared_weight_kg": 1200,
                    "crates_total": 60,
                    "truck_2t_accessible": True,
                }
            ],
            "ripeness_profile": "soft_ripe",
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as mock_client:
        plan = await service.plan(user, req, http_client=mock_client)

    assert plan.routing_provider == "haversine_fallback"
    assert plan.summary.total_trips == 1
    trip = plan.trips[0]
    assert sum(a.allocated_freight_vnd for a in trip.allocations) == trip.total_trip_cost_vnd
    assert any(
        c.code == "freight_vs_solo" and c.status == "warning" for c in trip.constraint_checks
    )


async def test_vietmap_status_and_tile_proxy(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_tile_cache()
    _, headers = await _create_and_login(client, db_session, UserRole.GROWER)

    # Status requires authentication and never exposes secret values.
    assert (await client.get("/api/v1/vietmap/status")).status_code == 401
    monkeypatch.setattr(
        "src.routers.api.v1.vietmap.VietMapService",
        lambda: VietMapService(
            settings=Settings(VIETMAP_KEY="secret-never-leak", VIETMAP_SERVICES_KEY=None)
        ),
    )
    status_res = await client.get("/api/v1/vietmap/status", headers=headers)
    assert status_res.status_code == 200
    body = status_res.json()
    assert body["tilemap_configured"] is True
    assert body["services_key_configured"] is False
    assert body["available_styles"] == ["tm", "lm"]
    assert body["cached_snapshots_count"] == 0
    assert "secret-never-leak" not in status_res.text

    # Bounds validation.
    assert (await client.get("/api/v1/vietmap/tiles/pbf/10/816/481")).status_code == 400
    assert (await client.get("/api/v1/vietmap/tiles/tm/19/0/0")).status_code == 400
    assert (await client.get("/api/v1/vietmap/tiles/tm/2/4/0")).status_code == 400

    # Valid PNG proxy with LRU cache & fallback URL.
    fetch_calls = {"primary": 0, "fallback": 0}

    def tile_handler(request: httpx.Request) -> httpx.Response:
        if "/maps/tiles/" in request.url.path:
            fetch_calls["fallback"] += 1
            return httpx.Response(200, content=FAKE_PNG_BYTES)
        fetch_calls["primary"] += 1
        return httpx.Response(404)

    service = VietMapService(settings=Settings(VIETMAP_KEY="tile-only-key"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(tile_handler)) as mock_client:
        tile1 = await service.fetch_tile_png("lm", 10, 816, 481, http_client=mock_client)
        tile2 = await service.fetch_tile_png("lm", 10, 816, 481, http_client=mock_client)
    assert tile1 == FAKE_PNG_BYTES
    assert tile2 == FAKE_PNG_BYTES
    assert fetch_calls == {"primary": 1, "fallback": 1}

    # Both endpoints returning 404 yields NotFoundError (VIETMAP_TILE_NOT_FOUND), not 503.
    def not_found_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(not_found_handler)) as mock_client:
        with pytest.raises(NotFoundError) as nf_exc:
            await service.fetch_tile_png("tm", 13, 6893, 921, http_client=mock_client)
    assert nf_exc.value.code == "VIETMAP_TILE_NOT_FOUND"

    # Non-404 upstream failure yields ServiceUnavailableError (VIETMAP_TILE_UNAVAILABLE).
    def err_503_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_503_handler)) as mock_client:
        with pytest.raises(ServiceUnavailableError) as err_exc:
            await service.fetch_tile_png("tm", 10, 817, 481, http_client=mock_client)
    assert err_exc.value.code == "VIETMAP_TILE_UNAVAILABLE"

    # Verify FastAPI tile route streams binary image/png + Cache-Control header.
    async def _fake_fetch(*_args: Any, **_kwargs: Any) -> bytes:
        return FAKE_PNG_BYTES

    monkeypatch.setattr(VietMapService, "fetch_tile_png", _fake_fetch)
    proxy_res = await client.get("/api/v1/vietmap/tiles/tm/10/816/481")
    assert proxy_res.status_code == 200
    assert proxy_res.headers["content-type"] == "image/png"
    assert proxy_res.headers["cache-control"] == "public, max-age=86400"
    assert proxy_res.content.startswith(b"\x89PNG")


async def test_candidates_scoping_and_plan_endpoint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    assert (await client.get("/api/v1/consolidation/candidates")).status_code == 401

    grower_a, headers_a = await _create_and_login(client, db_session, UserRole.GROWER)
    grower_b, headers_b = await _create_and_login(client, db_session, UserRole.GROWER)
    _, buyer_headers = await _create_and_login(client, db_session, UserRole.FACTORY_BUYER)

    # Seed isolated SQLite test entities inside pytest in-memory DB only.
    org_a = Organization(
        org_code="ORG-A",
        name="HTX A",
        org_type=OrgType.COOPERATIVE.value,
        province="Đồng Nai",
        status=OrgStatus.ACTIVE.value,
    )
    org_fac = Organization(
        org_code="ORG-FAC",
        name="Nhà máy Demo",
        org_type=OrgType.FACTORY.value,
        province="Đồng Nai",
        status=OrgStatus.ACTIVE.value,
    )
    db_session.add_all([org_a, org_fac])
    await db_session.flush()

    cp_a = CollectionPoint(
        organization_id=org_a.id,
        point_code="CP-A",
        name="Vựa A",
        point_type=CollectionPointType.VUA.value,
        province="Đồng Nai",
        commune="Xuân Lộc",
        geo_lat=Decimal("10.851000"),
        geo_lng=Decimal("107.494800"),
        truck_2t_accessible=True,
    )
    fac = Factory(
        organization_id=org_fac.id,
        factory_code="FAC-BH",
        name="Xưởng Biên Hòa",
        province="Đồng Nai",
        commune="Biên Hòa",
        geo_lat=Decimal("10.944700"),
        geo_lng=Decimal("106.824300"),
    )
    db_session.add_all([cp_a, fac])
    await db_session.flush()

    grower_a.primary_org_id = org_a.id
    db_session.add(
        OrganizationMember(
            organization_id=org_a.id,
            user_id=grower_a.id,
            member_role=MemberRole.OWNER.value,
            scoped_collection_point_id=cp_a.id,
            is_primary=True,
            is_active=True,
        )
    )
    lot_a = Lot(
        lot_code="LOT-TEST-A",
        public_ulid="01TESTULIDAAAAAAAAAAAAAA01",
        draft_id=uuid.uuid4(),
        organization_id=org_a.id,
        collection_point_id=cp_a.id,
        created_by_user_id=grower_a.id,
        cultivar=Cultivar.XOAI_KEO.value,
        farm_name="Vựa A",
        province="Đồng Nai",
        harvest_date=date(2026, 12, 26),
        declared_weight_kg=Decimal("500.00"),
        available_weight_kg=Decimal("500.00"),
        crates_total=25,
    )
    lot_b = Lot(
        lot_code="LOT-TEST-B",
        public_ulid="01TESTULIDBBBBBBBBBBBBBB02",
        draft_id=uuid.uuid4(),
        created_by_user_id=grower_b.id,
        cultivar=Cultivar.XOAI_KEO.value,
        farm_name="Vựa B",
        province="Đồng Nai",
        harvest_date=date(2026, 12, 26),
        declared_weight_kg=Decimal("400.00"),
        available_weight_kg=Decimal("400.00"),
        crates_total=20,
    )
    db_session.add_all([lot_a, lot_b])
    await db_session.commit()

    # Grower A sees own collection point, active factories, and ONLY own lot.
    cand_a = await client.get("/api/v1/consolidation/candidates", headers=headers_a)
    assert cand_a.status_code == 200
    data_a = cand_a.json()
    assert data_a["own_collection_point"]["point_code"] == "CP-A"
    assert len(data_a["factories"]) == 1
    assert [lot["lot_code"] for lot in data_a["lots"]] == ["LOT-TEST-A"]

    # Buyer sees all eligible lots.
    cand_buyer = await client.get("/api/v1/consolidation/candidates", headers=buyer_headers)
    assert cand_buyer.status_code == 200
    assert {lot["lot_code"] for lot in cand_buyer.json()["lots"]} == {"LOT-TEST-A", "LOT-TEST-B"}

    # Grower B cannot plan on Grower A's lot explicitly (403).
    forbidden_plan = await client.post(
        "/api/v1/consolidation/plan",
        headers=headers_b,
        json={
            "source_mode": "real_db",
            "factory_id": str(fac.id),
            "lot_ids": [str(lot_a.id)],
        },
    )
    assert forbidden_plan.status_code == 403

    # Grower B with lot_ids=None scopes to own lots only (200, not 403).
    # Lot B has no collection_point_id so it lands in unassigned_lots cleanly.
    scoped_plan = await client.post(
        "/api/v1/consolidation/plan",
        headers=headers_b,
        json={
            "source_mode": "real_db",
            "factory_id": str(fac.id),
            "lot_ids": None,
        },
    )
    assert scoped_plan.status_code == 200
    scoped_body = scoped_plan.json()
    assert scoped_body["summary"]["total_lots"] == 0
    assert [lot["lot_code"] for lot in scoped_body["unassigned_lots"]] == ["LOT-TEST-B"]

    # Duplicate lot_code in sandbox_lots is rejected (400 DUPLICATE_LOT_CODE).
    dup_res = await client.post(
        "/api/v1/consolidation/plan",
        headers=headers_a,
        json={
            "source_mode": "sandbox",
            "destination": BIEN_HOA_DEST,
            "sandbox_lots": [
                {
                    "lot_code": "DUP-01",
                    "farm_name": "Vựa 1",
                    "province": "Đồng Nai",
                    "geo_lat": 10.8510,
                    "geo_lng": 107.4948,
                    "declared_weight_kg": 400,
                    "crates_total": 20,
                },
                {
                    "lot_code": " DUP-01 ",
                    "farm_name": "Vựa 2",
                    "province": "Đồng Nai",
                    "geo_lat": 10.8980,
                    "geo_lng": 107.4200,
                    "declared_weight_kg": 350,
                    "crates_total": 18,
                },
            ],
        },
    )
    assert dup_res.status_code == 400
    assert dup_res.json()["code"] == "DUPLICATE_LOT_CODE"
