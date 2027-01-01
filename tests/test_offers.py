"""Tests for matching, whole-lot offers, factory-scoped KCS cards and demand progress."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import CollectionPointType, OrgStatus, OrgType, UserRole
from src.models.identity import CollectionPoint, Factory, Organization
from src.models.lot import GradingCardRevision, Lot
from src.models.offer import LotOffer
from src.repositories.offer_repository import LotOfferRepository
from src.services.auth_service import AuthService
from src.services.lot_service import compute_card_sha256
from src.services.vietmap_service import haversine_km

LOTS = "/api/v1/lots"
DEMANDS = "/api/v1/demands"
OFFERS = "/api/v1/offers"
PASSWORD = "StrongPassword123!"
# 10:00 on 2030-03-15 in Vietnam. All dates below are relative to this frozen instant.
NOW = datetime(2030, 3, 15, 3, 0, tzinfo=UTC)
TODAY = "2030-03-15"
RECEIVING = "2030-03-20"

FACTORY_GEO = (10.930000, 107.240000)
POINT_GEO = (10.851000, 107.494800)

Headers = dict[str, str]


@dataclass
class Clock:
    now: datetime = NOW


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    frozen = Clock()
    monkeypatch.setattr("src.utils.clock.now", lambda: frozen.now)
    return frozen


async def _org(db: AsyncSession, org_type: OrgType = OrgType.FACTORY) -> uuid.UUID:
    org = Organization(
        org_code=f"ORG-{uuid.uuid4().hex[:10].upper()}",
        name="Tổ chức thử nghiệm",
        org_type=org_type.value,
        province="Đồng Nai",
        status=OrgStatus.ACTIVE.value,
    )
    db.add(org)
    await db.commit()
    return org.id


async def _factory(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    name: str = "Xưởng Puree Long Khánh",
    max_hours: Decimal | None = None,
) -> uuid.UUID:
    factory = Factory(
        organization_id=org_id,
        factory_code=f"FAC-DN-{uuid.uuid4().hex[:8].upper()}",
        name=name,
        province="Đồng Nai",
        geo_lat=Decimal(str(FACTORY_GEO[0])),
        geo_lng=Decimal(str(FACTORY_GEO[1])),
        process_types=["puree", "dried"],
        accepted_cultivars=["xoai_keo", "xoai_dai_loan"],
        receiving_windows=[],
        max_harvest_to_receiving_hours=max_hours,
    )
    db.add(factory)
    await db.commit()
    return factory.id


async def _point(
    db: AsyncSession, org_id: uuid.UUID, geo: tuple[float, float] = POINT_GEO
) -> uuid.UUID:
    point = CollectionPoint(
        organization_id=org_id,
        point_code=f"CP-{uuid.uuid4().hex[:8].upper()}",
        name="Vựa Xuân Hưng",
        point_type=CollectionPointType.VUA.value,
        province="Đồng Nai",
        commune="Xuân Lộc",
        geo_lat=Decimal(str(geo[0])),
        geo_lng=Decimal(str(geo[1])),
    )
    db.add(point)
    await db.commit()
    return point.id


async def _login(
    client: AsyncClient,
    db: AsyncSession,
    role: UserRole,
    *,
    org_id: uuid.UUID | None = None,
    factory_id: uuid.UUID | None = None,
    point_id: uuid.UUID | None = None,
) -> Headers:
    email = f"{role.value}-{uuid.uuid4().hex[:8]}@uglyfruit.vn"
    await AuthService(db).create_user(
        email=email,
        password=PASSWORD,
        full_name=f"Test {role.value}",
        role=role,
        organization_id=org_id,
        scoped_factory_id=factory_id,
        scoped_collection_point_id=point_id,
        mark_onboarded=True,
    )
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@dataclass
class World:
    """A grower with a collection point, a factory with buyer and KCS, and an admin."""

    client: AsyncClient
    db: AsyncSession
    org_id: uuid.UUID
    factory_id: uuid.UUID
    buyer: Headers
    kcs: Headers
    grower: Headers
    admin: Headers

    async def lot(self, headers: Headers | None = None, **overrides: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "draft_id": str(uuid.uuid4()),
            "cultivar": "xoai_keo",
            "farm_name": "Vườn Út Hiền",
            "province": "Đồng Nai",
            "harvest_date": TODAY,
            "ripeness": "firm",
            "declared_weight_kg": 500,
            "crates_total": 20,
        }
        body.update(overrides)
        res = await self.client.post(LOTS, json=body, headers=headers or self.grower)
        assert res.status_code == 201, res.text
        result: dict[str, Any] = res.json()
        return result

    async def demand(self, headers: Headers | None = None, **overrides: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "cultivar": "xoai_keo",
            "process_type": "puree",
            "quantity_kg": 2000,
            "receiving_date": RECEIVING,
            "price_vnd_kg": 12000,
            "accepted_ripeness": ["firm", "soft_ripe"],
            "min_brix": 12,
            "max_defect_pct": 8,
        }
        body.update(overrides)
        res = await self.client.post(DEMANDS, json=body, headers=headers or self.buyer)
        assert res.status_code == 201, res.text
        result: dict[str, Any] = res.json()
        return result

    async def draft(
        self,
        lot_id: str,
        headers: Headers | None = None,
        *,
        brix: float | None = 14,
        defect: float | None = 3,
        **overrides: Any,
    ) -> Response:
        body: dict[str, Any] = {
            "crates_sampled": 5,
            "fruits_inspected": 50,
            "visual_assessment": {} if defect is None else {"defect_rate_pct": defect},
            "physical_measurements": (
                [] if brix is None else [{"metric": "brix", "value": brix, "unit": "°Brix"}]
            ),
        }
        body.update(overrides)
        return await self.client.post(
            f"{LOTS}/{lot_id}/grading-cards", json=body, headers=headers or self.kcs
        )

    async def sign(self, lot_id: str, revision: int, headers: Headers | None = None) -> Response:
        return await self.client.post(
            f"{LOTS}/{lot_id}/grading-cards/{revision}/sign",
            json={"reviewer_name": "KCS Lan"},
            headers=headers or self.kcs,
        )

    async def grade(
        self, lot_id: str, headers: Headers | None = None, **values: Any
    ) -> dict[str, Any]:
        draft = await self.draft(lot_id, headers, **values)
        assert draft.status_code == 201, draft.text
        signed = await self.sign(lot_id, draft.json()["revision"], headers)
        assert signed.status_code == 200, signed.text
        result: dict[str, Any] = signed.json()
        return result

    async def post_offer(self, headers: Headers, demand_id: str, lot_id: str) -> Response:
        return await self.client.post(
            OFFERS, json={"demand_id": demand_id, "lot_id": lot_id}, headers=headers
        )

    async def offer(
        self, demand: dict[str, Any], lot: dict[str, Any], headers: Headers | None = None
    ) -> dict[str, Any]:
        res = await self.post_offer(headers or self.grower, demand["id"], lot["id"])
        assert res.status_code == 201, res.text
        result: dict[str, Any] = res.json()
        return result

    async def act(self, headers: Headers, offer_id: str, action: str) -> Response:
        return await self.client.post(f"{OFFERS}/{offer_id}/{action}", headers=headers)

    async def ok(self, headers: Headers, offer_id: str, action: str) -> dict[str, Any]:
        res = await self.act(headers, offer_id, action)
        assert res.status_code == 200, res.text
        result: dict[str, Any] = res.json()
        return result

    async def offers(self, headers: Headers, **params: Any) -> list[dict[str, Any]]:
        res = await self.client.get(OFFERS, headers=headers, params=params)
        assert res.status_code == 200, res.text
        result: list[dict[str, Any]] = res.json()["items"]
        return result

    async def offer_of(self, offer_id: str) -> dict[str, Any]:
        return next(item for item in await self.offers(self.admin) if item["id"] == offer_id)

    async def matches(
        self, demand: dict[str, Any], headers: Headers | None = None
    ) -> list[dict[str, Any]]:
        res = await self.client.get(
            f"{DEMANDS}/{demand['id']}/matches", headers=headers or self.buyer
        )
        assert res.status_code == 200, res.text
        result: list[dict[str, Any]] = res.json()
        return result

    async def lot_now(self, lot: dict[str, Any]) -> dict[str, Any]:
        res = await self.client.get(f"{LOTS}/{lot['id']}", headers=self.admin)
        assert res.status_code == 200, res.text
        result: dict[str, Any] = res.json()
        return result

    async def demand_now(self, demand: dict[str, Any]) -> dict[str, Any]:
        res = await self.client.get(f"{DEMANDS}/{demand['id']}", headers=self.admin)
        assert res.status_code == 200, res.text
        result: dict[str, Any] = res.json()
        return result

    async def other_grower(self, *, with_point: bool = False) -> Headers:
        org_id = await _org(self.db, OrgType.COOPERATIVE)
        point_id = await _point(self.db, org_id, (10.940, 107.250)) if with_point else None
        return await _login(self.client, self.db, UserRole.GROWER, org_id=org_id, point_id=point_id)

    async def other_factory(self) -> tuple[uuid.UUID, Headers, Headers]:
        """A second factory in another organization, with its buyer and KCS."""
        org_id = await _org(self.db)
        factory_id = await _factory(self.db, org_id, name="Xưởng Sấy Định Quán")
        buyer, kcs = [
            await _login(self.client, self.db, role, org_id=org_id, factory_id=factory_id)
            for role in (UserRole.FACTORY_BUYER, UserRole.FACTORY_KCS)
        ]
        return factory_id, buyer, kcs


@pytest.fixture
async def world(client: AsyncClient, db_session: AsyncSession) -> World:
    org_id = await _org(db_session)
    factory_id = await _factory(db_session, org_id)
    coop_id = await _org(db_session, OrgType.COOPERATIVE)
    point_id = await _point(db_session, coop_id)
    return World(
        client=client,
        db=db_session,
        org_id=org_id,
        factory_id=factory_id,
        buyer=await _login(
            client, db_session, UserRole.FACTORY_BUYER, org_id=org_id, factory_id=factory_id
        ),
        kcs=await _login(
            client, db_session, UserRole.FACTORY_KCS, org_id=org_id, factory_id=factory_id
        ),
        grower=await _login(client, db_session, UserRole.GROWER, org_id=coop_id, point_id=point_id),
        admin=await _login(client, db_session, UserRole.ADMIN),
    )


def _error(res: Response) -> tuple[int, str]:
    return res.status_code, res.json()["code"]


# --- Both directions -------------------------------------------------------------------


async def test_grower_offers_and_factory_confirms(world: World) -> None:
    demand = await world.demand(window_start="07:00", window_end="11:00")
    lot = await world.lot()
    card = await world.grade(lot["id"])

    offered = await world.offer(demand, lot)

    distance = round(haversine_km(*POINT_GEO, *FACTORY_GEO), 1)
    assert offered["status"] == "offered"
    assert offered["initiated_by"] == "grower"
    assert offered["closed_reason"] is None
    assert offered["confirmed_at"] is None
    assert offered["weight_kg"] == 500
    assert offered["unit_price_vnd_kg"] == 12000
    assert offered["total_value_vnd"] == 6_000_000
    assert offered["distance_km"] == distance
    assert offered["quality"] == {"status": "pass", "reasons": [], "warnings": []}
    assert offered["allowed_actions"] == ["withdraw"]
    assert offered["created_at"] and offered["updated_at"]
    assert offered["demand"] == {
        "id": demand["id"],
        "demand_code": demand["demand_code"],
        "factory_id": str(world.factory_id),
        "factory_name": "Xưởng Puree Long Khánh",
        "factory_province": "Đồng Nai",
        "process_type": "puree",
        "receiving_date": RECEIVING,
        "window_start": "07:00:00",
        "window_end": "11:00:00",
        "respond_by": None,
        "status": "open",
    }
    assert offered["lot"] == {
        "id": lot["id"],
        "lot_code": lot["lot_code"],
        "cultivar": "xoai_keo",
        "ripeness": "firm",
        "farm_name": "Vườn Út Hiền",
        "province": "Đồng Nai",
        "harvest_date": TODAY,
        "harvested_at": None,
        "crates_total": 20,
    }
    # Each role sees only its own actions.
    for headers, actions in (
        (world.grower, ["withdraw"]),
        (world.buyer, ["confirm", "decline"]),
        (world.kcs, []),
        (world.admin, []),
    ):
        [seen] = await world.offers(headers)
        assert (seen["id"], seen["allowed_actions"]) == (offered["id"], actions)

    confirmed = await world.ok(world.buyer, offered["id"], "confirm")

    assert confirmed["status"] == "confirmed"
    assert confirmed["allowed_actions"] == []
    assert confirmed["confirmed_at"] is not None
    assert confirmed["quality"]["status"] == "pass"
    stored = await world.db.get(LotOffer, uuid.UUID(offered["id"]), populate_existing=True)
    assert stored is not None
    assert str(stored.grading_card_id) == card["id"]
    assert stored.confirmed_by_user_id is not None
    taken = await world.lot_now(lot)
    assert (taken["available_weight_kg"], taken["status"]) == (0, "fully_allocated")
    progress = await world.demand_now(demand)
    assert (progress["confirmed_kg"], progress["remaining_kg"]) == (500, 1500)
    [listed] = (await world.client.get(DEMANDS, headers=world.buyer)).json()["items"]
    assert (listed["confirmed_kg"], listed["remaining_kg"]) == (500, 1500)


async def test_factory_invites_grower_accepts_and_factory_confirms(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()

    invited = await world.offer(demand, lot, world.buyer)

    assert (invited["status"], invited["initiated_by"]) == ("invited", "factory")
    assert invited["allowed_actions"] == ["withdraw"]
    [mine] = await world.offers(world.grower)
    assert mine["allowed_actions"] == ["accept", "decline"]

    accepted = await world.ok(world.grower, invited["id"], "accept")
    assert (accepted["status"], accepted["initiated_by"]) == ("offered", "factory")
    assert accepted["allowed_actions"] == ["withdraw"]

    # Without a signed card the factory cannot confirm, and is not offered the button.
    [waiting] = await world.offers(world.buyer)
    assert (waiting["quality"]["status"], waiting["allowed_actions"]) == ("awaiting", ["decline"])
    assert _error(await world.act(world.buyer, invited["id"], "confirm")) == (
        409,
        "QUALITY_NOT_PASSED",
    )

    await world.grade(lot["id"])
    confirmed = await world.ok(world.buyer, invited["id"], "confirm")
    assert confirmed["status"] == "confirmed"


async def test_confirmed_offer_keeps_the_quality_of_its_stored_card(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    offered = await world.offer(demand, lot)
    await world.ok(world.buyer, offered["id"], "confirm")

    await world.grade(lot["id"], brix=5)

    assert (await world.offer_of(offered["id"]))["quality"]["status"] == "pass"


# --- Roles, scope and state ------------------------------------------------------------


async def test_wrong_roles_are_refused(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    invited = await world.offer(demand, lot, world.buyer)
    url = f"{OFFERS}/{invited['id']}"

    assert (await world.client.get(OFFERS)).status_code == 401
    assert (await world.client.get(f"{DEMANDS}/{demand['id']}/matches")).status_code == 401
    assert (await world.client.post(OFFERS, json={})).status_code == 401
    assert (await world.client.post(f"{url}/accept")).status_code == 401

    for headers, actions in (
        (world.grower, ["confirm"]),
        (world.buyer, ["accept"]),
        (world.kcs, ["accept", "confirm", "decline", "withdraw"]),
        (world.admin, ["accept", "confirm", "decline", "withdraw"]),
    ):
        for action in actions:
            assert _error(await world.act(headers, invited["id"], action)) == (
                403,
                "INSUFFICIENT_ROLE",
            )
    other = await world.lot()
    for headers in (world.kcs, world.admin):
        res = await world.post_offer(headers, demand["id"], other["id"])
        assert _error(res) == (403, "INSUFFICIENT_ROLE")
    assert (await world.offer_of(invited["id"]))["status"] == "invited"


async def test_rows_out_of_scope_are_not_found(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    offered = await world.offer(demand, lot)
    stranger = await world.other_grower()
    _, other_buyer, other_kcs = await world.other_factory()

    for headers in (stranger, other_buyer, other_kcs):
        assert await world.offers(headers) == []
        assert await world.offers(headers, demand_id=demand["id"]) == []

    for headers, action in (
        (stranger, "accept"),
        (stranger, "withdraw"),
        (stranger, "decline"),
        (other_buyer, "confirm"),
        (other_buyer, "withdraw"),
        (other_buyer, "decline"),
    ):
        assert _error(await world.act(headers, offered["id"], action)) == (404, "OFFER_NOT_FOUND")
    assert _error(await world.act(world.buyer, str(uuid.uuid4()), "confirm")) == (
        404,
        "OFFER_NOT_FOUND",
    )

    assert _error(await world.post_offer(stranger, demand["id"], lot["id"])) == (
        404,
        "LOT_NOT_FOUND",
    )
    assert _error(await world.post_offer(other_buyer, demand["id"], lot["id"])) == (
        404,
        "DEMAND_NOT_FOUND",
    )
    assert _error(await world.post_offer(world.buyer, demand["id"], str(uuid.uuid4()))) == (
        404,
        "LOT_NOT_FOUND",
    )
    assert _error(await world.post_offer(world.grower, str(uuid.uuid4()), lot["id"])) == (
        404,
        "DEMAND_NOT_FOUND",
    )
    for headers in (other_buyer, other_kcs):
        res = await world.client.get(f"{DEMANDS}/{demand['id']}/matches", headers=headers)
        assert _error(res) == (404, "DEMAND_NOT_FOUND")


async def test_buyer_without_factory_cannot_read_offers(world: World) -> None:
    loose = await _login(world.client, world.db, UserRole.FACTORY_BUYER)

    res = await world.client.get(OFFERS, headers=loose)

    assert _error(res) == (403, "FACTORY_SCOPE_MISSING")


@pytest.mark.parametrize(
    ("state", "role", "action"),
    [
        ("invited", "buyer", "confirm"),
        ("invited", "buyer", "decline"),
        ("invited", "grower", "withdraw"),
        ("offered", "grower", "accept"),
        ("offered", "grower", "decline"),
        ("offered", "buyer", "withdraw"),
        *[
            (state, role, action)
            for state in ("confirmed", "declined", "withdrawn", "voided")
            for role, action in (
                ("grower", "accept"),
                ("grower", "decline"),
                ("grower", "withdraw"),
                ("buyer", "confirm"),
                ("buyer", "decline"),
                ("buyer", "withdraw"),
            )
        ],
    ],
)
async def test_wrong_state_is_not_actionable(
    world: World, state: str, role: str, action: str
) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    offer = await world.offer(demand, lot, world.buyer if state == "invited" else None)
    if state == "confirmed":
        await world.ok(world.buyer, offer["id"], "confirm")
    elif state == "declined":
        await world.ok(world.buyer, offer["id"], "decline")
    elif state == "withdrawn":
        await world.ok(world.grower, offer["id"], "withdraw")
    elif state == "voided":
        await world.client.post(f"{LOTS}/{lot['id']}/cancel", headers=world.grower)

    res = await world.act(getattr(world, role), offer["id"], action)

    assert _error(res) == (409, "OFFER_NOT_ACTIONABLE")
    assert (await world.offer_of(offer["id"]))["status"] == state


@pytest.mark.parametrize(
    ("start", "role", "action", "result"),
    [
        ("invited", "grower", "decline", "declined"),
        ("invited", "buyer", "withdraw", "withdrawn"),
        ("offered", "buyer", "decline", "declined"),
        ("offered", "grower", "withdraw", "withdrawn"),
    ],
)
async def test_decline_and_withdraw_end_the_offer_and_allow_another(
    world: World, start: str, role: str, action: str, result: str
) -> None:
    demand = await world.demand()
    lot = await world.lot()
    offer = await world.offer(demand, lot, world.buyer if start == "invited" else None)

    ended = await world.ok(getattr(world, role), offer["id"], action)

    assert (ended["status"], ended["closed_reason"], ended["allowed_actions"]) == (
        result,
        None,
        [],
    )
    assert [o["id"] for o in await world.offers(world.grower, group="closed")] == [offer["id"]]
    assert await world.offers(world.grower, group="open") == []
    [match] = await world.matches(demand)
    assert match["offer"] is None
    assert (await world.offer(demand, lot))["status"] == "offered"


async def test_one_live_offer_per_lot_and_demand(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.offer(demand, lot, world.buyer)

    for headers in (world.grower, world.buyer):
        res = await world.post_offer(headers, demand["id"], lot["id"])
        assert _error(res) == (409, "OFFER_ALREADY_EXISTS")


async def test_offer_race_ends_in_conflict(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both requests pass the lookup; the partial unique index stops the second insert."""
    demand = await world.demand()
    lot = await world.lot()
    await world.offer(demand, lot, world.buyer)

    async def _miss(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(LotOfferRepository, "find_live_pair", _miss)
    res = await world.post_offer(world.grower, demand["id"], lot["id"])

    assert _error(res) == (409, "OFFER_ALREADY_EXISTS")


async def test_confirm_race_ends_in_conflict(world: World) -> None:
    """A lot confirmed behind the caller's back trips the unique index, not a 500."""
    demand = await world.demand()
    other = await world.demand()
    lot = await world.lot()
    card = await world.grade(lot["id"])
    offered = await world.offer(demand, lot)
    world.db.add(
        LotOffer(
            lot_id=uuid.UUID(lot["id"]),
            demand_id=uuid.UUID(other["id"]),
            factory_id=world.factory_id,
            initiated_by="grower",
            status="confirmed",
            weight_kg=Decimal("500"),
            unit_price_vnd_kg=Decimal("12000"),
            grading_card_id=uuid.UUID(card["id"]),
            confirmed_at=NOW,
        )
    )
    await world.db.commit()

    res = await world.act(world.buyer, offered["id"], "confirm")

    assert _error(res) == (409, "LOT_NOT_MATCHING")


async def test_confirmed_offer_needs_card_and_time(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    world.db.add(
        LotOffer(
            lot_id=uuid.UUID(lot["id"]),
            demand_id=uuid.UUID(demand["id"]),
            factory_id=world.factory_id,
            initiated_by="grower",
            status="confirmed",
            weight_kg=Decimal("500"),
            unit_price_vnd_kg=Decimal("12000"),
        )
    )
    with pytest.raises(IntegrityError):
        await world.db.commit()
    await world.db.rollback()


# --- Matching --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"cultivar": "xoai_dai_loan"},
        {"ripeness": None},
        {"ripeness": "soft_ripe"},
        {"harvest_date": "2030-03-21"},
    ],
)
async def test_lot_that_does_not_match_cannot_be_offered(
    world: World, overrides: dict[str, Any]
) -> None:
    demand = await world.demand(accepted_ripeness=["firm"])
    lot = await world.lot(**overrides)

    assert await world.matches(demand) == []
    for headers in (world.grower, world.buyer):
        res = await world.post_offer(headers, demand["id"], lot["id"])
        assert _error(res) == (409, "LOT_NOT_MATCHING")
        assert res.json()["detail"]


async def test_cancelled_or_partly_allocated_lot_does_not_match(world: World) -> None:
    demand = await world.demand()
    cancelled = await world.lot()
    await world.client.post(f"{LOTS}/{cancelled['id']}/cancel", headers=world.grower)
    # A legacy row from the removed partial reservation.
    partial = await world.lot()
    row = await world.db.get(Lot, uuid.UUID(partial["id"]))
    assert row is not None
    row.available_weight_kg = Decimal("100")
    row.status = "partially_allocated"
    await world.db.commit()

    assert await world.matches(demand) == []
    for lot in (cancelled, partial):
        res = await world.post_offer(world.buyer, demand["id"], lot["id"])
        assert _error(res) == (409, "LOT_NOT_MATCHING")


@pytest.mark.parametrize(
    ("max_hours", "window_start", "harvested_at", "matches"),
    [
        # Cut at 07:00 on the 19th, received from 07:00 on the 20th: exactly 24 hours.
        (Decimal("24"), "07:00", "2030-03-19T07:00:00+07:00", True),
        (Decimal("24"), "07:00", "2030-03-19T06:59:00+07:00", False),
        (None, "07:00", "2030-03-15T06:00:00+07:00", True),
        (Decimal("24"), None, "2030-03-15T06:00:00+07:00", True),
        (Decimal("24"), "07:00", None, True),
    ],
)
async def test_harvest_to_receiving_limit(
    world: World,
    clock: Clock,
    max_hours: Decimal | None,
    window_start: str | None,
    harvested_at: str | None,
    matches: bool,
) -> None:
    factory = await world.db.get(Factory, world.factory_id)
    assert factory is not None
    factory.max_harvest_to_receiving_hours = max_hours
    await world.db.commit()
    window = (
        {"window_start": window_start, "window_end": "11:00"} if window_start is not None else {}
    )
    demand = await world.demand(**window)
    clock.now = datetime(2030, 3, 19, 5, 0, tzinfo=UTC)
    harvest_date = harvested_at[:10] if harvested_at else TODAY
    lot = await world.lot(harvest_date=harvest_date, harvested_at=harvested_at)

    assert bool(await world.matches(demand)) is matches
    res = await world.post_offer(world.grower, demand["id"], lot["id"])
    assert res.status_code == (201 if matches else 409), res.text


