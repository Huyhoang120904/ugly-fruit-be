"""SQLAlchemy 2.0 model for factory demands (what a factory wants to receive)."""

import uuid
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    Time,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin
from src.core.enums import DemandStatus
from src.models.identity import Factory, JSONPayload


class FactoryDemand(TimestampMixin, Base):
    """A factory's posted need for one cultivar on one receiving date, at a fixed price."""

    __tablename__ = "factory_demands"
    __table_args__ = (
        CheckConstraint("quantity_kg > 0", name="quantity_positive"),
        CheckConstraint("quantity_tolerance_pct BETWEEN 0 AND 50", name="quantity_tolerance_range"),
        CheckConstraint("price_vnd_kg > 0", name="price_positive"),
        CheckConstraint("min_brix IS NULL OR min_brix BETWEEN 0 AND 40", name="min_brix_range"),
        CheckConstraint(
            "max_defect_pct IS NULL OR max_defect_pct BETWEEN 0 AND 100",
            name="max_defect_range",
        ),
        CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL AND window_end > window_start)",
            name="receiving_window",
        ),
        CheckConstraint("status IN ('open', 'closed', 'cancelled')", name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    demand_code: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    factory_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("factories.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    cultivar: Mapped[str] = mapped_column(String(32), nullable=False)
    process_type: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    quantity_tolerance_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    receiving_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    window_start: Mapped[time | None] = mapped_column(Time, nullable=True)
    window_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    price_vnd_kg: Mapped[Decimal] = mapped_column(Numeric(12, 0), nullable=False)
    respond_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_ripeness: Mapped[list[str]] = mapped_column(JSONPayload, nullable=False)
    min_brix: Mapped[Decimal | None] = mapped_column(Numeric(4, 1), nullable=True)
    max_defect_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        index=True,
        nullable=False,
        default=DemandStatus.OPEN.value,
    )

    # Always loaded explicitly; an implicit lazy load would fail under asyncio.
    factory: Mapped[Factory] = relationship(lazy="raise")
