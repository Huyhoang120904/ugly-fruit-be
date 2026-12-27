"""Open-source Vietnam 2-tier address lookup and Nominatim reverse geocoding."""

import json
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from src.core.config import Settings, get_settings
from src.core.exceptions import BadRequestError, NotFoundError
from src.core.logging import get_logger
from src.schemas.location import ProvinceRead, ReverseGeocodeResponse, WardRead

logger = get_logger(__name__)

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "vn_admin_units.json"
REVERSE_CACHE_MAX_ENTRIES = 256

PROVINCE_PREFIXES: tuple[str, ...] = (
    "thanh pho ",
    "tp ",
    "tinh ",
    "city ",
    "province ",
)
WARD_PREFIXES: tuple[str, ...] = (
    "phuong ",
    "xa ",
    "thi tran ",
    "dac khu ",
    "ward ",
    "commune ",
    "town ",
)
PROVINCE_ALIASES: dict[str, str] = {
    "hcm": "79",
    "tp hcm": "79",
    "tphcm": "79",
    "sai gon": "79",
    "ho chi minh": "79",
    "ha noi": "01",
    "hn": "01",
}

_PUNCT_RE = re.compile(r"[.,\-_/]+")
_SPACE_RE = re.compile(r"\s+")

_reverse_cache: OrderedDict[tuple[float, float], ReverseGeocodeResponse] = OrderedDict()


def clear_reverse_geocode_cache() -> None:
    """Clear the bounded reverse-geocode LRU cache (used in tests)."""
    _reverse_cache.clear()


