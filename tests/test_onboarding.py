"""Tests for role-specific Domain 1 Identity onboarding flows."""

from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import MemberRole, OrgStatus, OrgType, UserRole
from src.models.identity import Factory, Organization
from src.services.auth_service import AuthService


async def _login_token(
    client: AsyncClient, email: str, password: str = "StrongPassword123!"
) -> str:
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200
    return str(res.json()["access_token"])


async def test_grower_onboarding_create_and_update_flow(client: AsyncClient) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "vua-xl@uglyfruit.vn",
            "password": "StrongPassword123!",
            "full_name": "Chú Ba Xuân Lộc",
            "phone": "0909123456",
            "role": "grower",
        },
    )
    assert reg.status_code == 201
    token = await _login_token(client, "vua-xl@uglyfruit.vn")
    headers = {"Authorization": f"Bearer {token}"}

    status_before = await client.get("/api/v1/onboarding/status", headers=headers)
    assert status_before.status_code == 200
    assert status_before.json()["onboarding_completed"] is False
    assert status_before.json()["required_flow"] == "grower_collection_point"

    # Grower cannot invoke factory onboarding
    wrong_flow = await client.post(
        "/api/v1/onboarding/factory",
        headers=headers,
        json={
            "org_name": "Fake Factory",
            "province": "Bình Dương",
            "factory_name": "Fake",
            "geo_lat": 10.9,
            "geo_lng": 106.7,
            "process_types": ["puree"],
            "accepted_cultivars": ["xoai_keo"],
        },
    )
    assert wrong_flow.status_code == 403

    payload = {
        "user_phone": "0909123456",
        "org_name": "HTX Xoài Xuân Hưng",
        "org_type": "cooperative",
        "tax_code": "3603123456",
        "province": "Đồng Nai",
        "commune": "Xuân Hưng",
        "point_name": "Vựa Ba Xuân Hưng",
        "point_type": "htx",
        "district": "Xuân Lộc",
        "geo_lat": 10.8921,
        "geo_lng": 107.4712,
        "truck_2t_accessible": None,
        "narrow_alley_flag": False,
        "feeder_transfer_required": True,
        "estimated_feeder_cost_vnd": 150000,
    }
    created = await client.post("/api/v1/onboarding/grower", headers=headers, json=payload)
    assert created.status_code == 201
    data = created.json()
    assert data["onboarding_completed"] is True
    assert data["organization"]["org_type"] == "cooperative"
    assert data["organization"]["status"] == "pending_verification"
    assert data["collection_point"]["truck_2t_accessible"] is None
    assert data["collection_point"]["feeder_transfer_required"] is True
    assert data["membership"]["member_role"] == "owner"
    assert data["membership"]["scoped_collection_point_id"] == data["collection_point"]["id"]

    # Updating existing onboarding returns 200 and preserves IDs
    payload["point_name"] = "Vựa Ba Xuân Hưng (Đã khảo sát)"
    payload["truck_2t_accessible"] = True
    updated = await client.post("/api/v1/onboarding/grower", headers=headers, json=payload)
    assert updated.status_code == 200
    assert updated.json()["collection_point"]["id"] == data["collection_point"]["id"]
    assert updated.json()["collection_point"]["truck_2t_accessible"] is True


async def test_factory_onboarding_keeps_max_hours_nullable(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "buyer-bd@uglyfruit.vn",
            "password": "StrongPassword123!",
            "full_name": "Trần Thu Mua",
            "role": "factory_buyer",
        },
    )
    token = await _login_token(client, "buyer-bd@uglyfruit.vn")
    headers = {"Authorization": f"Bearer {token}"}

    res = await client.post(
        "/api/v1/onboarding/factory",
        headers=headers,
        json={
            "org_name": "Công ty Puree Nam Bộ",
            "province": "Bình Dương",
            "commune": "Dĩ An",
            "factory_name": "Xưởng Dĩ An 1",
            "geo_lat": 10.9035,
            "geo_lng": 106.7662,
            "process_types": ["puree", "juice"],
            "accepted_cultivars": ["xoai_keo", "xoai_dai_loan"],
            "receiving_windows": [
                {"day_range": "T2-T6", "start": "07:00", "end": "11:30", "note": "Ca sáng"}
            ],
            "crate_exchange_supported": None,
            "accepts_per_lot_receiving": None,
            # max_harvest_to_receiving_hours intentionally omitted!
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["onboarding_completed"] is True
    assert body["factory"]["max_harvest_to_receiving_hours"] is None
    assert body["factory"]["crate_exchange_supported"] is None
    assert body["factory"]["accepts_per_lot_receiving"] is None
    assert body["membership"]["member_role"] == "buyer"
    assert body["membership"]["scoped_factory_id"] == body["factory"]["id"]


async def test_kcs_profile_onboarding_and_carrier_route_removed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    org = Organization(
        org_code="ORG-FAC-TEST1",
        name="Nhà Máy Chế Biến Test",
        org_type=OrgType.FACTORY.value,
        province="Bình Dương",
        commune="Dĩ An",
        is_verified=True,
        status=OrgStatus.ACTIVE.value,
    )
    db_session.add(org)
    await db_session.flush()

    factory = Factory(
        organization_id=org.id,
        factory_code="FAC-BD-TEST1",
        name="Xưởng Puree Test",
        province="Bình Dương",
        commune="Dĩ An",
        geo_lat=Decimal("10.903500"),
        geo_lng=Decimal("106.766200"),
        process_types=["puree"],
        accepted_cultivars=["xoai_keo"],
        receiving_windows=[],
        is_active=True,
    )
    db_session.add(factory)
    await db_session.commit()

    auth_service = AuthService(db_session)
    await auth_service.create_user(
        email="kcs-scope@uglyfruit.supply",
        password="StrongPassword123!",
        full_name="Kiểm định KCS",
        role=UserRole.FACTORY_KCS,
        organization_id=org.id,
        member_role=MemberRole.KCS_LEAD,
        scoped_factory_id=factory.id,
        mark_onboarded=False,
    )

    token = await _login_token(client, "kcs-scope@uglyfruit.supply")
    headers = {"Authorization": f"Bearer {token}"}

    # Deferred carrier onboarding endpoint must be completely removed
    removed_res = await client.post("/api/v1/onboarding/carrier", headers=headers, json={})
    assert removed_res.status_code == 404

    status_res = await client.get("/api/v1/onboarding/status", headers=headers)
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["required_flow"] == "profile_only"
    assert status_body["onboarding_completed"] is False
    assert status_body["membership"]["scoped_factory_id"] == str(factory.id)
    assert "carrier" not in status_body
    assert "vehicles" not in status_body

    prof = await client.post(
        "/api/v1/onboarding/profile",
        headers=headers,
        json={"full_name": "KCS Ca Sáng", "phone": "0903000399"},
    )
    assert prof.status_code == 200
    prof_body = prof.json()
    assert prof_body["onboarding_completed"] is True
    assert prof_body["user"]["full_name"] == "KCS Ca Sáng"
    assert prof_body["user"]["phone"] == "0903000399"