async def test_quantity_plus_tolerance_limits_confirmation(world: World) -> None:
    demand = await world.demand(quantity_kg=1000, quantity_tolerance_pct=10)
    first = await world.lot(declared_weight_kg=600)
    exact = await world.lot(declared_weight_kg=500)
    over = await world.lot(declared_weight_kg=500.01)
    rival = await world.lot(declared_weight_kg=500)
    for lot in (first, exact, rival):
        await world.grade(lot["id"])
    offers = [await world.offer(demand, lot) for lot in (first, exact, rival)]
    await world.ok(world.buyer, offers[0]["id"], "confirm")

    codes = {item["lot"]["lot_code"] for item in await world.matches(demand)}
    assert codes == {exact["lot_code"], rival["lot_code"]}
    res = await world.post_offer(world.grower, demand["id"], over["id"])
    assert _error(res) == (409, "DEMAND_QUANTITY_EXCEEDED")

    await world.ok(world.buyer, offers[1]["id"], "confirm")
    assert _error(await world.act(world.buyer, offers[2]["id"], "confirm")) == (
        409,
        "DEMAND_QUANTITY_EXCEEDED",
    )
    progress = await world.demand_now(demand)
    assert (progress["confirmed_kg"], progress["remaining_kg"]) == (1100, 0)
    assert await world.matches(demand) == []


