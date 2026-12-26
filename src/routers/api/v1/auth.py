"""API v1 authentication HTTP routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, status
from fastapi.security import HTTPAuthorizationCredentials

from src.dependencies.auth import bearer_scheme, get_current_user
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshTokenRequest,
    TokenPair,
    UserCreate,
    UserRead,
)
from src.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(payload: UserCreate, db: DbSession) -> UserRead:
    """Create a new user account."""
    service = AuthService(db)
    user = await service.register(payload)
    return UserRead.model_validate(user)


@router.post("/login", response_model=TokenPair)
async def login(payload: LoginRequest, db: DbSession) -> TokenPair:
    """Authenticate by email/password and return a JWT token pair with user profile."""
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
    _current_user: Annotated[User, Depends(get_current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbSession,
    payload: Annotated[LogoutRequest | None, Body()] = None,
) -> LogoutResponse:
    """Revoke current access token and optional refresh token."""
    service = AuthService(db)
    await service.logout(
        access_token=credentials.credentials if credentials is not None else None,
        refresh_token=payload.refresh_token if payload is not None else None,
    )
    return LogoutResponse(status="ok")


@router.get("/me", response_model=UserRead)
async def read_me(current_user: Annotated[User, Depends(get_current_user)]) -> UserRead:
    """Return the currently authenticated user profile."""
    return UserRead.model_validate(current_user)
