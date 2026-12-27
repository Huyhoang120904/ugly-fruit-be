"""Cloudflare R2 S3-compatible presigned PUT storage service (with local dev emulator)."""

import hashlib
import hmac
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from src.core.config import Settings, get_settings
from src.core.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from src.core.logging import get_logger
from src.schemas.media import MediaPurpose, PresignUploadRequest, PresignUploadResponse
from src.utils.identifiers import generate_ulid

logger = get_logger(__name__)

ALLOWED_CONTENT_TYPE = "image/webp"
WEBP_RIFF_PREFIX = b"RIFF"
WEBP_MARKER = b"WEBP"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

PURPOSE_PREFIXES: dict[MediaPurpose, str] = {
    "avatar": "avatars",
    "lot_photo": "lots",
    "qc_photo": "qc",
    "org_logo": "orgs",
}


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _get_signing_key(secret_key: str, date_stamp: str, region: str, service: str) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _encode_object_key(object_key: str) -> str:
    return "/".join(quote(seg, safe="-_.~") for seg in object_key.split("/"))


def _build_r2_presigned_put_url(
    *,
    endpoint: str,
    bucket: str,
    access_key: str,
    secret_key: str,
    object_key: str,
    content_type: str,
    expires_in: int,
    now: datetime | None = None,
) -> str:
    """Build an AWS SigV4 presigned PUT URL compatible with Cloudflare R2."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = current.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]
    region = "auto"
    service = "s3"
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"

    parsed = urlsplit(endpoint)
    host = parsed.netloc
    canonical_uri = f"/{quote(bucket, safe='-_.~')}/{_encode_object_key(object_key)}"

    params = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key}/{credential_scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_in),
        "X-Amz-SignedHeaders": "content-type;host",
    }
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items())
    )
    canonical_headers = f"content-type:{content_type}\nhost:{host}\n"
    canonical_request = "\n".join(
        [
            "PUT",
            canonical_uri,
            canonical_query,
            canonical_headers,
            "content-type;host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _get_signing_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    return f"{endpoint.rstrip('/')}{canonical_uri}?{canonical_query}&X-Amz-Signature={signature}"


def _build_r2_signed_headers(
    *,
    method: str,
    endpoint: str,
    bucket: str,
    access_key: str,
    secret_key: str,
    object_key: str,
    now: datetime | None = None,
) -> tuple[str, dict[str, str]]:
    """Build URL and AWS SigV4 Authorization headers for R2 HEAD/GET/DELETE requests."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = current.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]
    region = "auto"
    service = "s3"
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"

    parsed = urlsplit(endpoint)
    host = parsed.netloc
    canonical_uri = f"/{quote(bucket, safe='-_.~')}/{_encode_object_key(object_key)}"
    canonical_headers = f"host:{host}\nx-amz-content-sha256:{EMPTY_SHA256}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            EMPTY_SHA256,
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _get_signing_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return (
        f"{endpoint.rstrip('/')}{canonical_uri}",
        {
            "x-amz-date": amz_date,
            "x-amz-content-sha256": EMPTY_SHA256,
            "Authorization": auth_header,
        },
    )


def _sign_local_upload(secret: str, object_key: str, exp: int, max_size: int) -> str:
    msg = f"PUT|{object_key}|{exp}|{max_size}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def is_valid_webp_bytes(data: bytes) -> bool:
    """Validate RIFF....WEBP container magic header bytes."""
    return len(data) >= 12 and data[:4] == WEBP_RIFF_PREFIX and data[8:12] == WEBP_MARKER


class R2StorageService:
    """Handles WebP direct-upload presigning, verification, reads, and cleanup."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def local_root(self) -> Path:
        return Path(self.settings.LOCAL_MEDIA_ROOT).resolve()

    def validate_object_key_safe(self, object_key: str) -> str:
        """Ensure object key is normalized, traversal-free, and ends with .webp."""
        cleaned = object_key.strip()
        if (
            not cleaned
            or cleaned.startswith("/")
            or "\\" in cleaned
            or ".." in cleaned.split("/")
            or any(ord(ch) < 32 for ch in cleaned)
            or not cleaned.lower().endswith(".webp")
        ):
            raise BadRequestError("Khóa đối tượng ảnh không hợp lệ.", code="INVALID_OBJECT_KEY")
        return cleaned

    def validate_avatar_key_owner(self, object_key: str, user_id: uuid.UUID) -> str:
        """Ensure the avatar object_key strictly belongs to the authenticated user."""
        safe = self.validate_object_key_safe(object_key)
        expected_prefix = f"avatars/{user_id}/"
        if not safe.startswith(expected_prefix):
            raise ForbiddenError(
                "Bạn không có quyền sử dụng ảnh đại diện này.",
                code="AVATAR_KEY_FORBIDDEN",
            )
        return safe

    def _resolve_local_path(self, object_key: str) -> Path:
        safe = self.validate_object_key_safe(object_key)
        root = self.local_root
        target = (root / safe).resolve()
        if not target.is_relative_to(root):
            raise BadRequestError("Khóa đối tượng ảnh không hợp lệ.", code="INVALID_OBJECT_KEY")
        return target

    def build_public_url(self, object_key: str | None) -> str | None:
        """Build public read URL for an object_key (R2 CDN/public URL or local proxy)."""
        if not object_key:
            return None
        clean_key = object_key.strip().lstrip("/")
        if not clean_key:
            return None
        public_base = (self.settings.R2_PUBLIC_BASE_URL or "").strip().rstrip("/")
        if self.settings.r2_configured and public_base:
            return f"{public_base}/{_encode_object_key(clean_key)}"
        return f"{self.settings.API_V1_PREFIX.rstrip('/')}/media/objects/{clean_key}"

    def create_presigned_upload(
        self,
        *,
        user_id: uuid.UUID,
        payload: PresignUploadRequest,
    ) -> PresignUploadResponse:
        """Issue a direct WebP PUT upload URL for Cloudflare R2 or local dev emulator."""
        content_type = payload.content_type.strip().lower().split(";", 1)[0].strip()
        if content_type != ALLOWED_CONTENT_TYPE:
            raise BadRequestError(
                "Chỉ hỗ trợ ảnh định dạng WebP (image/webp).",
                code="UNSUPPORTED_MEDIA_TYPE",
            )

        max_bytes = self.settings.MEDIA_MAX_UPLOAD_BYTES
        if payload.size_bytes > max_bytes:
            raise BadRequestError(
                "Kích thước ảnh không được vượt quá 10 MB.",
                code="FILE_TOO_LARGE",
            )

        prefix = PURPOSE_PREFIXES[payload.purpose]
        object_key = f"{prefix}/{user_id}/{generate_ulid()}.webp"
        expires_in = self.settings.R2_PRESIGN_EXPIRES_SECONDS
        public_url = self.build_public_url(object_key) or ""

        if self.settings.r2_configured:
            endpoint = self.settings.r2_endpoint
            bucket = (self.settings.R2_BUCKET_NAME or "").strip()
            access_key = (self.settings.R2_ACCESS_KEY_ID or "").strip()
            secret_key = (self.settings.R2_SECRET_ACCESS_KEY or "").strip()
            assert endpoint is not None
            upload_url = _build_r2_presigned_put_url(
                endpoint=endpoint,
                bucket=bucket,
                access_key=access_key,
                secret_key=secret_key,
                object_key=object_key,
                content_type=ALLOWED_CONTENT_TYPE,
                expires_in=expires_in,
            )
            return PresignUploadResponse(
                upload_url=upload_url,
                upload_headers={"Content-Type": ALLOWED_CONTENT_TYPE},
                object_key=object_key,
                public_url=public_url,
                expires_in=expires_in,
                max_size_bytes=max_bytes,
                storage_backend="cloudflare_r2",
            )

        if self.settings.APP_ENV == "production":
            raise ServiceUnavailableError(
                "Cloudflare R2 chưa được cấu hình.",
                code="R2_NOT_CONFIGURED",
            )

        exp = int(time.time()) + expires_in
        sig = _sign_local_upload(self.settings.JWT_SECRET_KEY, object_key, exp, max_bytes)
        api_prefix = self.settings.API_V1_PREFIX.rstrip("/")
        upload_url = (
            f"{api_prefix}/media/local-upload/{object_key}?exp={exp}&max_size={max_bytes}&sig={sig}"
        )
        return PresignUploadResponse(
            upload_url=upload_url,
            upload_headers={"Content-Type": ALLOWED_CONTENT_TYPE},
            object_key=object_key,
            public_url=public_url,
            expires_in=expires_in,
            max_size_bytes=max_bytes,
            storage_backend="local_dev_r2_emulator",
        )

    def save_local_upload(
        self,
        *,
        object_key: str,
        content_type: str,
        data: bytes,
        exp: int,
        max_size: int,
        sig: str,
    ) -> int:
        """Persist a WebP upload into the local dev emulator after HMAC & magic validation."""
        if self.settings.APP_ENV == "production":
            raise ForbiddenError(
                "Local upload emulator bị tắt ở môi trường production.",
                code="LOCAL_UPLOAD_DISABLED",
            )

        safe_key = self.validate_object_key_safe(object_key)
        expected_sig = _sign_local_upload(self.settings.JWT_SECRET_KEY, safe_key, exp, max_size)
        if not hmac.compare_digest(sig.encode("utf-8"), expected_sig.encode("utf-8")):
            raise ForbiddenError("Chữ ký upload không hợp lệ.", code="INVALID_UPLOAD_SIGNATURE")
        if int(time.time()) > exp:
            raise ForbiddenError("Liên kết upload đã hết hạn.", code="UPLOAD_URL_EXPIRED")

        normalized_ct = content_type.strip().lower().split(";", 1)[0].strip()
        if normalized_ct != ALLOWED_CONTENT_TYPE:
            raise BadRequestError(
                "Chỉ hỗ trợ ảnh định dạng WebP (image/webp).",
                code="UNSUPPORTED_MEDIA_TYPE",
            )

        limit = min(max_size, self.settings.MEDIA_MAX_UPLOAD_BYTES)
        if len(data) <= 0 or len(data) > limit:
            raise BadRequestError(
                "Kích thước ảnh không hợp lệ hoặc vượt quá 10 MB.",
                code="FILE_TOO_LARGE",
            )

        if not is_valid_webp_bytes(data):
            raise BadRequestError(
                "Nội dung tệp không phải ảnh WebP hợp lệ.",
                code="INVALID_WEBP_IMAGE",
            )

        target = self._resolve_local_path(safe_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return len(data)

    async def verify_uploaded_object(
        self,
        object_key: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[int, str]:
        """Confirm an uploaded WebP object exists and satisfies MIME + size constraints."""
        safe_key = self.validate_object_key_safe(object_key)
        max_bytes = self.settings.MEDIA_MAX_UPLOAD_BYTES

        if self.settings.r2_configured:
            endpoint = self.settings.r2_endpoint
            bucket = (self.settings.R2_BUCKET_NAME or "").strip()
            access_key = (self.settings.R2_ACCESS_KEY_ID or "").strip()
            secret_key = (self.settings.R2_SECRET_ACCESS_KEY or "").strip()
            assert endpoint is not None
            url, headers = _build_r2_signed_headers(
                method="HEAD",
                endpoint=endpoint,
                bucket=bucket,
                access_key=access_key,
                secret_key=secret_key,
                object_key=safe_key,
            )
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(timeout=10.0)
            try:
                response = await client.head(url, headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("r2_head_failed", error_type=type(exc).__name__)
                raise ServiceUnavailableError(
                    "Không thể xác minh ảnh trên Cloudflare R2.",
                    code="R2_UNAVAILABLE",
                ) from exc
            finally:
                if owns_client:
                    await client.aclose()

            if response.status_code == 404:
                raise NotFoundError(
                    "Không tìm thấy ảnh đã tải lên trên Cloudflare R2.",
                    code="MEDIA_OBJECT_NOT_FOUND",
                )
            if response.status_code != 200:
                raise ServiceUnavailableError(
                    "Không thể xác minh ảnh trên Cloudflare R2.",
                    code="R2_UNAVAILABLE",
                )
            ct = response.headers.get("content-type", "").lower().split(";", 1)[0].strip()
            if ct != ALLOWED_CONTENT_TYPE:
                raise BadRequestError(
                    "Ảnh trên R2 không phải định dạng image/webp.",
                    code="UNSUPPORTED_MEDIA_TYPE",
                )
            size_header = response.headers.get("content-length")
            size_bytes = int(size_header) if size_header and size_header.isdigit() else 0
            if size_bytes > max_bytes:
                raise BadRequestError(
                    "Kích thước ảnh trên R2 vượt quá 10 MB.",
                    code="FILE_TOO_LARGE",
                )
            return size_bytes, ct

        target = self._resolve_local_path(safe_key)
        if not target.is_file():
            raise NotFoundError(
                "Không tìm thấy tệp ảnh đã tải lên.",
                code="MEDIA_OBJECT_NOT_FOUND",
            )
        raw = target.read_bytes()
        if len(raw) > max_bytes:
            raise BadRequestError("Kích thước ảnh vượt quá 10 MB.", code="FILE_TOO_LARGE")
        if not is_valid_webp_bytes(raw):
            raise BadRequestError(
                "Tệp đã lưu không phải ảnh WebP hợp lệ.",
                code="INVALID_WEBP_IMAGE",
            )
        return len(raw), ALLOWED_CONTENT_TYPE

    async def read_object_bytes(
        self,
        object_key: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[bytes, str]:
        """Read WebP object bytes from R2 or local dev emulator."""
        safe_key = self.validate_object_key_safe(object_key)
        if self.settings.r2_configured:
            endpoint = self.settings.r2_endpoint
            bucket = (self.settings.R2_BUCKET_NAME or "").strip()
            access_key = (self.settings.R2_ACCESS_KEY_ID or "").strip()
            secret_key = (self.settings.R2_SECRET_ACCESS_KEY or "").strip()
            assert endpoint is not None
            url, headers = _build_r2_signed_headers(
                method="GET",
                endpoint=endpoint,
                bucket=bucket,
                access_key=access_key,
                secret_key=secret_key,
                object_key=safe_key,
            )
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(timeout=10.0)
            try:
                response = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("r2_get_failed", error_type=type(exc).__name__)
                raise ServiceUnavailableError(
                    "Không thể tải ảnh từ Cloudflare R2.",
                    code="R2_UNAVAILABLE",
                ) from exc
            finally:
                if owns_client:
                    await client.aclose()

            if response.status_code == 404:
                raise NotFoundError("Không tìm thấy ảnh.", code="MEDIA_OBJECT_NOT_FOUND")
            if response.status_code != 200:
                raise ServiceUnavailableError(
                    "Không thể tải ảnh từ Cloudflare R2.",
                    code="R2_UNAVAILABLE",
                )
            ct = response.headers.get("content-type") or ALLOWED_CONTENT_TYPE
            return response.content, ct

        target = self._resolve_local_path(safe_key)
        if not target.is_file():
            raise NotFoundError("Không tìm thấy ảnh.", code="MEDIA_OBJECT_NOT_FOUND")
        return target.read_bytes(), ALLOWED_CONTENT_TYPE

    async def delete_object(
        self,
        object_key: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Best-effort object removal from R2 or local dev emulator."""
        try:
            safe_key = self.validate_object_key_safe(object_key)
        except BadRequestError:
            return

        if self.settings.r2_configured:
            endpoint = self.settings.r2_endpoint
            bucket = (self.settings.R2_BUCKET_NAME or "").strip()
            access_key = (self.settings.R2_ACCESS_KEY_ID or "").strip()
            secret_key = (self.settings.R2_SECRET_ACCESS_KEY or "").strip()
            assert endpoint is not None
            url, headers = _build_r2_signed_headers(
                method="DELETE",
                endpoint=endpoint,
                bucket=bucket,
                access_key=access_key,
                secret_key=secret_key,
                object_key=safe_key,
            )
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(timeout=10.0)
            try:
                response = await client.delete(url, headers=headers)
                if response.status_code not in (200, 204, 404):
                    logger.warning(
                        "r2_delete_unexpected_status",
                        status_code=response.status_code,
                    )
            except httpx.HTTPError as exc:
                logger.warning("r2_delete_failed", error_type=type(exc).__name__)
            finally:
                if owns_client:
                    await client.aclose()
            return

        try:
            target = self._resolve_local_path(safe_key)
            if target.is_file():
                target.unlink()
        except OSError as exc:
            logger.warning("local_media_delete_failed", error_type=type(exc).__name__)