def normalize_vn_text(text: str) -> str:
    """Lowercase, remove Vietnamese accents, replace punctuation, and collapse whitespace."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    ascii_like = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    cleaned = _PUNCT_RE.sub(" ", ascii_like)
    return _SPACE_RE.sub(" ", cleaned).strip()


def _strip_prefixes(normalized: str, prefixes: tuple[str, ...]) -> str:
    current = normalized
    for prefix in prefixes:
        if current.startswith(prefix):
            current = current[len(prefix) :].strip()
            break
    return current


@dataclass(frozen=True)
class _AdminDataset:
    provinces: tuple[ProvinceRead, ...]
    by_code: dict[str, ProvinceRead]
    by_norm_name: dict[str, str]
    wards_by_province: dict[str, tuple[WardRead, ...]]
    wards_by_code: dict[str, WardRead]


@lru_cache(maxsize=1)
def _load_dataset() -> _AdminDataset:
    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    provinces: list[ProvinceRead] = []
    by_code: dict[str, ProvinceRead] = {}
    by_norm_name: dict[str, str] = {}
    wards_by_province: dict[str, tuple[WardRead, ...]] = {}
    wards_by_code: dict[str, WardRead] = {}

    for entry in raw:
        code = str(entry["code"])
        ward_entries = entry.get("wards") or []
        ward_models: list[WardRead] = []
        for w in ward_entries:
            ward = WardRead(
                code=str(w["code"]),
                province_code=code,
                name=str(w["name"]),
                full_name=str(w["full_name"]),
                name_en=str(w.get("name_en") or w["name"]),
                codename=str(w.get("codename") or ""),
            )
            ward_models.append(ward)
            wards_by_code[ward.code] = ward

        province = ProvinceRead(
            code=code,
            name=str(entry["name"]),
            full_name=str(entry["full_name"]),
            name_en=str(entry.get("name_en") or entry["name"]),
            codename=str(entry.get("codename") or ""),
            ward_count=len(ward_models),
        )
        provinces.append(province)
        by_code[code] = province
        wards_by_province[code] = tuple(ward_models)

        for candidate in (
            province.full_name,
            province.name,
            province.name_en,
            _strip_prefixes(normalize_vn_text(province.full_name), PROVINCE_PREFIXES),
            _strip_prefixes(normalize_vn_text(province.name), PROVINCE_PREFIXES),
        ):
            norm = normalize_vn_text(candidate)
            if norm:
                by_norm_name[norm] = code

    for alias, target_code in PROVINCE_ALIASES.items():
        if target_code in by_code:
            by_norm_name[alias] = target_code

    return _AdminDataset(
        provinces=tuple(provinces),
        by_code=by_code,
        by_norm_name=by_norm_name,
        wards_by_province=wards_by_province,
        wards_by_code=wards_by_code,
    )


def _match_province(
    dataset: _AdminDataset,
    address: dict[str, Any],
) -> tuple[ProvinceRead | None, str | None]:
    raw_province: str | None = None
    for key in ("state", "city", "province", "region"):
        val = address.get(key)
        if not isinstance(val, str) or not val.strip():
            continue
        if raw_province is None:
            raw_province = val.strip()
        norm = normalize_vn_text(val)
        stripped = _strip_prefixes(norm, PROVINCE_PREFIXES)
        for cand in (norm, stripped):
            code = dataset.by_norm_name.get(cand)
            if code is not None:
                return dataset.by_code[code], val.strip()
    return None, raw_province


def _match_ward(
    wards: tuple[WardRead, ...],
    address: dict[str, Any],
) -> tuple[WardRead | None, str | None]:
    raw_keys = (
        "suburb",
        "quarter",
        "village",
        "town",
        "county",
        "city_district",
        "municipality",
        "hamlet",
    )
    candidates: list[str] = []
    for key in raw_keys:
        val = address.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())

    raw_ward = candidates[0] if candidates else None
    if not wards or not candidates:
        return None, raw_ward

    exact_index: dict[str, WardRead] = {}
    stripped_index: dict[str, WardRead] = {}
    for ward in wards:
        full_norm = normalize_vn_text(ward.full_name)
        name_norm = normalize_vn_text(ward.name)
        exact_index[full_norm] = ward
        exact_index[name_norm] = ward
        stripped_index[_strip_prefixes(full_norm, WARD_PREFIXES)] = ward
        stripped_index[_strip_prefixes(name_norm, WARD_PREFIXES)] = ward

    # Pass 1: exact normalized full_name / name match
    for cand in candidates:
        norm = normalize_vn_text(cand)
        if norm in exact_index:
            return exact_index[norm], cand

    # Pass 2: stripped prefix match
    for cand in candidates:
        stripped = _strip_prefixes(normalize_vn_text(cand), WARD_PREFIXES)
        if stripped in stripped_index:
            return stripped_index[stripped], cand

    return None, raw_ward


def _compose_address_detail(
    address: dict[str, Any],
    *,
    matched_province: ProvinceRead | None,
    matched_ward: WardRead | None,
) -> str | None:
    skip_norms: set[str] = set()
    if matched_province is not None:
        skip_norms.add(normalize_vn_text(matched_province.name))
        skip_norms.add(normalize_vn_text(matched_province.full_name))
    if matched_ward is not None:
        skip_norms.add(normalize_vn_text(matched_ward.name))
        skip_norms.add(normalize_vn_text(matched_ward.full_name))

    parts: list[str] = []
    seen: set[str] = set()
    for key in ("house_number", "road", "neighbourhood", "hamlet"):
        val = address.get(key)
        if not isinstance(val, str):
            continue
        cleaned = val.strip()
        if not cleaned:
            continue
        norm = normalize_vn_text(cleaned)
        if not norm or norm in skip_norms or norm in seen:
            continue
        seen.add(norm)
        parts.append(cleaned)

    return ", ".join(parts) if parts else None


class LocationService:
    """Lookup service for Vietnam 34 provinces / 3,321 wards and reverse geocoding."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def list_provinces(self, q: str | None = None) -> list[ProvinceRead]:
        """Return all 34 provinces, optionally filtered accent-insensitively by q."""
        dataset = _load_dataset()
        query = normalize_vn_text(q) if q else ""
        if not query:
            return list(dataset.provinces)
        return [
            p
            for p in dataset.provinces
            if query in normalize_vn_text(p.name)
            or query in normalize_vn_text(p.full_name)
            or query in normalize_vn_text(p.name_en)
            or query in p.code
        ]

    def get_province(self, province_ref: str) -> ProvinceRead | None:
        """Resolve a province by exact code, full name, short name, or common alias."""
        dataset = _load_dataset()
        cleaned = province_ref.strip()
        if not cleaned:
            return None
        if cleaned in dataset.by_code:
            return dataset.by_code[cleaned]
        norm = normalize_vn_text(cleaned)
        stripped = _strip_prefixes(norm, PROVINCE_PREFIXES)
        for cand in (norm, stripped):
            code = dataset.by_norm_name.get(cand)
            if code is not None:
                return dataset.by_code[code]
        return None

    def list_wards(self, province_ref: str, q: str | None = None) -> list[WardRead]:
        """Return wards belonging to a province (by code or name), filtered by q."""
        province = self.get_province(province_ref)
        if province is None:
            raise NotFoundError(
                f"Không tìm thấy tỉnh/thành phố '{province_ref}'.",
                code="PROVINCE_NOT_FOUND",
            )
        dataset = _load_dataset()
        wards = dataset.wards_by_province.get(province.code, ())
        query = normalize_vn_text(q) if q else ""
        if not query:
            return list(wards)
        return [
            w
            for w in wards
            if query in normalize_vn_text(w.name)
            or query in normalize_vn_text(w.full_name)
            or query in normalize_vn_text(w.name_en)
            or query in w.code
        ]

    def resolve_names(
        self,
        *,
        province: str | None = None,
        province_code: str | None = None,
        ward: str | None = None,
        ward_code: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Validate optional codes and return canonical (province_name, ward_full_name).

        Preserves provided string values untouched when codes are omitted so legacy
        data and existing API callers remain 100% compatible.
        """
        dataset = _load_dataset()
        resolved_province = province
        resolved_ward = ward

        clean_prov_code = province_code.strip() if province_code else ""
        clean_ward_code = ward_code.strip() if ward_code else ""

        if clean_prov_code:
            prov_obj = dataset.by_code.get(clean_prov_code)
            if prov_obj is None:
                raise BadRequestError(
                    f"Mã tỉnh/thành phố '{clean_prov_code}' không hợp lệ.",
                    code="INVALID_PROVINCE_CODE",
                )
            resolved_province = prov_obj.name

        if clean_ward_code:
            ward_obj = dataset.wards_by_code.get(clean_ward_code)
            if ward_obj is None:
                raise BadRequestError(
                    f"Mã phường/xã '{clean_ward_code}' không hợp lệ.",
                    code="INVALID_WARD_CODE",
                )
            if clean_prov_code and ward_obj.province_code != clean_prov_code:
                raise BadRequestError(
                    "Phường/xã không thuộc tỉnh/thành phố đã chọn.",
                    code="WARD_PROVINCE_MISMATCH",
                )
            resolved_ward = ward_obj.full_name

        return resolved_province, resolved_ward

    async def reverse_geocode(
        self,
        lat: float,
        lng: float,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ReverseGeocodeResponse:
        """Reverse-geocode WGS84 coords via OpenStreetMap Nominatim with graceful fallback."""
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            raise BadRequestError(
                "Tọa độ vĩ độ/kinh độ không hợp lệ.",
                code="INVALID_COORDS",
            )

        in_vietnam = 7.5 <= lat <= 24.0 and 101.5 <= lng <= 115.0
        cache_key = (round(lat, 4), round(lng, 4))
        cached = _reverse_cache.get(cache_key)
        if cached is not None:
            _reverse_cache.move_to_end(cache_key)
            return cached.model_copy(update={"lat": lat, "lng": lng})

        dataset = _load_dataset()
        base = self.settings.NOMINATIM_BASE_URL.rstrip("/")
        url = f"{base}/reverse"
        params = {
            "format": "jsonv2",
            "lat": f"{lat:.6f}",
            "lon": f"{lng:.6f}",
            "accept-language": "vi",
            "addressdetails": "1",
        }
        headers = {"User-Agent": self.settings.NOMINATIM_USER_AGENT}

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=8.0)
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("nominatim_reverse_failed", error_type=type(exc).__name__)
            return ReverseGeocodeResponse(
                lat=lat,
                lng=lng,
                in_vietnam_bounds=in_vietnam,
                provider="offline_fallback",
                warning=(
                    "Đã lấy tọa độ GPS nhưng không tra cứu được địa chỉ tự động. "
                    "Vui lòng chọn Tỉnh/Thành phố và Phường/Xã thủ công."
                ),
            )
        finally:
            if owns_client:
                await client.aclose()

        if response.status_code != 200:
            logger.warning("nominatim_reverse_failed", status_code=response.status_code)
            return ReverseGeocodeResponse(
                lat=lat,
                lng=lng,
                in_vietnam_bounds=in_vietnam,
                provider="offline_fallback",
                warning=(
                    "Đã lấy tọa độ GPS nhưng không tra cứu được địa chỉ tự động. "
                    "Vui lòng chọn Tỉnh/Thành phố và Phường/Xã thủ công."
                ),
            )

        try:
            payload = response.json()
        except ValueError:
            logger.warning("nominatim_reverse_failed", error_type="invalid_json")
            return ReverseGeocodeResponse(
                lat=lat,
                lng=lng,
                in_vietnam_bounds=in_vietnam,
                provider="offline_fallback",
                warning=(
                    "Đã lấy tọa độ GPS nhưng không tra cứu được địa chỉ tự động. "
                    "Vui lòng chọn Tỉnh/Thành phố và Phường/Xã thủ công."
                ),
            )

        address = payload.get("address") if isinstance(payload, dict) else None
        address_dict = address if isinstance(address, dict) else {}
        display_name = payload.get("display_name") if isinstance(payload, dict) else None

        matched_province, raw_province = _match_province(dataset, address_dict)
        matched_ward: WardRead | None = None
        raw_ward: str | None = None
        if matched_province is not None:
            prov_wards = dataset.wards_by_province.get(matched_province.code, ())
            matched_ward, raw_ward = _match_ward(prov_wards, address_dict)
        else:
            _, raw_ward = _match_ward((), address_dict)

        address_detail = _compose_address_detail(
            address_dict,
            matched_province=matched_province,
            matched_ward=matched_ward,
        )

        warning: str | None = None
        if not in_vietnam:
            warning = "Tọa độ nằm ngoài lãnh thổ Việt Nam. Vui lòng kiểm tra lại vị trí."
        elif matched_province is None:
            warning = "Chưa khớp tự động được Tỉnh/Thành phố. Vui lòng chọn thủ công."

        result = ReverseGeocodeResponse(
            lat=lat,
            lng=lng,
            in_vietnam_bounds=in_vietnam,
            provider="nominatim_osm",
            display_name=display_name if isinstance(display_name, str) else None,
            province=matched_province,
            ward=matched_ward,
            address_detail=address_detail,
            raw_province=raw_province,
            raw_ward=raw_ward,
            warning=warning,
        )

        _reverse_cache[cache_key] = result
        _reverse_cache.move_to_end(cache_key)
        while len(_reverse_cache) > REVERSE_CACHE_MAX_ENTRIES:
            _reverse_cache.popitem(last=False)

        return result
