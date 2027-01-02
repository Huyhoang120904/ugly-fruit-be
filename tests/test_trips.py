"""Trip planning, privacy and reservation lifecycle through the public API."""

import re
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.core.enums import UserRole
from src.models.identity import CollectionPoint
from src.models.lot import Lot
from src.models.trip import Trip, TripLot
from src.services.consolidation_service import (
    AllocationInput,
    PlanningLot,
    allocate_largest_remainder,
    solve_clusters,
)
from src.services.vietmap_service import RouteResult, VietMapService
from tests.test_offers import RECEIVING, Clock, World, _login
from tests.test_offers import clock as clock
from tests.test_offers import world as world

TRIPS = "/api/v1/trips"
PLAN = "/api/v1/consolidation/plan"
CANDIDATES = "/api/v1/consolidation/candidates"


@pytest.fixture(autouse=True)
def routes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    distances = [20, 21]

    async def route(
        self: VietMapService, db: Any, *, waypoints: list[tuple[float, float]], **kwargs: Any
    ) -> RouteResult:
        await db.commit()
        return RouteResult(
            provider="haversine_fallback",
            road_distance_km=Decimal(distances[len(waypoints) > 2]),
            estimated_duration_min=30,
            estimated_toll_vnd=None,
            toll_stations=[],
            route_geometry=[list(p) for p in waypoints],
            google_maps_nav_url="https://example.test/map",
            truck_restriction_status="unknown",
            truck_restriction_notes=None,
            from_cache=False,
        )

    monkeypatch.setattr(VietMapService, "compute_route", route)
    return distances


async def sold(
    w: World, demand: dict[str, Any], headers: dict[str, str], **opts: Any
) -> dict[str, Any]:
    lot = await w.lot(headers, **opts)
    await w.grade(lot["id"])
    offer = await w.offer(demand, lot, headers)
    return await w.ok(w.buyer, offer["id"], "confirm")


def request(w: World, **opts: Any) -> dict[str, Any]:
    return {
        "factory_id": str(w.factory_id),
        "receiving_date": RECEIVING,
        "target_arrival_time": "08:00",
        **opts,
    }


async def plan(w: World, headers: dict[str, str], **opts: Any) -> dict[str, Any]:
    res = await w.client.post(PLAN, headers=headers, json=request(w, **opts))
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.parametrize("count", [2, 10])
@pytest.mark.parametrize(
    ("crates", "ripeness", "together"),
    [
        (85, "firm", True),
        (85, "soft_ripe", False),
        (85, None, False),
        (112, "firm", True),
        (113, "firm", False),
    ],
)
def test_crate_limits(count: int, crates: int, ripeness: str | None, together: bool) -> None:
    lot = PlanningLot(
        "a",
        "farm",
        "province",
        10,
        107,
        Decimal(100),
        42,
        Decimal(180),
        True,
        False,
        0,
        ripeness="firm",
    )
    lots = [lot, replace(lot, lot_code="b", crates_total=crates - 42, ripeness=ripeness)]
    lots.extend(
        replace(lot, lot_code=str(i), geo_lat=11 + i, crates_total=112) for i in range(count - 2)
    )
    groups = solve_clusters(
        lots, dest_lat=9, dest_lng=106, vehicle_payload_kg=Decimal(2000), max_stops_per_trip=3
    )
    assert sum(map(len, groups)) == count
    assert any(lots[0] in group and lots[1] in group for group in groups) == together


def test_rounding_respects_solo_caps() -> None:
    rows = allocate_largest_remainder(
        3000, [AllocationInput("a", 1800), AllocationInput("b", 1200)]
    )
    assert [r.allocated_freight_vnd for r in rows] == [1800, 1200]


async def test_multi_grower_lifecycle(
    world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world
    other = await w.other_grower(with_point=True)
    stranger = await w.other_grower()
    demand = await w.demand(window_start="08:00", window_end="12:00")
    a = await sold(w, demand, w.grower)
    b = await sold(w, demand, other)
    lot = await w.db.get(Lot, uuid.UUID(a["lot"]["id"]))
    other_lot = await w.db.get(Lot, uuid.UUID(b["lot"]["id"]))
    point = await w.db.get(CollectionPoint, other_lot.collection_point_id)
    point.feeder_transfer_required = True
    point.truck_2t_accessible = False
    await w.db.commit()
    colleague = await _login(w.client, w.db, UserRole.GROWER, org_id=lot.organization_id)
    admin = await plan(w, w.admin)
    shared = (await plan(w, colleague))["trips"][0]
    assert (
        shared["has_hidden_stops"]
        and shared["route_geometry"] == []
        and shared["google_maps_nav_url"] is None
    )
    assert [r["lot_code"] for r in shared["allocations"]] == [a["lot"]["lot_code"]]
    hidden = next(s for s in shared["stops"] if s["lot_code"] == b["lot"]["lot_code"])
    assert all(hidden[k] is None for k in ("geo_lat", "geo_lng", "truck_2t_accessible"))
    assert hidden["feeder_cost_vnd"] == 0 and hidden["feeder_transfer_required"] is False
    access = next(c for c in shared["constraint_checks"] if c["code"] == "truck_2t_access")
    assert b["lot"]["lot_code"] not in access["detail"] and "điểm đón khác" in access["detail"]
    assert (
        next(c for c in shared["constraint_checks"] if c["code"] == "pickup_time")["status"]
        == "pass"
    )
    candidates = (await w.client.get(CANDIDATES, headers=w.grower)).json()["lots"]
    assert len(candidates) == 2
    assert next(r for r in candidates if not r["is_own"])["feeder_transfer_required"] is False
    assert all(
        next(r for r in candidates if not r["is_own"])[k] is None
        for k in (
            "geo_lat",
            "geo_lng",
            "collection_point_id",
            "truck_2t_accessible",
            "estimated_feeder_cost_vnd",
        )
    )
    assert len(admin["trips"][0]["allocations"]) == 2
    assert (await plan(w, stranger))["summary"]["total_lots"] == 0
    assert len((await plan(w, w.admin, target_arrival_time="07:59"))["unassigned_lots"]) == 2
    body = request(
        w, offer_ids=shared["offer_ids"], expected_total_cost_vnd=shared["total_trip_cost_vnd"]
    )

    async def propose() -> dict[str, Any]:
        res = await w.client.post(TRIPS, headers=other, json=body)
        assert res.status_code == 201, res.text
        return res.json()

    for headers in (w.buyer, w.kcs, w.admin):
        assert (await w.client.post(TRIPS, headers=headers, json=body)).json()[
            "code"
        ] == "INSUFFICIENT_ROLE"
    cases = [
        (dict(factory_id=str(uuid.uuid4())), "FACTORY_NOT_FOUND"),
        (dict(receiving_date="2000-01-01"), "RECEIVING_DATE_IN_PAST"),
        (dict(receiving_date="2030-03-21"), "OFFER_NOT_PLANNABLE"),
        (dict(offer_ids=[str(uuid.uuid4())]), "OFFER_NOT_PLANNABLE"),
        (dict(target_arrival_time="07:00"), "TRIP_NOT_CONFIRMABLE"),
        (dict(expected_total_cost_vnd=1), "TRIP_PLAN_CHANGED"),
    ]
    for overrides, code in cases:
        result = (await w.client.post(TRIPS, headers=other, json={**body, **overrides})).json()
        assert result["code"] == code
        if code == "TRIP_NOT_CONFIRMABLE":
            assert "khung giờ tiếp nhận" in result["detail"]
    assert (await w.client.post(TRIPS, headers=stranger, json=body)).json()[
        "code"
    ] == "LOT_ACCESS_FORBIDDEN"
    trip = await propose()
    assert re.fullmatch(r"TR-DN-20300320-[234679ACDEFHJKMNPQRTUVWXY]{5}", trip["trip_code"])
    assert trip["status"] == "proposed"
    url = f"{TRIPS}/{trip['id']}"
    assert (await w.client.post(TRIPS, headers=other, json=body)).json()[
        "code"
    ] == "LOT_ALREADY_ON_TRIP"
    assert (await plan(w, w.admin))["trips"] == []
    assert (await w.client.get(url, headers=stranger)).json()["code"] == "TRIP_NOT_FOUND"
    for headers in (w.kcs, w.buyer):
        assert (await w.client.get(url, headers=headers)).status_code == 404
        assert (await w.client.get(TRIPS, headers=headers)).json()["total"] == 0
    assert (await w.client.post(url + "/cancel", headers=colleague)).json()[
        "code"
    ] == "TRIP_NOT_ACTIONABLE"
    assert (await w.client.post(url + "/decline", headers=colleague)).json()[
        "closed_reason"
    ] == "declined"
    retry_code = "TR-DN-20300320-JK234"
    codes = iter([trip["trip_code"], retry_code])
    with monkeypatch.context() as patch:
        patch.setattr("src.services.trip_service.format_trip_code", lambda *_: next(codes))
        trip = await propose()
    assert trip["trip_code"] == retry_code
    assert (await w.client.post(f"{TRIPS}/{trip['id']}/cancel", headers=other)).json()[
        "closed_reason"
    ] == "cancelled"
    trip = await propose()
    url = f"{TRIPS}/{trip['id']}"
    confirmed = (await w.client.post(url + "/confirm", headers=colleague)).json()
    assert confirmed["status"] == "confirmed"
    foreign = next(r for r in confirmed["lots"] if not r["is_own"])
    assert foreign["solo_cost_vnd"] is None and foreign["allocated_freight_vnd"] is None
    assert (await w.client.post(url + "/decline", headers=colleague)).json()[
        "code"
    ] == "TRIP_NOT_ACTIONABLE"
    for headers in (w.kcs, w.buyer):
        result = (await w.client.get(TRIPS, headers=headers)).json()
        assert result["total"] == 1
        item = result["items"][0]
        assert item["total_cost_vnd"] is None and item["cost_breakdown"] is None
        assert all(
            r["solo_cost_vnd"] is None and r["allocated_freight_vnd"] is None for r in item["lots"]
        )
    assert (await w.client.post(url + "/cancel", headers=w.grower)).json()["status"] == "cancelled"
    assert (await w.client.get(url, headers=w.buyer)).json()["status"] == "cancelled"
    trip = await propose()
    clock.now = datetime.fromisoformat(trip["first_pickup_at"])
    late = (await plan(w, w.grower))["trips"][0]
    check = next(c for c in late["constraint_checks"] if c["code"] == "pickup_time")
    assert late["can_confirm"] is False and check["status"] == "blocked"
    assert check["label"] == "Giờ đón đầu tiên"
    rejected = (await w.client.post(TRIPS, headers=other, json=body)).json()
    assert rejected["detail"] == check["detail"]
    url = f"{TRIPS}/{trip['id']}"
    assert (await w.client.get(url, headers=w.grower)).json()["status"] == "expired"
    assert (await w.client.get(TRIPS + "?status=expired", headers=w.admin)).json()["total"] == 1
    assert (await w.client.post(url + "/confirm", headers=w.grower)).json()[
        "code"
    ] == "TRIP_NOT_ACTIONABLE"
    assert (await w.client.post(TRIPS, headers=other, json=body)).json()[
        "code"
    ] == "TRIP_NOT_CONFIRMABLE"
    body["target_arrival_time"] = "12:00"
    fresh = await propose()
    assert fresh["status"] == "proposed"
    active = await w.db.scalar(select(TripLot).where(TripLot.trip_id == uuid.UUID(fresh["id"])))
    duplicate = TripLot(
        **{
            c.name: getattr(active, c.name)
            for c in TripLot.__table__.columns
            if c.name not in ("id", "trip_id", "pickup_order")
        },
        pickup_order=3,
    )
    # A new trip id isolates the active-lot constraint from the per-trip unique constraints.

    prior = await w.db.get(Trip, uuid.UUID(fresh["id"]))
    new_trip = Trip(
        **{
            c.name: getattr(prior, c.name)
            for c in Trip.__table__.columns
            if c.name not in ("id", "trip_code")
        },
        trip_code="DUPLICATE-TEST",
    )
    w.db.add(new_trip)
    await w.db.flush()
    duplicate.trip_id = new_trip.id
    w.db.add(duplicate)
    with pytest.raises(IntegrityError, match=r"trip_lots\.lot_id|uq_trip_lots_active_lot"):
        await w.db.flush()
    await w.db.rollback()


async def test_one_grower_and_cost_split(world: World, routes: list[int], clock: Clock) -> None:
    w = world
    demand = await w.demand()
    large = await sold(w, demand, w.grower, declared_weight_kg=1200)
    lot = await w.db.get(Lot, uuid.UUID(large["lot"]["id"]))
    point = await w.db.get(CollectionPoint, lot.collection_point_id)
    point.feeder_transfer_required = True
    point.estimated_feeder_cost_vnd = Decimal(180000)
    await w.db.commit()
    await sold(w, demand, w.grower)
    routes[1] = 2000
    trips = (await plan(w, w.grower))["trips"]
    assert len(trips) == 2
    for price in trips:
        assert (
            price["can_confirm"]
            and price["total_trip_cost_vnd"] == price["allocations"][0]["solo_cost_vnd"]
        )
    assert sorted(t["feeder_transfer_fee_vnd"] for t in trips) == [0, 180000]
    group_ids = [t["offer_ids"][0] for t in trips]
    costly = await w.client.post(
        TRIPS, headers=w.grower, json=request(w, offer_ids=group_ids, expected_total_cost_vnd=1)
    )
    assert costly.json()["code"] == "TRIP_NOT_CONFIRMABLE"
    assert "đi riêng" in costly.json()["detail"]
    price = next(t for t in trips if t["vehicle_class"] == "truck_2t")
    res = await w.client.post(
        TRIPS,
        headers=w.grower,
        json=request(
            w, offer_ids=price["offer_ids"], expected_total_cost_vnd=price["total_trip_cost_vnd"]
        ),
    )
    assert res.status_code == 201, res.text
    trip = res.json()
    assert trip["status"] == "confirmed"
    clock.now = datetime.fromisoformat(trip["first_pickup_at"]) + timedelta(seconds=1)
    assert (await w.client.post(f"{TRIPS}/{trip['id']}/cancel", headers=w.grower)).json()[
        "code"
    ] == "TRIP_NOT_ACTIONABLE"


async def test_factory_date_and_offer_eligibility(world: World) -> None:
    w = world
    first = await w.demand()
    later = await w.demand(receiving_date="2030-03-21")
    a = await sold(w, first, w.grower)
    await sold(w, later, w.grower)
    other_factory, buyer, kcs = await w.other_factory()
    other_demand = await w.demand(headers=buyer)
    lot = await w.lot()
    await w.grade(lot["id"], headers=kcs)
    external = await w.offer(other_demand, lot)
    await w.ok(buyer, external["id"], "confirm")
    pending_lot = await w.lot()
    pending = await w.offer(first, pending_lot)
    for headers in (w.buyer, w.kcs):
        assert (await w.client.get(CANDIDATES, headers=headers)).json()["lots"] == []
        denied = await w.client.post(PLAN, headers=headers, json=request(w))
        assert denied.status_code == 403 and denied.json()["code"] == "INSUFFICIENT_ROLE"
    for overrides, code in [
        ({"factory_id": None}, "DESTINATION_REQUIRED"),
        ({"receiving_date": None}, "RECEIVING_DATE_REQUIRED"),
        ({"receiving_date": "2000-01-01"}, "RECEIVING_DATE_IN_PAST"),
    ]:
        res = await w.client.post(PLAN, headers=w.grower, json=request(w, **overrides))
        assert res.status_code == 400 and res.json()["code"] == code
    price = (await plan(w, w.grower))["trips"][0]
    assert price["offer_ids"] == [a["id"]]
    assert (await plan(w, w.grower, factory_id=str(other_factory)))["trips"][0]["offer_ids"] == [
        external["id"]
    ]
    body = request(
        w, offer_ids=price["offer_ids"], expected_total_cost_vnd=price["total_trip_cost_vnd"]
    )
    for offer_id in (pending["id"], external["id"]):
        res = await w.client.post(TRIPS, headers=w.grower, json={**body, "offer_ids": [offer_id]})
        assert res.status_code == 409 and res.json()["code"] == "OFFER_NOT_PLANNABLE"
    res = await w.client.post(TRIPS, headers=w.grower, json=body)
    assert res.status_code == 201, res.text
    url = f"{TRIPS}/{res.json()['id']}"
    for headers in (buyer, kcs):
        assert (await w.client.get(url, headers=headers)).json()["code"] == "TRIP_NOT_FOUND"
    for headers in (w.buyer, w.kcs, w.admin):
        for action in ("confirm", "decline", "cancel"):
            assert (await w.client.post(f"{url}/{action}", headers=headers)).json()[
                "code"
            ] == "INSUFFICIENT_ROLE"


async def test_three_growers_all_must_confirm(world: World) -> None:
    w = world
    growers = [
        w.grower,
        await w.other_grower(with_point=True),
        await w.other_grower(with_point=True),
    ]
    demand = await w.demand()
    for grower in growers:
        await sold(w, demand, grower)
    price = (
        await plan(
            w,
            w.grower,
            max_stops_per_trip=1,
            vehicle_payload_kg=1,
            include_empty_crate_return_fee=False,
        )
    )["trips"][0]
    assert len(price["offer_ids"]) == 3 and price["crate_return_fee_vnd"] == 300_000
    res = await w.client.post(
        TRIPS,
        headers=w.grower,
        json=request(
            w, offer_ids=price["offer_ids"], expected_total_cost_vnd=price["total_trip_cost_vnd"]
        ),
    )
    assert res.status_code == 201, res.text
    url = f"{TRIPS}/{res.json()['id']}/confirm"
    assert (await w.client.post(url, headers=growers[1])).json()["status"] == "proposed"
    assert (await w.client.post(url, headers=growers[2])).json()["status"] == "confirmed"


@pytest.mark.parametrize(
    ("weight", "crates", "reason"), [(700, 60, "112"), (1100, 20, "tải trọng")]
)
async def test_group_limit_explained(world: World, weight: int, crates: int, reason: str) -> None:
    demand = await world.demand(quantity_kg=3000)
    offers = [
        await sold(world, demand, world.grower, declared_weight_kg=weight, crates_total=crates)
        for _ in range(2)
    ]
    res = await world.client.post(
        TRIPS,
        headers=world.grower,
        json=request(world, offer_ids=[o["id"] for o in offers], expected_total_cost_vnd=1),
    )
    assert res.status_code == 409 and res.json()["code"] == "TRIP_NOT_CONFIRMABLE"
    assert reason in res.json()["detail"]
