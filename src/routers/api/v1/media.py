"""API v1 HTTP routes for Cloudflare R2 presigned uploads and dev-emulator object I/O."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from src.dependencies.auth import get_current_user
from src.models.user import User
from src.schemas.media import (
    LocalUploadResponse,
    PresignUploadRequest,
    PresignUploadResponse,
)
from src.services.r2_storage_service import R2StorageService

router = APIRouter(prefix="/media", tags=["Media"])


@router.post("/presign-upload", response_model=PresignUploadResponse)
async def presign_upload(
    payload: PresignUploadRequest,
    current_user: Annotated[User, Depends(get_current_user)],
) -> PresignUploadResponse:
    """Issue a direct WebP PUT upload URL (Cloudflare R2 or local dev emulator)."""
    return R2StorageService().create_presigned_upload(
        user_id=current_user.id,
        payload=payload,
    )


@router.put("/local-upload/{object_key:path}", response_model=LocalUploadResponse)
async def local_upload_object(
    object_key: str,
    request: Request,
    exp: Annotated[int, Query()],
    max_size: Annotated[int, Query(gt=0)],
    sig: Annotated[str, Query(min_length=16)],
) -> LocalUploadResponse:
    """HMAC-signed local dev PUT endpoint mirroring Cloudflare R2 presigned uploads."""
    data = await request.body()
    content_type = request.headers.get("content-type", "")
    size_bytes = R2StorageService().save_local_upload(
        object_key=object_key,
        content_type=content_type,
        data=data,
        exp=exp,
        max_size=max_size,
        sig=sig,
    )
    return LocalUploadResponse(
        status="ok",
        object_key=object_key,
        size_bytes=size_bytes,
        content_type="image/webp",
    )


@router.get("/objects/{object_key:path}")
async def get_media_object(object_key: str) -> Response:
    """Serve immutable WebP media objects from R2 or local dev emulator."""
    content, media_type = await R2StorageService().read_object_bytes(object_key)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