async def test_accept_reruns_matching(world: World) -> None:
    demand = await world.demand(quantity_kg=600, quantity_tolerance_pct=0)
    first = await world.lot()
    second = await world.lot()
    await world.grade(first["id"])
    invited = await world.offer(demand, second, world.buyer)
    offered = await world.offer(demand, first)
    await world.ok(world.buyer, offered["id"], "confirm")

    res = await world.act(world.grower, invited["id"], "accept")

    assert _error(res) == (409, "DEMAND_QUANTITY_EXCEEDED")


# --- Quality ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("card", "status", "mentions"),
    [
        ({"brix": 12, "defect": 8}, "pass", []),
        ({"brix": 11.9}, "fail", ["11.9", "12"]),
        ({"defect": 8.5}, "fail", ["8.5", "8"]),
        ({"brix": None}, "awaiting", ["12"]),
        ({"defect": None}, "awaiting", ["8"]),
        # Fail wins over awaiting.
        ({"brix": None, "defect": 20}, "fail", ["20"]),
        (
            {"visual_assessment": {"surface_defect_pct": 9}},
            "fail",
            ["9"],
        ),
        (
            {
                "physical_measurements": [
                    {"metric": "Độ ngọt", "value": 13, "unit": "BRIX"},
                ],
                "visual_assessment": {"surface_defect_pct": 2},
            },
            "pass",
            [],
        ),
        ({"visual_assessment": {"defect_rate_pct": "nan"}}, "awaiting", []),
    ],
)
async def test_quality_against_the_stated_thresholds(
    world: World, card: dict[str, Any], status: str, mentions: list[str]
) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"], **card)

    offered = await world.offer(demand, lot)

    quality = offered["quality"]
    assert quality["status"] == status, quality
    assert bool(quality["reasons"]) is (status != "pass")
    text = " ".join(quality["reasons"])
    for value in mentions:
        assert value in text, text
    [match] = await world.matches(demand)
    assert match["quality"] == quality
    [seen] = await world.offers(world.buyer)
    assert ("confirm" in seen["allowed_actions"]) is (status == "pass")
    confirm = await world.act(world.buyer, offered["id"], "confirm")
    if status == "pass":
        assert confirm.status_code == 200, confirm.text
    else:
        assert _error(confirm) == (409, "QUALITY_NOT_PASSED")


