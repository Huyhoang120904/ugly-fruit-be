"""Pure business rules: matching a lot to a demand, judging its quality, offer actions.

Nothing here does I/O. The match list, accept and confirm all call the same functions.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from src.core.enums import (
    DemandStatus,
    GradingCardStatus,
    LotStatus,
    OfferAction,
    OfferStatus,
    UserRole,
)
from src.models.demand import FactoryDemand
from src.models.identity import CollectionPoint, Factory
from src.models.lot import GradingCardRevision, Lot
from src.schemas.offer import Quality
from src.services.vietmap_service import haversine_km
from src.utils import clock

MATCHABLE_LOT_STATUSES = (LotStatus.AWAITING_QA.value, LotStatus.GRADED.value)

# Who may do what from which stored state. Anything absent is not allowed.
_ACTIONS: dict[tuple[str, str], tuple[OfferAction, ...]] = {
    (UserRole.GROWER.value, OfferStatus.INVITED.value): (OfferAction.ACCEPT, OfferAction.DECLINE),
    (UserRole.GROWER.value, OfferStatus.OFFERED.value): (OfferAction.WITHDRAW,),
    (UserRole.FACTORY_BUYER.value, OfferStatus.INVITED.value): (OfferAction.WITHDRAW,),
    (UserRole.FACTORY_BUYER.value, OfferStatus.OFFERED.value): (
        OfferAction.CONFIRM,
        OfferAction.DECLINE,
    ),
}


def is_demand_expired(demand: FactoryDemand) -> bool:
    """An open demand growers no longer see because its deadline or receiving date passed."""
    if demand.status != DemandStatus.OPEN.value:
        return False
    if demand.receiving_date < clock.vn_today():
        return True
    return demand.respond_by is not None and clock.as_utc(demand.respond_by) <= clock.now()


def is_offer_expired(status: str, demand: FactoryDemand) -> bool:
    """`respond_by` binds growers only, so the factory may still confirm after it."""
    if status == OfferStatus.INVITED.value:
        return is_demand_expired(demand)
    if status == OfferStatus.OFFERED.value:
        return demand.receiving_date < clock.vn_today()
    return False


def demand_capacity_kg(quantity_kg: Decimal, tolerance_pct: Decimal) -> Decimal:
    """The most a demand may have confirmed: its quantity plus the stated tolerance."""
    return quantity_kg * (1 + tolerance_pct / 100)


@dataclass(frozen=True)
class MatchFailure:
    code: str
    message: str


def _number_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _mismatch(reason: str) -> MatchFailure:
    return MatchFailure("LOT_NOT_MATCHING", f"Lô không phù hợp với nhu cầu: {reason}")


def check_match(
    lot: Lot, demand: FactoryDemand, factory: Factory, confirmed_kg: Decimal
) -> MatchFailure | None:
    """Return the first rule the lot breaks for this demand, or None when it matches."""
    if lot.cultivar != demand.cultivar:
        return _mismatch("giống xoài của lô khác giống xưởng cần.")
    if lot.ripeness is None:
        return _mismatch("lô chưa khai độ chín.")
    if lot.ripeness not in demand.accepted_ripeness:
        return _mismatch("độ chín của lô không nằm trong yêu cầu của xưởng.")
    if lot.harvest_date > demand.receiving_date:
        return _mismatch("ngày thu hoạch sau ngày nhận hàng.")
    if (
        lot.status not in MATCHABLE_LOT_STATUSES
        or lot.available_weight_kg != lot.declared_weight_kg
    ):
        return _mismatch("lô không còn nguyên (đã chốt, đã đóng hoặc đã huỷ).")

    max_hours = factory.max_harvest_to_receiving_hours
    if max_hours is not None and lot.harvested_at is not None and demand.window_start is not None:
        received_at = datetime.combine(
            demand.receiving_date, demand.window_start, tzinfo=clock.VN_TZ
        )
        waited = received_at - clock.as_utc(lot.harvested_at)
        if Decimal(int(waited.total_seconds())) > max_hours * 3600:
            return _mismatch(
                f"từ lúc cắt đến giờ nhận quá {_number_text(max_hours)} giờ xưởng cho phép."
            )

    capacity = demand_capacity_kg(demand.quantity_kg, demand.quantity_tolerance_pct)
    remaining = max(capacity - confirmed_kg, Decimal(0))
    if lot.declared_weight_kg > remaining:
        return MatchFailure(
            "DEMAND_QUANTITY_EXCEEDED",
            f"Nguyên lô {_number_text(lot.declared_weight_kg)} kg vượt phần nhu cầu còn nhận "
            f"được ({_number_text(remaining)} kg, đã tính dung sai).",
        )
    return None


def newest_factory_card(
    cards: Iterable[GradingCardRevision], factory_id: uuid.UUID
) -> GradingCardRevision | None:
    """The card that counts: the newest one signed for this factory."""
    signed = (
        card
        for card in cards
        if card.status == GradingCardStatus.SIGNED.value and card.factory_id == factory_id
    )
    return max(signed, key=lambda card: card.revision, default=None)


def _number(raw: object) -> Decimal | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _brix(card: GradingCardRevision) -> Decimal | None:
    for item in card.physical_measurements:
        label = f"{item.get('metric', '')} {item.get('unit', '')}".lower()
        value = _number(item.get("value"))
        if "brix" in label and value is not None:
            return value
    return None


def _defect_pct(card: GradingCardRevision) -> Decimal | None:
    value = _number(card.visual_assessment.get("defect_rate_pct"))
    if value is not None:
        return value
    return _number(card.visual_assessment.get("surface_defect_pct"))


def assess_quality(card: GradingCardRevision | None, demand: FactoryDemand) -> Quality:
    """Judge a card against only the thresholds the demand states. Fail wins over awaiting."""
    if card is None:
        return Quality(
            status="awaiting",
            reasons=["Chưa có phiếu KCS được ký cho xưởng này."],
            warnings=[],
        )

    failed: list[str] = []
    missing: list[str] = []
    if demand.min_brix is not None:
        limit = _number_text(demand.min_brix)
        brix = _brix(card)
        if brix is None:
            missing.append(f"Phiếu KCS chưa có số đo °Brix (yêu cầu tối thiểu {limit}).")
        elif brix < demand.min_brix:
            failed.append(f"°Brix đo được {_number_text(brix)}, thấp hơn mức tối thiểu {limit}.")
    if demand.max_defect_pct is not None:
        limit = _number_text(demand.max_defect_pct)
        defect = _defect_pct(card)
        if defect is None:
            missing.append(f"Phiếu KCS chưa có tỷ lệ lỗi (yêu cầu tối đa {limit}%).")
        elif defect > demand.max_defect_pct:
            failed.append(f"Tỷ lệ lỗi {_number_text(defect)}%, cao hơn mức cho phép {limit}%.")

    warnings = (
        ["Cỡ mẫu kiểm nhỏ hơn mức khuyến nghị nên kết quả kém chắc chắn."]
        if card.low_sample_power
        else []
    )
    return Quality(
        status="fail" if failed else "awaiting" if missing else "pass",
        reasons=failed + missing,
        warnings=warnings,
    )


def distance_km(point: CollectionPoint | None, factory: Factory) -> float | None:
    """Straight-line distance to one decimal, shown and sorted on but never a filter."""
    if point is None:
        return None
    return round(
        haversine_km(
            float(point.geo_lat),
            float(point.geo_lng),
            float(factory.geo_lat),
            float(factory.geo_lng),
        ),
        1,
    )


def actions_for(role: str, status: str, *, expired: bool) -> tuple[OfferAction, ...]:
    """Actions the state allows this role. Quality is checked separately for confirm."""
    return () if expired else _ACTIONS.get((role, status), ())


def allowed_actions(
    role: str, status: str, *, expired: bool, quality: Quality
) -> list[OfferAction]:
    return [
        action
        for action in actions_for(role, status, expired=expired)
        if action != OfferAction.CONFIRM or quality.status == "pass"
    ]
