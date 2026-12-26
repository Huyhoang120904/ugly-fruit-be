"""Domain enums and province code helpers for UglyFruit lots."""

import unicodedata
from enum import StrEnum


class Cultivar(StrEnum):
    """Supported MVP mango cultivars."""

    XOAI_KEO = "xoai_keo"
    XOAI_DAI_LOAN = "xoai_dai_loan"


class LotStatus(StrEnum):
    """Operational lifecycle statuses for an intake lot."""

    DRAFT = "draft"
    SYNCING = "syncing"
    AWAITING_QA = "awaiting_qa"
    GRADED = "graded"
    PARTIALLY_ALLOCATED = "partially_allocated"
    FULLY_ALLOCATED = "fully_allocated"
    CLOSED = "closed"


class GradingCardStatus(StrEnum):
    """Append-only lifecycle for grading card revisions."""

    DRAFT = "draft"
    SIGNED = "signed"
    SUPERSEDED = "superseded"


class SpecEvaluationStatus(StrEnum):
    """Factory specification evaluation outcome."""

    ELIGIBLE = "eligible"
    AWAITING_MEASUREMENT = "awaiting_measurement"
    INELIGIBLE = "ineligible"


PROVINCE_CODES: dict[str, str] = {
    "dong nai": "DN",
    "tien giang": "TG",
    "dong thap": "DT",
    "an giang": "AG",
    "can tho": "CT",
    "vinh long": "VL",
    "ben tre": "BT",
    "long an": "LA",
    "tay ninh": "TN",
    "binh duong": "BD",
    "ho chi minh": "HCM",
    "khanh hoa": "KH",
}


def province_to_code(province: str) -> str:
    """Convert Vietnamese province name into a short ASCII lot code prefix."""
    normalized = (
        unicodedata.normalize("NFKD", province.strip().lower().replace("đ", "d"))
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    if normalized in PROVINCE_CODES:
        return PROVINCE_CODES[normalized]
    parts = [part for part in normalized.split() if part]
    if not parts:
        return "VN"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return "".join(part[0] for part in parts[:3]).upper()
