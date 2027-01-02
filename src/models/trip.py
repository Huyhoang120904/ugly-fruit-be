import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin
from src.models.identity import Factory
from src.models.lot import Lot


class Trip(TimestampMixin, Base):
    __tablename__ = "trips"
    __table_args__ = (
        Index("ix_trips_factory_arrival", "factory_id", "planned_arrival_at"),
        CheckConstraint("status IN ('proposed','confirmed','cancelled','expired')", name="status"),
        CheckConstraint("closed_reason IN ('declined','cancelled')", name="reason"),
        CheckConstraint("vehicle_class IN ('truck_1t','truck_2t')", name="vehicle"),
        CheckConstraint(
            "routing_provider IN ('vietmap_v4','osrm_fallback','haversine_fallback')",
            name="provider",
        ),
        CheckConstraint("status <> 'confirmed' OR confirmed_at IS NOT NULL", name="confirmed_time"),
        CheckConstraint("total_gross_cargo_kg <= vehicle_payload_kg", name="payload"),
        CheckConstraint("total_crates <= crate_limit", name="crates"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    trip_code: Mapped[str] = mapped_column(String(48), unique=True)
    factory_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("factories.id", ondelete="RESTRICT")
    )
    receiving_date: Mapped[date] = mapped_column(Date)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16))
    closed_reason: Mapped[str | None] = mapped_column(String(16))
    vehicle_class: Mapped[str] = mapped_column(String(16))
    planned_arrival_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_pickup_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_net_kg: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total_gross_cargo_kg: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    vehicle_payload_kg: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total_crates: Mapped[int] = mapped_column(Integer)
    crate_limit: Mapped[int] = mapped_column(Integer)
    road_distance_km: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    estimated_duration_min: Mapped[int] = mapped_column(Integer)
    routing_provider: Mapped[str] = mapped_column(String(32))
    total_cost_vnd: Mapped[int] = mapped_column(Integer)
    cost_breakdown: Mapped[dict[str, int | None]] = mapped_column(JSON)
    peak_hour_ban_warning: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lots: Mapped[list["TripLot"]] = relationship(lazy="raise", order_by="TripLot.pickup_order")
    factory: Mapped[Factory] = relationship(lazy="raise")


class TripLot(TimestampMixin, Base):
    __tablename__ = "trip_lots"
    __table_args__ = (
        CheckConstraint("pickup_order BETWEEN 1 AND 3", name="pickup"),
        CheckConstraint("allocated_freight_vnd BETWEEN 0 AND solo_cost_vnd", name="freight"),
        CheckConstraint("ripeness IN ('soft_ripe','firm')", name="ripeness"),
        UniqueConstraint("trip_id", "lot_id", name="uq_trip_lots_trip_lot_id"),
        UniqueConstraint("trip_id", "pickup_order", name="uq_trip_lots_trip_pickup_order"),
        Index(
            "uq_trip_lots_active_lot",
            "lot_id",
            unique=True,
            postgresql_where=text("is_active"),
            sqlite_where=text("is_active"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("trips.id", ondelete="CASCADE"))
    lot_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lots.id", ondelete="RESTRICT"))
    offer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lot_offers.id", ondelete="RESTRICT")
    )
    pickup_order: Mapped[int] = mapped_column(Integer)
    planned_pickup_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    planned_departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lot_code: Mapped[str] = mapped_column(String(64))
    farm_name: Mapped[str] = mapped_column(String(160))
    province: Mapped[str] = mapped_column(String(80))
    cultivar: Mapped[str] = mapped_column(String(32))
    ripeness: Mapped[str | None] = mapped_column(String(16))
    net_weight_kg: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    crates_total: Mapped[int] = mapped_column(Integer)
    solo_cost_vnd: Mapped[int] = mapped_column(Integer)
    allocated_freight_vnd: Mapped[int] = mapped_column(Integer)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    is_active: Mapped[bool] = mapped_column(Boolean)
    lot: Mapped[Lot] = relationship(lazy="raise")
