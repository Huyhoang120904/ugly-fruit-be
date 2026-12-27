"""SQLAlchemy 2.0 model for cached VietMap/OSRM/Haversine route snapshots."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base, TimestampMixin, utc_now

JSONPayload = JSON().with_variant(JSONB(), "postgresql")


class VietMapRouteSnapshot(TimestampMixin, Base):
    """Cached route geometry, distance, duration, and toll metadata for trip planning."""

    __tablename__ = "vietmap_route_snapshots"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('vietmap_v4', 'osrm_fallback', 'haversine_fallback')",
            name="provider",
        ),
        CheckConstraint(
            "request_type IN ('solo_baseline', 'consolidated_trip', 'pairwise_matrix')",
            name="request_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cache_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    request_type: Mapped[str] = mapped_column(String(24), nullable=False)
    origin_point_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("collection_points.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    destination_factory_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("factories.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    waypoints_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONPayload, nullable=False)
    vehicle_profile: Mapped[str] = mapped_column(String(24), nullable=False, default="truck")
    gross_vehicle_weight_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    road_distance_km: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    estimated_duration_min: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_toll_vnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 0), nullable=True)
    toll_stations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONPayload, nullable=False, default=list
    )
    truck_restriction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unverified"
    )
    truck_restriction_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    route_geometry_json: Mapped[list[list[float]]] = mapped_column(
        JSONPayload, nullable=False, default=list
    )
    google_maps_nav_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_simulated_data: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw_response_meta: Mapped[dict[str, Any]] = mapped_column(
        JSONPayload, nullable=False, default=dict
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=func.now(),
        nullable=False,
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
