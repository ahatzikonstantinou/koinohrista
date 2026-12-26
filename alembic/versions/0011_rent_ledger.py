"""Store versioned rent terms, issued charges, allocations and settlements."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0011_rent_ledger"
down_revision = "0010_jurisdiction"
branch_labels = None
depends_on = None

_PAYER_INTERVAL = "valid_to IS NULL OR valid_from IS NULL OR valid_from < valid_to"
_PAYER_INDEX = "ix_lease_payers_org_lease_valid_from"


def _reference(name: str, table: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.Integer(), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"),
        nullable=nullable, index=True,
    )


def _identity() -> tuple[sa.Column, ...]:
    return (
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("public_uuid", sa.String(36), nullable=False, unique=True, index=True),
        _reference("organization_id", "iam_organizations"),
    )


def upgrade() -> None:
    # Current rent and active flags cannot reconstruct historical terms or payer splits.
    # Check before rebuilding lease_payers, which has incoming SET NULL references.
    if not context.is_offline_mode():
        for table in ("leases", "lease_payers"):
            query = sa.select(1).select_from(sa.table(table)).limit(1)
            if op.get_bind().scalar(query) is not None:
                raise RuntimeError(f"0011_rent_ledger requires an empty {table} table")

    with op.batch_alter_table("lease_payers") as batch:
        batch.add_column(sa.Column("valid_from", sa.Date()))
        batch.add_column(sa.Column("valid_to", sa.Date()))
        batch.create_check_constraint(op.f("ck_lease_payers_valid_interval"), _PAYER_INTERVAL)
        batch.create_index(_PAYER_INDEX, ["organization_id", "lease_id", "valid_from"])

    op.create_table(
        "lease_rent_terms",
        *_identity(),
        _reference("lease_id", "leases"),
        sa.Column("monthly_amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date()),
        sa.Column("coverage_from", sa.Date()),
        sa.Column("coverage_to", sa.Date()),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("billing_cycle", sa.String(32), nullable=False),
        sa.Column("due_day", sa.Integer(), nullable=False),
        sa.Column("proration_strategy", sa.String(32), nullable=False),
        sa.Column("clause_code", sa.String(128)),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("monthly_amount >= 0", name="non_negative_monthly_amount"),
        sa.CheckConstraint("due_day BETWEEN 1 AND 31", name="valid_due_day"),
        sa.CheckConstraint("valid_to IS NULL OR valid_from < valid_to", name="valid_interval"),
        sa.CheckConstraint(
            "coverage_to IS NULL OR coverage_from IS NULL OR coverage_from < coverage_to",
            name="valid_coverage",
        ),
    )
    op.create_index(
        "ix_lease_rent_terms_org_lease_valid_from", "lease_rent_terms",
        ["organization_id", "lease_id", "valid_from"],
    )
    op.create_table(
        "rent_charges",
        *_identity(),
        _reference("lease_id", "leases"),
        _reference("rent_term_id", "lease_rent_terms", nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("coverage_from", sa.Date(), nullable=False),
        sa.Column("coverage_to", sa.Date(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_date", sa.Date()),
        sa.Column("contractual_amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("amount_due", sa.Numeric(14, 4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("calculation_snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "organization_id", "lease_id", "period_start",
            name="uq_rent_charges_org_lease_period_start",
        ),
        sa.CheckConstraint("period_start < period_end", name="valid_period"),
        sa.CheckConstraint(
            "period_start <= coverage_from AND coverage_from < coverage_to "
            "AND coverage_to <= period_end",
            name="coverage_within_period",
        ),
        sa.CheckConstraint("contractual_amount >= 0", name="non_negative_contractual_amount"),
        sa.CheckConstraint("amount_due >= 0", name="non_negative_amount_due"),
    )
    op.create_table(
        "rent_charge_payers",
        *_identity(),
        _reference("rent_charge_id", "rent_charges"),
        _reference("payer_id", "lease_payers"),
        sa.Column("amount_responsible", sa.Numeric(14, 4), nullable=False),
        sa.Column("allocation_type", sa.String(32), nullable=False),
        sa.Column("allocation_value", sa.Numeric(14, 4), nullable=False),
        sa.Column("due_date", sa.Date()),
        sa.Column("grace_days", sa.Integer(), nullable=False),
        sa.Column("valid_from", sa.Date()),
        sa.Column("valid_to", sa.Date()),
        sa.Column("allocation_snapshot", sa.JSON(), nullable=False),
        sa.CheckConstraint("amount_responsible >= 0", name="non_negative_amount_responsible"),
        sa.CheckConstraint("allocation_value >= 0", name="non_negative_allocation_value"),
        sa.CheckConstraint("grace_days >= 0", name="non_negative_grace_days"),
        sa.CheckConstraint(_PAYER_INTERVAL, name="valid_interval"),
    )
    op.create_table(
        "rent_charge_beneficiaries",
        *_identity(),
        _reference("rent_charge_id", "rent_charges"),
        _reference("beneficiary_id", "unit_owners"),
        sa.Column("amount_expected", sa.Numeric(14, 4), nullable=False),
        sa.Column("ownership_right", sa.String(32), nullable=False),
        sa.Column("share_percentage", sa.Numeric(7, 4), nullable=False),
        sa.Column("beneficiary_snapshot", sa.JSON(), nullable=False),
        sa.CheckConstraint("amount_expected >= 0", name="non_negative_amount_expected"),
        sa.CheckConstraint("share_percentage BETWEEN 0 AND 100", name="valid_share_percentage"),
    )
    op.create_table(
        "rent_settlements",
        *_identity(),
        _reference("rent_charge_payer_id", "rent_charge_payers"),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("settlement_type", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_uuid", sa.String(36)),
        _reference("actor_user_id", "iam_users", nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.CheckConstraint("amount <> 0", name="nonzero_amount"),
        sa.CheckConstraint(
            "settlement_type IN ('historical', 'deposit_offset', 'correction')",
            name="valid_settlement_type",
        ),
    )


def downgrade() -> None:
    op.drop_table("rent_settlements")
    op.drop_table("rent_charge_beneficiaries")
    op.drop_table("rent_charge_payers")
    op.drop_table("rent_charges")
    op.drop_table("lease_rent_terms")
    with op.batch_alter_table("lease_payers") as batch:
        batch.drop_index(_PAYER_INDEX)
        batch.drop_constraint(op.f("ck_lease_payers_valid_interval"), type_="check")
        batch.drop_column("valid_to")
        batch.drop_column("valid_from")
