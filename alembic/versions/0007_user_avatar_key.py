"""Add avatar_key column to users table for Cloudflare R2 profile avatars.

Revision ID: 0007_user_avatar_key
Revises: 0006_vietmap_route_snapshots
Create Date: 2026-12-27 17:45:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_user_avatar_key"
down_revision: str | None = "0006_vietmap_route_snapshots"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("avatar_key", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "avatar_key")
