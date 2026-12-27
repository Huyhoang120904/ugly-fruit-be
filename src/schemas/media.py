"""Pydantic v2 DTOs for Cloudflare R2 presigned uploads and user avatar updates."""

from typing import Literal

from pydantic import BaseModel, Field

MediaPurpose = Literal["avatar", "lot_photo", "qc_photo", "org_logo"]
StorageBackend = Literal["cloudflare_r2", "local_dev_r2_emulator"]


class PresignUploadRequest(BaseModel):
    """Request payload to obtain a direct-to-R2 presigned WebP PUT URL."""

    purpose: MediaPurpose = "avatar"
    content_type: str = Field(min_length=1, max_length=64)
    size_bytes: int = Field(gt=0)
    filename: str | None = Field(default=None, max_length=180)


class PresignUploadResponse(BaseModel):
    """Direct upload instruction returned for Cloudflare R2 or local dev emulator."""

    upload_url: str
    upload_method: Literal["PUT"] = "PUT"
    upload_headers: dict[str, str]
    object_key: str
    public_url: str
    expires_in: int
    max_size_bytes: int
    storage_backend: StorageBackend


class UpdateAvatarRequest(BaseModel):
    """Confirm an already-uploaded avatar object_key for the current user."""

    object_key: str = Field(min_length=5, max_length=255)


class LocalUploadResponse(BaseModel):
    """Confirmation envelope returned by the dev-only local R2 PUT endpoint."""

    status: str = "ok"
    object_key: str
    size_bytes: int
    content_type: str
