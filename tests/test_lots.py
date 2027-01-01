"""Tests for Lots lifecycle, RBAC, idempotent draft_id, grading revisions, and reservation."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import Cultivar, UserRole
from src.core.exceptions import ConflictError
from src.schemas.lot import GradingCardDraftCreate, GradingCardSignRequest, LotCreate
from src.services.auth_service import AuthService
from src.services.lot_service import LotService


def _sample_lot_payload(draft_id: uuid.UUID | None = None) -> dict[str, object]:
    return {
        "draft_id": str(draft_id or uuid.uuid4()),
        "cultivar": "xoai_keo",
        "farm_name": "HTX Xoài Sạch Xuân Lộc",
        "province": "Đồng Nai",
        "harvest_date": "2026-12-26",
        "declared_weight_kg": 850.50,
        "crates_total": 42,
        "notes": "Thu hoạch sáng sớm, vận chuyển xe lạnh.",
    }


async def _auth_headers(
    client: AsyncClient, db_session: AsyncSession, role: UserRole
) -> dict[str, str]:
    email = f"{role.value}-{uuid.uuid4().hex[:8]}@uglyfruit.vn"
    password = "StrongPassword123!"
    auth_service = AuthService(db_session)
    await auth_service.create_user(
        email=email,
        password=password,
        full_name=f"Test {role.value}",
        role=role,
        mark_onboarded=True,
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    token = str(login.json()["access_token"])
    return {"Authorization": f"Bearer {token}"}


async def test_create_lot_and_idempotent_replay(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    grower_headers = await _auth_headers(client, db_session, UserRole.GROWER)
    draft_id = uuid.uuid4()
    payload = _sample_lot_payload(draft_id)

    # Unauthenticated reads & writes fail 401 (no public PII leak)
    unauth_list = await client.get("/api/v1/lots")
    assert unauth_list.status_code == 401

    unauth = await client.post("/api/v1/lots", json=payload)
    assert unauth.status_code == 401

    first = await client.post("/api/v1/lots", json=payload, headers=grower_headers)
    assert first.status_code == 201
    lot = first.json()
    assert lot["lot_code"] == "LOT-DN-20261226-001"
    assert len(lot["public_ulid"]) == 26
    assert lot["draft_id"] == str(draft_id)
    assert lot["created_by_user_id"] is not None
    assert lot["declared_weight_kg"] == 850.5
    assert lot["available_weight_kg"] == 850.5
    assert lot["status"] == "awaiting_qa"
    assert lot["latest_grading_card"] is None

    replay = await client.post("/api/v1/lots", json=payload, headers=grower_headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == lot["id"]
    assert replay.json()["lot_code"] == lot["lot_code"]
    assert replay.json()["public_ulid"] == lot["public_ulid"]

    # Owning grower reads their own lot
    list_res = await client.get(
        "/api/v1/lots",
        params={"cultivar": "xoai_keo", "search": "Xuân Lộc", "page": 1, "page_size": 10},
        headers=grower_headers,
    )
    assert list_res.status_code == 200
    page = list_res.json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == lot["id"]

    # Second grower cannot see HTX A's lot (list isolated + detail 403)
    other_grower_headers = await _auth_headers(client, db_session, UserRole.GROWER)
    other_list = await client.get("/api/v1/lots", headers=other_grower_headers)
    assert other_list.status_code == 200
    assert other_list.json()["total"] == 0
    other_detail = await client.get(f"/api/v1/lots/{lot['id']}", headers=other_grower_headers)
    assert other_detail.status_code == 403
    assert other_detail.json()["code"] == "LOT_ACCESS_FORBIDDEN"

    # Factory buyer sees HTX A's real lot
    buyer_headers = await _auth_headers(client, db_session, UserRole.FACTORY_BUYER)
    buyer_list = await client.get("/api/v1/lots", headers=buyer_headers)
    assert buyer_list.status_code == 200
    assert buyer_list.json()["total"] == 1

    missing_res = await client.get(f"/api/v1/lots/{uuid.uuid4()}", headers=buyer_headers)
    assert missing_res.status_code == 404
    assert missing_res.json()["code"] == "LOT_NOT_FOUND"


async def test_grading_card_draft_sign_immutability_and_supersede(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    grower_headers = await _auth_headers(client, db_session, UserRole.GROWER)
    qa_headers = await _auth_headers(client, db_session, UserRole.FACTORY_KCS)

    lot_res = await client.post("/api/v1/lots", json=_sample_lot_payload(), headers=grower_headers)
    assert lot_res.status_code == 201
    lot_id = lot_res.json()["id"]

    draft_payload = {
        "crates_sampled": 3,
        "fruits_inspected": 30,
        "visual_assessment": {"defect_rate_pct": 14.2, "source_type": "ai_vision"},
        "physical_measurements": [
            {
                "metric": "brix",
                "value": 13.8,
                "unit": "°Brix",
                "source_type": "instrument",
                "device_id": "REF-ATAGO-01",
                "sample_count": 10,
            }
        ],
        "factory_spec_evaluation": [
            {"line": "Puree", "status": "eligible", "reason": "Brix >= 12.5"},
            {"line": "Sấy dẻo", "status": "awaiting_measurement", "reason": "Chờ đo độ cứng"},
        ],
    }

    # Grower cannot create grading card drafts (403 Forbidden)
    forbidden_draft = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards",
        json=draft_payload,
        headers=grower_headers,
    )
    assert forbidden_draft.status_code == 403
    # Growers may draft, but a draft carrying a suitability verdict is KCS-only.
    assert forbidden_draft.json()["code"] == "GROWER_CANNOT_EVALUATE"

    # crates_total = 42 -> min crates = max(3, ceil(4.2)) = 5; fruits < 48 => low_sample_power=True
    draft_v1_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards",
        json=draft_payload,
        headers=qa_headers,
    )
    assert draft_v1_res.status_code == 201
    card_v1 = draft_v1_res.json()
    assert card_v1["revision"] == 1
    assert card_v1["status"] == "draft"
    assert card_v1["low_sample_power"] is True
    assert card_v1["card_sha256"] is None

    # Grower cannot sign grading cards (403 Forbidden)
    forbidden_sign = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/1/sign",
        json={"reviewer_name": "Unauthorized Grower"},
        headers=grower_headers,
    )
    assert forbidden_sign.status_code == 403

    sign_v1_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/1/sign",
        json={"reviewer_name": "Trần Minh QA"},
        headers=qa_headers,
    )
    assert sign_v1_res.status_code == 200
    signed_v1 = sign_v1_res.json()
    assert signed_v1["status"] == "signed"
    assert signed_v1["reviewer_name"] == "Trần Minh QA"
    assert signed_v1["signed_at"] is not None
    assert len(signed_v1["card_sha256"]) == 64

    # Re-signing an immutable revision returns 409 Conflict
    resign_v1 = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/1/sign",
        json={"reviewer_name": "Another QA"},
        headers=qa_headers,
    )
    assert resign_v1.status_code == 409
    assert resign_v1.json()["code"] == "GRADING_CARD_ALREADY_SIGNED"

    # Second revision meets thresholds (crates_sampled=5, fruits_inspected=60)
    draft_v2_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards",
        json={
            "crates_sampled": 5,
            "fruits_inspected": 60,
            "visual_assessment": {"defect_rate_pct": 12.0, "source_type": "qa"},
            "physical_measurements": [
                {"metric": "brix", "value": 14.1, "unit": "°Brix", "source_type": "instrument"},
                {"metric": "firmness", "value": 3.4, "unit": "kgf", "source_type": "instrument"},
            ],
            "factory_spec_evaluation": [
                {"line": "Puree", "status": "eligible", "reason": "Đạt chuẩn"},
                {"line": "Sấy dẻo", "status": "eligible", "reason": "Độ cứng đạt chuẩn"},
            ],
        },
        headers=qa_headers,
    )
    assert draft_v2_res.status_code == 201
    assert draft_v2_res.json()["revision"] == 2
    assert draft_v2_res.json()["low_sample_power"] is False

    sign_v2_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/2/sign",
        json={"reviewer_name": "Trần Minh QA"},
        headers=qa_headers,
    )
    assert sign_v2_res.status_code == 200
    signed_v2 = sign_v2_res.json()
    assert signed_v2["status"] == "signed"
    assert signed_v2["card_sha256"] != signed_v1["card_sha256"]

    detail_res = await client.get(f"/api/v1/lots/{lot_id}", headers=qa_headers)
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["status"] == "graded"
    assert len(detail["grading_cards"]) == 2
    revisions = {item["revision"]: item["status"] for item in detail["grading_cards"]}
    assert revisions == {1: "superseded", 2: "signed"}
    assert detail["latest_grading_card"]["revision"] == 2


async def test_reserve_lot_weight_service_and_http_rbac(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    grower_headers = await _auth_headers(client, db_session, UserRole.GROWER)
    buyer_headers = await _auth_headers(client, db_session, UserRole.FACTORY_BUYER)

    lot_res = await client.post("/api/v1/lots", json=_sample_lot_payload(), headers=grower_headers)
    assert lot_res.status_code == 201
    lot_id_str = lot_res.json()["id"]
    lot_id = uuid.UUID(lot_id_str)

    # Unauthenticated -> 401
    unauth = await client.post(f"/api/v1/lots/{lot_id_str}/reserve", json={"weight_kg": 100})
    assert unauth.status_code == 401

    # Grower role forbidden -> 403
    forbidden = await client.post(
        f"/api/v1/lots/{lot_id_str}/reserve",
        json={"weight_kg": 100},
        headers=grower_headers,
    )
    assert forbidden.status_code == 403

    # Buyer reserves via HTTP endpoint
    http_reserve = await client.post(
        f"/api/v1/lots/{lot_id_str}/reserve",
        json={"weight_kg": 300.50},
        headers=buyer_headers,
    )
    assert http_reserve.status_code == 200
    assert http_reserve.json()["available_weight_kg"] == 550.0
    assert http_reserve.json()["status"] == "partially_allocated"

    # Over-reservation returns 409 Conflict
    over = await client.post(
        f"/api/v1/lots/{lot_id_str}/reserve",
        json={"weight_kg": 600.0},
        headers=buyer_headers,
    )
    assert over.status_code == 409
    assert over.json()["code"] == "INSUFFICIENT_AVAILABLE_WEIGHT"

    # Service-level check for full allocation and conflict
    lot_service = LotService(db_session)
    with pytest.raises(ConflictError) as exc_info:
        await lot_service.reserve_lot_weight(lot_id, Decimal("600.00"))
    assert exc_info.value.code == "INSUFFICIENT_AVAILABLE_WEIGHT"

    full = await lot_service.reserve_lot_weight(lot_id, Decimal("550.00"))
    assert full.available_weight_kg == Decimal("0.00")
    assert full.status == "fully_allocated"


async def test_same_session_create_draft_and_sign(db_session: AsyncSession) -> None:
    lot_service = LotService(db_session)
    lot, created = await lot_service.create_lot(
        LotCreate(
            draft_id=uuid.uuid4(),
            cultivar=Cultivar.XOAI_KEO,
            farm_name="HTX Đồng Nai",
            province="Đồng Nai",
            harvest_date=date(2026, 12, 26),
            declared_weight_kg=Decimal("500.00"),
            crates_total=25,
        ),
    )
    assert created is True

    draft = await lot_service.create_grading_card_draft(
        lot.id,
        GradingCardDraftCreate(crates_sampled=3, fruits_inspected=50),
    )
    assert draft.revision == 1
    assert draft.low_sample_power is False

    signed = await lot_service.sign_grading_card(
        lot.id,
        1,
        GradingCardSignRequest(reviewer_name="Same Session QA"),
    )
    assert signed.status == "signed"
    assert signed.card_sha256 is not None


# 10:00 on 2030-03-15 in Vietnam.
NOW = datetime(2030, 3, 15, 3, 0, tzinfo=UTC)


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.utils.clock.now", lambda: NOW)


def _cut_payload(harvest_date: str, **extra: object) -> dict[str, object]:
    return {**_sample_lot_payload(), "harvest_date": harvest_date, **extra}


async def test_lot_ripeness_and_cut_time_round_trip(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    buyer = await _auth_headers(client, db_session, UserRole.FACTORY_BUYER)
    payload = _cut_payload("2030-03-15", ripeness="firm", harvested_at="2030-03-15T06:30:00+07:00")
    cut = datetime(2030, 3, 14, 23, 30, tzinfo=UTC)

    created = await client.post("/api/v1/lots", json=payload, headers=grower)
    assert created.status_code == 201, created.text
    lot_id = created.json()["id"]
    replay = await client.post("/api/v1/lots", json=payload, headers=grower)
    assert replay.status_code == 200
    listed = await client.get("/api/v1/lots", headers=grower)
    detail = await client.get(f"/api/v1/lots/{lot_id}", headers=grower)
    reserved = await client.post(
        f"/api/v1/lots/{lot_id}/reserve", json={"weight_kg": 10}, headers=buyer
    )

    for body in (
        created.json(),
        replay.json(),
        listed.json()["items"][0],
        detail.json(),
        reserved.json(),
    ):
        assert body["ripeness"] == "firm"
        returned = datetime.fromisoformat(body["harvested_at"])
        assert returned.tzinfo is not None
        assert returned == cut


async def test_lot_new_fields_are_optional(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)

    for payload in (
        _cut_payload("2030-03-10"),
        _cut_payload("2030-04-01", ripeness="soft_ripe"),
        _cut_payload("2030-04-01", ripeness=None, harvested_at=None),
    ):
        res = await client.post("/api/v1/lots", json=payload, headers=grower)
        assert res.status_code == 201, res.text
        assert res.json()["harvested_at"] is None
        assert res.json()["ripeness"] == payload.get("ripeness")


@pytest.mark.parametrize(
    "extra",
    [
        {"ripeness": "green"},
        {"harvested_at": "2030-03-15T06:30:00"},
        {"harvested_at": "2030-03-15"},
        {"harvested_at": "9999-12-31T23:00:00+00:00"},
        {"harvested_at": "0001-01-01T00:00:00+07:00"},
    ],
)
async def test_lot_new_field_shape_failures_are_422(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen_now: None,
    extra: dict[str, object],
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)

    res = await client.post(
        "/api/v1/lots", json=_cut_payload("2030-03-15", **extra), headers=grower
    )

    assert res.status_code == 422, res.text


@pytest.mark.parametrize(
    ("harvest_date", "harvested_at", "code"),
    [
        # 00:30 on the 15th in Vietnam is still the 14th in UTC.
        ("2030-03-15", "2030-03-14T17:30:00Z", None),
        ("2030-03-14", "2030-03-14T17:30:00Z", "HARVESTED_AT_DATE_MISMATCH"),
        ("2030-03-14", "2030-03-14T23:59:59+07:00", None),
        ("2030-03-15", "2030-03-14T23:59:59+07:00", "HARVESTED_AT_DATE_MISMATCH"),
        # The sender's offset does not decide the local date.
        ("2030-03-15", "2030-03-14T12:30:00-05:00", None),
        # Five minutes of clock drift are allowed, no more.
        ("2030-03-15", "2030-03-15T10:05:00+07:00", None),
        ("2030-03-15", "2030-03-15T10:05:01+07:00", "HARVESTED_AT_IN_FUTURE"),
        ("2030-03-16", "2030-03-16T06:00:00+07:00", "HARVESTED_AT_IN_FUTURE"),
    ],
)
async def test_lot_cut_time_rules(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen_now: None,
    harvest_date: str,
    harvested_at: str,
    code: str | None,
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)

    res = await client.post(
        "/api/v1/lots",
        json=_cut_payload(harvest_date, harvested_at=harvested_at),
        headers=grower,
    )

    if code is None:
        assert res.status_code == 201, res.text
        returned = datetime.fromisoformat(res.json()["harvested_at"])
        assert returned == datetime.fromisoformat(harvested_at)
    else:
        assert res.status_code == 400, res.text
        assert res.json()["code"] == code


DRAFT_CARD: dict[str, object] = {
    "crates_sampled": 5,
    "fruits_inspected": 50,
    "visual_assessment": {"defect_rate_pct": 8},
}


async def _lot(client: AsyncClient, headers: dict[str, str], **extra: object) -> str:
    res = await client.post(
        "/api/v1/lots", json=_cut_payload("2030-03-15", **extra), headers=headers
    )
    assert res.status_code == 201, res.text
    return f"/api/v1/lots/{res.json()['id']}"


async def _sign(client: AsyncClient, url: str, kcs: dict[str, str], revision: int = 1) -> int:
    res = await client.post(
        f"{url}/grading-cards/{revision}/sign", json={"reviewer_name": "KCS Lan"}, headers=kcs
    )
    return res.status_code


async def test_patch_lot_updates_fields_and_available_weight(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    url = await _lot(client, grower, ripeness="firm")

    res = await client.patch(
        url,
        json={
            "declared_weight_kg": 900,
            "crates_total": 45,
            "ripeness": "soft_ripe",
            "harvested_at": "2030-03-15T06:30:00+07:00",
            "notes": None,
        },
        headers=grower,
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["declared_weight_kg"], body["available_weight_kg"]) == (900, 900)
    assert (body["crates_total"], body["ripeness"], body["notes"]) == (45, "soft_ripe", None)
    assert body["farm_name"] == "HTX Xoài Sạch Xuân Lộc"


async def test_patch_lot_validates_merged_cut_time_and_shape(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    url = await _lot(client, grower, harvested_at="2030-03-15T06:30:00+07:00")

    moved = await client.patch(url, json={"harvest_date": "2030-03-20"}, headers=grower)
    assert (moved.status_code, moved.json()["code"]) == (400, "HARVESTED_AT_DATE_MISMATCH")
    for bad in ({"cultivar": None}, {"declared_weight_kg": 0}, {"crates_total": 5001}):
        assert (await client.patch(url, json=bad, headers=grower)).status_code == 422
    postponed = await client.patch(
        url, json={"harvest_date": "2030-03-20", "harvested_at": None}, headers=grower
    )
    assert postponed.status_code == 200, postponed.text
    assert postponed.json()["harvested_at"] is None


async def test_editing_approved_lot_requires_new_review(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    kcs = await _auth_headers(client, db_session, UserRole.FACTORY_KCS)
    url = await _lot(client, grower, harvested_at="2030-03-15T06:30:00+07:00")
    for _ in range(2):
        assert (
            await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=kcs)
        ).status_code == 201
    assert await _sign(client, url, kcs) == 200

    # Notes, or resending the same values, do not void the approval.
    same = await client.patch(
        url,
        json={
            "notes": "Gọi trước khi tới",
            "declared_weight_kg": 850.5,
            "harvested_at": "2030-03-14T23:30:00Z",
        },
        headers=grower,
    )
    assert same.json()["status"] == "graded", same.text

    changed = await client.patch(url, json={"declared_weight_kg": 700}, headers=grower)
    body = changed.json()
    assert (body["status"], body["latest_grading_card"]) == ("awaiting_qa", None)
    assert [card["status"] for card in body["grading_cards"]] == ["superseded", "superseded"]
    # The unsigned draft described the old lot, so it can no longer approve it.
    assert await _sign(client, url, kcs, revision=2) == 409


async def test_cancel_lot_blocks_further_work_and_hides_it_from_buyers(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    kcs = await _auth_headers(client, db_session, UserRole.FACTORY_KCS)
    buyer = await _auth_headers(client, db_session, UserRole.FACTORY_BUYER)
    url = await _lot(client, grower)
    await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=kcs)

    assert (await client.post(f"{url}/cancel", headers=buyer)).status_code == 403
    cancelled = await client.post(f"{url}/cancel", headers=grower)
    assert (cancelled.status_code, cancelled.json()["status"]) == (200, "cancelled")

    for res in (
        await client.post(f"{url}/cancel", headers=grower),
        await client.patch(url, json={"crates_total": 10}, headers=grower),
        await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=kcs),
        await client.post(f"{url}/reserve", json={"weight_kg": 10}, headers=buyer),
    ):
        assert (res.status_code, res.json()["code"]) == (409, "LOT_NOT_ACTIVE")
    assert await _sign(client, url, kcs) == 409
    assert (await client.get("/api/v1/lots", headers=buyer)).json()["total"] == 0
    assert (await client.get("/api/v1/lots", headers=grower)).json()["total"] == 1


async def test_reserved_lot_cannot_be_changed_and_stays_reserved_when_signed(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    kcs = await _auth_headers(client, db_session, UserRole.FACTORY_KCS)
    buyer = await _auth_headers(client, db_session, UserRole.FACTORY_BUYER)
    url = await _lot(client, grower)
    await client.post(f"{url}/reserve", json={"weight_kg": 10}, headers=buyer)

    for res in (
        await client.patch(url, json={"declared_weight_kg": 900}, headers=grower),
        await client.post(f"{url}/cancel", headers=grower),
    ):
        assert (res.status_code, res.json()["code"]) == (409, "LOT_ALREADY_ALLOCATED")

    await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=kcs)
    assert await _sign(client, url, kcs) == 200
    assert (await client.get(url, headers=grower)).json()["status"] == "partially_allocated"


async def test_other_growers_cannot_touch_a_lot(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    owner = await _auth_headers(client, db_session, UserRole.GROWER)
    other = await _auth_headers(client, db_session, UserRole.GROWER)
    url = await _lot(client, owner)

    for res in (
        await client.patch(url, json={"crates_total": 10}, headers=other),
        await client.post(f"{url}/cancel", headers=other),
        await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=other),
    ):
        assert (res.status_code, res.json()["code"]) == (403, "LOT_ACCESS_FORBIDDEN")


async def test_grower_drafts_card_and_only_kcs_approves(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    kcs = await _auth_headers(client, db_session, UserRole.FACTORY_KCS)
    url = await _lot(client, grower)

    too_many = await client.post(
        f"{url}/grading-cards", json={**DRAFT_CARD, "crates_sampled": 43}, headers=grower
    )
    assert (too_many.status_code, too_many.json()["code"]) == (400, "CRATES_SAMPLED_EXCEEDS_TOTAL")
    draft = await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=grower)
    assert (draft.status_code, draft.json()["drafted_by_role"]) == (201, "grower")
    assert await _sign(client, url, grower) == 403
    assert (await client.get(url, headers=grower)).json()["status"] == "awaiting_qa"

    # The grower's own figures never become a KCS approval; KCS records its own card.
    refused = await client.post(
        f"{url}/grading-cards/1/sign", json={"reviewer_name": "KCS Lan"}, headers=kcs
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "GROWER_DRAFT_NOT_SIGNABLE")
    own = await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=kcs)
    assert own.status_code == 201
    assert await _sign(client, url, kcs, revision=2) == 200
    late = await client.post(f"{url}/grading-cards", json=DRAFT_CARD, headers=grower)
    assert (late.status_code, late.json()["code"]) == (409, "LOT_NOT_AWAITING_QA")


async def test_grower_draft_sources_are_labelled_by_the_server(
    client: AsyncClient, db_session: AsyncSession, frozen_now: None
) -> None:
    grower = await _auth_headers(client, db_session, UserRole.GROWER)
    url = await _lot(client, grower)
    claimed = {
        **DRAFT_CARD,
        "visual_assessment": {"source_type": "qa", "defect_rate_pct": 1},
        "physical_measurements": [
            {"metric": "brix", "value": 14, "unit": "Bx", "source_type": "instrument"}
        ],
    }

    card = (await client.post(f"{url}/grading-cards", json=claimed, headers=grower)).json()

    assert card["visual_assessment"]["source_type"] == "grower"
    assert [m["source_type"] for m in card["physical_measurements"]] == ["grower"]
