"""Tests for factory demands: scoping, grower visibility, validation, states and PATCH."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import MemberRole, OrgStatus, OrgType, UserRole
from src.models.demand import FactoryDemand
from src.models.identity import Factory, Organization
from src.services.auth_service import AuthService

DEMANDS = "/api/v1/demands"
PASSWORD = "StrongPassword123!"
# 10:00 on 2030-03-15 in Vietnam. All dates below are relative to this frozen instant.
NOW = datetime(2030, 3, 15, 3, 0, tzinfo=UTC)
TODAY = "2030-03-15"


@dataclass
class Clock:
    now: datetime = NOW


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    frozen = Clock()
    monkeypatch.setattr("src.utils.clock.now", lambda: frozen.now)
    return frozen


async def _org(db_session: AsyncSession) -> uuid.UUID:
    org = Organization(
        org_code=f"ORG-{uuid.uuid4().hex[:10].upper()}",
        name="Nhà máy thử nghiệm",
        org_type=OrgType.FACTORY.value,
        province="Đồng Nai",
        status=OrgStatus.ACTIVE.value,
    )
    db_session.add(org)
    await db_session.commit()
    return org.id


async def _factory(
    db_session: AsyncSession,
    org_id: uuid.UUID,
    *,
    cultivars: list[str] | None = None,
    process_types: list[str] | None = None,
) -> uuid.UUID:
    factory = Factory(
        organization_id=org_id,
        factory_code=f"FAC-DN-{uuid.uuid4().hex[:8].upper()}",
        name="Xưởng Puree Long Khánh",
        province="Đồng Nai",
        geo_lat=Decimal("10.930000"),
        geo_lng=Decimal("107.240000"),
        process_types=process_types or ["puree", "dried"],
        accepted_cultivars=cultivars or ["xoai_keo", "xoai_dai_loan"],
        receiving_windows=[],
        contact_name="Người Liên Hệ Bí Mật",
        contact_phone="0900000999",
    )
    db_session.add(factory)
    await db_session.commit()
    return factory.id


async def _login(
    client: AsyncClient,
    db_session: AsyncSession,
    role: UserRole,
    *,
    org_id: uuid.UUID | None = None,
    factory_id: uuid.UUID | None = None,
    member_role: MemberRole | None = None,
) -> dict[str, str]:
    email = f"{role.value}-{uuid.uuid4().hex[:8]}@uglyfruit.vn"
    await AuthService(db_session).create_user(
        email=email,
        password=PASSWORD,
        full_name=f"Test {role.value}",
        role=role,
        organization_id=org_id,
        scoped_factory_id=factory_id,
        member_role=member_role,
        mark_onboarded=True,
    )
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@dataclass
class World:
    """One factory with its buyer, plus a grower and an admin."""

    org_id: uuid.UUID
    factory_id: uuid.UUID
    buyer: dict[str, str]
    grower: dict[str, str]
    admin: dict[str, str]


@pytest.fixture
async def world(client: AsyncClient, db_session: AsyncSession) -> World:
    org_id = await _org(db_session)
    factory_id = await _factory(db_session, org_id)
    return World(
        org_id=org_id,
        factory_id=factory_id,
        buyer=await _login(
            client, db_session, UserRole.FACTORY_BUYER, org_id=org_id, factory_id=factory_id
        ),
        grower=await _login(client, db_session, UserRole.GROWER),
        admin=await _login(client, db_session, UserRole.ADMIN),
    )


def _payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "cultivar": "xoai_keo",
        "process_type": "puree",
        "quantity_kg": 2000,
        "receiving_date": "2030-03-20",
        "price_vnd_kg": 12000,
        "accepted_ripeness": ["firm"],
    }
    body.update(overrides)
    return body


async def _create(client: AsyncClient, headers: dict[str, str], **overrides: Any) -> dict[str, Any]:
    res = await client.post(DEMANDS, json=_payload(**overrides), headers=headers)
    assert res.status_code == 201, res.text
    body: dict[str, Any] = res.json()
    return body


async def _ids(client: AsyncClient, headers: dict[str, str], **params: Any) -> list[str]:
    res = await client.get(DEMANDS, headers=headers, params=params)
    assert res.status_code == 200, res.text
    return [item["id"] for item in res.json()["items"]]


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None, value
    return parsed


async def test_create_returns_full_demand_read(client: AsyncClient, world: World) -> None:
    body = await _create(
        client,
        world.buyer,
        quantity_kg=1500.5,
        window_start="07:00",
        window_end="11:30:00",
        respond_by="2030-03-18T17:00:00+07:00",
        min_brix=12.5,
        max_defect_pct=8,
        notes="  Giao tại cổng số 2  ",
    )

    assert body["demand_code"] == "DM-DN-20300320-001"
    assert body["factory_id"] == str(world.factory_id)
    assert body["factory_name"] == "Xưởng Puree Long Khánh"
    assert body["factory_code"].startswith("FAC-DN-")
    assert body["factory_province"] == "Đồng Nai"
    assert body["created_by_user_id"] is not None
    assert body["cultivar"] == "xoai_keo"
    assert body["process_type"] == "puree"
    assert body["quantity_kg"] == 1500.5
    assert body["quantity_tolerance_pct"] == 10
    assert body["receiving_date"] == "2030-03-20"
    assert body["window_start"] == "07:00:00"
    assert body["window_end"] == "11:30:00"
    assert body["price_vnd_kg"] == 12000
    assert _instant(body["respond_by"]) == datetime(2030, 3, 18, 10, 0, tzinfo=UTC)
    assert body["accepted_ripeness"] == ["firm"]
    assert body["min_brix"] == 12.5
    assert body["max_defect_pct"] == 8
    assert body["notes"] == "Giao tại cổng số 2"
    assert body["status"] == "open"
    assert (body["confirmed_kg"], body["remaining_kg"]) == (0, 1500.5)
    assert _instant(body["created_at"])
    assert _instant(body["updated_at"])
    assert "contact_name" not in body and "contact_phone" not in body
    assert "0900000999" not in str(body)

    second = await _create(client, world.buyer)
    assert second["demand_code"] == "DM-DN-20300320-002"
    assert second["window_start"] is None
    assert second["respond_by"] is None
    assert second["min_brix"] is None
    assert second["max_defect_pct"] is None

    fetched = await client.get(f"{DEMANDS}/{body['id']}", headers=world.buyer)
    assert fetched.status_code == 200
    assert fetched.json() == body


async def test_demand_code_collision_is_retried(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    # Occupy the suffix that counting by prefix would hand out next.
    db_session.add(
        FactoryDemand(
            demand_code="DM-DN-20300320-002",
            factory_id=world.factory_id,
            cultivar="xoai_keo",
            process_type="puree",
            quantity_kg=Decimal("100"),
            quantity_tolerance_pct=Decimal("10"),
            receiving_date=datetime(2030, 3, 20).date(),
            price_vnd_kg=Decimal("1000"),
            accepted_ripeness=["firm"],
            status="open",
        )
    )
    await db_session.commit()

    body = await _create(client, world.buyer)

    assert body["demand_code"].startswith("DM-DN-20300320-002-")


async def test_roles(client: AsyncClient, db_session: AsyncSession, world: World) -> None:
    demand = await _create(client, world.buyer)
    url = f"{DEMANDS}/{demand['id']}"
    kcs = await _login(
        client,
        db_session,
        UserRole.FACTORY_KCS,
        org_id=world.org_id,
        factory_id=world.factory_id,
    )

    assert (await client.get(DEMANDS)).status_code == 401
    assert (await client.get(url)).status_code == 401
    assert (await client.post(DEMANDS, json=_payload())).status_code == 401

    assert await _ids(client, kcs) == [demand["id"]]
    assert (await client.get(url, headers=kcs)).status_code == 200

    for headers in (kcs, world.grower):
        for res in (
            await client.post(DEMANDS, json=_payload(), headers=headers),
            await client.patch(url, json={"notes": "x"}, headers=headers),
            await client.post(f"{url}/close", headers=headers),
            await client.post(f"{url}/cancel", headers=headers),
        ):
            assert res.status_code == 403
            assert res.json()["code"] == "INSUFFICIENT_ROLE"


async def test_other_factory_demand_is_not_found(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    demand = await _create(client, world.buyer)
    url = f"{DEMANDS}/{demand['id']}"
    other_org = await _org(db_session)
    other_factory = await _factory(db_session, other_org)
    buyer = await _login(
        client, db_session, UserRole.FACTORY_BUYER, org_id=other_org, factory_id=other_factory
    )
    kcs = await _login(client, db_session, UserRole.FACTORY_KCS, org_id=other_org)

    assert await _ids(client, buyer) == []
    for res in (
        await client.get(url, headers=buyer),
        await client.get(url, headers=kcs),
        await client.patch(url, json={"notes": "x"}, headers=buyer),
        await client.post(f"{url}/close", headers=buyer),
        await client.post(f"{url}/cancel", headers=buyer),
        await client.get(f"{DEMANDS}/{uuid.uuid4()}", headers=world.buyer),
    ):
        assert res.status_code == 404
        assert res.json()["code"] == "DEMAND_NOT_FOUND"

    foreign = await client.post(
        DEMANDS, json=_payload(factory_id=str(world.factory_id)), headers=buyer
    )
    assert foreign.status_code == 404
    assert foreign.json()["code"] == "FACTORY_NOT_FOUND"

    untouched = await client.get(url, headers=world.buyer)
    assert untouched.json() == demand


async def test_organisation_scope_and_scoped_member(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    second_factory = await _factory(db_session, world.org_id)
    org_buyer = await _login(client, db_session, UserRole.FACTORY_BUYER, org_id=world.org_id)

    ambiguous = await client.post(DEMANDS, json=_payload(), headers=org_buyer)
    assert ambiguous.status_code == 400
    assert ambiguous.json()["code"] == "FACTORY_REQUIRED"

    first = await _create(client, org_buyer, factory_id=str(world.factory_id))
    second = await _create(client, org_buyer, factory_id=str(second_factory))

    assert set(await _ids(client, org_buyer)) == {first["id"], second["id"]}
    # world.buyer is scoped to the first factory only.
    assert await _ids(client, world.buyer) == [first["id"]]
    hidden = await client.get(f"{DEMANDS}/{second['id']}", headers=world.buyer)
    assert hidden.status_code == 404
    refused = await client.post(
        DEMANDS, json=_payload(factory_id=str(second_factory)), headers=world.buyer
    )
    assert refused.status_code == 404


async def test_unscoped_buyer_with_one_factory_gets_it_by_default(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    org_buyer = await _login(client, db_session, UserRole.FACTORY_BUYER, org_id=world.org_id)

    body = await _create(client, org_buyer)

    assert body["factory_id"] == str(world.factory_id)


async def test_buyer_without_factory_is_forbidden(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    demand = await _create(client, world.buyer)
    empty_org = await _org(db_session)
    no_org = await _login(client, db_session, UserRole.FACTORY_BUYER)
    no_factory = await _login(client, db_session, UserRole.FACTORY_BUYER, org_id=empty_org)

    for headers in (no_org, no_factory):
        for res in (
            await client.get(DEMANDS, headers=headers),
            await client.get(f"{DEMANDS}/{demand['id']}", headers=headers),
            await client.post(DEMANDS, json=_payload(), headers=headers),
            await client.post(f"{DEMANDS}/{demand['id']}/close", headers=headers),
        ):
            assert res.status_code == 403
            assert res.json()["code"] == "FACTORY_SCOPE_MISSING"


async def test_admin_needs_factory_id_and_sees_everything(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    missing = await client.post(DEMANDS, json=_payload(), headers=world.admin)
    assert missing.status_code == 400
    assert missing.json()["code"] == "FACTORY_REQUIRED"

    unknown = await client.post(
        DEMANDS, json=_payload(factory_id=str(uuid.uuid4())), headers=world.admin
    )
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "FACTORY_NOT_FOUND"

    other_org = await _org(db_session)
    other_factory = await _factory(db_session, other_org)
    mine = await _create(client, world.buyer)
    theirs = await _create(client, world.admin, factory_id=str(other_factory))

    assert set(await _ids(client, world.admin)) == {mine["id"], theirs["id"]}
    patched = await client.patch(
        f"{DEMANDS}/{mine['id']}", json={"notes": "admin"}, headers=world.admin
    )
    assert patched.status_code == 200
    closed = await client.post(f"{DEMANDS}/{theirs['id']}/close", headers=world.admin)
    assert closed.status_code == 200


async def test_grower_sees_only_open_current_demands(
    client: AsyncClient, world: World, clock: Clock
) -> None:
    later = await _create(client, world.buyer, receiving_date="2030-03-25")
    today = await _create(client, world.buyer, receiving_date=TODAY)
    closed = await _create(client, world.buyer)
    cancelled = await _create(client, world.buyer)
    expiring = await _create(client, world.buyer, respond_by="2030-03-15T11:00:00+07:00")
    past = await _create(client, world.buyer, receiving_date=TODAY)
    await client.post(f"{DEMANDS}/{closed['id']}/close", headers=world.buyer)
    await client.post(f"{DEMANDS}/{cancelled['id']}/cancel", headers=world.buyer)

    # Ordered by receiving date ascending.
    visible = await _ids(client, world.grower)
    assert visible[-1] == later["id"]
    assert set(visible) == {later["id"], today["id"], expiring["id"], past["id"]}
    assert visible.index(expiring["id"]) > visible.index(today["id"])
    assert await _ids(client, world.grower, status="closed") == []
    assert await _ids(client, world.grower, status="cancelled") == []
    seen = await client.get(f"{DEMANDS}/{expiring['id']}", headers=world.grower)
    assert seen.status_code == 200
    assert "0900000999" not in seen.text and "contact_" not in seen.text

    # 00:30 the next day in Vietnam, while UTC is still on the 15th.
    clock.now = datetime(2030, 3, 15, 17, 30, tzinfo=UTC)

    assert await _ids(client, world.grower) == [later["id"]]
    for demand in (today, past, closed, cancelled, expiring):
        res = await client.get(f"{DEMANDS}/{demand['id']}", headers=world.grower)
        assert res.status_code == 404
        assert res.json()["code"] == "DEMAND_NOT_FOUND"
    # The owner still sees all of them.
    assert len(await _ids(client, world.buyer)) == 6


async def test_respond_by_passes_at_its_exact_instant(
    client: AsyncClient, world: World, clock: Clock
) -> None:
    demand = await _create(client, world.buyer, respond_by="2030-03-15T11:00:00+07:00")

    clock.now = datetime(2030, 3, 15, 3, 59, 59, tzinfo=UTC)
    assert await _ids(client, world.grower) == [demand["id"]]
    clock.now = datetime(2030, 3, 15, 4, 0, tzinfo=UTC)
    assert await _ids(client, world.grower) == []


async def test_list_filters_ordering_and_pagination(client: AsyncClient, world: World) -> None:
    first = await _create(client, world.buyer, receiving_date="2030-03-25")
    second = await _create(
        client, world.buyer, cultivar="xoai_dai_loan", receiving_date="2030-03-18"
    )
    third = await _create(client, world.buyer, receiving_date="2030-03-21")
    await client.post(f"{DEMANDS}/{first['id']}/close", headers=world.buyer)

    assert await _ids(client, world.buyer) == [third["id"], second["id"], first["id"]]
    assert await _ids(client, world.grower) == [second["id"], third["id"]]
    assert await _ids(client, world.buyer, status="closed") == [first["id"]]
    assert await _ids(client, world.buyer, cultivar="xoai_dai_loan") == [second["id"]]

    page = await client.get(DEMANDS, headers=world.buyer, params={"page": 2, "page_size": 2})
    assert page.status_code == 200
    assert page.json()["total"] == 3
    assert page.json()["page"] == 2
    assert page.json()["page_size"] == 2
    assert [item["id"] for item in page.json()["items"]] == [first["id"]]

    for params in ({"status": "draft"}, {"page": 0}, {"page_size": 101}):
        res = await client.get(DEMANDS, headers=world.buyer, params=params)
        assert res.status_code == 422


@pytest.mark.parametrize(
    "overrides",
    [
        {"cultivar": "xoai_cat"},
        {"process_type": "canned"},
        {"quantity_kg": 0},
        {"quantity_kg": 100_000_000},
        {"quantity_kg": 10.001},
        {"quantity_tolerance_pct": -1},
        {"quantity_tolerance_pct": 50.01},
        {"quantity_tolerance_pct": None},
        {"price_vnd_kg": 0},
        {"price_vnd_kg": 12000.5},
        {"price_vnd_kg": None},
        {"window_start": "07:00+07:00", "window_end": "11:00+07:00"},
        {"respond_by": "2030-03-18T17:00:00"},
        {"accepted_ripeness": []},
        {"accepted_ripeness": ["firm", "firm"]},
        {"accepted_ripeness": ["green"]},
        {"min_brix": -0.1},
        {"min_brix": 40.1},
        {"max_defect_pct": 100.1},
        {"notes": "x" * 1001},
    ],
)
async def test_shape_failures_are_422(
    client: AsyncClient, world: World, overrides: dict[str, Any]
) -> None:
    res = await client.post(DEMANDS, json=_payload(**overrides), headers=world.buyer)

    assert res.status_code == 422, res.text
    assert res.json()["code"] == "VALIDATION_ERROR"


async def test_price_is_required(client: AsyncClient, world: World) -> None:
    body = _payload()
    del body["price_vnd_kg"]

    res = await client.post(DEMANDS, json=body, headers=world.buyer)

    assert res.status_code == 422


async def test_boundary_values_are_accepted(client: AsyncClient, world: World) -> None:
    body = await _create(
        client,
        world.buyer,
        quantity_tolerance_pct=0,
        accepted_ripeness=["soft_ripe", "firm"],
        min_brix=0,
        max_defect_pct=100,
        receiving_date=TODAY,
        respond_by="2030-03-15T23:59:59+07:00",
    )

    assert body["quantity_tolerance_pct"] == 0
    assert body["min_brix"] == 0
    assert body["max_defect_pct"] == 100


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"receiving_date": "2030-03-14"}, "RECEIVING_DATE_IN_PAST"),
        ({"window_start": "07:00"}, "RECEIVING_WINDOW_INVALID"),
        ({"window_end": "11:00"}, "RECEIVING_WINDOW_INVALID"),
        ({"window_start": "11:00", "window_end": "11:00"}, "RECEIVING_WINDOW_INVALID"),
        ({"window_start": "11:00", "window_end": "07:00"}, "RECEIVING_WINDOW_INVALID"),
        ({"respond_by": "2030-03-15T10:00:00+07:00"}, "RESPOND_BY_IN_PAST"),
        ({"respond_by": "2030-03-21T00:00:00+07:00"}, "RESPOND_BY_AFTER_RECEIVING_DATE"),
        ({"respond_by": "2030-03-20T17:00:00Z"}, "RESPOND_BY_AFTER_RECEIVING_DATE"),
    ],
)
async def test_business_rule_failures_are_400(
    client: AsyncClient, world: World, overrides: dict[str, Any], code: str
) -> None:
    res = await client.post(DEMANDS, json=_payload(**overrides), headers=world.buyer)

    assert res.status_code == 400, res.text
    assert res.json()["code"] == code


async def test_cultivar_and_process_must_match_factory(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    org_id = await _org(db_session)
    await _factory(db_session, org_id, cultivars=["xoai_keo"], process_types=["puree"])
    buyer = await _login(client, db_session, UserRole.FACTORY_BUYER, org_id=org_id)

    cultivar = await client.post(DEMANDS, json=_payload(cultivar="xoai_dai_loan"), headers=buyer)
    assert cultivar.status_code == 400
    assert cultivar.json()["code"] == "CULTIVAR_NOT_ACCEPTED"

    process = await client.post(DEMANDS, json=_payload(process_type="juice"), headers=buyer)
    assert process.status_code == 400
    assert process.json()["code"] == "PROCESS_TYPE_NOT_ACCEPTED"

    demand = await _create(client, buyer)
    for change, code in (
        ({"cultivar": "xoai_dai_loan"}, "CULTIVAR_NOT_ACCEPTED"),
        ({"process_type": "juice"}, "PROCESS_TYPE_NOT_ACCEPTED"),
    ):
        res = await client.patch(f"{DEMANDS}/{demand['id']}", json=change, headers=buyer)
        assert res.status_code == 400
        assert res.json()["code"] == code


async def test_patch_is_partial_and_explicit_null_clears(client: AsyncClient, world: World) -> None:
    demand = await _create(
        client,
        world.buyer,
        window_start="07:00",
        window_end="11:00",
        respond_by="2030-03-18T17:00:00+07:00",
        min_brix=12,
        max_defect_pct=5,
        notes="Ghi chú",
        quantity_tolerance_pct=15,
    )
    url = f"{DEMANDS}/{demand['id']}"

    partial = await client.patch(url, json={"quantity_kg": 3000}, headers=world.buyer)
    assert partial.status_code == 200, partial.text
    expected = {
        **demand,
        "quantity_kg": 3000,
        "remaining_kg": 3000,
        "updated_at": partial.json()["updated_at"],
    }
    assert partial.json() == expected

    cleared = await client.patch(
        url,
        json={
            "window_start": None,
            "window_end": None,
            "respond_by": None,
            "min_brix": None,
            "max_defect_pct": None,
            "notes": None,
        },
        headers=world.buyer,
    )
    assert cleared.status_code == 200, cleared.text
    body = cleared.json()
    for name in (
        "window_start",
        "window_end",
        "respond_by",
        "min_brix",
        "max_defect_pct",
        "notes",
    ):
        assert body[name] is None, name
    assert body["quantity_kg"] == 3000
    assert body["quantity_tolerance_pct"] == 15
    assert (await client.get(url, headers=world.buyer)).json() == body

    empty = await client.patch(url, json={}, headers=world.buyer)
    assert empty.status_code == 200
    assert empty.json() == body


@pytest.mark.parametrize(
    "field",
    [
        "cultivar",
        "process_type",
        "quantity_kg",
        "quantity_tolerance_pct",
        "receiving_date",
        "price_vnd_kg",
        "accepted_ripeness",
    ],
)
async def test_patch_null_on_required_field_is_422(
    client: AsyncClient, world: World, field: str
) -> None:
    demand = await _create(client, world.buyer)

    res = await client.patch(f"{DEMANDS}/{demand['id']}", json={field: None}, headers=world.buyer)

    assert res.status_code == 422
    assert res.json()["code"] == "VALIDATION_ERROR"


async def test_patch_revalidates_the_merged_result(client: AsyncClient, world: World) -> None:
    demand = await _create(
        client,
        world.buyer,
        window_start="07:00",
        window_end="11:00",
        respond_by="2030-03-18T17:00:00+07:00",
    )
    url = f"{DEMANDS}/{demand['id']}"

    for change, code in (
        ({"window_start": None}, "RECEIVING_WINDOW_INVALID"),
        ({"window_start": "12:00"}, "RECEIVING_WINDOW_INVALID"),
        ({"receiving_date": "2030-03-17"}, "RESPOND_BY_AFTER_RECEIVING_DATE"),
        ({"receiving_date": "2030-03-14", "respond_by": None}, "RECEIVING_DATE_IN_PAST"),
        ({"respond_by": "2030-03-14T17:00:00+07:00"}, "RESPOND_BY_IN_PAST"),
    ):
        res = await client.patch(url, json=change, headers=world.buyer)
        assert res.status_code == 400, res.text
        assert res.json()["code"] == code

    assert (await client.get(url, headers=world.buyer)).json() == demand


async def test_patch_past_receiving_date_only_checked_when_changed(
    client: AsyncClient, world: World, clock: Clock
) -> None:
    demand = await _create(client, world.buyer, receiving_date=TODAY)
    url = f"{DEMANDS}/{demand['id']}"
    clock.now = datetime(2030, 3, 17, 3, 0, tzinfo=UTC)

    for change in ({"notes": "muộn"}, {"receiving_date": TODAY, "quantity_kg": 10}):
        res = await client.patch(url, json=change, headers=world.buyer)
        assert res.status_code == 200, res.text

    stale = await client.patch(url, json={"receiving_date": "2030-03-16"}, headers=world.buyer)
    assert stale.status_code == 400
    assert stale.json()["code"] == "RECEIVING_DATE_IN_PAST"


async def test_patch_passed_respond_by_only_checked_when_changed(
    client: AsyncClient, world: World, clock: Clock
) -> None:
    deadline = "2030-03-16T17:00:00+07:00"
    demand = await _create(client, world.buyer, respond_by=deadline)
    url = f"{DEMANDS}/{demand['id']}"
    clock.now = datetime(2030, 3, 17, 3, 0, tzinfo=UTC)

    for change in ({"notes": "muộn"}, {"respond_by": deadline, "quantity_kg": 10}):
        res = await client.patch(url, json=change, headers=world.buyer)
        assert res.status_code == 200, res.text

    stale = await client.patch(
        url, json={"respond_by": "2030-03-17T09:00:00+07:00"}, headers=world.buyer
    )
    assert stale.status_code == 400
    assert stale.json()["code"] == "RESPOND_BY_IN_PAST"


async def test_patch_cannot_change_factory_or_status(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    other = await _factory(db_session, world.org_id)
    demand = await _create(client, world.buyer)

    res = await client.patch(
        f"{DEMANDS}/{demand['id']}",
        json={"factory_id": str(other), "status": "closed"},
        headers=world.admin,
    )

    assert res.status_code == 200
    assert res.json()["factory_id"] == str(world.factory_id)
    assert res.json()["status"] == "open"


@pytest.mark.parametrize(
    ("action", "status"),
    [("close", "closed"), ("cancel", "cancelled")],
)
async def test_state_changes_are_final(
    client: AsyncClient, world: World, action: str, status: str
) -> None:
    demand = await _create(client, world.buyer)
    url = f"{DEMANDS}/{demand['id']}"

    done = await client.post(f"{url}/{action}", headers=world.buyer)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == status

    for res in (
        await client.patch(url, json={"notes": "x"}, headers=world.buyer),
        await client.post(f"{url}/close", headers=world.buyer),
        await client.post(f"{url}/cancel", headers=world.admin),
    ):
        assert res.status_code == 409
        assert res.json()["code"] == "DEMAND_NOT_OPEN"

    assert (await client.get(url, headers=world.buyer)).json()["status"] == status


async def test_factory_options_follow_scope_and_skip_inactive(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    options = f"{DEMANDS}/factory-options"
    second = await _factory(db_session, world.org_id)
    inactive = await _factory(db_session, world.org_id)
    outside = await _factory(db_session, await _org(db_session))
    factory = await db_session.get(Factory, inactive)
    assert factory is not None
    factory.is_active = False
    await db_session.commit()
    manager = await _login(client, db_session, UserRole.FACTORY_BUYER, org_id=world.org_id)

    async def ids(headers: dict[str, str]) -> set[str]:
        res = await client.get(options, headers=headers)
        assert res.status_code == 200, res.text
        assert "contact_phone" not in res.text
        return {item["id"] for item in res.json()}

    assert await ids(world.buyer) == {str(world.factory_id)}
    assert await ids(manager) == {str(world.factory_id), str(second)}
    assert await ids(world.admin) == {str(world.factory_id), str(second), str(outside)}
    assert (await client.get(options, headers=world.grower)).status_code == 403

    chosen = await client.post(DEMANDS, json=_payload(factory_id=str(second)), headers=manager)
    assert chosen.status_code == 201, chosen.text
    refused = await client.post(
        DEMANDS, json=_payload(factory_id=str(inactive)), headers=world.admin
    )
    assert (refused.status_code, refused.json()["code"]) == (404, "FACTORY_NOT_FOUND")


async def test_demand_reports_expiry(client: AsyncClient, world: World, clock: Clock) -> None:
    created = await client.post(
        DEMANDS,
        json=_payload(receiving_date="2030-03-17", respond_by="2030-03-16T10:00:00+07:00"),
        headers=world.buyer,
    )
    assert created.json()["is_expired"] is False, created.text
    url = f"{DEMANDS}/{created.json()['id']}"

    clock.now = datetime(2030, 3, 16, 3, 0, tzinfo=UTC)
    assert (await client.get(url, headers=world.buyer)).json()["is_expired"] is True
    extended = await client.patch(url, json={"respond_by": None}, headers=world.buyer)
    assert extended.json()["is_expired"] is False
    clock.now = datetime(2030, 3, 17, 17, 0, tzinfo=UTC)
    assert (await client.get(url, headers=world.buyer)).json()["is_expired"] is True
    closed = await client.post(f"{url}/close", headers=world.buyer)
    assert closed.json()["is_expired"] is False


async def test_kcs_reads_factory_options_but_cannot_post(
    client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    second_factory = await _factory(db_session, world.org_id)
    other_org = await _org(db_session)
    await _factory(db_session, other_org)
    scoped = await _login(
        client, db_session, UserRole.FACTORY_KCS, org_id=world.org_id, factory_id=world.factory_id
    )
    org_wide = await _login(client, db_session, UserRole.FACTORY_KCS, org_id=world.org_id)
    url = f"{DEMANDS}/factory-options"

    mine = await client.get(url, headers=scoped)
    assert mine.status_code == 200, mine.text
    assert mine.json() == (await client.get(url, headers=world.buyer)).json()
    assert [item["id"] for item in mine.json()] == [str(world.factory_id)]
    both = await client.get(url, headers=org_wide)
    assert {item["id"] for item in both.json()} == {str(world.factory_id), str(second_factory)}

    refused = await client.get(url, headers=world.grower)
    assert (refused.status_code, refused.json()["code"]) == (403, "INSUFFICIENT_ROLE")
    posted = await client.post(DEMANDS, json=_payload(), headers=scoped)
    assert (posted.status_code, posted.json()["code"]) == (403, "INSUFFICIENT_ROLE")
