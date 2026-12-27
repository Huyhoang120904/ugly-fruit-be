"""Drop deferred logistics/carrier/vehicle tables and narrow identity check constraints.

Revision ID: 0005_drop_deferred_flows
Revises: 0004_lot_org_ownership
Create Date: 2026-12-26 22:35:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_drop_deferred_flows"
down_revision: str | None = "0004_lot_org_ownership"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_payload = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    # Defensive cleanup of deferred role/org/fleet records (no-op on clean live DB).
    op.execute(
        sa.text(
            "DELETE FROM organization_members "
            "WHERE member_role IN ('dispatcher', 'carrier_admin', 'driver', 'finance')"
        )
    )
    op.execute(
        sa.text(
            "UPDATE users SET primary_org_id = NULL "
            "WHERE primary_org_id IN (SELECT id FROM organizations WHERE org_type = 'carrier')"
        )
    )
    op.execute(
        sa.text(
            "DELETE FROM users "
            "WHERE role IN ('logistics_dispatcher', 'carrier_ops', 'driver_token')"
        )
    )
    op.execute(sa.text("DELETE FROM vehicles"))
    op.execute(sa.text("DELETE FROM carriers"))
    op.execute(sa.text("DELETE FROM organizations WHERE org_type = 'carrier'"))

    op.drop_index(op.f("ix_vehicles_vehicle_class"), table_name="vehicles")
    op.drop_index(op.f("ix_vehicles_carrier_id"), table_name="vehicles")
    op.drop_table("vehicles")

    op.drop_index(op.f("ix_carriers_organization_id"), table_name="carriers")
    op.drop_table("carriers")

    with op.batch_alter_table("organizations") as batch_op:
        batch_op.drop_constraint(op.f("ck_organizations_org_type"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_organizations_org_type"),
            "org_type IN ('collection_point', 'cooperative', 'factory', 'platform_ops')",
        )

    with op.batch_alter_table("organization_members") as batch_op:
        batch_op.drop_constraint(op.f("ck_organization_members_member_role"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_organization_members_member_role"),
            "member_role IN ("
            "'owner', 'manager', 'field_staff', "
            "'buyer', 'kcs_remote', 'kcs_gate', 'kcs_lead', 'admin'"
            ")",
        )

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint(op.f("ck_users_role"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_users_role"),
            "role IN ('grower', 'factory_buyer', 'factory_kcs', 'admin')",
        )


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint(op.f("ck_users_role"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_users_role"),
            "role IN ("
            "'grower', 'factory_buyer', 'factory_kcs', "
            "'logistics_dispatcher', 'carrier_ops', 'driver_token', 'admin'"
            ")",
        )

    with op.batch_alter_table("organization_members") as batch_op:
        batch_op.drop_constraint(op.f("ck_organization_members_member_role"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_organization_members_member_role"),
            "member_role IN ("
            "'owner', 'manager', 'field_staff', "
            "'buyer', 'kcs_remote', 'kcs_gate', 'kcs_lead', "
            "'dispatcher', 'carrier_admin', 'driver', 'finance', 'admin'"
            ")",
        )

    with op.batch_alter_table("organizations") as batch_op:
        batch_op.drop_constraint(op.f("ck_organizations_org_type"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_organizations_org_type"),
            "org_type IN ('collection_point', 'cooperative', 'factory', 'carrier', 'platform_ops')",
        )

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
