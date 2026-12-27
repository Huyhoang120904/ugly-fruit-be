"""Pydantic v2 DTOs for Vietnam 2-tier administrative units and reverse geocoding."""

from typing import Literal

from pydantic import BaseModel


class ProvinceRead(BaseModel):
    """Province or centrally-run city summary (2-tier Vietnam admin model)."""

    code: str
    name: str
    full_name: str
    name_en: str
    codename: str
    ward_count: int


class WardRead(BaseModel):
    """Ward, commune, or special zone belonging directly to a province."""

    code: str
    province_code: str
    name: str
    full_name: str
    name_en: str
    codename: str


class ReverseGeocodeResponse(BaseModel):
    """Normalized reverse-geocoding result matched against bundled Vietnam admin units."""

    lat: float
    lng: float
    in_vietnam_bounds: bool
    provider: Literal["nominatim_osm", "offline_fallback"]
    display_name: str | None = None
    province: ProvinceRead | None = None
    ward: WardRead | None = None
    address_detail: str | None = None
    raw_province: str | None = None
    raw_ward: str | None = None
    warning: str | None = None
