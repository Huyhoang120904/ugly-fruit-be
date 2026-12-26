"""Tests for Lots lifecycle, idempotent draft_id, grading revisions, and stock reservation."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import ConflictError
from src.lots.constants import Cultivar
from src.lots.schemas import GradingCardDraftCreate, GradingCardSignRequest, LotCreate
from src.lots.service import (
    create_grading_card_draft,
    create_lot,
    reserve_lot_weight,
    sign_grading_card,
)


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


async def test_create_lot_and_idempotent_replay(client: AsyncClient) -> None:
    draft_id = uuid.uuid4()
    payload = _sample_lot_payload(draft_id)

    first = await client.post("/api/v1/lots", json=payload)
    assert first.status_code == 201
    lot = first.json()
    assert lot["lot_code"] == "LOT-DN-20261226-001"
    assert len(lot["public_ulid"]) == 26
    assert lot["draft_id"] == str(draft_id)
    assert lot["declared_weight_kg"] == 850.5
    assert lot["available_weight_kg"] == 850.5
    assert lot["status"] == "awaiting_qa"
    assert lot["latest_grading_card"] is None

    replay = await client.post("/api/v1/lots", json=payload)
    assert replay.status_code == 200
    assert replay.json()["id"] == lot["id"]
    assert replay.json()["lot_code"] == lot["lot_code"]
    assert replay.json()["public_ulid"] == lot["public_ulid"]

    list_res = await client.get(
        "/api/v1/lots",
        params={"cultivar": "xoai_keo", "search": "Xuân Lộc", "page": 1, "page_size": 10},
    )
    assert list_res.status_code == 200
    page = list_res.json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == lot["id"]

    missing_res = await client.get(f"/api/v1/lots/{uuid.uuid4()}")
    assert missing_res.status_code == 404
    assert missing_res.json()["code"] == "LOT_NOT_FOUND"


async def test_grading_card_draft_sign_immutability_and_supersede(client: AsyncClient) -> None:
    lot_res = await client.post("/api/v1/lots", json=_sample_lot_payload())
    assert lot_res.status_code == 201
    lot_id = lot_res.json()["id"]

    # crates_total = 42 -> min crates = max(3, ceil(4.2)) = 5; fruits < 48 => low_sample_power=True
    draft_v1_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards",
        json={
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
        },
    )
    assert draft_v1_res.status_code == 201
    card_v1 = draft_v1_res.json()
    assert card_v1["revision"] == 1
    assert card_v1["status"] == "draft"
    assert card_v1["low_sample_power"] is True
    assert card_v1["card_sha256"] is None

    sign_v1_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/1/sign",
        json={"reviewer_name": "Trần Minh QA"},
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
    )
    assert draft_v2_res.status_code == 201
    assert draft_v2_res.json()["revision"] == 2
    assert draft_v2_res.json()["low_sample_power"] is False

    sign_v2_res = await client.post(
        f"/api/v1/lots/{lot_id}/grading-cards/2/sign",
        json={"reviewer_name": "Trần Minh QA"},
    )
    assert sign_v2_res.status_code == 200
    signed_v2 = sign_v2_res.json()
    assert signed_v2["status"] == "signed"
    assert signed_v2["card_sha256"] != signed_v1["card_sha256"]

    detail_res = await client.get(f"/api/v1/lots/{lot_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["status"] == "graded"
    assert len(detail["grading_cards"]) == 2
    revisions = {item["revision"]: item["status"] for item in detail["grading_cards"]}
    assert revisions == {1: "superseded", 2: "signed"}
    assert detail["latest_grading_card"]["revision"] == 2


async def test_reserve_lot_weight(client: AsyncClient, db_session: AsyncSession) -> None:
    lot_res = await client.post("/api/v1/lots", json=_sample_lot_payload())
    assert lot_res.status_code == 201
    lot_id = uuid.UUID(lot_res.json()["id"])

    partial = await reserve_lot_weight(db_session, lot_id, Decimal("300.50"))
    assert partial.available_weight_kg == Decimal("550.00")
    assert partial.status == "partially_allocated"

    with pytest.raises(ConflictError) as exc_info:
        await reserve_lot_weight(db_session, lot_id, Decimal("600.00"))
    assert exc_info.value.code == "INSUFFICIENT_AVAILABLE_WEIGHT"

    full = await reserve_lot_weight(db_session, lot_id, Decimal("550.00"))
    assert full.available_weight_kg == Decimal("0.00")
    assert full.status == "fully_allocated"


async def test_same_session_create_draft_and_sign(db_session: AsyncSession) -> None:
    lot, created = await create_lot(
        db_session,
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

    draft = await create_grading_card_draft(
        db_session,
        lot.id,
        GradingCardDraftCreate(crates_sampled=3, fruits_inspected=50),
    )
    assert draft.revision == 1
    assert draft.low_sample_power is False

    signed = await sign_grading_card(
        db_session,
        lot.id,
        1,
        GradingCardSignRequest(reviewer_name="Same Session QA"),
    )
    assert signed.status == "signed"
    assert signed.card_sha256 is not None
