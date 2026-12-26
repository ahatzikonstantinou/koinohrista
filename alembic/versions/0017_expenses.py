"""Add provider payments, expense collection-mode exclusivity, beneficiary/silo links, and drop legacy bill flags."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0017_expenses"
down_revision = "0016_metering"
branch_labels = None
depends_on = None

_ORIGIN_TYPE_0015 = "origin_type IN ('manual', 'oil_purchase', 'oil_move_in', 'oil_move_out')"
_ORIGIN_TYPE_0017 = (
    "origin_type IN ("
    "'manual', 'oil_purchase', 'oil_move_in', 'oil_move_out', "
    "'advance_settlement', 'reserve_fund', 'correction'"
    ")"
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
        "ux_common_charge_statements_building_scope",
        "common_charge_statements",
        ["id", "building_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_common_charge_assessments_apt_scope",
        "common_charge_assessments",
        ["id", "apartment_id", "organization_id"],
        unique=True,
    )

    with _sqlite_fk_off_for_rebuild("expense_bills"):
        with op.batch_alter_table("expense_bills") as batch:
            batch.add_column(
                sa.Column(
                    "collection_mode",
                    sa.String(length=24),
                    nullable=False,
                    server_default="common_charges",
                )
            )
            batch.add_column(
                sa.Column(
                    "status",
                    sa.String(length=24),
                    nullable=False,
                    server_default="draft",
                )
            )
            batch.add_column(sa.Column("issued_at", UTCDateTime(), nullable=True))
            batch.add_column(
                sa.Column(
                    "silo",
                    sa.String(length=20),
                    nullable=False,
                    server_default="building",
                )
            )
            batch.add_column(
                sa.Column(
                    "beneficiary_type",
                    sa.String(length=20),
                    nullable=False,
                    server_default="building",
                )
            )
            batch.add_column(sa.Column("beneficiary_unit_owner_id", sa.Integer(), nullable=True))

    if not context.is_offline_mode():
        eb = sa.table(
            "expense_bills",
            sa.column("include_in_monthly_sheet", sa.Boolean()),
            sa.column("track_settlement", sa.Boolean()),
            sa.column("common_charge_statement_id", sa.Integer()),
            sa.column("collection_mode", sa.String()),
        )
        op.execute(
            eb.update()
            .where(
                sa.and_(
                    eb.c.common_charge_statement_id.is_(None),
                    sa.or_(
                        eb.c.include_in_monthly_sheet.is_(False),
                        eb.c.track_settlement.is_(True),
                    ),
                )
            )
            .values(collection_mode="standalone")
        )

    with _sqlite_fk_off_for_rebuild("expense_bills"):
        with op.batch_alter_table("expense_bills") as batch:
            batch.drop_column("category")
            batch.drop_column("include_in_monthly_sheet")
            batch.drop_column("track_settlement")
            batch.create_index("ix_expense_bills_beneficiary_unit_owner_id", ["beneficiary_unit_owner_id"])
            batch.create_foreign_key(
                "fk_expense_bills_building_scope",
                "buildings",
                ["building_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_bills_apartment_scope",
                "apartments",
                ["apartment_id", "building_id", "organization_id"],
                ["id", "building_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_bills_profile_scope",
                "allocation_profiles",
                ["allocation_profile_id", "building_id", "organization_id"],
                ["id", "building_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_bills_statement_scope",
                "common_charge_statements",
                ["common_charge_statement_id", "building_id", "organization_id"],
                ["id", "building_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_bills_beneficiary_owner_scope",
                "unit_owners",
                ["beneficiary_unit_owner_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.drop_constraint(op.f("ck_expense_bills_origin_type"), type_="check")
            batch.create_check_constraint(op.f("ck_expense_bills_origin_type"), _ORIGIN_TYPE_0017)
            batch.create_check_constraint(
                op.f("ck_expense_bills_collection_mode"),
                "collection_mode IN ('common_charges', 'standalone')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_status"),
                "status IN ('draft', 'issued', 'void')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_silo"),
                "silo IN ('building', 'ownership')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_beneficiary_type"),
                "beneficiary_type IN ('building', 'unit_owner')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_beneficiary_target"),
                "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL AND silo = 'building') OR "
                "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL AND silo = 'ownership')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_collection_statement_exclusivity"),
                "collection_mode = 'common_charges' OR common_charge_statement_id IS NULL",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_ownership_standalone_only"),
                "silo = 'building' OR collection_mode = 'standalone'",
            )
            batch.create_check_constraint(
                op.f("ck_expense_bills_single_distribution_target"),
                "NOT (apartment_id IS NOT NULL AND allocation_profile_id IS NOT NULL)",
            )

    op.create_index(
        "ux_expense_bills_building_scope",
        "expense_bills",
        ["id", "building_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_expense_bills_mode_scope",
        "expense_bills",
        ["id", "building_id", "organization_id", "collection_mode"],
        unique=True,
    )

    op.create_table(
        "provider_payments",
        *_identity(),
        sa.Column("building_id", sa.Integer(), nullable=False, index=True),
        sa.Column("expense_bill_id", sa.Integer(), nullable=False, index=True),
        sa.Column("payment_date", sa.Date(), nullable=False, index=True),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
        sa.Column("funding_source", sa.String(length=32), nullable=False, server_default="building_bank"),
        sa.Column("payment_method", sa.String(length=32), nullable=False, server_default="bank_transfer"),
        sa.Column("payer_name", sa.String(length=200), nullable=True),
        sa.Column(
            "paid_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "recorded_by_user_id",
            sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("reference_code", sa.String(length=120), nullable=True, index=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("reverses_id", sa.Integer(), nullable=True, index=True),
        sa.Column("receipt_document_path", sa.String(length=500), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_provider_payments_org_idempotency_key",
        ),
        sa.UniqueConstraint("reverses_id", name="uq_provider_payments_reverses_id"),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_provider_payments_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_provider_payments_bill_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reverses_id", "expense_bill_id", "organization_id"],
            [
                "provider_payments.id",
                "provider_payments.expense_bill_id",
                "provider_payments.organization_id",
            ],
            name="fk_provider_payments_reverses_scope",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
        sa.CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        sa.CheckConstraint(
            "funding_source IN ("
            "'building_cash', 'building_bank', 'reserve_fund', "
            "'manager_personal', 'third_party', 'other'"
            ")",
            name="funding_source",
        ),
        sa.CheckConstraint("length(trim(payment_method)) > 0", name="required_payment_method"),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        sa.CheckConstraint(
            "reverses_id IS NULL OR reverses_id != id",
            name="no_self_reversal",
        ),
    )
    op.create_index(
        "ux_provider_payments_org_scope",
        "provider_payments",
        ["id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ux_provider_payments_bill_scope",
        "provider_payments",
        ["id", "expense_bill_id", "organization_id"],
        unique=True,
    )
    op.create_index(
        "ix_provider_payments_org_bill_date",
        "provider_payments",
        ["organization_id", "expense_bill_id", "payment_date"],
    )

    with _sqlite_fk_off_for_rebuild("expense_allocations"):
        with op.batch_alter_table("expense_allocations") as batch:
            batch.add_column(sa.Column("building_id", sa.Integer(), nullable=True))
            batch.add_column(
                sa.Column(
                    "collection_mode",
                    sa.String(length=24),
                    nullable=False,
                    server_default="standalone",
                )
            )
            batch.add_column(
                sa.Column(
                    "beneficiary_type",
                    sa.String(length=20),
                    nullable=False,
                    server_default="building",
                )
            )
            batch.add_column(sa.Column("beneficiary_unit_owner_id", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("common_charge_assessment_id", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("meter_reading_snapshot_id", sa.Integer(), nullable=True))

    if not context.is_offline_mode():
        ea = sa.table(
            "expense_allocations",
            sa.column("expense_bill_id", sa.Integer()),
            sa.column("building_id", sa.Integer()),
            sa.column("collection_mode", sa.String()),
        )
        eb = sa.table(
            "expense_bills",
            sa.column("id", sa.Integer()),
            sa.column("building_id", sa.Integer()),
            sa.column("collection_mode", sa.String()),
        )
        op.execute(
            ea.update().values(
                building_id=sa.select(eb.c.building_id).where(eb.c.id == ea.c.expense_bill_id).scalar_subquery(),
                collection_mode=sa.select(eb.c.collection_mode)
                .where(eb.c.id == ea.c.expense_bill_id)
                .scalar_subquery(),
            )
        )

    with _sqlite_fk_off_for_rebuild("expense_allocations"):
        with op.batch_alter_table("expense_allocations") as batch:
            batch.alter_column("building_id", existing_type=sa.Integer(), nullable=False)
            batch.create_index("ix_expense_allocations_building_id", ["building_id"])
            batch.create_index(
                "ix_expense_allocations_beneficiary_unit_owner_id",
                ["beneficiary_unit_owner_id"],
            )
            batch.create_index(
                "ix_expense_allocations_common_charge_assessment_id",
                ["common_charge_assessment_id"],
            )
            batch.create_index(
                "ix_expense_allocations_meter_reading_snapshot_id",
                ["meter_reading_snapshot_id"],
            )
            batch.create_foreign_key(
                "fk_expense_allocations_bill_mode_scope",
                "expense_bills",
                ["expense_bill_id", "building_id", "organization_id", "collection_mode"],
                ["id", "building_id", "organization_id", "collection_mode"],
                ondelete="CASCADE",
            )
            batch.create_foreign_key(
                "fk_expense_allocations_apartment_building_scope",
                "apartments",
                ["apartment_id", "building_id", "organization_id"],
                ["id", "building_id", "organization_id"],
                ondelete="CASCADE",
            )
            batch.create_foreign_key(
                "fk_expense_allocations_beneficiary_owner_scope",
                "unit_owners",
                ["beneficiary_unit_owner_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_allocations_assessment_scope",
                "common_charge_assessments",
                ["common_charge_assessment_id", "apartment_id", "organization_id"],
                ["id", "apartment_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_foreign_key(
                "fk_expense_allocations_meter_snapshot_scope",
                "meter_reading_snapshots",
                ["meter_reading_snapshot_id", "apartment_id", "building_id", "organization_id"],
                ["id", "apartment_id", "building_id", "organization_id"],
                ondelete="RESTRICT",
            )
            batch.create_check_constraint(
                op.f("ck_expense_allocations_collection_mode"),
                "collection_mode IN ('common_charges', 'standalone')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_allocations_standalone_no_assessment"),
                "collection_mode = 'common_charges' OR common_charge_assessment_id IS NULL",
            )
            batch.create_check_constraint(
                op.f("ck_expense_allocations_common_charges_no_direct_payment"),
                "collection_mode = 'standalone' OR (amount_paid = 0 AND status = 'unpaid')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_allocations_beneficiary_type"),
                "beneficiary_type IN ('building', 'unit_owner')",
            )
            batch.create_check_constraint(
                op.f("ck_expense_allocations_beneficiary_target"),
                "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
                "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            )

    op.create_index(
        "ux_expense_allocations_mode_scope",
        "expense_allocations",
        ["id", "organization_id", "expense_bill_id", "collection_mode"],
        unique=True,
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        if bind.scalar(sa.select(1).select_from(sa.table("provider_payments")).limit(1)) is not None:
            raise RuntimeError("Downgrade requires an empty provider_payments table")
        eb = sa.table(
            "expense_bills",
            sa.column("beneficiary_unit_owner_id"),
            sa.column("silo"),
            sa.column("origin_type"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(eb)
                .where(
                    sa.or_(
                        eb.c.beneficiary_unit_owner_id.is_not(None),
                        eb.c.silo != "building",
                        eb.c.origin_type.in_(("advance_settlement", "reserve_fund", "correction")),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no expense_bills using 0017 fields")
        ea = sa.table(
            "expense_allocations",
            sa.column("beneficiary_unit_owner_id"),
            sa.column("common_charge_assessment_id"),
            sa.column("meter_reading_snapshot_id"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(ea)
                .where(
                    sa.or_(
                        ea.c.beneficiary_unit_owner_id.is_not(None),
                        ea.c.common_charge_assessment_id.is_not(None),
                        ea.c.meter_reading_snapshot_id.is_not(None),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no expense_allocations using 0017 links")

    op.drop_index("ux_expense_allocations_mode_scope", table_name="expense_allocations")
    with _sqlite_fk_off_for_rebuild("expense_allocations"):
        with op.batch_alter_table("expense_allocations") as batch:
            batch.drop_constraint(op.f("ck_expense_allocations_beneficiary_target"), type_="check")
            batch.drop_constraint(op.f("ck_expense_allocations_beneficiary_type"), type_="check")
            batch.drop_constraint(
                op.f("ck_expense_allocations_common_charges_no_direct_payment"),
                type_="check",
            )
            batch.drop_constraint(op.f("ck_expense_allocations_standalone_no_assessment"), type_="check")
            batch.drop_constraint(op.f("ck_expense_allocations_collection_mode"), type_="check")
            batch.drop_constraint("fk_expense_allocations_meter_snapshot_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_allocations_assessment_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_allocations_beneficiary_owner_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_allocations_apartment_building_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_allocations_bill_mode_scope", type_="foreignkey")
            batch.drop_index("ix_expense_allocations_meter_reading_snapshot_id")
            batch.drop_index("ix_expense_allocations_common_charge_assessment_id")
            batch.drop_index("ix_expense_allocations_beneficiary_unit_owner_id")
            batch.drop_index("ix_expense_allocations_building_id")
            batch.drop_column("meter_reading_snapshot_id")
            batch.drop_column("common_charge_assessment_id")
            batch.drop_column("beneficiary_unit_owner_id")
            batch.drop_column("beneficiary_type")
            batch.drop_column("collection_mode")
            batch.drop_column("building_id")

    op.drop_table("provider_payments")

    op.drop_index("ux_expense_bills_mode_scope", table_name="expense_bills")
    op.drop_index("ux_expense_bills_building_scope", table_name="expense_bills")

    with _sqlite_fk_off_for_rebuild("expense_bills"):
        with op.batch_alter_table("expense_bills") as batch:
            batch.drop_constraint(op.f("ck_expense_bills_single_distribution_target"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_ownership_standalone_only"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_collection_statement_exclusivity"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_beneficiary_target"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_beneficiary_type"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_silo"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_status"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_collection_mode"), type_="check")
            batch.drop_constraint(op.f("ck_expense_bills_origin_type"), type_="check")
            batch.create_check_constraint(op.f("ck_expense_bills_origin_type"), _ORIGIN_TYPE_0015)
            batch.drop_constraint("fk_expense_bills_beneficiary_owner_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_bills_statement_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_bills_profile_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_bills_apartment_scope", type_="foreignkey")
            batch.drop_constraint("fk_expense_bills_building_scope", type_="foreignkey")
            batch.drop_index("ix_expense_bills_beneficiary_unit_owner_id")
            batch.add_column(
                sa.Column("category", sa.String(length=40), nullable=False, server_default="general")
            )
            batch.add_column(
                sa.Column(
                    "include_in_monthly_sheet",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.true(),
                )
            )
            batch.add_column(
                sa.Column(
                    "track_settlement",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )

    if not context.is_offline_mode():
        eb = sa.table(
            "expense_bills",
            sa.column("collection_mode", sa.String()),
            sa.column("include_in_monthly_sheet", sa.Boolean()),
            sa.column("track_settlement", sa.Boolean()),
        )
        op.execute(
            eb.update()
            .where(eb.c.collection_mode == "standalone")
            .values(include_in_monthly_sheet=False, track_settlement=True)
        )

    with _sqlite_fk_off_for_rebuild("expense_bills"):
        with op.batch_alter_table("expense_bills") as batch:
            batch.drop_column("beneficiary_unit_owner_id")
            batch.drop_column("beneficiary_type")
            batch.drop_column("silo")
            batch.drop_column("issued_at")
            batch.drop_column("status")
            batch.drop_column("collection_mode")

    op.drop_index("ux_common_charge_assessments_apt_scope", table_name="common_charge_assessments")
    op.drop_index("ux_common_charge_statements_building_scope", table_name="common_charge_statements")
