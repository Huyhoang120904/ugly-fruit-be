"""Tests for auth registration, login, refresh rotation, logout revocation, and RBAC."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.constants import UserRole
from src.auth.dependencies import require_roles
from src.auth.models import User
from src.core.exceptions import ForbiddenError


async def test_register_login_refresh_logout_and_me_flow(client: AsyncClient) -> None:
    register_payload = {
        "email": "qa@uglyfruit.supply",
        "password": "StrongPassword123!",
        "full_name": "Nguyen Van A",
        "role": "qa_reviewer",
    }
    register_res = await client.post("/api/v1/auth/register", json=register_payload)
    assert register_res.status_code == 201
    user = register_res.json()
    assert user["email"] == "qa@uglyfruit.supply"
    assert user["role"] == "qa_reviewer"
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
        json={"email": "qa@uglyfruit.supply", "password": "StrongPassword123!"},
    )
    assert login_res.status_code == 200
    tokens = login_res.json()
    assert tokens["token_type"] == "bearer"
    assert tokens["user"]["email"] == "qa@uglyfruit.supply"
    assert tokens["user"]["role"] == "qa_reviewer"
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "qa@uglyfruit.supply"

    wrong_type_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert wrong_type_res.status_code == 401
    assert wrong_type_res.json()["code"] == "INVALID_TOKEN_TYPE"

    # Refresh rotates old refresh token into a new pair and returns user profile
    refresh_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_res.status_code == 200
    rotated = refresh_res.json()
    assert rotated["user"]["email"] == "qa@uglyfruit.supply"
    assert rotated["refresh_token"] != refresh_token
    assert rotated["access_token"] != access_token

    # Reusing rotated refresh token fails with 401 TOKEN_REVOKED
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
    checker = require_roles(UserRole.QA_REVIEWER, UserRole.ADMIN)

    qa_user = User(
        email="qa@example.com",
        full_name="QA User",
        hashed_password="hashed",
        role=UserRole.QA_REVIEWER.value,
        is_active=True,
    )
    allowed = await checker(qa_user)
    assert allowed.email == "qa@example.com"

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
