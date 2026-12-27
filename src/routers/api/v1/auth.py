"""API v1 authentication & provisioning HTTP routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, status
from fastapi.security import HTTPAuthorizationCredentials

from src.core.enums import UserRole
from src.core.exceptions import UnauthorizedError
from src.dependencies.auth import bearer_scheme, get_current_user, require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.auth import (
    AdminProvisionUserRequest,
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshTokenRequest,
    TokenPair,
    UserCreate,
    UserRead,
)
from src.services.auth_service import AuthService, to_user_read

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(payload: UserCreate, db: DbSession) -> UserRead:
    """Self-register a public grower or factory_buyer account (blocks privileged roles)."""
    service = AuthService(db)
    user = await service.register_public(payload)
    return to_user_read(user)


@router.post(
    "/provision-user",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
)
async def provision_user(
    payload: AdminProvisionUserRequest,
    db: DbSession,
    _admin: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> UserRead:
    """Admin-only endpoint to provision internal or QC/QA (factory_kcs) scoped accounts."""
    service = AuthService(db)
    user = await service.provision_user(payload)
    return to_user_read(user)


@router.post("/login", response_model=TokenPair)
async def login(payload: LoginRequest, db: DbSession) -> TokenPair:
    """Authenticate by email/password and return a JWT token pair with user identity profile."""
    service = AuthService(db)
    user = await service.authenticate(str(payload.email), payload.password)
    return service.issue_tokens(user)


@router.post("/refresh", response_model=TokenPair)
async def refresh(payload: RefreshTokenRequest, db: DbSession) -> TokenPair:
    """Rotate a valid refresh JWT into a new access/refresh token pair."""
    service = AuthService(db)
    return await service.refresh_tokens(payload.refresh_token)


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbSession,
    payload: Annotated[LogoutRequest | None, Body()] = None,
) -> LogoutResponse:
    """Revoke access and/or refresh tokens idempotently (fixes refresh-only logout SEC-04)."""
    access_token = (
        credentials.credentials
        if credentials is not None and credentials.scheme.lower() == "bearer"
        else None
    )
    refresh_token = payload.refresh_token if payload is not None else None

    if not access_token and not refresh_token:
        raise UnauthorizedError("Missing access or refresh token for logout.", code="MISSING_TOKEN")

    service = AuthService(db)
    await service.logout(access_token=access_token, refresh_token=refresh_token)
    return LogoutResponse(status="ok")


@router.get("/me", response_model=UserRead)
async def read_me(
    current_user: Annotated[User, Depends(get_current_user)],
    db: DbSession,
) -> UserRead:
    """Return the currently authenticated user profile with primary organization & scope."""
    service = AuthService(db)
    loaded = await service.get_user_with_identity(current_user.id)
    return to_user_read(loaded if loaded is not None else current_user)
