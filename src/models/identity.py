"""SQLAlchemy 2.0 Domain 1 Identity, Organization, and Facility models."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin, utc_now
from src.core.enums import (
    CollectionPointType,
    OrgStatus,
)

if TYPE_CHECKING:
    from src.models.user import User

JSONPayload = JSON().with_variant(JSONB(), "postgresql")


class Organization(TimestampMixin, Base):
    """Legal/operational organization (vựa/HTX, factory, platform ops)."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(
            "org_type IN ('collection_point', 'cooperative', 'factory', 'platform_ops')",
            name="org_type",
        ),
        CheckConstraint(
            "status IN ('pending_verification', 'active', 'suspended', 'archived')",
            name="status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    org_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    tax_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    establishment_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(24), nullable=True)
    address_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    province: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    commune: Mapped[str | None] = mapped_column(String(80), nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(
        String(24),
        index=True,
        nullable=False,
        default=OrgStatus.PENDING_VERIFICATION.value,
    )

    collection_points: Mapped[list["CollectionPoint"]] = relationship(back_populates="organization")
    factories: Mapped[list["Factory"]] = relationship(back_populates="organization")
    members: Mapped[list["OrganizationMember"]] = relationship(back_populates="organization")


class CollectionPoint(TimestampMixin, Base):
    """Physical collection point (vựa / HTX / farm / aggregation hub)."""

    __tablename__ = "collection_points"
    __table_args__ = (
        CheckConstraint(
            "point_type IN ('vua', 'htx', 'farm', 'aggregation_hub')",
            name="point_type",
        ),
        CheckConstraint("geo_lat BETWEEN -90 AND 90", name="geo_lat_range"),
        CheckConstraint("geo_lng BETWEEN -180 AND 180", name="geo_lng_range"),
        CheckConstraint(
            "max_truck_tonnage IS NULL OR max_truck_tonnage > 0",
            name="max_truck_tonnage",
        ),
        CheckConstraint(
            "estimated_feeder_cost_vnd IS NULL OR estimated_feeder_cost_vnd >= 0",
            name="feeder_cost",
        ),
        CheckConstraint(
            "rolling_30d_rejection_kg_pct BETWEEN 0 AND 100 "
            "AND rolling_30d_rejection_lot_pct BETWEEN 0 AND 100",
            name="rejection_pcts",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    point_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    point_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=CollectionPointType.VUA.value,
    )
    province: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    district: Mapped[str | None] = mapped_column(String(80), nullable=True)
    commune: Mapped[str] = mapped_column(String(80), nullable=False)
    address_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    geo_lat: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    geo_lng: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(24), nullable=True)
    truck_2t_accessible: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    max_truck_tonnage: Mapped[Decimal | None] = mapped_column(Numeric(4, 2), nullable=True)
    narrow_alley_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    feeder_transfer_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    estimated_feeder_cost_vnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 0), nullable=True)
    loading_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    establishment_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rolling_30d_rejection_kg_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    rolling_30d_rejection_lot_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    holdback_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    reputation_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    organization: Mapped[Organization] = relationship(back_populates="collection_points")


class Factory(TimestampMixin, Base):
    """Receiving processing factory (puree/juice/dried/frozen/fresh_cut)."""

    __tablename__ = "factories"
    __table_args__ = (
        CheckConstraint("geo_lat BETWEEN -90 AND 90", name="geo_lat_range"),
        CheckConstraint("geo_lng BETWEEN -180 AND 180", name="geo_lng_range"),
        CheckConstraint(
            "max_harvest_to_receiving_hours IS NULL OR max_harvest_to_receiving_hours > 0",
            name="max_harvest_hours_positive",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    factory_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    province: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    district: Mapped[str | None] = mapped_column(String(80), nullable=True)
    commune: Mapped[str | None] = mapped_column(String(80), nullable=True)
    address_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    geo_lat: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    geo_lng: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    process_types: Mapped[list[str]] = mapped_column(
        JSONPayload, nullable=False, default=lambda: ["puree"]
    )
    accepted_cultivars: Mapped[list[str]] = mapped_column(
        JSONPayload, nullable=False, default=lambda: ["xoai_keo", "xoai_dai_loan"]
    )
    receiving_windows: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONPayload, nullable=False, default=list
    )
    crate_exchange_supported: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    crate_exchange_terms: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepts_per_lot_receiving: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # MVP-2026-12-26 binding rule: strictly NULL (chờ xác nhận) with NO default!
    max_harvest_to_receiving_hours: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True, default=None
    )
    establishment_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    organization: Mapped[Organization] = relationship(back_populates="factories")


class OrganizationMember(TimestampMixin, Base):
    """Scopes a user to an organization and optional factory or collection point."""

    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_organization_members_org_user"),
        CheckConstraint(
            "member_role IN ("
            "'owner', 'manager', 'field_staff', "
            "'buyer', 'kcs_remote', 'kcs_gate', 'kcs_lead', 'admin'"
            ")",
            name="member_role",
        ),
        Index(
            "uq_organization_members_user_primary",
            "user_id",
            unique=True,
            postgresql_where=text("is_primary = true AND is_active = true"),
            sqlite_where=text("is_primary = 1 AND is_active = 1"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    member_role: Mapped[str] = mapped_column(String(32), nullable=False)
    scoped_factory_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("factories.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    scoped_collection_point_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("collection_points.id", ondelete="RESTRICT"),
        nullable=True,
    )
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=func.now(),
        nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    organization: Mapped[Organization] = relationship(back_populates="members")
    user: Mapped["User"] = relationship(back_populates="memberships")