async def test_demand_without_thresholds_only_needs_a_signed_card(world: World) -> None:
    demand = await world.demand(min_brix=None, max_defect_pct=None)
    lot = await world.lot()
    offered = await world.offer(demand, lot)
    assert offered["quality"]["status"] == "awaiting"

    await world.grade(lot["id"], brix=None, defect=None)

    assert (await world.offer_of(offered["id"]))["quality"]["status"] == "pass"


async def test_card_signed_for_another_factory_does_not_count(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    _, _, other_kcs = await world.other_factory()
    await world.grade(lot["id"], other_kcs)

    offered = await world.offer(demand, lot)

    assert offered["quality"]["status"] == "awaiting"
    assert _error(await world.act(world.buyer, offered["id"], "confirm")) == (
        409,
        "QUALITY_NOT_PASSED",
    )


async def test_newest_card_decides_and_low_sample_power_only_warns(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"], brix=5)
    await world.grade(lot["id"], fruits_inspected=10)
    # A draft does not count, whatever it says.
    await world.draft(lot["id"], brix=5)

    offered = await world.offer(demand, lot)

    assert offered["quality"]["status"] == "pass"
    assert len(offered["quality"]["warnings"]) == 1
    assert (await world.ok(world.buyer, offered["id"], "confirm"))["status"] == "confirmed"


# --- Matches list ----------------------------------------------------------------------


async def test_matches_are_ordered_and_scoped(world: World) -> None:
    demand = await world.demand()
    near = await world.other_grower(with_point=True)
    nowhere = await world.other_grower()
    failing = await world.lot(near, ripeness="soft_ripe")
    await world.grade(failing["id"], brix=5)
    far_firm = await world.lot()
    far_firm_2 = await world.lot()
    near_firm = await world.lot(near)
    no_point = await world.lot(nowhere)
    soft = await world.lot(ripeness="soft_ripe")

    found = await world.matches(demand)

    assert [item["lot"]["id"] for item in found] == [
        item["id"] for item in (soft, near_firm, far_firm, far_firm_2, no_point, failing)
    ]
    assert found[-2]["distance_km"] is None
    assert found[1]["distance_km"] == round(haversine_km(10.940, 107.250, *FACTORY_GEO), 1)
    assert found[0]["weight_kg"] == 500
    assert found[0]["offer"] is None
    for headers in (world.kcs, world.admin):
        assert len(await world.matches(demand, headers)) == 6

    mine = await world.matches(demand, world.grower)
    assert [item["lot"]["id"] for item in mine] == [soft["id"], far_firm["id"], far_firm_2["id"]]

    offered = await world.offer(demand, soft)
    [first, *_] = await world.matches(demand, world.grower)
    assert first["offer"] == {"id": offered["id"], "status": "offered"}


async def test_matches_are_capped_at_100(world: World) -> None:
    demand = await world.demand(quantity_kg=100000)
    world.db.add_all(
        [
            Lot(
                lot_code=f"LOT-CAP-{index:03d}",
                public_ulid=f"01CAP{index:021d}",
                draft_id=uuid.uuid4(),
                cultivar="xoai_keo",
                farm_name="Vườn đông lô",
                province="Đồng Nai",
                harvest_date=datetime(2030, 3, 15).date(),
                ripeness="firm",
                declared_weight_kg=Decimal("10"),
                available_weight_kg=Decimal("10"),
                crates_total=1,
            )
            for index in range(101)
        ]
    )
    await world.db.commit()

    found = await world.matches(demand)

    assert len(found) == 100
    assert found[-1]["lot"]["lot_code"] == "LOT-CAP-099"


async def test_matches_for_a_demand_that_is_not_open(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.client.post(f"{DEMANDS}/{demand['id']}/close", headers=world.buyer)

    assert await world.matches(demand) == []
    res = await world.client.get(f"{DEMANDS}/{demand['id']}/matches", headers=world.grower)
    assert _error(res) == (404, "DEMAND_NOT_FOUND")
    for headers in (world.grower, world.buyer):
        res = await world.post_offer(headers, demand["id"], lot["id"])
        assert _error(res) == (409, "DEMAND_NOT_OPEN")


# --- Side effects ----------------------------------------------------------------------


async def test_editing_a_lot_voids_its_live_offers(world: World) -> None:
    first = await world.demand()
    second = await world.demand()
    lot = await world.lot()
    offered = await world.offer(first, lot)
    invited = await world.offer(second, lot, world.buyer)
    url = f"{LOTS}/{lot['id']}"

    notes = await world.client.patch(url, json={"notes": "Gọi trước"}, headers=world.grower)
    assert notes.status_code == 200
    assert len(await world.offers(world.grower, group="open")) == 2

    changed = await world.client.patch(url, json={"crates_total": 21}, headers=world.grower)
    assert changed.status_code == 200, changed.text

    for offer in (offered, invited):
        seen = await world.offer_of(offer["id"])
        assert (seen["status"], seen["closed_reason"]) == ("voided", "lot_changed")
        assert seen["allowed_actions"] == []


async def test_cancelling_a_lot_voids_its_live_offers(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    offered = await world.offer(demand, lot)

    res = await world.client.post(f"{LOTS}/{lot['id']}/cancel", headers=world.grower)

    assert res.status_code == 200
    seen = await world.offer_of(offered["id"])
    assert (seen["status"], seen["closed_reason"]) == ("voided", "lot_cancelled")


async def test_ended_offers_keep_their_reason_when_the_lot_changes(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    offered = await world.offer(demand, lot)
    await world.ok(world.grower, offered["id"], "withdraw")

    await world.client.post(f"{LOTS}/{lot['id']}/cancel", headers=world.grower)

    seen = await world.offer_of(offered["id"])
    assert (seen["status"], seen["closed_reason"]) == ("withdrawn", None)


async def test_confirming_voids_the_lots_other_offers(world: World) -> None:
    demand = await world.demand()
    other = await world.demand()
    third = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    chosen = await world.offer(demand, lot)
    offered = await world.offer(other, lot)
    invited = await world.offer(third, lot, world.buyer)

    await world.ok(world.buyer, chosen["id"], "confirm")

    for offer in (offered, invited):
        seen = await world.offer_of(offer["id"])
        assert (seen["status"], seen["closed_reason"]) == ("voided", "lot_taken")
    assert await world.matches(other) == []
    url = f"{LOTS}/{lot['id']}"
    for res in (
        await world.client.patch(url, json={"crates_total": 10}, headers=world.grower),
        await world.client.post(f"{url}/cancel", headers=world.grower),
    ):
        assert _error(res) == (409, "LOT_ALREADY_ALLOCATED")


@pytest.mark.parametrize(
    "change",
    [
        {"cultivar": "xoai_dai_loan"},
        {"process_type": "dried"},
        {"price_vnd_kg": 13000},
        {"receiving_date": "2030-03-21"},
        {"accepted_ripeness": ["firm"]},
        {"min_brix": 13},
        {"max_defect_pct": None},
    ],
)
async def test_changing_demand_terms_voids_offers_unless_confirmed(
    world: World, change: dict[str, Any]
) -> None:
    demand = await world.demand()
    lot = await world.lot()
    invited = await world.offer(demand, lot, world.buyer)
    url = f"{DEMANDS}/{demand['id']}"

    res = await world.client.patch(url, json=change, headers=world.buyer)

    assert res.status_code == 200, res.text
    seen = await world.offer_of(invited["id"])
    assert (seen["status"], seen["closed_reason"]) == ("voided", "demand_changed")

    confirmed_demand = await world.demand()
    confirmed_lot = await world.lot()
    await world.grade(confirmed_lot["id"])
    offered = await world.offer(confirmed_demand, confirmed_lot)
    await world.ok(world.buyer, offered["id"], "confirm")
    refused = await world.client.patch(
        f"{DEMANDS}/{confirmed_demand['id']}", json=change, headers=world.buyer
    )
    assert _error(refused) == (409, "DEMAND_HAS_CONFIRMED_LOTS")


async def test_other_demand_edits_keep_offers(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    offered = await world.offer(demand, lot)

    res = await world.client.patch(
        f"{DEMANDS}/{demand['id']}",
        json={
            "notes": "Cổng 2",
            "quantity_kg": 3000,
            "quantity_tolerance_pct": 5,
            "respond_by": "2030-03-18T17:00:00+07:00",
            "window_start": "07:00",
            "window_end": "11:00",
            # Resent unchanged, in another order.
            "price_vnd_kg": 12000,
            "accepted_ripeness": ["soft_ripe", "firm"],
            "min_brix": 12.0,
        },
        headers=world.buyer,
    )

    assert res.status_code == 200, res.text
    assert (await world.offer_of(offered["id"]))["status"] == "offered"


async def test_quantity_cannot_drop_below_confirmed(world: World) -> None:
    demand = await world.demand(quantity_kg=1000, quantity_tolerance_pct=10)
    lot = await world.lot(declared_weight_kg=1050)
    await world.grade(lot["id"])
    offered = await world.offer(demand, lot)
    await world.ok(world.buyer, offered["id"], "confirm")
    url = f"{DEMANDS}/{demand['id']}"

    for change in ({"quantity_kg": 900}, {"quantity_tolerance_pct": 4}):
        res = await world.client.patch(url, json=change, headers=world.buyer)
        assert _error(res) == (409, "QUANTITY_BELOW_CONFIRMED")
    fits = await world.client.patch(url, json={"quantity_kg": 955}, headers=world.buyer)
    assert fits.status_code == 200, fits.text
    assert (fits.json()["confirmed_kg"], fits.json()["remaining_kg"]) == (1050, 0)


@pytest.mark.parametrize("action", ["close", "cancel"])
async def test_ending_a_demand_voids_live_offers(world: World, action: str) -> None:
    demand = await world.demand()
    offered = await world.offer(demand, await world.lot())
    invited = await world.offer(demand, await world.lot(), world.buyer)

    res = await world.client.post(f"{DEMANDS}/{demand['id']}/{action}", headers=world.buyer)

    assert res.status_code == 200, res.text
    for offer in (offered, invited):
        seen = await world.offer_of(offer["id"])
        assert (seen["status"], seen["closed_reason"]) == ("voided", "demand_closed")


async def test_demand_with_confirmed_lots_can_close_but_not_cancel(world: World) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    confirmed = await world.offer(demand, lot)
    await world.ok(world.buyer, confirmed["id"], "confirm")
    live = await world.offer(demand, await world.lot())
    url = f"{DEMANDS}/{demand['id']}"

    refused = await world.client.post(f"{url}/cancel", headers=world.buyer)
    assert _error(refused) == (409, "DEMAND_HAS_CONFIRMED_LOTS")
    assert (await world.offer_of(live["id"]))["status"] == "offered"

    closed = await world.client.post(f"{url}/close", headers=world.buyer)
    assert closed.status_code == 200
    assert closed.json()["confirmed_kg"] == 500
    assert (await world.offer_of(live["id"]))["closed_reason"] == "demand_closed"
    assert (await world.offer_of(confirmed["id"]))["status"] == "confirmed"


# --- Expiry and listing ----------------------------------------------------------------


async def test_respond_by_expires_invites_but_not_offers(world: World, clock: Clock) -> None:
    demand = await world.demand(respond_by="2030-03-15T11:00:00+07:00")
    lot = await world.lot()
    await world.grade(lot["id"])
    invited = await world.offer(demand, await world.lot(), world.buyer)
    offered = await world.offer(demand, lot)
    late = await world.lot()

    clock.now = datetime(2030, 3, 15, 4, 0, tzinfo=UTC)

    for headers in (world.grower, world.buyer):
        seen = {o["id"]: o for o in await world.offers(headers)}
        assert seen[invited["id"]]["status"] == "expired"
        assert seen[invited["id"]]["allowed_actions"] == []
        assert seen[offered["id"]]["status"] == "offered"
    assert [o["id"] for o in await world.offers(world.grower, group="open")] == [offered["id"]]
    assert [o["id"] for o in await world.offers(world.grower, group="closed")] == [invited["id"]]
    for headers, action in (
        (world.grower, "accept"),
        (world.grower, "decline"),
        (world.buyer, "withdraw"),
    ):
        assert _error(await world.act(headers, invited["id"], action)) == (
            409,
            "OFFER_NOT_ACTIONABLE",
        )
    for headers in (world.grower, world.buyer):
        res = await world.post_offer(headers, demand["id"], late["id"])
        assert _error(res) == (409, "DEMAND_NOT_OPEN")
    assert await world.matches(demand) == []

    # The deadline is the growers'; the factory may still confirm.
    assert (await world.ok(world.buyer, offered["id"], "confirm"))["status"] == "confirmed"


async def test_offered_expires_after_the_receiving_date(world: World, clock: Clock) -> None:
    demand = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    offered = await world.offer(demand, lot)

    # Still the receiving day in Vietnam.
    clock.now = datetime(2030, 3, 20, 16, 59, tzinfo=UTC)
    assert (await world.offer_of(offered["id"]))["status"] == "offered"
    # 00:00 the next day in Vietnam, while UTC is still on the 20th.
    clock.now = datetime(2030, 3, 20, 17, 0, tzinfo=UTC)

    seen = await world.offer_of(offered["id"])
    assert (seen["status"], seen["allowed_actions"]) == ("expired", [])
    assert await world.offers(world.buyer, group="open") == []
    assert [o["id"] for o in await world.offers(world.buyer, group="closed")] == [offered["id"]]
    for headers, action in (
        (world.buyer, "confirm"),
        (world.buyer, "decline"),
        (world.grower, "withdraw"),
    ):
        assert _error(await world.act(headers, offered["id"], action)) == (
            409,
            "OFFER_NOT_ACTIONABLE",
        )


async def test_list_groups_filters_and_pagination(world: World) -> None:
    demand = await world.demand()
    other = await world.demand()
    lot = await world.lot()
    await world.grade(lot["id"])
    confirmed = await world.offer(demand, lot)
    declined = await world.offer(demand, await world.lot())
    live = await world.offer(other, await world.lot())
    await world.ok(world.buyer, confirmed["id"], "confirm")
    await world.ok(world.buyer, declined["id"], "decline")

    async def ids(**params: Any) -> list[str]:
        return [item["id"] for item in await world.offers(world.buyer, **params)]

    assert await ids() == [live["id"], declined["id"], confirmed["id"]]
    assert await ids(group="open") == [live["id"]]
    assert await ids(group="confirmed") == [confirmed["id"]]
    assert await ids(group="closed") == [declined["id"]]
    assert await ids(demand_id=demand["id"]) == [declined["id"], confirmed["id"]]
    page = await world.client.get(OFFERS, headers=world.buyer, params={"page": 2, "page_size": 2})
    body = page.json()
    assert (body["total"], body["page"], body["page_size"]) == (3, 2, 2)
    assert [item["id"] for item in body["items"]] == [confirmed["id"]]
    for params in ({"group": "expired"}, {"page": 0}, {"page_size": 101}):
        res = await world.client.get(OFFERS, headers=world.buyer, params=params)
        assert res.status_code == 422


@contextmanager
def _count_statements(db: AsyncSession) -> Iterator[list[str]]:
    statements: list[str] = []
    engine = db.get_bind()

    def _record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _record)


async def test_lists_do_not_query_per_row(world: World) -> None:
    demand = await world.demand(quantity_kg=100000)

    async def add_row() -> None:
        headers = await world.other_grower(with_point=True)
        lot = await world.lot(headers)
        await world.grade(lot["id"])
        await world.offer(demand, lot, headers)

    async def measure() -> tuple[int, int]:
        # An empty identity map, as a real request has.
        world.db.expunge_all()
        with _count_statements(world.db) as offers:
            await world.offers(world.buyer)
        world.db.expunge_all()
        with _count_statements(world.db) as matches:
            await world.matches(demand)
        return len(offers), len(matches)

    await add_row()
    one = await measure()
    for _ in range(3):
        await add_row()

    assert await measure() == one


# --- KCS cards belong to a factory -----------------------------------------------------


async def test_card_takes_the_authors_factory(world: World) -> None:
    lot = await world.lot()

    draft = await world.draft(lot["id"])
    assert draft.status_code == 201, draft.text
    assert draft.json()["factory_id"] == str(world.factory_id)
    assert draft.json()["factory_name"] == "Xưởng Puree Long Khánh"

    grower_draft = await world.draft(lot["id"], world.grower, factory_id=str(world.factory_id))
    assert grower_draft.status_code == 201, grower_draft.text
    assert (grower_draft.json()["factory_id"], grower_draft.json()["factory_name"]) == (None, None)

    admin_draft = await world.draft(lot["id"], world.admin)
    assert admin_draft.json()["factory_id"] is None
    chosen = await world.draft(lot["id"], world.admin, factory_id=str(world.factory_id))
    assert chosen.json()["factory_id"] == str(world.factory_id)
    unknown = await world.draft(lot["id"], world.admin, factory_id=str(uuid.uuid4()))
    assert _error(unknown) == (404, "FACTORY_NOT_FOUND")

    detail = await world.lot_now(lot)
    assert detail["latest_grading_card"]["factory_name"] == "Xưởng Puree Long Khánh"
    listed = (await world.client.get(LOTS, headers=world.grower)).json()["items"][0]
    assert listed["latest_grading_card"]["factory_id"] == str(world.factory_id)


async def test_kcs_with_several_factories_must_choose(world: World) -> None:
    second = await _factory(world.db, world.org_id, name="Xưởng thứ hai")
    org_kcs = await _login(world.client, world.db, UserRole.FACTORY_KCS, org_id=world.org_id)
    foreign, _, _ = await world.other_factory()
    loose = await _login(world.client, world.db, UserRole.FACTORY_KCS)
    lot = await world.lot()

    assert _error(await world.draft(lot["id"], org_kcs)) == (400, "FACTORY_REQUIRED")
    res = await world.draft(lot["id"], org_kcs, factory_id=str(foreign))
    assert _error(res) == (404, "FACTORY_NOT_FOUND")
    res = await world.draft(lot["id"], world.kcs, factory_id=str(second))
    assert _error(res) == (404, "FACTORY_NOT_FOUND")
    assert _error(await world.draft(lot["id"], loose)) == (403, "FACTORY_SCOPE_MISSING")
    chosen = await world.draft(lot["id"], org_kcs, factory_id=str(second))
    assert chosen.json()["factory_id"] == str(second)
    assert (await world.sign(lot["id"], 1, org_kcs)).status_code == 200


async def test_signing_is_limited_to_own_factories(world: World) -> None:
    lot = await world.lot()
    _, _, other_kcs = await world.other_factory()
    await world.draft(lot["id"])

    assert _error(await world.sign(lot["id"], 1, other_kcs)) == (403, "CARD_FACTORY_FORBIDDEN")
    assert (await world.sign(lot["id"], 1)).status_code == 200


async def test_old_draft_without_factory_takes_the_signers(world: World) -> None:
    lot = await world.lot()
    await world.draft(lot["id"], world.admin)
    await _factory(world.db, world.org_id, name="Xưởng thứ hai")
    org_kcs = await _login(world.client, world.db, UserRole.FACTORY_KCS, org_id=world.org_id)

    # Nothing says which of the two factories this old draft was for.
    assert _error(await world.sign(lot["id"], 1, org_kcs)) == (400, "FACTORY_REQUIRED")
    signed = await world.sign(lot["id"], 1)

    assert signed.status_code == 200, signed.text
    assert signed.json()["factory_id"] == str(world.factory_id)
    assert signed.json()["factory_name"] == "Xưởng Puree Long Khánh"


async def test_signing_supersedes_the_same_factory_only(world: World) -> None:
    lot = await world.lot()
    other_factory, _, other_kcs = await world.other_factory()
    await world.grade(lot["id"])
    await world.grade(lot["id"], other_kcs)
    await world.grade(lot["id"])

    cards = (await world.lot_now(lot))["grading_cards"]

    assert {c["revision"]: (c["factory_id"], c["status"]) for c in cards} == {
        1: (str(world.factory_id), "superseded"),
        2: (str(other_factory), "signed"),
        3: (str(world.factory_id), "signed"),
    }


async def test_signed_digest_covers_the_factory(world: World) -> None:
    lot = await world.lot()
    signed = await world.grade(lot["id"])

    result = await world.db.execute(
        select(GradingCardRevision).where(GradingCardRevision.id == uuid.UUID(signed["id"]))
    )
    card = result.scalar_one()
    assert card.signed_at is not None

    def digest() -> str:
        assert card.signed_at is not None
        return compute_card_sha256(
            lot_code=lot["lot_code"],
            card=card,
            reviewer_name="KCS Lan",
            signed_at=card.signed_at.replace(tzinfo=UTC),
        )

    assert digest() == signed["card_sha256"]
    card.factory_id = uuid.uuid4()
    assert digest() != signed["card_sha256"]
