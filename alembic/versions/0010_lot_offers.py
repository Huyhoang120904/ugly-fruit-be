"""Add lot_offers and the factory a grading card was made for.

Revision ID: 0010_lot_offers
Revises: 0009_grading_card_author
Create Date: 2027-01-01 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_lot_offers"
down_revision: str | None = "0009_grading_card_author"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("grading_card_revisions") as batch_op:
        batch_op.add_column(sa.Column("factory_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_grading_card_revisions_factory_id_factories"),
            "factories",
            ["factory_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index(op.f("ix_grading_card_revisions_factory_id"), ["factory_id"])

    op.create_table(
        "lot_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column("factory_id", sa.Uuid(), nullable=False),
        sa.Column("initiated_by", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("closed_reason", sa.String(length=24), nullable=True),
        sa.Column("weight_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("unit_price_vnd_kg", sa.Numeric(precision=12, scale=0), nullable=False),
        sa.Column("grading_card_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('invited', 'offered', 'confirmed', 'declined', 'withdrawn', 'voided')",
            name=op.f("ck_lot_offers_status"),
        ),
        sa.CheckConstraint(
            "initiated_by IN ('grower', 'factory')",
            name=op.f("ck_lot_offers_initiated_by"),
        ),
        sa.CheckConstraint(
            "closed_reason IS NULL OR closed_reason IN "
            "('lot_changed', 'lot_cancelled', 'lot_taken', 'demand_changed', 'demand_closed')",
            name=op.f("ck_lot_offers_closed_reason"),
        ),
        sa.CheckConstraint(
            "status <> 'confirmed' OR (grading_card_id IS NOT NULL AND confirmed_at IS NOT NULL)",
            name=op.f("ck_lot_offers_confirmed_complete"),
        ),
        sa.CheckConstraint("weight_kg > 0", name=op.f("ck_lot_offers_weight_positive")),
        sa.CheckConstraint("unit_price_vnd_kg > 0", name=op.f("ck_lot_offers_unit_price_positive")),
        sa.ForeignKeyConstraint(
            ["lot_id"],
            ["lots.id"],
            name=op.f("fk_lot_offers_lot_id_lots"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["demand_id"],
            ["factory_demands.id"],
            name=op.f("fk_lot_offers_demand_id_factory_demands"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            ["factories.id"],
            name=op.f("fk_lot_offers_factory_id_factories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["grading_card_id"],
            ["grading_card_revisions.id"],
            name=op.f("fk_lot_offers_grading_card_id_grading_card_revisions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_lot_offers_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by_user_id"],
            ["users.id"],
            name=op.f("fk_lot_offers_confirmed_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lot_offers")),
    )
    confirmed = sa.text("status = 'confirmed'")
    op.create_index(
        "uq_lot_offers_lot_confirmed",
        "lot_offers",
        ["lot_id"],
        unique=True,
        postgresql_where=confirmed,
        sqlite_where=confirmed,
    )
    live = sa.text("status IN ('invited', 'offered', 'confirmed')")
    op.create_index(
        "uq_lot_offers_lot_demand_live",
        "lot_offers",
        ["lot_id", "demand_id"],
        unique=True,
        postgresql_where=live,
        sqlite_where=live,
    )
    op.create_index("ix_lot_offers_demand_id_status", "lot_offers", ["demand_id", "status"])
    op.create_index("ix_lot_offers_factory_id_status", "lot_offers", ["factory_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_lot_offers_factory_id_status", table_name="lot_offers")
    op.drop_index("ix_lot_offers_demand_id_status", table_name="lot_offers")
    op.drop_index("uq_lot_offers_lot_demand_live", table_name="lot_offers")
    op.drop_index("uq_lot_offers_lot_confirmed", table_name="lot_offers")
    op.drop_table("lot_offers")

    with op.batch_alter_table("grading_card_revisions") as batch_op:
        batch_op.drop_index(op.f("ix_grading_card_revisions_factory_id"))
        batch_op.drop_constraint(
            op.f("fk_grading_card_revisions_factory_id_factories"), type_="foreignkey"
        )
        batch_op.drop_column("factory_id")
