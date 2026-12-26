"""Add multi-domain receipt identity, credit sources/entries, inter-silo settlements, and ledger reversals."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0018_credits"
down_revision = "0017_expenses"
branch_labels = None
depends_on = None

_PAYMENT_DOMAIN_0012 = "payment_domain IN ('common_charges', 'private_bill', 'rent')"
_PAYMENT_DOMAIN_0018 = "payment_domain IN ('common_charges', 'private_bill', 'rent', 'combined')"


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
def _sqlite_fk_off_for_rebuild(*table_names: str) -> Iterator[None]:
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
    has_rows = any(
        bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None
        for name in table_names
    )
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
    op.create_index(
        "ux_common_charge_assessments_org_scope",
        "common_charge_assessments",
        ["id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_expense_allocations_org_scope",
        "expense_allocations",
        ["id", "organization_id"],
        unique=True,
    )

    with _sqlite_fk_off_for_rebuild("payments"):
        with op.batch_alter_table("payments") as batch:
            batch.add_column(sa.Column("actual_payer_name", sa.String(length=200), nullable=True))
            batch.add_column(
                sa.Column(
                    "actual_payer_kind",
                    sa.String(length=24),
                    nullable=False,
                    server_default="obligor",
                )
            )
            batch.add_column(sa.Column("actual_payer_user_id", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("recorded_by_user_id", sa.Integer(), nullable=True))
            batch.add_column(
                sa.Column(
                    "beneficiary_type",
                    sa.String(length=20),
                    nullable=False,
                    server_default="building",
                )
            )
            batch.add_column(sa.Column("beneficiary_unit_owner_id", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("reverses_payment_id", sa.Integer(), nullable=True))

            batch.create_index("ix_payments_actual_payer_user_id", ["actual_payer_user_id"])
            batch.create_index("ix_payments_recorded_by_user_id", ["recorded_by_user_id"])
            batch.create_index("ix_payments_beneficiary_unit_owner_id", ["beneficiary_unit_owner_id"])
            batch.create_index("ix_payments_reverses_payment_id", ["reverses_payment_id"])
            batch.create_unique_constraint("uq_payments_reverses_payment_id", ["reverses_payment_id"])

            batch.create_foreign_key(
                op.f("fk_payments_actual_payer_user_id_iam_users"),
                "iam_users",
                ["actual_payer_user_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_foreign_key(
                op.f("fk_payments_recorded_by_user_id_iam_users"),
                "iam_users",
                ["recorded_by_user_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_foreign_key(
                "fk_payments_building_scope",
                "buildings",
                ["building_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payments_apartment_scope",
                "apartments",
                ["apartment_id", "building_id", "organization_id"],
                ["id", "building_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payments_lease_payer_scope",
                "lease_payers",
                ["lease_payer_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payments_unit_owner_scope",
                "unit_owners",
                ["unit_owner_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payments_beneficiary_owner_scope",
                "unit_owners",
                ["beneficiary_unit_owner_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payments_reverses_scope",
                "payments",
                ["reverses_payment_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )

            batch.drop_constraint(op.f("ck_payments_payment_domain"), type_="check")
            batch.create_check_constraint(op.f("ck_payments_payment_domain"), _PAYMENT_DOMAIN_0018)
            batch.create_check_constraint(
                op.f("ck_payments_actual_payer_kind"),
                "actual_payer_kind IN ('obligor', 'co_tenant', 'co_owner', 'third_party', 'benefit_agency', 'manager', 'other')",
            )
            batch.create_check_constraint(
                op.f("ck_payments_beneficiary_type"),
                "beneficiary_type IN ('building', 'unit_owner')",
            )
            batch.create_check_constraint(
                op.f("ck_payments_beneficiary_target"),
                "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
                "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            )
            batch.create_check_constraint(
                op.f("ck_payments_no_self_reversal"),
                "reverses_payment_id IS NULL OR reverses_payment_id != id",
            )

    with _sqlite_fk_off_for_rebuild("payment_allocations"):
        with op.batch_alter_table("payment_allocations") as batch:
            batch.drop_constraint("fk_payment_allocations_payment_scope", type_="foreignkey")
            batch.create_foreign_key(
                "fk_payment_allocations_payment_org_scope",
                "payments",
                ["payment_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="CASCADE",
            )
            batch.create_foreign_key(
                "fk_payment_allocations_assessment_scope",
                "common_charge_assessments",
                ["common_charge_assessment_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payment_allocations_bill_scope",
                "expense_bills",
                ["expense_bill_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payment_allocations_lease_payer_scope",
                "lease_payers",
                ["lease_payer_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_payment_allocations_unit_owner_scope",
                "unit_owners",
                ["unit_owner_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_check_constraint(
                op.f("ck_payment_allocations_payment_domain"),
                _PAYMENT_DOMAIN_0012,
            )

    op.create_index(
        "ux_payment_allocations_org_scope",
        "payment_allocations",
        ["id", "organization_id"],
        unique=True,
    )

    op.create_table(
        "credit_sources",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False),
        sa.Column("payer_role", sa.String(length=32), nullable=False, server_default="primary_tenant"),
        sa.Column("lease_id", sa.Integer(), nullable=True, index=True),
        sa.Column("lease_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("silo", sa.String(length=20), nullable=False),
        sa.Column("beneficiary_type", sa.String(length=20), nullable=False, server_default="building"),
        sa.Column("beneficiary_unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("original_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("effective_date", sa.Date(), nullable=False, index=True),
        sa.Column("is_restricted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("payment_id", sa.Integer(), nullable=True, index=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=True, index=True),
        sa.Column("reverses_source_id", sa.Integer(), nullable=True, index=True),
        sa.Column(
            "recorded_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_credit_sources_org_idempotency_key",
        ),
        sa.UniqueConstraint("reverses_source_id", name="uq_credit_sources_reverses_source_id"),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_credit_sources_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_credit_sources_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_credit_sources_lease_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_credit_sources_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_credit_sources_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_credit_sources_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_credit_sources_payment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_credit_sources_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reverses_source_id", "organization_id"],
            ["credit_sources.id", "credit_sources.organization_id"],
            name="fk_credit_sources_reverses_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("payer_responsibility IN ('tenant', 'owner')", name="payer_responsibility"),
        sa.CheckConstraint("length(trim(payer_role)) > 0", name="required_payer_role"),
        sa.CheckConstraint(
            "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND lease_id IS NULL AND lease_payer_id IS NULL)",
            name="relationship_payer_target",
        ),
        sa.CheckConstraint("silo IN ('building', 'ownership', 'tenancy')", name="silo"),
        sa.CheckConstraint("beneficiary_type IN ('building', 'unit_owner')", name="beneficiary_type"),
        sa.CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            name="beneficiary_target",
        ),
        sa.CheckConstraint(
            "source_type IN ("
            "'overpayment', 'prepayment', 'advance_settlement', "
            "'third_party_expense', 'correction', 'opening_balance'"
            ")",
            name="source_type",
        ),
        sa.CheckConstraint("original_amount > 0", name="positive_original_amount"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        sa.CheckConstraint(
            "reverses_source_id IS NULL OR reverses_source_id != id",
            name="no_self_reversal",
        ),
    )
    op.create_index("ux_credit_sources_org_scope", "credit_sources", ["id", "organization_id"], unique=True)
    op.create_index(
        "ux_credit_sources_currency_scope",
        "credit_sources",
        ["id", "organization_id", "currency"],
        unique=True,
    )
    op.create_index(
        "ix_credit_sources_org_rel",
        "credit_sources",
        ["organization_id", "building_id", "apartment_id", "silo", "currency"],
    )

    op.create_table(
        "credit_entries",
        *_identity(),
        sa.Column("credit_source_id", sa.Integer(), nullable=False, index=True),
        sa.Column("entry_type", sa.String(length=24), nullable=False),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("effective_date", sa.Date(), nullable=False, index=True),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("common_charge_assessment_id", sa.Integer(), nullable=True, index=True),
        sa.Column("expense_allocation_id", sa.Integer(), nullable=True, index=True),
        sa.Column("rent_charge_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("reverses_entry_id", sa.Integer(), nullable=True, index=True),
        sa.Column("counterpart_group_uuid", UUIDString(), nullable=True, index=True),
        sa.Column(
            "recorded_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_credit_entries_org_idempotency_key",
        ),
        sa.UniqueConstraint("reverses_entry_id", name="uq_credit_entries_reverses_entry_id"),
        sa.ForeignKeyConstraint(
            ["credit_source_id", "organization_id", "currency"],
            ["credit_sources.id", "credit_sources.organization_id", "credit_sources.currency"],
            name="fk_credit_entries_source_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["common_charge_assessment_id", "organization_id"],
            ["common_charge_assessments.id", "common_charge_assessments.organization_id"],
            name="fk_credit_entries_assessment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_allocation_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.organization_id"],
            name="fk_credit_entries_expense_allocation_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rent_charge_payer_id", "organization_id"],
            ["rent_charge_payers.id", "rent_charge_payers.organization_id"],
            name="fk_credit_entries_rent_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reverses_entry_id", "credit_source_id", "organization_id"],
            ["credit_entries.id", "credit_entries.credit_source_id", "credit_entries.organization_id"],
            name="fk_credit_entries_reverses_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("entry_type IN ('application', 'refund', 'reversal')", name="entry_type"),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint(
            "target_type IS NULL OR target_type IN ('common_charge_assessment', 'expense_allocation', 'rent_charge_payer')",
            name="target_type",
        ),
        sa.CheckConstraint(
            "(entry_type = 'application' AND target_type IS NOT NULL AND "
            "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
            "(target_type = 'expense_allocation') = (expense_allocation_id IS NOT NULL) AND "
            "(target_type = 'rent_charge_payer') = (rent_charge_payer_id IS NOT NULL)) OR "
            "(entry_type != 'application' AND target_type IS NULL AND "
            "common_charge_assessment_id IS NULL AND expense_allocation_id IS NULL AND rent_charge_payer_id IS NULL)",
            name="application_target",
        ),
        sa.CheckConstraint(
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL) OR "
            "(entry_type != 'reversal' AND reverses_entry_id IS NULL)",
            name="reversal_link",
        ),
        sa.CheckConstraint(
            "reverses_entry_id IS NULL OR reverses_entry_id != id",
            name="no_self_reversal",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
    )
    op.create_index("ux_credit_entries_org_scope", "credit_entries", ["id", "organization_id"], unique=True)
    op.create_index(
        "ux_credit_entries_source_scope",
        "credit_entries",
        ["id", "credit_source_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_credit_entries_currency_scope",
        "credit_entries",
        ["id", "organization_id", "currency"],
        unique=True,
    )
    op.create_index(
        "ix_credit_entries_org_source_date",
        "credit_entries",
        ["organization_id", "credit_source_id", "effective_date"],
    )

    op.create_table(
        "inter_silo_settlements",
        *_identity(),
        sa.Column("counterpart_group_uuid", UUIDString(), nullable=False, index=True),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False),
        sa.Column("lease_id", sa.Integer(), nullable=True, index=True),
        sa.Column("lease_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("from_silo", sa.String(length=20), nullable=False),
        sa.Column("to_silo", sa.String(length=20), nullable=False),
        sa.Column("from_beneficiary_type", sa.String(length=20), nullable=False),
        sa.Column("from_beneficiary_unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("to_beneficiary_type", sa.String(length=20), nullable=False),
        sa.Column("to_beneficiary_unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("credit_entry_id", sa.Integer(), nullable=False, index=True),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("effective_date", sa.Date(), nullable=False, index=True),
        sa.Column("cash_status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("cash_settled_at", UTCDateTime(), nullable=True),
        sa.Column("cash_settlement_reference", sa.String(length=120), nullable=True),
        sa.Column(
            "cash_settled_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("reverses_settlement_id", sa.Integer(), nullable=True, index=True),
        sa.Column(
            "recorded_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("credit_entry_id", name="uq_inter_silo_settlements_credit_entry_id"),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_inter_silo_settlements_org_idempotency_key",
        ),
        sa.UniqueConstraint("reverses_settlement_id", name="uq_inter_silo_settlements_reverses_id"),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_inter_silo_settlements_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_inter_silo_settlements_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_inter_silo_settlements_lease_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_inter_silo_settlements_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["from_beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_from_beneficiary_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["to_beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_to_beneficiary_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["credit_entry_id", "organization_id", "currency"],
            ["credit_entries.id", "credit_entries.organization_id", "credit_entries.currency"],
            name="fk_inter_silo_settlements_credit_entry_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reverses_settlement_id", "organization_id"],
            ["inter_silo_settlements.id", "inter_silo_settlements.organization_id"],
            name="fk_inter_silo_settlements_reverses_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("from_silo IN ('building', 'ownership')", name="from_silo"),
        sa.CheckConstraint("to_silo IN ('building', 'ownership')", name="to_silo"),
        sa.CheckConstraint("from_silo != to_silo", name="distinct_silos"),
        sa.CheckConstraint(
            "(from_silo = 'building' AND from_beneficiary_type = 'building' AND from_beneficiary_unit_owner_id IS NULL) OR "
            "(from_silo = 'ownership' AND from_beneficiary_type = 'unit_owner' AND from_beneficiary_unit_owner_id IS NOT NULL)",
            name="from_beneficiary_target",
        ),
        sa.CheckConstraint(
            "(to_silo = 'building' AND to_beneficiary_type = 'building' AND to_beneficiary_unit_owner_id IS NULL) OR "
            "(to_silo = 'ownership' AND to_beneficiary_type = 'unit_owner' AND to_beneficiary_unit_owner_id IS NOT NULL)",
            name="to_beneficiary_target",
        ),
        sa.CheckConstraint("payer_responsibility IN ('tenant', 'owner')", name="payer_responsibility"),
        sa.CheckConstraint(
            "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND lease_id IS NULL AND lease_payer_id IS NULL)",
            name="relationship_payer_target",
        ),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("cash_status IN ('pending', 'settled', 'reversed')", name="cash_status"),
        sa.CheckConstraint(
            "(cash_status = 'settled' AND cash_settled_at IS NOT NULL) OR "
            "(cash_status != 'settled' AND cash_settled_at IS NULL)",
            name="cash_settlement_state",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        sa.CheckConstraint(
            "reverses_settlement_id IS NULL OR reverses_settlement_id != id",
            name="no_self_reversal",
        ),
    )
    op.create_index(
        "ux_inter_silo_settlements_org_scope",
        "inter_silo_settlements",
        ["id", "organization_id"],
        unique=True,
    )

    op.create_table(
        "ledger_reversals",
        *_identity(),
        sa.Column("original_entity_type", sa.String(length=32), nullable=False),
        sa.Column("original_entity_id", sa.Integer(), nullable=False),
        sa.Column("original_entity_uuid", UUIDString(), nullable=False, index=True),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("effective_at", UTCDateTime(), nullable=False, index=True),
        sa.Column("building_id", sa.Integer(), nullable=True, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=True, index=True),
        sa.Column("lease_id", sa.Integer(), nullable=True, index=True),
        sa.Column("lease_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("counterpart_group_uuid", UUIDString(), nullable=True, index=True),
        sa.Column(
            "recorded_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "original_entity_type",
            "original_entity_id",
            name="uq_ledger_reversals_org_entity",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_ledger_reversals_org_idempotency_key",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_ledger_reversals_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_ledger_reversals_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_ledger_reversals_lease_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_ledger_reversals_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_ledger_reversals_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "original_entity_type IN ("
            "'provider_payment', 'payment', 'payment_allocation', "
            "'credit_source', 'credit_entry', 'advance_settlement', "
            "'inter_silo_settlement', 'expense_bill'"
            ")",
            name="original_entity_type",
        ),
        sa.CheckConstraint("original_entity_id > 0", name="positive_original_entity_id"),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("length(trim(reason)) > 0", name="required_reason"),
        sa.CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_payer_target",
        ),
        sa.CheckConstraint(
            "apartment_id IS NULL OR building_id IS NOT NULL",
            name="apartment_requires_building",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
    )
    op.create_index(
        "ix_ledger_reversals_org_entity_uuid",
        "ledger_reversals",
        ["organization_id", "original_entity_type", "original_entity_uuid"],
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        for table_name in (
            "ledger_reversals",
            "inter_silo_settlements",
            "credit_entries",
            "credit_sources",
        ):
            if bind.scalar(sa.select(1).select_from(sa.table(table_name)).limit(1)) is not None:
                raise RuntimeError(f"Downgrade requires an empty {table_name} table")

        p = sa.table(
            "payments",
            sa.column("id"),
            sa.column("payment_domain"),
            sa.column("actual_payer_name"),
            sa.column("actual_payer_kind"),
            sa.column("beneficiary_unit_owner_id"),
            sa.column("reverses_payment_id"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(p)
                .where(
                    sa.or_(
                        p.c.payment_domain == "combined",
                        p.c.actual_payer_name.is_not(None),
                        p.c.actual_payer_kind != "obligor",
                        p.c.beneficiary_unit_owner_id.is_not(None),
                        p.c.reverses_payment_id.is_not(None),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no payments using 0018 fields")

        pa = sa.table(
            "payment_allocations",
            sa.column("payment_id"),
            sa.column("payment_domain"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(pa.join(p, pa.c.payment_id == p.c.id))
                .where(pa.c.payment_domain != p.c.payment_domain)
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires matching payment_domain on payments and payment_allocations")

    op.drop_table("ledger_reversals")
    op.drop_table("inter_silo_settlements")
    op.drop_table("credit_entries")
    op.drop_table("credit_sources")

    op.drop_index("ux_payment_allocations_org_scope", table_name="payment_allocations")
    with _sqlite_fk_off_for_rebuild("payment_allocations"):
        with op.batch_alter_table("payment_allocations") as batch:
            batch.drop_constraint(op.f("ck_payment_allocations_payment_domain"), type_="check")
            batch.drop_constraint("fk_payment_allocations_unit_owner_scope", type_="foreignkey")
            batch.drop_constraint("fk_payment_allocations_lease_payer_scope", type_="foreignkey")
            batch.drop_constraint("fk_payment_allocations_bill_scope", type_="foreignkey")
            batch.drop_constraint("fk_payment_allocations_assessment_scope", type_="foreignkey")
            batch.drop_constraint("fk_payment_allocations_payment_org_scope", type_="foreignkey")
            batch.create_foreign_key(
                "fk_payment_allocations_payment_scope",
                "payments",
                ["payment_id", "organization_id", "payment_domain"],
                ["id", "organization_id", "payment_domain"],
                ondelete="CASCADE",
            )

    with _sqlite_fk_off_for_rebuild("payments"):
        with op.batch_alter_table("payments") as batch:
            batch.drop_constraint(op.f("ck_payments_no_self_reversal"), type_="check")
            batch.drop_constraint(op.f("ck_payments_beneficiary_target"), type_="check")
            batch.drop_constraint(op.f("ck_payments_beneficiary_type"), type_="check")
            batch.drop_constraint(op.f("ck_payments_actual_payer_kind"), type_="check")
            batch.drop_constraint(op.f("ck_payments_payment_domain"), type_="check")
            batch.create_check_constraint(op.f("ck_payments_payment_domain"), _PAYMENT_DOMAIN_0012)
            batch.drop_constraint("fk_payments_reverses_scope", type_="foreignkey")
            batch.drop_constraint("fk_payments_beneficiary_owner_scope", type_="foreignkey")
            batch.drop_constraint("fk_payments_unit_owner_scope", type_="foreignkey")
            batch.drop_constraint("fk_payments_lease_payer_scope", type_="foreignkey")
            batch.drop_constraint("fk_payments_apartment_scope", type_="foreignkey")
            batch.drop_constraint("fk_payments_building_scope", type_="foreignkey")
            batch.drop_constraint(op.f("fk_payments_recorded_by_user_id_iam_users"), type_="foreignkey")
            batch.drop_constraint(op.f("fk_payments_actual_payer_user_id_iam_users"), type_="foreignkey")
            batch.drop_constraint("uq_payments_reverses_payment_id", type_="unique")
            batch.drop_index("ix_payments_reverses_payment_id")
            batch.drop_index("ix_payments_beneficiary_unit_owner_id")
            batch.drop_index("ix_payments_recorded_by_user_id")
            batch.drop_index("ix_payments_actual_payer_user_id")
            batch.drop_column("reverses_payment_id")
            batch.drop_column("beneficiary_unit_owner_id")
            batch.drop_column("beneficiary_type")
            batch.drop_column("recorded_by_user_id")
            batch.drop_column("actual_payer_user_id")
            batch.drop_column("actual_payer_kind")
            batch.drop_column("actual_payer_name")

    op.drop_index("ux_expense_allocations_org_scope", table_name="expense_allocations")
    op.drop_index("ux_common_charge_assessments_org_scope", table_name="common_charge_assessments")
