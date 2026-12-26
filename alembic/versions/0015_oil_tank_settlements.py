"""Add oil purchase allocations, tank settlements, reserve fund entries, and expense allocations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0015_oil_tank_settlements"
down_revision = "0014_rent_settlement"
branch_labels = None
depends_on = None

# Candidate keys including PK; existing rows require no rewrite or backfill.
_PARENT_SCOPE_INDEXES = (
    ("buildings", "ux_buildings_scope"),
    ("apartments", "ux_apartments_scope"),
    ("unit_owners", "ux_unit_owners_scope"),
    ("leases", "ux_leases_scope"),
    ("lease_payers", "ux_lease_payers_scope"),
    ("oil_purchases", "ux_oil_purchases_scope"),
    ("oil_tank_balances", "ux_oil_tank_balances_scope"),
    ("payments", "ux_payments_org_scope"),
)

_PA_TARGET_CK = "ck_payment_allocations_single_allocation_target"
_PA_TARGET_0012 = (
    "(target_type = 'rent') = (rent_charge_payer_id IS NOT NULL) AND "
    "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
    "(target_type = 'specific_bill') = (expense_bill_id IS NOT NULL)"
)
_PA_TARGET_0015 = (
    _PA_TARGET_0012 + " AND (expense_allocation_id IS NULL OR target_type = 'specific_bill')"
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
def _sqlite_fk_off_for_rebuild() -> Iterator[None]:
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
    has_rows = bind.scalar(sa.select(1).select_from(sa.table("expense_bills")).limit(1)) is not None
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


def upgrade() -> None:
    for table_name, index_name in _PARENT_SCOPE_INDEXES:
        op.create_index(index_name, table_name, ["id", "organization_id"], unique=True)

    with _sqlite_fk_off_for_rebuild():
        with op.batch_alter_table("expense_bills") as batch:
            batch.add_column(sa.Column("lease_id", sa.Integer(), nullable=True))
            batch.add_column(
                sa.Column("entry_direction", sa.String(length=16), nullable=False, server_default="charge")
            )
            batch.add_column(
                sa.Column("origin_type", sa.String(length=24), nullable=False, server_default="manual")
            )
            batch.add_column(
                sa.Column("manual_override", sa.Boolean(), nullable=False, server_default=sa.false())
            )
            batch.create_index("ix_expense_bills_lease_id", ["lease_id"])
            batch.create_foreign_key(
                op.f("fk_expense_bills_lease_id_leases"),
                "leases",
                ["lease_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_entry_direction"),
                "entry_direction IN ('charge', 'refund')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_origin_type"),
                "origin_type IN ('manual', 'oil_purchase', 'oil_move_in', 'oil_move_out')",
            )

    op.create_index("ux_expense_bills_scope", "expense_bills", ["id", "organization_id"], unique=True)

    op.create_table(
        "oil_purchase_allocations",
        *_identity(),
        sa.Column("oil_purchase_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "allocation_profile_id",
            sa.Integer(),
            sa.ForeignKey("allocation_profiles.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "expense_bill_id",
            sa.Integer(),
            sa.ForeignKey("expense_bills.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False),
        sa.Column("share_pct", MoneyDecimal(7, 4), nullable=False),
        sa.Column("allocated_liters", MoneyDecimal(14, 4), nullable=False),
        sa.Column("allocated_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("is_closed_unit", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "oil_purchase_id",
            "apartment_id",
            name="uq_oil_purchase_allocations_purchase_apartment",
        ),
        sa.ForeignKeyConstraint(
            ["oil_purchase_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.organization_id"],
            name="fk_oil_purchase_allocations_purchase_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_oil_purchase_allocations_apartment_scope",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        sa.CheckConstraint("share_pct >= 0 AND share_pct <= 100", name="share_pct_range"),
        sa.CheckConstraint("allocated_liters >= 0", name="non_negative_allocated_liters"),
        sa.CheckConstraint("allocated_amount >= 0", name="non_negative_allocated_amount"),
    )
    op.create_index(
        "ix_oil_purchase_allocations_org_apt_purchase",
        "oil_purchase_allocations",
        ["organization_id", "apartment_id", "oil_purchase_id"],
    )

    op.create_table(
        "oil_tank_settlements",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("lease_id", sa.Integer(), nullable=False, index=True),
        sa.Column("oil_tank_balance_id", sa.Integer(), nullable=False, index=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=True, index=True),
        sa.Column("settlement_type", sa.String(length=20), nullable=False),
        sa.Column("settlement_date", sa.Date(), nullable=False, index=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("valuation_method", sa.String(length=32), nullable=False),
        sa.Column("remaining_liters", MoneyDecimal(14, 4), nullable=False),
        sa.Column("effective_unit_price", MoneyDecimal(8, 4), nullable=False),
        sa.Column("tank_total_value", MoneyDecimal(14, 4), nullable=False),
        sa.Column("share_pct", MoneyDecimal(7, 4), nullable=False),
        sa.Column("gross_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("offset_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("net_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("manual_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("valuation_snapshot_json", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_oil_tank_settlements_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_oil_tank_settlements_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_oil_tank_settlements_lease_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["oil_tank_balance_id", "organization_id"],
            ["oil_tank_balances.id", "oil_tank_balances.organization_id"],
            name="fk_oil_tank_settlements_balance_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_oil_tank_settlements_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("settlement_type IN ('move_in', 'move_out')", name="settlement_type"),
        sa.CheckConstraint(
            "valuation_method IN ('fifo_layers', 'fifo', 'weighted_average', 'manual')",
            name="valuation_method",
        ),
        sa.CheckConstraint("status IN ('confirmed', 'settled', 'void')", name="status"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("remaining_liters >= 0", name="non_negative_remaining_liters"),
        sa.CheckConstraint("effective_unit_price >= 0", name="non_negative_effective_unit_price"),
        sa.CheckConstraint("tank_total_value >= 0", name="non_negative_tank_total_value"),
        sa.CheckConstraint("share_pct >= 0 AND share_pct <= 100", name="share_pct_range"),
        sa.CheckConstraint("gross_amount >= 0", name="non_negative_gross_amount"),
        sa.CheckConstraint("offset_amount >= 0", name="non_negative_offset_amount"),
        sa.CheckConstraint("net_amount >= 0", name="non_negative_net_amount"),
        sa.CheckConstraint(
            "(settlement_type = 'move_in' AND offset_amount = 0) OR "
            "(settlement_type = 'move_out' AND offset_amount <= gross_amount)",
            name="offset_bounds",
        ),
    )
    op.create_index(
        "ux_oil_tank_settlements_scope",
        "oil_tank_settlements",
        ["id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ix_oil_tank_settlements_org_lease_type",
        "oil_tank_settlements",
        ["organization_id", "lease_id", "settlement_type"],
    )
    op.create_index(
        "ix_oil_tank_settlements_org_building_date",
        "oil_tank_settlements",
        ["organization_id", "building_id", "settlement_date"],
    )

    op.create_table(
        "oil_tank_settlement_payers",
        *_identity(),
        sa.Column("settlement_id", sa.Integer(), nullable=False, index=True),
        sa.Column("lease_payer_id", sa.Integer(), nullable=False, index=True),
        sa.Column("payer_name", sa.String(length=200), nullable=False),
        sa.Column("split_pct", MoneyDecimal(7, 4), nullable=False),
        sa.Column("gross_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("offset_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("net_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("offset_details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "settlement_id",
            "lease_payer_id",
            name="uq_oil_tank_settlement_payers_settlement_payer",
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id", "organization_id"],
            ["oil_tank_settlements.id", "oil_tank_settlements.organization_id"],
            name="fk_oil_tank_settlement_payers_settlement_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_oil_tank_settlement_payers_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("length(trim(payer_name)) > 0", name="required_payer_name"),
        sa.CheckConstraint("split_pct >= 0 AND split_pct <= 100", name="split_pct_range"),
        sa.CheckConstraint("gross_amount >= 0", name="non_negative_gross_amount"),
        sa.CheckConstraint("offset_amount >= 0", name="non_negative_offset_amount"),
        sa.CheckConstraint("net_amount >= 0", name="non_negative_net_amount"),
        sa.CheckConstraint("offset_amount <= gross_amount", name="offset_within_gross"),
    )

    op.create_table(
        "reserve_fund_entries",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column(
            "apartment_id",
            sa.Integer(),
            sa.ForeignKey("apartments.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "lease_payer_id",
            sa.Integer(),
            sa.ForeignKey("lease_payers.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("oil_tank_settlement_id", sa.Integer(), nullable=True, index=True),
        sa.Column("payment_id", sa.Integer(), nullable=True, index=True),
        sa.Column("entry_date", sa.Date(), nullable=False, index=True),
        sa.Column("entry_type", sa.String(length=24), nullable=False),
        sa.Column("party_type", sa.String(length=20), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("manual_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_reserve_fund_entries_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["oil_tank_settlement_id", "organization_id"],
            ["oil_tank_settlements.id", "oil_tank_settlements.organization_id"],
            name="fk_reserve_fund_entries_settlement_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_reserve_fund_entries_payment_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "entry_type IN ('contribution', 'withdrawal', 'replenishment', 'offset_recovery')",
            name="entry_type",
        ),
        sa.CheckConstraint("party_type IN ('building', 'owner', 'tenant')", name="party_type"),
        sa.CheckConstraint(
            "source_type IN ('manual', 'oil_move_in', 'oil_move_out', 'oil_move_out_offset', 'common_charges')",
            name="source_type",
        ),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
    )
    op.create_index(
        "ix_reserve_fund_entries_org_building_date",
        "reserve_fund_entries",
        ["organization_id", "building_id", "entry_date"],
    )

    op.create_table(
        "expense_allocations",
        *_identity(),
        sa.Column("expense_bill_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("lease_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False),
        sa.Column("payer_name", sa.String(length=200), nullable=False),
        sa.Column("share_pct", MoneyDecimal(7, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("amount_due", MoneyDecimal(14, 4), nullable=False),
        sa.Column("amount_paid", MoneyDecimal(14, 4), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "expense_bill_id",
            "lease_payer_id",
            name="uq_expense_allocations_bill_lease_payer",
        ),
        sa.UniqueConstraint(
            "expense_bill_id",
            "unit_owner_id",
            name="uq_expense_allocations_bill_unit_owner",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_expense_allocations_bill_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_expense_allocations_apartment_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_expense_allocations_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_expense_allocations_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("payer_responsibility IN ('tenant', 'owner')", name="payer_responsibility"),
        sa.CheckConstraint("share_pct >= 0 AND share_pct <= 100", name="share_pct_range"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("amount_due >= 0", name="non_negative_amount_due"),
        sa.CheckConstraint("amount_paid >= 0", name="non_negative_amount_paid"),
        sa.CheckConstraint("status IN ('unpaid', 'partially_paid', 'paid')", name="status"),
        sa.CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_payer_target",
        ),
        sa.CheckConstraint(
            "(payer_responsibility = 'tenant' AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND lease_payer_id IS NULL)",
            name="responsibility_target",
        ),
    )
    op.create_index(
        "ux_expense_allocations_scope",
        "expense_allocations",
        ["id", "organization_id", "expense_bill_id"],
        unique=True,
    )
    op.create_index(
        "ix_expense_allocations_org_lease_payer",
        "expense_allocations",
        ["organization_id", "lease_id", "lease_payer_id"],
    )

    with op.batch_alter_table("payment_allocations") as batch:
        batch.add_column(sa.Column("expense_allocation_id", sa.Integer(), nullable=True))
        batch.create_index("ix_payment_allocations_expense_allocation_id", ["expense_allocation_id"])
        batch.create_foreign_key(
            "fk_payment_allocations_expense_allocation_scope",
            "expense_allocations",
            ["expense_allocation_id", "organization_id", "expense_bill_id"],
            ["id", "organization_id", "expense_bill_id"],
            ondelete="RESTRICT",
        )
        batch.drop_constraint(op.f(_PA_TARGET_CK), type_="check")
        batch.create_check_constraint(op.f(_PA_TARGET_CK), _PA_TARGET_0015)


def downgrade() -> None:
    new_tables = (
        "expense_allocations",
        "reserve_fund_entries",
        "oil_tank_settlement_payers",
        "oil_tank_settlements",
        "oil_purchase_allocations",
    )
    if not context.is_offline_mode():
        bind = op.get_bind()
        for name in new_tables:
            if bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None:
                raise RuntimeError(f"Downgrade requires an empty {name} table")
        pa = sa.table("payment_allocations", sa.column("expense_allocation_id"))
        if bind.scalar(sa.select(1).select_from(pa).where(pa.c.expense_allocation_id.is_not(None)).limit(1)) is not None:
            raise RuntimeError("Downgrade requires no payment_allocations linked to expense_allocations")
        eb = sa.table(
            "expense_bills",
            sa.column("lease_id"),
            sa.column("entry_direction"),
            sa.column("origin_type"),
            sa.column("manual_override"),
        )
        has_eb_data = bind.scalar(
            sa.select(1)
            .select_from(eb)
            .where(
                sa.or_(
                    eb.c.lease_id.is_not(None),
                    eb.c.entry_direction != "charge",
                    eb.c.origin_type != "manual",
                    eb.c.manual_override.is_(True),
                )
            )
            .limit(1)
        )
        if has_eb_data is not None:
            raise RuntimeError("Downgrade requires no expense_bills using 0015 fields")

    with op.batch_alter_table("payment_allocations") as batch:
        batch.drop_constraint(op.f(_PA_TARGET_CK), type_="check")
        batch.create_check_constraint(op.f(_PA_TARGET_CK), _PA_TARGET_0012)
        batch.drop_constraint("fk_payment_allocations_expense_allocation_scope", type_="foreignkey")
        batch.drop_index("ix_payment_allocations_expense_allocation_id")
        batch.drop_column("expense_allocation_id")

    for name in new_tables:
        op.drop_table(name)

    op.drop_index("ux_expense_bills_scope", table_name="expense_bills")
    with _sqlite_fk_off_for_rebuild():
        with op.batch_alter_table("expense_bills") as batch:
            batch.drop_constraint(op.f("ck_expense_bills_origin_type"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_entry_direction"), type_="check")
            batch.drop_constraint(op.f("fk_expense_bills_lease_id_leases"), type_="foreignkey")
            batch.drop_index("ix_expense_bills_lease_id")
            batch.drop_column("manual_override")
            batch.drop_column("origin_type")
            batch.drop_column("entry_direction")
            batch.drop_column("lease_id")

    for table_name, index_name in reversed(_PARENT_SCOPE_INDEXES):
        op.drop_index(index_name, table_name=table_name)
