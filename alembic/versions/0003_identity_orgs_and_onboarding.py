"""Domain 1 identity: organizations, collection_points, factories, carriers, vehicles, members.

Revision ID: 0003_identity_onboarding
Revises: 0002_auth_revoked_tokens
Create Date: 2026-12-26 19:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_identity_onboarding"
down_revision: str | None = "0002_auth_revoked_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_payload = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("org_type", sa.String(length=32), nullable=False),
        sa.Column("tax_code", sa.String(length=32), nullable=True),
        sa.Column("establishment_code", sa.String(length=64), nullable=True),
        sa.Column("contact_phone", sa.String(length=24), nullable=True),
        sa.Column("address_detail", sa.Text(), nullable=True),
        sa.Column("province", sa.String(length=80), nullable=False),
        sa.Column("commune", sa.String(length=80), nullable=True),
        sa.Column("is_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default="pending_verification",
            nullable=False,
        ),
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
            "org_type IN ('collection_point', 'cooperative', 'factory', 'carrier', 'platform_ops')",
            name=op.f("ck_organizations_org_type"),
        ),
        sa.CheckConstraint(
            "status IN ('pending_verification', 'active', 'suspended', 'archived')",
            name=op.f("ck_organizations_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("org_code", name=op.f("uq_organizations_org_code")),
    )
    op.create_index(op.f("ix_organizations_org_type"), "organizations", ["org_type"], unique=False)
    op.create_index(op.f("ix_organizations_province"), "organizations", ["province"], unique=False)
    op.create_index(op.f("ix_organizations_status"), "organizations", ["status"], unique=False)

    op.create_table(
        "collection_points",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("point_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("point_type", sa.String(length=24), server_default="vua", nullable=False),
        sa.Column("province", sa.String(length=80), nullable=False),
        sa.Column("district", sa.String(length=80), nullable=True),
        sa.Column("commune", sa.String(length=80), nullable=False),
        sa.Column("address_detail", sa.Text(), nullable=True),
        sa.Column("geo_lat", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("geo_lng", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("contact_name", sa.String(length=120), nullable=True),
        sa.Column("contact_phone", sa.String(length=24), nullable=True),
        sa.Column("truck_2t_accessible", sa.Boolean(), nullable=True),
        sa.Column("max_truck_tonnage", sa.Numeric(precision=4, scale=2), nullable=True),
        sa.Column(
            "narrow_alley_flag", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "feeder_transfer_required",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("estimated_feeder_cost_vnd", sa.Numeric(precision=14, scale=0), nullable=True),
        sa.Column("loading_notes", sa.Text(), nullable=True),
        sa.Column("establishment_code", sa.String(length=64), nullable=True),
        sa.Column(
            "rolling_30d_rejection_kg_pct",
            sa.Numeric(precision=5, scale=2),
            server_default="0.00",
            nullable=False,
        ),
        sa.Column(
            "rolling_30d_rejection_lot_pct",
            sa.Numeric(precision=5, scale=2),
            server_default="0.00",
            nullable=False,
        ),
        sa.Column(
            "holdback_required", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column("reputation_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            "point_type IN ('vua', 'htx', 'farm', 'aggregation_hub')",
            name=op.f("ck_collection_points_point_type"),
        ),
        sa.CheckConstraint(
            "geo_lat BETWEEN -90 AND 90",
            name=op.f("ck_collection_points_geo_lat_range"),
        ),
        sa.CheckConstraint(
            "geo_lng BETWEEN -180 AND 180",
            name=op.f("ck_collection_points_geo_lng_range"),
        ),
        sa.CheckConstraint(
            "max_truck_tonnage IS NULL OR max_truck_tonnage > 0",
            name=op.f("ck_collection_points_max_truck_tonnage"),
        ),
        sa.CheckConstraint(
            "estimated_feeder_cost_vnd IS NULL OR estimated_feeder_cost_vnd >= 0",
            name=op.f("ck_collection_points_feeder_cost"),
        ),
        sa.CheckConstraint(
            "rolling_30d_rejection_kg_pct BETWEEN 0 AND 100 "
            "AND rolling_30d_rejection_lot_pct BETWEEN 0 AND 100",
            name=op.f("ck_collection_points_rejection_pcts"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_collection_points_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_collection_points")),
        sa.UniqueConstraint("point_code", name=op.f("uq_collection_points_point_code")),
    )
    op.create_index(
        op.f("ix_collection_points_organization_id"),
        "collection_points",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_collection_points_province"), "collection_points", ["province"], unique=False
    )

    op.create_table(
        "factories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("factory_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("province", sa.String(length=80), nullable=False),
        sa.Column("district", sa.String(length=80), nullable=True),
        sa.Column("commune", sa.String(length=80), nullable=True),
        sa.Column("address_detail", sa.Text(), nullable=True),
        sa.Column("geo_lat", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("geo_lng", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("process_types", json_payload, nullable=False),
        sa.Column("accepted_cultivars", json_payload, nullable=False),
        sa.Column("receiving_windows", json_payload, nullable=False),
        sa.Column("crate_exchange_supported", sa.Boolean(), nullable=True),
        sa.Column("crate_exchange_terms", sa.Text(), nullable=True),
        sa.Column("accepts_per_lot_receiving", sa.Boolean(), nullable=True),
        sa.Column(
            "max_harvest_to_receiving_hours", sa.Numeric(precision=5, scale=2), nullable=True
        ),
        sa.Column("establishment_code", sa.String(length=64), nullable=True),
        sa.Column("contact_name", sa.String(length=120), nullable=True),
        sa.Column("contact_phone", sa.String(length=24), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            "geo_lat BETWEEN -90 AND 90",
            name=op.f("ck_factories_geo_lat_range"),
        ),
        sa.CheckConstraint(
            "geo_lng BETWEEN -180 AND 180",
            name=op.f("ck_factories_geo_lng_range"),
        ),
        sa.CheckConstraint(
            "max_harvest_to_receiving_hours IS NULL OR max_harvest_to_receiving_hours > 0",
            name=op.f("ck_factories_max_harvest_hours_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_factories_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_factories")),
        sa.UniqueConstraint("factory_code", name=op.f("uq_factories_factory_code")),
    )
    op.create_index(
        op.f("ix_factories_organization_id"), "factories", ["organization_id"], unique=False
    )
    op.create_index(op.f("ix_factories_province"), "factories", ["province"], unique=False)

    op.create_table(
        "carriers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("carrier_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("contact_name", sa.String(length=120), nullable=True),
        sa.Column("contact_phone", sa.String(length=24), nullable=True),
        sa.Column("bank_name", sa.String(length=100), nullable=True),
        sa.Column("bank_account_no", sa.String(length=40), nullable=True),
        sa.Column("bank_account_holder", sa.String(length=120), nullable=True),
        sa.Column("vietqr_bank_bin", sa.String(length=16), nullable=True),
        sa.Column(
            "pricing_mode", sa.String(length=24), server_default="quote_per_trip", nullable=False
        ),
        sa.Column("rate_card_json", json_payload, nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            "pricing_mode IN ('one_way', 'round_trip_factor', 'contract_fixed', 'quote_per_trip')",
            name=op.f("ck_carriers_pricing_mode"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_carriers_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_carriers")),
        sa.UniqueConstraint("carrier_code", name=op.f("uq_carriers_carrier_code")),
    )
    op.create_index(
        op.f("ix_carriers_organization_id"), "carriers", ["organization_id"], unique=False
    )

    op.create_table(
        "vehicles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("carrier_id", sa.Uuid(), nullable=False),
        sa.Column("plate_number", sa.String(length=24), nullable=False),
        sa.Column("vehicle_class", sa.String(length=24), nullable=False),
        sa.Column("payload_capacity_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("gross_vehicle_weight_kg", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("bed_length_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("bed_width_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("bed_height_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("crates_per_layer", sa.Integer(), nullable=True),
        sa.Column("max_crates_by_weight", sa.Integer(), nullable=True),
        sa.Column("soft_ripe_max_layers", sa.SmallInteger(), nullable=True),
        sa.Column("firm_max_layers", sa.SmallInteger(), nullable=True),
        sa.Column("fuel_l_per_100km", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column(
            "is_specs_physically_verified",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            "vehicle_class IN ("
            "'truck_1t', 'truck_1_5t', 'truck_2t', 'truck_2_5t', 'truck_3_5t', 'reefer_2t'"
            ")",
            name=op.f("ck_vehicles_vehicle_class"),
        ),
        sa.CheckConstraint(
            "payload_capacity_kg > 0 AND gross_vehicle_weight_kg >= payload_capacity_kg",
            name=op.f("ck_vehicles_weights"),
        ),
        sa.CheckConstraint(
            "(crates_per_layer IS NULL OR crates_per_layer > 0) "
            "AND (max_crates_by_weight IS NULL OR max_crates_by_weight > 0) "
            "AND (soft_ripe_max_layers IS NULL OR soft_ripe_max_layers > 0) "
            "AND (firm_max_layers IS NULL OR firm_max_layers > 0) "
            "AND (fuel_l_per_100km IS NULL OR fuel_l_per_100km > 0)",
            name=op.f("ck_vehicles_crate_caps"),
        ),
        sa.ForeignKeyConstraint(
            ["carrier_id"],
            ["carriers.id"],
            name=op.f("fk_vehicles_carrier_id_carriers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicles")),
        sa.UniqueConstraint("plate_number", name=op.f("uq_vehicles_plate_number")),
    )
    op.create_index(op.f("ix_vehicles_carrier_id"), "vehicles", ["carrier_id"], unique=False)
    op.create_index(op.f("ix_vehicles_vehicle_class"), "vehicles", ["vehicle_class"], unique=False)

    op.create_table(
        "organization_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("member_role", sa.String(length=32), nullable=False),
        sa.Column("scoped_factory_id", sa.Uuid(), nullable=True),
        sa.Column("scoped_collection_point_id", sa.Uuid(), nullable=True),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
            "member_role IN ("
            "'owner', 'manager', 'field_staff', "
            "'buyer', 'kcs_remote', 'kcs_gate', 'kcs_lead', "
            "'dispatcher', 'carrier_admin', 'driver', 'finance', 'admin'"
            ")",
            name=op.f("ck_organization_members_member_role"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_members_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_organization_members_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["scoped_factory_id"],
            ["factories.id"],
            name=op.f("fk_organization_members_scoped_factory_id_factories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["scoped_collection_point_id"],
            ["collection_points.id"],
            name=op.f("fk_organization_members_scoped_collection_point_id_collection_points"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organization_members")),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_organization_members_org_user"),
    )
    op.create_index(
        op.f("ix_organization_members_user_id"), "organization_members", ["user_id"], unique=False
    )
    op.create_index(
        op.f("ix_organization_members_scoped_factory_id"),
        "organization_members",
        ["scoped_factory_id"],
        unique=False,
    )
    op.create_index(
        "uq_organization_members_user_primary",
        "organization_members",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_primary = true AND is_active = true"),
        sqlite_where=sa.text("is_primary = 1 AND is_active = 1"),
    )

    # Zero-downtime role backfill from 0001 legacy roles to canonical 7 DB roles.
    op.execute(sa.text("UPDATE users SET role = 'factory_buyer' WHERE role = 'buyer'"))
    op.execute(
        sa.text(
            "UPDATE users SET role = 'factory_kcs' WHERE role IN ('qa_reviewer', 'gate_receiver')"
        )
    )
    op.execute(sa.text("UPDATE users SET role = 'logistics_dispatcher' WHERE role = 'dispatcher'"))

    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("phone", sa.String(length=24), nullable=True))
        batch_op.add_column(sa.Column("primary_org_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column("onboarding_completed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_index(op.f("ix_users_primary_org_id"), ["primary_org_id"], unique=False)
        batch_op.create_foreign_key(
            op.f("fk_users_primary_org_id_organizations"),
            "organizations",
            ["primary_org_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            op.f("ck_users_role"),
            "role IN ("
            "'grower', 'factory_buyer', 'factory_kcs', "
            "'logistics_dispatcher', 'carrier_ops', 'driver_token', 'admin'"
            ")",
        )

    with op.batch_alter_table("revoked_tokens") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_revoked_tokens_token_type"),
            "token_type IN ('access', 'refresh')",
        )


def downgrade() -> None:
    with op.batch_alter_table("revoked_tokens") as batch_op:
        batch_op.drop_constraint(op.f("ck_revoked_tokens_token_type"), type_="check")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint(op.f("ck_users_role"), type_="check")
        batch_op.drop_constraint(op.f("fk_users_primary_org_id_organizations"), type_="foreignkey")
        batch_op.drop_index(op.f("ix_users_primary_org_id"))
        batch_op.drop_column("onboarding_completed_at")
        batch_op.drop_column("last_login_at")
        batch_op.drop_column("primary_org_id")
        batch_op.drop_column("phone")

    # Revert canonical roles back to legacy 0001 names so old app code remains compatible.
    op.execute(sa.text("UPDATE users SET role = 'buyer' WHERE role = 'factory_buyer'"))
    op.execute(sa.text("UPDATE users SET role = 'qa_reviewer' WHERE role = 'factory_kcs'"))
    op.execute(sa.text("UPDATE users SET role = 'dispatcher' WHERE role = 'logistics_dispatcher'"))

    op.drop_index("uq_organization_members_user_primary", table_name="organization_members")
    op.drop_index(
        op.f("ix_organization_members_scoped_factory_id"), table_name="organization_members"
    )
    op.drop_index(op.f("ix_organization_members_user_id"), table_name="organization_members")
    op.drop_table("organization_members")

    op.drop_index(op.f("ix_vehicles_vehicle_class"), table_name="vehicles")
    op.drop_index(op.f("ix_vehicles_carrier_id"), table_name="vehicles")
    op.drop_table("vehicles")

    op.drop_index(op.f("ix_carriers_organization_id"), table_name="carriers")
    op.drop_table("carriers")

    op.drop_index(op.f("ix_factories_province"), table_name="factories")
    op.drop_index(op.f("ix_factories_organization_id"), table_name="factories")
    op.drop_table("factories")

    op.drop_index(op.f("ix_collection_points_province"), table_name="collection_points")
    op.drop_index(op.f("ix_collection_points_organization_id"), table_name="collection_points")
    op.drop_table("collection_points")

    op.drop_index(op.f("ix_organizations_status"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_province"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_org_type"), table_name="organizations")
    op.drop_table("organizations")
