"""Add nullable organization, collection_point, and creator ownership FKs to lots.

Revision ID: 0004_lot_org_ownership
Revises: 0003_identity_onboarding
Create Date: 2026-12-26 22:25:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_lot_org_ownership"
down_revision: str | None = "0003_identity_onboarding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("lots") as batch_op:
        batch_op.add_column(sa.Column("organization_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("collection_point_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("created_by_user_id", sa.Uuid(), nullable=True))
        batch_op.create_index(op.f("ix_lots_organization_id"), ["organization_id"], unique=False)
        batch_op.create_index(
            op.f("ix_lots_collection_point_id"), ["collection_point_id"], unique=False
        )
        batch_op.create_index(
            op.f("ix_lots_created_by_user_id"), ["created_by_user_id"], unique=False
        )
        batch_op.create_foreign_key(
            op.f("fk_lots_organization_id_organizations"),
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            op.f("fk_lots_collection_point_id_collection_points"),
            "collection_points",
            ["collection_point_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            op.f("fk_lots_created_by_user_id_users"),
            "users",
            ["created_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("lots") as batch_op:
        batch_op.drop_constraint(op.f("fk_lots_created_by_user_id_users"), type_="foreignkey")
        batch_op.drop_constraint(
            op.f("fk_lots_collection_point_id_collection_points"), type_="foreignkey"
        )
        batch_op.drop_constraint(op.f("fk_lots_organization_id_organizations"), type_="foreignkey")
        batch_op.drop_index(op.f("ix_lots_created_by_user_id"))
        batch_op.drop_index(op.f("ix_lots_collection_point_id"))
        batch_op.drop_index(op.f("ix_lots_organization_id"))
        batch_op.drop_column("created_by_user_id")
        batch_op.drop_column("collection_point_id")
        batch_op.drop_column("organization_id")
