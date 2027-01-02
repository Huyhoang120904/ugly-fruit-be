"""Public ULID and human-readable lot and demand code identifier helpers."""

import secrets
import unicodedata
from datetime import date

from ulid import ULID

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


def generate_ulid() -> str:
    """Generate a 26-character lexicographically sortable ULID string."""
    return str(ULID())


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


def format_lot_code(province: str, harvest_date: date, sequence: int) -> str:
    """Format a human-readable lot code such as LOT-DN-20261226-001."""
    return f"LOT-{province_to_code(province)}-{harvest_date.strftime('%Y%m%d')}-{sequence:03d}"


def format_demand_code(province: str, receiving_date: date, sequence: int) -> str:
    """Format a human-readable factory demand code such as DM-DN-20261226-001."""
    return f"DM-{province_to_code(province)}-{receiving_date.strftime('%Y%m%d')}-{sequence:03d}"


def format_trip_code(province: str, receiving_date: date) -> str:
    """Generate a printable trip reference using an unambiguous suffix alphabet."""
    suffix = "".join(secrets.choice("234679ACDEFHJKMNPQRTUVWXY") for _ in range(5))
    return f"TR-{province_to_code(province)}-{receiving_date:%Y%m%d}-{suffix}"
