"""API v1 HTTP routes for open-source Vietnam provinces, wards, and reverse geocoding."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from src.dependencies.auth import get_current_user
from src.models.user import User
from src.schemas.location import ProvinceRead, ReverseGeocodeResponse, WardRead
from src.services.location_service import LocationService

router = APIRouter(prefix="/locations", tags=["Locations"])


@router.get("/provinces", response_model=list[ProvinceRead])
async def get_provinces(
    response: Response,
    q: Annotated[str | None, Query(description="Accent-insensitive province search")] = None,
) -> list[ProvinceRead]:
    """List Vietnam's 34 provinces and centrally-run cities (2-tier admin model)."""
    response.headers["Cache-Control"] = "public, max-age=86400"
    return LocationService().list_provinces(q=q)


@router.get("/provinces/{province_code}/wards", response_model=list[WardRead])
async def get_province_wards(
    province_code: str,
    response: Response,
    q: Annotated[str | None, Query(description="Accent-insensitive ward search")] = None,
) -> list[WardRead]:
    """List wards/communes belonging to a province identified by code or name."""
    response.headers["Cache-Control"] = "public, max-age=86400"
    return LocationService().list_wards(province_code, q=q)


@router.get("/wards", response_model=list[WardRead])
async def get_wards_by_province(
    province: Annotated[str, Query(min_length=1, description="Province code or name")],
    response: Response,
    q: Annotated[str | None, Query(description="Accent-insensitive ward search")] = None,
) -> list[WardRead]:
    """List wards/communes belonging to a province passed via query parameter."""
    response.headers["Cache-Control"] = "public, max-age=86400"
    return LocationService().list_wards(province, q=q)


@router.get("/reverse", response_model=ReverseGeocodeResponse)
async def reverse_geocode(
    lat: Annotated[float, Query(ge=-90.0, le=90.0)],
    lng: Annotated[float, Query(ge=-180.0, le=180.0)],
    _current_user: Annotated[User, Depends(get_current_user)],
) -> ReverseGeocodeResponse:
    """Reverse-geocode GPS coordinates via OSM Nominatim and match bundled admin units."""
    return await LocationService().reverse_geocode(lat=lat, lng=lng)
