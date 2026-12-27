"""Create vietmap_route_snapshots table for cached VietMap/OSRM route geometries.

Revision ID: 0006_vietmap_route_snapshots
Revises: 0005_drop_deferred_flows
Create Date: 2026-12-27 08:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_vietmap_route_snapshots"
down_revision: str | None = "0005_drop_deferred_flows"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_payload = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "vietmap_route_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("request_type", sa.String(length=24), nullable=False),
        sa.Column("origin_point_id", sa.Uuid(), nullable=True),
        sa.Column("destination_factory_id", sa.Uuid(), nullable=True),
        sa.Column("waypoints_json", json_payload, nullable=False),
        sa.Column(
            "vehicle_profile",
            sa.String(length=24),
            server_default="truck",
            nullable=False,
        ),
        sa.Column("gross_vehicle_weight_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("road_distance_km", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("estimated_duration_min", sa.Integer(), nullable=False),
        sa.Column("estimated_toll_vnd", sa.Numeric(precision=14, scale=0), nullable=True),
        sa.Column("toll_stations_json", json_payload, nullable=False),
        sa.Column(
            "truck_restriction_status",
            sa.String(length=32),
            server_default="unverified",
            nullable=False,
        ),
        sa.Column("truck_restriction_notes", sa.Text(), nullable=True),
        sa.Column("route_geometry_json", json_payload, nullable=False),
        sa.Column("google_maps_nav_url", sa.Text(), nullable=True),
        sa.Column(
            "is_simulated_data",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("raw_response_meta", json_payload, nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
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
            "provider IN ('vietmap_v4', 'osrm_fallback', 'haversine_fallback')",
            name=op.f("ck_vietmap_route_snapshots_provider"),
        ),
        sa.CheckConstraint(
            "request_type IN ('solo_baseline', 'consolidated_trip', 'pairwise_matrix')",
            name=op.f("ck_vietmap_route_snapshots_request_type"),
        ),
        sa.ForeignKeyConstraint(
            ["origin_point_id"],
            ["collection_points.id"],
            name=op.f("fk_vietmap_route_snapshots_origin_point_id_collection_points"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["destination_factory_id"],
            ["factories.id"],
            name=op.f("fk_vietmap_route_snapshots_destination_factory_id_factories"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vietmap_route_snapshots")),
    )
    op.create_index(
        op.f("ix_vietmap_route_snapshots_cache_key"),
        "vietmap_route_snapshots",
        ["cache_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_vietmap_route_snapshots_origin_point_id"),
        "vietmap_route_snapshots",
        ["origin_point_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_vietmap_route_snapshots_destination_factory_id"),
        "vietmap_route_snapshots",
        ["destination_factory_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_vietmap_route_snapshots_destination_factory_id"),
        table_name="vietmap_route_snapshots",
    )
    op.drop_index(
        op.f("ix_vietmap_route_snapshots_origin_point_id"),
        table_name="vietmap_route_snapshots",
    )
    op.drop_index(
        op.f("ix_vietmap_route_snapshots_cache_key"),
        table_name="vietmap_route_snapshots",
    )
    op.drop_table("vietmap_route_snapshots")
