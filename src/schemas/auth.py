"""Pydantic v2 DTOs for authentication and identity endpoints."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from src.core.enums import MemberRole, OrgStatus, OrgType, UserRole


class UserCreate(BaseModel):
    """Request payload for public user registration (restricted to grower / factory_buyer)."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=24)
    role: UserRole = UserRole.GROWER


class AdminProvisionUserRequest(BaseModel):
    """Request payload for admin provisioning of internal or QC/QA (factory_kcs) users."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=24)
    role: UserRole
    organization_id: uuid.UUID | None = None
    member_role: MemberRole | None = None
    scoped_factory_id: uuid.UUID | None = None
    scoped_collection_point_id: uuid.UUID | None = None
    mark_onboarded: bool = True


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


class OrganizationSummary(BaseModel):
    """Compact organization summary embedded on authenticated user & onboarding responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_code: str
    name: str
    org_type: OrgType
    tax_code: str | None = None
    establishment_code: str | None = None
    contact_phone: str | None = None
    address_detail: str | None = None
    province: str
    commune: str | None = None
    is_verified: bool
    status: OrgStatus


class OrganizationMemberSummary(BaseModel):
    """Compact organization membership & factory/collection-point scope summary."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    member_role: MemberRole
    scoped_factory_id: uuid.UUID | None = None
    scoped_collection_point_id: uuid.UUID | None = None
    is_primary: bool
    is_active: bool


class UserRead(BaseModel):
    """Public-to-authenticated representation of a user account and primary identity scope."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    phone: str | None = None
    avatar_key: str | None = None
    avatar_url: str | None = None
    role: UserRole
    primary_org_id: uuid.UUID | None = None
    is_active: bool
    last_login_at: datetime | None = None
    onboarding_completed: bool = False
    onboarding_completed_at: datetime | None = None
    primary_org: OrganizationSummary | None = None
    membership: OrganizationMemberSummary | None = None
    created_at: datetime
    updated_at: datetime


class TokenPair(BaseModel):
    """JWT access and refresh token pair paired with the authenticated user."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserRead
