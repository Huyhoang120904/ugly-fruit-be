"""Authentication HTTP routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.dependencies import bearer_scheme, get_current_user
from src.auth.models import User
from src.auth.schemas import (
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshTokenRequest,
    TokenPair,
    UserCreate,
    UserRead,
)
from src.auth.service import (
    authenticate_user,
    issue_token_pair,
    logout_session,
    refresh_session,
    register_user,
)
from src.core.database import get_db

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(
    payload: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    """Create a new user account."""
    user = await register_user(db, payload)
    return UserRead.model_validate(user)


@router.post("/login", response_model=TokenPair)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenPair:
    """Authenticate by email/password and return a JWT token pair with user profile."""
    user = await authenticate_user(db, str(payload.email), payload.password)
    return issue_token_pair(user)


@router.post("/refresh", response_model=TokenPair)
async def refresh(
    payload: RefreshTokenRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenPair:
    """Rotate a valid refresh JWT into a new access/refresh token pair."""
    return await refresh_session(db, payload.refresh_token)


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    _current_user: Annotated[User, Depends(get_current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
    payload: Annotated[LogoutRequest | None, Body()] = None,
) -> LogoutResponse:
    """Revoke current access token and optional refresh token."""
    await logout_session(
        db,
        access_token=credentials.credentials if credentials is not None else None,
        refresh_token=payload.refresh_token if payload is not None else None,
    )
    return LogoutResponse(status="ok")


@router.get("/me", response_model=UserRead)
async def read_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserRead:
    """Return the currently authenticated user profile."""
    return UserRead.model_validate(current_user)
