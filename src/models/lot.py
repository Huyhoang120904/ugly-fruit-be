"""SQLAlchemy 2.0 models for Lots and append-only Grading Card Revisions."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base, TimestampMixin
from src.core.enums import GradingCardStatus, LotStatus
from src.models.identity import Factory

JSONPayload = JSON().with_variant(JSONB(), "postgresql")


class Lot(TimestampMixin, Base):
    """Intake mango lot tracked from farm origin through factory allocation."""

    __tablename__ = "lots"
    __table_args__ = (
        CheckConstraint("declared_weight_kg > 0", name="declared_weight_positive"),
        CheckConstraint("available_weight_kg >= 0", name="available_weight_non_negative"),
        CheckConstraint("available_weight_kg <= declared_weight_kg", name="available_le_declared"),
        CheckConstraint("crates_total > 0", name="crates_total_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lot_code: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    public_ulid: Mapped[str] = mapped_column(String(26), unique=True, index=True, nullable=False)
    draft_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), unique=True, index=True, nullable=False
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    collection_point_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("collection_points.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    cultivar: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    farm_name: Mapped[str] = mapped_column(String(160), nullable=False)
    province: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    harvest_date: Mapped[date] = mapped_column(Date, nullable=False)
    ripeness: Mapped[str | None] = mapped_column(String(16), nullable=True)
    harvested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    declared_weight_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    available_weight_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    crates_total: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        index=True,
        nullable=False,
        default=LotStatus.AWAITING_QA.value,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    grading_cards: Mapped[list["GradingCardRevision"]] = relationship(
        back_populates="lot",
        order_by="GradingCardRevision.revision.desc()",
        cascade="all, delete-orphan",
    )


class GradingCardRevision(TimestampMixin, Base):
    """Append-only digital grading card revision tied to a lot."""

    __tablename__ = "grading_card_revisions"
    __table_args__ = (
        UniqueConstraint("lot_id", "revision", name="uq_grading_card_revisions_lot_id_revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("crates_sampled >= 0", name="crates_sampled_non_negative"),
        CheckConstraint("fruits_inspected >= 0", name="fruits_inspected_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("lots.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Factory the card was made for. Null (grower or legacy cards) never counts for an offer.
    factory_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("factories.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    # Role of the author, so a grower's own draft is never mistaken for a KCS inspection.
    drafted_by_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        index=True,
        nullable=False,
        default=GradingCardStatus.DRAFT.value,
    )
    crates_sampled: Mapped[int] = mapped_column(Integer, nullable=False)
    fruits_inspected: Mapped[int] = mapped_column(Integer, nullable=False)
    low_sample_power: Mapped[bool] = mapped_column(Boolean, nullable=False)
    visual_assessment: Mapped[dict[str, Any]] = mapped_column(
        JSONPayload, nullable=False, default=dict
    )
    physical_measurements: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONPayload, nullable=False, default=list
    )
    factory_spec_evaluation: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONPayload, nullable=False, default=list
    )
    reviewer_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    card_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    lot: Mapped[Lot] = relationship(back_populates="grading_cards")
    # Always loaded explicitly; an implicit lazy load would fail under asyncio.
    factory: Mapped[Factory | None] = relationship(lazy="raise")

    @property
    def factory_name(self) -> str | None:
        return self.factory.name if self.factory is not None else None
