"""API v1 HTTP routes for VietMap status and binary PNG raster tile proxy."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from src.dependencies.auth import get_current_user
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.consolidation import VietMapStatusResponse
from src.services.vietmap_service import VietMapService

router = APIRouter(prefix="/vietmap", tags=["VietMap"])


@router.get("/status", response_model=VietMapStatusResponse)
async def get_vietmap_status(
    db: DbSession,
    _current_user: Annotated[User, Depends(get_current_user)],
) -> VietMapStatusResponse:
    """Return VietMap configuration flags and cached snapshot count (never exposes keys)."""
    service = VietMapService()
    cached_count = await service.count_cached_snapshots(db)
    return VietMapStatusResponse(
        tilemap_configured=service.tilemap_configured,
        services_key_configured=service.services_key_configured,
        available_styles=["tm", "lm"],
        cached_snapshots_count=cached_count,
    )


@router.get("/tiles/{style}/{z}/{x}/{y}")
async def get_vietmap_tile(
    style: str,
    z: int,
    x: int,
    y: int,
) -> Response:
    """Public PNG raster tile proxy keeping VIETMAP_KEY strictly server-side."""
    service = VietMapService()
    png_bytes = await service.fetch_tile_png(style, z, x, y)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )
