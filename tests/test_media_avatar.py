"""Tests for Cloudflare R2 presigned uploads, WebP validation, and avatar flow."""

from pathlib import Path

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings, get_settings
from src.core.enums import UserRole
from src.schemas.media import PresignUploadRequest
from src.services.auth_service import AuthService
from src.services.r2_storage_service import R2StorageService


def _minimal_webp_bytes(extra: bytes = b"\x00\x00\x00\x00") -> bytes:
    chunk = b"VP8 " + len(extra).to_bytes(4, "little") + extra
    body = b"WEBP" + chunk
    return b"RIFF" + len(body).to_bytes(4, "little") + body


async def _create_and_login(
    client: AsyncClient, db_session: AsyncSession, email: str
) -> tuple[str, dict[str, str]]:
    user = await AuthService(db_session).create_user(
        email=email,
        password="StrongPassword123!",
        full_name="Avatar User",
        role=UserRole.GROWER,
        mark_onboarded=True,
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    token = str(login.json()["access_token"])
    return str(user.id), {"Authorization": f"Bearer {token}"}


async def test_presign_validation_and_r2_sigv4(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, headers = await _create_and_login(client, db_session, "r2-val@uglyfruit.vn")

    # Reject non-WebP content type
    bad_type = await client.post(
        "/api/v1/media/presign-upload",
        headers=headers,
        json={"purpose": "avatar", "content_type": "image/jpeg", "size_bytes": 1024},
    )
    assert bad_type.status_code == 400
    assert bad_type.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"

    # Reject > 10 MB
    too_large = await client.post(
        "/api/v1/media/presign-upload",
        headers=headers,
        json={
            "purpose": "avatar",
            "content_type": "image/webp",
            "size_bytes": 10 * 1024 * 1024 + 1,
        },
    )
    assert too_large.status_code == 400
    assert too_large.json()["code"] == "FILE_TOO_LARGE"

    # Production without R2 credentials returns 503
    try:
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("JWT_SECRET_KEY", "prod-secret-value-at-least-32-chars-long-ok")
        monkeypatch.setenv("R2_ACCOUNT_ID", "")
        monkeypatch.setenv("R2_ACCESS_KEY_ID", "")
        monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "")
        monkeypatch.setenv("R2_BUCKET_NAME", "")
        get_settings.cache_clear()
        prod_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "r2-val@uglyfruit.vn", "password": "StrongPassword123!"},
        )
        assert prod_login.status_code == 200
        prod_headers = {"Authorization": f"Bearer {prod_login.json()['access_token']}"}
        unconf = await client.post(
            "/api/v1/media/presign-upload",
            headers=prod_headers,
            json={"purpose": "avatar", "content_type": "image/webp", "size_bytes": 2048},
        )
        assert unconf.status_code == 503
        assert unconf.json()["code"] == "R2_NOT_CONFIGURED"
    finally:
        get_settings.cache_clear()

    # Real R2 SigV4 URL generation + HEAD/DELETE signing
    r2_settings = Settings(
        R2_ACCOUNT_ID="acct123",
        R2_ACCESS_KEY_ID="ak_test",
        R2_SECRET_ACCESS_KEY="sk_test",
        R2_BUCKET_NAME="uglyfruit-media",
        R2_PUBLIC_BASE_URL="https://cdn.uglyfruit.supply",
    )
    store = R2StorageService(settings=r2_settings)
    import uuid

    presign = store.create_presigned_upload(
        user_id=uuid.UUID(user_id),
        payload=PresignUploadRequest(
            purpose="avatar",
            content_type="image/webp",
            size_bytes=2048,
        ),
    )
    assert presign.storage_backend == "cloudflare_r2"
    assert presign.upload_url.startswith(
        "https://acct123.r2.cloudflarestorage.com/uglyfruit-media/avatars/"
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in presign.upload_url
    assert "X-Amz-SignedHeaders=content-type%3Bhost" in presign.upload_url
    assert "X-Amz-Signature=" in presign.upload_url
    assert presign.public_url == f"https://cdn.uglyfruit.supply/{presign.object_key}"

    seen_methods: list[str] = []

    def r2_handler(request: httpx.Request) -> httpx.Response:
        seen_methods.append(request.method)
        assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
        if request.method == "HEAD":
            return httpx.Response(
                200,
                headers={"content-type": "image/webp", "content-length": "2048"},
            )
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(r2_handler)) as mock_client:
        size_bytes, ct = await store.verify_uploaded_object(
            presign.object_key, http_client=mock_client
        )
        await store.delete_object(presign.object_key, http_client=mock_client)
    assert (size_bytes, ct) == (2048, "image/webp")
    assert seen_methods == ["HEAD", "DELETE"]


