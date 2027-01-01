"""Record who drafted each grading card revision.

Revision ID: 0009_grading_card_author
Revises: 0008_demands_lot_logging
Create Date: 2026-12-31 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_grading_card_author"
down_revision: str | None = "0008_demands_lot_logging"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("grading_card_revisions") as batch_op:
        batch_op.add_column(sa.Column("created_by_user_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("drafted_by_role", sa.String(length=32), nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_grading_card_revisions_created_by_user_id_users"),
            "users",
            ["created_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("grading_card_revisions") as batch_op:
        batch_op.drop_constraint(
            op.f("fk_grading_card_revisions_created_by_user_id_users"), type_="foreignkey"
        )
        batch_op.drop_column("drafted_by_role")
        batch_op.drop_column("created_by_user_id")
