"""Tests for auth registration lockdown, login, refresh rotation, logout & RBAC."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.enums import UserRole
from src.core.exceptions import ForbiddenError
from src.dependencies.auth import require_roles
from src.models.user import User
from src.services.auth_service import AuthService


async def test_public_register_blocks_privileged_roles(client: AsyncClient) -> None:
    for forbidden_role in ("factory_kcs", "admin"):
        res = await client.post(
            "/api/v1/auth/register",
            json={
                "email": f"evil-{forbidden_role}@uglyfruit.supply",
                "password": "StrongPassword123!",
                "full_name": "Unauthorized Escalation",
                "role": forbidden_role,
            },
        )
        assert res.status_code == 403, (
            f"Expected 403 for role={forbidden_role}, got {res.status_code}"
        )
        assert res.json()["code"] == "SELF_SIGNUP_ROLE_FORBIDDEN"

    for removed_role in ("logistics_dispatcher", "carrier_ops", "driver_token"):
        res = await client.post(
            "/api/v1/auth/register",
            json={
                "email": f"removed-{removed_role}@uglyfruit.supply",
                "password": "StrongPassword123!",
                "full_name": "Removed Role",
                "role": removed_role,
            },
        )
        assert res.status_code == 422, (
            f"Expected 422 for removed role={removed_role}, got {res.status_code}"
        )
        assert res.json()["code"] == "VALIDATION_ERROR"


async def test_register_login_refresh_logout_and_me_flow(client: AsyncClient) -> None:
    register_payload = {
        "email": "grower@uglyfruit.supply",
        "password": "StrongPassword123!",
        "full_name": "Nguyen Van A",
        "phone": "0909111222",
        "role": "grower",
    }
    register_res = await client.post("/api/v1/auth/register", json=register_payload)
    assert register_res.status_code == 201
    user = register_res.json()
    assert user["email"] == "grower@uglyfruit.supply"
    assert user["role"] == "grower"
    assert user["phone"] == "0909111222"
    assert user["onboarding_completed"] is False
    assert user["onboarding_completed_at"] is None
    assert user["primary_org"] is None
    assert "hashed_password" not in user

    dup_res = await client.post("/api/v1/auth/register", json=register_payload)
    assert dup_res.status_code == 409
    assert dup_res.headers["content-type"].startswith("application/problem+json")
    problem = dup_res.json()
    assert problem["code"] == "EMAIL_ALREADY_EXISTS"
    assert problem["status"] == 409
    assert problem["request_id"]

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "grower@uglyfruit.supply", "password": "StrongPassword123!"},
    )
    assert login_res.status_code == 200
    tokens = login_res.json()
    assert tokens["token_type"] == "bearer"
    assert tokens["user"]["email"] == "grower@uglyfruit.supply"
    assert tokens["user"]["role"] == "grower"
    assert tokens["user"]["last_login_at"] is not None
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "grower@uglyfruit.supply"
    assert me_res.json()["onboarding_completed"] is False

    wrong_type_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert wrong_type_res.status_code == 401
    assert wrong_type_res.json()["code"] == "INVALID_TOKEN_TYPE"

    refresh_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_res.status_code == 200
    rotated = refresh_res.json()
    assert rotated["user"]["email"] == "grower@uglyfruit.supply"
    assert rotated["refresh_token"] != refresh_token
    assert rotated["access_token"] != access_token

    reuse_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert reuse_res.status_code == 401
    assert reuse_res.json()["code"] == "TOKEN_REVOKED"

    # Logout revokes both active access token and new refresh token
    logout_res = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {rotated['access_token']}"},
        json={"refresh_token": rotated["refresh_token"]},
    )
    assert logout_res.status_code == 200
    assert logout_res.json() == {"status": "ok"}

    revoked_access_me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {rotated['access_token']}"},
    )
    assert revoked_access_me.status_code == 401
    assert revoked_access_me.json()["code"] == "TOKEN_REVOKED"

    revoked_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": rotated["refresh_token"]},
    )
    assert revoked_refresh.status_code == 401
    assert revoked_refresh.json()["code"] == "TOKEN_REVOKED"


async def test_refresh_only_logout_revokes_token(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "buyer-logout@uglyfruit.supply",
            "password": "StrongPassword123!",
            "full_name": "Buyer Logout Test",
            "role": "factory_buyer",
        },
    )
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "buyer-logout@uglyfruit.supply", "password": "StrongPassword123!"},
    )
    refresh_token = login_res.json()["refresh_token"]

    # Logout with NO Authorization header (e.g. expired/missing access token)
    logout_res = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
    )
    assert logout_res.status_code == 200
    assert logout_res.json() == {"status": "ok"}

    retry_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert retry_refresh.status_code == 401
    assert retry_refresh.json()["code"] == "TOKEN_REVOKED"

    empty_logout = await client.post("/api/v1/auth/logout", json={})
    assert empty_logout.status_code == 401
    assert empty_logout.json()["code"] == "MISSING_TOKEN"


async def test_admin_provision_user_rbac(client: AsyncClient, db_session: AsyncSession) -> None:
    auth_service = AuthService(db_session)
    await auth_service.create_user(
        email="admin-prov@uglyfruit.vn",
        password="StrongPassword123!",
        full_name="Admin Prov",
        role=UserRole.ADMIN,
        mark_onboarded=True,
    )
    await auth_service.create_user(
        email="grower-prov@uglyfruit.vn",
        password="StrongPassword123!",
        full_name="Grower Prov",
        role=UserRole.GROWER,
        mark_onboarded=False,
    )

    grower_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "grower-prov@uglyfruit.vn", "password": "StrongPassword123!"},
    )
    grower_token = grower_login.json()["access_token"]
    denied = await client.post(
        "/api/v1/auth/provision-user",
        headers={"Authorization": f"Bearer {grower_token}"},
        json={
            "email": "kcs-blocked@uglyfruit.vn",
            "password": "StrongPassword123!",
            "full_name": "KCS Blocked",
            "role": "factory_kcs",
        },
    )
    assert denied.status_code == 403

    admin_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin-prov@uglyfruit.vn", "password": "StrongPassword123!"},
    )
    admin_token = admin_login.json()["access_token"]
    created = await client.post(
        "/api/v1/auth/provision-user",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "email": "kcs-new@uglyfruit.vn",
            "password": "StrongPassword123!",
            "full_name": "KCS Moi",
            "role": "factory_kcs",
            "mark_onboarded": True,
        },
    )
    assert created.status_code == 201
    assert created.json()["role"] == "factory_kcs"
    assert created.json()["onboarding_completed"] is True


async def test_auth_errors_and_validation_problem_detail(client: AsyncClient) -> None:
    missing_res = await client.get("/api/v1/auth/me")
    assert missing_res.status_code == 401
    assert missing_res.json()["code"] == "MISSING_TOKEN"

    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@uglyfruit.supply", "password": "wrong"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["code"] == "INVALID_CREDENTIALS"

    invalid_res = await client.post(
        "/api/v1/auth/register",
        json={"email": "not-an-email", "password": "123", "full_name": "A"},
    )
    assert invalid_res.status_code == 422
    problem = invalid_res.json()
    assert problem["code"] == "VALIDATION_ERROR"
    assert len(problem["errors"]) >= 2


async def test_require_roles_dependency(db_session: AsyncSession) -> None:
    _ = db_session
    checker = require_roles(UserRole.FACTORY_KCS, UserRole.ADMIN)

    kcs_user = User(
        email="kcs@example.com",
        full_name="KCS User",
        hashed_password="hashed",
        role=UserRole.FACTORY_KCS.value,
        is_active=True,
    )
    allowed = await checker(kcs_user)
    assert allowed.email == "kcs@example.com"

    grower_user = User(
        email="grower@example.com",
        full_name="Grower User",
        hashed_password="hashed",
        role=UserRole.GROWER.value,
        is_active=True,
    )
    with pytest.raises(ForbiddenError) as exc_info:
        await checker(grower_user)
    assert exc_info.value.code == "INSUFFICIENT_ROLE"


async def test_bootstrap_user_with_provision_secret(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "email": "qa-bootstrap@uglyfruit.vn",
        "password": "StrongPassword123!",
        "full_name": "QA Bootstrap",
        "role": "factory_kcs",
    }

    try:
        # Disabled when USER_PROVISION_SECRET_KEY is unset/empty
        monkeypatch.setenv("USER_PROVISION_SECRET_KEY", "")
        get_settings.cache_clear()
        disabled_res = await client.post(
            "/api/v1/auth/bootstrap-user",
            headers={"X-Provision-Secret": "anything"},
            json=payload,
        )
        assert disabled_res.status_code == 403
        assert disabled_res.json()["code"] == "PROVISIONING_DISABLED"

        # Enable with a valid test secret
        secret = "test-provision-secret-key-at-least-32-chars"
        monkeypatch.setenv("USER_PROVISION_SECRET_KEY", secret)
        get_settings.cache_clear()

        # Missing header
        missing_res = await client.post("/api/v1/auth/bootstrap-user", json=payload)
        assert missing_res.status_code == 401
        assert missing_res.json()["code"] == "MISSING_PROVISION_SECRET"

        # Wrong header
        wrong_res = await client.post(
            "/api/v1/auth/bootstrap-user",
            headers={"X-Provision-Secret": "wrong-secret"},
            json=payload,
        )
        assert wrong_res.status_code == 403
        assert wrong_res.json()["code"] == "INVALID_PROVISION_SECRET"

        # Valid header creates factory_kcs user marked onboarded
        created_qa = await client.post(
            "/api/v1/auth/bootstrap-user",
            headers={"X-Provision-Secret": secret},
            json=payload,
        )
        assert created_qa.status_code == 201
        qa_user = created_qa.json()
        assert qa_user["email"] == "qa-bootstrap@uglyfruit.vn"
        assert qa_user["role"] == "factory_kcs"
        assert qa_user["onboarding_completed"] is True

        # Login succeeds with the bootstrapped QA user
        qa_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "qa-bootstrap@uglyfruit.vn", "password": "StrongPassword123!"},
        )
        assert qa_login.status_code == 200
        assert qa_login.json()["user"]["role"] == "factory_kcs"

        # Valid header also creates admin user
        created_admin = await client.post(
            "/api/v1/auth/bootstrap-user",
            headers={"X-Provision-Secret": secret},
            json={
                "email": "admin-bootstrap@uglyfruit.vn",
                "password": "StrongPassword123!",
                "full_name": "Admin Bootstrap",
                "role": "admin",
            },
        )
        assert created_admin.status_code == 201
        assert created_admin.json()["role"] == "admin"
        assert created_admin.json()["onboarding_completed"] is True

        # Duplicate email with valid secret returns 409
        dup_res = await client.post(
            "/api/v1/auth/bootstrap-user",
            headers={"X-Provision-Secret": secret},
            json=payload,
        )
        assert dup_res.status_code == 409
        assert dup_res.json()["code"] == "EMAIL_ALREADY_EXISTS"
    finally:
        get_settings.cache_clear()