async def test_local_emulator_avatar_flow_and_idor_guard(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
        monkeypatch.setenv("R2_ACCOUNT_ID", "")
        monkeypatch.setenv("R2_ACCESS_KEY_ID", "")
        monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "")
        monkeypatch.setenv("R2_BUCKET_NAME", "")
        get_settings.cache_clear()

        _, headers_a = await _create_and_login(client, db_session, "avatar-a@uglyfruit.vn")
        _, headers_b = await _create_and_login(client, db_session, "avatar-b@uglyfruit.vn")
        webp_1 = _minimal_webp_bytes(b"\x01\x02\x03\x04")
        webp_2 = _minimal_webp_bytes(b"\x05\x06\x07\x08")

        presign_res = await client.post(
            "/api/v1/media/presign-upload",
            headers=headers_a,
            json={"purpose": "avatar", "content_type": "image/webp", "size_bytes": len(webp_1)},
        )
        assert presign_res.status_code == 200
        presign_1 = presign_res.json()
        assert presign_1["storage_backend"] == "local_dev_r2_emulator"

        # Tampered signature rejected
        tampered_url = presign_1["upload_url"].replace("sig=", "sig=deadbeef")
        bad_sig = await client.put(
            tampered_url,
            content=webp_1,
            headers={"Content-Type": "image/webp"},
        )
        assert bad_sig.status_code == 403
        assert bad_sig.json()["code"] == "INVALID_UPLOAD_SIGNATURE"

        # Fake non-WebP bytes rejected
        fake_bytes = await client.put(
            presign_1["upload_url"],
            content=b"not-a-real-webp-image",
            headers={"Content-Type": "image/webp"},
        )
        assert fake_bytes.status_code == 400
        assert fake_bytes.json()["code"] == "INVALID_WEBP_IMAGE"

        # Valid upload succeeds
        put_res = await client.put(
            presign_1["upload_url"],
            content=webp_1,
            headers={"Content-Type": "image/webp"},
        )
        assert put_res.status_code == 200

        # Confirm avatar for user A
        confirm_1 = await client.put(
            "/api/v1/auth/me/avatar",
            headers=headers_a,
            json={"object_key": presign_1["object_key"]},
        )
        assert confirm_1.status_code == 200
        user_a = confirm_1.json()
        assert user_a["avatar_key"] == presign_1["object_key"]
        assert user_a["avatar_url"] == presign_1["public_url"]

        # GET /auth/me includes avatar_url and GET object streams image/webp
        me_res = await client.get("/api/v1/auth/me", headers=headers_a)
        assert me_res.status_code == 200
        assert me_res.json()["avatar_url"] == presign_1["public_url"]

        obj_res = await client.get(user_a["avatar_url"])
        assert obj_res.status_code == 200
        assert obj_res.headers["content-type"] == "image/webp"
        assert obj_res.content == webp_1

        # Cross-user IDOR blocked
        idor_res = await client.put(
            "/api/v1/auth/me/avatar",
            headers=headers_b,
            json={"object_key": presign_1["object_key"]},
        )
        assert idor_res.status_code == 403
        assert idor_res.json()["code"] == "AVATAR_KEY_FORBIDDEN"

        # Replace avatar cleans up previous file
        presign_2 = (
            await client.post(
                "/api/v1/media/presign-upload",
                headers=headers_a,
                json={"purpose": "avatar", "content_type": "image/webp", "size_bytes": len(webp_2)},
            )
        ).json()
        await client.put(
            presign_2["upload_url"],
            content=webp_2,
            headers={"Content-Type": "image/webp"},
        )
        confirm_2 = await client.put(
            "/api/v1/auth/me/avatar",
            headers=headers_a,
            json={"object_key": presign_2["object_key"]},
        )
        assert confirm_2.status_code == 200
        assert (await client.get(presign_1["public_url"])).status_code == 404
        assert (await client.get(presign_2["public_url"])).status_code == 200

        # Delete avatar clears user field and removes stored file
        del_res = await client.delete("/api/v1/auth/me/avatar", headers=headers_a)
        assert del_res.status_code == 200
        assert del_res.json()["avatar_key"] is None
        assert del_res.json()["avatar_url"] is None
        assert (await client.get(presign_2["public_url"])).status_code == 404
    finally:
        get_settings.cache_clear()
