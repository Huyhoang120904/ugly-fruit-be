"""SQLAlchemy 2.0 model for whole-lot offers between a lot and a factory demand."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin
from src.models.demand import FactoryDemand
from src.models.lot import GradingCardRevision, Lot

_CONFIRMED = text("status = 'confirmed'")
_LIVE = text("status IN ('invited', 'offered', 'confirmed')")


class LotOffer(TimestampMixin, Base):
    """One lot proposed, whole, for one demand: by the grower or by the factory."""

    __tablename__ = "lot_offers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('invited', 'offered', 'confirmed', 'declined', 'withdrawn', 'voided')",
            name="status",
        ),
        CheckConstraint("initiated_by IN ('grower', 'factory')", name="initiated_by"),
        CheckConstraint(
            "closed_reason IS NULL OR closed_reason IN "
            "('lot_changed', 'lot_cancelled', 'lot_taken', 'demand_changed', 'demand_closed')",
            name="closed_reason",
        ),
        CheckConstraint(
            "status <> 'confirmed' OR (grading_card_id IS NOT NULL AND confirmed_at IS NOT NULL)",
            name="confirmed_complete",
        ),
        CheckConstraint("weight_kg > 0", name="weight_positive"),
        CheckConstraint("unit_price_vnd_kg > 0", name="unit_price_positive"),
        # A lot is sold once; a pair has at most one offer that still stands.
        Index(
            "uq_lot_offers_lot_confirmed",
            "lot_id",
            unique=True,
            postgresql_where=_CONFIRMED,
            sqlite_where=_CONFIRMED,
        ),
        Index(
            "uq_lot_offers_lot_demand_live",
            "lot_id",
            "demand_id",
            unique=True,
            postgresql_where=_LIVE,
            sqlite_where=_LIVE,
        ),
        Index("ix_lot_offers_demand_id_status", "demand_id", "status"),
        Index("ix_lot_offers_factory_id_status", "factory_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("lots.id", ondelete="RESTRICT"), nullable=False
    )
    demand_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("factory_demands.id", ondelete="RESTRICT"), nullable=False
    )
    # Copied from the demand so factory scoping needs no join.
    factory_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("factories.id", ondelete="RESTRICT"), nullable=False
    )
    initiated_by: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    closed_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    weight_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    unit_price_vnd_kg: Mapped[Decimal] = mapped_column(Numeric(12, 0), nullable=False)
    grading_card_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("grading_card_revisions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Always loaded explicitly; an implicit lazy load would fail under asyncio.
    lot: Mapped[Lot] = relationship(lazy="raise")
    demand: Mapped[FactoryDemand] = relationship(lazy="raise")
    grading_card: Mapped[GradingCardRevision | None] = relationship(lazy="raise")
