"""Idempotent pilot seed script for UglyFruit Supply MVP backend."""

import asyncio
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.constants import UserRole
from src.auth.schemas import UserCreate
from src.auth.service import get_user_by_email, register_user
from src.core.database import async_session_factory, engine
from src.lots.constants import Cultivar, GradingCardStatus, SpecEvaluationStatus
from src.lots.schemas import (
    FactorySpecEvaluation,
    GradingCardDraftCreate,
    GradingCardSignRequest,
    LotCreate,
    PhysicalMeasurement,
)
from src.lots.service import (
    create_grading_card_draft,
    create_lot,
    reserve_lot_weight,
    sign_grading_card,
)

PILOT_LOT_1_DRAFT_ID = uuid.UUID("11111111-1111-4111-8111-111111111101")
PILOT_LOT_2_DRAFT_ID = uuid.UUID("11111111-1111-4111-8111-111111111102")
PILOT_LOT_3_DRAFT_ID = uuid.UUID("11111111-1111-4111-8111-111111111103")

DEMO_PASSWORD = "UglyFruit@2027"
DEMO_USERS: tuple[tuple[str, UserRole, str], ...] = (
    ("grower@uglyfruit.vn", UserRole.GROWER, "HTX Xoài Sạch Xuân Lộc"),
    ("factory@uglyfruit.vn", UserRole.BUYER, "Nhà Máy Chế Biến Puree Sài Gòn"),
    ("qa@uglyfruit.vn", UserRole.QA_REVIEWER, "Nguyễn Minh QA"),
    ("admin@uglyfruit.vn", UserRole.ADMIN, "Điều Hành UglyFruit"),
)


async def seed_demo_users(db: AsyncSession) -> list[str]:
    """Seed the 4 UglyFruit pilot portal accounts idempotently."""
    summary: list[str] = []
    for email, role, full_name in DEMO_USERS:
        existing = await get_user_by_email(db, email)
        if existing is None:
            await register_user(
                db,
                UserCreate(
                    email=email,
                    password=DEMO_PASSWORD,
                    full_name=full_name,
                    role=role,
                ),
            )
            summary.append(f"created user {email} ({role.value})")
        else:
            summary.append(f"exists user {email}")
    return summary


async def seed_pilot_data(db: AsyncSession) -> list[str]:
    """Seed 3 realistic Vietnamese pilot mango lots idempotently."""
    summary: list[str] = []

    # Lot 1: graded with signed SHA-256 grading card (n=60/60, full sample power)
    lot1, created1 = await create_lot(
        db,
        LotCreate(
            draft_id=PILOT_LOT_1_DRAFT_ID,
            cultivar=Cultivar.XOAI_KEO,
            farm_name="HTX Xoài Sạch Xuân Lộc",
            province="Đồng Nai",
            harvest_date=date(2026, 12, 26),
            declared_weight_kg=Decimal("850.00"),
            crates_total=42,
            notes="Thu hoạch sáng sớm, sọt nhựa thông thoáng chuẩn xuất xưởng.",
        ),
    )
    if created1:
        await create_grading_card_draft(
            db,
            lot1.id,
            GradingCardDraftCreate(
                crates_sampled=5,
                fruits_inspected=60,
                visual_assessment={
                    "source_type": "ai_vision",
                    "defect_rate_pct": 11.7,
                    "color_stage": "chin_toi",
                    "notes": "Vết rám nhẹ ngoài vỏ, thịt quả sáng vàng đạt chuẩn chế biến.",
                },
                physical_measurements=[
                    PhysicalMeasurement(
                        metric="brix",
                        value=13.8,
                        unit="°Brix",
                        source_type="instrument",
                        device_id="ATAGO-PAL-1-DN01",
                        sample_count=12,
                    ),
                    PhysicalMeasurement(
                        metric="ph",
                        value=3.9,
                        unit="pH",
                        source_type="instrument",
                        device_id="HANNA-HI98103",
                        sample_count=6,
                    ),
                ],
                factory_spec_evaluation=[
                    FactorySpecEvaluation(
                        line="Puree",
                        status=SpecEvaluationStatus.ELIGIBLE,
                        reason="Độ ngọt 13.8 °Brix vượt ngưỡng tối thiểu 12.5 °Brix.",
                    ),
                    FactorySpecEvaluation(
                        line="Nước ép",
                        status=SpecEvaluationStatus.ELIGIBLE,
                        reason="pH 3.9 ổn định, tỷ lệ thịt quả cao.",
                    ),
                    FactorySpecEvaluation(
                        line="Sấy dẻo",
                        status=SpecEvaluationStatus.AWAITING_MEASUREMENT,
                        reason="Chờ đo độ cứng bằng thiết bị Penetrometer.",
                    ),
                ],
            ),
        )
        await sign_grading_card(
            db,
            lot1.id,
            1,
            GradingCardSignRequest(reviewer_name="Nguyễn Minh QA"),
        )
        summary.append(f"created+signed {lot1.lot_code}")
    else:
        summary.append(f"exists {lot1.lot_code}")

    # Lot 2: awaiting_qa with draft grading card (low_sample_power=True)
    lot2, created2 = await create_lot(
        db,
        LotCreate(
            draft_id=PILOT_LOT_2_DRAFT_ID,
            cultivar=Cultivar.XOAI_DAI_LOAN,
            farm_name="Tổ Hợp Tác Cái Bè Xanh",
            province="Tiền Giang",
            harvest_date=date(2026, 12, 26),
            declared_weight_kg=Decimal("640.00"),
            crates_total=32,
            notes="Lô trái dạt kích cỡ lớn, đang lấy mẫu kiểm tra đợt 1.",
        ),
    )
    if created2:
        await create_grading_card_draft(
            db,
            lot2.id,
            GradingCardDraftCreate(
                crates_sampled=2,
                fruits_inspected=24,
                visual_assessment={
                    "source_type": "ai_vision",
                    "defect_rate_pct": 16.4,
                    "color_stage": "uong_xanh",
                    "notes": "Chưa đủ số mẫu tối thiểu (cần ≥ 48 trái, ≥ 4 sọt).",
                },
                physical_measurements=[
                    PhysicalMeasurement(
                        metric="brix",
                        value=11.6,
                        unit="°Brix",
                        source_type="qa",
                        sample_count=6,
                    ),
                ],
                factory_spec_evaluation=[
                    FactorySpecEvaluation(
                        line="Puree",
                        status=SpecEvaluationStatus.AWAITING_MEASUREMENT,
                        reason="Cần bổ sung đủ mẫu đo trước khi ký duyệt.",
                    ),
                    FactorySpecEvaluation(
                        line="Sấy dẻo",
                        status=SpecEvaluationStatus.INELIGIBLE,
                        reason="Độ ngọt 11.6 °Brix thấp hơn chuẩn sấy dẻo 13.0 °Brix.",
                    ),
                ],
            ),
        )
        summary.append(f"created+draft {lot2.lot_code}")
    else:
        summary.append(f"exists {lot2.lot_code}")

    # Lot 3: partially_allocated with signed card + reserved stock
    lot3, created3 = await create_lot(
        db,
        LotCreate(
            draft_id=PILOT_LOT_3_DRAFT_ID,
            cultivar=Cultivar.XOAI_KEO,
            farm_name="Nông Trại Vĩnh Cửu Agri",
            province="Đồng Nai",
            harvest_date=date(2026, 12, 25),
            declared_weight_kg=Decimal("1000.00"),
            crates_total=50,
            notes="Đã phân bổ 400 kg cho chuyến xe ghép số #2 sáng 26/12.",
        ),
    )
    if created3:
        await create_grading_card_draft(
            db,
            lot3.id,
            GradingCardDraftCreate(
                crates_sampled=5,
                fruits_inspected=54,
                visual_assessment={
                    "source_type": "qa",
                    "defect_rate_pct": 9.3,
                    "color_stage": "chin_deu",
                    "notes": "Đã kiểm tra trực quan và xác nhận đủ tiêu chuẩn nhà máy.",
                },
                physical_measurements=[
                    PhysicalMeasurement(
                        metric="brix",
                        value=14.4,
                        unit="°Brix",
                        source_type="instrument",
                        device_id="ATAGO-PAL-1-DN02",
                        sample_count=12,
                    ),
                    PhysicalMeasurement(
                        metric="firmness",
                        value=3.5,
                        unit="kgf",
                        source_type="instrument",
                        device_id="GY-3-PEN-01",
                        sample_count=10,
                    ),
                ],
                factory_spec_evaluation=[
                    FactorySpecEvaluation(
                        line="Puree",
                        status=SpecEvaluationStatus.ELIGIBLE,
                        reason="Đạt độ ngọt và tỷ lệ thịt quả cao.",
                    ),
                    FactorySpecEvaluation(
                        line="Sấy dẻo",
                        status=SpecEvaluationStatus.ELIGIBLE,
                        reason="Độ cứng 3.5 kgf phù hợp cắt lát sấy dẻo.",
                    ),
                ],
            ),
        )
        card = await sign_grading_card(
            db,
            lot3.id,
            1,
            GradingCardSignRequest(reviewer_name="Trần Thảo QA"),
        )
        assert card.status == GradingCardStatus.SIGNED.value
        await reserve_lot_weight(db, lot3.id, Decimal("400.00"))
        summary.append(f"created+allocated {lot3.lot_code}")
    else:
        summary.append(f"exists {lot3.lot_code}")

    return summary


async def main() -> None:
    """CLI entrypoint for seeding pilot users and lots into DATABASE_URL."""
    try:
        async with async_session_factory() as session:
            user_results = await seed_demo_users(session)
            lot_results = await seed_pilot_data(session)
        print("Pilot users:", ", ".join(user_results))
        print("Pilot lots:", ", ".join(lot_results))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
