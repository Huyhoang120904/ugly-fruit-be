import sqlalchemy as sa
from alembic import op

revision = "0011_trips"
down_revision = "0010_lot_offers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("trip_code", sa.String(48), unique=True, nullable=False),
        sa.Column(
            "factory_id",
            sa.Uuid,
            sa.ForeignKey("factories.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("receiving_date", sa.Date, nullable=False),
        sa.Column(
            "created_by_user_id",
            sa.Uuid,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("closed_reason", sa.String(16), nullable=True),
        sa.Column("vehicle_class", sa.String(16), nullable=False),
        sa.Column("planned_arrival_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_pickup_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("total_net_kg", sa.Numeric(12, 2), nullable=False),
        sa.Column("total_gross_cargo_kg", sa.Numeric(12, 2), nullable=False),
        sa.Column("vehicle_payload_kg", sa.Numeric(12, 2), nullable=False),
        sa.Column("total_crates", sa.Integer, nullable=False),
        sa.Column("crate_limit", sa.Integer, nullable=False),
        sa.Column("road_distance_km", sa.Numeric(12, 2), nullable=False),
        sa.Column("estimated_duration_min", sa.Integer, nullable=False),
        sa.Column("routing_provider", sa.String(32), nullable=False),
        sa.Column("total_cost_vnd", sa.Integer, nullable=False),
        sa.Column("cost_breakdown", sa.JSON, nullable=False),
        sa.Column("peak_hour_ban_warning", sa.Text, nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('proposed','confirmed','cancelled','expired')", name="status"
        ),
        sa.CheckConstraint("closed_reason IN ('declined','cancelled')", name="reason"),
        sa.CheckConstraint("vehicle_class IN ('truck_1t','truck_2t')", name="vehicle"),
        sa.CheckConstraint(
            "routing_provider IN ('vietmap_v4','osrm_fallback','haversine_fallback')",
            name="provider",
        ),
        sa.CheckConstraint(
            "status <> 'confirmed' OR confirmed_at IS NOT NULL", name="confirmed_time"
        ),
        sa.CheckConstraint("total_gross_cargo_kg <= vehicle_payload_kg", name="payload"),
        sa.CheckConstraint("total_crates <= crate_limit", name="crates"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_trips_factory_arrival", "trips", ["factory_id", "planned_arrival_at"])
    op.create_table(
        "trip_lots",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "trip_id", sa.Uuid, sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("lot_id", sa.Uuid, sa.ForeignKey("lots.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "offer_id", sa.Uuid, sa.ForeignKey("lot_offers.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("pickup_order", sa.Integer, nullable=False),
        sa.Column("planned_pickup_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("planned_departure_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lot_code", sa.String(64), nullable=False),
        sa.Column("farm_name", sa.String(160), nullable=False),
        sa.Column("province", sa.String(80), nullable=False),
        sa.Column("cultivar", sa.String(32), nullable=False),
        sa.Column("ripeness", sa.String(16), nullable=True),
        sa.Column("net_weight_kg", sa.Numeric(12, 2), nullable=False),
        sa.Column("crates_total", sa.Integer, nullable=False),
        sa.Column("solo_cost_vnd", sa.Integer, nullable=False),
        sa.Column("allocated_freight_vnd", sa.Integer, nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "confirmed_by_user_id",
            sa.Uuid,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean, nullable=False),
        sa.CheckConstraint("pickup_order BETWEEN 1 AND 3", name="pickup"),
        sa.CheckConstraint("allocated_freight_vnd BETWEEN 0 AND solo_cost_vnd", name="freight"),
        sa.CheckConstraint("ripeness IN ('soft_ripe','firm')", name="ripeness"),
        sa.UniqueConstraint("trip_id", "lot_id", name="uq_trip_lots_trip_lot_id"),
        sa.UniqueConstraint("trip_id", "pickup_order", name="uq_trip_lots_trip_pickup_order"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "uq_trip_lots_active_lot",
        "trip_lots",
        ["lot_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
        sqlite_where=sa.text("is_active"),
    )


def downgrade() -> None:
    op.drop_table("trip_lots")
    op.drop_table("trips")
