"""Initial MVP base schema: users, lots, grading_card_revisions.

Revision ID: 0001_initial_mvp_base
Revises:
Create Date: 2026-12-26 10:05:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_mvp_base"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_payload = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index(op.f("ix_users_email"), "users", ["email"], unique=True)
    op.create_index(op.f("ix_users_role"), "users", ["role"], unique=False)

    op.create_table(
        "lots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lot_code", sa.String(length=40), nullable=False),
        sa.Column("public_ulid", sa.String(length=26), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("cultivar", sa.String(length=32), nullable=False),
        sa.Column("farm_name", sa.String(length=160), nullable=False),
        sa.Column("province", sa.String(length=80), nullable=False),
        sa.Column("harvest_date", sa.Date(), nullable=False),
        sa.Column("declared_weight_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("available_weight_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("crates_total", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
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
            "available_weight_kg <= declared_weight_kg",
            name=op.f("ck_lots_available_le_declared"),
        ),
        sa.CheckConstraint(
            "available_weight_kg >= 0",
            name=op.f("ck_lots_available_weight_non_negative"),
        ),
        sa.CheckConstraint("crates_total > 0", name=op.f("ck_lots_crates_total_positive")),
        sa.CheckConstraint(
            "declared_weight_kg > 0",
            name=op.f("ck_lots_declared_weight_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lots")),
    )
    op.create_index(op.f("ix_lots_cultivar"), "lots", ["cultivar"], unique=False)
    op.create_index(op.f("ix_lots_draft_id"), "lots", ["draft_id"], unique=True)
    op.create_index(op.f("ix_lots_lot_code"), "lots", ["lot_code"], unique=True)
    op.create_index(op.f("ix_lots_province"), "lots", ["province"], unique=False)
    op.create_index(op.f("ix_lots_public_ulid"), "lots", ["public_ulid"], unique=True)
    op.create_index(op.f("ix_lots_status"), "lots", ["status"], unique=False)

    op.create_table(
        "grading_card_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("crates_sampled", sa.Integer(), nullable=False),
        sa.Column("fruits_inspected", sa.Integer(), nullable=False),
        sa.Column("low_sample_power", sa.Boolean(), nullable=False),
        sa.Column("visual_assessment", json_payload, nullable=False),
        sa.Column("physical_measurements", json_payload, nullable=False),
        sa.Column("factory_spec_evaluation", json_payload, nullable=False),
        sa.Column("reviewer_name", sa.String(length=120), nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("card_sha256", sa.String(length=64), nullable=True),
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
            "crates_sampled >= 0",
            name=op.f("ck_grading_card_revisions_crates_sampled_non_negative"),
        ),
        sa.CheckConstraint(
            "fruits_inspected >= 0",
            name=op.f("ck_grading_card_revisions_fruits_inspected_non_negative"),
        ),
        sa.CheckConstraint(
            "revision >= 1", name=op.f("ck_grading_card_revisions_revision_positive")
        ),
        sa.ForeignKeyConstraint(
            ["lot_id"],
            ["lots.id"],
            name=op.f("fk_grading_card_revisions_lot_id_lots"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grading_card_revisions")),
        sa.UniqueConstraint(
            "lot_id",
            "revision",
            name="uq_grading_card_revisions_lot_id_revision",
        ),
    )
    op.create_index(
        op.f("ix_grading_card_revisions_lot_id"),
        "grading_card_revisions",
        ["lot_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grading_card_revisions_status"),
        "grading_card_revisions",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_grading_card_revisions_status"), table_name="grading_card_revisions")
    op.drop_index(op.f("ix_grading_card_revisions_lot_id"), table_name="grading_card_revisions")
    op.drop_table("grading_card_revisions")

    op.drop_index(op.f("ix_lots_status"), table_name="lots")
    op.drop_index(op.f("ix_lots_public_ulid"), table_name="lots")
    op.drop_index(op.f("ix_lots_province"), table_name="lots")
    op.drop_index(op.f("ix_lots_lot_code"), table_name="lots")
    op.drop_index(op.f("ix_lots_draft_id"), table_name="lots")
    op.drop_index(op.f("ix_lots_cultivar"), table_name="lots")
    op.drop_table("lots")

    op.drop_index(op.f("ix_users_role"), table_name="users")
    op.drop_index(op.f("ix_users_email"), table_name="users")
    op.drop_table("users")
