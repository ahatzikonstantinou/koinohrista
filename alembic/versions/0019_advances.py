"""Add earmarked advance requests, commitments, settlements, and payment/credit links."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0019_advances"
down_revision = "0018_credits"
branch_labels = None
depends_on = None

_PA_TARGET_TYPE_0018 = (
    "target_type IN ("
    "'common_charge_assessment', 'specific_bill', 'rent', "
    "'oil', 'oil_buy_in', 'reserve_fund', 'opening_balance'"
    ")"
)
_PA_TARGET_TYPE_0019 = (
    "target_type IN ("
    "'common_charge_assessment', 'specific_bill', 'rent', "
    "'oil', 'oil_buy_in', 'reserve_fund', 'opening_balance', "
    "'advance_request_payer'"
    ")"
)
_PA_SINGLE_TARGET_0018 = (
    "(target_type = 'rent') = (rent_charge_payer_id IS NOT NULL) AND "
    "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
    "(target_type = 'specific_bill') = (expense_bill_id IS NOT NULL) AND "
    "(expense_allocation_id IS NULL OR target_type = 'specific_bill')"
)
_PA_SINGLE_TARGET_0019 = (
    "(target_type = 'rent') = (rent_charge_payer_id IS NOT NULL) AND "
    "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
    "(target_type = 'specific_bill') = (expense_bill_id IS NOT NULL) AND "
    "(expense_allocation_id IS NULL OR target_type = 'specific_bill') AND "
    "(target_type = 'advance_request_payer') = (advance_commitment_id IS NOT NULL)"
)

_CE_TARGET_TYPE_0018 = (
    "target_type IS NULL OR target_type IN ('common_charge_assessment', 'expense_allocation', 'rent_charge_payer')"
)
_CE_TARGET_TYPE_0019 = (
    "target_type IS NULL OR target_type IN ("
    "'common_charge_assessment', 'expense_allocation', "
    "'rent_charge_payer', 'advance_request_payer'"
    ")"
)
_CE_APP_TARGET_0018 = (
    "(entry_type = 'application' AND target_type IS NOT NULL AND "
    "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
    "(target_type = 'expense_allocation') = (expense_allocation_id IS NOT NULL) AND "
    "(target_type = 'rent_charge_payer') = (rent_charge_payer_id IS NOT NULL)) OR "
    "(entry_type != 'application' AND target_type IS NULL AND "
    "common_charge_assessment_id IS NULL AND expense_allocation_id IS NULL AND rent_charge_payer_id IS NULL)"
)
_CE_APP_TARGET_0019 = (
    "(entry_type = 'application' AND target_type IS NOT NULL AND "
    "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
    "(target_type = 'expense_allocation') = (expense_allocation_id IS NOT NULL) AND "
    "(target_type = 'rent_charge_payer') = (rent_charge_payer_id IS NOT NULL) AND "
    "(target_type = 'advance_request_payer') = (advance_commitment_id IS NOT NULL)) OR "
    "(entry_type != 'application' AND target_type IS NULL AND "
    "common_charge_assessment_id IS NULL AND expense_allocation_id IS NULL AND "
    "rent_charge_payer_id IS NULL AND advance_commitment_id IS NULL)"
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
        "ux_oil_purchases_building_scope",
        "oil_purchases",
        ["id", "building_id", "organization_id"],
        unique=True,
    )

    op.create_table(
        "advance_requests",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("purpose_type", sa.String(length=32), nullable=False, server_default="oil_purchase"),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False, server_default="tenant"),
        sa.Column("allocation_profile_id", sa.Integer(), nullable=True, index=True),
        sa.Column("total_requested", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("issued_at", UTCDateTime(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("settled_at", UTCDateTime(), nullable=True),
        sa.Column("cancelled_at", UTCDateTime(), nullable=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=True, index=True),
        sa.Column("oil_purchase_id", sa.Integer(), nullable=True, index=True),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("expense_bill_id", name="uq_advance_requests_expense_bill_id"),
        sa.UniqueConstraint("oil_purchase_id", name="uq_advance_requests_oil_purchase_id"),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_advance_requests_org_idempotency_key",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_advance_requests_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["allocation_profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_advance_requests_profile_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_advance_requests_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["oil_purchase_id", "building_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.building_id", "oil_purchases.organization_id"],
            name="fk_advance_requests_oil_purchase_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("length(trim(title)) > 0", name="required_title"),
        sa.CheckConstraint(
            "purpose_type IN ('oil_purchase', 'repair', 'equipment', 'other')",
            name="purpose_type",
        ),
        sa.CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        sa.CheckConstraint("total_requested > 0", name="positive_total_requested"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'issued', 'settled', 'cancelled')",
            name="status",
        ),
        sa.CheckConstraint(
            "(status = 'settled' AND settled_at IS NOT NULL AND "
            "(expense_bill_id IS NOT NULL OR oil_purchase_id IS NOT NULL)) OR "
            "(status != 'settled' AND settled_at IS NULL)",
            name="settled_state",
        ),
        sa.CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) OR "
            "(status != 'cancelled' AND cancelled_at IS NULL)",
            name="cancelled_state",
        ),
        sa.CheckConstraint(
            "status != 'cancelled' OR (expense_bill_id IS NULL AND oil_purchase_id IS NULL)",
            name="cancelled_no_purchase",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
    )
    op.create_index("ux_advance_requests_org_scope", "advance_requests", ["id", "organization_id"], unique=True)
    op.create_index(
        "ux_advance_requests_scope",
        "advance_requests",
        ["id", "building_id", "organization_id", "currency"],
        unique=True,
    )
    op.create_index(
        "ix_advance_requests_org_building_status",
        "advance_requests",
        ["organization_id", "building_id", "status"],
    )

    op.create_table(
        "advance_settlements",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("advance_request_id", sa.Integer(), nullable=False, index=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=True, index=True),
        sa.Column("oil_purchase_id", sa.Integer(), nullable=True, index=True),
        sa.Column("actual_total_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("collected_total_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("settled_at", UTCDateTime(), nullable=False, index=True),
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
        sa.UniqueConstraint("advance_request_id", name="uq_advance_settlements_advance_request_id"),
        sa.UniqueConstraint("expense_bill_id", name="uq_advance_settlements_expense_bill_id"),
        sa.UniqueConstraint("oil_purchase_id", name="uq_advance_settlements_oil_purchase_id"),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_advance_settlements_org_idempotency_key",
        ),
        sa.ForeignKeyConstraint(
            ["advance_request_id", "building_id", "organization_id", "currency"],
            [
                "advance_requests.id",
                "advance_requests.building_id",
                "advance_requests.organization_id",
                "advance_requests.currency",
            ],
            name="fk_advance_settlements_request_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_advance_settlements_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["oil_purchase_id", "building_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.building_id", "oil_purchases.organization_id"],
            name="fk_advance_settlements_oil_purchase_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "expense_bill_id IS NOT NULL OR oil_purchase_id IS NOT NULL",
            name="required_actual_purchase",
        ),
        sa.CheckConstraint("actual_total_amount > 0", name="positive_actual_total"),
        sa.CheckConstraint("collected_total_amount >= 0", name="non_negative_collected_total"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
    )
    op.create_index("ux_advance_settlements_org_scope", "advance_settlements", ["id", "organization_id"], unique=True)
    op.create_index(
        "ux_advance_settlements_currency_scope",
        "advance_settlements",
        ["id", "organization_id", "currency"],
        unique=True,
    )

    with _sqlite_fk_off_for_rebuild("credit_sources"):
        with op.batch_alter_table("credit_sources") as batch:
            batch.add_column(sa.Column("advance_settlement_id", sa.Integer(), nullable=True))
            batch.create_index("ix_credit_sources_advance_settlement_id", ["advance_settlement_id"])
            batch.create_foreign_key(
                "fk_credit_sources_advance_settlement_scope",
                "advance_settlements",
                ["advance_settlement_id", "organization_id", "currency"],
                ["id", "organization_id", "currency"],
                ondelete="RESTRICT",
            )
            batch.create_check_constraint(
                op.f("ck_credit_sources_advance_settlement_source"),
                "advance_settlement_id IS NULL OR source_type = 'advance_settlement'",
            )

    op.create_table(
        "advance_commitments",
        *_identity(),
        sa.Column("advance_request_id", sa.Integer(), nullable=False, index=True),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("apartment_id", sa.Integer(), nullable=False, index=True),
        sa.Column("payer_responsibility", sa.String(length=20), nullable=False),
        sa.Column("payer_role", sa.String(length=32), nullable=False, server_default="primary_tenant"),
        sa.Column("lease_id", sa.Integer(), nullable=True, index=True),
        sa.Column("lease_payer_id", sa.Integer(), nullable=True, index=True),
        sa.Column("unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("silo", sa.String(length=20), nullable=False, server_default="building"),
        sa.Column("beneficiary_type", sa.String(length=20), nullable=False, server_default="building"),
        sa.Column("beneficiary_unit_owner_id", sa.Integer(), nullable=True, index=True),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("requested_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("collected_amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("actual_share_amount", MoneyDecimal(14, 4), nullable=True),
        sa.Column("settled_credit_source_id", sa.Integer(), nullable=True, index=True),
        sa.Column("settled_expense_allocation_id", sa.Integer(), nullable=True, index=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "advance_request_id",
            "lease_payer_id",
            name="uq_advance_commitments_req_lease_payer",
        ),
        sa.UniqueConstraint(
            "advance_request_id",
            "unit_owner_id",
            name="uq_advance_commitments_req_unit_owner",
        ),
        sa.UniqueConstraint(
            "settled_credit_source_id",
            name="uq_advance_commitments_credit_source_id",
        ),
        sa.UniqueConstraint(
            "settled_expense_allocation_id",
            name="uq_advance_commitments_expense_allocation_id",
        ),
        sa.ForeignKeyConstraint(
            ["advance_request_id", "building_id", "organization_id", "currency"],
            [
                "advance_requests.id",
                "advance_requests.building_id",
                "advance_requests.organization_id",
                "advance_requests.currency",
            ],
            name="fk_advance_commitments_request_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_advance_commitments_apartment_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_advance_commitments_lease_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_advance_commitments_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_advance_commitments_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_advance_commitments_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["settled_credit_source_id", "organization_id", "currency"],
            ["credit_sources.id", "credit_sources.organization_id", "credit_sources.currency"],
            name="fk_advance_commitments_credit_source_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["settled_expense_allocation_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.organization_id"],
            name="fk_advance_commitments_expense_allocation_scope",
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
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint("requested_amount >= 0", name="non_negative_requested_amount"),
        sa.CheckConstraint("collected_amount >= 0", name="non_negative_collected_amount"),
        sa.CheckConstraint(
            "actual_share_amount IS NULL OR actual_share_amount >= 0",
            name="non_negative_actual_share_amount",
        ),
        sa.CheckConstraint(
            "NOT (settled_credit_source_id IS NOT NULL AND settled_expense_allocation_id IS NOT NULL)",
            name="exclusive_settlement_outcome",
        ),
        sa.CheckConstraint(
            "(settled_credit_source_id IS NULL AND settled_expense_allocation_id IS NULL) OR "
            "actual_share_amount IS NOT NULL",
            name="settlement_requires_actual_share",
        ),
    )
    op.create_index("ux_advance_commitments_org_scope", "advance_commitments", ["id", "organization_id"], unique=True)
    op.create_index(
        "ux_advance_commitments_req_scope",
        "advance_commitments",
        ["id", "advance_request_id", "organization_id"],
        unique=True,
    )

    with _sqlite_fk_off_for_rebuild("payment_allocations"):
        with op.batch_alter_table("payment_allocations") as batch:
            batch.add_column(sa.Column("advance_commitment_id", sa.Integer(), nullable=True))
            batch.create_index("ix_payment_allocations_advance_commitment_id", ["advance_commitment_id"])
            batch.create_foreign_key(
                "fk_payment_allocations_advance_commitment_scope",
                "advance_commitments",
                ["advance_commitment_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.drop_constraint(op.f("ck_payment_allocations_target_type"), type_="check")
            batch.create_check_constraint(op.f("ck_payment_allocations_target_type"), _PA_TARGET_TYPE_0019)
            batch.drop_constraint(op.f("ck_payment_allocations_single_allocation_target"), type_="check")
            batch.create_check_constraint(
                op.f("ck_payment_allocations_single_allocation_target"),
                _PA_SINGLE_TARGET_0019,
            )

    with _sqlite_fk_off_for_rebuild("credit_entries"):
        with op.batch_alter_table("credit_entries") as batch:
            batch.add_column(sa.Column("advance_commitment_id", sa.Integer(), nullable=True))
            batch.create_index("ix_credit_entries_advance_commitment_id", ["advance_commitment_id"])
            batch.create_foreign_key(
                "fk_credit_entries_advance_commitment_scope",
                "advance_commitments",
                ["advance_commitment_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.drop_constraint(op.f("ck_credit_entries_target_type"), type_="check")
            batch.create_check_constraint(op.f("ck_credit_entries_target_type"), _CE_TARGET_TYPE_0019)
            batch.drop_constraint(op.f("ck_credit_entries_application_target"), type_="check")
            batch.create_check_constraint(op.f("ck_credit_entries_application_target"), _CE_APP_TARGET_0019)


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        for table_name in (
            "advance_commitments",
            "advance_settlements",
            "advance_requests",
        ):
            if bind.scalar(sa.select(1).select_from(sa.table(table_name)).limit(1)) is not None:
                raise RuntimeError(f"Downgrade requires an empty {table_name} table")

        pa = sa.table(
            "payment_allocations",
            sa.column("target_type"),
            sa.column("advance_commitment_id"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(pa)
                .where(
                    sa.or_(
                        pa.c.target_type == "advance_request_payer",
                        pa.c.advance_commitment_id.is_not(None),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no payment_allocations targeting advance_commitments")

        ce = sa.table(
            "credit_entries",
            sa.column("target_type"),
            sa.column("advance_commitment_id"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(ce)
                .where(
                    sa.or_(
                        ce.c.target_type == "advance_request_payer",
                        ce.c.advance_commitment_id.is_not(None),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no credit_entries targeting advance_commitments")

        cs = sa.table("credit_sources", sa.column("advance_settlement_id"))
        if (
            bind.scalar(
                sa.select(1)
                .select_from(cs)
                .where(cs.c.advance_settlement_id.is_not(None))
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no credit_sources linked to advance_settlements")

    with _sqlite_fk_off_for_rebuild("credit_entries"):
        with op.batch_alter_table("credit_entries") as batch:
            batch.drop_constraint(op.f("ck_credit_entries_application_target"), type_="check")
            batch.create_check_constraint(op.f("ck_credit_entries_application_target"), _CE_APP_TARGET_0018)
            batch.drop_constraint(op.f("ck_credit_entries_target_type"), type_="check")
            batch.create_check_constraint(op.f("ck_credit_entries_target_type"), _CE_TARGET_TYPE_0018)
            batch.drop_constraint("fk_credit_entries_advance_commitment_scope", type_="foreignkey")
            batch.drop_index("ix_credit_entries_advance_commitment_id")
            batch.drop_column("advance_commitment_id")

    with _sqlite_fk_off_for_rebuild("payment_allocations"):
        with op.batch_alter_table("payment_allocations") as batch:
            batch.drop_constraint(op.f("ck_payment_allocations_single_allocation_target"), type_="check")
            batch.create_check_constraint(
                op.f("ck_payment_allocations_single_allocation_target"),
                _PA_SINGLE_TARGET_0018,
            )
            batch.drop_constraint(op.f("ck_payment_allocations_target_type"), type_="check")
            batch.create_check_constraint(op.f("ck_payment_allocations_target_type"), _PA_TARGET_TYPE_0018)
            batch.drop_constraint("fk_payment_allocations_advance_commitment_scope", type_="foreignkey")
            batch.drop_index("ix_payment_allocations_advance_commitment_id")
            batch.drop_column("advance_commitment_id")

    op.drop_table("advance_commitments")

    with _sqlite_fk_off_for_rebuild("credit_sources"):
        with op.batch_alter_table("credit_sources") as batch:
            batch.drop_constraint(op.f("ck_credit_sources_advance_settlement_source"), type_="check")
            batch.drop_constraint("fk_credit_sources_advance_settlement_scope", type_="foreignkey")
            batch.drop_index("ix_credit_sources_advance_settlement_id")
            batch.drop_column("advance_settlement_id")

    op.drop_table("advance_settlements")
    op.drop_table("advance_requests")
    op.drop_index("ux_oil_purchases_building_scope", table_name="oil_purchases")
