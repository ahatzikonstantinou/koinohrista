"""Scope payments and link rent installments to issued payer charges."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0012_rent_payments"
down_revision = "0011_rent_ledger"
branch_labels = None
depends_on = None

_TARGET = "ck_payment_allocations_single_allocation_target"
_PAYMENT_FK = "fk_payment_allocations_payment_id_payments"
_PAYER_INDEX = "ux_rent_charge_payers_scope"
_RENT_INDEX = "ix_payment_allocations_rent_charge_payer_id"


def _require_empty_ledger() -> None:
    # Rebuilding payments can cascade into allocations. Neither direction can
    # infer or discard the original payment scope safely.
    if not context.is_offline_mode():
        for table in ("payment_allocations", "payments"):
            query = sa.select(1).select_from(sa.table(table)).limit(1)
            if op.get_bind().scalar(query) is not None:
                raise RuntimeError(f"{revision} requires an empty {table} table")


def _target_references(batch, ondelete: str) -> None:
    for column, table in (
        ("common_charge_assessment_id", "common_charge_assessments"),
        ("expense_bill_id", "expense_bills"),
    ):
        name = op.f(f"fk_payment_allocations_{column}_{table}")
        batch.drop_constraint(name, type_="foreignkey")
        batch.create_foreign_key(name, table, [column], ["id"], ondelete=ondelete)


def upgrade() -> None:
    _require_empty_ledger()
    with op.batch_alter_table("payments") as batch:
        batch.add_column(sa.Column("payment_domain", sa.String(32), nullable=False))
        batch.add_column(sa.Column("idempotency_operation", sa.String(64), nullable=False))
        batch.add_column(sa.Column("idempotency_key", sa.String(255)))
        batch.create_check_constraint(
            op.f("ck_payments_payment_domain"),
            "payment_domain IN ('common_charges', 'private_bill', 'rent')",
        )
        batch.create_check_constraint(
            op.f("ck_payments_idempotency"),
            "length(trim(idempotency_operation)) > 0 AND "
            "(idempotency_key IS NULL OR length(trim(idempotency_key)) > 0)",
        )
        batch.create_unique_constraint(
            "uq_payments_org_operation_key", ["organization_id", "idempotency_operation", "idempotency_key"]
        )
        batch.create_unique_constraint("uq_payments_scope", ["id", "organization_id", "payment_domain"])

    op.create_index(_PAYER_INDEX, "rent_charge_payers", ["id", "organization_id"], unique=True)
    with op.batch_alter_table("payment_allocations") as batch:
        batch.add_column(sa.Column("payment_domain", sa.String(32), nullable=False))
        batch.add_column(sa.Column("rent_charge_payer_id", sa.Integer()))
        batch.create_index(_RENT_INDEX, ["rent_charge_payer_id"])
        batch.drop_constraint(_PAYMENT_FK, type_="foreignkey")
        batch.create_foreign_key(
            "fk_payment_allocations_payment_scope", "payments",
            ["payment_id", "organization_id", "payment_domain"],
            ["id", "organization_id", "payment_domain"], ondelete="CASCADE",
        )
        batch.create_foreign_key(
            "fk_payment_allocations_rent_payer_scope", "rent_charge_payers",
            ["rent_charge_payer_id", "organization_id"], ["id", "organization_id"], ondelete="RESTRICT",
        )
        _target_references(batch, "RESTRICT")
        batch.drop_constraint(op.f(_TARGET), type_="check")
        batch.create_check_constraint(
            op.f(_TARGET),
            "(target_type = 'rent') = (rent_charge_payer_id IS NOT NULL) AND "
            "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
            "(target_type = 'specific_bill') = (expense_bill_id IS NOT NULL)",
        )
        batch.create_check_constraint(
            op.f("ck_payment_allocations_domain_target"),
            "(payment_domain = 'rent' AND target_type = 'rent') OR "
            "(payment_domain = 'private_bill' AND target_type = 'specific_bill') OR "
            "(payment_domain = 'common_charges' AND target_type <> 'rent')",
        )


def downgrade() -> None:
    _require_empty_ledger()
    with op.batch_alter_table("payment_allocations") as batch:
        batch.drop_constraint(op.f("ck_payment_allocations_domain_target"), type_="check")
        batch.drop_constraint(op.f(_TARGET), type_="check")
        batch.create_check_constraint(
            op.f(_TARGET), "NOT (common_charge_assessment_id IS NOT NULL AND expense_bill_id IS NOT NULL)",
        )
        _target_references(batch, "SET NULL")
        batch.drop_constraint("fk_payment_allocations_rent_payer_scope", type_="foreignkey")
        batch.drop_constraint("fk_payment_allocations_payment_scope", type_="foreignkey")
        batch.create_foreign_key(_PAYMENT_FK, "payments", ["payment_id"], ["id"], ondelete="CASCADE")
        batch.drop_index(_RENT_INDEX)
        batch.drop_column("rent_charge_payer_id")
        batch.drop_column("payment_domain")
    op.drop_index(_PAYER_INDEX, table_name="rent_charge_payers")

    with op.batch_alter_table("payments") as batch:
        batch.drop_constraint("uq_payments_scope", type_="unique")
        batch.drop_constraint("uq_payments_org_operation_key", type_="unique")
        batch.drop_constraint(op.f("ck_payments_idempotency"), type_="check")
        batch.drop_constraint(op.f("ck_payments_payment_domain"), type_="check")
        batch.drop_column("idempotency_key")
        batch.drop_column("idempotency_operation")
        batch.drop_column("payment_domain")
