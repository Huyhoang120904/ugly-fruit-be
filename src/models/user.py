"""SQLAlchemy 2.0 User and RevokedToken models."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin, utc_now
from src.core.enums import UserRole

if TYPE_CHECKING:
    from src.models.identity import Organization, OrganizationMember


class User(TimestampMixin, Base):
    """Platform user account."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('grower', 'factory_buyer', 'factory_kcs', 'admin')",
            name="role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(32),
        index=True,
        nullable=False,
        default=UserRole.GROWER.value,
    )
    phone: Mapped[str | None] = mapped_column(String(24), nullable=True)
    avatar_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    primary_org_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    primary_org: Mapped["Organization | None"] = relationship(
        "Organization",
        foreign_keys=[primary_org_id],
    )
    memberships: Mapped[list["OrganizationMember"]] = relationship(
        "OrganizationMember",
        back_populates="user",
    )


class RevokedToken(Base):
    """Persistent revocation blocklist for rotated refresh tokens and logged-out JWTs."""

    __tablename__ = "revoked_tokens"
    __table_args__ = (CheckConstraint("token_type IN ('access', 'refresh')", name="token_type"),)

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_type: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    revoked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=func.now(),
        nullable=False,
    )
