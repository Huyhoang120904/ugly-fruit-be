"""Pydantic v2 DTOs for authentication endpoints."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from src.auth.constants import UserRole


class UserCreate(BaseModel):
    """Request payload for user registration."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    role: UserRole = UserRole.GROWER


class LoginRequest(BaseModel):
    """Request payload for email/password authentication."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshTokenRequest(BaseModel):
    """Request payload for rotating a refresh JWT into a new token pair."""

    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    """Optional logout payload carrying the client's refresh JWT for revocation."""

    refresh_token: str | None = Field(default=None, min_length=1)


class LogoutResponse(BaseModel):
    """Confirmation envelope returned by logout."""

    status: str = "ok"


class UserRead(BaseModel):
    """Public representation of a user account."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TokenPair(BaseModel):
    """JWT access and refresh token pair paired with the authenticated user."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserRead
