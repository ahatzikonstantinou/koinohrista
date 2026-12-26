"""Add submeters, submeter participants, meter reading snapshots, and profile collection mode."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0016_metering"
down_revision = "0015_oil_tank_settlements"
branch_labels = None
depends_on = None

_BUILDING_SCOPE_INDEXES = (
    ("apartments", "ux_apartments_building_scope"),
    ("allocation_profiles", "ux_allocation_profiles_building_scope"),
)


def _identity() -> tuple[sa.Column, ...]:
    return (
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("public_uuid", UUIDString(), nullable=False, unique=True, index=True),
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )


@contextmanager
def _sqlite_fk_off_for_rebuild(table_name: str) -> Iterator[None]:
    """Follow SQLite's documented 12-step table-rebuild procedure for referenced parent tables."""
    if context.is_offline_mode():
        yield
        return
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        yield
        return
    fk_was_on = bool(bind.exec_driver_sql("PRAGMA foreign_keys").scalar())
    if not fk_was_on:
        yield
        return
    has_rows = bind.scalar(sa.select(1).select_from(sa.table(table_name)).limit(1)) is not None
    if not has_rows:
        yield
        return
    with op.get_context().autocommit_block():
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            yield
        finally:
            violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
            if violations:
                raise RuntimeError(f"Foreign key check failed after table rebuild: {violations}")


_AP_METHOD_CK = "ck_allocation_profiles_allocation_method"
_AP_METHOD_0008 = (
    "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', "
    "'equal', 'metered', 'submeter', 'custom')"
)
_AP_METHOD_0016 = (
    "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', "
    "'equal', 'submeter', 'custom')"
)


def upgrade() -> None:
    if not context.is_offline_mode():
        ap = sa.table("allocation_profiles", sa.column("allocation_method"))
        op.execute(ap.update().where(ap.c.allocation_method == "metered").values(allocation_method="submeter"))

    with _sqlite_fk_off_for_rebuild("allocation_profiles"):
        with op.batch_alter_table("allocation_profiles") as batch:
            batch.drop_constraint(op.f(_AP_METHOD_CK), type_="check")
            batch.create_check_constraint(op.f(_AP_METHOD_CK), _AP_METHOD_0016)
            batch.add_column(
                sa.Column(
                    "default_collection_mode",
                    sa.String(length=24),
                    nullable=False,
                    server_default="common_charges",
                )
            )
            batch.create_check_constraint(
                op.f("ck_allocation_profiles_default_collection_mode"),
                "default_collection_mode IN ('common_charges', 'standalone')",
            )

    with op.batch_alter_table("allocation_profile_shares") as batch:
        batch.drop_column("previous_reading")
        batch.drop_column("current_reading")
        batch.drop_column("rollover_max")

    for table_name, index_name in _BUILDING_SCOPE_INDEXES:
        op.create_index(index_name, table_name, ["id", "building_id", "organization_id"], unique=True)

    op.create_table(
        "submeters",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("profile_id", sa.Integer(), nullable=True, index=True),
        sa.Column("replaces_meter_id", sa.Integer(), nullable=True, index=True),
        sa.Column("meter_code", sa.String(length=80), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("initial_reading", MoneyDecimal(14, 4), nullable=False),
        sa.Column("initial_reading_date", sa.Date(), nullable=False),
        sa.Column("rollover_max", MoneyDecimal(14, 4), nullable=True),
        sa.Column("final_reading", MoneyDecimal(14, 4), nullable=True),
        sa.Column("final_reading_date", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("building_id", "meter_code", name="uq_submeters_building_meter_code"),
        sa.UniqueConstraint("replaces_meter_id", name="uq_submeters_replaces_meter_id"),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_submeters_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_submeters_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_submeters_profile_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["replaces_meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_submeters_replaces_meter_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("length(trim(meter_code)) > 0", name="required_meter_code"),
        sa.CheckConstraint("length(trim(unit)) > 0", name="required_unit"),
        sa.CheckConstraint("initial_reading >= 0", name="non_negative_initial_reading"),
        sa.CheckConstraint("rollover_max IS NULL OR rollover_max > 0", name="positive_rollover_max"),
        sa.CheckConstraint(
            "rollover_max IS NULL OR initial_reading <= rollover_max",
            name="initial_reading_within_rollover",
        ),
        sa.CheckConstraint("final_reading IS NULL OR final_reading >= 0", name="non_negative_final_reading"),
        sa.CheckConstraint(
            "final_reading IS NULL OR rollover_max IS NULL OR final_reading <= rollover_max",
            name="final_reading_within_rollover",
        ),
        sa.CheckConstraint(
            "(final_reading IS NULL) = (final_reading_date IS NULL)",
            name="final_reading_pair",
        ),
        sa.CheckConstraint(
            "final_reading_date IS NULL OR final_reading_date >= initial_reading_date",
            name="valid_final_reading_date",
        ),
        sa.CheckConstraint(
            "replaces_meter_id IS NULL OR replaces_meter_id != id",
            name="no_self_replacement",
        ),
    )
    op.create_index(
        "ux_submeters_building_scope",
        "submeters",
        ["id", "building_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_submeters_apt_scope",
        "submeters",
        ["id", "apartment_id", "building_id", "organization_id"],
        unique=True,
    )

    op.create_table(
        "submeter_participants",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("profile_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("meter_id", sa.Integer(), nullable=True, index=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "profile_id",
            "apartment_id",
            name="uq_submeter_participants_profile_apartment",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_submeter_participants_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_submeter_participants_profile_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_submeter_participants_apartment_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_submeter_participants_meter_scope",
            ondelete="RESTRICT",
        ),
    )

    op.create_table(
        "meter_reading_snapshots",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("meter_id", sa.Integer(), nullable=False, index=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=True, index=True),
        sa.Column("base_reading_id", sa.Integer(), nullable=True, index=True),
        sa.Column("reading_date", sa.Date(), nullable=False, index=True),
        sa.Column("current_reading", MoneyDecimal(14, 4), nullable=False),
        sa.Column("reading_type", sa.String(length=24), nullable=False),
        sa.Column("previous_reading", MoneyDecimal(14, 4), nullable=True),
        sa.Column("previous_reading_date", sa.Date(), nullable=True),
        sa.Column("rollover_max", MoneyDecimal(14, 4), nullable=True),
        sa.Column("consumption_delta", MoneyDecimal(14, 4), nullable=True),
        sa.Column("allocated_share_pct", MoneyDecimal(7, 4), nullable=True),
        sa.Column("allocated_amount", MoneyDecimal(14, 4), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("is_frozen", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "expense_bill_id",
            "meter_id",
            name="uq_meter_reading_snapshots_bill_meter",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_meter_reading_snapshots_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_meter_reading_snapshots_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_meter_reading_snapshots_meter_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_meter_reading_snapshots_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["base_reading_id", "apartment_id", "building_id", "organization_id"],
            [
                "meter_reading_snapshots.id",
                "meter_reading_snapshots.apartment_id",
                "meter_reading_snapshots.building_id",
                "meter_reading_snapshots.organization_id",
            ],
            name="fk_meter_reading_snapshots_base_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "reading_type IN ('initial', 'estimate', 'settlement', 'replacement_final', 'replacement_initial')",
            name="reading_type",
        ),
        sa.CheckConstraint("current_reading >= 0", name="non_negative_current_reading"),
        sa.CheckConstraint(
            "previous_reading IS NULL OR previous_reading >= 0",
            name="non_negative_previous_reading",
        ),
        sa.CheckConstraint("rollover_max IS NULL OR rollover_max > 0", name="positive_rollover_max"),
        sa.CheckConstraint(
            "consumption_delta IS NULL OR consumption_delta >= 0",
            name="non_negative_consumption_delta",
        ),
        sa.CheckConstraint(
            "allocated_share_pct IS NULL OR (allocated_share_pct >= 0 AND allocated_share_pct <= 100)",
            name="allocated_share_pct_range",
        ),
        sa.CheckConstraint(
            "allocated_amount IS NULL OR allocated_amount >= 0",
            name="non_negative_allocated_amount",
        ),
        sa.CheckConstraint(
            "period_start IS NULL OR period_end IS NULL OR period_start <= period_end",
            name="valid_period_dates",
        ),
        sa.CheckConstraint(
            "reading_type NOT IN ('initial', 'replacement_initial') OR expense_bill_id IS NULL",
            name="baseline_without_expense",
        ),
        sa.CheckConstraint(
            "base_reading_id IS NULL OR base_reading_id != id",
            name="no_self_base_reading",
        ),
    )
    op.create_index(
        "ux_meter_reading_snapshots_apt_scope",
        "meter_reading_snapshots",
        ["id", "apartment_id", "building_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ix_meter_reading_snapshots_org_meter_date",
        "meter_reading_snapshots",
        ["organization_id", "meter_id", "reading_date"],
    )


def downgrade() -> None:
    new_tables = (
        "meter_reading_snapshots",
        "submeter_participants",
        "submeters",
    )
    if not context.is_offline_mode():
        bind = op.get_bind()
        for name in new_tables:
            if bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None:
                raise RuntimeError(f"Downgrade requires an empty {name} table")
        ap = sa.table("allocation_profiles", sa.column("default_collection_mode"))
        if (
            bind.scalar(
                sa.select(1).select_from(ap).where(ap.c.default_collection_mode != "common_charges").limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no allocation_profiles using standalone collection mode")

    for name in new_tables:
        op.drop_table(name)

    for table_name, index_name in reversed(_BUILDING_SCOPE_INDEXES):
        op.drop_index(index_name, table_name=table_name)

    with op.batch_alter_table("allocation_profile_shares") as batch:
        batch.add_column(sa.Column("previous_reading", MoneyDecimal(14, 4), nullable=True))
        batch.add_column(sa.Column("current_reading", MoneyDecimal(14, 4), nullable=True))
        batch.add_column(sa.Column("rollover_max", MoneyDecimal(14, 4), nullable=True))

    with _sqlite_fk_off_for_rebuild("allocation_profiles"):
        with op.batch_alter_table("allocation_profiles") as batch:
            batch.drop_constraint(op.f("ck_allocation_profiles_default_collection_mode"), type_="check")
            batch.drop_column("default_collection_mode")
            batch.drop_constraint(op.f(_AP_METHOD_CK), type_="check")
            batch.create_check_constraint(op.f(_AP_METHOD_CK), _AP_METHOD_0008)
