"""Add factory_demands table and lot ripeness / cut time columns.

Revision ID: 0008_demands_lot_logging
Revises: 0007_user_avatar_key
Create Date: 2026-12-31 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_demands_lot_logging"
down_revision: str | None = "0007_user_avatar_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_payload = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("lots", sa.Column("ripeness", sa.String(length=16), nullable=True))
    op.add_column("lots", sa.Column("harvested_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "factory_demands",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("demand_code", sa.String(length=40), nullable=False),
        sa.Column("factory_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("cultivar", sa.String(length=32), nullable=False),
        sa.Column("process_type", sa.String(length=24), nullable=False),
        sa.Column("quantity_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("quantity_tolerance_pct", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("receiving_date", sa.Date(), nullable=False),
        sa.Column("window_start", sa.Time(), nullable=True),
        sa.Column("window_end", sa.Time(), nullable=True),
        sa.Column("price_vnd_kg", sa.Numeric(precision=12, scale=0), nullable=False),
        sa.Column("respond_by", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_ripeness", json_payload, nullable=False),
        sa.Column("min_brix", sa.Numeric(precision=4, scale=1), nullable=True),
        sa.Column("max_defect_pct", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("quantity_kg > 0", name=op.f("ck_factory_demands_quantity_positive")),
        sa.CheckConstraint(
            "quantity_tolerance_pct BETWEEN 0 AND 50",
            name=op.f("ck_factory_demands_quantity_tolerance_range"),
        ),
        sa.CheckConstraint("price_vnd_kg > 0", name=op.f("ck_factory_demands_price_positive")),
        sa.CheckConstraint(
            "min_brix IS NULL OR min_brix BETWEEN 0 AND 40",
            name=op.f("ck_factory_demands_min_brix_range"),
        ),
        sa.CheckConstraint(
            "max_defect_pct IS NULL OR max_defect_pct BETWEEN 0 AND 100",
            name=op.f("ck_factory_demands_max_defect_range"),
        ),
        sa.CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL AND window_end > window_start)",
            name=op.f("ck_factory_demands_receiving_window"),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'cancelled')",
            name=op.f("ck_factory_demands_status"),
        ),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            ["factories.id"],
            name=op.f("fk_factory_demands_factory_id_factories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_factory_demands_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_factory_demands")),
    )
    op.create_index(
        op.f("ix_factory_demands_demand_code"), "factory_demands", ["demand_code"], unique=True
    )
    op.create_index(
        op.f("ix_factory_demands_factory_id"), "factory_demands", ["factory_id"], unique=False
    )
    op.create_index(
        op.f("ix_factory_demands_receiving_date"),
        "factory_demands",
        ["receiving_date"],
        unique=False,
    )
    op.create_index(op.f("ix_factory_demands_status"), "factory_demands", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_factory_demands_status"), table_name="factory_demands")
    op.drop_index(op.f("ix_factory_demands_receiving_date"), table_name="factory_demands")
    op.drop_index(op.f("ix_factory_demands_factory_id"), table_name="factory_demands")
    op.drop_index(op.f("ix_factory_demands_demand_code"), table_name="factory_demands")
    op.drop_table("factory_demands")

    with op.batch_alter_table("lots") as batch_op:
        batch_op.drop_column("harvested_at")
        batch_op.drop_column("ripeness")
